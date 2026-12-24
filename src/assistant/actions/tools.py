"""Default action tools registered with PermissionRegistry."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from assistant.config import Config
from assistant.permissions.registry import (
    LEVEL_CONFIRM_WRITE,
    LEVEL_READ_ONLY,
    PermissionRegistry,
    is_sensitive_path,
)

_SKIP_DIRS = frozenset({".git", "__pycache__", "data", ".venv", "venv", "node_modules"})
_MAX_TEXT_BYTES = 65536
_MAX_MATCHES = 25
_MAX_PACK_FILES = 200
_CMD_TIMEOUT = 10


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def _run_cmd(cmd: list[str], cwd: Path | None = None) -> tuple[int | None, str, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=False, capture_output=True, text=True, timeout=_CMD_TIMEOUT, check=False)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except FileNotFoundError:
        return None, "", "n/a"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as exc:
        return 1, "", str(exc)


def _iter_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not is_sensitive_path(cur / d))
        for name in sorted(filenames):
            candidate = cur / name
            if not candidate.is_symlink() and not is_sensitive_path(candidate):
                yield candidate


def _system_status(config: Config) -> str:
    rc, out, err = _run_cmd(["free", "-h"])
    lines = [f"Memory:\n{out}" if rc == 0 and out else f"Memory: {err or 'n/a'}"]
    rc, out, err = _run_cmd(["df", "-h", "."], cwd=config.workspace_root)
    lines.append(f"Disk:\n{out}" if rc == 0 and out else f"Disk: {err or 'n/a'}")
    rc, out, err = _run_cmd(
        ["nvidia-smi", "--query-gpu=pstate,clocks.mem,memory.used,memory.total,temperature.gpu", "--format=csv,noheader"]
    )
    if rc == 0 and out:
        lines.append(f"GPU (pstate, mem_clk, mem_used, mem_total, temp_c):\n{out}")
        if any(r.split(",", 1)[0].strip().upper() == "P5" or "810 mhz" in r.lower() for r in out.splitlines()):
            lines.append("WARNING: GPU appears throttled/low-clock (P5 or 810 MHz memory clock).")
    else:
        lines.append(f"GPU: {err or 'n/a'}")
    return "\n\n".join(lines)


def _git_status(root: Path) -> str:
    rc, status_out, status_err = _run_cmd(["git", "status", "--short", "--branch"], cwd=root)
    if rc is None:
        return "Git: n/a"
    if rc != 0:
        return f"Git: not a git repository or unavailable ({status_err or 'error'})."
    rc_d, diff_out, diff_err = _run_cmd(["git", "diff", "--stat"], cwd=root)
    diff_text = diff_out if rc_d == 0 and diff_out else (diff_err if rc_d != 0 and diff_err else "(no unstaged changes)")
    return f"Status:\n{status_out or '(clean)'}\n\nDiff stat:\n{diff_text}"


def _find_files(registry: PermissionRegistry, args: dict[str, Any]) -> str:
    search_root = registry.safe_path(args.get("path") or ".")
    query = str(args.get("query") or "").strip()
    if not query:
        return "No query provided."
    q_low, matches = query.lower(), []
    targets = [search_root] if search_root.is_file() else _iter_files(search_root)
    for fpath in targets:
        if fpath.is_symlink() or is_sensitive_path(fpath):
            continue
        rel = _rel(fpath, registry.allowed_root)
        if q_low in fpath.name.lower():
            matches.append(f"[name] {rel}")
        else:
            try:
                if fpath.stat().st_size > _MAX_TEXT_BYTES:
                    continue
                text = fpath.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if "\x00" not in text and q_low in text.lower():
                lineno = next((i for i, ln in enumerate(text.splitlines(), 1) if q_low in ln.lower()), 1)
                matches.append(f"[line {lineno}] {rel}")
        if len(matches) >= _MAX_MATCHES:
            break
    if not matches:
        return f"No matches for '{query}' under {_rel(search_root, registry.allowed_root)}."
    suffix = f"\n... (capped at {_MAX_MATCHES} matches)" if len(matches) >= _MAX_MATCHES else ""
    return "\n".join(matches) + suffix


def _pack_params(registry: PermissionRegistry, config: Config, args: dict[str, Any]) -> tuple[Path, str, str]:
    target = registry.safe_path(args.get("path") or config.context_pack)
    goal = str(args.get("goal") or "").strip() or "General session"
    return target, _rel(target, registry.allowed_root), goal


def _preview_pack(registry: PermissionRegistry, config: Config, args: dict[str, Any]) -> str:
    _, rel, goal = _pack_params(registry, config, args)
    return f"Write context pack to '{rel}' | Goal: {goal} | Sections: workspace files, git status, system status."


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


def register_default_tools(registry: PermissionRegistry, config: Config) -> None:
    """Register the four default Milestone 2 tools on the given registry."""
    registry.register("system_status", LEVEL_READ_ONLY, lambda _a: _system_status(config), "Report RAM, disk, and GPU status.")
    registry.register("git_status", LEVEL_READ_ONLY, lambda _a: _git_status(registry.allowed_root), "Report git branch, status, and diff stat.")
    registry.register("find_files", LEVEL_READ_ONLY, lambda a: _find_files(registry, a), "Search filenames and small UTF-8 text files.")
    registry.register(
        "build_context_pack", LEVEL_CONFIRM_WRITE,
        lambda a: _build_pack(registry, config, a),
        "Write a Markdown context pack with goal, files, git, and system status.",
        preview=lambda a: _preview_pack(registry, config, a),
    )
