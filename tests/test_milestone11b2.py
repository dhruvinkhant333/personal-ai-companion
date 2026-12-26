"""Offline unit tests for Milestone 11B-2 (.vrma loader, Mode B 3D worlds, router negation guard)."""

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

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.ui.intent_router import route_turn_intent  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402


class Milestone11B2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "companion.json").write_text(
            json.dumps({"persona": {"name": "Aria"}, "voice": {"provider": "edge", "model": "en-IN-NeerjaNeural"}}),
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

    def _req(self, method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict[str, str], bytes]:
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
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()

    def test_traversal_safe_model_and_animation_routes(self) -> None:
        # Empty animations list when folder missing
        st0, _h0, raw0 = self._req("GET", "/api/entities/aria/animations")
        self.assertEqual(st0, 200)
        self.assertEqual(json.loads(raw0.decode("utf-8"))["animations"], [])

        # Seed valid .vrma and non-.vrma files
        anim_dir = self.cfg.data_dir / "entities" / "aria" / "animations"
        anim_dir.mkdir(parents=True)
        vrma_bytes = b"glTF\x02\x00\x00\x00VRMA"
        (anim_dir / "idle.vrma").write_bytes(vrma_bytes)
        (anim_dir / "ignore.txt").write_text("nope", encoding="utf-8")

        st1, _h1, raw1 = self._req("GET", "/api/entities/aria/animations")
        self.assertEqual(st1, 200)
        self.assertEqual(json.loads(raw1.decode("utf-8"))["animations"], ["idle.vrma"])

        st2, hdr2, raw2 = self._req("GET", "/api/entities/aria/animations/idle.vrma")
        self.assertEqual(st2, 200)
        self.assertIn("gltf", hdr2.get("content-type", ""))
        self.assertEqual(raw2, vrma_bytes)

        # Reject traversal and non-.vrma
        for bad in (
            "/api/entities/aria/animations/ignore.txt",
            "/api/entities/aria/animations/../entity.json",
            "/api/entities/aria/animations/%2e%2e/entity.json",
            "/api/entities/aria/animations/%2e%2e%2fentity.json",
            "/api/entities/../animations",
            "/api/entities/%2e%2e/animations",
        ):
            self.assertIn(self._req("GET", bad)[0], (400, 404), f"Expected 400/404 for {bad}")
        self.assertEqual(self._req("GET", "/api/entities/aria/animations/missing.vrma")[0], 404)

        # Seed valid scene.glb & verify /api/scenes/<place>/model
        studio = self.cfg.data_dir / "scenes" / "studio"
        studio.mkdir(parents=True)
        glb_bytes = b"glTF\x02\x00\x00\x00SCENE"
        (studio / "scene.glb").write_bytes(glb_bytes)

        stm, hdrm, rawm = self._req("GET", "/api/scenes/studio/model")
        self.assertEqual(stm, 200)
        self.assertIn("gltf", hdrm.get("content-type", ""))
        self.assertEqual(rawm, glb_bytes)
        self.assertEqual(self._req("GET", "/api/scenes/home/model")[0], 404)
        for bad_m in (
            "/api/scenes/../model",
            "/api/scenes/%2e%2e/model",
            "/api/scenes/..%2fetc/model",
            "/api/scenes/studio/not_a_model.txt",
        ):
            self.assertIn(self._req("GET", bad_m)[0], (400, 404), f"Expected 400/404 for {bad_m}")

    def test_place_discovery_render_modes_and_toggle(self) -> None:
        # Wallpaper-only rooftop stays 2d; GLB-only folder auto-discovers as 3d_glb; home defaults 3d_starter
        rooftop = self.cfg.data_dir / "scenes" / "rooftop"
        rooftop.mkdir(parents=True)
        (rooftop / "bg.jpg").write_bytes(b"\xff\xd8\xffroof")

        loft = self.cfg.data_dir / "scenes" / "loft"
        loft.mkdir(parents=True)
        (loft / "scene.glb").write_bytes(b"glTF\x02\x00\x00\x00LOFT")

        st, _h, raw = self._req("GET", "/api/worlds")
        self.assertEqual(st, 200)
        places = {p["id"]: p for p in json.loads(raw.decode("utf-8"))["places"]}
        self.assertEqual(places["home"]["render_mode"], "3d_starter")
        self.assertFalse(places["home"]["has_glb"])
        self.assertGreaterEqual(len(places["home"]["anchors_3d"]), 3)
        self.assertEqual(places["rooftop"]["render_mode"], "2d")
        self.assertFalse(places["rooftop"]["has_glb"])
        self.assertEqual(places["loft"]["render_mode"], "3d_glb")
        self.assertTrue(places["loft"]["has_glb"])

        # CSRF required for POST /api/worlds/mode
        self.assertEqual(self._req("POST", "/api/worlds/mode", {"place": "home", "render_mode": "2d"})[0], 403)

        # Toggle home -> 2d (persisted in scene.json)
        st2, _h2, raw2 = self._req("POST", "/api/worlds/mode", {"place": "home", "render_mode": "2d"}, token=self.token)
        self.assertEqual(st2, 200)
        p2 = {p["id"]: p for p in json.loads(raw2.decode("utf-8"))["places"]}
        self.assertEqual(p2["home"]["render_mode"], "2d")
        saved = json.loads((self.cfg.data_dir / "scenes" / "home" / "scene.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["render_mode"], "2d")

        # Toggle back -> 3d_starter
        st3, _h3, raw3 = self._req("POST", "/api/worlds/mode", {"place": "home", "render_mode": "3d_starter"}, token=self.token)
        self.assertEqual(st3, 200)
        p3 = {p["id"]: p for p in json.loads(raw3.decode("utf-8"))["places"]}
        self.assertEqual(p3["home"]["render_mode"], "3d_starter")

        # Cannot override 3d_glb folder
        self.assertEqual(self._req("POST", "/api/worlds/mode", {"place": "loft", "render_mode": "2d"}, token=self.token)[0], 400)

    def test_intent_router_negation_and_camera_guards(self) -> None:
        places = [{"id": "home", "anchors": [{"id": "desk"}, {"id": "bed"}]}]
        anchors = places[0]["anchors"]

        class _BadSpeechLLM:
            def chat(self, *_a, **_kw):
                return OllamaResult(ok=True, content=json.dumps({"s": "r"}))

        for phrase in ("don't speak, explain dicts", "bolna mat, bas text mein python samjhao"):
            got = route_turn_intent(_BadSpeechLLM(), phrase, places, anchors)
            self.assertEqual(got["speak_mode"], "none", f"Negation guard failed on {phrase!r}")

        class _LeakyCamLLM:
            def chat(self, *_a, **_kw):
                return OllamaResult(ok=True, content=json.dumps({"c": "out"}))

        got_cam = route_turn_intent(_LeakyCamLLM(), "go back", places, anchors)
        self.assertEqual(got_cam["camera"], "room")
        self.assertEqual(got_cam["clean_prompt"], "")

    def test_static_audit_mode_b_and_vrma(self) -> None:
        url_re = re.compile(r"https?://", re.IGNORECASE)
        world_src = (STATIC_DIR / "world_3d.js").read_text(encoding="utf-8")
        stage_src = (STATIC_DIR / "vrm_stage.js").read_text(encoding="utf-8")
        motion_src = (STATIC_DIR / "vrm_motion.js").read_text(encoding="utf-8")
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

        for name, src in (("world_3d.js", world_src), ("vrm_stage.js", stage_src), ("vrm_motion.js", motion_src), ("index.html", html_src)):
            self.assertIsNone(url_re.search(src), f"External URL found in {name}")

        self.assertLessEqual(len(world_src.splitlines()), 320)
        self.assertLessEqual(len(motion_src.splitlines()), 220)
        self.assertIn('from "./world_3d.js"', stage_src)
        self.assertIn('from "./vrm_motion.js"', stage_src)
        self.assertIn('"@pixiv/three-vrm-animation": "/static/vendor/three-vrm-animation.module.min.js"', html_src)
        self.assertTrue((STATIC_DIR / "vendor" / "three-vrm-animation.module.min.js").is_file())

        for tok in ("MeshToonMaterial", "EdgesGeometry", "1024", "dispose", "buildStarterAnimeRoom", "loadGlbToonWorld"):
            self.assertIn(tok, world_src)
        for tok in ("AnimationMixer", "VRMAnimationLoaderPlugin", "createVRMAnimationClip", "0.35"):
            self.assertIn(tok, motion_src)

    def test_view3d_persistence_chair_mapping_and_3d_pin_audit(self) -> None:
        from assistant.ui.server import _detect_explicit_place_request, _short_voice_tool_reply

        # (a) POST /api/worlds/view3d requires CSRF token, persists to scene.json, exposed in GET /api/worlds
        payload = {"place": "home", "cam_pos": [0.25, 1.8, 4.1], "cam_target": [0.1, 0.9, -0.8], "floor_offset": -0.14, "model_scale": 1.2}
        self.assertEqual(self._req("POST", "/api/worlds/view3d", payload)[0], 403)
        st, _h, raw = self._req("POST", "/api/worlds/view3d", payload, token=self.token)
        self.assertEqual(st, 200)
        saved = json.loads((self.cfg.data_dir / "scenes" / "home" / "scene.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["view_3d"]["cam_pos"], [0.25, 1.8, 4.1])
        self.assertEqual(saved["view_3d"]["floor_offset"], -0.14)
        self.assertEqual(saved["view_3d"]["model_scale"], 1.2)
        gw = json.loads(self._req("GET", "/api/worlds")[2].decode("utf-8"))
        home_p = next(p for p in gw["places"] if p["id"] == "home")
        self.assertEqual(home_p["view_3d"]["cam_target"], [0.1, 0.9, -0.8])
        # Reset clears view_3d
        st_r, _hr, _rr = self._req("POST", "/api/worlds/view3d", {"place": "home", "reset": True}, token=self.token)
        self.assertEqual(st_r, 200)
        saved_after = json.loads((self.cfg.data_dir / "scenes" / "home" / "scene.json").read_text(encoding="utf-8"))
        self.assertNotIn("view_3d", saved_after)

        # (b) Moving to chair/desk/kursi/cher resolves to study_desk/desk (never bed) and clean ack
        self.srv.bridge.life.save_custom_anchor("home", "Study Desk", 0.6, 0.6, activity="working", posture="at_desk")
        self.srv.bridge.life.set_place("home", "bed")
        for phrase in ("to chair pe baitho", "cher petho", "kursi pe baitho", "go to the desk"):
            hit = _detect_explicit_place_request(phrase, self.srv.bridge.life)
            self.assertIsNotNone(hit, f"Expected move_place for {phrase!r}")
            self.assertIn(hit[1].get("anchor"), ("desk", "study_desk"), f"Wrong anchor for {phrase!r}: {hit}")
        class _WrongBedLLM:
            def chat(self, *_a, **_kw):
                return OllamaResult(ok=True, content=json.dumps({"an": "bed"}))
        routed_chair = route_turn_intent(_WrongBedLLM(), "to chair pe baitho", [{"id": "home", "anchors": [{"id": "study_desk"}, {"id": "bed"}]}], [{"id": "study_desk"}, {"id": "bed"}])
        self.assertEqual(routed_chair["move_anchor"], "study_desk")
        for anc in ("desk", "study_desk", "chair"):
            for lg in ("en", "hinglish"):
                ack = _short_voice_tool_reply("move_place", {"anchor": anc}, {"ok": True}, lg)
                self.assertNotIn("rest your head", ack.lower())
                self.assertNotIn("bed", ack.lower())

        # (c) Static verification of Mode B fixes & zero external URLs
        url_re = re.compile(r"https?://", re.IGNORECASE)
        world_src = (STATIC_DIR / "world_3d.js").read_text(encoding="utf-8")
        stage_src = (STATIC_DIR / "vrm_stage.js").read_text(encoding="utf-8")
        pres_src = (STATIC_DIR / "presence.js").read_text(encoding="utf-8")
        set_src = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
        for name, src in (("world_3d.js", world_src), ("vrm_stage.js", stage_src), ("presence.js", pres_src), ("settings.js", set_src)):
            self.assertIsNone(url_re.search(src), f"External URL found in {name}")
        self.assertIn("Raycaster", world_src)
        self.assertIn("detectWalkableFloorY", world_src)
        self.assertIn(".project(this._camera)", stage_src)
        self.assertIn("/api/worlds/view3d", set_src)
        self.assertIn("_applyProjectedPins", pres_src)


if __name__ == "__main__":
    unittest.main()
