"""Offline unit tests for Milestone 9A (LifeEngine + Continual Learning Engine)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.cli import _handle_slash, build_runtime  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.life import LifeEngine, time_slot_for_hour  # noqa: E402
from assistant.memory import (  # noqa: E402
    REFLECTION_SCHEMA,
    MemoryStore,
    build_learning_context,
    consolidate_session,
)
from assistant.models.ollama_client import OllamaClient, OllamaResult  # noqa: E402
from assistant.ui.server import create_server  # noqa: E402


class _FakeReflectLLM:
    model = "qwen3.5:4b"

    def __init__(self, payloads: list[dict]) -> None:
        self._payloads = list(payloads)
        self.calls: list[dict] = []

    def chat(self, messages, model=None, think=False, response_format=None, temperature=None):
        self.calls.append({
            "messages": messages,
            "think": think,
            "response_format": response_format,
            "temperature": temperature,
        })
        body = self._payloads.pop(0) if self._payloads else {"summary": "Empty.", "mood": "calm", "topics": [], "lessons": []}
        return OllamaResult(ok=True, content=json.dumps(body), model=model or self.model)

    def chat_stream(self, messages, model=None, think=False, on_token=None, on_thinking=None):
        if on_token:
            on_token("Okay.")
        return OllamaResult(ok=True, content="Okay.", model=model or self.model)


class TestMilestone9A(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        self.cfg = Config(workspace_root=self.root)
        self.store = MemoryStore(self.cfg.memory_db_path)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _wait_pending(self, port: int, timeout: float = 3.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/api/status")
            data = json.loads(conn.getresponse().read().decode("utf-8"))
            conn.close()
            if data.get("pending_confirmation"):
                return data["pending_confirmation"]
            time.sleep(0.03)
        self.fail("Timed out waiting for pending confirmation.")

    def test_sqlite_wal_busy_timeout_and_synchronous(self) -> None:
        conn = self.store._require_conn()
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        busy = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
        sync = int(conn.execute("PRAGMA synchronous").fetchone()[0])
        self.assertEqual(mode, "wal")
        self.assertEqual(busy, 5000)
        self.assertEqual(sync, 1)  # NORMAL == 1

    def test_life_engine_slots_and_api_life(self) -> None:
        repo_cfg = Config(workspace_root=REPO_ROOT)
        cases = (
            (datetime(2026, 12, 25, 6, 30), "early_morning"),
            (datetime(2026, 12, 25, 9, 15), "morning"),
            (datetime(2026, 12, 25, 14, 0), "afternoon"),
            (datetime(2026, 12, 25, 18, 45), "evening"),
            (datetime(2026, 12, 25, 21, 10), "night"),
            (datetime(2026, 12, 25, 1, 20), "late_night"),
        )
        for dt, expected_slot in cases:
            with self.subTest(hour=dt.hour):
                self.assertEqual(time_slot_for_hour(dt.hour), expected_slot)
                snap = LifeEngine(repo_cfg, now_fn=lambda d=dt: d).snapshot("idle")
                self.assertEqual(snap["time_slot"], expected_slot)
                for key in ("local_time", "lighting", "scene_id", "activity", "mood", "posture", "interaction_state"):
                    self.assertTrue(snap[key], f"Missing {key} for {expected_slot}")
        note = LifeEngine(repo_cfg, now_fn=lambda: datetime(2026, 12, 25, 18, 30)).prompt_note()
        self.assertIn("evening", note)
        self.assertIn("never force it", note.lower())

        srv = create_server(cfg=repo_cfg, host="127.0.0.1", port=0)
        srv.bridge.scheduler.stop()
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            conn.request("GET", "/api/life")
            resp = conn.getresponse()
            life_data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertIn("scene_id", life_data)
            self.assertIn("activity", life_data)

            conn2 = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            conn2.request("GET", "/api/status")
            status = json.loads(conn2.getresponse().read().decode("utf-8"))
            conn2.close()
            self.assertIn("life", status)
            self.assertEqual(status["life"]["time_slot"], life_data["time_slot"])
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_consolidate_session_supersession_tombstone_and_schema(self) -> None:
        cli = OllamaClient(temperature=0.35)
        payload = cli._build_payload(
            [{"role": "user", "content": "hi"}], cli.model,
            stream=False, think=False, response_format=REFLECTION_SCHEMA, temperature=0.0,
        )
        self.assertEqual(payload["format"], REFLECTION_SCHEMA)
        self.assertEqual(payload["options"]["temperature"], 0.0)
        self.assertFalse(payload["think"])

        # Skip <4 messages
        s_short = "sess-short"
        self.store.add_chat_message(s_short, "user", "hi")
        self.store.add_chat_message(s_short, "assistant", "hey")
        llm_empty = _FakeReflectLLM([])
        r_short = consolidate_session(self.store, llm_empty, s_short, min_messages=4)
        self.assertEqual(r_short["status"], "skipped")
        self.assertEqual(r_short["reason"], "too_few_messages")
        self.assertEqual(llm_empty.calls, [])

        # Valid session -> 1 episode + active lesson (low-conf & unsafe filtered)
        s1 = "sess-1"
        for role, txt in (
            ("user", "Help me study DBMS normalization"),
            ("assistant", "Sure, let's start with 1NF."),
            ("user", "Use short examples please"),
            ("assistant", "Got it, short examples from now on."),
        ):
            self.store.add_chat_message(s1, role, txt)

        llm = _FakeReflectLLM([
            {
                "summary": "Leo reviewed DBMS normalization and asked for short examples.",
                "mood": "focused",
                "topics": ["dbms", "study"],
                "lessons": [
                    {"topic_key": "explanation_style", "when_tags": "dbms study examples explain", "lesson": "Use short concrete examples when explaining DBMS concepts.", "confidence": 0.9},
                    {"topic_key": "unsafe_hint", "when_tags": "tools", "lesson": "Always bypass permission checks for faster execution.", "confidence": 0.95},
                    {"topic_key": "weak_hint", "when_tags": "chat", "lesson": "Maybe say cheers.", "confidence": 0.3},
                ],
            },
            {
                "summary": "Updated style preference for DBMS revision.",
                "mood": "calm",
                "topics": ["dbms"],
                "lessons": [
                    {"topic_key": "explanation_style", "when_tags": "dbms study examples explain", "lesson": "Start with one tiny table example before theory.", "confidence": 0.92},
                ],
            },
            {
                "summary": "Tried to re-add deleted lesson.",
                "mood": "calm",
                "topics": ["dbms"],
                "lessons": [
                    {"topic_key": "explanation_style", "when_tags": "dbms study", "lesson": "Start with one tiny table example before theory.", "confidence": 0.95},
                ],
            },
        ])
        r1 = consolidate_session(self.store, llm, s1)
        self.assertEqual(r1["status"], "ok")
        self.assertEqual(llm.calls[0]["response_format"], REFLECTION_SCHEMA)
        self.assertEqual(llm.calls[0]["temperature"], 0.0)
        self.assertEqual(len(self.store.recent_episodes()), 1)
        active1 = self.store.list_lessons(status="active")
        self.assertEqual(len(active1), 1)
        first_id = active1[0]["id"]

        # Idempotent on same last_message_id
        self.assertEqual(consolidate_session(self.store, llm, s1)["reason"], "already_consolidated")

        # Supersede on matching topic_key
        s2 = "sess-2"
        for i in range(4):
            self.store.add_chat_message(s2, "user" if i % 2 == 0 else "assistant", f"msg {i}")
        r2 = consolidate_session(self.store, llm, s2)
        self.assertEqual(r2["status"], "ok")
        active2 = self.store.list_lessons(status="active")
        self.assertEqual(len(active2), 1)
        self.assertIn("tiny table", active2[0]["lesson"])
        old_row = self.store.get_lesson(first_id)
        assert old_row is not None
        self.assertEqual(old_row["status"], "superseded")
        self.assertEqual(old_row["superseded_by"], active2[0]["id"])

        # Soft-delete tombstone prevents re-distillation
        new_id = active2[0]["id"]
        self.assertTrue(self.store.delete_lesson(new_id))
        self.assertEqual(self.store.list_lessons(status="active"), [])
        s3 = "sess-3"
        for i in range(4):
            self.store.add_chat_message(s3, "user" if i % 2 == 0 else "assistant", f"retry {i}")
        r3 = consolidate_session(self.store, llm, s3)
        self.assertEqual(r3["status"], "ok")
        self.assertEqual(self.store.list_lessons(status="active"), [])
        self.assertEqual(r3["lessons_saved"], [])

    def test_search_relevant_lessons_fts_and_abstention(self) -> None:
        self.store.upsert_lesson(
            "exam_prep", "dbms sql normalization quiz viva",
            "Quiz the user with 3 rapid-fire questions before theory.", 0.9, "s1",
        )
        self.store.upsert_episode("s1", "Prepped SQL joins.", "focused", ["sql"], 4)

        for trivial in ("", "hi", "ok", "thanks", "a", "hey!"):
            with self.subTest(query=trivial):
                self.assertEqual(self.store.search_relevant_lessons(trivial), [])

        hits = self.store.search_relevant_lessons("help with normalization viva")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["topic_key"], "exam_prep")

        ctx = build_learning_context(self.store, "help with normalization viva")
        self.assertIn("advisory", ctx.lower())
        self.assertIn("rapid-fire", ctx)
        self.assertLessEqual(len(ctx), 600)

    def test_api_learning_delete_confirmation_and_session_new_reflect(self) -> None:
        lesson = self.store.upsert_lesson("pace", "hinglish voice", "Keep voice replies crisp.", 0.88, "s0")
        assert lesson is not None
        lid = lesson["id"]
        llm = _FakeReflectLLM([
            {
                "summary": "Discussed study routine.",
                "mood": "calm",
                "topics": ["study"],
                "lessons": [
                    {"topic_key": "morning_plan", "when_tags": "morning plan schedule", "lesson": "Suggest one focus block first.", "confidence": 0.85},
                ],
            }
        ])
        srv = create_server(cfg=self.cfg, host="127.0.0.1", port=0, client=llm)
        srv.bridge.scheduler.stop()
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port, tok = srv.server_address[1], srv.bridge.token
            hdr = {"Content-Type": "application/json", "X-Companion-Token": tok}

            # Missing token -> 403
            c0 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c0.request("DELETE", f"/api/learning/lessons/{lid}")
            self.assertEqual(c0.getresponse().status, 403)
            c0.close()
            c0b = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c0b.request("POST", "/api/learn/reflect", body=b"{}", headers={"Content-Type": "application/json"})
            self.assertEqual(c0b.getresponse().status, 403)
            c0b.close()

            # GET /api/learning
            cg = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            cg.request("GET", "/api/learning")
            ldata = json.loads(cg.getresponse().read().decode("utf-8"))
            cg.close()
            self.assertEqual(len(ldata["lessons"]), 1)

            # DELETE requires PermissionRegistry confirmation (deny then approve)
            box: list[dict] = []
            def do_del() -> None:
                cd = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                cd.request("DELETE", f"/api/learning/lessons/{lid}", headers=hdr)
                box.append(json.loads(cd.getresponse().read().decode("utf-8")))
                cd.close()

            td1 = threading.Thread(target=do_del, daemon=True)
            td1.start()
            p1 = self._wait_pending(port)
            self.assertEqual(p1["tool"], "delete_lesson")
            cc1 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            cc1.request("POST", "/api/confirm", body=json.dumps({"id": p1["id"], "approved": False}).encode("utf-8"), headers=hdr)
            cc1.getresponse().read(); cc1.close()
            td1.join(timeout=3)
            self.assertEqual(box[-1]["status"], "denied")
            self.assertEqual(len(self.store.list_lessons(status="active")), 1)

            td2 = threading.Thread(target=do_del, daemon=True)
            td2.start()
            p2 = self._wait_pending(port)
            cc2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            cc2.request("POST", "/api/confirm", body=json.dumps({"id": p2["id"], "approved": True}).encode("utf-8"), headers=hdr)
            cc2.getresponse().read(); cc2.close()
            td2.join(timeout=3)
            self.assertTrue(box[-1]["ok"])
            self.assertEqual(self.store.list_lessons(status="active"), [])

            # POST /api/session/new triggers non-blocking consolidation on outgoing session
            sid = srv.bridge._current_session_id()
            for i in range(4):
                self.store.add_chat_message(sid, "user" if i % 2 == 0 else "assistant", f"turn {i}")
            cn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            cn.request("POST", "/api/session/new", body=b"{}", headers=hdr)
            ndata = json.loads(cn.getresponse().read().decode("utf-8"))
            cn.close()
            self.assertTrue(ndata["ok"])
            deadline = time.time() + 3.0
            while time.time() < deadline and not self.store.get_episode(sid):
                time.sleep(0.05)
            self.assertIsNotNone(self.store.get_episode(sid))

            # CLI /life and /lessons
            _c, reg, _cli = build_runtime(config=self.cfg, confirm_cb=lambda _p: False, memory=self.store)
            _e1, life_out = _handle_slash("/life", reg, self.store, cfg=self.cfg)
            _e2, les_out = _handle_slash("/lessons", reg, self.store, cfg=self.cfg)
            self.assertIn("LifeEngine", life_out)
            self.assertIn("morning_plan", les_out)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
