# Architectural Decisions

Locked decisions for Milestone 1 of Personal AI Companion (working title).

| # | Decision | Choice | Rationale |
|---|----------|--------|-----------|
| 1 | Architecture | **Approach C: thin hybrid architecture** | Keeps the core minimal and local-first while preserving clean boundaries for optional/future extensions without heavy upfront complexity. |
| 2 | Inference runtime | **Ollama local-first inference** | Enables straightforward offline-capable local model execution with a simple local API and low setup overhead. |
| 3 | Request routing | **3-slot router** | Provides a bounded, predictable routing layout across distinct workload/model slots without over-engineering orchestration. |
| 4 | Memory & search | **SQLite FTS5 first** | Zero-dependency, single-file local persistence with fast built-in full-text search; avoids introducing external vector databases prematurely. |
| 5 | Python environment | **Python 3.13/3.14 venv planned later** | System Python is currently `3.15.2`; deferring a pinned 3.13/3.14 virtualenv avoids early wheel/ecosystem compatibility issues until implementation dependencies are added. |
| 6 | Tool safety | **Strict code-enforced tool permissions** | Permission checks are enforced in application code rather than relying on prompt instructions, ensuring hard guardrails for any tool invocation. |
| 7 | Default local model | **`qwen3.5:4b`** | Selected from Milestone 1 benchmark (`37.13 tok/s`, `4.3 GB` VRAM, won 4/5 tests). |
| 8 | Voice stack (Milestone 4) | **`faster-whisper` small int8 CPU + `piper-tts` CPU + PipeWire** | Offline push-to-talk EN/HI via `pw-record`/`pw-play`, lazy-imported in `.venv` (Python 3.13) so text CLI stays stdlib-only. |
| 9 | PyAV compatibility pin | **`av<19` (`av==18.1.1`) in `.venv`** | Avoids `metadata_errors` `TypeError` in `av` 19.x for `faster-whisper 1.2.1` compatibility. |
| 10 | Hinglish STT & voice polish | **Local `models/whisper/large-v3-turbo` (CPU int8, `beam_size=3`)** | Better Hinglish STT with `small` kept as fast fallback via `COMPANION_WHISPER_MODEL=small`, plus `scripts/download_whisper.py` for resumable downloads; casual Hinglish/deshi phrasing in prompt, English remains crispest offline TTS. |
| 11 | Hinglish voice tuning | **Local `large-v3-turbo` (`language="hi"` for `/talk hinglish`, `beam_size=1`, `cpu_threads<=8`) + `0.35s` mic warmup** | Dropped `whisper-base-hinglish` (poor real-mic accuracy); added `hi_IN-priyamvada-medium` (`length_scale=0.9`, 300 ms lead silence), hidden phonetic Devanagari TTS prep, and concise 2–3 sentence spoken replies. |
| 12 | Knowledge & thinking (Milestone 5A) | **Stdlib `ast` + SQLite FTS5 `data/knowledge.db` + dynamic Ollama `think` toggle** | Approved-root/symlink/secret boundaries with `/index` & `/kb`; deterministic `should_think` (`auto`/`on`/`off`, always off for `/talk`) replaces a separate FunctionGemma router. |
| 13 | Hybrid router (Milestone 5B) | **3-slot `HybridRouter` (stdlib `urllib`) + env-only OpenAI-compatible cloud config** | Regex secret redactor, strict HTTPS check, `PermissionRegistry` confirmation for `/cloud` & `/handoff` (`data/context_pack.md`), audit secret scrubbing, and automatic `429`/network fallback to local `qwen3.5:4b`. |
