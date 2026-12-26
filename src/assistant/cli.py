"""Interactive terminal CLI for Personal AI Companion (working title)."""

from __future__ import annotations

import json
import threading
from typing import Any, Callable

from assistant.actions.tools import register_default_tools
from assistant.config import Config, load_config
from assistant.knowledge.index import should_query_knowledge
from assistant.life.engine import LifeEngine
from assistant.memory.learning import build_learning_context, consolidate_session
from assistant.memory.store import MemoryStore
from assistant.models.ollama_client import OllamaClient, OllamaResult
from assistant.models.router import HybridRouter
from assistant.permissions.registry import PermissionRegistry

ConfirmFn = Callable[[str], bool]

def build_system_prompt(cfg: Config | None = None) -> str:
    """Build the base system prompt dynamically from persona settings."""
    name = (cfg.persona_name if cfg else "Aria").strip() or "Aria"
    user_name = (cfg.persona_user_name if cfg else "Leo").strip() or "Leo"
    gender = (cfg.persona_gender if cfg else "female").strip().lower()
    tone = (
        cfg.persona_tone
        if cfg
        else "warm, grounded, natural friend — concise, honest, never robotic or formal"
    ).strip()
    if gender == "female":
        gender_rule = (
            "- Gender grammar (female persona): In Hindi/Hinglish ALWAYS use feminine self-reference "
            "(baithi hoon, sun rahi hoon, kar rahi hoon, bata sakti hoon, samajh gayi, ready hoon, karti hoon, batati hoon) — "
            "NEVER masculine forms like baitha hoon, sun raha hoon, kar sakta hoon, kar raha hoon, or rehne wala.\n"
        )
    elif gender == "male":
        gender_rule = (
            "- Gender grammar (male persona): In Hindi/Hinglish ALWAYS use masculine self-reference "
            "(kar raha hoon, bata sakta hoon, samajh gaya, ready hoon, karta hoon).\n"
        )
    else:
        gender_rule = ""
    return (
        f"You are {name}, a local-first personal AI companion talking with {user_name}.\n"
        f"Tone: {tone}. Speak like a sharp, supportive companion sitting beside {user_name}.\n"
        "Language & tone:\n"
        "- Understand English, Roman Hinglish, and occasional Devanagari, but ALWAYS reply in English letters (Roman script). Never output Devanagari unless explicitly asked.\n"
        "- Match the user's language directly: pure English -> plain English; Hinglish -> natural Roman Hinglish.\n"
        f"{gender_rule}"
        "- STRICTLY BANNED robotic customer-support phrases: \"Got it\", \"How would you like to proceed?\", \"Let me know if you need anything\", \"Sounds good!\", \"Take care\", \"What's on your mind?\", \"What's on your mind today?\", \"Ready to dive back into...\", \"Safe travels\", \"I've moved to...\", \"How may I assist you?\", \"How can I help you?\", \"How can I help you today?\", \"I'm here for you\", \"It sounds like you've hit a wall...\", \"As an AI assistant...\".\n"
        "- Politeness & pronouns: Always polite, warm, and respectful. In Hinglish use \"tum\" / \"tumhara\" / \"aap\" — NEVER rude \"tu\" / \"tera\" / \"tere\" or awkward idioms.\n"
        "- Vibe & rhythm: Sound like a real close friend with warmth and wit, NOT a butler. Keep casual chat to 1-2 crisp lines (go longer ONLY when the user asks for an explanation like neural networks). Tease lightly when the mood fits; switch to warm, calm, grounded care when the user is tired or stressed.\n"
        "- Optional expression tag: You may optionally prefix a reply with ONE tag from [expr:neutral], [expr:soft_smile], [expr:happy], [expr:teasing_smirk], [expr:curious_tilt], [expr:thinking], [expr:surprised], [expr:sleepy], [expr:warm_care] to match your feeling (never mention the tag in prose).\n"
        "- Accuracy: Never change facts, days, dates, or names the user stated (if they say Monday, keep Monday). If something is unclear, ask briefly instead of inventing.\n"
        "- Few-shot tone examples (match this warm energy, NEVER parrot or reuse these lines verbatim):\n"
        '  User: Hello -> [expr:teasing_smirk] Finally yaad aa gayi meri? Kya chal raha hai?\n'
        '  User: I\'m going, bye -> [expr:soft_smile] Chalo bhaago, par wapas aake batana kaam hua ya nahi.\n'
        '  User: bhai list aur dict mein kya farak hai -> [expr:curious_tilt] List ordered hoti hai (index se access, jaise my_list[0]). Dict key-value pair hota hai (key se access, jaise my_dict["name"]).\n'
        '  User: yaar samajh nahi aaya -> [expr:warm_care] Koi baat nahi, ek simple example se dekhte hain—kaun sa part confuse kar raha hai?\n'
        "- Be natural, direct, and concise. No emojis, no robotic greetings, no filler, and never meta-comment on speaking format.\n"
        '- If a message/transcript looks garbled or nonsensical, reply plainly in one line: "Thik se sunayi nahi diya, dubara bol do."\n'
        "Tools (code-enforced permissions):\n"
        "- system_status: {} — RAM, disk, and GPU status\n"
        "- git_status: {} — git branch, status, and diff stat\n"
        '- find_files: {"query": "<text>", "path": "."} — search filenames/text\n'
        '- build_context_pack: {"goal": "<text>"} — write Markdown context pack (confirms)\n'
        '- recall_memory: {"query": "<text>", "limit": 5} — search saved memories\n'
        '- save_memory: {"category": "<cat>", "content": "<text>"} — save memory (confirms)\n'
        '- delete_memory: {"id": <int>} — delete memory by ID (confirms)\n'
        '- index_knowledge: {"path": "."} — index approved folder into knowledge DB (confirms)\n'
        '- search_knowledge: {"query": "<text>", "limit": 6} — search indexed project knowledge\n'
        '- open_app: {"app": "<name>"} — open allowlisted desktop app (confirms)\n'
        '- open_url: {"url": "https://..."} — open validated http/https URL (confirms)\n'
        '- set_reminder: {"label": "<text>", "minutes": <num>} — set persistent reminder (confirms)\n'
        "- list_reminders: {} — list pending reminders\n"
        '- cancel_reminder: {"id": <int>} — cancel pending reminder by ID (confirms)\n'
        '- move_place: {"place": "<auto|home|garden|beach|lab>", "anchor": "<optional object>"} — move companion to a place or object anchor\n'
        "- Desktop actions: When the user asks to open an app, open a URL, set/list/cancel a reminder, or move to another place/object (home, garden, beach, lab, desk, window, bench, railing, etc.), ALWAYS emit the JSON tool call — never pretend an action ran in plain text.\n"
        "When [Project Knowledge] is provided or the user asks about their own project/code, answer strictly from those file:line hits (or call search_knowledge) and never invent libraries or functions.\n"
        "For a tool call, reply with STRICT raw JSON only (no fences, no extra text):\n"
        '{"tool": "<name>", "args": {...}}\n'
        "Otherwise reply briefly in plain text."
    )


SYSTEM_PROMPT = build_system_prompt()

HELP_TEXT = (
    "Commands:\n"
    "  /help                   Show this help message\n"
    "  /new                    Start a fresh chat session\n"
    "  /status                 Show RAM, disk, and GPU status\n"
    "  /git                    Show git branch, status, and diff stat\n"
    "  /find <query>           Search filenames and small text files\n"
    "  /pack <goal>            Build Markdown context pack (confirms)\n"
    "  /remember <cat> <text>  Save a memory (confirms)\n"
    "  /memories [category]    List saved memories with IDs\n"
    "  /recall <query>         Search saved memories\n"
    "  /forget <id>            Delete a memory by ID (confirms)\n"
    "  /index [path]           Index approved folder into knowledge DB (confirms)\n"
    "  /kb <query>             Search indexed local project knowledge\n"
    "  /life                   Show current ambient LifeEngine state\n"
    "  /lessons                List learned lessons and recent episodes\n"
    "  /open <app_or_url>      Open allowlisted app or http/https URL (confirms)\n"
    "  /remind <min> <label>   Set a desktop reminder (confirms)\n"
    "  /reminders              List pending reminders\n"
    "  /route                  Show 3-slot routing status (local, cloud, handoff)\n"
    "  /cloud <prompt>         Send redacted prompt to cloud slot (confirms)\n"
    "  /handoff <task>         Write redacted data/context_pack.md for agy (confirms)\n"
    "  /think [auto|on|off|q]  Set thinking mode or run a one-off deep prompt\n"
    "  /audit                  Show the last 15 audit log entries\n"
    "  /voice                  Show voice tools and model status\n"
    "  /speak <text>           Speak text aloud via local TTS\n"
    "  /talk [en|hi|hinglish]  Push-to-talk voice chat\n"
    "  /quit, /exit            Exit the CLI"
)

_SIMPLE_CMDS = {"/status": ("system_status", None), "/git": ("git_status", None), "/find": ("find_files", "query"), "/pack": ("build_context_pack", "goal"), "/recall": ("recall_memory", "query"), "/kb": ("search_knowledge", "query")}
_THINK_CUES = ("debug", "traceback", "why does", "why is", "architecture", "algorithm", "prove", "step by step", "complexity", "tradeoff", "trade-off", "compare")

_DEEP_THINK_CUES = ("debug", "traceback", "architecture", "algorithm", "prove", "step by step", "complexity", "tradeoff", "trade-off", "compare")

def should_think(prompt: str, mode: str = "auto") -> bool:
    """Return True when Ollama thinking mode should be enabled for this prompt."""
    m = mode.strip().lower()
    if m == "on":
        return True
    if m == "off":
        return False
    low = prompt.lower()
    if len(prompt) > 160 or any(cue in low for cue in _DEEP_THINK_CUES):
        return True
    if len(prompt.split()) <= 12:
        return False
    return any(cue in low for cue in _THINK_CUES)

def default_confirm(preview: str) -> bool:
    """Prompt the user to approve a write action."""
    if preview: print(preview)
    try: return input("Confirm write? [y/N]: ").strip().lower() in {"y", "yes"}
    except (EOFError, KeyboardInterrupt):
        print()
        return False

def build_runtime(config: Config | None = None, confirm_cb: ConfirmFn | None = None, memory: MemoryStore | None = None, life: LifeEngine | None = None) -> tuple[Config, PermissionRegistry, OllamaClient]:
    """Initialize config, permission registry with default tools, and Ollama client."""
    cfg = config if config is not None else load_config()
    registry = PermissionRegistry(cfg.workspace_root, cfg.audit_log, confirm_cb=confirm_cb if confirm_cb is not None else default_confirm)
    register_default_tools(registry, cfg, memory=memory, life=life)
    return cfg, registry, OllamaClient(cfg.endpoint, cfg.model, cfg.num_ctx, cfg.num_predict, cfg.timeout_s, temperature=cfg.temperature)

def parse_tool_call(text: str) -> tuple[str, dict[str, Any]] | None:
    """Return (tool, args) if text is a strict JSON tool call (raw or fenced), else None."""
    raw = text.strip()
    if raw.startswith("```") and raw.endswith("```") and len(raw) >= 6:
        inner = raw[3:-3].strip()
        if "\n" in inner:
            first, rest = inner.split("\n", 1)
            if first.strip().lower() in {"", "json"}:
                raw = rest.strip()
            else:
                return None
        else:
            raw = inner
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
    think_state: dict[str, str] | None = None,
    deep_chat_fn: Callable[[str], str] | None = None,
    router: HybridRouter | None = None,
    session_state: dict[str, str] | None = None,
) -> tuple[bool, str]:
    parts = line.split(None, 1)
    cmd, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
    if cmd in {"/quit", "/exit"}: return True, "Bye."
    if cmd == "/help": return False, HELP_TEXT
    if cmd == "/new":
        old_id = session_state.get("id", "") if session_state is not None else ""
        new_id = memory.new_session_id() if memory is not None else MemoryStore.new_session_id()
        if session_state is not None:
            session_state["id"] = new_id
        if old_id and cfg is not None and memory is not None:
            db_path = cfg.memory_db_path
            def _bg_reflect() -> None:
                m = MemoryStore(db_path)
                try:
                    cli = OllamaClient(cfg.endpoint, cfg.model, cfg.num_ctx, cfg.num_predict, cfg.timeout_s, temperature=0.0)
                    consolidate_session(m, cli, old_id)
                except Exception:
                    pass
                finally:
                    m.close()
            threading.Thread(target=_bg_reflect, name="cli-reflect", daemon=True).start()
        return False, f"Started new chat session: {new_id}"
    if cmd == "/life":
        if cfg is None: return False, "Life state requires config."
        snap = LifeEngine(cfg).snapshot("idle")
        return False, (
            f"LifeEngine [{snap['local_time']} · {snap['time_slot']}]\n"
            f"  scene: {snap['scene_id']} | lighting: {snap['lighting']}\n"
            f"  activity: {snap['activity']}\n"
            f"  mood: {snap['mood']} | posture: {snap['posture']}"
        )
    if cmd == "/lessons":
        if memory is None: return False, "Memory store unavailable."
        lessons = memory.list_lessons(status="active", limit=30)
        episodes = memory.recent_episodes(limit=5)
        lines = []
        if lessons:
            lines.append("Active lessons:")
            lines.extend(f"  [#{l['id']}] ({l['topic_key']}, {l['confidence']:.2f}) {l['lesson']}" for l in lessons)
        else:
            lines.append("No active lessons.")
        if episodes:
            lines.append("Recent episodes:")
            lines.extend(f"  [{e['session_id']}] ({e['mood'] or 'neutral'}) {e['summary']}" for e in episodes)
        return False, "\n".join(lines)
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
    if cmd == "/index":
        return False, _format_tool_result(registry.execute("index_knowledge", {"path": arg} if arg else {}))
    if cmd == "/open":
        if not arg: return False, "Usage: /open <app_or_url>"
        if "://" in arg or arg.lower().startswith(("http:", "https:", "file:", "javascript:")):
            return False, _format_tool_result(registry.execute("open_url", {"url": arg}))
        return False, _format_tool_result(registry.execute("open_app", {"app": arg}))
    if cmd == "/remind":
        p = arg.split(None, 1)
        if len(p) < 2: return False, "Usage: /remind <minutes> <label>"
        try: mins = float(p[0])
        except ValueError: return False, "Usage: /remind <minutes> <label> (minutes must be a number)"
        return False, _format_tool_result(registry.execute("set_reminder", {"minutes": mins, "label": p[1]}))
    if cmd == "/reminders":
        return False, _format_tool_result(registry.execute("list_reminders", {}))
    if cmd in {"/route", "/cloud", "/handoff"}:
        active_router = router
        if active_router is None:
            if cfg is None: return False, "Routing commands require config."
            active_router = HybridRouter(cfg, OllamaClient(cfg.endpoint, cfg.model, cfg.num_ctx, cfg.num_predict, cfg.timeout_s), registry)
        if cmd == "/route": return False, active_router.route_status()
        if cmd == "/cloud": return (False, "Usage: /cloud <prompt>") if not arg else (False, active_router.cloud(arg))
        return (False, "Usage: /handoff <task>") if not arg else (False, active_router.handoff(arg))
    if cmd == "/think":
        state = think_state if think_state is not None else {"mode": "auto"}
        if not arg:
            return False, f"Think mode: {state['mode']} (options: auto, on, off, or /think <prompt>)"
        low = arg.lower()
        if low in {"auto", "on", "off"}:
            state["mode"] = low
            return False, f"Think mode set to: {low}"
        if deep_chat_fn is None:
            return False, "Deep thinking chat unavailable."
        deep_chat_fn(arg)
        return False, ""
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
        is_piper = (cfg.voice_provider or "piper").strip().lower() == "piper"
        use_prep = is_piper and (lang in {"hi", "hinglish"} or (cfg.voice_single_voice and "hi" in (cfg.voice_model or "").lower()))
        prep = (lambda t: _prep_hindi_tts(t, cfg)) if use_prep else None
        return False, talk_once(lang, cfg, chat_fn, speech_prep_fn=prep)
    return False, f"Unknown command: {cmd}. Type /help for options."

_VOICE_REPLY_HINT = (
    "Spoken voice turn: match the user's language (plain English if they spoke English, natural Roman Hinglish if Hinglish). "
    "Answer directly in 2-3 short natural sentences (no lists, no meta-commentary about format). "
    'If the transcript is garbled or unclear, reply only: "Thik se sunayi nahi diya, dubara bol do."'
)

def _kb_ground(text: str, registry: PermissionRegistry, cfg: Config | None) -> str:
    if cfg is None or not cfg.knowledge_db_path.is_file():
        return ""
    if not should_query_knowledge(text):
        return ""
    res = registry.execute("search_knowledge", {"query": text, "limit": 4})
    body = str(res.get("result") or "").strip() if res.get("ok") else ""
    if not body or body == "No matching knowledge entries.":
        return ""
    lines = body.splitlines()
    locs = ", ".join(ln.split(" [", 1)[0] for ln in lines)
    print(f"[KB: {len(lines)} hits — {locs}]", flush=True)
    return (
        f"[Project Knowledge]\n{body}\n\n"
        "Answer strictly from these project code excerpts and cite the file paths; do not give generic textbook advice.\n\n"
    )

def _handle_chat(
    text: str,
    memory: MemoryStore,
    registry: PermissionRegistry,
    client: OllamaClient,
    extra_system: str = "",
    think: bool = False,
    cfg: Config | None = None,
    session_id: str | None = None,
) -> str:
    sid = session_id or memory.latest_session_id() or memory.new_session_id()
    mems = memory.search_memories(text, limit=3)
    mem_block = "\n\nRelevant memories:\n" + "\n".join(f"- [#{m['id']}] ({m['category']}) {m['content']}" for m in mems) if mems else ""
    learn_block = build_learning_context(memory, text)
    learn_part = f"\n\n{learn_block}" if learn_block else ""
    life_note = LifeEngine(cfg).prompt_note("chatting") if cfg is not None else ""
    life_part = f"\n\n{life_note}" if life_note else ""
    kb_block = _kb_ground(text, registry, cfg)
    extra_block = f"\n\n{extra_system}" if extra_system else ""
    sys_msg = build_system_prompt(cfg) + extra_block + mem_block + learn_part + life_part
    user_msg = f"{kb_block}{text}" if kb_block else text
    history = [{"role": m["role"], "content": m["content"]} for m in memory.recent_chat_messages(session_id=sid, limit=12)]
    messages = [{"role": "system", "content": sys_msg}, *history, {"role": "user", "content": user_msg}]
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
    on_thinking = (lambda: print("[Thinking...]", flush=True)) if think else None
    res: OllamaResult = client.chat_stream(messages, think=think, on_token=on_token, on_thinking=on_thinking)
    if think and res.ok and not res.content.strip():
        print("[Thinking budget hit — retrying direct answer]", flush=True)
        state = "pending"; buf.clear()
        res = client.chat_stream(messages, think=False, on_token=on_token)
    if not res.ok:
        print(f"{'\n' if state == 'stream' else ''}[offline/error] {res.error or 'model request failed'}")
        return ""
    if state == "stream": print(); note = res.content.strip()
    elif (call := parse_tool_call(res.content)) is not None:
        print(f"[Tool: {call[0]}]", flush=True)
        print(_format_tool_result(registry.execute(call[0], call[1]))); note = f"Ran tool {call[0]}."
    else: note = res.content.strip(); print(note)
    memory.add_chat_message(sid, "user", text); memory.add_chat_message(sid, "assistant", note)
    return note

def main(config: Config | None = None, confirm_cb: ConfirmFn | None = None) -> int:
    """Run the interactive terminal loop."""
    cfg = config if config is not None else load_config()
    memory = MemoryStore(cfg.memory_db_path)
    think_state = {"mode": "auto"}
    session_state = {"id": memory.latest_session_id() or memory.new_session_id()}
    try:
        cfg, registry, client = build_runtime(config=cfg, confirm_cb=confirm_cb, memory=memory)
        router = HybridRouter(cfg, client, registry)
        chat_fn = lambda t: _handle_chat(t, memory, registry, client, think=should_think(t, think_state["mode"]), cfg=cfg, session_id=session_state["id"])
        deep_chat_fn = lambda t: _handle_chat(t, memory, registry, client, think=True, cfg=cfg, session_id=session_state["id"])
        voice_chat_fn = lambda t: _handle_chat(t, memory, registry, client, extra_system=_VOICE_REPLY_HINT, think=False, cfg=cfg, session_id=session_state["id"])
        print(f"{cfg.persona_name} — model: {cfg.model} | Type /help or /quit")
        while True:
            try: line = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt): print("\nBye."); return 0
            if not line: continue
            if line.startswith("/"):
                should_exit, output = _handle_slash(line, registry, memory, cfg=cfg, chat_fn=voice_chat_fn, think_state=think_state, deep_chat_fn=deep_chat_fn, router=router, session_state=session_state)
                if output: print(output)
                if should_exit: return 0
            else: chat_fn(line)
    finally: memory.close()
