"""Single-pass structured TurnEnvelope schema and incremental streaming parser."""

from __future__ import annotations

import json, re
from collections.abc import Callable
from typing import Any

VALID_EXPRESSIONS = (
    "neutral", "soft_smile", "happy", "teasing_smirk",
    "curious_tilt", "thinking", "surprised", "sleepy", "warm_care",
)
VALID_CAMERAS = ("keep", "closeup", "room")
TURN_ENVELOPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "expression": {"type": "string", "enum": list(VALID_EXPRESSIONS)},
        "camera": {"type": "string", "enum": list(VALID_CAMERAS)},
        "move_place": {"type": "string"},
        "move_anchor": {"type": "string"},
        "speak": {"type": "boolean"},
        "repeat_last": {"type": "boolean"},
        "reply": {"type": "string"},
    },
    "required": ["expression", "camera", "move_place", "move_anchor", "speak", "repeat_last", "reply"],
    "additionalProperties": False,
}
_EXPR_TAG_RE = re.compile(r"\s*\[expr:[a-z0-9_-]+\]\s*", re.IGNORECASE)
_PARTIAL_EXPR_RE = re.compile(r"\[(?:e(?:x(?:p(?:r(?::[a-z0-9_-]*)?)?)?)?)?$", re.IGNORECASE)
_STR_RES = {k: re.compile(rf'"{k}"\s*:\s*"((?:\\.|[^"\\])*)"') for k in ("expression", "camera", "move_place", "move_anchor")}
_BOOL_RES = {k: re.compile(rf'"{k}"\s*:\s*(true|false)\b', re.IGNORECASE) for k in ("speak", "repeat_last")}
_REPLY_START_RE = re.compile(r'"reply"\s*:\s*"')
_TOOL_KEY_RE = re.compile(r'"tool"\s*:\s*"')
_ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}

def strip_expression_tags(text: str) -> str:
    """Globally remove any [expr:...] tags from visible text, DB rows, or TTS input."""
    raw = str(text or "")
    if "[" not in raw: return raw
    cleaned = _EXPR_TAG_RE.sub(" ", raw)
    return cleaned.strip() if raw.lstrip().startswith("[") or raw.rstrip().endswith("]") else cleaned

def default_meta() -> dict[str, Any]:
    return {"expression": "neutral", "camera": "keep", "move_place": "", "move_anchor": "", "speak": False, "repeat_last": False}

def _norm_meta(meta: dict[str, Any]) -> dict[str, Any]:
    expr, cam = str(meta.get("expression") or "neutral").strip().lower(), str(meta.get("camera") or "keep").strip().lower()
    return {"expression": expr if expr in VALID_EXPRESSIONS else "neutral", "camera": cam if cam in VALID_CAMERAS else "keep", "move_place": str(meta.get("move_place") or "").strip().lower(), "move_anchor": str(meta.get("move_anchor") or "").strip().lower(), "speak": bool(meta.get("speak", False)), "repeat_last": bool(meta.get("repeat_last", False))}

def build_envelope_instruction(places: list[dict[str, Any]], active_place_id: str) -> str:
    """Return concise schema guidance listing valid places and anchors for the active world."""
    pids = [str(p.get("id") or "") for p in places if p.get("id")]
    alines = [
        f"{p['id']}{' (current)' if p['id'] == active_place_id else ''}: "
        + ", ".join(str(a["id"]) for a in p.get("anchors") or [] if a.get("id"))
        for p in places if p.get("id") and p.get("anchors")
    ]
    return (
        "Response format: return ONE JSON object matching TurnEnvelope (expression, camera, move_place, move_anchor, speak, repeat_last, reply):\n"
        f"- move_place (valid id or \"\"): {', '.join(pids) or 'home'}\n"
        f"- move_anchor (valid id or \"\"): {' | '.join(alines) or 'desk'}\n"
        "- camera: \"closeup\" (come closer/zoom in/paas aao), \"room\" (step/go back/zoom out/wapas jao), else \"keep\".\n"
        "- speak: true ONLY if user explicitly asks to speak/say/read aloud/use voice (e.g. \"with voice\", \"speak\", \"bol ke batao\", \"say it\"); else false.\n"
        "- repeat_last: true ONLY if user asks to repeat/speak your previous reply (any wording or typo).\n"
        "- reply: natural conversational answer with NO [expr:...] tags inside."
    )

class StreamingEnvelopeParser:
    """Incrementally parses streamed TurnEnvelope JSON (or plain text mocks) live."""
    def __init__(self, on_meta: Callable[[dict[str, Any]], None] | None = None, on_delta: Callable[[str], None] | None = None) -> None:
        self._on_meta, self._on_delta = on_meta, on_delta
        self.mode, self.is_tool_call, self.meta_emitted = "pending", False, False
        self.meta, self._buf, self._tag_tail, self._reply_parts = default_meta(), "", "", []
        self._reply_started = self._reply_done = False; self._reply_pos = 0

    def _emit_meta(self) -> None:
        if self.meta_emitted or self.is_tool_call: return
        self.meta, self.meta_emitted = _norm_meta(self.meta), True
        if self._on_meta is not None: self._on_meta(dict(self.meta))

    def _emit_clean(self, chunk: str, *, flush: bool = False) -> None:
        text, self._tag_tail = self._tag_tail + chunk, ""
        if not text: return
        if not flush and (m := _PARTIAL_EXPR_RE.search(text)) and len(text) - m.start() < 32:
            self._tag_tail, text = text[m.start():], text[:m.start()]
        if clean := strip_expression_tags(text):
            self._reply_parts.append(clean)
            if self._on_delta is not None: self._on_delta(clean)

    def _scan_meta(self) -> int:
        seen = 0
        for k, pat in _STR_RES.items():
            if (m := pat.search(self._buf)) is not None:
                try: self.meta[k] = json.loads(f'"{m.group(1)}"')
                except json.JSONDecodeError: self.meta[k] = m.group(1)
                seen += 1
        for k, pat in _BOOL_RES.items():
            if (m := pat.search(self._buf)) is not None:
                self.meta[k] = m.group(1).lower() == "true"; seen += 1
        return seen

    def _decode_reply(self) -> None:
        if not self._reply_started:
            if (m := _REPLY_START_RE.search(self._buf)) is None: return
            self._reply_started, self._reply_pos = True, m.end(); self._emit_meta()
        buf, pos, n, out = self._buf, self._reply_pos, len(self._buf), []
        while pos < n and not self._reply_done:
            ch = buf[pos]
            if ch == '"': self._reply_done = True; pos += 1; break
            if ch == "\\":
                if pos + 1 >= n: break
                nxt = buf[pos + 1]
                if nxt in _ESC: out.append(_ESC[nxt]); pos += 2
                elif nxt == "u":
                    if pos + 6 > n: break
                    try: out.append(chr(int(buf[pos + 2:pos + 6], 16)))
                    except ValueError: pass
                    pos += 6
                else: out.append(nxt); pos += 2
            else: out.append(ch); pos += 1
        self._reply_pos = pos
        if out: self._emit_clean("".join(out))

    def feed(self, chunk: str) -> None:
        if not chunk: return
        if self.mode == "pending":
            self._buf += chunk; s = self._buf.lstrip()
            if not s: return
            if s.startswith("{"): self.mode = "json"
            elif s.startswith("```"): self.mode = "raw_fence"; return
            elif s in {"`", "``"}: return
            else: self.mode, raw, self._buf = "plain", self._buf, ""; self._emit_clean(raw); return
        elif self.mode == "raw_fence": self._buf += chunk; return
        elif self.mode == "plain": self._emit_clean(chunk); return
        else: self._buf += chunk
        if self.is_tool_call: return
        if not self._reply_started and _TOOL_KEY_RE.search(self._buf): self.is_tool_call = True; return
        if not self.meta_emitted and self._scan_meta() == 6: self._emit_meta()
        self._decode_reply()

    def finish(self) -> dict[str, Any]:
        if self.mode == "pending" and self._buf and not (s := self._buf.lstrip()).startswith(("{", "```")) and s:
            self.mode = "plain"; self._emit_clean(self._buf, flush=True); self._buf = ""
        elif self.mode == "json" and not self.is_tool_call:
            try:
                parsed = json.loads(self._buf.strip())
                if isinstance(parsed, dict):
                    for k in ("expression", "camera", "move_place", "move_anchor", "speak", "repeat_last"):
                        if k in parsed: self.meta[k] = parsed[k]
                    if not self.meta_emitted: self._emit_meta()
                    if not self._reply_parts and isinstance(parsed.get("reply"), str): self._emit_clean(parsed["reply"], flush=True)
            except json.JSONDecodeError:
                self._scan_meta(); self._emit_meta()
        if self._tag_tail: self._emit_clean("", flush=True)
        return {"mode": self.mode, "is_tool_call": self.is_tool_call, "meta": _norm_meta(self.meta), "reply": "".join(self._reply_parts).strip()}