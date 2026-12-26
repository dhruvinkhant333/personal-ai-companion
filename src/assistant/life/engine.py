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
from assistant.entities.registry import EntityRegistry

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
_STARTER_ANCHORS_3D: tuple[dict[str, Any], ...] = (
    {"id": "desk", "label": "Study Desk", "pos": [-1.52, 0.0, -0.82], "yaw": 0.62, "posture": "at_desk"},
    {"id": "window", "label": "Window", "pos": [-0.08, 0.0, -1.72], "yaw": 0.25, "posture": "standing_window"},
    {"id": "bed", "label": "Bed", "pos": [0.58, 0.0, -0.95], "yaw": -0.58, "posture": "seated_relaxed"},
)
_DESK_ALIASES = frozenset({"desk", "study_desk", "study desk", "study table", "study", "table", "chair", "kursi", "cher"})
_BED_ALIASES = frozenset({"bed", "lounge", "lounge_spot", "lounge spot", "couch", "sofa"})
_WINDOW_ALIASES = frozenset({"window", "khidki"})


def resolve_anchor_alias(raw: str, anchors: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Resolve anchor id/alias ('chair'/'kursi'/'cher' -> desk/study_desk, 'lounge' -> bed/lounge_spot)."""
    t = " ".join(str(raw or "").strip().lower().replace("_", " ").split())
    if not t or not anchors:
        return None
    t_under = t.replace(" ", "_")
    for a in anchors:
        aid = str(a.get("id") or "").strip().lower()
        lbl = " ".join(str(a.get("label") or "").strip().lower().replace("_", " ").split())
        if t_under == aid or t == aid.replace("_", " ") or t == lbl:
            return a
    preferred: tuple[str, ...] = ()
    if t in _DESK_ALIASES or t_under in _DESK_ALIASES:
        preferred = ("study_desk", "desk")
    elif t in _BED_ALIASES or t_under in _BED_ALIASES:
        preferred = ("bed", "lounge_spot")
    elif t in _WINDOW_ALIASES or t_under in _WINDOW_ALIASES:
        preferred = ("window",)
    for cand in preferred:
        for a in anchors:
            if str(a.get("id") or "").strip().lower() == cand:
                return a
    for cand in preferred:
        for a in anchors:
            if cand.replace("_", " ") in str(a.get("label") or "").strip().lower().replace("_", " "):
                return a
    if len(t) >= 3:
        for a in anchors:
            if t in str(a.get("label") or "").strip().lower().replace("_", " ").split():
                return a
    return None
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


def _norm_anchor_3d(raw: dict[str, Any]) -> dict[str, Any] | None:
    aid = str(raw.get("id") or "").strip().lower()
    if not aid:
        return None
    pos_raw = raw.get("pos")
    if isinstance(pos_raw, (list, tuple)) and len(pos_raw) == 3:
        try:
            pos = [round(max(-20.0, min(20.0, float(v))), 3) for v in pos_raw]
        except (TypeError, ValueError):
            pos = [0.0, 0.0, 0.0]
    else:
        pos = [0.0, 0.0, 0.0]
    try:
        yaw = round(float(raw.get("yaw", 0.0)), 3)
    except (TypeError, ValueError):
        yaw = 0.0
    label = str(raw.get("label") or aid.replace("_", " ").title()).strip()
    posture = str(raw.get("posture") or "standing_window").strip()
    return {"id": aid, "label": label, "pos": pos, "yaw": yaw, "posture": posture}


def _norm_view_3d(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    def _vec3(key: str, default: list[float]) -> list[float]:
        val = raw.get(key)
        if isinstance(val, (list, tuple)) and len(val) == 3:
            try:
                return [round(max(-50.0, min(50.0, float(v))), 3) for v in val]
            except (TypeError, ValueError):
                pass
        return list(default)
    try:
        floor_off = round(max(-2.0, min(2.0, float(raw.get("floor_offset", 0.0)))), 3)
    except (TypeError, ValueError):
        floor_off = 0.0
    try:
        model_sc = round(max(0.25, min(4.0, float(raw.get("model_scale", 1.0)))), 3)
    except (TypeError, ValueError):
        model_sc = 1.0
    return {
        "cam_pos": _vec3("cam_pos", [-0.15, 1.56, 3.85]),
        "cam_target": _vec3("cam_target", [0.35, 0.94, -1.05]),
        "floor_offset": floor_off,
        "model_scale": model_sc,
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


_SLOT_MOOD_BASELINE: dict[str, tuple[str, float, float]] = {
    "early_morning": ("calm", 0.55, 0.35),
    "morning": ("bright", 0.80, 0.55),
    "afternoon": ("steady", 0.72, 0.50),
    "evening": ("warm", 0.62, 0.62),
    "night": ("cozy", 0.48, 0.45),
    "late_night": ("quiet", 0.28, 0.22),
}
_STRESS_TONE_WORDS = frozenset({"tired", "sad", "stuck", "frustrated", "exhausted", "thak", "bura", "stress", "stressed", "upset", "anxious"})
_PLAYFUL_TONE_WORDS = frozenset({"haha", "lol", "joke", "funny", "roast", "tease", "maza", "mast", "boom", "bro", "yay", "awesome"})


class LifeEngine:
    """Computes Aria's current world, interactive anchor, and ambient routine state."""

    def __init__(self, cfg: Config, now_fn: Callable[[], datetime] | None = None, entities: EntityRegistry | None = None) -> None:
        self.cfg = cfg
        self._now_fn = now_fn or datetime.now
        self._lock = threading.Lock()
        self.entities = entities if entities is not None else EntityRegistry(cfg.data_dir)
        init_mode = (getattr(cfg, "life_mode", "auto") or "auto").strip().lower()
        self.mode = init_mode if init_mode in {"auto", "manual"} else "auto"
        self.place_id = (getattr(cfg, "life_place", "home") or "home").strip().lower()
        self.anchor_id: str | None = None
        self.active_speaker: str = "aria"
        self._portal_visitors: dict[str, dict[str, Any]] = {}
        self.hidden_places: set[str] = {str(p).strip().lower() for p in getattr(cfg, "life_hidden_places", ()) if str(p).strip()}
        self.folders_only: bool = bool(getattr(cfg, "life_folders_only", False))
        self._idle_since: float = time.monotonic()
        init_slot = time_slot_for_hour(self._now_fn().hour)
        bm, be, bp = _SLOT_MOOD_BASELINE.get(init_slot, ("calm", 0.6, 0.45))
        self._mood_state: dict[str, Any] = {"mood": bm, "energy": be, "playfulness": bp}

    def note_interaction(self, user_text: str) -> dict[str, Any]:
        """Smoothly nudge internal mood, energy, and playfulness from recent user tone."""
        words = set(re.findall(r"[a-zA-Z]+", str(user_text or "").lower()))
        slot = time_slot_for_hour(self._now_fn().hour)
        base_mood, base_e, base_p = _SLOT_MOOD_BASELINE.get(slot, ("calm", 0.6, 0.45))
        with self._lock:
            cur_e = float(self._mood_state["energy"])
            cur_p = float(self._mood_state["playfulness"])
            if words & _STRESS_TONE_WORDS:
                target_e, target_p, next_mood = max(0.25, base_e - 0.15), 0.12, "warm_care"
            elif words & _PLAYFUL_TONE_WORDS:
                target_e, target_p, next_mood = min(0.95, base_e + 0.12), min(0.95, base_p + 0.30), "playful"
            else:
                target_e, target_p, next_mood = base_e, base_p, base_mood
            self._mood_state = {
                "mood": next_mood,
                "energy": round(max(0.0, min(1.0, cur_e * 0.6 + target_e * 0.4)), 3),
                "playfulness": round(max(0.0, min(1.0, cur_p * 0.55 + target_p * 0.45)), 3),
            }
            return dict(self._mood_state)

    def mood_state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._mood_state)

    def _has_real_scene(self, pid: str, scenes_dir: Path) -> bool:
        folder = scenes_dir / pid
        if _find_place_asset(folder, pid, "bg") or (folder / "scene.glb").is_file():
            return True
        if pid == "home" and scenes_dir.is_dir():
            return any((scenes_dir / f"room{ext}").is_file() for ext in _SCENE_EXTS)
        return False

    def scene_glb_file(self, place_id: str) -> Path | None:
        """Return traversal-safe local path for data/scenes/<place_id>/scene.glb, if present."""
        pid = _validate_id(place_id, "place")
        scenes_dir = (self.cfg.data_dir / "scenes").resolve()
        folder = (scenes_dir / pid).resolve()
        if not folder.is_relative_to(scenes_dir) or not folder.is_dir():
            return None
        cand = (folder / "scene.glb").resolve()
        if not cand.is_relative_to(folder):
            return None
        return cand if cand.is_file() else None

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
            has_glb = (folder / "scene.glb").is_file()
            raw_mode = str(override.get("render_mode") or "").strip().lower()
            if has_glb:
                render_mode = "3d_glb"
            elif raw_mode in {"2d", "3d_starter"}:
                render_mode = raw_mode
            elif pid == "home":
                render_mode = "3d_starter"
            else:
                render_mode = "2d"
            if isinstance(override.get("anchors_3d"), list):
                anchors_3d = [a for r in override["anchors_3d"] if isinstance(r, dict) and (a := _norm_anchor_3d(r)) is not None]
            elif render_mode == "3d_starter":
                anchors_3d = [{**a, "pos": list(a["pos"])} for a in _STARTER_ANCHORS_3D]
            else:
                anchors_3d = []
            view_3d = _norm_view_3d(override.get("view_3d"))
            places[pid] = {
                "id": pid,
                "label": str(override.get("label") or base.get("label") or pid.replace("_", " ").title()).strip(),
                "description": str(override.get("description") or base.get("description") or "").strip(),
                "ambient_mood": str(override.get("ambient_mood") or base.get("ambient_mood") or "calm").strip(),
                "anchors": anchors,
                "anchors_3d": anchors_3d,
                "view_3d": view_3d,
                "has_glb": has_glb,
                "glb_url": f"/api/scenes/{quote(pid)}/model" if has_glb else None,
                "render_mode": render_mode,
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
                if _find_place_asset(child, pid, "bg") or (child / "scene.glb").is_file():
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

    def set_render_mode(self, place_id: str, mode: str) -> dict[str, Any]:
        """Persist render_mode ('2d' | '3d_starter') in data/scenes/<place_id>/scene.json."""
        pid = _validate_id(place_id, "place")
        clean = str(mode or "").strip().lower()
        if clean not in {"2d", "3d_starter"}:
            raise ValueError("render_mode must be '2d' or '3d_starter'.")
        scenes_dir = (self.cfg.data_dir / "scenes").resolve()
        folder = (scenes_dir / pid).resolve()
        if not folder.is_relative_to(scenes_dir):
            raise ValueError(f"Invalid place id: '{place_id}'.")
        if (folder / "scene.glb").is_file():
            raise ValueError(f"Place '{pid}' uses scene.glb (3d_glb).")
        folder.mkdir(parents=True, exist_ok=True)
        meta = _safe_scene_json(folder)
        meta["render_mode"] = clean
        (folder / "scene.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        return self.world_payload()

    def set_view_3d(self, place_id: str, view_data: dict[str, Any] | None, *, reset: bool = False) -> dict[str, Any]:
        """Persist or clear view_3d calibration in data/scenes/<place_id>/scene.json."""
        pid = _validate_id(place_id, "place")
        scenes_dir = (self.cfg.data_dir / "scenes").resolve()
        folder = (scenes_dir / pid).resolve()
        if not folder.is_relative_to(scenes_dir):
            raise ValueError(f"Invalid place id: '{place_id}'.")
        folder.mkdir(parents=True, exist_ok=True)
        scene_path = folder / "scene.json"
        meta = _safe_scene_json(folder)
        if reset or view_data is None:
            meta.pop("view_3d", None)
        else:
            norm = _norm_view_3d(view_data)
            if norm is None:
                raise ValueError("Invalid view_3d payload.")
            meta["view_3d"] = norm
        scene_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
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
            hit = resolve_anchor_alias(raw_a, anchors)
            chosen = hit["id"] if hit is not None else None
            if chosen is None:
                raise ValueError(f"Unknown anchor '{anchor_id}' in '{raw_p}'. Available: {', '.join(a['id'] for a in anchors)}")
        else:
            chosen = anchors[0]["id"]
        with self._lock:
            self.mode = "manual"
            self.place_id = raw_p
            self.anchor_id = chosen
            self._portal_visitors.clear()
        self._record_habit(raw_p, chosen)
        return self.world_payload()

    def _free_anchor(self, place: dict[str, Any], used_ids: set[str], prefer: str | None = None) -> dict[str, Any]:
        anchors = place.get("anchors") or []
        if prefer:
            hit = next((a for a in anchors if a["id"] == prefer), None)
            if hit is not None:
                return hit
        for a in anchors:
            if a["id"] not in used_ids:
                return a
        return anchors[0] if anchors else {"id": "center", "label": "Center", "x": 0.45, "y": 0.72, "activity": "visiting nearby"}

    def _build_occupants(self, place: dict[str, Any], host_anchor: dict[str, Any]) -> list[dict[str, Any]]:
        with self._lock:
            speaker = self.active_speaker
            visitors = dict(self._portal_visitors)
        all_ents = {e["id"]: e for e in self.entities.list_entities()}
        pid = place["id"]
        # Pick native host entity (active speaker if native, else first native companion, else aria/first)
        native_ids = [eid for eid, ent in all_ents.items() if pid in ent.get("home_worlds", []) and ent["kind"] != "pet"]
        if speaker in native_ids:
            host_id = speaker
        elif native_ids:
            host_id = native_ids[0]
        else:
            host_id = "aria" if "aria" in all_ents else next(iter(all_ents), "aria")
        host_ent = all_ents.get(host_id) or {"id": "aria", "name": "Aria", "kind": "companion", "theme_preset": {"accent": "amber"}, "avatar_url": None}
        occs: list[dict[str, Any]] = [{
            "entity_id": host_ent["id"],
            "name": host_ent["name"],
            "kind": host_ent["kind"],
            "anchor_id": host_anchor["id"],
            "anchor_label": host_anchor["label"],
            "x": host_anchor.get("x", 0.31),
            "y": host_anchor.get("y", 0.72),
            "activity": _human_activity(host_anchor.get("activity"), label=host_anchor.get("label", "")),
            "origin": "native",
            "accent": host_ent.get("theme_preset", {}).get("accent", "amber"),
            "avatar_url": host_ent.get("avatar_url"),
        }]
        used = {host_anchor["id"]}
        for vid, vmeta in visitors.items():
            if len(occs) >= 3 or vid == host_ent["id"]:
                continue
            vent = all_ents.get(vid)
            if vent is None:
                continue
            va = self._free_anchor(place, used, prefer=vmeta.get("anchor_id"))
            used.add(va["id"])
            occs.append({
                "entity_id": vent["id"],
                "name": vent["name"],
                "kind": vent["kind"],
                "anchor_id": va["id"],
                "anchor_label": va["label"],
                "x": va.get("x", 0.46),
                "y": va.get("y", 0.72),
                "activity": _human_activity(va.get("activity"), label=va.get("label", "")) if vent["kind"] != "pet" else f"curling up near the {va['label'].lower()}",
                "origin": "portal",
                "accent": vent.get("theme_preset", {}).get("accent", "cyan"),
                "avatar_url": vent.get("avatar_url"),
            })
        return occs

    def portal_bring(self, entity_id: str, anchor_id: str | None = None) -> dict[str, Any]:
        """Bring a companion or pet into the current world via portal (max 3 occupants)."""
        ent = self.entities.get(entity_id)
        if ent is None:
            raise ValueError(f"Unknown entity '{entity_id}'.")
        eid = ent["id"]
        places = self._discover_places()
        slot = time_slot_for_hour(self._now_fn().hour)
        _mode, place, host_anchor = self._resolve_active(slot, places)
        current_occs = self._build_occupants(place, host_anchor)
        if any(o["entity_id"] == eid for o in current_occs):
            with self._lock:
                self.active_speaker = eid
            return {"portal_fx": {"type": "in", "entity_id": eid, "anchor_id": next(o["anchor_id"] for o in current_occs if o["entity_id"] == eid)}, **self.world_payload()}
        used = {o["anchor_id"] for o in current_occs}
        target_anchor = self._free_anchor(place, used, prefer=anchor_id)
        with self._lock:
            if len(self._portal_visitors) >= 2:
                # Evict oldest visitor to respect 3-occupant cap
                self._portal_visitors.pop(next(iter(self._portal_visitors)), None)
            self._portal_visitors[eid] = {"anchor_id": target_anchor["id"]}
            self.active_speaker = eid
        return {"portal_fx": {"type": "in", "entity_id": eid, "anchor_id": target_anchor["id"]}, **self.world_payload()}

    def portal_dismiss(self, entity_id: str) -> dict[str, Any]:
        """Send a visiting portal entity back home."""
        eid = str(entity_id or "").strip().lower()
        places = self._discover_places()
        slot = time_slot_for_hour(self._now_fn().hour)
        _mode, place, host_anchor = self._resolve_active(slot, places)
        cur_occs = self._build_occupants(place, host_anchor)
        hit = next((o for o in cur_occs if o["entity_id"] == eid), None)
        with self._lock:
            self._portal_visitors.pop(eid, None)
            if self.active_speaker == eid:
                self.active_speaker = "aria"
        fx = {"type": "out", "entity_id": eid, "anchor_id": hit["anchor_id"] if hit else host_anchor["id"]}
        return {"portal_fx": fx, **self.world_payload()}

    def summon_entity(self, entity_id: str, switch_world: bool = True) -> dict[str, Any]:
        """Switch active speaker to entity_id; optionally switch to their home world."""
        ent = self.entities.get(entity_id)
        if ent is None:
            raise ValueError(f"Unknown entity '{entity_id}'.")
        eid = ent["id"]
        if not switch_world:
            return self.portal_bring(eid)
        places = self._discover_places()
        target_place = next((w for w in ent.get("home_worlds", []) if w in places), None)
        if target_place is None:
            slot = time_slot_for_hour(self._now_fn().hour)
            _m, cur_p, _a = self._resolve_active(slot, places)
            target_place = cur_p["id"]
        with self._lock:
            self.active_speaker = eid
            self.mode = "manual"
            self.place_id = target_place
            self.anchor_id = places[target_place]["anchors"][0]["id"]
            self._portal_visitors.clear()
        self._record_habit(target_place, self.anchor_id or "", )
        payload = self.world_payload()
        return {"portal_fx": {"type": "in", "entity_id": eid, "anchor_id": payload["life"]["anchor_id"]}, **payload}

    def interact(self, anchor_id: str) -> dict[str, Any]:
        """Move Aria to an interactive object anchor inside the current place."""
        want = str(anchor_id or "").strip().lower()
        places = self._discover_places()
        slot = time_slot_for_hour(self._now_fn().hour)
        _mode, place, _cur = self._resolve_active(slot, places)
        match = resolve_anchor_alias(want, place["anchors"])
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
        pos_3d: list[float] | tuple[float, ...] | None = None,
        yaw: float = 0.0,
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
        if isinstance(pos_3d, (list, tuple)) and len(pos_3d) == 3:
            a3 = _norm_anchor_3d({"id": aid, "label": clean_label, "pos": list(pos_3d), "yaw": yaw, "posture": clean_posture})
            if a3 is not None:
                raw_a3 = meta.get("anchors_3d") if isinstance(meta.get("anchors_3d"), list) else (self._discover_places().get(pid) or {}).get("anchors_3d", [])
                anchors_3d = [x for r in raw_a3 if isinstance(r, dict) and (x := _norm_anchor_3d(r)) is not None]
                idx3 = next((i for i, e in enumerate(anchors_3d) if e["id"] == aid), None)
                if idx3 is not None: anchors_3d[idx3] = a3
                else: anchors_3d.append(a3)
                meta["anchors_3d"] = anchors_3d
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
        ms = self.mood_state()
        return {
            "time_slot": slot,
            "local_time": now.strftime("%a %H:%M"),
            "lighting": spec.get("lighting", "soft ambient light"),
            "scene_id": spec.get("scene_id", "cozy_lamp"),
            "activity": activity,
            "mood": place.get("ambient_mood") or spec.get("mood", "calm"),
            "internal_mood": ms["mood"],
            "energy": ms["energy"],
            "playfulness": ms["playfulness"],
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
            "has_glb": bool(place.get("has_glb", False)),
            "glb_url": place.get("glb_url"),
            "render_mode": place.get("render_mode", "2d"),
            "anchors_3d": list(place.get("anchors_3d") or []),
            "view_3d": place.get("view_3d"),
            "bg_url": place.get("bg_url"),
            "fg_url": place.get("fg_url"),
        }

    def world_payload(self, interaction_state: str = "idle") -> dict[str, Any]:
        """Return full multi-world & multi-occupant state for GET /api/world."""
        snap = self.snapshot(interaction_state=interaction_state)
        places = self.list_places()
        place = next((p for p in places if p["id"] == snap["place_id"]), places[0])
        host_anchor = next((a for a in place["anchors"] if a["id"] == snap["anchor_id"]), place["anchors"][0])
        occupants = self._build_occupants(place, host_anchor)
        with self._lock:
            hidden = sorted(self.hidden_places)
            folders_only = self.folders_only
            active_speaker = self.active_speaker
        return {
            "mode": snap["mode"],
            "life": snap,
            "places": places,
            "hidden_places": hidden,
            "folders_only": folders_only,
            "active_speaker": active_speaker,
            "occupants": occupants,
            "entities": self.entities.list_entities(),
        }

    def prompt_note(self, interaction_state: str = "idle", entity: dict[str, Any] | None = None) -> str:
        """Return a crisp spatial + multi-occupant awareness note for the active entity."""
        if not self.cfg.life_enabled:
            return ""
        payload = self.world_payload(interaction_state=interaction_state)
        snap = payload["life"]
        place = next((p for p in payload["places"] if p["id"] == snap["place_id"]), None)
        objs = ", ".join(a["label"] for a in (place.get("anchors", []) if place else [])) or "none"
        me_id = (entity or {}).get("id") or payload["active_speaker"]
        others = [
            f"{o['name']} ({o['kind']}, {o['origin']}, at {o['anchor_label']})"
            for o in payload["occupants"]
            if o["entity_id"] != me_id
        ]
        others_str = "; ".join(others) if others else "alone"
        desc = f" — {place['description']}" if place and place.get("description") else ""
        return (
            f"Ambient context ({snap['local_time']}, {snap['time_slot']}): "
            f"You are currently at the {snap['place_label']}{desc}, {snap['activity']} "
            f"({snap['lighting']}, mood: {snap['mood']}). "
            f"Visible objects: {objs}. Also present in the room: {others_str}. "
            "Mention objects or visiting companions naturally ONLY if asked what you're doing, "
            "where you are, or during casual chat; stay true to your own persona and never force it into coding or technical answers."
        )
