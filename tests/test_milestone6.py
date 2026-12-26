"""Offline unit tests for Milestone 6 (local 3D robot desktop UI server)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.memory.store import MemoryStore  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402
from assistant.voice.audio import split_sentences  # noqa: E402
from assistant.voice.providers import get_tts_provider  # noqa: E402
from assistant.voice.tts import compress_pauses, select_voice_path  # noqa: E402


class _FakeOllama:
    model = "qwen3.5:4b"

    def __init__(self) -> None:
        self.calls: list[list[dict]] = []

    def chat_stream(self, messages, model=None, think=False, on_token=None, on_thinking=None):
        self.calls.append(list(messages))
        if think and on_thinking:
            on_thinking()
        for tok in ("Hello ", "from ", "robot."):
            if on_token:
                on_token(tok)
        return OllamaResult(ok=True, content="Hello from robot.", model=model or self.model)

    def chat(self, _messages, model=None, think=False):
        return OllamaResult(ok=True, content="Short spoken reply.", model=model or self.model)


class TestMilestone6(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        (self.root / "sample.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        self.cfg = Config(workspace_root=self.root)
        self.server = create_server(cfg=self.cfg, host="127.0.0.1", port=0, client=_FakeOllama())
        self.port = self.server.server_address[1]
        self.token = self.server.bridge.token
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2)
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def _wait_pending(self, timeout: float = 3.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            st, _h, raw = self._req("GET", "/api/status")
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            p = data.get("pending_confirmation")
            if p:
                self.assertEqual(data["state"], "WAITING_APPROVAL")
                self.assertTrue(p.get("summary"))
                return p
            time.sleep(0.03)
        self.fail("Timed out waiting for pending_confirmation request.")

    def test_index_injects_token_and_blocks_path_traversal(self) -> None:
        st, hdrs, raw = self._req("GET", "/")
        self.assertEqual(st, 200)
        html = raw.decode("utf-8")
        self.assertIn(self.token, html)
        self.assertIn("text/html", hdrs.get("Content-Type", ""))

        js_st, js_hdrs, _js_raw = self._req("GET", "/static/app.js")
        self.assertEqual(js_st, 200)
        self.assertIn("application/javascript", js_hdrs.get("Content-Type", ""))

        for bad in ("/static/../config.py", "/static/%2e%2e/config.py", "/static/..%2fconfig.py"):
            bst, _bh, _braw = self._req("GET", bad)
            self.assertIn(bst, (403, 404), f"Traversal not blocked for {bad}: {bst}")

        with self.assertRaises(ValueError):
            create_server(cfg=self.cfg, host="0.0.0.0", port=0)

    def test_chat_requires_valid_token(self) -> None:
        st_missing, _h, _d = self._req("POST", "/api/chat", {"message": "hi"})
        self.assertEqual(st_missing, 403)
        st_wrong, _h, _d = self._req(
            "POST", "/api/chat", {"message": "hi"}, headers={"X-Companion-Token": "wrong"}
        )
        self.assertEqual(st_wrong, 403)

    def test_chat_streams_sse_events_and_returns_idle(self) -> None:
        st, hdrs, raw = self._req(
            "POST",
            "/api/chat",
            {"message": "say hi", "think_mode": "off"},
            headers={"X-Companion-Token": self.token},
        )
        self.assertEqual(st, 200)
        self.assertIn("text/event-stream", hdrs.get("Content-Type", ""))
        text = raw.decode("utf-8")
        events = []
        for blk in text.strip().split("\n\n"):
            ev, data = "", ""
            for line in blk.splitlines():
                if line.startswith("event:"):
                    ev = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data = line.split(":", 1)[1].strip()
            if ev and data:
                events.append((ev, json.loads(data)))
        names = [e for e, _ in events]
        self.assertIn("state", names)
        self.assertIn("token", names)
        self.assertIn("done", names)
        joined = "".join(d.get("text", "") for e, d in events if e == "token")
        self.assertEqual(joined, "Hello from robot.")
        _sst, _sh, sraw = self._req("GET", "/api/status")
        self.assertEqual(json.loads(sraw.decode("utf-8"))["state"], "IDLE")

    def test_index_confirm_deny_and_approve(self) -> None:
        tok_hdr = {"X-Companion-Token": self.token}
        results: list[tuple[int, dict]] = []

        def run_idx():
            st, _h, raw = self._req("POST", "/api/index", {}, headers=tok_hdr)
            results.append((st, json.loads(raw.decode("utf-8"))))

        # Deny first
        t1 = threading.Thread(target=run_idx, daemon=True)
        t1.start()
        pending = self._wait_pending()
        self.assertEqual(pending["tool"], "index_knowledge")
        cst, _ch, _craw = self._req("POST", "/api/confirm", {"id": pending["id"], "approved": False}, headers=tok_hdr)
        self.assertEqual(cst, 200)
        t1.join(timeout=3)
        self.assertFalse(results[-1][1]["ok"])
        self.assertEqual(results[-1][1]["status"], "denied")
        self.assertFalse(self.cfg.knowledge_db_path.exists())

        # Approve next
        t2 = threading.Thread(target=run_idx, daemon=True)
        t2.start()
        pending2 = self._wait_pending()
        cst2, _ch2, _craw2 = self._req("POST", "/api/confirm", {"id": pending2["id"], "approved": True}, headers=tok_hdr)
        self.assertEqual(cst2, 200)
        t2.join(timeout=3)
        self.assertTrue(results[-1][1]["ok"])
        self.assertTrue(self.cfg.knowledge_db_path.is_file())
        _sst, _sh, sraw = self._req("GET", "/api/status")
        status = json.loads(sraw.decode("utf-8"))
        self.assertEqual(status["state"], "IDLE")
        self.assertGreater(status["kb_count"], 0)

    def test_memories_and_avatar_endpoints(self) -> None:
        st, _h, raw = self._req("GET", "/api/memories")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["memories"], [])

        mem = MemoryStore(self.cfg.memory_db_path)
        try:
            mem.add_memory("preferences", "Prefers dark midnight glass theme.")
            mem.add_memory("study", "Preparing DBMS revision notes.")
        finally:
            mem.close()

        st2, _h2, raw2 = self._req("GET", "/api/memories")
        self.assertEqual(st2, 200)
        rows = json.loads(raw2.decode("utf-8"))["memories"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["category"] for r in rows}, {"preferences", "study"})
        self.assertTrue(all({"id", "category", "content"} <= set(r.keys()) for r in rows))

        av_st, _ah, _ar = self._req("GET", "/api/avatar")
        self.assertEqual(av_st, 404)

        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        fake_png = b"\x89PNG\r\n\x1a\nfake"
        (self.cfg.data_dir / "avatar.png").write_bytes(fake_png)
        av_st2, av_h2, av_r2 = self._req("GET", "/api/avatar")
        self.assertEqual(av_st2, 200)
        self.assertEqual(av_h2.get("Content-Type"), "image/png")
        self.assertEqual(av_r2, fake_png)

    def test_companion_json_and_single_voice_mode(self) -> None:
        cfg = Config(workspace_root=REPO_ROOT)
        self.assertEqual(cfg.voice_provider, "edge")
        self.assertTrue(cfg.voice_single_voice)
        self.assertEqual(cfg.voice_model, "en-IN-NeerjaNeural")
        self.assertEqual(cfg.voice_fallback_provider, "piper")
        self.assertEqual(cfg.voice_fallback_model, "en_US-lessac-medium.onnx")
        self.assertEqual(cfg.voice_rate, "+4%")
        self.assertEqual(cfg.voice_length_scale, 0.92)
        self.assertEqual(cfg.voice_lead_silence_ms, 150)
        self.assertEqual(cfg.voice_max_pause_ms, 110)
        self.assertEqual(cfg.whisper_beam_size, 2)
        self.assertFalse(cfg.whisper_condition_on_previous_text)
        self.assertEqual(cfg.whisper_repetition_penalty, 1.15)
        self.assertEqual(cfg.whisper_no_repeat_ngram_size, 2)
        self.assertEqual(cfg.ui_theme, "midnight")
        self.assertEqual(get_tts_provider("piper").name, "piper")
        self.assertEqual(get_tts_provider("edge").name, "edge")

        models_dir = self.root / "models" / "voice"
        models_dir.mkdir(parents=True, exist_ok=True)
        hi = models_dir / "hi_IN-priyamvada-medium.onnx"
        en = models_dir / "en_US-lessac-medium.onnx"
        hi.write_bytes(b"hi")
        en.write_bytes(b"en")
        self.assertEqual(
            select_voice_path("Pure English text", models_dir, single_voice=True, preferred_voice="hi_IN-priyamvada-medium.onnx"),
            hi,
        )
        self.assertEqual(
            select_voice_path("नमस्ते दुनिया", models_dir, single_voice=True, preferred_voice="hi_IN-priyamvada-medium.onnx"),
            hi,
        )

    def test_edge_provider_hints_decode_and_piper_fallback(self) -> None:
        import types
        from assistant.voice.providers.edge_provider import EdgeTTSProvider, apply_hinglish_hints
        from assistant.voice.tts import TTSError, synthesize_pcm

        self.assertEqual(
            apply_hinglish_hints("Kya kar rahe ho, kyun nahi aaye kyunki kya?"),
            "Kyaa kar rahe ho, kyoon nahi aaye kyoonki kyaa?",
        )

        seen: dict[str, object] = {}

        class _FakeComm:
            def __init__(self, text: str, voice: str, rate: str) -> None:
                seen["text"], seen["voice"], seen["rate"] = text, voice, rate

            async def stream(self):
                yield {"type": "audio", "data": b"ID3fakemp3"}

        fake_edge = types.ModuleType("edge_tts")
        fake_edge.Communicate = _FakeComm  # type: ignore[attr-defined]
        fake_pcm = b"\x01\x00" * 400
        edge_cfg = Config(
            workspace_root=self.root, voice_provider="edge",
            voice_model="en-IN-NeerjaNeural", voice_rate="+4%",
            voice_fallback_model="en_US-lessac-medium.onnx", voice_max_pause_ms=110,
        )
        fake_proc = types.SimpleNamespace(stdout=fake_pcm, returncode=0)
        with (
            patch.dict(sys.modules, {"edge_tts": fake_edge}),
            patch("assistant.voice.providers.edge_provider.subprocess.run", return_value=fake_proc) as mock_ff,
        ):
            pcm, sr, sw, ch = EdgeTTSProvider().synthesize_pcm("**Kya** haal\nkyun?", edge_cfg)
        self.assertEqual((sr, sw, ch), (24000, 2, 1))
        self.assertEqual(pcm, fake_pcm)
        self.assertEqual(seen["text"], "Kyaa haal kyoon?")
        self.assertEqual(seen["voice"], "en-IN-NeerjaNeural")
        self.assertEqual(seen["rate"], "+4%")
        self.assertEqual(mock_ff.call_args.args[0][0], "ffmpeg")
        self.assertFalse(mock_ff.call_args.kwargs.get("shell", False))

        # Automatic fallback to local piper when edge_tts fails
        (self.root / "models" / "voice").mkdir(parents=True, exist_ok=True)
        (self.root / "models" / "voice" / "en_US-lessac-medium.onnx").write_bytes(b"en")
        with (
            patch("assistant.voice.providers.edge_provider.EdgeTTSProvider.synthesize_pcm", side_effect=TTSError("offline")),
            patch("assistant.voice.tts._synth_raw_wav_parts", return_value=(b"\x02\x00" * 20, 22050, 2, 1)) as mock_piper,
        ):
            fb_pcm, fb_sr, _sw, _ch = synthesize_pcm("Hello", edge_cfg)
        self.assertEqual((fb_sr, len(fb_pcm)), (22050, 40))
        self.assertEqual(mock_piper.call_count, 1)

        # /api/voice/stop with provider="edge" skips _prep_sentence completely
        edge_server = create_server(cfg=edge_cfg, host="127.0.0.1", port=0, client=_FakeOllama())
        et = threading.Thread(target=edge_server.serve_forever, daemon=True)
        et.start()
        try:
            in_wav = self.root / "edge_mic.wav"
            in_wav.write_bytes(b"RIFFdata")
            edge_server.bridge.rec_proc = types.SimpleNamespace(poll=lambda: 0)  # type: ignore[assignment]
            edge_server.bridge.rec_wav = in_wav
            edge_server.bridge.rec_lang = "hinglish"
            conn = http.client.HTTPConnection("127.0.0.1", edge_server.server_address[1], timeout=10)
            with (
                patch("assistant.voice.audio._stop_process"),
                patch("assistant.voice.stt.transcribe_wav", return_value=("kya haal", "hi")),
                patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", return_value=(12.0, [])),
                patch("assistant.voice.tts.synthesize_pcm", return_value=(b"\x01\x00" * 20, 24000, 2, 1)),
                patch("assistant.voice.audio.play_pcm_stream", side_effect=lambda it, *a, **kw: list(it)),
                patch.object(edge_server.bridge, "_prep_sentence") as mock_prep,
            ):
                conn.request("POST", "/api/voice/stop", body=b'{"lang":"hinglish"}', headers={"Content-Type": "application/json", "X-Companion-Token": edge_server.bridge.token})
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8")
            conn.close()
            self.assertEqual(resp.status, 200)
            mock_prep.assert_not_called()
            names = [ln.split(":", 1)[1].strip() for ln in raw.splitlines() if ln.startswith("event:")]
            self.assertLess(names.index("transcript"), names.index("audio_start"))
            self.assertLess(names.index("audio_start"), names.index("done"))
            self.assertNotIn("token", names)
            as_lines = [ln for ln in raw.splitlines() if ln.startswith("data:") and '"cues"' in ln]
            self.assertTrue(as_lines and json.loads(as_lines[0].split(":", 1)[1].strip()).get("text"))
        finally:
            edge_server.shutdown()
            edge_server.server_close()
            et.join(timeout=2)

    def test_compress_pauses_and_split_sentences(self) -> None:
        from array import array
        sr = 16000
        loud = array("h", [1200] * (sr // 10))          # 100 ms speech
        gap = array("h", [0] * int(sr * 0.6))            # 600 ms silence
        pcm = (loud + gap + loud).tobytes()
        trimmed = compress_pauses(pcm, sr, max_pause_ms=110, threshold=250)
        trimmed_samples = len(trimmed) // 2
        expected_max = (sr // 10) * 2 + int(sr * 0.12)
        expected_min = (sr // 10) * 2
        self.assertGreaterEqual(trimmed_samples, expected_min)
        self.assertLessEqual(trimmed_samples, expected_max)
        out_arr = array("h")
        out_arr.frombytes(trimmed)
        self.assertEqual(out_arr[:10], loud[:10])
        self.assertEqual(out_arr[-10:], loud[-10:])

        sents = split_sentences("Hi. Yeh pehla sentence hai! Doosra sentence yahan khatam hota hai। Aur teesra sentence English mein hai?")
        self.assertGreaterEqual(len(sents), 2)
        self.assertTrue(all(s.strip() for s in sents))
        self.assertTrue(any("Doosra sentence" in s for s in sents))

    def test_voice_stop_streams_transcript_and_tokens_before_speaking(self) -> None:
        in_wav = self.root / "mic.wav"
        in_wav.write_bytes(b"RIFFdata")

        class _FakeProc:
            def poll(self): return 0

        self.server.bridge.rec_proc = _FakeProc()
        self.server.bridge.rec_wav = in_wav
        self.server.bridge.rec_lang = "en"

        played: list[bytes] = []

        def _fake_play(chunk_iter, sample_rate, channels=1, lead_silence_ms=150):
            played.extend(chunk_iter)
            self.assertEqual((sample_rate, channels), (22050, 1))

        with (
            patch("assistant.voice.audio._stop_process"),
            patch("assistant.voice.stt.transcribe_wav", return_value=("What is Python?", "en")),
            patch("assistant.voice.tts.synthesize_pcm", return_value=(b"\x01\x00" * 50, 22050, 2, 1)) as mock_pcm,
            patch("assistant.voice.audio.play_pcm_stream", side_effect=_fake_play),
        ):
            st, hdrs, raw = self._req(
                "POST", "/api/voice/stop", {}, headers={"X-Companion-Token": self.token}
            )
        self.assertEqual(st, 200)
        self.assertIn("text/event-stream", hdrs.get("Content-Type", ""))
        events = []
        for blk in raw.decode("utf-8").strip().split("\n\n"):
            ev, data = "", ""
            for line in blk.splitlines():
                if line.startswith("event:"): ev = line.split(":", 1)[1].strip()
                elif line.startswith("data:"): data = line.split(":", 1)[1].strip()
            if ev and data:
                events.append((ev, json.loads(data)))
        names = [e for e, _ in events]
        tx_idx = names.index("transcript")
        tok_idx = names.index("token")
        spk_idx = next(i for i, (e, d) in enumerate(events) if e == "state" and d.get("state") == "SPEAKING")
        done_idx = names.index("done")
        self.assertLess(tx_idx, tok_idx)
        self.assertLess(tok_idx, spk_idx)
        self.assertLess(spk_idx, done_idx)
        self.assertEqual(events[tx_idx][1]["text"], "What is Python?")
        self.assertGreaterEqual(mock_pcm.call_count, 1)
        self.assertTrue(played)
        self.assertFalse(in_wav.exists())

        _sst, _sh, sraw = self._req("GET", "/api/status")
        status = json.loads(sraw.decode("utf-8"))
        self.assertIn("provider", status["voice"])
        self.assertIn("theme", status["ui"])

    def test_lang_rules_for_chat_and_voice_stop(self) -> None:
        tok_hdr = {"X-Companion-Token": self.token}
        fake_llm = self.server.bridge._client_override
        self._req("POST", "/api/chat", {"message": "hi", "lang": "en"}, headers=tok_hdr)
        en_sys = fake_llm.calls[-1][-2]["content"]
        self.assertIn("Reply ONLY in clear, natural English", en_sys)
        self.assertNotIn("Roman-script Hinglish", en_sys)

        self._req("POST", "/api/chat", {"message": "hi", "lang": "hinglish"}, headers=tok_hdr)
        hi_sys = fake_llm.calls[-1][-2]["content"]
        self.assertIn("Roman-script Hinglish", hi_sys)
        self.assertNotIn("Do NOT use Hindi or Hinglish", hi_sys)

        class _FakeProc:
            def poll(self): return 0

        for ui_lang, expect_stt, expect_marker in (("en", "en", "Reply ONLY in clear, natural English"), ("hinglish", "hi", "Roman-script Hinglish")):
            in_wav = self.root / f"mic_{ui_lang}.wav"
            in_wav.write_bytes(b"RIFFdata")
            self.server.bridge.rec_proc = _FakeProc()
            self.server.bridge.rec_wav = in_wav
            self.server.bridge.rec_lang = "hinglish" if ui_lang == "en" else "en"
            with (
                patch("assistant.voice.audio._stop_process"),
                patch("assistant.voice.stt.transcribe_wav", return_value=("test phrase", expect_stt)) as mock_stt,
                patch("assistant.voice.tts.synthesize_pcm", return_value=(b"\x01\x00" * 20, 22050, 2, 1)),
                patch("assistant.voice.audio.play_pcm_stream", side_effect=lambda it, *a, **kw: list(it)),
            ):
                st, _h, _raw = self._req("POST", "/api/voice/stop", {"lang": ui_lang}, headers=tok_hdr)
            self.assertEqual(st, 200)
            self.assertEqual(mock_stt.call_args.kwargs["language"], expect_stt)
            self.assertIn(expect_marker, fake_llm.calls[-1][-2]["content"])

    def test_static_assets_have_no_external_urls(self) -> None:
        vendor = STATIC_DIR / "vendor"
        files = [p for p in STATIC_DIR.rglob("*") if p.is_file() and not p.is_relative_to(vendor)]
        self.assertGreaterEqual(len(files), 4)
        for f in files:
            content = f.read_text(encoding="utf-8")
            self.assertFalse("http://" in content, f"External http:// URL found in {f.name}")
            self.assertFalse("https://" in content, f"External https:// URL found in {f.name}")


if __name__ == "__main__":
    unittest.main()
