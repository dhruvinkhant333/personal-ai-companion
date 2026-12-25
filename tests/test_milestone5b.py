"""Offline unit tests for Milestone 5B (secret redactor & 3-slot HybridRouter)."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.actions.tools import register_default_tools  # noqa: E402
from assistant.cli import HELP_TEXT, _handle_slash  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.knowledge.index import KnowledgeIndex  # noqa: E402
from assistant.models.ollama_client import OllamaClient, OllamaResult  # noqa: E402
from assistant.models.router import CloudClient, HybridRouter, redact_secrets  # noqa: E402
from assistant.permissions.registry import PermissionRegistry  # noqa: E402


class _FakeResp:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestMilestone5B(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        self.api_key = "sk-" + "TestSecretKey0123456789"
        self.cfg = Config(
            workspace_root=self.root,
            cloud_url="https://api.example.test/v1/chat/completions",
            cloud_api_key=self.api_key,
            cloud_model="test-cloud-model",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_redact_secrets_and_preserve_normal_code(self) -> None:
        sk = "sk-" + "AbCdEfGhIjKlMnOp1234"
        gsk = "gsk_" + "AbCdEfGhIjKlMnOp1234"
        nv = "nvapi-" + "AbCdEfGhIjKlMnOp1234"
        aiza = "AIza" + "AbCdEfGhIjKlMnOp123456"
        ghp = "ghp_" + "AbCdEfGhIjKlMnOp123456"
        hf = "hf_" + "AbCdEfGhIjKlMnOp123456"
        bearer = "Bearer " + "tok1234567890abcdef"
        pk = "-----BEGIN RSA PRIVATE KEY-----\nMIIEfake\n-----END RSA PRIVATE KEY-----"
        sample = (
            f"keys: {sk} {gsk} {nv} {aiza} {ghp} {hf}\n"
            f"Authorization: {bearer}\n"
            "PASSWORD=hunter2supersecret\n"
            'API_KEY="myrawapikey123"\n'
            "SECRET=topsecretval\n"
            "TOKEN=tokval999\n"
            f"{pk}\n"
        )
        cleaned, count = redact_secrets(sample)
        for raw in (sk, gsk, nv, aiza, ghp, hf, "tok1234567890abcdef", "hunter2supersecret", "myrawapikey123", "topsecretval", "tokval999", "MIIEfake"):
            self.assertNotIn(raw, cleaned)
        self.assertIn("PASSWORD=[REDACTED]", cleaned)
        self.assertIn("API_KEY=[REDACTED]", cleaned)
        self.assertIn("SECRET=[REDACTED]", cleaned)
        self.assertIn("TOKEN=[REDACTED]", cleaned)
        self.assertIn("Bearer [REDACTED]", cleaned)
        self.assertEqual(count, 12)

        normal = (
            "def add(a: int, b: int) -> int:\n"
            "    return a + b\n"
            "if password == 'check':\n"
            "    cb(on_token=stream_fn, token=None)\n"
            "api_key = os.environ.get('COMPANION_CLOUD_API_KEY')\n"
        )
        normal_out, normal_n = redact_secrets(normal)
        self.assertEqual(normal_out, normal)
        self.assertEqual(normal_n, 0)

    def test_cloud_requires_confirmation_and_audits_without_key(self) -> None:
        previews: list[str] = []
        raw_secret = "gsk_" + "UserPromptSecret987654"
        reg = PermissionRegistry(self.root, self.cfg.audit_log, confirm_cb=lambda p: (previews.append(p) or False))
        register_default_tools(reg, self.cfg)
        local = OllamaClient(self.cfg.endpoint, self.cfg.model)
        router = HybridRouter(self.cfg, local, reg)

        with patch("assistant.models.router.urlopen") as mock_open, patch.object(local, "chat") as mock_local:
            out = router.cloud(f"Explain this key {raw_secret}")
        self.assertIn("denied", out.lower())
        mock_open.assert_not_called()
        mock_local.assert_not_called()
        self.assertEqual(len(previews), 1)
        self.assertIn("api.example.test", previews[0])
        self.assertIn("test-cloud-model", previews[0])
        self.assertIn("redacted: 1", previews[0])
        self.assertNotIn(raw_secret, previews[0])
        self.assertNotIn(self.api_key, previews[0])

        audit_text = self.cfg.audit_log.read_text(encoding="utf-8")
        self.assertNotIn(self.api_key, audit_text)
        self.assertNotIn(raw_secret, audit_text)

        # Even if a caller directly passes api_key in args, audit scrubs it.
        reg.execute("cloud_chat", {"prompt": "hi", "api_key": self.api_key})
        audit_text2 = self.cfg.audit_log.read_text(encoding="utf-8")
        self.assertNotIn(self.api_key, audit_text2)

    def test_cloud_sends_redacted_payload_and_falls_back_on_429_and_urlerror(self) -> None:
        raw_secret = "nvapi-" + "PayloadSecret123456789"
        reg = PermissionRegistry(self.root, self.cfg.audit_log, confirm_cb=lambda _p: True)
        register_default_tools(reg, self.cfg)
        local = OllamaClient(self.cfg.endpoint, self.cfg.model)
        router = HybridRouter(self.cfg, local, reg)

        captured: list[bytes] = []

        def fake_ok(req, timeout=0):
            captured.append(req.data)
            self.assertEqual(timeout, 20)
            body = json.dumps({"choices": [{"message": {"content": "cloud ok"}}]}).encode("utf-8")
            return _FakeResp(body)

        with patch("assistant.models.router.urlopen", side_effect=fake_ok):
            reply = router.cloud(f"Check token {raw_secret}")
        self.assertEqual(reply, "cloud ok")
        sent = json.loads(captured[0].decode("utf-8"))
        self.assertNotIn(raw_secret, json.dumps(sent))
        self.assertIn("[REDACTED]", sent["messages"][0]["content"])

        err_429 = HTTPError(self.cfg.cloud_url, 429, "Too Many Requests", hdrs=None, fp=io.BytesIO(b""))
        with (
            patch("assistant.models.router.urlopen", side_effect=err_429),
            patch.object(local, "chat", return_value=OllamaResult(ok=True, content="local 429 reply", model=self.cfg.model)),
            patch("sys.stdout", new_callable=io.StringIO) as buf,
        ):
            out = router.cloud("hello")
        self.assertEqual(out, "local 429 reply")
        self.assertIn(f"[Cloud unavailable (HTTP 429) — falling back to local {self.cfg.model}]", buf.getvalue())

        with (
            patch("assistant.models.router.urlopen", side_effect=URLError(f"boom {self.api_key}")),
            patch.object(local, "chat", return_value=OllamaResult(ok=True, content="local net reply", model=self.cfg.model)),
            patch("sys.stdout", new_callable=io.StringIO) as buf2,
        ):
            out2 = router.cloud("hello")
        self.assertEqual(out2, "local net reply")
        self.assertIn("URLError", buf2.getvalue())
        self.assertNotIn(self.api_key, buf2.getvalue())

        with (
            patch("assistant.models.router.urlopen", return_value=_FakeResp(b"{not json")),
            patch.object(local, "chat", return_value=OllamaResult(ok=True, content="local json reply", model=self.cfg.model)),
            patch("sys.stdout", new_callable=io.StringIO) as buf3,
        ):
            out3 = router.cloud("hello")
        self.assertEqual(out3, "local json reply")
        self.assertIn("invalid JSON response", buf3.getvalue())

    def test_cloud_rejects_non_https_remote_and_allows_loopback(self) -> None:
        bad_cfg = Config(
            workspace_root=self.root,
            cloud_url="http://api.example.test/v1/chat/completions",
            cloud_api_key=self.api_key,
            cloud_model="m",
        )
        reg = PermissionRegistry(self.root, bad_cfg.audit_log, confirm_cb=lambda _p: True)
        register_default_tools(reg, bad_cfg)
        local = OllamaClient(bad_cfg.endpoint, bad_cfg.model)
        router = HybridRouter(bad_cfg, local, reg)

        with patch("assistant.models.router.urlopen") as mock_open, patch.object(local, "chat") as mock_local:
            out = router.cloud("hi")
            direct = CloudClient.from_config(bad_cfg).chat([{"role": "user", "content": "hi"}])
        self.assertIn("https", out.lower())
        self.assertFalse(direct.ok)
        self.assertIn("https", (direct.error or "").lower())
        mock_open.assert_not_called()
        mock_local.assert_not_called()

        loop_client = CloudClient("http://127.0.0.1:9999/v1/chat/completions", self.api_key, "m")
        ok_body = json.dumps({"choices": [{"message": {"content": "loop ok"}}]}).encode("utf-8")
        with patch("assistant.models.router.urlopen", return_value=_FakeResp(ok_body)):
            loop_res = loop_client.chat([{"role": "user", "content": "ping"}])
        self.assertTrue(loop_res.ok)
        self.assertEqual(loop_res.content, "loop ok")

    def test_handoff_writes_redacted_context_pack_with_confirmation(self) -> None:
        src_file = self.root / "app.py"
        kb_secret = "hf_" + "KnowledgeSecret987654321"
        src_file.write_text(f"def auth_check():\n    # {kb_secret}\n    return True\n", encoding="utf-8")
        with KnowledgeIndex(self.cfg.knowledge_db_path, [self.root]) as kb:
            kb.index_path(self.root)

        deny_reg = PermissionRegistry(self.root, self.cfg.audit_log, confirm_cb=lambda _p: False)
        register_default_tools(deny_reg, self.cfg)
        _exit, deny_out = _handle_slash("/handoff fix auth_check", deny_reg, cfg=self.cfg)
        self.assertIn("denied", deny_out.lower())
        self.assertFalse(self.cfg.context_pack.exists())

        task_secret = "PASSWORD=myhandoffpass"
        allow_reg = PermissionRegistry(self.root, self.cfg.audit_log, confirm_cb=lambda _p: True)
        register_default_tools(allow_reg, self.cfg)
        _exit, ok_out = _handle_slash(f"/handoff fix auth_check {task_secret}", allow_reg, cfg=self.cfg)
        self.assertIn("data/context_pack.md", ok_out)
        self.assertIn("agy", ok_out.lower())
        self.assertTrue(self.cfg.context_pack.is_file())
        self.assertTrue(self.cfg.context_pack.resolve().is_relative_to(self.cfg.data_dir.resolve()))
        content = self.cfg.context_pack.read_text(encoding="utf-8")
        self.assertIn("auth_check", content)
        self.assertIn("app.py", content)
        self.assertNotIn("myhandoffpass", content)
        self.assertNotIn(kb_secret, content)
        self.assertIn("[REDACTED]", content)

    def test_route_status_help_and_env_config(self) -> None:
        for cmd in ("/route", "/cloud", "/handoff"):
            self.assertIn(cmd, HELP_TEXT)

        env = {
            "COMPANION_CLOUD_URL": "",
            "COMPANION_CLOUD_API_KEY": "",
            "COMPANION_CLOUD_MODEL": "",
        }
        with patch.dict(os.environ, env, clear=False):
            empty_cfg = Config(workspace_root=self.root)
        self.assertEqual((empty_cfg.cloud_url, empty_cfg.cloud_api_key, empty_cfg.cloud_model), ("", "", ""))
        reg = PermissionRegistry(self.root, empty_cfg.audit_log, confirm_cb=lambda _p: False)
        register_default_tools(reg, empty_cfg)
        _exit, status_out = _handle_slash("/route", reg, cfg=empty_cfg)
        self.assertIn("Slot 1", status_out)
        self.assertIn(empty_cfg.model, status_out)
        self.assertIn("not configured", status_out)
        self.assertIn("data/context_pack.md", status_out)

        _exit, status_cfg = _handle_slash("/route", reg, cfg=self.cfg)
        self.assertIn("api.example.test", status_cfg)
        self.assertIn("test-cloud-model", status_cfg)


if __name__ == "__main__":
    unittest.main()
