"""Offline text-to-speech wrapper backed by Piper (lazy-loaded)."""

from __future__ import annotations

import importlib.util
import re
import wave
from pathlib import Path
from typing import Any

DEFAULT_EN_VOICE = "en_US-lessac-medium.onnx"
DEFAULT_HI_VOICE = "hi_IN-priyamvada-medium.onnx"
FALLBACK_HI_VOICE = "hi_IN-rohan-medium.onnx"
_LEAD_SILENCE_MS = 300
_VOICE_CACHE: dict[str, Any] = {}
_MARKDOWN_CHARS_RE = re.compile(r"[*`#]+")
_WHITESPACE_RE = re.compile(r"\s+")


class TTSError(RuntimeError):
    """Raised when local text-to-speech fails or is unavailable."""


def is_tts_available() -> bool:
    """Return True if piper_tts or piper can be found without importing it."""
    return (
        importlib.util.find_spec("piper_tts") is not None
        or importlib.util.find_spec("piper") is not None
    )


def clear_tts_cache() -> None:
    """Drop cached PiperVoice instances."""
    _VOICE_CACHE.clear()


def contains_devanagari(text: str) -> bool:
    """Return True if text contains any Devanagari Unicode character."""
    return any("\u0900" <= ch <= "\u097f" for ch in text)


def strip_markdown(text: str) -> str:
    """Strip common Markdown markers (*, `, #) and collapse whitespace."""
    cleaned = _MARKDOWN_CHARS_RE.sub("", text)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def select_voice_path(
    text: str,
    models_dir: str | Path,
    en_voice: str = DEFAULT_EN_VOICE,
    hi_voice: str = DEFAULT_HI_VOICE,
) -> Path:
    """Pick the Hindi or English Piper ONNX model, falling back cleanly."""
    base = Path(models_dir)
    raw_order = (
        (hi_voice, FALLBACK_HI_VOICE, en_voice)
        if contains_devanagari(text)
        else (en_voice, hi_voice, FALLBACK_HI_VOICE)
    )
    for name in dict.fromkeys(raw_order):
        candidate = base / name
        if candidate.exists():
            return candidate
    raise TTSError(
        f"No Piper voice model found in {base}. "
        f"Expected {en_voice}, {hi_voice}, or {FALLBACK_HI_VOICE}."
    )


def _load_voice(voice_path: Path) -> Any:
    """Lazy-import PiperVoice and return a cached loaded voice."""
    key = str(voice_path)
    cached = _VOICE_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        from piper_tts import PiperVoice
    except ImportError:
        try:
            from piper import PiperVoice
        except ImportError as exc:
            raise TTSError(
                "piper-tts is not installed. Run with .venv Python."
            ) from exc
    voice = PiperVoice.load(key)
    _VOICE_CACHE[key] = voice
    return voice


def _load_syn_config(length_scale: float = 0.9) -> Any | None:
    """Lazy-import Piper SynthesisConfig when supported."""
    try:
        from piper_tts import SynthesisConfig
    except ImportError:
        try:
            from piper import SynthesisConfig
        except ImportError:
            return None
    try:
        return SynthesisConfig(length_scale=length_scale)
    except TypeError:
        return None


def _prepend_silence_wav(wav_path: Path, lead_ms: int = _LEAD_SILENCE_MS) -> None:
    """Prepend zero PCM lead silence so USB headsets wake before speech."""
    if not wav_path.exists() or wav_path.stat().st_size <= 44:
        return
    try:
        with wave.open(str(wav_path), "rb") as rf:
            params = rf.getparams()
            frames = rf.readframes(params.nframes)
        silence_frames = int(params.framerate * lead_ms / 1000)
        if silence_frames <= 0:
            return
        silence = b"\x00" * (silence_frames * params.nchannels * params.sampwidth)
        with wave.open(str(wav_path), "wb") as wf:
            wf.setparams(params)
            wf.writeframes(silence + frames)
    except (wave.Error, EOFError, OSError):
        return


def synthesize_to_wav(
    text: str,
    out_path: str | Path,
    models_dir: str | Path,
    en_voice: str = DEFAULT_EN_VOICE,
    hi_voice: str = DEFAULT_HI_VOICE,
) -> Path:
    """Synthesize speech locally to a WAV file and return its Path."""
    clean = strip_markdown(text)
    if not clean:
        raise TTSError("Nothing to speak.")

    voice_path = select_voice_path(
        clean,
        models_dir,
        en_voice=en_voice,
        hi_voice=hi_voice,
    )
    voice = _load_voice(voice_path)
    syn_cfg = _load_syn_config(length_scale=0.9)
    dest = Path(out_path)
    with wave.open(str(dest), "wb") as wf:
        if syn_cfg is not None:
            try:
                voice.synthesize_wav(clean, wf, syn_config=syn_cfg)
            except TypeError:
                voice.synthesize_wav(clean, wf)
        else:
            voice.synthesize_wav(clean, wf)
    _prepend_silence_wav(dest)
    return dest
