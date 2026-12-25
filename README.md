![VPX 10.9 Cabinet Migrator](docs/github-social-preview.jpg)

# VPX 10.9 Cabinet Migrator

Safely migrate a legacy **Visual Pinball X (≤ 10.8) + PinUP Popper** cabinet into **VPX 10.9's self-contained per-table folder layout** — and manage your VPX 10.9 tables directly *(Manage mode coming in `v1.1.0`)* — non-destructively, with a browser UI and zero dependencies.

[Two Modes](#-two-modes) · [Quick Start](#-quick-start) · [New in v1.0.8](#-new-in-v108) · [Video Demo](#-video-demo) · [Features](#-features) · [CLI Options](#-cli-reference) · [Post-Migration](#-after-migrating) · [VPX 10.9 Dev Guide](docs/vpx109-platform-guide.md) · [Tool Architecture](docs/tool-architecture.md)

---

## 🧭 Two Modes

The tool is built around two focused workflows (accessible as top tabs in the Web UI, or via CLI):

| Mode | Status | When to Use It | What It Does |
| --- | --- | --- | --- |
| **Migrate (`10.8 → 10.9`)** | **Available now (`v1.0.8`)** | Moving tables from a legacy VPX ≤ 10.8 cabinet into VPX 10.9 | Scans your 10.8 install, builds per-table 10.9 folders (ROMs, aliases, `VPReg.stg`, colorizations, PuP-Packs, B2S, FullDMD/ScoreView, media &amp; `.info`), runs `VPinballX.ini` &amp; DOF health checks, and handles **Popper 10.9 &amp; Staged Retirement** from 10.8. |
| **Manage 10.9** | **🚧 Coming Soon** *([`v1.1.0` pre-release](https://github.com/sharkusk/vpx109-migrator/releases))* | Ongoing upkeep after retiring 10.8, or adding brand-new tables straight into `10.9\Tables\` | Scans `10.9\Tables\` directly with **zero 10.8 dependency** — switch FullDMD modes per table (**Animated Video** / **Static PNG `.nix`** / **Off**), apply/re-apply/remove 3-screen B2S `<DMD>` overlays, patch PuP-Packs, sync Popper media/`.info`, register new 10.9 tables in Popper, and run the **`VPinballX.ini` Health Check** using the exact same core display engine as Migrate. |

---

## ⚡ Quick Start

> **Before you start (recommended):** Install **VPX 10.9 x64 (BGFX)** (`VPinballX_BGFX64.exe`) alongside your 10.8 install and launch it **once** on your cabinet before running the migrator. VPX 10.9 automatically isolates its settings in `%APPDATA%\VPinballX\10.9\VPinballX.ini` (pass `-PrefPath "<folder>"` for a custom local folder; do not drop an empty `VPinballX.ini` next to the exe). Launching once records your cabinet's display IDs so the migrator can automatically check and fix your ScoreView/Backglass/Topper rendering priorities, Windowed ScoreView, DOF path, and display mappings.

### Windows (Recommended — No Python Required)
1. Download a Windows portable ZIP from the [Releases page](https://github.com/sharkusk/vpx109-migrator/releases) (bundles the official signed Python.org embeddable runtime):
   - **`vpx109-migrator-*-win64-portable.zip`** (~11 MB — slim; auto-uses `PinUPSystem\Recordings\ffmpeg.exe` if present).
   - **`vpx109-migrator-*-win64-portable-ffmpeg.zip`** (bundles LGPL `tools\ffmpeg.exe` for `.mp4` → `.png` Nixie frame extraction on PCs without Popper's `ffmpeg.exe`).
2. Extract anywhere and double-click **`run_migrator_ui.bat`**.
3. Pick your mode:
   - **Migrate (`10.8 → 10.9`):** Click **Auto-Discover** → **Scan Cabinet** → review the plan → **Migrate Selected Tables**.
   - **Manage 10.9 *(🚧 Coming Soon — `v1.1.0` pre-release)*:** Switch to the **Manage 10.9** tab → **Scan 10.9 Tables** to manage FullDMD modes, 3-screen B2S overlays, PuP-Pack patches, media/`.info`, Popper registration, and `VPinballX.ini` directly on your 10.9 folder.

### macOS / Linux / Existing Python 3.9+
```bash
# Local Web UI (http://127.0.0.1)
python3 migrate_vpx109.py --web

# Remote LAN Web UI (control your cabinet from a laptop/tablet; 6-digit PIN protected)
python3 migrate_vpx109.py --lan

# Guided terminal wizard (or double-click run_migrator.bat on Windows)
python3 migrate_vpx109.py
```

> **Safe by default:** Scanning is read-only, nothing is written until you execute, and your legacy 10.8 install, `PUPDatabase.db`, and DirectOutput files are never modified unless you explicitly choose **Move**, **Add to Popper 10.9**, or **Retire Verified from 10.8** (all DB edits require Popper to be closed and write a timestamped SQLite backup first).

---

## ✨ New in v1.0.8

- **Native Animated FullDMD Video Backgrounds, Virtual Toppers & PuP ScoreView (`--fulldmd-mode pup-video`):** Plays looping Popper FullDMD `.mp4` videos natively inside VPX 10.9 via a minimal Screen 5 PuP-Pack + `displays.pup` (using your exact `DmdDevice.ini` DMD cutout), injects Popper `Menu` videos into backglass-only and popup-only PuP-Packs, remaps 3-screen `PinUpPlayer.ini` virtual Toppers (Screen 0) onto ScoreView, detects child-screen ScoreView packs (`Screen 5 = off` with active children) and native PuPDMD originals, and automatically falls back to `.nix` static PNG for non-ROM tables or static PNGs — with a 3-way Web UI selector (**Animated Video** / **Static PNG** / **Off**) and marker-safe cleanup if switched back.
- **Native 3-Screen B2S ScoreView DMD Overlays + Reversible Sidecar (`--b2s-overlays reapply|remove`):** For active full-frame 3-screen `.directb2s` tables (static like *Big Bang Bar* and animated like *24*), scales your `DmdDevice.ini` cutout into `<DMDImage>`'s native pixel space, embeds VPX 10.9's `<Displays><DMD Target="ScoreView" .../></Displays>` into the migrated 10.9 `.directb2s` copy (ignoring Popper's browsing `Menu` video, never touching 10.8 or hardlinks, and deferring to any `.directb2s` / B2SPro that already includes `<Displays>`), and writes a `<TableName>.b2s-overlay.json` sidecar so you can re-apply after a new `.directb2s` download or cleanly restore original bytes.
- **Opt-In Popper 10.9 Import, Staged Retirement & Expandable Asset Previews:** Add migrated tables straight into a new `"Visual Pinball X 10.9"` Popper emulator (sharing `POPMedia`, cloning playlists + `GamesExtra` notes, clearing `KeepDisplays` on 10.9 so VPX drives its own displays, and detecting all Popper processes including `PinUpMenuSetup.exe`), track `Verified` / `Needs Fix` notes & last scan options in `migration_state.json`, inspect every file in expandable lists before migrating or retiring, and safely retire verified 10.8 tables into `_retired_to_109/` (merging 10.8 play stats & `HighScores`, with 1-click Restore).
- **Media & `.info` Sync Refresh (`Sync Media & .info` / `--update-media`):** Re-sync updated Popper media (newer or changed size) and refresh `<TableName>.info` metadata & play stats in already-migrated 10.9 folders without clobbering VPX-owned keys.
- **Sibling Sidecar Folders & `--include-ignored`:** Migrates `.UltraDMD`, `.Flex`, table-named, and script-quoted resource folders next to `.vpx` files (skipping music-only folders already handled in `music/`), lists unclaimed folders for review, and renames `--include-tests` → `--include-ignored` (alias kept).
- **`VPinballX.ini` Health Check (`AlphaDMD`, Priorities & Paths) + Windows Portable ZIPs:** Checks `%APPDATA%\VPinballX\10.9\VPinballX.ini` (ScoreView/Backglass/Topper priorities, Windowed ScoreView, `[Plugin.AlphaDMD] Enable = 1` for pre-1991 alphanumeric displays, `DOFPath`, Frontend folder) and applies selected fixes with a timestamped backup; ships as ready-to-run Windows portable ZIPs (slim `11 MB` or bundled with `ffmpeg.exe`) with no Python install needed.

### 🚧 Coming Soon *(testing in [`v1.1.0` pre-release](https://github.com/sharkusk/vpx109-migrator/releases))*

- **Two-Mode Web UI — Dedicated `Manage 10.9` Tab & Direct `--switch-fulldmd` CLI:** Alongside **Migrate (`10.8 → 10.9`)**, a dedicated **Manage 10.9** tab scans `10.9\Tables\` directly with zero dependency on 10.8 — switch FullDMD modes per table via inline dropdowns (**Animated Video** ↔ **Static PNG `.nix`** ↔ **Off**) or mixed batch changes even after 10.8 tables are retired, process brand-new tables added directly to 10.9 (3-screen B2S `<DMD>` overlays, PuP-Pack ScoreView patching, FullDMD setup), re-apply/remove B2S overlays after downloading updated `.directb2s` files, sync Popper media/`.info`, register new 10.9 tables in Popper, and run the built-in **`VPinballX.ini` Health Check** — powered by the exact same core ScoreView/B2S/PuP engine as Migrate so behavior never drifts.
- **Encrypted `.pac` Colorization Conversion (`--pac-key` / `--convert-pac`):** Supply your own 32-char hex `vni.key` (in Step 2, Manage 10.9, `--pac-key`, `VNI_KEY`, or auto-read from `DmdDevice.ini`) to decrypt Pin2DMD `.pac` (v1/v2) files into VPX 10.9-compatible `<rom>.pal` + `<rom>.vni` via an isolated standalone GPL-3.0 subprocess (`tools/pac_convert.py`, zero dependencies). No key is ever bundled, logged, or written to reports/state.
- **Scan-Time Windows Path-Length Check (`260`-char `MAX_PATH`) & Short Atomic Temp Names:** Inspects every planned destination file (including nested `pupvideos/` / `.UltraDMD` trees and atomic temp sibling names) during Migrate and Manage 10.9 scans, flagging tables that exceed Windows' 260-character limit before copying begins — and uses short `._vpx_<hash8>` temp filenames so atomic writes never push near-limit paths over 260 chars.
- **Interactive Web UI Info Buttons (`i`):** Clickable inline detail modals across Step 2, Step 3, and `Manage 10.9` explaining per-table `.ini` files, FullDMD modes, `.pac` conversion, transfer modes, and Popper workflows without cluttering the interface.

---

## 🎬 Video Demo

[![VPX 10.8 to 10.9 Cabinet Migrator Demo Video](docs/video-thumbnail.jpg)](https://www.youtube.com/watch?v=UATYtVv6d40)

<details>
<summary><strong>Screenshots (Offline HTML Report)</strong></summary>

Every scan and migration writes a searchable, filterable dark-mode `migration_report.html` alongside `migration_report.csv` (archiving prior reports with timestamps instead of overwriting):

![VPX 10.9 Migration Report Overview](docs/report-overview.png)

Expanding any table shows every planned or completed transfer (`COPY`, `LINK`, `MOVE`, `CREATE`, `UPDATE`, `EXTRACT`), highlighting `NEW` files at the top on incremental runs:

![Expanded Per-Table Transfer Details](docs/report-details.jpg)

</details>

---

## 🧩 Features

At a glance, the migrator handles every piece of a legacy cabinet — click any section below for details:

- **Two Modes: Migrate (`10.8 → 10.9`) &amp; Manage 10.9 *(🚧 Coming Soon in `v1.1.0`)*** — migrate legacy cabinets and manage 10.9 tables directly
- **Web UI, Remote LAN & Terminal Wizard** — zero third-party dependencies (Python 3.9+ stdlib only)
- **Complete ROM, Alias, Colorization, PuP-Pack, DMD & `VPReg.stg` Migration**
- **DMD Overrides (`DmdDevice.ini`), 3-Screen B2S & Nixie `.nix` FullDMD Layouts**
- **DirectOutput (DOF) & Global Display Pre-Flight Checks**
- **Copy, Same-Drive Hardlink (NTFS), Move & Incremental Re-Scans**

<details>
<summary><strong>1. Local & Remote LAN Web UI + Auto-Discovery</strong></summary>

- **Browser UI (`--web` / `--lan` / `run_migrator_ui.bat`):** 3-stage workflow (Paths → Scan Options → Post-Scan Migration) with instant Copy / Hardlink / Move switching, live 2-phase progress, per-table checkboxes, remote report viewing, and an interactive Post-Migration Checklist.
- **Remote LAN Control (`--lan`):** Manage your cabinet from a laptop or tablet on your home Wi-Fi (localhost needs no PIN; remote devices unlock with a 6-digit console PIN + CSRF-protected cookie) with a built-in **Cabinet Folder Browser**.
- **Auto-Discovery (`--init`):** Finds your cabinet via `PUPDatabase.db` (classic `C:\PinUPSystem` or Baller Installer `C:\vPinball\PinUPSystem`), Windows drives `C:\`–`Z:\`, Windows Registry, or a backup drive (`--scan-root`), and writes an editable `migrate_vpx109.ini` (with optional `[exclude]`, `[rom_overrides]`, and `[pup_overrides]`).

</details>

<details>
<summary><strong>2. ROMs, Aliases, VPReg.stg, Colorizations, Media & Assets</strong></summary>

- **ROMs & Split-Set Parents:** Evaluates `RomSet` conditionals (`Select Case` / `If ... Then`) to identify the active ROM while copying all alternate/commented ROMs too. Resolves split-set parents (`tz_94ch` → `tz_92`, `mm_109c` → `mm_10`, etc.) via `PinMAME -listclones`, `gamelist.txt`, or heuristic fallback.
- **Aliases & Saves:** Follows `VPMAlias.txt` + `VPMAlias.*.txt`, generates per-table `pinmame/alias.txt`, copies `nvram/`, `cfg/`, and `samples/`, and seeds aliased saves from the base ROM when needed.
- **Per-Table `VPReg.stg` Splitting:** Pure-Python MS-CFB v3/v4 reader/writer isolates each table's `SaveValue`/`LoadValue` registry keys into its own `user/VPReg.stg` (or writes an empty registry with `--empty-vpreg`).
- **Colorizations, AltSound, PuP-Packs, Music & DMDs:** Splits `altcolor/` into `serum/<rom>/` and `vni/<rom>/` (renaming `pin2dmd.*` to match the active ROM), preserves `Music/` subfolders and dynamic `PlayMusic` folders, copies **UltraDMD** (`SetProjectFolder`) and **FlexDMD** (`.ProjectFolder =`) folders, external non-core `.vbs` scripts, `.pov`/`.ini`/`.directb2s`, and XML-sniffs parked backglasses (`.directb2s.bak`, `.directb2s.disabled`, `.BG`, etc.) to restore them cleanly.
- **Popper Media & `.info`:** Copies per-table media into `medias/(Type) <Table>.ext`, writes VPX 10.9 `<Table>.info` JSON metadata with play stats, and supports **Sync Media & `.info`** (`--media-only` / `--update-media`) to refresh `.info` metadata/stats and replace updated media files in existing 10.9 folders without clobbering VPX-owned keys.
- **Sibling Sidecar Folders:** Detects and migrates resource folders sitting flat next to `.vpx` files (`.UltraDMD`, `.Flex`, `<TableName>*`, or folders referenced in the script, skipping music-only folders already handled in `music/`) and reports any unclaimed folders for manual review.
- **Action Needed vs Info Notes:** Separates items requiring attention (encrypted `.pac`, `VPinSPA.Controller`, missing ROMs, legacy overrides) from informational notes.

</details>

<details>
<summary><strong>3. DMD Position Overrides, 3-Screen B2S &amp; Nixie <code>.nix</code> FullDMD</strong></summary>

- **`DmdDevice.ini` → `[ScoreView]` (`--migrate-dmd-positions`):**
  - Reads `VPinMAME/DmdDevice.ini` per-ROM, base-ROM, PuP-Pack, and table-stem sections.
  - Cross-checks live Windows `EnumDisplayMonitors` rectangles with `PinUPSystem\PinUpPlayer.ini` roles (`Playfield`, `Backglass`, `FullDMD`, `Topper`) — and falls back to `PinUpPlayer.ini` automatically when scanning a backup off-cabinet (or accepts `--dmd-origin X,Y`).
  - Converts custom virtual-desktop coordinates into monitor-relative `ScoreViewWndX/Y/Width/Height` in `<TableName>.ini` (merging safely with any legacy `.ini`).
- **Per-Table `.ini` Files & Re-Run Updates (`--force-dmd-ini`):**
  - Inside each migrated `Tables\<TableName>\` folder, the migrator seeds `<TableName>.ini` from any legacy 10.8 `.ini` and merges only the display/plugin sections needed for that table: **`[ScoreView]`** (per-table DMD geometry or `Priority.B2S = 40` / `Priority.PUP = 40` / `ScoreViewOutput = 0`), **`[Plugin.B2S]`** (per-ROM overrides from `B2STableSettings.xml`), and **`[Plugin.PinMAME]`** (`Cheat = 1` if set in VPinMAME's registry). *(VPX 10.9's global `%APPDATA%\VPinballX\10.9\VPinballX.ini` is separate — never created here, and only edited if you explicitly run the `VPinballX.ini` Health Check fixer.)*
  - **Leave "Update existing 10.9 `.ini` / FullDMD files" (`--force-dmd-ini`) off on your first migration.** Check it on a **re-run** when you want to re-merge `[ScoreView]`/`[Plugin.B2S]`/`[Plugin.PinMAME]` into already-migrated 10.9 `<TableName>.ini` files (without touching your other 10.9 table settings like POV, lighting, physics, or audio), refresh `.nix` / B2S overlays / FullDMD PuP-Packs, or cleanly remove migrator-generated FullDMD PuP-Packs after switching back to Static PNG or Off.
- **3-Screen B2S Protection & Native DMD Overlays:** Distinguishes self-contained 3-screen `.directb2s` tables (with `<Score Parent="DMD">` digits like *Taxi*, *FunHouse*, *BK2K*, or `virtualdmd enabled = false` like *Centaur*) from full-frame 3-screen B2S speaker panels (like *24*, *Big Bang Bar*, *Congo* that expect PinMAME's DMD on top). For active full-frame 3-screen B2S tables, automatically scales your `DmdDevice.ini` cutout into `<DMDImage>` pixel space, embeds VPX 10.9 `<Displays><DMD Target="ScoreView" .../></Displays>` into the migrated 10.9 `.directb2s` copy with `Priority.B2S = 40`, ignores Popper's browsing `Menu` video, and saves a reversible `<TableName>.b2s-overlay.json` sidecar for `--b2s-overlays reapply|remove`.
- **Static PNG Nixie `.nix` FullDMD Layouts (`--fulldmd-mode nix` / `--generate-nix`):**
  - Reads Popper's `Emulators.KeepDisplays` & `Games.GKeepDisplays` (e.g. screen `5` → `Menu`, skipping browsing-only `DMD` attract videos and `GKeepDisplays = NONE`), and extracts a static PNG frame from `.mp4` into `medias/(Nixie) <Table>.png` via `tools\ffmpeg.exe`, `PATH`, or `PinUPSystem\Recordings\ffmpeg.exe`.
  - Writes a clean `<TableName>.nix` positioning your DMD cutout over the full-screen static PNG (with automatic layouts for `128×32`, `128×16`, and `192×64` DMDs). Leave Popper's `KeepDisplays` cleared on your VPX 10.9 emulator so VPX drives ScoreView directly. *(For historical reference on running Popper's `KeepDisplays` video underneath VPX via `ProfileName = _Popper`, see [docs/dual-mode-popper-keepdisplays.md](docs/dual-mode-popper-keepdisplays.md).)*

</details>

<details>
<summary><strong>4. DirectOutput (DOF) & Display Pre-Flight Checks</strong></summary>

- **DirectOutput (DOF) Diagnostics:** Automatically locates `DirectOutput`, checks whether a `directoutputconfig` subfolder exists (required by VPX 10.9.0 RC2 `libdof` builds), parses `GlobalConfig_B2SServer.xml` to flag empty/broken `<IniFilesPath>` or `<CabinetConfigFilePattern>`, and prints both a non-breaking `mklink /J` junction command and the exact files (`GlobalConfig_B2SServer.xml`, `DOFLinx.ini`, etc.) that would need updating if you rename `Config`.
- **Legacy Display Reference:** Summarizes legacy `ScreenRes.txt` (including modern `B2SServer\ScreenRes.txt`) and `DmdDevice.ini [virtualdmd]` coordinates right inside the Post-Migration Checklist for easy F12 reference.

</details>

<details>
<summary><strong>5. Transfer Modes, Safety & Incremental Re-Scans</strong></summary>

- **Copy (default):** Safest — leaves your 10.8 install completely untouched.
- **Hardlink (`--hardlink`):** Near-zero extra disk space on the same Windows NTFS drive while still copying mutable files (`nvram`, `cfg`, `ini`, `VPReg.stg`, `.info`, `alias.txt`). Dry-run preview works everywhere; execution is enforced to same-drive Windows NTFS.
- **Move (`--move`):** Moves single-table files; shared files (ROMs, PuP-Packs, scripts, music) are always copied and left in 10.8 for safety (automatically downgrades to Copy if any table fails to scan).
- **Incremental Detection:** Fresh scans detect already-migrated tables (locking them against accidental re-runs) and partial tables (`in 10.9 (+N new)`), sorting new items to the top and counting only new bytes in `Est. New Space`.

</details>

<details>
<summary><strong>6. Staged Popper 10.9 Transition, Verification &amp; Reversible Retire-to-Staging</strong></summary>

Transition a large cabinet at your own pace in stages across sessions:

1. **Copy tables to VPX 10.9** (leaves 10.8 untouched).
2. **Add to Popper 10.9** (Web UI **Popper 10.9 &amp; Staged Retirement** panel or `--popper-add-109 --execute`): creates a `"Visual Pinball X 10.9"` emulator sharing your existing 10.8 `POPMedia`, clones `Games` metadata (clearing legacy `ALTEXE`, setting subfolder `GameFileName`), copies manual playlists, and adds a `"Visual Pinball X 10.9"` SQL playlist. Refuses to write while Popper is open and writes a timestamped `PUPDatabase.db.bak-*` backup first.
3. **Play &amp; Verify over multiple sessions:** The Web UI shows `Popper 10.9` and `Played 10.9 (N×)` badges and lets you mark migrated tables **✓ Verified** or **⚠ Needs Fix** with short notes (saved to `migration_state.json`, editable even over `--lan` while Popper is running).
4. **Retire Verified from 10.8** (Web UI button or `--retire-from-108 --execute`): verifies 10.9 files and Popper entries exist, recomputes shared assets against *remaining* 10.8 tables (never moving shared ROMs/PuP-Packs still needed in 10.8, and **never** deleting `POPMedia` or `VPReg.stg`), moves unique 10.8 files into `<VPX 10.8>/_retired_to_109/<timestamp>/`, merges 10.8 play stats into 10.9, and deletes the 10.8 Popper rows with a full JSON manifest.
5. **1-Click Restore:** Any retired table can be restored back to 10.8 (both files and Popper DB rows, rolling back merged stats) from the Web UI or via `--restore-retired "<Table>" --execute`.

</details>

<details>
<summary><strong>7. Manage 10.9 Mode <em>(🚧 Coming Soon — <code>v1.1.0</code> pre-release)</em></strong></summary>

Once tables are in VPX 10.9 — whether migrated earlier (even after retiring 10.8) or downloaded brand new directly into `10.9\Tables\` — the **Manage 10.9** tab operates directly on your 10.9 folder with zero 10.8 dependency, sharing the exact same ScoreView/B2S/PuP rules as Migrate:

- **Per-Table &amp; Batch FullDMD Switching:** Inline dropdowns let you set each table individually to **Animated Video** (`pup-video`), **Static PNG (`.nix`)**, or **Off**, apply a single table immediately, or queue mixed changes across multiple tables in one batch (using your Popper media / migrated `medias/` sources).
- **New 10.9 Tables &amp; B2S / PuP Maintenance:** Automatically detects 3-screen `.directb2s` tables and real PuP-Packs on newly added 10.9 tables, lets you apply/re-apply/remove `<DMD Target="ScoreView">` overlays (e.g., after downloading an updated `.directb2s`), and patches PuP-Packs for ScoreView/virtual Topper compatibility.
- **Media, Popper &amp; `VPinballX.ini` Health Check:** Refresh Popper media &amp; `.info`, register new 10.9 tables into your `"Visual Pinball X 10.9"` Popper emulator, and inspect/fix `%APPDATA%\VPinballX\10.9\VPinballX.ini` directly from the Manage tab.

</details>

---

## 📁 Before & After Folder Layout

<details>
<summary><strong>Expand Before (Legacy 10.8) vs After (VPX 10.9 Per-Table) Tree</strong></summary>

### Before: Legacy VPX ≤ 10.8 Global Layout
```text
C:\
├── Visual Pinball\
│   ├── Tables\
│   │   ├── Attack from Mars (Bally 1995).vpx
│   │   ├── Attack from Mars (Bally 1995).BG          <-- parked backglass (PuP active)
│   │   ├── Wizard of OZ (Original 2015).vpx
│   │   └── WoZ.UltraDMD\                             <-- UltraDMD assets
│   ├── POV\Attack from Mars (Bally 1995).pov
│   ├── User\VPReg.stg                                <-- one shared registry for all tables
│   └── VPinMAME\
│       ├── roms\afm_113b.zip + afm_113.zip           <-- clone + split-set parent
│       ├── nvram\afm_113b.nv
│       ├── cfg\afm_113b.cfg
│       ├── altsound\afm_113b\
│       └── altcolor\afm_113b\pin2dmd.{pal,vni}
└── PinUPSystem\
    ├── PUPDatabase.db
    ├── PUPVideos\afm_113b\
    └── POPMedia\Visual Pinball X\{BackGlass,PlayField,Wheel,DMD}\...
```

### After: VPX 10.9 Per-Table Folders
```text
C:\VisualPinball109\
├── migration_report.csv
├── migration_report.html                             <-- searchable, filterable offline report
└── Tables\
    ├── Attack from Mars (Bally 1995)\
    │   ├── Attack from Mars (Bally 1995).vpx
    │   ├── Attack from Mars (Bally 1995).directb2s   <-- restored from .BG
    │   ├── Attack from Mars (Bally 1995).pov
    │   ├── Attack from Mars (Bally 1995).info        <-- generated from Popper metadata/stats
    │   ├── Attack from Mars (Bally 1995).nix         <-- optional static FullDMD layout (in nix mode)
    │   ├── pinmame\{roms,nvram,cfg}\...              <-- active + parent ROMs + saves
    │   ├── altsound\afm_113b\
    │   ├── vni\afm_113b\afm_113b.{pal,vni}           <-- renamed from pin2dmd.*
    │   ├── pupvideos\afm_113b\
    │   ├── medias\(Backglass|Playfield|Wheel|DMD|ScoreView) ...
    │   └── user\VPReg.stg                            <-- isolated per-table registry
    └── Wizard of OZ (Original 2015)\
        ├── Wizard of OZ (Original 2015).vpx
        ├── WoZ.UltraDMD\
        └── user\VPReg.stg                            <-- split with only WoZ high scores
```

</details>

---

## 🛠️ Other Ways to Run (CLI, Subsets & Offline Backups)

<details>
<summary><strong>Config File (<code>--init</code>), Subset Testing (<code>--only</code>) & Transfer Modes</strong></summary>

```bash
# 1. Auto-discover paths and generate migrate_vpx109.ini
python migrate_vpx109.py --init

# 2. Preview everything safely (writes CSV + HTML report)
python migrate_vpx109.py --dry-run

# 3. Test 1–2 representative tables first (share detection still scans the full cabinet)
python migrate_vpx109.py --execute \
  --only "Attack from Mars (Bally 1995)" \
  --only "Wizard of OZ (Original 2015)"

# 4. Run full migration (choose one transfer mode)
python migrate_vpx109.py --execute             # Copy (safest; leaves 10.8 untouched)
python migrate_vpx109.py --execute --hardlink  # Hardlink on same NTFS drive
python migrate_vpx109.py --execute --move      # Move unique files; keep shared files in 10.8

# Optional: include DMD overrides + static PNG .nix FullDMD layouts
python migrate_vpx109.py --execute --migrate-dmd-positions --fulldmd-mode nix
```

</details>

<details>
<summary><strong>Migrating Offline from a Backup Drive (Windows / macOS / Linux)</strong></summary>

You can stage an entire VPX 10.9 `Tables` folder offline from a full cabinet backup and copy it onto your cabinet later. Windows paths inside `PUPDatabase.db`, `PinUpPlayer.ini`, `DmdDevice.ini`, and `DirectOutput` are remapped automatically under `--scan-root`:

```bash
python3 migrate_vpx109.py --init \
  --scan-root "/Volumes/Backup Plus/Pinball Backup" \
  --dest-tables "/Volumes/Backup Plus/VisualPinball109/Tables"

python3 migrate_vpx109.py --dry-run
python3 migrate_vpx109.py --execute
```

Then copy `VisualPinball109\Tables` onto your cabinet PC (on macOS, you can strip Finder metadata first: `find /path/to/Tables -name .DS_Store -delete`).

</details>

---

## 📋 CLI Reference

<details>
<summary><strong>Show All Common CLI Flags</strong></summary>

| Flag | Description |
| --- | --- |
| `--web` / `--lan` | Launch the Web UI locally (`127.0.0.1`) or over LAN (6-digit PIN protected). |
| `--host IP` / `--port N` / `--pin CODE` / `--no-browser` | Customize Web UI bind address, port (default `8090` with `--lan`), PIN, or auto-open behavior. |
| `--init [FILE]` | Auto-discover cabinet paths and write an editable `migrate_vpx109.ini`. |
| `--scan-root DIR` | Scan a specific backup folder or drive root during `--init`, `--interactive`, or `--web`. |
| `--config FILE` / `--no-config` | Load a specific INI file or ignore `./migrate_vpx109.ini`. |
| `--interactive` | Launch the guided terminal wizard. |
| `--dry-run` / `--execute` | Preview only (default) vs apply transfers. |
| `--hardlink` / `--move` | Hardlink immutable files on the same NTFS volume, or move single-table files (shared files stay copied). |
| `--only "Table Name"` | Apply to specific table(s) (repeatable; exact stem without `.vpx`). |
| `--migrate-dmd-positions` | Convert `VPinMAME/DmdDevice.ini` overrides into per-table `[ScoreView]` `.ini` settings (and set `Priority.B2S = 40` on self-contained 3-screen B2S tables). |
| `--force-dmd-ini` | Re-runs only (leave off on first migration): re-merge `[ScoreView]`/`[Plugin.B2S]`/`[Plugin.PinMAME]` into already-migrated 10.9 `<TableName>.ini` files (preserving POV/audio/other 10.9 settings), refresh `.nix`/B2S overlays/FullDMD PuP-Packs, and remove generated FullDMD PuP-Packs if switched to Static/Off. |
| `--fulldmd-mode MODE` / `--generate-nix` | FullDMD background mode: `pup-video` (native looping `.mp4` Screen 5 PuP-Pack + `displays.pup` with `.nix` fallback), `nix` (static PNG `.nix`), or `none`. `--generate-nix` is an alias for `nix`. |
| `--vpx109-ini FILE` / `--fix-vpx109-ini` | Inspect a specific `VPinballX.ini` (auto-detected on Windows) and apply recommended Tier 1 fixes with a timestamped `.bak-*` backup. |
| `--dmd-origin X,Y` | Optional DMD monitor origin override (e.g. `6400,0`) when scanning off-cabinet without `PinUpPlayer.ini`. |
| `--no-media` / `--media-only` / `--update-media` / `--skip-menu-media` | Skip copying Popper media, sync media later into existing 10.9 folders, replace existing `medias/` files &amp; refresh `.info`, or skip Popper's `Menu` folder. |
| `--popper-add-109` / `--popper-emu-name NAME` / `--no-popper-playlists` / `--popper-keep-displays` | Opt-in: create/update a VPX 10.9 emulator in `PUPDatabase.db` sharing `POPMedia` (clearing `KeepDisplays` on 10.9 by default unless `--popper-keep-displays` is passed) and import migrated 10.9 tables (Popper closed + automatic SQLite backup; respects `--dry-run`/`--execute`). |
| `--retire-from-108` / `--retire-staging DIR` / `--no-merge-stats` / `--no-retire-popper` / `--no-retire-pupvideos` | Move verified 10.8 tables &amp; unshared resources (including unshared `PUPVideos` folders already copied to 10.9, unless `--no-retire-pupvideos` is passed) to `_retired_to_109/<timestamp>/` and remove 10.8 Popper rows (merging play stats into 10.9; uses `--only` or `Verified` tables in `migration_state.json`). |
| `--list-retired` / `--restore-retired TABLE` | List staged retirement batches or restore a retired table's 10.8 files and Popper DB rows (pass `--execute` to apply). |
| `--b2s-overlays {reapply,remove}` | Re-apply (after downloading a new `.directb2s`) or cleanly remove migrator-embedded ScoreView `<DMD>` overlays in `--dest-tables` using `<TableName>.b2s-overlay.json` sidecars (pass `--execute` to apply). |
| `--switch-fulldmd {pup-video,nix,none}` | *(v1.1.0 pre-release)* Directly update FullDMD / ScoreView / 3-screen B2S setup on migrated or new tables inside `--dest-tables` without needing 10.8 sources (pass `--execute` to apply). |
| `--pac-key HEX32` / `--convert-pac` / `--remove-converted-pac` | *(v1.1.0 pre-release)* Optional user-supplied 32-hex-char `vni.key` (or `VNI_KEY` env / `DmdDevice.ini`) to decrypt encrypted `.pac` colorizations into `.pal` + `.vni` via standalone `tools/pac_convert.py` (during Migrate, or directly in `--dest-tables` with `--convert-pac --execute`; never stored in reports or state). |
| `--recursive` / `--include-ignored` | Scan subfolders under Tables, or also include tables on Popper's `IgnoreFileScan` list (`--include-tests` kept as a compatibility alias). |
| `--empty-vpreg` / `--no-split-parents` | Write empty `user/VPReg.stg` files, or skip split-set parent ROM zips. |
| `--parked-b2s MODE` | Restore parked backglasses: `auto` (XML-sniff, default), `none`, or comma-separated suffixes. |
| `--no-html` / `--self-test` / `--version` | Skip HTML report, run built-in tests, or print version. |

Run `python migrate_vpx109.py --help` for the full list of `--source-*` path overrides.

</details>

---

## ✅ After Migrating

By default, this tool is read-only toward `PUPDatabase.db`, DirectOutput, and your 10.8 install so you can transition gradually (with opt-in Popper 10.9 import & reversible Retire-to-Staging built in):

1. **Verify `VPinballX.ini`, `AlphaDMD` & Renderer Priorities (Windowed ScoreView):** Use the migrator's built-in **`VPinballX.ini` Health Check** (or open **F12 → Display Settings** in VPX 10.9 while a B2S table is running and **Save globally**) to keep ScoreView in **Windowed** mode, enable `[Plugin.AlphaDMD] Enable = 1` (for pre-1991 alphanumeric displays), and set global **Renderer priorities**:
   - **ScoreView:** `Nixie = 30` · `B2S = 20` · `PUP = 10` · `Frontend = 0` *(3-screen B2S tables get per-table `Priority.B2S = 40`; PuP-Pack / animated FullDMD ScoreView tables get `Priority.PUP = 40`)*
   - **Backglass:** `PUP = 30` · `B2S = 20` · `Nixie = 10` · `Frontend = 0` *(prevents static Frontend images from covering live animated `.directb2s` / PUP backglasses)*
   - **Topper:** `PUP = 20` · `Nixie = 10` · `Frontend = 0`
2. **Check DirectOutput (DOF):** Point VPX 10.9's **DOF Folder (`DOFPath`)** at `C:\DirectOutput` and review any DOF Pre-Flight warnings in your migration report (`directoutputconfig` junction & `<IniFilesPath>`).
3. **Add VPX 10.9 to PinUP Popper & Transition Gradually:**
   - **Popper Emulator & Staged Retirement:** Use opt-in **Add Migrated to Popper 10.9…** (`--popper-add-109`) to create/update a `"Visual Pinball X 10.9"` emulator sharing `POPMedia\Visual Pinball X`, clear `KeepDisplays` on 10.9, clone playlists + `GamesExtra`, and add a 10.9 SQL playlist (with an automatic `PUPDatabase.db` backup), then stage verified 10.8 copies into `_retired_to_109/` (with 1-click Restore and stats/`HighScores` merge) via **Retire Verified from 10.8…** (`--retire-from-108`) — or configure your 10.9 emulator manually launching `VPinballX_BGFX64.exe -play "[GAMEFULLNAME]"` with subfolder scanning enabled.
   - **FullDMD Backgrounds:** Leave Popper's `KeepDisplays` cleared on your VPX 10.9 emulator (the default in **Add Migrated to Popper 10.9**) so VPX 10.9 drives ScoreView natively — either via **Animated Video FullDMD PuP-Packs** (`--fulldmd-mode pup-video`) or **Static PNG `.nix`** (`--fulldmd-mode nix`), with no extra launch flags or profile `.ini` files needed. *(If you still prefer Popper's `KeepDisplays` behind a 4:1 cutout, see [docs/dual-mode-popper-keepdisplays.md](docs/dual-mode-popper-keepdisplays.md).)*

---

## 📚 Technical Docs & Design Notes

- **[VPX 10.9 Developer Guide & Technical Discoveries](docs/vpx109-platform-guide.md):** Standalone, tool-agnostic reference for VPin tool developers and cabinet builders — covers VPX 10.9's single-renderer rule, global display priorities, 3-screen `.directb2s` `<Displays>` XML overlays, minimal FullDMD PuP-Packs + `displays.pup`, Nixie `.nix` parser quirks, real PuP-Pack ScoreView & 3-screen virtual Topper patching, legacy `DmdDevice.ini`/`B2STableSettings.xml` mapping, `AlphaDMD`, and DOF.
- **[Tool Architecture & Maintainer Guide](docs/tool-architecture.md):** Internal architecture of `vpx109-migrator` — acyclic module graph, shared `scoreview.py` engine across Migrate & Manage 10.9, safety invariants, LAN security, testing, Windows portable packaging, and the release documentation checklist.
- **[Dual-Mode Popper `KeepDisplays` Reference](docs/dual-mode-popper-keepdisplays.md):** Archived advanced guide for `VPinballX_Popper.ini` + `ProfileName = _Popper` + dual-aspect `.nix` (and why clearing `KeepDisplays` on 10.9 is recommended instead).
- **[Standalone Helper Scripts](scripts/README.md):** Optional VPX 10.9 Popper Launch/HiScore scripts and `sync_hiscores.py`.
