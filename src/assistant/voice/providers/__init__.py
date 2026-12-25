"""Pluggable offline TTS provider interface and registry."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from assistant.config import Config


class TTSProvider(Protocol):
    """Minimal interface for local TTS engines."""

    name: str

    def synthesize(self, text: str, out_wav: Path, cfg: Config) -> Path: ...


_PROVIDERS: dict[str, TTSProvider] = {}


def register_provider(provider: TTSProvider) -> None:
    """Register a TTSProvider instance under its lowercase name."""
    _PROVIDERS[provider.name.strip().lower()] = provider


def list_providers() -> list[str]:
    """Return sorted registered TTS provider names."""
    _ensure_defaults()
    return sorted(_PROVIDERS.keys())


def _ensure_defaults() -> None:
    if "piper" not in _PROVIDERS:
        from assistant.voice.providers.piper_provider import PiperProvider
        register_provider(PiperProvider())
    if "edge" not in _PROVIDERS:
        from assistant.voice.providers.edge_provider import EdgeTTSProvider
        register_provider(EdgeTTSProvider())


def get_tts_provider(name: str = "piper") -> TTSProvider:
    """Return a registered TTSProvider by name (defaults to piper)."""
    _ensure_defaults()
    key = (name or "piper").strip().lower()
    if key not in _PROVIDERS:
        raise ValueError(f"Unknown TTS provider: {name!r}. Available: {', '.join(sorted(_PROVIDERS))}")
    return _PROVIDERS[key]
