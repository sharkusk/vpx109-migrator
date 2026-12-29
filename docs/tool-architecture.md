# `vpx109-migrator` Tool Architecture & Maintainer Guide

*Last updated for `v1.2.0` (keep this document, `docs/vpx109-platform-guide.md`, `README.md`, `scripts/README.md`, and the Web UI `i` info modals in sync on every release).*

This document describes the internal codebase architecture, module boundaries, safety invariants, testing workflow, and release process of **`vpx109-migrator`**.

*(For the underlying VPX 10.9 BGFX, B2S, Nixie, PuP-Pack, ROM, and DOF behaviors — written as a standalone reference for other VPin tool developers — see [VPX 10.9 Developer Guide & Technical Discoveries](vpx109-platform-guide.md).)*

---

## 1. Design Principles & Hard Constraints

- **Zero third-party Python dependencies:** Python 3.9+ standard library only (`http.server`, `sqlite3`, `xml.etree.ElementTree`, `configparser`, `struct`, `csv`, `json`, `ctypes` on Windows).
  - Keep code strictly Python 3.9 compatible (no backslashes inside `{...}` f-string expressions; use `from __future__ import annotations`).
  - Keep CLI terminal output ASCII-safe so Windows `cmd.exe` (`cp1252`) never raises `UnicodeEncodeError`.
- **Non-destructive by default:** Scanning is read-only; Copy is the default transfer mode; legacy 10.8 installs, `PUPDatabase.db`, `VPinballX.ini`, and `DirectOutput` are never modified without explicit opt-in and automatic timestamped backups.
- **Focused scope:** Both **Migrate (`10.8 → 10.9`)** and **Manage 10.9** stay tightly scoped to the migration and display/media/Popper capabilities we own (standalone personal utilities like `scripts/sync_hiscores.py` live under `scripts/`, not in the core UI).
- **Backwards-compatible root shims:** `migrate_vpx109.py` and `migrate_vpx109_ui.py` remain at the repo root re-exporting public entry points so existing `.bat` launchers, CLI commands, and external imports never break.

---

## 2. Package Layout & Acyclic Dependency Graph

The codebase is organized as an acyclic Python package (`vpx109_migrator/`) with standalone Web UI static assets and unit tests:

```text
migrate_vpx109.py              # Thin root CLI shim
migrate_vpx109_ui.py           # Thin root Web UI shim
run_migrator.bat               # Windows terminal wizard launcher
run_migrator_ui.bat            # Windows Web UI launcher

vpx109_migrator/
├── __init__.py                # Package version & public exports
├── __main__.py                # `python -m vpx109_migrator` entry point
├── models.py                  # __version__, dataclasses (Transfer, TablePlan, SourceLayout, ConfigOverrides), shared path/file utils
├── cfb.py                     # Pure-Python MS-CFB v3/v4 reader/writer (.vpx scripts & per-table VPReg.stg splitting)
├── script_parser.py           # VBScript analyzer (RomSet conditionals, PlayMusic, UltraDMD/FlexDMD, SaveValue/LoadValue, PuPDMD, table_has_dmd)
├── popper.py                  # PUPDatabase.db reader/writer, Popper process detection, 10.9 emulator import, staged retirement/restore
├── displays.py                # EnumDisplayMonitors, PinUpPlayer.ini, DmdDevice.ini, B2STableSettings.xml, streaming .directb2s overlay XML/sidecar, FFmpeg, Nixie .nix & centralized LayoutFolder sync, INI merging
├── diagnostics.py             # VPinballX.ini Health Check + backup fixer (incl. [Plugin.Nixie] LayoutFolder), DirectOutput (DOF) diagnostics, legacy ScreenRes summary
├── discovery.py               # Cabinet auto-discovery (Popper DB, Windows drives/Registry, --scan-root), VPMAlias loader, migrate_vpx109.ini R/W
├── pup.py                     # PuP-Pack screens.pup inspection, minimal FullDMD PuP generation, ScoreView & virtual Topper patching
├── scoreview.py               # Single source of truth for ScoreView/B2S/PuP/FullDMD/PuP-Off fallback planning (plan_scoreview_setup shared by planner.py & manage109.py)
├── planner.py                 # Full 10.8 -> 10.9 cabinet scan, share detection, transfer planning
├── executor.py                # Atomic copy/hardlink/move/create/update/extract executor, nix_cleanup, B2S overlay reapply/remove
├── reporting.py               # CSV + searchable dark-mode offline HTML report generator + Post-Migration Checklist
├── manage109.py               # Direct 10.9 folder scanner & actions (zero 10.8 dependency), folder-name companion lookup, VPS link persistence
├── vps.py                     # Virtual Pinball Spreadsheet (vps-db) local cache, search, auto-matcher (TableInfo + ROM), manual version overrides, dual-level update evaluator
├── vpupatch.py                # Pure-Python JojoDiff (.dif) VPU Remix binary patcher + MS-CFB/script VPX validator
├── installer.py               # Guided Table Installer/Upgrader, bundled 7-Zip (tools/7z.exe + 7z.dll) archive extractor, Downloads watcher, Central ROM Bank resolver
├── media_sync.py              # Bidirectional POPMedia <-> VPX 10.9 medias/ + .info metadata sync engine
├── cli.py                     # Argument parser, interactive wizard, CLI dispatch
├── pac_bridge.py              # Pure-MIT subprocess bridge to standalone GPL-3.0 tools/pac_convert.py (key passed via VNI_KEY env)
├── ui/
│   ├── __init__.py
│   ├── helpers.py             # Serialization helpers, folder browser, state formatting
│   ├── state.py               # Thread-safe WebSession state, background job runner, VPS/Installer/MediaSync sessions, migration_state.json persistence
│   ├── server.py              # HTTP server, PIN auth + CSRF cookies, REST API routes, allowlisted /static/ serving
│   └── static/
│       ├── index.html         # Three-tab Web UI (Migrate 10.8->10.9 | Manage 10.9 | Install / VPS) + modals
│       ├── login.html         # Remote --lan 6-digit PIN unlock page
│       ├── app.css            # Dark-mode styling
│       └── app.js             # Frontend state, Manage 10.9 inspector/VPS match modal, Install/VPS tab, Two-Way Media Sync modal, INFO_TOPICS (`i` modals)
└── tests/
    ├── test_core.py           # Core migration, CFB, ScoreView, B2S overlay, PuP, Popper, retirement tests
    ├── test_ui.py             # Live HTTP Web UI API, Manage 10.9, CSRF, and /static/ path-traversal tests
    └── test_suite.py          # Unified runner (`--self-test`)

scripts/                       # Optional standalone helper scripts (Popper HiScore scripts, sync_hiscores.py)
tools/                         # Standalone external CLI helpers: GPL-3.0 pac_convert.py (+ PAC_CONVERT_LICENSE.txt)
docs/                          # Platform guide, tool architecture, dual-mode KeepDisplays archive, screenshots
```

### Dependency Flow (Strictly Acyclic)
```text
models → cfb → script_parser
     ↘ displays → diagnostics → discovery
     ↘ popper / pup → scoreview (shared by Migrate & Manage 10.9)
                    → planner → executor → reporting → manage109 → cli
                                                                  ↘ ui/{helpers,state,server}
```
*(Circular imports are avoided by keeping shared helpers like `_find_child_ci`, `_norm_win_path_key`, and `ConfigOverrides` in `models.py`, alias helpers in `discovery.py`, and lazy-importing `run_self_test` inside `cli.py`.)*

---

## 3. Two Modes, One Core Engine (`scoreview.py`)

The codebase shares one core engine between **Migrate (`10.8 → 10.9`)** and **Manage 10.9** so display, PuP-Off fallback, centralized Nixie defaults, ROM, alias, and migration rules never drift.

| Workflow | Entry Point | Source Dependency | Primary Modules |
| --- | --- | --- | --- |
| **Migrate (`10.8 → 10.9`)** | Web UI default / CLI default | Legacy 10.8 cabinet + 10.9 destination | `planner.py` → `scoreview.py` (`plan_scoreview_setup`) → `executor.py` + `popper.py` |
| **Manage 10.9** | Web UI **Manage 10.9** tab (Option B Split Pane) / `--switch-fulldmd` | `10.9\Tables\` only (**zero 10.8 dependency**) | `manage109.py` → `scoreview.py` (`plan_scoreview_setup`) → `executor.py` + `popper.py` |

### Zero-Drift Guarantees
- **Single ScoreView Orchestrator (`scoreview.py:plan_scoreview_setup`):** Both `planner.py` and `manage109.py` delegate Backglass priority, Real PuP-Pack ScoreView, Dual-State PuP-Off fallback (`40 → 35 → 30`), 3-Screen B2S `<DMD>` overlays, FullDMD video/static `.nix`, Global Default inheritance, and Plain-DMD opt-outs to `plan_scoreview_setup()` and `resolve_display_policy()`, plus shared `script_parser.py` (`merge_included_scripts`, `select_script_rom`, `table_has_dmd`) and `discovery.py` (`select_prefix_rom_zip`).
- **Centralized Nixie `LayoutFolder` Manager (`displays.py:sync_nixie_layout_folder`):** Both Migrate execution and Manage 10.9's **Save Global Defaults** / **Position Default DMD** call the exact same `sync_nixie_layout_folder()` helper to manage centralized `default-dmd.nix` + synced built-in non-DMD layouts (`lay16x9-lcd.nix`, `lay*-crt.nix`, `lay4x1-alpha*.nix`, `Glass-*.webp`) and the single shared `default_nodmd.<ext>` image (referenced via tiny per-table `<TableName>.nix` pointers only on EM/No-DMD and hidden-DMD tables so VPX 10.9's Table Browser keeps showing per-table previews), auto-linked in `VPinballX.ini` (`[Plugin.Nixie] LayoutFolder`).
- **Manage 10.9 Master-Detail Split Pane (Option B):** Left searchable table list (`PuP ON` + `PuP OFF` columns with keyboard ↑/↓ navigation) paired with a pinned right-hand Table Inspector (repairs, dual-state PuP ON/OFF controls, inline DMD preview + expandable Visual DMD Position Editor with Auto-Detect Cutout), collapsible `Defaults & Paths` drawer, and a single `Bulk Actions` menu.

---

## 4. Key Safety Invariants

1. **Mutable Files Are Never Hardlinked (`MUTABLE_KINDS` in `models.py` / `executor.py`):**
   - `nvram`, `cfg`, `ini`, `vpreg`, `info`, `alias`, and `directb2s_mutable` (any `.directb2s` receiving a `<DMD>` overlay) are always copied or written fresh — never NTFS-hardlinked to 10.8.
2. **Non-Destructive Per-Table `.ini` Merging:**
   - Only `[ScoreView]`, `[Plugin.B2S]`, and `[Plugin.PinMAME]` sections are touched; POV, lighting, audio, and physics settings in existing 10.9 `<TableName>.ini` files are preserved.
   - **Multi-section update precedence:** A secondary section with `force_update=False` (e.g., `[Plugin.PinMAME]` or `[Plugin.B2S]`) never downgrades an earlier forced `[ScoreView]` `UPDATE` back to `CREATE`.
3. **Marker-Safe FullDMD PuP Cleanup & Media Preservation:**
   - Switching a table from `pup-video` to `nix` or `none` only deletes `pupvideos\<rom>\` directories that contain `.vpx109-fulldmd-pup` (real PuP-Packs are never deleted).
   - FullDMD `.mp4` videos remain preserved in `medias\(ScoreView)` so users can toggle freely between `pup-video`, `nix`, and `none` in `Manage 10.9` even after retiring 10.8.
4. **Reversible 3-Screen B2S Overlays (`.b2s-overlay.json`):**
   - Overlay injection appends exact bytes before `</DirectB2SData>` on the 10.9 copy and records the metadata + exact XML snippet in `<TableName>.b2s-overlay.json`, enabling lossless `--b2s-overlays remove` and automatic dimension rescaling on `--b2s-overlays reapply`.
5. **Staged Retirement & 1-Click Restore (`popper.py`):**
   - Verification notes and last scan options persist in `<dest>\migration_state.json` (editable over `--lan` even while Popper is running).
   - Before retiring verified 10.8 tables, `popper.py` verifies 10.9 files + Popper 10.9 rows exist, recomputes shared assets against *remaining* 10.8 tables, excludes `_NEVER_RETIRE_KINDS` (`POPMedia`, `VPReg.stg`, `DmdDevice.ini`, shared ROMs/PuP-Packs), stages unique 10.8 files under `<VPX 10.8>\_retired_to_109\<timestamp>\` with a full JSON manifest, merges play stats/`HighScores`, and supports 1-click Restore.
   - All `PUPDatabase.db` writes verify no Popper process is running and write a timestamped `PUPDatabase.db.bak-*` backup first.
6. **LAN Web UI Security (`ui/server.py`):**
   - Localhost (`127.0.0.1`) requires no PIN; `--lan` binds externally behind a 6-digit random console PIN, `HttpOnly` session cookie, `X-CSRF-Token` validation on all mutating `POST` endpoints, and a strict allowlist for `/static/` files preventing path traversal.
7. **MIT / GPL-3.0 Process Boundary & PAC Key Privacy (`pac_bridge.py` → `tools/pac_convert.py`):**
   - `tools/pac_convert.py` is a standalone **GPL-3.0-or-later** CLI script (never imported by the MIT `vpx109_migrator` package), invoked exclusively as an external subprocess via `vpx109_migrator/pac_bridge.py` (the same process boundary used for LGPL `tools/ffmpeg.exe`).
   - User-supplied PAC keys (`vni.key`) are passed strictly through the child process's `VNI_KEY` environment variable (never argv), held only in session memory, and explicitly stripped/excluded from `migration_state.json`, `migrate_vpx109.ini` `--init`, HTML/CSV reports, and git commits.
8. **Windows `MAX_PATH` Scan-Time Validation & Short Atomic Temp Names (`models.py`):**
   - All atomic writes use short deterministic sibling temp names (`._vpx_<8hex>` / `._vpx_<8hex>.png`) instead of duplicating long filenames.
   - `check_plan_path_lengths()` (called during Migrate & media-only scans, with thread-safe `dir_walk_cache` for whole-directory transfers like `pupvideos/` and `.UltraDMD`) and `check_tree_path_lengths()` (called during Manage 10.9 scans) flag any destination file/temp path ≥ 260 chars or directory ≥ 248 chars as **Action Needed** before any files are copied.

---

## 5. Testing & Release Packaging

### Verification Commands (Run Before Every Commit / Tag)
```bash
# 1. Verify Python 3.9 syntax & AST across all Python files
python3 -c '
import ast, pathlib, sys
for p in sorted(pathlib.Path(".").rglob("*.py")):
    ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 9))
print("Python 3.9 AST OK")
'

# 2. Verify Web UI JavaScript syntax
node --check vpx109_migrator/ui/static/app.js

# 3. Run full unit & live Web UI test suite
python3 -m unittest discover -s vpx109_migrator/tests -t . -v
```

### Windows Portable Packaging (`.github/workflows/release.yml`)
Tagging `v*` triggers GitHub Actions on Windows to build and attach 3 release ZIPs:
- `vpx109-migrator-<tag>-win64-portable.zip` — root shims, `.bat` launchers, `vpx109_migrator/` (excluding `__pycache__`/`*.pyc`), and signed Python.org embeddable runtime.
- `vpx109-migrator-<tag>-win64-portable-ffmpeg.zip` — same plus LGPL `tools\ffmpeg.exe` (resolved from `Path(__file__).resolve().parent.parent` in `displays.py:find_ffmpeg()`).
- `vpx109-migrator-<tag>-source.zip` — cross-platform source bundle.

The workflow runs `python migrate_vpx109.py --self-test` inside the built portable bundle before publishing to GitHub Releases.

---

## 6. Release Documentation Checklist

Before tagging any release (RC or final), verify all **five** documentation surfaces stay up to date:

1. [README.md](../README.md) — promote any *Coming Soon* items shipping in the release; update CLI flags, Two Modes table, and highlights.
2. [docs/vpx109-platform-guide.md](vpx109-platform-guide.md) — record any newly discovered VPX 10.9, Popper, B2S, PuP-Pack, Nixie, ROM, or DOF behaviors/workarounds for the broader VPin developer community, and keep the tested VPX 10.9 version (e.g., `VPX 10.9.0 RC4`) explicit rather than saying "current".
3. [docs/tool-architecture.md](tool-architecture.md) — update module graph, safety invariants, or testing/packaging details when the codebase changes.
4. [vpx109_migrator/ui/static/app.js](../vpx109_migrator/ui/static/app.js) (`INFO_TOPICS`) & [index.html](../vpx109_migrator/ui/static/index.html) — keep all inline `i` info modals accurate for any changed or new UI options.
5. [scripts/README.md](../scripts/README.md) — keep standalone helper script docs current.
