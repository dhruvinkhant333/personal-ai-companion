"""Offline speech-to-text wrapper backed by faster-whisper (lazy-loaded)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

_ALLOWED_LANGUAGES = {None, "en", "hi"}
_MODEL_CACHE: dict[str, Any] = {}


class STTError(RuntimeError):
    """Raised when local speech-to-text fails or is unavailable."""


def is_stt_available() -> bool:
    """Return True if faster-whisper can be found without importing it."""
    return importlib.util.find_spec("faster_whisper") is not None


def clear_stt_cache() -> None:
    """Drop cached Whisper model instances."""
    _MODEL_CACHE.clear()


def _load_model(model_size: str) -> Any:
    """Lazy-import faster-whisper and return a cached CPU int8 model."""
    cached = _MODEL_CACHE.get(model_size)
    if cached is not None:
        return cached
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise STTError(
            "faster-whisper is not installed. Run with .venv Python."
        ) from exc
    model = WhisperModel(
        model_size,
        device="cpu",
        compute_type="int8",
        cpu_threads=min(8, os.cpu_count() or 4),
    )
    _MODEL_CACHE[model_size] = model
    return model


def transcribe_wav(
    wav_path: str | Path,
    model_size: str = "small",
    language: str | None = None,
    beam_size: int = 1,
    initial_prompt: str | None = None,
) -> tuple[str, str]:
    """Transcribe a WAV file locally and return (transcript, detected_language)."""
    if language not in _ALLOWED_LANGUAGES:
        raise STTError(
            f"Unsupported language {language!r}. Expected one of: None, 'en', 'hi'."
        )
    path = Path(wav_path)
    if not path.exists():
        raise STTError(f"Audio file not found: {path}")

    model = _load_model(model_size)
    segments, info = model.transcribe(
        str(path),
        language=language,
        vad_filter=True,
        beam_size=beam_size,
        initial_prompt=initial_prompt,
    )
    parts = [text for seg in segments if (text := seg.text.strip())]
    transcript = " ".join(parts)
    detected = getattr(info, "language", None) or language or "unknown"
    return transcript, detected
