"""Offline unit tests for Milestone 9E (per-app permissions, progressive Settings, vision polish)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.cli import build_runtime  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.life import LifeEngine  # noqa: E402
from assistant.life.vision import _clean_label, _prepare_image_bytes, scan_scene_image  # noqa: E402
from assistant.memory.store import MemoryStore  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402


class _FakeVisionLLM:
    model = "qwen3.5:4b"

    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def chat(self, messages, model=None, think=False, response_format=None, temperature=None):
        return OllamaResult(ok=True, content=json.dumps(self.payload), model=model or self.model)


class TestMilestone9E(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        (self.root / "companion.json").write_text(
            json.dumps({
                "persona": {"name": "Aria"},
                "desktop": {
                    "confirm_open_app": False,
                    "app_permissions": {"calculator": "auto", "browser": "ask", "vscode": "off"},
                },
            }),
            encoding="utf-8",
        )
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

    def test_per_app_permissions_auto_ask_off(self) -> None:
        prompts: list[str] = []
        mem = MemoryStore(self.cfg.memory_db_path)
        try:
            _c, reg, _cli = build_runtime(config=self.cfg, confirm_cb=lambda p: (prompts.append(p), False)[1], memory=mem)
            with patch("assistant.actions.desktop.shutil.which", return_value="/usr/bin/fake"), \
                 patch("assistant.actions.desktop.subprocess.Popen", return_value=MagicMock(pid=1111)) as popen:
                # auto -> launches without prompt
                r_auto = reg.execute("open_app", {"app": "calculator"})
                self.assertTrue(r_auto["ok"])
                self.assertEqual(prompts, [])
                popen.assert_called_once()

                # off -> blocked cleanly without prompt or launch
                popen.reset_mock()
                r_off = reg.execute("open_app", {"app": "vscode"})
                self.assertFalse(r_off["ok"])
                self.assertIn("turned off", r_off["error"])
                self.assertEqual(prompts, [])
                popen.assert_not_called()

                # ask -> triggers confirmation callback (denied -> blocked)
                r_ask = reg.execute("open_app", {"app": "browser"})
                self.assertFalse(r_ask["ok"])
                self.assertEqual(r_ask["status"], "denied")
                self.assertEqual(len(prompts), 1)
                self.assertIn("browser", prompts[0].lower())
                popen.assert_not_called()
        finally:
            mem.close()

        # Verify UI WAITING_APPROVAL modal triggers on 'ask' app via chat (offline mock LLM)
        self.srv.bridge.confirm_timeout_s = 3.0
        self.srv.bridge._client_override = MagicMock(
            model="qwen3.5:4b",
            chat_stream=lambda *_a, **_kw: OllamaResult(ok=True, content="Opened browser.", model="qwen3.5:4b"),
        )
        with patch("assistant.actions.desktop.shutil.which", return_value="/usr/bin/brave-browser"), \
             patch("assistant.actions.desktop.subprocess.Popen", return_value=MagicMock(pid=2222)):
            box: dict[str, bytes] = {}
            t = threading.Thread(target=lambda: box.setdefault("sse", self._req("POST", "/api/chat", {"message": "open browser"}, token=self.token)[1]), daemon=True)
            t.start()
            pending = None
            deadline = time.time() + 2.5
            while time.time() < deadline:
                _s, raw = self._req("GET", "/api/status")
                st = json.loads(raw.decode("utf-8"))
                if st.get("state") == "WAITING_APPROVAL" and st.get("pending_confirmation"):
                    pending = st["pending_confirmation"]
                    break
                time.sleep(0.03)
            self.assertIsNotNone(pending)
            self._req("POST", "/api/confirm", {"id": pending["id"], "approved": True}, token=self.token)  # type: ignore[index]
            t.join(timeout=3)
            self.assertIn(b"event: confirm", box.get("sse", b""))

    def test_apps_api_persistence_and_security(self) -> None:
        st, raw = self._req("GET", "/api/apps")
        self.assertEqual(st, 200)
        apps = {a["id"]: a for a in json.loads(raw.decode("utf-8"))["apps"]}
        self.assertEqual(apps["calculator"]["permission"], "auto")
        self.assertEqual(apps["browser"]["permission"], "ask")
        self.assertEqual(apps["vscode"]["permission"], "off")

        # Token guard
        self.assertEqual(self._req("POST", "/api/apps/permission", {"app": "browser", "permission": "auto"})[0], 403)
        self.assertEqual(self._req("POST", "/api/apps/add", {"app": "editor", "binary": "kate"})[0], 403)

        # Update permission persists to data/companion.json
        st2, raw2 = self._req("POST", "/api/apps/permission", {"app": "browser", "permission": "off"}, token=self.token)
        self.assertEqual(st2, 200)
        saved = json.loads((self.root / "data" / "companion.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["desktop"]["app_permissions"]["browser"], "off")
        self.assertEqual(self.srv.bridge.cfg.desktop_app_permissions["browser"], "off")

        # Reject invalid/traversal binary names
        for bad_bin in ("../sh", "/bin/sh", "rm -rf", "-flag", "a;b"):
            with self.subTest(binary=bad_bin):
                code, _r = self._req("POST", "/api/apps/add", {"app": "badapp", "binary": bad_bin}, token=self.token)
                self.assertEqual(code, 400)

        # Valid add persists
        st3, raw3 = self._req("POST", "/api/apps/add", {"app": "editor", "binary": "kate", "permission": "auto"}, token=self.token)
        self.assertEqual(st3, 200)
        apps3 = {a["id"]: a for a in json.loads(raw3.decode("utf-8"))["apps"]}
        self.assertEqual(apps3["editor"]["permission"], "auto")
        self.assertEqual(apps3["editor"]["candidates"], ["kate"])

    def test_life_engine_never_leaks_raw_posture_as_activity(self) -> None:
        raw_dir = self.root / "data" / "scenes" / "study"
        raw_dir.mkdir(parents=True)
        (raw_dir / "bg.jpg").write_bytes(b"\xff\xd8\xffstudy")
        (raw_dir / "scene.json").write_text(
            json.dumps({"label": "Study", "anchors": [{"id": "win", "label": "Window", "x": 0.3, "y": 0.6, "posture": "standing_window", "activity": "standing_window"}]}),
            encoding="utf-8",
        )
        eng = LifeEngine(self.cfg)
        snap = eng.set_place("study", "win")["life"]
        self.assertNotIn(snap["activity"], {"standing_window", "seated_relaxed", "at_desk"})
        self.assertEqual(snap["activity"], "taking in the view")

    def test_vision_label_sanitization_and_ffmpeg_downscale(self) -> None:
        self.assertIsNone(_clean_label("empty concrete floor space"))
        self.assertIsNone(_clean_label("blank wall"))
        self.assertEqual(_clean_label("the potted railing by corner"), "Potted Railing By")
        self.assertEqual(_clean_label("crescent moon"), "Crescent Moon")

        place_dir = self.root / "data" / "scenes" / "wallpaper"
        place_dir.mkdir(parents=True)
        img = place_dir / "bg.jpg"
        img.write_bytes(b"\xff\xd8\xffsmall")

        def _fake_run(argv, **_kw):
            Path(argv[-1]).write_bytes(b"\xff\xd8\xffresized-1024")
            return MagicMock(returncode=0)

        with patch("assistant.life.vision.shutil.which", return_value="/usr/bin/ffmpeg"), \
             patch("assistant.life.vision.subprocess.run", side_effect=_fake_run) as mock_run:
            out = _prepare_image_bytes(img, 3_000_000)
            self.assertEqual(out, b"\xff\xd8\xffresized-1024")
            self.assertIn("scale='min(1024,iw)':-2", mock_run.call_args[0][0])

        llm = _FakeVisionLLM({
            "description": "Cozy room at dusk.",
            "ambient_mood": "calm, mellow",
            "anchors": [
                {"id": "x1", "label": "empty concrete floor space", "x": 0.4, "y": 0.8, "activity": "standing", "posture": "seated_relaxed"},
                {"id": "x2", "label": "study desk", "x": 0.3, "y": 0.7, "activity": "seated_relaxed", "posture": "at_desk"},
            ],
        })
        res = scan_scene_image(img, "wallpaper", llm, force=True)  # type: ignore[arg-type]
        self.assertEqual(res["status"], "ok")
        anchors = res["scene"]["anchors"]
        self.assertEqual(len(anchors), 1)
        self.assertEqual(anchors[0]["label"], "Study Desk")
        self.assertNotEqual(anchors[0]["activity"], "seated_relaxed")

    def test_modal_edit_scene_ui_and_zero_external_urls(self) -> None:
        _st, raw = self._req("GET", "/")
        html = raw.decode("utf-8")
        for marker in (
            'id="apps-modal"',
            'id="apps-modal-backdrop"',
            'id="apps-manage-btn"',
            'id="world-edit-open"',
            'id="world-edit-back"',
            'id="worlds-level-edit"',
            "Edit Scene",
        ):
            self.assertIn(marker, html)
        self.assertNotIn("data/scenes/&lt;place&gt;/bg.jpg", html)

        vendor = STATIC_DIR / "vendor"
        for f in (p for p in STATIC_DIR.rglob("*") if p.is_file() and not p.is_relative_to(vendor)):
            text = f.read_text(encoding="utf-8")
            self.assertNotIn("http://", text, f"External http:// URL in {f.name}")
            self.assertNotIn("https://", text, f"External https:// URL in {f.name}")


if __name__ == "__main__":
    unittest.main()
