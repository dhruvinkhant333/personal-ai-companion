# AGENTS.md — Personal AI Companion

Operating rules for AI agent sessions working in this repository.

## Identity & Naming
- Working title: **Personal AI Companion**.
- Do not invent branding, product names, logos, or a final name.

## Architecture & Decisions
- Respect locked choices in `docs/DECISIONS.md`. Do not silently override them; propose changes explicitly and wait for approval.
- Local-first and offline-first by default. **No silent cloud calls** — ask explicitly before adding any network request, telemetry, or cloud API integration.

## Code & Dependency Discipline
- Make small, targeted diffs. Do not refactor unrelated code.
- Minimize dependencies: prefer the standard library first. Justify any third-party package before adding it.
- Keep scripts compact (≤ ~150 lines where practical). Split cleanly when a script outgrows that boundary rather than building monoliths.

## Parallel Execution & Ownership
- Assign **exclusive file ownership** when running parallel workers. No two workers may edit the same file.
- Stay strictly within assigned files and the repository root.

## Safety & Restricted Actions
Do **not** perform any of the following without explicit user approval:
- Auto-deletion of files or user data
- `sudo` or privilege escalation
- `git push`
- System package installs
- Heavy downloads or model pulls (e.g., `ollama pull`)
- Touching files outside the repository root

## Reporting Format
- End every task with a plain-English **summary card (≤ 20 lines)**.
- Cover what changed, checks run, and any blockers or next steps.
- Do not include raw code dumps or giant logs in final responses.

## Engineering Rules
- Simplicity ladder: need it? → already in repo? → stdlib → native tool → minimum code.
- Root-cause fixes only; no speculative wrappers or extra dependencies.
- Never run `/swarm` for small edits.
- Always test real user prompts (not only mocks) before committing prompt/voice edits.
