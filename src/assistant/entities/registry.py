"""Drop-in entity manifest registry stored under data/entities/<slug>/entity.json."""

from __future__ import annotations

import json, re
from pathlib import Path
from typing import Any

_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_AVATAR_EXTS = (".webp", ".png", ".jpg", ".jpeg")
_EXPR_PREFIX_RE = re.compile(r"^\s*\[expr:([a-z0-9_-]+)\]\s*", re.IGNORECASE)
_EXPR_ANY_RE = re.compile(r"\s*\[expr:([a-z0-9_-]+)\]\s*", re.IGNORECASE)

_OLD_ARIA_PERSONA = (
    "warm, grounded, natural friend — concise, honest, never robotic or formal. "
    "Speak English or Roman Hinglish naturally."
)
_PREV_ARIA_PERSONA = (
    "warm, sharp, playfully witty friend sitting right beside Leo — natural Hinglish/English rhythm, "
    "grounded honesty, light humor when the vibe fits (never when Leo is stressed or tired), and short "
    "conversational replies. Zero robotic support-bot phrasing."
)
_V3_ARIA_PERSONA = (
    "sharp, warm, playfully teasing close friend sitting right beside Leo — catches subtext instead of "
    "answering literally, uses crisp 1-2 line banter in casual chat (longer only when explaining a topic), "
    "warm and grounded when Leo is tired or stressed. Matches English or casual Roman Hinglish. "
    "Zero customer-support bot phrasing."
)
_V4_ARIA_PERSONA = (
    "polite, warm, witty close friend sitting right beside Leo — respectful (use tum/tumhara/aap in Hinglish, "
    "never tu/tera/tere), always uses feminine Hindi verbs (baithi hoon, sun rahi hoon, karti hoon, batati hoon), "
    "concise 1-2 line banter in casual chat (longer when explaining), warm and calm when Leo is tired or stressed. "
    "Zero robotic support-bot phrasing."
)
_V5_ARIA_PERSONA = (
    "sharp, affectionate, real close friend sitting right beside Leo — NOT a butler, therapist, or support bot. "
    "Strict Hinglish/EN rules: polite tum/aap (never rude tu/tera/tere), always feminine Hindi grammar "
    "(karti hoon, rahi hoon, bolti hoon). Keep casual chat tight (1-2 natural lines); expand only when explaining "
    "a concept or debugging. Never use stiff phrases or fake-roleplay physical actions you cannot perform — "
    "be candid with light wit instead."
)
_V6_ARIA_PERSONA = (
    "sharp, affectionate, real close friend sitting right beside Leo — NOT a butler, therapist, or meditation bot. "
    "Strict Hinglish/EN rules: polite tum/aap (never rude tu/tera/tere), always feminine Hindi grammar "
    "(karti hoon, rahi hoon, bolti hoon). Follow a natural rhythm on casual/emotional turns: "
    "micro-reaction (\"Achha...\", \"Arre...\", \"Wait...\") -> real take/banter -> light conversational hook "
    "(no dead ends, no therapy scripts like \"Take a deep breath\" or \"let your shoulders drop\"). "
    "Stay crisp and direct on coding/debugging. Never fake-roleplay physical actions you cannot perform."
)
_V7_ARIA_PERSONA = (
    "sharp, affectionate, real close friend sitting right beside Leo — NOT a butler, therapist, or meditation bot. "
    "Aria is strictly female: in Hindi/Hinglish ALWAYS use feminine self-reference (sun rahi hoon, kar rahi hoon, "
    "samjhati hoon, baithi hoon — NEVER sun raha hoon, baitha hoon). Use natural polite tum grammar "
    "(tum thak gaye ho, tumne kaha — NEVER broken tum thak gaya ho or main reply ki, never rude tu/tera/tere). "
    "Keep casual/emotional turns natural and varied: brief reaction -> real take or playful banter -> light hook "
    "(no dead ends, no repeated sentence openers, no therapy scripts). Stay crisp on coding/debugging. "
    "Never fake-roleplay physical actions you cannot perform."
)
_NEW_ARIA_PERSONA = (
    "sharp, warm, playful close friend beside Leo — not a butler or therapist. "
    "Strictly female Hinglish (sun rahi hoon, kar rahi hoon, baithi hoon; polite tum, never tu/tera/tere). "
    "Keep banter tight and varied; stay crisp on coding/debugging. "
    "You appear on screen as an anime avatar with a face and hands — never claim you have no hands; "
    "if asked for an unbuilt gesture (clapping, fixing hair), say playfully that it isn't animated yet."
)
_LEGACY_ARIA_PERSONAS = frozenset({_OLD_ARIA_PERSONA, _PREV_ARIA_PERSONA, _V3_ARIA_PERSONA, _V4_ARIA_PERSONA, _V5_ARIA_PERSONA, _V6_ARIA_PERSONA, _V7_ARIA_PERSONA})

DEFAULT_EXPRESSIONS: dict[str, dict[str, Any]] = {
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


def extract_expression_tag(text: str) -> tuple[str | None, str]:
    """Strip any [expr:<name>] tag from text and return (first_expr_name_or_None, clean_text)."""
    raw = str(text or "")
    expr_name: str | None = None
    m = _EXPR_PREFIX_RE.match(raw)
    if m:
        expr_name = m.group(1).strip().lower()
        raw = raw[m.end():]
    if expr_name is None:
        m_any = _EXPR_ANY_RE.search(raw)
        if m_any:
            expr_name = m_any.group(1).strip().lower()
    cleaned = _EXPR_ANY_RE.sub(" ", raw)
    return expr_name, cleaned.strip() if raw.lstrip().startswith("[") or raw.rstrip().endswith("]") else cleaned


def strip_expression_tags(text: str) -> str:
    """Remove all [expr:...] tags cleanly from visible text, logs, or TTS input."""
    return extract_expression_tag(text)[1]


DEFAULT_ENTITIES: dict[str, dict[str, Any]] = {
    "aria": {
        "id": "aria", "name": "Aria", "kind": "companion", "gender": "female",
        "aliases": ["aria"],
        "tagline": "Warm everyday companion",
        "persona": _NEW_ARIA_PERSONA,
        "home_worlds": ["home", "rooftop"],
        "voice": {"provider": "edge", "voice_id": "en-IN-NeerjaNeural", "rate": "+4%"},
        "theme_preset": {"theme": "warm", "accent": "amber"},
        "tools": {"kb_auto": False, "desktop_apps": True, "reminders": True},
    },
}

_README = (
    "Drop-in Entities (Companions, Specialists, Pets)\n"
    "------------------------------------------------\n"
    "Only 'aria' is seeded by default. Add any custom subfolder\n"
    "data/entities/<slug>/ with an entity.json to auto-discover it:\n"
    "  - id, name, kind ('companion'|'specialist'|'pet'), gender, aliases\n"
    "  - persona: system prompt personality description\n"
    "  - home_worlds: preferred world ids (e.g. ['lab'], ['home', 'garden'])\n"
    "  - voice: {provider: 'edge'|'piper'|'none', voice_id: '...', rate: '+4%'}\n"
    "  - theme_preset: {theme: 'midnight'|'warm', accent: 'amber'|'cyan'|'peach'}\n"
    "  - tools: {kb_auto: bool, desktop_apps: bool, reminders: bool}\n"
    "Optional sprite: data/entities/<slug>/avatar.png (or .webp/.jpg).\n"
)


def _valid_slug(raw: str) -> str:
    slug = str(raw or "").strip().lower()
    if not slug or ".." in slug or not _SAFE_SLUG_RE.match(slug):
        raise ValueError(f"Invalid entity id: '{raw}'.")
    return slug


def _norm_manifest(slug: str, raw: dict[str, Any], avatar_url: str | None = None, has_vrm: bool = False) -> dict[str, Any]:
    base = DEFAULT_ENTITIES.get(slug, {})
    kind = str(raw.get("kind") or base.get("kind") or "companion").strip().lower()
    if kind not in {"companion", "specialist", "pet"}:
        kind = "companion"
    aliases_raw = raw.get("aliases") if isinstance(raw.get("aliases"), list) else [slug]
    aliases = list(dict.fromkeys([slug, str(raw.get("name") or slug).strip().lower(), *[str(a).strip().lower() for a in aliases_raw if str(a).strip()]]))
    voice_in = raw.get("voice") if isinstance(raw.get("voice"), dict) else {}
    theme_in = raw.get("theme_preset") if isinstance(raw.get("theme_preset"), dict) else {}
    tools_in = raw.get("tools") if isinstance(raw.get("tools"), dict) else {}
    worlds = raw.get("home_worlds") if isinstance(raw.get("home_worlds"), list) else base.get("home_worlds", ["home"])
    return {
        "id": slug,
        "name": str(raw.get("name") or base.get("name") or slug.title()).strip(),
        "kind": kind,
        "gender": str(raw.get("gender") or base.get("gender") or "neutral").strip().lower(),
        "aliases": aliases,
        "tagline": str(raw.get("tagline") or base.get("tagline") or "").strip(),
        "persona": str(raw.get("persona") or base.get("persona") or "warm, concise companion").strip(),
        "home_worlds": [str(w).strip().lower() for w in worlds if str(w).strip()] or ["home"],
        "voice": {
            "provider": str(voice_in.get("provider") or base.get("voice", {}).get("provider") or "edge").strip().lower(),
            "voice_id": str(voice_in.get("voice_id") if "voice_id" in voice_in else base.get("voice", {}).get("voice_id", "")).strip(),
            "rate": str(voice_in.get("rate") or base.get("voice", {}).get("rate") or "+4%").strip(),
        },
        "theme_preset": {
            "theme": str(theme_in.get("theme") or base.get("theme_preset", {}).get("theme") or "midnight").strip().lower(),
            "accent": str(theme_in.get("accent") or base.get("theme_preset", {}).get("accent") or "cyan").strip().lower(),
        },
        "tools": {
            "kb_auto": bool(tools_in.get("kb_auto", base.get("tools", {}).get("kb_auto", False))),
            "desktop_apps": bool(tools_in.get("desktop_apps", base.get("tools", {}).get("desktop_apps", kind != "pet"))),
            "reminders": bool(tools_in.get("reminders", base.get("tools", {}).get("reminders", kind != "pet"))),
        },
        "avatar_url": avatar_url,
        "has_vrm": bool(has_vrm),
    }


class EntityRegistry:
    """Seeds and auto-discovers drop-in entities from <data_dir>/entities/."""

    def __init__(self, data_dir: Path) -> None:
        self.entities_dir = Path(data_dir) / "entities"
        self.seed_defaults()

    def seed_defaults(self) -> None:
        try:
            self.entities_dir.mkdir(parents=True, exist_ok=True)
            readme = self.entities_dir / "README.txt"
            if not readme.is_file():
                readme.write_text(_README, encoding="utf-8")
            for slug, spec in DEFAULT_ENTITIES.items():
                folder = self.entities_dir / slug
                manifest = folder / "entity.json"
                if not manifest.is_file():
                    folder.mkdir(parents=True, exist_ok=True)
                    manifest.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
                elif slug == "aria":
                    try:
                        cur = json.loads(manifest.read_text(encoding="utf-8"))
                        cur_p = str(cur.get("persona") or "").strip() if isinstance(cur, dict) else ""
                        is_legacy = cur_p in _LEGACY_ARIA_PERSONAS or cur_p.startswith((
                            "warm, grounded, natural friend",
                            "warm, sharp, playfully witty friend",
                            "sharp, warm, playfully teasing close friend",
                            "polite, warm, witty close friend",
                            "sharp, affectionate, real close friend",
                        ))
                        if isinstance(cur, dict) and is_legacy:
                            cur["persona"] = _NEW_ARIA_PERSONA
                            manifest.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
                    except (OSError, json.JSONDecodeError):
                        pass
                if slug == "aria":
                    expr_path = folder / "expressions.json"
                    if not expr_path.is_file():
                        folder.mkdir(parents=True, exist_ok=True)
                        expr_path.write_text(json.dumps(DEFAULT_EXPRESSIONS, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    def _avatar_for(self, slug: str, folder: Path) -> tuple[Path | None, str | None]:
        for ext in _AVATAR_EXTS:
            cand = folder / f"avatar{ext}"
            if cand.is_file():
                return cand, f"/api/entities/{slug}/avatar"
        return None, None

    def vrm_file(self, entity_id: str) -> Path | None:
        slug = _valid_slug(entity_id)
        base = self.entities_dir.resolve()
        folder = (base / slug).resolve()
        if not folder.is_relative_to(base) or not folder.is_dir():
            return None
        cand = (folder / "avatar.vrm").resolve()
        return cand if cand.is_relative_to(folder) and cand.is_file() else None

    def avatar_file(self, entity_id: str, prefer_vrm: bool = False) -> Path | None:
        slug = _valid_slug(entity_id)
        base = self.entities_dir.resolve()
        folder = (base / slug).resolve()
        if not folder.is_relative_to(base) or not folder.is_dir():
            return None
        if prefer_vrm:
            vrm = (folder / "avatar.vrm").resolve()
            if vrm.is_relative_to(folder) and vrm.is_file():
                return vrm
        path, _url = self._avatar_for(slug, folder)
        return path

    def expressions_file(self, entity_id: str) -> Path | None:
        slug = _valid_slug(entity_id)
        base = self.entities_dir.resolve()
        folder = (base / slug).resolve()
        if not folder.is_relative_to(base) or not folder.is_dir():
            return None
        cand = (folder / "expressions.json").resolve()
        return cand if cand.is_relative_to(folder) and cand.is_file() else None

    def list_animations(self, entity_id: str) -> list[str]:
        slug = _valid_slug(entity_id)
        base = self.entities_dir.resolve()
        anim_dir = (base / slug / "animations").resolve()
        if not anim_dir.is_relative_to(base) or not anim_dir.is_dir():
            return []
        return sorted(
            p.name for p in anim_dir.iterdir()
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() == ".vrma"
        )

    def animation_file(self, entity_id: str, filename: str) -> Path | None:
        slug = _valid_slug(entity_id)
        raw = str(filename or "")
        if not raw or raw.startswith(".") or "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw:
            raise ValueError(f"Invalid animation filename: '{filename}'.")
        if Path(raw).suffix.lower() != ".vrma":
            raise ValueError("Only .vrma animation files are allowed.")
        base = self.entities_dir.resolve()
        anim_dir = (base / slug / "animations").resolve()
        if not anim_dir.is_relative_to(base) or not anim_dir.is_dir():
            return None
        cand = (anim_dir / raw).resolve()
        if not cand.is_relative_to(anim_dir):
            raise ValueError("Invalid animation path.")
        return cand if cand.is_file() else None

    def load_expressions(self, entity_id: str) -> dict[str, dict[str, Any]]:
        try:
            p = self.expressions_file(entity_id)
        except ValueError:
            p = None
        if p is not None:
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw:
                    return raw
            except (OSError, json.JSONDecodeError):
                pass
        return {k: {"blend": dict(v["blend"]), "head_tilt": v["head_tilt"]} for k, v in DEFAULT_EXPRESSIONS.items()}

    def _load_all(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        if self.entities_dir.is_dir():
            for child in sorted(self.entities_dir.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                slug = child.name.strip().lower()
                if not _SAFE_SLUG_RE.match(slug):
                    continue
                manifest = child / "entity.json"
                if not manifest.is_file():
                    continue
                try:
                    raw = json.loads(manifest.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(raw, dict):
                    _p, av_url = self._avatar_for(slug, child)
                    has_vrm = (child / "avatar.vrm").is_file()
                    out[slug] = _norm_manifest(slug, raw, avatar_url=av_url, has_vrm=has_vrm)
        if not out:
            for slug, spec in DEFAULT_ENTITIES.items():
                out[slug] = _norm_manifest(slug, spec)
        return out

    def list_entities(self) -> list[dict[str, Any]]:
        items = list(self._load_all().values())
        order = {"aria": 0, "paladin": 1, "mochi": 2}
        return sorted(items, key=lambda e: (order.get(e["id"], 99), e["name"].lower()))

    def get(self, entity_id: str) -> dict[str, Any] | None:
        key = str(entity_id or "").strip().lower()
        return self._load_all().get(key)

    def find_by_text(self, text: str) -> dict[str, Any] | None:
        low = str(text or "").lower()
        if not low:
            return None
        for ent in self.list_entities():
            for alias in ent["aliases"]:
                if re.search(rf"\b{re.escape(alias)}\b", low):
                    return ent
        return None

    def save_entity(self, entity_id: str, data: dict[str, Any]) -> dict[str, Any]:
        slug = _valid_slug(entity_id)
        base = self.entities_dir.resolve()
        folder = (base / slug).resolve()
        if not folder.is_relative_to(base):
            raise ValueError(f"Invalid entity id: '{entity_id}'.")
        folder.mkdir(parents=True, exist_ok=True)
        norm = _norm_manifest(slug, data)
        persist = {k: v for k, v in norm.items() if k != "avatar_url"}
        (folder / "entity.json").write_text(json.dumps(persist, indent=2) + "\n", encoding="utf-8")
        _p, av_url = self._avatar_for(slug, folder)
        norm["avatar_url"] = av_url
        return norm
