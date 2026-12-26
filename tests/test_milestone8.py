"""Offline unit tests for Milestone 8 (safe desktop actions & reminders)."""

from __future__ import annotations

import http.client
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.actions.desktop import (  # noqa: E402
    ReminderScheduler,
    resolve_allowed_app,
    send_desktop_notification,
    validate_web_url,
)
from assistant.cli import _handle_slash, build_runtime, parse_tool_call  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.memory import MemoryStore  # noqa: E402
from assistant.models.ollama_client import OllamaResult  # noqa: E402
from assistant.ui.server import create_server  # noqa: E402


class TestMilestone8(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        self.cfg = Config(workspace_root=self.root)
        self.mem = MemoryStore(self.cfg.memory_db_path)

    def tearDown(self) -> None:
        self.mem.close()
        self._tmp.cleanup()

    def test_desktop_config_loads_and_supports_override(self) -> None:
        base_dir = Path(self._tmp.name) / "base_cfg"
        base_dir.mkdir(exist_ok=True)
        (base_dir / "companion.json").write_text((REPO_ROOT / "companion.json").read_text(encoding="utf-8"), encoding="utf-8")
        repo_cfg = Config(workspace_root=base_dir)
        self.assertFalse(repo_cfg.desktop_confirm_open_app)
        self.assertIn("vscode", repo_cfg.desktop_apps)
        self.assertIn("browser", repo_cfg.desktop_apps)
        self.assertEqual(repo_cfg.desktop_apps["files"], ["dolphin"])

        (self.root / "data").mkdir(exist_ok=True)
        (self.root / "data" / "companion.json").write_text(
            json.dumps({"desktop": {"confirm_open_app": True, "apps": {"editor": ["kate"]}}}),
            encoding="utf-8",
        )
        ov_cfg = Config(workspace_root=self.root)
        self.assertTrue(ov_cfg.desktop_confirm_open_app)
        self.assertEqual(ov_cfg.desktop_apps["editor"], ["kate"])
        self.assertIn("vscode", ov_cfg.desktop_apps)

    def test_open_app_allowlist_and_confirmation(self) -> None:
        prompts: list[str] = []
        allow = {"flag": False}

        def confirm(msg: str) -> bool:
            prompts.append(msg)
            return allow["flag"]

        # Default confirm_open_app=False: non-allowlisted still blocked; allowlisted launches directly
        _c0, reg0, _cli0 = build_runtime(config=self.cfg, confirm_cb=confirm, memory=self.mem)
        with patch("assistant.actions.desktop.subprocess.Popen") as mock_popen0:
            for bad in ("rm", "bash", "sh", "python3"):
                res = reg0.execute("open_app", {"app": bad})
                self.assertFalse(res["ok"])
                self.assertEqual(res["status"], "denied")
            with patch("assistant.actions.desktop.shutil.which", return_value="/usr/bin/code"):
                mock_popen0.return_value = MagicMock(pid=3131)
                instant = reg0.execute("open_app", {"app": "vscode"})
                self.assertTrue(instant["ok"])
                self.assertIn("3131", instant["result"])
                self.assertEqual(prompts, [])
                mock_popen0.assert_called_once()

        # confirm_open_app=True: allowlisted app requires confirmation
        confirm_cfg = Config(workspace_root=self.root, desktop_confirm_open_app=True)
        _c, reg, _cli = build_runtime(config=confirm_cfg, confirm_cb=confirm, memory=self.mem)

        with patch("assistant.actions.desktop.subprocess.Popen") as mock_popen:
            # Non-allowlisted apps blocked BEFORE prompting or spawning
            for bad in ("rm", "bash", "sh", "python3"):
                res = reg.execute("open_app", {"app": bad})
                self.assertFalse(res["ok"])
                self.assertEqual(res["status"], "denied")
            self.assertEqual(prompts, [])
            mock_popen.assert_not_called()

            # Allowlisted app requires confirmation
            with patch("assistant.actions.desktop.shutil.which", return_value="/usr/bin/code"):
                denied = reg.execute("open_app", {"app": "vscode"})
                self.assertFalse(denied["ok"])
                self.assertEqual(denied["status"], "denied")
                self.assertIn("Open app 'vscode' (/usr/bin/code)", prompts[-1])
                mock_popen.assert_not_called()

                allow["flag"] = True
                fake_proc = MagicMock(pid=4242)
                mock_popen.return_value = fake_proc
                ok_res = reg.execute("open_app", {"app": "VSCode"})
                self.assertTrue(ok_res["ok"])
                self.assertIn("4242", ok_res["result"])
                mock_popen.assert_called_once_with(
                    ["/usr/bin/code"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    shell=False,
                )

    def test_open_url_validation_and_confirmation(self) -> None:
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "-flag", "--exec=x", "ftp://example.com", "https://bad host/"):
            with self.subTest(url=bad):
                with self.assertRaises(PermissionError):
                    validate_web_url(bad)

        prompts: list[str] = []
        allow = {"flag": False}

        def confirm(msg: str) -> bool:
            prompts.append(msg)
            return allow["flag"]

        _c, reg, _cli = build_runtime(config=self.cfg, confirm_cb=confirm, memory=self.mem)
        with (
            patch("assistant.actions.desktop.subprocess.Popen") as mock_popen,
            patch("assistant.actions.desktop.shutil.which", return_value="/usr/bin/xdg-open"),
        ):
            for bad in ("file:///etc/passwd", "javascript:alert(1)", "-flag"):
                res = reg.execute("open_url", {"url": bad})
                self.assertFalse(res["ok"])
                self.assertEqual(res["status"], "denied")
            self.assertEqual(prompts, [])
            mock_popen.assert_not_called()

            # Valid URL denied
            d = reg.execute("open_url", {"url": "https://example.com/docs"})
            self.assertEqual(d["status"], "denied")
            self.assertIn("Open URL 'https://example.com/docs'", prompts[-1])
            mock_popen.assert_not_called()

            # Valid URL approved via /open slash command
            allow["flag"] = True
            mock_popen.return_value = MagicMock(pid=5151)
            _exit, out = _handle_slash("/open https://example.com/docs", reg, self.mem, cfg=self.cfg)
            self.assertIn("https://example.com/docs", out)
            mock_popen.assert_called_once_with(
                ["/usr/bin/xdg-open", "https://example.com/docs"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                shell=False,
            )

    def test_reminders_persistence_permissions_and_scheduler(self) -> None:
        allow = {"flag": False}
        _c, reg, _cli = build_runtime(config=self.cfg, confirm_cb=lambda _p: allow["flag"], memory=self.mem)

        # Denied write leaves DB empty
        self.assertEqual(reg.execute("set_reminder", {"label": "Stretch", "minutes": 5})["status"], "denied")
        self.assertEqual(self.mem.list_reminders(), [])

        # Approved write via /remind persists
        allow["flag"] = True
        _exit, out = _handle_slash("/remind 10 Drink water", reg, self.mem, cfg=self.cfg)
        self.assertIn("Drink water", out)
        pending = self.mem.list_reminders()
        self.assertEqual(len(pending), 1)
        rid = pending[0]["id"]

        # /reminders lists it
        _exit, listed = _handle_slash("/reminders", reg, self.mem, cfg=self.cfg)
        self.assertIn(f"[#{rid}] Drink water", listed)

        # Cancel denied then approved
        allow["flag"] = False
        self.assertEqual(reg.execute("cancel_reminder", {"id": rid})["status"], "denied")
        self.assertEqual(len(self.mem.list_reminders()), 1)
        allow["flag"] = True
        self.assertTrue(reg.execute("cancel_reminder", {"id": rid})["ok"])
        self.assertEqual(self.mem.list_reminders(), [])

        # Scheduler triggers notification for due reminders
        past_due = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        due_row = self.mem.add_reminder("AI exam prep", past_due)
        fired: list[dict] = []
        with (
            patch("assistant.actions.desktop.shutil.which", return_value="/usr/bin/notify-send"),
            patch("assistant.actions.desktop.subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
        ):
            sched = ReminderScheduler(
                self.cfg.memory_db_path,
                interval_s=0.05,
                title="Aria Reminder",
                notify_fn=send_desktop_notification,
                on_fire=fired.append,
            )
            popped = sched.check_once()
        self.assertEqual([r["id"] for r in popped], [due_row["id"]])
        self.assertEqual([r["id"] for r in fired], [due_row["id"]])
        self.assertEqual(self.mem.list_reminders(), [])
        mock_run.assert_called_once()
        argv = mock_run.call_args.args[0]
        self.assertEqual(argv[0], "/usr/bin/notify-send")
        self.assertIn("Aria Reminder", argv)
        self.assertIn("AI exam prep", argv)
        self.assertFalse(mock_run.call_args.kwargs.get("shell", False))

    def test_api_reminders_and_status_count(self) -> None:
        future_due = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
        self.mem.add_reminder("Submit lab", future_due)

        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0)
        srv.bridge.scheduler.stop()  # keep test deterministic
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            conn.request("GET", "/api/reminders")
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(len(data["reminders"]), 1)
            self.assertEqual(data["reminders"][0]["label"], "Submit lab")

            conn2 = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            conn2.request("GET", "/api/status")
            resp2 = conn2.getresponse()
            status = json.loads(resp2.read().decode("utf-8"))
            conn2.close()
            self.assertEqual(resp2.status, 200)
            self.assertEqual(status["reminder_count"], 1)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_ui_chat_buffers_tool_call_confirms_and_replies_naturally(self) -> None:
        self.assertEqual(
            parse_tool_call('```json\n{"tool": "open_app", "args": {"app": "calculator"}}\n```'),
            ("open_app", {"app": "calculator"}),
        )

        class _ToolFakeLLM:
            model = "qwen3.5:4b"

            def __init__(self) -> None:
                self.calls: list[list[dict]] = []

            def chat_stream(self, messages, model=None, think=False, on_token=None, on_thinking=None):
                self.calls.append(list(messages))
                if len(self.calls) == 1:
                    text = '```json\n{"tool": "open_app", "args": {"app": "calculator"}}\n```'
                else:
                    text = "Done, I opened the calculator for you."
                for ch in (text[:12], text[12:]):
                    if on_token:
                        on_token(ch)
                return OllamaResult(ok=True, content=text, model=model or self.model)

        fake_llm = _ToolFakeLLM()
        confirm_cfg = Config(workspace_root=self.root, desktop_confirm_open_app=True)
        srv = create_server(cfg=confirm_cfg, host="127.0.0.1", port=0, client=fake_llm)
        srv.bridge.scheduler.stop()
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port, tok = srv.server_address[1], srv.bridge.token
            sse_box: list[str] = []

            def run_chat() -> None:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request(
                    "POST", "/api/chat",
                    body=json.dumps({"message": "I need to do quick math right now", "think_mode": "off", "lang": "en"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Companion-Token": tok},
                )
                sse_box.append(conn.getresponse().read().decode("utf-8"))
                conn.close()

            with (
                patch("assistant.actions.desktop.shutil.which", return_value="/usr/bin/kcalc"),
                patch("assistant.actions.desktop.subprocess.Popen", return_value=MagicMock(pid=999)) as mock_popen,
            ):
                ct = threading.Thread(target=run_chat, daemon=True)
                ct.start()
                import time
                pending = None
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("GET", "/api/status")
                    status = json.loads(conn.getresponse().read().decode("utf-8"))
                    conn.close()
                    if status.get("pending_confirmation"):
                        pending = status["pending_confirmation"]
                        self.assertEqual(status["state"], "WAITING_APPROVAL")
                        break
                    time.sleep(0.03)
                self.assertIsNotNone(pending)
                assert pending is not None
                self.assertEqual(pending["tool"], "open_app")
                self.assertIn("calculator", pending["summary"])

                cconn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                cconn.request(
                    "POST", "/api/confirm",
                    body=json.dumps({"id": pending["id"], "approved": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Companion-Token": tok},
                )
                cconn.getresponse().read()
                cconn.close()
                ct.join(timeout=5)
                mock_popen.assert_called_once()

            raw = sse_box[0]
            tokens = []
            events = []
            for blk in raw.strip().split("\n\n"):
                ev, data = "", ""
                for line in blk.splitlines():
                    if line.startswith("event:"): ev = line.split(":", 1)[1].strip()
                    elif line.startswith("data:"): data = line.split(":", 1)[1].strip()
                if ev and data:
                    parsed = json.loads(data)
                    events.append((ev, parsed))
                    if ev == "token":
                        tokens.append(parsed.get("text", ""))
            joined = "".join(tokens)
            self.assertEqual(joined, "Done, I opened the calculator for you.")
            self.assertNotIn("{", joined)
            self.assertTrue(any(e == "tool" and d.get("tool") == "open_app" for e, d in events))
            self.assertEqual(len(fake_llm.calls), 2)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_voice_interrupt_kills_active_playback_and_edge_timeout(self) -> None:
        from assistant.voice.audio import register_playback_proc, unregister_playback_proc
        from assistant.voice.providers import edge_provider

        self.assertLessEqual(edge_provider._TIMEOUT_S, 15.0)
        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0)
        srv.bridge.scheduler.stop()
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        register_playback_proc(fake_proc)
        try:
            port, tok = srv.server_address[1], srv.bridge.token
            # Missing token -> 403
            c0 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c0.request("POST", "/api/voice/interrupt", body=b"{}", headers={"Content-Type": "application/json"})
            self.assertEqual(c0.getresponse().status, 403)
            c0.close()

            srv.bridge.set_state("SPEAKING")
            c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c1.request(
                "POST", "/api/voice/interrupt", body=b"{}",
                headers={"Content-Type": "application/json", "X-Companion-Token": tok},
            )
            resp = c1.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            c1.close()
            self.assertEqual(resp.status, 200)
            self.assertTrue(data["ok"])
            self.assertEqual(data["state"], "LISTENING")
            self.assertEqual(data["interrupted"], 1)
            self.assertTrue(srv.bridge.stop_speaking_event.is_set())
            fake_proc.terminate.assert_called_once()
        finally:
            unregister_playback_proc(fake_proc)
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_explicit_open_terminal_does_not_fake_success_when_binary_missing(self) -> None:
        class _NeverFakeLLM:
            model = "qwen3.5:4b"
            def __init__(self) -> None: self.calls = 0
            def chat_stream(self, _msgs, model=None, think=False, on_token=None, on_thinking=None):
                self.calls += 1
                # Even if model returns empty or tries to fake, tool outcome is error
                return OllamaResult(ok=False, content="", error="offline", model=model or self.model)

        fake_llm = _NeverFakeLLM()
        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0, client=fake_llm)
        srv.bridge.scheduler.stop()
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port, tok = srv.server_address[1], srv.bridge.token
            with (
                patch("assistant.actions.desktop.shutil.which", return_value=None),
                patch("assistant.actions.desktop.subprocess.Popen") as mock_popen,
            ):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request(
                    "POST", "/api/chat",
                    body=json.dumps({"message": "open terminal", "think_mode": "off", "lang": "en"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Companion-Token": tok},
                )
                raw = conn.getresponse().read().decode("utf-8")
                conn.close()
                mock_popen.assert_not_called()

            self.assertIn("event: tool", raw)
            self.assertIn("No installed binary found for 'terminal'", raw)
            self.assertIn("Couldn't run open_app", raw)
            self.assertNotIn("Opened 'terminal'", raw)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_interrupt_does_not_block_next_hinglish_turn_and_edge_fallback(self) -> None:
        import io, types
        edge_cfg = Config(
            workspace_root=self.root,
            voice_provider="edge",
            voice_model="en-IN-NeerjaNeural",
            voice_fallback_model="en_US-lessac-medium.onnx",
        )

        class _HinglishLLM:
            model = "qwen3.5:4b"
            def chat_stream(self, _msgs, model=None, think=False, on_token=None, on_thinking=None):
                txt = "Samajh gayi, ready hoon."
                if on_token:
                    on_token(txt)
                return OllamaResult(ok=True, content=txt, model=model or self.model)

        srv = create_server(cfg=edge_cfg, host="127.0.0.1", port=0, client=_HinglishLLM())
        srv.bridge.scheduler.stop()
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port, tok = srv.server_address[1], srv.bridge.token
            # (a) Interrupt first, then run next Hinglish /api/voice/stop turn
            ci = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            ci.request("POST", "/api/voice/interrupt", body=b"{}", headers={"Content-Type": "application/json", "X-Companion-Token": tok})
            self.assertEqual(ci.getresponse().status, 200)
            ci.close()
            self.assertTrue(srv.bridge.stop_speaking_event.is_set())

            wav1 = self.root / "hi1.wav"
            wav1.write_bytes(b"RIFFdata")
            srv.bridge.rec_proc = types.SimpleNamespace(poll=lambda: 0)  # type: ignore[assignment]
            srv.bridge.rec_wav = wav1
            srv.bridge.rec_lang = "hinglish"
            with (
                patch("assistant.voice.audio._stop_process"),
                patch("assistant.voice.stt.transcribe_wav", return_value=("kya haal hai", "hi")),
                patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", return_value=(15.0, [])) as mock_edge,
                patch.object(srv.bridge, "_prep_sentence") as mock_prep,
            ):
                c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c1.request("POST", "/api/voice/stop", body=b'{"lang":"hinglish"}', headers={"Content-Type": "application/json", "X-Companion-Token": tok})
                r1 = c1.getresponse()
                self.assertEqual(r1.status, 200)
                r1.read()
                c1.close()
            mock_edge.assert_called_once()
            mock_prep.assert_not_called()

            # (c) edge-tts fails during Hinglish turn -> logs [TTS error], falls back to piper & plays
            wav2 = self.root / "hi2.wav"
            wav2.write_bytes(b"RIFFdata")
            srv.bridge.rec_proc = types.SimpleNamespace(poll=lambda: 0)  # type: ignore[assignment]
            srv.bridge.rec_wav = wav2
            srv.bridge.rec_lang = "hinglish"
            stderr_buf = io.StringIO()
            with (
                patch("assistant.voice.audio._stop_process"),
                patch("assistant.voice.stt.transcribe_wav", return_value=("namaste", "hi")),
                patch("assistant.voice.providers.edge_provider.stream_edge_chunks_to_pwcat", side_effect=RuntimeError("network down")),
                patch("assistant.voice.tts.synthesize_pcm", return_value=(b"\x01\x00" * 16, 22050, 2, 1)) as mock_fb_synth,
                patch("assistant.voice.audio.play_pcm_stream", side_effect=lambda it, *a, **kw: list(it)) as mock_play,
                patch("sys.stderr", stderr_buf),
            ):
                c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c2.request("POST", "/api/voice/stop", body=b'{"lang":"hinglish"}', headers={"Content-Type": "application/json", "X-Companion-Token": tok})
                r2 = c2.getresponse()
                self.assertEqual(r2.status, 200)
                r2.read()
                c2.close()
            self.assertIn("[TTS error]", stderr_buf.getvalue())
            mock_fb_synth.assert_called_once()
            self.assertEqual(mock_fb_synth.call_args.args[1].voice_provider, "piper")
            mock_play.assert_called_once()
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_live_speaker_enqueues_first_sentence_before_final_token(self) -> None:
        from assistant.ui.server import _LiveSpeaker
        import time

        edge_cfg = Config(workspace_root=self.root, voice_provider="edge")
        srv = create_server(cfg=edge_cfg, host="127.0.0.1", port=0)
        srv.bridge.scheduler.stop()
        seen: list[str] = []
        first_seen = threading.Event()

        def fake_stream(sent: str, _cfg: Config, stop_check=None) -> float:
            seen.append(sent)
            first_seen.set()
            return 10.0

        try:
            with patch("assistant.voice.providers.edge_provider.stream_edge_to_pwcat", side_effect=fake_stream):
                speaker = _LiveSpeaker(srv.bridge, use_prep=False, lang="hinglish")
                speaker.feed("Pehla sentence complete hai. ")
                # Sentence 1 must be consumed BEFORE calling feed() for sentence 2 or finish()
                self.assertTrue(first_seen.wait(timeout=2.0), "Sentence 1 was not sent to TTS before stream ended")
                self.assertEqual(seen, ["Pehla sentence complete hai."])
                speaker.feed("Doosra sentence ab aaya.")
                speaker.finish()
            self.assertEqual(seen, ["Pehla sentence complete hai.", "Doosra sentence ab aaya."])
        finally:
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
