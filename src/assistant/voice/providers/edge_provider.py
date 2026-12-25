"""Edge TTS online provider (lazy-imported) with ffmpeg in-memory PCM decoding."""

from __future__ import annotations

import asyncio
import re
import subprocess
import wave
from pathlib import Path

from assistant.config import Config
from assistant.voice.tts import TTSError, compress_pauses, strip_markdown

_SAMPLE_RATE = 24000
_SAMPLE_WIDTH = 2
_CHANNELS = 1
_TIMEOUT_S = 10.0

_HINGLISH_TTS_HINTS: dict[str, str] = {
    "kya": "kyaa",
    "kyu": "kyoo",
    "kyun": "kyoon",
    "kyunki": "kyoonki",
}
_HINT_RE = re.compile(r"\b(" + "|".join(_HINGLISH_TTS_HINTS) + r")\b", re.IGNORECASE)


def apply_hinglish_hints(text: str) -> str:
    """Apply subtle Hinglish pronunciation tweaks for spoken TTS only."""
    def _repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        mapped = _HINGLISH_TTS_HINTS[raw.lower()]
        if raw.isupper():
            return mapped.upper()
        if raw[0].isupper():
            return mapped.capitalize()
        return mapped

    return _HINT_RE.sub(_repl, text)


def _fetch_mp3(text: str, voice: str, rate: str, timeout_s: float = _TIMEOUT_S) -> bytes:
    try:
        import edge_tts
    except ImportError as exc:
        raise TTSError("edge-tts is not installed.") from exc

    async def _collect() -> bytes:
        comm = edge_tts.Communicate(text, voice=voice, rate=rate)
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                buf.extend(chunk["data"])
        return bytes(buf)

    try:
        data = asyncio.run(asyncio.wait_for(_collect(), timeout=timeout_s))
    except Exception as exc:
        raise TTSError(f"edge-tts failed: {exc}") from exc
    if not data:
        raise TTSError("edge-tts returned empty audio.")
    return data


def _decode_mp3_to_pcm(mp3_bytes: bytes) -> bytes:
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error", "-i", "pipe:0",
                "-f", "s16le", "-ar", str(_SAMPLE_RATE), "-ac", str(_CHANNELS), "pipe:1",
            ],
            input=mp3_bytes,
            shell=False,
            capture_output=True,
            check=True,
            timeout=15,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        raise TTSError(f"ffmpeg decode failed: {exc}") from exc
    if not proc.stdout:
        raise TTSError("ffmpeg returned empty PCM.")
    return proc.stdout


class EdgeTTSProvider:
    """Neural Edge TTS provider using in-memory ffmpeg decoding and pause compression."""

    name = "edge"

    def synthesize_pcm(self, text: str, cfg: Config) -> tuple[bytes, int, int, int]:
        clean = apply_hinglish_hints(strip_markdown(text))
        if not clean:
            raise TTSError("Nothing to speak.")
        mp3 = _fetch_mp3(clean, voice=cfg.voice_model, rate=cfg.voice_rate)
        pcm = _decode_mp3_to_pcm(mp3)
        if cfg.voice_max_pause_ms > 0:
            pcm = compress_pauses(pcm, _SAMPLE_RATE, max_pause_ms=cfg.voice_max_pause_ms)
        return pcm, _SAMPLE_RATE, _SAMPLE_WIDTH, _CHANNELS

    def synthesize(self, text: str, out_wav: Path, cfg: Config) -> Path:
        pcm, sr, sw, ch = self.synthesize_pcm(text, cfg)
        lead_frames = max(0, int(sr * cfg.voice_lead_silence_ms / 1000))
        silence = b"\x00" * (lead_frames * ch * sw)
        dest = Path(out_wav)
        with wave.open(str(dest), "wb") as wf:
            wf.setnchannels(ch)
            wf.setsampwidth(sw)
            wf.setframerate(sr)
            wf.writeframes(silence + pcm)
        return dest
