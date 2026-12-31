![VPX 10.9 Cabinet Migrator](docs/github-social-preview.jpg)

# VPX 10.9 Cabinet Migrator

Migrate a legacy **Visual Pinball X (≤ 10.8) + PinUP Popper** cabinet into **VPX 10.9's per-table folder layout** — via a browser UI or CLI, with no external dependencies *(tested against **Visual Pinball X 10.9.0 Release Candidate 4 (RC4, Windows x64 BGFX, commit `60138bc76`)**)*.

[Quick Start](#-quick-start) · [New in v1.4.1](#-new-in-v141) · [Video Demo](#-video-demo) · [Features](#-features) · [CLI Reference](#-cli-reference) · [After Migrating](#-after-migrating) · [Technical Docs](#-technical-docs)

---

## ⚡ Quick Start

> **Before you start:** Install **VPX 10.9 x64 (BGFX)** (`VPinballX_BGFX64.exe`) alongside 10.8 and launch it **once** on your cabinet so it creates `%APPDATA%\VPinballX\10.9\VPinballX.ini` with your display IDs (use `-PrefPath "<folder>"` for a custom settings folder; do not place an empty `VPinballX.ini` next to the exe).

### Windows (No Python Required)
1. Download a Windows portable ZIP from [Releases](https://github.com/sharkusk/vpx109-migrator/releases):
   - **`vpx109-migrator-*-win64-portable-ffmpeg.zip`** *(Recommended)* — Self-contained Python + FFmpeg + 7-Zip + Popper AltMode launch script.
   - **`vpx109-migrator-*-win64-portable.zip`** (~13 MB — Python + 7-Zip + Popper AltMode script; uses Popper's `ffmpeg.exe` if present).
2. Extract anywhere and double-click **`run_migrator_ui.bat`** (or **`run_migrator_lan.bat`** for PIN-protected remote access over your local network).
3. Configure your paths in **Settings** (or click **Auto-Discover**) → **Migrate**, **Manage 10.9**, or **Install / VPS**. Future updates are 1-click right inside the Web UI.

### macOS / Linux / Existing Python 3.9+
```bash
python3 migrate_vpx109.py --web   # Local Web UI (http://127.0.0.1)
python3 migrate_vpx109.py --lan   # Remote LAN Web UI (6-digit PIN protected)
python3 migrate_vpx109.py         # Guided terminal wizard (or run_migrator.bat)
```

> **Safe by default:** Scanning is read-only, and your 10.8 install, `PUPDatabase.db`, and DirectOutput files are untouched unless you explicitly choose **Move**, **Add to Popper 10.9**, or **Retire Verified from 10.8** (DB edits require Popper closed and write a backup first).

---

## ✨ New in v1.4.1

- **Exclude Popper `DMD` High-Score Clips from Media Sync:** Two-Way Media Sync no longer copies PinUP Popper's generated high-score videos from `POPMedia\DMD\` into VPX 10.9 `medias/(DMD)` (`POPMedia\Menu\` / `FullDMD\` continue syncing as `(ScoreView)`).

<details>
<summary><strong>Previous Release Highlights (v1.4.0)</strong></summary>

- **VPinPlay Media (`media.vpinplay.com`) Integration:** Built-in per-table media picker (**Manage 10.9 Inspector → VPinPlay Media…**) with image/video/audio previews, `Main`/`ALT`/`Animated`/`Installed` badges, and a local whole-library **Fill Missing from VPinPlay…** bulk tool (**Manage 10.9 → More ▾**, zero cabinet data uploaded, ETag/cursor cached, never overwrites custom user media). Includes a demo-safe hidden API key card in **Settings** (with live verification and clickable homepage links for both VPinPlay Media and DOF Config Tool) plus convert-once FFmpeg `.webp → .png` / `.webm → .apng|.mp4` mirroring & hardlinking into PinUP Popper `POPMedia` so Two-Way Media Sync stays cleanly `in_sync`.
- **Multi-GB VPMU ROM Zip Staging Fix:** Detects large VPMU/SPIKE 2 ROM zips (and `.img.gz`/`.img.xz` images) from the ZIP central directory so they stay intact instead of being extracted during **Install / VPS**, and hardens the Downloads watcher against Windows' pre-allocated multi-GB file copies.

</details>

<details>
<summary><strong>Previous Release Highlights (v1.3.5)</strong></summary>

- **PinUP Popper Media Manager Fix & 1-Click `GameName` Repair:** Keeps `Games.GameName` aligned with the `.vpx` filename stem (`Path(GameFileName).stem`) on both new installs and upgrades (matching Popper's Media Manager downloader so downloaded wheels/videos immediately appear), populates `MediaSearch`, `DateFileUpdated`, and initial `GamesStats` rows on new inserts, and carries over existing `POPMedia` files on upgrades (hardlinking when shared with 10.8, renaming when unshared, and never overwriting newer files). Includes **Manage 10.9 → Popper ▾ → Repair Popper GameNames…** to fix already-mismatched 10.9 rows in one click.
- **Install / VPS Workspace Polish:** Keeps the workspace header action buttons cleanly right-aligned without wrapping, and switches the session action button to a green **Done** button once an install or upgrade finishes.

</details>

<details>
<summary><strong>Previous Release Highlights (v1.3.4)</strong></summary>

- **Smarter Install / VPS Upgrades & Update Badges:** Staging a VPS release for an already-installed game now automatically targets your existing 10.9 table folder (even when named differently, e.g. `Star Wars LE`) in **Upgrade** mode with a 1-click **Install as New Copy Instead** toggle and multi-copy picker, and shows live **`Update vX.Y`** / **`Newer Alt`** badges directly on both the VPS catalog list and individual release cards.
- **Better Upgrade ROM Detection:** Upgrades now prioritize the `.vpx` script's actual ROM, check the existing table's `pinmame/roms` and local `pinmame/alias.txt` case-insensitively, and fall back to sibling 10.9 table folders before reporting a ROM missing.
- **Seamless LAN Auto-Update Sessions:** Auto-updating in LAN mode now preserves your remote browser session across the server restart so you stay logged in without re-entering the PIN.

</details>

<details>
<summary><strong>Previous Release Highlights (v1.3.3)</strong></summary>

- **Smarter DOF Updates, Pre-Download Prompt & Live Key Verification:** Reads your local `directoutputconfig*.ini` `[version]` revision, shows exact revision deltas (`+N versions ahead`, keyless version checks), prompts for confirmation before starting the slow ZIP download, summarizes which `[Config DOF]` tables (and installed 10.9 ROMs) changed after syncing, verifies newly entered DOF API keys before saving (surfacing errors if an on-disk key fails), and keeps **Settings** config-only while running updates from **Manage 10.9** or the topbar **⬆ DOF** pill.
- **Accurate Install / VPS `Installed` Badges:** Matches `Installed` strictly by linked `vps_id` (plus `Installed (N)` for multi-copy games and per-release `Installed` tags) so unrelated flavors sharing the same ROM (e.g., AC/DC variants) are no longer falsely marked installed.
- **Future-Proof Auto-Updater:** Automatically discovers new root launcher/doc files (like `run_migrator_lan.bat`) in future update ZIPs while strictly preserving user config, state, keys, and portable binaries.

</details>

<details>
<summary><strong>Previous Release Highlights (v1.3.2)</strong></summary>

- **LAN Mode Launcher (`run_migrator_lan.bat`) & Auto-Update Fix:** Double-click launcher for PIN-protected remote Web UI access over your local network (included in all release bundles and 1-click updates), plus instant reload to the PIN prompt after auto-updating from a remote browser.
- **VPS Game-Only Update Tracking Fallback:** Tables linked to a VPS game without a specific release match now check for newer VPX releases using their saved Installed Date — or the `.vpx` file date as a fallback — with calendar-day comparison and a clear baseline note in the Inspector.

</details>

<details>
<summary><strong>Previous Release Highlights (v1.3.1)</strong></summary>

- **DirectOutput (DOF) Config Tool Updater (`configtool.vpuniverse.com`):** Download and extract your cabinet's latest DOF config files right from **Settings** or **Manage 10.9** — auto-detects `VPinballX.ini` `DOFPath` / `directoutputconfig`, backs up existing `.ini`/`.xml` files to `_dof_backup/`, optionally syncs a sibling 10.8 `Config/` folder, checks for updates automatically at most once per day, and hides your saved API key from the UI once configured (safe for demos/screen shares).
- **Cleaner Manage 10.9 Layout & Button Alignment:** Reorganized Manage 10.9 into a dedicated Cabinet Actions bar (`Rescan ▾`, `Refresh VPS-DB`, `Popper ▾`, `Update DOF`, `Trash`), a non-colliding Search & Filter row, and selection-scoped actions (`Fix`, `Media Sync`, grouped `More ▾`, and checkbox-guarded `Delete`) right in the Table List header — plus centered DMD target pills under the ScoreView preview and fixed right-aligned action columns across release/table rows.

</details>

<details>
<summary><strong>Previous Release Highlights (v1.3.0)</strong></summary>

- **Install / VPS Tab & Update Tracker:** Browse the Virtual Pinball Spreadsheet catalog, track updates for your installed author builds (`Update`) and alternate rebuilds (`Newer Alt`), automatically highlight the best release using your table's author & version, auto-fill Installed Dates, and choose which metadata to import.
- **Guided Table Installer & Upgrader:** Drop `.zip`, `.7z`, `.rar`, or loose table files to install or upgrade tables in-place — with automatic VPU `.dif` patching, old `.vpx` archiving, a multi-variant backglass/table picker (plus automatic support for multi-backglass tables like *Galactic Tank Force*), `.nix` artwork preservation, color/variant ROM aliasing (including automatic PuP-Pack folder matching), and optional post-install archive/delete cleanup of downloads.
- **Two-Way Media Sync & Media Hardlinking:** Sync table artwork in either direction between PinUP Popper and VPX 10.9 with progress tracking, conflict filtering, optional CRC checks, and space-saving NTFS hardlinks for media only.
- **Full VPMU & B2SPro Support:** Automatic VPMU detection with ready-to-play ScoreView `.nix` layouts, plus full `.B2SPro` backglass overlay, `.ini` mirroring, and plugin version checks.
- **Day-to-Day 10.9 Table Management:** Launch tables directly with **▶ Play** (normal or **PuP Off**), **Rename** or bulk **Library Sort / Normalize** table folders (`"The X"` → `"X, The"`), edit **`.info` + Popper DB** metadata together, inspect all metadata sources in one modal, and **Delete** 10.9 tables safely to a reversible trash folder (protecting media still shared with 10.8).
- **Unified Settings Tab & 1-Click Auto-Updater:** Manage all paths and defaults in one **Settings** tab, and update right inside the Web UI (~680 KB download, automatic backup & restart, with opt-in Release Candidate updates).

</details>

<details>
<summary><strong>Previous Release Highlights (v1.2.0)</strong></summary>

- **Manage 10.9 Tab (Split-Pane Table Manager):** Manage `10.9\Tables\` directly with no 10.8 install required — scan existing or brand-new 10.9 tables, filter by status (`Attention`, `PuP`, `B2S`, `FullDMD`, `Global Default`, `No-DMD`, `.pac`), inspect live previews for every ScoreView mode (including read-only 3-screen B2S Native & Global Default previews), toggle **Show / Hide DMD on ScoreView**, and run 1-click or batch repairs.
- **Visual ScoreView DMD Position Editor & Auto-Detect Cutout:** Drag, resize, or click **Auto-Detect Cutout** directly over your table's live `.nix` artwork, 3-screen `.directb2s` speaker panel (with automatic ScoreView display-stretch aspect compensation), or PuP-Pack video frame — with `4:1` / `8:1` / `3:1` / `Free` aspect locks, saved custom cabinet presets, and preserved multi-target drafts across `PuP` / `B2S` / `.nix` tabs.
- **Dual-State ScoreView (`PuP ON` / `PuP OFF`) & AltMode Launch Script:** Configure both primary (`PuP ON`) and fallback (`PuP OFF` / Backglass mode) ScoreView renderers per table (`Priority.PUP = 40` with automatic B2S / `.nix` / Global Default fallback at `35`), paired with `scripts/vpx109_altmode_launch.bat` using VPX 10.9 RC4's `-TableIni` flag so Popper AltMode launches cleanly override both global and per-table `[Plugin.PUP]`.
- **Centralized Global Default Backgrounds (`[Plugin.Nixie] LayoutFolder`):** Configure shared **With-DMD** (`default-dmd.nix`) and **Without-DMD** (`default_nodmd.*`) fallback backgrounds once for tables without their own ScoreView artwork — without affecting VPX 10.9's Table Browser previews.
- **Smarter 3-Screen B2S & Classic Table Detection:** Automatically detects duplicate `<BackglassImage>`/`<DMDImage>` files (*Aerosmith*), non-full-frame 3-screen B2S panels (*El Dorado*), and PinMAME tables whose backglass already renders scores (*Firepower*) so redundant DMDs stay cleanly hidden.

</details>

<details>
<summary><strong>Previous Release Highlights (v1.1.0)</strong></summary>

- **Encrypted `.pac` Colorization Conversion (`--pac-key` / `vni.key`):** Supply your own 32-char hex `vni.key` to convert Pin2DMD `.pac` files into native `.pal` + `.vni` during migration.
- **Scan-Time Windows 260-Character Path Check:** Flags destination paths at or over Windows' 260-character limit before copying starts.
- **Built-In PinMAME Alias & Prefix Support:** Automatically writes `pinmame/alias.txt` (and stages aliased ROM zips) for built-in VPinMAME aliases (*Kingpin* `kpv106 → kpb105`) and underscore-prefix ROMs (`poto → poto_a32`).
- **Smarter PuP-Pack, Backglass & ScoreView Compatibility:** Auto-fixes hybrid `.directb2s` + empty/popup-only Backglass PuP-Packs (*Wizard of OZ*, *Megadeth*), empty-ScoreView PuP placeholders, remapped Screen 5 child screens (*Back to the Future*, *Addams Family*), and hybrid FlexDMD/PuP-DMD originals (*Thundercats*, *Goonies*, *Stranger Things*).
- **`PUPVideos` Retirement & Web UI Info Buttons (`i`):** Optional retirement of unshared `PUPVideos` folders when retiring verified 10.8 tables, plus inline `(i)` help dialogs.

</details>

### 🚧 Planned Next

- **Single-Screen Desktop View & 2-Screen Cabinet Profile:** Complete single-monitor desktop and 2-screen cabinet display configuration.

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

- **Local Web UI, Remote LAN Control, Unified Settings & 1-Click Auto-Updater**
- **10.8 → 10.9 Migration:** ROMs, aliases, `.pac` colorizations, PuP-Packs, UltraDMD/FlexDMD, `VPReg.stg` splitting, Copy/Hardlink/Move & staged 10.8 retirement
- **Displays & Plugins:** DMD overrides, 3-screen B2S / `.B2SPro` overlays, FullDMD backgrounds, automatic VPMU layouts, visual DMD position editor, `VPinballX.ini` checks & 1-click DOF Config Tool updates
- **Manage 10.9 Cabinet Manager:** Play/test tables, rename & library-sort folders, edit `.info` & Popper DB metadata, convert `.pac`, and safely delete/restore tables
- **Install / VPS & Update Tracking:** VPS-DB catalog browser, dual-level update alerts, guided archive/loose-file installer, auto VPU `.dif` patching & ROM variant preservation
- **Two-Way Popper Media Sync:** Bidirectional `POPMedia` ↔ `medias/` sync with conflict review, CRC check & space-saving NTFS media hardlinks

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
- **DOF & Legacy Display Summary:** Flags missing `directoutputconfig` (required by VPX 10.9.0 RC4 `libdof`) or broken `GlobalConfig_B2SServer.xml` paths with ready-to-run fix commands, and lists legacy `ScreenRes.txt` / `DmdDevice.ini` coordinates for reference.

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
<summary><strong>7. Manage 10.9 Mode, Visual DMD Editor &amp; Table Lifecycle</strong></summary>

Manage tables directly inside `10.9\Tables\` — whether migrated earlier or installed brand new — with no 10.8 install required:
- **Fast Split-Pane Manager:** Incremental cached scans, clean folder-name sorting, status filters (`Attention`, `PuP`, `B2S`, `FullDMD`, `VPMU`, `ROM Alias`, `VPS Update`, etc.), live ScoreView previews, and **PuP ON / PuP OFF** configuration.
- **Visual DMD Position Editor:** Drag, resize, or **Auto-Detect Cutout** directly over `.nix` artwork, 3-screen `.directb2s`/`.B2SPro` speaker panels, and PuP-Pack video frames — with aspect locks and saved custom cabinet presets.
- **Direct Play, Rename, Metadata Editor & Safe Delete:** Launch tables with **▶ Play** (or **PuP Off**), manually rename or bulk **Library Sort / Normalize** table folders (keeping original `.vpx` filenames intact), edit `.info` + Popper DB metadata together, inspect all metadata sources in one modal, and delete tables to a reversible trash folder (protecting `POPMedia` still used by 10.8).
- **VPMU, B2SPro & Global Defaults:** Auto-configure VPMU `.nix` layouts, mirror `[Plugin.B2S]` settings to `[Plugin.B2SPro]`, configure centralized default ScoreView backgrounds, convert `.pac` files, and sync to Popper 10.9.

</details>

<details>
<summary><strong>8. VPS-DB Update Tracker &amp; Guided Table Installer / Upgrader</strong></summary>

- **VPS-DB Browser & Smart Matching:** Search and sort the Virtual Pinball Spreadsheet catalog, link existing tables with author-prioritized release highlighting, auto-fill Installed Dates, choose which metadata fields to import, and track both author updates (`Update`) and newer alternate builds (`Newer Alt`).
- **Guided Install & In-Place Upgrade:** Drop `.zip`, `.7z`, `.rar` (bundled 7-Zip), or loose files to install new tables or upgrade existing ones — archiving old `.vpx` files outside `Tables/`, auto-applying VPU `.dif` patches, letting you pick between multi-variant backglasses/tables (or keeping all script-selected backglasses automatically), preserving `.nix` artwork and color/variant ROM aliases (plus matching PuP-Pack folder names), and optionally archiving or deleting imported downloads afterward.

</details>

<details>
<summary><strong>9. Two-Way Media Sync &amp; Built-In Auto-Updater</strong></summary>

- **Two-Way Popper Media Sync:** Scan and sync artwork in either direction between PinUP Popper (`POPMedia`) and VPX 10.9 (`medias/`) with progress tracking, clickable conflict filters, optional CRC checks for same-size files, and NTFS hardlink support for media to save disk space.
- **Built-In Auto-Updater:** Checks GitHub Releases in the background (stable releases by default, with an opt-in checkbox for Release Candidates), downloads lightweight scripts-only updates with SHA-256 verification, backs up previous scripts, preserves your local Python/FFmpeg/7-Zip/config files, and restarts automatically.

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
| `--switch-fulldmd {pup-video,nix,global-default,plain-dmd,blank-nodmd,none}` | Switch FullDMD / ScoreView setup directly in `--dest-tables` (also available visually in the Web UI **Manage 10.9** tab). |
| `--default-dmd-bg FILE` / `--default-nodmd-bg FILE` / `--nixie-layout-folder DIR` | Configure centralized `[Plugin.Nixie] LayoutFolder` With-DMD and Without-DMD default ScoreView backgrounds. |
| `--pup-off-fallback` / `--no-pup-off-fallback` | Enable or disable automatic PuP-Off fallback priorities (`B2S → .nix → Global Default`) for AltMode launches. |
| `--pac-key HEX32` / `--convert-pac` / `--remove-converted-pac` | Convert encrypted `.pac` colorizations to `.pal` + `.vni` using your own 32-char hex `vni.key` (also auto-reads `vni.key`, `pac2vni.ini`, `VNI_KEY`, or `DmdDevice.ini`). |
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

- **[VPX 10.9 Developer Guide &amp; Technical Discoveries](docs/vpx109-platform-guide.md)** — How VPX 10.9.0 RC4 displays, 3-screen B2S overlays, FullDMD PuP-Packs, Nixie `.nix`, PuP ScoreView/Topper patching, `.pac`, and DOF work.
- **[Tool Architecture &amp; Maintainer Guide](docs/tool-architecture.md)** — Internal package structure, safety invariants, subprocess boundaries, testing, and release packaging.
- **[Dual-Mode Popper `KeepDisplays` Reference](docs/dual-mode-popper-keepdisplays.md)** — Archived guide for running Popper `KeepDisplays` underneath VPX 10.9 via `ProfileName = _Popper`.
- **[Standalone Helper Scripts](scripts/README.md)** — Optional VPX 10.9 Popper Launch/HiScore scripts and `sync_hiscores.py`.
