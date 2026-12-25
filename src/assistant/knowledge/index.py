"""Stdlib SQLite FTS5 + AST project knowledge index with strict boundaries."""

from __future__ import annotations

import ast
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from assistant.permissions.registry import is_sensitive_path

_SKIP_DIRS = frozenset({".git", ".venv", "venv", "__pycache__", "node_modules", "models", "data", ".pytest_cache"})
_ALLOWED_EXTS = frozenset({".py", ".md", ".txt"})
_MAX_BYTES = 256 * 1024
_CHUNK_CHARS = 800
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_TOKEN_RE = re.compile(r"[\w]+", flags=re.UNICODE)
_CAMEL_RE_1 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_RE_2 = re.compile(r"([a-z0-9])([A-Z])")
_SCHEMA_VERSION = "2"
_STOPWORDS = frozenset({
    "bhai", "yaar", "mere", "mera", "meri", "mein", "me", "kaise", "kya", "kyu",
    "hota", "hoti", "hai", "hain", "ka", "ki", "ke", "ko", "se", "pe", "par",
    "aur", "ek", "the", "is", "are", "in", "on", "of", "to", "for", "how",
    "does", "do", "my", "this", "that", "what", "why", "where", "project",
    "tell", "explain", "bata", "batao",
})
_KB_FILE_RE = re.compile(r"\b[\w.-]+\.(?:py|js|css|md|html|json|toml|ya?ml)\b", re.IGNORECASE)
_KB_PATH_RE = re.compile(r"(?:^|[\s\"'`(])(?:src|tests|docs|data)/", re.IGNORECASE)
_KB_ROUTE_RE = re.compile(r"/api/[\w/-]+", re.IGNORECASE)
_KB_BACKTICK_RE = re.compile(r"`[^`\n]{2,}`")
_KB_SNAKE_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_KB_CAMEL_RE = re.compile(r"\b(?:[a-z]+[A-Z][A-Za-z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)\b")
_KB_INTENT_RE = re.compile(
    r"\bin (?:this|the|my|our) (?:project|repo|repository|codebase|code)\b"
    r"|\b(?:this|our) (?:project|repo|repository|codebase)\b"
    r"|\bmy (?:repo|repository|codebase)\b"
    r"|\bwhere is\b.{1,50}\b(?:defined|implemented|located|handled|used)\b"
    r"|\bhow does\b.{1,50}\b(?:work in|handle|route)\b"
    r"|\b(?:defined|implemented) in\b"
    r"|\b(?:which|what) file\b"
    r"|\b(?:traceback|stack\s*trace|syntax\s*error|type\s*error|value\s*error|import\s*error|key\s*error|attribute\s*error|name\s*error|error in)\b"
    r"|\b(?:mere|hamare|apne|is)\s+(?:project|repo|codebase|code)\s+(?:mein|me|ka|ki|ke)\b"
    r"|\b(?:kaha|kahan)\s+(?:defined|implemented|likha)\b",
    re.IGNORECASE,
)


def should_query_knowledge(text: str) -> bool:
    """Return True only when text explicitly references the repo, code symbols, or lookup intent."""
    raw = (text or "").strip()
    if len(raw) < 4:
        return False
    return bool(
        _KB_FILE_RE.search(raw)
        or _KB_PATH_RE.search(raw)
        or _KB_ROUTE_RE.search(raw)
        or _KB_BACKTICK_RE.search(raw)
        or _KB_SNAKE_RE.search(raw)
        or _KB_CAMEL_RE.search(raw)
        or _KB_INTENT_RE.search(raw)
    )
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
    "CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, root TEXT NOT NULL, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL);"
    "CREATE TABLE IF NOT EXISTS entries (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL, line_start INTEGER NOT NULL, line_end INTEGER NOT NULL, summary TEXT NOT NULL, search_text TEXT NOT NULL);"
    "CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(path, symbol, kind, summary, search_text, content='entries', content_rowid='id');"
    "CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN INSERT INTO entries_fts(rowid, path, symbol, kind, summary, search_text) VALUES (new.id, new.path, new.symbol, new.kind, new.summary, new.search_text); END;"
    "CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN INSERT INTO entries_fts(entries_fts, rowid, path, symbol, kind, summary, search_text) VALUES ('delete', old.id, old.path, old.symbol, old.kind, old.summary, old.search_text); END;"
    "CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN INSERT INTO entries_fts(entries_fts, rowid, path, symbol, kind, summary, search_text) VALUES ('delete', old.id, old.path, old.symbol, old.kind, old.summary, old.search_text); INSERT INTO entries_fts(rowid, path, symbol, kind, summary, search_text) VALUES (new.id, new.path, new.symbol, new.kind, new.summary, new.search_text); END;"
)

def _split_identifiers(text: str) -> str:
    """Expand snake_case and camelCase identifiers into space-separated words."""
    expanded = _CAMEL_RE_2.sub(r"\1 \2", _CAMEL_RE_1.sub(r"\1 \2", text.replace("_", " ")))
    return " ".join(expanded.split())

def _path_tier(path: str) -> int:
    norm = path.replace("\\", "/").lstrip("./")
    if norm.startswith(("src/", "docs/")):
        return 0
    if norm.startswith("tests/") or Path(norm).name.startswith("test_"):
        return 2
    return 1

def _is_blocked(path: Path) -> bool:
    low = path.name.lower()
    return low == ".env" or low.startswith(".env.") or low.endswith((".pem", ".key")) or "secret" in low or "credential" in low or is_sensitive_path(path)

def _within(path: Path, roots: tuple[Path, ...]) -> Path | None:
    resolved = path.resolve(strict=False)
    return resolved if any(resolved.is_relative_to(r) for r in roots) else None

def _rel(path: Path, root: Path) -> str:
    try: return str(path.relative_to(root))
    except ValueError: return str(path)

def _compact(text: str, limit: int = 180) -> str:
    flat = " ".join(text.split())
    return flat[: limit - 3] + "..." if len(flat) > limit else flat


def _extract_chunks(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    entries, buf, start, size, idx = [], [], 1, 0, 1
    for lineno, line in enumerate(lines, 1):
        buf.append(line)
        size += len(line) + 1
        if size >= _CHUNK_CHARS:
            entries.append({"symbol": f"chunk_{idx}", "kind": "chunk", "line_start": start, "line_end": lineno, "summary": _compact("\n".join(buf), 600)})
            buf, start, size, idx = [], lineno + 1, 0, idx + 1
    if buf:
        entries.append({"symbol": f"chunk_{idx}", "kind": "chunk", "line_start": start, "line_end": len(lines), "summary": _compact("\n".join(buf), 600)})
    return entries


def _extract_md(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    headings = [(i, m.group(2)) for i, ln in enumerate(lines, 1) if (m := _HEADING_RE.match(ln))]
    if not headings:
        return _extract_chunks(text)
    entries: list[dict[str, Any]] = []
    if headings[0][0] > 1 and (pre := "\n".join(lines[: headings[0][0] - 1]).strip()):
        entries.append({"symbol": "preamble", "kind": "section", "line_start": 1, "line_end": headings[0][0] - 1, "summary": _compact(pre, 600)})
    for idx, (lineno, title) in enumerate(headings):
        end = headings[idx + 1][0] - 1 if idx + 1 < len(headings) else len(lines)
        entries.append({"symbol": title, "kind": "heading", "line_start": lineno, "line_end": max(lineno, end), "summary": _compact("\n".join(lines[lineno - 1 : end]), 600)})
    return entries


def _node_entry(node: ast.AST, src_lines: list[str], prefix: str = "") -> dict[str, Any]:
    ln = getattr(node, "lineno", 1)
    end_ln = getattr(node, "end_lineno", None) or ln
    doc_head = " ".join((ast.get_docstring(node) or "").splitlines()[:2]).strip()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        kw = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        sig = f"{kw} {node.name}({ast.unparse(node.args)})" + (f" -> {ast.unparse(node.returns)}" if node.returns is not None else "")
        kind = "method" if prefix else "function"
    else:
        bases = f"({', '.join(ast.unparse(b) for b in node.bases)})" if getattr(node, "bases", None) else ""
        sig, kind = f"class {node.name}{bases}", "class"
    excerpt = "\n".join(line.strip() for line in src_lines[ln - 1 : end_ln] if line.strip())
    parts = [sig, *([doc_head] if doc_head else []), *([_compact(excerpt, 600)] if excerpt else [])]
    return {"symbol": f"{prefix}{node.name}", "kind": kind, "line_start": ln, "line_end": end_ln, "summary": _compact(" | ".join(parts), 700)}


def _extract_py(text: str) -> list[dict[str, Any]]:
    try: tree = ast.parse(text)
    except SyntaxError: return _extract_chunks(text)
    src_lines = text.splitlines()
    entries, imports, imp_end = [], [], 1
    for node in tree.body:
        if isinstance(node, ast.Import): imports.extend(a.name for a in node.names); imp_end = max(imp_end, node.end_lineno or node.lineno)
        elif isinstance(node, ast.ImportFrom): imports.append(f"{node.module or ''}:{','.join(a.name for a in node.names)}"); imp_end = max(imp_end, node.end_lineno or node.lineno)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)): entries.append(_node_entry(node, src_lines))
        elif isinstance(node, ast.ClassDef):
            entries.append(_node_entry(node, src_lines))
            entries.extend(_node_entry(it, src_lines, f"{node.name}.") for it in node.body if isinstance(it, (ast.FunctionDef, ast.AsyncFunctionDef)))
    if imports: entries.insert(0, {"symbol": "<module>", "kind": "imports", "line_start": 1, "line_end": imp_end, "summary": _compact("imports: " + ", ".join(imports), 400)})
    return entries or _extract_chunks(text)


class KnowledgeIndex:
    """Incremental SQLite FTS5 knowledge index scoped to approved roots."""

    def __init__(self, db_path: Path, roots: list[Path] | tuple[Path, ...]) -> None:
        self.db_path = Path(db_path)
        self.roots = tuple(dict.fromkeys(Path(r).expanduser().resolve(strict=False) for r in roots))
        if not self.roots:
            raise ValueError("At least one approved knowledge root is required.")
        self._conn: sqlite3.Connection | None = None
        self.init_db()

    def init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() if has_meta else None
        if ver is None or ver["value"] != _SCHEMA_VERSION:
            conn.executescript(
                "DROP TRIGGER IF EXISTS entries_ai; DROP TRIGGER IF EXISTS entries_ad; DROP TRIGGER IF EXISTS entries_au;"
                "DROP TABLE IF EXISTS entries_fts; DROP TABLE IF EXISTS entries; DROP TABLE IF EXISTS files;"
            )
        conn.executescript(_SCHEMA)
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (_SCHEMA_VERSION,))
        conn.commit()
        self._conn = conn

    def _conn_ok(self) -> sqlite3.Connection:
        if self._conn is None:
            self.init_db()
        assert self._conn is not None
        return self._conn

    def index_path(self, target: str | Path | None = None) -> dict[str, int]:
        raw = self.roots[0] if target is None else Path(target).expanduser()
        raw = raw if raw.is_absolute() else self.roots[0] / raw
        scan_root = _within(raw, self.roots)
        if scan_root is None:
            raise PermissionError(f"Path outside approved knowledge roots: {target}")
        if not scan_root.exists():
            raise FileNotFoundError(f"Knowledge path not found: {scan_root}")
        conn = self._conn_ok()
        base = next(r for r in self.roots if scan_root.is_relative_to(r))
        existing = {r["path"]: (r["mtime_ns"], r["size"]) for r in conn.execute("SELECT path, mtime_ns, size FROM files WHERE root = ?", (str(base),))}
        seen, indexed, skipped = set(), 0, 0
        for dirpath, dirnames, filenames in os.walk(scan_root, followlinks=False):
            cur = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not is_sensitive_path(cur / d) and _within(cur / d, self.roots) is not None)
            for name in sorted(filenames):
                raw_file = cur / name
                resolved = _within(raw_file, self.roots)
                if resolved is None or _is_blocked(raw_file) or _is_blocked(resolved) or resolved.suffix.lower() not in _ALLOWED_EXTS:
                    continue
                try:
                    st = resolved.stat()
                    if not resolved.is_file() or st.st_size > _MAX_BYTES:
                        continue
                except OSError:
                    continue
                key = _rel(resolved, base)
                seen.add(key)
                if existing.get(key) == (st.st_mtime_ns, st.st_size):
                    skipped += 1; continue
                try:
                    text = resolved.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                if "\x00" in text:
                    continue
                ext = resolved.suffix.lower()
                items = _extract_py(text) if ext == ".py" else (_extract_md(text) if ext == ".md" else _extract_chunks(text))
                conn.execute("DELETE FROM entries WHERE path = ?", (key,))
                conn.executemany(
                    "INSERT INTO entries(path, symbol, kind, line_start, line_end, summary, search_text) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(key, i["symbol"], i["kind"], i["line_start"], i["line_end"], i["summary"], _split_identifiers(f"{key} {i['symbol']} {i['summary']}")) for i in items],
                )
                conn.execute("INSERT INTO files(path, root, mtime_ns, size) VALUES (?, ?, ?, ?) ON CONFLICT(path) DO UPDATE SET mtime_ns=excluded.mtime_ns, size=excluded.size", (key, str(base), st.st_mtime_ns, st.st_size))
                indexed += 1
        prefix = _rel(scan_root, base)
        removed = [p for p in existing if (scan_root == base or p == prefix or p.startswith(prefix + os.sep)) and p not in seen]
        for p in removed:
            conn.execute("DELETE FROM entries WHERE path = ?", (p,))
            conn.execute("DELETE FROM files WHERE path = ?", (p,))
        conn.commit()
        return {"indexed": indexed, "skipped": skipped, "removed": len(removed), "entries": int(conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])}

    def search(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        raw_tokens = [t for t in _TOKEN_RE.findall(_split_identifiers(query or "")) if len(t) >= 2]
        if not raw_tokens or limit <= 0:
            return []
        filtered = [t for t in raw_tokens if t.lower() not in _STOPWORDS]
        terms = filtered or raw_tokens
        rows = self._conn_ok().execute(
            "SELECT e.path, e.symbol, e.kind, e.line_start, e.line_end, e.summary "
            "FROM entries_fts f JOIN entries e ON e.id = f.rowid "
            "WHERE entries_fts MATCH ? "
            "ORDER BY bm25(entries_fts, 3.0, 4.0, 1.0, 1.5, 1.5) LIMIT ?",
            (" OR ".join(f'"{t}"' for t in terms), limit * 3),
        ).fetchall()
        ranked = sorted(enumerate(rows), key=lambda pair: (_path_tier(pair[1]["path"]), pair[0]))[:limit]
        return [{"path": r["path"], "symbol": r["symbol"], "kind": r["kind"], "line_start": r["line_start"], "line_end": r["line_end"], "snippet": _compact(r["summary"], 500)} for _, r in ranked]

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close(); self._conn = None

    def __enter__(self) -> KnowledgeIndex: return self
    def __exit__(self, *_exc: object) -> None: self.close()
