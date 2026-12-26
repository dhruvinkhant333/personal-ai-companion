"""Offline unit tests for Milestone 11A (fillers, expressions, RMS lip-sync, VRM routes, static audit)."""

from __future__ import annotations

import json
import re
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.entities.registry import EntityRegistry, extract_expression_tag  # noqa: E402
from assistant.life.engine import LifeEngine  # noqa: E402
from assistant.memory.learning import consolidate_session  # noqa: E402
from assistant.memory.store import MemoryStore  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402
from assistant.voice.audio import compute_pcm_rms, play_pcm_stream  # noqa: E402
from assistant.voice.fillers import (  # noqa: E402
    estimate_filler_tier,
    filler_cache_path,
    pick_adaptive_filler,
    pick_filler,
    prioritize_fillers,
    warm_filler_cache_async,
)


class _FakeExprOllama:
    def __init__(self, reply: str, reflect_json: dict | None = None) -> None:
        self.reply = reply
        self.reflect_json = reflect_json or {}

    def chat_stream(self, _msgs, think=False, on_token=None, on_thinking=None):
        if on_token is not None:
            # Split right inside the [expr:...] tag to verify streaming buffer safety!
            parts = [self.reply[:8], self.reply[8:20], self.reply[20:]]
            for p in parts:
                if p:
                    on_token(p)
        return OllamaResult(ok=True, content=self.reply)

    def chat(self, _msgs, think=False, response_format=None, temperature=0.0):
        return OllamaResult(ok=True, content=json.dumps(self.reflect_json))


def _http_req(url: str, method: str = "GET", headers: dict | None = None, body: dict | None = None) -> tuple[int, dict, bytes]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


def _parse_sse(raw: bytes) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for blk in raw.decode("utf-8", errors="replace").split("\n\n"):
        ev, data = "message", ""
        for line in blk.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if data:
            events.append((ev, json.loads(data)))
    return events


class Milestone11ATests(unittest.TestCase):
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

    def _start_server(self, client=None):
        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0, client=client)
        srv.bridge.confirm = lambda _p: True
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        host, port = srv.server_address[:2]
        return srv, f"http://{host}:{port}"

    def _stop_server(self, srv) -> None:
        srv.shutdown()
        srv.server_close()

    def test_filler_seeding_tombstone_and_smart_gating(self) -> None:
        store = MemoryStore(self.cfg.memory_db_path)
        try:
            en_rows = store.list_fillers(entity_id="aria", lang="en")
            hi_rows = store.list_fillers(entity_id="aria", lang="hinglish")
            self.assertGreaterEqual(len(en_rows), 5)
            self.assertGreaterEqual(len(hi_rows), 8)
            en_texts = {r["text"] for r in en_rows}
            hi_texts = {r["text"] for r in hi_rows}
            self.assertIn("Hold on, let me think...", en_texts)
            self.assertIn("Ruko, sochne do...", hi_texts)
            self.assertIn("Ready... 1, 2, 3... boom!", hi_texts)

            # Without cached PCM files, pick_filler must return None.
            self.assertIsNone(pick_filler(store, "aria", "Explain Python decorators please", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir))

            # Cache PCM files for all EN fillers.
            for r in en_rows:
                p = filler_cache_path("en-IN-NeerjaNeural", r["text"], self.cache_dir)
                p.write_bytes(b"\x01\x00" * 480)

            # Skip short greetings, instant commands, and provider="none".
            self.assertIsNone(pick_filler(store, "aria", "hi", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir))
            self.assertIsNone(pick_filler(store, "aria", "hello aria", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir))
            self.assertIsNone(pick_filler(store, "aria", "open calculator", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir))
            self.assertIsNone(pick_filler(store, "aria", "go to the garden", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir))
            self.assertIsNone(pick_filler(store, "aria", "Explain Python decorators please", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir, provider="none"))

            # Never select playful fillers on stressed/tired user text.
            for _ in range(25):
                picked = pick_filler(store, "aria", "I'm really tired and stuck on this bug", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir)
                self.assertIsNotNone(picked)
                self.assertNotEqual(picked["mood"], "playful")

            # Avoid repeating the last 3 used filler IDs.
            thinking_ids = [r["id"] for r in en_rows if r["mood"] == "thinking"]
            all_ids = [r["id"] for r in en_rows]
            self.assertGreaterEqual(len(all_ids), 4)
            blocked = all_ids[:3]
            for _ in range(15):
                picked = pick_filler(store, "aria", "Tell me how async loops work internally", "en", blocked, voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir)
                self.assertIsNotNone(picked)
                self.assertNotIn(picked["id"], blocked)

            # Tombstone delete prevents re-seeding on re-init.
            del_target = en_rows[0]
            self.assertTrue(store.delete_filler(del_target["id"]))
            store.init_db()
            after = {r["text"] for r in store.list_fillers(entity_id="aria", lang="en")}
            self.assertNotIn(del_target["text"], after)
            self.assertIsNone(store.add_filler("aria", "en", del_target["mood"], del_target["text"], source="learned"))

            # Test HTTP GET /api/fillers and CSRF-gated DELETE /api/fillers/<id>.
            target_id = en_rows[1]["id"]
            self.assertIn(target_id, thinking_ids + all_ids)
        finally:
            store.close()

        srv, base = self._start_server()
        try:
            code, _h, raw = _http_req(f"{base}/api/fillers")
            self.assertEqual(code, 200)
            listed = json.loads(raw)["fillers"]
            self.assertTrue(any(f["id"] == target_id for f in listed))

            # Missing CSRF token -> 403
            code, _h, _raw = _http_req(f"{base}/api/fillers/{target_id}", method="DELETE")
            self.assertEqual(code, 403)

            # With CSRF token -> tombstone delete ok
            code, _h, raw = _http_req(
                f"{base}/api/fillers/{target_id}",
                method="DELETE",
                headers={"X-Companion-Token": srv.bridge.token},
            )
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(raw)["ok"])

            code, _h, raw = _http_req(f"{base}/api/fillers")
            self.assertFalse(any(f["id"] == target_id for f in json.loads(raw)["fillers"]))
        finally:
            self._stop_server(srv)

    def test_learning_saves_capped_fillers_and_expr_notes(self) -> None:
        store = MemoryStore(self.cfg.memory_db_path)
        try:
            sid = "s-expr-test"
            for role, txt in [("user", "hi"), ("assistant", "hey!"), ("user", "help debug"), ("assistant", "sure thing")]:
                store.add_chat_message(sid, role, txt, entity_id="aria")
            reflect = {
                "summary": "Debugged a quick Python issue playfully.",
                "mood": "playful",
                "topics": ["python"],
                "lessons": [],
                "new_fillers": [
                    {"lang": "hinglish", "mood": "thinking", "text": "Arre ek minute...", "confidence": 0.85},
                    {"lang": "en", "mood": "playful", "text": "Way too many words inside this filler phrase", "confidence": 0.99},
                ],
                "expression_notes": [
                    {"topic_key": "roast_smile", "when_tags": "joke funny", "note": "Use teasing_smirk on light banter", "confidence": 0.8},
                ],
            }
            learned: list[dict] = []
            res = consolidate_session(store, _FakeExprOllama("", reflect), sid, on_filler_learned=learned.append)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(len(res["fillers_saved"]), 1)
            self.assertEqual(res["fillers_saved"][0]["text"], "Arre ek minute...")
            self.assertEqual(len(learned), 1)
            self.assertEqual(len(res["expression_notes_saved"]), 1)
            self.assertTrue(res["expression_notes_saved"][0]["topic_key"].startswith("expr_"))
        finally:
            store.close()

    def test_expression_tag_stripping_and_sse_emission(self) -> None:
        expr, clean = extract_expression_tag("[expr:teasing_smirk] Arre wah, nice try!")
        self.assertEqual(expr, "teasing_smirk")
        self.assertEqual(clean, "Arre wah, nice try!")

        # LifeEngine mood/energy/playfulness responds to tone.
        life = LifeEngine(self.cfg)
        m_stress = life.note_interaction("I'm exhausted and stuck")
        self.assertEqual(m_stress["mood"], "warm_care")
        self.assertLess(m_stress["playfulness"], 0.4)
        m_play = life.note_interaction("haha that was a funny joke")
        self.assertEqual(m_play["mood"], "playful")
        self.assertGreater(m_play["playfulness"], m_stress["playfulness"])

        # Aria expressions.json auto-seeded without overwriting custom persona.
        reg = EntityRegistry(self.cfg.data_dir)
        self.assertIsNotNone(reg.expressions_file("aria"))
        self.assertIn("teasing_smirk", reg.load_expressions("aria"))

        # SSE /api/chat emits event: expression and NEVER leaks [expr:...] into token or DB.
        fake_llm = _FakeExprOllama("[expr:teasing_smirk] Oh really, challenge accepted!")
        srv, base = self._start_server(client=fake_llm)
        try:
            code, _h, raw = _http_req(
                f"{base}/api/chat",
                method="POST",
                headers={"Content-Type": "application/json", "X-Companion-Token": srv.bridge.token},
                body={"message": "Bet I beat this bug first", "think_mode": "off", "lang": "en"},
            )
            self.assertEqual(code, 200)
            events = _parse_sse(raw)
            expr_events = [d for ev, d in events if ev == "expression"]
            self.assertEqual(len(expr_events), 1)
            self.assertEqual(expr_events[0]["name"], "teasing_smirk")
            self.assertIn("blend", expr_events[0])
            token_text = "".join(d.get("text", "") for ev, d in events if ev == "token")
            self.assertNotIn("[expr:", token_text)
            self.assertIn("Oh really, challenge accepted!", token_text)

            store = MemoryStore(self.cfg.memory_db_path)
            try:
                msgs = store.recent_chat_messages(limit=5)
                self.assertTrue(msgs)
                self.assertNotIn("[expr:", msgs[-1]["content"])
            finally:
                store.close()
        finally:
            self._stop_server(srv)

    def test_play_pcm_stream_emits_normalized_mouth_rms_and_resets_zero(self) -> None:
        loud = struct.pack("<" + "h" * 2400, *([6000, -6000] * 1200))
        quiet = b"\x00" * 4800
        self.assertGreater(compute_pcm_rms(loud), 0.5)
        self.assertEqual(compute_pcm_rms(quiet), 0.0)

        levels: list[float] = []
        fake_proc = MagicMock()
        fake_proc.stdin = MagicMock()
        fake_proc.stderr = None
        fake_proc.poll.return_value = 0
        fake_proc.returncode = 0
        fake_proc.wait.return_value = 0

        with patch.object(shutil, "which", return_value="/usr/bin/pw-cat"), patch(
            "assistant.voice.audio.subprocess.Popen", return_value=fake_proc
        ):
            play_pcm_stream([loud, quiet], sample_rate=24000, channels=1, lead_silence_ms=0, on_mouth=levels.append)

        self.assertGreaterEqual(len(levels), 4)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in levels))
        self.assertGreater(max(levels), 0.3)
        self.assertEqual(levels[-1], 0.0)

    def test_entity_avatar_and_expressions_routes_reject_traversal(self) -> None:
        aria_dir = self.cfg.data_dir / "entities" / "aria"
        aria_dir.mkdir(parents=True, exist_ok=True)
        (aria_dir / "avatar.vrm").write_bytes(b"glTF\x02\x00\x00\x00fake")

        srv, base = self._start_server()
        try:
            code, hdrs, raw = _http_req(f"{base}/api/entities/aria/avatar")
            self.assertEqual(code, 200)
            self.assertIn("gltf", hdrs.get("Content-Type", "").lower())
            self.assertTrue(raw.startswith(b"glTF"))

            code, hdrs, raw = _http_req(f"{base}/api/entities/aria/expressions")
            self.assertEqual(code, 200)
            self.assertIn("json", hdrs.get("Content-Type", "").lower())
            self.assertIn("soft_smile", json.loads(raw))

            for bad in (
                "/api/entities/../avatar",
                "/api/entities/..%2faria/avatar",
                "/api/entities/aria%2f..%2fsecret/expressions",
                "/api/entities/..%5csecret/expressions",
                "/api/entities/bad$id/avatar",
            ):
                code, _h, _r = _http_req(f"{base}{bad}")
                self.assertIn(code, (400, 404), f"Expected 400/404 for {bad}, got {code}")

            code, _h, _r = _http_req(f"{base}/api/entities/nonexistent_entity/expressions")
            self.assertEqual(code, 404)
        finally:
            self._stop_server(srv)

    def test_no_external_urls_outside_vendor(self) -> None:
        url_re = re.compile(r"https?://", re.IGNORECASE)
        for name in ("index.html", "presence.js", "vrm_stage.js", "app.js", "settings.js", "tokens.css", "layout.css"):
            path = STATIC_DIR / name
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(url_re.search(text), f"External URL found in {name}")

    def test_vendor_import_integrity_and_head_requests(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        m = re.search(r'<script\s+type="importmap">\s*(\{[\s\S]*?\})\s*</script>', html)
        self.assertIsNotNone(m, "Missing importmap in index.html")
        imports = json.loads(m.group(1))["imports"]
        # Every importmap target must exist locally under /static/
        for spec, target in imports.items():
            self.assertTrue(target.startswith("/static/"), f"Non-local importmap target for {spec}: {target}")
            local = STATIC_DIR / target[len("/static/"):]
            self.assertTrue(local.is_file(), f"Importmap target missing: {local}")

        import_re = re.compile(r"""(?:^|[;\n])\s*import(?:\s+[\w*{},\s$]+?\s+from)?\s*["']([^"']+)["']""")
        for rel in ("vrm_stage.js", "vendor/GLTFLoader.js", "vendor/BufferGeometryUtils.js", "vendor/three-vrm.module.min.js"):
            fpath = STATIC_DIR / rel
            if not fpath.is_file():
                continue
            src = fpath.read_text(encoding="utf-8")
            specs = set(import_re.findall(src))
            for spec in specs:
                if spec.startswith("./") or spec.startswith("../"):
                    resolved = (fpath.parent / spec).resolve()
                    self.assertTrue(resolved.is_file(), f"Broken relative import {spec!r} in {rel}")
                else:
                    self.assertIn(spec, imports, f"Unmapped bare import {spec!r} in {rel}")

        # HTTP HEAD must return 200 (not 501) so presence.js VRM probe succeeds!
        aria_dir = self.cfg.data_dir / "entities" / "aria"
        aria_dir.mkdir(parents=True, exist_ok=True)
        (aria_dir / "avatar.vrm").write_bytes(b"glTF\x02\x00\x00\x00fake")
        srv, base = self._start_server()
        try:
            for url_path in ("/static/vendor/three.module.min.js", "/api/entities/aria/avatar"):
                code, hdrs, body = _http_req(f"{base}{url_path}", method="HEAD")
                self.assertEqual(code, 200, f"HEAD {url_path} returned {code}")
                self.assertEqual(body, b"")
                if url_path.endswith("/avatar"):
                    self.assertIn("gltf", hdrs.get("Content-Type", "").lower())
        finally:
            self._stop_server(srv)

    def test_adaptive_filler_tiers_and_bridge_chaining(self) -> None:
        store = MemoryStore(self.cfg.memory_db_path)
        try:
            self.assertIsNone(estimate_filler_tier("hi"))
            self.assertIsNone(estimate_filler_tier("open calculator"))
            self.assertEqual(estimate_filler_tier("tell me the time please"), "short")
            self.assertEqual(estimate_filler_tier("explain how async event loops work in Python"), "long")
            self.assertEqual(estimate_filler_tier("tell me more", think=True), "long")
            self.assertEqual(estimate_filler_tier("tell me more", kb_triggered=True), "long")

            en_rows = store.list_fillers(entity_id="aria", lang="en")
            tiers = {r["length_tier"] for r in en_rows}
            self.assertEqual(tiers, {"short", "long", "bridge"})
            for r in en_rows:
                filler_cache_path("en-IN-NeerjaNeural", r["text"], self.cache_dir).write_bytes(b"\x01\x00" * 480)

            short_pick = pick_adaptive_filler(store, "aria", "tell me a cool fact", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir)
            self.assertIsNotNone(short_pick)
            self.assertEqual(short_pick["length_tier"], "short")

            long_pick = pick_adaptive_filler(store, "aria", "explain the difference between threads and async", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir)
            self.assertIsNotNone(long_pick)
            self.assertEqual(long_pick["length_tier"], "long")

            br_pick = pick_adaptive_filler(store, "aria", "explain Python", "en", [], voice_id="en-IN-NeerjaNeural", cache_dir=self.cache_dir, tier_override="bridge")
            self.assertIsNotNone(br_pick)
            self.assertEqual(br_pick["length_tier"], "bridge")
        finally:
            store.close()

        # Verify server Stage-2 bridge fires ONLY when ready_event is still unset after Stage-1.
        import time as _t
        for slow_llm in (False, True):
            played: list[bytes] = []
            class _TimedLLM:
                def chat_stream(self, _msgs, think=False, on_token=None, on_thinking=None):
                    if slow_llm:
                        _t.sleep(0.25)
                    if on_token:
                        on_token("All done.")
                    return OllamaResult(ok=True, content="All done.")
                def chat(self, _msgs, **_kw):
                    return OllamaResult(ok=True, content="{}")

            srv, base = self._start_server(client=_TimedLLM())
            srv.bridge.thinking_fillers = True
            try:
                wav = self.root / f"mic_{int(slow_llm)}.wav"
                wav.write_bytes(b"RIFF" + b"\x00" * 40)
                fake_proc = MagicMock()
                fake_proc.poll.return_value = 0
                events: list[tuple[str, dict]] = []
                def _fake_play(chunks, **_kw):
                    buf = b"".join(chunks)
                    played.append(buf)
                    _t.sleep(0.05)
                with patch("assistant.voice.stt.transcribe_wav", return_value=("explain Python decorators in detail", {})), \
                     patch("assistant.voice.audio.play_pcm_stream", side_effect=_fake_play), \
                     patch("assistant.voice.audio._stop_process"), \
                     patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", return_value=(5.0, [])):
                    srv.bridge.stream_voice_stop(fake_proc, wav, "en", lambda ev, d: events.append((ev, d)))
                # Max 1 ultra-short filler per complex turn — never stacks bridge fillers back-to-back.
                self.assertEqual(len(played), 1, f"Expected max 1 short filler, got {len(played)}")
            finally:
                self._stop_server(srv)

    def test_warm_filler_priority_order_and_logging(self) -> None:
        sample = [
            {"text": "l1", "length_tier": "long"},
            {"text": "s1", "length_tier": "short"},
            {"text": "b1", "length_tier": "bridge"},
            {"text": "s2", "length_tier": "short"},
            {"text": "s3", "length_tier": "short"},
            {"text": "l2", "length_tier": "long"},
        ]
        ordered = prioritize_fillers(sample)
        self.assertEqual([x["text"] for x in ordered[:4]], ["s1", "s2", "l1", "b1"])

        calls: list[str] = []
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        def _fake_synth(txt, _vid, rate="+4%", cache_dir=None):
            calls.append(txt)
            p = filler_cache_path("test-v", txt, cache_dir)
            p.write_bytes(b"\x01\x00" * 10)
            return p
        with patch("assistant.voice.fillers.synthesize_and_cache_filler", side_effect=_fake_synth), redirect_stdout(out):
            t = warm_filler_cache_async(sample, "test-v", cache_dir=self.cache_dir)
            self.assertIsNotNone(t)
            t.join(timeout=5)
        self.assertEqual(calls[:4], ["s1", "s2", "l1", "b1"])
        logged = out.getvalue()
        self.assertIn("[FILLERS] warming 6 fillers", logged)
        self.assertIn("[FILLERS] ready: 6/6 cached", logged)

    def test_vrm_stage_anime_cel_pose_and_snappy_mouth_settings(self) -> None:
        src = (STATIC_DIR / "vrm_stage.js").read_text(encoding="utf-8")
        motion = (STATIC_DIR / "vrm_motion.js").read_text(encoding="utf-8")
        # Narrow flat anime FOV (24 deg)
        self.assertIn("PerspectiveCamera(24,", src)
        # Downward arm-rest signs (left negative Z, right positive Z) in vrm_motion.js
        self.assertIn("lArmZ = -(base.armDrop", motion)
        self.assertIn("rArmZ = base.armDrop", motion)
        # Relaxed elbow bend + shoulder droop
        self.assertIn("leftLowerArm", motion)
        self.assertIn("leftShoulder", motion)
        # MToon cel-shading + crisp dark ink outlines
        self.assertIn("shadingToonyFactor = 0.94", src)
        self.assertIn("shadingShiftFactor = -0.08", src)
        self.assertIn('outlineWidthMode = "worldCoordinates"', src)
        self.assertIn("outlineWidthFactor = 0.0028", src)
        self.assertIn('outlineColor.set("#1c1824")', src)
        # Snappy asymmetric lip-sync curve
        self.assertIn("0.62 : 0.30", src)
        self.assertIn("Math.pow(this._mouthCur, 0.65)", src)

    def test_pre_stt_filler_for_long_wav_and_skip_for_short_command(self) -> None:
        import time as _t, wave
        from assistant.voice.fillers import tier_for_wav_duration, wav_duration_seconds

        self.assertIsNone(tier_for_wav_duration(1.5))
        self.assertEqual(tier_for_wav_duration(2.5), "short")
        self.assertEqual(tier_for_wav_duration(5.1), "long")

        def _make_wav(path: Path, seconds: float, sr: int = 16000) -> Path:
            nframes = int(sr * seconds)
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(b"\x00\x00" * nframes)
            return path

        store = MemoryStore(self.cfg.memory_db_path)
        try:
            for r in store.list_fillers(entity_id="aria", lang="en"):
                filler_cache_path("en-IN-NeerjaNeural", r["text"], self.cache_dir).write_bytes(b"\x01\x00" * 480)
        finally:
            store.close()
        self.assertAlmostEqual(wav_duration_seconds(_make_wav(self.root / "probe.wav", 2.5)), 2.5, places=1)

        class _FastLLM:
            def chat_stream(self, _msgs, think=False, on_token=None, on_thinking=None):
                if on_token: on_token("Done.")
                return OllamaResult(ok=True, content="Done.")
            def chat(self, _msgs, **_kw):
                return OllamaResult(ok=True, content="{}")

        srv, _base = self._start_server(client=_FastLLM())
        srv.bridge.thinking_fillers = True
        try:
            # Long WAV (>4.5s complex): single ultra-short filler MUST start BEFORE slow Whisper STT returns.
            long_wav = _make_wav(self.root / "long.wav", 5.0)
            stt_done = threading.Event()
            filler_started_before_stt = []
            def _slow_stt(*_a, **_kw):
                _t.sleep(0.20)
                stt_done.set()
                return ("tell me about Python decorators please", {})
            def _track_play(_chunks, **_kw):
                filler_started_before_stt.append(not stt_done.is_set())
            fake_proc = MagicMock(); fake_proc.poll.return_value = 0
            with patch("assistant.voice.stt.transcribe_wav", side_effect=_slow_stt), \
                 patch("assistant.voice.audio.play_pcm_stream", side_effect=_track_play), \
                 patch("assistant.voice.audio._stop_process"), \
                 patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", return_value=(5.0, [])):
                srv.bridge.stream_voice_stop(fake_proc, long_wav, "en", lambda _e, _d: None)
            self.assertTrue(filler_started_before_stt, "Expected filler to play on >=2.2s recording")
            self.assertTrue(filler_started_before_stt[0], "Filler must start BEFORE Whisper STT finishes")

            # Short WAV (< 2.2s) with instant command: NO filler should play.
            short_wav = _make_wav(self.root / "short.wav", 1.1)
            short_played: list[bool] = []
            with patch("assistant.voice.stt.transcribe_wav", return_value=("open calculator", {})), \
                 patch("assistant.voice.audio.play_pcm_stream", side_effect=lambda *_a, **_kw: short_played.append(True)), \
                 patch("assistant.voice.audio._stop_process"), \
                 patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", return_value=(5.0, [])), \
                 patch.object(srv.bridge, "_run_tool_and_reply", return_value="Opened calculator."):
                srv.bridge.stream_voice_stop(fake_proc, short_wav, "en", lambda _e, _d: None)
            self.assertEqual(short_played, [], "Short command must NOT trigger a filler")
        finally:
            self._stop_server(srv)


if __name__ == "__main__":
    unittest.main()
