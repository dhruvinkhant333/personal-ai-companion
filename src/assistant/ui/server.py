"""Loopback-only stdlib HTTP + SSE bridge for the local companion desktop UI."""

from __future__ import annotations

import copy, importlib.util, json, os, queue, re, secrets, shutil, sqlite3, subprocess, sys, tempfile, threading, time
from contextlib import closing
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse
from assistant.actions.desktop import ReminderScheduler
from assistant.cli import _VOICE_REPLY_HINT, build_runtime, build_system_prompt, parse_tool_call, should_think, should_think_voice
from assistant.config import Config, load_config
from assistant.knowledge.index import should_query_knowledge
from assistant.life.engine import LifeEngine, resolve_anchor_alias
from assistant.life.vibe import analyze_turn_vibe, build_expression_timeline, format_vibe_note
from assistant.memory.hints import detect_memory_candidate
from assistant.memory.learning import build_learning_context, consolidate_session
from assistant.memory.store import MemoryStore
from assistant.models.ollama_client import OllamaClient
from assistant.ui.envelope import (
    strip_expression_tags as _strip_expr_global,
)
from assistant.ui.intent_router import detect_typed_voice_mode, is_speech_negated, route_turn_intent

STATIC_DIR = Path(__file__).resolve().parent / "static"
_TOKEN_TAG = "__COMPANION_TOKEN__"
_AVATAR_EXTS = (".png", ".jpg", ".webp")
_SCENE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
_MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".mjs": "application/javascript; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".vrm": "model/gltf-binary", ".vrma": "model/gltf-binary", ".glb": "model/gltf-binary"}
EmitFn = Callable[[str, dict[str, Any]], None]

_LANG_RULES = {
    "en": "STRICT REPLY LANGUAGE: Reply ONLY in clear, natural English. Do NOT use Hindi or Hinglish words.",
    "hinglish": (
        "STRICT REPLY LANGUAGE: Reply ONLY in casual Roman-script Hinglish (Hindi + English mix in English letters, never Devanagari). "
        "Aria is strictly female (sun rahi hoon, kar rahi hoon, samjhati hoon, baithi hoon — never sun raha hoon or baitha hoon). "
        "Use natural polite tum grammar (tum thak gaye ho, tumne kaha — never broken tum thak gaya ho or main reply ki)."
    ),
}

_LANG_INLINE_TAGS = {
    "en": "\n[Reply ONLY in short, natural English. Never meta-comment about switching languages.]",
    "hinglish": "\n[Reply ONLY in short, natural Roman Hinglish: female self-verbs (sun rahi hoon, kar rahi hoon, samjhati hoon) and natural polite tum grammar (tum thak gaye ho, tumne kaha). Never meta-comment about switching languages.]",
}
_VOICE_STOP_RE = re.compile(r"^(?:aria[, ]+|please\s+|ok(?:ay)?[, ]+)*(?:ruk\s+ja(?:o|iye)?|ruko|stop|chup(?:\s+ho\s+ja(?:o|iye)?)?|bas\s+kar(?:o|do)?|quiet|shant)[.!?\s]*$", re.IGNORECASE)


_EXPLICIT_HINGLISH_RE = re.compile(
    r"\b(?:hinglish\s+(?:me|mein|m)\b|hindi\s+(?:me|mein|m)\b|in\s+hinglish\b|in\s+hindi\b|"
    r"(?:reply|speak|explain|tell|talk|answer)\s+(?:in\s+)?(?:hinglish|hindi)\b|"
    r"hinglish\s+(?:bolo|sunao|batao|samjhao)\b|hindi\s+(?:bolo|sunao|batao|samjhao)\b)",
    re.IGNORECASE,
)
_EXPLICIT_ENGLISH_RE = re.compile(
    r"\b(?:in\s+english\b|english\s+(?:me|mein|m)\b|(?:reply|speak|explain|tell|talk|answer)\s+(?:only\s+)?in\s+english\b|"
    r"only\s+english\b|english\s+(?:bolo|sunao|batao|samjhao)\b)",
    re.IGNORECASE,
)
_HINGLISH_STRONG_RE = re.compile(
    r"\b(?:yaar|bhai|tum|tumhara|tumko|aap|kya|kaise|kyun|kyu|kyunki|bolo|bol|bolti|bolna|"
    r"sunao|suno|sunayi|thak|karta|karti|karunga|karungi|karo|karna|karne|hai|hain|nahi|naa?|"
    r"achha|acha|accha|arre|arey|ruko|baat|samjha|samjhao|samajh|batao|batana|batati|"
    r"mera|meri|mere|mujhe|mujhko|toh|lekin|aur|bhi|ab|abhi|thi|tha|hoon|hu|raha|rahi|rahe|"
    r"ho\s+gaya|ho\s+gayi|kholo|bulao|chalo|jao|aao|paas|wapas|sirf|likh|farak|mood\s+kharab|"
    r"dimag\s+kharab|thoda|bahut|zyada|pareshan|mast|maza|pakka|dobara|phir\s+se|kuch|yahan)\b",
    re.IGNORECASE,
)
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def _norm_lang(raw: Any, default: str = "en") -> str:
    val = str(raw or "").strip().lower()
    return val if val in _LANG_RULES else default


def _norm_req_lang(raw: Any, default: str = "auto") -> str:
    val = str(raw or "").strip().lower()
    return val if val in {"auto", "en", "hinglish"} else default


def resolve_reply_language(
    user_text: str,
    requested_lang: str = "auto",
    detected_stt_lang: str | None = None,
) -> str:
    """Resolve reply language ('en'|'hinglish'): explicit request > manual pill > auto mirror."""
    raw = str(user_text or "").strip()
    if raw:
        m_hi = _EXPLICIT_HINGLISH_RE.search(raw)
        m_en = _EXPLICIT_ENGLISH_RE.search(raw)
        if m_hi and (not m_en or m_hi.start() >= m_en.start()):
            return "hinglish"
        if m_en:
            return "en"
    req = _norm_req_lang(requested_lang, default="auto")
    if req in {"en", "hinglish"}:
        return req
    if _DEVANAGARI_RE.search(raw) or _HINGLISH_STRONG_RE.search(raw):
        return "hinglish"
    if str(detected_stt_lang or "").strip().lower() == "hi":
        return "hinglish"
    return "en"


def _lang_rule(lang: str) -> str:
    return _LANG_RULES[_norm_lang(lang)]


def _lang_inline_tag(lang: str) -> str:
    return _LANG_INLINE_TAGS[_norm_lang(lang)]


_APP_ALIASES = {"vs code": "vscode", "code": "vscode", "file manager": "files", "explorer": "files", "calc": "calculator"}
_EXPLICIT_OPEN_EN_RE = re.compile(r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+|my\s+)?([a-z][a-z0-9 _-]{1,24})[.!]*$", re.IGNORECASE)
_EXPLICIT_OPEN_HI_RE = re.compile(r"^(?:please\s+)?([a-z][a-z0-9 _-]{1,24})\s+(?:khol(?:o|\s+do)?|open\s+kar(?:o|\s+do)?)[.!]*$", re.IGNORECASE)


_CAMERA_CLOSE_CLAUSE_RE = re.compile(
    r"(?:please\s+|thoda\s+)?"
    r"(?:come\s+closer?(?:\s+to\s+me)?|zoom\s+in|close\s*-?\s*up|"
    r"paas\s+aa(?:o|iye)?|pass\s+aa(?:o|iye)?|idhar\s+aa(?:o|iye)?|samne\s+aa(?:o|iye)?|kareeb\s+aa(?:o|iye)?|thoda\s+paas)",
    re.IGNORECASE,
)
_CAMERA_ROOM_CLAUSE_RE = re.compile(
    r"(?:please\s+)?"
    r"(?:go\s+back(?:\s+to\s+(?:your|the)\s+spot)?|step\s+back|zoom\s+out|back\s+to\s+(?:the\s+)?room|room\s+view|"
    r"wapas\s+ja(?:o|iye)?|apni\s+jagah\s+ja(?:o|iye)?|peeche\s+ja(?:o|iye)?|door\s+ja(?:o|iye)?)",
    re.IGNORECASE,
)
_CAMERA_CLOSE_RE = _CAMERA_CLOSE_CLAUSE_RE
_CAMERA_ROOM_RE = re.compile(
    r"^(?:hey\s+|aria[, ]+|please\s+|ok(?:ay)?[, ]+)*(?:" + _CAMERA_ROOM_CLAUSE_RE.pattern + r")[.!?\s]*$",
    re.IGNORECASE,
)
_REPEAT_SPEAK_RE = re.compile(
    r"^(?:hey\s+|aria[, ]+|please\s+|ok(?:ay)?[, ]+|yaar[, ]+)*"
    r"(?:(?:again|agian|agin)\s+(?:speak|speek)(?:\s+(?:it|that))?"
    r"|(?:speak|speek)(?:\s+(?:it|that|this))?(?:\s+(?:again|agian|agin|aloud|out\s+loud))?"
    r"|say\s+(?:that|it)(?:\s+(?:again|agian|agin))?"
    r"|read\s+(?:it|that)(?:\s+(?:aloud|again|agian|out\s+loud))?"
    r"|repeat(?:\s+(?:that|it))?(?:\s+(?:again|agian))?"
    r"|bol\s+ke\s+(?:batao|sunao)"
    r"|bol\s+kar\s+(?:batao|sunao)"
    r"|dobara\s+bolo"
    r"|phir\s+se\s+bolo"
    r"|wapas\s+bolo"
    r"|isko\s+bol\s+ke\s+(?:batao|sunao))[.!?\s]*$",
    re.IGNORECASE,
)
_SPEAK_EXACT_RE = re.compile(
    r"^(?:hey\s+|aria[, ]+|please\s+|ok(?:ay)?[, ]+|yaar[, ]+)*"
    r"(bol\s+(?:ke|kar)\s+dikhao|speak|speek|say)\b([:\s,]+)(.+?)[.!?\s]*$",
    re.IGNORECASE,
)
_SPEAK_EXACT_MARK_RE = re.compile(r"(?:\b(?:only|just|like|word|aloud|out\s+loud)\b|['\":])", re.IGNORECASE)
_SPEAK_EXACT_GREET_ONLY = frozenset({"hi", "hello", "hey", "yo", "bye", "thanks", "ok", "okay", "gm", "gn"})
_SPEAK_EXACT_BLOCK_START = frozenset({
    "about", "what", "why", "how", "when", "where", "who", "which",
    "something", "anything", "me", "to", "with", "in", "for", "of", "on",
    "if", "whether", "you", "your", "more", "less", "it", "that", "this",
    "again", "agian", "agin", "aloud", "out",
})
_SPEAK_REPLY_CLAUSE_RE = re.compile(
    r"\b(?:bol\s+(?:ke|kar)\s+(?:batao|sunao|dikhao)|batao\s+bol\s+kar|"
    r"read\s+(?:it\s+|that\s+|this\s+)?aloud|"
    r"(?:speak|speek)\s+(?:it|that|this|aloud|out\s+loud)(?:\s+(?:again|agian|agin))?|"
    r"answer\s+out\s+loud|out\s+loud|aloud)\b",
    re.IGNORECASE,
)
_SPEAK_PROMPT_RE = _SPEAK_REPLY_CLAUSE_RE
_TRIVIAL_REPEAT_RE = re.compile(
    r"^(?:aa\s+gayi\s+paas|i'm\s+(?:already\s+)?right\s+here|right\s+here\b|heading\s+back|"
    r"theek\s+hai,\s+apni\s+jagah|nothing\s+to\s+repeat|sent\s+\S+\s+back\.|"
    r"okay,\s+cancelled|theek\s+hai,\s+cancel|done,\s+i\s+opened|ho\s+gaya,\s+maine)",
    re.IGNORECASE,
)


def _clean_clause_text(text: str) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = re.sub(r"^(?:(?:hey|aria|please|ok|okay|and|aur|with|then|also)\b[,:\s-]*|[,:\s-]+)+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"(?:[,:\s-]+|\b(?:and|aur|with|then|also|please)\b)+$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^[,.\s!?]+|[,.\s!?]+$", "", s).strip()
    return s


def _clean_exact_spoken_text(raw_target: str) -> str:
    t = str(raw_target or "").strip().strip('"\'`')
    t = re.sub(r"^(?:only|just|like|the\s+word|word|aloud|out\s+loud)\s+", "", t, flags=re.IGNORECASE)
    t = re.sub(r"^(?:only|just|like|the\s+word|word|aloud|out\s+loud)\s+", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+(?:word|only|aloud|out\s+loud|please|pls)$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+(?:word|only|aloud|out\s+loud|please|pls)$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"^[,.\s!?]+|[,.\s!?]+$", "", t).strip().strip('"\'`')
    if not t:
        return ""
    return t[0].upper() + t[1:] if t[0].islower() else t


def parse_turn_directives(text: str) -> dict[str, Any]:
    """Parse composable camera & speak directives from any EN/Hinglish user turn."""
    raw = str(text or "").strip()
    camera: str | None = None
    rem = raw
    m_room = _CAMERA_ROOM_CLAUSE_RE.search(rem)
    m_close = _CAMERA_CLOSE_CLAUSE_RE.search(rem)
    if m_room is not None and (m_close is None or m_room.start() <= m_close.start()):
        camera = "room"
        rem = (rem[:m_room.start()] + " " + rem[m_room.end():]).strip()
    elif m_close is not None:
        camera = "closeup"
        rem = (rem[:m_close.start()] + " " + rem[m_close.end():]).strip()
    if camera is not None:
        rem = _clean_clause_text(rem)
    else:
        rem = re.sub(r"\s+", " ", rem).strip()

    speak_mode: str | None = None
    speak_text = ""
    if rem:
        if _REPEAT_SPEAK_RE.match(rem):
            speak_mode = "repeat_last"
            rem = ""
        else:
            m_exact = _SPEAK_EXACT_RE.match(rem)
            if m_exact is not None:
                verb, sep, after = m_exact.group(1).lower(), m_exact.group(2), m_exact.group(3).strip()
                first_tok = (after.split()[0].lower().strip(",:;.!?") if after.split() else "")
                has_mark = bool(_SPEAK_EXACT_MARK_RE.search(sep + after))
                is_bare_greet = (verb == "say" and not has_mark and after.lower().strip(",.!?'\"") in _SPEAK_EXACT_GREET_ONLY)
                if first_tok and first_tok not in _SPEAK_EXACT_BLOCK_START and not is_bare_greet:
                    cand = _clean_exact_spoken_text(after)
                    if cand and len(cand.split()) <= 16:
                        speak_mode = "say_exact"
                        speak_text = cand
                        rem = ""
            if speak_mode is None and _SPEAK_REPLY_CLAUSE_RE.search(rem):
                stripped = _clean_clause_text(_SPEAK_REPLY_CLAUSE_RE.sub(" ", rem))
                if stripped:
                    speak_mode = "speak_reply"
                    rem = stripped
                else:
                    speak_mode = "repeat_last"
                    rem = ""

    return {
        "camera": camera,
        "speak_mode": speak_mode,
        "speak_text": speak_text,
        "remaining_text": rem,
    }


def _find_last_substantive_reply(hist: list[dict[str, Any]]) -> str:
    """Pick the most recent substantive assistant reply, skipping trivial camera/ack lines."""
    asst = [
        str(m.get("content") or "").strip()
        for m in reversed(hist)
        if m.get("role") == "assistant" and str(m.get("content") or "").strip()
    ]
    if not asst:
        return ""
    for txt in asst:
        if not _TRIVIAL_REPEAT_RE.match(txt) and len(txt) > 40:
            return txt
    for txt in asst:
        if not _TRIVIAL_REPEAT_RE.match(txt):
            return txt
    return asst[0]


def _intent_from_directives(text: str, *, is_voice_turn: bool = False) -> dict[str, Any]:
    """Deterministic fallback adapter for route_turn_intent when Ollama is unavailable/mocked."""
    d = parse_turn_directives(text)
    sm = d["speak_mode"] or ("speak_reply" if is_voice_turn else "none")
    cam = d["camera"] or "keep"
    rem = d["remaining_text"]
    if not rem and (cam == "keep" and sm in {"none", "speak_reply"}):
        rem = str(text or "").strip()
    return {
        "speak_mode": sm,
        "say_text": d["speak_text"],
        "camera": cam,
        "move_place": "",
        "move_anchor": "",
        "clean_prompt": rem,
    }


def _detect_camera_intent(text: str) -> str | None:
    return parse_turn_directives(text)["camera"]


def _detect_repeat_speak_intent(text: str) -> bool:
    return parse_turn_directives(text)["speak_mode"] == "repeat_last"


def _detect_speak_with_prompt(text: str) -> bool:
    return parse_turn_directives(text)["speak_mode"] in {"speak_reply", "say_exact"}


def infer_expression(reply_text: str, user_text: str = "") -> str:
    """Deterministic fallback emotion classifier when the LLM omits [expr:...]."""
    rep = str(reply_text or "").strip().lower()
    usr = str(user_text or "").strip().lower()
    combined = f"{rep} {usr}"
    if any(w in usr for w in ("tired", "sad", "stuck", "frustrated", "exhausted", "thak", "bura", "stress", "stressed", "upset", "anxious")) or any(
        w in rep for w in ("koi baat nahi", "i'm here", "take a break", "rest", "chinta mat", "tough", "sorry to hear", "don't worry")
    ):
        return "warm_care"
    if any(w in rep for w in ("haha", "lol", "nice try", "gotcha", "challenge", "cheeky", "roast", "wink", "boom", "mast", "arre wah", "joke", "funny")):
        return "teasing_smirk"
    if any(w in rep for w in ("whoa", "wow", "no way", "oh!", "arre!", "wait what", "amazing", "awesome")) or (rep.count("!") >= 1 and len(rep) < 90):
        return "surprised"
    if any(w in rep for w in ("hmm", "ruko", "ek second", "one sec", "let me think", "sochne do")):
        return "thinking"
    if "?" in rep or any(w in rep for w in ("because", "here's how", "basically", "step ", "means", "dekhte hain", "samjho", "batati hoon", "first,")):
        return "curious_tilt"
    if any(w in rep for w in ("yay", "great", "glad", "love", "happy", "perfect", "done", "shandar", "badhiya")):
        return "happy"
    return "soft_smile"


def _detect_entity_intent(text: str, life: LifeEngine) -> tuple[str, str, bool] | None:
    """Detect EN/Hinglish summon, portal bring, or portal dismiss commands.

    Returns (action, entity_id, switch_world) where action in {'summon','portal_bring','portal_dismiss'}.
    """
    raw = text.strip()
    if not raw:
        return None
    low = raw.lower()
    ents = life.entities.list_entities()
    def _find_ent(frag: str = "") -> dict[str, Any] | None:
        hay = frag.lower() if frag else low
        for ent in ents:
            for al in ent["aliases"]:
                if re.search(rf"\b{re.escape(al)}\b", hay):
                    return ent
        return None
    # Portal dismiss: "Send Paladin back" / "Paladin wapas jao" / "Dismiss Mochi"
    if re.search(r"\b(?:send|dismiss|put)\b", low) and re.search(r"\b(?:back|home|away|dismiss)\b", low) or re.search(r"\bwapas\s+ja(?:o|iye)?\b", low):
        if (ent := _find_ent()) is not None:
            return ("portal_dismiss", ent["id"], False)
    # Portal bring: "Bring Paladin here" / "Aria ko lab mein bulao" / "Bring Mochi through the portal"
    if re.search(r"\b(?:bring|invite|summon)\b.{1,36}\b(?:here|portal|over|in)\b", low) or re.search(r"\b(?:bula(?:o|lo)?|la(?:o|do)?)\b", low):
        if (ent := _find_ent()) is not None:
            return ("portal_bring", ent["id"], False)
    # Direct address/summon: "Hey Paladin ..." / "Paladin help me ..." / "Switch to Paladin"
    m_addr = re.match(r"^(?:hey|hi|yo|ok(?:ay)?|switch\s+to|talk\s+to|call)\s+([a-z0-9_-]+)\b", low)
    if m_addr and (ent := _find_ent(m_addr.group(1))) is not None:
        if ent["id"] != life.active_speaker or m_addr.group(0).startswith(("switch", "talk", "call")):
            stay_here = bool(re.search(r"\b(?:here|yahan)\b", low))
            return ("summon", ent["id"], not stay_here)
    first_tok = low.split()[0].strip(",.:!?") if low.split() else ""
    if first_tok and (ent := _find_ent(first_tok)) is not None:
        if ent["id"] != life.active_speaker:
            stay_here = bool(re.search(r"\b(?:here|yahan)\b", low))
            return ("summon", ent["id"], not stay_here)
    return None


def _cfg_with(cfg: Config, **overrides: Any) -> Config:
    """Clone a frozen Config with explicit overrides without re-running JSON __post_init__."""
    clone = copy.copy(cfg)
    for key, val in overrides.items():
        object.__setattr__(clone, key, val)
    return clone


def _entity_system_prompt(cfg: Config, entity: dict[str, Any]) -> str:
    """Build a persona-safe system prompt tailored to the active entity."""
    if entity["id"] == "aria":
        return build_system_prompt(cfg)
    if entity["kind"] == "pet":
        return (
            f"You are {entity['name']}, a playful companion pet ({entity['persona']}). "
            "Respond in 1 tiny affectionate line (max ~15 words). Never write code, lists, or system actions."
        )
    ent_cfg = _cfg_with(
        cfg,
        persona_name=entity["name"],
        persona_gender=entity.get("gender") or "neutral",
        persona_tone=entity["persona"],
    )
    return build_system_prompt(ent_cfg)


def _entity_voice_cfg(cfg: Config, entity: dict[str, Any]) -> tuple[Config, bool]:
    """Return (per-turn Config with entity voice overrides, skip_tts bool)."""
    vc = entity.get("voice") or {}
    prov = str(vc.get("provider") or cfg.voice_provider or "edge").strip().lower()
    if prov == "none":
        return cfg, True
    if entity.get("id") == "aria" and (cfg.voice_provider or "").strip().lower() == "piper":
        return cfg, False
    model = str(vc.get("voice_id") or "").strip() or cfg.voice_model
    rate = str(vc.get("rate") or "").strip() or cfg.voice_rate
    return _cfg_with(cfg, voice_provider=prov, voice_model=model, voice_rate=rate), False


def _detect_explicit_app_request(text: str, apps_map: dict[str, list[str]]) -> tuple[str, dict[str, Any]] | None:
    raw = text.strip()
    if not raw or "?" in raw:
        return None
    m = _EXPLICIT_OPEN_EN_RE.match(raw) or _EXPLICIT_OPEN_HI_RE.match(raw)
    if m is None:
        return None
    target = " ".join(m.group(1).strip().lower().split())
    target = _APP_ALIASES.get(target, target)
    return ("open_app", {"app": target}) if target in apps_map else None


_PLACE_GO_EN_RE = re.compile(
    r"^(?:hey\s+|aria[, ]+|please\s+|ok(?:ay)?[, ]+)?"
    r"(?:let'?s\s+go(?:\s+back)?\s+(?:to\s+)?(?:the\s+|your\s+|my\s+)?|"
    r"go(?:\s+back)?\s+(?:to\s+)?(?:the\s+|your\s+|my\s+)?|"
    r"switch(?:\s+scene|\s+world|\s+place)?\s+to\s+(?:the\s+|your\s+|my\s+)?|"
    r"move(?:\s+over)?\s+to\s+(?:the\s+|your\s+|my\s+)?|"
    r"take\s+me\s+to\s+(?:the\s+|your\s+|my\s+)?|"
    r"head\s+(?:over\s+)?to\s+(?:the\s+|your\s+|my\s+)?|"
    r"sit\s+(?:at|on|by)\s+(?:the\s+|your\s+|my\s+)?|"
    r"stand\s+(?:at|on|by)\s+(?:the\s+|your\s+|my\s+)?|"
    r"relax\s+(?:at|on|by)\s+(?:the\s+|your\s+|my\s+)?|"
    r"lie\s+(?:down\s+)?on\s+(?:the\s+|your\s+|my\s+)?)"
    r"([a-z0-9][a-z0-9 _-]{1,36}?)[.!]*$",
    re.IGNORECASE,
)
_PLACE_GO_HI_RE = re.compile(
    r"^(?:hey\s+|aria[, ]+|please\s+|chalo\s+|to\s+)?"
    r"([a-z0-9][a-z0-9 _-]{1,32}?)\s+"
    r"(?:(?:pe|par|mein|me|ko|ki\s+taraf)\s+)?"
    r"(?:chalo|chal|jao|ja|aao|aa\s+jao|baith(?:o|\s+jao)?|baeth(?:o|\s+jao)?|peth(?:o|\s+jao)?|khade\s+ho(?:\s+jao)?|shift\s+ho(?:\s+jao)?|move\s+kar(?:o|do)?)[.!]*$",
    re.IGNORECASE,
)


_ANCHOR_ALIASES = {
    "lounge": "bed", "lounge spot": "bed", "couch": "bed", "sofa": "bed",
    "study": "desk", "study desk": "desk", "study table": "desk", "table": "desk",
    "chair": "desk", "kursi": "desk", "cher": "desk", "khidki": "window",
}
_FILLER_LEAD_RE = re.compile(r"^(?:(?:to|the|my|your|woh|wo|us|apni|apne|thoda)\s+)+", re.IGNORECASE)


def _match_anchor(target: str, anchors: list[dict[str, Any]]) -> dict[str, Any] | None:
    t = _FILLER_LEAD_RE.sub("", " ".join(target.lower().replace("_", " ").split())).strip()
    if not t:
        return None
    hit = resolve_anchor_alias(t, anchors)
    if hit is not None:
        return hit
    t_alias = _ANCHOR_ALIASES.get(t, t)
    for a in anchors:
        aid = a["id"].lower().replace("_", " ")
        lbl = a["label"].lower().replace("_", " ")
        if t in (aid, lbl) or t_alias in (aid, lbl) or (len(t) >= 3 and t in lbl.split()):
            return a
    return None


def _detect_explicit_place_request(text: str, life: LifeEngine) -> tuple[str, dict[str, Any]] | None:
    raw = text.strip()
    if not raw or "?" in raw:
        return None
    m = _PLACE_GO_EN_RE.match(raw) or _PLACE_GO_HI_RE.match(raw)
    if m is None:
        return None
    target = " ".join(m.group(1).strip().lower().replace("_", " ").split())
    if not target:
        return None
    if target in {"auto", "auto routine", "routine", "life routine"}:
        return ("move_place", {"place": "auto"})
    places = life.list_places()
    # Match exact place id/label first
    for p in places:
        pid = p["id"].lower()
        lbl = p["label"].lower()
        if target == pid.replace("_", " ") or target == lbl or target == pid:
            return ("move_place", {"place": p["id"]})
    # Match anchor in active place first, then any other place
    cur_pid = life.snapshot().get("place_id")
    ordered = sorted(places, key=lambda p: 0 if p["id"] == cur_pid else 1)
    for p in ordered:
        hit = _match_anchor(target, p.get("anchors", []))
        if hit is not None:
            return ("move_place", {"place": p["id"], "anchor": hit["id"]})
    return None


def _short_voice_tool_reply(name: str, args: dict[str, Any], tres: dict[str, Any], lang: str) -> str:
    hi = _norm_lang(lang) == "hinglish"
    status = str(tres.get("status", "ok" if tres.get("ok") else "error"))
    if status == "denied":
        return "Theek hai, cancel kar diya." if hi else "Okay, cancelled."
    if not tres.get("ok"):
        err = str(tres.get("error") or status).strip()
        if name == "open_app":
            app = str(args.get("app") or "app")
            return f"{app} nahi khul paya: {err}" if hi else f"I couldn't open {app}: {err}"
        return f"{name} nahi chal paya: {err}" if hi else f"Couldn't run {name}: {err}"
    if name == "open_app":
        app = str(args.get("app") or "app")
        return f"Ho gaya, maine {app} khol diya." if hi else f"Done, I opened {app}."
    if name == "open_url":
        return "Link khol diya." if hi else "Opened the link."
    if name == "set_reminder":
        label = str(args.get("label") or "reminder").strip()
        return f"Done, {label} ka reminder set kar diya." if hi else f"Done, reminder set for {label}."
    if name == "cancel_reminder":
        return "Reminder cancel kar diya." if hi else "Cancelled that reminder."
    if name == "move_place":
        anc = str(args.get("anchor") or args.get("place") or "").strip().lower()
        if anc in {"desk", "study_desk", "chair", "kursi", "cher", "study", "table", "study desk"}:
            return "Study desk ki chair pe aa gayi, bolo kya kaam hai?" if hi else "Over at the study desk now — what are we working on?"
        if anc in {"bed", "lounge", "lounge_spot", "couch", "sofa"}:
            return "Theek hai, bed pe thoda relax kar rahi hoon." if hi else "Heading over to the bed to relax a bit."
        if anc in {"window", "khidki"}:
            return "Chalo, window ke paas aa gayi — mast view hai." if hi else "Over by the window now — nice view."
        msg = str(tres.get("result") or "").strip()
        return msg or ("Chalo, aa gayi." if hi else "Alright, I'm over there.")
    return str(tres.get("result") or "Done.").strip().splitlines()[0]


_SENT_BOUNDARY_RE = re.compile(r"(.*?[.?!।])(?:\s+|$)", re.DOTALL)


class _LiveSpeaker:
    """Overlaps first-sentence TTS synthesis/playback with live Ollama streaming."""

    def __init__(
        self,
        bridge: UIBridge,
        use_prep: bool,
        lang: str = "en",
        voice_cfg: Config | None = None,
        on_audio_start: Callable[..., None] | None = None,
        display_text: str = "",
        on_mouth: Callable[[float], None] | None = None,
        pre_wait: Callable[[], None] | None = None,
    ) -> None:
        self.bridge, self.use_prep, self.lang = bridge, use_prep, lang
        self.voice_cfg = voice_cfg or bridge.cfg
        self.on_audio_start = on_audio_start
        self.on_mouth = on_mouth
        self.pre_wait = pre_wait
        self._waited_pre = False
        self.display_text = display_text
        self._audio_notified = False
        self.gen = bridge.next_playback_gen()
        self.t0 = time.monotonic()
        self.first_audio_ms: float | None = None
        self.used_provider = (self.voice_cfg.voice_provider or "piper").strip().lower()
        self._buf, self.started, self._enqueued = "", False, False
        self._sent_q: queue.Queue[str | None] = queue.Queue()
        self._prod = threading.Thread(target=self._run_consumer, name="tts-consumer", daemon=True)
        self._prod.start()

    def _notify_audio(self, meta: dict[str, Any] | None = None) -> None:
        if not self._audio_notified:
            self._audio_notified = True
            if self.on_audio_start is not None:
                try:
                    self.on_audio_start(meta or {})
                except TypeError:
                    try: self.on_audio_start()
                    except Exception: pass
                except Exception:
                    pass

    def _cancelled(self) -> bool:
        return self.bridge.is_playback_cancelled(self.gen)

    def _play_piper_fallback(self, sent: str) -> None:
        from assistant.voice.audio import play_pcm_stream, set_playback_stop_event
        from assistant.voice.tts import build_proportional_cues, pcm_duration_ms, synthesize_pcm
        cfg = self.voice_cfg
        fb_cfg = _cfg_with(
            cfg,
            voice_provider="piper",
            voice_single_voice=True,
            voice_model=cfg.voice_fallback_model or cfg.en_voice_model,
        )
        spoken = self.bridge._prep_sentence(sent) if self.use_prep else sent
        pcm, sr, sw, ch = synthesize_pcm(spoken, fb_cfg)
        if self._cancelled():
            return
        if self.first_audio_ms is None:
            self.first_audio_ms = (time.monotonic() - self.t0) * 1000.0
        dur_ms = pcm_duration_ms(pcm, sr, ch, sw)
        cue_text = self.display_text or sent
        meta = {"duration_ms": dur_ms, "cues": build_proportional_cues(cue_text, dur_ms)}
        set_playback_stop_event(self.bridge.stop_speaking_event)
        try:
            if not self._waited_pre and self.pre_wait is not None:
                self._waited_pre = True
                self.pre_wait()
            if self._cancelled():
                return
            play_pcm_stream(
                (pcm,), sample_rate=sr, channels=ch, lead_silence_ms=cfg.voice_lead_silence_ms,
                on_start=lambda: self._notify_audio(meta),
                on_mouth=self.on_mouth,
            )
        except TypeError:
            self._notify_audio(meta)
            play_pcm_stream((pcm,), sample_rate=sr, channels=ch, lead_silence_ms=cfg.voice_lead_silence_ms)
        finally:
            set_playback_stop_event(None)
        if not self._cancelled():
            self._notify_audio(meta)

    def _speak_one(self, sent: str) -> None:
        from assistant.voice.audio import play_pcm_stream, set_playback_stop_event
        from assistant.voice.tts import build_proportional_cues, pcm_duration_ms, synthesize_pcm
        prov = (self.voice_cfg.voice_provider or "piper").strip().lower()
        if prov == "edge" and not self.use_prep:
            from assistant.voice.providers.edge_provider import stream_edge_to_pwcat
            try:
                try:
                    fa = stream_edge_to_pwcat(sent, self.voice_cfg, stop_check=self._cancelled, on_first_audio=self._notify_audio)
                except TypeError:
                    fa = stream_edge_to_pwcat(sent, self.voice_cfg, stop_check=self._cancelled)
                if self.first_audio_ms is None and fa >= 0:
                    self.first_audio_ms = (time.monotonic() - self.t0) * 1000.0
                self._notify_audio()
                return
            except Exception as exc:
                print(f"[TTS error] edge-tts failed ({exc}); falling back to piper", file=sys.stderr, flush=True)
                self.used_provider = "piper"
                if not self._cancelled():
                    self._play_piper_fallback(sent)
                return
        spoken = self.bridge._prep_sentence(sent) if self.use_prep else sent
        pcm, sr, sw, ch = synthesize_pcm(spoken, self.voice_cfg)
        if self._cancelled():
            return
        if self.first_audio_ms is None:
            self.first_audio_ms = (time.monotonic() - self.t0) * 1000.0
        dur_ms = pcm_duration_ms(pcm, sr, ch, sw)
        cue_text = self.display_text or sent
        meta = {"duration_ms": dur_ms, "cues": build_proportional_cues(cue_text, dur_ms)}
        set_playback_stop_event(self.bridge.stop_speaking_event)
        try:
            if not self._waited_pre and self.pre_wait is not None:
                self._waited_pre = True
                self.pre_wait()
            if self._cancelled():
                return
            play_pcm_stream(
                (pcm,), sample_rate=sr, channels=ch, lead_silence_ms=self.voice_cfg.voice_lead_silence_ms,
                on_start=lambda: self._notify_audio(meta),
                on_mouth=self.on_mouth,
            )
        except TypeError:
            self._notify_audio(meta)
            play_pcm_stream((pcm,), sample_rate=sr, channels=ch, lead_silence_ms=self.voice_cfg.voice_lead_silence_ms)
        finally:
            set_playback_stop_event(None)
        if not self._cancelled():
            self._notify_audio(meta)

    def _run_consumer(self) -> None:
        while (sent := self._sent_q.get()) is not None:
            if self._cancelled():
                continue
            try:
                self._speak_one(sent)
            except Exception as exc:
                print(f"[TTS error] playback failed ({exc})", file=sys.stderr, flush=True)

    def _enqueue(self, sent: str) -> None:
        if not sent or self._cancelled():
            return
        if not self.started:
            self.started = True
            self.t0 = time.monotonic()
            self.bridge.set_state("SPEAKING")
        self._enqueued = True
        self._sent_q.put(sent)

    def feed(self, chunk: str) -> None:
        if not chunk or self._cancelled():
            return
        self._buf += chunk
        while (m := _SENT_BOUNDARY_RE.match(self._buf)) is not None:
            sent = m.group(1).strip()
            self._buf = self._buf[m.end():]
            if sent:
                self._enqueue(sent)
        if len(self._buf) >= 60 and (cut := max(self._buf.rfind(", "), self._buf.rfind("; "))) >= 30:
            clause = self._buf[:cut + 1].strip()
            self._buf = self._buf[cut + 2:]
            if clause:
                self._enqueue(clause)

    def finish(self) -> None:
        tail = self._buf.strip(); self._buf = ""
        if tail and not self._cancelled():
            self._enqueue(tail)
        self._sent_q.put(None)
        self._prod.join(timeout=35)
        if self._enqueued:
            total_ms = int((time.monotonic() - self.t0) * 1000.0)
            first_ms = int(self.first_audio_ms) if self.first_audio_ms is not None else total_ms
            print(f"[TTS] lang={self.lang} provider={self.used_provider} first_audio={first_ms}ms total={total_ms}ms", flush=True)


def build_anti_repetition_note(history: list[dict[str, Any]], max_recent: int = 3) -> str:
    """Ban repeated opening words and closing clauses from recent assistant replies."""
    openers: list[str] = []
    closers: list[str] = []
    seen_open: set[str] = set()
    seen_close: set[str] = set()
    clause_re = re.compile(r"[^.!?\n]+[.!?]?")
    for msg in reversed(history or []):
        if str(msg.get("role") or "").lower() != "assistant":
            continue
        txt = _strip_expr_global(str(msg.get("content") or "")).strip()
        words = [w.strip(".,!?:;\"'()[]{}") for w in txt.split() if w.strip(".,!?:;\"'()[]{}")]
        if words:
            op = " ".join(words[:2] if len(words) >= 2 else words[:1])
            ok = op.lower()
            if op and ok not in seen_open and len(openers) < max_recent:
                seen_open.add(ok)
                openers.append(op)
        parts = [p.strip() for p in clause_re.findall(txt) if p.strip()]
        if parts:
            tail = re.sub(r"\s+", " ", parts[-1]).strip()
            t_words = tail.split()
            if len(t_words) > 6:
                tail = " ".join(t_words[-5:])
            ck = tail.lower().strip(".,!?:;\"'()[]{}")
            if len(t_words) >= 2 and ck and ck not in seen_close and len(closers) < max_recent:
                seen_close.add(ck)
                closers.append(tail)
        if len(openers) >= max_recent and len(closers) >= max_recent:
            break
    rules: list[str] = []
    if openers:
        rules.append("banned openers this turn: " + ", ".join(f'"{o}"' for o in openers))
    if closers:
        rules.append("banned closers this turn: " + ", ".join(f'"{c}"' for c in closers))
    if not rules:
        return ""
    return f"Vary your phrasing — do NOT repeat recent openings or endings ({'; '.join(rules)})."


def _stream_buffered_impl(
    client: OllamaClient,
    msgs: list[dict[str, str]],
    think: bool,
    emit: EmitFn,
    on_stream_tok: Callable[[str], None] | None = None,
    on_expr: Callable[[str], None] | None = None,
    defer_emit: bool = False,
    repeat_penalty: float | None = 1.14,
) -> tuple[Any, str]:
    import inspect
    from assistant.entities.registry import extract_expression_tag
    state, buf, expr_sent = "pending", [], False
    def _emit_clean(text: str) -> None:
        clean = _strip_expr_global(text)
        if not clean:
            return
        if not defer_emit:
            emit("token", {"text": clean})
        if on_stream_tok is not None:
            on_stream_tok(clean)
    def on_tok(chunk: str) -> None:
        nonlocal state, expr_sent
        if state == "stream":
            if chunk:
                _emit_clean(chunk)
            return
        buf.append(chunk)
        if state == "json" or not (s := (c := "".join(buf)).lstrip()): return
        if s.startswith("```") or s.startswith("{"):
            state = "json"
        elif s in {"`", "``"}:
            return
        elif s.startswith("["):
            # Buffer leading [expr:<name>] tag cleanly before streaming visible tokens.
            if "]" not in s and len(s) < 36:
                return
            expr_name, rest = extract_expression_tag(c)
            if expr_name and not expr_sent:
                expr_sent = True
                if on_expr is not None:
                    on_expr(expr_name)
            state = "stream"
            buf.clear()
            if rest:
                _emit_clean(rest)
        else:
            state = "stream"
            buf.clear()
            _emit_clean(c)
    on_think = (lambda: emit("thinking", {"active": True})) if think else None
    opt_kw: dict[str, Any] = {}
    if repeat_penalty is not None:
        try:
            params = inspect.signature(client.chat_stream).parameters
            if "repeat_penalty" in params:
                opt_kw["repeat_penalty"] = repeat_penalty
        except (TypeError, ValueError):
            pass
    res = client.chat_stream(msgs, think=think, on_token=on_tok, on_thinking=on_think, **opt_kw)
    if think and res.ok and not res.content.strip():
        emit("thinking", {"active": False, "notice": "Thinking budget hit — retrying direct answer"}); state, buf = "pending", []
        res = client.chat_stream(msgs, think=False, on_token=on_tok, **opt_kw)
    if state == "pending" and buf:
        leftover = "".join(buf)
        expr_name, rest = extract_expression_tag(leftover)
        if expr_name and not expr_sent and on_expr is not None:
            expr_sent = True
            on_expr(expr_name)
        if rest and not leftover.lstrip().startswith("{"):
            state = "stream"
            _emit_clean(rest)
        buf.clear()
    elif not expr_sent and res.ok and res.content:
        expr_name, _rest = extract_expression_tag(res.content)
        if expr_name and on_expr is not None:
            on_expr(expr_name)
    return res, state


class UIBridge:
    """Thread-safe state, confirmation Event bridge, memories, chat, and voice controller."""
    def __init__(self, cfg: Config, client: OllamaClient | None = None, confirm_timeout_s: float = 60.0) -> None:
        self.cfg, self._client_override, self.confirm_timeout_s = cfg, client, confirm_timeout_s
        self.token, self.lock, self.tl = secrets.token_urlsafe(16), threading.Lock(), threading.local()
        self.state, self.think_mode, self.pending = "IDLE", "auto", None
        self.rec_proc: subprocess.Popen[bytes] | None = None
        self.rec_wav: Path | None = None
        self.rec_lang, self.last_voice = "auto", None
        self.typed_voice_mode: bool = False
        self.session_id = self._initial_session_id()
        self.playback_gen = 0
        self.stop_speaking_event = threading.Event()
        self.thinking_fillers: bool = bool(getattr(cfg, "voice_thinking_fillers", False))
        self._recent_filler_ids: list[int] = []
        self.life = LifeEngine(cfg)
        self._scan_lock = threading.Lock()
        self._scan_attempted: set[str] = set()
        self._ensure_scenes_dir()
        self.scheduler = ReminderScheduler(cfg.memory_db_path, title="Aria Reminder")
        self.scheduler.start()

    def _ensure_scenes_dir(self) -> None:
        scenes_dir = self.cfg.data_dir / "scenes"
        try:
            scenes_dir.mkdir(parents=True, exist_ok=True)
            if not any(scenes_dir.iterdir()):
                (scenes_dir / "README.txt").write_text(
                    "Drop custom local images here (no external URLs needed):\n"
                    "- Multi-world folders (recommended):\n"
                    "    data/scenes/home/bg.jpg      (optional fg.png rendered in front of Aria)\n"
                    "    data/scenes/garden/bg.jpg    (optional fg.png, optional scene.json)\n"
                    "    data/scenes/beach/bg.jpg     (optional fg.png, optional scene.json)\n"
                    "    data/scenes/lab/bg.jpg       (optional fg.png, optional scene.json)\n"
                    "    data/scenes/<custom>/bg.jpg  (auto-discovered custom place!)\n"
                    "- Legacy flat files (still supported for Home):\n"
                    "    room.jpg / room.png / room.webp, or time-slot/scene_id images\n"
                    "- Optional companion sprite (per-place folder or root scenes/):\n"
                    "    aria.png / aria.webp, or aria_<posture>.png / aria_<state>.png\n",
                    encoding="utf-8",
                )
        except OSError:
            pass

    def next_playback_gen(self) -> int:
        with self.lock:
            self.playback_gen += 1
            self.stop_speaking_event.clear()
            return self.playback_gen

    def is_playback_cancelled(self, gen: int) -> bool:
        with self.lock:
            return self.stop_speaking_event.is_set() or self.playback_gen != gen

    def interrupt_speaking(self) -> dict[str, Any]:
        from assistant.voice.audio import stop_active_playback
        with self.lock:
            self.playback_gen += 1
            self.stop_speaking_event.set()
            self.state = "LISTENING"
        killed = stop_active_playback()
        if (emit := getattr(self.tl, "emit", None)) is not None:
            emit("mouth", {"level": 0.0})
            emit("state", {"state": "LISTENING"})
        return {"ok": True, "state": "LISTENING", "interrupted": killed}

    def warm_fillers(self) -> None:
        """Warm pre-cached filler PCM files quietly in the background (edge provider only)."""
        if not self.thinking_fillers:
            return
        ent = self.active_entity()
        vc, skip_tts = _entity_voice_cfg(self.cfg, ent)
        if skip_tts or (vc.voice_provider or "").strip().lower() != "edge":
            return
        from assistant.voice.fillers import warm_filler_cache_async
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            rows = memory.list_fillers(entity_id=ent["id"], status="active", limit=100)
        finally:
            memory.close()
        warm_filler_cache_async(rows, vc.voice_model, rate=vc.voice_rate, cache_dir=self.cfg.data_dir / "voice_cache" / "fillers")

    def list_fillers(self, entity_id: str | None = None, lang: str | None = None) -> list[dict[str, Any]]:
        if not self.cfg.memory_db_path.is_file():
            return []
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            return memory.list_fillers(entity_id=entity_id, lang=lang, status="active", limit=100)
        finally:
            memory.close()

    def delete_filler(self, filler_id: int) -> dict[str, Any]:
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            reg, _cli = self._runtime(memory)
            self.set_state("EXECUTING")
            return self._exec_tool(reg, "delete_filler", {"id": filler_id})
        finally:
            memory.close()
            self.set_state("IDLE")

    def save_style_feedback(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        action = str(body.get("action") or "upvote").strip().lower()
        if action not in {"upvote", "edit"}:
            return 400, {"ok": False, "error": "action must be 'upvote' or 'edit'."}
        user_text = str(body.get("user_text") or "").strip()
        assistant_reply = str(body.get("assistant_reply") or "").strip()
        edited_reply = str(body.get("edited_reply") or "").strip()
        final_reply = edited_reply if (action == "edit" and edited_reply) else assistant_reply
        if not user_text or not final_reply:
            return 400, {"ok": False, "error": "user_text and reply are required."}
        ent_id = str(body.get("entity_id") or self.active_entity()["id"]).strip().lower() or "aria"
        raw_lang = str(body.get("lang") or "").strip().lower()
        lang = raw_lang if raw_lang in {"en", "hinglish"} else resolve_reply_language(user_text, "auto")
        vibe = str(body.get("vibe") or "").strip().lower()
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            row = memory.add_style_exemplar(ent_id, user_text, final_reply, lang=lang, vibe=vibe, source=action)
            return 200, {"ok": True, "exemplar": row}
        finally:
            memory.close()

    def list_style_exemplars(self, entity_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if not self.cfg.memory_db_path.is_file():
            return []
        eid = (entity_id or self.active_entity()["id"]).strip().lower() or "aria"
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            return memory.list_style_exemplars(entity_id=eid, limit=limit)
        finally:
            memory.close()

    def delete_style_exemplar(self, exemplar_id: int) -> dict[str, Any]:
        if not self.cfg.memory_db_path.is_file():
            return {"ok": False, "deleted": False}
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            ok = memory.delete_style_exemplar(exemplar_id)
            return {"ok": ok, "deleted": ok, "id": exemplar_id}
        finally:
            memory.close()

    @staticmethod
    def _format_style_exemplars(memory: MemoryStore, query_text: str, entity_id: str, lang: str, limit: int = 3) -> str:
        try:
            rows = memory.search_style_exemplars(query_text, entity_id=entity_id, lang=lang, limit=limit)
        except Exception:
            return ""
        if not rows:
            return ""
        lines = ["\n\nStyle examples (Match this natural tone and cadence — never copy replies word-for-word.):"]
        for r in rows[:limit]:
            u = " ".join(str(r.get("user_text") or "").split())[:180]
            a = " ".join(str(r.get("assistant_reply") or "").split())[:260]
            if u and a:
                lines.append(f"User: {u}\nAria: {a}")
        return "\n".join(lines) if len(lines) > 1 else ""

    def _on_filler_learned(self, row: dict[str, Any]) -> None:
        ent = self.active_entity()
        vc, skip_tts = _entity_voice_cfg(self.cfg, ent)
        if skip_tts or (vc.voice_provider or "").strip().lower() != "edge":
            return
        from assistant.voice.fillers import warm_filler_cache_async
        warm_filler_cache_async([row], vc.voice_model, rate=vc.voice_rate, cache_dir=self.cfg.data_dir / "voice_cache" / "fillers")

    def _initial_session_id(self) -> str:
        if self.cfg.memory_db_path.is_file():
            memory = MemoryStore(self.cfg.memory_db_path)
            try:
                if latest := memory.latest_session_id():
                    return latest
            finally:
                memory.close()
        return MemoryStore.new_session_id()

    def _current_session_id(self) -> str:
        with self.lock:
            return self.session_id

    def _consolidate_async(self, session_id: str) -> None:
        if not session_id:
            return
        db_path = self.cfg.memory_db_path
        ent = self.active_entity()
        def _worker() -> None:
            if not db_path.is_file():
                return
            mem = MemoryStore(db_path)
            try:
                cli = self._client_override or OllamaClient(
                    self.cfg.endpoint, self.cfg.model, self.cfg.num_ctx,
                    self.cfg.num_predict, self.cfg.timeout_s, temperature=0.0,
                )
                consolidate_session(mem, cli, session_id, entity_id=ent["id"], entity_kind=ent["kind"], on_filler_learned=self._on_filler_learned)
            except Exception as exc:
                print(f"[learning] consolidation skipped: {exc}", file=sys.stderr, flush=True)
            finally:
                mem.close()
        threading.Thread(target=_worker, name="session-reflect", daemon=True).start()

    def new_session(self) -> dict[str, Any]:
        sid = MemoryStore.new_session_id()
        with self.lock:
            old_sid = self.session_id
            self.session_id = sid
            self.typed_voice_mode = False
        self._consolidate_async(old_sid)
        return {"ok": True, "session_id": sid}

    def get_learning(self) -> dict[str, Any]:
        if not self.cfg.memory_db_path.is_file():
            return {"episodes": [], "lessons": []}
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            return {
                "episodes": memory.recent_episodes(limit=10),
                "lessons": memory.list_lessons(status="active", limit=30),
            }
        finally:
            memory.close()

    def reflect_current_session(self) -> dict[str, Any]:
        sid = self._current_session_id()
        if not self.cfg.memory_db_path.is_file():
            return {"status": "skipped", "reason": "no_history"}
        ent = self.active_entity()
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            cli = self._client_override or OllamaClient(
                self.cfg.endpoint, self.cfg.model, self.cfg.num_ctx,
                self.cfg.num_predict, self.cfg.timeout_s, temperature=0.0,
            )
            return consolidate_session(memory, cli, sid, entity_id=ent["id"], entity_kind=ent["kind"], on_filler_learned=self._on_filler_learned)
        finally:
            memory.close()

    def delete_lesson(self, lesson_id: int) -> dict[str, Any]:
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            reg, _cli = self._runtime(memory)
            self.set_state("EXECUTING")
            return self._exec_tool(reg, "delete_lesson", {"id": lesson_id})
        finally:
            memory.close()
            self.set_state("IDLE")

    def life_snapshot(self) -> dict[str, Any]:
        with self.lock:
            st = self.state
        return self.life.snapshot(st.lower())

    def get_history(self, limit: int = 24) -> dict[str, Any]:
        sid = self._current_session_id()
        if not self.cfg.memory_db_path.is_file():
            return {"session_id": sid, "messages": []}
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            return {"session_id": sid, "messages": memory.recent_chat_messages(session_id=sid, limit=limit)}
        finally:
            memory.close()

    def save_memory(self, category: str, content: str) -> dict[str, Any]:
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            reg, _cli = self._runtime(memory)
            self.set_state("EXECUTING")
            return self._exec_tool(reg, "save_memory", {"category": category, "content": content})
        finally:
            memory.close()
            self.set_state("IDLE")

    def delete_memory(self, memory_id: int) -> dict[str, Any]:
        memory = MemoryStore(self.cfg.memory_db_path)
        try:
            reg, _cli = self._runtime(memory)
            self.set_state("EXECUTING")
            return self._exec_tool(reg, "delete_memory", {"id": memory_id})
        finally:
            memory.close()
            self.set_state("IDLE")

    @staticmethod
    def _maybe_emit_hint(memory: MemoryStore, user_text: str, emit: EmitFn) -> None:
        cand = detect_memory_candidate(user_text)
        if cand is not None and not memory.has_memory_verbatim(cand[1]):
            emit("memory_hint", {"category": cand[0], "content": cand[1]})

    def set_state(self, new_state: str) -> None:
        with self.lock: self.state = new_state
        if (emit := getattr(self.tl, "emit", None)) is not None: emit("state", {"state": new_state})

    def confirm(self, preview: str) -> bool:
        ev, req_id, tool = threading.Event(), secrets.token_urlsafe(8), str(getattr(self.tl, "tool", "confirm_write"))
        entry: dict[str, Any] = {"id": req_id, "tool": tool, "summary": preview, "preview": preview, "event": ev, "approved": False}
        with self.lock:
            prev_state = self.state
            self.pending = entry
            self.state = "WAITING_APPROVAL"
        if (emit := getattr(self.tl, "emit", None)) is not None:
            emit("state", {"state": "WAITING_APPROVAL"})
            emit("confirm", {"id": req_id, "tool": tool, "summary": preview, "preview": preview})
        ev.wait(timeout=self.confirm_timeout_s)
        with self.lock:
            approved = bool(entry["approved"])
            if self.pending is entry: self.pending = None
            if self.state == "WAITING_APPROVAL": self.state = prev_state
        if (emit := getattr(self.tl, "emit", None)) is not None: emit("state", {"state": prev_state})
        return approved

    def resolve_confirm(self, req_id: str, approved: bool) -> bool:
        with self.lock:
            if not self.pending or self.pending["id"] != req_id: return False
            self.pending["approved"] = bool(approved); self.pending["event"].set()
            return True

    def _exec_tool(self, reg: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.tl.tool = name
        try: return reg.execute(name, args)
        finally: self.tl.tool = "confirm_write"

    def kb_count(self) -> int:
        if not self.cfg.knowledge_db_path.is_file(): return 0
        try:
            with closing(sqlite3.connect(f"file:{self.cfg.knowledge_db_path}?mode=ro", uri=True)) as conn:
                return int((conn.execute("SELECT COUNT(*) FROM entries").fetchone() or (0,))[0])
        except sqlite3.Error: return 0

    def list_memories(self) -> list[dict[str, Any]]:
        if not self.cfg.memory_db_path.is_file(): return []
        memory = MemoryStore(self.cfg.memory_db_path)
        try: return [{"id": m["id"], "category": m["category"], "content": m["content"]} for m in memory.list_memories()]
        finally: memory.close()

    def list_reminders(self) -> list[dict[str, Any]]:
        if not self.cfg.memory_db_path.is_file(): return []
        memory = MemoryStore(self.cfg.memory_db_path)
        try: return memory.list_reminders(include_done=False)
        finally: memory.close()

    def avatar_file(self) -> Path | None:
        base = self.cfg.data_dir.resolve()
        for ext in _AVATAR_EXTS:
            cand = (self.cfg.data_dir / f"avatar{ext}").resolve()
            if cand.is_relative_to(base) and cand.is_file(): return cand
        return None

    def list_scenes(self) -> list[str]:
        scenes_dir = self.cfg.data_dir / "scenes"
        if not scenes_dir.is_dir():
            return []
        return sorted(
            p.name for p in scenes_dir.iterdir()
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in _SCENE_EXTS
        )

    def scene_file(self, filename: str) -> tuple[int, Path | None]:
        raw = str(filename or "")
        if not raw or raw.startswith(".") or "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw:
            return 400, None
        if Path(raw).suffix.lower() not in _SCENE_EXTS:
            return 400, None
        scenes_dir = (self.cfg.data_dir / "scenes").resolve()
        target = (scenes_dir / raw).resolve()
        if not target.is_relative_to(scenes_dir):
            return 400, None
        if not target.is_file():
            return 404, None
        return 200, target

    def scene_place_file(self, place: str, filename: str) -> tuple[int, Path | None]:
        for seg in (place, filename):
            raw = str(seg or "")
            if not raw or raw.startswith(".") or "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw:
                return 400, None
        if Path(filename).suffix.lower() not in _SCENE_EXTS:
            return 400, None
        scenes_dir = (self.cfg.data_dir / "scenes").resolve()
        target = (scenes_dir / place / filename).resolve()
        if not target.is_relative_to(scenes_dir):
            return 400, None
        if not target.is_file():
            return 404, None
        return 200, target

    def _maybe_auto_scan_new_places(self, payload: dict[str, Any]) -> None:
        from assistant.life.vision import scan_scene_image
        for p in payload.get("places") or []:
            if not p.get("custom") or p.get("has_scene_json"):
                continue
            pid = str(p.get("id") or "")
            if not pid:
                continue
            with self._scan_lock:
                if pid in self._scan_attempted:
                    continue
                self._scan_attempted.add(pid)
            bg = self.life.place_bg_file(pid)
            if bg is None:
                continue
            def _scan_worker(img_path: Path = bg, place_key: str = pid) -> None:
                cli = self._client_override or OllamaClient(
                    self.cfg.endpoint, self.cfg.model, self.cfg.num_ctx,
                    self.cfg.num_predict, self.cfg.timeout_s, temperature=0.0,
                )
                try:
                    scan_scene_image(img_path, place_key, cli, force=False)
                except Exception as exc:
                    print(f"[vision] auto-scan skipped for {place_key}: {exc}", file=sys.stderr, flush=True)
            threading.Thread(target=_scan_worker, name=f"scan-{pid}", daemon=True).start()

    def _persist_life_override(self, updates: dict[str, Any]) -> None:
        override_path = self.cfg.data_dir / "companion.json"
        existing: dict[str, Any] = {}
        if override_path.is_file():
            try:
                loaded = json.loads(override_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict): existing = loaded
            except (OSError, json.JSONDecodeError):
                existing = {}
        existing.setdefault("life", {}).update(updates)
        try:
            override_path.parent.mkdir(parents=True, exist_ok=True)
            override_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    def world_payload(self) -> dict[str, Any]:
        with self.lock: st = self.state.lower()
        payload = self.life.world_payload(interaction_state=st)
        payload["stage_mode"] = self.cfg.ui_stage_mode
        self._maybe_auto_scan_new_places(payload)
        return payload

    def hide_world_place(self, place: str) -> tuple[int, dict[str, Any]]:
        try:
            payload = self.life.hide_place(place)
            self._persist_life_override({"hidden_places": payload["hidden_places"]})
            self.cfg = _cfg_with(self.cfg, life_hidden_places=tuple(payload["hidden_places"]))
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def restore_world_places(self) -> tuple[int, dict[str, Any]]:
        payload = self.life.restore_builtin_places()
        self._persist_life_override({"hidden_places": [], "folders_only": False})
        self.cfg = _cfg_with(self.cfg, life_hidden_places=(), life_folders_only=False)
        return 200, {"ok": True, **payload}

    def scan_world_place(self, place: str, force: bool = True) -> tuple[int, dict[str, Any]]:
        from assistant.life.vision import scan_scene_image
        raw_p = str(place or "").strip() or str(self.life.snapshot().get("place_id") or "home")
        try:
            bg = self.life.place_bg_file(raw_p)
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        if bg is None:
            return 404, {"ok": False, "error": f"No background image found for '{raw_p}'."}
        cli = self._client_override or OllamaClient(
            self.cfg.endpoint, self.cfg.model, self.cfg.num_ctx,
            self.cfg.num_predict, self.cfg.timeout_s, temperature=0.0,
        )
        scan_res = scan_scene_image(bg, raw_p.lower(), cli, force=bool(force))
        return 200, {"ok": scan_res.get("status") == "ok", "scan": scan_res, **self.world_payload()}

    def set_world_place(self, place: str, anchor: str | None = None) -> tuple[int, dict[str, Any]]:
        try:
            payload = self.life.set_place(place, anchor)
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def set_world_mode(self, place: str, mode: str) -> tuple[int, dict[str, Any]]:
        target = str(place or "").strip() or str(self.life.snapshot().get("place_id") or "home")
        try:
            payload = self.life.set_render_mode(target, mode)
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def set_world_view_3d(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        target = str(body.get("place") or "").strip() or str(self.life.snapshot().get("place_id") or "home")
        reset = bool(body.get("reset", False))
        try:
            payload = self.life.set_view_3d(target, None if reset else body, reset=reset)
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def interact_world(self, anchor: str) -> tuple[int, dict[str, Any]]:
        try:
            payload = self.life.interact(anchor)
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def save_world_anchor(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        place = str(body.get("place") or "").strip() or str(self.life.snapshot().get("place_id") or "home")
        try:
            payload = self.life.save_custom_anchor(
                place_id=place,
                label=str(body.get("label") or ""),
                x=body.get("x"),  # type: ignore[arg-type]
                y=body.get("y"),  # type: ignore[arg-type]
                activity=str(body.get("activity") or ""),
                posture=str(body.get("posture") or "seated_relaxed"),
                pos_3d=body.get("pos") if isinstance(body.get("pos"), list) else None,
                yaw=float(body.get("yaw", 0.0) or 0.0),
            )
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def delete_world_anchor(self, place: str, anchor_id: str) -> tuple[int, dict[str, Any]]:
        try:
            payload = self.life.delete_custom_anchor(place, anchor_id)
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def list_apps(self) -> list[dict[str, Any]]:
        perms = self.cfg.desktop_app_permissions or {}
        default_mode = "ask" if self.cfg.desktop_confirm_open_app else "auto"
        out: list[dict[str, Any]] = []
        for app_id in sorted(self.cfg.desktop_apps):
            cands = list(self.cfg.desktop_apps[app_id])
            resolved = next((r for c in cands if (r := shutil.which(c))), None)
            out.append({
                "id": app_id,
                "label": app_id.replace("_", " ").replace("-", " ").title(),
                "candidates": cands,
                "resolved_binary": resolved,
                "installed": bool(resolved),
                "permission": perms.get(app_id, default_mode),
            })
        return out

    def _persist_desktop_override(self, updates: dict[str, Any]) -> None:
        override_path = self.cfg.data_dir / "companion.json"
        existing: dict[str, Any] = {}
        if override_path.is_file():
            try:
                loaded = json.loads(override_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict): existing = loaded
            except (OSError, json.JSONDecodeError):
                existing = {}
        desk = existing.setdefault("desktop", {})
        for k, v in updates.items():
            if isinstance(v, dict):
                desk.setdefault(k, {}).update(v)
            else:
                desk[k] = v
        override_path.parent.mkdir(parents=True, exist_ok=True)
        override_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")

    def set_app_permission(self, app_id: str, permission: str) -> tuple[int, dict[str, Any]]:
        aid = str(app_id or "").strip().lower()
        perm = str(permission or "").strip().lower()
        if not aid or aid not in self.cfg.desktop_apps:
            return 400, {"ok": False, "error": f"Unknown app '{app_id}'."}
        if perm not in {"auto", "ask", "off"}:
            return 400, {"ok": False, "error": "Permission must be auto, ask, or off."}
        new_perms = dict(self.cfg.desktop_app_permissions or {})
        new_perms[aid] = perm
        try:
            self._persist_desktop_override({"app_permissions": {aid: perm}})
        except OSError as exc:
            return 500, {"ok": False, "error": f"Could not save app permission: {exc}"}
        self.cfg = _cfg_with(self.cfg, desktop_app_permissions=new_perms)
        return 200, {"ok": True, "apps": self.list_apps()}

    def add_custom_app(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        aid = str(body.get("app") or "").strip().lower()
        binary = str(body.get("binary") or "").strip()
        perm = str(body.get("permission") or "ask").strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9_-]{0,31}$", aid):
            return 400, {"ok": False, "error": "App id must use lowercase letters, digits, _ or -."}
        if not re.match(r"^[A-Za-z0-9._-]+$", binary) or ".." in binary or binary.startswith("-"):
            return 400, {"ok": False, "error": "Binary must be a plain command name with no slashes, spaces, or flags."}
        if perm not in {"auto", "ask", "off"}:
            return 400, {"ok": False, "error": "Permission must be auto, ask, or off."}
        new_apps = {k: list(v) for k, v in self.cfg.desktop_apps.items()}
        new_apps[aid] = [binary]
        new_perms = dict(self.cfg.desktop_app_permissions or {})
        new_perms[aid] = perm
        try:
            self._persist_desktop_override({"apps": {aid: [binary]}, "app_permissions": {aid: perm}})
        except OSError as exc:
            return 500, {"ok": False, "error": f"Could not save app: {exc}"}
        self.cfg = _cfg_with(self.cfg, desktop_apps=new_apps, desktop_app_permissions=new_perms)
        return 200, {"ok": True, "apps": self.list_apps()}

    def get_settings(self) -> dict[str, Any]:
        snap = self.life.snapshot()
        return {
            "ui": {"stage_mode": self.cfg.ui_stage_mode},
            "desktop": {"confirm_open_app": bool(self.cfg.desktop_confirm_open_app)},
            "voice": {"thinking_fillers": bool(self.thinking_fillers)},
            "life": {
                "mode": snap["mode"],
                "place": snap["place_id"],
                "hidden_places": sorted(self.life.hidden_places),
                "folders_only": bool(self.life.folders_only),
            },
            "info": {
                "model": self.cfg.model,
                "voice_provider": self.cfg.voice_provider,
                "voice_model": self.cfg.voice_model,
                "persona_name": self.cfg.persona_name,
                "kb_count": self.kb_count(),
                "voice_rate": self.cfg.voice_rate,
            },
        }

    def update_settings(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        override_path = self.cfg.data_dir / "companion.json"
        existing: dict[str, Any] = {}
        if override_path.is_file():
            try:
                loaded = json.loads(override_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict): existing = loaded
            except (OSError, json.JSONDecodeError):
                existing = {}
        new_stage_mode = self.cfg.ui_stage_mode
        new_confirm = self.cfg.desktop_confirm_open_app
        new_mode = self.life.mode
        new_place = self.life.place_id
        new_folders_only = self.life.folders_only
        new_fillers = self.thinking_fillers
        if isinstance(body.get("ui"), dict) and "stage_mode" in body["ui"]:
            cand_stage = str(body["ui"].get("stage_mode") or "").strip().lower()
            if cand_stage not in {"portrait", "world"}:
                return 400, {"ok": False, "error": "ui.stage_mode must be 'portrait' or 'world'."}
            new_stage_mode = cand_stage
            existing.setdefault("ui", {})["stage_mode"] = new_stage_mode
        if isinstance(body.get("desktop"), dict) and isinstance(body["desktop"].get("confirm_open_app"), bool):
            new_confirm = body["desktop"]["confirm_open_app"]
            existing.setdefault("desktop", {})["confirm_open_app"] = new_confirm
        if isinstance(body.get("voice"), dict) and isinstance(body["voice"].get("thinking_fillers"), bool):
            new_fillers = body["voice"]["thinking_fillers"]
            existing.setdefault("voice", {})["thinking_fillers"] = new_fillers
        if isinstance(body.get("life"), dict):
            lf = body["life"]
            if isinstance(lf.get("folders_only"), bool):
                new_folders_only = lf["folders_only"]
                existing.setdefault("life", {})["folders_only"] = new_folders_only
                self.life.set_folders_only(new_folders_only)
            if isinstance(lf.get("mode"), str) and lf["mode"].strip().lower() in {"auto", "manual"}:
                new_mode = lf["mode"].strip().lower()
                existing.setdefault("life", {})["mode"] = new_mode
            if isinstance(lf.get("place"), str) and lf["place"].strip():
                cand_place = lf["place"].strip().lower()
                if cand_place == "auto":
                    new_mode = "auto"
                    existing.setdefault("life", {})["mode"] = "auto"
                else:
                    valid_ids = {p["id"] for p in self.life.list_places()}
                    if cand_place not in valid_ids:
                        return 400, {"ok": False, "error": f"Unknown place '{cand_place}'."}
                    new_place = cand_place
                    existing.setdefault("life", {})["place"] = new_place
        try:
            override_path.parent.mkdir(parents=True, exist_ok=True)
            override_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            return 500, {"ok": False, "error": f"Could not save settings: {exc}"}
        prev_fillers = self.thinking_fillers
        self.thinking_fillers = new_fillers
        self.cfg = _cfg_with(self.cfg, ui_stage_mode=new_stage_mode, desktop_confirm_open_app=new_confirm, voice_thinking_fillers=new_fillers, life_mode=new_mode, life_place=new_place, life_folders_only=new_folders_only)
        self.life.cfg = self.cfg
        if (not prev_fillers) and new_fillers:
            self.warm_fillers()
        if new_mode == "auto":
            self.life.set_place("auto")
        else:
            try: self.life.set_place(new_place)
            except ValueError: pass
        return 200, {"ok": True, "settings": self.get_settings(), "world": self.world_payload()}

    def active_entity(self) -> dict[str, Any]:
        eid = self.life.active_speaker
        return self.life.entities.get(eid) or self.life.entities.get("aria") or self.life.entities.list_entities()[0]

    def summon_world_entity(self, entity_id: str, mode: str = "switch") -> tuple[int, dict[str, Any]]:
        try:
            payload = self.life.summon_entity(entity_id, switch_world=(str(mode or "switch").lower() != "portal"))
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def dismiss_world_entity(self, entity_id: str) -> tuple[int, dict[str, Any]]:
        try:
            payload = self.life.portal_dismiss(entity_id)
            return 200, {"ok": True, **payload}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def entities_payload(self) -> dict[str, Any]:
        wp = self.world_payload()
        return {
            "entities": wp["entities"],
            "active_speaker": wp["active_speaker"],
            "occupants": wp["occupants"],
            "place_id": wp["life"]["place_id"],
        }

    def status(self) -> dict[str, Any]:
        with self.lock:
            p, st, tm, lv = self.pending, self.state, self.think_mode, self.last_voice
            pub_p = {"id": p["id"], "tool": p["tool"], "summary": p["summary"], "preview": p["preview"]} if p else None
        rec_ok, play_ok = bool(shutil.which("pw-record")), bool(shutil.which("pw-play"))
        stt_ok, tts_ok = importlib.util.find_spec("faster_whisper") is not None, importlib.util.find_spec("piper") is not None
        ent = self.active_entity()
        vc, _skip = _entity_voice_cfg(self.cfg, ent)
        rate_str = vc.voice_rate if vc.voice_provider == "edge" else f"{vc.voice_length_scale:.1f}x"
        wp = self.life.world_payload(st.lower())
        return {
            "model": self.cfg.model, "think_mode": tm, "state": st, "kb_count": self.kb_count(),
            "reminder_count": len(self.list_reminders()),
            "life": wp["life"],
            "active_speaker": wp["active_speaker"],
            "occupants": wp["occupants"],
            "entities": wp["entities"],
            "pending": pub_p, "pending_confirmation": pub_p, "has_avatar": self.avatar_file() is not None, "last_voice": lv,
            "persona": {"name": ent["name"], "user_name": self.cfg.persona_user_name, "gender": ent.get("gender", self.cfg.persona_gender), "id": ent["id"]},
            "voice": {"ready": rec_ok and play_ok and stt_ok and tts_ok, "pw_record": rec_ok, "pw_play": play_ok, "stt": stt_ok, "tts": tts_ok, "provider": vc.voice_provider, "model": vc.voice_model, "single_voice": self.cfg.voice_single_voice, "length_scale": self.cfg.voice_length_scale, "rate": rate_str},
            "ui": {"theme": self.cfg.ui_theme, "layout": self.cfg.ui_layout, "presence": self.cfg.ui_presence, "stage_mode": self.cfg.ui_stage_mode, "language": self.cfg.ui_language},
        }

    def _kb_hits(self, text: str, reg: Any) -> tuple[str, list[str]]:
        if not self.cfg.knowledge_db_path.is_file() or not should_query_knowledge(text): return "", []
        res = self._exec_tool(reg, "search_knowledge", {"query": text, "limit": 4})
        body = str(res.get("result") or "").strip() if res.get("ok") else ""
        if not body or body == "No matching knowledge entries.": return "", []
        return f"[Project Knowledge]\n{body}\n\nAnswer strictly from these project code excerpts and cite file paths.\n\n", body.splitlines()

    def _runtime(self, memory: MemoryStore) -> tuple[Any, OllamaClient]:
        _cfg, reg, cli = build_runtime(config=self.cfg, confirm_cb=self.confirm, memory=memory, life=self.life)
        return reg, (self._client_override or cli)

    def _stream_buffered(
        self,
        client: OllamaClient,
        msgs: list[dict[str, str]],
        think: bool,
        emit: EmitFn,
        on_stream_tok: Callable[[str], None] | None = None,
        on_expr: Callable[[str], None] | None = None,
        defer_emit: bool = False,
        repeat_penalty: float | None = 1.14,
    ) -> tuple[Any, str]:
        return _stream_buffered_impl(
            client, msgs, think, emit,
            on_stream_tok=on_stream_tok, on_expr=on_expr, defer_emit=defer_emit,
            repeat_penalty=repeat_penalty,
        )

    def _emit_expression_event(self, emit: EmitFn, entity_id: str, expr_name: str) -> None:
        expr_map = self.life.entities.load_expressions(entity_id)
        key = str(expr_name or "neutral").strip().lower()
        spec = expr_map.get(key) or expr_map.get("neutral") or {"blend": {"neutral": 1.0}, "head_tilt": 0.0}
        emit("expression", {"name": key, "blend": spec})

    def _apply_envelope_meta(self, meta: dict[str, Any], emit: EmitFn, ent_id: str) -> bool:
        """Apply camera, move_place/move_anchor, and expression metadata from TurnEnvelope."""
        pid = str(meta.get("move_place") or "").strip().lower()
        aid = str(meta.get("move_anchor") or "").strip().lower()
        if pid or aid:
            try:
                cur_snap = self.life.snapshot()
                cur_pid = str(cur_snap.get("place_id") or "")
                cur_aid = str(cur_snap.get("anchor_id") or "")
                target_pid = pid or cur_pid
                if target_pid and (target_pid != cur_pid or (aid and aid != cur_aid)):
                    places_by_id = {p["id"]: p for p in self.life.list_places()}
                    if target_pid in places_by_id:
                        valid_aids = {a["id"] for a in places_by_id[target_pid].get("anchors") or []}
                        clean_aid = aid if aid in valid_aids else None
                        if target_pid != cur_pid or (clean_aid and clean_aid != cur_aid):
                            self.life.set_place(target_pid, anchor_id=clean_aid)
                            emit("world", self.world_payload())
            except Exception:
                pass
        cam = str(meta.get("camera") or "keep").strip().lower()
        if cam in {"closeup", "room"}:
            emit("camera", {"mode": cam, "locked": cam == "closeup"})
        expr = str(meta.get("expression") or "neutral").strip().lower()
        if expr and expr != "neutral":
            self._emit_expression_event(emit, ent_id, expr)
            return True
        return False

    def _stream_envelope_turn(
        self,
        client: OllamaClient,
        msgs: list[dict[str, str]],
        think: bool,
        emit: EmitFn,
        ent_id: str,
        *,
        defer_tokens_if_speak: bool = False,
        on_stream_tok: Callable[[str], None] | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        import inspect
        from assistant.entities.registry import extract_expression_tag

        places = self.life.list_places()
        active_pid = str(self.life.snapshot().get("place_id") or "home")
        env_msg = {"role": "system", "content": build_envelope_instruction(places, active_pid)}
        if len(msgs) >= 2 and msgs[-2].get("role") == "system":
            send_msgs = [*msgs[:-2], env_msg, *msgs[-2:]]
        else:
            send_msgs = [*msgs[:-1], env_msg, msgs[-1]] if msgs else [env_msg]
        sig = inspect.signature(client.chat_stream).parameters
        fmt_kw: dict[str, Any] = {}
        if "format" in sig:
            fmt_kw["format"] = TURN_ENVELOPE_SCHEMA
        elif "response_format" in sig:
            fmt_kw["response_format"] = TURN_ENVELOPE_SCHEMA

        expr_emitted = False
        tokens_emitted = False
        buffered: list[str] = []
        meta_holder: dict[str, Any] = {}

        def _on_meta(meta: dict[str, Any]) -> None:
            nonlocal expr_emitted
            meta_holder.update(meta)
            if self._apply_envelope_meta(meta, emit, ent_id):
                expr_emitted = True

        def _on_delta(chunk: str) -> None:
            nonlocal tokens_emitted
            if meta_holder.get("repeat_last"):
                return
            if defer_tokens_if_speak and meta_holder.get("speak"):
                buffered.append(chunk)
                return
            tokens_emitted = True
            emit("token", {"text": chunk})
            if on_stream_tok is not None:
                on_stream_tok(chunk)

        parser = StreamingEnvelopeParser(on_meta=_on_meta, on_delta=_on_delta)
        on_think = (lambda: emit("thinking", {"active": True})) if think else None
        res = client.chat_stream(send_msgs, think=think, on_token=parser.feed, on_thinking=on_think, **fmt_kw)
        if think and res.ok and not res.content.strip():
            emit("thinking", {"active": False, "notice": "Thinking budget hit — retrying direct answer"})
            parser = StreamingEnvelopeParser(on_meta=_on_meta, on_delta=_on_delta)
            res = client.chat_stream(send_msgs, think=False, on_token=parser.feed, **fmt_kw)
        parsed = parser.finish()
        if not expr_emitted and parsed["mode"] == "plain" and res.ok and res.content:
            expr_name, _rest = extract_expression_tag(res.content)
            if expr_name:
                expr_emitted = True
                self._emit_expression_event(emit, ent_id, expr_name)
        parsed["expr_emitted"] = expr_emitted
        parsed["tokens_emitted"] = tokens_emitted
        parsed["buffered_text"] = "".join(buffered).strip()
        return res, parsed

    def _run_tool_and_reply(self, reg: Any, client: OllamaClient, call: tuple[str, dict[str, Any]], user_text: str, active_lang: str, emit: EmitFn, *, voice: bool = False) -> str:
        name, args = call
        self.set_state("EXECUTING"); emit("tool", {"tool": name, "name": name, "status": "running"})
        tres = self._exec_tool(reg, name, args)
        status = str(tres.get("status", "ok" if tres.get("ok") else "error"))
        out = str(tres.get("result", "")).strip() if tres.get("ok") else f"[{status}] {tres.get('error') or 'failed'}"
        emit("tool", {"tool": name, "name": name, "status": status, "output": out})
        if name in {"move_place", "summon_entity", "dismiss_entity"} and tres.get("ok"):
            emit("world", self.world_payload())
        if voice and name in {"open_app", "open_url", "set_reminder", "cancel_reminder", "move_place"}:
            short = _strip_expr_global(_short_voice_tool_reply(name, args, tres, active_lang))
            emit("token", {"text": short})
            return short
        if name == "move_place" and tres.get("ok"):
            short = _strip_expr_global(_short_voice_tool_reply(name, args, tres, active_lang))
            emit("token", {"text": short})
            return short
        self.set_state("THINKING")
        extra = ("\n\n" + _VOICE_REPLY_HINT if voice else "") + "\n\nRespond naturally in 1 short sentence confirming the tool outcome (or honestly explaining if it was denied/failed). Do NOT output JSON."
        fmsgs = [
            {"role": "system", "content": build_system_prompt(self.cfg) + extra},
            {"role": "system", "content": _lang_rule(active_lang)},
            {"role": "user", "content": f"User request: {user_text}\nTool `{name}` ({status}): {out}{_lang_inline_tag(active_lang)}"},
        ]
        fres = client.chat_stream(fmsgs, think=False, on_token=lambda ch: emit("token", {"text": ch}) if ch else None)
        if fres.ok and fres.content.strip():
            return fres.content.strip()
        fallback = out if tres.get("ok") else f"Couldn't run {name}: {tres.get('error') or status}."
        emit("token", {"text": fallback})
        return fallback

    def _speak_reply_sse(
        self,
        reply: str,
        active_ent: dict[str, Any],
        voice_cfg: Config,
        skip_tts: bool,
        active_lang: str,
        emit: EmitFn,
        *,
        use_prep: bool = False,
        expression: str | None = None,
        user_text: str = "",
        emit_token_before_audio: bool = False,
        defer_token_to_audio_start: bool = False,
    ) -> None:
        """Speak reply via Edge/Piper TTS emitting audio_start (with text+beats), ~30Hz mouth, and audio_end SSE."""
        ent_id = active_ent["id"]
        audio_sent = False
        token_sent = False
        emit_lock = threading.Lock()
        def _emit_mouth(level: float) -> None:
            with emit_lock:
                emit("mouth", {"level": round(max(0.0, min(1.0, float(level))), 3)})
        def _emit_audio_start(meta: dict[str, Any] | None = None) -> None:
            nonlocal audio_sent, token_sent
            if audio_sent:
                return
            audio_sent = True
            self.set_state("SPEAKING")
            m = meta or {}
            cues = list(m.get("cues") or [])
            beats = build_expression_timeline(
                reply, user_text=user_text, cues=cues or None, base_expr=expression,
                expr_map=self.life.entities.load_expressions(ent_id),
            )
            if emit_token_before_audio and (not defer_token_to_audio_start) and reply and not token_sent:
                token_sent = True
                emit("token", {"text": reply})
            payload: dict[str, Any] = {
                "entity_id": ent_id,
                "duration_ms": int(m.get("duration_ms") or 0),
                "cues": cues,
                "expression_beats": beats,
            }
            if reply:
                payload["text"] = reply
            emit("audio_start", payload)
        try:
            if skip_tts:
                from assistant.voice.tts import build_proportional_cues
                dur = max(0, len(reply) * 35)
                _emit_audio_start({"duration_ms": dur, "cues": build_proportional_cues(reply, dur)})
                return
            prov = (voice_cfg.voice_provider or "piper").strip().lower()
            if prov == "edge" and not use_prep:
                import inspect
                from assistant.voice.providers.edge_provider import prosody_for_expression, stream_edge_chunks_to_pwcat
                rate, pitch = prosody_for_expression(expression or "neutral", fallback_rate=voice_cfg.voice_rate)
                gen = self.next_playback_gen()
                try:
                    sig = inspect.signature(stream_edge_chunks_to_pwcat).parameters
                    kw: dict[str, Any] = {"stop_check": lambda: self.is_playback_cancelled(gen), "on_audio_start": _emit_audio_start}
                    if "on_mouth" in sig:
                        kw["on_mouth"] = _emit_mouth
                    if "rate" in sig:
                        kw["rate"] = rate
                    if "pitch" in sig:
                        kw["pitch"] = pitch
                    out = stream_edge_chunks_to_pwcat(reply, voice_cfg, **kw)
                    fam = float(out[0]) if isinstance(out, tuple) and out else -1.0
                    print(f"[TTS] lang={active_lang} provider=edge rate={rate} pitch={pitch} first_audio={fam:.0f}ms reply_len={len(reply)}", flush=True)
                    if not audio_sent:
                        _emit_audio_start()
                    return
                except Exception as exc:
                    print(f"[TTS error] edge-tts chat speak failed ({exc}); falling back to piper", file=sys.stderr, flush=True)
                    if not self.is_playback_cancelled(gen):
                        fb_cfg = _cfg_with(voice_cfg, voice_provider="piper", voice_single_voice=True, voice_model=voice_cfg.voice_fallback_model or voice_cfg.en_voice_model)
                        self._speak_sentences(reply, False, lang=active_lang, voice_cfg=fb_cfg, on_audio_start=_emit_audio_start, on_mouth=_emit_mouth)
                    return
            print(f"[TTS] lang={active_lang} provider={prov} reply_len={len(reply)}", flush=True)
            self._speak_sentences(reply, use_prep, lang=active_lang, voice_cfg=voice_cfg, on_audio_start=_emit_audio_start, on_mouth=_emit_mouth)
        except Exception as exc:
            emit("audio_error", {"message": str(exc)})
        finally:
            if (defer_token_to_audio_start or emit_token_before_audio) and reply and (not audio_sent) and (not token_sent):
                token_sent = True
                emit("token", {"text": reply})
            _emit_mouth(0.0)
            if audio_sent:
                emit("audio_end", {"entity_id": ent_id})

    def run_chat(self, message: str, think_mode: str, emit: EmitFn, lang: str = "auto", speak: bool = False) -> None:
        mode = think_mode if think_mode in {"auto", "on", "off"} else self.think_mode
        active_lang = resolve_reply_language(message, _norm_req_lang(lang, default="auto"))
        mode_toggle = detect_typed_voice_mode(message)
        with self.lock:
            self.think_mode = mode
            if mode_toggle is not None:
                self.typed_voice_mode = mode_toggle
            session_voice_on = self.typed_voice_mode
        memory, reply, sid = MemoryStore(self.cfg.memory_db_path), "", self._current_session_id()
        vibe_name = ""
        self.tl.emit = emit
        try:
            reg, client = self._runtime(memory); self.set_state("THINKING")
            active_ent = self.active_entity()
            ent_id = active_ent["id"]
            voice_cfg, skip_tts = _entity_voice_cfg(self.cfg, active_ent)
            is_piper_v = (voice_cfg.voice_provider or "piper").strip().lower() == "piper"
            use_prep = is_piper_v and (active_lang in {"hi", "hinglish"} or (voice_cfg.voice_single_voice and "hi" in (voice_cfg.voice_model or "").lower()))

            # 1) Fast security/app/portal checks first (zero extra LLM call)
            if active_ent["kind"] != "pet":
                explicit_sec = _detect_explicit_app_request(message, self.cfg.desktop_apps) or _detect_explicit_place_request(message, self.life)
                if explicit_sec is not None:
                    reply = _strip_expr_global(self._run_tool_and_reply(reg, client, explicit_sec, message, active_lang, emit, voice=False)).strip()
                    self._emit_expression_event(emit, ent_id, infer_expression(reply, message))
                    memory.add_chat_message(sid, "user", message, entity_id=ent_id); memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                    self._maybe_emit_hint(memory, message, emit)
                    return
            ent_intent = _detect_entity_intent(message, self.life)
            if ent_intent is not None:
                act, target_eid, switch_w = ent_intent
                if act == "portal_dismiss":
                    wp = self.life.portal_dismiss(target_eid)
                    emit("world", wp)
                    reply = f"Sent {target_eid.title()} back."
                    emit("token", {"text": reply})
                    memory.add_chat_message(sid, "user", message, entity_id=self.life.active_speaker)
                    memory.add_chat_message(sid, "assistant", reply, entity_id=self.life.active_speaker)
                    return
                if act == "portal_bring":
                    emit("world", self.life.portal_bring(target_eid))
                else:
                    emit("world", self.life.summon_entity(target_eid, switch_world=switch_w))
                active_ent = self.active_entity()
                ent_id = active_ent["id"]
                voice_cfg, skip_tts = _entity_voice_cfg(self.cfg, active_ent)

            # 2) Micro-Intent Router (~150ms, think=False, temp=0, zero persona/history)
            places = self.life.list_places()
            cur_pid = str(self.life.snapshot().get("place_id") or "")
            cur_anchors = next((p.get("anchors") or [] for p in places if p.get("id") == cur_pid), [])
            intent = route_turn_intent(
                client, message, places, cur_anchors, is_voice_turn=False,
                fallback_fn=lambda t: _intent_from_directives(t, is_voice_turn=False),
            )
            speak_mode = intent["speak_mode"]
            cam_mode = intent["camera"]
            clean_prompt = intent["clean_prompt"]
            if mode_toggle is not None and not clean_prompt:
                clean_prompt = message
            self._apply_envelope_meta(
                {"move_place": intent["move_place"], "move_anchor": intent["move_anchor"], "camera": cam_mode, "expression": "neutral"},
                emit, ent_id,
            )
            if speak_mode == "repeat_last":
                hist = memory.recent_chat_messages(session_id=sid, limit=24)
                last_asst = _find_last_substantive_reply(hist)
                if last_asst:
                    reply = _strip_expr_global(last_asst).strip()
                    rep_expr = infer_expression(reply, message)
                    self._emit_expression_event(emit, ent_id, rep_expr)
                    emit("token", {"text": reply, "replay": True})
                    self._speak_reply_sse(reply, active_ent, voice_cfg, skip_tts, active_lang, emit, use_prep=use_prep, expression=rep_expr)
                else:
                    reply = "Nothing to repeat yet — ask me something first!"
                    self._emit_expression_event(emit, ent_id, "curious_tilt")
                    emit("token", {"text": reply})
                return
            if speak_mode == "say_exact" and intent["say_text"]:
                reply = intent["say_text"]
                uname = (self.cfg.persona_user_name or "").strip()
                if uname:
                    reply = re.sub(rf"\b{re.escape(uname)}\b", uname, reply, flags=re.IGNORECASE)
                say_expr = infer_expression(reply, message)
                self._emit_expression_event(emit, ent_id, say_expr)
                emit("token", {"text": reply})
                memory.add_chat_message(sid, "user", message, entity_id=ent_id)
                memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                self._speak_reply_sse(reply, active_ent, voice_cfg, skip_tts, active_lang, emit, use_prep=use_prep, expression=say_expr)
                return
            if not clean_prompt:
                hi = active_lang == "hinglish"
                if cam_mode == "closeup":
                    reply = "Aa gayi paas, bolo kya baat hai?" if hi else "Right here — what's up?"
                    expr = "soft_smile"
                elif cam_mode == "room":
                    reply = "Theek hai, apni jagah ja rahi hoon." if hi else "Heading back to my spot."
                    expr = "neutral"
                elif intent["move_anchor"]:
                    reply = _short_voice_tool_reply("move_place", {"anchor": intent["move_anchor"]}, {"ok": True}, active_lang)
                    expr = "soft_smile"
                else:
                    reply = "Theek hai, aa gayi." if hi else "Moved over."
                    expr = "soft_smile"
                self._emit_expression_event(emit, ent_id, expr)
                emit("token", {"text": reply})
                memory.add_chat_message(sid, "user", message, entity_id=ent_id)
                memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                if speak_mode == "speak_reply":
                    self._speak_reply_sse(reply, active_ent, voice_cfg, skip_tts, active_lang, emit, use_prep=use_prep, expression=expr)
                return

            # 3) Unconstrained main chat LLM (zero format schema overhead -> warmer, faster, funnier!)
            effective_msg = clean_prompt
            negated_speech = is_speech_negated(message)
            if mode_toggle is True:
                want_speak = True
            elif mode_toggle is False or negated_speech:
                want_speak = False
            else:
                want_speak = bool(speak) or speak_mode == "speak_reply" or session_voice_on
            ent_names = {e["id"]: e["name"] for e in self.life.entities.list_entities()}
            explicit = None
            if active_ent["kind"] != "pet":
                explicit = _detect_explicit_app_request(effective_msg, self.cfg.desktop_apps) or _detect_explicit_place_request(effective_msg, self.life)
            if explicit is not None:
                reply = _strip_expr_global(self._run_tool_and_reply(reg, client, explicit, effective_msg, active_lang, emit, voice=want_speak)).strip()
                exp_expr = infer_expression(reply, effective_msg)
                self._emit_expression_event(emit, ent_id, exp_expr)
                memory.add_chat_message(sid, "user", message, entity_id=ent_id); memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                self._maybe_emit_hint(memory, message, emit)
                if want_speak and reply:
                    self._speak_reply_sse(reply, active_ent, voice_cfg, skip_tts, active_lang, emit, use_prep=use_prep, expression=exp_expr)
                return
            mems = memory.search_memories(effective_msg, limit=3)
            mem_blk = "\n\nRelevant memories:\n" + "\n".join(f"- [#{m['id']}] ({m['category']}) {m['content']}" for m in mems) if mems else ""
            self.life.note_interaction(effective_msg)
            learn_blk = build_learning_context(memory, effective_msg, entity_id=ent_id, entity_names=ent_names)
            learn_part = f"\n\n{learn_blk}" if learn_blk else ""
            snap_cur = self.life.snapshot("chatting")
            life_note = (
                f"Local time: {snap_cur['local_time']} ({snap_cur['time_slot']})."
                if self.cfg.ui_stage_mode == "portrait"
                else self.life.prompt_note("chatting", entity=active_ent)
            )
            life_part = f"\n\n{life_note}" if life_note else ""
            if cam_mode != "keep" or intent["move_place"] or intent["move_anchor"]:
                life_part += "\n\n[Action already done: moved/camera updated. Answer only the user's question directly without repeating move confirmations or refusing.]"
            if mode_toggle is True:
                life_part += "\n\n[Session voice mode ENABLED: user wants you to speak aloud while they type. React playfully and naturally — keep replying aloud.]"
            elif mode_toggle is False:
                life_part += "\n\n[Session voice mode DISABLED: reply concisely in text only.]"
            kb_blk, kb_hits = self._kb_hits(effective_msg, reg) if active_ent["kind"] != "pet" else ("", [])
            if kb_hits: emit("kb", {"hits": kb_hits})
            history = [{"role": m["role"], "content": m["content"]} for m in memory.recent_chat_messages(session_id=sid, limit=12)]
            vibe = analyze_turn_vibe(effective_msg, history, time_slot=str(snap_cur.get("time_slot") or "night"))
            vibe_name = vibe["vibe"]
            vibe_part = f"\n\n{format_vibe_note(vibe)}"
            style_part = self._format_style_exemplars(memory, effective_msg, ent_id, active_lang)
            anti_rep = build_anti_repetition_note(history)
            anti_rep_part = f"\n\n{anti_rep}" if anti_rep else ""
            if want_speak:
                emit("voice_pending", {"voiced": True, "lang": active_lang, "vibe": vibe_name})
            msgs = [{"role": "system", "content": _entity_system_prompt(self.cfg, active_ent) + mem_blk + learn_part + life_part + vibe_part + style_part + anti_rep_part}, *history, {"role": "system", "content": _lang_rule(active_lang)}, {"role": "user", "content": f"{kb_blk}{effective_msg}{_lang_inline_tag(active_lang)}"}]
            expr_emitted = False
            turn_expr = vibe["expression_hint"]
            def _on_expr(name: str) -> None:
                nonlocal expr_emitted, turn_expr
                expr_emitted = True
                turn_expr = str(name or turn_expr).strip().lower()
                self._emit_expression_event(emit, ent_id, turn_expr)
            res, state = self._stream_buffered(
                client, msgs, should_think(effective_msg, mode) and active_ent["kind"] != "pet", emit,
                on_expr=_on_expr, defer_emit=want_speak,
            )
            if not res.ok:
                emit("error", {"message": res.error or "model request failed"})
            elif state != "stream" and active_ent["kind"] != "pet" and (call := parse_tool_call(res.content)) is not None:
                reply = _strip_expr_global(self._run_tool_and_reply(reg, client, call, message, active_lang, emit, voice=want_speak)).strip()
                if not expr_emitted:
                    turn_expr = infer_expression(reply, message)
                    self._emit_expression_event(emit, ent_id, turn_expr)
                memory.add_chat_message(sid, "user", message, entity_id=ent_id); memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                self._maybe_emit_hint(memory, message, emit)
                if want_speak and reply:
                    self._speak_reply_sse(
                        reply, active_ent, voice_cfg, skip_tts, active_lang, emit,
                        use_prep=use_prep, expression=turn_expr, user_text=effective_msg, defer_token_to_audio_start=True,
                    )
                elif reply:
                    beats = build_expression_timeline(
                        reply, user_text=effective_msg, cues=None, base_expr=turn_expr,
                        expr_map=self.life.entities.load_expressions(ent_id),
                    )
                    if beats:
                        emit("expression_beats", {"entity_id": ent_id, "beats": beats})
            else:
                reply = _strip_expr_global(res.content).strip()
                if not expr_emitted:
                    inferred = infer_expression(reply, message)
                    turn_expr = inferred if inferred != "soft_smile" else vibe["expression_hint"]
                    self._emit_expression_event(emit, ent_id, turn_expr)
                if (not want_speak) and state != "stream" and reply:
                    emit("token", {"text": reply})
                memory.add_chat_message(sid, "user", message, entity_id=ent_id); memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                self._maybe_emit_hint(memory, message, emit)
                if want_speak and reply:
                    self._speak_reply_sse(
                        reply, active_ent, voice_cfg, skip_tts, active_lang, emit,
                        use_prep=use_prep, expression=turn_expr, user_text=effective_msg, defer_token_to_audio_start=True,
                    )
                elif reply:
                    beats = build_expression_timeline(
                        reply, user_text=effective_msg, cues=None, base_expr=turn_expr,
                        expr_map=self.life.entities.load_expressions(ent_id),
                    )
                    if beats:
                        emit("expression_beats", {"entity_id": ent_id, "beats": beats})
        except Exception as exc: emit("error", {"message": str(exc)})
        finally: memory.close(); self.set_state("IDLE"); self.tl.emit = None; emit("done", {"reply": reply, "lang": active_lang, "vibe": vibe_name, "user_text": message})

    def run_index(self, path_arg: str = "") -> dict[str, Any]:
        memory = MemoryStore(self.cfg.memory_db_path)
        try: reg, _cli = self._runtime(memory); self.set_state("EXECUTING"); return self._exec_tool(reg, "index_knowledge", {"path": path_arg} if path_arg else {})
        finally: memory.close(); self.set_state("IDLE")

    def voice_start(self, lang: str = "auto") -> tuple[int, dict[str, Any]]:
        norm_l = str(lang or "auto").strip().lower()
        if norm_l not in {"auto", "en", "hinglish"}: return 400, {"error": "language must be 'auto', 'en', or 'hinglish'"}
        if not shutil.which("pw-record"): return 503, {"error": "pw-record not found on PATH."}
        with self.lock:
            if self.rec_proc is not None: return 409, {"error": "Already recording."}
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp: wav = Path(tmp.name)
        try: proc = subprocess.Popen(["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", str(wav)], shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as exc: wav.unlink(missing_ok=True); return 500, {"error": str(exc)}
        time.sleep(0.35)
        with self.lock: self.rec_proc, self.rec_wav, self.rec_lang, self.state = proc, wav, norm_l, "LISTENING"
        return 200, {"ok": True, "state": "LISTENING", "language": norm_l}

    def take_recording(self) -> tuple[subprocess.Popen[bytes], Path, str] | None:
        with self.lock:
            proc, wav, lang = self.rec_proc, self.rec_wav, self.rec_lang
            self.rec_proc, self.rec_wav = None, None
        return (proc, wav, lang) if proc is not None and wav is not None else None

    def _prep_sentence(self, sentence: str) -> str:
        raw = sentence.strip()
        if not raw:
            return sentence
        limit = min(140, max(48, len(raw) * 3))
        prompt = "Convert to natural phonetic Devanagari for Hindi TTS (English words phonetically too). Output ONLY the converted line."
        res = OllamaClient(self.cfg.endpoint, self.cfg.model, self.cfg.num_ctx, limit, self.cfg.timeout_s, temperature=self.cfg.temperature).chat(
            [{"role": "system", "content": prompt}, {"role": "user", "content": raw}], think=False
        )
        return res.content.strip() if res.ok and res.content.strip() else sentence

    def _speak_sentences(
        self,
        reply: str,
        use_prep: bool,
        lang: str = "en",
        voice_cfg: Config | None = None,
        on_audio_start: Callable[..., None] | None = None,
        on_mouth: Callable[[float], None] | None = None,
        pre_wait: Callable[[], None] | None = None,
    ) -> None:
        speaker = _LiveSpeaker(
            self, use_prep, lang=lang, voice_cfg=voice_cfg,
            on_audio_start=on_audio_start, display_text=reply,
            on_mouth=on_mouth, pre_wait=pre_wait,
        )
        speaker.feed(reply)
        speaker.finish()

    def _build_stt_vocab_prompt(self, active_lang: str) -> str:
        lang = str(active_lang or "auto").strip().lower()
        # Keep auto/hinglish prompts minimal (proper nouns + tech terms only) so Whisper
        # never mimics conversational Hindi in broken Latin-script phonetic spelling.
        if lang == "auto":
            return "Aria, Leo, neural network, gradient descent, backpropagation, Python, Fedora, Ollama"
        core = [
            "Aria", "Leo", "neural network", "backpropagation", "gradient descent",
            "Python", "PyTorch", "NumPy", "Fedora", "Konsole", "Dolphin",
            "VS Code", "Ollama",
        ]
        try:
            places = [str(p.get("label") or "").strip() for p in self.life.list_places() if p.get("label")]
        except Exception:
            places = []
        try:
            ents = [str(e.get("name") or "").strip() for e in self.life.entities.list_entities() if e.get("name")]
        except Exception:
            ents = []
        seen: set[str] = set()
        out: list[str] = []
        for term in (*core, *ents, *places):
            key = term.lower()
            if term and key not in seen:
                seen.add(key)
                out.append(term)
        return ", ".join(out)

    def stream_voice_stop(self, proc: subprocess.Popen[bytes], wav_path: Path, lang: str, emit: EmitFn) -> None:
        from assistant.voice.audio import _stop_process, play_pcm_stream, stop_active_playback
        from assistant.voice.fillers import (
            DEFAULT_BUCKET_LATENCY_MS, FILLER_CHANNELS, FILLER_SAMPLE_RATE,
            classify_filler_bucket, pick_adaptive_filler, pick_tuned_filler,
            read_cached_filler_pcm, record_filler_outcome, tier_for_wav_duration,
            wav_duration_seconds,
        )
        from assistant.voice.stt import transcribe_wav
        from assistant.voice.translit import devanagari_to_roman
        memory, sid = MemoryStore(self.cfg.memory_db_path), self._current_session_id()
        self.tl.emit = emit
        cleaned, reply = "", ""
        voice_vibe_name = ""
        voice_reply_lang = "hinglish" if lang == "hinglish" else "en"
        turn_start_ms = time.monotonic() * 1000.0
        filler_end_ms = 0.0
        main_ready_ms = 0.0
        main_audio_start_ms = 0.0
        active_bucket = ""
        active_target_ms = 0.0
        filler_played = False
        filler_cancelled = False
        emit_lock = threading.Lock()
        def _emit_mouth(level: float) -> None:
            with emit_lock:
                emit("mouth", {"level": round(max(0.0, min(1.0, float(level))), 3)})
        ready_event = threading.Event()
        filler_thread: threading.Thread | None = None
        filler_gen: int | None = None
        def _wait_filler() -> None:
            if filler_thread is not None and filler_thread.is_alive():
                filler_thread.join(timeout=6.0)
        def _cancel_filler() -> None:
            nonlocal filler_thread, filler_cancelled
            if filler_thread is None:
                return
            filler_cancelled = True
            with self.lock:
                self.playback_gen += 1
                self.stop_speaking_event.set()
            stop_active_playback()
            filler_thread.join(timeout=1.5)
            filler_thread = None
            _emit_mouth(0.0)
        filler_cache_miss = False
        def _start_filler_pair(ent_id_f: str, vc_f: Config, active_lang_f: str, user_text_f: str, *, wav_dur_f: float = 0.0, use_think: bool = False, kb_hit: bool = False, tier_override: str | None = None) -> bool:
            nonlocal filler_thread, filler_gen, active_bucket, active_target_ms, filler_played, filler_cache_miss
            cache_dir = self.cfg.data_dir / "voice_cache" / "fillers"
            bucket = classify_filler_bucket(user_text_f, wav_duration_s=wav_dur_f, think=use_think, kb_triggered=kb_hit)
            # Even when user enables thinking_fillers, cap to 1 ultra-short natural line ONLY on complex turns.
            if bucket != "complex_query" and tier_override != "long":
                return False
            stage1 = pick_tuned_filler(
                memory, ent_id_f, bucket, active_lang_f, user_text_f, self._recent_filler_ids,
                voice_id=vc_f.voice_model, cache_dir=cache_dir, provider=vc_f.voice_provider,
                tier_override="short", max_words=3,
            )
            if stage1 is None:
                filler_cache_miss = True
                return False
            s1_pcm = read_cached_filler_pcm(vc_f.voice_model, str(stage1["text"]), cache_dir=cache_dir)
            if not s1_pcm:
                filler_cache_miss = True
                return False
            active_bucket = bucket
            active_target_ms = float(stage1.get("target_ms") or DEFAULT_BUCKET_LATENCY_MS.get(bucket, 2800.0) * 0.78)
            filler_played = True
            filler_gen = self.next_playback_gen()
            fid = int(stage1["id"])
            with self.lock:
                self._recent_filler_ids = [*self._recent_filler_ids[-2:], fid]
            memory.increment_filler_uses(fid)
            s1_text = str(stage1["text"])
            def _play_one(pcm1: bytes = s1_pcm, txt1: str = s1_text, fgen: int = filler_gen) -> None:
                nonlocal filler_end_ms
                try:
                    if self.is_playback_cancelled(fgen):
                        return
                    try:
                        print(f'[FILLER] tier=short text="{txt1}"', flush=True)
                        play_pcm_stream(
                            (pcm1,), sample_rate=FILLER_SAMPLE_RATE, channels=FILLER_CHANNELS,
                            lead_silence_ms=100, stop_event=self.stop_speaking_event, on_mouth=_emit_mouth,
                        )
                    except Exception as exc:
                        print(f"[FILLER error] stage1 failed: {exc}", file=sys.stderr, flush=True)
                finally:
                    filler_end_ms = time.monotonic() * 1000.0
            filler_thread = threading.Thread(target=_play_one, name="filler-play", daemon=True)
            filler_thread.start()
            return True

        try:
            _stop_process(proc)
            self.set_state("THINKING")
            req_lang = _norm_req_lang(lang, default="auto")
            active_lang = "en" if req_lang == "en" else ("hinglish" if req_lang == "hinglish" else "en")
            pre_ent = self.active_entity()
            pre_vc, pre_skip = _entity_voice_cfg(self.cfg, pre_ent)
            wav_dur = wav_duration_seconds(wav_path)
            pre_tier = tier_for_wav_duration(wav_dur)
            if self.thinking_fillers and pre_tier and (not pre_skip) and pre_ent["kind"] != "pet":
                _start_filler_pair(pre_ent["id"], pre_vc, active_lang, "", wav_dur_f=wav_dur, tier_override=pre_tier)
            stt_lang: str | None = None if req_lang == "auto" else ("en" if req_lang == "en" else "hi")
            init_p = self._build_stt_vocab_prompt(req_lang)
            try:
                raw_tx, det_stt_lang = transcribe_wav(
                    wav_path, model_size=self.cfg.whisper_model, language=stt_lang,
                    beam_size=self.cfg.whisper_beam_size, initial_prompt=init_p,
                    condition_on_previous_text=self.cfg.whisper_condition_on_previous_text,
                    repetition_penalty=self.cfg.whisper_repetition_penalty,
                    no_repeat_ngram_size=self.cfg.whisper_no_repeat_ngram_size,
                )
                raw_str = str(raw_tx or "").strip()
                cleaned = devanagari_to_roman(raw_str).strip()
                active_lang = resolve_reply_language(raw_str, req_lang, detected_stt_lang=det_stt_lang)
                if active_lang == "en" and cleaned != raw_str:
                    active_lang = resolve_reply_language(cleaned, req_lang, detected_stt_lang=det_stt_lang)
            finally:
                wav_path.unlink(missing_ok=True)
            if not cleaned:
                _cancel_filler()
                emit("error", {"message": "No speech detected."}); return
            if _VOICE_STOP_RE.match(cleaned):
                _cancel_filler()
                self.interrupt_speaking()
                emit("transcript", {"text": cleaned, "language": active_lang})
                ack = "Theek hai, ruk gayi." if active_lang == "hinglish" else "Okay, stopping."
                self._emit_expression_event(emit, self.life.active_speaker, "soft_smile")
                emit("token", {"text": ack})
                self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": ack, "error": None}
                return
            emit("transcript", {"text": cleaned, "language": active_lang})
            is_piper = (self.cfg.voice_provider or "piper").strip().lower() == "piper"
            use_prep = is_piper and (active_lang in {"hi", "hinglish"} or (self.cfg.voice_single_voice and "hi" in (self.cfg.voice_model or "").lower()))
            reg, client = self._runtime(memory)
            ent_intent = _detect_entity_intent(cleaned, self.life)
            if ent_intent is not None:
                act, target_eid, switch_w = ent_intent
                if act == "portal_dismiss":
                    from assistant.voice.tts import build_proportional_cues
                    _cancel_filler()
                    emit("world", self.life.portal_dismiss(target_eid))
                    reply = f"Sent {target_eid.title()} back."
                    dur = max(0, len(reply) * 35)
                    emit("token", {"text": reply})
                    emit("audio_start", {"entity_id": self.life.active_speaker, "duration_ms": dur, "cues": build_proportional_cues(reply, dur)})
                    emit("audio_end", {"entity_id": self.life.active_speaker})
                    memory.add_chat_message(sid, "user", cleaned, entity_id=self.life.active_speaker)
                    memory.add_chat_message(sid, "assistant", reply, entity_id=self.life.active_speaker)
                    self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": reply, "error": None}
                    return
                if act == "portal_bring":
                    emit("world", self.life.portal_bring(target_eid))
                else:
                    emit("world", self.life.summon_entity(target_eid, switch_world=switch_w))
            active_ent = self.active_entity()
            ent_id = active_ent["id"]
            voice_cfg, skip_tts = _entity_voice_cfg(self.cfg, active_ent)
            ent_names = {e["id"]: e["name"] for e in self.life.entities.list_entities()}
            is_piper_v = (voice_cfg.voice_provider or "piper").strip().lower() == "piper"
            use_prep = is_piper_v and (active_lang in {"hi", "hinglish"} or (voice_cfg.voice_single_voice and "hi" in (voice_cfg.voice_model or "").lower()))
            is_edge_batch = (not skip_tts) and (voice_cfg.voice_provider or "").strip().lower() == "edge" and (not use_prep)
            live_speaker: _LiveSpeaker | None = None
            audio_sent = False
            def _emit_audio_start(meta: dict[str, Any] | None = None) -> None:
                nonlocal audio_sent, main_audio_start_ms
                if audio_sent:
                    return
                audio_sent = True
                main_audio_start_ms = time.monotonic() * 1000.0
                self.set_state("SPEAKING")
                m = meta or {}
                cues = list(m.get("cues") or [])
                beats = build_expression_timeline(
                    reply, user_text=cleaned, cues=cues or None, base_expr=voice_turn_expr,
                    expr_map=self.life.entities.load_expressions(ent_id),
                )
                payload: dict[str, Any] = {
                    "entity_id": ent_id,
                    "duration_ms": int(m.get("duration_ms") or 0),
                    "cues": cues,
                    "expression_beats": beats,
                }
                if reply:
                    payload["text"] = reply
                emit("audio_start", payload)
            on_audio = _emit_audio_start
            self.life.note_interaction(cleaned)
            places_v = self.life.list_places()
            cur_pid_v = str(self.life.snapshot().get("place_id") or "")
            cur_anchors_v = next((p.get("anchors") or [] for p in places_v if p.get("id") == cur_pid_v), [])
            intent_v = route_turn_intent(
                client, cleaned, places_v, cur_anchors_v, is_voice_turn=True,
                fallback_fn=lambda t: _intent_from_directives(t, is_voice_turn=True),
            )
            self._apply_envelope_meta(
                {"move_place": intent_v["move_place"], "move_anchor": intent_v["move_anchor"], "camera": intent_v["camera"], "expression": "neutral"},
                emit, ent_id,
            )
            if intent_v["speak_mode"] == "repeat_last":
                _cancel_filler()
                hist = memory.recent_chat_messages(session_id=sid, limit=24)
                last_asst = _find_last_substantive_reply(hist)
                if last_asst:
                    reply = _strip_expr_global(last_asst).strip()
                    vrep_expr = infer_expression(reply, cleaned)
                    self._emit_expression_event(emit, ent_id, vrep_expr)
                    emit("token", {"text": reply, "replay": True})
                    self._speak_reply_sse(reply, active_ent, voice_cfg, skip_tts, active_lang, emit, use_prep=use_prep, expression=vrep_expr)
                    self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": reply, "error": None}
                    return
            if intent_v["speak_mode"] == "say_exact" and intent_v["say_text"]:
                _cancel_filler()
                reply = intent_v["say_text"]
                uname = (self.cfg.persona_user_name or "").strip()
                if uname:
                    reply = re.sub(rf"\b{re.escape(uname)}\b", uname, reply, flags=re.IGNORECASE)
                vsay_expr = infer_expression(reply, cleaned)
                self._emit_expression_event(emit, ent_id, vsay_expr)
                emit("token", {"text": reply})
                memory.add_chat_message(sid, "user", cleaned, entity_id=ent_id)
                memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                self._speak_reply_sse(reply, active_ent, voice_cfg, skip_tts, active_lang, emit, use_prep=use_prep, expression=vsay_expr)
                self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": reply, "error": None}
                return
            if not intent_v["clean_prompt"] and (intent_v["camera"] != "keep" or intent_v["move_place"] or intent_v["move_anchor"]):
                _cancel_filler()
                hi = active_lang == "hinglish"
                reply = (
                    ("Aa gayi paas, bolo kya baat hai?" if hi else "Right here — what's up?")
                    if intent_v["camera"] == "closeup"
                    else (("Theek hai, apni jagah ja rahi hoon." if hi else "Heading back to my spot.") if intent_v["camera"] == "room" else ("Theek hai, aa gayi." if hi else "Moved over."))
                )
                vcam_expr = "soft_smile" if intent_v["camera"] == "closeup" else "neutral"
                self._emit_expression_event(emit, ent_id, vcam_expr)
                emit("token", {"text": reply})
                memory.add_chat_message(sid, "user", cleaned, entity_id=ent_id)
                memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                self._speak_reply_sse(reply, active_ent, voice_cfg, skip_tts, active_lang, emit, use_prep=use_prep, expression=vcam_expr)
                self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": reply, "error": None}
                return
            voice_turn_expr = "neutral"
            effective_v = intent_v["clean_prompt"] or cleaned
            explicit_place_v = None if active_ent["kind"] == "pet" else _detect_explicit_place_request(effective_v, self.life)
            explicit = None if active_ent["kind"] == "pet" else (_detect_explicit_app_request(effective_v, self.cfg.desktop_apps) or explicit_place_v)
            if explicit is not None:
                _cancel_filler()
                reply = _strip_expr_global(self._run_tool_and_reply(reg, client, explicit, effective_v, active_lang, emit, voice=True)).strip()
                voice_turn_expr = infer_expression(reply, effective_v)
            else:
                kb_blk, kb_hits = self._kb_hits(effective_v, reg) if active_ent["kind"] != "pet" else ("", [])
                if kb_hits: emit("kb", {"hits": kb_hits})
                if filler_thread is None and self.thinking_fillers and not skip_tts and active_ent["kind"] != "pet":
                    use_think = should_think_voice(effective_v, self.think_mode)
                    started = _start_filler_pair(ent_id, voice_cfg, active_lang, effective_v, wav_dur_f=wav_dur, use_think=use_think, kb_hit=bool(kb_hits))
                    if not started and filler_cache_miss and self._client_override is None:
                        print("[FILLERS] no cached filler available for this turn (warming priority set)", flush=True)
                        self.warm_fillers()
                learn_blk = build_learning_context(memory, effective_v, entity_id=ent_id, entity_names=ent_names)
                learn_part = f"\n\n{learn_blk}" if learn_blk else ""
                snap_v = self.life.snapshot("voice")
                life_note = (
                    f"Local time: {snap_v['local_time']} ({snap_v['time_slot']})."
                    if self.cfg.ui_stage_mode == "portrait"
                    else self.life.prompt_note("voice", entity=active_ent)
                )
                life_part = f"\n\n{life_note}" if life_note else ""
                if intent_v["camera"] != "keep" or intent_v["move_place"] or intent_v["move_anchor"]:
                    life_part += "\n\n[Action already done: moved/camera updated. Answer only the user's question directly without repeating move confirmations or refusing.]"
                history = [{"role": m["role"], "content": m["content"]} for m in memory.recent_chat_messages(session_id=sid, limit=12)]
                vibe_v = analyze_turn_vibe(effective_v, history, time_slot=str(snap_v.get("time_slot") or "night"))
                voice_vibe_name = vibe_v["vibe"]
                voice_reply_lang = active_lang
                vibe_part_v = f"\n\n{format_vibe_note(vibe_v)}"
                style_part_v = self._format_style_exemplars(memory, effective_v, ent_id, active_lang)
                anti_rep_v = build_anti_repetition_note(history)
                anti_rep_part_v = f"\n\n{anti_rep_v}" if anti_rep_v else ""
                voice_turn_expr = vibe_v["expression_hint"]
                voice_think = should_think_voice(effective_v, self.think_mode) and active_ent["kind"] != "pet"
                msgs = [{"role": "system", "content": _entity_system_prompt(self.cfg, active_ent) + "\n\n" + _VOICE_REPLY_HINT + learn_part + life_part + vibe_part_v + style_part_v + anti_rep_part_v}, *history, {"role": "system", "content": _lang_rule(active_lang)}, {"role": "user", "content": f"{kb_blk}{effective_v}{_lang_inline_tag(active_lang)}"}]
                if not skip_tts and not is_edge_batch:
                    live_speaker = _LiveSpeaker(
                        self, use_prep, lang=active_lang, voice_cfg=voice_cfg,
                        on_audio_start=on_audio, on_mouth=_emit_mouth, pre_wait=_wait_filler,
                    )
                def _safe_emit(ev: str, payload: dict[str, Any]) -> None:
                    with emit_lock:
                        emit(ev, payload)
                expr_emitted_v = False
                def _on_expr_v(name: str) -> None:
                    nonlocal expr_emitted_v, voice_turn_expr
                    expr_emitted_v = True
                    voice_turn_expr = str(name or voice_turn_expr).strip().lower()
                    self._emit_expression_event(_safe_emit, ent_id, voice_turn_expr)
                try:
                    res, state = self._stream_buffered(
                        client, msgs, voice_think, _safe_emit,
                        on_stream_tok=(live_speaker.feed if live_speaker else None),
                        on_expr=_on_expr_v,
                        defer_emit=is_edge_batch and (live_speaker is None),
                    )
                finally:
                    main_ready_ms = time.monotonic() * 1000.0
                    ready_event.set()
                if not res.ok:
                    if live_speaker: live_speaker.finish()
                    emit("error", {"message": res.error or "model request failed"}); return
                if state != "stream" and active_ent["kind"] != "pet" and (call := parse_tool_call(res.content)) is not None:
                    if live_speaker: live_speaker.finish()
                    live_speaker = None
                    reply = _strip_expr_global(self._run_tool_and_reply(reg, client, call, cleaned, active_lang, emit, voice=True)).strip()
                    if not expr_emitted_v:
                        voice_turn_expr = infer_expression(reply, cleaned)
                        self._emit_expression_event(_safe_emit, ent_id, voice_turn_expr)
                else:
                    reply = _strip_expr_global(res.content).strip()
                    if not expr_emitted_v:
                        inferred_v = infer_expression(reply, cleaned)
                        voice_turn_expr = inferred_v if inferred_v != "soft_smile" else vibe_v["expression_hint"]
                        self._emit_expression_event(_safe_emit, ent_id, voice_turn_expr)
                    if state != "stream" and reply and not (is_edge_batch and live_speaker is None):
                        emit("token", {"text": reply})
                        if live_speaker: live_speaker.feed(reply)
            if reply:
                memory.add_chat_message(sid, "user", cleaned, entity_id=ent_id); memory.add_chat_message(sid, "assistant", reply, entity_id=ent_id)
                self._maybe_emit_hint(memory, cleaned, emit)
                try:
                    if skip_tts:
                        from assistant.voice.tts import build_proportional_cues
                        dur = max(0, len(reply) * 35)
                        _emit_audio_start({"duration_ms": dur, "cues": build_proportional_cues(reply, dur)})
                    elif is_edge_batch and live_speaker is None:
                        from assistant.voice.providers.edge_provider import prosody_for_expression, stream_edge_chunks_to_pwcat
                        rate_v, pitch_v = prosody_for_expression(voice_turn_expr, fallback_rate=voice_cfg.voice_rate)
                        gen = self.playback_gen if filler_thread is not None else self.next_playback_gen()
                        t0 = time.monotonic()
                        try:
                            import inspect
                            sig = inspect.signature(stream_edge_chunks_to_pwcat).parameters
                            kw: dict[str, Any] = {
                                "stop_check": lambda: self.is_playback_cancelled(gen),
                                "on_audio_start": _emit_audio_start,
                            }
                            if "on_mouth" in sig:
                                kw["on_mouth"] = _emit_mouth
                            if "rate" in sig:
                                kw["rate"] = rate_v
                            if "pitch" in sig:
                                kw["pitch"] = pitch_v
                            if "pre_wait" in sig:
                                kw["pre_wait"] = _wait_filler
                            else:
                                _wait_filler()
                            fa, _timings = stream_edge_chunks_to_pwcat(reply, voice_cfg, **kw)
                            print(f"[TTS] lang={active_lang} provider=edge rate={rate_v} pitch={pitch_v} first_audio={int(max(0.0, fa))}ms total={int((time.monotonic() - t0) * 1000)}ms", flush=True)
                            if not audio_sent:
                                _emit_audio_start()
                        except Exception as exc:
                            print(f"[TTS error] edge-tts batch failed ({exc}); falling back to piper", file=sys.stderr, flush=True)
                            if not self.is_playback_cancelled(gen):
                                try:
                                    _wait_filler()
                                    fb_cfg = _cfg_with(voice_cfg, voice_provider="piper", voice_single_voice=True, voice_model=voice_cfg.voice_fallback_model or voice_cfg.en_voice_model)
                                    self._speak_sentences(reply, False, lang=active_lang, voice_cfg=fb_cfg, on_audio_start=on_audio, on_mouth=_emit_mouth)
                                except Exception as fb_exc:
                                    emit("audio_error", {"message": str(fb_exc)})
                    elif live_speaker is not None:
                        live_speaker.finish()
                    else:
                        _wait_filler()
                        self._speak_sentences(reply, use_prep, lang=active_lang, voice_cfg=voice_cfg, on_audio_start=on_audio, on_mouth=_emit_mouth)
                finally:
                    _wait_filler()
                    _emit_mouth(0.0)
                    if audio_sent:
                        emit("audio_end", {"entity_id": ent_id})
                    elif reply and is_edge_batch and live_speaker is None:
                        emit("token", {"text": reply})
                    if filler_played and (not filler_cancelled) and active_bucket and main_audio_start_ms > 0:
                        f_end = filler_end_ms or main_audio_start_ms
                        m_ready = main_ready_ms or main_audio_start_ms
                        gap_ms = max(0.0, main_audio_start_ms - f_end)
                        overrun_ms = max(0.0, f_end - m_ready)
                        total_wait_ms = max(0.0, m_ready - turn_start_ms)
                        try:
                            record_filler_outcome(memory, active_bucket, total_wait_ms, gap_ms, overrun_ms)
                            print(f"[FILLER-TUNE] bucket={active_bucket} target={int(active_target_ms)}ms gap={int(gap_ms)}ms overrun={int(overrun_ms)}ms", flush=True)
                        except Exception:
                            pass
            else:
                _wait_filler()
                _emit_mouth(0.0)
            self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": reply, "error": None}
        except Exception as exc:
            self.last_voice = {"ts": time.time(), "transcript": cleaned, "reply": reply, "error": str(exc)}
            emit("error", {"message": str(exc)})
        finally:
            wav_path.unlink(missing_ok=True)
            memory.close()
            if not (self.stop_speaking_event.is_set() and self.state == "LISTENING"):
                self.set_state("IDLE")
            self.tl.emit = None
            emit("done", {"reply": reply, "transcript": cleaned, "lang": voice_reply_lang, "vibe": voice_vibe_name})

class CompanionHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    def __init__(self, addr: tuple[str, int], bridge: UIBridge) -> None: self.bridge = bridge; super().__init__(addr, _Handler)
    def server_close(self) -> None:
        self.bridge.scheduler.stop()
        try:
            from assistant.voice.providers.edge_provider import close_edge_loop
            close_edge_loop()
        except Exception:
            pass
        super().server_close()

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, _fmt: str, *_args: Any) -> None: pass
    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(body))); self.end_headers()
        if not getattr(self, "_is_head", False):
            self.wfile.write(body)
    def _json(self, code: int, data: dict[str, Any]) -> None: self._send(code, "application/json", json.dumps(data).encode("utf-8"))
    def _tok_ok(self) -> bool: got = self.headers.get("X-Companion-Token") or ""; return bool(got) and secrets.compare_digest(got, self.server.bridge.token)  # type: ignore[attr-defined]
    def do_HEAD(self) -> None:
        self._is_head = True
        try: self.do_GET()
        finally: self._is_head = False
    def do_GET(self) -> None:
        path, bridge = unquote(urlparse(self.path).path), self.server.bridge  # type: ignore[attr-defined]
        if path == "/": self._send(200, _MIME[".html"], (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace(_TOKEN_TAG, bridge.token).encode("utf-8")); return
        if path == "/api/status": self._json(200, bridge.status()); return
        if path == "/api/history": self._json(200, bridge.get_history()); return
        if path == "/api/memories": self._json(200, {"memories": bridge.list_memories()}); return
        if path == "/api/reminders": self._json(200, {"reminders": bridge.list_reminders()}); return
        if path == "/api/life": self._json(200, bridge.life_snapshot()); return
        if path == "/api/world" or path == "/api/worlds": self._json(200, bridge.world_payload()); return
        if path == "/api/entities": self._json(200, bridge.entities_payload()); return
        if path.startswith("/api/entities/") and "/animations" in path:
            raw_path = urlparse(self.path).path
            if "%2f" in raw_path.lower() or "%5c" in raw_path.lower() or "%2e%2e" in raw_path.lower():
                self._json(400, {"error": "Invalid animation path."}); return
            rest = path[len("/api/entities/"):]
            parts = [p for p in rest.split("/") if p != ""]
            if len(parts) == 2 and parts[1] == "animations":
                try: anims = bridge.life.entities.list_animations(parts[0])
                except ValueError: self._json(400, {"error": "Invalid entity id."}); return
                self._json(200, {"animations": anims}); return
            if len(parts) == 3 and parts[1] == "animations":
                try: af = bridge.life.entities.animation_file(parts[0], parts[2])
                except ValueError: self._json(400, {"error": "Invalid animation path."}); return
                if af is None: self._json(404, {"error": "Animation not found."}); return
                self._send(200, "model/gltf-binary", af.read_bytes()); return
            self._json(400, {"error": "Invalid animation path."}); return
        if path.startswith("/api/entities/") and path.endswith("/avatar"):
            raw_slug = path[len("/api/entities/"):-len("/avatar")].strip("/")
            if "%2f" in self.path.lower() or "%5c" in self.path.lower() or "%2e%2e" in self.path.lower() or ".." in raw_slug or "/" in raw_slug or "\\" in raw_slug:
                self._json(400, {"error": "Invalid entity id."}); return
            try: av = bridge.life.entities.avatar_file(raw_slug, prefer_vrm=True)
            except ValueError: self._json(400, {"error": "Invalid entity id."}); return
            if av is None: self._json(404, {"error": "No avatar."}); return
            self._send(200, _MIME.get(av.suffix.lower(), "application/octet-stream"), av.read_bytes()); return
        if path.startswith("/api/entities/") and path.endswith("/expressions"):
            raw_slug = path[len("/api/entities/"):-len("/expressions")].strip("/")
            if "%2f" in self.path.lower() or "%5c" in self.path.lower() or "%2e%2e" in self.path.lower() or ".." in raw_slug or "/" in raw_slug or "\\" in raw_slug:
                self._json(400, {"error": "Invalid entity id."}); return
            try: ef = bridge.life.entities.expressions_file(raw_slug)
            except ValueError: self._json(400, {"error": "Invalid entity id."}); return
            if ef is None: self._json(404, {"error": "No expressions."}); return
            self._send(200, "application/json", ef.read_bytes()); return
        if path == "/api/fillers": self._json(200, {"fillers": bridge.list_fillers()}); return
        if path == "/api/feedback/exemplars": self._json(200, {"exemplars": bridge.list_style_exemplars()}); return
        if path == "/api/apps": self._json(200, {"apps": bridge.list_apps()}); return
        if path == "/api/settings": self._json(200, bridge.get_settings()); return
        if path == "/api/learning": self._json(200, bridge.get_learning()); return
        if path == "/api/scenes": self._json(200, {"scenes": bridge.list_scenes()}); return
        if path.startswith("/api/scenes/"):
            raw_path = urlparse(self.path).path
            raw_rest = raw_path[len("/api/scenes/"):]
            if "%2f" in raw_rest.lower() or "%5c" in raw_rest.lower() or "%2e%2e" in raw_rest.lower():
                self._json(400, {"error": "Invalid scene filename."}); return
            decoded = unquote(raw_rest)
            parts = decoded.split("/")
            if len(parts) == 2 and parts[1] == "model":
                try: glb = bridge.life.scene_glb_file(parts[0])
                except ValueError: self._json(400, {"error": "Invalid scene id."}); return
                if glb is None: self._json(404, {"error": "Scene model not found."}); return
                self._send(200, "model/gltf-binary", glb.read_bytes()); return
            if len(parts) == 1:
                code, sc = bridge.scene_file(parts[0])
            elif len(parts) == 2:
                code, sc = bridge.scene_place_file(parts[0], parts[1])
            else:
                self._json(400, {"error": "Invalid scene path."}); return
            if code != 200 or sc is None:
                self._json(code, {"error": "Invalid scene filename." if code == 400 else "Scene not found."}); return
            self._send(200, _MIME.get(sc.suffix.lower(), "application/octet-stream"), sc.read_bytes()); return
        if path == "/api/avatar":
            av = bridge.avatar_file()
            if av is None: self._json(404, {"error": "No avatar found."}); return
            self._send(200, _MIME.get(av.suffix.lower(), "application/octet-stream"), av.read_bytes()); return
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            if "\x00" in rel or "\\" in rel or ".." in Path(rel).parts or rel.startswith("/"): self._json(403, {"error": "Forbidden."}); return
            target = (STATIC_DIR / rel).resolve()
            if not target.is_relative_to(STATIC_DIR.resolve()): self._json(403, {"error": "Forbidden."}); return
            if not target.is_file(): self._json(404, {"error": "Not found."}); return
            self._send(200, _MIME.get(target.suffix.lower(), "application/octet-stream"), target.read_bytes()); return
        self._json(404, {"error": "Not found."})
    def do_POST(self) -> None:
        if not self._tok_ok(): self._json(403, {"error": "Invalid X-Companion-Token."}); return
        path, bridge, n = urlparse(self.path).path, self.server.bridge, int(self.headers.get("Content-Length") or "0")  # type: ignore[attr-defined]
        try: body = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
        except (ValueError, UnicodeDecodeError): self._json(400, {"error": "Invalid JSON."}); return
        if path == "/api/confirm": ok = bridge.resolve_confirm(str(body.get("id") or ""), bool(body.get("approved"))); self._json(200 if ok else 404, {"ok": ok}); return
        if path == "/api/world/place": c, d = bridge.set_world_place(str(body.get("place") or ""), body.get("anchor")); self._json(c, d); return
        if path == "/api/worlds/mode": c, d = bridge.set_world_mode(str(body.get("place") or ""), str(body.get("render_mode") or body.get("mode") or "")); self._json(c, d); return
        if path == "/api/worlds/view3d": c, d = bridge.set_world_view_3d(body if isinstance(body, dict) else {}); self._json(c, d); return
        if path == "/api/world/interact": c, d = bridge.interact_world(str(body.get("anchor") or "")); self._json(c, d); return
        if path == "/api/world/anchors": c, d = bridge.save_world_anchor(body if isinstance(body, dict) else {}); self._json(c, d); return
        if path == "/api/world/hide": c, d = bridge.hide_world_place(str(body.get("place") or "")); self._json(c, d); return
        if path == "/api/world/restore": c, d = bridge.restore_world_places(); self._json(c, d); return
        if path == "/api/world/scan": c, d = bridge.scan_world_place(str(body.get("place") or ""), force=bool(body.get("force", True))); self._json(c, d); return
        if path == "/api/entities/summon": c, d = bridge.summon_world_entity(str(body.get("entity_id") or body.get("entity") or ""), str(body.get("mode") or "switch")); self._json(c, d); return
        if path == "/api/entities/dismiss": c, d = bridge.dismiss_world_entity(str(body.get("entity_id") or body.get("entity") or "")); self._json(c, d); return
        if path == "/api/apps/permission": c, d = bridge.set_app_permission(str(body.get("app") or ""), str(body.get("permission") or "")); self._json(c, d); return
        if path == "/api/apps/add": c, d = bridge.add_custom_app(body if isinstance(body, dict) else {}); self._json(c, d); return
        if path == "/api/settings": c, d = bridge.update_settings(body if isinstance(body, dict) else {}); self._json(c, d); return
        if path == "/api/session/new": self._json(200, bridge.new_session()); return
        if path == "/api/feedback": c, d = bridge.save_style_feedback(body if isinstance(body, dict) else {}); self._json(c, d); return
        if path == "/api/learn/reflect": self._json(200, bridge.reflect_current_session()); return
        if path == "/api/memories":
            cat, content = str(body.get("category") or "").strip(), str(body.get("content") or "").strip()
            if not cat or not content: self._json(400, {"error": "Category and content are required."}); return
            self._json(200, bridge.save_memory(cat, content)); return
        if path == "/api/index": self._json(200, bridge.run_index(str(body.get("path") or "").strip())); return
        if path == "/api/voice/start": c, d = bridge.voice_start(str(body.get("lang") or body.get("language") or "auto").lower()); self._json(c, d); return
        if path == "/api/voice/interrupt": self._json(200, bridge.interrupt_speaking()); return
        if path == "/api/voice/stop":
            rec = bridge.take_recording()
            if rec is None: self._json(409, {"error": "Not currently recording."}); return
            v_lang = _norm_req_lang(body.get("lang") or body.get("language"), default=rec[2])
            self.send_response(200); self.send_header("Content-Type", "text/event-stream; charset=utf-8"); self.send_header("Cache-Control", "no-cache"); self.send_header("X-Accel-Buffering", "no"); self.end_headers()
            def emit_v(event: str, data: dict[str, Any]) -> None:
                try: self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")); self.wfile.flush()
                except OSError: pass
            bridge.stream_voice_stop(rec[0], rec[1], v_lang, emit_v); return
        if path == "/api/chat":
            msg = str(body.get("message") or "").strip()
            if not msg: self._json(400, {"error": "Empty message."}); return
            self.send_response(200); self.send_header("Content-Type", "text/event-stream; charset=utf-8"); self.send_header("Cache-Control", "no-cache"); self.send_header("X-Accel-Buffering", "no"); self.end_headers()
            def emit(event: str, data: dict[str, Any]) -> None:
                try: self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")); self.wfile.flush()
                except OSError: pass
            bridge.run_chat(msg, str(body.get("think_mode") or "auto"), emit, lang=_norm_req_lang(body.get("lang") or body.get("language"), default="auto"), speak=bool(body.get("speak", False))); return
        self._json(404, {"error": "Not found."})
    def do_DELETE(self) -> None:
        if not self._tok_ok(): self._json(403, {"error": "Invalid X-Companion-Token."}); return
        path, bridge = unquote(urlparse(self.path).path), self.server.bridge  # type: ignore[attr-defined]
        if path.startswith("/api/memories/"):
            raw_id = path[len("/api/memories/"):].strip()
            try: mem_id = int(raw_id)
            except ValueError: self._json(400, {"error": "Memory id must be an integer."}); return
            self._json(200, bridge.delete_memory(mem_id)); return
        if path.startswith("/api/learning/lessons/"):
            raw_id = path[len("/api/learning/lessons/"):].strip()
            try: lid = int(raw_id)
            except ValueError: self._json(400, {"error": "Lesson id must be an integer."}); return
            self._json(200, bridge.delete_lesson(lid)); return
        if path.startswith("/api/fillers/"):
            raw_id = path[len("/api/fillers/"):].strip()
            try: fid = int(raw_id)
            except ValueError: self._json(400, {"error": "Filler id must be an integer."}); return
            self._json(200, bridge.delete_filler(fid)); return
        if path.startswith("/api/feedback/exemplars/"):
            raw_id = path[len("/api/feedback/exemplars/"):].strip()
            try: ex_id = int(raw_id)
            except ValueError: self._json(400, {"error": "Exemplar id must be an integer."}); return
            self._json(200, bridge.delete_style_exemplar(ex_id)); return
        if path.startswith("/api/world/anchors/"):
            raw_rest = urlparse(self.path).path[len("/api/world/anchors/"):]
            if "%2f" in raw_rest.lower() or "%5c" in raw_rest.lower() or "%2e%2e" in raw_rest.lower():
                self._json(400, {"ok": False, "error": "Invalid anchor path."}); return
            parts = unquote(raw_rest).split("/")
            if len(parts) != 2:
                self._json(400, {"ok": False, "error": "Expected /api/world/anchors/<place>/<anchor_id>."}); return
            c, d = bridge.delete_world_anchor(parts[0], parts[1]); self._json(c, d); return
        self._json(404, {"error": "Not found."})

def create_server(cfg: Config | None = None, host: str = "127.0.0.1", port: int | None = None, client: OllamaClient | None = None) -> CompanionHTTPServer:
    """Create loopback-only CompanionHTTPServer (default 127.0.0.1:8765)."""
    if host != "127.0.0.1": raise ValueError("UI server must bind strictly to 127.0.0.1.")
    resolved = int(os.environ.get("COMPANION_UI_PORT", "8765")) if port is None else port
    return CompanionHTTPServer((host, resolved), UIBridge(cfg if cfg is not None else load_config(), client=client))
