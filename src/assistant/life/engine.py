"""Time-aware ambient LifeEngine for Personal AI Companion."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from assistant.config import DEFAULT_LIFE_ROUTINES, Config


def time_slot_for_hour(hour: int) -> str:
    """Map local 24h hour (0-23) to one of 6 daily routine slots."""
    h = hour % 24
    if 5 <= h < 8:
        return "early_morning"
    if 8 <= h < 12:
        return "morning"
    if 12 <= h < 17:
        return "afternoon"
    if 17 <= h < 20:
        return "evening"
    if 20 <= h < 23:
        return "night"
    return "late_night"


class LifeEngine:
    """Computes Aria's current ambient routine state from local time and companion.json."""

    def __init__(
        self,
        cfg: Config,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.cfg = cfg
        self._now_fn = now_fn or datetime.now

    def snapshot(self, interaction_state: str = "idle") -> dict[str, Any]:
        """Return structured ambient state dict for UI/API and prompts."""
        now = self._now_fn()
        slot = time_slot_for_hour(now.hour)
        routines = self.cfg.life_routines or DEFAULT_LIFE_ROUTINES
        spec = routines.get(slot) or DEFAULT_LIFE_ROUTINES[slot]
        return {
            "time_slot": slot,
            "local_time": now.strftime("%a %H:%M"),
            "lighting": spec.get("lighting", "soft ambient light"),
            "scene_id": spec.get("scene_id", "cozy_lamp"),
            "activity": spec.get("activity", "resting nearby"),
            "mood": spec.get("mood", "calm"),
            "posture": spec.get("posture", "seated_relaxed"),
            "interaction_state": str(interaction_state or "idle").strip().lower() or "idle",
        }

    def prompt_note(self, interaction_state: str = "idle") -> str:
        """Return a crisp 1-line ambient awareness note for the system prompt."""
        if not self.cfg.life_enabled:
            return ""
        snap = self.snapshot(interaction_state=interaction_state)
        return (
            f"Ambient context ({snap['local_time']}, {snap['time_slot']}): "
            f"you are casually {snap['activity']} ({snap['lighting']}, mood: {snap['mood']}). "
            "Mention it naturally ONLY if asked what you're doing or during casual chat; "
            "never force it into coding or technical answers."
        )
