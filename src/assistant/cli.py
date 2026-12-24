"""Interactive terminal CLI for Personal AI Companion (working title)."""

from __future__ import annotations

import json
from typing import Any, Callable

from assistant.actions.tools import register_default_tools
from assistant.config import Config, load_config
from assistant.models.ollama_client import OllamaClient, OllamaResult
from assistant.permissions.registry import PermissionRegistry

ConfirmFn = Callable[[str], bool]

SYSTEM_PROMPT = (
    "You are Personal AI Companion (working title), a concise local-first assistant.\n"
    "Tools (code-enforced permissions):\n"
    "- system_status: {} — RAM, disk, and GPU status\n"
    "- git_status: {} — git branch, status, and diff stat\n"
    '- find_files: {"query": "<text>", "path": "."} — search filenames/text\n'
    '- build_context_pack: {"goal": "<text>"} — write Markdown context pack (asks confirmation)\n'
    "For a tool call, reply with STRICT raw JSON only (no fences, no extra text):\n"
    '{"tool": "<name>", "args": {...}}\n'
    "Otherwise reply briefly in plain text."
)

HELP_TEXT = (
    "Commands:\n"
    "  /help          Show this help message\n"
    "  /status        Show RAM, disk, and GPU status\n"
    "  /git           Show git branch, status, and diff stat\n"
    "  /find <query>  Search filenames and small text files\n"
    "  /pack <goal>   Build a Markdown context pack (requires confirmation)\n"
    "  /audit         Show the last 15 audit log entries\n"
    "  /quit, /exit   Exit the CLI"
)

_MAX_HISTORY = 12


def default_confirm(preview: str) -> bool:
    """Prompt the user to approve a write action."""
    if preview:
        print(preview)
    try:
        answer = input("Confirm write? [y/N]: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() in {"y", "yes"}


def build_runtime(config: Config | None = None, confirm_cb: ConfirmFn | None = None) -> tuple[Config, PermissionRegistry, OllamaClient]:
    """Initialize config, permission registry with default tools, and Ollama client."""
    cfg = config if config is not None else load_config()
    cb = confirm_cb if confirm_cb is not None else default_confirm
    registry = PermissionRegistry(cfg.workspace_root, cfg.audit_log, confirm_cb=cb)
    register_default_tools(registry, cfg)
    client = OllamaClient(cfg.endpoint, cfg.model, cfg.num_ctx, cfg.num_predict, cfg.timeout_s)
    return cfg, registry, client


def parse_tool_call(text: str) -> tuple[str, dict[str, Any]] | None:
    """Return (tool, args) if text is a strict raw JSON tool call, else None."""
    raw = text.strip()
    if not (raw.startswith("{") and raw.endswith("}")):
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or set(data.keys()) != {"tool", "args"}:
        return None
    tool, args = data["tool"], data["args"]
    if not isinstance(tool, str) or not tool.strip() or not isinstance(args, dict):
        return None
    return tool.strip(), args


def _format_tool_result(res: dict[str, Any]) -> str:
    if res.get("ok"):
        return str(res.get("result", "")).strip() or "(empty result)"
    return f"[{res.get('status', 'error')}] {res.get('tool', 'tool')}: {res.get('error') or 'unknown error'}"


def _format_audit(entries: list[dict[str, Any]]) -> str:
    if not entries:
        return "No audit entries yet."
    lines: list[str] = []
    for e in entries:
        detail = str(e.get("detail", "")).replace("\n", " ").strip()
        if len(detail) > 80:
            detail = detail[:77] + "..."
        lines.append(
            f"{e.get('timestamp', '?')} | {e.get('tool', '?')} [{e.get('level', '?')}] | "
            f"{e.get('decision', '?')}/{e.get('outcome', '?')} | {detail}"
        )
    return "\n".join(lines)


def _handle_slash(line: str, registry: PermissionRegistry) -> tuple[bool, str]:
    parts = line.split(None, 1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd in {"/quit", "/exit"}:
        return True, "Bye."
    if cmd == "/help":
        return False, HELP_TEXT
    if cmd == "/status":
        return False, _format_tool_result(registry.execute("system_status", {}))
    if cmd == "/git":
        return False, _format_tool_result(registry.execute("git_status", {}))
    if cmd == "/find":
        return False, _format_tool_result(registry.execute("find_files", {"query": arg})) if arg else "Usage: /find <query>"
    if cmd == "/pack":
        return False, _format_tool_result(registry.execute("build_context_pack", {"goal": arg})) if arg else "Usage: /pack <goal>"
    if cmd == "/audit":
        return False, _format_audit(registry.read_audit(limit=15))
    return False, f"Unknown command: {cmd}. Type /help for options."


def _handle_chat(text: str, history: list[dict[str, str]], registry: PermissionRegistry, client: OllamaClient) -> str:
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history[-_MAX_HISTORY:], {"role": "user", "content": text}]
    res: OllamaResult = client.chat(messages, think=False)
    if not res.ok:
        return f"[offline/error] {res.error or 'model request failed'}"
    call = parse_tool_call(res.content)
    if call is not None:
        tool, args = call
        output = _format_tool_result(registry.execute(tool, args))
        history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": f"Ran tool {tool}."}])
        return output
    reply = res.content.strip()
    history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": reply}])
    return reply


def main(config: Config | None = None, confirm_cb: ConfirmFn | None = None) -> int:
    """Run the interactive terminal loop."""
    cfg, registry, client = build_runtime(config=config, confirm_cb=confirm_cb)
    history: list[dict[str, str]] = []
    print(f"Personal AI Companion (working title) — model: {cfg.model} | Type /help or /quit")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye.")
            return 0
        if not line:
            continue
        if line.startswith("/"):
            should_exit, output = _handle_slash(line, registry)
            print(output)
            if should_exit:
                return 0
        else:
            print(_handle_chat(line, history, registry, client))
