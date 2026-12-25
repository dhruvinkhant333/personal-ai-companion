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
from assistant.cli import _handle_slash, build_runtime  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.memory import MemoryStore  # noqa: E402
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
        repo_cfg = Config(workspace_root=REPO_ROOT)
        self.assertIn("vscode", repo_cfg.desktop_apps)
        self.assertIn("browser", repo_cfg.desktop_apps)
        self.assertEqual(repo_cfg.desktop_apps["files"], ["dolphin"])

        (self.root / "data").mkdir(exist_ok=True)
        (self.root / "data" / "companion.json").write_text(
            json.dumps({"desktop": {"apps": {"editor": ["kate"]}}}),
            encoding="utf-8",
        )
        ov_cfg = Config(workspace_root=self.root)
        self.assertEqual(ov_cfg.desktop_apps["editor"], ["kate"])
        self.assertIn("vscode", ov_cfg.desktop_apps)

    def test_open_app_allowlist_and_confirmation(self) -> None:
        prompts: list[str] = []
        allow = {"flag": False}

        def confirm(msg: str) -> bool:
            prompts.append(msg)
            return allow["flag"]

        _c, reg, _cli = build_runtime(config=self.cfg, confirm_cb=confirm, memory=self.mem)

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


if __name__ == "__main__":
    unittest.main()
