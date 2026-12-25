"""Local vision-based scene object detector using Ollama (qwen3.5:4b)."""

from __future__ import annotations

import base64, json, re, shutil, subprocess, tempfile
from pathlib import Path
from typing import Any

from assistant.models.ollama_client import OllamaClient

_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_RESIZE_THRESHOLD = 1_500_000
_SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")
_VALID_POSTURES = frozenset({"seated_relaxed", "standing_window", "at_desk"})
_FILLER_RE = re.compile(r"\b(?:empty|blank|floor\s+space|wall\s+space|ceiling|corner\s+space|background|surface|void|nothing|open\s+area|open\s+space)\b", re.IGNORECASE)
_FRIENDLY_ERRORS = {
    "invalid_place_id": "Invalid place name.",
    "missing_image": "No background image found for this place.",
    "empty_image": "This image file looks empty.",
    "image_too_large": "Image is too large to analyze (even after resizing).",
    "manual_scene_exists": "Kept your custom objects. Click Auto-Detect to rescan.",
    "no_anchors_detected": "Couldn't spot clear objects in this scene.",
    "invalid_json": "Couldn't read the vision reply. Try again.",
    "bad_payload": "Couldn't read the vision reply. Try again.",
}
SCENE_SCAN_SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["description", "ambient_mood", "anchors"],
    "properties": {
        "description": {"type": "string"}, "ambient_mood": {"type": "string"},
        "anchors": {"type": "array", "items": {
            "type": "object", "required": ["id", "label", "x", "y", "activity", "posture"],
            "properties": {
                "id": {"type": "string"}, "label": {"type": "string"},
                "x": {"type": "number"}, "y": {"type": "number"},
                "activity": {"type": "string"}, "posture": {"type": "string"},
            },
        }},
    },
}


def friendly_scan_error(reason: str) -> str:
    """Convert internal vision error codes into concise user-facing text."""
    raw = str(reason or "").strip()
    if raw in _FRIENDLY_ERRORS:
        return _FRIENDLY_ERRORS[raw]
    if "offline" in raw.lower() or "connection" in raw.lower():
        return "Local vision model is offline."
    return "Couldn't scan this scene right now."


def _slug(raw: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")[:36]
    return s if s and _SAFE_ID_RE.match(s) else "spot"


def _clamp(val: Any, lo: float, hi: float, fallback: float) -> float:
    try: v = float(val)
    except (TypeError, ValueError): v = fallback
    return round(max(lo, min(hi, v)), 3)


def _clean_label(raw: str) -> str | None:
    txt = " ".join(str(raw or "").split()).strip(" .,-:;!")
    if not txt or _FILLER_RE.search(txt):
        return None
    txt = re.sub(r"^(?:a|an|the)\s+", "", txt, flags=re.IGNORECASE).strip()
    words = txt.split()[:3]
    out: list[str] = []
    for w in words:
        cand = " ".join([*out, w])
        if len(cand) > 24:
            break
        out.append(w)
    if not out:
        return None
    return " ".join(w.capitalize() if w.islower() or w.isupper() else w for w in out)


def _prepare_image_bytes(img: Path, size: int) -> bytes | None:
    """Downscale large images (>1.5 MB) to max 1024px JPEG via ffmpeg when available."""
    if size > _RESIZE_THRESHOLD and (ff := shutil.which("ffmpeg")):
        fd, tmp_name = tempfile.mkstemp(suffix=".jpg")
        import os; os.close(fd)
        tmp_jpg = Path(tmp_name)
        try:
            proc = subprocess.run(
                [ff, "-loglevel", "error", "-y", "-i", str(img), "-vf", "scale='min(1024,iw)':-2", "-frames:v", "1", "-q:v", "4", str(tmp_jpg)],
                shell=False, capture_output=True, timeout=15, check=False,
            )
            if proc.returncode == 0 and tmp_jpg.is_file() and 0 < tmp_jpg.stat().st_size <= _MAX_IMAGE_BYTES:
                return tmp_jpg.read_bytes()
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            tmp_jpg.unlink(missing_ok=True)
    if size > _MAX_IMAGE_BYTES:
        return None
    return img.read_bytes()


def _read_existing(scene_path: Path) -> dict[str, Any]:
    if not scene_path.is_file():
        return {}
    try:
        data = json.loads(scene_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def scan_scene_image(
    image_path: Path, place_id: str, ollama_client: OllamaClient, *, force: bool = False
) -> dict[str, Any]:
    """Analyze a scene image with local Ollama vision and write auto_scanned scene.json."""
    pid = str(place_id or "").strip().lower()
    if not pid or ".." in pid or not _SAFE_ID_RE.match(pid):
        return {"status": "skipped", "reason": "invalid_place_id", "message": friendly_scan_error("invalid_place_id")}
    img = Path(image_path)
    if not img.is_file():
        return {"status": "skipped", "reason": "missing_image", "message": friendly_scan_error("missing_image")}
    try: size = img.stat().st_size
    except OSError as exc: return {"status": "skipped", "reason": str(exc), "message": friendly_scan_error(str(exc))}
    if size <= 0:
        return {"status": "skipped", "reason": "empty_image", "message": friendly_scan_error("empty_image")}

    scene_path = img.parent / "scene.json"
    existing = _read_existing(scene_path)
    if scene_path.is_file() and not force and existing.get("auto_scanned") is not True:
        return {"status": "skipped", "reason": "manual_scene_exists", "message": friendly_scan_error("manual_scene_exists"), "scene": existing}

    raw_bytes = _prepare_image_bytes(img, size)
    if raw_bytes is None:
        return {"status": "skipped", "reason": "image_too_large", "message": friendly_scan_error("image_too_large")}
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    prompt = (
        f"Describe this cozy scene '{pid}' for a desktop AI companion. Return JSON with: "
        "description (1 short atmospheric sentence), ambient_mood (2-3 calm adjectives), and "
        "anchors (3-4 distinct visible objects like 'Study Desk', 'Potted Railing', 'Crescent Moon' — skip empty walls or floors). "
        "Labels must be short Title Case (1-3 words, max 24 chars). Prefer x in 0.08..0.62, y in 0.12..0.88. "
        "Activity must be a short natural present-participle phrase; posture from: seated_relaxed, standing_window, at_desk."
    )
    res = ollama_client.chat([{"role": "user", "content": prompt, "images": [b64]}], think=False, response_format=SCENE_SCAN_SCHEMA, temperature=0.0)
    if not res.ok or not res.content.strip():
        reason = res.error or "empty_response"
        return {"status": "skipped", "reason": reason, "message": friendly_scan_error(reason)}
    try: raw = json.loads(res.content)
    except json.JSONDecodeError: return {"status": "skipped", "reason": "invalid_json", "message": friendly_scan_error("invalid_json")}
    if not isinstance(raw, dict):
        return {"status": "skipped", "reason": "bad_payload", "message": friendly_scan_error("bad_payload")}

    anchors: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in (raw.get("anchors") if isinstance(raw.get("anchors"), list) else []):
        if len(anchors) >= 4 or not isinstance(item, dict):
            continue
        label = _clean_label(str(item.get("label") or ""))
        if not label:
            continue
        aid = _slug(label)
        if aid in seen_ids:
            continue
        seen_ids.add(aid)
        posture = str(item.get("posture") or "seated_relaxed").strip().lower()
        act = " ".join(str(item.get("activity") or "").split()).strip()
        if not act or re.match(r"^[a-z]+(?:_[a-z]+)+$", act):
            act = f"spending time near the {label.lower()}"
        anchors.append({"id": aid, "label": label, "x": _clamp(item.get("x"), 0.08, 0.92, 0.31), "y": _clamp(item.get("y"), 0.12, 0.88, 0.68), "scale": 1.0, "posture": posture if posture in _VALID_POSTURES else "seated_relaxed", "activity": act})
    if not anchors:
        return {"status": "skipped", "reason": "no_anchors_detected", "message": friendly_scan_error("no_anchors_detected")}
    meta: dict[str, Any] = {
        **{k: v for k, v in existing.items() if k == "label"},
        "description": " ".join(str(raw.get("description") or "").split()).strip(),
        "ambient_mood": " ".join(str(raw.get("ambient_mood") or "calm").split()).strip(),
        "anchors": anchors, "auto_scanned": True,
    }
    scene_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return {"status": "ok", "place_id": pid, "scene": meta}
