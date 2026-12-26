"""Edge TTS online provider (lazy-imported) with ffmpeg in-memory PCM decoding."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import inspect
import re
import shutil
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Any

from assistant.config import Config
from assistant.voice.tts import (
    TTSError,
    compress_pauses,
    map_word_boundaries_to_cues,
    pcm_duration_ms,
    strip_markdown,
)

_SAMPLE_RATE = 24000
_SAMPLE_WIDTH = 2
_CHANNELS = 1
_TIMEOUT_S = 15.0

PROSODY_MAP: dict[str, tuple[str, str]] = {
    "happy": ("+8%", "+3Hz"),
    "surprised": ("+8%", "+3Hz"),
    "teasing_smirk": ("+6%", "+2Hz"),
    "curious_tilt": ("+4%", "+1Hz"),
    "warm_care": ("-2%", "-2Hz"),
    "sleepy": ("-2%", "-2Hz"),
    "focused": ("+4%", "+0Hz"),
    "neutral": ("+4%", "+0Hz"),
    "soft_smile": ("+4%", "+0Hz"),
    "thinking": ("+2%", "+0Hz"),
}


def prosody_for_expression(expression: str | None = None, fallback_rate: str = "+4%") -> tuple[str, str]:
    """Return (rate, pitch) prosody tuple mapped from an expression or vibe key."""
    key = str(expression or "").strip().lower()
    if key in PROSODY_MAP:
        return PROSODY_MAP[key]
    return (str(fallback_rate or "+4%").strip() or "+4%", "+0Hz")

_HINGLISH_TTS_HINTS: dict[str, str] = {
    "kya": "kyaa",
    "kyu": "kyoo",
    "kyun": "kyoon",
    "kyunki": "kyoonki",
}
_HINT_RE = re.compile(r"\b(" + "|".join(_HINGLISH_TTS_HINTS) + r")\b", re.IGNORECASE)

_EDGE_LOCK = threading.Lock()
_EDGE_LOOP: asyncio.AbstractEventLoop | None = None
_EDGE_THREAD: threading.Thread | None = None
_EDGE_CONNECTOR: Any = None


def _ensure_edge_loop() -> asyncio.AbstractEventLoop:
    global _EDGE_LOOP, _EDGE_THREAD
    with _EDGE_LOCK:
        if _EDGE_LOOP is not None and not _EDGE_LOOP.is_closed() and _EDGE_THREAD is not None and _EDGE_THREAD.is_alive():
            return _EDGE_LOOP
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        def _runner() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()
        t = threading.Thread(target=_runner, name="edge-tts-loop", daemon=True)
        t.start()
        ready.wait(timeout=2.0)
        _EDGE_LOOP, _EDGE_THREAD = loop, t
        return loop


def _get_or_create_connector(loop: asyncio.AbstractEventLoop) -> Any:
    """Return a reusable aiohttp.TCPConnector bound to loop (None if aiohttp unavailable)."""
    global _EDGE_CONNECTOR
    if _EDGE_CONNECTOR is not None and not getattr(_EDGE_CONNECTOR, "closed", True):
        conn_loop = getattr(_EDGE_CONNECTOR, "_loop", None)
        if conn_loop is None or conn_loop is loop:
            return _EDGE_CONNECTOR
    try:
        import aiohttp
    except ImportError:
        return None
    async def _make() -> Any:
        return aiohttp.TCPConnector(limit=4, keepalive_timeout=45)
    fut = asyncio.run_coroutine_threadsafe(_make(), loop)
    try:
        _EDGE_CONNECTOR = fut.result(timeout=2.0)
    except Exception:
        _EDGE_CONNECTOR = None
    return _EDGE_CONNECTOR


def _build_communicate(
    edge_tts_mod: Any,
    text: str,
    voice: str,
    rate: str,
    connector: Any,
    want_boundary: bool = False,
    pitch: str = "+0Hz",
) -> Any:
    kwargs: dict[str, Any] = {"voice": voice, "rate": rate}
    clean_pitch = str(pitch or "").strip()
    try:
        params = inspect.signature(edge_tts_mod.Communicate.__init__).parameters
        if "pitch" in params and clean_pitch not in {"", "+0Hz", "-0Hz", "0Hz"}:
            kwargs["pitch"] = clean_pitch
        if connector is not None and "connector" in params:
            kwargs["connector"] = connector
        if want_boundary and "boundary" in params:
            kwargs["boundary"] = "WordBoundary"
    except (TypeError, ValueError):
        pass
    return edge_tts_mod.Communicate(text, **kwargs)


_EDGE_SENT_RE = re.compile(r".*?(?:[.?!।](?:\s+|$)|$)", re.DOTALL)


def split_edge_chunks(text: str, single_limit: int = 350, chunk_limit: int = 300) -> list[str]:
    """Return 1 chunk for replies <= single_limit chars, else sentence-aligned ~chunk_limit chunks."""
    clean = apply_hinglish_hints(strip_markdown(text))
    if not clean:
        return []
    if len(clean) <= single_limit:
        return [clean]
    parts = [m.group(0).strip() for m in _EDGE_SENT_RE.finditer(clean) if m.group(0).strip()]
    chunks: list[str] = []
    cur = ""
    for p in parts:
        if not cur:
            cur = p
        elif len(cur) + 1 + len(p) <= chunk_limit:
            cur = f"{cur} {p}"
        else:
            chunks.append(cur)
            cur = p
    if cur:
        chunks.append(cur)
    return chunks or [clean]


def _fetch_mp3_with_timings(
    text: str, voice: str, rate: str, timeout_s: float = _TIMEOUT_S, pitch: str = "+0Hz"
) -> tuple[bytes, list[dict[str, Any]]]:
    try:
        import edge_tts
    except ImportError as exc:
        raise TTSError("edge-tts is not installed.") from exc

    async def _collect(connector: Any) -> tuple[bytes, list[dict[str, Any]]]:
        comm = _build_communicate(edge_tts, text, voice, rate, connector, want_boundary=True, pitch=pitch)
        buf = bytearray()
        timings: list[dict[str, Any]] = []
        async for chunk in comm.stream():
            ctype = chunk.get("type")
            if ctype == "audio" and chunk.get("data"):
                buf.extend(chunk["data"])
            elif ctype == "WordBoundary" and chunk.get("text"):
                off_ticks = int(chunk.get("offset") or 0)
                dur_ticks = int(chunk.get("duration") or 0)
                start_ms = max(0, off_ticks // 10_000)
                end_ms = max(start_ms, (off_ticks + dur_ticks) // 10_000)
                timings.append({"start_ms": start_ms, "end_ms": end_ms, "w": str(chunk["text"])})
        return bytes(buf), timings

    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            data, timings = _run_on_edge_loop(_collect, timeout_s=timeout_s)
            if data:
                return data, timings
            last_exc = TTSError("edge-tts returned empty audio.")
        except Exception as exc:
            last_exc = TTSError(f"edge-tts failed: {type(exc).__name__}: {exc}")
        if attempt == 0:
            print(f"[TTS] edge-tts retry with fresh connector... ({last_exc})", flush=True)
            close_edge_loop()
    assert last_exc is not None
    raise last_exc


def stream_edge_chunks_to_pwcat(
    text: str,
    cfg: Config,
    stop_check: Callable[[], bool] | None = None,
    on_audio_start: Callable[[dict[str, Any]], None] | None = None,
    on_mouth: Callable[[float], None] | None = None,
    pre_wait: Callable[[], None] | None = None,
    rate: str | None = None,
    pitch: str = "+0Hz",
) -> tuple[float, list[dict[str, Any]]]:
    """Fetch full reply (1 call <=350 chars; prefetched chunks >350) into ONE continuous pw-cat.

    Fires on_audio_start ONLY when the first decoded PCM bytes are written to pw-cat.
    Optional pre_wait runs right before starting pw-cat so a thinking filler finishes cleanly.
    """
    chunks = split_edge_chunks(text)
    if not chunks:
        raise TTSError("Nothing to speak.")
    pwcat_bin = shutil.which("pw-cat")
    if not pwcat_bin:
        raise TTSError("pw-cat not found on PATH.")

    from concurrent.futures import ThreadPoolExecutor
    from assistant.voice.audio import compute_pcm_rms, register_playback_proc, unregister_playback_proc

    t0 = time.monotonic()
    first_audio_ms = -1.0
    all_timings: list[dict[str, Any]] = []
    first_dur_ms = 0
    first_cues: list[dict[str, int]] = []
    pw_proc: subprocess.Popen[bytes] | None = None
    smooth_rms = 0.0
    use_rate = str(rate or cfg.voice_rate).strip() or cfg.voice_rate
    use_pitch = str(pitch or "+0Hz").strip() or "+0Hz"

    def _emit_mouth(level: float) -> None:
        if on_mouth is not None:
            try: on_mouth(round(max(0.0, min(1.0, float(level))), 3))
            except Exception: pass

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            futs = [pool.submit(_fetch_mp3_with_timings, ch, cfg.voice_model, use_rate, _TIMEOUT_S, use_pitch) for ch in chunks]
            # Wait for chunk 0 and decode BEFORE spawning pw-cat so audio_start & duration_ms are exact.
            for idx, fut in enumerate(futs):
                if stop_check is not None and stop_check():
                    break
                mp3, timings = fut.result()
                if stop_check is not None and stop_check():
                    break
                pcm = _decode_mp3_to_pcm(mp3)
                if cfg.voice_max_pause_ms > 0:
                    pcm = compress_pauses(pcm, _SAMPLE_RATE, max_pause_ms=cfg.voice_max_pause_ms)
                if not pcm:
                    continue
                if idx == 0:
                    if pre_wait is not None:
                        pre_wait()
                    if stop_check is not None and stop_check():
                        break
                    all_timings = timings
                    first_dur_ms = pcm_duration_ms(pcm, _SAMPLE_RATE, _CHANNELS, _SAMPLE_WIDTH)
                    first_cues = map_word_boundaries_to_cues(
                        text, timings, first_dur_ms, extend_to_end=(len(chunks) == 1)
                    )
                    pw_proc = subprocess.Popen(
                        [
                            pwcat_bin, "--playback", "--raw", "--rate", str(_SAMPLE_RATE),
                            "--channels", str(_CHANNELS), "--format", "s16", "-",
                        ],
                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, shell=False,
                    )
                    register_playback_proc(pw_proc)
                assert pw_proc is not None and pw_proc.stdin is not None
                # Write PCM bytes in ~33 ms slices so barge-in, audio_start & ~30Hz lip-sync are snappy.
                step = 1584 if on_mouth is not None else 4800  # 33 ms / 100 ms of s16le 24kHz mono
                for pos in range(0, len(pcm), step):
                    if stop_check is not None and stop_check():
                        break
                    sl = pcm[pos : pos + step]
                    try:
                        pw_proc.stdin.write(sl)
                        pw_proc.stdin.flush()
                    except (BrokenPipeError, OSError, ValueError):
                        break
                    if first_audio_ms < 0:
                        first_audio_ms = (time.monotonic() - t0) * 1000.0
                        if on_audio_start is not None:
                            try:
                                on_audio_start({"duration_ms": first_dur_ms, "cues": first_cues})
                            except Exception:
                                pass
                    if on_mouth is not None:
                        raw = compute_pcm_rms(sl)
                        alpha = 0.80 if raw > smooth_rms else 0.55
                        smooth_rms = smooth_rms * (1.0 - alpha) + raw * alpha
                        _emit_mouth(smooth_rms)
        if pw_proc is not None and pw_proc.stdin is not None:
            try: pw_proc.stdin.close()
            except (BrokenPipeError, OSError, ValueError): pass
        if pw_proc is not None and not (stop_check is not None and stop_check()):
            pw_proc.wait(timeout=30)
        if first_audio_ms < 0 and not (stop_check is not None and stop_check()):
            raise TTSError("edge-tts produced no playable PCM audio.")
        return first_audio_ms, all_timings
    except TTSError:
        raise
    except Exception as exc:
        if stop_check is not None and stop_check():
            return first_audio_ms, all_timings
        raise TTSError(f"edge-tts batch stream failed: {type(exc).__name__}: {exc}") from exc
    finally:
        _emit_mouth(0.0)
        if pw_proc is not None:
            unregister_playback_proc(pw_proc)
            if pw_proc.poll() is None:
                try: pw_proc.terminate()
                except OSError: pass
            if pw_proc.stderr is not None:
                try: pw_proc.stderr.close()
                except OSError: pass


def _run_on_edge_loop(coro_factory: Callable[[Any], Any], timeout_s: float) -> Any:
    """Execute coroutine on persistent loop with reusable TCPConnector; auto-recreate if closed."""
    for attempt in range(2):
        loop = _ensure_edge_loop()
        conn = _get_or_create_connector(loop)
        try:
            fut = asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro_factory(conn), timeout=timeout_s), loop)
            return fut.result(timeout=timeout_s + 1.0)
        except RuntimeError:
            if attempt == 0:
                close_edge_loop()
                continue
            raise


def close_edge_loop() -> None:
    """Safely close reusable connector and background asyncio loop."""
    global _EDGE_LOOP, _EDGE_THREAD, _EDGE_CONNECTOR
    with _EDGE_LOCK:
        loop, conn = _EDGE_LOOP, _EDGE_CONNECTOR
        _EDGE_LOOP = _EDGE_THREAD = _EDGE_CONNECTOR = None
    if loop is not None and not loop.is_closed():
        if conn is not None and not getattr(conn, "closed", True):
            try:
                asyncio.run_coroutine_threadsafe(conn.close(), loop).result(timeout=1.5)
            except Exception:
                pass
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            pass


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


def _fetch_mp3(text: str, voice: str, rate: str, timeout_s: float = _TIMEOUT_S, pitch: str = "+0Hz") -> bytes:
    try:
        import edge_tts
    except ImportError as exc:
        raise TTSError("edge-tts is not installed.") from exc

    async def _collect(connector: Any) -> bytes:
        comm = _build_communicate(edge_tts, text, voice, rate, connector, pitch=pitch)
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                buf.extend(chunk["data"])
        return bytes(buf)

    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            data = _run_on_edge_loop(_collect, timeout_s=timeout_s)
            if data:
                return data
            last_exc = TTSError("edge-tts returned empty audio.")
        except Exception as exc:
            last_exc = TTSError(f"edge-tts failed: {type(exc).__name__}: {exc}")
        if attempt == 0:
            print(f"[TTS] edge-tts retry with fresh connector... ({last_exc})", flush=True)
            close_edge_loop()
    assert last_exc is not None
    raise last_exc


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
            timeout=8,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        raise TTSError(f"ffmpeg decode failed: {exc}") from exc
    if not proc.stdout:
        raise TTSError("ffmpeg returned empty PCM.")
    return proc.stdout


def stream_edge_to_pwcat(
    text: str,
    cfg: Config,
    stop_check: Callable[[], bool] | None = None,
    on_first_audio: Callable[[], None] | None = None,
    rate: str | None = None,
    pitch: str = "+0Hz",
) -> float:
    """Stream edge-tts MP3 chunks directly through ffmpeg into pw-cat.

    Returns first_audio_ms (ms to first audio chunk). Raises TTSError on failure.
    """
    clean = apply_hinglish_hints(strip_markdown(text))
    if not clean:
        raise TTSError("Nothing to speak.")
    ffmpeg_bin, pwcat_bin = shutil.which("ffmpeg"), shutil.which("pw-cat")
    if not ffmpeg_bin or not pwcat_bin:
        raise TTSError("ffmpeg or pw-cat not found on PATH.")
    try:
        import edge_tts
    except ImportError as exc:
        raise TTSError("edge-tts is not installed.") from exc

    from assistant.voice.audio import register_playback_proc, unregister_playback_proc

    t0 = time.monotonic()
    first_audio_ms = -1.0
    ff_proc: subprocess.Popen[bytes] | None = None
    pw_proc: subprocess.Popen[bytes] | None = None
    try:
        ff_proc = subprocess.Popen(
            [
                ffmpeg_bin, "-y", "-loglevel", "error", "-f", "mp3", "-i", "pipe:0",
                "-f", "s16le", "-ar", str(_SAMPLE_RATE), "-ac", str(_CHANNELS), "pipe:1",
            ],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
        )
        register_playback_proc(ff_proc)
        pw_proc = subprocess.Popen(
            [
                pwcat_bin, "--playback", "--raw", "--rate", str(_SAMPLE_RATE),
                "--channels", str(_CHANNELS), "--format", "s16", "-",
            ],
            stdin=ff_proc.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, shell=False,
        )
        register_playback_proc(pw_proc)
        if ff_proc.stdout is not None:
            ff_proc.stdout.close()

        async def _pump(connector: Any) -> None:
            nonlocal first_audio_ms
            assert ff_proc is not None and ff_proc.stdin is not None
            comm = _build_communicate(edge_tts, clean, cfg.voice_model, str(rate or cfg.voice_rate).strip() or cfg.voice_rate, connector, pitch=str(pitch or "+0Hz").strip() or "+0Hz")
            async for chunk in comm.stream():
                if stop_check is not None and stop_check():
                    break
                if chunk.get("type") == "audio" and chunk.get("data"):
                    if first_audio_ms < 0:
                        first_audio_ms = (time.monotonic() - t0) * 1000.0
                        if on_first_audio is not None:
                            try: on_first_audio()
                            except Exception: pass
                    ff_proc.stdin.write(chunk["data"])
                    ff_proc.stdin.flush()

        _run_on_edge_loop(_pump, timeout_s=_TIMEOUT_S)
        if ff_proc.stdin is not None:
            try:
                ff_proc.stdin.close()
            except OSError:
                pass
        if stop_check is not None and stop_check():
            return first_audio_ms
        if first_audio_ms < 0:
            raise TTSError("edge-tts returned empty audio.")
        ff_proc.wait(timeout=10)
        pw_proc.wait(timeout=15)
        if ff_proc.returncode not in (0, None):
            err = ff_proc.stderr.read().decode("utf-8", errors="replace").strip()[:180] if ff_proc.stderr else ""
            raise TTSError(f"ffmpeg stream failed ({ff_proc.returncode}): {err}")
        return first_audio_ms
    except TTSError:
        raise
    except Exception as exc:
        if stop_check is not None and stop_check():
            return first_audio_ms
        raise TTSError(f"edge-tts stream failed: {type(exc).__name__}: {exc}") from exc
    finally:
        for p in (pw_proc, ff_proc):
            if p is not None:
                unregister_playback_proc(p)
                if p.poll() is None:
                    try:
                        p.terminate()
                    except OSError:
                        pass
                if p.stderr is not None:
                    try:
                        p.stderr.close()
                    except OSError:
                        pass


class EdgeTTSProvider:
    """Neural Edge TTS provider using in-memory ffmpeg decoding and pause compression."""

    name = "edge"

    def synthesize_pcm(self, text: str, cfg: Config, rate: str | None = None, pitch: str = "+0Hz") -> tuple[bytes, int, int, int]:
        clean = apply_hinglish_hints(strip_markdown(text))
        if not clean:
            raise TTSError("Nothing to speak.")
        use_rate = str(rate or cfg.voice_rate).strip() or cfg.voice_rate
        mp3 = _fetch_mp3(clean, voice=cfg.voice_model, rate=use_rate, pitch=pitch)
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
