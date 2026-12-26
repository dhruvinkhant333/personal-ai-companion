"""Offline unit tests for Milestone 11B-3 (game-engine controller, spring-arm camera, click-to-walk)."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.ui.server import STATIC_DIR  # noqa: E402


class Milestone11B3Tests(unittest.TestCase):
    def test_game_engine_controller_and_spring_arm_static_audit(self) -> None:
        url_re = re.compile(r"https?://", re.IGNORECASE)
        world_src = (STATIC_DIR / "world_3d.js").read_text(encoding="utf-8")
        stage_src = (STATIC_DIR / "vrm_stage.js").read_text(encoding="utf-8")
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        pres_src = (STATIC_DIR / "presence.js").read_text(encoding="utf-8")

        for name, src in (("world_3d.js", world_src), ("vrm_stage.js", stage_src), ("index.html", html_src), ("presence.js", pres_src)):
            self.assertIsNone(url_re.search(src), f"External URL found in {name}")

        # True-scale .glb + safe spawn + grounded movement + obstacle probe + fog + VRAM cap + dispose
        self.assertLessEqual(len(world_src.splitlines()), 320)
        for tok in (
            "findSafeSpawnPoint",
            "sampleGroundY",
            "probeObstacle",
            "colliders",
            "span > 120",
            "span < 1.8",
            "1024",
            "disposeWorld",
        ):
            self.assertIn(tok, world_src, f"Missing {tok!r} in world_3d.js")

        # Spring-arm camera obstruction raycast, FogExp2, click-to-walk (< 6px threshold)
        for tok in (
            "sampleGroundY",
            "probeObstacle",
            "FogExp2",
            "this._camRay",
            "hit.distance - 0.25",
            "moved < 6",
            'setPosture("walk")',
            "setPinActive",
        ):
            self.assertIn(tok, stage_src, f"Missing {tok!r} in vrm_stage.js")

        # Raycasts must be gated behind this._walking (zero idle raycast churn)
        self.assertIn("if (this._walking)", stage_src)
        # Optional floor fine-tune demoted under <details>
        self.assertIn("Optional Floor Fine-Tune", html_src)
        self.assertIn("setPinActive", pres_src)


if __name__ == "__main__":
    unittest.main()
