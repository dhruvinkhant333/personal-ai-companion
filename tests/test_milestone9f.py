"""Offline unit tests for Milestone 9F (drop-in entities, scoped memory, portals, voice sync)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.entities import EntityRegistry  # noqa: E402
from assistant.memory import MemoryStore, build_learning_context, consolidate_session  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.ui.server import STATIC_DIR, _entity_voice_cfg, create_server  # noqa: E402
from assistant.voice.providers.edge_provider import _run_on_edge_loop, close_edge_loop, split_edge_chunks, stream_edge_chunks_to_pwcat  # noqa: E402


_FIXTURE_PALADIN = {
    "id": "paladin", "name": "Paladin", "kind": "specialist", "gender": "male",
    "aliases": ["paladin"], "persona": "concise tactical Linux partner",
    "home_worlds": ["lab"],
    "voice": {"provider": "edge", "voice_id": "en-IN-PrabhatNeural", "rate": "+6%"},
    "theme_preset": {"theme": "midnight", "accent": "cyan"},
    "tools": {"kb_auto": True, "desktop_apps": True, "reminders": True},
}
_FIXTURE_MOCHI = {
    "id": "mochi", "name": "Mochi", "kind": "pet", "gender": "neutral",
    "aliases": ["mochi"], "persona": "playful fox-cat pet",
    "home_worlds": ["home", "garden"],
    "voice": {"provider": "none", "voice_id": "", "rate": "+0%"},
    "theme_preset": {"theme": "warm", "accent": "peach"},
    "tools": {"kb_auto": False, "desktop_apps": False, "reminders": False},
}


class _FakeLLM:
    model = "qwen3.5:4b"

    def __init__(self, reply: str = "Done.") -> None:
        self.reply = reply
        self.calls: list[list[dict]] = []

    def chat_stream(self, messages, model=None, think=False, on_token=None, on_thinking=None):
        self.calls.append(messages)
        if on_token:
            on_token(self.reply)
        return OllamaResult(ok=True, content=self.reply, model=model or self.model)

    def chat(self, messages, model=None, think=False, response_format=None, temperature=None):
        return OllamaResult(
            ok=True,
            content=json.dumps({
                "summary": "Debugged systemd service logs together.",
                "mood": "focused",
                "topics": ["linux", "systemd"],
                "lessons": [{"topic_key": "tactical_style", "when_tags": "linux debug", "lesson": "Show commands first.", "confidence": 0.9}],
            }),
            model=model or self.model,
        )


class TestMilestone9F(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        (self.root / "companion.json").write_text('{"persona": {"name": "Aria"}, "voice": {"provider": "edge", "model": "en-IN-NeerjaNeural", "rate": "+4%"}}', encoding="utf-8")
        self.cfg = Config(workspace_root=self.root)
        self.srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0)
        self.srv.bridge.scheduler.stop()
        self.port = self.srv.server_address[1]
        self.token = self.srv.bridge.token
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._thread.join(timeout=2)
        close_edge_loop()
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs: dict[str, str] = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if token is not None:
            hdrs["X-Companion-Token"] = token
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw

    def _seed_fixtures(self) -> EntityRegistry:
        reg = EntityRegistry(self.cfg.data_dir)
        reg.save_entity("paladin", _FIXTURE_PALADIN)
        reg.save_entity("mochi", _FIXTURE_MOCHI)
        return reg

    def test_entity_registry_seeds_only_aria_and_discovers_custom(self) -> None:
        reg = EntityRegistry(self.cfg.data_dir)
        ids = [e["id"] for e in reg.list_entities()]
        self.assertEqual(ids, ["aria"])
        self.assertTrue((self.cfg.data_dir / "entities" / "README.txt").is_file())

        # Add custom drop-in entity
        nova_dir = self.cfg.data_dir / "entities" / "nova"
        nova_dir.mkdir(parents=True)
        (nova_dir / "entity.json").write_text(
            json.dumps({"name": "Nova", "kind": "companion", "persona": "curious stargazer"}),
            encoding="utf-8",
        )
        self.assertEqual(reg.get("nova")["name"], "Nova")  # type: ignore[index]
        self.assertEqual(reg.find_by_text("hey nova, what's up")["id"], "nova")  # type: ignore[index]

    def test_hierarchical_memory_and_cross_agent_isolation(self) -> None:
        with MemoryStore(self.cfg.memory_db_path) as ms:
            ms.add_memory("preferences", "Prefers concise dark-mode UIs.")
            # Shared fact visible regardless of entity
            self.assertTrue(ms.search_memories("concise dark-mode"))

            # Lessons strictly scoped per entity_id
            ms.upsert_lesson("tone_aria", "chat linux", "Use warm Hinglish reassurance.", 0.9, entity_id="aria")
            ms.upsert_lesson("tone_paladin", "chat linux", "Use blunt tactical bullet commands.", 0.9, entity_id="paladin")
            ms.upsert_episode("pal-sess", "Fixed a systemd journal error in lab.", "focused", ["linux", "systemd"], 4, entity_id="paladin")

            ctx_aria = build_learning_context(ms, "remember my linux systemd error earlier", entity_id="aria", entity_names={"aria": "Aria", "paladin": "Paladin"})
            self.assertIn("warm Hinglish reassurance", ctx_aria)
            self.assertNotIn("blunt tactical bullet commands", ctx_aria)
            self.assertIn("Cross-agent factual note from Paladin", ctx_aria)
            self.assertIn("systemd journal error", ctx_aria)

            # Pet sessions skip consolidation
            pet_skip = consolidate_session(ms, _FakeLLM(), "pet-s1", min_messages=1, entity_id="mochi", entity_kind="pet")  # type: ignore[arg-type]
            self.assertEqual(pet_skip["status"], "skipped")
            self.assertEqual(pet_skip["reason"], "pet_entity")

    def test_summon_portal_and_dismiss_via_chat(self) -> None:
        self._seed_fixtures()
        self.srv.bridge._client_override = _FakeLLM("Checking your script.")
        # Even if pet 'mochi' is active speaker, 'Hey Paladin...' MUST switch to paladin
        self.srv.bridge.life.summon_entity("mochi", switch_world=False)
        self.assertEqual(self.srv.bridge.life.active_speaker, "mochi")
        st, raw = self._req("POST", "/api/chat", {"message": "Hey Paladin, check my Python script"}, token=self.token)
        self.assertEqual(st, 200)
        sse = raw.decode("utf-8")
        self.assertIn("event: world", sse)
        self.assertEqual(self.srv.bridge.life.active_speaker, "paladin")
        self.assertEqual(self.srv.bridge.life.snapshot()["place_id"], "lab")

        # Return to Aria in home, then bring Paladin via portal WITHOUT leaving home
        self.srv.bridge.life.summon_entity("aria", switch_world=True)
        home_id = self.srv.bridge.life.snapshot()["place_id"]
        st2, raw2 = self._req("POST", "/api/chat", {"message": "Bring Paladin here"}, token=self.token)
        self.assertEqual(st2, 200)
        self.assertIn("event: world", raw2.decode("utf-8"))
        wp = self.srv.bridge.world_payload()
        self.assertEqual(wp["life"]["place_id"], home_id)
        self.assertTrue(any(o["entity_id"] == "paladin" and o["origin"] == "portal" for o in wp["occupants"]))

        # Dismiss Paladin back
        st3, _r3 = self._req("POST", "/api/chat", {"message": "Send Paladin back"}, token=self.token)
        self.assertEqual(st3, 200)
        wp_after = self.srv.bridge.world_payload()
        self.assertFalse(any(o["entity_id"] == "paladin" for o in wp_after["occupants"]))

    def test_entity_endpoints_token_guard(self) -> None:
        self._seed_fixtures()
        self.assertEqual(self._req("GET", "/api/entities")[0], 200)
        self.assertEqual(self._req("POST", "/api/entities/summon", {"entity_id": "paladin", "mode": "portal"})[0], 403)
        self.assertEqual(self._req("POST", "/api/entities/dismiss", {"entity_id": "paladin"})[0], 403)

        st, raw = self._req("POST", "/api/entities/summon", {"entity_id": "mochi", "mode": "portal"}, token=self.token)
        self.assertEqual(st, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["portal_fx"]["type"], "in")
        self.assertTrue(any(o["entity_id"] == "mochi" and o["origin"] == "portal" for o in data["occupants"]))

        st2, raw2 = self._req("POST", "/api/entities/dismiss", {"entity_id": "mochi"}, token=self.token)
        self.assertEqual(st2, 200)
        self.assertEqual(json.loads(raw2.decode("utf-8"))["portal_fx"]["type"], "out")

    def test_per_entity_voice_and_edge_loop_reuse(self) -> None:
        reg = self._seed_fixtures()
        aria_cfg, skip_a = _entity_voice_cfg(self.cfg, reg.get("aria"))  # type: ignore[arg-type]
        pal_cfg, skip_p = _entity_voice_cfg(self.cfg, reg.get("paladin"))  # type: ignore[arg-type]
        _pet_cfg, skip_m = _entity_voice_cfg(self.cfg, reg.get("mochi"))  # type: ignore[arg-type]
        self.assertFalse(skip_a)
        self.assertEqual(aria_cfg.voice_model, "en-IN-NeerjaNeural")
        self.assertFalse(skip_p)
        self.assertEqual(pal_cfg.voice_model, "en-IN-PrabhatNeural")
        self.assertTrue(skip_m)

        # Persistent event loop helper executes cleanly and recovers after close
        async def _ping(_conn):
            return 42

        self.assertEqual(_run_on_edge_loop(_ping, timeout_s=2.0), 42)
        close_edge_loop()
        self.assertEqual(_run_on_edge_loop(_ping, timeout_s=2.0), 42)

        # Verify pet skips TTS on voice turn while emitting audio_start
        self.srv.bridge.life.summon_entity("mochi", switch_world=False)
        self.srv.bridge._client_override = _FakeLLM("Purr!")
        fake_wav = self.root / "fake.wav"
        fake_wav.write_bytes(b"RIFF")
        with patch("assistant.voice.audio._stop_process"), \
             patch("assistant.voice.stt.transcribe_wav", return_value=("hey mochi", {})), \
             patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat") as mock_edge:
            events: list[str] = []
            self.srv.bridge.stream_voice_stop(None, fake_wav, "en", lambda ev, _d: events.append(ev))  # type: ignore[arg-type]
            mock_edge.assert_not_called()
            self.assertIn("audio_start", events)

    def test_edge_single_call_batching_and_audio_start_after_pcm(self) -> None:
        reply = "Sure Leo. I checked the folder. Everything looks clean!"
        chunks = split_edge_chunks(reply)
        self.assertEqual(len(chunks), 1)

        order: list[str] = []

        class _FakeStdin:
            def write(self, data: bytes) -> int:
                if data:
                    order.append("pcm_write")
                return len(data)
            def flush(self) -> None: pass
            def close(self) -> None: pass

        fake_proc = MagicMock(stdin=_FakeStdin(), stderr=MagicMock(), poll=lambda: 0, wait=lambda timeout=30: 0)

        def _fake_decode(_mp3: bytes) -> bytes:
            order.append("decoded")
            return b"\x01\x00" * 100

        with patch("assistant.voice.providers.edge_provider.shutil.which", return_value="/usr/bin/pw-cat"), \
             patch("assistant.voice.providers.edge_provider._fetch_mp3_with_timings", return_value=(b"mp3data", [{"t_ms": 0.0, "w": "Sure"}])) as mock_fetch, \
             patch("assistant.voice.providers.edge_provider._decode_mp3_to_pcm", side_effect=_fake_decode), \
             patch("assistant.voice.providers.edge_provider.subprocess.Popen", return_value=fake_proc):
            fa, timings = stream_edge_chunks_to_pwcat(
                reply, self.cfg, on_audio_start=lambda _meta: order.append("audio_start")
            )
            self.assertGreaterEqual(fa, 0.0)
            self.assertEqual(mock_fetch.call_count, 1)
            self.assertEqual(timings, [{"t_ms": 0.0, "w": "Sure"}])
            # decoded -> pcm_write -> audio_start MUST happen in exact order
            self.assertEqual(order, ["decoded", "pcm_write", "audio_start"])

    def test_word_boundary_cues_proportional_fallback_and_audio_end_sse(self) -> None:
        from assistant.voice.providers.edge_provider import _fetch_mp3_with_timings
        from assistant.voice.tts import build_proportional_cues, map_word_boundaries_to_cues, pcm_duration_ms

        # (a) Real _fetch_mp3_with_timings 100ns tick conversion + trailing punctuation attachment
        class _FakeEdgeComm:
            def __init__(self, *_a, **_kw) -> None: pass
            async def stream(self):
                yield {"type": "WordBoundary", "offset": 12_500_000, "duration": 4_000_000, "text": "intuition"}
                yield {"type": "audio", "data": b"ID3fake"}

        fake_edge = type("FakeEdge", (), {"Communicate": _FakeEdgeComm})()
        with patch.dict(sys.modules, {"edge_tts": fake_edge}):
            mp3, timings = _fetch_mp3_with_timings("Trust intuition.", "en-IN-NeerjaNeural", "+4%")
        self.assertEqual(mp3, b"ID3fake")
        self.assertEqual(timings, [{"start_ms": 1250, "end_ms": 1650, "w": "intuition"}])

        display = "Trust intuition. Next line"
        cues = map_word_boundaries_to_cues(
            display,
            [
                {"start_ms": 0, "end_ms": 300, "w": "Trust"},
                {"start_ms": 1250, "end_ms": 1650, "w": "intuition"},
                {"start_ms": 1800, "end_ms": 2100, "w": "Next"},
                {"start_ms": 2150, "end_ms": 2500, "w": "line"},
            ],
            duration_ms=2600,
        )
        # "intuition." ends right after the period with zero lag.
        self.assertEqual(display[: cues[1]["char_end"]], "Trust intuition.")
        self.assertEqual(cues[1]["start_ms"], 1250)
        self.assertEqual(cues[1]["end_ms"], 1650)

        # (b) Fallback proportional cues span [0, duration_ms] accurately
        pcm = b"\x01\x00" * 24000  # 1000ms at 24kHz s16le mono
        dur = pcm_duration_ms(pcm, 24000, 1, 2)
        self.assertEqual(dur, 1000)
        prop = build_proportional_cues("Hi Leo. Ready!", dur)
        self.assertEqual(len(prop), 3)
        self.assertEqual(prop[0]["start_ms"], 0)
        self.assertEqual(prop[-1]["end_ms"], dur)
        self.assertEqual(prop[-1]["char_end"], len("Hi Leo. Ready!"))
        self.assertEqual("Hi Leo. Ready!"[: prop[1]["char_end"]], "Hi Leo.")

        # (c) audio_start SSE payload carries duration_ms + cues, and audio_end fires after playback
        self.srv.bridge._client_override = _FakeLLM("Trust intuition.")
        fake_wav = self.root / "voice_cue.wav"
        fake_wav.write_bytes(b"RIFF")
        captured: list[tuple[str, dict]] = []

        def _fake_stream(reply, _cfg, stop_check=None, on_audio_start=None):
            if on_audio_start is not None:
                on_audio_start({"duration_ms": 1650, "cues": map_word_boundaries_to_cues(reply, timings, 1650)})
            return 10.0, timings

        with patch("assistant.voice.audio._stop_process"), \
             patch("assistant.voice.stt.transcribe_wav", return_value=("hey aria", {})), \
             patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", side_effect=_fake_stream):
            self.srv.bridge.stream_voice_stop(None, fake_wav, "en", lambda ev, data: captured.append((ev, data)))  # type: ignore[arg-type]

        names = [ev for ev, _d in captured]
        self.assertIn("audio_start", names)
        self.assertIn("audio_end", names)
        self.assertLess(names.index("audio_start"), names.index("audio_end"))
        start_payload = dict(captured)["audio_start"]
        self.assertEqual(start_payload["duration_ms"], 1650)
        self.assertTrue(start_payload["cues"])
        self.assertEqual(start_payload["cues"][0]["start_ms"], 1250)
        self.assertEqual(start_payload["cues"][0]["end_ms"], 1650)

    def test_static_ui_portal_modals_apps_grid_and_no_external_urls(self) -> None:
        _st, raw = self._req("GET", "/")
        html = raw.decode("utf-8")
        for marker in (
            'id="entities-modal"',
            'id="entities-manage-btn"',
            'id="voice-sync-toggle"',
            'id="entity-quick-bar"',
            'id="apps-modal"',
        ):
            self.assertIn(marker, html)
        css = (STATIC_DIR / "layout.css").read_text(encoding="utf-8")
        self.assertIn("minmax(0, 1fr) minmax(0, 1fr) auto auto", css)
        self.assertIn("portal-ring", css)
        app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn('ev === "audio_start"', app_js)
        self.assertIn('ev === "audio_end"', app_js)
        self.assertIn("requestAnimationFrame", app_js)

        vendor = STATIC_DIR / "vendor"
        for f in (p for p in STATIC_DIR.rglob("*") if p.is_file() and not p.is_relative_to(vendor)):
            text = f.read_text(encoding="utf-8")
            self.assertNotIn("http://", text, f"External http:// URL in {f.name}")
            self.assertNotIn("https://", text, f"External https:// URL in {f.name}")


if __name__ == "__main__":
    unittest.main()
