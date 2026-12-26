"""Deterministic conversational vibe classifier for Interaction-First Aria (0 ms, no LLM)."""

from __future__ import annotations

import re
from typing import Any

_CARE_PATTERNS = re.compile(
    r"\b(?:tired|exhausted|stressed|stress|frustrated|overwhelmed|sad|upset|anxious|depressed|"
    r"burnt?\s*out|burnout|headache|sick|lonely|hopeless|panic|crying|rough\s+day|bad\s+day|"
    r"thak\s+gay[ai]|thak\s+chuk[ai]|dimag\s+kharab|mood\s+kharab|pareshan|bura\s+lag|"
    r"neend\s+aa|himmat\s+nahi|bahut\s+zyada|mann\s+nahi|ro\s+rah[ai]|tensed?|tension)\b",
    re.IGNORECASE,
)
_SLEEP_PATTERNS = re.compile(r"\b(?:sleepy|neend|sone\s+ja|good\s*night|gn|so\s+rah[ai])\b", re.IGNORECASE)
_TECH_PATTERNS = re.compile(
    r"\b(?:code|coding|debug|debugging|traceback|error|exception|bug|syntax|refactor|compile|"
    r"python|pytorch|numpy|pandas|sklearn|sql|sqlite|javascript|html|css|bash|linux|git|docker|"
    r"api|json|regex|algorithm|complexity|neural|backprop\w*|gradient|transformer|llm|rag|dataset|"
    r"explain|how\s+does|how\s+do|how\s+to|why\s+does|why\s+is|difference\s+between|compare|"
    r"fix\s+this|stack\s*trace|function|class|dict|list|tuple|async|thread|samjha[ow]|farak|"
    r"kaise\s+kaam|implement|architecture|optimize)\b",
    re.IGNORECASE,
)
_TEASE_PATTERNS = re.compile(
    r"\b(?:hi|hello|hey|yo|sup|heya|namaste|bored|bore\s+ho|kya\s+kar\s+rah[ai]|"
    r"kya\s+chal\s+raha|kya\s+haal|roast|challenge|bet\s+you|nice\s+try|tease|joke|funny|"
    r"haha+|lol+|lmao|hehe+|sun\s+na|miss\s+me|yaad\s+aay[ai]|ooh+|boom|"
    r"maza|mast|pakka|drama|chup\s+chap|kuch\s+bol|tum\s+bolo|main\s+type|me\s+type|"
    r"bol\s+ke|sunao|busy\s+th[ai]|baat\s+karo|thodi\s+baat|kya\s+scene|batao|batana|"
    r"yaar|bhai|chill)\b",
    re.IGNORECASE,
)
_HINGLISH_MARKERS = re.compile(
    r"\b(?:yaar|bhai|tum|tumhara|tumko|aap|kya|kaise|kyun|kyu|bolo|bol|sunao|suno|thak|"
    r"karta|karti|karunga|karungi|hai|nahi|ruko|baat|samjha|samjhao|taip|"
    r"batao|batana|mera|meri|mujhe|toh|lekin|aur|bhi|ab|karo|thi|tha|hoon|hu)\b|[\u0900-\u097F]",
    re.IGNORECASE,
)
_CURIOUS_PATTERNS = re.compile(
    r"\b(?:what\s+do\s+you\s+think|should\s+i|your\s+take|opinion|brainstorm|idea|ideas|"
    r"suggest|recommend|which\s+is\s+better|kya\s+lagta|kya\s+karun|soch\s+rah[ai]|"
    r"plan|future|career|movie|book|song|music|dream|wonder|imagine|what\s+if)\b",
    re.IGNORECASE,
)

VIBE_SPECS: dict[str, dict[str, str]] = {
    "warm_care": {
        "vibe": "warm_care",
        "expression_hint": "warm_care",
        "prosody_style": "warm_care",
        "reply_guidance": (
            "User sounds tired or stressed. Be warm and grounded like a real friend — "
            "ask lightly what got them stuck or suggest a quick break. Zero therapy scripts."
        ),
    },
    "playful_tease": {
        "vibe": "playful_tease",
        "expression_hint": "teasing_smirk",
        "prosody_style": "teasing_smirk",
        "reply_guidance": (
            "Playful banter energy: brief reaction, witty take, and a fresh natural hook. "
            "Avoid repeating earlier openers or closing questions."
        ),
    },
    "focused_sharp": {
        "vibe": "focused_sharp",
        "expression_hint": "curious_tilt",
        "prosody_style": "focused",
        "reply_guidance": (
            "Technical prompt: crisp, direct, concrete examples. No fluff or forced jokes."
        ),
    },
    "curious_engaged": {
        "vibe": "curious_engaged",
        "expression_hint": "curious_tilt",
        "prosody_style": "curious_tilt",
        "reply_guidance": (
            "Open prompt: give a direct real take (no hedging) and a light fresh follow-up."
        ),
    },
}


def _build_vibe(key: str, *, expr_override: str | None = None) -> dict[str, str]:
    spec = dict(VIBE_SPECS.get(key, VIBE_SPECS["curious_engaged"]))
    if expr_override:
        spec["expression_hint"] = expr_override
    return spec


def _recent_user_texts(recent_turns: list[dict[str, Any]] | None, limit: int = 2) -> list[str]:
    if not recent_turns:
        return []
    out: list[str] = []
    for turn in reversed(recent_turns):
        if str(turn.get("role") or "").lower() == "user":
            txt = str(turn.get("content") or "").strip()
            if txt:
                out.append(txt)
                if len(out) >= limit:
                    break
    return out


def analyze_turn_vibe(
    user_text: str,
    recent_turns: list[dict[str, Any]] | None = None,
    time_slot: str = "night",
) -> dict[str, str]:
    """Classify turn energy deterministically into {vibe, expression_hint, prosody_style, reply_guidance}."""
    raw = " ".join(str(user_text or "").strip().split())
    if not raw:
        return _build_vibe("curious_engaged")

    # 1) Care always wins over teasing so Aria never jokes when Leo is drained or stressed.
    if _CARE_PATTERNS.search(raw):
        sleepy_hint = "sleepy" if time_slot == "late_night" and _SLEEP_PATTERNS.search(raw) else None
        return _build_vibe("warm_care", expr_override=sleepy_hint)

    # 2) Clear technical / debugging / conceptual prompts get crisp focused answers.
    if _TECH_PATTERNS.search(raw) or "```" in raw or ("(" in raw and ")" in raw and any(ch in raw for ch in ("=", "_", "["))):
        is_debug = bool(re.search(r"\b(?:debug|traceback|error|exception|bug|fix\s+this)\b", raw, re.IGNORECASE))
        return _build_vibe("focused_sharp", expr_override="thinking" if is_debug else "curious_tilt")

    # 3) Explicit casual banter, greetings, Hinglish chat, or playful challenges.
    if _TEASE_PATTERNS.search(raw) and len(raw.split()) <= 18:
        is_plain_sleep = bool(_SLEEP_PATTERNS.search(raw)) and time_slot in {"night", "late_night"}
        if is_plain_sleep:
            return _build_vibe("warm_care", expr_override="sleepy")
        return _build_vibe("playful_tease", expr_override="teasing_smirk")

    # 4) Lightweight mood continuity: short ambiguous follow-up stays warm after a stressed turn.
    if len(raw.split()) <= 5 and not _CURIOUS_PATTERNS.search(raw):
        prev_users = _recent_user_texts(recent_turns, limit=2)
        if any(_CARE_PATTERNS.search(p) for p in prev_users):
            return _build_vibe("warm_care")
        if any(_TEASE_PATTERNS.search(p) for p in prev_users[:1]):
            return _build_vibe("playful_tease", expr_override="teasing_smirk")

    # 5) Open questions, opinions, brainstorming, or default engaged tone.
    if _CURIOUS_PATTERNS.search(raw) or raw.endswith("?"):
        return _build_vibe("curious_engaged", expr_override="curious_tilt")

    # Non-neutral expressive fallback for short/Hinglish casual turns so prosody modulates cleanly.
    if len(raw.split()) <= 6 or _HINGLISH_MARKERS.search(raw):
        return _build_vibe("playful_tease", expr_override="happy" if "!" in raw else "teasing_smirk")
    return _build_vibe("curious_engaged", expr_override="curious_tilt")


def format_vibe_note(vibe: dict[str, str]) -> str:
    """Format a compact system-prompt directive for the resolved turn vibe."""
    return f"[Turn Vibe: {vibe.get('vibe', 'curious_engaged')}] {vibe.get('reply_guidance', '')}".strip()


_BEAT_SPLIT_RE = re.compile(r"[^.!?\u2014]+[.!?\u2014]*")
_BEAT_CARE_WORDS = (
    "koi baat nahi", "chinta mat", "rest", "take a break", "tough", "tired", "thak",
    "bura", "pareshan", "stress", "upset", "sorry", "arrey", "samajh sakti", "slow down",
)
_BEAT_TEASE_WORDS = (
    "haha", "lol", "nice try", "gotcha", "challenge", "cheeky", "roast", "wink", "boom",
    "mast", "pakka", "drama", "funny", "joke", "itna bhi", "itni bhi", "schme", "sach mein",
)
_BEAT_SURP_WORDS = ("whoa", "wow", "no way", "wait what", "amazing", "awesome", "oh!", "seriously")
_BEAT_HAPPY_WORDS = ("yay", "great", "glad", "love", "happy", "perfect", "done", "shandar", "badhiya", "nice")
_DEFAULT_BEAT_BLENDS: dict[str, dict[str, Any]] = {
    "neutral": {"blend": {"neutral": 1.0}, "head_tilt": 0.0},
    "soft_smile": {"blend": {"happy": 0.35, "relaxed": 0.35}, "head_tilt": 0.04},
    "happy": {"blend": {"happy": 0.85, "relaxed": 0.15}, "head_tilt": 0.06},
    "teasing_smirk": {"blend": {"happy": 0.45, "relaxed": 0.2, "lookRight": 0.18}, "head_tilt": 0.11},
    "curious_tilt": {"blend": {"surprised": 0.25, "happy": 0.15}, "head_tilt": -0.14},
    "thinking": {"blend": {"neutral": 0.4, "relaxed": 0.25, "lookUp": 0.25}, "head_tilt": 0.09},
    "surprised": {"blend": {"surprised": 0.85}, "head_tilt": -0.05},
    "sleepy": {"blend": {"relaxed": 0.75, "blink": 0.45}, "head_tilt": 0.08},
    "warm_care": {"blend": {"happy": 0.4, "relaxed": 0.5, "sad": 0.12}, "head_tilt": -0.07},
}


def _classify_beat(text: str, user_lower: str, fallback: str) -> str:
    low = text.lower().strip()
    if not low:
        return fallback
    if any(w in low for w in _BEAT_TEASE_WORDS):
        return "teasing_smirk"
    if any(w in low for w in _BEAT_SURP_WORDS) or (low.endswith("!") and len(low) <= 60):
        return "surprised"
    if low.endswith("?"):
        return "curious_tilt"
    if any(w in low for w in _BEAT_CARE_WORDS):
        return "warm_care"
    if any(w in low for w in _BEAT_HAPPY_WORDS):
        return "happy"
    if user_lower and any(w in user_lower for w in ("tired", "thak", "stress", "sad", "upset", "frustrat", "bura")):
        return "warm_care"
    return fallback if fallback and fallback != "neutral" else "soft_smile"


def _cue_time_for_char(char_start: int, cues: list[dict[str, Any]] | None, default_ms: int) -> int:
    if not cues or char_start <= 0:
        return 0 if char_start <= 0 else default_ms
    for cue in cues:
        if not isinstance(cue, dict):
            continue
        c_end = int(cue.get("char_end") or 0)
        if c_end > char_start:
            return max(0, int(cue.get("start_ms") or 0))
    last = cues[-1] if isinstance(cues[-1], dict) else {}
    return max(0, int(last.get("start_ms") or default_ms))


def build_expression_timeline(
    reply_text: str,
    user_text: str = "",
    cues: list[dict[str, Any]] | None = None,
    base_expr: str | None = None,
    expr_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Split a reply into 1-4 emotion beats timed to WordBoundary cues (or ~1400ms silent spacing)."""
    raw = str(reply_text or "").strip()
    if not raw:
        return []
    palette = expr_map or _DEFAULT_BEAT_BLENDS
    fallback = str(base_expr or "soft_smile").strip().lower() or "soft_smile"
    user_low = str(user_text or "").strip().lower()
    raw_spans = [(m.start(), m.end(), m.group(0).strip()) for m in _BEAT_SPLIT_RE.finditer(raw) if m.group(0).strip()]
    if not raw_spans:
        raw_spans = [(0, len(raw), raw)]
    if len(raw_spans) > 4:
        # Merge trailing tiny fragments into up to 4 readable beats.
        kept = raw_spans[:3]
        tail_start = raw_spans[3][0]
        kept.append((tail_start, raw_spans[-1][1], raw[tail_start:].strip()))
        raw_spans = kept
    beats: list[dict[str, Any]] = []
    for idx, (c_start, _c_end, seg) in enumerate(raw_spans):
        expr = _classify_beat(seg, user_low, fallback)
        time_ms = _cue_time_for_char(c_start, cues, idx * 1400) if cues else idx * 1400
        spec = palette.get(expr) or _DEFAULT_BEAT_BLENDS.get(expr) or _DEFAULT_BEAT_BLENDS["soft_smile"]
        if beats and beats[-1]["expression"] == expr and idx > 0:
            continue
        beats.append({
            "time_ms": int(time_ms),
            "char_start": int(c_start),
            "expression": expr,
            "blend": spec,
        })
    return beats
