"""Default action tools registered with PermissionRegistry."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from assistant.config import Config
from assistant.permissions.registry import (
    LEVEL_CONFIRM_WRITE,
    LEVEL_READ_ONLY,
    PermissionRegistry,
    is_sensitive_path,
)

if TYPE_CHECKING:
    from assistant.knowledge.index import KnowledgeIndex
    from assistant.life.engine import LifeEngine
    from assistant.memory.store import MemoryStore

_SKIP_DIRS = frozenset({".git", "__pycache__", "data", ".venv", "venv", "node_modules"})
_MAX_TEXT_BYTES = 65536
_MAX_MATCHES = 25
_MAX_PACK_FILES = 200
_CMD_TIMEOUT = 10


def _rel(path: Path, root: Path) -> str:
    try: return str(path.resolve().relative_to(root.resolve()))
    except ValueError: return str(path)

def _run_cmd(cmd: list[str], cwd: Path | None = None) -> tuple[int | None, str, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=False, capture_output=True, text=True, timeout=_CMD_TIMEOUT, check=False)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except FileNotFoundError: return None, "", "n/a"
    except subprocess.TimeoutExpired: return 124, "", "timeout"
    except OSError as exc: return 1, "", str(exc)

def _iter_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not is_sensitive_path(cur / d))
        for name in sorted(filenames):
            c = cur / name
            if not c.is_symlink() and not is_sensitive_path(c):
                yield c

def _system_status(config: Config) -> str:
    rc, out, err = _run_cmd(["free", "-h"])
    lines = [f"Memory:\n{out}" if rc == 0 and out else f"Memory: {err or 'n/a'}"]
    rc, out, err = _run_cmd(["df", "-h", "."], cwd=config.workspace_root)
    lines.append(f"Disk:\n{out}" if rc == 0 and out else f"Disk: {err or 'n/a'}")
    rc, out, err = _run_cmd(["nvidia-smi", "--query-gpu=pstate,clocks.mem,memory.used,memory.total,temperature.gpu", "--format=csv,noheader"])
    if rc == 0 and out:
        lines.append(f"GPU (pstate, mem_clk, mem_used, mem_total, temp_c):\n{out}")
        if any(r.split(",", 1)[0].strip().upper() == "P5" or "810 mhz" in r.lower() for r in out.splitlines()):
            lines.append("WARNING: GPU appears throttled/low-clock (P5 or 810 MHz memory clock).")
    else:
        lines.append(f"GPU: {err or 'n/a'}")
    return "\n\n".join(lines)

def _git_status(root: Path) -> str:
    rc, status_out, status_err = _run_cmd(["git", "status", "--short", "--branch"], cwd=root)
    if rc is None: return "Git: n/a"
    if rc != 0: return f"Git: not a git repository or unavailable ({status_err or 'error'})."
    rc_d, diff_out, diff_err = _run_cmd(["git", "diff", "--stat"], cwd=root)
    diff_text = diff_out if rc_d == 0 and diff_out else (diff_err if rc_d != 0 and diff_err else "(no unstaged changes)")
    return f"Status:\n{status_out or '(clean)'}\n\nDiff stat:\n{diff_text}"

def _find_files(registry: PermissionRegistry, args: dict[str, Any]) -> str:
    search_root = registry.safe_path(args.get("path") or ".")
    query = str(args.get("query") or "").strip()
    if not query: return "No query provided."
    q_low, matches = query.lower(), []
    for fpath in ([search_root] if search_root.is_file() else _iter_files(search_root)):
        if fpath.is_symlink() or is_sensitive_path(fpath): continue
        rel = _rel(fpath, registry.allowed_root)
        if q_low in fpath.name.lower():
            matches.append(f"[name] {rel}")
        else:
            try:
                if fpath.stat().st_size > _MAX_TEXT_BYTES: continue
                text = fpath.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if "\x00" not in text and q_low in text.lower():
                matches.append(f"[line {next((i for i, ln in enumerate(text.splitlines(), 1) if q_low in ln.lower()), 1)}] {rel}")
        if len(matches) >= _MAX_MATCHES: break
    if not matches:
        return f"No matches for '{query}' under {_rel(search_root, registry.allowed_root)}."
    return "\n".join(matches) + (f"\n... (capped at {_MAX_MATCHES} matches)" if len(matches) >= _MAX_MATCHES else "")


def _pack_params(registry: PermissionRegistry, config: Config, args: dict[str, Any]) -> tuple[Path, str, str]:
    target = registry.safe_path(args.get("path") or config.context_pack)
    return target, _rel(target, registry.allowed_root), str(args.get("goal") or "").strip() or "General session"

def _build_pack(registry: PermissionRegistry, config: Config, args: dict[str, Any]) -> str:
    target, rel, goal = _pack_params(registry, config, args)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    all_files = [_rel(p, registry.allowed_root) for p in _iter_files(registry.allowed_root)]
    file_lines = "\n".join(f"- `{p}`" for p in all_files[:_MAX_PACK_FILES]) or "- (none)"
    if len(all_files) > _MAX_PACK_FILES:
        file_lines += f"\n- ... ({len(all_files) - _MAX_PACK_FILES} more omitted)"
    body = (
        f"# Context Pack\n\n- **Goal:** {goal}\n- **Generated (UTC):** {ts}\n\n"
        f"## Workspace Files\n\n{file_lines}\n\n"
        f"## Git Status\n\n```text\n{_git_status(registry.allowed_root)}\n```\n\n"
        f"## System Status\n\n```text\n{_system_status(config)}\n```\n"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = body.encode("utf-8")
    target.write_bytes(raw)
    return f"Wrote context pack '{rel}' ({len(raw)} bytes)."

def _fmt_mem(m: dict[str, Any]) -> str:
    return f"[#{m['id']}] ({m['category']}) {m['content']}"

def _mem_id(args: dict[str, Any]) -> int:
    raw = args.get("id")
    if isinstance(raw, bool) or raw is None:
        raise ValueError("Memory id must be an integer.")
    try: return int(raw)
    except (TypeError, ValueError) as exc: raise ValueError("Memory id must be an integer.") from exc


def register_default_tools(
    registry: PermissionRegistry,
    config: Config,
    memory: MemoryStore | None = None,
    knowledge: KnowledgeIndex | None = None,
    life: LifeEngine | None = None,
) -> None:
    """Register default read/write, memory, knowledge, and world tools on the registry."""
    holder: list[MemoryStore] = [memory] if memory is not None else []
    kb_holder: list[KnowledgeIndex] = [knowledge] if knowledge is not None else []
    life_holder: list[LifeEngine] = [life] if life is not None else []

    def get_life() -> LifeEngine:
        if not life_holder:
            from assistant.life.engine import LifeEngine as _LE
            life_holder.append(_LE(config))
        return life_holder[0]

    def move_place(a: dict[str, Any]) -> str:
        eng = get_life()
        place = str(a.get("place") or "").strip().lower()
        anchor = str(a.get("anchor") or "").strip().lower() or None
        if place == "auto":
            snap = eng.set_place("auto")["life"]
            return f"Returned to auto routine: now at {snap['place_label']}, {snap['activity']}."
        if place:
            try:
                snap = eng.set_place(place, anchor)["life"]
                return f"Moved to {snap['place_label']}, {snap['activity']}."
            except ValueError as exc:
                if anchor is None:
                    # Allow calling move_place(place="desk") as a natural anchor shorthand.
                    try:
                        snap = eng.interact(place)["life"]
                        return f"Moved to {snap['anchor_label']} in {snap['place_label']}, {snap['activity']}."
                    except ValueError:
                        for wp in eng.list_places():
                            if any(anc["id"] == place for anc in wp["anchors"]):
                                snap = eng.set_place(wp["id"], place)["life"]
                                return f"Moved to {snap['anchor_label']} in {snap['place_label']}, {snap['activity']}."
                raise ValueError(str(exc)) from exc
        if anchor:
            try:
                snap = eng.interact(anchor)["life"]
                return f"Moved to {snap['anchor_label']} in {snap['place_label']}, {snap['activity']}."
            except ValueError:
                for wp in eng.list_places():
                    if any(anc["id"] == anchor for anc in wp["anchors"]):
                        snap = eng.set_place(wp["id"], anchor)["life"]
                        return f"Moved to {snap['anchor_label']} in {snap['place_label']}, {snap['activity']}."
                raise
        raise ValueError("Provide a place (auto, home, garden, beach, lab) or anchor id.")

    def get_mem() -> MemoryStore:
        if not holder:
            from assistant.memory.store import MemoryStore as _MS
            holder.append(_MS(config.memory_db_path))
        return holder[0]

    def get_kb() -> KnowledgeIndex:
        if not kb_holder:
            from assistant.knowledge.index import KnowledgeIndex as _KI
            kb_holder.append(_KI(config.knowledge_db_path, config.knowledge_roots))
        return kb_holder[0]

    def recall(a: dict[str, Any]) -> str:
        q = str(a.get("query") or "").strip()
        rows = get_mem().search_memories(q, limit=int(a.get("limit", 5))) if q else []
        return "\n".join(_fmt_mem(r) for r in rows) if rows else "No matching memories."

    def preview_save(a: dict[str, Any]) -> str:
        dest = _rel(config.memory_db_path, registry.allowed_root)
        return f"Save memory to '{dest}' | Category: {str(a.get('category') or '').strip()} | Content: {str(a.get('content') or '').strip()}"

    def save(a: dict[str, Any]) -> str:
        row = get_mem().add_memory(str(a.get("category") or "").strip(), str(a.get("content") or "").strip(), source=str(a.get("source") or "user"))
        return f"Saved {_fmt_mem(row)}"

    def preview_delete(a: dict[str, Any]) -> str:
        mid = _mem_id(a)
        row = get_mem().get_memory(mid)
        return f"Delete {_fmt_mem(row)}" if row is not None else f"Memory #{mid} not found."

    def delete(a: dict[str, Any]) -> str:
        mid = _mem_id(a)
        return f"Deleted memory #{mid}." if get_mem().delete_memory(mid) else f"Memory #{mid} not found."

    def preview_delete_lesson(a: dict[str, Any]) -> str:
        lid = _mem_id(a)
        row = get_mem().get_lesson(lid)
        return f"Soft-delete lesson [#{lid}] ({row['topic_key']}): {row['lesson']}" if row is not None else f"Lesson #{lid} not found."

    def delete_lesson(a: dict[str, Any]) -> str:
        lid = _mem_id(a)
        return f"Deleted lesson #{lid}." if get_mem().delete_lesson(lid) else f"Lesson #{lid} not found."

    def preview_delete_filler(a: dict[str, Any]) -> str:
        fid = _mem_id(a)
        row = get_mem().get_filler(fid)
        return f"Soft-delete filler [#{fid}] ({row['lang']}/{row['mood']}): {row['text']}" if row is not None else f"Filler #{fid} not found."

    def delete_filler(a: dict[str, Any]) -> str:
        fid = _mem_id(a)
        return f"Deleted filler #{fid}." if get_mem().delete_filler(fid) else f"Filler #{fid} not found."

    def _kb_target(a: dict[str, Any]) -> Path:
        raw = str(a.get("path") or "").strip()
        p = Path(raw).expanduser() if raw else config.knowledge_roots[0]
        if not p.is_absolute():
            p = config.knowledge_roots[0] / p
        resolved = p.resolve(strict=False)
        if not any(resolved.is_relative_to(r) for r in config.knowledge_roots):
            raise PermissionError(f"Path outside approved knowledge roots: {raw or p}")
        return resolved

    def preview_index(a: dict[str, Any]) -> str:
        target = _kb_target(a)
        dest = _rel(config.knowledge_db_path, registry.allowed_root)
        return f"Index knowledge folder '{_rel(target, registry.allowed_root)}' into '{dest}'."

    def index_kb(a: dict[str, Any]) -> str:
        stats = get_kb().index_path(_kb_target(a))
        return f"Indexed: {stats['indexed']}, skipped: {stats['skipped']}, removed: {stats['removed']}, entries: {stats['entries']}."

    def search_kb(a: dict[str, Any]) -> str:
        q = str(a.get("query") or "").strip()
        hits = get_kb().search(q, limit=int(a.get("limit", 6))) if q else []
        if not hits:
            return "No matching knowledge entries."
        return "\n".join(
            f"{h['path']}:{h['line_start']}-{h['line_end']} [{h['symbol']}] — {h['snippet']}"
            for h in hits
        )

    def _cloud_payload(a: dict[str, Any]) -> tuple[str, str, str, str, int]:
        from assistant.models.router import redact_secrets, validate_cloud_url
        try:
            host = validate_cloud_url(config.cloud_url)
        except ValueError as exc:
            raise PermissionError(str(exc)) from exc
        model = str(a.get("model") or config.cloud_model).strip()
        red_prompt, np = redact_secrets(str(a.get("prompt") or ""))
        red_ctx, nc = redact_secrets(str(a.get("context") or ""))
        redactions = max(int(a.get("redactions") or 0), np + nc)
        return host, model, red_prompt, red_ctx, redactions

    def preview_cloud(a: dict[str, Any]) -> str:
        from assistant.models.router import format_cloud_preview
        host, model, red_prompt, red_ctx, redactions = _cloud_payload(a)
        shown = f"{red_ctx}\n{red_prompt}".strip() if red_ctx else red_prompt
        return format_cloud_preview(host, model, shown, redactions)

    def run_cloud(a: dict[str, Any]) -> str:
        from assistant.models.router import CloudClient
        _host, model, red_prompt, red_ctx, _n = _cloud_payload(a)
        msgs = ([{"role": "system", "content": red_ctx}] if red_ctx else []) + [{"role": "user", "content": red_prompt}]
        res = CloudClient(config.cloud_url, config.cloud_api_key, model).chat(msgs, model=model)
        if not res.ok:
            raise RuntimeError(res.error or "cloud error")
        return res.content

    def preview_handoff(a: dict[str, Any]) -> str:
        from assistant.models.router import redact_secrets
        task, n = redact_secrets(str(a.get("task") or "").strip() or "General handoff")
        rel = _rel(config.context_pack, registry.allowed_root)
        return f"Write redacted handoff pack to '{rel}' | Task: {task[:100]} | redacted: {n}"

    def run_handoff(a: dict[str, Any]) -> str:
        from assistant.models.router import redact_secrets
        target = registry.safe_path(config.context_pack)
        rel = _rel(target, registry.allowed_root)
        task = str(a.get("task") or "").strip() or "General handoff"
        git_info = _git_status(registry.allowed_root)
        kb_info = search_kb({"query": task, "limit": 6}) if config.knowledge_db_path.is_file() else "(knowledge.db not indexed yet)"
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        raw_body = (
            f"# Antigravity Handoff Pack\n\n- **Generated (UTC):** {ts}\n- **Task:** {task}\n\n"
            f"## Git Status\n\n```text\n{git_info}\n```\n\n"
            f"## Relevant Knowledge Hits\n\n{kb_info}\n\n"
            f"## Suggested Next Step\n\nRun Antigravity (`agy`) with this pack as context.\n"
        )
        body, n = redact_secrets(raw_body)
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = body.encode("utf-8")
        target.write_bytes(raw)
        return f"Wrote redacted handoff pack '{rel}' ({len(raw)} bytes, redacted: {n}).\nNext: agy \"Read {rel} and execute the task described inside.\""

    registry.register("system_status", LEVEL_READ_ONLY, lambda _a: _system_status(config), "Report RAM, disk, and GPU status.")
    registry.register("git_status", LEVEL_READ_ONLY, lambda _a: _git_status(registry.allowed_root), "Report git branch, status, and diff stat.")
    registry.register("find_files", LEVEL_READ_ONLY, lambda a: _find_files(registry, a), "Search filenames and small UTF-8 text files.")
    registry.register("build_context_pack", LEVEL_CONFIRM_WRITE, lambda a: _build_pack(registry, config, a), "Write a Markdown context pack.", preview=lambda a: (p := _pack_params(registry, config, a)) and f"Write context pack to '{p[1]}' | Goal: {p[2]} | Sections: workspace files, git status, system status.")
    registry.register("recall_memory", LEVEL_READ_ONLY, recall, "Search saved long-term memories.")
    registry.register("save_memory", LEVEL_CONFIRM_WRITE, save, "Save a long-term memory entry.", preview=preview_save)
    registry.register("delete_memory", LEVEL_CONFIRM_WRITE, delete, "Delete a long-term memory entry by ID.", preview=preview_delete)
    registry.register("delete_lesson", LEVEL_CONFIRM_WRITE, delete_lesson, "Soft-delete a learned lesson (tombstone).", preview=preview_delete_lesson)
    registry.register("delete_filler", LEVEL_CONFIRM_WRITE, delete_filler, "Soft-delete a thinking filler (tombstone).", preview=preview_delete_filler)
    registry.register("index_knowledge", LEVEL_CONFIRM_WRITE, index_kb, "Index approved folder into local FTS5 knowledge DB.", preview=preview_index)
    def summon_ent(a: dict[str, Any]) -> str:
        eng = get_life()
        ent_name = str(a.get("entity") or a.get("entity_id") or "").strip().lower()
        mode = str(a.get("mode") or "switch").strip().lower()
        if not ent_name:
            raise ValueError("Provide an entity name (aria, paladin, mochi).")
        res = eng.summon_entity(ent_name, switch_world=(mode != "portal"))
        snap = res["life"]
        return f"{'Brought' if mode == 'portal' else 'Switched to'} {ent_name.title()} at {snap['place_label']}."

    def dismiss_ent(a: dict[str, Any]) -> str:
        eng = get_life()
        ent_name = str(a.get("entity") or a.get("entity_id") or "").strip().lower()
        if not ent_name:
            raise ValueError("Provide an entity name to dismiss.")
        eng.portal_dismiss(ent_name)
        return f"Sent {ent_name.title()} back."

    registry.register("search_knowledge", LEVEL_READ_ONLY, search_kb, "Search indexed local project knowledge.")
    registry.register("move_place", LEVEL_READ_ONLY, move_place, "Move Aria to another place (auto, home, garden, beach, lab) or object anchor.")
    registry.register("summon_entity", LEVEL_READ_ONLY, summon_ent, "Switch speaker to another entity or bring them via portal.")
    registry.register("dismiss_entity", LEVEL_READ_ONLY, dismiss_ent, "Dismiss a visiting portal entity back home.")
    registry.register("cloud_chat", LEVEL_CONFIRM_WRITE, run_cloud, "Send redacted prompt to configured cloud model.", preview=preview_cloud)
    registry.register("create_handoff_pack", LEVEL_CONFIRM_WRITE, run_handoff, "Write redacted data/context_pack.md for Antigravity handoff.", preview=preview_handoff)
    from assistant.actions.desktop import register_desktop_tools
    register_desktop_tools(registry, config, get_mem)
