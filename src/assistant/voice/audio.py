"""Local PipeWire push-to-talk recording and WAV playback helpers."""

from collections.abc import Callable, Iterable
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import wave

RECORD_CMD = "pw-record"
PLAY_CMD = "pw-play"
CAT_CMD = "pw-cat"
_SENT_SPLIT_RE = re.compile(r"(?<=[.?!।])\s+")
LIVE_PROMPT = "[MIC LIVE — speak now, press Enter to stop]"
OFF_PROMPT = "[MIC OFF]"

_ACTIVE_PLAY_LOCK = threading.Lock()
_ACTIVE_PLAY_PROCS: set[subprocess.Popen[bytes]] = set()
_ACTIVE_STOP_EVENT: threading.Event | None = None


def set_playback_stop_event(ev: threading.Event | None) -> None:
    """Register the active stop_speaking_event checked by play_pcm_stream / play_wav."""
    global _ACTIVE_STOP_EVENT
    _ACTIVE_STOP_EVENT = ev


def register_playback_proc(proc: subprocess.Popen[bytes]) -> None:
    """Track an active playback/decode subprocess so barge-in can kill it immediately."""
    with _ACTIVE_PLAY_LOCK:
        _ACTIVE_PLAY_PROCS.add(proc)


def unregister_playback_proc(proc: subprocess.Popen[bytes]) -> None:
    """Remove a finished playback/decode subprocess from tracking."""
    with _ACTIVE_PLAY_LOCK:
        _ACTIVE_PLAY_PROCS.discard(proc)


def stop_active_playback() -> int:
    """Terminate/kill all active playback processes immediately; return count."""
    with _ACTIVE_PLAY_LOCK:
        procs = list(_ACTIVE_PLAY_PROCS)
        _ACTIVE_PLAY_PROCS.clear()
    for proc in procs:
        if proc.poll() is not None:
            continue
        try:
            proc.terminate()
        except OSError:
            continue
        try:
            proc.wait(timeout=0.4)
            continue
        except subprocess.TimeoutExpired:
            pass
        try:
            proc.kill()
        except OSError:
            continue
        try:
            proc.wait(timeout=0.4)
        except subprocess.TimeoutExpired:
            pass
    return len(procs)


class AudioError(RuntimeError):
    """Raised when local audio recording or playback fails."""


def audio_tools_status() -> dict[str, bool]:
    """Return availability of required PipeWire CLI tools on PATH."""
    return {
        RECORD_CMD: bool(shutil.which(RECORD_CMD)),
        PLAY_CMD: bool(shutil.which(PLAY_CMD)),
    }


def _stop_process(proc: subprocess.Popen[bytes]) -> None:
    """Stop a subprocess gracefully with SIGINT, then terminate, then kill."""
    if proc.poll() is not None:
        return
    try:
        proc.send_signal(signal.SIGINT)
    except OSError:
        return
    try:
        proc.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
    except OSError:
        return
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def _read_stderr_snippet(proc: subprocess.Popen[bytes], limit: int = 300) -> str:
    """Read and close stderr safely once the process has stopped."""
    if proc.stderr is None:
        return ""
    try:
        if proc.poll() is None:
            return ""
        raw = proc.stderr.read()
    except OSError:
        return ""
    finally:
        proc.stderr.close()
    text = raw.decode("utf-8", errors="replace").strip()
    return text[:limit]


def record_push_to_talk(
    out_path: str | Path,
    input_fn: Callable[[str], str] = input,
    warmup_sec: float = 0.35,
) -> Path:
    """Record 16 kHz mono s16 WAV audio until the user presses Enter."""
    if not shutil.which(RECORD_CMD):
        raise AudioError("pw-record not found on PATH.")

    target = Path(out_path)
    stderr_snippet = ""
    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            [
                RECORD_CMD,
                "--rate",
                "16000",
                "--channels",
                "1",
                "--format",
                "s16",
                str(target),
            ],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if warmup_sec > 0:
            time.sleep(warmup_sec)
        print(LIVE_PROMPT, flush=True)
        try:
            input_fn("")
        except (EOFError, KeyboardInterrupt):
            pass
    except OSError as exc:
        raise AudioError(f"Failed to start {RECORD_CMD}: {exc}") from exc
    finally:
        try:
            if proc is not None:
                _stop_process(proc)
                stderr_snippet = _read_stderr_snippet(proc)
        finally:
            print(OFF_PROMPT, flush=True)

    if not target.exists() or target.stat().st_size == 0:
        detail = f" ({stderr_snippet})" if stderr_snippet else ""
        raise AudioError(f"Recording produced no audio data: {target}{detail}")
    return target


def play_wav(wav_path: str | Path, stop_event: threading.Event | None = None) -> None:
    """Play a WAV file via pw-play (interruptible via stop_event / stop_active_playback)."""
    if not shutil.which(PLAY_CMD):
        raise AudioError("pw-play not found on PATH.")

    target = Path(wav_path)
    if not target.exists():
        raise AudioError(f"WAV file not found: {wav_path}")
    if stop_event is not None and stop_event.is_set():
        return

    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            [PLAY_CMD, str(target)],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        register_playback_proc(proc)
        while proc.poll() is None:
            if stop_event is not None and stop_event.is_set():
                proc.terminate()
                break
            time.sleep(0.03)
        proc.wait(timeout=2)
    except OSError as exc:
        if stop_event is not None and stop_event.is_set():
            return
        raise AudioError(f"Failed to run {PLAY_CMD}: {exc}") from exc
    finally:
        if proc is not None:
            unregister_playback_proc(proc)
            stderr = _read_stderr_snippet(proc)
        else:
            stderr = ""

    if stop_event is not None and stop_event.is_set():
        return
    if proc is not None and proc.returncode not in (0, None):
        suffix = f": {stderr}" if stderr else ""
        raise AudioError(f"{PLAY_CMD} exited with status {proc.returncode}{suffix}")


def split_sentences(text: str, min_chars: int = 24) -> list[str]:
    """Split text cleanly on sentence boundaries while merging very short fragments."""
    compact = " ".join((text or "").split())
    if not compact:
        return []
    raw_parts = [p.strip() for p in _SENT_SPLIT_RE.split(compact) if p.strip()]
    if not raw_parts:
        return [compact]
    merged: list[str] = []
    buf = ""
    for part in raw_parts:
        buf = f"{buf} {part}".strip() if buf else part
        if len(buf) >= min_chars:
            merged.append(buf)
            buf = ""
    if buf:
        if merged:
            merged[-1] = f"{merged[-1]} {buf}"
        else:
            merged.append(buf)
    return merged


def play_pcm_stream(
    chunk_iter: Iterable[bytes],
    sample_rate: int,
    channels: int = 1,
    lead_silence_ms: int = 150,
    stop_event: threading.Event | None = None,
    on_start: Callable[[], None] | None = None,
) -> None:
    """Stream raw s16 PCM chunks via pw-cat with single startup lead silence (fallback: pw-play)."""
    silence = b"\x00" * (max(0, int(sample_rate * lead_silence_ms / 1000)) * max(1, channels) * 2)
    eff_stop = stop_event if stop_event is not None else _ACTIVE_STOP_EVENT
    if eff_stop is not None and eff_stop.is_set():
        return
    if shutil.which(CAT_CMD):
        proc: subprocess.Popen[bytes] | None = None
        wrote_lead = False
        try:
            proc = subprocess.Popen(
                [CAT_CMD, "--playback", "--raw", "--rate", str(sample_rate), "--channels", str(channels), "--format", "s16", "-"],
                shell=False,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            register_playback_proc(proc)
            assert proc.stdin is not None
            for chunk in chunk_iter:
                if eff_stop is not None and eff_stop.is_set():
                    break
                if not chunk:
                    continue
                if not wrote_lead:
                    if silence:
                        proc.stdin.write(silence)
                    wrote_lead = True
                    proc.stdin.write(chunk)
                    proc.stdin.flush()
                    if on_start is not None:
                        try: on_start()
                        except Exception: pass
                    continue
                proc.stdin.write(chunk)
                proc.stdin.flush()
            try:
                proc.stdin.close()
            except OSError:
                pass
            if eff_stop is not None and eff_stop.is_set():
                return
            proc.wait(timeout=30)
            if eff_stop is not None and eff_stop.is_set():
                return
            if proc.returncode not in (0, None):
                detail = _read_stderr_snippet(proc)
                raise AudioError(f"{CAT_CMD} exited with status {proc.returncode}" + (f": {detail}" if detail else ""))
            return
        except OSError as exc:
            if eff_stop is not None and eff_stop.is_set():
                return
            raise AudioError(f"Failed to stream via {CAT_CMD}: {exc}") from exc
        finally:
            if proc is not None:
                unregister_playback_proc(proc)
                if proc.poll() is None:
                    _stop_process(proc)
                _read_stderr_snippet(proc)

    # Fallback: concatenate to temp WAV and play with pw-play.
    pcm_all = bytearray()
    for chunk in chunk_iter:
        if eff_stop is not None and eff_stop.is_set():
            return
        if chunk:
            pcm_all.extend(chunk)
    if not pcm_all or (eff_stop is not None and eff_stop.is_set()):
        return
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        with wave.open(str(tmp_path), "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(silence + bytes(pcm_all))
        if on_start is not None:
            try: on_start()
            except Exception: pass
        play_wav(tmp_path, stop_event=eff_stop)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
