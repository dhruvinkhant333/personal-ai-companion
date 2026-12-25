"""Interactive terminal CLI for Personal AI Companion (working title)."""

from __future__ import annotations

import json
from typing import Any, Callable

from assistant.actions.tools import register_default_tools
from assistant.config import Config, load_config
from assistant.memory.store import MemoryStore
from assistant.models.ollama_client import OllamaClient, OllamaResult
from assistant.permissions.registry import PermissionRegistry

ConfirmFn = Callable[[str], bool]

SYSTEM_PROMPT = (
    "You are Personal AI Companion (working title), a local-first assistant.\n"
    "Language & tone:\n"
    "- Understand English, Roman Hinglish, and occasional Devanagari, but ALWAYS reply in English letters (Roman script). Never output Devanagari unless explicitly asked.\n"
    "- If the user writes Hinglish, reply in relaxed, direct Hinglish in Roman letters (match their style). Examples:\n"
    '  User: bhai list aur dict mein kya farak hai -> List ordered hoti hai (index se access, jaise my_list[0]). Dict key-value pair hota hai (key se access, jaise my_dict["name"]).\n'
    "  User: yaar samajh nahi aaya -> Koi baat nahi, ek simple example se dekhte hain—kaun sa part confuse kar raha hai?\n"
    "- Be natural and concise. No emojis, no robotic greetings ('Good morning! Namaste.', 'Great! How can I help you today?'), no filler.\n"
    '- If a message/transcript looks garbled or nonsensical, reply plainly in one line: "Thik se sunayi nahi diya, dubara bol do."\n'
    "Tools (code-enforced permissions):\n"
    "- system_status: {} — RAM, disk, and GPU status\n"
    "- git_status: {} — git branch, status, and diff stat\n"
    '- find_files: {"query": "<text>", "path": "."} — search filenames/text\n'
    '- build_context_pack: {"goal": "<text>"} — write Markdown context pack (confirms)\n'
    '- recall_memory: {"query": "<text>", "limit": 5} — search saved memories\n'
    '- save_memory: {"category": "<cat>", "content": "<text>"} — save memory (confirms)\n'
    '- delete_memory: {"id": <int>} — delete memory by ID (confirms)\n'
    "For a tool call, reply with STRICT raw JSON only (no fences, no extra text):\n"
    '{"tool": "<name>", "args": {...}}\n'
    "Otherwise reply briefly in plain text."
)

HELP_TEXT = (
    "Commands:\n"
    "  /help                   Show this help message\n"
    "  /status                 Show RAM, disk, and GPU status\n"
    "  /git                    Show git branch, status, and diff stat\n"
    "  /find <query>           Search filenames and small text files\n"
    "  /pack <goal>            Build Markdown context pack (confirms)\n"
    "  /remember <cat> <text>  Save a memory (confirms)\n"
    "  /memories [category]    List saved memories with IDs\n"
    "  /recall <query>         Search saved memories\n"
    "  /forget <id>            Delete a memory by ID (confirms)\n"
    "  /audit                  Show the last 15 audit log entries\n"
    "  /voice                  Show voice tools and model status\n"
    "  /speak <text>           Speak text aloud via local TTS\n"
    "  /talk [en|hi|hinglish]  Push-to-talk voice chat\n"
    "  /quit, /exit            Exit the CLI"
)

_SIMPLE_CMDS = {"/status": ("system_status", None), "/git": ("git_status", None), "/find": ("find_files", "query"), "/pack": ("build_context_pack", "goal"), "/recall": ("recall_memory", "query")}

def default_confirm(preview: str) -> bool:
    """Prompt the user to approve a write action."""
    if preview: print(preview)
    try: return input("Confirm write? [y/N]: ").strip().lower() in {"y", "yes"}
    except (EOFError, KeyboardInterrupt):
        print()
        return False

def build_runtime(config: Config | None = None, confirm_cb: ConfirmFn | None = None, memory: MemoryStore | None = None) -> tuple[Config, PermissionRegistry, OllamaClient]:
    """Initialize config, permission registry with default tools, and Ollama client."""
    cfg = config if config is not None else load_config()
    registry = PermissionRegistry(cfg.workspace_root, cfg.audit_log, confirm_cb=confirm_cb if confirm_cb is not None else default_confirm)
    register_default_tools(registry, cfg, memory=memory)
    return cfg, registry, OllamaClient(cfg.endpoint, cfg.model, cfg.num_ctx, cfg.num_predict, cfg.timeout_s)

def parse_tool_call(text: str) -> tuple[str, dict[str, Any]] | None:
    """Return (tool, args) if text is a strict raw JSON tool call, else None."""
    raw = text.strip()
    if not (raw.startswith("{") and raw.endswith("}")): return None
    try: data = json.loads(raw)
    except json.JSONDecodeError: return None
    if not isinstance(data, dict) or set(data.keys()) != {"tool", "args"}: return None
    tool, args = data["tool"], data["args"]
    return (tool.strip(), args) if isinstance(tool, str) and tool.strip() and isinstance(args, dict) else None

def _format_tool_result(res: dict[str, Any]) -> str:
    if res.get("ok"): return str(res.get("result", "")).strip() or "(empty result)"
    return f"[{res.get('status', 'error')}] {res.get('tool', 'tool')}: {res.get('error') or 'unknown error'}"

def _format_audit(entries: list[dict[str, Any]]) -> str:
    if not entries: return "No audit entries yet."
    lines = []
    for e in entries:
        d = str(e.get("detail", "")).replace("\n", " ").strip()
        d = d[:77] + "..." if len(d) > 80 else d
        lines.append(f"{e.get('timestamp', '?')} | {e.get('tool', '?')} [{e.get('level', '?')}] | {e.get('decision', '?')}/{e.get('outcome', '?')} | {d}")
    return "\n".join(lines)

def _prep_hindi_tts(text: str, cfg: Config) -> str:
    """Convert Roman Hinglish to phonetic Devanagari for Piper Hindi TTS."""
    raw = text.strip()
    if not raw:
        return text
    prompt = (
        "Convert this Roman Hinglish reply into natural phonetic Devanagari for Hindi TTS. "
        "Convert English words phonetically too (e.g., topic -> टॉपिक, Python -> पायथन). "
        "Output ONLY the converted text, nothing else."
    )
    tts_client = OllamaClient(cfg.endpoint, cfg.model, cfg.num_ctx, 180, cfg.timeout_s)
    res = tts_client.chat([{"role": "system", "content": prompt}, {"role": "user", "content": raw}], think=False)
    return res.content.strip() if res.ok and res.content.strip() else text

def _handle_slash(
    line: str,
    registry: PermissionRegistry,
    memory: MemoryStore | None = None,
    cfg: Config | None = None,
    chat_fn: Callable[[str], str] | None = None,
) -> tuple[bool, str]:
    parts = line.split(None, 1)
    cmd, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
    if cmd in {"/quit", "/exit"}: return True, "Bye."
    if cmd == "/help": return False, HELP_TEXT
    if cmd in _SIMPLE_CMDS:
        tool, key = _SIMPLE_CMDS[cmd]
        return (False, f"Usage: {cmd} <{key}>") if key and not arg else (False, _format_tool_result(registry.execute(tool, {key: arg} if key else {})))
    if cmd == "/remember":
        p = arg.split(None, 1)
        return (False, "Usage: /remember <category> <text>") if len(p) < 2 else (False, _format_tool_result(registry.execute("save_memory", {"category": p[0], "content": p[1]})))
    if cmd == "/memories":
        if memory is None: return False, "Memory store unavailable."
        try: rows = memory.list_memories(category=arg or None)
        except ValueError as exc: return False, f"[error] {exc}"
        return False, "\n".join(f"[#{m['id']}] ({m['category']}) {m['content']}" for m in rows) if rows else "No saved memories."
    if cmd == "/forget":
        try: mid = int(arg)
        except ValueError: return False, "Usage: /forget <id> (integer)"
        return False, _format_tool_result(registry.execute("delete_memory", {"id": mid}))
    if cmd == "/audit": return False, _format_audit(registry.read_audit(limit=15))
    if cmd in {"/voice", "/speak", "/talk"}:
        if cfg is None: return False, "Voice commands require config."
        from assistant.voice.session import speak_text, talk_once, voice_status
        if cmd == "/voice": return False, voice_status(cfg)
        if cmd == "/speak":
            if not arg: return False, "Usage: /speak <text>"
            return False, (f"[voice] {err}" if (err := speak_text(arg, cfg)) else "Spoke text.")
        if chat_fn is None: return False, "Voice talk unavailable."
        lang = arg.lower() or None
        if lang not in {None, "en", "hi", "hinglish"}: return False, "Usage: /talk [en|hi|hinglish]"
        prep = (lambda t: _prep_hindi_tts(t, cfg)) if lang in {"hi", "hinglish"} else None
        return False, talk_once(lang, cfg, chat_fn, speech_prep_fn=prep)
    return False, f"Unknown command: {cmd}. Type /help for options."

_VOICE_REPLY_HINT = (
    "Spoken voice turn: answer in 2-3 short natural sentences (no numbered lists or bullet points). "
    'If the transcript is garbled or unclear, reply only: "Thik se sunayi nahi diya, dubara bol do."'
)

def _handle_chat(text: str, memory: MemoryStore, registry: PermissionRegistry, client: OllamaClient, extra_system: str = "") -> str:
    mems = memory.search_memories(text, limit=3)
    mem_block = "\n\nRelevant memories:\n" + "\n".join(f"- [#{m['id']}] ({m['category']}) {m['content']}" for m in mems) if mems else ""
    extra_block = f"\n\n{extra_system}" if extra_system else ""
    sys_msg = SYSTEM_PROMPT + extra_block + mem_block
    messages = [{"role": "system", "content": sys_msg}, *memory.recent_turns(limit=4), {"role": "user", "content": text}]
    state, buf = "pending", []
    def on_token(chunk: str) -> None:
        nonlocal state
        if state == "stream":
            if chunk: print(chunk, end="", flush=True)
            return
        buf.append(chunk)
        if state == "json" or not (stripped := (combined := "".join(buf)).lstrip()): return
        state = "json" if stripped.startswith("{") else "stream"
        if state == "stream": print(combined, end="", flush=True); buf.clear()
    res: OllamaResult = client.chat_stream(messages, think=False, on_token=on_token)
    if not res.ok:
        print(f"{'\n' if state == 'stream' else ''}[offline/error] {res.error or 'model request failed'}")
        return ""
    if state == "stream": print(); note = res.content.strip()
    elif (call := parse_tool_call(res.content)) is not None:
        print(_format_tool_result(registry.execute(call[0], call[1]))); note = f"Ran tool {call[0]}."
    else: note = res.content.strip(); print(note)
    memory.add_turn("user", text); memory.add_turn("assistant", note)
    return note

def main(config: Config | None = None, confirm_cb: ConfirmFn | None = None) -> int:
    """Run the interactive terminal loop."""
    cfg = config if config is not None else load_config()
    memory = MemoryStore(cfg.memory_db_path)
    try:
        cfg, registry, client = build_runtime(config=cfg, confirm_cb=confirm_cb, memory=memory)
        chat_fn = lambda t: _handle_chat(t, memory, registry, client)
        voice_chat_fn = lambda t: _handle_chat(t, memory, registry, client, extra_system=_VOICE_REPLY_HINT)
        print(f"Personal AI Companion (working title) — model: {cfg.model} | Type /help or /quit")
        while True:
            try: line = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt): print("\nBye."); return 0
            if not line: continue
            if line.startswith("/"):
                should_exit, output = _handle_slash(line, registry, memory, cfg=cfg, chat_fn=voice_chat_fn)
                if output: print(output)
                if should_exit: return 0
            else: chat_fn(line)
    finally: memory.close()
