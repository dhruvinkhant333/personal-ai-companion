"""SQLite + FTS5 persistent memory and conversation turn store."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Any

CATEGORIES = ("preferences", "project", "study", "decisions", "history", "tasks")
_CATEGORY_ALIASES = {"projects": "project", "goals": "tasks", "personal": "preferences"}
_TOKEN_RE = re.compile(r"[\w]+", flags=re.UNICODE)
_SELECT_COLS = "id, category, content, source, created_at"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    created_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    category, content, content='memories', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, category, content)
    VALUES (new.id, new.category, new.content);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, category, content)
    VALUES ('delete', old.id, old.category, old.content);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, category, content)
    VALUES ('delete', old.id, old.category, old.content);
    INSERT INTO memories_fts(rowid, category, content)
    VALUES (new.id, new.category, new.content);
END;
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    due_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reminders_status_due ON reminders(status, due_at);
CREATE TABLE IF NOT EXISTS place_habits (
    time_slot TEXT NOT NULL,
    place_id TEXT NOT NULL,
    anchor_id TEXT NOT NULL,
    visits INTEGER NOT NULL DEFAULT 1,
    last_visited TEXT NOT NULL,
    PRIMARY KEY (time_slot, place_id, anchor_id)
);
CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL UNIQUE,
    summary TEXT NOT NULL,
    mood TEXT NOT NULL DEFAULT '',
    topics TEXT NOT NULL DEFAULT '',
    last_message_id INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
    summary, mood, topics, content='episodes', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS episodes_ai AFTER INSERT ON episodes BEGIN
    INSERT INTO episodes_fts(rowid, summary, mood, topics)
    VALUES (new.id, new.summary, new.mood, new.topics);
END;
CREATE TRIGGER IF NOT EXISTS episodes_ad AFTER DELETE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, summary, mood, topics)
    VALUES ('delete', old.id, old.summary, old.mood, old.topics);
END;
CREATE TRIGGER IF NOT EXISTS episodes_au AFTER UPDATE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, summary, mood, topics)
    VALUES ('delete', old.id, old.summary, old.mood, old.topics);
    INSERT INTO episodes_fts(rowid, summary, mood, topics)
    VALUES (new.id, new.summary, new.mood, new.topics);
END;
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_key TEXT NOT NULL,
    when_tags TEXT NOT NULL DEFAULT '',
    lesson TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.7,
    status TEXT NOT NULL DEFAULT 'active',
    superseded_by INTEGER NULL,
    source_session_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lessons_topic_status ON lessons(topic_key, status);
CREATE VIRTUAL TABLE IF NOT EXISTS lessons_fts USING fts5(
    topic_key, when_tags, lesson, content='lessons', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS lessons_ai AFTER INSERT ON lessons BEGIN
    INSERT INTO lessons_fts(rowid, topic_key, when_tags, lesson)
    VALUES (new.id, new.topic_key, new.when_tags, new.lesson);
END;
CREATE TRIGGER IF NOT EXISTS lessons_ad AFTER DELETE ON lessons BEGIN
    INSERT INTO lessons_fts(lessons_fts, rowid, topic_key, when_tags, lesson)
    VALUES ('delete', old.id, old.topic_key, old.when_tags, old.lesson);
END;
CREATE TRIGGER IF NOT EXISTS lessons_au AFTER UPDATE ON lessons BEGIN
    INSERT INTO lessons_fts(lessons_fts, rowid, topic_key, when_tags, lesson)
    VALUES ('delete', old.id, old.topic_key, old.when_tags, old.lesson);
    INSERT INTO lessons_fts(rowid, topic_key, when_tags, lesson)
    VALUES (new.id, new.topic_key, new.when_tags, new.lesson);
END;
CREATE TABLE IF NOT EXISTS voice_fillers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id TEXT NOT NULL DEFAULT 'aria',
    lang TEXT NOT NULL,
    mood TEXT NOT NULL DEFAULT 'thinking',
    length_tier TEXT NOT NULL DEFAULT 'short',
    text TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'seed',
    status TEXT NOT NULL DEFAULT 'active',
    uses INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_voice_fillers_lookup ON voice_fillers(entity_id, lang, status);
CREATE TABLE IF NOT EXISTS filler_telemetry (
    bucket TEXT PRIMARY KEY,
    ema_latency_ms REAL NOT NULL,
    avg_gap_ms REAL NOT NULL DEFAULT 0,
    avg_overrun_ms REAL NOT NULL DEFAULT 0,
    samples INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS style_exemplars (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id TEXT NOT NULL DEFAULT 'aria',
    lang TEXT NOT NULL DEFAULT 'hinglish',
    vibe TEXT NOT NULL DEFAULT '',
    user_text TEXT NOT NULL,
    assistant_reply TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'upvote',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_style_exemplars_lookup ON style_exemplars(entity_id, lang, id);
CREATE VIRTUAL TABLE IF NOT EXISTS style_exemplars_fts USING fts5(
    user_text, assistant_reply, content='style_exemplars', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS style_exemplars_ai AFTER INSERT ON style_exemplars BEGIN
    INSERT INTO style_exemplars_fts(rowid, user_text, assistant_reply)
    VALUES (new.id, new.user_text, new.assistant_reply);
END;
CREATE TRIGGER IF NOT EXISTS style_exemplars_ad AFTER DELETE ON style_exemplars BEGIN
    INSERT INTO style_exemplars_fts(style_exemplars_fts, rowid, user_text, assistant_reply)
    VALUES ('delete', old.id, old.user_text, old.assistant_reply);
END;
CREATE TRIGGER IF NOT EXISTS style_exemplars_au AFTER UPDATE ON style_exemplars BEGIN
    INSERT INTO style_exemplars_fts(style_exemplars_fts, rowid, user_text, assistant_reply)
    VALUES ('delete', old.id, old.user_text, old.assistant_reply);
    INSERT INTO style_exemplars_fts(rowid, user_text, assistant_reply)
    VALUES (new.id, new.user_text, new.assistant_reply);
END;
"""

_VALID_FILLER_LANGS = frozenset({"hinglish", "en"})
_VALID_FILLER_MOODS = frozenset({"thinking", "calm", "playful"})
_VALID_FILLER_TIERS = frozenset({"short", "long", "bridge"})
_ARIA_SEED_FILLERS: tuple[tuple[str, str, str, str], ...] = (
    # short (~0.7-1.2s)
    ("hinglish", "calm", "short", "Hmm..."),
    ("hinglish", "thinking", "short", "Ek second..."),
    ("hinglish", "calm", "short", "Achha, suno..."),
    ("en", "thinking", "short", "One sec..."),
    ("en", "thinking", "short", "Hmm, let's see..."),
    # long (~1.8-3.0s)
    ("hinglish", "thinking", "long", "Ruko, sochne do... isko sahi se dekhti hoon..."),
    ("hinglish", "thinking", "long", "Hmm, mujhe lagta hai ki... ek second, poora check karti hoon..."),
    ("hinglish", "playful", "long", "Ready... 1, 2, 3... thoda soch ke best answer deti hoon..."),
    ("en", "thinking", "long", "Hold on, let me think through this properly..."),
    ("en", "thinking", "long", "Give me a second, checking all the details..."),
    # bridge (~1.5-2.2s, played only if main reply still isn't ready after Stage-1)
    ("hinglish", "thinking", "bridge", "Bas ek second aur, final check kar rahi hoon..."),
    ("hinglish", "calm", "bridge", "Thoda tricky hai, abhi batati hoon..."),
    ("en", "thinking", "bridge", "Almost there, just wrapping it up..."),
    # legacy starter fillers kept for continuity
    ("hinglish", "thinking", "short", "Ruko, sochne do..."),
    ("hinglish", "thinking", "long", "Hmm, mujhe lagta hai ki..."),
    ("hinglish", "thinking", "short", "Ek second, dekhti hoon..."),
    ("hinglish", "thinking", "long", "Toh main batati hoon tumko..."),
    ("hinglish", "playful", "short", "Ready... 1, 2, 3... boom!"),
    ("hinglish", "playful", "long", "Arre ruko, mast idea aaya..."),
    ("en", "thinking", "short", "Hold on, let me think..."),
    ("en", "playful", "short", "Ready... 1, 2, 3... boom!"),
    ("en", "playful", "short", "Ooh, I've got this..."),
)

_TRIVIAL_QUERIES = frozenset({
    "hi", "hii", "hiii", "hello", "hey", "heya", "yo", "sup",
    "ok", "okay", "k", "kk", "yes", "no", "yep", "nope",
    "thanks", "thank you", "thx", "ty", "bye", "namaste", "hmm", "hm",
})
_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "am", "was", "were", "be", "to", "of", "in",
    "on", "at", "for", "and", "or", "but", "it", "this", "that", "me", "my", "i",
    "you", "your", "do", "does", "did", "can", "hai", "ho", "ka", "ki", "ke",
})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_utc(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_category(category: str) -> str:
    normalized = category.strip().lower()
    normalized = _CATEGORY_ALIASES.get(normalized, normalized)
    if normalized not in CATEGORIES:
        raise ValueError(f"Invalid category {category!r}; expected one of: {', '.join(CATEGORIES)}")
    return normalized


class MemoryStore:
    """Local-first SQLite store with FTS5 search for memories and turns."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._conn: sqlite3.Connection | None = None
        self.init_db()

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("MemoryStore connection is closed.")
        return self._conn

    def init_db(self) -> None:
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self._conn is None:
            self._conn = sqlite3.connect(str(self.db_path), timeout=5.0)
            self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA_SQL)
        # Non-destructive Milestone 9F entity_id migration (memories remain shared).
        for tbl in ("chat_messages", "episodes", "lessons", "place_habits"):
            cols = {str(r["name"]) for r in self._conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "entity_id" not in cols:
                try:
                    self._conn.execute(f"ALTER TABLE {tbl} ADD COLUMN entity_id TEXT NOT NULL DEFAULT 'aria'")
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower():
                        raise
        vf_cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(voice_fillers)").fetchall()}
        if "length_tier" not in vf_cols:
            try:
                self._conn.execute("ALTER TABLE voice_fillers ADD COLUMN length_tier TEXT NOT NULL DEFAULT 'short'")
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise
        self._seed_voice_fillers()
        self._conn.commit()

    @staticmethod
    def _norm_filler_text(text: str) -> str:
        return re.sub(r"\s+", " ", str(text or "").strip()).lower()

    def _seed_voice_fillers(self) -> None:
        conn = self._require_conn()
        existing = {
            (str(r["entity_id"]).lower(), str(r["lang"]).lower(), self._norm_filler_text(r["text"]))
            for r in conn.execute("SELECT entity_id, lang, text FROM voice_fillers").fetchall()
        }
        now = _utc_now()
        to_add = [
            ("aria", lang, mood, tier, text, "seed", "active", 0, now)
            for lang, mood, tier, text in _ARIA_SEED_FILLERS
            if ("aria", lang, self._norm_filler_text(text)) not in existing
        ]
        if to_add:
            conn.executemany(
                "INSERT INTO voice_fillers (entity_id, lang, mood, length_tier, text, source, status, uses, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                to_add,
            )

    def get_filler(self, filler_id: int) -> dict[str, Any] | None:
        row = self._require_conn().execute(
            "SELECT id, entity_id, lang, mood, length_tier, text, source, status, uses, created_at "
            "FROM voice_fillers WHERE id = ?",
            (int(filler_id),),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_fillers(
        self,
        entity_id: str | None = None,
        lang: str | None = None,
        status: str = "active",
        limit: int = 100,
        length_tier: str | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        clauses, params = [], []
        if status and status != "all":
            clauses.append("status = ?"); params.append(status)
        if entity_id:
            clauses.append("entity_id = ?"); params.append(str(entity_id).strip().lower())
        if lang:
            clauses.append("lang = ?"); params.append(str(lang).strip().lower())
        if length_tier:
            clauses.append("length_tier = ?"); params.append(str(length_tier).strip().lower())
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        params.append(int(limit))
        rows = self._require_conn().execute(
            "SELECT id, entity_id, lang, mood, length_tier, text, source, status, uses, created_at "
            f"FROM voice_fillers {where}ORDER BY id ASC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]

    def add_filler(
        self, entity_id: str, lang: str, mood: str, text: str, source: str = "learned", length_tier: str = "short"
    ) -> dict[str, Any] | None:
        eid = str(entity_id or "aria").strip().lower() or "aria"
        nl = str(lang or "").strip().lower()
        nm = str(mood or "thinking").strip().lower()
        nt = str(length_tier or "short").strip().lower()
        if nt not in _VALID_FILLER_TIERS:
            nt = "short"
        clean_text = " ".join(str(text or "").split()).strip()
        if nl not in _VALID_FILLER_LANGS or nm not in _VALID_FILLER_MOODS or not clean_text:
            return None
        norm = self._norm_filler_text(clean_text)
        src = "seed" if source == "seed" else "learned"
        conn = self._require_conn()
        rows = conn.execute(
            "SELECT id, text, status FROM voice_fillers WHERE entity_id = ? AND lang = ?",
            (eid, nl),
        ).fetchall()
        for r in rows:
            if self._norm_filler_text(r["text"]) == norm:
                if str(r["status"]) == "deleted":
                    return None
                return self.get_filler(int(r["id"]))
        with conn:
            cur = conn.execute(
                "INSERT INTO voice_fillers (entity_id, lang, mood, length_tier, text, source, status, uses, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'active', 0, ?)",
                (eid, nl, nm, nt, clean_text, src, _utc_now()),
            )
        return self.get_filler(int(cur.lastrowid or 0))

    def increment_filler_uses(self, filler_id: int) -> None:
        conn = self._require_conn()
        with conn:
            conn.execute("UPDATE voice_fillers SET uses = uses + 1 WHERE id = ?", (int(filler_id),))

    def delete_filler(self, filler_id: int) -> bool:
        conn = self._require_conn()
        with conn:
            cur = conn.execute(
                "UPDATE voice_fillers SET status = 'deleted' WHERE id = ? AND status != 'deleted'",
                (int(filler_id),),
            )
        return cur.rowcount > 0

    def get_filler_telemetry(self, bucket: str) -> dict[str, Any] | None:
        key = str(bucket or "").strip().lower()
        if not key:
            return None
        row = self._require_conn().execute(
            "SELECT bucket, ema_latency_ms, avg_gap_ms, avg_overrun_ms, samples, updated_at "
            "FROM filler_telemetry WHERE bucket = ?",
            (key,),
        ).fetchone()
        return dict(row) if row is not None else None

    def upsert_filler_telemetry(
        self, bucket: str, ema_latency_ms: float, avg_gap_ms: float, avg_overrun_ms: float, samples: int
    ) -> dict[str, Any]:
        key = str(bucket or "").strip().lower()
        now = _utc_now()
        conn = self._require_conn()
        with conn:
            conn.execute(
                "INSERT INTO filler_telemetry (bucket, ema_latency_ms, avg_gap_ms, avg_overrun_ms, samples, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(bucket) DO UPDATE SET "
                "ema_latency_ms=excluded.ema_latency_ms, avg_gap_ms=excluded.avg_gap_ms, "
                "avg_overrun_ms=excluded.avg_overrun_ms, samples=excluded.samples, updated_at=excluded.updated_at",
                (key, float(ema_latency_ms), float(avg_gap_ms), float(avg_overrun_ms), int(samples), now),
            )
        return self.get_filler_telemetry(key) or {}

    def add_memory(self, category: str, content: str, source: str = "user") -> dict[str, Any]:
        conn = self._require_conn()
        norm_category = _validate_category(category)
        clean_content = content.strip()
        if not clean_content:
            raise ValueError("Memory content must not be empty.")
        clean_source = source.strip() or "user"
        created_at = _utc_now()
        cur = conn.execute(
            "INSERT INTO memories (category, content, source, created_at) VALUES (?, ?, ?, ?)",
            (norm_category, clean_content, clean_source, created_at),
        )
        conn.commit()
        return {
            "id": int(cur.lastrowid or 0),
            "category": norm_category,
            "content": clean_content,
            "source": clean_source,
            "created_at": created_at,
        }

    def get_memory(self, memory_id: int) -> dict[str, Any] | None:
        row = self._require_conn().execute(
            f"SELECT {_SELECT_COLS} FROM memories WHERE id = ?", (memory_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def list_memories(self, category: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._require_conn()
        norm_category = _validate_category(category) if category is not None else None
        if limit <= 0:
            return []
        where, params = ("WHERE category = ? ", (norm_category, limit)) if norm_category else ("", (limit,))
        rows = conn.execute(f"SELECT {_SELECT_COLS} FROM memories {where}ORDER BY id DESC LIMIT ?", params).fetchall()
        return [dict(r) for r in rows]

    def search_memories(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        conn = self._require_conn()
        tokens = _TOKEN_RE.findall(query) if limit > 0 else []
        if not tokens:
            return []
        fts_query = " OR ".join(f'"{tok}"' for tok in tokens)
        rows = conn.execute(
            "SELECT m.id, m.category, m.content, m.source, m.created_at FROM memories_fts "
            "JOIN memories m ON m.id = memories_fts.rowid WHERE memories_fts MATCH ? "
            "ORDER BY bm25(memories_fts), m.id DESC LIMIT ?",
            (fts_query, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_memory(self, memory_id: int) -> bool:
        conn = self._require_conn()
        cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        conn.commit()
        return cur.rowcount > 0

    def has_memory_verbatim(self, content: str) -> bool:
        norm = re.sub(r"\s+", " ", content.strip()).lower().rstrip(".,;!")
        if not norm:
            return False
        rows = self._require_conn().execute("SELECT content FROM memories").fetchall()
        return any(
            re.sub(r"\s+", " ", str(r["content"]).strip()).lower().rstrip(".,;!") == norm
            for r in rows
        )

    @staticmethod
    def new_session_id() -> str:
        return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"

    def latest_session_id(self) -> str | None:
        row = self._require_conn().execute(
            "SELECT session_id FROM chat_messages ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return str(row["session_id"]) if row is not None else None

    def add_chat_message(self, session_id: str, role: str, content: str, entity_id: str = "aria") -> int:
        sid = session_id.strip()
        if not sid:
            raise ValueError("session_id must not be empty.")
        eid = str(entity_id or "aria").strip().lower() or "aria"
        conn = self._require_conn()
        cur = conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, created_at, entity_id) VALUES (?, ?, ?, ?, ?)",
            (sid, role, content, _utc_now(), eid),
        )
        conn.commit()
        return int(cur.lastrowid or 0)

    def recent_chat_messages(self, session_id: str | None = None, limit: int = 24) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        sid = session_id.strip() if session_id else (self.latest_session_id() or "")
        if not sid:
            return []
        rows = self._require_conn().execute(
            "SELECT id, session_id, role, content, created_at, entity_id FROM ("
            "SELECT id, session_id, role, content, created_at, entity_id FROM chat_messages "
            "WHERE session_id = ? ORDER BY id DESC LIMIT ?"
            ") ORDER BY id ASC",
            (sid, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def clear_session(self, session_id: str) -> int:
        conn = self._require_conn()
        cur = conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
        conn.commit()
        return cur.rowcount

    def add_reminder(self, label: str, due_at: str) -> dict[str, Any]:
        clean_label = label.strip()
        if not clean_label:
            raise ValueError("Reminder label must not be empty.")
        due_iso = _parse_iso_utc(due_at).isoformat()
        created_at = _utc_now()
        conn = self._require_conn()
        cur = conn.execute(
            "INSERT INTO reminders (label, due_at, status, created_at) VALUES (?, ?, 'pending', ?)",
            (clean_label, due_iso, created_at),
        )
        conn.commit()
        return {
            "id": int(cur.lastrowid or 0),
            "label": clean_label,
            "due_at": due_iso,
            "status": "pending",
            "created_at": created_at,
        }

    def list_reminders(self, include_done: bool = False) -> list[dict[str, Any]]:
        conn = self._require_conn()
        where = "" if include_done else "WHERE status = 'pending' "
        rows = conn.execute(
            f"SELECT id, label, due_at, status, created_at FROM reminders {where}ORDER BY due_at ASC, id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def cancel_reminder(self, reminder_id: int) -> bool:
        conn = self._require_conn()
        cur = conn.execute(
            "UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
            (reminder_id,),
        )
        conn.commit()
        return cur.rowcount > 0

    def pop_due_reminders(self, now_iso: str) -> list[dict[str, Any]]:
        now_dt = _parse_iso_utc(now_iso)
        conn = self._require_conn()
        rows = conn.execute(
            "SELECT id, label, due_at, status, created_at FROM reminders "
            "WHERE status = 'pending' ORDER BY due_at ASC, id ASC"
        ).fetchall()
        due: list[dict[str, Any]] = []
        for r in rows:
            if _parse_iso_utc(str(r["due_at"])) <= now_dt:
                item = dict(r)
                item["status"] = "fired"
                due.append(item)
        if due:
            ids = [(d["id"],) for d in due]
            conn.executemany("UPDATE reminders SET status = 'fired' WHERE id = ?", ids)
            conn.commit()
        return due

    def get_episode(self, session_id: str) -> dict[str, Any] | None:
        row = self._require_conn().execute(
            "SELECT id, session_id, summary, mood, topics, last_message_id, created_at, entity_id "
            "FROM episodes WHERE session_id = ?",
            (session_id.strip(),),
        ).fetchone()
        return dict(row) if row is not None else None

    def upsert_episode(
        self, session_id: str, summary: str, mood: str, topics: str | list[str], last_message_id: int, entity_id: str = "aria"
    ) -> dict[str, Any]:
        sid = session_id.strip()
        clean_sum = " ".join(str(summary or "").split())
        if not sid or not clean_sum:
            raise ValueError("session_id and summary must not be empty.")
        clean_mood = " ".join(str(mood or "").split())
        clean_topics = ", ".join(str(t).strip() for t in topics if str(t).strip()) if isinstance(topics, list) else str(topics or "").strip()
        eid = str(entity_id or "aria").strip().lower() or "aria"
        created_at = _utc_now()
        conn = self._require_conn()
        with conn:
            conn.execute(
                "INSERT INTO episodes (session_id, summary, mood, topics, last_message_id, created_at, entity_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "summary=excluded.summary, mood=excluded.mood, topics=excluded.topics, "
                "last_message_id=excluded.last_message_id, created_at=excluded.created_at, entity_id=excluded.entity_id",
                (sid, clean_sum, clean_mood, clean_topics, int(last_message_id), created_at, eid),
            )
        ep = self.get_episode(sid)
        assert ep is not None
        return ep

    def recent_episodes(self, limit: int = 5, entity_id: str | None = None) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        if entity_id:
            eid = entity_id.strip().lower()
            rows = self._require_conn().execute(
                "SELECT id, session_id, summary, mood, topics, last_message_id, created_at, entity_id "
                "FROM episodes WHERE entity_id = ? ORDER BY id DESC LIMIT ?",
                (eid, limit),
            ).fetchall()
        else:
            rows = self._require_conn().execute(
                "SELECT id, session_id, summary, mood, topics, last_message_id, created_at, entity_id "
                "FROM episodes ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def search_cross_agent_episode(self, query_text: str, exclude_entity_id: str, limit: int = 1) -> dict[str, Any] | None:
        if limit <= 0:
            return None
        excl = str(exclude_entity_id or "aria").strip().lower()
        cleaned = re.sub(r"\s+", " ", str(query_text or "").strip()).lower().rstrip("!.?,")
        if not cleaned or cleaned in _TRIVIAL_QUERIES:
            return None
        tokens = [t for t in _TOKEN_RE.findall(cleaned) if len(t) >= 2 and t not in _STOPWORDS and t not in _TRIVIAL_QUERIES]
        conn = self._require_conn()
        if sum(len(t) for t in tokens) >= 3:
            fts_q = " OR ".join(f'"{t}"' for t in dict.fromkeys(tokens))
            row = conn.execute(
                "SELECT e.id, e.session_id, e.summary, e.mood, e.topics, e.last_message_id, e.created_at, e.entity_id "
                "FROM episodes_fts JOIN episodes e ON e.id = episodes_fts.rowid "
                "WHERE episodes_fts MATCH ? AND e.entity_id != ? "
                "ORDER BY bm25(episodes_fts), e.id DESC LIMIT 1",
                (fts_q, excl),
            ).fetchone()
            if row is not None:
                return dict(row)
        if any(kw in cleaned for kw in ("earlier", "before", "worked on", "recent", "mood", "help", "paladin", "aria", "mochi")):
            row = conn.execute(
                "SELECT id, session_id, summary, mood, topics, last_message_id, created_at, entity_id "
                "FROM episodes WHERE entity_id != ? ORDER BY id DESC LIMIT 1",
                (excl,),
            ).fetchone()
            return dict(row) if row is not None else None
        return None

    @staticmethod
    def _norm_topic(topic_key: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", str(topic_key or "").strip().lower()).strip("_")

    @staticmethod
    def _norm_lesson_text(text: str) -> str:
        return re.sub(r"\s+", " ", str(text or "").strip()).lower().rstrip(".,;!")

    def get_lesson(self, lesson_id: int) -> dict[str, Any] | None:
        row = self._require_conn().execute(
            "SELECT id, topic_key, when_tags, lesson, confidence, status, superseded_by, "
            "source_session_id, created_at, updated_at, entity_id FROM lessons WHERE id = ?",
            (lesson_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def upsert_lesson(
        self, topic_key: str, when_tags: str, lesson: str, confidence: float, source_session_id: str = "", entity_id: str = "aria"
    ) -> dict[str, Any] | None:
        norm_topic = self._norm_topic(topic_key)
        clean_lesson = " ".join(str(lesson or "").split())
        if not norm_topic or not clean_lesson:
            return None
        norm_text = self._norm_lesson_text(clean_lesson)
        clean_tags = " ".join(str(when_tags or "").split())
        conf = max(0.0, min(1.0, float(confidence)))
        eid = str(entity_id or "aria").strip().lower() or "aria"
        now = _utc_now()
        conn = self._require_conn()
        with conn:
            deleted = conn.execute(
                "SELECT topic_key, lesson FROM lessons WHERE status = 'deleted' AND entity_id = ?", (eid,)
            ).fetchall()
            for r in deleted:
                if r["topic_key"] == norm_topic or self._norm_lesson_text(r["lesson"]) == norm_text:
                    return None
            active_rows = conn.execute(
                "SELECT id, lesson FROM lessons WHERE topic_key = ? AND status = 'active' AND entity_id = ? ORDER BY id DESC",
                (norm_topic, eid),
            ).fetchall()
            for r in active_rows:
                if self._norm_lesson_text(r["lesson"]) == norm_text:
                    return self.get_lesson(int(r["id"]))
            cur = conn.execute(
                "INSERT INTO lessons (topic_key, when_tags, lesson, confidence, status, superseded_by, "
                "source_session_id, created_at, updated_at, entity_id) VALUES (?, ?, ?, ?, 'active', NULL, ?, ?, ?, ?)",
                (norm_topic, clean_tags, clean_lesson, conf, source_session_id.strip(), now, now, eid),
            )
            new_id = int(cur.lastrowid or 0)
            if active_rows:
                old_ids = [(new_id, now, int(r["id"])) for r in active_rows]
                conn.executemany(
                    "UPDATE lessons SET status = 'superseded', superseded_by = ?, updated_at = ? WHERE id = ?",
                    old_ids,
                )
        return self.get_lesson(new_id)

    def list_lessons(self, status: str = "active", limit: int = 30, entity_id: str | None = None) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        clauses, params = [], []
        if status and status != "all":
            clauses.append("status = ?"); params.append(status)
        if entity_id:
            clauses.append("entity_id = ?"); params.append(entity_id.strip().lower())
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        params.append(limit)
        rows = self._require_conn().execute(
            "SELECT id, topic_key, when_tags, lesson, confidence, status, superseded_by, "
            f"source_session_id, created_at, updated_at, entity_id FROM lessons {where}ORDER BY id DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_lesson(self, lesson_id: int) -> bool:
        conn = self._require_conn()
        with conn:
            cur = conn.execute(
                "UPDATE lessons SET status = 'deleted', updated_at = ? WHERE id = ? AND status != 'deleted'",
                (_utc_now(), lesson_id),
            )
        return cur.rowcount > 0

    def search_relevant_lessons(self, query_text: str, limit: int = 3, entity_id: str | None = None) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        cleaned = re.sub(r"\s+", " ", str(query_text or "").strip()).lower().rstrip("!.?,")
        if not cleaned or cleaned in _TRIVIAL_QUERIES:
            return []
        tokens = [
            tok for tok in _TOKEN_RE.findall(cleaned)
            if len(tok) >= 2 and tok not in _STOPWORDS and tok not in _TRIVIAL_QUERIES
        ]
        if sum(len(t) for t in tokens) < 3:
            return []
        fts_query = " OR ".join(f'"{tok}"' for tok in dict.fromkeys(tokens))
        conn = self._require_conn()
        if entity_id:
            rows = conn.execute(
                "SELECT l.id, l.topic_key, l.when_tags, l.lesson, l.confidence, l.status, "
                "l.superseded_by, l.source_session_id, l.created_at, l.updated_at, l.entity_id, "
                "bm25(lessons_fts) AS rank "
                "FROM lessons_fts JOIN lessons l ON l.id = lessons_fts.rowid "
                "WHERE lessons_fts MATCH ? AND l.status = 'active' AND l.entity_id = ? "
                "LIMIT ?",
                (fts_query, entity_id.strip().lower(), max(limit * 4, 12)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT l.id, l.topic_key, l.when_tags, l.lesson, l.confidence, l.status, "
                "l.superseded_by, l.source_session_id, l.created_at, l.updated_at, l.entity_id, "
                "bm25(lessons_fts) AS rank "
                "FROM lessons_fts JOIN lessons l ON l.id = lessons_fts.rowid "
                "WHERE lessons_fts MATCH ? AND l.status = 'active' "
                "LIMIT ?",
                (fts_query, max(limit * 4, 12)),
            ).fetchall()
        now_dt = datetime.now(timezone.utc)
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            item = dict(r)
            bm_score = max(0.0, -float(item.pop("rank", 0.0)))
            conf = max(0.0, min(1.0, float(item.get("confidence") or 0.0)))
            try:
                age_days = max(0.0, (now_dt - _parse_iso_utc(str(item["updated_at"]))).total_seconds() / 86400.0)
            except ValueError:
                age_days = 0.0
            recency = 1.0 / (1.0 + age_days / 30.0)
            score = (bm_score + 0.1) * recency * (0.6 + 0.4 * conf)
            scored.append((score, item))
        scored.sort(key=lambda pair: (pair[0], pair[1]["id"]), reverse=True)
        return [item for _s, item in scored[:limit]]

    def add_turn(self, role: str, content: str) -> int:
        conn = self._require_conn()
        cur = conn.execute(
            "INSERT INTO turns (role, content, created_at) VALUES (?, ?, ?)", (role, content, _utc_now())
        )
        conn.commit()
        return int(cur.lastrowid or 0)

    def recent_turns(self, limit: int = 6) -> list[dict[str, str]]:
        conn = self._require_conn()
        if limit <= 0:
            return []
        rows = conn.execute(
            "SELECT role, content FROM (SELECT id, role, content FROM turns ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
            (limit,),
        ).fetchall()
        return [{"role": str(r["role"]), "content": str(r["content"])} for r in rows]

    def record_place_visit(self, time_slot: str, place_id: str, anchor_id: str, entity_id: str = "aria") -> None:
        slot = str(time_slot or "").strip().lower()
        pid = str(place_id or "").strip().lower()
        aid = str(anchor_id or "").strip().lower()
        eid = str(entity_id or "aria").strip().lower() or "aria"
        if not slot or not pid or not aid:
            return
        now = _utc_now()
        conn = self._require_conn()
        with conn:
            conn.execute(
                "INSERT INTO place_habits (time_slot, place_id, anchor_id, visits, last_visited, entity_id) "
                "VALUES (?, ?, ?, 1, ?, ?) "
                "ON CONFLICT(time_slot, place_id, anchor_id) DO UPDATE SET "
                "visits = visits + 1, last_visited = excluded.last_visited, entity_id = excluded.entity_id",
                (slot, pid, aid, now, eid),
            )

    def preferred_place_for_slot(
        self, time_slot: str, available_places: dict[str, dict[str, Any]] | list[dict[str, Any]] | set[str]
    ) -> tuple[str, str] | None:
        slot = str(time_slot or "").strip().lower()
        if not slot or not available_places:
            return None
        if isinstance(available_places, dict):
            valid_map = {k: {a["id"] for a in v.get("anchors", []) if isinstance(a, dict) and a.get("id")} for k, v in available_places.items()}
        elif isinstance(available_places, list):
            valid_map = {p["id"]: {a["id"] for a in p.get("anchors", []) if isinstance(a, dict) and a.get("id")} for p in available_places if isinstance(p, dict) and p.get("id")}
        else:
            valid_map = {str(p): set() for p in available_places}
        rows = self._require_conn().execute(
            "SELECT place_id, anchor_id, visits, last_visited FROM place_habits "
            "WHERE time_slot = ? AND visits >= 2",
            (slot,),
        ).fetchall()
        if not rows:
            return None
        now_dt = datetime.now(timezone.utc)
        best: tuple[float, str, str] | None = None
        for r in rows:
            pid, aid, visits = str(r["place_id"]), str(r["anchor_id"]), int(r["visits"])
            if pid not in valid_map:
                continue
            allowed_anchors = valid_map[pid]
            if allowed_anchors and aid not in allowed_anchors:
                continue
            try:
                age_days = max(0.0, (now_dt - _parse_iso_utc(str(r["last_visited"]))).total_seconds() / 86400.0)
            except ValueError:
                age_days = 0.0
            score = visits * (1.0 / (1.0 + age_days * 0.05))
            if best is None or score > best[0]:
                best = (score, pid, aid)
        return (best[1], best[2]) if best is not None else None

    def add_style_exemplar(
        self,
        entity_id: str,
        user_text: str,
        assistant_reply: str,
        lang: str = "hinglish",
        vibe: str = "",
        source: str = "upvote",
    ) -> dict[str, Any]:
        eid = str(entity_id or "aria").strip().lower() or "aria"
        u_txt = str(user_text or "").strip()
        a_txt = str(assistant_reply or "").strip()
        if not u_txt or not a_txt:
            raise ValueError("user_text and assistant_reply are required.")
        norm_lang = str(lang or "hinglish").strip().lower()
        if norm_lang not in {"en", "hinglish"}:
            norm_lang = "hinglish"
        norm_src = str(source or "upvote").strip().lower()
        if norm_src not in {"upvote", "edit"}:
            norm_src = "upvote"
        norm_vibe = str(vibe or "").strip().lower()[:40]
        now = _utc_now()
        conn = self._require_conn()
        with conn:
            cur = conn.execute(
                "INSERT INTO style_exemplars (entity_id, lang, vibe, user_text, assistant_reply, source, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (eid, norm_lang, norm_vibe, u_txt, a_txt, norm_src, now),
            )
            row_id = int(cur.lastrowid or 0)
        return {
            "id": row_id,
            "entity_id": eid,
            "lang": norm_lang,
            "vibe": norm_vibe,
            "user_text": u_txt,
            "assistant_reply": a_txt,
            "source": norm_src,
            "created_at": now,
        }

    def list_style_exemplars(self, entity_id: str = "aria", limit: int = 50) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        eid = str(entity_id or "aria").strip().lower() or "aria"
        rows = self._require_conn().execute(
            "SELECT id, entity_id, lang, vibe, user_text, assistant_reply, source, created_at "
            "FROM style_exemplars WHERE entity_id = ? ORDER BY id DESC LIMIT ?",
            (eid, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_style_exemplar(self, exemplar_id: int) -> bool:
        conn = self._require_conn()
        with conn:
            cur = conn.execute("DELETE FROM style_exemplars WHERE id = ?", (int(exemplar_id),))
        return cur.rowcount > 0

    def search_style_exemplars(
        self,
        query_text: str,
        entity_id: str = "aria",
        lang: str | None = None,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        eid = str(entity_id or "aria").strip().lower() or "aria"
        norm_lang = str(lang or "").strip().lower() if lang else None
        if norm_lang not in {None, "en", "hinglish"}:
            norm_lang = None
        cleaned = re.sub(r"\s+", " ", str(query_text or "").strip()).lower().rstrip("!.?,")
        tokens = [tok for tok in _TOKEN_RE.findall(cleaned) if len(tok) >= 2 and tok not in _STOPWORDS]
        conn = self._require_conn()
        rows: list[sqlite3.Row] = []
        if tokens:
            fts_query = " OR ".join(f'"{tok}"' for tok in dict.fromkeys(tokens))
            if norm_lang:
                rows = conn.execute(
                    "SELECT s.id, s.entity_id, s.lang, s.vibe, s.user_text, s.assistant_reply, s.source, s.created_at, "
                    "bm25(style_exemplars_fts) AS rank "
                    "FROM style_exemplars_fts JOIN style_exemplars s ON s.id = style_exemplars_fts.rowid "
                    "WHERE style_exemplars_fts MATCH ? AND s.entity_id = ? AND s.lang = ? "
                    "ORDER BY rank ASC, s.id DESC LIMIT ?",
                    (fts_query, eid, norm_lang, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT s.id, s.entity_id, s.lang, s.vibe, s.user_text, s.assistant_reply, s.source, s.created_at, "
                    "bm25(style_exemplars_fts) AS rank "
                    "FROM style_exemplars_fts JOIN style_exemplars s ON s.id = style_exemplars_fts.rowid "
                    "WHERE style_exemplars_fts MATCH ? AND s.entity_id = ? "
                    "ORDER BY rank ASC, s.id DESC LIMIT ?",
                    (fts_query, eid, limit),
                ).fetchall()
        if rows:
            out: list[dict[str, Any]] = []
            for r in rows:
                item = dict(r)
                item.pop("rank", None)
                out.append(item)
            return out
        # Fallback: up to 2 most recent exemplars for (entity_id, lang) so even 2-3 edits immediately shape tone.
        fb_limit = min(2, limit)
        if norm_lang:
            fb_rows = conn.execute(
                "SELECT id, entity_id, lang, vibe, user_text, assistant_reply, source, created_at "
                "FROM style_exemplars WHERE entity_id = ? AND lang = ? ORDER BY id DESC LIMIT ?",
                (eid, norm_lang, fb_limit),
            ).fetchall()
        else:
            fb_rows = conn.execute(
                "SELECT id, entity_id, lang, vibe, user_text, assistant_reply, source, created_at "
                "FROM style_exemplars WHERE entity_id = ? ORDER BY id DESC LIMIT ?",
                (eid, fb_limit),
            ).fetchall()
        return [dict(r) for r in fb_rows]

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
