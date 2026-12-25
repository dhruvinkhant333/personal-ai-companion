"""Offline unit tests for Milestone 7 (persona, chat history, living memory)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from assistant.cli import _handle_slash, build_runtime, build_system_prompt  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.memory import MemoryStore, detect_memory_candidate  # noqa: E402
from assistant.models.ollama_client import OllamaClient, OllamaResult  # noqa: E402
from assistant.ui.server import STATIC_DIR, create_server  # noqa: E402
from assistant.voice.translit import devanagari_to_roman  # noqa: E402


class _FakeLLM:
    model = "qwen3.5:4b"

    def __init__(self) -> None:
        self.calls: list[list[dict]] = []

    def chat_stream(self, messages, model=None, think=False, on_token=None, on_thinking=None):
        self.calls.append(list(messages))
        if on_token:
            on_token("Samajh gayi, ready hoon.")
        return OllamaResult(ok=True, content="Samajh gayi, ready hoon.", model=model or self.model)

    def chat(self, _messages, model=None, think=False):
        return OllamaResult(ok=True, content="Samajh gayi.", model=model or self.model)


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for blk in raw.strip().split("\n\n"):
        ev, data = "", ""
        for line in blk.splitlines():
            if line.startswith("event:"):
                ev = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data = line.split(":", 1)[1].strip()
        if ev and data:
            events.append((ev, json.loads(data)))
    return events


class TestMilestone7(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "ws"
        self.root.mkdir()
        self.cfg = Config(workspace_root=self.root)
        self.llm = _FakeLLM()
        self.server = create_server(cfg=self.cfg, host="127.0.0.1", port=0, client=self.llm)
        self.port = self.server.server_address[1]
        self.token = self.server.bridge.token
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2)
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def _wait_pending(self, timeout: float = 3.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            st, _h, raw = self._req("GET", "/api/status")
            self.assertEqual(st, 200)
            p = json.loads(raw.decode("utf-8")).get("pending_confirmation")
            if p:
                return p
            time.sleep(0.03)
        self.fail("Timed out waiting for pending confirmation.")

    def test_persona_loads_and_enforces_feminine_hinglish_grammar(self) -> None:
        repo_cfg = Config(workspace_root=REPO_ROOT)
        self.assertEqual(repo_cfg.persona_name, "Aria")
        self.assertEqual(repo_cfg.persona_user_name, "Leo")
        self.assertEqual(repo_cfg.persona_gender, "female")
        self.assertIn("warm", repo_cfg.persona_tone)

        prompt = build_system_prompt(repo_cfg)
        self.assertIn("Aria", prompt)
        self.assertIn("Leo", prompt)
        for marker in ("kar rahi hoon", "bata sakti hoon", "samajh gayi", "ready hoon", '{"tool": "<name>", "args": {...}}'):
            self.assertIn(marker, prompt)
        self.assertIn("How may I assist you?", prompt)
        self.assertIn("kar sakta hoon", prompt)

        # Verify data/companion.json override takes precedence
        (self.root / "companion.json").write_text(
            json.dumps({"persona": {"name": "Nova", "user_name": "Sam", "gender": "female", "tone": "calm"}}),
            encoding="utf-8",
        )
        (self.root / "data").mkdir(exist_ok=True)
        (self.root / "data" / "companion.json").write_text(
            json.dumps({"persona": {"name": "Aria2"}}),
            encoding="utf-8",
        )
        ov_cfg = Config(workspace_root=self.root)
        self.assertEqual(ov_cfg.persona_name, "Aria2")
        self.assertEqual(ov_cfg.persona_user_name, "Sam")

    def test_chat_messages_persist_history_and_new_session(self) -> None:
        store = MemoryStore(self.cfg.memory_db_path)
        s1 = store.new_session_id()
        store.add_chat_message(s1, "user", "hi")
        store.add_chat_message(s1, "assistant", "hey Leo")
        store.close()

        reopened = MemoryStore(self.cfg.memory_db_path)
        try:
            rows = reopened.recent_chat_messages(limit=24)
            self.assertEqual([(r["role"], r["content"]) for r in rows], [("user", "hi"), ("assistant", "hey Leo")])
            self.assertEqual(reopened.clear_session(s1), 2)
            self.assertEqual(reopened.recent_chat_messages(session_id=s1), [])
        finally:
            reopened.close()

        tok = {"X-Companion-Token": self.token}
        st, _h, raw = self._req("POST", "/api/chat", {"message": "hello there", "think_mode": "off"}, headers=tok)
        self.assertEqual(st, 200)
        self.assertTrue(raw)

        hst, _hh, hraw = self._req("GET", "/api/history")
        self.assertEqual(hst, 200)
        hist = json.loads(hraw.decode("utf-8"))
        self.assertEqual([(m["role"], m["content"]) for m in hist["messages"]], [("user", "hello there"), ("assistant", "Samajh gayi, ready hoon.")])

        # Unauthorized new session blocked
        self.assertEqual(self._req("POST", "/api/session/new", {})[0], 403)
        nst, _nh, nraw = self._req("POST", "/api/session/new", {}, headers=tok)
        self.assertEqual(nst, 200)
        new_sid = json.loads(nraw.decode("utf-8"))["session_id"]
        self.assertNotEqual(new_sid, hist["session_id"])
        hst2, _hh2, hraw2 = self._req("GET", "/api/history")
        self.assertEqual(hst2, 200)
        self.assertEqual(json.loads(hraw2.decode("utf-8"))["messages"], [])

        # CLI /new switches session_state id
        _c, reg, _cli = build_runtime(config=self.cfg, confirm_cb=lambda _p: False)
        mem = MemoryStore(self.cfg.memory_db_path)
        try:
            state = {"id": "old-session"}
            should_exit, out = _handle_slash("/new", reg, mem, cfg=self.cfg, session_state=state)
            self.assertFalse(should_exit)
            self.assertNotEqual(state["id"], "old-session")
            self.assertIn(state["id"], out)
        finally:
            mem.close()

    def test_detect_memory_candidate_hinglish_and_english(self) -> None:
        positives = (
            ("Remember that I hate morning meetings.", "preferences"),
            ("Remember that my birthday is in May.", "personal"),
            ("yaad rakhna mera exam Monday ko hai", "study"),
            ("my exam is next Friday", "study"),
            ("mera exam 12 tarikh ko hai", "study"),
            ("I prefer dark themes and concise answers", "preferences"),
            ("mujhe chai zyada pasand hai", "preferences"),
            ("my goal is to finish this app", "goals"),
            ("I am working on a local voice assistant", "projects"),
            ("main python compiler pe kaam kar raha hoon", "projects"),
        )
        for text, expected_cat in positives:
            with self.subTest(text=text):
                cand = detect_memory_candidate(text)
                self.assertIsNotNone(cand)
                assert cand is not None
                self.assertEqual(cand[0], expected_cat)
                self.assertTrue(cand[1])

        negatives = (
            "hi",
            "hello Aria",
            "namaste",
            "kya haal hai?",
            "What is my exam schedule?",
            "kya mera exam kal hai?",
            "how does SQLite FTS5 work?",
            "thanks",
        )
        for text in negatives:
            with self.subTest(text=text):
                self.assertIsNone(detect_memory_candidate(text))

    def test_memory_crud_requires_token_and_permission_confirmation(self) -> None:
        tok = {"X-Companion-Token": self.token}
        # Missing token -> 403
        self.assertEqual(self._req("POST", "/api/memories", {"category": "projects", "content": "Test"})[0], 403)
        self.assertEqual(self._req("DELETE", "/api/memories/1")[0], 403)

        # Save denied -> nothing written
        box: list[dict] = []

        def do_save(cat: str, content: str) -> None:
            _s, _h, r = self._req("POST", "/api/memories", {"category": cat, "content": content}, headers=tok)
            box.append(json.loads(r.decode("utf-8")))

        t_deny = threading.Thread(target=do_save, args=("projects", "Building Aria UI"), daemon=True)
        t_deny.start()
        p = self._wait_pending()
        self.assertEqual(p["tool"], "save_memory")
        self._req("POST", "/api/confirm", {"id": p["id"], "approved": False}, headers=tok)
        t_deny.join(timeout=3)
        self.assertEqual(box[-1]["status"], "denied")
        self.assertEqual(json.loads(self._req("GET", "/api/memories")[2].decode("utf-8"))["memories"], [])

        # Save approved (using alias category "projects" -> stored cleanly)
        t_ok = threading.Thread(target=do_save, args=("projects", "Building Aria UI"), daemon=True)
        t_ok.start()
        p2 = self._wait_pending()
        self.assertEqual(p2["tool"], "save_memory")
        self._req("POST", "/api/confirm", {"id": p2["id"], "approved": True}, headers=tok)
        t_ok.join(timeout=3)
        self.assertTrue(box[-1]["ok"])
        rows = json.loads(self._req("GET", "/api/memories")[2].decode("utf-8"))["memories"]
        self.assertEqual(len(rows), 1)
        mid = rows[0]["id"]

        # Delete denied -> still present
        def do_del() -> None:
            _s, _h, r = self._req("DELETE", f"/api/memories/{mid}", headers=tok)
            box.append(json.loads(r.decode("utf-8")))

        td1 = threading.Thread(target=do_del, daemon=True)
        td1.start()
        pd1 = self._wait_pending()
        self.assertEqual(pd1["tool"], "delete_memory")
        self._req("POST", "/api/confirm", {"id": pd1["id"], "approved": False}, headers=tok)
        td1.join(timeout=3)
        self.assertEqual(box[-1]["status"], "denied")
        self.assertEqual(len(json.loads(self._req("GET", "/api/memories")[2].decode("utf-8"))["memories"]), 1)

        # Delete approved -> removed
        td2 = threading.Thread(target=do_del, daemon=True)
        td2.start()
        pd2 = self._wait_pending()
        self.assertEqual(pd2["tool"], "delete_memory")
        self._req("POST", "/api/confirm", {"id": pd2["id"], "approved": True}, headers=tok)
        td2.join(timeout=3)
        self.assertTrue(box[-1]["ok"])
        self.assertEqual(json.loads(self._req("GET", "/api/memories")[2].decode("utf-8"))["memories"], [])

    def test_sse_emits_memory_hint_for_chat_and_voice_and_skips_duplicates(self) -> None:
        tok = {"X-Companion-Token": self.token}
        msg = "I prefer concise replies"
        st, _h, raw = self._req("POST", "/api/chat", {"message": msg, "think_mode": "off"}, headers=tok)
        self.assertEqual(st, 200)
        events = _parse_sse(raw.decode("utf-8"))
        names = [e for e, _ in events]
        self.assertIn("memory_hint", names)
        self.assertLess(names.index("memory_hint"), names.index("done"))
        hint = next(d for e, d in events if e == "memory_hint")
        self.assertEqual(hint["category"], "preferences")
        self.assertEqual(hint["content"], msg)

        # Voice stop also emits memory_hint before done
        wav = self.root / "hint.wav"
        wav.write_bytes(b"RIFFdata")
        self.server.bridge.rec_proc = types.SimpleNamespace(poll=lambda: 0)  # type: ignore[assignment]
        self.server.bridge.rec_wav = wav
        self.server.bridge.rec_lang = "hinglish"
        with (
            patch("assistant.voice.audio._stop_process"),
            patch("assistant.voice.stt.transcribe_wav", return_value=("mera exam Monday ko hai", "hi")),
            patch("assistant.voice.tts.synthesize_pcm", return_value=(b"\x01\x00" * 16, 24000, 2, 1)),
            patch("assistant.voice.audio.play_pcm_stream", side_effect=lambda it, *a, **kw: list(it)),
            patch.object(self.server.bridge, "_prep_sentence", return_value="ready"),
        ):
            vst, _vh, vraw = self._req("POST", "/api/voice/stop", {"lang": "hinglish"}, headers=tok)
        self.assertEqual(vst, 200)
        vevents = _parse_sse(vraw.decode("utf-8"))
        vnames = [e for e, _ in vevents]
        self.assertIn("memory_hint", vnames)
        self.assertLess(vnames.index("memory_hint"), vnames.index("done"))

        # Once stored verbatim, no duplicate hint is emitted
        mem = MemoryStore(self.cfg.memory_db_path)
        try:
            mem.add_memory("preferences", msg)
        finally:
            mem.close()
        _st2, _h2, raw2 = self._req("POST", "/api/chat", {"message": msg, "think_mode": "off"}, headers=tok)
        self.assertNotIn("memory_hint", [e for e, _ in _parse_sse(raw2.decode("utf-8"))])

    def test_status_persona_edge_rate_and_no_external_urls(self) -> None:
        edge_cfg = Config(workspace_root=REPO_ROOT)
        srv = create_server(cfg=edge_cfg, host="127.0.0.1", port=0, client=self.llm)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            conn.request("GET", "/api/status")
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(data["persona"]["name"], "Aria")
            self.assertEqual(data["persona"]["user_name"], "Leo")
            self.assertEqual(data["persona"]["gender"], "female")
            self.assertEqual(data["voice"]["provider"], "edge")
            self.assertEqual(data["voice"]["rate"], "+4%")
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

        vendor = STATIC_DIR / "vendor"
        for f in (p for p in STATIC_DIR.rglob("*") if p.is_file() and not p.is_relative_to(vendor)):
            text = f.read_text(encoding="utf-8")
            self.assertNotIn("http://", text, f"External http:// URL in {f.name}")
            self.assertNotIn("https://", text, f"External https:// URL in {f.name}")

    def test_devanagari_to_roman_cleanup_and_memory_hint(self) -> None:
        raw = "यादरखना मेरा AI XM next Monday को है."
        roman = devanagari_to_roman(raw)
        self.assertFalse(any("\u0900" <= ch <= "\u097f" for ch in roman), roman)
        self.assertIn("AI exam", roman)
        self.assertIn("next Monday", roman)
        self.assertIn("mera", roman.lower())
        self.assertEqual(devanagari_to_roman("Plain English text."), "Plain English text.")
        self.assertEqual(devanagari_to_roman("क्या कर रही हो"), "kya kar rahi ho")

        cand = detect_memory_candidate(roman)
        self.assertIsNotNone(cand)
        assert cand is not None
        self.assertEqual(cand[0], "study")
        self.assertIn("AI exam", cand[1])

    def test_inline_lang_tag_clean_db_and_temperature_options(self) -> None:
        tok = {"X-Companion-Token": self.token}
        self._req("POST", "/api/chat", {"message": "Explain recursion", "think_mode": "off", "lang": "hinglish"}, headers=tok)
        sent_hi = self.llm.calls[-1][-1]["content"]
        self.assertIn("[Reply ONLY in short, natural Roman Hinglish", sent_hi)
        self.assertIn("kar rahi hoon", sent_hi)

        self._req("POST", "/api/chat", {"message": "yaar help karo", "think_mode": "off", "lang": "en"}, headers=tok)
        sent_en = self.llm.calls[-1][-1]["content"]
        self.assertIn("[Reply ONLY in short, natural English.", sent_en)

        # DB stores clean user text only (no inline tag)
        hist = json.loads(self._req("GET", "/api/history")[2].decode("utf-8"))["messages"]
        user_msgs = [m["content"] for m in hist if m["role"] == "user"]
        self.assertEqual(user_msgs, ["Explain recursion", "yaar help karo"])

        # Voice stop transliterates Devanagari, attaches inline tag, and stores clean Roman text
        wav = self.root / "deva.wav"
        wav.write_bytes(b"RIFFdata")
        self.server.bridge.rec_proc = types.SimpleNamespace(poll=lambda: 0)  # type: ignore[assignment]
        self.server.bridge.rec_wav = wav
        self.server.bridge.rec_lang = "hinglish"
        with (
            patch("assistant.voice.audio._stop_process"),
            patch("assistant.voice.stt.transcribe_wav", return_value=("यादरखना मेरा AI XM next Monday को है.", "hi")),
            patch("assistant.voice.tts.synthesize_pcm", return_value=(b"\x01\x00" * 16, 24000, 2, 1)),
            patch("assistant.voice.audio.play_pcm_stream", side_effect=lambda it, *a, **kw: list(it)),
            patch.object(self.server.bridge, "_prep_sentence", return_value="ready"),
        ):
            vst, _vh, vraw = self._req("POST", "/api/voice/stop", {"lang": "hinglish"}, headers=tok)
        self.assertEqual(vst, 200)
        vevents = _parse_sse(vraw.decode("utf-8"))
        tx = next(d["text"] for e, d in vevents if e == "transcript")
        self.assertFalse(any("\u0900" <= ch <= "\u097f" for ch in tx))
        self.assertIn("AI exam", tx)
        self.assertIn("[Reply ONLY in short, natural Roman Hinglish", self.llm.calls[-1][-1]["content"])
        self.assertIn("memory_hint", [e for e, _ in vevents])
        hist2 = json.loads(self._req("GET", "/api/history")[2].decode("utf-8"))["messages"]
        self.assertEqual(hist2[-2]["content"], tx)
        self.assertNotIn("[Reply ONLY in", hist2[-2]["content"])

        # Temperature payload check
        repo_cfg = Config(workspace_root=REPO_ROOT)
        self.assertLessEqual(repo_cfg.temperature, 0.4)
        self.assertNotIn("kya", repo_cfg.whisper_initial_prompt.lower())
        cli = OllamaClient(temperature=repo_cfg.temperature)
        p_norm = cli._build_payload([{"role": "user", "content": "hi"}], cli.model, stream=False, think=False)
        p_think = cli._build_payload([{"role": "user", "content": "hi"}], cli.model, stream=False, think=True)
        self.assertLessEqual(p_norm["options"]["temperature"], 0.4)
        self.assertEqual(p_think["options"]["temperature"], 0.6)


if __name__ == "__main__":
    unittest.main()
