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
    en_voice_model: str = "en_US-lessac-medium.onnx"
    hi_voice_model: str = "hi_IN-priyamvada-medium.onnx"
    ui_theme: str = "midnight"
    ui_layout: str = "split"
    ui_presence: str = "orb"
    persona_name: str = "Aria"
    persona_user_name: str = "Leo"
    persona_gender: str = "female"
    persona_tone: str = "warm, grounded, natural friend — concise, honest, never robotic or formal"
    desktop_apps: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_DESKTOP_APPS.items()}
    )
    life_enabled: bool = True
    life_idle_return_seconds: int = 120
    life_routines: dict[str, dict[str, str]] = field(
        default_factory=lambda: {k: dict(v) for k, v in DEFAULT_LIFE_ROUTINES.items()}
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
                    if section == "desktop" and isinstance(data["desktop"].get("apps"), dict):
                        apps = merged["desktop"].setdefault("apps", {})
                        apps.update(data["desktop"]["apps"])
                    elif section == "life":
                        for lk, lv in data["life"].items():
                            if lk == "routines" and isinstance(lv, dict):
                                rmap = merged["life"].setdefault("routines", {})
                                for slot, spec in lv.items():
                                    if isinstance(spec, dict):
                                        rmap.setdefault(slot, {}).update(spec)
                            else:
                                merged["life"][lk] = lv
                    else:
                        merged[section].update(data[section])
        model_cfg, persona, voice, stt, ui, desktop, life = (
            merged["model"], merged["persona"], merged["voice"], merged["stt"], merged["ui"], merged["desktop"], merged["life"]
        )
        if isinstance(life.get("enabled"), bool):
            object.__setattr__(self, "life_enabled", life["enabled"])
        if isinstance(life.get("idle_return_seconds"), int) and not isinstance(life.get("idle_return_seconds"), bool):
            object.__setattr__(self, "life_idle_return_seconds", max(10, int(life["idle_return_seconds"])))
        if isinstance(life.get("routines"), dict):
            base_r = {k: dict(v) for k, v in DEFAULT_LIFE_ROUTINES.items()}
            for slot, spec in life["routines"].items():
                if isinstance(slot, str) and slot.strip() and isinstance(spec, dict):
                    target = base_r.setdefault(slot.strip().lower(), {})
                    for rk, rv in spec.items():
                        if isinstance(rv, str) and rv.strip():
                            target[rk] = rv.strip()
            object.__setattr__(self, "life_routines", base_r)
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
