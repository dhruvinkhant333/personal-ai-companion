"""Offline unit tests for Milestone 3 (Python 3.15 stdlib only)."""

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
from assistant.memory.store import CATEGORIES, MemoryStore  # noqa: E402
from assistant.models.ollama_client import OllamaClient, OllamaResult  # noqa: E402
from assistant.permissions.registry import PermissionRegistry  # noqa: E402


class _FakeStreamResponse:
    def __init__(self, lines: list[dict | str]) -> None:
        raw = "".join((json.dumps(x) if isinstance(x, dict) else x) + "\n" for x in lines)
        self._buf = io.BytesIO(raw.encode("utf-8"))

    def __iter__(self) -> _FakeStreamResponse:
        return self

    def __next__(self) -> bytes:
        line = self._buf.readline()
        if not line:
            raise StopIteration
        return line

    def __enter__(self) -> _FakeStreamResponse: return self
    def __exit__(self, *_exc: object) -> bool: return False


class TestMemoryStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = Config(workspace_root=Path(self._tmp.name))
        self.store = MemoryStore(self.config.memory_db_path)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_categories_validate_and_invalid_raises(self) -> None:
        expected = {"preferences", "project", "study", "decisions", "history", "tasks"}
        self.assertEqual(set(CATEGORIES), expected)
        for cat in sorted(expected):
            with self.subTest(category=cat):
                saved = self.store.add_memory(cat, f"Note for {cat}")
                self.assertEqual(self.store.get_memory(saved["id"])["category"], cat)
                self.assertEqual([m["id"] for m in self.store.list_memories(category=cat)], [saved["id"]])
        with self.assertRaises(ValueError):
            self.store.add_memory("unknown_category", "Should fail")

    def test_fts5_search_and_weird_punctuation(self) -> None:
        bug = self.store.add_memory("project", 'Fixed C++ "bug"? in parser')
        self.store.add_memory("preferences", "Prefer compact responses")
        self.assertTrue(any(m["id"] == bug["id"] for m in self.store.search_memories("parser")))
        for query in ('C++ "bug"?', "***", "", "   ", "??!@#$", '"unclosed'):
            with self.subTest(query=query):
                self.assertIsInstance(self.store.search_memories(query), list)
        self.assertTrue(any(m["id"] == bug["id"] for m in self.store.search_memories('C++ "bug"?')))
        self.assertEqual(self.store.search_memories("***"), [])
        self.assertEqual(self.store.search_memories(""), [])

    def test_persistence_across_reopen_and_turns(self) -> None:
        saved = self.store.add_memory("decisions", "Use SQLite FTS5 first")
        self.store.add_turn("user", "Hello")
        self.store.add_turn("assistant", "Hi there")
        self.store.close()

        reopened = MemoryStore(self.config.memory_db_path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.get_memory(saved["id"])["content"], "Use SQLite FTS5 first")
        self.assertEqual(
            reopened.recent_turns(limit=6),
            [{"role": "user", "content": "Hello"}, {"role": "assistant", "content": "Hi there"}],
        )


class TestMemoryToolPermissions(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = Config(workspace_root=Path(self._tmp.name))
        self.store = MemoryStore(self.config.memory_db_path)
        self.registry = PermissionRegistry(
            self.config.workspace_root, self.config.audit_log, confirm_cb=lambda _p: False
        )
        register_default_tools(self.registry, self.config, memory=self.store)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _last_audit(self) -> tuple[str, str, str]:
        lines = [ln for ln in self.config.audit_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        entry = json.loads(lines[-1])
        return entry["tool"], entry["decision"], entry["outcome"]

    def test_save_and_delete_denied_leave_db_unchanged(self) -> None:
        res = self.registry.execute("save_memory", {"category": "tasks", "content": "Blocked write"}, confirm_cb=lambda _p: False)
        self.assertEqual((res["ok"], res["status"], self.store.list_memories()), (False, "denied", []))
        self.assertEqual(self._last_audit()[:2], ("save_memory", "denied"))

        seeded = self.store.add_memory("tasks", "Keep this memory")
        del_res = self.registry.execute("delete_memory", {"id": seeded["id"]}, confirm_cb=lambda _p: False)
        self.assertEqual((del_res["ok"], del_res["status"]), (False, "denied"))
        self.assertIsNotNone(self.store.get_memory(seeded["id"]))
        self.assertEqual(self._last_audit()[:2], ("delete_memory", "denied"))

    def test_save_recall_and_delete_allowed_and_audited(self) -> None:
        res = self.registry.execute("save_memory", {"category": "decisions", "content": "Local-first storage"}, confirm_cb=lambda _p: True)
        self.assertTrue(res["ok"])
        self.assertEqual(self._last_audit(), ("save_memory", "allowed", "ok"))
        saved = self.store.list_memories()
        self.assertEqual(len(saved), 1)
        recall = self.registry.execute("recall_memory", {"query": "storage"})
        self.assertTrue(recall["ok"])
        self.assertIn("Local-first storage", str(recall["result"]))
        del_res = self.registry.execute("delete_memory", {"id": saved[0]["id"]}, confirm_cb=lambda _p: True)
        self.assertEqual((del_res["ok"], self.store.list_memories()), (True, []))
        self.assertEqual(self._last_audit(), ("delete_memory", "allowed", "ok"))


class TestOllamaClientStream(unittest.TestCase):
    def test_chat_stream_parses_ndjson_and_calls_on_token(self) -> None:
        seen, tokens = [], []
        chunks = [
            {"message": {"content": "Hello"}, "done": False},
            {"message": {"content": ""}, "done": False},
            "",
            {"message": {"content": " world"}, "done": False},
            {"message": {"content": "!"}, "done": True},
        ]

        def fake_urlopen(req, timeout=0):
            seen.append(json.loads(req.data.decode("utf-8")))
            return _FakeStreamResponse(chunks)

        with patch("assistant.models.ollama_client.urlopen", side_effect=fake_urlopen):
            res = OllamaClient().chat_stream([{"role": "user", "content": "hi"}], on_token=tokens.append)
        self.assertTrue(res.ok)
        self.assertEqual(res.content, "Hello world!")
        self.assertEqual(tokens, ["Hello", " world", "!"])
        self.assertIs(seen[0].get("stream"), True)

    def test_chat_stream_url_error_returns_error_result(self) -> None:
        with patch("assistant.models.ollama_client.urlopen", side_effect=urllib.error.URLError("connection refused")):
            res = OllamaClient().chat_stream([{"role": "user", "content": "hi"}])
        self.assertIsInstance(res, OllamaResult)
        self.assertFalse(res.ok)
        self.assertIn("connection refused", res.error or "")


if __name__ == "__main__":
    unittest.main()
