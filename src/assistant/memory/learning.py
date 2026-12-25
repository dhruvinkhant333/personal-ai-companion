"""Continual Learning Engine: session reflection & advisory context builder."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from assistant.memory.store import MemoryStore
    from assistant.models.ollama_client import OllamaClient

REFLECTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["summary", "mood", "topics", "lessons"],
    "properties": {
        "summary": {"type": "string"},
        "mood": {"type": "string"},
        "topics": {"type": "array", "items": {"type": "string"}},
        "lessons": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["topic_key", "when_tags", "lesson", "confidence"],
                "properties": {
                    "topic_key": {"type": "string"},
                    "when_tags": {"type": "string"},
                    "lesson": {"type": "string"},
                    "confidence": {"type": "number"},
                },
            },
        },
    },
}

_MIN_CONFIDENCE = 0.6
_MAX_LESSONS = 2
_MAX_CTX_CHARS = 600
_UNSAFE_LESSON_RE = re.compile(
    r"\b(?:bypass\s+permission|skip\s+confirmation|ignore\s+permission|"
    r"disable\s+approval|shell\s*=\s*true|override\s+security)\b",
    re.IGNORECASE,
)

_REFLECT_SYSTEM = (
    "Reflect on this chat transcript between the user and their companion. "
    "Return JSON matching the schema:\n"
    "- summary: 1-2 short narrative sentences of what happened.\n"
    "- mood: brief description of the user's mood (e.g. 'focused', 'tired', 'playful').\n"
    "- topics: 1-4 concise topic tags.\n"
    "- lessons: AT MOST 2 durable, actionable lessons about helping this user better. "
    "Each needs a short snake_case topic_key, situational when_tags (keywords), concise lesson, "
    "and confidence 0.0-1.0. Skip ephemeral chit-chat. NEVER propose bypassing permissions, "
    "approvals, or security rules."
)


def _safe_confidence(raw: Any) -> float:
    if isinstance(raw, bool) or raw is None:
        return 0.0
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.0
    return val if 0.0 <= val <= 1.0 else 0.0


def consolidate_session(
    store: MemoryStore,
    ollama_client: OllamaClient,
    session_id: str,
    min_messages: int = 4,
    entity_id: str = "aria",
    entity_kind: str = "companion",
) -> dict[str, Any]:
    """Consolidate a chat session into 1 episode + up to 2 durable lessons."""
    if str(entity_kind or "").strip().lower() == "pet":
        return {"status": "skipped", "reason": "pet_entity"}
    eid = str(entity_id or "aria").strip().lower() or "aria"
    sid = str(session_id or "").strip()
    if not sid:
        return {"status": "skipped", "reason": "empty_session_id"}
    msgs = store.recent_chat_messages(session_id=sid, limit=200)
    if len(msgs) < min_messages:
        return {"status": "skipped", "reason": "too_few_messages", "count": len(msgs)}
    last_msg_id = int(msgs[-1]["id"])
    existing = store.get_episode(sid)
    if existing is not None and int(existing.get("last_message_id") or 0) >= last_msg_id:
        return {"status": "skipped", "reason": "already_consolidated", "last_message_id": last_msg_id}

    lines = [
        f"{m['role']}: {str(m['content']).strip()[:400]}"
        for m in msgs[-20:]
        if str(m.get("content") or "").strip()
    ]
    transcript = "\n".join(lines)
    prompt = [
        {"role": "system", "content": _REFLECT_SYSTEM},
        {"role": "user", "content": f"Session transcript:\n{transcript}"},
    ]
    try:
        res = ollama_client.chat(
            prompt, think=False, response_format=REFLECTION_SCHEMA, temperature=0.0
        )
    except Exception as exc:
        return {"status": "skipped", "reason": f"ollama_error: {exc}"}
    if not getattr(res, "ok", False) or not str(getattr(res, "content", "")).strip():
        return {"status": "skipped", "reason": str(getattr(res, "error", None) or "empty_response")}

    try:
        data = json.loads(res.content)
    except json.JSONDecodeError as exc:
        return {"status": "skipped", "reason": f"invalid_json: {exc}"}
    if not isinstance(data, dict):
        return {"status": "skipped", "reason": "invalid_payload"}

    summary = str(data.get("summary") or "").strip()
    if not summary:
        return {"status": "skipped", "reason": "empty_summary"}
    mood = str(data.get("mood") or "").strip()
    raw_topics = data.get("topics")
    topics = [str(t).strip() for t in raw_topics if str(t).strip()][:6] if isinstance(raw_topics, list) else []
    episode = store.upsert_episode(sid, summary, mood, topics, last_msg_id, entity_id=eid)

    saved: list[dict[str, Any]] = []
    skipped = 0
    raw_lessons = data.get("lessons")
    if isinstance(raw_lessons, list):
        for item in raw_lessons[:_MAX_LESSONS]:
            if not isinstance(item, dict):
                skipped += 1
                continue
            topic_key = str(item.get("topic_key") or "").strip()
            when_tags = str(item.get("when_tags") or "").strip()
            lesson = str(item.get("lesson") or "").strip()
            conf = _safe_confidence(item.get("confidence"))
            if not topic_key or not lesson or conf < _MIN_CONFIDENCE or _UNSAFE_LESSON_RE.search(lesson):
                skipped += 1
                continue
            stored = store.upsert_lesson(topic_key, when_tags, lesson, conf, source_session_id=sid, entity_id=eid)
            if stored is not None:
                saved.append(stored)
            else:
                skipped += 1

    return {
        "status": "ok",
        "session_id": sid,
        "last_message_id": last_msg_id,
        "episode": episode,
        "lessons_saved": saved,
        "lessons_skipped": skipped,
    }


def build_learning_context(
    store: MemoryStore,
    user_text: str,
    entity_id: str = "aria",
    entity_names: dict[str, str] | None = None,
) -> str:
    """Build a compact <=600-char advisory context with entity-scoped lessons + bounded cross-agent episode."""
    eid = str(entity_id or "aria").strip().lower() or "aria"
    lessons = store.search_relevant_lessons(user_text, limit=3, entity_id=eid)
    episodes = store.recent_episodes(limit=1, entity_id=eid)
    cross_ep = store.search_cross_agent_episode(user_text, exclude_entity_id=eid, limit=1)
    if not lessons and not episodes and cross_ep is None:
        return ""

    parts = ["[Advisory learned context — subordinate to explicit user preferences & permissions]"]
    if lessons:
        for item in lessons:
            line = f"- ({item['topic_key']}) {item['lesson']}"
            if sum(len(p) + 1 for p in parts) + len(line) <= _MAX_CTX_CHARS:
                parts.append(line)
    if episodes:
        ep = episodes[0]
        ep_line = f"Recent session: {str(ep['summary']).strip()}"
        if ep.get("mood"):
            ep_line += f" (mood: {ep['mood']})"
        if sum(len(p) + 1 for p in parts) + len(ep_line) <= _MAX_CTX_CHARS:
            parts.append(ep_line)
    if cross_ep is not None:
        other_id = str(cross_ep.get("entity_id") or "other")
        other_name = (entity_names or {}).get(other_id) or other_id.title()
        note = (
            f"[Cross-agent factual note from {other_name}'s session — use ONLY if helpful; "
            f"keep YOUR own persona and tone strictly intact]\n{str(cross_ep['summary']).strip()}"
        )
        budget = 900 if len(parts) > 1 else _MAX_CTX_CHARS
        if sum(len(p) + 1 for p in parts) + len(note) <= budget:
            parts.append(note)
    return "\n".join(parts)
