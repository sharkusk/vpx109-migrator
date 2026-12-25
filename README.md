![VPX 10.9 Cabinet Migrator](docs/github-social-preview.jpg)

# VPX 10.9 Cabinet Migrator

Migrate a legacy **Visual Pinball X (≤ 10.8) + PinUP Popper** cabinet into **VPX 10.9's per-table folder layout** — and manage VPX 10.9 tables directly *(Manage mode coming in `v1.1.0`)* — via a browser UI or CLI, with no external dependencies.

[Two Modes](#-two-modes) · [Quick Start](#-quick-start) · [New in v1.0.8](#-new-in-v108) · [Video Demo](#-video-demo) · [Features](#-features) · [CLI Options](#-cli-reference) · [After Migrating](#-after-migrating) · [Technical Docs](#-technical-docs)

---

## 🧭 Two Modes

| Mode | Status | Use It To |
| --- | --- | --- |
| **Migrate (`10.8 → 10.9`)** | **Available (`v1.0.8`)** | Build per-table VPX 10.9 folders from an existing VPX ≤ 10.8 cabinet, check `VPinballX.ini` &amp; DOF, import into Popper 10.9, and retire verified 10.8 tables in stages. |
| **Manage 10.9** | **🚧 Coming Soon** *([`v1.1.0` pre-release](https://github.com/sharkusk/vpx109-migrator/releases))* | Manage `10.9\Tables\` directly with no 10.8 install required — switch FullDMD modes per table, set up newly added 10.9 tables, maintain 3-screen B2S overlays &amp; PuP-Packs, convert `.pac` files, sync Popper media/`.info`, register tables in Popper, and check `VPinballX.ini`. |

---

## ⚡ Quick Start

> **Before you start:** Install **VPX 10.9 x64 (BGFX)** (`VPinballX_BGFX64.exe`) alongside 10.8 and launch it **once** on your cabinet so it creates `%APPDATA%\VPinballX\10.9\VPinballX.ini` with your display IDs (use `-PrefPath "<folder>"` for a custom settings folder; do not place an empty `VPinballX.ini` next to the exe).

### Windows (No Python Required)
1. Download a Windows portable ZIP from [Releases](https://github.com/sharkusk/vpx109-migrator/releases):
   - **`vpx109-migrator-*-win64-portable.zip`** (~11 MB — uses Popper's `ffmpeg.exe` if present).
   - **`vpx109-migrator-*-win64-portable-ffmpeg.zip`** (includes `ffmpeg.exe` for `.mp4` → `.png` static FullDMD frame extraction).
2. Extract anywhere and double-click **`run_migrator_ui.bat`**.
3. Pick a mode:
   - **Migrate (`10.8 → 10.9`):** Click **Auto-Discover** → **Scan Cabinet** → review → **Migrate Selected Tables**.
   - **Manage 10.9 *(🚧 Coming Soon — `v1.1.0` pre-release)*:** Open the **Manage 10.9** tab → **Scan 10.9 Tables**.

### macOS / Linux / Existing Python 3.9+
```bash
python3 migrate_vpx109.py --web   # Local Web UI (http://127.0.0.1)
python3 migrate_vpx109.py --lan   # Remote LAN Web UI (6-digit PIN protected)
python3 migrate_vpx109.py         # Guided terminal wizard (or run_migrator.bat)
```

> **Safe by default:** Scanning is read-only, and your 10.8 install, `PUPDatabase.db`, and DirectOutput files are untouched unless you explicitly choose **Move**, **Add to Popper 10.9**, or **Retire Verified from 10.8** (DB edits require Popper closed and write a backup first).

---

## ✨ New in v1.0.8

- **Animated FullDMD Backgrounds, Virtual Toppers & PuP ScoreView (`--fulldmd-mode pup-video`):** Switch between **Animated Video**, **Static PNG (`.nix`)**, and **Off** for FullDMD backgrounds, with automatic ScoreView/virtual Topper setup for 3-screen PuP-Packs.
- **3-Screen B2S ScoreView Overlays (`--b2s-overlays reapply|remove`):** Automatically configures active 3-screen `.directb2s` tables to show the DMD over the speaker panel, with one-click re-apply (after downloading a new `.directb2s`) or removal.
- **Popper 10.9 Import, Staged Retirement & Asset Previews:** Add migrated tables to a new `"Visual Pinball X 10.9"` Popper emulator, track `Verified` / `Needs Fix` notes across sessions, expand every planned file before running, and retire verified 10.8 tables into `_retired_to_109/` with 1-click Restore.
- **Media & `.info` Refresh (`Sync Media & .info` / `--update-media`):** Update changed Popper media and refresh `<TableName>.info` metadata and play stats in existing 10.9 folders.
- **Sibling Sidecar Folders & `--include-ignored`:** Migrates `.UltraDMD`, `.Flex`, and resource folders sitting next to `.vpx` files, and lists any unclaimed folders for review.
- **`VPinballX.ini` Health Check & Windows Portable ZIPs:** Checks and fixes global VPX 10.9 display priorities, Windowed ScoreView, `AlphaDMD`, `DOFPath`, and Frontend folder; available as no-install Windows portable ZIPs.

### 🚧 Coming Soon *(testing in [`v1.1.0` pre-release](https://github.com/sharkusk/vpx109-migrator/releases))*

- **`Manage 10.9` Tab & `--switch-fulldmd` CLI:** Manage `10.9\Tables\` directly without 10.8 — switch FullDMD modes per table or in batches, set up brand-new 10.9 tables (3-screen B2S overlays, PuP-Pack patching, FullDMD), re-apply/remove B2S overlays, sync Popper media/`.info`, register tables in Popper 10.9, and run the `VPinballX.ini` Health Check.
- **Encrypted `.pac` Conversion (`--pac-key` / `--convert-pac`):** Supply your own 32-char hex `vni.key` (in the Web UI, `--pac-key`, `VNI_KEY`, `vni.key` / `pac2vni.ini`, or `DmdDevice.ini`) to convert encrypted `.pac` colorizations into `.pal` + `.vni` during migration or in `Manage 10.9`.
- **Scan-Time Windows Path-Length Check:** Flags destination paths at or over Windows' 260-character limit during Migrate and Manage 10.9 scans before copying starts.
- **Web UI Info Buttons (`i`):** Inline help dialogs across Step 2, Step 3, and `Manage 10.9` explaining each option.

---

## 🎬 Video Demo

[![VPX 10.8 to 10.9 Cabinet Migrator Demo Video](docs/video-thumbnail.jpg)](https://www.youtube.com/watch?v=UATYtVv6d40)

<details>
<summary><strong>Screenshots (Offline HTML Report)</strong></summary>

Every scan and migration writes a searchable, filterable `migration_report.html` alongside `migration_report.csv`:

![VPX 10.9 Migration Report Overview](docs/report-overview.png)

Expanding a table lists every planned or completed file transfer (`COPY`, `LINK`, `MOVE`, `CREATE`, `UPDATE`, `EXTRACT`):

![Expanded Per-Table Transfer Details](docs/report-details.jpg)

</details>

---

## 🧩 Features

- **Two Modes: Migrate (`10.8 → 10.9`) &amp; Manage 10.9 *(🚧 Coming Soon in `v1.1.0`)***
- **Local Web UI, Remote LAN Control & Terminal Wizard**
- **ROMs, Aliases, Colorizations, PuP-Packs, UltraDMD/FlexDMD & `VPReg.stg` Splitting**
- **DMD Overrides, 3-Screen B2S Overlays & FullDMD Backgrounds (Video or Static PNG)**
- **Global `VPinballX.ini` & DirectOutput (DOF) Pre-Flight Checks**
- **Copy, Same-Drive NTFS Hardlink, Move & Staged Retirement**

<details>
<summary><strong>1. Web UI, Remote LAN & Auto-Discovery</strong></summary>

- **Web UI (`--web` / `run_migrator_ui.bat`):** 3-step workflow (Paths → Scan Options → Review & Migrate) with instant Copy / Hardlink / Move switching, live progress, per-table selection, and an interactive Post-Migration Checklist.
- **Remote LAN (`--lan`):** Control your cabinet from a laptop or tablet on your Wi-Fi (6-digit console PIN protected) with a built-in folder browser.
- **Auto-Discovery (`--init`):** Locates your Visual Pinball, VPinMAME, and PinUP Popper folders automatically (on Windows or from a backup drive via `--scan-root`) and saves an editable `migrate_vpx109.ini` supporting `[exclude]`, `[rom_overrides]`, and `[pup_overrides]`.

</details>

<details>
<summary><strong>2. ROMs, Saves, Colorizations, Media & Assets</strong></summary>

- **ROMs, Split-Set Parents & Aliases:** Copies active, alternate, and required parent ROMs, generates per-table `pinmame/alias.txt`, and migrates `nvram/`, `cfg/`, and `samples/`.
- **Per-Table `VPReg.stg`:** Splits each table's high scores from 10.8's shared `User\VPReg.stg` into its own `user\VPReg.stg` (or writes an empty registry with `--empty-vpreg`).
- **Colorizations, AltSound, PuP-Packs, Music & DMDs:** Organizes `altcolor/` into `serum/` and `vni/` (renaming `pin2dmd.*` to match the ROM), migrates AltSound, PuP-Packs, `Music/` folders, UltraDMD/FlexDMD and sidecar folders, non-core `.vbs` scripts, `.pov`/`.ini`, and restores parked backglasses (`.BG`, `.directb2s.bak`, etc.).
- **Popper Media & `.info`:** Copies per-table artwork into `medias/` and creates `<TableName>.info` with Popper metadata, `VPSId`, and play stats. Re-run **Sync Media & `.info`** (`--media-only` / `--update-media`) anytime to refresh changes.
- **Action Needed vs Info Notes:** Separates items requiring attention (unconverted `.pac`, `VPinSPA.Controller`, missing ROMs, long paths) from informational notes.

</details>

<details>
<summary><strong>3. DMD Overrides, 3-Screen B2S &amp; FullDMD Backgrounds</strong></summary>

- **Per-Table Display & Plugin `.ini` Files (`--migrate-dmd-positions`):** Migrates `DmdDevice.ini` positions/disabled DMDs into `[ScoreView]`, `B2STableSettings.xml` overrides into `[Plugin.B2S]`, and VPinMAME `Cheat` flags into `[Plugin.PinMAME]` inside each table's `<TableName>.ini`.
- **Re-Run Updates (`--force-dmd-ini`):** Leave off on your first migration. Enable on a re-run to refresh `[ScoreView]`/`[Plugin.B2S]`/`[Plugin.PinMAME]` and FullDMD files in already-migrated 10.9 folders while keeping your POV, lighting, physics, and audio settings intact.
- **3-Screen B2S Overlays (`--b2s-overlays reapply|remove`):** Preserves self-contained 3-screen B2S tables and embeds ScoreView `<DMD>` overlays on full-frame speaker-panel B2S tables, with reversible re-apply/remove support if you download an updated `.directb2s`.
- **FullDMD Backgrounds (`--fulldmd-mode pup-video|nix|none`):** Choose looping **Animated Video** (default, with automatic static fallback where needed), **Static PNG (`.nix`)**, or **Off**.

</details>

<details>
<summary><strong>4. `VPinballX.ini` &amp; DirectOutput (DOF) Health Checks</strong></summary>

- **`VPinballX.ini` Health Check (`--fix-vpx109-ini`):** Checks global VPX 10.9 display priorities, Windowed ScoreView, `AlphaDMD`, `DOFPath`, and Frontend folder, applying selected fixes with a timestamped backup.
- **DOF & Legacy Display Summary:** Flags missing `directoutputconfig` (required by VPX 10.9.0 RC2 `libdof`) or broken `GlobalConfig_B2SServer.xml` paths with ready-to-run fix commands, and lists legacy `ScreenRes.txt` / `DmdDevice.ini` coordinates for reference.

</details>

<details>
<summary><strong>5. Transfer Modes &amp; Incremental Re-Scans</strong></summary>

- **Copy (default):** Leaves your 10.8 install untouched.
- **Hardlink (`--hardlink`):** Near-zero extra disk space on the same Windows NTFS drive while still copying mutable saves/configs.
- **Move (`--move`):** Moves single-table files; shared assets stay copied in 10.8 for safety.
- **Incremental Scans:** Detects already-migrated and partial tables (`in 10.9 (+N new)`) and counts only new files in space estimates.

</details>

<details>
<summary><strong>6. Popper 10.9 Import &amp; Staged Retirement</strong></summary>

1. **Migrate tables to VPX 10.9** (10.8 stays working).
2. **Add to Popper 10.9 (`--popper-add-109 --execute`):** Creates/updates a `"Visual Pinball X 10.9"` emulator sharing `POPMedia`, clears `KeepDisplays` on 10.9, clones playlists and `GamesExtra`, and creates a 10.9 playlist.
3. **Verify in Stages:** Play tables in Popper and mark them **✓ Verified** or **⚠ Needs Fix** with notes in the Web UI.
4. **Retire Verified from 10.8 (`--retire-from-108 --execute`):** Moves unshared 10.8 files (and optionally unshared `PUPVideos` folders already copied to 10.9) into `_retired_to_109/<timestamp>/`, merges play stats and `HighScores` into 10.9, and removes the old 10.8 Popper rows.
5. **1-Click Restore (`--restore-retired "<Table>" --execute`):** Restores any retired table's files and Popper rows back to 10.8.

</details>

<details>
<summary><strong>7. Manage 10.9 Mode <em>(🚧 Coming Soon — <code>v1.1.0</code> pre-release)</em></strong></summary>

Manage tables directly inside `10.9\Tables\` — whether migrated earlier or added brand new to 10.9:

- **Per-Table &amp; Batch FullDMD Switching:** Change individual tables or batches between **Animated Video**, **Static PNG (`.nix`)**, and **Off**, or adjust per-table ScoreView DMD positions (`.nix`, 3-screen `.directb2s`, `displays.pup`) using presets detected from your cabinet.
- **New Tables, B2S, PuP &amp; `.pac` Maintenance:** Apply/re-apply/remove 3-screen B2S overlays, patch real PuP-Packs, and convert encrypted `.pac` colorizations.
- **Media, Popper &amp; `VPinballX.ini`:** Sync Popper media/`.info`, register new 10.9 tables in Popper, and run the `VPinballX.ini` Health Check.

</details>

---

## 📁 Before & After Folder Layout

<details>
<summary><strong>Expand Before (Legacy 10.8) vs After (VPX 10.9 Per-Table) Tree</strong></summary>

### Before: Legacy VPX ≤ 10.8
```text
C:\
├── Visual Pinball\
│   ├── Tables\
│   │   ├── Attack from Mars (Bally 1995).vpx
│   │   ├── Attack from Mars (Bally 1995).BG          <-- parked backglass
│   │   ├── Wizard of OZ (Original 2015).vpx
│   │   └── WoZ.UltraDMD\
│   ├── POV\Attack from Mars (Bally 1995).pov
│   ├── User\VPReg.stg                                <-- shared registry
│   └── VPinMAME\
│       ├── roms\afm_113b.zip + afm_113.zip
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
├── migration_report.html
└── Tables\
    ├── Attack from Mars (Bally 1995)\
    │   ├── Attack from Mars (Bally 1995).vpx
    │   ├── Attack from Mars (Bally 1995).directb2s   <-- restored from .BG
    │   ├── Attack from Mars (Bally 1995).pov
    │   ├── Attack from Mars (Bally 1995).info
    │   ├── Attack from Mars (Bally 1995).nix         <-- optional (nix mode)
    │   ├── pinmame\{roms,nvram,cfg}\...
    │   ├── altsound\afm_113b\
    │   ├── vni\afm_113b\afm_113b.{pal,vni}
    │   ├── pupvideos\afm_113b\
    │   ├── medias\(Backglass|Playfield|Wheel|DMD|ScoreView) ...
    │   └── user\VPReg.stg                            <-- isolated per-table registry
    └── Wizard of OZ (Original 2015)\
        ├── Wizard of OZ (Original 2015).vpx
        ├── WoZ.UltraDMD\
        └── user\VPReg.stg
```

</details>

---

## 🛠️ CLI &amp; Offline Backup Examples

<details>
<summary><strong>CLI Workflow, Subsets (<code>--only</code>) &amp; Offline Backups</strong></summary>

```bash
# Auto-discover paths and generate migrate_vpx109.ini
python migrate_vpx109.py --init

# Preview safely (writes CSV + HTML report)
python migrate_vpx109.py --dry-run

# Test specific tables first
python migrate_vpx109.py --execute \
  --only "Attack from Mars (Bally 1995)" \
  --only "Wizard of OZ (Original 2015)"

# Run full migration
python migrate_vpx109.py --execute             # Copy (default)
python migrate_vpx109.py --execute --hardlink  # Hardlink on same NTFS drive
python migrate_vpx109.py --execute --move      # Move unshared files

# Stage offline from a cabinet backup drive (Windows / macOS / Linux)
python3 migrate_vpx109.py --init \
  --scan-root "/Volumes/Backup Plus/Pinball Backup" \
  --dest-tables "/Volumes/Backup Plus/VisualPinball109/Tables"
python3 migrate_vpx109.py --execute
```

</details>

---

## 📋 CLI Reference

<details>
<summary><strong>Show Common CLI Flags</strong></summary>

| Flag | Description |
| --- | --- |
| `--web` / `--lan` | Launch the Web UI locally (`127.0.0.1`) or over LAN (PIN protected). |
| `--host IP` / `--port N` / `--pin CODE` / `--no-browser` | Customize Web UI bind address, port (`8090` with `--lan`), PIN, or browser launch. |
| `--init [FILE]` | Auto-discover cabinet paths and write `migrate_vpx109.ini`. |
| `--scan-root DIR` | Scan a backup folder or drive root during `--init`, `--interactive`, or `--web`. |
| `--config FILE` / `--no-config` | Load a specific INI file or ignore `./migrate_vpx109.ini`. |
| `--interactive` | Launch the guided terminal wizard. |
| `--dry-run` / `--execute` | Preview only (default) vs apply changes. |
| `--hardlink` / `--move` | Hardlink immutable files on the same NTFS drive, or move unshared files. |
| `--only "Table Name"` | Limit execution to specific table(s) (repeatable; stem without `.vpx`). |
| `--migrate-dmd-positions` | Migrate `DmdDevice.ini` overrides into per-table `[ScoreView]` `.ini` settings. |
| `--force-dmd-ini` | Re-runs only: refresh `[ScoreView]`/`[Plugin.B2S]`/`[Plugin.PinMAME]` and FullDMD files in existing 10.9 folders. |
| `--fulldmd-mode {pup-video,nix,none}` / `--generate-nix` | Choose FullDMD background mode (`--generate-nix` is an alias for `nix`). |
| `--vpx109-ini FILE` / `--fix-vpx109-ini` | Inspect a `VPinballX.ini` and apply recommended fixes (writes a backup first). |
| `--dmd-origin X,Y` | Override DMD monitor origin (e.g. `6400,0`) when scanning off-cabinet. |
| `--no-media` / `--media-only` / `--update-media` / `--skip-menu-media` | Skip Popper media, sync media/`.info` into existing 10.9 folders, replace changed media, or skip `Menu`. |
| `--popper-add-109` / `--popper-emu-name NAME` / `--no-popper-playlists` / `--popper-keep-displays` | Create/update the VPX 10.9 Popper emulator and import migrated tables. |
| `--retire-from-108` / `--retire-staging DIR` / `--no-merge-stats` / `--no-retire-popper` / `--no-retire-pupvideos` | Stage verified 10.8 tables into `_retired_to_109/` and remove 10.8 Popper rows. |
| `--list-retired` / `--restore-retired TABLE` | List staged retirement batches or restore a retired table back to 10.8. |
| `--b2s-overlays {reapply,remove}` | Re-apply or remove 3-screen B2S ScoreView `<DMD>` overlays in `--dest-tables`. |
| `--switch-fulldmd {pup-video,nix,none}` | *(v1.1.0 pre-release)* Switch FullDMD / ScoreView setup directly in `--dest-tables`. |
| `--pac-key HEX32` / `--convert-pac` / `--remove-converted-pac` | *(v1.1.0 pre-release)* Convert encrypted `.pac` colorizations to `.pal` + `.vni` using your own 32-char hex `vni.key` (also auto-reads `vni.key`, `pac2vni.ini`, `VNI_KEY`, or `DmdDevice.ini`). |
| `--recursive` / `--include-ignored` | Scan subfolders under Tables, or include tables from Popper's `IgnoreFileScan` list (`--include-tests` alias kept). |
| `--empty-vpreg` / `--no-split-parents` | Write empty `user/VPReg.stg` files, or skip split-set parent ROMs. |
| `--parked-b2s MODE` | Restore parked backglasses (`auto`, `none`, or comma-separated suffixes). |
| `--no-html` / `--self-test` / `--version` | Skip HTML report, run built-in tests, or print version. |

Run `python migrate_vpx109.py --help` for the full list of `--source-*` path overrides.

</details>

---

## ✅ After Migrating

1. **Run the `VPinballX.ini` Health Check** (or set globally via **F12 → Display Settings** in VPX 10.9): keep ScoreView in **Windowed** mode, enable `AlphaDMD`, and set global renderer priorities:
   - **ScoreView:** `Nixie = 30` · `B2S = 20` · `PUP = 10` · `Frontend = 0`
   - **Backglass:** `PUP = 30` · `B2S = 20` · `Nixie = 10` · `Frontend = 0`
   - **Topper:** `PUP = 20` · `Nixie = 10` · `Frontend = 0`
2. **Check DirectOutput (DOF):** Set `DOFPath` to `C:\DirectOutput` and review any DOF warnings in your report.
3. **Add to PinUP Popper &amp; Retire Gradually:** Use **Add Migrated to Popper 10.9…** (`--popper-add-109`) with `KeepDisplays` cleared on 10.9 so VPX drives ScoreView directly, test tables in Popper, then stage verified 10.8 copies via **Retire Verified from 10.8…** (`--retire-from-108`).

---

## 📚 Technical Docs

For deep-dive details on **how** VPX 10.9 and this tool work under the hood:

- **[VPX 10.9 Developer Guide &amp; Technical Discoveries](docs/vpx109-platform-guide.md)** — How VPX 10.9.0 RC2 displays, 3-screen B2S overlays, FullDMD PuP-Packs, Nixie `.nix`, PuP ScoreView/Topper patching, `.pac`, and DOF work.
- **[Tool Architecture &amp; Maintainer Guide](docs/tool-architecture.md)** — Internal package structure, safety invariants, subprocess boundaries, testing, and release packaging.
- **[Dual-Mode Popper `KeepDisplays` Reference](docs/dual-mode-popper-keepdisplays.md)** — Archived guide for running Popper `KeepDisplays` underneath VPX 10.9 via `ProfileName = _Popper`.
- **[Standalone Helper Scripts](scripts/README.md)** — Optional VPX 10.9 Popper Launch/HiScore scripts and `sync_hiscores.py`.
