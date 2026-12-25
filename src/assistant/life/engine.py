"""Multi-world, time-aware ambient LifeEngine for Personal AI Companion."""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from assistant.config import DEFAULT_LIFE_ROUTINES, DEFAULT_LIFE_WORLDS, Config

_SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")


def _validate_id(raw: str, kind: str) -> str:
    val = str(raw or "").strip().lower()
    if not val or ".." in val or not _SAFE_ID_RE.match(val):
        raise ValueError(f"Invalid {kind} id: '{raw}'.")
    return val


def _slugify_id(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(label or "").strip().lower()).strip("_")[:40]
    return slug if slug and _SAFE_ID_RE.match(slug) else "object"

_SCENE_EXTS = (".webp", ".png", ".jpg", ".jpeg")
_AUTO_SLOT_WORLD: dict[str, tuple[str, str]] = {
    "early_morning": ("home", "window"),
    "morning": ("garden", "bench"),
    "afternoon": ("lab", "workbench"),
    "evening": ("beach", "railing"),
    "night": ("home", "desk"),
    "late_night": ("home", "bed"),
}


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


def _find_place_asset(folder: Path, place_id: str, stem: str) -> str | None:
    if not folder.is_dir():
        return None
    for ext in _SCENE_EXTS:
        cand = folder / f"{stem}{ext}"
        if cand.is_file():
            return f"/api/scenes/{quote(place_id)}/{quote(cand.name)}"
    return None


_POSTURE_PHRASES: dict[str, str] = {
    "seated_relaxed": "relaxing nearby",
    "standing_window": "taking in the view",
    "at_desk": "working at the desk",
    "seated_alert": "working at the desk",
    "seated_cozy": "relaxing quietly",
    "seated_focused": "checking the setup",
    "standing_focused": "sketching out ideas",
    "standing_relaxed": "taking a quiet breather",
    "relaxed_upright": "taking in the view",
    "leaning_back": "winding down nearby",
    "leaning_in": "tending to things nearby",
    "soft_rest": "resting quietly on standby",
}
_RAW_ENUM_RE = re.compile(r"^[a-z]+(?:_[a-z]+)+$")


def _human_activity(raw_activity: Any, posture: str = "", label: str = "") -> str:
    txt = " ".join(str(raw_activity or "").split()).strip()
    low = txt.lower()
    if not txt or low in _POSTURE_PHRASES or _RAW_ENUM_RE.match(low):
        if low in _POSTURE_PHRASES:
            return _POSTURE_PHRASES[low]
        p_low = str(posture or "").strip().lower()
        if p_low in _POSTURE_PHRASES:
            return _POSTURE_PHRASES[p_low]
        if label:
            return f"spending time near the {label.lower()}"
        return "relaxing nearby"
    return txt


def _norm_anchor(raw: dict[str, Any]) -> dict[str, Any] | None:
    aid = str(raw.get("id") or "").strip().lower()
    if not aid:
        return None
    def _num(key: str, default: float, lo: float, hi: float) -> float:
        try:
            v = float(raw.get(key, default))
        except (TypeError, ValueError):
            v = default
        return round(max(lo, min(hi, v)), 3)
    label = str(raw.get("label") or aid.replace("_", " ").title()).strip()
    posture = str(raw.get("posture") or "seated_relaxed").strip()
    return {
        "id": aid,
        "label": label,
        "x": _num("x", 0.31, 0.05, 0.95),
        "y": _num("y", 0.72, 0.15, 0.96),
        "scale": _num("scale", 1.0, 0.5, 1.6),
        "posture": posture,
        "activity": _human_activity(raw.get("activity"), posture=posture, label=label),
    }


def _safe_scene_json(folder: Path) -> dict[str, Any]:
    path = folder / "scene.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


class LifeEngine:
    """Computes Aria's current world, interactive anchor, and ambient routine state."""

    def __init__(self, cfg: Config, now_fn: Callable[[], datetime] | None = None) -> None:
        self.cfg = cfg
        self._now_fn = now_fn or datetime.now
        self._lock = threading.Lock()
        init_mode = (getattr(cfg, "life_mode", "auto") or "auto").strip().lower()
        self.mode = init_mode if init_mode in {"auto", "manual"} else "auto"
        self.place_id = (getattr(cfg, "life_place", "home") or "home").strip().lower()
        self.anchor_id: str | None = None
        self.hidden_places: set[str] = {str(p).strip().lower() for p in getattr(cfg, "life_hidden_places", ()) if str(p).strip()}
        self.folders_only: bool = bool(getattr(cfg, "life_folders_only", False))
        self._idle_since: float = time.monotonic()

    def _has_real_scene(self, pid: str, scenes_dir: Path) -> bool:
        if _find_place_asset(scenes_dir / pid, pid, "bg"):
            return True
        if pid == "home" and scenes_dir.is_dir():
            return any((scenes_dir / f"room{ext}").is_file() for ext in _SCENE_EXTS)
        return False

    def place_bg_file(self, place_id: str) -> Path | None:
        """Return the local filesystem path for a place's background image, if any."""
        pid = _validate_id(place_id, "place")
        scenes_dir = (self.cfg.data_dir / "scenes").resolve()
        folder = (scenes_dir / pid).resolve()
        if folder.is_relative_to(scenes_dir) and folder.is_dir():
            for ext in _SCENE_EXTS:
                cand = folder / f"bg{ext}"
                if cand.is_file():
                    return cand
        if pid == "home" and scenes_dir.is_dir():
            for ext in _SCENE_EXTS:
                cand = scenes_dir / f"room{ext}"
                if cand.is_file():
                    return cand
        return None

    def _record_habit(self, place_id: str, anchor_id: str) -> None:
        db_path = self.cfg.memory_db_path
        if not db_path.parent.exists():
            return
        try:
            from assistant.memory.store import MemoryStore
            slot = time_slot_for_hour(self._now_fn().hour)
            with MemoryStore(db_path) as ms:
                ms.record_place_visit(slot, place_id, anchor_id)
        except Exception:
            pass

    def _preferred_habit(self, slot: str, places: dict[str, dict[str, Any]]) -> tuple[str, str] | None:
        db_path = self.cfg.memory_db_path
        if not db_path.is_file():
            return None
        try:
            from assistant.memory.store import MemoryStore
            with MemoryStore(db_path) as ms:
                return ms.preferred_place_for_slot(slot, places)
        except Exception:
            return None

    def _discover_places(self, *, include_hidden: bool = False) -> dict[str, dict[str, Any]]:
        worlds_cfg = getattr(self.cfg, "life_worlds", None) or DEFAULT_LIFE_WORLDS
        scenes_dir = self.cfg.data_dir / "scenes"
        places: dict[str, dict[str, Any]] = {}

        def _register(pid: str, base: dict[str, Any], *, custom: bool) -> None:
            folder = scenes_dir / pid
            override = _safe_scene_json(folder)
            raw_anchors = override.get("anchors") if isinstance(override.get("anchors"), list) else base.get("anchors", [])
            anchors = [a for r in raw_anchors if isinstance(r, dict) and (a := _norm_anchor(r)) is not None]
            if not anchors:
                anchors = [_norm_anchor({"id": "center", "label": "Center", "x": 0.31, "y": 0.72, "scale": 1.0, "posture": "relaxed_upright", "activity": f"relaxing in {pid.replace('_', ' ')}"})]  # type: ignore[list-item]
            bg_url = _find_place_asset(folder, pid, "bg")
            fg_url = _find_place_asset(folder, pid, "fg")
            sprites = sorted(
                f"/api/scenes/{quote(pid)}/{quote(p.name)}"
                for p in (folder.iterdir() if folder.is_dir() else ())
                if p.is_file() and not p.name.startswith(".") and p.stem.lower().startswith("aria") and p.suffix.lower() in _SCENE_EXTS
            )
            places[pid] = {
                "id": pid,
                "label": str(override.get("label") or base.get("label") or pid.replace("_", " ").title()).strip(),
                "description": str(override.get("description") or base.get("description") or "").strip(),
                "ambient_mood": str(override.get("ambient_mood") or base.get("ambient_mood") or "calm").strip(),
                "anchors": anchors,
                "bg_url": bg_url,
                "fg_url": fg_url,
                "sprites": sprites,
                "custom": custom,
                "auto_scanned": bool(override.get("auto_scanned", False)),
                "has_scene_json": (folder / "scene.json").is_file(),
            }

        for pid, spec in worlds_cfg.items():
            key = str(pid).strip().lower()
            if key and isinstance(spec, dict):
                _register(key, spec, custom=False)

        if scenes_dir.is_dir():
            for child in sorted(scenes_dir.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                pid = child.name.strip().lower()
                if not pid or pid in places:
                    continue
                if _find_place_asset(child, pid, "bg"):
                    _register(pid, {"label": pid.replace("_", " ").title(), "description": f"Custom scene ({pid})", "ambient_mood": "calm", "anchors": []}, custom=True)

        if not include_hidden:
            with self._lock:
                folders_only = self.folders_only
                hidden = set(self.hidden_places)
            if folders_only:
                backed = {pid: p for pid, p in places.items() if self._has_real_scene(pid, scenes_dir)}
                if backed:
                    places = backed
                elif "home" in places:
                    places = {"home": places["home"]}
            visible = {pid: p for pid, p in places.items() if pid not in hidden}
            if visible:
                places = visible
        return places

    def list_places(self) -> list[dict[str, Any]]:
        """Return all built-in and auto-discovered custom places."""
        return list(self._discover_places().values())

    def _resolve_active(self, slot: str, places: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any], dict[str, Any]]:
        with self._lock:
            mode, cur_place, cur_anchor = self.mode, self.place_id, self.anchor_id
        if mode == "auto":
            pref = self._preferred_habit(slot, places)
            if pref is not None:
                pid, want_anchor = pref
                place = places[pid]
                anchor = next((a for a in place["anchors"] if a["id"] == want_anchor), place["anchors"][0])
                return mode, place, anchor
            target_place, target_anchor = _AUTO_SLOT_WORLD.get(slot, ("home", "desk"))
            pid = target_place if target_place in places else next(iter(places), "home")
            place = places[pid]
            anchors = place["anchors"]
            # Gentle ~15-minute idle rotation among anchors when no learned habit dominates
            base_idx = next((i for i, a in enumerate(anchors) if a["id"] == target_anchor), 0)
            rot_steps = int(max(0.0, time.monotonic() - self._idle_since) // 900)
            return mode, place, anchors[(base_idx + rot_steps) % len(anchors)]
        pid = cur_place if cur_place in places else next(iter(places), "home")
        place = places[pid]
        anchors = place["anchors"]
        anchor = next((a for a in anchors if cur_anchor and a["id"] == cur_anchor), anchors[0])
        return mode, place, anchor

    def hide_place(self, place_id: str) -> dict[str, Any]:
        """Hide a place from UI/chat/auto routines (refuses to hide the last visible place)."""
        pid = _validate_id(place_id, "place")
        visible = self._discover_places(include_hidden=False)
        if pid in visible and len(visible) <= 1:
            raise ValueError("Cannot hide the last remaining place.")
        with self._lock:
            self.hidden_places.add(pid)
            if self.place_id == pid:
                self.anchor_id = None
                remaining = [k for k in visible if k != pid]
                if remaining:
                    self.place_id = remaining[0]
        return self.world_payload()

    def restore_builtin_places(self) -> dict[str, Any]:
        """Restore all built-in places and disable folders_only filtering."""
        with self._lock:
            self.hidden_places.clear()
            self.folders_only = False
        return self.world_payload()

    def set_folders_only(self, enabled: bool) -> dict[str, Any]:
        """Toggle filtering worlds strictly to folders/images in data/scenes/."""
        with self._lock:
            self.folders_only = bool(enabled)
        return self.world_payload()

    def set_place(self, place_id: str, anchor_id: str | None = None) -> dict[str, Any]:
        """Switch to 'auto' routine or lock onto a built-in/custom place (and optional anchor)."""
        raw_p = str(place_id or "").strip().lower()
        raw_a = str(anchor_id or "").strip().lower() or None
        if raw_p == "auto":
            with self._lock:
                self.mode = "auto"
                self.anchor_id = None
            return self.world_payload()
        places = self._discover_places()
        if raw_p not in places:
            raise ValueError(f"Unknown place '{place_id}'. Available: auto, {', '.join(places)}")
        anchors = places[raw_p]["anchors"]
        chosen = None
        if raw_a:
            chosen = next((a["id"] for a in anchors if a["id"] == raw_a), None)
            if chosen is None:
                raise ValueError(f"Unknown anchor '{anchor_id}' in '{raw_p}'. Available: {', '.join(a['id'] for a in anchors)}")
        else:
            chosen = anchors[0]["id"]
        with self._lock:
            self.mode = "manual"
            self.place_id = raw_p
            self.anchor_id = chosen
        self._record_habit(raw_p, chosen)
        return self.world_payload()

    def interact(self, anchor_id: str) -> dict[str, Any]:
        """Move Aria to an interactive object anchor inside the current place."""
        want = str(anchor_id or "").strip().lower()
        places = self._discover_places()
        slot = time_slot_for_hour(self._now_fn().hour)
        _mode, place, _cur = self._resolve_active(slot, places)
        match = next((a for a in place["anchors"] if a["id"] == want), None)
        if match is None:
            raise ValueError(f"Unknown anchor '{anchor_id}' in '{place['id']}'. Available: {', '.join(a['id'] for a in place['anchors'])}")
        with self._lock:
            self.mode = "manual"
            self.place_id = place["id"]
            self.anchor_id = match["id"]
        self._record_habit(place["id"], match["id"])
        return self.world_payload()

    def save_custom_anchor(
        self,
        place_id: str,
        label: str,
        x: float,
        y: float,
        activity: str = "",
        posture: str = "seated_relaxed",
    ) -> dict[str, Any]:
        """Persist a custom object anchor to data/scenes/<place_id>/scene.json."""
        pid = _validate_id(place_id, "place")
        clean_label = " ".join(str(label or "").split()).strip()
        if not clean_label:
            raise ValueError("Anchor label is required.")
        try:
            cx = round(max(0.05, min(0.95, float(x))), 3)
            cy = round(max(0.05, min(0.95, float(y))), 3)
        except (TypeError, ValueError) as exc:
            raise ValueError("Anchor coordinates x and y must be numbers.") from exc
        aid = _slugify_id(clean_label)
        clean_act = " ".join(str(activity or "").split()).strip() or f"spending time at the {clean_label.lower()}"
        clean_posture = str(posture or "seated_relaxed").strip() or "seated_relaxed"

        scenes_dir = (self.cfg.data_dir / "scenes").resolve()
        folder = (scenes_dir / pid).resolve()
        if not folder.is_relative_to(scenes_dir):
            raise ValueError(f"Invalid place id: '{place_id}'.")
        folder.mkdir(parents=True, exist_ok=True)
        meta = _safe_scene_json(folder)
        if not isinstance(meta.get("anchors"), list):
            existing_place = self._discover_places().get(pid)
            anchors = [dict(a) for a in (existing_place["anchors"] if existing_place else [])]
        else:
            anchors = [a for r in meta["anchors"] if isinstance(r, dict) and (a := _norm_anchor(r)) is not None]
        new_entry = {"id": aid, "label": clean_label, "x": cx, "y": cy, "scale": 1.0, "posture": clean_posture, "activity": clean_act}
        replaced = False
        for i, existing in enumerate(anchors):
            if existing["id"] == aid:
                anchors[i] = new_entry
                replaced = True
                break
        if not replaced:
            anchors.append(new_entry)
        meta["anchors"] = anchors
        (folder / "scene.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        return self.world_payload()

    def delete_custom_anchor(self, place_id: str, anchor_id: str) -> dict[str, Any]:
        """Remove an anchor from data/scenes/<place_id>/scene.json."""
        pid = _validate_id(place_id, "place")
        aid = _validate_id(anchor_id, "anchor")
        scenes_dir = (self.cfg.data_dir / "scenes").resolve()
        folder = (scenes_dir / pid).resolve()
        if not folder.is_relative_to(scenes_dir):
            raise ValueError(f"Invalid place id: '{place_id}'.")
        scene_path = folder / "scene.json"
        meta = _safe_scene_json(folder)
        if isinstance(meta.get("anchors"), list):
            anchors = [a for r in meta["anchors"] if isinstance(r, dict) and (a := _norm_anchor(r)) is not None and a["id"] != aid]
            meta["anchors"] = anchors
            scene_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        elif (existing_place := self._discover_places().get(pid)) is not None:
            anchors = [dict(a) for a in existing_place["anchors"] if a["id"] != aid]
            if len(anchors) != len(existing_place["anchors"]):
                folder.mkdir(parents=True, exist_ok=True)
                meta["anchors"] = anchors
                scene_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        with self._lock:
            if self.place_id == pid and self.anchor_id == aid:
                self.anchor_id = None
        return self.world_payload()

    def snapshot(self, interaction_state: str = "idle") -> dict[str, Any]:
        """Return structured ambient state dict for UI/API and prompts."""
        now = self._now_fn()
        slot = time_slot_for_hour(now.hour)
        routines = self.cfg.life_routines or DEFAULT_LIFE_ROUTINES
        spec = routines.get(slot) or DEFAULT_LIFE_ROUTINES[slot]
        places = self._discover_places()
        mode, place, anchor = self._resolve_active(slot, places)
        posture = anchor.get("posture") or spec.get("posture", "seated_relaxed")
        activity = _human_activity(anchor.get("activity") or spec.get("activity"), posture=posture, label=anchor.get("label", ""))
        return {
            "time_slot": slot,
            "local_time": now.strftime("%a %H:%M"),
            "lighting": spec.get("lighting", "soft ambient light"),
            "scene_id": spec.get("scene_id", "cozy_lamp"),
            "activity": activity,
            "mood": place.get("ambient_mood") or spec.get("mood", "calm"),
            "posture": posture,
            "interaction_state": str(interaction_state or "idle").strip().lower() or "idle",
            "mode": mode,
            "place_id": place["id"],
            "place_label": place["label"],
            "ambient_mood": place.get("ambient_mood", "calm"),
            "anchor_id": anchor["id"],
            "anchor_label": anchor["label"],
            "anchor_x": anchor["x"],
            "anchor_y": anchor["y"],
            "anchor_scale": anchor["scale"],
            "bg_url": place.get("bg_url"),
            "fg_url": place.get("fg_url"),
        }

    def world_payload(self, interaction_state: str = "idle") -> dict[str, Any]:
        """Return full multi-world state for GET /api/world."""
        snap = self.snapshot(interaction_state=interaction_state)
        with self._lock:
            hidden = sorted(self.hidden_places)
            folders_only = self.folders_only
        return {
            "mode": snap["mode"],
            "life": snap,
            "places": self.list_places(),
            "hidden_places": hidden,
            "folders_only": folders_only,
        }

    def prompt_note(self, interaction_state: str = "idle") -> str:
        """Return a crisp 1-line ambient awareness note for the system prompt."""
        if not self.cfg.life_enabled:
            return ""
        snap = self.snapshot(interaction_state=interaction_state)
        return (
            f"Ambient context ({snap['local_time']}, {snap['time_slot']}): "
            f"You are currently at the {snap['place_label']}, {snap['activity']} "
            f"({snap['lighting']}, mood: {snap['mood']}). "
            "Mention it naturally ONLY if asked what you're doing, where you are, or during casual chat; "
            "never force it into coding or technical answers."
        )
