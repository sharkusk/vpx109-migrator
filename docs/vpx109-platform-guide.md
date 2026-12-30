# VPX 10.9 Developer Guide & Technical Discoveries

*Last updated for `v1.3.0` · **Tested against:** Visual Pinball X 10.9.0 Release Candidate 4 (RC4, Windows x64 BGFX, commit `60138bc76`; previously validated on RC2 `24fe1d6c7`).*

This guide documents empirical behaviors, file formats, coordinate systems, and workarounds discovered while migrating and managing full multi-screen PinUP Popper cabinets on **Visual Pinball X 10.9.0 RC4**. It focuses strictly on **how VPX 10.9 and its plugins work** and the **methods used to solve real-world display, B2S, PuP-Pack, Nixie, ROM, and DOF problems** so other tools can adopt or integrate these techniques directly.

*(For the internal design of `vpx109-migrator` itself, see [Tool Architecture & Maintainer Guide](tool-architecture.md).)*

---

## 1. Settings Isolation & Self-Contained Per-Table Layout

### Global `VPinballX.ini` Isolation
- VPX 10.9 automatically isolates its global configuration from VPX 10.8's Windows Registry settings by storing it at:
  ```text
  %APPDATA%\VPinballX\10.9\VPinballX.ini
  ```
- **Avoid placing an empty `VPinballX.ini` next to `VPinballX_BGFX64.exe`** unless portable-mode settings are explicitly desired. For a custom settings folder, pass `-PrefPath "<folder>"`.
- **First-launch display registration:** Launching VPX 10.9 once on the cabinet writes each connected monitor's ID string (e.g. `Name [X, Y]`) into `VPinballX.ini`. Tools inspecting or configuring displays should recommend a single first launch so monitor IDs and origins are already populated.

### Per-Table Folder Layout (`Tables\<TableName>\`)
VPX 10.9 supports self-contained per-table folders so each table carries its own ROMs, saves, colorizations, PuP-Pack, display configs, and media without global collisions.

#### Companion File Resolution Order: `<vpx_stem>` -> `<folder_name>`
Verified directly in **Visual Pinball X 10.9.0 RC4** (`60138bc76`, `B2SServer::FindB2SFile`, `NixiePlugin.cpp`, `TableCatalog::FindInfoFile`, `TableCatalog::SelectMediaSet`, `docs/FileLayout.md`): VPX 10.9 and PinUP Popper support naming shared companion files and media sets after either the `.vpx` filename stem (`<vpx_stem>`) or its parent folder name (`<folder_name>`):
- **Backglasses, INIs, Nixie, & Info:** `<folder_name>.directb2s`, `<folder_name>.ini`, `<folder_name>.nix`, and `<folder_name>.info`.
- **Popper Media:** `medias/(Type) <folder_name>.*` (e.g., `medias/(Playfield) ACME Pinball (1995).mp4`).

**Benefit:** This layout allows preserving versioned `.vpx` filenames (e.g. `ACME_v1.2.vpx` moving to `ACME_v1.3.vpx`) inside `Tables\<folder_name>\` with **zero companion or Popper media renames on upgrade**.
*Note:* Replaced or retired `.vpx` version files must be archived **outside** `Tables\` (e.g. in an archive folder), because `TableCatalog` and Popper scan table directories recursively and will index multiple `.vpx` files if left inside the active table folder.

```text
Tables\<TableName>\
├── <TableName>.vpx
├── <TableName>.directb2s              # Backglass (optional)
├── <TableName>.pov                    # Point-of-view overrides (optional)
├── <TableName>.ini                    # Per-table overrides ([ScoreView], [Plugin.B2S], [Plugin.PinMAME], POV, etc.)
├── <TableName>.info                   # JSON metadata & play stats for VPX 10.9 Mini Frontend
├── <TableName>.nix                    # Optional Nixie display layout (static FullDMD / custom screens)
├── pinmame\
│   ├── roms\                          # Active ROM + split-set parent + alternates
│   ├── nvram\                         # Per-table NVRAM saves
│   ├── cfg\                           # Per-table PinMAME .cfg
│   ├── samples\                       # Audio samples (if used)
│   └── alias.txt                      # Per-table VPMAlias entries (only aliases used by this table)
├── altsound\<rom>\                    # AltSound packs
├── serum\<rom>\                       # Serum colorizations (.cROM / .cROMc)
├── vni\<rom>\                         # Pin2DMD VNI colorizations (<rom>.pal / <rom>.vni)
├── pupvideos\<pup_folder>\            # Table PuP-Pack (or minimal FullDMD background PuP-Pack)
├── music\                             # Table music files / subfolders
├── user\VPReg.stg                     # Isolated MS-CFB registry containing only this table's keys
├── <Sidecar>.UltraDMD\ / <Sidecar>.Flex\
└── medias\
    └── (Playfield|Backglass|Wheel|DMD|ScoreView|Topper|Nixie) <TableName>.<ext>
```

- **Legacy `ScreenRes.txt` is not used** by VPX 10.9 BGFX — global display windows live in `VPinballX.ini` and per-table overrides live in `<TableName>.ini`.
- **Windows 260-character `MAX_PATH` caution:** Because VPX 10.9 nests assets inside `Tables\<TableName>\pupvideos\<pack>\...` and `Tables\<TableName>\medias\(ScoreView) <TableName>.mp4`, long destination roots + long table names can exceed Windows' 260-char file limit (or 248-char directory limit). Even with Windows `LongPathsEnabled=1`, legacy Win32 plugins (PinMAME/B2S/PUP) may still fail on paths ≥ 260 chars — prefer a short root such as `C:\VP109\Tables` and short atomic temp filenames when writing files.
- **`<TableName>.info` JSON metadata:** VPX 10.9's built-in Mini Frontend reads and updates `<TableName>.info` (following VPX's `docs/FileLayout.md` schema, including `Info.VPSId` mapped from PinUP Popper's `Games.WEBGameID` column when populated, e.g., by VPin Studio, alongside `Info.IPDBId`, `Title`, `Year`, `Authors`, `ROM`, and `User` play stats). When syncing frontend metadata, preserve VPX-owned fields rather than blind-overwriting the file.

---

## 2. The Single-Renderer Rule & Global Display Priorities

A foundational VPX 10.9 BGFX behavior: **each auxiliary display window (`ScoreView`, `Backglass`, `Topper`) is rendered by the SINGLE highest-priority active plugin.** Plugins do **not** alpha-composite on top of each other inside the same VPX display window.

This single rule explains almost every display quirk on VPX 10.9:
- If `Nixie` has higher priority than `B2S` on `ScoreView`, Nixie takes over the entire `ScoreView` window and blacks out the 3-screen B2S speaker panel.
- If `B2S` has higher priority than `Nixie` on `ScoreView`, B2S renders the speaker panel — so any DMD must be embedded inside B2S itself (see [Section 3](#3-3-screen-directb2s-tables--native-scoreview-dmd-overlays)), not rendered separately by Nixie.
- If `PUP` has higher priority on `ScoreView`, PUP owns the full `ScoreView` window — so any PinMAME/FlexDMD cutout must be declared via `displays.pup` inside the PuP-Pack (see [Section 4](#4-native-animated-fulldmd-backgrounds-via-pup-pack--displayspup)).

### Recommended Global `VPinballX.ini` Configuration

| Window | Global Priorities | Why It Works |
| --- | --- | --- |
| **ScoreView** | `Nixie = 30`, `B2S = 20`, `PUP = 10`, `Frontend = 0` | Standard DMD tables & centralized `LayoutFolder` defaults work out of the box via Nixie. 3-screen B2S tables override locally with `Priority.B2S = 40`. PuP ScoreView & animated FullDMD tables override locally with `Priority.PUP = 40`, and optionally set a **PuP-Off fallback** at **`35`** (`Priority.B2S = 35` or `Priority.Nixie = 35`) for launches where `[Plugin.PUP] Enable = 0` (via `-TableIni`). |
| **Backglass** | `PUP = 30`, `B2S = 20`, `Nixie = 10`, `Frontend = 0` | Live PuP-Pack backglasses win over `.directb2s` (so parked 10.8 backglasses like `.BG` can safely be restored as `.directb2s` for fallback), and `Frontend = 0` stops static frontend media from covering live backglasses. |
| **Topper** | `PUP = 20`, `Nixie = 10`, `Frontend = 0` | Live PuP toppers take precedence over Nixie and static media. |

```ini
[ScoreView]
ScoreViewOutput = 1
ScoreViewFullScreen = 0
Priority.Nixie = 30
Priority.B2S = 20
Priority.PUP = 10
Priority.Frontend = 0

[Backglass]
Priority.PUP = 30
Priority.B2S = 20
Priority.Nixie = 10
Priority.Frontend = 0

[Topper]
Priority.PUP = 20
Priority.Nixie = 10
Priority.Frontend = 0

[Plugin.AlphaDMD]
Enable = 1
```

### Key Global Settings Notes
- **Windowed Floating ScoreView (`ScoreViewOutput = 1`, `ScoreViewFullScreen = 0`):** Required so per-table `ScoreViewWndX/Y/Width/Height` overrides and full-screen FullDMD windows size properly without exclusive fullscreen focus issues.
- **`[Plugin.AlphaDMD] Enable = 1`:** Built-in VPX 10.9 plugin that converts pre-1991 alphanumeric segment displays (e.g., *Laser War* / *Iron Maiden Virtual Time* `lwar_a83`) into virtual `128×32` DMDs — matching Freezy `DmdDevice.dll` in 10.8 with no measurable overhead on native DMD tables.
- **Per-table stale key cleanup:** Whenever a table claims `ScoreView` via `Priority.PUP = 40`, `Priority.B2S = 40`, or `Priority.Nixie = 40` in `<TableName>.ini`, **delete** the competing `Priority.*` keys (except an intentional **`35`** PuP-Off fallback key alongside `Priority.PUP = 40`) and any legacy windowed geometry keys (`ScoreViewDisplay`, `ScoreViewWndX`, `ScoreViewWndY`, `ScoreViewWidth`, `ScoreViewHeight`, `ScoreViewFullScreen`, `ScoreViewOutput`) from `[ScoreView]`. Otherwise the full-screen PuP, B2S, or `.nix` ScoreView gets squished into an old 4:1 DMD box or hidden behind a stale priority override.
- **Dual-State ScoreView (`PuP ON` + `PuP OFF` via `-TableIni` with `[Plugin.PUP] Enable = 0`):** **VPX 10.9.0 RC4** (`src/core/AppCommands.cpp`) does not accept a `-c` flag (only `-c1`..`-c9`, `-Ini`, and `-TableIni`; unknown flags abort immediately on startup). To disable PuP reliably per launch (e.g., Popper `[ALTMODE] = backglass`), copy the table's `<TableName>.ini` (if present) to `%TEMP%\VPinballX_altmode_table.ini`, set `[Plugin.PUP] Enable = 0`, and pass `-TableIni "%TEMP%\VPinballX_altmode_table.ini"` (see `scripts/vpx109_altmode_launch.bat`). Because `-TableIni` sits at the highest settings layer, it overrides both global `VPinballX.ini` and any per-table `[Plugin.PUP] Enable = 1` while preserving every other per-table setting (`Priority.B2S = 35`, `Priority.Nixie = 35`, POV, LUT) in a `40 → 35 → 30` priority cascade:
  - **PuP + 3-Screen `.directb2s`:** `[ScoreView] Priority.PUP = 40`, `Priority.B2S = 35` (with `<DMD Target="ScoreView">` embedded in `.directb2s`). When PuP is enabled, `PUP (40)` wins; when disabled, `B2S (35) > global Nixie (30)` wins.
  - **PuP / Animated FullDMD + Table Static PNG:** `[ScoreView] Priority.PUP = 40`, `Priority.Nixie = 35` alongside `<TableName>.nix`. When PuP is disabled, Nixie wins and loads `<TableName>.nix`.
  - **PuP with no 3-screen B2S and no table `.nix`:** `[ScoreView] Priority.PUP = 40` only — when PuP is disabled, global `Priority.Nixie = 30` falls directly through to a centralized `[Plugin.Nixie] LayoutFolder` (see Section 5.3) with zero per-table files needed.

---

## 3. 3-Screen `.directb2s` Tables & Native ScoreView `<DMD>` Overlays

### Classifying 3-Screen `.directb2s` Files
Not all `.directb2s` files with a `<DMDImage>` behave the same way:

1. **Type A — Self-contained 3-screen B2S:**
   - Contains `<Score Parent="DMD">` segment/score reels baked into the B2S (e.g., *Taxi*, *FunHouse*, *BK2K*), **or** the table disables virtual DMD (`enabled = false` in `DmdDevice.ini`, e.g., *Centaur*).
   - **Action:** Set `[ScoreView] Priority.B2S = 40` in `<TableName>.ini` (and strip any stale `ScoreViewWnd*` keys). No DMD overlay is needed.
   - **Colorized alphanumeric/segmented ROMs (Serum `.cROMc`/`.cRZ` or VNI `.pal`/`.vni`, e.g., *Bad Cats*):** In **Visual Pinball X 10.9.0 Release Candidate 4 (RC4, Windows x64 BGFX, commit `60138bc76`)**, `plugins/b2s/B2SRenderer.cpp` (`B2SRenderer::RenderScoreView()`) draws `<DMDImage>` → bulbs → `RenderScores()` (`<Score Parent="DMD">`) → `RenderDisplays()` (`<DMD Target="ScoreView">`) in sequence on the same ScoreView canvas. When a segmented game has a ROM colorization **and** a full-frame 3-screen `.directb2s` speaker panel, default to B2S (`Priority.B2S = 40`) with an embedded `<DMD Target="ScoreView">` overlay so the colorized DMD renders on ScoreView rather than legacy segmented B2S scores (while still allowing overrides to Nixie via `Priority.Nixie = 40` or an Animated FullDMD PuP-Pack via `Priority.PUP = 40`). On 2-screen `<Score Parent="Backglass">` tables with a ROM colorization, keep DMD rendering enabled so the colorized DMD renders on ScoreView alongside the Backglass segments.
2. **Type B — Full-frame 3-screen B2S speaker panel expecting a DMD on top:**
   - Has a non-empty Base64 `<DMDImage Value="...">` whose decoded image header (PNG/JPEG/BMP) is at least **`400×200`** with aspect ratio **`≤ 3.0`** (distinguishing full speaker panels like *24*, *Big Bang Bar*, or *Congo* from thin ornamental strips), is **not** a bogus duplicate of `<BackglassImage>`, and is **not** hidden by `<HideB2SDMD>1</HideB2SDMD>` in `B2STableSettings.xml` or superseded by a real ScoreView PuP-Pack.
   - **Action:** Give B2S ownership (`Priority.B2S = 40`) and embed VPX 10.9's native `<Displays>` DMD overlay directly inside the 10.9 `.directb2s` copy.
3. **Inactive / Duplicate-Backglass `<DMDImage>` & Backglass-Score Tables (e.g., *Aerosmith (Original 2019)*):**
   - Some `.directb2s` files leave an unused backglass draft or duplicate image stored inside `<DMDImage>` while declaring **`<DMDType Value="0" />`** (`NotDefined`) or **`<DMDType Value="1" />`** (`NoB2SDMD`) — or embedding a byte-for-byte copy of `<BackglassImage>` — with **zero `Parent="DMD"`** scores or illuminations (contrast with legitimate 3-screen packs using `<DMDType Value="3" />` / `"4"` or defining `<Score Parent="DMD">` digits like *Space Oddity* and *Swords of Fury*).
   - **Detection:** Check `<DMDType Value="0"|"1" />` **or** identical normalized Base64 prefixes (first 1024 Base64 characters, well past PNG/JPEG headers into compressed image data) between `<BackglassImage>` and `<DMDImage>` when no `Parent="DMD"` elements exist. Treat these files as **not** having a 3rd-screen B2S panel (`Priority.B2S` must **not** be set, and no `<DMD Target="ScoreView">` overlay should be embedded).
   - **ScoreView override:** Because **VPX 10.9.0 RC4** `B2SRenderer::RenderScoreView()` ignores `<DMDType Value="0" />` and still draws `<DMDImage>` at default `Priority.B2S = 20` if nothing higher claims ScoreView, write a Picture-only `<TableName>.nix` (`Priority.Nixie = 40` using table art or `default_nodmd.png`, or `ScoreViewOutput = 0` when no artwork exists) so the Backglass is never duplicated onto ScoreView.
   - **Backglass-only LED/alphanumeric scores:** When a `.directb2s` defines `<Score Parent="Backglass">` with no `<Score Parent="DMD">` and the table does not use FlexDMD/UltraDMD or native PuPDMD, the scores are already rendered on the Backglass — hiding the redundant PinMAME segment display on ScoreView via a Picture-only `.nix` avoids duplicating digits onto the 3rd screen.

### Native `<Displays>` XML Format
VPX 10.9's B2S plugin reads a `<Displays>` block inside `<DirectB2SData>` (before `</DirectB2SData>`) and renders the live controller DMD directly inside the B2S ScoreView canvas:

```xml
    <Displays>
        <DMD Target="ScoreView" X="123" Y="323" W="1700" H="403" Style="Neon Plasma" Dots="128,32"/>
    </Displays>
```

### Coordinate System & Non-Uniform Display Stretch
- **Critical insight:** `X`, `Y`, `W`, `H` inside `<DMD>` are in **`<DMDImage>`'s native pixel space** (e.g., `1929×1028` or `800×300`), **not** cabinet monitor pixels.
- **Non-uniform stretch (`B2SRenderer::RenderScoreView` & `Renderer::DrawDisplay` in VPX 10.9.0 RC4):** VPX normalizes both `<DMDImage>` and `<DMD>` by `(img_w, img_h)` and stretches `[0..1] × [0..1]` independently across the ScoreView display `(display_w, display_h)`.
  - When `<DMDImage>` has an unusual aspect ratio (for example, *The Addams Family* `800×300`, `2.67:1`) on a `1920×1080` (`16:9`) ScoreView monitor, X scales by `2.4×` while Y scales by `3.6×` (`1.5×` vertical stretch).
  - Converting a cabinet cutout `(cut_x, cut_y, cut_w, cut_h)` measured on `(canvas_w, canvas_h)` into `<DMDImage>` pixels scales X and Y independently, which automatically preserves true on-screen geometry:
    ```python
    x = round(cut_x * img_w / canvas_w)
    y = round(cut_y * img_h / canvas_h)
    w = round(cut_w * img_w / canvas_w)
    h = round(cut_h * img_h / canvas_h)
    ```
  - Visual DMD editors and aspect-locked resize / Auto-Detect tools working in `<DMDImage>` pixel space should preview `<DMDImage>` stretched to the ScoreView monitor's aspect ratio and compensate locked aspect ratios as:
    `canvas_ratio = target_display_ratio * (img_w / img_h) / (display_w / display_h)` (e.g., a visually `4:1` on-screen DMD on an `800×300` image stretched to `1920×1080` is `6:1` in `<DMDImage>` pixels).

### `.B2SPro` & `[Plugin.B2SPro]` (`KWildman69/B2S-Pro-Plugin`)
When using the drop-in **B2S Pro** plugin (`KWildman69/B2S-Pro-Plugin`) alongside or in place of VPX 10.9's built-in B2S plugin:
- **File format & 3-step lookup:** `.B2SPro` uses the same `<DirectB2SData>` XML schema as `.directb2s`. B2S Pro never requires mutating `.B2SPro` files directly for ScoreView overlays — instead, it stores `<Displays>` overlays non-destructively in a sidecar `<name>.B2SPro.displays.xml` file and resolves files in 3 steps: `<name>.B2SPro.displays.xml` → `<name>.B2SPro` → `<name>.directb2s`.
- **Plugin configuration (`[Plugin.B2SPro]`):** `[Plugin.B2SPro]` is a superset of `[Plugin.B2S]`. When B2S Pro is enabled (`[Plugin.B2SPro] Enable = 1`), `[Plugin.B2S]` must be disabled (`Enable = 0`) and its 6 B2S settings (`UsedLEDType`, `AllAnimationSlowDown`, `ShowGrill`, `DualMode`, `UpgradedSegmentRendering`, `AnimationSlowDowns`) must be copied into `[Plugin.B2SPro]` so per-table overrides remain active.
- **Renderer ID compatibility:** B2S Pro retains the ancillary renderer ID `"B2S"`, so `[ScoreView] Priority.B2S` and `[Backglass] Priority.B2S` continue to work unchanged in both `VPinballX.ini` and `<TableName>.ini`.
- **Minimum version requirement (`1.9.2+`):** B2S Pro Plugin **`<= 1.9.0`** silently dropped the colorized/upscaled `SBGRA8888` DMD frame format introduced in VPX 10.9 RC2–RC4. **Version `1.9.2+`** is required for colorized (`Serum` / `VNI`) and upscaled DMDs on **Visual Pinball X 10.9.0 Release Candidate 4 (RC4, Windows x64 BGFX, commit `60138bc76`)**.

### Implementation Recommendations for Tool Authors
- **Stream-scan `.directb2s` files:** Many 3-screen `.directb2s` files contain 4–15 MB Base64 `<DMDImage>` blobs. Read in overlapping chunks (e.g., 256 KB) or parse only the first ~100 Base64 bytes of `<DMDImage Value="...">` to decode PNG/JPEG/BMP width & height without loading the entire XML DOM.
- **Respect existing overlays:** If a `.directb2s`, `.B2SPro`, or `.B2SPro.displays.xml` file already contains `<DMD ... Target="ScoreView" ...>`, leave it intact.
- **Never edit shared or 10.8 originals:** Only patch the isolated 10.9 copy (and never hardlink a patched `.directb2s`), and avoid mutating `.B2SPro` files directly by writing overlays to `<name>.B2SPro.displays.xml` instead.
- **Store a reversible sidecar (e.g. `<TableName>.b2s-overlay.json`):** Recording the original cutout, image dimensions, and inserted XML lets a user cleanly revert to exact original bytes or re-apply (auto-rescaling to new `<DMDImage>` dimensions) after downloading an updated `.directb2s`.
- **Ignore Popper `Menu` video for gameplay on 3-screen B2S tables:** Many cabinets show an animated FullDMD video while browsing Popper, even for 3-screen B2S tables. That video should only be copied to `medias/(ScoreView)` for VPX's Mini Frontend — not turned into a gameplay FullDMD background that would hide the 3-screen B2S.

---

## 4. Native Animated FullDMD Backgrounds via PuP-Pack + `displays.pup`

### Recommended Popper Policy: Clear `KeepDisplays` on VPX 10.9
Leaving PinUP Popper's `KeepDisplays` cleared on the VPX 10.9 emulator lets VPX 10.9 own ScoreView natively for every table type (3-screen B2S, real PuP-Packs, animated FullDMD videos, and static PNG `.nix`) without double-decoding videos or juggling alternate `VPinballX_Popper.ini` / `<TableName>_Popper.ini` launch profiles.

*(For developers who specifically need Popper's `KeepDisplays` running behind a shrunk VPX ScoreView window via `ProfileName = _Popper` + dual-aspect `.nix`, see the archived reference in [Dual-Mode Popper KeepDisplays](dual-mode-popper-keepdisplays.md).)*

### Minimal FullDMD Background PuP-Pack Recipe
For any VPinMAME table with a looping FullDMD `.mp4` (typically sourced exclusively from Popper's `POPMedia\Visual Pinball X\Menu\` with `KeepDisplays=5`, or explicit `FullDMD` / `ScoreView` media — **never** from `POPMedia\DMD`, which holds browsing-only 4:1 attract/high-score clips), VPX 10.9's built-in PUP plugin can play the video natively behind the live DMD using a minimal 5-file PuP-Pack in `pupvideos\<rom>\` plus `[ScoreView] Priority.PUP = 40` in `<TableName>.ini`:

1. **`pupvideos\<rom>\FullDMD\<video>.mp4`** — the looping FullDMD background video.
2. **`pupvideos\<rom>\screens.pup`** (CRLF CSV):
   ```csv
   ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos
   5,FullDMD,FullDMD,bg.mp4,1,ForceBack,,
   ```
3. **`pupvideos\<rom>\playlists.pup`** (CRLF CSV):
   ```csv
   ScreenNum,Folder,Descript,AlphaSort,RestSeconds,Volume,Priority,Function
   5,FullDMD,FullDMD,1,0,0,1,0
   ```
4. **`pupvideos\<rom>\triggers.pup`** (CRLF CSV — `D0` fires on ROM startup with `SetBG` loop):
   ```csv
   ID,Active,Descript,Trigger,ScreenNum,PlayList,PlayFile,Volume,Priority,Length,Counter,RestSeconds,Loop,Defaults
   1,1,FullDMD BG,D0,5,FullDMD,bg.mp4,0,1,,,,SetBG,0
   ```
5. **`pupvideos\<rom>\displays.pup`** (JSON — places the live DMD cutout over ScoreView in ScoreView canvas coordinates):
   ```json
   {
       "Displays": [
           {
               "Target": "ScoreView",
               "X": 128,
               "Y": 340,
               "W": 1664,
               "H": 416
           }
       ]
   }
   ```

### Important Constraints
- **ROM requirement:** A `D0` startup trigger binds to a PinMAME ROM name. Non-ROM original tables (UltraDMD/FlexDMD without PinMAME) cannot use a synthetic ROM PuP-Pack and should fall back to a static PNG Nixie `.nix` layout.
- **Cleanup marker:** Tools generating synthetic FullDMD PuP-Packs should drop a marker file (e.g. `.vpx109-fulldmd-pup`) inside `pupvideos\<rom>\` so switching modes later never accidentally deletes a real community PuP-Pack.

---

## 5. Static PNG FullDMD Layouts with Nixie `.nix`

When animated `.mp4` decoding isn't wanted (or on non-ROM tables / static PNG backgrounds), VPX 10.9's **Nixie** plugin can composite a static full-screen image (`Picture`) behind the live `DMD` via `<TableName>.nix`.

### Working `<TableName>.nix` Format

```yaml
- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Picture:
			Rect: [0, 0, 1920, 1080]
			Image: medias/(Nixie) TableName.png
		- DMD:
			Rect: [128, 340, 1664, 416]
			Style: Neon Plasma
			Size: [128, 32]
```

### Empirical Nixie Parser Quirks & Rules
1. **Strict tab indentation:** The Nixie parser validates indentation using literal **tabs** (`\t`), not spaces.
2. **Fit modes:** Although the C++ header defines an enum (`Fill`, `Contain`, `Cover`, `None`, `ScaleDown`), as of **VPX 10.9.0 RC4** the Nixie parser only accepts **`Fit: Contain`**.
3. **Exact DMD `Size` matching:** Nixie validates every visual element against live controller sources and **discards an entire `- ScoreView` layout if any visual's `Size` fails to match**. Because tables may expose `128×32` (standard WPC/Stern), `128×16` (Data East half-height), or `192×64` (Sega/Stern large), emitting all three `- ScoreView` blocks in `<TableName>.nix` lets Nixie automatically pick the exact match at runtime.
4. **Element types are not interchangeable:**
   - `DMD` styles: `Neon Plasma`, `Red LED`, `Green LED`, `Yellow LED`, `Generic Plasma`, `Generic LED`.
   - `Screen` styles: `LCD`, `CRT` (different hardware family check than `DMD`).
   - `SegDisplay` requires explicit segment sources (`ctrl://default/seg?id=0`).
   - `Picture` loads an image path relative to the table folder (e.g., `medias/(Nixie) <Table>.png`).
5. **Controller source URIs:** `DMD` and `Screen` default to `ctrl://default/display` (`?dmd_only=1` / `?dmd_only=0` filters exist). Explicit plugin URIs such as `ctrl://VPMU/display?id=0` are required for VPMU tables (see [VPMU Full-ScoreView LCD Layouts](#vpmu-vpmunleashedvpmu-full-scoreview-lcd-layouts--exact-aspect-ratio-matching)), and VPMU resource IDs are display indices (`id=0` primary, `id=1` secondary), not aspect-ratio codes.
6. **Popper media selection:** Check Popper's `Emulators.KeepDisplays` and per-game `Games.GKeepDisplays` (`5` maps to `POPMedia\...\Menu\`). **`POPMedia\DMD` is browsing-only (4:1 attract / high-score clips) and is NEVER a FullDMD / ScoreView background** — FullDMD / ScoreView backgrounds come exclusively from `POPMedia\Menu` (`KeepDisplays=5`) or `FullDMD` / `ScoreView` media, and tables with `GKeepDisplays = NONE` should be skipped. Extract a single `.png` frame from `.mp4` via `ffmpeg` (`-ss 1 -vframes 1`) for `medias/(Nixie) <Table>.png`.

### VPMU (`VPMUnleashed/vpmu`) Full-ScoreView LCD Layouts & Exact Aspect-Ratio Matching
Modern ROM/emulator tables powered by **`VPMU`** (`CreateObject("VPMU.Controller")`, `spike2.vbs`, `cgc.vbs`) — including Stern SPIKE 2, Spooky, Chicago Gaming, Pedretti Gaming, American Pinball, Dutch Pinball, Barrels of Fun, and Pinball Brothers — expose their full LCD video feeds via `Src: ctrl://VPMU/display?id=0` (and `ctrl://VPMU/display?id=1` for secondary screens such as toppers or aprons).

Verified in **Visual Pinball X 10.9.0 Release Candidate 4 (RC4, Windows x64 BGFX, commit `60138bc76`, `plugins/nixie/Nixie.cpp`)**:
- **Exact integer aspect-ratio check:** `Nixie.cpp` tests every `- Screen:` visual against the live controller source using exact cross-multiplication with zero tolerance:
  ```cpp
  display.source->width * visual.displaySize.y == visual.displaySize.x * display.source->height
  ```
  If the integer products differ by even a small amount, `unmatchedVisuals` increments and that entire `- ScoreView` block is discarded:
  - **`1280×720`** (e.g., Spooky / *Evil Dead*) and **`1920×1080`** match VPX's built-in `lay16x9-lcd.nix` (`Size: [16, 9]`), because `1280 * 9 == 16 * 720` (`11520 == 11520`).
  - **Stern SPIKE 2 (`1360×768`) FAILS `Size: [16, 9]`**, because `1360 * 9 = 12240 != 16 * 768 = 12288` (its exact reduced integer ratio is `85:48`). Unless a `- ScoreView` block explicitly specifies `Size: [1360, 768]` (or `[85, 48]`), ScoreView stays completely blank.
  - **Other observed VPMU display resolutions:** `1366×768` (`683:384`), Pedretti *FunHouse 2.0* / *Whirlwind Total Chaos* (`1280×390`), Pedretti *Tales of the Arabian Nights 2.0* (`1920×445`), `1280×800`, `1024×600`, and `640×480`.
- **Universal multi-resolution VPMU `.nix`:** Because `Nixie.cpp` natively evaluates multiple `- ScoreView` sections in a single `.nix` file and selects the block with `unmatchedVisuals == 0` and the highest `matchedVisuals`, a single `.nix` file can declare all known VPMU resolutions so Nixie automatically selects whichever display resolution the ROM emits at runtime:

```yaml
- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Screen:
			Rect: [0, 0, 1920, 1080]
			Style: LCD
			Src: ctrl://VPMU/display?id=0
			Size: [1360, 768]

- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Screen:
			Rect: [0, 0, 1920, 1080]
			Style: LCD
			Src: ctrl://VPMU/display?id=0
			Size: [1366, 768]

- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Screen:
			Rect: [0, 0, 1920, 1080]
			Style: LCD
			Src: ctrl://VPMU/display?id=0
			Size: [16, 9]

- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Screen:
			Rect: [0, 0, 1920, 1080]
			Style: LCD
			Src: ctrl://VPMU/display?id=0
			Size: [1280, 390]

- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Screen:
			Rect: [0, 0, 1920, 1080]
			Style: LCD
			Src: ctrl://VPMU/display?id=0
			Size: [1920, 445]

- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Screen:
			Rect: [0, 0, 1920, 1080]
			Style: LCD
			Src: ctrl://VPMU/display?id=0
			Size: [1280, 800]

- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Screen:
			Rect: [0, 0, 1920, 1080]
			Style: LCD
			Src: ctrl://VPMU/display?id=0
			Size: [1024, 600]

- ScoreView
	Width: 1920
	Height: 1080
	Fit: Contain

	Visuals:
		- Screen:
			Rect: [0, 0, 1920, 1080]
			Style: LCD
			Src: ctrl://VPMU/display?id=0
			Size: [640, 480]
```

- **`EnsureLayouts` lookup chain caveat:** `NixiePlugin.cpp` resolves layouts in 4 tiers (`<vpx_stem>.nix` → `<folder_name>.nix` → `[Plugin.Nixie] LayoutFolder` → built-in `plugins/nixie/layouts/`) and **stops at the first tier providing *any* `- ScoreView` block**. Any custom `LayoutFolder` or per-table `.nix` that overrides `ScoreView` must therefore include the VPMU `- ScoreView` blocks (if VPMU tables rely on that tier), because VPX will not fall through to built-in `plugins/nixie/layouts/lay16x9-lcd.nix`.
- **Do not assign `[ScoreView] Priority.B2S = 40` to VPMU tables:** Even when a VPMU table has a 3-screen `.directb2s`, giving B2S ScoreView priority causes B2S to take over the `ScoreView` window and cover the VPMU LCD. Leave `Nixie` as the highest ScoreView priority (`Priority.Nixie = 40` or global `Priority.Nixie = 30 > Priority.B2S = 20`).

### Centralized Default Layouts via `[Plugin.Nixie] LayoutFolder` (VPX 10.9.0 RC4)
Verified directly in **Visual Pinball X 10.9.0 RC4** (`60138bc76`, `plugins/nixie/NixiePlugin.cpp` & `plugins/nixie/Nixie.cpp`): VPX 10.9 natively supports a **single global Nixie folder** so cabinets do not need to duplicate default `.nix` and PNG artwork into dozens of table folders:

```ini
# Global %APPDATA%\VPinballX\10.9\VPinballX.ini
[Plugin.Nixie]
LayoutFolder = C:\VisualPinball109\NixieLayouts
```

1. **Exact 4-step `EnsureLayouts()` lookup order** (evaluated independently per window — `ScoreView`, `Backglass`, `Topper` — stopping at the first source that provides any layout targeting that window):
   1. `<TableDir>\<TableName>.nix` *(per-table override)*
   2. `<TableDir>\<ParentFolderName>.nix`
   3. **`[Plugin.Nixie] LayoutFolder`** *(loads all `.nix` files in the folder; relative `Image:` paths resolve inside `LayoutFolder` via `m_bestLayout->path.parent_path()`)*
   4. Built-in `<VPX 10.9>\plugins\nixie\layouts\`
2. **Automatic DMD selection (`Nixie::Select()`) & Table Browser caveat:**
   - Every loaded `- ScoreView` layout is scored against the table's active display sources:
     - Any layout with an unmatched `DMD` / `Screen` / `SegDisplay` (`unmatchedVisuals > 0`) is **discarded**.
     - Each matched `DMD` adds **`+10`** (`matchedVisuals += 10`); each matched `Screen` or `SegDisplay` adds **`+1`**.
     - **`Picture` adds `0` unmatched and `0` matched** — making a Picture-only `- ScoreView` block valid even when a table exposes zero displays.
   - **Important VPX 10.9.0 RC4 Mini Frontend caveat (`FrontendUI.cpp` & `NixiePlugin.cpp`):**
     - While browsing tables in VPX 10.9's built-in Mini Frontend (`PlayMode::Frontend`), `Nixie` still runs at global `Priority.Nixie = 30`, ahead of `VPX.Frontend = 0` (`VPX.Frontend` must stay at `0` because `FrontendUI` remains subscribed during in-place table transitions and does not check `PlayMode::Frontend`).
     - **`default-dmd.nix`** in `LayoutFolder` has **zero** Table Browser side effects: when no game is running, its `- DMD:` requirement is unmatched (`unmatchedVisuals == 1`), so `Nixie` yields to `VPX.Frontend` and every table's own `medias/(DMD)` preview renders normally.
     - **A global Picture-only `default-nodmd.nix` in `LayoutFolder` would hijack the Table Browser** (`unmatchedVisuals == 0` even when no game is running), covering every table's ScoreView preview with the EM default image.
     - **Hybrid solution:** Keep `default-dmd.nix` centralized in `LayoutFolder`, stage a single shared `default_nodmd.png` inside `LayoutFolder` (with **no** global `default-nodmd.nix`), and write a tiny ~150-byte per-table `<TableName>.nix` **only on EM / non-DMD tables** referencing `../../NixieLayouts/default_nodmd.png` (`Nixie::LoadTexture` resolves relative paths via `(m_bestLayout->path.parent_path() / relPath).lexically_normal()`). That gives zero image duplication, one-place updates, and an unaffected VPX Table Browser.
3. **Critical built-in layout sync caveat (`case 2` stops before `case 3`):**
   - Because `EnsureLayouts()` stops as soon as `LayoutFolder` supplies any `- ScoreView` layout, VPX 10.9 will **not** load built-in `<VPX 10.9>\plugins\nixie\layouts\` for `ScoreView`.
   - **Solution:** Copy VPX's built-in non-DMD layouts (`lay16x9-lcd.nix`, `lay192x256-crt.nix`, `lay256x248-crt.nix`, `lay640x480-crt.nix`, `lay4x1-alpha*.nix`, and `Glass-*.webp`) into `LayoutFolder` alongside `default-dmd.nix` — omitting `lay4x1-dmd*.nix` whenever `default-dmd.nix` is active (and restoring `lay4x1-dmd*.nix` if `default-dmd.nix` is removed).
4. **Hiding a DMD while still showing artwork (`ScoreViewOutput = 0` vs. Picture-only `.nix`):**
   - Setting `[ScoreView] ScoreViewOutput = 0` in `<TableName>.ini` disables the entire ScoreView window (solid black on the 3rd monitor).
   - For legacy tables that had `[rom] enabled = false` in 10.8 `DmdDevice.ini` (hiding the virtual DMD because the score is already on the backglass, while still showing 3rd-screen artwork), leave `ScoreViewOutput` enabled and write a **Picture-only `<TableName>.nix`** (`- Picture:` with no `- DMD:` block) pointing to `../../NixieLayouts/default_nodmd.png` (or table art). Because step 1 (`<TableName>.nix`) stops before `LayoutFolder`, Nixie renders only the picture and completely hides the DMD.
5. **Per-table opt-out from a global default:**
   - **Plain DMD opt-out** (e.g., `GKeepDisplays = NONE` on a DMD table): place a minimal `<TableName>.nix` containing `- DMD:` blocks with **no `- Picture:`** element; step 1 overrides step 3 for just that table.
   - **Blank ScoreView opt-out** (intentionally turn off the 3rd screen): remove any migrator `<TableName>.nix` pointer and set `[ScoreView] ScoreViewOutput = 0` in `<TableName>.ini`.
6. **Static images only:** Nixie's `Picture` visual loads textures (`png`/`jpg`/`webp`), not `.mp4` videos. To use a video as a centralized default, extract a still `.png` frame via `ffmpeg`.

---

## 6. Real PuP-Packs on VPX 10.9 ScoreView & 3-Screen Virtual Toppers

Real community PuP-Packs exhibit several patterns in `screens.pup` that require careful handling on VPX 10.9:

### 1. `screens.pup` Configurations VPX 10.9 Rejects (and Auto-Fix)
- **`CustomPos` cycles:** e.g., Screen 5 targeting Screen 2 while Screen 2 targets Screen 5. VPX 10.9's PUP plugin rejects cyclic `CustomPos` chains and may fail to render ScoreView.
- **Screen 5 remapped to Backglass (`2` or `6`) with active child screens targeting Screen 5:** e.g., *Back to the Future* (`bttf_a27`, where Screen 5 is an overlay on Backglass `2,0,0,100,100` while Screen 13 `FullDmds` targets `5,0,0,100,100`). Because VPX 10.9's `PUPManager::Render` rejects Screen 5 when its ancestor is Backglass and automatically falls back to **Screen 1** for ScoreView, retargeting those active child rows from `5,...` → `1,...` in the 10.9 copy restores ScoreView playback while keeping Screen 5 intact on Backglass. (If Screen 1 is also remapped onto Backglass, ScoreView cannot be rooted on either screen.)

### 2. Independent DMD Positions for PuP Mode vs. B2S Mode
On tables that have **both** a PuP-Pack and a restored 3-screen `.directb2s` speaker panel (e.g., *Addams Family* `TAF_L7` + `800×300` `.directb2s`), VPX 10.9 reads two independent DMD rectangles:
- **PuP mode** uses `pupvideos\<pack>\displays.pup` (ScoreView canvas coordinates).
- **B2S mode** uses `<Displays><DMD Target="ScoreView" .../>` inside `<TableName>.directb2s` (`<DMDImage>` native pixel coordinates).
Both can coexist in the same 10.9 table folder without interfering with each other.

### 3. Hybrid `.directb2s` + Empty/Popup-Only Backglass PuP-Packs
In **Visual Pinball X 10.9.0 RC4**, ancillary window renderers (`PUP`, `B2S`, `Nixie`) are **mutually exclusive** on a given window (`plugins/pup/PUPManager.cpp` `PUPManager::Render`): the first renderer returning `true` claims the entire Backglass window, and lower-priority renderers are not called.
- **The Problem:** With global `[Backglass] Priority.PUP = 30` and `Priority.B2S = 20`, any PuP-Pack whose `screens.pup` defines `Screen 2` as `ForceBack` (not `Off`) with no background media or Screen 2 triggers causes `PUPManager::Render` (`isUsableRoot(Screen 2)`) to claim the Backglass window and draw **solid black**, starving the table's `.directb2s` backglass:
  - **Hybrid B2S + `ForcePop` overlays** (e.g., *Wizard of OZ (Original 2015)* `woz_original`, where Screen 2 is `"Backglass-No Videos!"` `ForceBack` and Screens 5–10 are `ForcePop` movie clips that floated over the 219 MB animated `.directb2s` in VPX 10.8).
  - **Empty `ForceBack` Screen 2** (e.g., *Megadeth (Original 2023)*, where Screen 2 is `ForceBack` with zero triggers and zero children alongside a `.directb2s` backglass).
- **Fix:** When a PuP-Pack's `Screen 2` is active/unparented with no `PlayList`/`PlayFile`, zero triggers on Screen 2, and all active Screen 2 children (if any) are `ForcePop`/`ForcePopBack` with no static media or `D0`/`SetBG` startup trigger — **and** a `.directb2s` backglass is present — set **`[Backglass] Priority.B2S = 40`** (deleting any `Priority.PUP` in `[Backglass]`) in `<TableName>.ini`. This restores the animated `.directb2s` backglass on Screen 2 while still allowing `[ScoreView] Priority.PUP = 40` to render PuP Topper/FullDMD content on Screen 3. *(Note: VPX 10.9.0 RC4 cannot composite PuP `ForcePop` video clips on top of a live `.directb2s` on the same Backglass window.)*

### 4. Non-Obvious Active ScoreView Patterns
- **Child-screen ScoreView (`Screen 5 = off`):** Many packs disable Screen 5 itself (`Active = off`) while active child screens use `CustomPos = "5,x,y,w,h"` (e.g., *Addams Family [BW]*, *Thundercats*, *South Park*). Detection must inspect both Screen 5/1 directly **and** active child rows targeting Screen 5/1.
- **Popup-only / empty-background ScoreView packs:** Packs whose only ScoreView activity is `ForcePop` / `ForcePopBack` on Screen 1 or Screen 5 (e.g., *Iron Maiden Virtual Time* `lwar_a83`), or `show` with an empty `PlayFile` and no `triggers.pup` background trigger (e.g., *Voodoos Carnival Pinball* `voodoo`), leave ScoreView black between popups. Because VPX 10.9's single-renderer rule prevents Nixie from rendering behind PUP, inject a FullDMD background onto Screen 5 (`ForceBack`) — either a looping `.mp4` (`Loopit=1`) or a static `.png` (`Loopit=0`) — inside the isolated 10.9 PuP-Pack copy.
- **Empty `ForceBack`/`ForceOn` ScoreView placeholders (e.g., *Megadeth (Original 2023)* Option 4):** Some multi-option PuP-Packs move all videos onto Backglass (`sourceScreen=2`) while leaving `Screen 5` (`Music2`) and/or `Screen 1` (`DMD`) set to `ForceBack` with zero media, zero triggers, and zero active children. Because global `[ScoreView] Priority.PUP = 30` beats `Priority.B2S = 20` and `Priority.Nixie = 10`, **VPX 10.9.0 RC4** lets PUP claim ScoreView as solid black, hiding a 3-screen `.directb2s` DMD panel or `.nix` background. For non-native-PuP-DMD tables, treat an empty `ForceBack`/`ForceOn` ScoreView root as unused by PuP so a 3-screen `.directb2s` receives `<DMD Target="ScoreView">` + `[ScoreView] Priority.B2S = 40` (or Popper FullDMD / `.nix` `Priority.Nixie = 40` owns ScoreView). True native PuP-DMD originals (e.g., *Pizza Time*) that draw onto an empty CSV `Screen 1 = ForceBack` from VBScript are kept under PuP.
- **Backglass-only PuP-Packs with a Popper FullDMD background:**
  - **Screen selection (matching VPX 10.9 `PUPManager::Render`):** VPX 10.9 checks Screen 5 as the ScoreView root and automatically falls back to **Screen 1** if Screen 5 is `off` or remapped onto Backglass (`2`/`6`, e.g., color *Addams Family* `TAF_L7`). Never attach a child screen (`CustomPos = "5,0,0,100,100"`) to a remapped Screen 5 — VPX 10.9's `isUsableRoot()` rejects any Screen 5 whose ancestor is Backglass, leaving ScoreView black behind `displays.pup`! Instead, inject onto Screen 5 when free, **Screen 1** (`CustomPos` empty) when Screen 5 is remapped onto Backglass, or an unused child screen `19..7` only when its parent (`5` or `1`) is not remapped. If *both* Screen 5 and Screen 1 are remapped onto Backglass, fall back to static `.nix` (`Priority.Nixie = 40`).
  - **Without a 3-screen virtual Topper** (e.g., color *Addams Family* `TAF_L7`, *Medieval Madness* `mm_109c`): for animated video, inject `bg.mp4` + `displays.pup` + `Priority.PUP = 40`; for static PNG mode, leave the PuP-Pack untouched and use `<TableName>.nix` with `Priority.Nixie = 40` (Backglass still uses `Priority.PUP = 30`).
  - **With a 3-screen virtual Topper** (Screen 0 remapped onto ScoreView): PUP must own ScoreView to display the Topper, so inject either `bg.mp4` (`Loopit=1`) or static `bg.png` (`Loopit=0`) onto Screen 5 (or Screen 1 if Screen 5 is remapped) `ForceBack` inside the 10.9 PuP-Pack rather than using `.nix`.

### 5. Virtual Topper-on-ScoreView (3-Screen Cabinets)
Many 3-screen cabinets configure PinUP Player's **Topper (Screen 0, `[INFO]`)** rectangle strictly inside the **FullDMD (Screen 5 `[INFO5]` or `[INFO4]`)** monitor rectangle in `PinUpPlayer.ini` so Topper videos play above the DMD.

VPX 10.9's PUP plugin routes Screen 0 to the **Topper** window (disabled on 3-screen cabs) rather than compositing it onto ScoreView. To preserve 3-screen virtual toppers:
1. Check `PinUpPlayer.ini`: if Screen 0's `(ScreenXPos, ScreenYPos, ScreenWidth, ScreenHeight)` lies strictly inside Screen 5's rectangle, compute proportional percentages:
   ```text
   CustomPos = "5,<x%>,<y%>,<w%>,<h%>"
   ```
   *(On 4-screen cabinets with a physical Topper monitor, Screen 0 lies outside Screen 5, so do nothing.)*
2. Patch Screen 0's `CustomPos` column in the 10.9 copy of `screens.pup` — **only** when the pack does not already drive full-screen Screen 5 natively (so full-screen PuPDMD packs like *Iron Maiden LOTB* or *Batman 66* are never stamped with a Topper box).
3. If a FullDMD background (`ForceBack`) is also injected on Screen 5, upgrade Screen 0's `Active` value from `Show`/`ForceBack` to `ForceOn` so the Topper stays in front of the background.

### 6. Native PuPDMD Originals vs Standard DMDs
Non-VPinMAME original tables that actively draw their own PuPDMD labels in VBScript — identifiable in **uncommented** VBScript code by patterns such as:
```regex
(?i)\b(?:LabelNew|LabelSet|LabelShowPage|PuPDMDDriverType|pDMD\s*\.\s*Init|PuPDMD)\b
```
(e.g., *Blood Machines*, *Game of Thrones LE*, *Pizza Time*) **must not** receive a synthetic `displays.pup`. Adding `displays.pup` causes VPX 10.9 to render an empty DMD rectangle on top of the table's PuPDMD canvas.

However, three common false-positive patterns **do** run FlexDMD/UltraDMD on ScoreView and **must** receive `displays.pup`:
1. **Commented-out boilerplate** (e.g., *CyberRace*): strip VBScript `'` comments before matching.
2. **Disabled PuP-DMD toggles** (e.g., *Thundercats (Original 2023)* and *Goonies Never Say Die*): scripts declaring `Const EnablePuPDMD = False` (or `UsePuPDMD = False`) with no matching `= True` assignment still contain dead `PuPlayer.LabelNew` subroutines while rendering FlexDMD/UltraDMD.
3. **Backglass-only PuP labels with active UltraDMD** (e.g., *Stranger Things*, *Voodoos Carnival Pinball*): OrbitalPin-style scripts with `turnonultradmd = 1` that only call `LabelNew pBackglass` (never a DMD screen) draw their DMD via UltraDMD/FlexDMD and need `displays.pup`.

PinMAME+PuP tables and standard FlexDMD originals without active PuPDMD labels (e.g., *Megadeth*) also need `displays.pup` whenever PuP owns ScoreView.

---

## 7. Legacy Cabinet Config Mapping (VPX ≤ 10.8 → 10.9)

### `DmdDevice.ini` → Per-Table `[ScoreView]`
- `VPinMAME\DmdDevice.ini` stores per-ROM (and table-stem / PuP-folder) overrides in **Windows virtual-desktop coordinates** (`virtualdmd left/top/width/height`).
- VPX 10.9's `<TableName>.ini` `[ScoreView]` uses **monitor-relative coordinates** (`ScoreViewWndX/Y/Width/Height`).
- Subtract the target monitor's origin `(origin_x, origin_y)` (from Windows `EnumDisplayMonitors`, cross-checked against `PinUpPlayer.ini` roles `Playfield`/`Backglass`/`FullDMD`/`Topper`, or `VPinballX.ini` display IDs) to translate coordinates cleanly.

### `B2STableSettings.xml` → Per-Table `[Plugin.B2S]`
Non-default per-ROM blocks in `B2STableSettings.xml` map directly to VPX 10.9's `[Plugin.B2S]` section:

| `B2STableSettings.xml` | VPX 10.9 `[Plugin.B2S]` | Notes |
| --- | --- | --- |
| `<HideGrill>0</HideGrill>` | `ShowGrill = 1` | Inverted boolean (`2` = Default, skip) |
| `<HideGrill>1</HideGrill>` | `ShowGrill = 0` | Inverted boolean |
| `<DualMode>1\|2</DualMode>` | `DualMode = 1\|2` | `1` = Authentic, `2` = Fantasy (`0` = skip) |
| `<UsedLEDType>1\|2</UsedLEDType>` | `UsedLEDType = 1\|2` | `1` = Rendered, `2` = Dream7 (`0` = skip) |
| `<AllAnimations SlowDown="N"/>` | `AllAnimationSlowDown = N` | Clamped to `<= 100` (`N > 1`) |
| `<Animation Name="X" SlowDown="N"/>` | `AnimationSlowDowns = X=N;...` | Semicolon-delimited (`N > 1`) |

*(Skip boilerplate blocks containing only defaults like `HideGrill=2`, `UsedLEDType=0`, empty `<Animations />`.)*

### VPinMAME Registry, ROMs, Aliases, Colorizations & `VPReg.stg`
- **VPinMAME Registry (`HKCU\Software\Freeware\Visual PinMame\<rom>`):** `cheat = 1` maps to `[Plugin.PinMAME] Cheat = 1` in `<TableName>.ini`.
- **Aliases & Split-Set Parents:** Resolve `VPMAlias.txt` / `VPMAlias.*.txt` into per-table `pinmame/alias.txt`, copy split-set parent ROMs (via `PinMAME -listclones` or `gamelist.txt`), and seed aliased `nvram`/`cfg` saves from the base ROM when the alias has no save yet.
  - **Built-in VPinMAME aliases missing in `libpinmame` (VPX 10.9.0 RC4):** Windows `VPinMAME.dll` compiles ~120 official aliases (`vpinball/pinmame` `release/VPMAlias.txt` → `src/win32com/Alias.cpp`, e.g., *Kingpin* `kpv106 → kpb105`, *Phantom of the Opera* `poto → poto_a32`, *Game Show* `gs_l4 → gs_lu4`, *No Fear* `nf_10 → nf_10f`) directly into the DLL. VPX 10.9's `libpinmame` plugin (`CheckGameAlias()` in `src/libpinmame/libpinmame.cpp`) does **not** include that built-in table and only reads `<vpmPath>/alias.txt` before performing an exact driver name match. Tables whose scripts reference a built-in alias fail with `Game name not found: '<rom>'` unless `pinmame/alias.txt` maps `<alias>,<target>` and `pinmame/roms/<target>.zip` is present (and alias resolution must happen *before* checking whether `<alias>.zip` exists on disk, since many 10.8 setups still hold pre-rename zips like `kpv106.zip`).
  - **Plugin `gameId` broadcast under `alias.txt`:** Even when `pinmame/alias.txt` maps `<script_rom>,<target_rom>` (e.g., `acd_170h,acd_170hc` for color/PuP-muted AC/DC LUCI), `libpinmame` loads `pinmame/roms/<target_rom>.zip` while still broadcasting `gameId = "pinmame::<script_rom>"` to VPX 10.9 plugins (`vni/`, `serum/`, `altsound/`, and `pupvideos/`). Therefore `vni/<script_rom>/`, `serum/<script_rom>/`, `altsound/<script_rom>/`, and **`pupvideos/<script_rom>/`** must match `<script_rom>` — if a table's PuP-Pack remains under `pupvideos/<target_rom>/`, VPX 10.9's PuP plugin will not load it (causing e.g. muted-music PuP ROMs like `acd_170hc` to play SFX with no songs).
- **Colorizations:** Split legacy `altcolor\<rom>\` into `serum\<rom>\` (`.cROM`/`.cROMc`) and `vni\<rom>\` (`.pal`/`.vni`), renaming `pin2dmd.*` files to `<rom>.*` so VPX 10.9's VNI plugin matches them.
  - **Encrypted `.pac` Pin2DMD packs:** VPX 10.9's built-in VNI plugin does not load encrypted `.pac` files directly, but happily loads decrypted `<rom>.pal` + `<rom>.vni` pairs. A `.pac` file consists of a 5-byte header (`"PAC "` + version byte `1` or `2`) followed by big-endian `(uint16 type, uint32 length, payload)` chunks (`1` = PAL, `2` = animation). Each chunk is optionally 32-bit word bit-reversed (v2 only), decrypted via AES-128-CBC with `Key = IV = vni.key` (32-hex-char user key), and gunzipped; an animation payload starting with `"VPIN"` is `.vni` (otherwise PAL v1 `"FSQ "` `.fsq`). Tools should never bundle keys — read `vni.key` from the user at runtime, `VNI_KEY`, or `DmdDevice.ini`.
- **MS-CFB `.vpx` & `VPReg.stg`:** Both `.vpx` table files (table script in `GameStg/GameData`) and `User\VPReg.stg` (one storage per table's `SaveValue`/`LoadValue` registry key) are standard Microsoft Compound File Binary (OLE2 / MS-CFB v3/v4) containers. Extracting only a table's referenced storage keys produces clean, isolated per-table `user\VPReg.stg` files.
- **Parked backglasses:** Many 10.8 PuP cabinets park `.directb2s` files as `.BG`, `.directb2s.bak`, or `.directb2s.disabled`. XML-sniffing for `<DirectB2SData` safely identifies and restores them as `.directb2s` in 10.9 (where `Backglass` priority `PUP = 30 > B2S = 20` keeps PuP on top automatically).

---

## 8. DirectOutput (DOF) on VPX 10.9

- As of **VPX 10.9.0 RC4**, `libdof` looks for a **`directoutputconfig`** subfolder inside `DOFPath`, whereas many 10.8 setups store DOF `.ini`/`.xml` files in `Config\`.
- **Non-breaking compatibility fix:** Create an NTFS directory junction so both 10.8 and 10.9 work side-by-side without moving files:
  ```bat
  mklink /J "C:\DirectOutput\directoutputconfig" "C:\DirectOutput\Config"
  ```
- Also inspect `GlobalConfig_B2SServer.xml` for empty or stale `<IniFilesPath>` and `<CabinetConfigFilePattern>` paths that can prevent `libdof` from loading table mappings.

---

## 9. PinUP Popper 10.9 Integration Notes

When adding a dedicated `"Visual Pinball X 10.9"` emulator alongside 10.8 in `PUPDatabase.db`:
- **Process safety:** Refuse database writes while any Popper executable is running (including `PinUpMenu.exe`, `PinUpDisplay.exe`, `PinUpMenuSetup.exe`, `PinUpPlayer.exe`, `PUPWinStarter.exe`) and always take a timestamped SQLite backup first.
- **Share `POPMedia`:** Point the 10.9 emulator's `DirMedia` at the existing `POPMedia\Visual Pinball X` folder so no wheel/playfield/backglass/FullDMD media is duplicated.
- **Subfolder scanning & `GameFileName` / `GameName` alignment:** Enable subfolder scanning (`DirGames` = `10.9\Tables`), store `GameFileName` as `<TableFolder>\<TableName>.vpx`, clear legacy 10.8 `ALTEXE` values, and keep **`Games.GameName` equal to the `.vpx` filename stem** (`Path(GameFileName).stem`). PinUP Popper's Media Manager downloads files named after `GameFileName`'s stem while displaying media matched against `GameName` (when `MediaSearch` is blank) — if `GameName` diverges (for example after installing or upgrading to a new `.vpx` filename), downloaded media lands on disk under the `.vpx` stem and appears unsaved in Popper. On new inserts, also initialize `MediaSearch = ""`, `LaunchCustomVar = ""`, `DateFileUpdated`, and a `GamesStats (GameID, 0, 0)` row (matching VPin Studio). On upgrades that change the `.vpx` filename, update `GameName` and carry over `POPMedia` files (hardlinking when shared with an unretired 10.8 row, renaming when unshared, and never overwriting existing target files).
- **Clear `KeepDisplays` on 10.9** (both emulator-level and cloned game-level) so VPX 10.9 drives ScoreView natively.
- **FullDMD / ScoreView media boundary:** `POPMedia\DMD` holds browsing-only 4:1 attract / high-score clips and is **never** a FullDMD / ScoreView gameplay background. FullDMD / ScoreView backgrounds come exclusively from `POPMedia\Menu` (Popper `KeepDisplays=5`) or explicit `FullDMD` / `ScoreView` media.
- **Popper `[ALTMODE]` / PuP-Off launches via `-TableIni`:** In **Visual Pinball X 10.9.0 Release Candidate 4 (RC4, Windows x64 BGFX, commit `60138bc76`)**, there is no `-c` CLI flag (unknown flags abort launch immediately). To support Popper `[ALTMODE] = backglass` (or any PuP-Off launch), copy the table's `<TableName>.ini` (when present) to a temporary `.ini`, set `[Plugin.PUP] Enable = 0`, and launch with `-TableIni "<temp.ini>"`. Because `-TableIni` overrides global and per-table INI layers, PuP disables cleanly while Nixie or B2S fallback (`Priority.B2S = 35` / `Priority.Nixie = 35` or global `Priority.Nixie = 30`) takes over ScoreView automatically.
- **Windows Direct-Launch SDL3 Focus & Analog Plunger Quirk:** Verified in **Visual Pinball X 10.9.0 Release Candidate 4 (RC4, Windows x64 BGFX, commit `60138bc76`)**, `src/core/main.cpp` sets `SDL_HINT_WINDOWS_RAW_KEYBOARD = 1` and `SDL_HINT_JOYSTICK_GAMEINPUT = 1` (so keyboard buttons work even without OS window focus) but does **not** set `SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS`. Consequently, if `VPinballX_BGFX64.exe` is spawned from a background launcher or helper process (e.g. a local web UI where the browser holds Windows' foreground lock), SDL3 silently ignores analog plunger / joystick axis events until the user Alt-Tabs to VPX. Launchers should both set `SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1` in the child process environment (read directly by SDL3) **and** bring the `"Visual Pinball Player"` playfield window to the foreground (unlocking Windows' foreground lock via synthetic `VK_MENU` / `AttachThreadInput` to the current foreground thread + `SetForegroundWindow`).
- **Metadata continuity:** Clone `GamesExtra` notes and manual playlist memberships (`PlayListDetails`), and merge 10.8 play counts / `HighScores` if retiring a 10.8 entry later.
