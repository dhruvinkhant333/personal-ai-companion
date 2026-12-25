"""Local PipeWire push-to-talk recording and WAV playback helpers."""

from collections.abc import Callable
from pathlib import Path
import shutil
import signal
import subprocess
import time

RECORD_CMD = "pw-record"
PLAY_CMD = "pw-play"
LIVE_PROMPT = "[MIC LIVE — speak now, press Enter to stop]"
OFF_PROMPT = "[MIC OFF]"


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


def play_wav(wav_path: str | Path) -> None:
    """Play a WAV file via pw-play."""
    if not shutil.which(PLAY_CMD):
        raise AudioError("pw-play not found on PATH.")

    target = Path(wav_path)
    if not target.exists():
        raise AudioError(f"WAV file not found: {wav_path}")

    try:
        result = subprocess.run(
            [PLAY_CMD, str(target)],
            shell=False,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise AudioError(f"Failed to run {PLAY_CMD}: {exc}") from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:300]
        suffix = f": {detail}" if detail else ""
        raise AudioError(
            f"{PLAY_CMD} exited with status {result.returncode}{suffix}"
        )
