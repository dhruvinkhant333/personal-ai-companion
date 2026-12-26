"""Offline unit tests for Milestone 12A (Portrait Focus Stage, Vibe Engine, Emotion Voice Prosody)."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.entities.registry import EntityRegistry, _NEW_ARIA_PERSONA, _PREV_ARIA_PERSONA  # noqa: E402
from assistant.life.vibe import analyze_turn_vibe, format_vibe_note  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402
from assistant.voice.providers.edge_provider import (  # noqa: E402
    EdgeTTSProvider,
    PROSODY_MAP,
    prosody_for_expression,
)


class Milestone12ATests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "companion.json").write_text(
            json.dumps({
                "persona": {"name": "Aria"},
                "voice": {"provider": "edge", "model": "en-IN-NeerjaNeural", "rate": "+4%"},
                "ui": {"theme": "midnight", "layout": "split", "presence": "orb", "stage_mode": "portrait"},
            }),
            encoding="utf-8",
        )
        self.cfg = Config(workspace_root=self.root)
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.srv.server_address[:2]
        self.base = f"http://{host}:{port}"
        self.token = self.srv.bridge.token

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, bytes]:
        hdrs: dict[str, str] = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if token is not None:
            hdrs["X-Companion-Token"] = token
        req = urllib.request.Request(f"{self.base}{path}", data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_vibe_engine_classification_and_continuity(self) -> None:
        for txt in ("I'm so tired today", "yaar dimag kharab ho gaya", "thak gaya hoon bahut", "feeling stressed"):
            got = analyze_turn_vibe(txt, [], "night")
            self.assertEqual(got["vibe"], "warm_care", txt)
            self.assertEqual(got["prosody_style"], "warm_care", txt)
            self.assertIn("warm_care", format_vibe_note(got))

        for txt in ("hello", "kya kar rahi ho?", "bored hoon yaar", "haha nice try"):
            got = analyze_turn_vibe(txt, [], "evening")
            self.assertEqual(got["vibe"], "playful_tease", txt)
            self.assertEqual(got["expression_hint"], "teasing_smirk", txt)

        for txt in ("explain how gradient descent works", "getting a Python error in my code", "dict aur list mein farak samjhao"):
            got = analyze_turn_vibe(txt, [], "afternoon")
            self.assertEqual(got["vibe"], "focused_sharp", txt)
            self.assertEqual(got["prosody_style"], "focused", txt)

        # Open question gets curious_engaged
        open_q = analyze_turn_vibe("What do you think I should build next?", [], "night")
        self.assertEqual(open_q["vibe"], "curious_engaged")

        # Mood continuity: short ambiguous follow-up after stressed turn stays warm_care
        prev = [{"role": "user", "content": "I am exhausted and stressed"}, {"role": "assistant", "content": "Take a breather."}]
        follow = analyze_turn_vibe("yeah maybe later", prev, "night")
        self.assertEqual(follow["vibe"], "warm_care")

        # Legacy built-in persona auto-upgrades; custom user persona is untouched
        custom_dir = self.root / "custom_entities"
        (custom_dir / "entities" / "aria").mkdir(parents=True)
        (custom_dir / "entities" / "aria" / "entity.json").write_text(
            json.dumps({"id": "aria", "name": "Aria", "persona": _PREV_ARIA_PERSONA}), encoding="utf-8"
        )
        reg = EntityRegistry(custom_dir)
        self.assertEqual(reg.get("aria")["persona"], _NEW_ARIA_PERSONA)

        (custom_dir / "entities" / "aria" / "entity.json").write_text(
            json.dumps({"id": "aria", "name": "Aria", "persona": "my bespoke custom persona"}), encoding="utf-8"
        )
        reg2 = EntityRegistry(custom_dir)
        self.assertEqual(reg2.get("aria")["persona"], "my bespoke custom persona")

    def test_edge_prosody_map_and_signature_safe_pitch(self) -> None:
        self.assertEqual(PROSODY_MAP["happy"], ("+8%", "+3Hz"))
        self.assertEqual(PROSODY_MAP["teasing_smirk"], ("+6%", "+2Hz"))
        self.assertEqual(PROSODY_MAP["warm_care"], ("-2%", "-2Hz"))
        self.assertEqual(PROSODY_MAP["neutral"], ("+4%", "+0Hz"))
        self.assertNotEqual(prosody_for_expression("teasing_smirk"), prosody_for_expression("warm_care"))
        self.assertNotEqual(prosody_for_expression("happy"), prosody_for_expression("neutral"))

        seen: dict[str, str] = {}

        class _PitchComm:
            def __init__(self, text: str, voice: str, rate: str = "+0%", pitch: str = "+0Hz") -> None:
                seen["text"], seen["voice"], seen["rate"], seen["pitch"] = text, voice, rate, pitch

            async def stream(self):
                yield {"type": "audio", "data": b"ID3mp3"}

        fake_edge = types.ModuleType("edge_tts")
        fake_edge.Communicate = _PitchComm  # type: ignore[attr-defined]
        fake_proc = types.SimpleNamespace(stdout=b"\x01\x00" * 300, returncode=0)
        rate, pitch = prosody_for_expression("teasing_smirk")
        cfg_t = Config(workspace_root=self.root, voice_provider="edge", voice_model="en-IN-NeerjaNeural", voice_max_pause_ms=0)
        object.__setattr__(cfg_t, "voice_rate", rate)
        with (
            patch.dict(sys.modules, {"edge_tts": fake_edge}),
            patch("assistant.voice.providers.edge_provider.subprocess.run", return_value=fake_proc),
        ):
            EdgeTTSProvider().synthesize_pcm("Nice try", cfg_t, rate=rate, pitch=pitch)
        self.assertEqual(seen["rate"], "+6%")
        self.assertEqual(seen["pitch"], "+2Hz")

    def test_stage_mode_default_toggle_and_persistence(self) -> None:
        # Default portrait mode reported in /api/status, /api/world, /api/settings
        st_s, raw_s = self._req("GET", "/api/status")
        self.assertEqual(st_s, 200)
        self.assertEqual(json.loads(raw_s.decode("utf-8"))["ui"]["stage_mode"], "portrait")

        st_w, raw_w = self._req("GET", "/api/world")
        self.assertEqual(st_w, 200)
        w_data = json.loads(raw_w.decode("utf-8"))
        self.assertEqual(w_data["stage_mode"], "portrait")
        self.assertTrue(len(w_data["places"]) >= 1)

        # Reject missing CSRF token and invalid stage_mode values
        self.assertEqual(self._req("POST", "/api/settings", {"ui": {"stage_mode": "world"}})[0], 403)
        self.assertEqual(self._req("POST", "/api/settings", {"ui": {"stage_mode": "invalid"}}, token=self.token)[0], 400)

        # Toggle portrait -> world and confirm persistence in data/companion.json
        st_p, raw_p = self._req("POST", "/api/settings", {"ui": {"stage_mode": "world"}}, token=self.token)
        self.assertEqual(st_p, 200)
        body_p = json.loads(raw_p.decode("utf-8"))
        self.assertEqual(body_p["settings"]["ui"]["stage_mode"], "world")
        self.assertEqual(body_p["world"]["stage_mode"], "world")
        saved = json.loads((self.cfg.data_dir / "companion.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["ui"]["stage_mode"], "world")

        # Reloading Config picks up persisted stage_mode
        reloaded = Config(workspace_root=self.root)
        self.assertEqual(reloaded.ui_stage_mode, "world")

        # Toggle back to portrait
        st_p2, _r2 = self._req("POST", "/api/settings", {"ui": {"stage_mode": "portrait"}}, token=self.token)
        self.assertEqual(st_p2, 200)
        self.assertEqual(Config(workspace_root=self.root).ui_stage_mode, "portrait")

    def test_static_ui_audit_portrait_focus_and_no_external_urls(self) -> None:
        url_re = re.compile(r"https?://", re.IGNORECASE)
        pres = (STATIC_DIR / "presence.js").read_text(encoding="utf-8")
        stage = (STATIC_DIR / "vrm_stage.js").read_text(encoding="utf-8")
        motion = (STATIC_DIR / "vrm_motion.js").read_text(encoding="utf-8")
        settings = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        css = (STATIC_DIR / "layout.css").read_text(encoding="utf-8")

        for name, src in (
            ("presence.js", pres), ("vrm_stage.js", stage), ("vrm_motion.js", motion),
            ("settings.js", settings), ("index.html", html), ("layout.css", css),
        ):
            self.assertIsNone(url_re.search(src), f"External URL found in {name}")

        self.assertLessEqual(len(motion.splitlines()), 220)
        self.assertIn("_drawPortraitBackdrop", pres)
        self.assertIn('if (this._stageMode === "portrait")', pres)
        self.assertIn("PORTRAIT_CAM", stage)
        self.assertIn("this._camera.fov = 22", stage)
        self.assertIn("outlineWidthFactor = 0.0028", stage)
        self.assertIn('data-stage-mode="portrait"', html)
        self.assertIn('data-stage-mode="world"', html)
        self.assertIn("Portrait Focus", html)
        self.assertIn("Worlds (2D/3D)", html)
        self.assertIn("worlds-controls-wrap", html)
        self.assertIn("syncStageMode", settings)
        self.assertIn('data-stage-mode="portrait"] .anchor-markers', css)
        # English-first default pill active while Auto remains selectable
        self.assertIn('data-lang="auto"', html)
        self.assertIn('class="mini-seg active" data-lang="en">EN</button>', html)

    def test_auto_language_mirror_and_explicit_override(self) -> None:
        from assistant.ui.server import resolve_reply_language

        # Explicit request overrides manual EN/Hinglish pill for that turn
        self.assertEqual(resolve_reply_language("hinglish me sunao ab", "en"), "hinglish")
        self.assertEqual(resolve_reply_language("explain this in hindi please", "en"), "hinglish")
        self.assertEqual(resolve_reply_language("reply in english please", "hinglish"), "en")

        # Auto mirrors user message language automatically
        self.assertEqual(resolve_reply_language("yaar tum kya kar rahi ho", "auto"), "hinglish")
        self.assertEqual(resolve_reply_language("tum bolo me type karta hu", "auto"), "hinglish")
        self.assertEqual(resolve_reply_language("Explain how transformers work.", "auto"), "en")
        self.assertEqual(resolve_reply_language("Hello, busy thi kya", "auto", detected_stt_lang="hi"), "hinglish")

        # Manual pill still respected when no explicit override phrase
        self.assertEqual(resolve_reply_language("hello there", "hinglish"), "hinglish")
        self.assertEqual(resolve_reply_language("hello there", "en"), "en")

    def test_typed_voice_mode_toggle_and_persistence_in_session(self) -> None:
        from assistant.models.ollama_client import OllamaResult
        from assistant.ui.intent_router import detect_typed_voice_mode

        self.assertTrue(detect_typed_voice_mode("tum bolo me type karta hu"))
        self.assertTrue(detect_typed_voice_mode("Keep speaking while I type"))
        self.assertFalse(detect_typed_voice_mode("ab sirf text karo"))
        self.assertFalse(detect_typed_voice_mode("silent mode"))
        self.assertIsNone(detect_typed_voice_mode("Explain gradient descent"))

        class _FakeLLM:
            def chat(self, *_a, **_kw):
                return OllamaResult(ok=True, content="{}")

            def chat_stream(self, msgs, think=False, on_token=None, on_thinking=None):
                reply = "[expr:teasing_smirk] Achha, done — tum type karo, main bolti hoon."
                if on_token:
                    on_token(reply)
                return OllamaResult(ok=True, content=reply)

        self.srv.bridge._client_override = _FakeLLM()
        speak_calls: list[str] = []

        def _fake_speak(reply, *_a, **_kw):
            speak_calls.append(reply)

        with patch.object(self.srv.bridge, "_speak_reply_sse", side_effect=_fake_speak):
            # Enable typed voice mode via Hinglish phrase -> speaks immediately
            self.srv.bridge.run_chat("tum bolo me type karta hu", "off", lambda _e, _d: None, lang="auto")
            self.assertTrue(self.srv.bridge.typed_voice_mode)
            self.assertEqual(len(speak_calls), 1)

            # Next typed turn speaks automatically without needing "speak it"
            self.srv.bridge.run_chat("Explain gradient descent", "off", lambda _e, _d: None, lang="auto")
            self.assertEqual(len(speak_calls), 2)

            # Explicit negation suppresses speech for that single turn while keeping mode ON
            self.srv.bridge.run_chat("don't speak, just list steps", "off", lambda _e, _d: None, lang="auto")
            self.assertTrue(self.srv.bridge.typed_voice_mode)
            self.assertEqual(len(speak_calls), 2)

            # Disable via Hinglish phrase -> silent reply
            self.srv.bridge.run_chat("ab sirf text karo", "off", lambda _e, _d: None, lang="auto")
            self.assertFalse(self.srv.bridge.typed_voice_mode)
            self.assertEqual(len(speak_calls), 2)

            # New session resets typed_voice_mode cleanly
            self.srv.bridge.typed_voice_mode = True
            self.srv.bridge.new_session()
            self.assertFalse(self.srv.bridge.typed_voice_mode)

    def test_fillers_warm_and_pick_key_match_with_max_words(self) -> None:
        from assistant.memory.store import MemoryStore
        from assistant.voice.fillers import (
            filler_cache_path,
            pick_tuned_filler,
            read_cached_filler_pcm,
            warm_filler_cache_async,
        )

        cache_dir = self.cfg.data_dir / "voice_cache" / "fillers"
        db = MemoryStore(self.cfg.memory_db_path)
        try:
            # Seed a 5-word filler with closer duration and a 3-word filler
            rows = db.list_fillers(entity_id="aria", lang="hinglish", status="active", limit=50)
            self.assertTrue(rows)
            for r in rows:
                p = filler_cache_path("en-IN-NeerjaNeural", r["text"], cache_dir)
                p.parent.mkdir(parents=True, exist_ok=True)
                words = len(str(r["text"]).split())
                # Give >3-word filler closer duration to complex target (3276ms) to reproduce the old bug!
                dur_ms = 3100 if words > 3 else 2200
                p.write_bytes(b"\x01\x00" * (24 * dur_ms))

            # Warming reports all cached (no missing)
            self.assertIsNone(warm_filler_cache_async(rows, "en-IN-NeerjaNeural", rate="+4%", cache_dir=cache_dir))

            # With max_words=3, pick_tuned_filler MUST return a <=3-word cached filler with readable PCM
            picked = pick_tuned_filler(
                db, "aria", "complex_query", "hinglish", "explain neural networks", [],
                voice_id="en-IN-NeerjaNeural", cache_dir=cache_dir, provider="edge",
                tier_override="short", max_words=3,
            )
            self.assertIsNotNone(picked)
            self.assertLessEqual(len(str(picked["text"]).split()), 3)
            self.assertIsNotNone(read_cached_filler_pcm("en-IN-NeerjaNeural", str(picked["text"]), cache_dir=cache_dir))
        finally:
            db.close()

    def test_system_prompt_bans_therapist_and_butler_cliches(self) -> None:
        from assistant.cli import build_system_prompt

        prompt = build_system_prompt(self.cfg)
        for banned in (
            "Take a deep breath",
            "You're welcome to",
            "Sounds like you've been",
            "let your shoulders drop",
            "I'm listening",
            "How can I help?",
            "What's on your mind?",
        ):
            self.assertIn(banned, prompt)
        # Non-neutral expression hint on Hinglish casual banter for voice prosody modulation
        self.assertEqual(analyze_turn_vibe("tum bolo me type karta hu", [], "night")["expression_hint"], "teasing_smirk")

        # Quoted stock opener words must NOT remain in vibe.py or built-in Aria persona
        vibe_src = (REPO_ROOT / "src" / "assistant" / "life" / "vibe.py").read_text(encoding="utf-8")
        for stock in ('"Arre..."', '"Achha..."', '"Wait..."'):
            self.assertNotIn(stock, vibe_src)
            self.assertNotIn(stock, _NEW_ARIA_PERSONA)

    def test_anti_repetition_guard_and_repeat_penalty(self) -> None:
        from assistant.models.ollama_client import OllamaClient, OllamaResult
        from assistant.ui.server import build_anti_repetition_note

        hist = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "Arre yaar, bolo kya hua?"},
            {"role": "user", "content": "nothing much"},
            {"role": "assistant", "content": "Achha suno, chai pi lo."},
        ]
        note = build_anti_repetition_note(hist)
        self.assertIn("banned openers this turn", note.lower())
        self.assertIn("Arre yaar", note)
        self.assertIn("Achha suno", note)

        # OllamaClient includes repeat_penalty when supplied (chat_stream) and leaves chat() untouched
        cli = OllamaClient()
        p_stream = cli._build_payload([{"role": "user", "content": "hi"}], "qwen3.5:4b", stream=True, think=False, repeat_penalty=1.14)
        self.assertEqual(p_stream["options"]["repeat_penalty"], 1.14)
        p_router = cli._build_payload([{"role": "user", "content": "hi"}], "qwen3.5:4b", stream=False, think=False, temperature=0.0)
        self.assertNotIn("repeat_penalty", p_router["options"])

        # Server forwards repeat_penalty=1.14 to client.chat_stream and injects banned openers note
        captured: dict = {}

        class _CapLLM:
            def chat(self, *_a, **_kw):
                return OllamaResult(ok=True, content="{}")

            def chat_stream(self, msgs, think=False, on_token=None, on_thinking=None, repeat_penalty=None):
                captured["msgs"] = msgs
                captured["repeat_penalty"] = repeat_penalty
                if on_token:
                    on_token("Nice try — bolo ab?")
                return OllamaResult(ok=True, content="Nice try — bolo ab?")

        self.srv.bridge._client_override = _CapLLM()
        with patch.object(self.srv.bridge, "_speak_reply_sse"):
            self.srv.bridge.run_chat("Arre yaar, suno", "off", lambda _e, _d: None, lang="auto")
            self.assertEqual(captured["repeat_penalty"], 1.14)
            # Second turn sees previous assistant opener in banned-openers rule
            self.srv.bridge.run_chat("kya chal raha hai", "off", lambda _e, _d: None, lang="auto")
            sys_txt = captured["msgs"][0]["content"]
            self.assertIn("Nice try", sys_txt)
            self.assertIn("banned openers this turn", sys_txt.lower())

    def test_devanagari_triggers_hinglish_roman_and_typed_voice_mode(self) -> None:
        from assistant.models.ollama_client import OllamaResult
        from assistant.ui.intent_router import detect_typed_voice_mode
        from assistant.ui.server import resolve_reply_language

        deva_msg = "तुम बोलो मैं टाइप करता हूँ"
        self.assertEqual(resolve_reply_language(deva_msg, "auto"), "hinglish")
        self.assertTrue(detect_typed_voice_mode(deva_msg))
        self.assertFalse(detect_typed_voice_mode("अब सिर्फ टेक्स्ट करो"))

        captured: dict = {}

        class _FakeLLM:
            def chat(self, *_a, **_kw):
                return OllamaResult(ok=True, content="{}")

            def chat_stream(self, msgs, think=False, on_token=None, on_thinking=None, repeat_penalty=None):
                captured["msgs"] = msgs
                if on_token:
                    on_token("Done, tum type karo — main bolti hoon.")
                return OllamaResult(ok=True, content="Done, tum type karo — main bolti hoon.")

        self.srv.bridge._client_override = _FakeLLM()
        spoke: list[str] = []
        with patch.object(self.srv.bridge, "_speak_reply_sse", side_effect=lambda r, *_a, **_kw: spoke.append(r)):
            self.srv.bridge.run_chat(deva_msg, "off", lambda _e, _d: None, lang="auto")
        self.assertTrue(self.srv.bridge.typed_voice_mode)
        self.assertEqual(len(spoke), 1)
        lang_sys = captured["msgs"][-2]["content"]
        self.assertIn("Roman-script Hinglish", lang_sys)
        self.assertIn("sun rahi hoon", lang_sys)

    def test_minimal_composer_controls_moved_to_settings_and_voice_think_fast(self) -> None:
        from assistant.cli import should_think_voice

        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        # Extract #chat-form composer and #settings-assistant pane
        m_form = re.search(r'<form id="chat-form".*?</form>', html, re.DOTALL)
        m_asst = re.search(r'<div id="settings-assistant".*?</div>\s*</div>\s*</aside>', html, re.DOTALL)
        self.assertIsNotNone(m_form)
        self.assertIsNotNone(m_asst)
        form_html = m_form.group(0)
        asst_html = m_asst.group(0)
        # Composer stays minimal: NO Think/Language pill rows inside #chat-form, NO panel-footer strip
        self.assertNotIn("data-think=", form_html)
        self.assertNotIn("data-lang=", form_html)
        self.assertNotIn("panel-footer", html)
        # Both controls live inside Settings -> Assistant along with KB info
        self.assertIn("data-think=", asst_html)
        self.assertIn("data-lang=", asst_html)
        self.assertIn('id="info-kb"', asst_html)

        # Voice auto-think stays fast (False) on casual/simple queries; True only on deep coding/math/debug
        self.assertFalse(should_think_voice("Explain gradient descent briefly", "auto"))
        self.assertFalse(should_think_voice("kya kar rahi ho?", "auto"))
        self.assertTrue(should_think_voice("debug this Python traceback", "auto"))
        self.assertTrue(should_think_voice("prove this step by step", "auto"))

        # Clean minimal auto STT initial_prompt (no conversational Hinglish words)
        auto_prompt = self.srv.bridge._build_stt_vocab_prompt("auto")
        self.assertIn("Aria", auto_prompt)
        self.assertIn("gradient descent", auto_prompt)
        self.assertNotIn("Hinglish", auto_prompt)
        self.assertNotIn("reminder", auto_prompt)

    def test_fillers_strict_lang_isolation_and_no_robotic_got_it(self) -> None:
        from assistant.memory.store import MemoryStore
        from assistant.voice.fillers import filler_cache_path, pick_tuned_filler

        cache_dir = self.cfg.data_dir / "voice_cache" / "fillers"
        db = MemoryStore(self.cfg.memory_db_path)
        try:
            # Insert a robotic English filler and ensure it is never selected even if cached with exact target duration
            db.add_filler("aria", "en", "playful", "Got it, Leo!", source="learned", length_tier="short")
            for row in db.list_fillers(entity_id="aria", status="active", limit=100):
                p = filler_cache_path("en-IN-NeerjaNeural", row["text"], cache_dir)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"\x01\x00" * (24 * 3200))

            for _ in range(5):
                picked_hi = pick_tuned_filler(
                    db, "aria", "complex_query", "hinglish", "samjhao", [],
                    voice_id="en-IN-NeerjaNeural", cache_dir=cache_dir, provider="edge",
                )
                self.assertIsNotNone(picked_hi)
                self.assertEqual(picked_hi["lang"], "hinglish")
                self.assertNotIn("got it, leo", str(picked_hi["text"]).lower())

                picked_en = pick_tuned_filler(
                    db, "aria", "complex_query", "en", "explain", [],
                    voice_id="en-IN-NeerjaNeural", cache_dir=cache_dir, provider="edge",
                )
                self.assertIsNotNone(picked_en)
                self.assertEqual(picked_en["lang"], "en")
                self.assertNotIn("got it, leo", str(picked_en["text"]).lower())
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
