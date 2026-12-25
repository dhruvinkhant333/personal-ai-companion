"""Piper offline TTS provider implementation."""

from __future__ import annotations

from pathlib import Path

from assistant.config import Config
from assistant.voice.tts import compress_pauses, synthesize_pcm, synthesize_to_wav


class PiperProvider:
    """Local Piper ONNX TTS provider supporting single-voice and streaming PCM."""

    name = "piper"

    def synthesize(self, text: str, out_wav: Path, cfg: Config) -> Path:
        return synthesize_to_wav(
            text,
            out_wav,
            cfg.voice_models_dir,
            en_voice=cfg.en_voice_model,
            hi_voice=cfg.hi_voice_model,
            single_voice=cfg.voice_single_voice,
            preferred_voice=cfg.voice_model,
            fallback_voice=cfg.voice_fallback_model,
            length_scale=cfg.voice_length_scale,
            lead_silence_ms=cfg.voice_lead_silence_ms,
            max_pause_ms=cfg.voice_max_pause_ms,
        )

    def synthesize_pcm(self, text: str, cfg: Config) -> tuple[bytes, int, int, int]:
        return synthesize_pcm(text, cfg)


__all__ = ["PiperProvider", "compress_pauses", "synthesize_pcm"]
