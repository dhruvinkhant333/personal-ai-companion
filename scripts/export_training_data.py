"""Export Aria's saved style exemplars and recent positive turns to ChatML JSONL."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = REPO_ROOT / "data" / "memory.db"
DEFAULT_OUT = REPO_ROOT / "data" / "exports" / "aria_style_train.jsonl"
DEFAULT_SYSTEM = (
    "You are Aria, a sharp, warm, playful friend speaking naturally in English or "
    "polite feminine Roman-script Hinglish."
)


def _chatml_row(user_text: str, assistant_reply: str, *, meta: dict[str, str]) -> dict[str, object]:
    return {
        "messages": [
            {"role": "system", "content": DEFAULT_SYSTEM},
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": assistant_reply},
        ],
        "meta": meta,
    }


def export_jsonl(db_path: Path, out_path: Path, entity_id: str = "aria", history_limit: int = 120) -> int:
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found: {db_path}")
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    rows: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    try:
        tables = {str(r["name"]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "style_exemplars" in tables:
            ex_rows = conn.execute(
                "SELECT lang, vibe, user_text, assistant_reply, source FROM style_exemplars "
                "WHERE entity_id = ? ORDER BY id ASC",
                (entity_id.strip().lower(),),
            ).fetchall()
            for r in ex_rows:
                u, a = str(r["user_text"]).strip(), str(r["assistant_reply"]).strip()
                if not u or not a or (u, a) in seen:
                    continue
                seen.add((u, a))
                rows.append(_chatml_row(u, a, meta={"source": str(r["source"]), "lang": str(r["lang"]), "vibe": str(r["vibe"])}))
        if "chat_messages" in tables and history_limit > 0:
            msg_rows = conn.execute(
                "SELECT session_id, role, content FROM chat_messages "
                "WHERE entity_id = ? ORDER BY id DESC LIMIT ?",
                (entity_id.strip().lower(), history_limit * 2),
            ).fetchall()
            msg_rows.reverse()
            pending_user: tuple[str, str] | None = None
            for r in msg_rows:
                sid, role, txt = str(r["session_id"]), str(r["role"]), str(r["content"]).strip()
                if role == "user":
                    pending_user = (sid, txt)
                elif role == "assistant" and pending_user and pending_user[0] == sid:
                    u = pending_user[1]
                    pending_user = None
                    if u and txt and (u, txt) not in seen and len(txt) >= 12:
                        seen.add((u, txt))
                        rows.append(_chatml_row(u, txt, meta={"source": "history"}))
    finally:
        conn.close()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""), encoding="utf-8")
    return len(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Export Aria style exemplars + history to ChatML JSONL.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--entity", default="aria")
    parser.add_argument("--history-limit", type=int, default=120)
    args = parser.parse_args()
    count = export_jsonl(args.db, args.out, entity_id=args.entity, history_limit=args.history_limit)
    print(f"Exported {count} training pairs to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
