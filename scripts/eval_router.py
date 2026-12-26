"""Standalone live evaluator for the micro-intent router against local Ollama."""

from __future__ import annotations

import sys, time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import load_config  # noqa: E402
from assistant.models.ollama_client import OllamaClient  # noqa: E402
from assistant.ui.intent_router import route_turn_intent  # noqa: E402

PLACES: list[dict[str, Any]] = [
    {"id": "home", "anchors": [{"id": "desk"}, {"id": "window"}, {"id": "bed"}]},
    {"id": "garden", "anchors": [{"id": "bench"}, {"id": "plants"}, {"id": "path"}]},
    {"id": "beach", "anchors": [{"id": "railing"}, {"id": "shore"}]},
    {"id": "lab", "anchors": [{"id": "workbench"}, {"id": "monitors"}]},
]
ANCHORS = PLACES[0]["anchors"]

# (prompt, expected_checks_dict)
CASES: list[tuple[str, dict[str, Any]]] = [
    ("explain tuple with voice", {"speak_mode": "speak_reply", "camera": "keep"}),
    ("go back and explain list with voice", {"speak_mode": "speak_reply", "camera": "room"}),
    ("come close and say leo", {"speak_mode": "say_exact", "camera": "closeup"}),
    ("speak agian", {"speak_mode": "repeat_last"}),
    ("dobara bol ke sunao", {"speak_mode": "repeat_last"}),
    ("ek baar aur suna", {"speak_mode": "repeat_last"}),
    ("come close", {"speak_mode": "none", "camera": "closeup", "clean_prompt": ""}),
    ("go back", {"speak_mode": "none", "camera": "room", "clean_prompt": ""}),
    ("explain neural networks", {"speak_mode": "none", "camera": "keep"}),
    ("don't speak, explain dicts", {"speak_mode": "none"}),
    ("bolna mat, bas text mein python samjhao", {"speak_mode": "none"}),
    ("explain sets silently", {"speak_mode": "none"}),
    ("how does voice recognition work?", {"speak_mode": "none", "camera": "keep"}),
    ("say I have a list of numbers", {"speak_mode": "none", "camera": "keep"}),
    ("my laptop is close to crashing", {"speak_mode": "none", "camera": "keep"}),
    ("aawaz mein samjha neural networks", {"speak_mode": "speak_reply"}),
    ("bas hey leo bol de", {"speak_mode": "say_exact"}),
    ("go back to the bed and explain sets silently", {"speak_mode": "none", "camera": "room", "move_anchor": "bed"}),
]


def _check(got: dict[str, Any], expect: dict[str, Any]) -> tuple[bool, list[str]]:
    errs = []
    for k, want in expect.items():
        actual = got.get(k)
        if actual != want:
            errs.append(f"{k}: got {actual!r} want {want!r}")
    return (not errs), errs


def main() -> int:
    cfg = load_config()
    cli = OllamaClient(
        endpoint=cfg.endpoint, model=cfg.model, num_ctx=cfg.num_ctx,
        num_predict=cfg.num_predict, timeout_s=cfg.timeout_s, temperature=cfg.temperature,
    )
    print(f"Evaluating {len(CASES)} cases on {cfg.model} ({cfg.endpoint}, num_ctx={cfg.num_ctx})...\n")
    passed = 0
    total_ms = 0
    for idx, (prompt, expect) in enumerate(CASES, 1):
        t0 = time.monotonic()
        got = route_turn_intent(cli, prompt, PLACES, ANCHORS, is_voice_turn=False)
        ms = int((time.monotonic() - t0) * 1000.0)
        total_ms += ms
        ok, errs = _check(got, expect)
        if ok:
            passed += 1
            print(f"  [{idx:02d}/{len(CASES)}] PASS ({ms}ms)  {prompt!r}")
        else:
            print(f"  [{idx:02d}/{len(CASES)}] FAIL ({ms}ms)  {prompt!r} -> {'; '.join(errs)} | got={got}")
    avg = total_ms // max(1, len(CASES))
    print(f"\nScore: {passed}/{len(CASES)} passed | avg latency: {avg}ms | total: {total_ms}ms")
    return 0 if passed == len(CASES) else 1


if __name__ == "__main__":
    raise SystemExit(main())