"""Offline unit tests for Milestone 12B (Zero Double-Render, Style Learning, Multi-Beat Face)."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.life.vibe import build_expression_timeline  # noqa: E402
from assistant.memory.store import MemoryStore  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402


class Milestone12BTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "companion.json").write_text(
            json.dumps({
                "persona": {"name": "Aria"},
                "voice": {"provider": "edge", "model": "en-IN-NeerjaNeural", "rate": "+4%", "thinking_fillers": False},
                "ui": {"theme": "midnight", "layout": "split", "presence": "orb", "stage_mode": "portrait", "language": "auto"},
            }),
            encoding="utf-8",
        )
        self.cfg = Config(workspace_root=self.root)
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.srv = create_server(cfg=self.cfg, port=0)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=3.0)
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, *, token: bool = True) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Companion-Token"] = self.srv.bridge.token
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"{self.base}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_voiced_chat_defers_tokens_until_audio_start_while_silent_streams(self) -> None:
        class _FakeLLM:
            def chat(self, *_a, **_kw):
                return OllamaResult(ok=True, content="{}")

            def chat_stream(self, msgs, think=False, on_token=None, on_thinking=None, repeat_penalty=None):
                chunks = ["Tough day lag raha hai. ", "Chai break le lo — kya atak gaya?"]
                for ch in chunks:
                    if on_token:
                        on_token(ch)
                return OllamaResult(ok=True, content="".join(chunks))

        self.srv.bridge._client_override = _FakeLLM()

        # 1) Silent typed turn streams token chunks immediately and emits expression_beats
        silent_events: list[tuple[str, dict]] = []
        self.srv.bridge.run_chat("Explain list comprehension", "off", lambda e, d: silent_events.append((e, d)), lang="en")
        silent_names = [e for e, _ in silent_events]
        token_events = [d["text"] for e, d in silent_events if e == "token"]
        self.assertGreaterEqual(len(token_events), 2)
        self.assertNotIn("voice_pending", silent_names)
        self.assertIn("expression_beats", silent_names)

        # 2) Voiced typed turn (typed_voice_mode=True) holds tokens until audio_start
        self.srv.bridge.typed_voice_mode = True
        voiced_events: list[tuple[str, dict]] = []

        def _fake_stream(reply, _cfg, stop_check=None, on_audio_start=None, on_mouth=None, rate=None, pitch=None):
            if on_audio_start:
                on_audio_start({
                    "duration_ms": 2600,
                    "cues": [
                        {"start_ms": 0, "char_end": 23},
                        {"start_ms": 1350, "char_end": len(reply)},
                    ],
                })
            return (120.0, [])

        with patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", side_effect=_fake_stream):
            self.srv.bridge.run_chat("I am tired today", "off", lambda e, d: voiced_events.append((e, d)), lang="en")

        names = [e for e, _ in voiced_events]
        self.assertIn("voice_pending", names)
        self.assertIn("audio_start", names)
        # ZERO token events before audio_start; text travels directly inside audio_start
        self.assertEqual(names.count("token"), 0)
        as_idx = names.index("audio_start")
        as_payload = voiced_events[as_idx][1]
        self.assertEqual(as_payload.get("text"), "Tough day lag raha hai. Chai break le lo — kya atak gaya?")
        self.assertIn("expression_beats", as_payload)
        self.assertGreaterEqual(len(as_payload["expression_beats"]), 1)

        # 3) Fallback: when TTS fails before audio_start, server emits fallback token so text is never lost
        fail_events: list[tuple[str, dict]] = []

        def _failing_edge(*_a, **_kw):
            raise RuntimeError("offline edge error")

        with patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", side_effect=_failing_edge), \
             patch.object(self.srv.bridge, "_speak_sentences", side_effect=RuntimeError("piper unavailable")):
            self.srv.bridge.run_chat("I am tired again", "off", lambda e, d: fail_events.append((e, d)), lang="en")
        fail_names = [e for e, _ in fail_events]
        self.assertNotIn("audio_start", fail_names)
        self.assertIn("token", fail_names)
        self.assertEqual(fail_events[fail_names.index("token")][1]["text"], "Tough day lag raha hai. Chai break le lo — kya atak gaya?")

    def test_style_exemplars_crud_fts_fallback_csrf_and_prompt_injection(self) -> None:
        db = MemoryStore(self.cfg.memory_db_path)
        try:
            r1 = db.add_style_exemplar(
                "aria",
                "kya kar rahi ho?",
                "Bas tumhara wait — bolo kya naya drama laaye ho?",
                lang="hinglish",
                vibe="playful_tease",
                source="edit",
            )
            r2 = db.add_style_exemplar(
                "aria",
                "gradient descent samjhao",
                "Socho neeche slope pe sabse tez rasta dhoondhna — bas wahi step hai.",
                lang="hinglish",
                vibe="focused_sharp",
                source="upvote",
            )
            # FTS5 lexical match returns gradient exemplar first
            hits = db.search_style_exemplars("gradient step", entity_id="aria", lang="hinglish", limit=3)
            self.assertEqual(hits[0]["id"], r2["id"])
            # No lexical match falls back to up to 2 most recent exemplars
            fb = db.search_style_exemplars("zzzzqqqq", entity_id="aria", lang="hinglish", limit=3)
            self.assertEqual([x["id"] for x in fb], [r2["id"], r1["id"]])
            self.assertEqual(len(db.list_style_exemplars("aria")), 2)
            self.assertTrue(db.delete_style_exemplar(r1["id"]))
            self.assertEqual(len(db.list_style_exemplars("aria")), 1)
        finally:
            db.close()

        # CSRF guard on POST /api/feedback & DELETE /api/feedback/exemplars/<id>
        c_no_tok, _ = self._req("POST", "/api/feedback", {"user_text": "hi", "assistant_reply": "hey", "action": "upvote"}, token=False)
        self.assertEqual(c_no_tok, 403)
        c_up, d_up = self._req("POST", "/api/feedback", {
            "user_text": "bored hu yaar",
            "assistant_reply": "Nice, tell me what you're avoiding.",
            "action": "upvote",
            "lang": "hinglish",
            "vibe": "playful_tease",
        })
        self.assertEqual(c_up, 200)
        self.assertTrue(d_up["ok"])
        c_ed, d_ed = self._req("POST", "/api/feedback", {
            "user_text": "tired hu aaj",
            "assistant_reply": "Take a deep breath.",
            "edited_reply": "Rough day lag raha hai — paani piyo, phir bolo kya hua.",
            "action": "edit",
            "lang": "hinglish",
            "vibe": "warm_care",
        })
        self.assertEqual(c_ed, 200)
        self.assertEqual(d_ed["exemplar"]["assistant_reply"], "Rough day lag raha hai — paani piyo, phir bolo kya hua.")
        self.assertEqual(d_ed["exemplar"]["source"], "edit")

        c_list, d_list = self._req("GET", "/api/feedback/exemplars", token=False)
        self.assertEqual(c_list, 200)
        self.assertGreaterEqual(len(d_list["exemplars"]), 2)

        # Prompt injection includes retrieved golden exemplar + natural cadence instruction
        captured: dict = {}

        class _CapLLM:
            def chat(self, *_a, **_kw):
                return OllamaResult(ok=True, content="{}")

            def chat_stream(self, msgs, think=False, on_token=None, on_thinking=None, repeat_penalty=None):
                captured["sys"] = msgs[0]["content"]
                return OllamaResult(ok=True, content="Haan bolo, kya hua aaj?")

        self.srv.bridge._client_override = _CapLLM()
        self.srv.bridge.run_chat("thoda tired hu yaar", "off", lambda _e, _d: None, lang="hinglish")
        self.assertIn("Style examples", captured["sys"])
        self.assertIn("never copy replies word-for-word", captured["sys"])
        self.assertIn("Rough day lag raha hai", captured["sys"])

        del_id = d_up["exemplar"]["id"]
        c_del_no, _ = self._req("DELETE", f"/api/feedback/exemplars/{del_id}", token=False)
        self.assertEqual(c_del_no, 403)
        c_del, d_del = self._req("DELETE", f"/api/feedback/exemplars/{del_id}")
        self.assertEqual(c_del, 200)
        self.assertTrue(d_del["deleted"])

    def test_build_expression_timeline_multi_beat_cue_mapping(self) -> None:
        reply = "Koi baat nahi, tough day tha. Haha, par chai ke bina kaise chalega?"
        cues = [
            {"start_ms": 0, "char_end": 28},
            {"start_ms": 1480, "char_end": len(reply)},
        ]
        beats = build_expression_timeline(reply, user_text="bahut tired hu", cues=cues, base_expr="warm_care")
        self.assertEqual(len(beats), 2)
        self.assertEqual(beats[0]["expression"], "warm_care")
        self.assertEqual(beats[0]["time_ms"], 0)
        self.assertEqual(beats[1]["time_ms"], 1480)
        self.assertIn(beats[1]["expression"], {"teasing_smirk", "curious_tilt"})
        self.assertIsInstance(beats[0]["blend"], dict)

        silent_beats = build_expression_timeline("Wait what! Are you serious? That is awesome.", user_text="look at this")
        self.assertGreaterEqual(len(silent_beats), 2)
        self.assertGreater(silent_beats[1]["time_ms"], 0)

    def test_lazy_filler_warming_and_static_ui_audit(self) -> None:
        # Default bridge skips filler warming when thinking_fillers is False
        self.assertFalse(self.srv.bridge.thinking_fillers)
        with patch("assistant.voice.fillers.warm_filler_cache_async") as mock_warm:
            self.srv.bridge.warm_fillers()
            mock_warm.assert_not_called()
            # Enabling thinking_fillers via POST /api/settings triggers lazy warming
            code, _ = self._req("POST", "/api/settings", {"voice": {"thinking_fillers": True}})
            self.assertEqual(code, 200)
            mock_warm.assert_called_once()

        # run_ui.py gates warm_fillers on thinking_fillers
        run_ui_src = (REPO_ROOT / "scripts" / "run_ui.py").read_text(encoding="utf-8")
        self.assertIn("if server.bridge.thinking_fillers:", run_ui_src)

        # Static UI checks: hover feedback hooks, voice_pending, expression_beats, zero external URLs outside vendor/
        app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        css = (STATIC_DIR / "layout.css").read_text(encoding="utf-8")
        vrm_motion = (STATIC_DIR / "vrm_motion.js").read_text(encoding="utf-8")
        self.assertIn("👍", app_js)
        self.assertIn("✏️", app_js)
        self.assertIn("/api/feedback", app_js)
        self.assertIn("voice_pending", app_js)
        self.assertIn("expression_beats", app_js)
        self.assertIn("voicePending", app_js)
        self.assertIn("closeActiveEditBox", app_js)
        self.assertIn(".bubble-feedback", css)
        self.assertIn(".app-shell.clean-view .bubble-feedback", css)
        self.assertLessEqual(len(vrm_motion.splitlines()), 220)

        for p in STATIC_DIR.rglob("*"):
            if not p.is_file() or "vendor" in p.parts:
                continue
            if p.suffix.lower() not in {".html", ".css", ".js", ".mjs"}:
                continue
            txt = p.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(re.search(r"https?://", txt), f"External URL found in {p}")

    def test_anti_repetition_closers_and_avatar_honesty(self) -> None:
        from assistant.cli import build_system_prompt
        from assistant.entities.registry import _NEW_ARIA_PERSONA
        from assistant.ui.server import build_anti_repetition_note

        hist = [
            {"role": "user", "content": "sunao"},
            {"role": "assistant", "content": "Mast mood hai. Par baat chalti rahegi kya?"},
            {"role": "user", "content": "aur?"},
            {"role": "assistant", "content": "Bolo naya topic. Ready for the next one?"},
        ]
        note = build_anti_repetition_note(hist)
        self.assertIn("banned openers this turn", note.lower())
        self.assertIn("banned closers this turn", note.lower())
        self.assertIn("Mast mood", note)
        self.assertIn("Par baat chalti rahegi kya?", note)
        self.assertIn("Ready for the next one?", note)

        prompt = build_system_prompt(self.cfg)
        self.assertIn("anime avatar", prompt.lower())
        self.assertIn("no hands", prompt.lower())
        self.assertIn("isn't animated yet", prompt.lower())
        self.assertIn("anime avatar", _NEW_ARIA_PERSONA.lower())
        self.assertIn("isn't animated yet", _NEW_ARIA_PERSONA.lower())

    def test_edge_timeout_formats_classname_omits_zero_pitch_and_en_default(self) -> None:
        import asyncio
        import types
        from assistant.voice.providers import edge_provider as ep
        from assistant.voice.tts import TTSError

        self.assertEqual(ep._TIMEOUT_S, 15.0)

        class _PitchSpy:
            def __init__(self, text, voice="", rate="", pitch=None):
                self.got_pitch = pitch

        fake_pitch = types.SimpleNamespace(Communicate=_PitchSpy)
        c0 = ep._build_communicate(fake_pitch, "hi", "v", "+4%", None, pitch="+0Hz")
        c2 = ep._build_communicate(fake_pitch, "hi", "v", "+4%", None, pitch="+2Hz")
        self.assertIsNone(c0.got_pitch)
        self.assertEqual(c2.got_pitch, "+2Hz")

        with patch.dict(sys.modules, {"edge_tts": fake_pitch}), \
             patch.object(ep, "_run_on_edge_loop", side_effect=asyncio.TimeoutError()), \
             patch.object(ep, "close_edge_loop"):
            with self.assertRaises(TTSError) as ctx:
                ep._fetch_mp3_with_timings("hello", "en-IN-NeerjaNeural", "+4%")
        self.assertIn("TimeoutError:", str(ctx.exception))

        # English-first default in Config and companion.json
        self.assertEqual(Config(workspace_root=REPO_ROOT).ui_language, "en")
        repo_json = json.loads((REPO_ROOT / "companion.json").read_text(encoding="utf-8"))
        self.assertEqual(repo_json["ui"]["language"], "en")


if __name__ == "__main__":
    unittest.main()
