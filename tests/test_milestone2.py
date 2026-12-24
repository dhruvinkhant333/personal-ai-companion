"""Offline unit tests for Milestone 2 (Python 3.15 stdlib only)."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from assistant.actions.tools import register_default_tools  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.models.ollama_client import OllamaClient, OllamaResult  # noqa: E402
from assistant.permissions.registry import PermissionRegistry  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


class TestPermissionGuardrails(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.config = Config(workspace_root=self.tmp_path)
        self.registry = PermissionRegistry(
            allowed_root=self.config.workspace_root,
            audit_log=self.config.audit_log,
        )
        register_default_tools(self.registry, self.config)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _read_audit(self) -> list[dict]:
        lines = self.config.audit_log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def test_path_traversal_rejected(self) -> None:
        with self.assertRaises(PermissionError):
            self.registry.safe_path("../etc/passwd")

        res = self.registry.execute("find_files", {"query": "x", "path": "../"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "denied")

    def test_sensitive_paths_rejected(self) -> None:
        for rel in (".env", ".ssh/id_rsa", ".gnupg/secring.gpg", "credentials.json"):
            with self.subTest(path=rel):
                with self.assertRaises(PermissionError):
                    self.registry.safe_path(rel)
                res = self.registry.execute("find_files", {"query": "secret", "path": rel})
                self.assertFalse(res["ok"])
                self.assertEqual(res["status"], "denied")

    def test_confirm_write_denied_refuses_to_write(self) -> None:
        res = self.registry.execute(
            "build_context_pack", {"goal": "Denied test"}, confirm_cb=lambda _p: False
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "denied")
        self.assertFalse(self.config.context_pack.exists())

        last = self._read_audit()[-1]
        self.assertEqual(last["tool"], "build_context_pack")
        self.assertEqual(last["decision"], "denied")

    def test_confirm_write_allowed_writes_pack_and_audits(self) -> None:
        (self.tmp_path / "notes.txt").write_text("hello world\n", encoding="utf-8")
        res = self.registry.execute(
            "build_context_pack", {"goal": "Allowed test"}, confirm_cb=lambda _p: True
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "ok")
        self.assertTrue(self.config.context_pack.exists())

        pack_text = self.config.context_pack.read_text(encoding="utf-8")
        self.assertIn("Allowed test", pack_text)
        self.assertIn("notes.txt", pack_text)

        last = self._read_audit()[-1]
        self.assertEqual(last["tool"], "build_context_pack")
        self.assertEqual(last["decision"], "allowed")
        self.assertEqual(last["outcome"], "ok")


class TestOllamaClient(unittest.TestCase):
    def test_chat_url_error_returns_error_result(self) -> None:
        with patch(
            "assistant.models.ollama_client.urlopen",
            side_effect=urllib.error.URLError("connection refused"),
        ):
            res = OllamaClient().chat([{"role": "user", "content": "hi"}])

        self.assertIsInstance(res, OllamaResult)
        self.assertFalse(res.ok)
        self.assertIn("connection refused", res.error or "")

    def test_chat_retries_without_think_on_http_400(self) -> None:
        seen_payloads: list[dict] = []

        def fake_urlopen(req, timeout=0):
            seen_payloads.append(json.loads(req.data.decode("utf-8")))
            if len(seen_payloads) == 1:
                err = urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", None,
                    io.BytesIO(b'{"error":"think option not supported"}'),
                )
                self.addCleanup(err.close)
                raise err
            return _FakeResponse({"message": {"content": "retry ok"}})

        with patch("assistant.models.ollama_client.urlopen", side_effect=fake_urlopen):
            res = OllamaClient().chat([{"role": "user", "content": "hi"}])

        self.assertTrue(res.ok)
        self.assertEqual(res.content, "retry ok")
        self.assertEqual(len(seen_payloads), 2)
        self.assertIs(seen_payloads[0].get("think"), False)
        self.assertNotIn("think", seen_payloads[1])


if __name__ == "__main__":
    unittest.main()
