"""Strict code-enforced tool permission registry and path guardrails."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LEVEL_READ_ONLY = "read_only"
LEVEL_CONFIRM_WRITE = "confirm_write"
ALLOWED_LEVELS = {LEVEL_READ_ONLY, LEVEL_CONFIRM_WRITE}

_SENSITIVE_EXACT = frozenset(
    {".ssh", ".gnupg", ".env", "id_rsa", "id_ed25519", ".aws", ".netrc"}
)
_AUDIT_SECRET_KEYS = frozenset(
    {"api_key", "cloud_api_key", "authorization", "password", "secret", "token"}
)


def _sanitize_audit_args(args: dict[str, Any]) -> dict[str, Any]:
    return {
        k: ("[REDACTED]" if str(k).lower() in _AUDIT_SECRET_KEYS else v)
        for k, v in args.items()
    }


def is_sensitive_path(path: str | Path) -> bool:
    """Return True if any path component matches a blocked sensitive pattern."""
    for part in Path(str(path).replace("\\", "/")).parts:
        low = part.lower()
        if low in _SENSITIVE_EXACT:
            return True
        if low.startswith(".env.") and low != ".env.example":
            return True
        if low.startswith(("id_rsa.", "id_ed25519.")) or "credential" in low:
            return True
    return False


def validate_path(raw_path: str | Path, allowed_root: Path) -> Path:
    """Validate and resolve raw_path strictly within allowed_root."""
    raw_str = str(raw_path)
    if "\x00" in raw_str:
        raise PermissionError("Path contains null byte.")
    if ".." in Path(raw_str).parts or ".." in Path(raw_str.replace("\\", "/")).parts:
        raise PermissionError("Parent directory traversal ('..') is not allowed.")
    if is_sensitive_path(raw_str):
        raise PermissionError(f"Access to sensitive path blocked: {raw_str}")

    root = allowed_root.resolve()
    raw_p = Path(raw_str)
    candidate = raw_p.resolve() if raw_p.is_absolute() else (root / raw_p).resolve()
    if not candidate.is_relative_to(root):
        raise PermissionError(f"Path escapes allowed root: {raw_str}")
    if is_sensitive_path(candidate):
        raise PermissionError(f"Access to sensitive path blocked: {candidate}")
    return candidate


@dataclass
class ToolSpec:
    """Registered tool metadata and callable handler."""

    name: str
    level: str
    handler: Callable[[dict[str, Any]], Any]
    description: str = ""
    preview: Callable[[dict[str, Any]], str] | None = None


class PermissionRegistry:
    """Enforces tool permission levels, path safety, and JSONL audit logging."""

    def __init__(
        self,
        allowed_root: Path,
        audit_log: Path,
        confirm_cb: Callable[[str], bool] | None = None,
    ) -> None:
        self.allowed_root = Path(allowed_root).resolve()
        self.audit_log = Path(audit_log)
        self.confirm_cb = confirm_cb
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        name: str,
        level: str,
        handler: Callable[[dict[str, Any]], Any],
        description: str = "",
        preview: Callable[[dict[str, Any]], str] | None = None,
    ) -> None:
        if level not in ALLOWED_LEVELS:
            raise ValueError(f"Invalid permission level: {level!r}")
        self._tools[name] = ToolSpec(name, level, handler, description, preview)

    def list_tools(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def safe_path(self, raw_path: str | Path) -> Path:
        return validate_path(raw_path, self.allowed_root)

    def log_audit(
        self, tool: str, level: str, args: dict[str, Any],
        decision: str, outcome: str, detail: str = "",
    ) -> None:
        self.audit_log.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool": tool, "level": level, "args": _sanitize_audit_args(args),
            "decision": decision, "outcome": outcome, "detail": detail,
        }
        with self.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")

    def read_audit(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self.audit_log.exists() or limit <= 0:
            return []
        entries: list[dict[str, Any]] = []
        with self.audit_log.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    entries.append(item)
        return entries[-limit:]

    def _result(
        self, tool: str, level: str, status: str,
        result: Any = None, error: str | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": status == "ok", "tool": tool, "level": level,
            "status": status, "result": result, "error": error,
        }

    def execute(
        self, name: str, args: dict[str, Any] | None = None,
        confirm_cb: Callable[[str], bool] | None = None,
    ) -> dict[str, Any]:
        call_args = dict(args) if args is not None else {}
        spec = self._tools.get(name)
        if spec is None:
            self.log_audit(name, "unknown", call_args, "blocked", "unknown", "Unknown tool.")
            return self._result(name, "unknown", "unknown", error=f"Unknown tool: {name}")

        try:
            if spec.level == LEVEL_CONFIRM_WRITE:
                preview_text = (
                    spec.preview(call_args) if spec.preview is not None
                    else f"Allow write tool '{spec.name}' with args: {call_args}"
                )
                cb = confirm_cb if confirm_cb is not None else self.confirm_cb
                if cb is None or cb(preview_text) is not True:
                    self.log_audit(spec.name, spec.level, call_args, "denied", "cancelled", preview_text)
                    return self._result(
                        spec.name, spec.level, "denied",
                        error="Confirmation denied or unavailable.",
                    )
            res = spec.handler(call_args)
        except PermissionError as exc:
            self.log_audit(spec.name, spec.level, call_args, "blocked", "denied", str(exc))
            return self._result(spec.name, spec.level, "denied", error=str(exc))
        except Exception as exc:
            self.log_audit(spec.name, spec.level, call_args, "allowed", "error", str(exc))
            return self._result(spec.name, spec.level, "error", error=str(exc))

        self.log_audit(spec.name, spec.level, call_args, "allowed", "ok")
        return self._result(spec.name, spec.level, "ok", result=res)
