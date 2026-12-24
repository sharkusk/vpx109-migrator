# Advanced Reference: Dual-Mode Popper `KeepDisplays` + Nixie `.nix` (`ProfileName = _Popper`)

> **Recommended setup for VPX 10.9:** Leave PinUP Popper's **`KeepDisplays` cleared** on your VPX 10.9 emulator and let VPX 10.9 drive its own 3rd screen natively — either via **Animated Video FullDMD PuP-Packs** (`--fulldmd-mode pup-video`), **Static PNG Nixie `.nix`** (`--fulldmd-mode nix`), or **3-screen B2S `<Displays>` overlays**. That keeps your launch script simple (`VPinballX_BGFX64.exe -play "[GAMEFULLNAME]"`) with no extra profile `.ini` files.
>
> This document preserves the optional **dual-mode** architecture (used in `vpx109-migrator` v1.0.7–v1.0.8) for advanced users or future reference if you specifically want **Popper** to keep playing an animated FullDMD `.mp4` underneath VPX 10.9 during gameplay while still showing a static PNG when launching VPX directly.

---

## Why This Pattern Exists

In VPX 10.9, `ScoreView` is a single window owned by the highest-priority renderer (`Nixie`, `B2S`, `PUP`, or `Frontend`). If you want:
1. **Direct launch (outside Popper):** Full-screen `1920×1080` ScoreView displaying a static PNG frame behind your DMD via Nixie.
2. **Popper launch (with Popper `KeepDisplays = 5`):** Popper continues looping its animated FullDMD `.mp4` on screen 5, and VPX 10.9 shrinks its ScoreView window to just the `4:1` DMD cutout on top of Popper's video.

You need VPX 10.9 to use **two different ScoreView window geometries** depending on how the table was launched, and Nixie to automatically choose between **full-screen `Picture + DMD`** vs **DMD-only** based on that window's aspect ratio.

---

## How the Four Pieces Fit Together

### 1. Global VPX 10.9 `VPinballX.ini` (Direct Launch)
In `%APPDATA%\VPinballX\10.9\VPinballX.ini`, configure ScoreView as a **Windowed** floating window covering your full 3rd monitor (e.g., `1920×1080` at `X=0, Y=0`):

```ini
[ScoreView]
ScoreViewOutput = 1
ScoreViewFullScreen = 0
ScoreViewWndX = 0
ScoreViewWndY = 0
ScoreViewWidth = 1920
ScoreViewHeight = 1080
Priority.Nixie = 30
Priority.B2S = 20
Priority.PUP = 10
Priority.Frontend = 0
```

### 2. Separate Global Profile `VPinballX_Popper.ini` (Popper Launch)
Copy `%APPDATA%\VPinballX\10.9\VPinballX.ini` to `%APPDATA%\VPinballX\10.9\VPinballX_Popper.ini` and make two changes:
1. Set a profile suffix under `[Global]` so VPX looks for `<TableName>_Popper.ini` instead of `<TableName>.ini`.
2. Shrink `[ScoreView]` to your cabinet's default `4:1` DMD cutout (monitor-relative coordinates):

```ini
[Global]
ProfileName = _Popper

[ScoreView]
ScoreViewOutput = 1
ScoreViewFullScreen = 0
ScoreViewWndX = 128
ScoreViewWndY = 340
ScoreViewWidth = 1664
ScoreViewHeight = 416
```

### 3. PinUP Popper Launch Script
In Popper's VPX 10.9 Launch Script, pass `-Ini` pointing at `VPinballX_Popper.ini`:

```bat
START /min "" VPinballX_BGFX64.exe -Ini "%APPDATA%\VPinballX\10.9\VPinballX_Popper.ini" -play "[GAMEFULLNAME]"
```

And keep `KeepDisplays` set (e.g., `5` for FullDMD/Menu) on your VPX 10.9 emulator in Popper.

### 4. Dual-Aspect `<TableName>.nix` + Optional Per-Table `<TableName>_Popper.ini`
VPX 10.9's Nixie plugin picks whichever `- ScoreView` block in `<TableName>.nix` best matches **both** the live DMD source resolution (`Size`) **and** the ScoreView window's aspect ratio (`Width / Height`). Including both a `16:9` block (`Picture + DMD`) and a `4:1` DMD-only block makes Nixie switch automatically:

```yaml
# Direct launch (1920x1080 ScoreView -> 16:9) draws Picture + DMD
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

# Popper launch (1664x416 ScoreView -> 4:1) draws DMD-only over Popper's KeepDisplays video
- ScoreView
	Width: 128
	Height: 32
	Fit: Contain

	Visuals:
		- DMD:
			Rect: [0, 0, 128, 32]
			Style: Neon Plasma
			Size: [128, 32]
```

*(Repeat the pair for `128×16` half-height Data East DMDs and `192×64` Sega/Stern DMDs if needed.)*

For any individual table whose DMD cutout differs from your global `VPinballX_Popper.ini` cutout, place a `<TableName>_Popper.ini` next to `<TableName>.vpx` with just that table's `[ScoreView]` cutout (`ScoreViewWndX/Y/Width/Height`).

---

## Trade-offs (Why We Recommend Clearing `KeepDisplays` Instead)
- Requires maintaining two global `VPinballX*.ini` files (any F12/global change saved in one doesn't sync to the other).
- Requires per-table `<TableName>_Popper.ini` overrides for custom cutouts.
- 3-screen B2S tables and real PuP-Packs still need `1920×1080` ScoreView, which conflicts with a shrunk `4:1` global ScoreView in `VPinballX_Popper.ini`.
- Letting VPX 10.9 drive FullDMD natively (Animated Video PuP-Pack or Static PNG `.nix`, with Popper `KeepDisplays` cleared) eliminates all of these conflicts.
