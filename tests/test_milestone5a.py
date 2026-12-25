"""Offline unit tests for Milestone 5A (local knowledge index + think toggle)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.actions.tools import register_default_tools  # noqa: E402
from assistant.cli import HELP_TEXT, _handle_slash, should_think  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.knowledge.index import KnowledgeIndex  # noqa: E402
from assistant.models.ollama_client import OllamaClient  # noqa: E402
from assistant.permissions.registry import PermissionRegistry  # noqa: E402


class TestMilestone5A(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.outside = Path(self._tmp.name) / "outside"
        self.root.mkdir()
        self.outside.mkdir()
        self.cfg = Config(workspace_root=self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_ast_python_and_markdown_indexing(self) -> None:
        py_file = self.root / "demo.py"
        py_file.write_text(
            "import os\n\n"
            "class Greeter:\n"
            '    """Greets users politely."""\n'
            "    def say_hi(self, name: str) -> str:\n"
            '        """Return a greeting."""\n'
            '        return os.path.basename(name)\n\n'
            "def helper(x: int) -> int:\n"
            "    return x + 1\n",
            encoding="utf-8",
        )
        md_file = self.root / "notes.md"
        md_file.write_text(
            "# Architecture\nLocal-first FTS5 index.\n\n"
            "## Security\nBlocks symlinks and secrets.\n",
            encoding="utf-8",
        )
        with KnowledgeIndex(self.cfg.knowledge_db_path, [self.root]) as kb:
            stats = kb.index_path(self.root)
            self.assertEqual(stats["indexed"], 2)
            self.assertEqual(stats["skipped"], 0)
            self.assertGreaterEqual(stats["entries"], 5)

            cls_hits = kb.search("Greeter", limit=5)
            self.assertTrue(any(h["symbol"] == "Greeter" and h["line_start"] == 3 for h in cls_hits))
            fn_hits = kb.search("say_hi", limit=5)
            self.assertTrue(any(h["symbol"] == "Greeter.say_hi" and h["line_start"] == 5 for h in fn_hits))
            md_hits = kb.search("Security", limit=5)
            self.assertTrue(any(h["path"] == "notes.md" and h["symbol"] == "Security" for h in md_hits))

    def test_incremental_skip_and_deleted_prune(self) -> None:
        a = self.root / "a.txt"
        b = self.root / "b.txt"
        a.write_text("alpha topic", encoding="utf-8")
        b.write_text("beta topic", encoding="utf-8")
        with KnowledgeIndex(self.cfg.knowledge_db_path, [self.root]) as kb:
            s1 = kb.index_path(self.root)
            self.assertEqual((s1["indexed"], s1["skipped"], s1["removed"]), (2, 0, 0))
            s2 = kb.index_path(self.root)
            self.assertEqual((s2["indexed"], s2["skipped"], s2["removed"]), (0, 2, 0))
            b.unlink()
            s3 = kb.index_path(self.root)
            self.assertEqual((s3["indexed"], s3["skipped"], s3["removed"]), (0, 1, 1))
            self.assertEqual(kb.search("beta"), [])

    def test_security_skips_secrets_and_outside_symlinks(self) -> None:
        secret_out = self.outside / "leak.py"
        secret_out.write_text("def leaked(): return 'nope'\n", encoding="utf-8")
        (self.root / "link_out.py").symlink_to(secret_out)
        (self.root / ".env").write_text("API_KEY=secretvalue\n", encoding="utf-8")
        (self.root / "secret.txt").write_text("topsecret token\n", encoding="utf-8")
        (self.root / "ok.md").write_text("# Safe\nPublic note.\n", encoding="utf-8")

        with KnowledgeIndex(self.cfg.knowledge_db_path, [self.root]) as kb:
            stats = kb.index_path(self.root)
            self.assertEqual(stats["indexed"], 1)
            self.assertEqual(kb.search("leaked"), [])
            self.assertEqual(kb.search("secretvalue"), [])
            self.assertEqual(kb.search("topsecret"), [])
            with self.assertRaises(PermissionError):
                kb.index_path(self.outside)

    def test_fts_punctuation_safe_search(self) -> None:
        (self.root / "calc.py").write_text("def foo():\n    return 'a-b quotes'\n", encoding="utf-8")
        with KnowledgeIndex(self.cfg.knowledge_db_path, [self.root]) as kb:
            kb.index_path(self.root)
            for q in ("a-b", "foo()", '"quotes"', "***", "AND OR NOT"):
                hits = kb.search(q)
                self.assertIsInstance(hits, list)
            self.assertTrue(any(h["symbol"] == "foo" for h in kb.search("foo()")))

    def test_permissions_and_slash_commands(self) -> None:
        (self.root / "mod.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
        self.assertIn("/index", HELP_TEXT)
        self.assertIn("/kb", HELP_TEXT)
        self.assertIn("/think", HELP_TEXT)

        deny_reg = PermissionRegistry(self.root, self.cfg.audit_log, confirm_cb=lambda _p: False)
        register_default_tools(deny_reg, self.cfg)
        denied = deny_reg.execute("index_knowledge", {})
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["status"], "denied")
        self.assertFalse(self.cfg.knowledge_db_path.exists())

        with KnowledgeIndex(self.cfg.knowledge_db_path, self.cfg.knowledge_roots) as kb:
            allow_reg = PermissionRegistry(self.root, self.cfg.audit_log, confirm_cb=lambda _p: True)
            register_default_tools(allow_reg, self.cfg, knowledge=kb)
            ok_idx = allow_reg.execute("index_knowledge", {})
            self.assertTrue(ok_idx["ok"])
            self.assertTrue(self.cfg.knowledge_db_path.exists())

            ok_kb = allow_reg.execute("search_knowledge", {"query": "greet"})
            self.assertTrue(ok_kb["ok"])
            self.assertIn("mod.py", ok_kb["result"])
            self.assertIn("[greet]", ok_kb["result"])

            _, out_kb = _handle_slash("/kb greet", allow_reg)
            self.assertIn("mod.py", out_kb)

    def test_should_think_and_ollama_think_payload(self) -> None:
        self.assertFalse(should_think("kya haal hai bhai", "auto"))
        self.assertFalse(should_think("hello there", "auto"))
        self.assertTrue(should_think("debug this traceback please", "auto"))
        self.assertTrue(should_think("explain architecture tradeoff", "auto"))
        self.assertTrue(should_think("a" * 170, "auto"))
        self.assertTrue(should_think("hi", "on"))
        self.assertFalse(should_think("debug architecture algorithm", "off"))

        sent: list[dict[str, object]] = []
        class _FakeResp:
            def __init__(self, body: bytes) -> None:
                self._lines = body.splitlines(keepends=True)
            def __enter__(self) -> _FakeResp: return self
            def __exit__(self, *_a: object) -> None: pass
            def __iter__(self): return iter(self._lines)

        def _fake_urlopen(req, timeout=0):
            sent.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp(
                b'{"message":{"thinking":"secret chain","content":""},"done":false}\n'
                b'{"message":{"content":"final answer"},"done":true}\n'
            )

        client = OllamaClient()
        thinking_flags: list[str] = []
        tokens: list[str] = []
        with patch("assistant.models.ollama_client.urlopen", side_effect=_fake_urlopen):
            res = client.chat_stream(
                [{"role": "user", "content": "debug"}],
                think=True,
                on_token=tokens.append,
                on_thinking=lambda: thinking_flags.append("yes"),
            )
        self.assertTrue(res.ok)
        self.assertTrue(sent[0]["think"])
        self.assertGreaterEqual(sent[0]["options"]["num_predict"], 2048)
        self.assertEqual(res.content, "final answer")
        self.assertEqual(tokens, ["final answer"])
        self.assertEqual(thinking_flags, ["yes"])

    def test_hinglish_fts_search_retry_and_auto_grounding(self) -> None:
        import io
        from assistant.cli import _handle_chat
        from assistant.memory.store import MemoryStore
        from assistant.models.ollama_client import OllamaResult

        (self.root / "config.py").write_text(
            "def select_whisper_model():\n    return 'large-v3-turbo'\n", encoding="utf-8"
        )
        with KnowledgeIndex(self.cfg.knowledge_db_path, self.cfg.knowledge_roots) as kb:
            kb.index_path(self.root)
            hits = kb.search("bhai mere project mein whisper model kaise select hota hai?")
            self.assertTrue(any(h["path"] == "config.py" for h in hits))

            reg = PermissionRegistry(self.root, self.cfg.audit_log, confirm_cb=lambda _p: True)
            register_default_tools(reg, self.cfg, knowledge=kb)
            with MemoryStore(self.cfg.memory_db_path) as mem:
                calls: list[tuple[list[dict[str, str]], bool]] = []

                class _FakeClient:
                    def chat_stream(self, msgs, think=False, on_token=None, on_thinking=None):
                        calls.append((msgs, think))
                        if think:
                            return OllamaResult(ok=True, content="", model="qwen3.5:4b")
                        if on_token:
                            on_token("Direct reply")
                        return OllamaResult(ok=True, content="Direct reply", model="qwen3.5:4b")

                out = io.StringIO()
                with patch("sys.stdout", out):
                    _handle_chat("bhai mere project mein whisper model kaise select hota hai?", mem, reg, _FakeClient(), think=True, cfg=self.cfg)
                self.assertEqual([t for _, t in calls], [True, False])
                self.assertIn("[KB:", out.getvalue())
                self.assertIn("config.py:", out.getvalue())
                self.assertIn("[Thinking budget hit", out.getvalue())
                self.assertIn("[Project Knowledge]\n", calls[0][0][-1]["content"])
                self.assertIn("config.py", calls[0][0][-1]["content"])
                self.assertIn("Answer strictly from these project code excerpts", calls[0][0][-1]["content"])

                calls.clear()
                out = io.StringIO()
                with patch("sys.stdout", out):
                    _handle_chat("hello", mem, reg, _FakeClient(), think=False, cfg=self.cfg)
                self.assertNotIn("[KB:", out.getvalue())
                self.assertNotIn("[Project Knowledge]\n", calls[0][0][-1]["content"])

    def test_identifier_splitting_code_excerpt_and_src_ranking(self) -> None:
        src_dir = self.root / "src" / "assistant"
        test_dir = self.root / "tests"
        src_dir.mkdir(parents=True)
        test_dir.mkdir(parents=True)
        (src_dir / "config.py").write_text(
            "def resolve_cfg():\n"
            "    whisper_model = os.environ.get('COMPANION_WHISPER_MODEL') or 'large-v3-turbo'\n"
            "    return whisper_model\n",
            encoding="utf-8",
        )
        (test_dir / "test_whisper.py").write_text(
            "def test_whisper_model():\n"
            "    whisper_model = 'whisper model fake'\n"
            "    return whisper_model\n",
            encoding="utf-8",
        )
        with KnowledgeIndex(self.cfg.knowledge_db_path, self.cfg.knowledge_roots) as kb:
            kb.index_path(self.root)
            hits = kb.search("whisper model")
            self.assertGreaterEqual(len(hits), 2)
            self.assertTrue(hits[0]["path"].startswith("src/"), hits)
            self.assertIn("COMPANION_WHISPER_MODEL", hits[0]["snippet"])
            self.assertIn("large-v3-turbo", hits[0]["snippet"])


if __name__ == "__main__":
    unittest.main()
