"""Ultra-compact sparse-JSON micro-intent router with 0 ms cue gate."""

from __future__ import annotations

import inspect, json, re, time
from collections.abc import Callable
from typing import Any

_NEGATE_SPEECH_RE = re.compile(
    r"(?:\bdon'?t\s+speak\b|\bdo\s+not\s+speak\b|\bbolna\s+mat\b|\bmat\s+bol(?:o|na)?\b|\bsilently\b|\bchup\s+chap\b)",
    re.IGNORECASE,
)
_TYPED_VOICE_ON_RE = re.compile(
    r"(?:\btum\s+bol(?:o|ti\s+raho)?\s+(?:main|me|mein)\s+(?:type|taip|likh)\b|"
    r"तुम\s+बोलो\s+मैं\s+(?:टाइप|लिख)|"
    r"\b(?:keep\s+)?(?:speaking|talking)\s+while\s+i\s+type\b|"
    r"\byou\s+(?:speak|talk)\s*,?\s*i(?:'?ll|\s+will)?\s+type\b|"
    r"\bspeak\s+(?:all\s+)?your\s+replies\b|"
    r"\balways\s+speak(?:\s+back)?\b|"
    r"\bbol\s*(?:ke|kar)\s+hi\s+(?:jawab|bata(?:o|na)|sunao)\b|"
    r"\bvoice\s+mode\s+on\b)",
    re.IGNORECASE,
)
_TYPED_VOICE_OFF_RE = re.compile(
    r"(?:\b(?:ab\s+)?sirf\s+(?:text|likh)\s*(?:karo|kar|ke\s+(?:batao|batana|jawab))?\b|"
    r"(?:अब\s+)?सिर्फ\s*(?:टेक्स्ट|लिख)|"
    r"\blikh\s*(?:ke|kar)\s+hi\s+(?:bata(?:o|na)|jawab)\b|"
    r"\bstop\s+speaking(?:\s+replies)?\b|"
    r"\bsilent\s+mode\b|"
    r"\btext[\s-]+only(?:\s+mode)?\b|"
    r"\bvoice\s+mode\s+off\b|"
    r"\bab\s+mat\s+bol(?:o|na)?\b|"
    r"\bdon'?t\s+speak\s+anymore\b)",
    re.IGNORECASE,
)


def is_speech_negated(text: str) -> bool:
    """Return True if the message explicitly asks Aria NOT to speak."""
    return bool(_NEGATE_SPEECH_RE.search(str(text or "")))


def detect_typed_voice_mode(text: str) -> bool | None:
    """Detect conversational 'you speak, I'll type' mode toggles (True/False/None)."""
    raw = str(text or "").strip()
    if not raw:
        return None
    if _TYPED_VOICE_OFF_RE.search(raw):
        return False
    if _TYPED_VOICE_ON_RE.search(raw):
        return True
    return None
_PURE_CAM_RE = re.compile(
    r"^(?:hey\s+|aria[, ]+|please\s+|ok(?:ay)?[, ]+)*(?:go\s+back|come\s+closer?|wapas\s+ja(?:o|iye)?|paas\s+aa(?:o|iye)?|pass\s+aa(?:o|iye)?)[.!?\s]*$",
    re.IGNORECASE,
)
_CHAIR_DESK_RE = re.compile(r"\b(?:chair|kursi|cher|study\s+desk|study\s+table|\bdesk\b)\b", re.IGNORECASE)
_BED_LOUNGE_RE = re.compile(r"\b(?:bed|lounge|so\s*jao|sojao|couch|sofa)\b", re.IGNORECASE)

SPEAK_MODES = ("none", "speak_reply", "repeat_last", "say_exact")
CAMERA_MODES = ("keep", "closeup", "room")
_SPARSE_SPEAK = {"r": "speak_reply", "p": "repeat_last", "q": "say_exact"}
_SPARSE_CAM = {"in": "closeup", "out": "room"}
_SPARSE_KEYS = frozenset({"s", "q", "c", "pl", "an", "only"})
_FULL_KEYS = frozenset({"speak_mode", "camera", "clean_prompt", "move_place", "move_anchor"})

INTENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "s": {"type": "string", "enum": ["r", "p", "q"]},
        "q": {"type": "string"},
        "c": {"type": "string", "enum": ["in", "out"]},
        "pl": {"type": "string"},
        "an": {"type": "string"},
        "only": {"type": "boolean"},
    },
    "additionalProperties": False,
}

_CUE_ROOTS = (
    "speak", "speek", "say", "voice", "aloud", "loud", "read", "audio",
    "bol", "suna", "aawaz", "awaz", "again", "agian", "agin", "repeat",
    "dobara", "baar", "silent", "quiet", "mute", "close", "zoom", "paas",
    "pass", "samne", "idhar", "back", "wapas", "waps", "door", "spot",
    "bed", "desk", "window", "chair", "kursi", "cher", "table", "baith", "petho", "khidki",
    "lounge", "move", "go to", "jao",
    "aao", "chalo",
)

_ROUTER_PROMPT = (
    "Output ONLY tiny sparse JSON (omit empty keys, {} if normal chat):\n"
    "s:\"r\"(speak reply)|\"p\"(repeat last)|\"q\"(say exact phrase q)\n"
    "c:\"in\"(closeup)|\"out\"(room); pl:<place id>; an:<anchor id>; only:true(no question left)\n"
    "Negation/trap (\"don't speak\",\"bolna mat\",\"silently\",\"voice recognition\",\"say I have a list\",\"close to crashing\")->omit s/c.\n"
    "Examples:\n"
    "\"explain tuple with voice\"->{\"s\":\"r\"}\n"
    "\"go back and explain list with voice\"->{\"s\":\"r\",\"c\":\"out\"}\n"
    "\"come close and say leo\"->{\"s\":\"q\",\"q\":\"Leo\",\"c\":\"in\",\"only\":true}\n"
    "\"bas hey leo bol de\"->{\"s\":\"q\",\"q\":\"Hey Leo\",\"only\":true}\n"
    "\"speak agian\"/\"ek baar aur suna\"/\"dobara bol ke sunao\"->{\"s\":\"p\",\"only\":true}\n"
    "\"come close\"->{\"c\":\"in\",\"only\":true}\n"
    "\"go back to bed and explain sets silently\"->{\"c\":\"out\",\"an\":\"bed\"}\n"
    "\"bolna mat, python samjha\"/\"how does voice recognition work?\"->{}\n"
    "\"say I have a list of numbers\"/\"my laptop is close to crashing\"->{}"
)


def _strip_outer_quotes(text: str) -> str:
    s = str(text or "").strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in {'"', "'"}:
        s = s[1:-1].strip()
    return s


def _collect_ids_and_labels(places: list[Any], anchors: list[Any]) -> tuple[set[str], set[str], set[str]]:
    pids, aids, labels = set(), set(), set()
    for p in places or []:
        if isinstance(p, dict):
            if p.get("id"): pids.add(str(p["id"]).strip().lower())
            if p.get("label"): labels.add(str(p["label"]).strip().lower())
            for a in p.get("anchors") or []:
                if isinstance(a, dict):
                    if a.get("id"): aids.add(str(a["id"]).strip().lower())
                    if a.get("label"): labels.add(str(a["label"]).strip().lower())
        elif isinstance(p, str) and p.strip():
            pids.add(p.strip().lower())
    for a in anchors or []:
        if isinstance(a, dict):
            if a.get("id"): aids.add(str(a["id"]).strip().lower())
            if a.get("label"): labels.add(str(a["label"]).strip().lower())
        elif isinstance(a, str) and a.strip():
            aids.add(a.strip().lower())
    return pids, aids, labels


def _needs_llm_routing(text: str, places: list[Any], anchors: list[Any]) -> bool:
    """Fast 0 ms cue gate: skip Ollama completely when no command cue or place/anchor appears."""
    low = str(text or "").lower()
    if any(root in low for root in _CUE_ROOTS):
        return True
    pids, aids, labels = _collect_ids_and_labels(places, anchors)
    return any(tok and tok in low for tok in (pids | aids | labels))


def _empty_intent(clean_prompt: str, is_voice_turn: bool) -> dict[str, Any]:
    return {"speak_mode": "speak_reply" if is_voice_turn else "none", "say_text": "", "camera": "keep", "move_place": "", "move_anchor": "", "clean_prompt": clean_prompt}


def _norm_intent(raw: dict[str, Any], user_text: str, place_ids: set[str], anchor_ids: set[str], is_voice_turn: bool) -> dict[str, Any]:
    if not raw or (raw.keys() <= _SPARSE_KEYS):
        sm = _SPARSE_SPEAK.get(str(raw.get("s") or "").strip().lower(), "none")
        say_text = str(raw.get("q") or "").strip() if sm == "say_exact" else ""
        cam = _SPARSE_CAM.get(str(raw.get("c") or "").strip().lower(), "keep")
        mp, ma = str(raw.get("pl") or "").strip().lower(), str(raw.get("an") or "").strip().lower()
        cp = "" if (bool(raw.get("only")) or sm in {"repeat_last", "say_exact"}) else user_text
    else:
        sm = str(raw.get("speak_mode") or "none").strip().lower()
        say_text = str(raw.get("say_text") or "").strip() if sm == "say_exact" else ""
        cam = str(raw.get("camera") or "keep").strip().lower()
        mp, ma = str(raw.get("move_place") or "").strip().lower(), str(raw.get("move_anchor") or "").strip().lower()
        cp = str(raw.get("clean_prompt") if "clean_prompt" in raw else user_text).strip()
    if sm not in SPEAK_MODES or (is_voice_turn and sm == "none"):
        sm = "speak_reply" if is_voice_turn else "none"
    if sm == "say_exact" and not say_text:
        sm = "speak_reply" if is_voice_turn else "none"
    cam = cam if cam in CAMERA_MODES else "keep"
    return {"speak_mode": sm, "say_text": say_text, "camera": cam, "move_place": mp if mp in place_ids else "", "move_anchor": ma if ma in anchor_ids else "", "clean_prompt": cp}


def route_turn_intent(
    ollama: Any, user_text: str, places: list[Any], anchors: list[Any],
    is_voice_turn: bool = False, fallback_fn: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Classify turn intent via 0 ms cue gate + sparse think=False JSON (1-10 tokens)."""
    text = _strip_outer_quotes(user_text)
    if not text or not _needs_llm_routing(text, places, anchors):
        return _empty_intent(text, is_voice_turn)
    place_ids, anchor_ids, _labels = _collect_ids_and_labels(places, anchors)
    ctx_note = f"places:{','.join(sorted(place_ids)) or 'home'} anchors:{','.join(sorted(anchor_ids)) or 'desk'}"
    msgs = [{"role": "system", "content": _ROUTER_PROMPT + "\n" + ctx_note}, {"role": "user", "content": text}]
    t0, parsed, fb_reason = time.monotonic(), None, ""
    if ollama is not None and hasattr(ollama, "chat"):
        try:
            sig = inspect.signature(ollama.chat).parameters
            kw: dict[str, Any] = {}
            if "think" in sig: kw["think"] = False
            if "temperature" in sig: kw["temperature"] = 0.0
            if "num_predict" in sig: kw["num_predict"] = 28
            if "timeout_s" in sig: kw["timeout_s"] = 12.0
            if "format" in sig: kw["format"] = "json"
            elif "response_format" in sig: kw["response_format"] = "json"
            res = ollama.chat(msgs, **kw)
            raw_c = str(getattr(res, "content", "") or "").strip()
            if not getattr(res, "ok", False):
                fb_reason = str(getattr(res, "error", "") or "ollama returned ok=False")
            elif not raw_c:
                fb_reason = "empty content"
            else:
                cand = json.loads(raw_c)
                if isinstance(cand, dict) and (not cand or bool(cand.keys() & (_SPARSE_KEYS | _FULL_KEYS))):
                    parsed = cand
                else:
                    fb_reason = f"missing intent keys in {raw_c[:80]!r}"
        except Exception as exc:
            fb_reason = f"{type(exc).__name__}: {exc}"
    else:
        fb_reason = "no ollama client"
    if parsed is not None:
        out = _norm_intent(parsed, text, place_ids, anchor_ids, is_voice_turn)
    else:
        print(f"[INTENT-FALLBACK] reason={fb_reason}", flush=True)
        out = _norm_intent(fallback_fn(text), text, place_ids, anchor_ids, is_voice_turn) if fallback_fn else _empty_intent(text, is_voice_turn)
    if _NEGATE_SPEECH_RE.search(text):
        out["speak_mode"] = "none"
        out["say_text"] = ""
    if out["camera"] != "keep" and _PURE_CAM_RE.match(text):
        out["clean_prompt"] = ""
    if _CHAIR_DESK_RE.search(text) and not _BED_LOUNGE_RE.search(text):
        desk_id = next((a for a in ("study_desk", "desk") if a in anchor_ids), "")
        if desk_id:
            out["move_anchor"] = desk_id
    elif _BED_LOUNGE_RE.search(text) and not _CHAIR_DESK_RE.search(text):
        bed_id = next((a for a in ("bed", "lounge_spot") if a in anchor_ids), "")
        if bed_id:
            out["move_anchor"] = bed_id
    ms = int((time.monotonic() - t0) * 1000.0)
    print(f"[INTENT] speak={out['speak_mode']} camera={out['camera']} place={out['move_place'] or '-'} anchor={out['move_anchor'] or '-'} ({ms}ms)", flush=True)
    return out