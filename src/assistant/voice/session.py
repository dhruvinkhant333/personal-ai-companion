"""Voice session orchestration for Personal AI Companion (Milestone 4)."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Callable

from assistant.config import Config
from assistant.voice.audio import AudioError, audio_tools_status, play_wav, record_push_to_talk
from assistant.voice.stt import STTError, is_stt_available, transcribe_wav
from assistant.voice.tts import TTSError, is_tts_available, synthesize_to_wav

_VALID_LANGS = {None, "en", "hi", "hinglish"}


def _flag(ok: bool) -> str:
    return "available" if ok else "missing"


def voice_status(cfg: Config) -> str:
    """Return a read-only status report for local voice tools and models."""
    tools = audio_tools_status()
    models_dir = cfg.voice_models_dir
    onnx_files = (
        sorted(p.name for p in models_dir.glob("*.onnx") if p.is_file())
        if models_dir.is_dir()
        else []
    )
    lines = [
        "Voice status:",
        f"  pw-record:      {_flag(tools.get('pw-record', False))}",
        f"  pw-play:        {_flag(tools.get('pw-play', False))}",
        f"  faster-whisper: {_flag(is_stt_available())}",
        f"  whisper model:  {Path(cfg.whisper_model).name} (beam_size={cfg.whisper_beam_size})",
        f"  piper:          {_flag(is_tts_available())}",
        f"  models dir:     {models_dir}",
        f"  .onnx models:   {', '.join(onnx_files) if onnx_files else '(none found)'}",
    ]
    return "\n".join(lines)


def speak_text(text: str, cfg: Config) -> str | None:
    """Synthesize text to a temp WAV, play it, and always remove the temp file."""
    content = text.strip()
    if not content:
        return "Nothing to speak."
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        synthesize_to_wav(
            content,
            tmp_path,
            cfg.voice_models_dir,
            en_voice=cfg.en_voice_model,
            hi_voice=cfg.hi_voice_model,
        )
        play_wav(tmp_path)
        return None
    except (TTSError, AudioError, OSError) as exc:
        return str(exc)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def talk_once(
    language: str | None,
    cfg: Config,
    handle_chat_fn: Callable[[str], str],
    speech_prep_fn: Callable[[str], str] | None = None,
) -> str:
    """Record push-to-talk audio, transcribe, chat, and speak the reply."""
    if language not in _VALID_LANGS:
        return (
            f"Unsupported language: {language!r}. "
            "Use 'en', 'hi', 'hinglish', or omit for auto-detect."
        )
    if language == "en":
        stt_lang: str | None = "en"
        init_prompt: str | None = None
    elif language in {"hi", "hinglish"}:
        stt_lang = "hi"
        init_prompt = cfg.whisper_initial_prompt
    else:
        stt_lang = None
        init_prompt = cfg.whisper_initial_prompt
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        record_push_to_talk(tmp_path)
        print(f"[Transcribing with {Path(cfg.whisper_model).name}...]", flush=True)
        transcript, detected_lang = transcribe_wav(
            tmp_path,
            model_size=cfg.whisper_model,
            language=stt_lang,
            beam_size=cfg.whisper_beam_size,
            initial_prompt=init_prompt,
        )
    except (AudioError, STTError, OSError) as exc:
        return str(exc)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    cleaned = transcript.strip()
    if not cleaned:
        return "No speech detected."
    lang_label = detected_lang or language or "auto"
    print(f"[You ({lang_label})]: {cleaned}")
    reply = handle_chat_fn(cleaned)
    if reply:
        spoken = reply
        if language in {"hi", "hinglish"} and speech_prep_fn is not None:
            try:
                converted = speech_prep_fn(reply).strip()
                if converted:
                    spoken = converted
            except Exception:
                spoken = reply
        err = speak_text(spoken, cfg)
        if err:
            print(f"[voice] {err}")
    return ""
