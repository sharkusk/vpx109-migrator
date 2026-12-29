# Project Rules & Memory (`vpx109-migrator`)

## Subagent & Model Cost Optimization
- Delegate subtasks to lower-cost models whenever possible when invoking subagents (`invoke_subagent`) or workflows (`run_workflow`):
  - **`flash_lite`**: trivial, mechanical, or high-volume tasks (targeted lookups, boilerplate/repetitive edits, quick backup/log scans, simple formatting).
  - **`flash`**: well-scoped feature modules, UI wiring, unit tests, documentation updates, and codebase research surveys.
  - **`pro` / `inherit`**: reserve for complex architectural design, subtle cross-module debugging, and final integration review.

## Core Project Constraints
- **Zero-dependency Python 3.9+ stdlib only** for `vpx109_migrator` (no third-party runtime dependencies; keep Python 3.9 syntax compatibility and ASCII-safe CLI output for Windows `cp1252`).
- **Tested VPX baseline:** Visual Pinball X 10.9.0 Release Candidate 4 (RC4, Windows x64 BGFX, commit `60138bc76`). Always cite the exact tested version in docs and release notes.
- **Read-only backup:** Never modify `/Volumes/Backup Plus/Pinball Backup`.
- **Secrets hygiene:** Never commit, log, store, or echo any user PAC decryption key (`vni.key`).
- **Git hygiene:** Never stage, commit, or delete untracked `code-review-2026-12-17.md`.
