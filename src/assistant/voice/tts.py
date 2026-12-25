"""Offline text-to-speech wrapper backed by Piper (lazy-loaded)."""

from __future__ import annotations

import importlib.util
import io
import re
import sys
import wave
from array import array
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from assistant.config import Config

DEFAULT_EN_VOICE = "en_US-lessac-medium.onnx"
DEFAULT_HI_VOICE = "hi_IN-priyamvada-medium.onnx"
FALLBACK_HI_VOICE = "hi_IN-rohan-medium.onnx"
_LEAD_SILENCE_MS = 300
_DEFAULT_MAX_PAUSE_MS = 110
_VOICE_CACHE: dict[str, Any] = {}
_MARKDOWN_CHARS_RE = re.compile(r"[*`#]+")
_PUNCT_CLUSTER_RE = re.compile(r"([.?!,।])\1+")
_WHITESPACE_RE = re.compile(r"\s+")
_WORD_SPAN_RE = re.compile(r"\S+")
_NON_WORD_RE = re.compile(r"\W+", re.UNICODE)
_SOFT_PUNCT_RE = re.compile(r"[,;:]")
_HARD_PUNCT_RE = re.compile(r"[.?!।]")


def pcm_duration_ms(pcm_bytes: bytes, sample_rate: int, channels: int = 1, sampwidth: int = 2) -> int:
    """Return exact PCM duration in milliseconds."""
    bps = max(1, sample_rate) * max(1, channels) * max(1, sampwidth)
    return max(0, int(len(pcm_bytes) / bps * 1000))


def _norm_cue_word(word: str) -> str:
    return _NON_WORD_RE.sub("", (word or "").lower())


def _token_weight(token: str) -> float:
    base = float(max(1, len(_norm_cue_word(token))))
    if _HARD_PUNCT_RE.search(token):
        return base + 0.5
    if _SOFT_PUNCT_RE.search(token):
        return base + 0.3
    return base


def build_proportional_cues(display_text: str, duration_ms: int) -> list[dict[str, int]]:
    """Spread word cues across [0, duration_ms] weighted by character length (tiny punct weight)."""
    text = display_text or ""
    spans = list(_WORD_SPAN_RE.finditer(text))
    if not spans:
        return []
    dur = max(0, int(duration_ms))
    weights = [_token_weight(m.group(0)) for m in spans]
    total = sum(weights) or float(len(spans))
    cues: list[dict[str, int]] = []
    acc = 0.0
    for idx, (m, w) in enumerate(zip(spans, weights)):
        start_ms = int(round(acc / total * dur)) if dur > 0 else 0
        acc += w
        end_ms = dur if idx == len(spans) - 1 else (int(round(acc / total * dur)) if dur > 0 else 0)
        end_ms = max(start_ms, end_ms)
        char_end = len(text) if idx == len(spans) - 1 else m.end()
        cues.append({"start_ms": start_ms, "end_ms": end_ms, "char_end": char_end})
    return cues


def _is_cue_match(target_norm: str, boundary_norm: str) -> bool:
    if not target_norm or not boundary_norm:
        return False
    if target_norm == boundary_norm:
        return True
    # Handle subtle Hinglish TTS hint elongations (e.g. "kya" vs "kyaa", "kyun" vs "kyoon").
    if target_norm.startswith(boundary_norm[:2]) and abs(len(target_norm) - len(boundary_norm)) <= 2:
        return boundary_norm.startswith(target_norm[:2])
    return False


def map_word_boundaries_to_cues(
    display_text: str,
    boundaries: list[dict[str, Any]],
    duration_ms: int,
    extend_to_end: bool = True,
) -> list[dict[str, int]]:
    """Map edge-tts WordBoundary timings onto display_text spans with trailing punctuation attached."""
    text = display_text or ""
    spans = list(_WORD_SPAN_RE.finditer(text))
    if not spans:
        return []
    dur = max(0, int(duration_ms))
    if not boundaries:
        return build_proportional_cues(text, dur)

    span_norms = [_norm_cue_word(m.group(0)) for m in spans]
    cues: list[dict[str, int]] = []
    cursor = 0
    last_start = 0
    for b in boundaries:
        b_norm = _norm_cue_word(str(b.get("w") or ""))
        if not b_norm:
            continue
        raw_start = b.get("start_ms", b.get("t_ms", 0))
        start_ms = max(last_start, int(round(float(raw_start or 0))))
        raw_end = b.get("end_ms", start_ms)
        end_ms = max(start_ms, int(round(float(raw_end or start_ms))))

        matched_idx: int | None = None
        limit = min(len(spans), cursor + 5)
        for j in range(cursor, limit):
            if _is_cue_match(span_norms[j], b_norm):
                matched_idx = j
                break
        if matched_idx is None:
            for j in range(cursor, len(spans)):
                if span_norms[j]:
                    matched_idx = j
                    break
        if matched_idx is None:
            continue
        cursor = matched_idx + 1
        last_start = start_ms
        # Match span.end() includes trailing punctuation (e.g. "intuition.") immediately with zero lag.
        char_end = spans[matched_idx].end()
        cues.append({"start_ms": start_ms, "end_ms": end_ms, "char_end": char_end})

    if not cues:
        return build_proportional_cues(text, dur)

    max_end = max(c["end_ms"] for c in cues)
    if dur > 0 and max_end > dur:
        scale = dur / float(max_end)
        prev_s = 0
        for c in cues:
            c["start_ms"] = max(prev_s, min(dur, int(round(c["start_ms"] * scale))))
            c["end_ms"] = max(c["start_ms"], min(dur, int(round(c["end_ms"] * scale))))
            prev_s = c["start_ms"]

    if extend_to_end and cues[-1]["char_end"] < len(text):
        cues[-1]["char_end"] = len(text)
    return cues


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
    """Strip Markdown markers, collapse whitespace, and trim redundant punctuation clusters."""
    cleaned = _MARKDOWN_CHARS_RE.sub("", text)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return _PUNCT_CLUSTER_RE.sub(r"\1", cleaned)


def compress_pauses(
    pcm_bytes: bytes,
    sample_rate: int,
    max_pause_ms: int = _DEFAULT_MAX_PAUSE_MS,
    threshold: int = 250,
) -> bytes:
    """Cap consecutive near-silent 20 ms s16 PCM frames to at most max_pause_ms."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0 or sample_rate <= 0 or max_pause_ms <= 0:
        return pcm_bytes[:usable]
    samples = array("h")
    samples.frombytes(pcm_bytes[:usable])
    frame = max(1, sample_rate * 20 // 1000)
    max_silent = max(1, max_pause_ms // 20)
    out = array("h")
    silent_run = 0
    for i in range(0, len(samples), frame):
        chunk = samples[i : i + frame]
        if max(abs(min(chunk)), abs(max(chunk))) < threshold:
            silent_run += 1
            if silent_run <= max_silent:
                out.extend(chunk)
        else:
            silent_run = 0
            out.extend(chunk)
    return out.tobytes()


def select_voice_path(
    text: str,
    models_dir: str | Path,
    en_voice: str = DEFAULT_EN_VOICE,
    hi_voice: str = DEFAULT_HI_VOICE,
    single_voice: bool = False,
    preferred_voice: str | None = None,
    fallback_voice: str | None = None,
) -> Path:
    """Pick the Piper ONNX model; single_voice keeps one consistent voice across languages."""
    base = Path(models_dir)
    if single_voice:
        raw_order = (preferred_voice or hi_voice, FALLBACK_HI_VOICE, fallback_voice or en_voice)
    else:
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
        f"Expected {preferred_voice or en_voice}, {hi_voice}, or {FALLBACK_HI_VOICE}."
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


def _load_syn_config(length_scale: float = 1.0) -> Any | None:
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


def _synth_raw_wav_parts(
    clean: str,
    models_dir: str | Path,
    en_voice: str,
    hi_voice: str,
    single_voice: bool,
    preferred_voice: str | None,
    fallback_voice: str | None,
    length_scale: float,
    max_pause_ms: int,
) -> tuple[bytes, int, int, int]:
    voice_path = select_voice_path(
        clean, models_dir, en_voice=en_voice, hi_voice=hi_voice,
        single_voice=single_voice, preferred_voice=preferred_voice, fallback_voice=fallback_voice,
    )
    voice = _load_voice(voice_path)
    syn_cfg = _load_syn_config(length_scale=length_scale)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        if syn_cfg is not None:
            try:
                voice.synthesize_wav(clean, wf, syn_config=syn_cfg)
            except TypeError:
                voice.synthesize_wav(clean, wf)
        else:
            voice.synthesize_wav(clean, wf)
    with wave.open(io.BytesIO(buf.getvalue()), "rb") as rf:
        params = rf.getparams()
        frames = rf.readframes(params.nframes)
    if params.sampwidth == 2 and max_pause_ms > 0:
        frames = compress_pauses(frames, params.framerate, max_pause_ms=max_pause_ms)
    return frames, params.framerate, params.sampwidth, params.nchannels


def synthesize_pcm(text: str, cfg: Config) -> tuple[bytes, int, int, int]:
    """Synthesize pause-compressed raw PCM; falls back cleanly from edge to local piper."""
    clean = strip_markdown(text)
    if not clean:
        raise TTSError("Nothing to speak.")
    prov = (cfg.voice_provider or "piper").strip().lower()
    if prov == "edge":
        try:
            from assistant.voice.providers import get_tts_provider
            return get_tts_provider("edge").synthesize_pcm(text, cfg)  # type: ignore[attr-defined]
        except Exception as exc:
            print(f"[TTS error] edge-tts failed ({exc}); falling back to piper", file=sys.stderr, flush=True)
            fallback_model = cfg.voice_fallback_model or cfg.en_voice_model
            return _synth_raw_wav_parts(
                clean, cfg.voice_models_dir,
                en_voice=cfg.en_voice_model, hi_voice=cfg.hi_voice_model,
                single_voice=True, preferred_voice=fallback_model,
                fallback_voice=cfg.hi_voice_model,
                length_scale=cfg.voice_length_scale, max_pause_ms=cfg.voice_max_pause_ms,
            )
    return _synth_raw_wav_parts(
        clean,
        cfg.voice_models_dir,
        en_voice=cfg.en_voice_model,
        hi_voice=cfg.hi_voice_model,
        single_voice=cfg.voice_single_voice,
        preferred_voice=cfg.voice_model,
        fallback_voice=cfg.voice_fallback_model,
        length_scale=cfg.voice_length_scale,
        max_pause_ms=cfg.voice_max_pause_ms,
    )


def synthesize_to_wav(
    text: str,
    out_path: str | Path,
    models_dir: str | Path,
    en_voice: str = DEFAULT_EN_VOICE,
    hi_voice: str = DEFAULT_HI_VOICE,
    single_voice: bool = False,
    preferred_voice: str | None = None,
    fallback_voice: str | None = None,
    length_scale: float = 1.0,
    lead_silence_ms: int = _LEAD_SILENCE_MS,
    max_pause_ms: int = _DEFAULT_MAX_PAUSE_MS,
    provider: str = "piper",
    rate: str = "+4%",
) -> Path:
    """Synthesize speech locally to a WAV file (with edge->piper fallback if provider='edge')."""
    clean = strip_markdown(text)
    if not clean:
        raise TTSError("Nothing to speak.")
    dest = Path(out_path)
    if (provider or "piper").strip().lower() == "edge":
        try:
            from types import SimpleNamespace
            from assistant.voice.providers import get_tts_provider
            edge_cfg = SimpleNamespace(
                voice_model=preferred_voice or "en-IN-NeerjaNeural",
                voice_rate=rate,
                voice_max_pause_ms=max_pause_ms,
                voice_lead_silence_ms=lead_silence_ms,
            )
            return get_tts_provider("edge").synthesize(text, dest, edge_cfg)  # type: ignore[arg-type]
        except Exception as exc:
            print(f"[TTS error] edge-tts failed ({exc}); falling back to piper", file=sys.stderr, flush=True)
            preferred_voice = fallback_voice or en_voice
            single_voice = True
    frames, sr, sw, ch = _synth_raw_wav_parts(
        clean, models_dir, en_voice, hi_voice, single_voice,
        preferred_voice, fallback_voice, length_scale, max_pause_ms,
    )
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(sw)
        wf.setframerate(sr)
        wf.writeframes(frames)
    _prepend_silence_wav(dest, lead_ms=lead_silence_ms)
    return dest
