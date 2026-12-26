"""Pre-cached raw PCM thinking fillers with 3-tier adaptive selection."""

from __future__ import annotations

import hashlib, os, random, re, sys, tempfile, threading, time, wave
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from assistant.memory.store import MemoryStore

FILLER_SAMPLE_RATE, FILLER_CHANNELS, FILLER_SAMPLE_WIDTH = 24000, 1, 2
_BANNED_FILLER_TEXTS = frozenset({"got it, leo!", "got it, keeping it simple"})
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
    clean = " ".join(str(text or "").split()).strip()
    return hashlib.sha256(f"{str(voice_id or '').strip()}\n{clean}".encode("utf-8")).hexdigest()[:16]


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
    max_words: int | None = None,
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
            if str(r.get("lang") or "").strip().lower() == lang
            and " ".join(str(r.get("text") or "").split()).strip().lower() not in _BANNED_FILLER_TEXTS
            and str(r.get("length_tier") or "short") in tier_match
            and int(r["id"]) not in blocked
            and (max_words is None or len(str(r.get("text") or "").split()) <= max_words)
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


DEFAULT_BUCKET_LATENCY_MS: dict[str, float] = {
    "short_query": 1800.0,
    "medium_query": 2800.0,
    "complex_query": 4200.0,
}


def get_cached_duration_ms(pcm_path: Path) -> int:
    """Exact duration in ms for raw 24kHz mono s16le PCM (48000 bytes/sec)."""
    try:
        size = Path(pcm_path).stat().st_size
    except OSError:
        return 0
    return max(0, int(size / 48000 * 1000))


def classify_filler_bucket(
    user_text: str = "", *, wav_duration_s: float = 0.0, think: bool = False, kb_triggered: bool = False
) -> str:
    """Classify turn into short_query | medium_query | complex_query."""
    words = _WORD_RE.findall(str(user_text or "").strip())
    low_words = {w.lower() for w in words}
    if think or kb_triggered or wav_duration_s > 4.5 or len(words) > 12 or bool(low_words & _COMPLEX_CUES):
        return "complex_query"
    if wav_duration_s >= 2.2 or len(words) > 5:
        return "medium_query"
    return "short_query"


def pick_tuned_filler(
    store: MemoryStore,
    entity_id: str,
    bucket: str,
    lang_mode: str,
    mood_hint: str = "",
    recent_ids: list[int] | tuple[int, ...] = (),
    *,
    voice_id: str = "",
    cache_dir: Path | None = None,
    provider: str = "edge",
    tier_override: str | None = None,
    max_words: int | None = None,
) -> dict[str, Any] | None:
    """Pick cached PCM filler whose real byte duration best matches learned target lead window."""
    if str(provider or "").strip().lower() == "none":
        return None
    bkey = str(bucket or "medium_query").strip().lower()
    row_t = store.get_filler_telemetry(bkey) if hasattr(store, "get_filler_telemetry") else None
    ema_ms = float(row_t["ema_latency_ms"]) if row_t else DEFAULT_BUCKET_LATENCY_MS.get(bkey, 2800.0)
    target_ms = ema_ms * 0.78
    lang = "hinglish" if str(lang_mode or "").strip().lower() in {"hi", "hinglish"} else "en"
    stressed = is_stress_tone(mood_hint)
    blocked = {int(x) for x in list(recent_ids)[-3:]}
    rows = store.list_fillers(entity_id=entity_id, lang=lang, status="active", limit=150)

    candidates: list[tuple[float, dict[str, Any]]] = []
    for r in rows:
        if int(r["id"]) in blocked:
            continue
        if str(r.get("lang") or "").strip().lower() != lang:
            continue
        if " ".join(str(r.get("text") or "").split()).strip().lower() in _BANNED_FILLER_TEXTS:
            continue
        if max_words is not None and len(str(r.get("text") or "").split()) > max_words:
            continue
        tier = str(r.get("length_tier") or "short")
        if tier_override is not None and tier != tier_override:
            continue
        if tier_override is None and tier == "bridge":
            continue
        if stressed and str(r.get("mood") or "") == "playful":
            continue
        p = filler_cache_path(voice_id, str(r["text"]), cache_dir) if voice_id else None
        if voice_id and (p is None or not p.is_file() or p.stat().st_size <= 0):
            continue
        dur_ms = get_cached_duration_ms(p) if p is not None else int(target_ms)
        # Small preference bonus for calm/thinking mood when stressed, and long tier on high target.
        mood_pen = -120.0 if (stressed and r.get("mood") in {"calm", "thinking"}) else 0.0
        tier_pen = -180.0 if (tier_override is None and target_ms >= 2900.0 and tier == "long") else 0.0
        score = abs(dur_ms - target_ms) + mood_pen + tier_pen
        item = dict(r)
        item["duration_ms"] = dur_ms
        item["target_ms"] = round(target_ms, 1)
        candidates.append((score, item))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]


def record_filler_outcome(
    store: MemoryStore, bucket: str, total_wait_ms: float, gap_ms: float, overrun_ms: float
) -> dict[str, Any]:
    """Update filler_telemetry EMA (alpha=0.35, clamped [900, 9000]) from real turn timings."""
    bkey = str(bucket or "medium_query").strip().lower()
    default_ema = DEFAULT_BUCKET_LATENCY_MS.get(bkey, 2800.0)
    prev = store.get_filler_telemetry(bkey)
    cur_ema = float(prev["ema_latency_ms"]) if prev else default_ema
    cur_gap = float(prev["avg_gap_ms"]) if prev else 0.0
    cur_over = float(prev["avg_overrun_ms"]) if prev else 0.0
    samples = int(prev["samples"]) if prev else 0

    g = max(0.0, float(gap_ms))
    o = max(0.0, float(overrun_ms))
    w = max(0.0, float(total_wait_ms))
    # Positive gap nudges target up; overrun nudges target down cleanly.
    sample_ms = max(900.0, min(9000.0, (w if w > 0 else cur_ema) + g * 0.5 - o * 0.5))
    alpha = 0.35
    new_ema = max(900.0, min(9000.0, cur_ema * (1.0 - alpha) + sample_ms * alpha))
    new_samples = samples + 1
    new_gap = (cur_gap * samples + g) / new_samples
    new_over = (cur_over * samples + o) / new_samples
    return store.upsert_filler_telemetry(bkey, round(new_ema, 1), round(new_gap, 1), round(new_over, 1), new_samples)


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
