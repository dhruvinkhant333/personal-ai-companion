"""Offline unit tests for Milestone 9C (multi-world places, anchors, settings)."""

from __future__ import annotations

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

from assistant.actions.tools import register_default_tools  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.life import LifeEngine  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.permissions.registry import PermissionRegistry  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402


class _PlainTextLLM:
    model = "qwen3.5:4b"

    def chat_stream(self, messages, model=None, think=False, on_token=None, on_thinking=None):
        if on_token:
            on_token("Sounds good, heading there now.")
        return OllamaResult(ok=True, content="Sounds good, heading there now.", model=model or self.model)


class TestMilestone9C(unittest.TestCase):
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

    def test_life_engine_worlds_anchors_custom_and_prompt_note(self) -> None:
        # Custom world discovery + fg.png + scene.json override
        rooftop = self.root / "data" / "scenes" / "rooftop"
        rooftop.mkdir(parents=True)
        (rooftop / "bg.png").write_bytes(b"\x89PNGbg")
        (rooftop / "fg.png").write_bytes(b"\x89PNGfg")
        (rooftop / "scene.json").write_text(
            json.dumps({
                "label": "Rooftop",
                "ambient_mood": "breezy",
                "anchors": [{"id": "parapet", "label": "Parapet", "x": 0.4, "y": 0.7, "scale": 1.0, "posture": "leaning_back", "activity": "watching the city lights"}],
            }),
            encoding="utf-8",
        )
        eng = LifeEngine(self.cfg, now_fn=lambda: datetime(2026, 12, 25, 18, 30))
        snap_auto = eng.snapshot()
        self.assertEqual(snap_auto["mode"], "auto")
        self.assertEqual(snap_auto["place_id"], "beach")
        self.assertIn("Beach", eng.prompt_note())
        self.assertIn("watching the waves from the railing", eng.prompt_note())

        for pid in ("garden", "beach", "lab"):
            res = eng.set_place(pid)
            self.assertEqual(res["mode"], "manual")
            self.assertEqual(res["life"]["place_id"], pid)

        eng.set_place("home", "desk")
        moved = eng.interact("window")["life"]
        self.assertEqual(moved["anchor_id"], "window")
        self.assertEqual(moved["posture"], "relaxed_upright")
        self.assertIn("Home", eng.prompt_note())
        self.assertIn("watching the sky by the window", eng.prompt_note())

        # Custom place exposes bg_url and fg_url
        roof_snap = eng.set_place("rooftop")["life"]
        self.assertEqual(roof_snap["bg_url"], "/api/scenes/rooftop/bg.png")
        self.assertEqual(roof_snap["fg_url"], "/api/scenes/rooftop/fg.png")

        # Return to auto routine
        auto_back = eng.set_place("auto")
        self.assertEqual(auto_back["mode"], "auto")
        self.assertEqual(auto_back["life"]["place_id"], "beach")

        # move_place tool is read_only and updates live LifeEngine
        reg = PermissionRegistry(self.root, self.cfg.audit_log, confirm_cb=lambda _p: False)
        register_default_tools(reg, self.cfg, life=eng)
        tool_res = reg.execute("move_place", {"place": "lab", "anchor": "monitors"})
        self.assertTrue(tool_res["ok"])
        self.assertEqual(eng.snapshot()["place_id"], "lab")
        self.assertEqual(eng.snapshot()["anchor_id"], "monitors")

    def test_world_endpoints_and_token_guard(self) -> None:
        st, _h, raw = self._req("GET", "/api/world")
        self.assertEqual(st, 200)
        data = json.loads(raw.decode("utf-8"))
        place_ids = [p["id"] for p in data["places"]]
        for expected in ("home", "garden", "beach", "lab"):
            self.assertIn(expected, place_ids)

        # POST without token rejected
        self.assertEqual(self._req("POST", "/api/world/place", {"place": "beach"})[0], 403)
        self.assertEqual(self._req("POST", "/api/world/interact", {"anchor": "shore"})[0], 403)

        # Switch place + interact with valid token
        st2, _h2, raw2 = self._req("POST", "/api/world/place", {"place": "beach"}, token=self.token)
        self.assertEqual(st2, 200)
        d2 = json.loads(raw2.decode("utf-8"))
        self.assertEqual(d2["life"]["place_id"], "beach")
        self.assertEqual(d2["mode"], "manual")

        st3, _h3, raw3 = self._req("POST", "/api/world/interact", {"anchor": "shore"}, token=self.token)
        self.assertEqual(st3, 200)
        d3 = json.loads(raw3.decode("utf-8"))
        self.assertEqual(d3["life"]["anchor_id"], "shore")
        self.assertIn("shoreline", d3["life"]["activity"])

        # Unknown place/anchor return 400
        self.assertEqual(self._req("POST", "/api/world/place", {"place": "mars"}, token=self.token)[0], 400)
        self.assertEqual(self._req("POST", "/api/world/interact", {"anchor": "sofa"}, token=self.token)[0], 400)

    def test_nested_scene_serving_and_traversal_block(self) -> None:
        beach_dir = self.root / "data" / "scenes" / "beach"
        beach_dir.mkdir(parents=True)
        bg = b"\x89PNG\r\n\x1a\nbeach-bg"
        fg = b"\x89PNG\r\n\x1a\nbeach-fg"
        (beach_dir / "bg.png").write_bytes(bg)
        (beach_dir / "fg.png").write_bytes(fg)
        (beach_dir / "bad.txt").write_text("nope", encoding="utf-8")

        st, hdrs, raw = self._req("GET", "/api/scenes/beach/bg.png")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("Content-Type"), "image/png")
        self.assertEqual(raw, bg)
        self.assertEqual(self._req("GET", "/api/scenes/beach/fg.png")[2], fg)

        for bad in (
            "/api/scenes/../companion.json",
            "/api/scenes/beach/%2e%2e/companion.json",
            "/api/scenes/beach/../../companion.json",
            "/api/scenes/beach/.hidden.png",
            "/api/scenes/beach/bad.txt",
            "/api/scenes/beach/missing.png",
        ):
            with self.subTest(path=bad):
                code, _h, _r = self._req("GET", bad)
                self.assertIn(code, (400, 404))

    def test_settings_persists_to_data_companion_json(self) -> None:
        st0, _h0, raw0 = self._req("GET", "/api/settings")
        self.assertEqual(st0, 200)
        self.assertFalse(json.loads(raw0.decode("utf-8"))["desktop"]["confirm_open_app"])

        # Token required
        self.assertEqual(self._req("POST", "/api/settings", {"desktop": {"confirm_open_app": True}})[0], 403)

        st1, _h1, raw1 = self._req(
            "POST",
            "/api/settings",
            {"desktop": {"confirm_open_app": True}, "life": {"mode": "manual", "place": "garden"}},
            token=self.token,
        )
        self.assertEqual(st1, 200)
        res = json.loads(raw1.decode("utf-8"))
        self.assertTrue(res["settings"]["desktop"]["confirm_open_app"])
        self.assertEqual(res["world"]["life"]["place_id"], "garden")
        self.assertTrue(self.srv.bridge.cfg.desktop_confirm_open_app)

        saved_path = self.root / "data" / "companion.json"
        self.assertTrue(saved_path.is_file())
        saved = json.loads(saved_path.read_text(encoding="utf-8"))
        self.assertTrue(saved["desktop"]["confirm_open_app"])
        self.assertEqual(saved["life"]["place"], "garden")

    def test_unified_settings_ui_and_zero_external_urls(self) -> None:
        st, _h, raw = self._req("GET", "/")
        self.assertEqual(st, 200)
        html = raw.decode("utf-8")
        for marker in (
            'data-drawer-tab="settings"',
            'data-settings-sub="glass"',
            'data-settings-sub="worlds"',
            'data-settings-sub="assistant"',
            'id="text-opacity-range"',
            'id="world-auto-toggle"',
            'id="apps-manage-btn"',
            'id="reindex-btn"',
        ):
            self.assertIn(marker, html)
        self.assertNotIn('id="theme-toggle-btn"', html)

        tokens_css = (STATIC_DIR / "tokens.css").read_text(encoding="utf-8")
        self.assertIn("--text-alpha", tokens_css)
        settings_js = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
        self.assertIn("--text-alpha", settings_js)
        presence_js = (STATIC_DIR / "presence.js").read_text(encoding="utf-8")
        for world_fn in ("_drawHome", "_drawGarden", "_drawBeach", "_drawLab", "setWorld", "onInteract"):
            self.assertIn(world_fn, presence_js)

        vendor = STATIC_DIR / "vendor"
        for f in (p for p in STATIC_DIR.rglob("*") if p.is_file() and not p.is_relative_to(vendor)):
            text = f.read_text(encoding="utf-8")
            self.assertNotIn("http://", text, f"External http:// URL in {f.name}")
            self.assertNotIn("https://", text, f"External https:// URL in {f.name}")

    def test_chat_explicit_place_switch_emits_world_sse(self) -> None:
        self.srv.bridge._client_override = _PlainTextLLM()
        st, _h, raw = self._req("POST", "/api/chat", {"message": "Let's go to the beach."}, token=self.token)
        self.assertEqual(st, 200)
        sse = raw.decode("utf-8")
        self.assertIn("event: world", sse)
        world_events = []
        for blk in sse.split("\n\n"):
            if "event: world" in blk:
                for ln in blk.splitlines():
                    if ln.startswith("data:"):
                        world_events.append(json.loads(ln[5:].strip()))
        self.assertTrue(world_events)
        self.assertEqual(world_events[0]["life"]["place_id"], "beach")
        self.assertEqual(self.srv.bridge.life.snapshot()["place_id"], "beach")

        # Also check Hinglish switching to custom discovered place
        rooftop = self.root / "data" / "scenes" / "rooftop"
        rooftop.mkdir(parents=True)
        (rooftop / "bg.jpg").write_bytes(b"\xff\xd8\xffroof")
        st2, _h2, raw2 = self._req("POST", "/api/chat", {"message": "rooftop pe chalo"}, token=self.token)
        self.assertEqual(st2, 200)
        self.assertIn("event: world", raw2.decode("utf-8"))
        self.assertEqual(self.srv.bridge.life.snapshot()["place_id"], "rooftop")

    def test_pin_custom_anchor_and_reject_traversal(self) -> None:
        rooftop = self.root / "data" / "scenes" / "rooftop"
        rooftop.mkdir(parents=True)
        (rooftop / "bg.jpg").write_bytes(b"\xff\xd8\xffroof")

        # Token required
        self.assertEqual(self._req("POST", "/api/world/anchors", {"place": "rooftop", "label": "Window Seat", "x": 0.42, "y": 0.61})[0], 403)

        # Save anchor and verify persisted scene.json + live reload
        st, _h, raw = self._req(
            "POST",
            "/api/world/anchors",
            {"place": "rooftop", "label": "Window Seat", "x": 0.42, "y": 0.61, "activity": "watching the rain"},
            token=self.token,
        )
        self.assertEqual(st, 200)
        data = json.loads(raw.decode("utf-8"))
        roof = next(p for p in data["places"] if p["id"] == "rooftop")
        self.assertTrue(any(a["id"] == "window_seat" and a["x"] == 0.42 and a["y"] == 0.61 for a in roof["anchors"]))

        saved_json = json.loads((rooftop / "scene.json").read_text(encoding="utf-8"))
        self.assertTrue(any(a["label"] == "Window Seat" for a in saved_json["anchors"]))

        # Reload with fresh LifeEngine instance
        fresh = LifeEngine(self.cfg)
        fresh_roof = next(p for p in fresh.list_places() if p["id"] == "rooftop")
        self.assertTrue(any(a["id"] == "window_seat" for a in fresh_roof["anchors"]))

        # Invalid/traversal place_id rejected with 400
        for bad_place in ("../etc", "..", "a/b", ".hidden", ""):
            if bad_place == "":
                continue
            with self.subTest(place=bad_place):
                code, _h2, _r2 = self._req(
                    "POST",
                    "/api/world/anchors",
                    {"place": bad_place, "label": "Bad Spot", "x": 0.5, "y": 0.5},
                    token=self.token,
                )
                self.assertEqual(code, 400)

        # Delete custom anchor works cleanly
        st_del, _hd, raw_del = self._req("DELETE", "/api/world/anchors/rooftop/window_seat", token=self.token)
        self.assertEqual(st_del, 200)
        roof_after = next(p for p in json.loads(raw_del.decode("utf-8"))["places"] if p["id"] == "rooftop")
        self.assertFalse(any(a["id"] == "window_seat" for a in roof_after["anchors"]))


if __name__ == "__main__":
    unittest.main()
