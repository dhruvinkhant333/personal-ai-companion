"""Loopback-only stdlib HTTP + SSE bridge for the local companion desktop UI."""

from __future__ import annotations

import importlib.util, json, os, queue, secrets, shutil, sqlite3, subprocess, tempfile, threading, time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse
from assistant.actions.desktop import ReminderScheduler
from assistant.cli import _PROJECT_CUES, _VOICE_REPLY_HINT, build_runtime, build_system_prompt, parse_tool_call, should_think
from assistant.config import Config, load_config
from assistant.memory.hints import detect_memory_candidate
from assistant.memory.store import MemoryStore
from assistant.models.ollama_client import OllamaClient

STATIC_DIR = Path(__file__).resolve().parent / "static"
_TOKEN_TAG = "__COMPANION_TOKEN__"
_AVATAR_EXTS = (".png", ".jpg", ".webp")
_MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".mjs": "application/javascript; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
EmitFn = Callable[[str, dict[str, Any]], None]

_LANG_RULES = {
    "en": "STRICT REPLY LANGUAGE: Reply ONLY in clear, natural English. Do NOT use Hindi or Hinglish words.",
    "hinglish": "STRICT REPLY LANGUAGE: Reply ONLY in casual Roman-script Hinglish (Hindi + English mix written strictly in English letters, never Devanagari).",
}

_LANG_INLINE_TAGS = {
    "en": "\n[Reply ONLY in short, natural English. Zero Hindi or Hinglish words, even if the message above is in Hinglish.]",
    "hinglish": "\n[Reply ONLY in short, natural Roman Hinglish with feminine Hindi verbs like 'kar rahi hoon', 'bata sakti hoon', even if the message above is in English.]",
}


def _norm_lang(raw: Any, default: str = "en") -> str:
    val = str(raw or "").strip().lower()
    return val if val in _LANG_RULES else default


def _lang_rule(lang: str) -> str:
    return _LANG_RULES[_norm_lang(lang)]


def _lang_inline_tag(lang: str) -> str:
    return _LANG_INLINE_TAGS[_norm_lang(lang)]


class UIBridge:
    """Thread-safe state, confirmation Event bridge, memories, chat, and voice controller."""
    def __init__(self, cfg: Config, client: OllamaClient | None = None, confirm_timeout_s: float = 60.0) -> None:
        self.cfg, self._client_override, self.confirm_timeout_s = cfg, client, confirm_timeout_s
        self.token, self.lock, self.tl = secrets.token_urlsafe(16), threading.Lock(), threading.local()
        self.state, self.think_mode, self.pending = "IDLE", "auto", None
        self.rec_proc: subprocess.Popen[bytes] | None = None
        self.rec_wav: Path | None = None
        self.rec_lang, self.last_voice = "en", None
        self.session_id = self._initial_session_id()
        self.scheduler = ReminderScheduler(cfg.memory_db_path, title="Aria Reminder")
        self.scheduler.start()

    def _initial_session_id(self) -> str:
        if self.cfg.memory_db_path.is_file():
            memory = MemoryStore(self.cfg.memory_db_path)
            try:
                if latest := memory.latest_session_id():
                    return latest
            finally:
                memory.close()
        return MemoryStore.new_session_id()

    def _current_session_id(self) -> str:
        with self.lock:
            return self.session_id

    def new_session(self) -> dict[str, Any]:
        sid = MemoryStore.new_session_id()
        with self.lock:
            self.session_id = sid
        return {"ok": True, "session_id": sid}

    def get_history(self, limit: int = 24) -> dict[str, Any]:
        sid = self._current_session_id()
        if not self.cfg.memory_db_path.is_file():
            return {"session_id": sid, "messages": []}
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            return {"session_id": sid, "messages": memory.recent_chat_messages(session_id=sid, limit=limit)}
        finally:
            memory.close()

    def save_memory(self, category: str, content: str) -> dict[str, Any]:
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            reg, _cli = self._runtime(memory)
            self.set_state("EXECUTING")
            return self._exec_tool(reg, "save_memory", {"category": category, "content": content})
        finally:
            memory.close()
            self.set_state("IDLE")

    def delete_memory(self, memory_id: int) -> dict[str, Any]:
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            reg, _cli = self._runtime(memory)
            self.set_state("EXECUTING")
            return self._exec_tool(reg, "delete_memory", {"id": memory_id})
        finally:
            memory.close()
            self.set_state("IDLE")

    @staticmethod
    def _maybe_emit_hint(memory: MemoryStore, user_text: str, emit: EmitFn) -> None:
        cand = detect_memory_candidate(user_text)
        if cand is not None and not memory.has_memory_verbatim(cand[1]):
            emit("memory_hint", {"category": cand[0], "content": cand[1]})

    def set_state(self, new_state: str) -> None:
        with self.lock: self.state = new_state
        if (emit := getattr(self.tl, "emit", None)) is not None: emit("state", {"state": new_state})

    def confirm(self, preview: str) -> bool:
        ev, req_id, tool = threading.Event(), secrets.token_urlsafe(8), str(getattr(self.tl, "tool", "confirm_write"))
        entry: dict[str, Any] = {"id": req_id, "tool": tool, "summary": preview, "preview": preview, "event": ev, "approved": False}
        with self.lock:
            prev_state = self.state
            self.pending = entry
            self.state = "WAITING_APPROVAL"
        if (emit := getattr(self.tl, "emit", None)) is not None:
            emit("state", {"state": "WAITING_APPROVAL"})
            emit("confirm", {"id": req_id, "tool": tool, "summary": preview, "preview": preview})
        ev.wait(timeout=self.confirm_timeout_s)
        with self.lock:
            approved = bool(entry["approved"])
            if self.pending is entry: self.pending = None
            if self.state == "WAITING_APPROVAL": self.state = prev_state
        if (emit := getattr(self.tl, "emit", None)) is not None: emit("state", {"state": prev_state})
        return approved

    def resolve_confirm(self, req_id: str, approved: bool) -> bool:
        with self.lock:
            if not self.pending or self.pending["id"] != req_id: return False
            self.pending["approved"] = bool(approved); self.pending["event"].set()
            return True

    def _exec_tool(self, reg: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.tl.tool = name
        try: return reg.execute(name, args)
        finally: self.tl.tool = "confirm_write"

    def kb_count(self) -> int:
        if not self.cfg.knowledge_db_path.is_file(): return 0
        try:
            with closing(sqlite3.connect(f"file:{self.cfg.knowledge_db_path}?mode=ro", uri=True)) as conn:
                return int((conn.execute("SELECT COUNT(*) FROM entries").fetchone() or (0,))[0])
        except sqlite3.Error: return 0

    def list_memories(self) -> list[dict[str, Any]]:
        if not self.cfg.memory_db_path.is_file(): return []
        memory = MemoryStore(self.cfg.memory_db_path)
        try: return [{"id": m["id"], "category": m["category"], "content": m["content"]} for m in memory.list_memories()]
        finally: memory.close()

    def list_reminders(self) -> list[dict[str, Any]]:
        if not self.cfg.memory_db_path.is_file(): return []
        memory = MemoryStore(self.cfg.memory_db_path)
        try: return memory.list_reminders(include_done=False)
        finally: memory.close()

    def avatar_file(self) -> Path | None:
        base = self.cfg.data_dir.resolve()
        for ext in _AVATAR_EXTS:
            cand = (self.cfg.data_dir / f"avatar{ext}").resolve()
            if cand.is_relative_to(base) and cand.is_file(): return cand
        return None

    def status(self) -> dict[str, Any]:
        with self.lock:
            p, st, tm, lv = self.pending, self.state, self.think_mode, self.last_voice
            pub_p = {"id": p["id"], "tool": p["tool"], "summary": p["summary"], "preview": p["preview"]} if p else None
        rec_ok, play_ok = bool(shutil.which("pw-record")), bool(shutil.which("pw-play"))
        stt_ok, tts_ok = importlib.util.find_spec("faster_whisper") is not None, importlib.util.find_spec("piper") is not None
        rate_str = self.cfg.voice_rate if self.cfg.voice_provider == "edge" else f"{self.cfg.voice_length_scale:.1f}x"
        return {
            "model": self.cfg.model, "think_mode": tm, "state": st, "kb_count": self.kb_count(),
            "reminder_count": len(self.list_reminders()),
            "pending": pub_p, "pending_confirmation": pub_p, "has_avatar": self.avatar_file() is not None, "last_voice": lv,
            "persona": {"name": self.cfg.persona_name, "user_name": self.cfg.persona_user_name, "gender": self.cfg.persona_gender},
            "voice": {"ready": rec_ok and play_ok and stt_ok and tts_ok, "pw_record": rec_ok, "pw_play": play_ok, "stt": stt_ok, "tts": tts_ok, "provider": self.cfg.voice_provider, "model": self.cfg.voice_model, "single_voice": self.cfg.voice_single_voice, "length_scale": self.cfg.voice_length_scale, "rate": rate_str},
            "ui": {"theme": self.cfg.ui_theme, "layout": self.cfg.ui_layout, "presence": self.cfg.ui_presence},
        }

    def _kb_hits(self, text: str, reg: Any) -> tuple[str, list[str]]:
        if not self.cfg.knowledge_db_path.is_file() or not any(c in text.lower() for c in _PROJECT_CUES): return "", []
        res = self._exec_tool(reg, "search_knowledge", {"query": text, "limit": 4})
        body = str(res.get("result") or "").strip() if res.get("ok") else ""
        if not body or body == "No matching knowledge entries.": return "", []
        return f"[Project Knowledge]\n{body}\n\nAnswer strictly from these project code excerpts and cite file paths.\n\n", body.splitlines()

    def _runtime(self, memory: MemoryStore) -> tuple[Any, OllamaClient]:
        _cfg, reg, cli = build_runtime(config=self.cfg, confirm_cb=self.confirm, memory=memory)
        return reg, (self._client_override or cli)

    def run_chat(self, message: str, think_mode: str, emit: EmitFn, lang: str = "en") -> None:
        mode = think_mode if think_mode in {"auto", "on", "off"} else self.think_mode
        active_lang = _norm_lang(lang)
        with self.lock: self.think_mode = mode
        memory, reply, sid = MemoryStore(self.cfg.memory_db_path), "", self._current_session_id()
        self.tl.emit = emit
        try:
            reg, client = self._runtime(memory); self.set_state("THINKING")
            mems = memory.search_memories(message, limit=3)
            mem_blk = "\n\nRelevant memories:\n" + "\n".join(f"- [#{m['id']}] ({m['category']}) {m['content']}" for m in mems) if mems else ""
            kb_blk, kb_hits = self._kb_hits(message, reg)
            if kb_hits: emit("kb", {"hits": kb_hits})
            history = [{"role": m["role"], "content": m["content"]} for m in memory.recent_chat_messages(session_id=sid, limit=12)]
            msgs = [{"role": "system", "content": build_system_prompt(self.cfg) + mem_blk}, *history, {"role": "system", "content": _lang_rule(active_lang)}, {"role": "user", "content": f"{kb_blk}{message}{_lang_inline_tag(active_lang)}"}]
            think, state, buf = should_think(message, mode), "pending", []
            def on_tok(chunk: str) -> None:
                nonlocal state
                if state == "stream":
                    if chunk: emit("token", {"text": chunk})
                    return
                buf.append(chunk)
                if state == "json" or not (s := (c := "".join(buf)).lstrip()): return
                state = "json" if s.startswith("{") else "stream"
                if state == "stream": emit("token", {"text": c}); buf.clear()
            res = client.chat_stream(msgs, think=think, on_token=on_tok, on_thinking=(lambda: emit("thinking", {"active": True})) if think else None)
            if think and res.ok and not res.content.strip():
                emit("thinking", {"active": False, "notice": "Thinking budget hit — retrying direct answer"}); state, buf = "pending", []
                res = client.chat_stream(msgs, think=False, on_token=on_tok)
            if not res.ok: emit("error", {"message": res.error or "model request failed"})
            elif state != "stream" and (call := parse_tool_call(res.content)) is not None:
                self.set_state("EXECUTING"); emit("tool", {"name": call[0], "status": "running"})
                tres = self._exec_tool(reg, call[0], call[1])
                out = str(tres.get("result", "")).strip() if tres.get("ok") else f"[{tres.get('status', 'error')}] {tres.get('error') or 'failed'}"
                emit("tool", {"name": call[0], "status": tres.get("status", "ok"), "output": out}); reply = f"Ran tool {call[0]}."
                memory.add_chat_message(sid, "user", message); memory.add_chat_message(sid, "assistant", reply)
                self._maybe_emit_hint(memory, message, emit)
            else:
                reply = res.content.strip()
                if state != "stream" and reply: emit("token", {"text": reply})
                memory.add_chat_message(sid, "user", message); memory.add_chat_message(sid, "assistant", reply)
                self._maybe_emit_hint(memory, message, emit)
        except Exception as exc: emit("error", {"message": str(exc)})
        finally: memory.close(); self.set_state("IDLE"); self.tl.emit = None; emit("done", {"reply": reply})

    def run_index(self, path_arg: str = "") -> dict[str, Any]:
        memory = MemoryStore(self.cfg.memory_db_path)
        try: reg, _cli = self._runtime(memory); self.set_state("EXECUTING"); return self._exec_tool(reg, "index_knowledge", {"path": path_arg} if path_arg else {})
        finally: memory.close(); self.set_state("IDLE")

    def voice_start(self, lang: str = "en") -> tuple[int, dict[str, Any]]:
        if lang not in {"en", "hinglish"}: return 400, {"error": "language must be 'en' or 'hinglish'"}
        if not shutil.which("pw-record"): return 503, {"error": "pw-record not found on PATH."}
        with self.lock:
            if self.rec_proc is not None: return 409, {"error": "Already recording."}
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp: wav = Path(tmp.name)
        try: proc = subprocess.Popen(["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", str(wav)], shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as exc: wav.unlink(missing_ok=True); return 500, {"error": str(exc)}
        time.sleep(0.35)
        with self.lock: self.rec_proc, self.rec_wav, self.rec_lang, self.state = proc, wav, lang, "LISTENING"
        return 200, {"ok": True, "state": "LISTENING", "language": lang}

    def take_recording(self) -> tuple[subprocess.Popen[bytes], Path, str] | None:
        with self.lock:
            proc, wav, lang = self.rec_proc, self.rec_wav, self.rec_lang
            self.rec_proc, self.rec_wav = None, None
        return (proc, wav, lang) if proc is not None and wav is not None else None

    def _prep_sentence(self, sentence: str) -> str:
        raw = sentence.strip()
        if not raw:
            return sentence
        limit = min(140, max(48, len(raw) * 3))
        prompt = "Convert to natural phonetic Devanagari for Hindi TTS (English words phonetically too). Output ONLY the converted line."
        res = OllamaClient(self.cfg.endpoint, self.cfg.model, self.cfg.num_ctx, limit, self.cfg.timeout_s, temperature=self.cfg.temperature).chat(
            [{"role": "system", "content": prompt}, {"role": "user", "content": raw}], think=False
        )
        return res.content.strip() if res.ok and res.content.strip() else sentence

    def _speak_sentences(self, reply: str, use_prep: bool) -> None:
        from assistant.voice.audio import play_pcm_stream, split_sentences
        from assistant.voice.tts import synthesize_pcm
        sentences = split_sentences(reply)
        if not sentences:
            return
        q: queue.Queue[tuple[bytes, int, int] | None] = queue.Queue(maxsize=2)
        err_box: list[BaseException] = []

        def _producer() -> None:
            try:
                for sent in sentences:
                    spoken = self._prep_sentence(sent) if use_prep else sent
                    pcm, sr, _sw, ch = synthesize_pcm(spoken, self.cfg)
                    q.put((pcm, sr, ch))
            except BaseException as exc:
                err_box.append(exc)
            finally:
                q.put(None)

        prod = threading.Thread(target=_producer, daemon=True)
        prod.start()
        try:
            first = q.get()
            if first is None:
                if err_box: raise err_box[0]
                return
            pcm0, sr, ch = first
            def _iter_pcm() -> Any:
                yield pcm0
                while (item := q.get()) is not None:
                    yield item[0]
            play_pcm_stream(_iter_pcm(), sample_rate=sr, channels=ch, lead_silence_ms=self.cfg.voice_lead_silence_ms)
            if err_box: raise err_box[0]
        finally:
            prod.join(timeout=5)

    def stream_voice_stop(self, proc: subprocess.Popen[bytes], wav_path: Path, lang: str, emit: EmitFn) -> None:
        from assistant.voice.audio import _stop_process
        from assistant.voice.stt import transcribe_wav
        from assistant.voice.translit import devanagari_to_roman
        memory, sid = MemoryStore(self.cfg.memory_db_path), self._current_session_id()
        self.tl.emit = emit
        cleaned, reply = "", ""
        try:
            _stop_process(proc)
            self.set_state("THINKING")
            active_lang = _norm_lang(lang)
            stt_lang, init_p = ("en", None) if active_lang == "en" else ("hi", self.cfg.whisper_initial_prompt)
            try:
                raw_tx = transcribe_wav(
                    wav_path, model_size=self.cfg.whisper_model, language=stt_lang,
                    beam_size=self.cfg.whisper_beam_size, initial_prompt=init_p,
                    condition_on_previous_text=self.cfg.whisper_condition_on_previous_text,
                    repetition_penalty=self.cfg.whisper_repetition_penalty,
                    no_repeat_ngram_size=self.cfg.whisper_no_repeat_ngram_size,
                )[0].strip()
                cleaned = devanagari_to_roman(raw_tx).strip()
            finally:
                wav_path.unlink(missing_ok=True)
            if not cleaned:
                emit("error", {"message": "No speech detected."}); return
            emit("transcript", {"text": cleaned, "language": active_lang})
            reg, client = self._runtime(memory); kb_blk, kb_hits = self._kb_hits(cleaned, reg)
            if kb_hits: emit("kb", {"hits": kb_hits})
            history = [{"role": m["role"], "content": m["content"]} for m in memory.recent_chat_messages(session_id=sid, limit=12)]
            msgs = [{"role": "system", "content": build_system_prompt(self.cfg) + "\n\n" + _VOICE_REPLY_HINT}, *history, {"role": "system", "content": _lang_rule(active_lang)}, {"role": "user", "content": f"{kb_blk}{cleaned}{_lang_inline_tag(active_lang)}"}]
            res = client.chat_stream(msgs, think=False, on_token=lambda ch: emit("token", {"text": ch}) if ch else None)
            if not res.ok:
                emit("error", {"message": res.error or "model request failed"}); return
            reply = res.content.strip()
            if reply:
                memory.add_chat_message(sid, "user", cleaned); memory.add_chat_message(sid, "assistant", reply)
                self._maybe_emit_hint(memory, cleaned, emit)
                self.set_state("SPEAKING")
                is_piper = (self.cfg.voice_provider or "piper").strip().lower() == "piper"
                use_prep = is_piper and (active_lang in {"hi", "hinglish"} or (self.cfg.voice_single_voice and "hi" in (self.cfg.voice_model or "").lower()))
                self._speak_sentences(reply, use_prep)
            self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": reply, "error": None}
        except Exception as exc:
            self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": reply, "error": str(exc)}
            emit("error", {"message": str(exc)})
        finally:
            wav_path.unlink(missing_ok=True)
            memory.close(); self.set_state("IDLE"); self.tl.emit = None
            emit("done", {"reply": reply, "transcript": cleaned})

class CompanionHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    def __init__(self, addr: tuple[str, int], bridge: UIBridge) -> None: self.bridge = bridge; super().__init__(addr, _Handler)
    def server_close(self) -> None:
        self.bridge.scheduler.stop()
        super().server_close()

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, _fmt: str, *_args: Any) -> None: pass
    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def _json(self, code: int, data: dict[str, Any]) -> None: self._send(code, "application/json", json.dumps(data).encode("utf-8"))
    def _tok_ok(self) -> bool: got = self.headers.get("X-Companion-Token") or ""; return bool(got) and secrets.compare_digest(got, self.server.bridge.token)  # type: ignore[attr-defined]
    def do_GET(self) -> None:
        path, bridge = unquote(urlparse(self.path).path), self.server.bridge  # type: ignore[attr-defined]
        if path == "/": self._send(200, _MIME[".html"], (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace(_TOKEN_TAG, bridge.token).encode("utf-8")); return
        if path == "/api/status": self._json(200, bridge.status()); return
        if path == "/api/history": self._json(200, bridge.get_history()); return
        if path == "/api/memories": self._json(200, {"memories": bridge.list_memories()}); return
        if path == "/api/reminders": self._json(200, {"reminders": bridge.list_reminders()}); return
        if path == "/api/avatar":
            av = bridge.avatar_file()
            if av is None: self._json(404, {"error": "No avatar found."}); return
            self._send(200, _MIME.get(av.suffix.lower(), "application/octet-stream"), av.read_bytes()); return
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            if "\x00" in rel or "\\" in rel or ".." in Path(rel).parts or rel.startswith("/"): self._json(403, {"error": "Forbidden."}); return
            target = (STATIC_DIR / rel).resolve()
            if not target.is_relative_to(STATIC_DIR.resolve()): self._json(403, {"error": "Forbidden."}); return
            if not target.is_file(): self._json(404, {"error": "Not found."}); return
            self._send(200, _MIME.get(target.suffix.lower(), "application/octet-stream"), target.read_bytes()); return
        self._json(404, {"error": "Not found."})
    def do_POST(self) -> None:
        if not self._tok_ok(): self._json(403, {"error": "Invalid X-Companion-Token."}); return
        path, bridge, n = urlparse(self.path).path, self.server.bridge, int(self.headers.get("Content-Length") or "0")  # type: ignore[attr-defined]
        try: body = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
        except (ValueError, UnicodeDecodeError): self._json(400, {"error": "Invalid JSON."}); return
        if path == "/api/confirm": ok = bridge.resolve_confirm(str(body.get("id") or ""), bool(body.get("approved"))); self._json(200 if ok else 404, {"ok": ok}); return
        if path == "/api/session/new": self._json(200, bridge.new_session()); return
        if path == "/api/memories":
            cat, content = str(body.get("category") or "").strip(), str(body.get("content") or "").strip()
            if not cat or not content: self._json(400, {"error": "Category and content are required."}); return
            self._json(200, bridge.save_memory(cat, content)); return
        if path == "/api/index": self._json(200, bridge.run_index(str(body.get("path") or "").strip())); return
        if path == "/api/voice/start": c, d = bridge.voice_start(str(body.get("lang") or body.get("language") or "en").lower()); self._json(c, d); return
        if path == "/api/voice/stop":
            rec = bridge.take_recording()
            if rec is None: self._json(409, {"error": "Not currently recording."}); return
            v_lang = _norm_lang(body.get("lang") or body.get("language"), default=rec[2])
            self.send_response(200); self.send_header("Content-Type", "text/event-stream; charset=utf-8"); self.send_header("Cache-Control", "no-cache"); self.send_header("X-Accel-Buffering", "no"); self.end_headers()
            def emit_v(event: str, data: dict[str, Any]) -> None:
                try: self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")); self.wfile.flush()
                except OSError: pass
            bridge.stream_voice_stop(rec[0], rec[1], v_lang, emit_v); return
        if path == "/api/chat":
            msg = str(body.get("message") or "").strip()
            if not msg: self._json(400, {"error": "Empty message."}); return
            self.send_response(200); self.send_header("Content-Type", "text/event-stream; charset=utf-8"); self.send_header("Cache-Control", "no-cache"); self.send_header("X-Accel-Buffering", "no"); self.end_headers()
            def emit(event: str, data: dict[str, Any]) -> None:
                try: self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")); self.wfile.flush()
                except OSError: pass
            bridge.run_chat(msg, str(body.get("think_mode") or "auto"), emit, lang=_norm_lang(body.get("lang") or body.get("language"))); return
        self._json(404, {"error": "Not found."})
    def do_DELETE(self) -> None:
        if not self._tok_ok(): self._json(403, {"error": "Invalid X-Companion-Token."}); return
        path, bridge = unquote(urlparse(self.path).path), self.server.bridge  # type: ignore[attr-defined]
        if path.startswith("/api/memories/"):
            raw_id = path[len("/api/memories/"):].strip()
            try: mem_id = int(raw_id)
            except ValueError: self._json(400, {"error": "Memory id must be an integer."}); return
            self._json(200, bridge.delete_memory(mem_id)); return
        self._json(404, {"error": "Not found."})

def create_server(cfg: Config | None = None, host: str = "127.0.0.1", port: int | None = None, client: OllamaClient | None = None) -> CompanionHTTPServer:
    """Create loopback-only CompanionHTTPServer (default 127.0.0.1:8765)."""
    if host != "127.0.0.1": raise ValueError("UI server must bind strictly to 127.0.0.1.")
    resolved = int(os.environ.get("COMPANION_UI_PORT", "8765")) if port is None else port
    return CompanionHTTPServer((host, resolved), UIBridge(cfg if cfg is not None else load_config(), client=client))
