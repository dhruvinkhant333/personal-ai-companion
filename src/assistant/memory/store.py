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
"""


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
            self._conn = sqlite3.connect(str(self.db_path))
            self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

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

    def add_chat_message(self, session_id: str, role: str, content: str) -> int:
        sid = session_id.strip()
        if not sid:
            raise ValueError("session_id must not be empty.")
        conn = self._require_conn()
        cur = conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (sid, role, content, _utc_now()),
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
            "SELECT id, session_id, role, content, created_at FROM ("
            "SELECT id, session_id, role, content, created_at FROM chat_messages "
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

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
