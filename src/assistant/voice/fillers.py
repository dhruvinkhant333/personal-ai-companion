"""Pre-cached raw PCM thinking fillers with 3-tier adaptive selection."""

from __future__ import annotations

import hashlib, os, random, re, sys, tempfile, threading, time, wave
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from assistant.memory.store import MemoryStore

FILLER_SAMPLE_RATE, FILLER_CHANNELS, FILLER_SAMPLE_WIDTH = 24000, 1, 2
_STRESS_CUES = frozenset({
    "tired", "sad", "stuck", "frustrated", "exhausted", "thak", "bura", "stress",
    "stressed", "upset", "anxious", "overwhelmed", "depressed", "lonely", "angry",
    "annoyed", "hurt", "pareshan", "tension", "dukhi",
})
_COMPLEX_CUES = frozenset({
    "explain", "why", "how", "debug", "compare", "steps", "step", "architecture",
    "difference", "farak", "samjhao", "detail", "details", "traceback", "algorithm",
    "tradeoff", "analyze", "plan", "summarize", "code", "error", "fix", "kyun", "kaise",
})
_COMMAND_RE = re.compile(
    r"^(?:(?:please|hey|aria|ok(?:ay)?)[,\s]+)*"
    r"(?:open|launch|start|go\s+(?:back\s+)?to|switch(?:\s+scene|\s+world|\s+place)?\s+to|"
    r"move(?:\s+over)?\s+to|take\s+me\s+to|head\s+to|sit\s+(?:at|on|by)|stand\s+(?:at|on|by)|"
    r"bring|dismiss|send\s+.+\s+back)\b|"
    r"\b(?:khol(?:o|\s+do)?|chalo|jao|bulao|wapas\s+jao)\s*[.!]*$",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-zA-Z0-9']+")
_WARM_LOCK = threading.Lock()
_WARMING_KEYS: set[str] = set()


def default_cache_dir(data_dir: Path | None = None) -> Path:
    return (Path(data_dir) if data_dir is not None else Path("data")) / "voice_cache" / "fillers"


def filler_cache_key(voice_id: str, text: str) -> str:
    return hashlib.sha256(f"{str(voice_id or '').strip()}\n{str(text or '').strip()}".encode("utf-8")).hexdigest()[:16]


def filler_cache_path(voice_id: str, text: str, cache_dir: Path | None = None) -> Path:
    return (Path(cache_dir) if cache_dir is not None else default_cache_dir()) / f"{filler_cache_key(voice_id, text)}.pcm"


def has_cached_filler(voice_id: str, text: str, cache_dir: Path | None = None) -> bool:
    p = filler_cache_path(voice_id, text, cache_dir)
    try:
        return p.is_file() and p.stat().st_size > 0
    except OSError:
        return False


def read_cached_filler_pcm(voice_id: str, text: str, cache_dir: Path | None = None) -> bytes | None:
    try:
        data = filler_cache_path(voice_id, text, cache_dir).read_bytes()
        return data if data else None
    except OSError:
        return None


def is_stress_tone(text: str) -> bool:
    return bool({w.lower() for w in _WORD_RE.findall(str(text or ""))} & _STRESS_CUES)


def wav_duration_seconds(wav_path: Path) -> float:
    """Return recorded WAV duration in seconds (0.0 on missing/corrupt files)."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            rate = wf.getframerate()
            return (wf.getnframes() / float(rate)) if rate > 0 else 0.0
    except (wave.Error, OSError, EOFError, ValueError):
        return 0.0


def tier_for_wav_duration(duration_s: float) -> str | None:
    """Pre-STT tier: None (<2.2s), 'short' (2.2s..4.5s), 'long' (>4.5s)."""
    d = float(duration_s or 0.0)
    if d < 2.2:
        return None
    return "long" if d > 4.5 else "short"


def estimate_filler_tier(user_text: str, *, think: bool = False, kb_triggered: bool = False) -> str | None:
    """Return 'short', 'long', or None (skip trivial greetings / instant commands)."""
    raw = str(user_text or "").strip()
    words = _WORD_RE.findall(raw)
    if not raw or len(words) <= 2 or _COMMAND_RE.search(raw):
        return None
    low_words = {w.lower() for w in words}
    if think or kb_triggered or len(words) > 12 or bool(low_words & _COMPLEX_CUES):
        return "long"
    return "short"


def prioritize_fillers(fillers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order core 4 first (2 short, 1 long, 1 bridge), then remaining fillers."""
    shorts = [f for f in fillers if str(f.get("length_tier") or "short") == "short"]
    longs = [f for f in fillers if str(f.get("length_tier") or "") == "long"]
    bridges = [f for f in fillers if str(f.get("length_tier") or "") == "bridge"]
    head = [*shorts[:2], *longs[:1], *bridges[:1]]
    seen = {str(f.get("text") or "").strip() for f in head}
    return [*head, *(f for f in fillers if str(f.get("text") or "").strip() not in seen)]


def synthesize_and_cache_filler(text: str, voice_id: str, rate: str = "+4%", cache_dir: Path | None = None) -> Path | None:
    """Synthesize a single filler via edge-tts + ffmpeg into 24kHz s16le mono PCM."""
    clean, vid = " ".join(str(text or "").split()).strip(), str(voice_id or "").strip()
    if not clean or not vid:
        return None
    dest = filler_cache_path(vid, clean, cache_dir)
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    try:
        from assistant.voice.providers.edge_provider import _decode_mp3_to_pcm, _fetch_mp3, apply_hinglish_hints
        mp3 = _fetch_mp3(apply_hinglish_hints(clean), voice=vid, rate=str(rate or "+4%"), timeout_s=8.0)
        pcm = _decode_mp3_to_pcm(mp3)
        if not pcm:
            return None
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".filler_", suffix=".pcm", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(pcm)
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, dest)
        except OSError:
            try: os.unlink(tmp_name)
            except OSError: pass
            raise
        return dest
    except Exception as exc:
        print(f'[FILLERS] error caching "{clean}": {exc}', file=sys.stderr, flush=True)
        return None


def warm_filler_cache_async(
    fillers: list[dict[str, Any]], voice_id: str, rate: str = "+4%", cache_dir: Path | None = None
) -> threading.Thread | None:
    """Warm missing filler PCM files in priority order (2 short, 1 long, 1 bridge first)."""
    vid = str(voice_id or "").strip()
    if not vid or not fillers:
        return None
    ordered = prioritize_fillers(fillers)
    total = len(ordered)
    missing: list[str] = []
    already = 0
    with _WARM_LOCK:
        for item in ordered:
            txt = str(item.get("text") or "").strip()
            if not txt:
                continue
            if has_cached_filler(vid, txt, cache_dir):
                already += 1
                continue
            key = f"{vid}:{filler_cache_key(vid, txt)}"
            if key not in _WARMING_KEYS:
                _WARMING_KEYS.add(key)
                missing.append(txt)
    if not missing:
        print(f"[FILLERS] ready: {already}/{total} cached", flush=True)
        return None
    print(f"[FILLERS] warming {len(missing)} fillers ({already}/{total} cached)...", flush=True)

    def _worker() -> None:
        ok_new = 0
        for idx, txt in enumerate(missing):
            try:
                if synthesize_and_cache_filler(txt, vid, rate=rate, cache_dir=cache_dir) is not None:
                    ok_new += 1
            finally:
                with _WARM_LOCK:
                    _WARMING_KEYS.discard(f"{vid}:{filler_cache_key(vid, txt)}")
            if idx + 1 < len(missing):
                time.sleep(0.05)
        print(f"[FILLERS] ready: {already + ok_new}/{total} cached", flush=True)

    t = threading.Thread(target=_worker, name="filler-cache-warm", daemon=True)
    t.start()
    return t


def pick_adaptive_filler(
    store: MemoryStore,
    entity_id: str,
    user_text: str,
    lang_mode: str,
    recent_ids: list[int] | tuple[int, ...] = (),
    *,
    voice_id: str = "",
    cache_dir: Path | None = None,
    provider: str = "edge",
    think: bool = False,
    kb_triggered: bool = False,
    tier_override: str | None = None,
) -> dict[str, Any] | None:
    """Select an eligible cached filler by tier ('short'|'long'|'bridge'), tone, and no-repeat."""
    if str(provider or "").strip().lower() == "none":
        return None
    want_tier = tier_override or estimate_filler_tier(user_text, think=think, kb_triggered=kb_triggered)
    if not want_tier:
        return None
    lang = "hinglish" if str(lang_mode or "").strip().lower() in {"hi", "hinglish"} else "en"
    stressed = is_stress_tone(user_text)
    blocked = {int(x) for x in list(recent_ids)[-3:]}
    rows = store.list_fillers(entity_id=entity_id, lang=lang, status="active", limit=150)

    def _filter(tier_match: set[str]) -> list[dict[str, Any]]:
        out = [
            r for r in rows
            if str(r.get("length_tier") or "short") in tier_match
            and int(r["id"]) not in blocked
            and not (stressed and str(r.get("mood") or "") == "playful")
            and (not voice_id or has_cached_filler(voice_id, str(r["text"]), cache_dir))
        ]
        if stressed:
            out = [r for r in out if r.get("mood") in {"calm", "thinking"}] or out
        return out

    pool = _filter({want_tier})
    if not pool and tier_override is None:
        pool = _filter({"short", "long"})
    return random.choice(pool) if pool else None


def pick_filler(
    store: MemoryStore,
    entity_id: str,
    user_text: str,
    lang_mode: str,
    recent_ids: list[int] | tuple[int, ...] = (),
    *,
    voice_id: str = "",
    cache_dir: Path | None = None,
    provider: str = "edge",
) -> dict[str, Any] | None:
    return pick_adaptive_filler(
        store, entity_id, user_text, lang_mode, recent_ids,
        voice_id=voice_id, cache_dir=cache_dir, provider=provider,
    )
