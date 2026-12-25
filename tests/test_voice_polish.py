"""Offline unit tests for Step 1 (Hinglish & Voice Polish)."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

import wave
from assistant.cli import HELP_TEXT, SYSTEM_PROMPT, _handle_slash  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.permissions.registry import PermissionRegistry  # noqa: E402
from assistant.voice.session import talk_once, voice_status  # noqa: E402
from assistant.voice.stt import STTError, clear_stt_cache, transcribe_wav  # noqa: E402
from assistant.voice.tts import (  # noqa: E402
    DEFAULT_HI_VOICE, FALLBACK_HI_VOICE, clear_tts_cache, select_voice_path, synthesize_to_wav,
)


def _make_fake_faster_whisper(
    calls: list[dict[str, object]],
    text: str = "Namaste bhai",
    language: str = "hi",
) -> types.ModuleType:
    class _Seg:
        def __init__(self, content: str) -> None:
            self.text = content

    class _Info:
        def __init__(self, lang: str) -> None:
            self.language = lang

    class _FakeWhisperModel:
        def __init__(self, model_size: str, **kwargs: object) -> None:
            calls.append({"init_model": model_size, "init_kwargs": kwargs})

        def transcribe(self, audio_path: str, **kwargs: object) -> tuple[list[_Seg], _Info]:
            calls.append({"audio_path": audio_path, "kwargs": kwargs})
            return [_Seg(text)], _Info(language)

    mod = types.ModuleType("faster_whisper")
    mod.WhisperModel = _FakeWhisperModel  # type: ignore[attr-defined]
    return mod


def _env_without_whisper_model() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("COMPANION_WHISPER_MODEL", None)
    return env


class TestVoicePolish(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        clear_stt_cache()
        clear_tts_cache()

    def tearDown(self) -> None:
        clear_stt_cache()
        clear_tts_cache()
        self._tmp.cleanup()

    def test_config_whisper_model_resolution_and_defaults(self) -> None:
        with patch.dict(os.environ, _env_without_whisper_model(), clear=True):
            default_cfg = Config(workspace_root=self.tmp)
            self.assertEqual(default_cfg.whisper_model, "small")
            self.assertEqual(default_cfg.hi_voice_model, "hi_IN-priyamvada-medium.onnx")
            self.assertEqual(default_cfg.whisper_beam_size, 1)
            self.assertIsInstance(default_cfg.whisper_initial_prompt, str)
            prompt_lower = default_cfg.whisper_initial_prompt.lower()
            self.assertTrue(
                any(k in prompt_lower for k in ("hinglish", "hindi", "namaste", "bhai", "kya", "hai"))
            )

            turbo_dir = self.tmp / "models" / "whisper" / "large-v3-turbo"
            turbo_dir.mkdir(parents=True)
            (turbo_dir / "model.bin").write_bytes(b"fake-bin")
            auto_cfg = Config(workspace_root=self.tmp)
            self.assertEqual(Path(auto_cfg.whisper_model).resolve(), turbo_dir.resolve())

            hinglish_dir = self.tmp / "models" / "whisper" / "whisper-base-hinglish"
            hinglish_dir.mkdir(parents=True)
            (hinglish_dir / "model.bin").write_bytes(b"fake-hinglish-bin")
            after_cfg = Config(workspace_root=self.tmp)
            self.assertEqual(Path(after_cfg.whisper_model).resolve(), turbo_dir.resolve())

            with patch.dict(os.environ, {"COMPANION_WHISPER_MODEL": "custom-medium"}):
                override_cfg = Config(workspace_root=self.tmp)
                self.assertEqual(override_cfg.whisper_model, "custom-medium")

    def test_transcribe_wav_forwards_beam_size_and_initial_prompt(self) -> None:
        wav = self.tmp / "sample.wav"
        wav.write_bytes(b"RIFFdummy")
        calls: list[dict[str, object]] = []
        fake_mod = _make_fake_faster_whisper(calls, text="Hello dost", language="hi")
        prompt = "Hinglish hint: hello dost"

        with patch.dict(sys.modules, {"faster_whisper": fake_mod}):
            transcript, detected = transcribe_wav(
                wav, model_size="small", language=None, beam_size=5, initial_prompt=prompt
            )
        self.assertEqual((transcript, detected), ("Hello dost", "hi"))
        tx_call = next(c for c in calls if "kwargs" in c)
        self.assertEqual(tx_call["kwargs"]["beam_size"], 5)
        self.assertEqual(tx_call["kwargs"]["initial_prompt"], prompt)
        self.assertIsNone(tx_call["kwargs"]["language"])

    def test_talk_once_language_modes_banner_and_cleanup(self) -> None:
        with patch.dict(os.environ, _env_without_whisper_model(), clear=True):
            cfg = Config(workspace_root=self.tmp)
        cases = [
            ("hinglish", "hi", cfg.whisper_initial_prompt),
            (None, None, cfg.whisper_initial_prompt),
            ("hi", "hi", cfg.whisper_initial_prompt),
            ("en", "en", None),
        ]
        for mode, expected_lang, expected_prompt in cases:
            recorded_wavs: list[Path] = []
            stt_calls: list[dict[str, object]] = []
            out = io.StringIO()

            def _fake_record(out_path: Path, seen: list[Path] = recorded_wavs) -> Path:
                out_path.write_bytes(b"RIFFdata")
                seen.append(Path(out_path))
                return Path(out_path)

            def _fake_transcribe(
                wav_path: Path,
                seen: list[dict[str, object]] = stt_calls,
                lang: str | None = expected_lang,
                **kwargs: object,
            ) -> tuple[str, str]:
                seen.append({"wav_path": wav_path, **kwargs})
                return "test utterance", lang or "hi"

            with self.subTest(mode=mode):
                with (
                    patch("assistant.voice.session.record_push_to_talk", side_effect=_fake_record),
                    patch("assistant.voice.session.transcribe_wav", side_effect=_fake_transcribe),
                    patch("assistant.voice.session.speak_text", return_value=None),
                    patch("sys.stdout", out),
                ):
                    err = talk_once(mode, cfg, lambda text: f"Echo: {text}")
                self.assertEqual(err, "")
                self.assertIn("[Transcribing with ", out.getvalue())
                self.assertEqual(len(stt_calls), 1)
                self.assertEqual(stt_calls[0]["language"], expected_lang)
                self.assertEqual(stt_calls[0]["initial_prompt"], expected_prompt)
                self.assertEqual(stt_calls[0]["beam_size"], cfg.whisper_beam_size)
                self.assertTrue(recorded_wavs and all(not p.exists() for p in recorded_wavs))

        err_wavs: list[Path] = []
        def _fake_record_err(out_path: Path) -> Path:
            out_path.write_bytes(b"RIFFdata")
            err_wavs.append(Path(out_path))
            return Path(out_path)
        with (
            patch("assistant.voice.session.record_push_to_talk", side_effect=_fake_record_err),
            patch("assistant.voice.session.transcribe_wav", side_effect=STTError("boom")),
        ):
            msg = talk_once("hinglish", cfg, lambda text: text)
        self.assertIn("boom", msg)
        self.assertTrue(err_wavs and all(not p.exists() for p in err_wavs))

    def test_system_prompt_voice_status_and_slash_dispatch(self) -> None:
        self.assertIn("hinglish", SYSTEM_PROMPT.lower())
        self.assertIn('{"tool": "<name>", "args": {...}}', SYSTEM_PROMPT)
        self.assertIn("/talk", HELP_TEXT)

        with patch.dict(os.environ, {"COMPANION_WHISPER_MODEL": "/models/large-v3-turbo"}):
            cfg = Config(workspace_root=self.tmp)
        status = voice_status(cfg)
        self.assertIn("large-v3-turbo", status)
        self.assertIn("beam_size", status)
        self.assertIn(str(cfg.whisper_beam_size), status)

        registry = PermissionRegistry(self.tmp, self.tmp / "audit.jsonl", confirm_cb=lambda _p: False)
        chat_fn = lambda text: text
        with patch("assistant.voice.session.talk_once", return_value="ok") as mock_talk:
            should_exit, output = _handle_slash("/talk hinglish", registry, cfg=cfg, chat_fn=chat_fn)
        self.assertFalse(should_exit)
        self.assertEqual(output, "ok")
        self.assertEqual(mock_talk.call_args.args, ("hinglish", cfg, chat_fn))
        self.assertIsNotNone(mock_talk.call_args.kwargs.get("speech_prep_fn"))

    def test_prepend_lead_silence_and_priyamvada_fallback(self) -> None:
        models_dir = self.tmp / "models" / "voice"
        models_dir.mkdir(parents=True)
        rohan = models_dir / FALLBACK_HI_VOICE
        priyamvada = models_dir / DEFAULT_HI_VOICE
        rohan.write_bytes(b"rohan")
        self.assertEqual(select_voice_path("नमस्ते दोस्त", models_dir), rohan)
        priyamvada.write_bytes(b"priyamvada")
        self.assertEqual(select_voice_path("नमस्ते दोस्त", models_dir), priyamvada)

        sample_rate = 16000
        tone = b"\x01\x00" * 100

        class _FakeVoice:
            def synthesize_wav(self, _text: str, wf: wave.Wave_write, **_kw: object) -> None:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(tone)

        fake_piper = types.ModuleType("piper_tts")
        fake_piper.PiperVoice = types.SimpleNamespace(load=lambda _p: _FakeVoice())  # type: ignore[attr-defined]
        fake_piper.SynthesisConfig = lambda length_scale=1.0: {"length_scale": length_scale}  # type: ignore[attr-defined]
        out_wav = self.tmp / "out.wav"
        with patch.dict(sys.modules, {"piper": fake_piper, "piper_tts": fake_piper}):
            synthesize_to_wav("नमस्ते", out_wav, models_dir)

        expected_silence = int(sample_rate * 0.3)
        with wave.open(str(out_wav), "rb") as rf:
            self.assertEqual(rf.getnframes(), expected_silence + 100)
            data = rf.readframes(rf.getnframes())
        self.assertEqual(data[: expected_silence * 2], b"\x00" * (expected_silence * 2))
        self.assertEqual(data[expected_silence * 2 :], tone)

    def test_talk_once_speech_prep_called_only_for_hinglish_or_hi(self) -> None:
        with patch.dict(os.environ, _env_without_whisper_model(), clear=True):
            cfg = Config(workspace_root=self.tmp)
        for mode, expect_prep, expected_spoken in [
            ("hinglish", True, "पायथन टॉपिक"),
            ("hi", True, "पायथन टॉपिक"),
            ("en", False, "Python topic"),
        ]:
            prep_calls: list[str] = []
            spoken_texts: list[str] = []

            def _record(out_path: Path) -> Path:
                out_path.write_bytes(b"RIFFdata")
                return Path(out_path)

            with (
                patch("assistant.voice.session.record_push_to_talk", side_effect=_record),
                patch("assistant.voice.session.transcribe_wav", return_value=("kya haal", "en")),
                patch("assistant.voice.session.speak_text", side_effect=lambda t, _c: spoken_texts.append(t) or None),
            ):
                talk_once(
                    mode,
                    cfg,
                    lambda _t: "Python topic",
                    speech_prep_fn=lambda t, seen=prep_calls: seen.append(t) or "पायथन टॉपिक",
                )
            self.assertEqual(bool(prep_calls), expect_prep, mode)
            self.assertEqual(spoken_texts, [expected_spoken], mode)


if __name__ == "__main__":
    unittest.main()
