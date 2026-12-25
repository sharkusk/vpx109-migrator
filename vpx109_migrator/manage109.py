"""Direct VPX 10.9 cabinet management (works after 10.8 retirement and on new 10.9 tables).

Scans ``10.9/Tables/<TableName>/`` directly with zero dependency on legacy 10.8
tables so users can:
  - Inspect every 10.9 table's ScoreView / FullDMD mode, 3-screen B2S overlay
    status, real PuP-Pack status, media / ``.info`` state, and Popper 10.9 status.
  - Switch FullDMD backgrounds between ``pup-video`` (Animated Video), ``nix``
    (Static PNG), and ``none`` (Off) at any time — preserving existing DMD cutouts
    and sourcing backgrounds from ``medias/(ScoreView)``, existing FullDMD PuP-Packs,
    or ``POPMedia``.
  - Process brand-new tables dropped directly into ``10.9/Tables/<NewTable>/``
    (3-screen B2S ``<Displays>`` overlays, real PuP-Pack ``displays.pup`` & virtual
    Topper/Screen 5 background patching, or FullDMD setup).
  - Re-apply or remove 3-screen B2S ScoreView overlays (including after downloading
    an updated ``.directb2s``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from .displays import (
    B2S_OVERLAY_SIDECAR_SUFFIX,
    INI_DELETE_KEY,
    DisplayMonitor,
    DmdDeviceOverride,
    _directb2s_tail_has_overlay,
    build_scoreview_override,
    detect_windows_monitors,
    directb2s_dmd_image_size,
    directb2s_dmd_info,
    find_ffmpeg,
    ini_section_matches,
    load_dmddevice_overrides,
    load_pinup_monitors,
    load_pinup_topper_on_scoreview,
    load_vpx109_display_origins,
    manage_b2s_overlays,
    merge_ini_section,
    resolve_cabinet_monitors,
    resolve_default_dmd_cutout,
)
from .executor import execute_transfer
from .models import (
    NIX_IMAGE_EXT,
    NIX_VIDEO_EXT,
    TablePlan,
    Transfer,
    check_tree_path_lengths,
    format_path_length_warning,
    is_directb2s_file,
    read_text,
)
from .planner import discover_dest_tables, index_media
from .popper import load_popper_109_status
from .pup import (
    FULLDMD_PUP_MARKER,
    _dir_has_real_files,
    inspect_pup_screens,
    normalize_fulldmd_mode,
)
from .scoreview import (
    B2S_SCOREVIEW_INI_SETTINGS,
    NIXIE_SCOREVIEW_INI_SETTINGS,
    PLAIN_SCOREVIEW_INI_CLEANUP,
    PUP_SCOREVIEW_INI_SETTINGS,
    build_b2s_overlay_transfers,
    build_fulldmd_cleanup_transfers,
    build_fulldmd_pup_transfers,
    build_nix_layout_transfers,
    build_real_pup_scoreview_transfers,
    is_fullframe_b2s_dmd_image,
    is_migrator_generated_displays_pup,
    is_migrator_generated_nix,
    is_native_pupdmd_script,
)
from .script_parser import extract_script, parse_script

_NIX_CANVAS_RE = re.compile(
    r"(?is)\bScoreView:\s.*?Width:\s*(\d+)\s+Height:\s*(\d+).*?DMD:\s.*?X:\s*(\d+)\s+Y:\s*(\d+)\s+Width:\s*(\d+)\s+Height:\s*(\d+)"
)


@dataclass
class Table109Status:
    """Inspection snapshot of one migrated or newly-added VPX 10.9 table folder."""

    stem: str
    table_dir: Path
    vpx: Path
    rom: str = ""
    uses_vpinmame: bool = False
    is_native_pupdmd: bool = False
    scoreview_mode: str = "plain"  # b2s-overlay | b2s-native | b2s-needs-overlay | pup-video | pup-real | nix | plain
    b2s_overlay_state: str = "none"  # none | active | needs_reapply | native | eligible
    b2s_path: Path | None = None
    b2s_dmd_img_size: tuple[int, int] | None = None
    pup_dir: Path | None = None
    pup_is_generated: bool = False
    has_nix: bool = False
    has_info: bool = False
    has_pac_only: bool = False
    pac_files: list[Path] = field(default_factory=list)
    long_path_count: int = 0
    max_path_len: int = 0
    media_count: int = 0
    bg_media: Path | None = None
    bg_media_kind: str = ""  # "video" | "image" | ""
    bg_media_source: str = ""  # "table-medias" | "fulldmd-pup" | "popmedia" | ""
    in_popper_109: bool | None = None
    needs_attention: bool = False
    attention_reason: str = ""
    notes: list[str] = field(default_factory=list)


@dataclass
class Manage109Context:
    """Shared display/media context for scanning and updating 10.9 tables."""

    dest_tables: Path
    dmd_mon: DisplayMonitor | None = None
    all_monitors: list[DisplayMonitor] = field(default_factory=list)
    dmd_global: DmdDeviceOverride | None = None
    dmd_overrides: dict[str, DmdDeviceOverride] = field(default_factory=dict)
    pinup_dmd_rect: tuple[int, int, int, int] | None = None
    topper_on_sv: str | None = None
    default_cutout: tuple[int, int, int, int, int, int] = (1920, 1080, 128, 340, 1664, 416)
    media_index: dict[str, dict[str, list[Path]]] = field(default_factory=dict)
    popper_109_stems: set[str] | None = None
    ffmpeg: str | None = None
    dmd_origin: tuple[int, int] | None = None


def build_manage109_context(
    dest_tables: Path,
    *,
    popper_media: Path | None = None,
    popper_db: Path | None = None,
    dmddevice_ini: Path | None = None,
    source_vpx: Path | None = None,
    pup_root: Path | None = None,
    scan_root: Path | None = None,
    dmd_origin: tuple[int, int] | None = None,
    popper_emu_name: str | None = None,
) -> Manage109Context:
    """Load optional cabinet display, Popper media, and Popper 10.9 DB metadata."""
    ctx = Manage109Context(dest_tables=dest_tables, dmd_origin=dmd_origin)

    # Locate optional DmdDevice.ini (only if still present on disk)
    dmd_ini = dmddevice_ini
    if dmd_ini is None and source_vpx is not None:
        cand = source_vpx / "VPinMAME" / "DmdDevice.ini"
        if cand.is_file():
            dmd_ini = cand
    if dmd_ini is not None and dmd_ini.is_file():
        try:
            ctx.dmd_global, ctx.dmd_overrides = load_dmddevice_overrides(dmd_ini)
        except Exception:
            pass

    # Detect cabinet monitors from Windows / PinUpPlayer.ini / VPX 10.9 VPinballX.ini
    win_mons = detect_windows_monitors()
    pinup_mons, pinup_dmd_rect = load_pinup_monitors(
        pup_root=pup_root,
        media_root=popper_media,
        vpx_root=source_vpx,
        scan_root=scan_root,
    )
    ctx.pinup_dmd_rect = pinup_dmd_rect
    ctx.all_monitors, ctx.dmd_mon = resolve_cabinet_monitors(
        win_mons, pinup_mons, pinup_dmd_rect, ctx.dmd_global
    )
    if ctx.dmd_origin is None and ctx.dmd_mon is None:
        sv_origin, _display_ids = load_vpx109_display_origins(dest_tables)
        if sv_origin is not None:
            ctx.dmd_origin = sv_origin

    ctx.topper_on_sv = load_pinup_topper_on_scoreview(
        pup_root=pup_root,
        media_root=popper_media,
        vpx_root=source_vpx,
        scan_root=scan_root,
    )
    ctx.default_cutout = resolve_default_dmd_cutout(
        ctx.dmd_mon, ctx.dmd_global, ctx.pinup_dmd_rect, ctx.dmd_origin
    )

    if popper_media is not None and popper_media.is_dir():
        try:
            ctx.media_index = index_media(popper_media)
        except Exception:
            ctx.media_index = {}

    if popper_db is not None and popper_db.is_file():
        try:
            snap = load_popper_109_status(
                popper_db,
                dest_tables,
                emu109_name=popper_emu_name,
            )
            ctx.popper_109_stems = {k.casefold() for k in snap.games_109}
        except Exception:
            ctx.popper_109_stems = None

    ctx.ffmpeg = find_ffmpeg(
        pup_root=pup_root,
        media_root=popper_media,
        vpx_root=source_vpx,
        scan_root=scan_root,
    )
    return ctx


def _find_table_pup_dir(table_dir: Path) -> tuple[Path | None, bool]:
    """Return ``(pup_subfolder, is_migrator_generated_fulldmd)`` inside ``table_dir/pupvideos``."""
    pv = table_dir / "pupvideos"
    if not pv.is_dir():
        return None, False
    generated: Path | None = None
    real: Path | None = None
    try:
        for child in sorted(pv.iterdir(), key=lambda p: p.name.casefold()):
            if not child.is_dir():
                continue
            if (child / FULLDMD_PUP_MARKER).is_file():
                generated = child
            elif _dir_has_real_files(child):
                real = child
    except OSError:
        return None, False
    if real is not None:
        return real, False
    if generated is not None:
        return generated, True
    return None, False


def _find_table_bg_media(
    table_dir: Path,
    stem: str,
    pup_dir: Path | None,
    pup_is_generated: bool,
    media_index: dict[str, dict[str, list[Path]]],
) -> tuple[Path | None, str, str]:
    """Locate the best FullDMD background video or image for one 10.9 table.

    Returns ``(path, kind ["video"|"image"|""], source ["table-medias"|"fulldmd-pup"|"popmedia"|""])``.
    """
    medias_dir = table_dir / "medias"
    # 1. Check table's own medias/(ScoreView) * first (works even after POPMedia/10.8 removed)
    if medias_dir.is_dir():
        sv_videos: list[Path] = []
        sv_images: list[Path] = []
        try:
            for child in sorted(medias_dir.iterdir(), key=lambda p: p.name.casefold()):
                if not child.is_file():
                    continue
                low = child.name.casefold()
                if low.startswith("(scoreview)") or low.startswith("(fulldmd)"):
                    ext = child.suffix.lower()
                    if ext in NIX_VIDEO_EXT:
                        sv_videos.append(child)
                    elif ext in NIX_IMAGE_EXT:
                        sv_images.append(child)
        except OSError:
            pass
        if sv_videos:
            return sv_videos[0], "video", "table-medias"
        if sv_images:
            return sv_images[0], "image", "table-medias"

    # 2. Check existing migrator-generated FullDMD PuP-Pack or injected FullDMD_VPX109 bg.*
    if pup_dir is not None:
        sub_names = ("FullDMD", "FullDMD_VPX109") if pup_is_generated else ("FullDMD_VPX109",)
        for sub_name in sub_names:
            fd_dir = pup_dir / sub_name
            if fd_dir.is_dir():
                for child in sorted(fd_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if child.is_file() and child.suffix.lower() in NIX_VIDEO_EXT:
                        return child, "video", "fulldmd-pup"
                for child in sorted(fd_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if child.is_file() and child.suffix.lower() in NIX_IMAGE_EXT:
                        return child, "image", "fulldmd-pup"

    # 3. Check POPMedia (Menu, FullDMD) — prefer Menu/FullDMD (skip browsing-only DMD attract videos)
    table_media = media_index.get(stem.casefold()) or {}
    for folder in ("Menu", "FullDMD"):
        for folder_key, paths in table_media.items():
            if folder_key.casefold() != folder.casefold():
                continue
            for p in paths:
                if p.suffix.lower() in NIX_VIDEO_EXT:
                    return p, "video", "popmedia"
            for p in paths:
                if p.suffix.lower() in NIX_IMAGE_EXT:
                    return p, "image", "popmedia"

    # 4. Check existing table medias/(Nixie) * image as last resort for Static PNG
    if medias_dir.is_dir():
        try:
            for child in sorted(medias_dir.iterdir(), key=lambda p: p.name.casefold()):
                if child.is_file() and child.name.casefold().startswith("(nixie)") and child.suffix.lower() in NIX_IMAGE_EXT:
                    return child, "image", "table-medias"
        except OSError:
            pass

    return None, "", ""


def _read_existing_cutout(
    table_dir: Path,
    stem: str,
    rom: str,
    pup_dir: Path | None,
    ctx: Manage109Context,
) -> tuple[int, int, int, int, int, int]:
    """Recover the table's existing DMD cutout ``(cw, ch, x, y, w, h)``.

    Priority:
      1. ``<Table>.b2s-overlay.json`` sidecar (if present)
      2. Existing ``displays.pup`` in ``pup_dir`` (Screen 5 cutout in canvas space)
      3. Existing ``<Table>.nix`` ScoreView DMD rect
      4. ``DmdDevice.ini`` per-ROM override (if still available)
      5. Cabinet default 4:1 cutout from ``ctx.default_cutout``
    """
    cw, ch, dx, dy, dw, dh = ctx.default_cutout

    # 1. Existing .b2s-overlay.json sidecar
    sidecar = table_dir / f"{stem}{B2S_OVERLAY_SIDECAR_SUFFIX}"
    if sidecar.is_file():
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            canvas = meta.get("canvas")
            cut = meta.get("cutout")
            if (
                isinstance(canvas, list) and len(canvas) == 2
                and isinstance(cut, list) and len(cut) == 4
            ):
                return (int(canvas[0]), int(canvas[1]), int(cut[0]), int(cut[1]), int(cut[2]), int(cut[3]))
        except Exception:
            pass

    # 2. Existing displays.pup
    if pup_dir is not None:
        dp = pup_dir / "displays.pup"
        if dp.is_file():
            try:
                data = json.loads(dp.read_text(encoding="utf-8"))
                displays = (data.get("Displays") or data.get("displays")) if isinstance(data, dict) else None
                if isinstance(displays, list) and displays:
                    first = displays[0]
                    if all(k in first for k in ("X", "Y", "W", "H")):
                        ix, iy, iw, ih = int(first["X"]), int(first["Y"]), int(first["W"]), int(first["H"])
                        if iw > 0 and ih > 0:
                            return (cw, ch, ix, iy, iw, ih)
                    if all(k in first for k in ("x", "y", "w", "h")):
                        fx, fy, fw, fh = float(first["x"]), float(first["y"]), float(first["w"]), float(first["h"])
                        if fw > 0 and fh > 0 and fw <= 100.0 and fh <= 100.0:
                            return (
                                cw, ch,
                                round(fx / 100.0 * cw),
                                round(fy / 100.0 * ch),
                                round(fw / 100.0 * cw),
                                round(fh / 100.0 * ch),
                            )
            except Exception:
                pass

    # 3. Existing .nix layout
    nix_path = table_dir / f"{stem}.nix"
    if nix_path.is_file():
        try:
            m = _NIX_CANVAS_RE.search(read_text(nix_path))
            if m:
                vals = tuple(int(m.group(i)) for i in range(1, 7))
                if vals[0] > 0 and vals[1] > 0 and vals[4] > 0 and vals[5] > 0:
                    return vals  # type: ignore[return-value]
        except Exception:
            pass

    # 4. DmdDevice.ini per-ROM override (if still available)
    if ctx.dmd_overrides and rom:
        ov = ctx.dmd_overrides.get(rom.casefold()) or ctx.dmd_overrides.get(stem.casefold())
        if ov is not None:
            sv_plan = build_scoreview_override(
                ov, ctx.dmd_global, ctx.all_monitors, ctx.dmd_mon, ctx.dmd_origin
            )
            if sv_plan is not None and sv_plan.ini_values:
                try:
                    ox = int(sv_plan.ini_values["ScoreViewWndX"])
                    oy = int(sv_plan.ini_values["ScoreViewWndY"])
                    ow = int(sv_plan.ini_values["ScoreViewWidth"])
                    oh = int(sv_plan.ini_values["ScoreViewHeight"])
                    if ow > 0 and oh > 0:
                        return (cw, ch, ox, oy, ow, oh)
                except (KeyError, ValueError):
                    pass

    return (cw, ch, dx, dy, dw, dh)


def scan_109_tables(
    dest_tables: Path,
    ctx: Manage109Context,
    *,
    only: Sequence[str] = (),
) -> list[Table109Status]:
    """Inspect all migrated or newly-added table folders in ``dest_tables``."""
    only_set = {s.casefold() for s in only if s}
    results: list[Table109Status] = []

    for table_dir, vpx in discover_dest_tables(dest_tables):
        stem = vpx.stem
        if only_set and stem.casefold() not in only_set and table_dir.name.casefold() not in only_set:
            continue

        rom = ""
        uses_vpinmame = False
        is_native_pupdmd = False
        notes: list[str] = []
        try:
            script, _warns = extract_script(vpx, None)
            info = parse_script(script)
            rom = info.roms[0] if info.roms else ""
            uses_vpinmame = bool(info.uses_vpinmame)
            is_native_pupdmd = is_native_pupdmd_script(script, uses_vpinmame)
        except Exception as exc:
            notes.append(f"Script parse warning: {exc}")

        pup_dir, pup_is_generated = _find_table_pup_dir(table_dir)
        nix_path = table_dir / f"{stem}.nix"
        has_nix = nix_path.is_file()
        has_info = (table_dir / f"{stem}.info").is_file()

        medias_dir = table_dir / "medias"
        media_count = 0
        if medias_dir.is_dir():
            try:
                media_count = sum(1 for p in medias_dir.iterdir() if p.is_file())
            except OSError:
                media_count = 0

        # Inspect .directb2s for 3-screen ScoreView capability & overlay status
        b2s_path = table_dir / f"{stem}.directb2s"
        if not (b2s_path.is_file() and is_directb2s_file(b2s_path)):
            b2s_path = None

        b2s_overlay_state = "none"
        b2s_dmd_img_size: tuple[int, int] | None = None
        is_b2s_self_contained = False
        if b2s_path is not None:
            has_dmd_img, has_dmd_scores = directb2s_dmd_info(b2s_path)
            has_tail_ov = _directb2s_tail_has_overlay(b2s_path)
            sidecar_exists = (table_dir / f"{stem}{B2S_OVERLAY_SIDECAR_SUFFIX}").is_file()
            if has_tail_ov:
                b2s_overlay_state = "active" if sidecar_exists else "native"
            elif has_dmd_scores:
                is_b2s_self_contained = True
                b2s_overlay_state = "native"
            elif sidecar_exists:
                b2s_dmd_img_size = directb2s_dmd_image_size(b2s_path)
                b2s_overlay_state = "needs_reapply"
            elif has_dmd_img:
                img_sz = directb2s_dmd_image_size(b2s_path)
                b2s_dmd_img_size = img_sz
                if is_fullframe_b2s_dmd_image(img_sz) and not (pup_dir is not None and not pup_is_generated):
                    b2s_overlay_state = "eligible"

        # Check for unconverted encrypted .pac colorizations inside 10.9 vni/
        pac_files: list[Path] = []
        vni_root = table_dir / "vni"
        if vni_root.is_dir():
            try:
                vni_dirs = [vni_root] + [p for p in vni_root.iterdir() if p.is_dir()]
                for vd in vni_dirs:
                    vd_files = [p for p in vd.iterdir() if p.is_file()]
                    vd_pacs = [p for p in vd_files if p.suffix.casefold() == ".pac"]
                    has_vni_pair = any(p.suffix.casefold() == ".pal" for p in vd_files) and any(
                        p.suffix.casefold() in {".vni", ".fsq"} for p in vd_files
                    )
                    if vd_pacs and not has_vni_pair:
                        pac_files.extend(sorted(vd_pacs, key=lambda x: x.name.casefold()))
            except OSError:
                pass
        has_pac_only = bool(pac_files)

        bg_media, bg_kind, bg_source = _find_table_bg_media(
            table_dir, stem, pup_dir, pup_is_generated, ctx.media_index
        )

        # Classify current ScoreView / FullDMD mode
        needs_attention = False
        attention_reason = ""
        if pup_dir is not None and not pup_is_generated:
            ps = inspect_pup_screens(pup_dir)
            want_topper = bool(ps.has_active_topper and ctx.topper_on_sv)
            is_pure_bg_only = (not ps.has_active_scoreview) and (not want_topper)
            if is_pure_bg_only:
                if ps.has_injected_bg:
                    scoreview_mode = "pup-video"
                    notes.append(f"Backglass PuP-Pack ({pup_dir.name}) + injected FullDMD ({ps.injected_bg_file})")
                    if ps.injected_bg_invalid:
                        needs_attention = True
                        attention_reason = "Injected FullDMD targets remapped Screen 5 (re-apply Animated Video to move to Screen 1)"
                    elif has_nix and is_migrator_generated_nix(table_dir / f"{stem}.nix"):
                        needs_attention = True
                        attention_reason = "Stale migrator .nix alongside FullDMD PuP background (re-apply Animated Video to clean up)"
                elif has_nix:
                    scoreview_mode = "nix"
                    notes.append(f"Backglass PuP-Pack ({pup_dir.name}) + Static .nix ScoreView")
                else:
                    scoreview_mode = "plain"
                    notes.append(f"Backglass-only PuP-Pack ({pup_dir.name})")
                    if bg_media is not None:
                        needs_attention = True
                        attention_reason = "Backglass-only PuP-Pack has no ScoreView background (choose Animated Video or Static .nix)"
            else:
                scoreview_mode = "pup-real"
                if ps.has_injected_bg:
                    notes.append(f"PuP-Pack ScoreView background injected ({ps.injected_bg_file})")
                if is_native_pupdmd and is_migrator_generated_displays_pup(pup_dir / "displays.pup"):
                    needs_attention = True
                    attention_reason = "Native PuPDMD original has stale generated displays.pup (click Patch)"
                elif not is_native_pupdmd and not (pup_dir / "displays.pup").is_file():
                    needs_attention = True
                    attention_reason = "Real PuP-Pack missing displays.pup"
                elif (
                    (ps.scoreview_is_popup_only or (not ps.has_active_scoreview and want_topper))
                    and not is_native_pupdmd
                    and not ps.has_injected_bg
                    and bg_media is not None
                ):
                    needs_attention = True
                    attention_reason = "PuP-Pack needs ScoreView background behind Topper/popups (click Patch)"
                elif has_nix and is_migrator_generated_nix(table_dir / f"{stem}.nix"):
                    needs_attention = True
                    attention_reason = "Stale migrator .nix alongside PuP-Pack ScoreView (click Patch to clean up)"
        elif b2s_overlay_state == "active":
            scoreview_mode = "b2s-overlay"
        elif b2s_overlay_state == "native" or is_b2s_self_contained:
            scoreview_mode = "b2s-native"
        elif b2s_overlay_state in {"needs_reapply", "eligible"}:
            scoreview_mode = "b2s-needs-overlay"
            needs_attention = True
            attention_reason = (
                "Updated .directb2s missing saved DMD overlay (click Re-apply)"
                if b2s_overlay_state == "needs_reapply"
                else "3-screen B2S speaker panel without ScoreView <DMD> overlay"
            )
        elif pup_dir is not None and pup_is_generated:
            scoreview_mode = "pup-video"
        elif has_nix:
            scoreview_mode = "nix"
        else:
            scoreview_mode = "plain"

        if has_pac_only and not needs_attention:
            needs_attention = True
            attention_reason = "Encrypted .pac colorization needs conversion to .pal/.vni"

        lp_cnt, lp_max, lp_rel = check_tree_path_lengths(table_dir)
        if lp_cnt > 0:
            notes.append(format_path_length_warning(lp_cnt, lp_max, lp_rel))
            if not needs_attention:
                needs_attention = True
                attention_reason = f"{lp_cnt} file(s) exceed Windows 260-char path limit (max {lp_max} chars)"

        in_popper_109: bool | None = None
        if ctx.popper_109_stems is not None:
            in_popper_109 = stem.casefold() in ctx.popper_109_stems

        results.append(
            Table109Status(
                stem=stem,
                table_dir=table_dir,
                vpx=vpx,
                rom=rom,
                uses_vpinmame=uses_vpinmame,
                is_native_pupdmd=is_native_pupdmd,
                scoreview_mode=scoreview_mode,
                b2s_overlay_state=b2s_overlay_state,
                b2s_path=b2s_path,
                b2s_dmd_img_size=b2s_dmd_img_size,
                pup_dir=pup_dir,
                pup_is_generated=pup_is_generated,
                has_nix=has_nix,
                has_info=has_info,
                has_pac_only=has_pac_only,
                pac_files=pac_files,
                long_path_count=lp_cnt,
                max_path_len=lp_max,
                media_count=media_count,
                bg_media=bg_media,
                bg_media_kind=bg_kind,
                bg_media_source=bg_source,
                in_popper_109=in_popper_109,
                needs_attention=needs_attention,
                attention_reason=attention_reason,
                notes=notes,
            )
        )

    return results


def _plan_ini_merge(
    table_dir: Path,
    stem: str,
    section: str,
    values: dict[str, str],
    note: str,
) -> Transfer | None:
    """Create a ``CREATE`` or ``UPDATE`` Transfer for ``<TableName>.ini`` if keys differ."""
    ini_path = table_dir / f"{stem}.ini"
    if ini_path.is_file():
        if ini_section_matches(ini_path, section, values):
            return None
        return Transfer(
            action="UPDATE",
            source=None,
            dest=ini_path,
            kind="ini",
            note=note,
            merge_sections=[(section, dict(values), note)],
            already_exists=True,
        )
    # Don't create a brand-new .ini if all values are pure deletions
    non_del = {k: v for k, v in values.items() if v != INI_DELETE_KEY}
    if not non_del:
        return None
    merged = merge_ini_section(None, section, non_del, header_comment=note)
    return Transfer(
        action="CREATE",
        source=None,
        dest=ini_path,
        kind="ini",
        note=note,
        payload=merged.encode("utf-8"),
    )


def plan_109_display_actions(
    tables: Sequence[Table109Status],
    ctx: Manage109Context,
    *,
    fulldmd_mode: str = "pup-video",
    stems: Sequence[str] = (),
    mode_overrides: dict[str, str] | None = None,
) -> list[TablePlan]:
    """Build exact per-file ``Transfer`` plans to apply display / FullDMD setup on 10.9 tables.

    Handles:
      - Active full-frame 3-screen B2S tables -> embeds ``<Displays><DMD Target="ScoreView">`` + sidecar + ``Priority.B2S = 40``
      - Real PuP-Pack tables -> ``displays.pup`` + virtual Topper / Screen 5 background patches + ``Priority.PUP = 40``
      - All other tables -> switches FullDMD cleanly to ``pup-video``, ``nix``, or ``none``
        (per-table ``mode_overrides`` map ``{stem: mode}`` takes precedence over ``fulldmd_mode``)
    """
    default_mode = normalize_fulldmd_mode(fulldmd_mode)
    ov_map = {k.casefold(): normalize_fulldmd_mode(v) for k, v in (mode_overrides or {}).items() if k}
    stem_filter = {s.casefold() for s in stems if s}
    if not stem_filter and ov_map:
        stem_filter = set(ov_map.keys())
    plans: list[TablePlan] = []

    for tbl in tables:
        if stem_filter and tbl.stem.casefold() not in stem_filter:
            continue
        mode = ov_map.get(tbl.stem.casefold(), default_mode)
        plan = TablePlan(stem=tbl.stem, vpx=tbl.vpx, dest_dir=tbl.table_dir, rom=tbl.rom or None)
        tdir = tbl.table_dir
        cw, ch, dx, dy, dw, dh = _read_existing_cutout(tdir, tbl.stem, tbl.rom, tbl.pup_dir, ctx)
        cutout = (dx, dy, dw, dh)

        # Case 1: Real PuP-Pack (not migrator-generated) — uses shared scoreview.py rules
        deferred_unpatch_trs: list[Transfer] = []
        if tbl.pup_dir is not None and not tbl.pup_is_generated:
            ps = inspect_pup_screens(tbl.pup_dir)
            preserve_vid_real = (
                tbl.bg_media
                if (
                    tbl.bg_media is not None
                    and tbl.bg_media_kind == "video"
                    and tbl.bg_media_source == "fulldmd-pup"
                    and mode in {"nix", "none"}
                )
                else None
            )
            if preserve_vid_real is not None:
                plan.transfers.extend(
                    build_fulldmd_cleanup_transfers(
                        tdir,
                        tbl.stem,
                        remove_pup=False,
                        remove_nix=False,
                        preserve_video_src=preserve_vid_real,
                    )
                )
            pup_trs, _dn, _pn, did_sv = build_real_pup_scoreview_transfers(
                tbl.pup_dir,
                tbl.pup_dir,
                ps,
                is_native_pupdmd=tbl.is_native_pupdmd,
                cutout=cutout,
                topper_custompos=ctx.topper_on_sv,
                bg_video=tbl.bg_media if tbl.bg_media_kind == "video" else None,
                bg_static_img=tbl.bg_media if tbl.bg_media_kind == "image" else None,
                existing_nix_png=tdir / "medias" / f"(Nixie) {tbl.stem}.png",
                ffmpeg_path=ctx.ffmpeg,
                bg_mode=mode,
                force_update=True,
                skip_unchanged=True,
            )
            if did_sv:
                plan.transfers.extend(pup_trs)
                ini_tr = _plan_ini_merge(tdir, tbl.stem, "ScoreView", PUP_SCOREVIEW_INI_SETTINGS, "VPX 10.9 PuP ScoreView priority")
                if ini_tr is not None:
                    plan.transfers.append(ini_tr)
                plan.transfers.extend(
                    build_fulldmd_cleanup_transfers(
                        tdir,
                        tbl.stem,
                        remove_pup=False,
                        remove_nix=True,
                        only_migrator_nix=True,
                        reason_suffix=" (superseded by PuP-Pack ScoreView)",
                    )
                )
                if plan.transfers:
                    plans.append(plan)
                continue
            # Pure backglass-only PuP-Pack in 'nix' or 'none' mode (or no video): defer unpatch/REMOVE
            # until after Case 4 runs EXTRACT/COPY so source media inside FullDMD_VPX109 is still on disk.
            deferred_unpatch_trs = pup_trs

        # Case 2: Active full-frame 3-screen .directb2s (eligible or needs_reapply) — uses shared scoreview.py rules
        if tbl.b2s_path is not None and tbl.b2s_overlay_state in {"eligible", "needs_reapply"} and tbl.b2s_dmd_img_size:
            sidecar_dest = tdir / f"{tbl.stem}{B2S_OVERLAY_SIDECAR_SUFFIX}"
            ov_trs, _scaled, _dots = build_b2s_overlay_transfers(
                tbl.b2s_path,
                sidecar_dest,
                (cw, ch),
                cutout,
                tbl.b2s_dmd_img_size,
                force_update=True,
                skip_unchanged=True,
            )
            plan.transfers.extend(ov_trs)
            ini_tr = _plan_ini_merge(tdir, tbl.stem, "ScoreView", B2S_SCOREVIEW_INI_SETTINGS, "3-screen B2S ScoreView priority")
            if ini_tr is not None:
                plan.transfers.append(ini_tr)
            plan.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    tdir,
                    tbl.stem,
                    remove_pup=True,
                    remove_nix=True,
                    reason_suffix=" (superseded by 3-screen B2S overlay)",
                )
            )
            if plan.transfers:
                plans.append(plan)
            continue

        # Case 3: Native / already-active 3-screen B2S -> leave untouched
        if tbl.b2s_overlay_state in {"active", "native"}:
            continue

        # Case 4: Standard table -> apply requested FullDMD mode (pup-video | nix | none) via shared scoreview.py
        effective_mode = mode
        if effective_mode == "pup-video":
            if not tbl.rom or tbl.bg_media is None or tbl.bg_media_kind != "video":
                effective_mode = "nix" if tbl.bg_media is not None else "none"

        preserve_vid = (
            tbl.bg_media
            if (tbl.bg_media is not None and tbl.bg_media_kind == "video" and tbl.bg_media_source == "fulldmd-pup")
            else None
        )

        if effective_mode == "pup-video" and tbl.bg_media is not None and tbl.rom and not (tbl.pup_dir is not None and not tbl.pup_is_generated):
            pup_target = tdir / "pupvideos" / tbl.rom
            plan.transfers.extend(
                build_fulldmd_pup_transfers(
                    pup_target,
                    tbl.bg_media,
                    cutout,
                    force_update=True,
                    skip_unchanged=True,
                )
            )
            ini_tr = _plan_ini_merge(tdir, tbl.stem, "ScoreView", PUP_SCOREVIEW_INI_SETTINGS, "VPX 10.9 FullDMD PuP ScoreView priority")
            if ini_tr is not None:
                plan.transfers.append(ini_tr)
            plan.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    tdir,
                    tbl.stem,
                    remove_pup=False,
                    remove_nix=True,
                    only_migrator_nix=True,
                    reason_suffix=" (switched to Animated Video)",
                )
            )

        elif effective_mode == "nix" and tbl.bg_media is not None:
            nix_trs, nix_warns, nix_ok = build_nix_layout_transfers(
                tdir,
                tbl.stem,
                (cw, ch),
                cutout,
                static_img=tbl.bg_media if tbl.bg_media_kind == "image" else None,
                video_bg=tbl.bg_media if tbl.bg_media_kind == "video" else None,
                ffmpeg_path=ctx.ffmpeg,
                force_update=True,
                skip_unchanged=True,
            )
            plan.warnings.extend(nix_warns)
            if nix_ok:
                if preserve_vid is not None:
                    plan.transfers.extend(
                        build_fulldmd_cleanup_transfers(
                            tdir,
                            tbl.stem,
                            remove_pup=False,
                            remove_nix=False,
                            preserve_video_src=preserve_vid,
                        )
                    )
                plan.transfers.extend(nix_trs)
                plan.transfers.extend(
                    build_fulldmd_cleanup_transfers(
                        tdir,
                        tbl.stem,
                        remove_pup=True,
                        remove_nix=False,
                        reason_suffix=" (switched to Static PNG)",
                    )
                )
                ini_tr = _plan_ini_merge(tdir, tbl.stem, "ScoreView", NIXIE_SCOREVIEW_INI_SETTINGS, "Prioritize Nixie static FullDMD layout on ScoreView")
                if ini_tr is not None:
                    plan.transfers.append(ini_tr)

        else:
            plan.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    tdir,
                    tbl.stem,
                    remove_pup=True,
                    remove_nix=True,
                    only_migrator_nix=True,
                    preserve_video_src=preserve_vid,
                    reason_suffix=" (FullDMD set to Off)",
                )
            )
            ini_tr = _plan_ini_merge(tdir, tbl.stem, "ScoreView", PLAIN_SCOREVIEW_INI_CLEANUP, "Clear Priority.PUP / Priority.Nixie (FullDMD set to Off)")
            if ini_tr is not None:
                plan.transfers.append(ini_tr)

        if deferred_unpatch_trs:
            plan.transfers.extend(deferred_unpatch_trs)

        if plan.transfers or plan.warnings:
            plans.append(plan)

    return plans


def execute_109_plans(
    plans: Sequence[TablePlan], *, dry_run: bool = False, pac_key: str = ""
) -> dict[str, Any]:
    """Execute ``plan_109_display_actions`` or PAC plans using the shared ``execute_transfer`` engine."""
    counts = {"copied": 0, "created": 0, "updated": 0, "extracted": 0, "removed": 0, "skipped": 0, "failed": 0}
    details: list[dict[str, Any]] = []

    for plan in plans:
        tbl_items: list[dict[str, Any]] = []
        for tr in plan.transfers:
            try:
                status = execute_transfer(tr, dry_run=dry_run, pac_key=pac_key)
                tr.status = status
                if status in {"copied", "linked", "moved"}:
                    counts["copied"] += 1
                elif status == "created":
                    counts["created"] += 1
                elif status == "updated":
                    counts["updated"] += 1
                elif status == "extracted":
                    counts["extracted"] += 1
                elif status == "removed":
                    counts["removed"] += 1
                elif status == "planned":
                    pass
                else:
                    counts["skipped"] += 1
            except Exception as exc:
                tr.status = f"failed: {exc}"
                counts["failed"] += 1
            tbl_items.append(
                {
                    "action": tr.action,
                    "kind": tr.kind,
                    "dest": str(tr.dest),
                    "name": tr.dest.name,
                    "note": tr.note,
                    "status": tr.status,
                }
            )
        details.append({"stem": plan.stem, "items": tbl_items, "warnings": list(plan.warnings)})

    return {"dry_run": dry_run, "counts": counts, "tables": details}


def manage_109_b2s_overlays_action(
    dest_tables: Path,
    action: str,
    *,
    ctx: Manage109Context | None = None,
    stems: Sequence[str] = (),
    dry_run: bool = True,
) -> dict[str, Any]:
    """Re-apply (including brand-new eligible 3-screen B2S tables) or remove B2S ScoreView overlays."""
    res = manage_b2s_overlays(dest_tables, action, only=stems, dry_run=dry_run)
    # On 'reapply', also catch brand-new eligible 3-screen .directb2s tables that don't have a sidecar yet
    if action == "reapply" and ctx is not None:
        scanned = scan_109_tables(dest_tables, ctx, only=stems)
        new_eligible = [t for t in scanned if t.b2s_overlay_state == "eligible"]
        if new_eligible:
            plans = plan_109_display_actions(new_eligible, ctx, fulldmd_mode="none")
            exec_res = execute_109_plans(plans, dry_run=dry_run)
            prefix = "WOULD APPLY" if dry_run else "APPLIED"
            for item in exec_res["tables"]:
                res.setdefault("details", []).append(
                    f"{prefix} {item['stem']}: new 3-screen B2S ScoreView overlay embedded + sidecar created"
                )
            counts = res.setdefault("counts", {})
            counts["applied"] = int(counts.get("applied", 0)) + len(new_eligible)
    return res


def plan_109_pac_conversion(
    tables: Sequence[Table109Status],
    *,
    remove_pac: bool = False,
) -> list[TablePlan]:
    """Plan in-place ``.pac`` -> ``.pal`` + ``.vni`` conversion for VPX 10.9 tables."""

    plans: list[TablePlan] = []
    for tbl in tables:
        if not tbl.pac_files:
            continue
        plan = TablePlan(stem=tbl.stem, vpx=tbl.vpx, dest_dir=tbl.table_dir)
        by_dir: dict[Path, list[Path]] = {}
        for pac in tbl.pac_files:
            by_dir.setdefault(pac.parent, []).append(pac)
        for folder, pacs in by_dir.items():
            if len(pacs) > 1:
                plan.warnings.append(
                    f"vni folder {folder.name} has multiple .pac files ({len(pacs)}); skipped"
                )
                continue
            pac = pacs[0]
            base_name = (
                folder.name
                if folder.name.casefold() != "vni"
                else (tbl.rom or pac.stem)
            )
            plan.transfers.append(
                Transfer(
                    action="EXTRACT",
                    source=pac,
                    dest=folder / f"{base_name}.vni",
                    kind="pac_convert",
                    note=f"decrypt {pac.name} -> {base_name}.pal + {base_name}.vni",
                )
            )
            if remove_pac:
                plan.transfers.append(
                    Transfer(
                        action="REMOVE",
                        source=None,
                        dest=pac,
                        kind="pac_cleanup",
                        note=f"remove converted {pac.name} from 10.9 folder",
                    )
                )
        if plan.transfers or plan.warnings:
            plans.append(plan)
    return plans


def manage_109_convert_pac_action(
    dest_tables: Path,
    pac_key: str,
    *,
    stems: Sequence[str] = (),
    remove_pac: bool = False,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Convert encrypted ``.pac`` colorizations inside ``dest_tables`` using ``tools/pac_convert.py``."""

    from .pac_bridge import find_pac_converter, validate_pac_key

    norm_key = validate_pac_key(pac_key)
    if find_pac_converter() is None:
        raise RuntimeError("PAC converter helper tools/pac_convert.py was not found")
    ctx = build_manage109_context(dest_tables)
    scanned = scan_109_tables(dest_tables, ctx, only=stems)
    plans = plan_109_pac_conversion(scanned, remove_pac=remove_pac)
    return execute_109_plans(plans, dry_run=dry_run, pac_key=norm_key)
