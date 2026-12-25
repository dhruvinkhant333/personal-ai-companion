"""Offline unit tests for Milestone 9D (folder-owned worlds, vision scan, place habits)."""

from __future__ import annotations

import base64
import http.client
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.life import LifeEngine  # noqa: E402
from assistant.life.vision import SCENE_SCAN_SCHEMA, scan_scene_image  # noqa: E402
from assistant.memory.store import MemoryStore  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.ui.server import create_server  # noqa: E402


class _FakeVisionLLM:
    model = "qwen3.5:4b"

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[dict] = []

    def chat(self, messages, model=None, think=False, response_format=None, temperature=None):
        self.calls.append({
            "messages": messages,
            "think": think,
            "response_format": response_format,
            "temperature": temperature,
        })
        return OllamaResult(ok=True, content=json.dumps(self.payload), model=model or self.model)


class TestMilestone9D(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        (self.root / "companion.json").write_text('{"persona": {"name": "Aria"}}', encoding="utf-8")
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
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict[str, str], bytes]:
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
        out_hdrs = dict(resp.getheaders())
        conn.close()
        return resp.status, out_hdrs, raw

    def test_hidden_places_and_folders_only(self) -> None:
        rooftop = self.root / "data" / "scenes" / "rooftop"
        rooftop.mkdir(parents=True)
        (rooftop / "bg.jpg").write_bytes(b"\xff\xd8\xffroof")
        (rooftop / "scene.json").write_text('{"label": "Rooftop", "anchors": [{"id": "moon", "label": "Moon Spot", "x": 0.3, "y": 0.4, "activity": "watching the crescent moon"}]}', encoding="utf-8")

        # Hide beach & lab via API
        self.assertEqual(self._req("POST", "/api/world/hide", {"place": "beach"}, token=self.token)[0], 200)
        self.assertEqual(self._req("POST", "/api/world/hide", {"place": "lab"}, token=self.token)[0], 200)
        st, _h, raw = self._req("GET", "/api/world")
        self.assertEqual(st, 200)
        ids = [p["id"] for p in json.loads(raw.decode("utf-8"))["places"]]
        self.assertNotIn("beach", ids)
        self.assertNotIn("lab", ids)
        self.assertIn("home", ids)
        self.assertIn("rooftop", ids)

        # Auto evening normally picks beach; with beach hidden it avoids beach
        eng = LifeEngine(self.srv.bridge.cfg, now_fn=lambda: datetime(2026, 12, 25, 18, 30))
        self.assertNotEqual(eng.snapshot()["place_id"], "beach")

        # folders_only=True keeps only rooftop (since home has no room.* or home/bg.*)
        eng_fo = LifeEngine(self.cfg)
        eng_fo.set_folders_only(True)
        self.assertEqual([p["id"] for p in eng_fo.list_places()], ["rooftop"])
        # Cannot hide the last remaining visible place
        with self.assertRaises(ValueError):
            eng_fo.hide_place("rooftop")

        # Restore built-ins
        st_r, _hr, raw_r = self._req("POST", "/api/world/restore", {}, token=self.token)
        self.assertEqual(st_r, 200)
        restored_ids = [p["id"] for p in json.loads(raw_r.decode("utf-8"))["places"]]
        for expected in ("home", "garden", "beach", "lab", "rooftop"):
            self.assertIn(expected, restored_ids)

    def test_scan_scene_image_schema_clamp_and_manual_protection(self) -> None:
        place_dir = self.root / "data" / "scenes" / "attic"
        place_dir.mkdir(parents=True)
        img_bytes = b"\x89PNG\r\n\x1a\nfake-attic"
        img_path = place_dir / "bg.png"
        img_path.write_bytes(img_bytes)

        fake_llm = _FakeVisionLLM({
            "description": "Warm wooden attic lit by fairy lights.",
            "ambient_mood": "cozy, nostalgic",
            "anchors": [
                {"id": "skylight", "label": "Skylight", "x": 0.99, "y": 0.01, "activity": "watching the clouds", "posture": "standing_window"},
                {"id": "bean_bag", "label": "Bean Bag", "x": 0.01, "y": 0.98, "activity": "reading softly", "posture": "invalid_posture"},
            ],
        })
        res = scan_scene_image(img_path, "attic", fake_llm)  # type: ignore[arg-type]
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(fake_llm.calls), 1)
        sent = fake_llm.calls[0]
        self.assertFalse(sent["think"])
        self.assertEqual(sent["temperature"], 0.0)
        self.assertEqual(sent["response_format"], SCENE_SCAN_SCHEMA)
        self.assertEqual(sent["messages"][0]["images"], [base64.b64encode(img_bytes).decode("ascii")])

        saved = json.loads((place_dir / "scene.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["auto_scanned"])
        self.assertEqual(saved["anchors"][0]["x"], 0.92)
        self.assertEqual(saved["anchors"][0]["y"], 0.12)
        self.assertEqual(saved["anchors"][1]["x"], 0.08)
        self.assertEqual(saved["anchors"][1]["y"], 0.88)
        self.assertEqual(saved["anchors"][1]["posture"], "seated_relaxed")

        # Manual scene.json MUST NOT be overwritten unless force=True
        (place_dir / "scene.json").write_text(
            json.dumps({"description": "Manual edit", "anchors": [{"id": "chair", "label": "Chair", "x": 0.3, "y": 0.7}]}),
            encoding="utf-8",
        )
        skipped = scan_scene_image(img_path, "attic", fake_llm, force=False)  # type: ignore[arg-type]
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(skipped["reason"], "manual_scene_exists")
        self.assertEqual(json.loads((place_dir / "scene.json").read_text(encoding="utf-8"))["description"], "Manual edit")

        forced = scan_scene_image(img_path, "attic", fake_llm, force=True)  # type: ignore[arg-type]
        self.assertEqual(forced["status"], "ok")
        self.assertTrue(json.loads((place_dir / "scene.json").read_text(encoding="utf-8"))["auto_scanned"])

    def test_place_habits_drive_auto_mode(self) -> None:
        rooftop = self.root / "data" / "scenes" / "rooftop"
        rooftop.mkdir(parents=True)
        (rooftop / "bg.jpg").write_bytes(b"\xff\xd8\xffroof")
        (rooftop / "scene.json").write_text(
            json.dumps({"label": "Rooftop", "anchors": [{"id": "moon", "label": "Moon View", "x": 0.35, "y": 0.45, "activity": "watching the moon"}]}),
            encoding="utf-8",
        )
        with MemoryStore(self.cfg.memory_db_path) as ms:
            ms.record_place_visit("night", "rooftop", "moon")
            # Only 1 visit -> not yet dominant
            self.assertIsNone(ms.preferred_place_for_slot("night", {"rooftop", "home"}))
            ms.record_place_visit("night", "rooftop", "moon")
            self.assertEqual(ms.preferred_place_for_slot("night", {"rooftop", "home"}), ("rooftop", "moon"))

        eng = LifeEngine(self.cfg, now_fn=lambda: datetime(2026, 12, 25, 21, 30))
        snap = eng.snapshot()
        self.assertEqual(snap["mode"], "auto")
        self.assertEqual(snap["place_id"], "rooftop")
        self.assertEqual(snap["anchor_id"], "moon")
        self.assertIn("Rooftop", eng.prompt_note())
        self.assertIn("watching the moon", eng.prompt_note())

    def test_hide_restore_scan_token_and_traversal_guards(self) -> None:
        for ep, payload in (
            ("/api/world/hide", {"place": "beach"}),
            ("/api/world/restore", {}),
            ("/api/world/scan", {"place": "home", "force": True}),
        ):
            with self.subTest(endpoint=ep):
                self.assertEqual(self._req("POST", ep, payload)[0], 403)

        self.assertEqual(self._req("POST", "/api/world/hide", {"place": "../etc"}, token=self.token)[0], 400)
        self.assertEqual(self._req("POST", "/api/world/scan", {"place": "../etc", "force": True}, token=self.token)[0], 400)

        # Valid scan endpoint with mocked vision LLM
        loft = self.root / "data" / "scenes" / "loft"
        loft.mkdir(parents=True)
        (loft / "bg.jpg").write_bytes(b"\xff\xd8\xffloft")
        self.srv.bridge._client_override = _FakeVisionLLM({
            "description": "Sunlit loft.",
            "ambient_mood": "bright, calm",
            "anchors": [{"id": "sofa", "label": "Sofa", "x": 0.3, "y": 0.7, "activity": "resting on the sofa", "posture": "seated_relaxed"}],
        })
        st, _h, raw = self._req("POST", "/api/world/scan", {"place": "loft", "force": True}, token=self.token)
        self.assertEqual(st, 200)
        d = json.loads(raw.decode("utf-8"))
        self.assertTrue(d["ok"])
        self.assertEqual(d["scan"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
