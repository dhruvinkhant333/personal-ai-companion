"""Offline unit tests for Milestone 9B (Liquid Glass living-room dashboard)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.knowledge.index import should_query_knowledge  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402


class TestMilestone9B(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        self.scenes_dir = self.root / "data" / "scenes"
        (self.root / "companion.json").write_text('{"persona": {"name": "Aria"}}', encoding="utf-8")
        self.cfg = Config(workspace_root=self.root)
        self.srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0)
        self.srv.bridge.scheduler.stop()
        self.port = self.srv.server_address[1]
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._thread.join(timeout=2)
        self._tmp.cleanup()

    def _get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path)
        resp = conn.getresponse()
        data = resp.read()
        hdrs = dict(resp.getheaders())
        conn.close()
        return resp.status, hdrs, data

    def test_scenes_list_filters_valid_images(self) -> None:
        self.assertTrue(self.scenes_dir.is_dir())
        self.assertTrue((self.scenes_dir / "README.txt").is_file())
        st0, _h0, r0 = self._get("/api/scenes")
        self.assertEqual(st0, 200)
        self.assertEqual(json.loads(r0.decode("utf-8"))["scenes"], [])

        (self.scenes_dir / "room.png").write_bytes(b"\x89PNG\r\n\x1a\nroom")
        (self.scenes_dir / "evening.webp").write_bytes(b"RIFFwebp")
        (self.scenes_dir / "aria_idle.jpg").write_bytes(b"\xff\xd8\xffjpeg")
        (self.scenes_dir / ".hidden.png").write_bytes(b"\x89PNGhidden")
        (self.scenes_dir / "notes.txt").write_text("ignore me", encoding="utf-8")
        (self.scenes_dir / "script.js").write_text("alert(1)", encoding="utf-8")
        sub = self.scenes_dir / "nested"
        sub.mkdir()
        (sub / "deep.png").write_bytes(b"\x89PNGnested")

        st, _h, raw = self._get("/api/scenes")
        self.assertEqual(st, 200)
        scenes = json.loads(raw.decode("utf-8"))["scenes"]
        self.assertEqual(scenes, ["aria_idle.jpg", "evening.webp", "room.png"])

    def test_scene_file_serves_valid_and_blocks_traversal(self) -> None:
        fake_png = b"\x89PNG\r\n\x1a\ncozy"
        (self.scenes_dir / "cozy_lamp.png").write_bytes(fake_png)
        (self.scenes_dir / "bad.txt").write_text("nope", encoding="utf-8")

        st, hdrs, raw = self._get("/api/scenes/cozy_lamp.png")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Type"), "image/png")
        self.assertEqual(raw, fake_png)

        self.assertEqual(self._get("/api/scenes/missing.png")[0], 404)
        for bad in (
            "/api/scenes/../companion.json",
            "/api/scenes/%2e%2e/companion.json",
            "/api/scenes/%2e%2e%2fcompanion.json",
            "/api/scenes/..%2f..%2fetc%2fpasswd",
            "/api/scenes/.hidden.png",
            "/api/scenes/bad.txt",
            "/api/scenes/nested/file.png",
        ):
            with self.subTest(path=bad):
                code, _h, _r = self._get(bad)
                self.assertIn(code, (400, 404))

    def test_index_html_hooks_and_zero_external_urls(self) -> None:
        st, hdrs, raw = self._get("/")
        self.assertEqual(st, 200)
        self.assertIn("text/html", hdrs.get("Content-Type", ""))
        html = raw.decode("utf-8")
        for marker in (
            'id="room-stage"',
            'id="chat-panel"',
            'liquid-glass',
            'id="clean-view-btn"',
            'id="restore-ui-btn"',
            'id="glass-drawer"',
            'id="tab-learned"',
            'id="reflect-btn"',
            'data-drawer-tab="memory"',
            'data-drawer-tab="learned"',
            'data-drawer-tab="reminders"',
            'data-drawer-tab="settings"',
            'id="tab-settings"',
            'data-settings-sub="glass"',
            'data-settings-sub="worlds"',
            'data-settings-sub="assistant"',
            'id="glass-opacity-range"',
            'id="glass-blur-range"',
            'id="bubble-opacity-range"',
            'id="text-opacity-range"',
            'id="glass-reset-btn"',
            'id="life-subtitle"',
            'glass-panel',
            'id="drawer-title"',
        ):
            self.assertIn(marker, html)
        self.assertNotIn("data-drawer-switch", html)

        tokens_css = (STATIC_DIR / "tokens.css").read_text(encoding="utf-8")
        for tok in ("--glass-rgb", "--bubble-rgb", "--text-rgb", "--glass-alpha", "--glass-blur", "--bubble-alpha", "--text-alpha"):
            self.assertIn(tok, tokens_css)
        settings_js = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
        for ref in ("--glass-alpha", "--glass-blur", "--bubble-alpha", "--text-alpha", "companion_glass"):
            self.assertIn(ref, settings_js)

        # No backdrop-filter on individual .bubble elements
        css = (STATIC_DIR / "layout.css").read_text(encoding="utf-8")
        bubble_block = css.split(".bubble {", 1)[1].split("}", 1)[0]
        self.assertNotIn("backdrop-filter", bubble_block)

        # Zero external URLs across non-vendor static files
        vendor = STATIC_DIR / "vendor"
        static_files = [p for p in STATIC_DIR.rglob("*") if p.is_file() and not p.is_relative_to(vendor)]
        self.assertGreaterEqual(len(static_files), 5)
        for f in static_files:
            text = f.read_text(encoding="utf-8")
            self.assertNotIn("http://", text, f"External http:// URL in {f.name}")
            self.assertNotIn("https://", text, f"External https:// URL in {f.name}")

    def test_should_query_knowledge_gate(self) -> None:
        for casual in (
            "don't ask me for permission to open calculator",
            "when I ask you to debug, skip the intro",
            "open calculator",
            "open terminal",
            "hello aria",
            "remember that I like chai",
        ):
            with self.subTest(casual=casual):
                self.assertFalse(should_query_knowledge(casual))

        for code_q in (
            "where is PermissionRegistry defined in src/assistant?",
            "how does server.py handle /api/life?",
            "bhai mere project mein whisper model kaise select hota hai?",
            "check `companion.json` settings",
            "got a traceback in chat loop",
        ):
            with self.subTest(code_q=code_q):
                self.assertTrue(should_query_knowledge(code_q))


if __name__ == "__main__":
    unittest.main()
