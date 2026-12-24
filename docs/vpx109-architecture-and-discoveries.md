# VPX 10.9 Cabinet Migration: Architecture, Discoveries & Design Notes

*Last updated for `v1.1.0` (keep this document, `README.md`, `scripts/README.md`, and the Web UI `i` info modals in sync on every release).*

This document captures the empirical VPX 10.9, PinUP Popper, B2S, Nixie, PuP-Pack, VPinMAME, and DOF discoveries behind **`vpx109-migrator`**, along with the architectural decisions and safety invariants the codebase relies on.

---

## 1. VPX 10.9 Settings Isolation & Per-Table Layout

- **Global settings live in `%APPDATA%\VPinballX\10.9\VPinballX.ini`** (automatically isolated from VPX 10.8's Windows Registry settings).
  - Never create an empty `VPinballX.ini` next to `VPinballX_BGFX64.exe` unless you explicitly want portable-mode settings there; if you want a custom folder, launch with `-PrefPath "<folder>"`.
  - Launching VPX 10.9 **once** before migrating records your cabinet's display IDs (`Name [X, Y]`) in `VPinballX.ini`, allowing the migrator's **Health Check** to verify and fix global display/renderer settings safely.
- **Self-contained per-table folders (`Tables\<TableName>\`):**
  - Each table owns its own `.vpx`, `.directb2s`, `.pov`, `.ini`, `.info`, `.nix`, `pinmame\{roms,nvram,cfg,samples,alias.txt}`, `altsound\`, `serum\`, `vni\`, `pupvideos\`, `music\`, `user\VPReg.stg`, sibling sidecars (`.UltraDMD`, `.Flex`, etc.), and `medias\(Type) <Table>.ext`.
  - Legacy `ScreenRes.txt` is **never copied** — VPX 10.9 handles display layout through `VPinballX.ini` (global) and `<TableName>.ini` (per-table overrides).

---

## 2. The Single-Renderer Rule & Global Display Priorities

A foundational VPX 10.9 BGFX discovery: **each display window (`ScoreView`, `Backglass`, `Topper`) is rendered by the SINGLE highest-priority active plugin** — plugins do *not* alpha-composite over each other on the same window.

### Recommended Global Priorities (`VPinballX.ini` Health Check)
| Window | Priorities | Rationale |
| --- | --- | --- |
| **ScoreView** | `Nixie = 30`, `B2S = 20`, `PUP = 10`, `Frontend = 0` | Nixie renders standard DMDs and static `.nix` layouts by default; 3-screen B2S tables bump to per-table `Priority.B2S = 40`; PuP ScoreView / FullDMD video tables bump to per-table `Priority.PUP = 40`. |
| **Backglass** | `PUP = 30`, `B2S = 20`, `Nixie = 10`, `Frontend = 0` | Live PuP-Packs win over `.directb2s` (allowing parked backglasses to be restored safely for ALTMODE fallback), and `Frontend = 0` prevents static Popper artwork from covering live backglasses. |
| **Topper** | `PUP = 20`, `Nixie = 10`, `Frontend = 0` | Live PuP Toppers take precedence over Nixie and static Frontend media. |

### Other Global Health Check Settings
- **Windowed Floating ScoreView (`ScoreViewOutput = 1`, `ScoreViewFullScreen = 0`):** Required so per-table `ScoreViewWndX/Y/Width/Height` overrides and FullDMD backgrounds size properly without Borderless Fullscreen stealing focus.
- **`[Plugin.AlphaDMD] Enable = 1`:** Built-in VPX 10.9 plugin that converts pre-1991 alphanumeric segment displays (e.g., *Iron Maiden Virtual Time* / `lwar_a83`) into virtual `128×32` DMDs — matching Freezy `DmdDevice.dll` behavior in 10.8 with zero overhead on regular DMD tables.
- **`DOFPath` & `Frontend` folder:** Points VPX 10.9 at your global `DirectOutput` root and migrated 10.9 `Tables` folder.

---

## 3. 3-Screen `.directb2s` Tables & Native ScoreView `<DMD>` Overlays

Because VPX 10.9 invokes only one renderer on `ScoreView`, a `.nix` layout **cannot** be transparent to show a 3-screen B2S speaker panel underneath (raising Nixie priority blacks out the B2S screen; raising B2S priority hides the PinMAME DMD).

### Classification of `.directb2s` Files
1. **Type A — Self-contained 3-screen B2S** (`<Score Parent="DMD">` digits like *Taxi*, *FunHouse*, *BK2K*, or `DmdDevice.ini` `enabled = false` like *Centaur*):
   - Gets per-table `[ScoreView] Priority.B2S = 40` (clearing off-DMD-screen `DmdDevice.ini` overrides like *Diner*).
2. **Type B — Full-frame 3-screen B2S speaker panel expecting a DMD on top** (non-empty `<DMDImage Value="...">` with decoded PNG/BMP/JPEG dimensions ≥ `400×200` and aspect ratio ≤ `3.0`, e.g., static *Big Bang Bar* or animated *24*, and not hidden by `<HideB2SDMD>1</HideB2SDMD>` or overridden by a real PuP-Pack):
   - **Solution discovered:** B2S owns `ScoreView` (`Priority.B2S = 40`), and we embed VPX 10.9's native `<Displays><DMD Target="ScoreView" X="..." Y="..." W="..." H="..." Style="Neon Plasma" Dots="..."/></Displays>` element at the end of the migrated **10.9** `.directb2s` copy.
   - **Resolution independence:** Coordinates inside `<DMD>` are authored in `<DMDImage>`'s **native pixel space** (e.g., `1929×1028`), *not* monitor pixels — VPX scales the entire `<DMDImage>` + `<DMD>` uniformly to any ScoreView monitor.
   - **Streaming detection:** `directb2s_dmd_info()` scans in 256 KB overlapping chunks with a streaming regex so multi-megabyte `<DMDImage>` Base64 blobs (e.g. 4 MB *Big Bang Bar*) are always detected without loading huge XML DOMs into memory.
   - **Safety & reversibility:**
     - Legacy 10.8 `.directb2s` files are **never modified**; mutable `.directb2s` files receiving overlays are never NTFS-hardlinked (`directb2s_mutable` in `MUTABLE_KINDS`).
     - If a `.directb2s` or B2SPro file already contains `<DMD Target="ScoreView">`, the migrator defers to it.
     - Writes a tiny `<TableName>.b2s-overlay.json` sidecar storing the canvas/cutout/image size and exact XML snippet, enabling `--b2s-overlays reapply` (auto-rescaling after a new `.directb2s` download) and `--b2s-overlays remove` (restoring exact original bytes).
   - **Browsing media:** Popper's `Menu` video is ignored for gameplay on 3-screen B2S tables (so it doesn't cover the B2S speaker panel), while `medias/(ScoreView)` is still copied for VPX 10.9's Mini Frontend.

---

## 4. FullDMD Backgrounds: Animated Video PuP-Packs vs Static PNG `.nix`

### Recommended Popper Policy: Clear `KeepDisplays` on VPX 10.9
VPX 10.9 should drive ScoreView directly (Popper `KeepDisplays` cleared on the 10.9 emulator; left untouched on 10.8). This avoids double-decoding videos, eliminates `VPinballX_Popper.ini` / `<TableName>_Popper.ini` complexity, and lets 3-screen B2S, PuP-Packs, and FullDMD tables all share a single full-screen Windowed ScoreView geometry.
*(The archived dual-mode `ProfileName = _Popper` pattern is documented separately in [docs/dual-mode-popper-keepdisplays.md](dual-mode-popper-keepdisplays.md).)*

### Three FullDMD Modes (`--fulldmd-mode`)
1. **`pup-video` (Animated Video — default):**
   - Generates a minimal Screen 5 PuP-Pack (`pupvideos/<rom>/`) containing `screens.pup`, `playlists.pup`, `triggers.pup`, `displays.pup` (positioning the DMD at your exact `DmdDevice.ini` cutout), `FullDMD/bg.mp4`, and a marker file `.vpx109-fulldmd-pup`, plus per-table `[ScoreView] Priority.PUP = 40` (clearing stale windowed `ScoreViewWnd*` keys).
   - Automatically falls back to **Static PNG (`.nix`)** on non-ROM tables (where PuP cannot bind a ROM trigger) or when Popper only has a static PNG.
   - Marker-safe cleanup: when switching back to `nix` or `none`, only folders containing `.vpx109-fulldmd-pup` are removed (real PuP-Packs are never deleted), and the `.mp4` is preserved in `medias/(ScoreView)` so you can switch back later even after 10.8 is retired.
2. **`nix` (Static PNG `.nix`):**
   - Extracts a single frame via `ffmpeg` (`tools\ffmpeg.exe`, `PATH`, or `PinUPSystem\Recordings\ffmpeg.exe`) into `medias/(Nixie) <Table>.png` and writes `<TableName>.nix` with `Picture` + `DMD` layouts for `128×32`, `128×16`, and `192×64` DMDs.
   - **Nixie parser findings:** Requires exact tab indentation, currently accepts only `Fit: Contain`, and discards any `- ScoreView` layout whose `Size` doesn't match the live DMD source — hence emitting all three standard DMD sizes.
   - **Browsing attract videos vs in-game FullDMD:** Uses Popper's `Emulators.KeepDisplays` & `Games.GKeepDisplays` (`5` → `Menu`, skipping browsing-only `DMD` attract videos and `GKeepDisplays = NONE`).
3. **`none` (Off / Plain DMD):**
   - Zero extra GPU decode or FullDMD assets.

---

## 5. Real PuP-Packs on VPX 10.9 ScoreView

Real PuP-Packs have several non-obvious cabinet variations that we handle automatically:

- **Child-screen ScoreView detection:** Many packs set Screen 5 itself to `off` in `screens.pup` while active child screens (`CustomPos="5,..."`) target Screen 5 (e.g., *Addams Family [BW]*, *Thundercats*, *South Park*). `inspect_pup_screens()` inspects both Screen 5 and active children targeting Screen 5.
- **Popup-only Screen 1 packs:** Some packs only pop Screen 1 temporarily (`ForcePop` / `ForcePopBack`) with Screen 5 `off` (e.g., *Iron Maiden Virtual Time* `lwar_a83`, *Harry Potter* `hpgof`). Detected via `scoreview_is_popup_only` so Popper's `Menu` video can still be injected onto Screen 5 (`ForceBack`) as the background.
- **Virtual Topper-on-ScoreView (3-screen cabinets):** `load_pinup_topper_on_scoreview()` checks `PinUpPlayer.ini` to detect when Screen 0 (`[INFO]` Topper) lies strictly inside Screen 5 (`[INFO5]` / `[INFO4]` FullDMD). On 3-screen cabs (returns `None` on 4-screen cabs), `patch_pup_pack_for_scoreview()` remaps Screen 0 onto Screen 5 with proportional `CustomPos` (upgraded to `ForceOn` when a background is injected) — guarded by `scoreview_screen_num != 5` so full-screen Screen 5 PuPDMD packs (*Iron Maiden LOTB*, *Batman 66*, *Thundercats*, *Team America*) are never stamped with a Topper box.
- **Backglass-only PuP-Packs + ScoreView background:** When a table has a real Backglass PuP-Pack and a Popper FullDMD `Menu` video, the video is injected onto Screen 5 (or unused Screen `19..7` with `CustomPos="5,0,0,100,100"` if Screen 5 is already remapped to Backglass, like color *Addams Family* `TAF_L7`), all idempotently on re-scan.
- **Native PuPDMD Originals (*Blood Machines* + 13 others):** Non-VPinMAME tables that drive their own PuPDMD labels in script (`LabelNew|LabelSet|LabelShowPage|PuPDMD|PuPDMDDriverType`) must **not** receive a synthetic `displays.pup` (otherwise VPX draws an empty DMD box over the PuPDMD). Migrator-created stale `displays.pup` files from earlier versions are auto-removed; FlexDMD originals without PuPDMD labels (e.g., *Megadeth*) and PinMAME+PuP tables still receive `displays.pup`.
- **Stale Windowed ScoreView Cleanup:** All `Priority.PUP = 40` `.ini` paths strip leftover `ScoreViewWndX/Y/Width/Height/FullScreen/Output/Display` and `Priority.B2S` keys so ScoreView is never squished or pushed off-screen (e.g., *Scared Stiff*).
- **Empty `PUPVideos` Folders:** Placeholder-only `PUPVideos` folders (no real media/config files) are skipped and cleaned up if migrated by an earlier run.

---

## 6. Legacy `DmdDevice.ini`, `B2STableSettings.xml` & VPinMAME Registry

- **Coordinate translation (`DmdDevice.ini` → `[ScoreView]`):** Cross-checks live Windows `EnumDisplayMonitors` rectangles with `PinUpPlayer.ini` roles (`Playfield`, `Backglass`, `FullDMD`, `Topper`) — falling back to `PinUpPlayer.ini`, `VPinballX.ini`, or `--dmd-origin X,Y` off-cabinet — to convert virtual-desktop coordinates into monitor-relative `ScoreViewWndX/Y/Width/Height`.
- **Non-destructive per-table `.ini` merging:** Seeds `<TableName>.ini` from any legacy 10.8 `.ini` and merges only `[ScoreView]`, `[Plugin.B2S]` (from `B2STableSettings.xml`), and `[Plugin.PinMAME]` (`Cheat = 1` from VPinMAME registry), preserving all other 10.9 table settings (POV, lighting, physics, audio).
- **Multi-section update precedence:** A secondary section with `force_update=False` (e.g. `[Plugin.PinMAME]` or `[Plugin.B2S]`) never downgrades a prior forced `[ScoreView]` `UPDATE` back to `CREATE` (*Godzilla* regression fix).

---

## 7. ROMs, Aliases, Split-Set Parents, Colorizations & `VPReg.stg`

- **VBScript analysis (`script_parser.py`):** Evaluates `RomSet` `Select Case` / `If ... Then` conditionals to identify the active ROM while copying alternate/commented ROMs too; detects `PlayMusic` dynamic folders, UltraDMD (`SetProjectFolder`), FlexDMD (`.ProjectFolder =`), external non-core `.vbs` includes, `SaveValue`/`LoadValue` registry keys, and `VPinSPA.Controller`.
- **Aliases & Split-Set Parents:** Follows `VPMAlias.txt` + `VPMAlias.*.txt` into per-table `pinmame/alias.txt`, resolves split-set parents (`PinMAME -listclones` / `gamelist.txt` / heuristic fallback), and seeds aliased `nvram`/`cfg` saves from the base ROM when needed.
- **Colorizations:** Splits `altcolor/<rom>/` into `serum/<rom>/` (`.cROM`/`.cROMc`) and `vni/<rom>/` (`.pal`/`.vni`), renaming `pin2dmd.*` to match the active ROM.
- **Pure-Python MS-CFB v3/v4 (`cfb.py`):** Reads `.vpx` scripts and splits 10.8's shared `User\VPReg.stg` into isolated per-table `user\VPReg.stg` files containing only that table's high scores/keys — with zero third-party dependencies.
- **Sibling Sidecar Folders & Parked Backglasses:** Migrates flat sidecar folders (`.UltraDMD`, `.Flex`, `<TableName>*`, or script-quoted directories) while skipping music-only folders already handled in `music/`, and XML-sniffs parked backglasses (`.BG`, `.directb2s.bak`, `.directb2s.disabled`) to restore them cleanly as `.directb2s`.

---

## 8. DirectOutput (DOF) Diagnostics

- Current VPX 10.9 `libdof` builds look for a `directoutputconfig` subfolder inside `DOFPath`, while many 10.8 cabinets store config INIs in `Config\`.
- `inspect_dof_config()` checks `DirectOutput`, inspects `GlobalConfig_B2SServer.xml` for empty/broken `<IniFilesPath>` or `<CabinetConfigFilePattern>`, and prints a non-breaking `mklink /J` junction command plus every file (`GlobalConfig_B2SServer.xml`, `DOFLinx.ini`, etc.) affected if renaming `Config`.

---

## 9. PinUP Popper 10.9 Integration & Staged Retirement

- **Opt-in Popper 10.9 Import (`--popper-add-109`):** Creates/updates a `"Visual Pinball X 10.9"` emulator sharing 10.8's `POPMedia` folder (no media duplication), clears `KeepDisplays` on 10.9 only, clones `Games` + `GamesExtra` notes + manual playlists, adds a `"Visual Pinball X 10.9"` SQL playlist, and warns if 10.8 used custom Launch/Close scripts.
- **Safety locks:** Detects all running Popper processes (including `PinUpMenuSetup.exe`) before any write and creates a timestamped `PUPDatabase.db.bak-*` backup first.
- **Staged Verification & Reversible Retirement (`--retire-from-108`):**
  - Tracks per-table `Verified` / `Needs Fix` notes and last scan options in `<dest>\migration_state.json` (editable even over `--lan` while Popper is running).
  - Recomputes shared assets against *remaining* 10.8 tables before moving anything, never retires `POPMedia`, `VPReg.stg`, `DmdDevice.ini`, or shared ROMs/PuP-Packs (`_NEVER_RETIRE_KINDS`), moves unique 10.8 files into `<VPX 10.8>\_retired_to_109\<timestamp>\` with a JSON manifest, merges 10.8 play stats & `HighScores` into 10.9, and supports **1-click Restore** (`--restore-retired`).

---

## 10. Direct 10.9 Management (`Manage 10.9` Tab & `--switch-fulldmd`)

- Operates directly on `10.9\Tables\` (`vpx109_migrator/manage109.py`) with **zero dependency on 10.8** — works both after 10.8 is retired/deleted and on brand-new tables dropped straight into 10.9.
- **Cutout recovery hierarchy:** `.b2s-overlay.json` → `displays.pup` (`X/Y/W/H` pixels) → `<TableName>.nix` → `DmdDevice.ini` (if still present) → cabinet default 4:1 cutout.
- Supports per-table inline mode dropdowns, mixed batch `overrides`, 3-screen B2S overlay re-apply/remove (including newly downloaded `.directb2s` files), real PuP-Pack patching, media/`.info` sync, and registering brand-new 10.9 tables in Popper.

---

## 11. Codebase Architecture & Release Maintenance

- **Zero third-party dependencies:** Python 3.9+ stdlib only (no f-string backslashes; ASCII-safe CLI output for Windows `cmd.exe`).
- **Acyclic modular package (`vpx109_migrator/`):**
  ```text
  models → cfb → script_parser
       ↘ displays → diagnostics → discovery
       ↘ popper / pup → scoreview (shared by both Migrate & Manage 10.9)
                      → planner → executor → reporting → manage109 → cli
  ui/ (helpers, state, server + static/{index.html, login.html, app.css, app.js})
  tests/ (test_core.py, test_ui.py, test_suite.py)
  ```
- **Backwards-compatible root shims:** `migrate_vpx109.py` and `migrate_vpx109_ui.py` stay at repo root re-exporting public APIs so `.bat` launchers, CLI flags, and external imports remain unbroken.
- **Windows portable packaging (`.github/workflows/release.yml`):** Bundles root shims, `.bat` launchers, `vpx109_migrator/` (excluding `__pycache__`/`*.pyc`), official Python embeddable runtime, and optional LGPL `tools\ffmpeg.exe` (`find_ffmpeg()` resolves from package parent root).

### Release Documentation Checklist
Before tagging any release, verify all four documentation surfaces stay up to date:
1. [README.md](../README.md) — promote any *Coming Soon* items for the release being cut; update CLI flags & highlights.
2. [docs/vpx109-architecture-and-discoveries.md](vpx109-architecture-and-discoveries.md) — record any new VPX 10.9 / Popper / B2S / PuP / Nixie findings or architectural invariants.
3. [vpx109_migrator/ui/static/app.js](../vpx109_migrator/ui/static/app.js) (`INFO_TOPICS`) & [index.html](../vpx109_migrator/ui/static/index.html) — keep all inline `i` info modals accurate for any changed or new UI options.
4. [scripts/README.md](../scripts/README.md) — keep standalone helper script docs current.
