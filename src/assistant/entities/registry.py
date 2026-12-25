"""Drop-in entity manifest registry stored under data/entities/<slug>/entity.json."""

from __future__ import annotations

import json, re
from pathlib import Path
from typing import Any

_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_AVATAR_EXTS = (".webp", ".png", ".jpg", ".jpeg")

DEFAULT_ENTITIES: dict[str, dict[str, Any]] = {
    "aria": {
        "id": "aria", "name": "Aria", "kind": "companion", "gender": "female",
        "aliases": ["aria"],
        "tagline": "Warm everyday companion",
        "persona": "warm, grounded, natural friend — concise, honest, never robotic or formal. Speak English or Roman Hinglish naturally.",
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


def _norm_manifest(slug: str, raw: dict[str, Any], avatar_url: str | None = None) -> dict[str, Any]:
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
        except OSError:
            pass

    def _avatar_for(self, slug: str, folder: Path) -> tuple[Path | None, str | None]:
        for ext in _AVATAR_EXTS:
            cand = folder / f"avatar{ext}"
            if cand.is_file():
                return cand, f"/api/entities/{slug}/avatar"
        return None, None

    def avatar_file(self, entity_id: str) -> Path | None:
        slug = _valid_slug(entity_id)
        base = self.entities_dir.resolve()
        folder = (base / slug).resolve()
        if not folder.is_relative_to(base) or not folder.is_dir():
            return None
        path, _url = self._avatar_for(slug, folder)
        return path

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
                    out[slug] = _norm_manifest(slug, raw, avatar_url=av_url)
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
