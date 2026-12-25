"""Offline unit tests for Milestone 4 voice modules (Python 3.15 stdlib only)."""

from __future__ import annotations

import io
import signal
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.config import Config  # noqa: E402
from assistant.voice.audio import AudioError, play_wav, record_push_to_talk  # noqa: E402
from assistant.voice.session import speak_text, talk_once  # noqa: E402
from assistant.voice.stt import STTError, clear_stt_cache, transcribe_wav  # noqa: E402
from assistant.voice.tts import (  # noqa: E402
    TTSError, clear_tts_cache, select_voice_path, strip_markdown, synthesize_to_wav,
)

EN_MODEL = "en_US-lessac-medium.onnx"
HI_MODEL = "hi_IN-priyamvada-medium.onnx"


def _make_fake_piper(captured: list[str]) -> types.ModuleType:
    class _FakeVoice:
        def synthesize_wav(self, text: str, wav_file: object, *_a: object, **_kw: object) -> None:
            captured.append(text)
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(22050)
            wav_file.writeframes(b"\x00\x00")

    class _FakePiperVoice:
        @classmethod
        def load(cls, *_a: object, **_kw: object) -> _FakeVoice:
            return _FakeVoice()

    mod = types.ModuleType("piper")
    mod.PiperVoice = _FakePiperVoice  # type: ignore[attr-defined]
    return mod


class _FakePopen:
    def __init__(self, args: list[str], **kwargs: object) -> None:
        self.args, self.kwargs = args, kwargs
        self.signals: list[int] = []
        self.returncode: int | None = None
        self.stderr = io.BytesIO(b"")

    def send_signal(self, sig: int) -> None:
        self.signals.append(sig)
        Path(self.args[-1]).write_bytes(b"RIFFdata")
        self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode

    def poll(self) -> int | None: return self.returncode
    def terminate(self) -> None: self.returncode = -15
    def kill(self) -> None: self.returncode = -9


class TestVoiceModules(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.cfg = Config(workspace_root=self.tmp)
        self.models_dir = self.cfg.voice_models_dir
        self.models_dir.mkdir(parents=True, exist_ok=True)
        clear_tts_cache()
        clear_stt_cache()

    def tearDown(self) -> None:
        clear_tts_cache()
        clear_stt_cache()
        self._tmp.cleanup()

    def test_select_voice_language_fallback_and_missing(self) -> None:
        self.assertEqual(Path(self.cfg.en_voice_model).name, EN_MODEL)
        self.assertEqual(Path(self.cfg.hi_voice_model).name, HI_MODEL)
        self.assertTrue(self.cfg.whisper_model)
        with self.assertRaises(TTSError) as missing:
            select_voice_path("Hello", self.models_dir)
        self.assertIn("onnx", str(missing.exception).lower())

        en_path, hi_path = self.models_dir / EN_MODEL, self.models_dir / HI_MODEL
        en_path.write_bytes(b"en")
        self.assertEqual(Path(select_voice_path("नमस्ते दुनिया", self.models_dir)), en_path)
        hi_path.write_bytes(b"hi")
        self.assertEqual(Path(select_voice_path("नमस्ते दुनिया", self.models_dir)), hi_path)
        self.assertEqual(Path(select_voice_path("Hello world", self.models_dir)), en_path)
        en_path.unlink()
        self.assertEqual(Path(select_voice_path("Hello world", self.models_dir)), hi_path)

    def test_strip_markdown_before_piper_synthesize(self) -> None:
        raw = "## Plan\nUse **bold**, `code`, and *italics*."
        for ch in ("*", "`", "#"):
            self.assertNotIn(ch, strip_markdown(raw))
        (self.models_dir / EN_MODEL).write_bytes(b"en")
        out_path, captured = self.tmp / "reply.wav", []
        fake_piper = _make_fake_piper(captured)
        with patch.dict(sys.modules, {"piper": fake_piper, "piper_tts": fake_piper}):
            synthesize_to_wav(raw, out_path, self.models_dir)
        self.assertEqual(len(captured), 1)
        for ch in ("*", "`", "#"):
            self.assertNotIn(ch, captured[0])
        self.assertIn("bold", captured[0])
        self.assertTrue(out_path.exists())

    def test_missing_voice_packages_and_audio_file(self) -> None:
        (self.models_dir / EN_MODEL).write_bytes(b"en")
        with patch.dict(sys.modules, {"piper": None, "piper_tts": None}):
            with self.assertRaises(TTSError) as tts_err:
                synthesize_to_wav("Hello", self.tmp / "reply.wav", self.models_dir)
        self.assertTrue(any(k in str(tts_err.exception).lower() for k in ("piper", "install", "missing")))
        wav = self.tmp / "sample.wav"
        wav.write_bytes(b"RIFFdummy")
        with patch.dict(sys.modules, {"faster_whisper": None}):
            with self.assertRaises(STTError) as stt_err:
                transcribe_wav(wav, model_size="small", language=None)
        self.assertTrue(any(k in str(stt_err.exception).lower() for k in ("whisper", "faster", "install")))
        with patch("shutil.which", return_value="/usr/bin/pw-play"):
            with self.assertRaises(AudioError):
                play_wav(self.tmp / "nope.wav")

    def test_record_push_to_talk_list_args_banners_and_sigint(self) -> None:
        procs, out = [], io.StringIO()
        with (
            patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
            patch("subprocess.Popen", side_effect=lambda a, **kw: procs.append(_FakePopen(a, **kw)) or procs[-1]),
            patch("sys.stdout", out),
        ):
            record_push_to_talk(self.tmp / "mic.wav", input_fn=lambda _p="": "")
        proc = procs[0]
        self.assertIsInstance(proc.args, list)
        self.assertEqual(Path(proc.args[0]).name, "pw-record")
        self.assertFalse(proc.kwargs.get("shell", False))
        self.assertIn(signal.SIGINT, proc.signals)
        self.assertIn("[MIC LIVE", out.getvalue())
        self.assertIn("[MIC OFF]", out.getvalue())

    def test_session_cleans_temp_wavs_on_error(self) -> None:
        def _writer(err: Exception | None, seen: list[Path]):
            def _fn(*args: object, **kwargs: object) -> Path:
                p = Path(kwargs.get("out_path") or (args[1] if len(args) > 1 and isinstance(args[0], str) else args[0]))
                p.write_bytes(b"RIFFdata")
                seen.append(p)
                if err:
                    raise err
                return p
            return _fn

        cases = [
            ("speak_synth", lambda: speak_text("Hi", self.cfg), "assistant.voice.session.synthesize_to_wav", TTSError("s"), "assistant.voice.session.play_wav", AudioError("p")),
            ("speak_play", lambda: speak_text("Hi", self.cfg), "assistant.voice.session.synthesize_to_wav", None, "assistant.voice.session.play_wav", AudioError("p")),
            ("talk_rec", lambda: talk_once(None, self.cfg, lambda t: t), "assistant.voice.session.record_push_to_talk", AudioError("r"), "assistant.voice.session.transcribe_wav", STTError("t")),
            ("talk_stt", lambda: talk_once(None, self.cfg, lambda t: t), "assistant.voice.session.record_push_to_talk", None, "assistant.voice.session.transcribe_wav", STTError("t")),
        ]
        for label, call, w_target, w_err, c_target, c_err in cases:
            seen: list[Path] = []
            with self.subTest(case=label):
                with patch(w_target, side_effect=_writer(w_err, seen)), patch(c_target, side_effect=c_err):
                    try:
                        call()
                    except (TTSError, AudioError, STTError):
                        pass
                self.assertTrue(seen and all(not p.exists() for p in seen))


if __name__ == "__main__":
    unittest.main()
