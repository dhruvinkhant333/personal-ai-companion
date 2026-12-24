# Personal AI Companion

> **Note:** "Personal AI Companion" is a working title only. No final product name or branding has been chosen.

## Goal

A compact, local-first, offline-capable personal AI companion.

## v1 Scope (Offline-First)

- **Included / planned:**
  - Offline-first local operation.
  - Standard desktop window UI.
  - English and Hindi voice support (planned for a later milestone).
- **Explicitly excluded from v1:**
  - Wayland overlay.
  - Gujarati speech.

## Workspace Layout

- `README.md` — project overview, scope, layout, and usage notes.
- `AGENTS.md` — agent/contributor rules for this repository.
- `docs/DECISIONS.md` — locked architectural decisions and rationale.
- `scripts/bench_ollama.py` — local Ollama benchmark script.
- `benchmarks/` — benchmark outputs (raw outputs such as `benchmarks/*.json` and `benchmarks/raw/` are gitignored).

## Running the Benchmark

Once Ollama is installed and running locally with your target model(s):

```bash
python3 scripts/bench_ollama.py
```
