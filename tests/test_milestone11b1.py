"""Offline unit tests for Milestone 11B-1 (skeletal motion, self-tuning fillers, STT vocab bias)."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.memory.store import MemoryStore  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server, infer_expression  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.voice.fillers import (  # noqa: E402
    DEFAULT_BUCKET_LATENCY_MS,
    classify_filler_bucket,
    filler_cache_path,
    get_cached_duration_ms,
    pick_tuned_filler,
    record_filler_outcome,
)
from assistant.voice.stt import transcribe_wav  # noqa: E402


class Milestone11B1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "companion.json").write_text(
            json.dumps({"persona": {"name": "Aria"}, "voice": {"provider": "edge", "model": "en-IN-NeerjaNeural"}}),
            encoding="utf-8",
        )
        self.cfg = Config(workspace_root=self.root)
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir = self.cfg.data_dir / "voice_cache" / "fillers"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_filler_telemetry_ema_and_duration_matching(self) -> None:
        store = MemoryStore(self.cfg.memory_db_path)
        try:
            # Verify bucket classification
            self.assertEqual(classify_filler_bucket("hi there"), "short_query")
            self.assertEqual(classify_filler_bucket("tell me about your day today"), "medium_query")
            self.assertEqual(classify_filler_bucket("explain backpropagation", think=True), "complex_query")
            self.assertEqual(classify_filler_bucket("anything", wav_duration_s=5.0), "complex_query")
            self.assertEqual(classify_filler_bucket("anything", wav_duration_s=2.8), "medium_query")

            # Seed exact-byte PCM durations for 3 EN non-bridge fillers
            en_rows = [r for r in store.list_fillers(entity_id="aria", lang="en") if r["length_tier"] != "bridge"]
            self.assertGreaterEqual(len(en_rows), 4)
            # 48000 bytes == 1000ms at 24kHz mono s16le
            durations = {en_rows[0]["id"]: 900, en_rows[1]["id"]: 2200, en_rows[2]["id"]: 3500}
            for r in en_rows[:3]:
                p = filler_cache_path("en-IN-NeerjaNeural", r["text"], self.cache_dir)
                p.write_bytes(b"\x01\x00" * (durations[r["id"]] * 24))  # 2 bytes * 24 samples/ms = 48 B/ms
                self.assertEqual(get_cached_duration_ms(p), durations[r["id"]])

            # Positive gap_ms drives EMA upward
            base_ema = DEFAULT_BUCKET_LATENCY_MS["medium_query"]
            ema = base_ema
            for _ in range(4):
                row = record_filler_outcome(store, "medium_query", ema, gap_ms=1400, overrun_ms=0)
                ema = row["ema_latency_ms"]
            self.assertGreater(ema, base_ema + 400)
            self.assertEqual(row["samples"], 4)

            # Target = ema * 0.78 -> large (~3500ms) should win over 900ms; uncached rows ignored
            picked_long = pick_tuned_filler(
                store, "aria", "medium_query", "en", "", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir
            )
            self.assertIsNotNone(picked_long)
            self.assertEqual(picked_long["id"], en_rows[2]["id"])

            # Repeated overrun_ms drives EMA downward toward 900ms filler
            prev_ema = ema
            for _ in range(8):
                row = record_filler_outcome(store, "medium_query", 1100, gap_ms=0, overrun_ms=900)
                ema = row["ema_latency_ms"]
            self.assertLess(ema, prev_ema)
            picked_short = pick_tuned_filler(
                store, "aria", "medium_query", "en", "", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir
            )
            self.assertIsNotNone(picked_short)
            self.assertEqual(picked_short["id"], en_rows[0]["id"])

            # Avoids repeating last 3 IDs (all 3 cached blocked -> None)
            self.assertIsNone(
                pick_tuned_filler(
                    store, "aria", "medium_query", "en", "", list(durations.keys()),
                    voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir,
                )
            )
        finally:
            store.close()

    def test_stt_vocab_prompt_forwarding_and_legacy_mock_safety(self) -> None:
        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0)
        try:
            prompt = srv.bridge._build_stt_vocab_prompt("en")
            for term in ("Aria", "backpropagation", "PyTorch", "Fedora", "Konsole", "Ollama", "Home", "Garden"):
                self.assertIn(term, prompt)
        finally:
            srv.server_close()

        wav = self.root / "sample.wav"
        wav.write_bytes(b"RIFF" + b"\x00" * 40)

        captured: dict = {}
        class _ModernModel:
            def transcribe(self, _path, language=None, vad_filter=True, beam_size=1, initial_prompt=None,
                           condition_on_previous_text=False, repetition_penalty=1.15, no_repeat_ngram_size=2):
                captured["initial_prompt"] = initial_prompt
                return ([SimpleNamespace(text="backpropagation test")], SimpleNamespace(language="en"))

        with patch("assistant.voice.stt._load_model", return_value=_ModernModel()):
            tx, det = transcribe_wav(wav, language="en", initial_prompt=prompt)
        self.assertEqual(tx, "backpropagation test")
        self.assertEqual(det, "en")
        self.assertIn("backpropagation", captured["initial_prompt"])

        # Legacy mock that rejects initial_prompt must still succeed without TypeError.
        class _LegacyModel:
            def transcribe(self, _path, language=None, vad_filter=True, beam_size=1):
                return ([SimpleNamespace(text="hello legacy")], SimpleNamespace(language="en"))

        with patch("assistant.voice.stt._load_model", return_value=_LegacyModel()):
            tx, det = transcribe_wav(wav, language="en", initial_prompt=prompt)
        self.assertEqual(tx, "hello legacy")
        self.assertEqual(det, "en")

    def test_vrm_motion_and_stage_static_integrity(self) -> None:
        motion_path = STATIC_DIR / "vrm_motion.js"
        stage_path = STATIC_DIR / "vrm_stage.js"
        self.assertTrue(motion_path.is_file())
        motion = motion_path.read_text(encoding="utf-8")
        stage = stage_path.read_text(encoding="utf-8")
        url_re = re.compile(r"https?://", re.IGNORECASE)
        self.assertIsNone(url_re.search(motion))
        self.assertIsNone(url_re.search(stage))

        # Local relative import resolved
        self.assertIn('from "./vrm_motion.js"', stage)
        # Line count budget <= 220 lines
        self.assertLessEqual(len(motion.splitlines()), 220)
        # Downward arm rotation signs preserved (left -Z, right +Z) & Y-only elbow flex (X=Z=0)
        self.assertIn("lArmZ = -(base.armDrop", motion)
        self.assertIn("rArmZ = base.armDrop", motion)
        self.assertIn("clamp(lArmZ, -1.28, -1.12)", motion)
        self.assertIn("clamp(rArmZ, 1.12, 1.28)", motion)
        self.assertIn("const lLowX = 0, lLowY = clamp(-lElbow, -0.55, -0.06), lLowZ = 0;", motion)
        self.assertIn("const rLowX = 0, rLowY = clamp(rElbow, 0.06, 0.55), rLowZ = 0;", motion)
        self.assertNotIn("rLowX = -1.32", motion)
        self.assertNotIn("rLowZ = 1.05", motion)
        self.assertIn("triggerReaction", motion)
        self.assertIn("triggerReaction", stage)
        # All interaction states, postures, walk cycle, and .vrma clip hook present
        for token in ('"idle"', '"listening"', '"thinking"', '"speaking"', '"greeting"', '"walk"', "registerClip", "hasCustomClip"):
            self.assertIn(token, motion)
        # Scene-neutral fallback description cleaned up
        self.assertNotIn("overlooking the hills", (REPO_ROOT / "companion.json").read_text(encoding="utf-8"))
        self.assertNotIn("overlooking the hills", (REPO_ROOT / "src" / "assistant" / "config.py").read_text(encoding="utf-8"))

    def test_speak_it_repeat_and_typed_chat_text_only(self) -> None:
        import threading, urllib.request
        from assistant.models.ollama_client import OllamaResult as _OR

        # UI clutter removed: no Speak pill or closeup ◎ button
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("Speak: Off", html)
        self.assertNotIn("speak-toggle-btn", html)
        self.assertNotIn("focus-cam-btn", html)

        llm_calls = []
        tts_calls = []
        class _CountingLLM:
            def chat_stream(self, _msgs, think=False, on_token=None, on_thinking=None):
                llm_calls.append("gen")
                txt = "Haha, nice try! Ready for the answer?"
                if on_token: on_token(txt)
                return _OR(ok=True, content=txt)
            def chat(self, _msgs, **_kw):
                return _OR(ok=False, error="mock-fallback")

        def _fake_edge_stream(reply, _cfg, stop_check=None, on_audio_start=None, on_mouth=None):
            tts_calls.append(reply)
            if on_audio_start:
                on_audio_start({"duration_ms": 400, "cues": []})
            if on_mouth:
                on_mouth(0.65)
                on_mouth(0.0)
            return 5.0, []

        def _parse_sse(raw: bytes) -> list[tuple[str, dict]]:
            out = []
            for blk in raw.decode("utf-8", errors="replace").split("\n\n"):
                ev, data = "message", ""
                for line in blk.splitlines():
                    if line.startswith("event:"): ev = line[6:].strip()
                    elif line.startswith("data:"): data += line[5:].strip()
                if data: out.append((ev, json.loads(data)))
            return out

        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0, client=_CountingLLM())
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        hdrs = {"Content-Type": "application/json", "X-Companion-Token": srv.bridge.token}
        try:
            with patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", side_effect=_fake_edge_stream):
                # 1) Typed chat ("Hello", "explain only neural networks") is text-only — NO TTS!
                for typed in ("Hello", "explain only neural networks"):
                    req = urllib.request.Request(f"{base}/api/chat", data=json.dumps({"message": typed, "think_mode": "off"}).encode(), headers=hdrs, method="POST")
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        evs = _parse_sse(resp.read())
                    names = [e for e, _ in evs]
                    self.assertNotIn("audio_start", names)
                    self.assertIn("expression", names)
                self.assertEqual(tts_calls, [], "Typed chat must NOT auto-speak")
                self.assertEqual(len(llm_calls), 2)

                # 2) Camera intents ("Come close" capitalized, "paas aao", "go back") emit camera + locked
                for phrase, expect, locked in (("Come close", "closeup", True), ("paas aao", "closeup", True), ("go back", "room", False)):
                    req = urllib.request.Request(f"{base}/api/chat", data=json.dumps({"message": phrase, "think_mode": "off"}).encode(), headers=hdrs, method="POST")
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        cevs = _parse_sse(resp.read())
                    cams = [d for e, d in cevs if e == "camera"]
                    self.assertTrue(cams, f"No camera event for {phrase!r}")
                    self.assertEqual(cams[0]["mode"], expect)
                    self.assertEqual(cams[0]["locked"], locked)
                self.assertEqual(len(llm_calls), 2, "Camera intents must NOT fall through to LLM")

                # 3) Typo "speak agian" & "speak it" skip trivial camera ack ("Right here...") and speak the substantive reply!
                for phrase in ("speak agian", "speak it"):
                    req = urllib.request.Request(f"{base}/api/chat", data=json.dumps({"message": phrase, "think_mode": "off"}).encode(), headers=hdrs, method="POST")
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        evs2 = _parse_sse(resp.read())
                    names2 = [e for e, _ in evs2]
                    self.assertIn("audio_start", names2)
                    self.assertIn("mouth", names2)
                    self.assertIn("audio_end", names2)
                    toks = [d for e, d in evs2 if e == "token"]
                    self.assertTrue(toks and toks[0].get("replay") is True)
                self.assertEqual(len(llm_calls), 2, "Repeat speak must NOT call LLM again")
                self.assertEqual(len(tts_calls), 2)
                self.assertIn("nice try", tts_calls[0])
                self.assertIn("nice try", tts_calls[1])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_fillers_default_off_broken_pipe_and_persona_banter(self) -> None:
        from unittest.mock import MagicMock
        from assistant.cli import build_system_prompt
        from assistant.voice.audio import register_playback_proc, stop_active_playback

        # thinking_fillers defaults to False in code & repo companion.json (independent of user data/companion.json)
        self.assertFalse(self.cfg.voice_thinking_fillers)
        repo_cfg = json.loads((REPO_ROOT / "companion.json").read_text(encoding="utf-8"))
        self.assertFalse(repo_cfg.get("voice", {}).get("thinking_fillers", True))

        # stop_active_playback suppresses BrokenPipeError cleanly
        bad_proc = MagicMock()
        bad_proc.stdin.close.side_effect = BrokenPipeError("broken pipe")
        bad_proc.poll.return_value = None
        bad_proc.terminate.side_effect = BrokenPipeError("broken pipe")
        register_playback_proc(bad_proc)
        self.assertGreaterEqual(stop_active_playback(), 1)

        # Persona prompt bans robotic support phrases and includes few-shot banter examples
        prompt = build_system_prompt(Config(workspace_root=REPO_ROOT))
        for banned in ("Got it", "How would you like to proceed?", "Let me know if you need anything", "Sounds good!", "Take care"):
            self.assertIn(banned, prompt)
        self.assertIn("Finally yaad aa gayi meri?", prompt)
        self.assertIn("Chalo bhaago", prompt)
        for extra_ban in ("How can I help you?", "What's on your mind?", "I'm here for you"):
            self.assertIn(extra_ban, prompt)

    def test_composable_camera_and_speak_directives(self) -> None:
        import threading, urllib.request
        from assistant.models.ollama_client import OllamaResult as _OR
        from assistant.ui.server import parse_turn_directives

        # Unit check directive parser
        d1 = parse_turn_directives("Come close and explain neural networks")
        self.assertEqual(d1["camera"], "closeup")
        self.assertIsNone(d1["speak_mode"])
        self.assertEqual(d1["remaining_text"].lower(), "explain neural networks")

        d2 = parse_turn_directives("Come close and explain neural networks and speak it")
        self.assertEqual(d2["camera"], "closeup")
        self.assertEqual(d2["speak_mode"], "speak_reply")
        self.assertEqual(d2["remaining_text"].lower(), "explain neural networks")

        d3 = parse_turn_directives("speak only leo")
        self.assertEqual(d3["speak_mode"], "say_exact")
        self.assertEqual(d3["speak_text"], "Leo")

        d4 = parse_turn_directives("say like hey leo")
        self.assertEqual(d4["speak_mode"], "say_exact")
        self.assertEqual(d4["speak_text"].lower(), "hey leo")

        llm_prompts = []
        tts_calls = []
        class _SpyLLM:
            def chat_stream(self, msgs, think=False, on_token=None, on_thinking=None):
                llm_prompts.append(msgs[-1]["content"])
                txt = "Neural networks learn patterns using layers of weighted connections."
                if on_token: on_token(txt)
                return _OR(ok=True, content=txt)
            def chat(self, _msgs, **_kw):
                return _OR(ok=False, error="mock-fallback")

        def _fake_edge(reply, _cfg, stop_check=None, on_audio_start=None, on_mouth=None):
            tts_calls.append(reply)
            if on_audio_start: on_audio_start({"duration_ms": 300, "cues": []})
            if on_mouth: on_mouth(0.5); on_mouth(0.0)
            return 5.0, []

        def _parse_sse(raw: bytes) -> list[tuple[str, dict]]:
            out = []
            for blk in raw.decode("utf-8", errors="replace").split("\n\n"):
                ev, data = "message", ""
                for line in blk.splitlines():
                    if line.startswith("event:"): ev = line[6:].strip()
                    elif line.startswith("data:"): data += line[5:].strip()
                if data: out.append((ev, json.loads(data)))
            return out

        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0, client=_SpyLLM())
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        hdrs = {"Content-Type": "application/json", "X-Companion-Token": srv.bridge.token}
        try:
            with patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", side_effect=_fake_edge):
                def _post(msg: str) -> list[tuple[str, dict]]:
                    req = urllib.request.Request(f"{base}/api/chat", data=json.dumps({"message": msg, "think_mode": "off"}).encode(), headers=hdrs, method="POST")
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return _parse_sse(resp.read())

                # (a) "Come close and explain neural networks" -> zooms AND answers via LLM (no TTS)
                evs = _post("Come close and explain neural networks")
                self.assertEqual([d for e, d in evs if e == "camera"][0]["mode"], "closeup")
                self.assertNotIn("audio_start", [e for e, _ in evs])
                self.assertEqual(len(llm_prompts), 1)
                self.assertIn("explain neural networks", llm_prompts[0].lower())
                self.assertNotIn("come close", llm_prompts[0].lower())

                # (b) Pure "Come close" -> zooms without TTS; "speak only leo" & "say like hey leo" -> exact TTS
                evs_cam = _post("Come close")
                self.assertEqual([d for e, d in evs_cam if e == "camera"][0]["mode"], "closeup")
                self.assertNotIn("audio_start", [e for e, _ in evs_cam])
                self.assertEqual(tts_calls, [])

                evs_leo = _post("speak only leo")
                names_leo = [e for e, _ in evs_leo]
                self.assertIn("audio_start", names_leo)
                self.assertIn("mouth", names_leo)
                self.assertIn("audio_end", names_leo)
                self.assertEqual(tts_calls[-1], "Leo")

                evs_hey = _post("say like hey leo")
                names_hey = [e for e, _ in evs_hey]
                self.assertIn("audio_start", names_hey)
                self.assertIn("mouth", names_hey)
                self.assertIn("audio_end", names_hey)
                self.assertEqual(tts_calls[-1], "Hey Leo")

                # (c) "Come close and explain neural networks and speak it" -> zoom + LLM + TTS
                evs_all = _post("Come close and explain neural networks and speak it")
                names_all = [e for e, _ in evs_all]
                self.assertEqual([d for e, d in evs_all if e == "camera"][0]["mode"], "closeup")
                self.assertIn("audio_start", names_all)
                self.assertIn("mouth", names_all)
                self.assertIn("audio_end", names_all)
                self.assertEqual(len(llm_prompts), 2)
                self.assertIn("explain neural networks", llm_prompts[1].lower())
                self.assertIn("Neural networks learn patterns", tts_calls[-1])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_infer_expression_and_vrm_camera_presets(self) -> None:
        self.assertEqual(infer_expression("Haha nice try, gotcha!"), "teasing_smirk")
        self.assertEqual(infer_expression("Here's how it works, step 1: check it?"), "curious_tilt")
        self.assertEqual(infer_expression("Koi baat nahi, take a break.", "I'm tired"), "warm_care")
        self.assertEqual(infer_expression("Whoa, amazing!"), "surprised")
        self.assertEqual(infer_expression("Hmm, ruko ek second"), "thinking")
        self.assertNotEqual(infer_expression("Sure."), "neutral")

        stage = (STATIC_DIR / "vrm_stage.js").read_text(encoding="utf-8")
        css = (STATIC_DIR / "layout.css").read_text(encoding="utf-8")
        self.assertIn("ROOM_CAM = { camZMul: 4.55", stage)
        self.assertIn("CLOSEUP_CAM = { camZMul: 0.90", stage)
        self.assertIn('happy: "joy", sad: "sorrow", relaxed: "fun"', stage)
        # Never auto-zoom to closeup on listening/speaking; natural away-from-camera gaze when idle
        self.assertNotIn('this._viewMode = "closeup"', stage)
        self.assertIn("ACTIVITY_GAZE", stage)
        self.assertIn('data-view="closeup"] .anchor-markers', css)
        self.assertIsNone(re.search(r"https?://", stage, re.IGNORECASE))

    def test_turn_envelope_streaming_parser_and_server_integration(self) -> None:
        import threading, urllib.request
        from assistant.models.ollama_client import OllamaResult as _OR
        from assistant.ui.envelope import StreamingEnvelopeParser, TURN_ENVELOPE_SCHEMA, strip_expression_tags

        # (a) Chunked JSON envelope streams metadata before reply deltas + escapes decoded cleanly
        metas, deltas = [], []
        p = StreamingEnvelopeParser(on_meta=metas.append, on_delta=deltas.append)
        raw_json = (
            '{"expression":"curious_tilt","camera":"closeup","move_place":"","move_anchor":"bed",'
            '"speak":true,"repeat_last":false,"reply":"A tuple is \\"immutable\\" — nice [expr:soft_smile] try!"}'
        )
        for i in range(0, len(raw_json), 9):
            p.feed(raw_json[i : i + 9])
        out = p.finish()
        self.assertEqual(len(metas), 1)
        self.assertEqual(metas[0]["expression"], "curious_tilt")
        self.assertEqual(metas[0]["camera"], "closeup")
        self.assertEqual(metas[0]["move_anchor"], "bed")
        self.assertTrue(metas[0]["speak"])
        self.assertFalse(metas[0]["repeat_last"])
        self.assertGreaterEqual(len(deltas), 2, "Reply should stream incrementally across chunks")
        self.assertEqual(out["reply"], 'A tuple is "immutable" — nice try!')
        self.assertNotIn("[expr:", out["reply"])

        # Plain-text fallback strips mid-sentence [expr:soft_smile] tags
        p_plain = StreamingEnvelopeParser()
        p_plain.feed("Hey Leo [expr:soft_smile] welcome back!")
        out_plain = p_plain.finish()
        self.assertEqual(out_plain["mode"], "plain")
        self.assertEqual(out_plain["reply"], "Hey Leo welcome back!")
        self.assertEqual(strip_expression_tags("Hi [expr:warm_care] there"), "Hi there")

        # (b) 2-Brain Split: Micro-Intent Router + Unconstrained main chat LLM (NO format=TURN_ENVELOPE_SCHEMA!)
        from assistant.ui.intent_router import INTENT_SCHEMA, route_turn_intent

        router_calls = []
        stream_kwargs = []
        stream_prompts = []
        tts_calls = []
        intent_replies = [
            json.dumps({"speak_mode": "speak_reply", "say_text": "", "camera": "room", "move_place": "", "move_anchor": "", "clean_prompt": "explain list"}),
            json.dumps({"speak_mode": "none", "say_text": "", "camera": "keep", "move_place": "", "move_anchor": "", "clean_prompt": "hi"}),
        ]
        chat_replies = [
            "[expr:curious_tilt] A list is ordered and mutable.",
            "Hey, quiet text reply.",
        ]

        class _TwoBrainLLM:
            def chat(self, msgs, think=False, format=None, temperature=None, num_predict=None, timeout_s=None):
                router_calls.append({"think": think, "format": format, "temperature": temperature, "num_predict": num_predict, "timeout_s": timeout_s, "user": msgs[-1]["content"]})
                return _OR(ok=True, content=intent_replies.pop(0))
            def chat_stream(self, msgs, think=False, on_token=None, on_thinking=None, format=None):
                stream_kwargs.append({"format": format, "think": think})
                stream_prompts.append(msgs[-1]["content"])
                txt = chat_replies.pop(0)
                if on_token:
                    on_token(txt)
                return _OR(ok=True, content=txt)

        # (a2) Direct unit check on route_turn_intent validation & hallucination dropping
        unit_llm_calls = []
        class _UnitRouter:
            def chat(self, msgs, think=False, format=None, temperature=None, num_predict=None, timeout_s=None):
                unit_llm_calls.append({"think": think, "format": format, "temperature": temperature})
                return _OR(ok=True, content=json.dumps({
                    "speak_mode": "speak_reply", "say_text": "", "camera": "keep",
                    "move_place": "mars_hallucinated", "move_anchor": "desk", "clean_prompt": "explain tuple",
                }))
        routed = route_turn_intent(_UnitRouter(), "explain tuple with voice", [{"id": "home", "anchors": [{"id": "desk"}]}], [{"id": "desk"}])
        self.assertEqual(unit_llm_calls[0], {"think": False, "format": "json", "temperature": 0.0})
        self.assertEqual(routed["speak_mode"], "speak_reply")
        self.assertEqual(routed["move_place"], "")  # Hallucinated place dropped
        self.assertEqual(routed["move_anchor"], "desk")
        self.assertEqual(routed["clean_prompt"], "explain tuple")

        def _fake_edge(reply, _cfg, stop_check=None, on_audio_start=None, on_mouth=None):
            tts_calls.append(reply)
            if on_audio_start: on_audio_start({"duration_ms": 250, "cues": []})
            if on_mouth: on_mouth(0.6); on_mouth(0.0)
            return 5.0, []

        def _parse_sse(raw: bytes) -> list[tuple[str, dict]]:
            evs = []
            for blk in raw.decode("utf-8", errors="replace").split("\n\n"):
                ev, data = "message", ""
                for line in blk.splitlines():
                    if line.startswith("event:"): ev = line[6:].strip()
                    elif line.startswith("data:"): data += line[5:].strip()
                if data: evs.append((ev, json.loads(data)))
            return evs

        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0, client=_TwoBrainLLM())
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        hdrs = {"Content-Type": "application/json", "X-Companion-Token": srv.bridge.token}
        try:
            with patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", side_effect=_fake_edge):
                # (b) "go back and explain list with voice" -> router runs, camera=room, main chat unconstrained, TTS runs!
                req = urllib.request.Request(f"{base}/api/chat", data=json.dumps({"message": "go back and explain list with voice", "think_mode": "off"}).encode(), headers=hdrs, method="POST")
                with urllib.request.urlopen(req, timeout=5) as resp:
                    evs1 = _parse_sse(resp.read())
                names1 = [e for e, _ in evs1]
                self.assertEqual([d for e, d in evs1 if e == "camera"][0]["mode"], "room")
                self.assertEqual([d for e, d in evs1 if e == "expression"][0]["name"], "curious_tilt")
                self.assertIn("audio_start", names1)
                self.assertIn("mouth", names1)
                self.assertIn("audio_end", names1)
                self.assertEqual(tts_calls, ["A list is ordered and mutable."])
                self.assertIsNone(stream_kwargs[0]["format"], "Main chat LLM must NOT receive TURN_ENVELOPE_SCHEMA")
                self.assertIn("explain list", stream_prompts[0])
                self.assertEqual(router_calls[0]["format"], "json")
                self.assertFalse(router_calls[0]["think"])
                self.assertEqual(router_calls[0]["temperature"], 0.0)

                # (c) Normal typed chat (speak_mode=none) streams silently with zero TTS
                req2 = urllib.request.Request(f"{base}/api/chat", data=json.dumps({"message": "hi", "think_mode": "off"}).encode(), headers=hdrs, method="POST")
                with urllib.request.urlopen(req2, timeout=5) as resp:
                    evs2 = _parse_sse(resp.read())
                names2 = [e for e, _ in evs2]
                self.assertNotIn("audio_start", names2)
                self.assertEqual("".join(d.get("text", "") for e, d in evs2 if e == "token"), "Hey, quiet text reply.")
                self.assertEqual(len(tts_calls), 1)
                self.assertIsNone(stream_kwargs[1]["format"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_router_timeout_edge_retry_politeness_and_quotes(self) -> None:
        from assistant.cli import build_system_prompt, should_think
        from assistant.models.ollama_client import OllamaClient, OllamaResult as _OR
        from assistant.ui.intent_router import route_turn_intent
        from assistant.voice.providers import edge_provider

        # (a) think=False is TOP-LEVEL in Ollama payload (never inside options) & num_ctx preserved
        cli = OllamaClient(endpoint="http://127.0.0.1:11434", model="qwen3.5:4b", num_ctx=4096, num_predict=512)
        p = cli._build_payload([{"role": "user", "content": "hi"}], "qwen3.5:4b", stream=False, think=False, response_format="json", temperature=0.0, num_predict=80)
        self.assertIs(p["think"], False)
        self.assertNotIn("think", p["options"])
        self.assertEqual(p["options"]["num_ctx"], 4096)
        self.assertEqual(p["options"]["num_predict"], 80)
        self.assertEqual(p["format"], "json")
        # Short casual "auto" prompts skip thinking; deep cues keep thinking
        self.assertFalse(should_think("why is the sky blue?", "auto"))
        self.assertTrue(should_think("debug this traceback", "auto"))

        # (b) edge_provider retries once with a fresh connector before failing/falling back
        calls = {"run": 0, "reset": 0}
        def _flaky_run(_coro, timeout_s=10.0):
            calls["run"] += 1
            if calls["run"] == 1:
                raise RuntimeError("transient disconnect")
            return b"FAKE_MP3_BYTES", [{"start_ms": 0, "end_ms": 100, "w": "Hi"}]
        def _fake_reset():
            calls["reset"] += 1
        with patch.object(edge_provider, "_run_on_edge_loop", side_effect=_flaky_run), \
             patch.object(edge_provider, "close_edge_loop", side_effect=_fake_reset), \
             patch.dict("sys.modules", {"edge_tts": SimpleNamespace(Communicate=object)}):
            mp3, timings = edge_provider._fetch_mp3_with_timings("Hi", "en-IN-NeerjaNeural", "+4%")
        self.assertEqual(mp3, b"FAKE_MP3_BYTES")
        self.assertEqual(len(timings), 1)
        self.assertEqual(calls["run"], 2)
        self.assertEqual(calls["reset"], 1)

        # (c) Aria persona enforces feminine Hinglish verbs + polite tum, no verbatim bed-parroting trap
        prompt = build_system_prompt(Config(workspace_root=REPO_ROOT))
        for must_have in ("baithi hoon", "sun rahi hoon", "karti hoon", "batati hoon", "tum", "NEVER rude"):
            self.assertIn(must_have, prompt)
        self.assertNotIn("User: Go to your bed ->", prompt)

        # (d) Outer quotation marks stripped cleanly before routing
        seen_user = []
        class _QuoteSpy:
            def chat(self, msgs, think=False, format=None, temperature=None, num_predict=None, timeout_s=None):
                seen_user.append(msgs[-1]["content"])
                return _OR(ok=True, content=json.dumps({
                    "speak_mode": "speak_reply", "say_text": "", "camera": "keep",
                    "move_place": "", "move_anchor": "", "clean_prompt": "explain tuple",
                }))
        out = route_turn_intent(_QuoteSpy(), '"explain tuple with voice"', [{"id": "home"}], [{"id": "desk"}])
        self.assertEqual(seen_user, ["explain tuple with voice"])
        self.assertEqual(out["speak_mode"], "speak_reply")

    def test_cue_gate_zero_ms_and_sparse_json_decoding(self) -> None:
        from assistant.models.ollama_client import OllamaResult as _OR
        from assistant.ui.intent_router import route_turn_intent

        places = [{"id": "home", "anchors": [{"id": "bed"}, {"id": "desk"}]}]
        anchors = places[0]["anchors"]

        # (a) 0 ms cue gate skips ollama.chat completely on plain chat
        called = []
        class _NeverCall:
            def chat(self, *_a, **_kw):
                called.append(True)
                raise AssertionError("Cue gate should have skipped LLM call")
        noop = route_turn_intent(_NeverCall(), "explain neural networks", places, anchors)
        self.assertEqual(called, [])
        self.assertEqual(noop["speak_mode"], "none")
        self.assertEqual(noop["camera"], "keep")
        self.assertEqual(noop["clean_prompt"], "explain neural networks")

        # (b) Sparse JSON cases decode accurately with num_predict <= 32
        cases = [
            ("bolna mat, python samjha", '{}', {"speak_mode": "none", "camera": "keep", "move_anchor": "", "clean_prompt": "bolna mat, python samjha"}),
            ("explain tuple with voice", '{"s":"r"}', {"speak_mode": "speak_reply", "camera": "keep", "clean_prompt": "explain tuple with voice"}),
            ("go back and explain list with voice", '{"s":"r","c":"out"}', {"speak_mode": "speak_reply", "camera": "room", "clean_prompt": "go back and explain list with voice"}),
            ("come close and say leo", '{"s":"q","q":"Leo","c":"in","only":true}', {"speak_mode": "say_exact", "say_text": "Leo", "camera": "closeup", "clean_prompt": ""}),
            ("speak agian", '{"s":"p","only":true}', {"speak_mode": "repeat_last", "camera": "keep", "clean_prompt": ""}),
            ("go back to bed and explain sets", '{"c":"out","an":"bed"}', {"speak_mode": "none", "camera": "room", "move_anchor": "bed", "clean_prompt": "go back to bed and explain sets"}),
        ]
        for text, raw_json, expected in cases:
            seen_kw = {}
            class _SparseLLM:
                def chat(self, _msgs, think=False, format=None, temperature=None, num_predict=None, timeout_s=None):
                    seen_kw.update({"think": think, "format": format, "temperature": temperature, "num_predict": num_predict, "timeout_s": timeout_s})
                    return _OR(ok=True, content=raw_json)
            got = route_turn_intent(_SparseLLM(), text, places, anchors)
            self.assertLessEqual(seen_kw.get("num_predict", 999), 32)
            self.assertIs(seen_kw.get("think"), False)
            for k, v in expected.items():
                self.assertEqual(got[k], v, f"Mismatch on {text!r} key {k}: {got}")


if __name__ == "__main__":
    unittest.main()
