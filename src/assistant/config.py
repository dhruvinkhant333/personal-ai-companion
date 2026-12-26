"""Runtime configuration for Personal AI Companion."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_HINGLISH_PROMPT = "exam, project, Python, code, AI, Data Science, Monday, Tuesday, reminder"
DEFAULT_DESKTOP_APPS: dict[str, list[str]] = {
    "vscode": ["code"],
    "browser": ["brave-browser", "google-chrome", "chromium", "firefox"],
    "terminal": ["konsole", "kitty", "alacritty"],
    "files": ["dolphin"],
    "calculator": ["kcalc", "gnome-calculator"],
}
DEFAULT_LIFE_ROUTINES: dict[str, dict[str, str]] = {
    "early_morning": {"scene_id": "sunrise_desk", "lighting": "soft amber sunrise", "activity": "stretching and brewing quiet morning tea by the window", "mood": "calm, fresh", "posture": "relaxed_upright"},
    "morning": {"scene_id": "bright_study", "lighting": "crisp daylight", "activity": "skimming notes and organizing the desk", "mood": "focused, bright", "posture": "seated_alert"},
    "afternoon": {"scene_id": "warm_daylight", "lighting": "clear warm daylight", "activity": "reading articles and keeping things tidy nearby", "mood": "steady, attentive", "posture": "seated_relaxed"},
    "evening": {"scene_id": "golden_hour", "lighting": "golden sunset glow", "activity": "winding down by the window with soft lo-fi vibes", "mood": "warm, mellow", "posture": "leaning_back"},
    "night": {"scene_id": "cozy_lamp", "lighting": "warm desk lamp", "activity": "reading quietly under the desk lamp", "mood": "cozy, grounded", "posture": "seated_cozy"},
    "late_night": {"scene_id": "midnight_glow", "lighting": "dim cyan-amber night glow", "activity": "resting quietly on standby with low ambient light", "mood": "quiet, gentle", "posture": "soft_rest"},
}
DEFAULT_LIFE_WORLDS: dict[str, dict[str, Any]] = {
    "home": {
        "label": "Home",
        "description": "Cozy sunlit study room",
        "ambient_mood": "cozy, grounded",
        "anchors": [
            {"id": "desk", "label": "Study Desk", "x": 0.30, "y": 0.72, "scale": 1.0, "posture": "seated_alert", "activity": "working at the study desk"},
            {"id": "window", "label": "Window", "x": 0.44, "y": 0.62, "scale": 0.94, "posture": "relaxed_upright", "activity": "watching the sky by the window"},
            {"id": "bed", "label": "Lounge Spot", "x": 0.18, "y": 0.78, "scale": 0.96, "posture": "seated_cozy", "activity": "relaxing with lo-fi music"},
        ],
    },
    "garden": {
        "label": "Garden",
        "description": "Quiet courtyard garden lined with greenery",
        "ambient_mood": "calm, fresh",
        "anchors": [
            {"id": "bench", "label": "Garden Bench", "x": 0.32, "y": 0.74, "scale": 1.0, "posture": "seated_relaxed", "activity": "reading on the garden bench"},
            {"id": "plants", "label": "Courtyard Plants", "x": 0.17, "y": 0.68, "scale": 0.95, "posture": "leaning_in", "activity": "tending the courtyard plants"},
            {"id": "path", "label": "Stone Path", "x": 0.48, "y": 0.78, "scale": 0.92, "posture": "standing_relaxed", "activity": "taking a quiet stroll"},
        ],
    },
    "beach": {
        "label": "Beach",
        "description": "Breezy wooden pier overlooking calm waves",
        "ambient_mood": "open, mellow",
        "anchors": [
            {"id": "railing", "label": "Pier Railing", "x": 0.33, "y": 0.68, "scale": 1.0, "posture": "leaning_back", "activity": "watching the waves from the railing"},
            {"id": "shore", "label": "Shoreline", "x": 0.19, "y": 0.76, "scale": 0.92, "posture": "standing_relaxed", "activity": "walking near the shoreline"},
            {"id": "sunset_spot", "label": "Breeze Point", "x": 0.47, "y": 0.64, "scale": 0.96, "posture": "relaxed_upright", "activity": "enjoying the sea breeze"},
        ],
    },
    "lab": {
        "label": "Lab",
        "description": "Minimal AI research studio with monitors and board",
        "ambient_mood": "focused, curious",
        "anchors": [
            {"id": "workbench", "label": "AI Workbench", "x": 0.31, "y": 0.72, "scale": 1.0, "posture": "seated_alert", "activity": "tinkering at the AI workbench"},
            {"id": "monitors", "label": "Monitors", "x": 0.46, "y": 0.66, "scale": 0.95, "posture": "seated_focused", "activity": "checking system monitors"},
            {"id": "whiteboard", "label": "Whiteboard", "x": 0.18, "y": 0.64, "scale": 0.96, "posture": "standing_focused", "activity": "sketching ideas on the board"},
        ],
    },
}


def _clone_worlds(src: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        k: {**v, "anchors": [dict(a) for a in v.get("anchors", []) if isinstance(a, dict)]}
        for k, v in src.items()
    }


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


@dataclass(frozen=True)
class Config:
    """Immutable local-first assistant configuration."""

    workspace_root: Path = field(
        default_factory=lambda: Path(__file__).resolve().parents[2]
    )
    model: str = "qwen3.5:4b"
    endpoint: str = "http://127.0.0.1:11434"
    num_ctx: int = 4096
    num_predict: int = 512
    timeout_s: int = 120
    temperature: float = 0.35
    whisper_model: str = ""
    whisper_beam_size: int = 1
    whisper_condition_on_previous_text: bool = False
    whisper_repetition_penalty: float = 1.15
    whisper_no_repeat_ngram_size: int = 2
    whisper_initial_prompt: str = DEFAULT_HINGLISH_PROMPT
    voice_provider: str = "piper"
    voice_single_voice: bool = False
    voice_model: str = "hi_IN-priyamvada-medium.onnx"
    voice_fallback_provider: str = "piper"
    voice_fallback_model: str = "en_US-lessac-medium.onnx"
    voice_rate: str = "+4%"
    voice_length_scale: float = 1.0
    voice_lead_silence_ms: int = 300
    voice_max_pause_ms: int = 110
    voice_thinking_fillers: bool = False
    en_voice_model: str = "en_US-lessac-medium.onnx"
    hi_voice_model: str = "hi_IN-priyamvada-medium.onnx"
    ui_theme: str = "midnight"
    ui_layout: str = "split"
    ui_presence: str = "orb"
    ui_stage_mode: str = "portrait"
    ui_language: str = "en"
    persona_name: str = "Aria"
    persona_user_name: str = "Leo"
    persona_gender: str = "female"
    persona_tone: str = "warm, grounded, natural friend — concise, honest, never robotic or formal"
    desktop_confirm_open_app: bool = False
    desktop_app_permissions: dict[str, str] = field(default_factory=dict)
    desktop_apps: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_DESKTOP_APPS.items()}
    )
    life_enabled: bool = True
    life_mode: str = "auto"
    life_place: str = "home"
    life_hidden_places: tuple[str, ...] = ()
    life_folders_only: bool = False
    life_idle_return_seconds: int = 120
    life_routines: dict[str, dict[str, str]] = field(
        default_factory=lambda: {k: dict(v) for k, v in DEFAULT_LIFE_ROUTINES.items()}
    )
    life_worlds: dict[str, dict[str, Any]] = field(
        default_factory=lambda: _clone_worlds(DEFAULT_LIFE_WORLDS)
    )
    knowledge_roots: tuple[Path, ...] = ()
    cloud_url: str = ""
    cloud_api_key: str = ""
    cloud_model: str = ""

    def _apply_json_settings(self) -> None:
        merged: dict[str, dict[str, Any]] = {"model": {}, "persona": {}, "voice": {}, "stt": {}, "ui": {}, "desktop": {}, "life": {}}
        for path in (self.workspace_root / "companion.json", self.workspace_root / "data" / "companion.json"):
            data = _load_json_dict(path)
            for section in merged:
                if isinstance(data.get(section), dict):
                    if section == "desktop":
                        for dk, dv in data["desktop"].items():
                            if dk == "apps" and isinstance(dv, dict):
                                apps = merged["desktop"].setdefault("apps", {})
                                apps.update(dv)
                            elif dk == "app_permissions" and isinstance(dv, dict):
                                perms = merged["desktop"].setdefault("app_permissions", {})
                                perms.update(dv)
                            else:
                                merged["desktop"][dk] = dv
                    elif section == "life":
                        for lk, lv in data["life"].items():
                            if lk == "routines" and isinstance(lv, dict):
                                rmap = merged["life"].setdefault("routines", {})
                                for slot, spec in lv.items():
                                    if isinstance(spec, dict):
                                        rmap.setdefault(slot, {}).update(spec)
                            elif lk == "worlds" and isinstance(lv, dict):
                                wmap = merged["life"].setdefault("worlds", {})
                                for wid, wspec in lv.items():
                                    if isinstance(wspec, dict):
                                        wmap.setdefault(wid, {}).update(wspec)
                            else:
                                merged["life"][lk] = lv
                    else:
                        merged[section].update(data[section])
        model_cfg, persona, voice, stt, ui, desktop, life = (
            merged["model"], merged["persona"], merged["voice"], merged["stt"], merged["ui"], merged["desktop"], merged["life"]
        )
        if isinstance(life.get("enabled"), bool):
            object.__setattr__(self, "life_enabled", life["enabled"])
        if isinstance(life.get("mode"), str) and life["mode"].strip().lower() in {"auto", "manual"}:
            object.__setattr__(self, "life_mode", life["mode"].strip().lower())
        if isinstance(life.get("place"), str) and life["place"].strip():
            object.__setattr__(self, "life_place", life["place"].strip().lower())
        if isinstance(life.get("hidden_places"), list):
            cleaned_h = tuple(dict.fromkeys(str(p).strip().lower() for p in life["hidden_places"] if isinstance(p, str) and p.strip()))
            object.__setattr__(self, "life_hidden_places", cleaned_h)
        if isinstance(life.get("folders_only"), bool):
            object.__setattr__(self, "life_folders_only", life["folders_only"])
        if isinstance(life.get("idle_return_seconds"), int) and not isinstance(life.get("idle_return_seconds"), bool):
            object.__setattr__(self, "life_idle_return_seconds", max(10, int(life["idle_return_seconds"])))
        if isinstance(life.get("worlds"), dict):
            base_w = _clone_worlds(DEFAULT_LIFE_WORLDS)
            for wid, wspec in life["worlds"].items():
                if isinstance(wid, str) and wid.strip() and isinstance(wspec, dict):
                    key = wid.strip().lower()
                    target = base_w.setdefault(key, {"label": key.title(), "description": "", "ambient_mood": "calm", "anchors": []})
                    for wk in ("label", "description", "ambient_mood"):
                        if isinstance(wspec.get(wk), str) and wspec[wk].strip():
                            target[wk] = wspec[wk].strip()
                    if isinstance(wspec.get("anchors"), list):
                        valid_a = [dict(a) for a in wspec["anchors"] if isinstance(a, dict) and a.get("id")]
                        if valid_a:
                            target["anchors"] = valid_a
            object.__setattr__(self, "life_worlds", base_w)
        if isinstance(life.get("routines"), dict):
            base_r = {k: dict(v) for k, v in DEFAULT_LIFE_ROUTINES.items()}
            for slot, spec in life["routines"].items():
                if isinstance(slot, str) and slot.strip() and isinstance(spec, dict):
                    target = base_r.setdefault(slot.strip().lower(), {})
                    for rk, rv in spec.items():
                        if isinstance(rv, str) and rv.strip():
                            target[rk] = rv.strip()
            object.__setattr__(self, "life_routines", base_r)
        if isinstance(desktop.get("confirm_open_app"), bool):
            object.__setattr__(self, "desktop_confirm_open_app", desktop["confirm_open_app"])
        if isinstance(desktop.get("app_permissions"), dict):
            cleaned_perms: dict[str, str] = {}
            for app_k, mode in desktop["app_permissions"].items():
                if isinstance(app_k, str) and app_k.strip() and isinstance(mode, str):
                    mv = mode.strip().lower()
                    if mv in {"auto", "ask", "off"}:
                        cleaned_perms[app_k.strip().lower()] = mv
            object.__setattr__(self, "desktop_app_permissions", cleaned_perms)
        if isinstance(desktop.get("apps"), dict):
            cleaned_apps: dict[str, list[str]] = {}
            for app_key, bins in desktop["apps"].items():
                if isinstance(app_key, str) and app_key.strip() and isinstance(bins, list):
                    valid = [b.strip() for b in bins if isinstance(b, str) and b.strip()]
                    if valid:
                        cleaned_apps[app_key.strip().lower()] = valid
            if cleaned_apps:
                base = {k: list(v) for k, v in DEFAULT_DESKTOP_APPS.items()}
                base.update(cleaned_apps)
                object.__setattr__(self, "desktop_apps", base)
        if isinstance(model_cfg.get("temperature"), (int, float)) and not isinstance(model_cfg.get("temperature"), bool):
            object.__setattr__(self, "temperature", float(model_cfg["temperature"]))
        for key, attr in (
            ("name", "persona_name"),
            ("user_name", "persona_user_name"),
            ("tone", "persona_tone"),
        ):
            if isinstance(persona.get(key), str) and persona[key].strip():
                object.__setattr__(self, attr, persona[key].strip())
        if isinstance(persona.get("gender"), str) and persona["gender"].strip():
            object.__setattr__(self, "persona_gender", persona["gender"].strip().lower())
        if isinstance(voice.get("provider"), str) and voice["provider"].strip():
            object.__setattr__(self, "voice_provider", voice["provider"].strip().lower())
        if isinstance(voice.get("single_voice"), bool):
            object.__setattr__(self, "voice_single_voice", voice["single_voice"])
        if isinstance(voice.get("model"), str) and voice["model"].strip():
            vm = voice["model"].strip()
            object.__setattr__(self, "voice_model", vm)
            if "hi" in vm.lower():
                object.__setattr__(self, "hi_voice_model", vm)
        if isinstance(voice.get("fallback_provider"), str) and voice["fallback_provider"].strip():
            object.__setattr__(self, "voice_fallback_provider", voice["fallback_provider"].strip().lower())
        if isinstance(voice.get("rate"), str) and voice["rate"].strip():
            object.__setattr__(self, "voice_rate", voice["rate"].strip())
        if isinstance(voice.get("fallback_model"), str) and voice["fallback_model"].strip():
            fm = voice["fallback_model"].strip()
            object.__setattr__(self, "voice_fallback_model", fm)
            object.__setattr__(self, "en_voice_model", fm)
        if isinstance(voice.get("length_scale"), (int, float)) and not isinstance(voice.get("length_scale"), bool):
            object.__setattr__(self, "voice_length_scale", float(voice["length_scale"]))
        if isinstance(voice.get("lead_silence_ms"), int) and not isinstance(voice.get("lead_silence_ms"), bool):
            object.__setattr__(self, "voice_lead_silence_ms", int(voice["lead_silence_ms"]))
        if isinstance(voice.get("max_pause_ms"), int) and not isinstance(voice.get("max_pause_ms"), bool):
            object.__setattr__(self, "voice_max_pause_ms", int(voice["max_pause_ms"]))
        if isinstance(voice.get("thinking_fillers"), bool):
            object.__setattr__(self, "voice_thinking_fillers", voice["thinking_fillers"])
        if isinstance(stt.get("beam_size"), int) and not isinstance(stt.get("beam_size"), bool):
            object.__setattr__(self, "whisper_beam_size", int(stt["beam_size"]))
        if isinstance(stt.get("condition_on_previous_text"), bool):
            object.__setattr__(self, "whisper_condition_on_previous_text", stt["condition_on_previous_text"])
        if isinstance(stt.get("repetition_penalty"), (int, float)) and not isinstance(stt.get("repetition_penalty"), bool):
            object.__setattr__(self, "whisper_repetition_penalty", float(stt["repetition_penalty"]))
        if isinstance(stt.get("no_repeat_ngram_size"), int) and not isinstance(stt.get("no_repeat_ngram_size"), bool):
            object.__setattr__(self, "whisper_no_repeat_ngram_size", int(stt["no_repeat_ngram_size"]))
        for key, attr in (("theme", "ui_theme"), ("layout", "ui_layout"), ("presence", "ui_presence")):
            if isinstance(ui.get(key), str) and ui[key].strip():
                object.__setattr__(self, attr, ui[key].strip().lower())
        if isinstance(ui.get("stage_mode"), str) and ui["stage_mode"].strip().lower() in {"portrait", "world"}:
            object.__setattr__(self, "ui_stage_mode", ui["stage_mode"].strip().lower())
        if isinstance(ui.get("language"), str) and ui["language"].strip().lower() in {"auto", "en", "hinglish"}:
            object.__setattr__(self, "ui_language", ui["language"].strip().lower())

    def __post_init__(self) -> None:
        self._apply_json_settings()
        if not self.whisper_model:
            env_model = os.environ.get("COMPANION_WHISPER_MODEL", "").strip()
            local_turbo = self.workspace_root / "models" / "whisper" / "large-v3-turbo"
            if env_model:
                resolved = env_model
            elif (local_turbo / "model.bin").is_file():
                resolved = str(local_turbo)
            else:
                resolved = "small"
            object.__setattr__(self, "whisper_model", resolved)
        if not self.knowledge_roots:
            raw_roots = os.environ.get("COMPANION_KNOWLEDGE_ROOTS", "").strip()
            if raw_roots:
                roots = tuple(
                    dict.fromkeys(
                        Path(p.strip()).expanduser().resolve(strict=False)
                        for p in raw_roots.split(",")
                        if p.strip()
                    )
                )
            else:
                roots = (self.workspace_root.resolve(strict=False),)
            object.__setattr__(self, "knowledge_roots", roots)
        for attr, env_name in (
            ("cloud_url", "COMPANION_CLOUD_URL"),
            ("cloud_api_key", "COMPANION_CLOUD_API_KEY"),
            ("cloud_model", "COMPANION_CLOUD_MODEL"),
        ):
            if not getattr(self, attr):
                object.__setattr__(self, attr, os.environ.get(env_name, "").strip())

    @property
    def allowed_root(self) -> Path: return self.workspace_root
    @property
    def data_dir(self) -> Path: return self.workspace_root / "data"
    @property
    def audit_log(self) -> Path: return self.data_dir / "audit.jsonl"
    @property
    def context_pack(self) -> Path: return self.data_dir / "context_pack.md"
    @property
    def memory_db_path(self) -> Path: return self.data_dir / "memory.db"
    @property
    def knowledge_db_path(self) -> Path: return self.data_dir / "knowledge.db"
    @property
    def voice_models_dir(self) -> Path: return self.workspace_root / "models" / "voice"


def load_config(workspace_root: Path | None = None) -> Config:
    """Return a Config anchored to workspace_root (or repository root)."""
    return Config() if workspace_root is None else Config(workspace_root=Path(workspace_root).resolve())
