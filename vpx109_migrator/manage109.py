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

import csv
import json
import mimetypes
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from .diagnostics import apply_vpx109_ini_fixes, find_vpx109_ini, inspect_vpx109_ini, read_ini_values
from .discovery import BUILTIN_VPM_ALIASES, select_prefix_rom_zip
from .displays import (
    B2S_OVERLAY_SIDECAR_SUFFIX,
    B2SPRO_SETTINGS_KEYS,
    DEFAULT_NODMD_IMG_STEM,
    INI_DELETE_KEY,
    B2sInspectResult,
    DisplayMonitor,
    DmdDeviceOverride,
    NixieDefaultsStatus,
    _atomic_write_bytes,
    _directb2s_tail_has_overlay,
    b2spro_displays_xml_path,
    build_scoreview_override,
    detect_table_colorization,
    detect_windows_monitors,
    directb2s_dmd_image_size,
    directb2s_dmd_info,
    directb2s_inspect,
    find_ffmpeg,
    find_vpx109_builtin_nixie_layouts,
    ini_section_matches,
    inspect_nixie_layout_folder,
    is_b2spro_enabled_in_ini,
    is_b2spro_path,
    load_dmddevice_overrides,
    load_pinup_monitors,
    load_pinup_topper_on_scoreview,
    load_vpx109_display_origins,
    manage_b2s_overlays,
    merge_ini_section,
    nix_relative_image_path,
    render_nix_layout,
    render_vpmu_nix_layout,
    resolve_cabinet_monitors,
    resolve_default_dmd_cutout,
    resolve_nixie_layout_folder,
    sync_nixie_layout_folder,
)
from .executor import execute_transfer
from .models import (
    DirCache,
    NIX_IMAGE_EXT,
    NIX_VIDEO_EXT,
    ScriptInfo,
    TablePlan,
    Transfer,
    _find_child_ci,
    check_tree_path_lengths,
    format_path_length_warning,
    is_directb2s_file,
    normalize_cabinet_profile,
    read_text,
)
from .planner import discover_dest_tables, index_media
from .popper import (
    load_custom_dmd_presets,
    load_migration_state,
    load_popper_109_status,
    save_migration_state,
)
from .vps import (
    VpsCatalog,
    _compare_version_tuples,
    _parse_version_tuple,
    default_vps_cache_dir,
    evaluate_table_vps_status,
    format_info_title,
    is_vps_vpmu_entry,
    normalize_vps_sync_fields,
    read_info_vps_fields,
    write_info_vps_link,
)
from .pup import (
    FULLDMD_PUP_MARKER,
    PupScreensInfo,
    _dir_has_real_files,
    inspect_pup_screens,
    normalize_fulldmd_mode,
    render_pup_displays_json,
)
from .scoreview import (
    B2S_BACKGLASS_INI_SETTINGS,
    B2S_SCOREVIEW_INI_SETTINGS,
    GLOBAL_DEFAULT_SCOREVIEW_INI_CLEANUP,
    NIXIE_SCOREVIEW_INI_SETTINGS,
    PLAIN_SCOREVIEW_INI_CLEANUP,
    PUP_BACKGLASS_INI_CLEANUP,
    PUP_SCOREVIEW_INI_SETTINGS,
    build_b2s_overlay_transfers,
    build_fulldmd_cleanup_transfers,
    build_fulldmd_pup_transfers,
    build_nix_layout_transfers,
    build_real_pup_scoreview_transfers,
    ini_needs_b2s_backglass_fix,
    ini_needs_b2s_scoreview_fix,
    ini_needs_pup_scoreview_fix,
    is_custom_scoreview_nix,
    is_fullframe_b2s_dmd_image,
    is_migrator_generated_displays_pup,
    is_migrator_generated_nix,
    is_native_pupdmd_script,
    plan_scoreview_setup,
    resolve_display_policy,
)
from .script_parser import (
    extract_script,
    merge_included_scripts,
    parse_script,
    select_script_rom,
    table_has_dmd,
)

_NIX_CANVAS_RE = re.compile(
    r"(?is)\bScoreView:\s.*?Width:\s*(\d+)\s+Height:\s*(\d+).*?DMD:\s.*?X:\s*(\d+)\s+Y:\s*(\d+)\s+Width:\s*(\d+)\s+Height:\s*(\d+)"
)
_NIX_YAML_BLOCK_RE = re.compile(r"(?m)^\s*-\s*ScoreView\b")
_NIX_WIDTH_RE = re.compile(r"(?m)^\s*Width:\s*(\d+)\b")
_NIX_HEIGHT_RE = re.compile(r"(?m)^\s*Height:\s*(\d+)\b")
_NIX_IMAGE_RE = re.compile(r"(?m)^\s*Image:\s*(.+?)\s*$")
_NIX_DMD_RECT_RE = re.compile(r"(?is)-\s*DMD\s*:\s*.*?Rect\s*:\s*\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]")
_B2S_DMD_TAG_RE = re.compile(r"(?is)<DMD\b[^>]*Target\s*=\s*[\"']ScoreView[\"'][^>]*/?>")
_XML_ATTR_INT_RE = re.compile(r"(?i)\b([XYWH])\s*=\s*[\"'](\d+)[\"']")


_NIX_BG_SOURCE_RE = re.compile(r"(?im)^\s*#\s*bg-source\s*:\s*([A-Za-z0-9_-]+)\s*$")
_NIX_DMD_RECT_HDR_RE = re.compile(r"(?im)^\s*#\s*dmd-rect\s*:\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*$")
_NIX_HAS_PICTURE_RE = re.compile(r"(?im)^\s*-\s*Picture\s*:")
_NIX_HAS_DMD_RE = re.compile(r"(?im)^\s*-\s*DMD\s*:")
_NIX_HAS_SCREEN_RE = re.compile(r"(?im)^\s*-\s*Screen\s*:")


def _read_nix_meta(nix_path: Path) -> tuple[bool, bool, str]:
    """Return ``(has_dmd, has_picture, bg_source)`` from a ``.nix`` layout file."""
    if not nix_path.is_file():
        return False, False, ""
    try:
        text = read_text(nix_path)
    except OSError:
        return False, False, ""
    has_dmd = bool(_NIX_HAS_DMD_RE.search(text) or _NIX_HAS_SCREEN_RE.search(text))
    has_pic = bool(_NIX_HAS_PICTURE_RE.search(text))
    m_src = _NIX_BG_SOURCE_RE.search(text)
    bg_src = m_src.group(1).strip().casefold() if m_src else ("table" if has_pic else "plain-dmd")
    return has_dmd, has_pic, bg_src


def _read_nix_picture_info(nix_path: Path) -> tuple[int, int, str] | None:
    """Parse ``(canvas_w, canvas_h, bg_rel)`` from any ``.nix`` layout (including Picture-only layouts)."""
    if not nix_path.is_file():
        return None
    try:
        text = read_text(nix_path)
    except OSError:
        return None
    mw = _NIX_WIDTH_RE.search(text)
    mh = _NIX_HEIGHT_RE.search(text)
    mi = _NIX_IMAGE_RE.search(text)
    if not mi:
        return None
    cw = int(mw.group(1)) if mw else 1920
    ch = int(mh.group(1)) if mh else 1080
    bg_rel = mi.group(1).strip()
    if cw > 0 and ch > 0 and bg_rel:
        return (cw, ch, bg_rel)
    return None


def _read_nix_dmd_info(nix_path: Path) -> tuple[int, int, int, int, int, int, str] | None:
    """Parse ``(canvas_w, canvas_h, x, y, w, h, bg_rel)`` from a Nixie ``.nix`` layout.

    Honors an explicit ``# dmd-rect: X,Y,W,H`` header comment when present; otherwise selects
    the largest-area ``- ScoreView`` DMD block so non-4:1 layouts (e.g. 8:1 Data East 128x16
    or 3:1 192x64) read back their unshrunk rect instead of the 4:1 block.
    """
    if not nix_path.is_file():
        return None
    try:
        text = read_text(nix_path)
    except OSError:
        return None
    m_hdr = _NIX_DMD_RECT_HDR_RE.search(text)
    hdr_rect: tuple[int, int, int, int] | None = None
    if m_hdr:
        hx, hy, hw, hh = (int(m_hdr.group(i)) for i in range(1, 5))
        if hw > 0 and hh > 0:
            hdr_rect = (hx, hy, hw, hh)
    starts = [m.start() for m in _NIX_YAML_BLOCK_RE.finditer(text)]
    if starts:
        starts.append(len(text))
        best: tuple[int, int, int, int, int, int, str] | None = None
        best_area = -1
        for i in range(len(starts) - 1):
            block = text[starts[i] : starts[i + 1]]
            mw = _NIX_WIDTH_RE.search(block)
            mh = _NIX_HEIGHT_RE.search(block)
            mr = _NIX_DMD_RECT_RE.search(block)
            if not (mw and mh and mr):
                continue
            cw, ch = int(mw.group(1)), int(mh.group(1))
            rx, ry, rw, rh = int(mr.group(1)), int(mr.group(2)), int(mr.group(3)), int(mr.group(4))
            if cw >= 400 and ch >= 200 and rw > 0 and rh > 0:
                mi = _NIX_IMAGE_RE.search(block)
                bg_rel = mi.group(1).strip() if mi else ""
                if hdr_rect is not None:
                    return (cw, ch, hdr_rect[0], hdr_rect[1], hdr_rect[2], hdr_rect[3], bg_rel)
                area = rw * rh
                if area > best_area:
                    best_area = area
                    best = (cw, ch, rx, ry, rw, rh, bg_rel)
        if best is not None:
            return best
    m_old = _NIX_CANVAS_RE.search(text)
    if m_old:
        vals = tuple(int(m_old.group(i)) for i in range(1, 7))
        if vals[0] > 0 and vals[1] > 0 and vals[4] > 0 and vals[5] > 0:
            mi = _NIX_IMAGE_RE.search(text)
            if hdr_rect is not None:
                return (vals[0], vals[1], hdr_rect[0], hdr_rect[1], hdr_rect[2], hdr_rect[3], mi.group(1).strip() if mi else "")
            return (vals[0], vals[1], vals[2], vals[3], vals[4], vals[5], mi.group(1).strip() if mi else "")
    return None


def _parse_b2s_dmd_rect_from_text(text: str) -> tuple[int, int, int, int] | None:
    """Extract ``(X, Y, W, H)`` from ``<DMD Target="ScoreView" .../>`` in XML text."""
    m = _B2S_DMD_TAG_RE.search(text)
    if not m:
        return None
    attrs = {k.upper(): int(v) for k, v in _XML_ATTR_INT_RE.findall(m.group(0))}
    if all(k in attrs for k in ("X", "Y", "W", "H")) and attrs["W"] > 0 and attrs["H"] > 0:
        return (attrs["X"], attrs["Y"], attrs["W"], attrs["H"])
    return None


def _read_tail_b2s_dmd_rect(path: Path) -> tuple[int, int, int, int] | None:
    """Read ``(X, Y, W, H)`` from the tail of a ``.directb2s`` or ``.B2SPro`` XML file."""
    if not path.is_file():
        return None
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > 16384:
                fh.seek(size - 16384)
            tail = fh.read().decode("utf-8", errors="ignore")
    except OSError:
        return None
    return _parse_b2s_dmd_rect_from_text(tail)


def _read_b2s_dmd_rect(b2s_path: Path) -> tuple[int, int, int, int] | None:
    """Read ``(X, Y, W, H)`` from ``<DMD Target="ScoreView" .../>``.

    For ``.B2SPro`` files, follows ``B2S-Pro-Plugin``'s exact 3-step lookup order:
      1) ``<name>.B2SPro.displays.xml`` sidecar
      2) tail of ``<name>.B2SPro`` itself
      3) tail of same-stem ``<name>.directb2s`` in the same folder
    """
    if not b2s_path.is_file():
        return None
    if is_b2spro_path(b2s_path):
        displays_sidecar = b2spro_displays_xml_path(b2s_path)
        if displays_sidecar.is_file():
            try:
                rect = _parse_b2s_dmd_rect_from_text(read_text(displays_sidecar))
                if rect is not None:
                    return rect
            except OSError:
                pass
        rect = _read_tail_b2s_dmd_rect(b2s_path)
        if rect is not None:
            return rect
        same_stem_b2s = _find_child_ci(b2s_path.parent, f"{b2s_path.stem}.directb2s", want_dir=False)
        if same_stem_b2s is not None and same_stem_b2s.is_file():
            return _read_tail_b2s_dmd_rect(same_stem_b2s)
        return None
    return _read_tail_b2s_dmd_rect(b2s_path)


def _read_pup_dmd_rect(pup_dir: Path, cw: int, ch: int) -> tuple[int, int, int, int] | None:
    """Read ``(x, y, w, h)`` in canvas pixel coordinates from ``pup_dir/displays.pup``."""
    dp = pup_dir / "displays.pup"
    if not dp.is_file():
        return None
    try:
        data = json.loads(dp.read_text(encoding="utf-8"))
        displays = (data.get("Displays") or data.get("displays")) if isinstance(data, dict) else None
        if isinstance(displays, list) and displays:
            first = displays[0]
            if all(k in first for k in ("X", "Y", "W", "H")):
                ix, iy, iw, ih = int(first["X"]), int(first["Y"]), int(first["W"]), int(first["H"])
                if iw > 0 and ih > 0:
                    return (ix, iy, iw, ih)
            if all(k in first for k in ("x", "y", "w", "h")):
                fx, fy, fw, fh = float(first["x"]), float(first["y"]), float(first["w"]), float(first["h"])
                if fw > 0 and fh > 0 and fw <= 100.0 and fh <= 100.0:
                    return (
                        round(fx / 100.0 * cw),
                        round(fy / 100.0 * ch),
                        round(fw / 100.0 * cw),
                        round(fh / 100.0 * ch),
                    )
    except Exception:
        pass
    return None


SCAN_META_CACHE_SCHEMA = 2
SCAN_META_CACHE_FILENAME = "scan_meta_cache.json"
SCAN_SNAPSHOT_CACHE_SCHEMA = 4
SCAN_SNAPSHOT_CACHE_FILENAME = "scan_snapshot_cache.json"
_PUP_FP_CONTROL_FILES = (
    "screens.pup",
    "playlists.pup",
    "triggers.pup",
    "displays.pup",
    FULLDMD_PUP_MARKER,
)


def default_scan_cache_path(dest_tables: Path) -> Path:
    """Return ``<dest_tables.parent>/_cache/scan_meta_cache.json``."""
    return default_vps_cache_dir(dest_tables) / SCAN_META_CACHE_FILENAME


def default_scan_snapshot_path(dest_tables: Path) -> Path:
    """Return ``<dest_tables.parent>/_cache/scan_snapshot_cache.json``."""
    return default_vps_cache_dir(dest_tables) / SCAN_SNAPSHOT_CACHE_FILENAME


def _load_scan_meta_cache(dest_tables: Path) -> dict[str, dict[str, Any]]:
    """Load persisted ``.vpx`` and ``.directb2s`` scan metadata keyed by relative path."""
    path = default_scan_cache_path(dest_tables)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"vpx": {}, "b2s": {}}
    if not isinstance(raw, dict) or raw.get("schema") != SCAN_META_CACHE_SCHEMA:
        return {"vpx": {}, "b2s": {}}
    vpx_map = raw.get("vpx")
    b2s_map = raw.get("b2s")
    return {
        "vpx": dict(vpx_map) if isinstance(vpx_map, dict) else {},
        "b2s": dict(b2s_map) if isinstance(b2s_map, dict) else {},
    }


def _save_scan_meta_cache(dest_tables: Path, cache: dict[str, dict[str, Any]]) -> None:
    """Atomically persist scan metadata cache; ignore errors on read-only destinations."""
    path = default_scan_cache_path(dest_tables)
    payload = {
        "schema": SCAN_META_CACHE_SCHEMA,
        "vpx": cache.get("vpx") or {},
        "b2s": cache.get("b2s") or {},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(path, json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    except OSError:
        pass


def _load_scan_snapshot_cache(dest_tables: Path) -> dict[str, Any]:
    """Load persisted per-table ``Table109Status`` snapshot cache."""
    path = default_scan_snapshot_path(dest_tables)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": SCAN_SNAPSHOT_CACHE_SCHEMA, "context_sig": None, "tables": {}}
    if not isinstance(raw, dict) or raw.get("schema") != SCAN_SNAPSHOT_CACHE_SCHEMA:
        return {"schema": SCAN_SNAPSHOT_CACHE_SCHEMA, "context_sig": None, "tables": {}}
    tbls = raw.get("tables")
    return {
        "schema": SCAN_SNAPSHOT_CACHE_SCHEMA,
        "context_sig": raw.get("context_sig") if isinstance(raw.get("context_sig"), dict) else None,
        "tables": dict(tbls) if isinstance(tbls, dict) else {},
    }


def _save_scan_snapshot_cache(dest_tables: Path, snap: dict[str, Any]) -> None:
    """Atomically persist per-table scan snapshot cache; ignore read-only errors."""
    path = default_scan_snapshot_path(dest_tables)
    payload = {
        "schema": SCAN_SNAPSHOT_CACHE_SCHEMA,
        "context_sig": snap.get("context_sig"),
        "tables": snap.get("tables") or {},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(path, json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    except OSError:
        pass


def _manage109_context_sig(ctx: Manage109Context) -> dict[str, Any]:
    """Compact signature of global display/cabinet settings that influence table classification."""
    nd = ctx.nixie_defaults
    return {
        "cabinet_profile": normalize_cabinet_profile(ctx.cabinet_profile),
        "pup_off_fallback": bool(ctx.pup_off_fallback),
        "topper_on_sv": ctx.topper_on_sv,
        "default_cutout": list(ctx.default_cutout),
        "global_dmd_active": bool(nd is not None and nd.has_dmd_default and nd.ini_matches),
        "global_nodmd_active": bool(nd is not None and nd.has_nodmd_default),
        "global_dmd_rect": list(nd.dmd_rect) if (nd is not None and nd.dmd_rect is not None) else None,
        "popper_media_path": str(ctx.popper_media_path).casefold() if ctx.popper_media_path is not None else "",
        "dmd_overrides_count": len(ctx.dmd_overrides),
        "b2spro_active": is_b2spro_enabled_in_ini(ctx.vpx109_ini_path),
    }


def _snapshot_dir_entries_with_stats(
    table_dir: Path,
) -> tuple[dict[str, Path], dict[str, Path], dict[str, tuple[int, int]], dict[str, int]]:
    """Read ``table_dir`` once via ``os.scandir`` into file/dir maps plus cached stat metadata."""
    files_ci: dict[str, Path] = {}
    dirs_ci: dict[str, Path] = {}
    file_stats: dict[str, tuple[int, int]] = {}
    dir_mtimes: dict[str, int] = {}
    try:
        with os.scandir(table_dir) as it:
            for entry in it:
                key = entry.name.casefold()
                try:
                    if entry.is_dir():
                        dirs_ci[key] = Path(entry.path)
                        dir_mtimes[key] = int(entry.stat().st_mtime_ns)
                    elif entry.is_file():
                        files_ci[key] = Path(entry.path)
                        st = entry.stat()
                        file_stats[key] = (int(st.st_size), int(st.st_mtime_ns))
                except OSError:
                    continue
    except OSError:
        pass
    return files_ci, dirs_ci, file_stats, dir_mtimes


def _snapshot_dir_entries(table_dir: Path) -> tuple[dict[str, Path], dict[str, Path]]:
    """Read ``table_dir`` once via ``os.scandir`` into ``(files_ci, dirs_ci)`` maps."""
    files_ci, dirs_ci, _fs, _dm = _snapshot_dir_entries_with_stats(table_dir)
    return files_ci, dirs_ci


def _stat_pair_or_none(path: Path) -> list[int] | None:
    try:
        st = path.stat()
        return [int(st.st_size), int(st.st_mtime_ns)]
    except OSError:
        return None


def _compute_table_fingerprint(
    vpx_name: str,
    file_stats: dict[str, tuple[int, int]],
    dir_mtimes: dict[str, int],
    dir_subdirs: dict[str, Path],
) -> dict[str, Any]:
    """Compute a fast, non-recursive change fingerprint for one 10.9 table folder."""
    top_files = [[k, file_stats[k][0], file_stats[k][1]] for k in sorted(file_stats)]
    top_dirs = [[k, dir_mtimes[k]] for k in sorted(dir_mtimes)]

    pup_fp: list[Any] = []
    pv_dir = dir_subdirs.get("pupvideos")
    if pv_dir is not None:
        try:
            with os.scandir(pv_dir) as it:
                pv_subs: list[tuple[str, int, Path]] = []
                for entry in it:
                    try:
                        if entry.is_dir():
                            pv_subs.append((entry.name.casefold(), int(entry.stat().st_mtime_ns), Path(entry.path)))
                    except OSError:
                        continue
            pv_subs.sort(key=lambda r: r[0])
            for sub_ci, sub_mt, sub_p in pv_subs:
                ctrl: list[Any] = []
                for fn in _PUP_FP_CONTROL_FILES:
                    sp = _stat_pair_or_none(sub_p / fn)
                    if sp is not None:
                        ctrl.append([fn, sp[0], sp[1]])
                for fd_name in ("FullDMD", "FullDMD_VPX109"):
                    fd_p = sub_p / fd_name
                    try:
                        if fd_p.is_dir():
                            fd_files: list[list[Any]] = []
                            with os.scandir(fd_p) as fit:
                                for fe in fit:
                                    if not fe.is_file():
                                        continue
                                    try:
                                        fst = fe.stat()
                                        fd_files.append([fe.name.casefold(), int(fst.st_size), int(fst.st_mtime_ns)])
                                    except OSError:
                                        continue
                            fd_files.sort(key=lambda r: r[0])
                            ctrl.append([fd_name.casefold(), int(fd_p.stat().st_mtime_ns), fd_files])
                    except OSError:
                        pass
                pup_fp.append([sub_ci, sub_mt, ctrl])
        except OSError:
            pass

    pm_fp: list[Any] = []
    pm_dir = dir_subdirs.get("pinmame")
    if pm_dir is not None:
        al_sp = _stat_pair_or_none(pm_dir / "alias.txt")
        if al_sp is not None:
            pm_fp.append(["alias.txt", al_sp[0], al_sp[1]])
        roms_p = pm_dir / "roms"
        try:
            if roms_p.is_dir():
                pm_fp.append(["roms", int(roms_p.stat().st_mtime_ns)])
        except OSError:
            pass
        alt_p = pm_dir / "altcolor"
        try:
            if alt_p.is_dir():
                pm_fp.append(["altcolor", int(alt_p.stat().st_mtime_ns)])
        except OSError:
            pass

    scripts_fp: list[Any] = []
    sc_dir = dir_subdirs.get("scripts")
    if sc_dir is not None:
        try:
            with os.scandir(sc_dir) as it:
                for entry in it:
                    try:
                        if entry.is_file() and entry.name.casefold().endswith(".vbs"):
                            st = entry.stat()
                            scripts_fp.append([entry.name.casefold(), int(st.st_size), int(st.st_mtime_ns)])
                    except OSError:
                        continue
            scripts_fp.sort(key=lambda r: r[0])
        except OSError:
            pass

    color_fp: list[Any] = []
    for c_key in ("serum", "vni"):
        c_dir = dir_subdirs.get(c_key)
        if c_dir is None:
            continue
        c_entries: list[Any] = []
        try:
            with os.scandir(c_dir) as it:
                for entry in it:
                    try:
                        st = entry.stat()
                        is_d = entry.is_dir()
                        c_entries.append([entry.name.casefold(), is_d, 0 if is_d else int(st.st_size), int(st.st_mtime_ns)])
                    except OSError:
                        continue
            c_entries.sort(key=lambda r: r[0])
        except OSError:
            pass
        color_fp.append([c_key, c_entries])

    return {
        "vpx": vpx_name.casefold(),
        "files": top_files,
        "dirs": top_dirs,
        "pup": pup_fp,
        "pm": pm_fp,
        "scripts": scripts_fp,
        "color": color_fp,
    }


def _encode_cached_path(path: Path | None, table_dir: Path) -> list[str] | None:
    if path is None:
        return None
    try:
        rel = path.relative_to(table_dir)
        return ["rel", rel.as_posix()]
    except ValueError:
        return ["abs", str(path)]


def _decode_cached_path(spec: Any, table_dir: Path) -> Path | None:
    if not isinstance(spec, list) or len(spec) != 2:
        return None
    kind, val = spec[0], spec[1]
    if not isinstance(val, str) or not val:
        return None
    if kind == "rel":
        return table_dir / Path(*val.split("/"))
    if kind == "abs":
        return Path(val)
    return None


def _table_status_to_cache_dict(tbl: Table109Status) -> dict[str, Any]:
    """Serialize ``Table109Status`` into a portable JSON-compatible dict."""
    tdir = tbl.table_dir
    return {
        "stem": tbl.stem,
        "folder_name": tbl.folder_name or tdir.name,
        "vpx_name": tbl.vpx.name,
        "companion_stem": tbl.companion_stem,
        "rom": tbl.rom,
        "rom_alias_lhs": tbl.rom_alias_lhs,
        "rom_alias_target": tbl.rom_alias_target,
        "rom_variant_candidates": list(tbl.rom_variant_candidates),
        "rom_variant_offer": tbl.rom_variant_offer,
        "uses_vpinmame": bool(tbl.uses_vpinmame),
        "uses_vpmu": bool(tbl.uses_vpmu),
        "is_native_pupdmd": bool(tbl.is_native_pupdmd),
        "has_dmd": bool(tbl.has_dmd),
        "dmd_visible": bool(tbl.dmd_visible),
        "has_colorization": bool(tbl.has_colorization),
        "colorization_kind": tbl.colorization_kind,
        "b2s_has_3rd_dmd": bool(tbl.b2s_has_3rd_dmd),
        "b2s_can_overlay": bool(tbl.b2s_can_overlay),
        "b2s_self_contained": bool(tbl.b2s_self_contained),
        "b2s_duplicate_bg_dmd": bool(tbl.b2s_duplicate_bg_dmd),
        "b2s_has_backglass_scores": bool(tbl.b2s_has_backglass_scores),
        "scoreview_mode": tbl.scoreview_mode,
        "nix_has_dmd": tbl.nix_has_dmd,
        "nix_bg_source": tbl.nix_bg_source,
        "pup_off_mode": tbl.pup_off_mode,
        "pup_off_supported": bool(tbl.pup_off_supported),
        "b2s_fallback_capable": bool(tbl.b2s_fallback_capable),
        "ini_priorities": tbl.ini_priorities,
        "b2s_overlay_state": tbl.b2s_overlay_state,
        "b2s_path": _encode_cached_path(tbl.b2s_path, tdir),
        "b2s_is_pro": bool(tbl.b2s_is_pro),
        "b2s_needs_pro_ini_sync": bool(tbl.b2s_needs_pro_ini_sync),
        "b2s_dmd_img_size": list(tbl.b2s_dmd_img_size) if tbl.b2s_dmd_img_size is not None else None,
        "pup_dir": _encode_cached_path(tbl.pup_dir, tdir),
        "pup_is_generated": bool(tbl.pup_is_generated),
        "has_nix": bool(tbl.has_nix),
        "has_info": bool(tbl.has_info),
        "has_pac_only": bool(tbl.has_pac_only),
        "pac_files": [_encode_cached_path(p, tdir) for p in tbl.pac_files],
        "long_path_count": int(tbl.long_path_count),
        "max_path_len": int(tbl.max_path_len),
        "media_count": int(tbl.media_count),
        "bg_media": _encode_cached_path(tbl.bg_media, tdir),
        "bg_media_kind": tbl.bg_media_kind,
        "bg_media_source": tbl.bg_media_source,
        "needs_attention": bool(tbl.needs_attention),
        "attention_reason": tbl.attention_reason,
        "fix_details": list(tbl.fix_details),
        "notes": list(tbl.notes),
        "dmd_targets": tbl.dmd_targets,
        "scoreview_preview": tbl.scoreview_preview,
        "info_meta": tbl.info_meta,
        "vpx_mtime": int(tbl.vpx_mtime),
        "vpx_size": int(tbl.vpx_size),
    }


def _table_status_from_cache_dict(
    data: Any,
    dest_tables: Path,
    *,
    table_dir: Path | None = None,
    vpx: Path | None = None,
) -> Table109Status | None:
    """Reconstruct ``Table109Status`` from cached snapshot data."""
    if not isinstance(data, dict):
        return None
    folder_name = str(data.get("folder_name") or "").strip()
    vpx_name = str(data.get("vpx_name") or "").strip()
    stem = str(data.get("stem") or "").strip()
    if not folder_name or not vpx_name or not stem:
        return None
    tdir = table_dir if table_dir is not None else (dest_tables / folder_name)
    vpx_path = vpx if vpx is not None else (tdir / vpx_name)
    raw_sz = data.get("b2s_dmd_img_size")
    b2s_sz: tuple[int, int] | None = (
        (int(raw_sz[0]), int(raw_sz[1]))
        if isinstance(raw_sz, list) and len(raw_sz) == 2
        else None
    )
    pac_list: list[Path] = []
    for spec in data.get("pac_files") or ():
        p = _decode_cached_path(spec, tdir)
        if p is not None:
            pac_list.append(p)
    raw_ini = data.get("ini_priorities")
    ini_priorities = raw_ini if isinstance(raw_ini, dict) else {}
    raw_targets = data.get("dmd_targets")
    dmd_targets = raw_targets if isinstance(raw_targets, dict) else {}
    raw_prev = data.get("scoreview_preview")
    sv_prev = raw_prev if isinstance(raw_prev, dict) else None
    raw_info = data.get("info_meta")
    info_meta = raw_info if isinstance(raw_info, dict) else {}
    raw_var_cands = data.get("rom_variant_candidates")
    rom_variant_candidates = (
        [str(x) for x in raw_var_cands if str(x).strip()]
        if isinstance(raw_var_cands, list)
        else []
    )
    raw_var_offer = data.get("rom_variant_offer")
    rom_variant_offer = raw_var_offer if isinstance(raw_var_offer, dict) else None
    raw_nix_dmd = data.get("nix_has_dmd")
    nix_has_dmd = bool(raw_nix_dmd) if raw_nix_dmd is not None else None
    return Table109Status(
        stem=stem,
        table_dir=tdir,
        vpx=vpx_path,
        folder_name=folder_name,
        companion_stem=str(data.get("companion_stem") or stem),
        rom=str(data.get("rom") or ""),
        rom_alias_lhs=str(data.get("rom_alias_lhs") or ""),
        rom_alias_target=str(data.get("rom_alias_target") or ""),
        rom_variant_candidates=rom_variant_candidates,
        rom_variant_offer=rom_variant_offer,
        uses_vpinmame=bool(data.get("uses_vpinmame")),
        uses_vpmu=bool(data.get("uses_vpmu")),
        is_native_pupdmd=bool(data.get("is_native_pupdmd")),
        has_dmd=bool(data.get("has_dmd", True)),
        dmd_visible=bool(data.get("dmd_visible", True)),
        has_colorization=bool(data.get("has_colorization")),
        colorization_kind=str(data.get("colorization_kind") or ""),
        b2s_has_3rd_dmd=bool(data.get("b2s_has_3rd_dmd")),
        b2s_can_overlay=bool(data.get("b2s_can_overlay")),
        b2s_self_contained=bool(data.get("b2s_self_contained")),
        b2s_duplicate_bg_dmd=bool(data.get("b2s_duplicate_bg_dmd")),
        b2s_has_backglass_scores=bool(data.get("b2s_has_backglass_scores")),
        scoreview_mode=str(data.get("scoreview_mode") or "plain"),
        nix_has_dmd=nix_has_dmd,
        nix_bg_source=str(data.get("nix_bg_source") or ""),
        pup_off_mode=str(data.get("pup_off_mode") or "same"),
        pup_off_supported=bool(data.get("pup_off_supported")),
        b2s_fallback_capable=bool(data.get("b2s_fallback_capable")),
        ini_priorities=ini_priorities,
        b2s_overlay_state=str(data.get("b2s_overlay_state") or "none"),
        b2s_path=_decode_cached_path(data.get("b2s_path"), tdir),
        b2s_is_pro=bool(data.get("b2s_is_pro")),
        b2s_needs_pro_ini_sync=bool(data.get("b2s_needs_pro_ini_sync")),
        b2s_dmd_img_size=b2s_sz,
        pup_dir=_decode_cached_path(data.get("pup_dir"), tdir),
        pup_is_generated=bool(data.get("pup_is_generated")),
        has_nix=bool(data.get("has_nix")),
        has_info=bool(data.get("has_info")),
        has_pac_only=bool(data.get("has_pac_only")),
        pac_files=pac_list,
        long_path_count=int(data.get("long_path_count") or 0),
        max_path_len=int(data.get("max_path_len") or 0),
        media_count=int(data.get("media_count") or 0),
        bg_media=_decode_cached_path(data.get("bg_media"), tdir),
        bg_media_kind=str(data.get("bg_media_kind") or ""),
        bg_media_source=str(data.get("bg_media_source") or ""),
        in_popper_109=None,
        needs_attention=bool(data.get("needs_attention")),
        attention_reason=str(data.get("attention_reason") or ""),
        fix_details=[str(x) for x in (data.get("fix_details") or ())],
        notes=[str(x) for x in (data.get("notes") or ())],
        dmd_targets=dmd_targets,
        scoreview_preview=sv_prev,
        vpx_info={},
        info_meta=info_meta,
        vps_status={},
        vpx_mtime=int(data.get("vpx_mtime") or 0),
        vpx_size=int(data.get("vpx_size") or 0),
    )


def _inspect_table_rom_alias(
    table_dir: Path,
    rom: str,
    info_meta: dict[str, Any],
) -> tuple[str, str, list[str], dict[str, Any] | None]:
    """Inspect ``pinmame/alias.txt`` and related variant ROMs for one 10.9 table."""
    from .installer import _detect_existing_rom_variant, list_rom_variant_candidates

    rom_clean = (rom or "").strip()
    info_rom = str((info_meta or {}).get("rom") or "").strip()
    alias_lhs = ""
    alias_target = ""

    if table_dir.is_dir():
        pm_dir = _find_child_ci(table_dir, "pinmame", want_dir=True)
        alias_path = _find_child_ci(pm_dir, "alias.txt", want_dir=False) if pm_dir is not None else None
        if alias_path is not None and alias_path.is_file():
            entries: list[tuple[str, str]] = []
            try:
                for raw in read_text(alias_path).splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "," not in line:
                        continue
                    cur_lhs, cur_rhs = line.split(",", 1)
                    l_clean = cur_lhs.strip()
                    r_clean = cur_rhs.strip()
                    if l_clean and r_clean:
                        entries.append((l_clean, r_clean))
            except OSError:
                entries = []

            lookup_rom = rom_clean or info_rom
            if lookup_rom:
                lookup_cf = lookup_rom.casefold()
                for l_val, r_val in entries:
                    if l_val.casefold() == lookup_cf:
                        alias_lhs, alias_target = l_val, r_val
                        break
                if not alias_target:
                    for l_val, r_val in entries:
                        if r_val.casefold() == lookup_cf:
                            alias_lhs, alias_target = l_val, r_val
                            break
            elif len(entries) == 1:
                alias_lhs, alias_target = entries[0]

    base_rom = alias_lhs or rom_clean or info_rom
    candidates = list_rom_variant_candidates(
        table_dir if table_dir.is_dir() else None,
        base_rom,
        info_meta,
    )
    offer: dict[str, Any] | None = None
    if not alias_target and base_rom and table_dir.is_dir():
        offer = _detect_existing_rom_variant(table_dir, base_rom, info_meta or {})
    return alias_lhs, alias_target, candidates, offer


def _refresh_live_status_fields(tbl: Table109Status, ctx: Manage109Context) -> None:
    """Re-evaluate fast in-memory VPS & Popper status fields on a cached ``Table109Status``."""
    folder_name = tbl.folder_name or tbl.table_dir.name
    st_rec = (
        ctx.migration_state.get(folder_name.casefold())
        or ctx.migration_state.get(tbl.stem.casefold())
        or {}
    )
    info_meta = tbl.info_meta or {}
    vps_id_val = str(info_meta.get("vps_id") or st_rec.get("vps_id") or "").strip()
    vps_fid_val = str(info_meta.get("vps_file_id") or st_rec.get("vps_file_id") or "").strip()
    vps_ver_val = str(info_meta.get("version") or st_rec.get("vps_version") or "").strip()
    vps_rel_raw = info_meta.get("release_date")
    if vps_rel_raw is None:
        vps_rel_raw = info_meta.get("updated_at")
    if vps_rel_raw is None:
        vps_rel_raw = st_rec.get("vps_release_date")
    if vps_rel_raw is None:
        vps_rel_raw = st_rec.get("vps_updated_at")
    try:
        vps_rel_val = int(vps_rel_raw) if vps_rel_raw is not None else None
    except (TypeError, ValueError):
        vps_rel_val = None
    vps_inst_raw = info_meta.get("installed_at")
    if vps_inst_raw is None:
        vps_inst_raw = st_rec.get("vps_installed_at")
    try:
        vps_inst_at = int(vps_inst_raw) if vps_inst_raw is not None else None
    except (TypeError, ValueError):
        vps_inst_at = None
    vps_manual_val = bool(info_meta.get("manual_version") or st_rec.get("vps_manual_version"))
    tbl.vps_status = evaluate_table_vps_status(
        ctx.vps_catalog,
        vps_id=vps_id_val,
        vps_file_id=vps_fid_val,
        installed_version=vps_ver_val,
        installed_release_date=vps_rel_val,
        installed_at=vps_inst_at,
        fallback_file_mtime=(tbl.vpx_mtime if tbl.vpx_mtime > 0 else None),
        manual_version=vps_manual_val,
        exclude_vpu_patch=ctx.vps_exclude_vpu_patch,
        exclude_vr_only=ctx.vps_exclude_vr_only,
    )
    if ctx.popper_109_stems is not None:
        tbl.in_popper_109 = (
            tbl.stem.casefold() in ctx.popper_109_stems
            or folder_name.casefold() in ctx.popper_109_stems
        )
    else:
        tbl.in_popper_109 = None
    alias_lhs, alias_target, var_cands, var_offer = _inspect_table_rom_alias(
        tbl.table_dir, tbl.rom, info_meta
    )
    tbl.rom_alias_lhs = alias_lhs
    tbl.rom_alias_target = alias_target
    tbl.rom_variant_candidates = var_cands
    tbl.rom_variant_offer = var_offer


def load_cached_109_tables(
    dest_tables: Path,
    ctx: Manage109Context,
) -> list[Table109Status]:
    """Load previously scanned ``Table109Status`` rows from disk cache without walking ``dest_tables``.

    Returns an empty list if no compatible snapshot cache exists yet.
    """
    if not dest_tables.is_dir():
        return []
    snap = _load_scan_snapshot_cache(dest_tables)
    saved_ctx = snap.get("context_sig")
    if not isinstance(saved_ctx, dict):
        return []
    if saved_ctx.get("cabinet_profile") != normalize_cabinet_profile(ctx.cabinet_profile):
        return []
    snap_tables = snap.get("tables")
    if not isinstance(snap_tables, dict) or not snap_tables:
        return []
    loaded: list[Table109Status] = []
    for entry in snap_tables.values():
        if not isinstance(entry, dict):
            continue
        tbl = _table_status_from_cache_dict(entry.get("status"), dest_tables)
        if tbl is None:
            continue
        _refresh_live_status_fields(tbl, ctx)
        loaded.append(tbl)
    loaded.sort(key=lambda t: ((t.folder_name or t.table_dir.name).casefold(), t.stem.casefold()))
    return loaded


def _resolve_companion_file(
    table_dir: Path,
    vpx_stem: str,
    suffix: str,
    *,
    dir_files: dict[str, Path] | None = None,
) -> Path:
    """Resolve a table companion file using VPX 10.9's exact search order:
    1) ``<vpx_stem><suffix>`` (case-insensitive)
    2) ``<table_dir.name><suffix>`` (case-insensitive)
    If neither exists, returns ``table_dir / f"{vpx_stem}{suffix}"``.
    """
    if dir_files is not None:
        hit = dir_files.get(f"{vpx_stem}{suffix}".casefold())
        if hit is not None:
            return hit
        folder_name = table_dir.name
        if folder_name.casefold() != vpx_stem.casefold():
            hit2 = dir_files.get(f"{folder_name}{suffix}".casefold())
            if hit2 is not None:
                return hit2
        return table_dir / f"{vpx_stem}{suffix}"
    hit = _find_child_ci(table_dir, f"{vpx_stem}{suffix}", want_dir=False)
    if hit is not None:
        return hit
    folder_name = table_dir.name
    if folder_name.casefold() != vpx_stem.casefold():
        hit2 = _find_child_ci(table_dir, f"{folder_name}{suffix}", want_dir=False)
        if hit2 is not None:
            return hit2
    return table_dir / f"{vpx_stem}{suffix}"


def _preferred_companion_stem(
    table_dir: Path,
    vpx_stem: str,
    *,
    dir_files: dict[str, Path] | None = None,
) -> str:
    """Return the canonical stem for writing new companion files in ``table_dir``.

    When ``vpx_stem != table_dir.name`` (VPX 10.9 folder-name convention where the
    original author ``.vpx`` filename is kept inside ``Table Name (Manuf Year)/``),
    use ``table_dir.name`` unless existing companions already use ``vpx_stem``.
    """
    folder_name = table_dir.name
    if folder_name.casefold() == vpx_stem.casefold():
        return vpx_stem
    if dir_files is not None:
        for suf in (".b2spro", ".directb2s", ".ini", ".nix", ".info"):
            if f"{folder_name}{suf}".casefold() in dir_files:
                return folder_name
        for suf in (".b2spro", ".directb2s", ".ini", ".nix", ".info"):
            if f"{vpx_stem}{suf}".casefold() in dir_files:
                return vpx_stem
        return folder_name
    for suf in (".b2spro", ".directb2s", ".ini", ".nix", ".info"):
        if _find_child_ci(table_dir, f"{folder_name}{suf}", want_dir=False) is not None:
            return folder_name
    for suf in (".b2spro", ".directb2s", ".ini", ".nix", ".info"):
        if _find_child_ci(table_dir, f"{vpx_stem}{suf}", want_dir=False) is not None:
            return vpx_stem
    return folder_name


@dataclass
class Table109Status:
    """Inspection snapshot of one migrated or newly-added VPX 10.9 table folder."""

    stem: str
    table_dir: Path
    vpx: Path
    folder_name: str = ""
    companion_stem: str = ""
    rom: str = ""
    rom_alias_lhs: str = ""
    rom_alias_target: str = ""
    rom_variant_candidates: list[str] = field(default_factory=list)
    rom_variant_offer: dict[str, Any] | None = None
    uses_vpinmame: bool = False
    uses_vpmu: bool = False
    is_native_pupdmd: bool = False
    has_dmd: bool = True
    dmd_visible: bool = True
    has_colorization: bool = False
    colorization_kind: str = ""
    b2s_has_3rd_dmd: bool = False
    b2s_can_overlay: bool = False
    b2s_self_contained: bool = False
    b2s_duplicate_bg_dmd: bool = False
    b2s_has_backglass_scores: bool = False
    scoreview_mode: str = "plain"  # b2s-overlay | b2s-native | b2s-needs-overlay | pup-video | pup-real | nix | nix-nodmd | plain-dmd | global-default-dmd | global-default-nodmd | plain
    nix_has_dmd: bool | None = None
    nix_bg_source: str = ""  # table | plain-dmd | global-default-dmd | global-default-nodmd | ""
    pup_off_mode: str = "same"  # same | b2s-overlay | b2s-native | b2s-needs-overlay | nix | global-default | plain | na
    pup_off_supported: bool = False
    b2s_fallback_capable: bool = False
    ini_priorities: dict[str, dict[str, str]] = field(default_factory=dict)
    b2s_overlay_state: str = "none"  # none | active | needs_reapply | native | eligible
    b2s_path: Path | None = None
    b2s_is_pro: bool = False
    b2s_needs_pro_ini_sync: bool = False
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
    fix_details: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    dmd_targets: dict[str, dict[str, Any]] = field(default_factory=dict)
    scoreview_preview: dict[str, Any] | None = None
    vpx_info: dict[str, str] = field(default_factory=dict)
    info_meta: dict[str, Any] = field(default_factory=dict)
    vps_status: dict[str, Any] = field(default_factory=dict)
    vpx_mtime: int = 0
    vpx_size: int = 0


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
    cabinet_profile: str = "3-screen"
    pup_off_fallback: bool = False
    default_dmd_bg: Path | None = None
    default_nodmd_bg: Path | None = None
    default_dmd_rect: tuple[int, int, int, int] | None = None
    nixie_layout_folder: Path | None = None
    vpx109_ini_path: Path | None = None
    nixie_defaults: NixieDefaultsStatus | None = None
    vps_catalog: VpsCatalog | None = None
    vps_exclude_vpu_patch: bool = False
    vps_exclude_vr_only: bool = False
    popper_db_path: Path | None = None
    popper_media_path: Path | None = None
    migration_state: dict[str, dict[str, Any]] = field(default_factory=dict)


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
    cabinet_profile: str = "3-screen",
    pup_off_fallback: bool = False,
    default_dmd_bg: Path | None = None,
    default_nodmd_bg: Path | None = None,
    default_dmd_rect: tuple[int, int, int, int] | None = None,
    nixie_layout_folder: Path | None = None,
    vpx109_ini_path: Path | None = None,
    skip_media_index: bool = False,
) -> Manage109Context:
    """Load optional cabinet display, Popper media, centralized Nixie defaults, and Popper 10.9 DB metadata."""
    profile = normalize_cabinet_profile(cabinet_profile)
    detected_ini = find_vpx109_ini(vpx109_ini_path, dest_tables)
    resolved_nlf = resolve_nixie_layout_folder(
        dest_tables,
        explicit_folder=nixie_layout_folder,
        vpx109_ini_path=detected_ini,
    )
    builtin_nix_dir = find_vpx109_builtin_nixie_layouts(dest_tables)
    nix_status = inspect_nixie_layout_folder(
        resolved_nlf,
        vpx109_ini_path=detected_ini,
        builtin_source_dir=builtin_nix_dir,
    )
    ctx = Manage109Context(
        dest_tables=dest_tables,
        dmd_origin=dmd_origin,
        cabinet_profile=profile,
        pup_off_fallback=bool(pup_off_fallback) and profile != "desktop",
        default_dmd_bg=default_dmd_bg,
        default_nodmd_bg=default_nodmd_bg,
        default_dmd_rect=default_dmd_rect,
        nixie_layout_folder=resolved_nlf,
        vpx109_ini_path=detected_ini,
        nixie_defaults=nix_status,
    )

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

    if (not skip_media_index) and popper_media is not None and popper_media.is_dir():
        try:
            raw_media, _labels = index_media(popper_media, DirCache(), skip_menu=False)
            pivoted: dict[str, dict[str, list[Path]]] = {}
            for folder_key, by_stem in raw_media.items():
                for stem_cf, paths in by_stem.items():
                    pivoted.setdefault(stem_cf, {}).setdefault(folder_key, []).extend(paths)
            ctx.media_index = pivoted
        except Exception:
            ctx.media_index = {}

    if popper_db is not None and popper_db.is_file():
        try:
            snap = load_popper_109_status(
                popper_db,
                dest_tables,
                emu_name=popper_emu_name,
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
    try:
        ctx.vps_catalog = VpsCatalog.from_cache(default_vps_cache_dir(dest_tables))
    except (OSError, ValueError):
        ctx.vps_catalog = None
    ctx.popper_db_path = popper_db if (popper_db is not None and popper_db.is_file()) else None
    ctx.popper_media_path = popper_media if (popper_media is not None and popper_media.is_dir()) else None
    ctx.migration_state = load_migration_state(dest_tables) if dest_tables.is_dir() else {}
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


def _same_media_file_hint(a: Path, b: Path) -> bool:
    """Return True if ``a`` and ``b`` are the same file (hardlink) or same extension & byte size."""
    if a.suffix.casefold() != b.suffix.casefold():
        return False
    try:
        if os.path.samefile(a, b):
            return True
    except OSError:
        pass
    try:
        sa = a.stat().st_size
        sb = b.stat().st_size
        return sa > 0 and sa == sb
    except OSError:
        return False


def _is_stale_popper_dmd_copy(
    sv_file: Path,
    medias_dir: Path,
    table_media: dict[str, list[Path]],
) -> bool:
    """Return True when ``medias/(ScoreView) ...`` was actually copied from ``POPMedia/DMD``."""
    has_real_menu = any(
        fk.casefold() in {"menu", "fulldmd", "scoreview"} and bool(paths)
        for fk, paths in table_media.items()
    )
    if has_real_menu:
        return False
    for fk, paths in table_media.items():
        if fk.casefold() != "dmd":
            continue
        for p in paths:
            if _same_media_file_hint(sv_file, p):
                return True
    if medias_dir.is_dir():
        try:
            for child in medias_dir.iterdir():
                if child.is_file() and child.name.casefold().startswith("(dmd)"):
                    if _same_media_file_hint(sv_file, child):
                        return True
        except OSError:
            pass
    return False


def _find_table_bg_media(
    table_dir: Path,
    stem: str,
    pup_dir: Path | None,
    pup_is_generated: bool,
    media_index: dict[str, dict[str, list[Path]]],
) -> tuple[Path | None, str, str]:
    """Locate the best FullDMD background video or image for one 10.9 table.

    FullDMD / ScoreView backgrounds come from ``POPMedia\\Menu`` (or ``FullDMD`` / ``ScoreView``)
    or explicit table ``medias/(ScoreView)`` / ``medias/(FullDMD)`` assets — NEVER from
    ``POPMedia\\DMD`` high-score/attract clips.

    Returns ``(path, kind ["video"|"image"|""], source ["table-medias"|"fulldmd-pup"|"popmedia"|""])``.
    """
    medias_dir = table_dir / "medias"
    table_media = media_index.get(stem.casefold()) or media_index.get(table_dir.name.casefold()) or {}

    # 1. Check table's own medias/(ScoreView) * first (works even after POPMedia/10.8 removed),
    #    ignoring stale copies that originated from POPMedia\DMD high-score/attract clips.
    if medias_dir.is_dir():
        sv_videos: list[Path] = []
        sv_images: list[Path] = []
        try:
            for child in sorted(medias_dir.iterdir(), key=lambda p: p.name.casefold()):
                if not child.is_file():
                    continue
                low = child.name.casefold()
                if low.startswith("(scoreview)") or low.startswith("(fulldmd)"):
                    if low.startswith("(scoreview)") and _is_stale_popper_dmd_copy(child, medias_dir, table_media):
                        continue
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

    # 3. Check POPMedia (Menu, FullDMD, ScoreView) — NEVER POPMedia\DMD browsing/high-score clips
    for folder in ("Menu", "FullDMD", "ScoreView"):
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
        pup_rect = _read_pup_dmd_rect(pup_dir, cw, ch)
        if pup_rect is not None:
            return (cw, ch, pup_rect[0], pup_rect[1], pup_rect[2], pup_rect[3])

    # 3. Existing .nix layout
    nix_path = table_dir / f"{stem}.nix"
    nix_info = _read_nix_dmd_info(nix_path)
    if nix_info is not None:
        return (nix_info[0], nix_info[1], nix_info[2], nix_info[3], nix_info[4], nix_info[5])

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
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    force_full: bool = False,
    stats_out: dict[str, int] | None = None,
) -> list[Table109Status]:
    """Inspect all migrated or newly-added table folders in ``dest_tables``.

    Uses a two-tier disk cache under ``<dest_tables.parent>/_cache/``:
      1. ``scan_snapshot_cache.json``: full per-table status cache validated by a fast
         non-recursive directory/file fingerprint (re-evaluates VPS & Popper status live).
      2. ``scan_meta_cache.json``: binary ``.vpx`` script & ``.directb2s`` inspection cache
         validated by ``(size, mtime_ns)`` when lightweight companion files change.
    Pass ``force_full=True`` to bypass both caches and re-inspect everything from disk.
    """
    only_set = {s.casefold() for s in only if s}
    discovered = [
        (table_dir, vpx)
        for table_dir, vpx in discover_dest_tables(dest_tables)
        if not only_set or vpx.stem.casefold() in only_set or table_dir.name.casefold() in only_set
    ]
    total = len(discovered)
    results: list[Table109Status] = []
    scan_cache = {"vpx": {}, "b2s": {}} if (force_full and not only_set) else _load_scan_meta_cache(dest_tables)
    vpx_cache = scan_cache["vpx"]
    b2s_cache = scan_cache["b2s"]
    seen_vpx_keys: set[str] = set()
    seen_b2s_keys: set[str] = set()
    cache_dirty = False

    cur_ctx_sig = _manage109_context_sig(ctx)
    snap_cache = _load_scan_snapshot_cache(dest_tables)
    snap_ctx_matches = (not force_full) and (snap_cache.get("context_sig") == cur_ctx_sig)
    snap_tables: dict[str, Any] = snap_cache["tables"] if (snap_ctx_matches or only_set) else {}
    if not snap_ctx_matches and not only_set:
        snap_cache["context_sig"] = cur_ctx_sig
        snap_cache["tables"] = snap_tables
    seen_snap_keys: set[str] = set()
    snap_dirty = False
    cached_count = 0
    scanned_count = 0
    cancelled = False
    b2spro_active = is_b2spro_enabled_in_ini(ctx.vpx109_ini_path)

    for idx, (table_dir, vpx) in enumerate(discovered, start=1):
        if cancel_check is not None and cancel_check():
            cancelled = True
            break
        stem = vpx.stem
        if progress_cb is not None:
            progress_cb(idx, total, stem)

        folder_name = table_dir.name
        dir_files, dir_subdirs, dir_file_stats, dir_mtimes = _snapshot_dir_entries_with_stats(table_dir)
        snap_key = folder_name.casefold()
        seen_snap_keys.add(snap_key)
        table_fp = _compute_table_fingerprint(vpx.name, dir_file_stats, dir_mtimes, dir_subdirs)

        if snap_ctx_matches:
            snap_entry = snap_tables.get(snap_key)
            if isinstance(snap_entry, dict) and snap_entry.get("fp") == table_fp:
                cached_tbl = _table_status_from_cache_dict(
                    snap_entry.get("status"),
                    dest_tables,
                    table_dir=table_dir,
                    vpx=vpx,
                )
                if cached_tbl is not None:
                    ext_bg_ok = True
                    if cached_tbl.bg_media_source == "popmedia" and cached_tbl.bg_media is not None:
                        ext_bg_ok = cached_tbl.bg_media.is_file()
                    if ext_bg_ok:
                        _refresh_live_status_fields(cached_tbl, ctx)
                        seen_vpx_keys.add(f"{folder_name}/{vpx.name}".casefold())
                        if cached_tbl.b2s_path is not None:
                            seen_b2s_keys.add(f"{folder_name}/{cached_tbl.b2s_path.name}".casefold())
                        results.append(cached_tbl)
                        cached_count += 1
                        continue

        vpx_st_pair = dir_file_stats.get(vpx.name.casefold())
        if vpx_st_pair is not None:
            vpx_size = vpx_st_pair[0]
            vpx_mtime_ns = vpx_st_pair[1]
            vpx_mtime = int(vpx_mtime_ns // 1_000_000)
        else:
            try:
                vpx_stat = vpx.stat()
                vpx_mtime = int(vpx_stat.st_mtime * 1000)
                vpx_mtime_ns = int(vpx_stat.st_mtime_ns)
                vpx_size = int(vpx_stat.st_size)
            except OSError:
                vpx_mtime = 0
                vpx_mtime_ns = 0
                vpx_size = 0

        local_scripts: dict[str, Path] = {}
        scripts_sig: list[list[Any]] = []
        local_scripts_dir = dir_subdirs.get("scripts")
        if local_scripts_dir is not None:
            try:
                with os.scandir(local_scripts_dir) as it:
                    sc_rows: list[tuple[str, int, int, Path]] = []
                    for entry in it:
                        try:
                            if entry.is_file() and entry.name.casefold().endswith(".vbs"):
                                st = entry.stat()
                                sc_rows.append(
                                    (entry.name.casefold(), int(st.st_size), int(st.st_mtime_ns), Path(entry.path))
                                )
                        except OSError:
                            continue
                sc_rows.sort(key=lambda r: r[0])
                for sc_key, sc_sz, sc_mt, sc_path in sc_rows:
                    local_scripts[sc_key] = sc_path
                    scripts_sig.append([sc_key, sc_sz, sc_mt])
            except OSError:
                pass

        rom = ""
        uses_vpinmame = False
        uses_vpmu_script = False
        uses_flex_or_ultradmd = False
        is_native_pupdmd = False
        has_dmd_if_enabled = True
        has_dmd = True
        notes: list[str] = []

        vpx_cache_key = f"{folder_name}/{vpx.name}".casefold()
        seen_vpx_keys.add(vpx_cache_key)
        cached_vpx = None if force_full else vpx_cache.get(vpx_cache_key)
        if (
            vpx_size > 0
            and isinstance(cached_vpx, dict)
            and cached_vpx.get("size") == vpx_size
            and cached_vpx.get("mtime_ns") == vpx_mtime_ns
            and cached_vpx.get("scripts_sig") == scripts_sig
            and "uses_vpmu" in cached_vpx
        ):
            rom = str(cached_vpx.get("rom") or "")
            uses_vpinmame = bool(cached_vpx.get("uses_vpinmame"))
            uses_vpmu_script = bool(cached_vpx.get("uses_vpmu"))
            uses_flex_or_ultradmd = bool(cached_vpx.get("uses_flex_or_ultradmd"))
            is_native_pupdmd = bool(cached_vpx.get("is_native_pupdmd"))
            has_dmd_if_enabled = bool(cached_vpx.get("has_dmd_if_enabled", True))
        else:
            try:
                script, _warns = extract_script(vpx, None)
                info = parse_script(script or "")
                combined_script, _inc, _miss = merge_included_scripts(script or "", info, local_scripts)
                sel_rom, _sel_src, _sel_alt, _sel_warn = select_script_rom(info)
                rom = sel_rom or ""
                uses_vpinmame = bool(info.uses_vpinmame)
                uses_vpmu_script = bool(info.uses_vpmu)
                uses_flex_or_ultradmd = bool(info.uses_flex_or_ultradmd)
                is_native_pupdmd = is_native_pupdmd_script(combined_script, uses_vpinmame)
                has_dmd_if_enabled = bool(
                    table_has_dmd(
                        info,
                        combined_script,
                        rom=rom,
                        dmd_disabled=False,
                        is_native_pupdmd=is_native_pupdmd,
                    )
                )
                if vpx_size > 0:
                    vpx_cache[vpx_cache_key] = {
                        "size": vpx_size,
                        "mtime_ns": vpx_mtime_ns,
                        "scripts_sig": scripts_sig,
                        "rom": rom,
                        "uses_vpinmame": uses_vpinmame,
                        "uses_vpmu": uses_vpmu_script,
                        "uses_flex_or_ultradmd": uses_flex_or_ultradmd,
                        "is_native_pupdmd": is_native_pupdmd,
                        "has_dmd_if_enabled": has_dmd_if_enabled,
                    }
                    cache_dirty = True
            except Exception as exc:
                notes.append(f"Script parse warning: {exc}")

        pup_dir, pup_is_generated = (
            _find_table_pup_dir(table_dir) if "pupvideos" in dir_subdirs else (None, False)
        )
        comp_stem = _preferred_companion_stem(table_dir, stem, dir_files=dir_files)
        # TableInfo/* inside .vpx requires reading the entire CFB Mini-Stream; load on-demand
        # in manage109_vps_suggest() instead of scanning every table on spinning USB drives.
        vpx_info: dict[str, str] = {}
        nix_path = _resolve_companion_file(table_dir, stem, ".nix", dir_files=dir_files)
        has_nix = nix_path.name.casefold() in dir_files
        nix_has_dmd: bool | None = None
        nix_has_pic = False
        nix_bg_source = ""
        has_custom_sv_nix = False
        custom_nix_kind = ""
        if has_nix:
            nhd, nhp, nsrc = _read_nix_meta(nix_path)
            nix_has_dmd = nhd
            nix_has_pic = nhp
            nix_bg_source = nsrc
            has_custom_sv_nix, custom_nix_kind = is_custom_scoreview_nix(nix_path)
        info_path = _resolve_companion_file(table_dir, stem, ".info", dir_files=dir_files)
        has_info = info_path.name.casefold() in dir_files
        info_meta = read_info_vps_fields(info_path) if has_info else {}
        st_rec = (
            ctx.migration_state.get(folder_name.casefold())
            or ctx.migration_state.get(stem.casefold())
            or {}
        )
        vps_id_val = str(info_meta.get("vps_id") or st_rec.get("vps_id") or "").strip()
        vps_fid_val = str(info_meta.get("vps_file_id") or st_rec.get("vps_file_id") or "").strip()
        vps_ver_val = str(
            info_meta.get("version") or st_rec.get("vps_version") or ""
        ).strip()
        vps_rel_raw = info_meta.get("release_date")
        if vps_rel_raw is None:
            vps_rel_raw = info_meta.get("updated_at")
        if vps_rel_raw is None:
            vps_rel_raw = st_rec.get("vps_release_date")
        if vps_rel_raw is None:
            vps_rel_raw = st_rec.get("vps_updated_at")
        try:
            vps_rel_val = int(vps_rel_raw) if vps_rel_raw is not None else None
        except (TypeError, ValueError):
            vps_rel_val = None
        vps_inst_raw = info_meta.get("installed_at")
        if vps_inst_raw is None:
            vps_inst_raw = st_rec.get("vps_installed_at")
        try:
            vps_inst_at = int(vps_inst_raw) if vps_inst_raw is not None else None
        except (TypeError, ValueError):
            vps_inst_at = None
        vps_manual_val = bool(info_meta.get("manual_version") or st_rec.get("vps_manual_version"))
        vps_status = evaluate_table_vps_status(
            ctx.vps_catalog,
            vps_id=vps_id_val,
            vps_file_id=vps_fid_val,
            installed_version=vps_ver_val,
            installed_release_date=vps_rel_val,
            installed_at=vps_inst_at,
            fallback_file_mtime=(vpx_mtime if vpx_mtime > 0 else None),
            manual_version=vps_manual_val,
            exclude_vpu_patch=ctx.vps_exclude_vpu_patch,
            exclude_vr_only=ctx.vps_exclude_vr_only,
        )
        uses_vpmu = bool(
            uses_vpmu_script
            or custom_nix_kind == "VPMU"
            or is_vps_vpmu_entry(vps_status)
            or is_vps_vpmu_entry(info_meta)
        )

        medias_dir = dir_subdirs.get("medias")
        media_count = 0
        if medias_dir is not None:
            try:
                with os.scandir(medias_dir) as it:
                    media_count = sum(1 for entry in it if entry.is_file())
            except OSError:
                media_count = 0

        # Inspect .B2SPro / .directb2s for 3-screen ScoreView capability & overlay status (cached by size/mtime_ns)
        b2spro_cand = _resolve_companion_file(table_dir, stem, ".b2spro", dir_files=dir_files)
        if b2spro_cand.name.casefold() in dir_files:
            b2s_cand = b2spro_cand
            b2s_exists = True
        else:
            b2s_cand = _resolve_companion_file(table_dir, stem, ".directb2s", dir_files=dir_files)
            b2s_exists = b2s_cand.name.casefold() in dir_files
        b2s_path: Path | None = None
        b2s_is_pro = False
        b2s_insp: B2sInspectResult | None = None
        b2s_cached_hit = False
        b2s_dmd_img_size: tuple[int, int] | None = None
        b2s_dmd_rect: tuple[int, int, int, int] | None = None
        has_tail_ov = False
        if b2s_exists:
            b2s_cache_key = f"{folder_name}/{b2s_cand.name}".casefold()
            seen_b2s_keys.add(b2s_cache_key)
            b2s_st_pair = dir_file_stats.get(b2s_cand.name.casefold())
            if b2s_st_pair is not None:
                b2s_size = b2s_st_pair[0]
                b2s_mtime_ns = b2s_st_pair[1]
            else:
                try:
                    b2s_stat = b2s_cand.stat()
                    b2s_size = int(b2s_stat.st_size)
                    b2s_mtime_ns = int(b2s_stat.st_mtime_ns)
                except OSError:
                    b2s_size = 0
                    b2s_mtime_ns = 0
            cached_b2s = None if force_full else b2s_cache.get(b2s_cache_key)
            if (
                b2s_size > 0
                and isinstance(cached_b2s, dict)
                and cached_b2s.get("size") == b2s_size
                and cached_b2s.get("mtime_ns") == b2s_mtime_ns
            ):
                b2s_cached_hit = True
                if cached_b2s.get("is_directb2s"):
                    b2s_path = b2s_cand
                    b2s_is_pro = is_b2spro_path(b2s_path)
                    raw_dt = cached_b2s.get("dmd_type")
                    if b2s_is_pro:
                        has_tail_ov = _directb2s_tail_has_overlay(b2s_path)
                        sv_ov_flag = bool(has_tail_ov)
                    else:
                        has_tail_ov = bool(cached_b2s.get("has_tail_ov"))
                        sv_ov_flag = bool(cached_b2s.get("has_sv_overlay"))
                    b2s_insp = B2sInspectResult(
                        has_dmd_image=bool(cached_b2s.get("has_dmd_image")),
                        has_dmd_elements=bool(cached_b2s.get("has_dmd_elements")),
                        has_dmd_scores=bool(cached_b2s.get("has_dmd_scores")),
                        has_sv_overlay=sv_ov_flag,
                        has_bg_scores=bool(cached_b2s.get("has_bg_scores")),
                        duplicate_bg_dmd_image=bool(cached_b2s.get("duplicate_bg_dmd_image")),
                        dmd_type=int(raw_dt) if isinstance(raw_dt, int) and not isinstance(raw_dt, bool) else None,
                    )
                    raw_sz = cached_b2s.get("dmd_img_size")
                    if isinstance(raw_sz, list) and len(raw_sz) == 2:
                        b2s_dmd_img_size = (int(raw_sz[0]), int(raw_sz[1]))
                    if b2s_is_pro:
                        b2s_dmd_rect = _read_b2s_dmd_rect(b2s_path) if has_tail_ov else None
                    else:
                        raw_rect = cached_b2s.get("b2s_dmd_rect")
                        if isinstance(raw_rect, list) and len(raw_rect) == 4:
                            b2s_dmd_rect = (int(raw_rect[0]), int(raw_rect[1]), int(raw_rect[2]), int(raw_rect[3]))
            else:
                if is_directb2s_file(b2s_cand):
                    b2s_path = b2s_cand
                    b2s_is_pro = is_b2spro_path(b2s_path)
                elif b2s_size > 0:
                    b2s_cache[b2s_cache_key] = {
                        "size": b2s_size,
                        "mtime_ns": b2s_mtime_ns,
                        "is_directb2s": False,
                    }
                    cache_dirty = True

        ini_path = _resolve_companion_file(table_dir, stem, ".ini", dir_files=dir_files)
        ini_all: dict[str, dict[str, str]] = {}
        if ini_path.name.casefold() in dir_files:
            try:
                ini_all = read_ini_values(ini_path)
            except OSError:
                ini_all = {}
        b2s_needs_pro_ini_sync = False
        if (b2spro_active or b2s_is_pro) and ini_all:
            b2s_sec = ini_all.get("plugin.b2s", {})
            b2spro_sec = ini_all.get("plugin.b2spro", {})
            for skey in B2SPRO_SETTINGS_KEYS:
                k_cf = skey.casefold()
                src_val = b2s_sec.get(k_cf, "")
                if src_val:
                    dst_val = b2spro_sec.get(k_cf, "")
                    if not dst_val or dst_val != src_val:
                        b2s_needs_pro_ini_sync = True
                        break
        sv_ini = ini_all.get("scoreview", {})
        bg_ini = ini_all.get("backglass", {})
        sv_disabled = sv_ini.get("scoreviewoutput") == "0"
        sv_has_b2s_prio = sv_ini.get("priority.b2s") == "40"
        sv_has_pup_prio = sv_ini.get("priority.pup") == "40"

        ps_real: PupScreensInfo | None = (
            inspect_pup_screens(pup_dir) if (pup_dir is not None and not pup_is_generated) else None
        )
        pup_claims_scoreview = bool(
            ps_real is not None
            and sv_has_pup_prio
            and (
                ps_real.has_active_scoreview
                or ps_real.has_active_topper
                or ps_real.has_injected_bg
            )
            and not (
                ps_real.scoreview_claims_empty
                and not is_native_pupdmd
                and not ps_real.has_active_topper
                and not ps_real.has_injected_bg
            )
        )
        colorization_kind = (
            detect_table_colorization(table_dir)
            if ("serum" in dir_subdirs or "vni" in dir_subdirs)
            else ""
        )
        has_colorization = bool(colorization_kind)
        sv_has_nixie_prio = sv_ini.get("priority.nixie") == "40"
        b2s_overlay_state = "none"
        b2s_has_3rd_dmd = False
        b2s_can_overlay = False
        is_b2s_self_contained = False
        b2s_scoreview_claimed = False
        b2s_duplicate_bg_dmd = False
        b2s_has_backglass_scores = False
        b2s_has_dmd_scores = False
        sidecar_exists = False
        if b2s_path is not None:
            if not b2s_cached_hit:
                b2s_insp = directb2s_inspect(b2s_path)
                has_tail_ov = _directb2s_tail_has_overlay(b2s_path)
            assert b2s_insp is not None
            b2s_duplicate_bg_dmd = b2s_insp.is_duplicate_bg_dmd
            b2s_has_backglass_scores = bool(
                b2s_insp.has_backglass_only_scores
                and not uses_flex_or_ultradmd
                and not is_native_pupdmd
                and not has_colorization
            )
            sidecar_path = _resolve_companion_file(
                table_dir, stem, B2S_OVERLAY_SIDECAR_SUFFIX, dir_files=dir_files
            )
            sidecar_exists = sidecar_path.name.casefold() in dir_files
            if not b2s_duplicate_bg_dmd:
                has_dmd_img = bool(
                    b2s_insp.has_dmd_image
                    or b2s_insp.has_dmd_elements
                    or b2s_insp.has_dmd_scores
                    or b2s_insp.has_sv_overlay
                )
                b2s_has_dmd_scores = bool(b2s_insp.has_dmd_scores)
                has_dmd_scores = bool(b2s_insp.has_dmd_scores or b2s_insp.has_sv_overlay)
                b2s_has_3rd_dmd = bool(has_dmd_img)
                if has_dmd_img and not b2s_cached_hit:
                    b2s_dmd_img_size = directb2s_dmd_image_size(b2s_path)
                b2s_fullframe = is_fullframe_b2s_dmd_image(b2s_dmd_img_size)
                b2s_can_overlay = bool(b2s_has_3rd_dmd and b2s_fullframe)
                is_b2s_self_contained = bool(has_dmd_scores and not has_tail_ov)
                if has_colorization and b2s_has_dmd_scores and not has_tail_ov:
                    if b2s_fullframe:
                        # Colorized segmented ROM (Serum/VNI) on a full-frame 3-screen B2S speaker panel:
                        # default to B2S + ScoreView <DMD> overlay (user can also switch to Nixie or PuP).
                        is_b2s_self_contained = False
                        notes.append(
                            f"Colorized ROM ({colorization_kind}) on 3-screen B2S with built-in segments — "
                            "defaults to B2S + ScoreView <DMD> overlay (also switchable to Nixie / PuP)"
                        )
                    else:
                        notes.append(
                            f"Colorized ROM ({colorization_kind}) detected — switch ScoreView to Static PNG (.nix), "
                            "Animated Video (PuP-Pack), or Global Default to display the colorized DMD"
                        )
                if has_tail_ov and not b2s_cached_hit:
                    b2s_dmd_rect = _read_b2s_dmd_rect(b2s_path)
                b2s_scoreview_claimed = bool(
                    (not pup_claims_scoreview)
                    and (not (has_custom_sv_nix or uses_vpmu) or sv_has_b2s_prio)
                    and (
                        has_tail_ov
                        or has_dmd_scores
                        or sidecar_exists
                        or (has_dmd_img and sv_has_b2s_prio)
                    )
                )
            if not b2s_cached_hit and b2s_size > 0:
                b2s_cache[b2s_cache_key] = {
                    "size": b2s_size,
                    "mtime_ns": b2s_mtime_ns,
                    "is_directb2s": True,
                    "has_dmd_image": bool(b2s_insp.has_dmd_image),
                    "has_dmd_elements": bool(b2s_insp.has_dmd_elements),
                    "has_dmd_scores": bool(b2s_insp.has_dmd_scores),
                    "has_sv_overlay": bool(b2s_insp.has_sv_overlay),
                    "has_bg_scores": bool(b2s_insp.has_bg_scores),
                    "duplicate_bg_dmd_image": bool(b2s_insp.duplicate_bg_dmd_image),
                    "dmd_type": b2s_insp.dmd_type,
                    "has_tail_ov": bool(has_tail_ov),
                    "dmd_img_size": list(b2s_dmd_img_size) if b2s_dmd_img_size is not None else None,
                    "b2s_dmd_rect": list(b2s_dmd_rect) if b2s_dmd_rect is not None else None,
                }
                cache_dirty = True

        user_overrode_b2s = bool(
            b2s_has_3rd_dmd
            and not sv_has_b2s_prio
            and (
                (pup_is_generated and sv_has_pup_prio)
                or (not has_tail_ov and (sv_has_nixie_prio or sv_disabled))
            )
        )
        dmd_disabled_now = sv_disabled or b2s_has_backglass_scores
        has_dmd = bool(
            (has_colorization and not sv_disabled)
            or (not dmd_disabled_now and has_dmd_if_enabled)
        )
        ini_priorities: dict[str, dict[str, str]] = {}
        sv_prio_out = {
            k: sv_ini[k]
            for k in ("priority.pup", "priority.b2s", "priority.nixie", "scoreviewoutput")
            if k in sv_ini and sv_ini[k] != ""
        }
        if sv_prio_out:
            ini_priorities["ScoreView"] = sv_prio_out
        bg_prio_out = {
            k: bg_ini[k]
            for k in ("priority.pup", "priority.b2s", "priority.nixie")
            if k in bg_ini and bg_ini[k] != ""
        }
        if bg_prio_out:
            ini_priorities["Backglass"] = bg_prio_out

        bg_media, bg_kind, bg_source = _find_table_bg_media(
            table_dir, stem, pup_dir, pup_is_generated, ctx.media_index
        )
        global_dmd_active = bool(
            ctx.nixie_defaults is not None and ctx.nixie_defaults.has_dmd_default and ctx.nixie_defaults.ini_matches
        )
        global_nodmd_active = bool(
            ctx.nixie_defaults is not None and ctx.nixie_defaults.has_nodmd_default
        )

        policy = resolve_display_policy(
            pup_screens=ps_real,
            is_native_pupdmd=is_native_pupdmd,
            has_b2s=b2s_path is not None,
            b2s_has_3rd_dmd=(b2s_has_3rd_dmd and not user_overrode_b2s),
            b2s_self_contained_dmd=is_b2s_self_contained,
            b2s_dmd_img_size=b2s_dmd_img_size,
            b2s_is_parked=pup_claims_scoreview,
            b2s_scoreview_claimed=(b2s_scoreview_claimed and not user_overrode_b2s),
            dmd_disabled=(sv_disabled or b2s_has_backglass_scores),
            scoreview_disabled=sv_disabled,
            topper_on_scoreview=bool(
                ctx.topper_on_sv or (pup_claims_scoreview and ps_real is not None and ps_real.has_active_topper)
            ),
            ini_path=ini_path,
            pup_off_fallback=bool(ctx.pup_off_fallback),
            has_dmd=has_dmd,
            has_table_media=bg_media is not None,
            has_global_dmd_default=global_dmd_active,
            custom_nix_scoreview=has_custom_sv_nix,
            is_vpmu=uses_vpmu,
        )
        b2s_fb_capable = bool(
            b2s_path is not None
            and b2s_has_3rd_dmd
            and not b2s_duplicate_bg_dmd
            and not sv_disabled
            and (is_b2s_self_contained or b2s_can_overlay or b2s_has_backglass_scores)
        )
        if b2s_path is not None and not b2s_duplicate_bg_dmd:
            if has_tail_ov:
                b2s_overlay_state = "active" if sidecar_exists else "native"
            elif is_b2s_self_contained:
                b2s_overlay_state = "native"
            elif sidecar_exists:
                b2s_overlay_state = "needs_reapply"
            elif has_colorization and b2s_has_dmd_scores and policy.b2s_type_b_fullframe:
                # Colorized segmented ROM (Serum/VNI) on full-frame 3-screen B2S speaker panel:
                # default to B2S + ScoreView <DMD> overlay even when Priority.B2S = 40 was already set.
                b2s_overlay_state = "eligible"
            elif b2s_has_3rd_dmd and (sv_has_b2s_prio or (policy.use_b2s_scoreview and not policy.b2s_type_b_fullframe)):
                # Non-DMD or non-full-frame 3-screen B2S artwork/speaker panel (e.g. classic alphanumeric/EM tables)
                b2s_overlay_state = "native"
            elif policy.b2s_type_b_fullframe or (b2s_can_overlay and not user_overrode_b2s and not has_custom_sv_nix and not uses_vpmu):
                b2s_overlay_state = "eligible"

        # Check for unconverted encrypted .pac colorizations inside 10.9 vni/
        pac_files: list[Path] = []
        vni_root = dir_subdirs.get("vni")
        if vni_root is not None:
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

        # Classify current ScoreView / FullDMD mode using the shared DisplayPolicy
        is_desktop = normalize_cabinet_profile(ctx.cabinet_profile) == "desktop"
        needs_attention = False
        attention_reason = ""
        fix_details: list[str] = []

        def _flag_fix(reason: str, *details: str) -> None:
            nonlocal needs_attention, attention_reason
            if not needs_attention:
                needs_attention = True
                attention_reason = reason
            for d in details:
                if d and d not in fix_details:
                    fix_details.append(d)

        nix_is_deliberate_pup_fallback = bool(
            has_nix and (sv_ini.get("priority.nixie") == "35" or nix_bg_source == "plain-dmd")
        )
        if policy.use_b2s_scoreview:
            if ps_real is not None and ps_real.scoreview_claims_empty and pup_dir is not None:
                notes.append(
                    f"PuP-Pack ({pup_dir.name}) Screen {ps_real.scoreview_screen_num} is empty ForceBack; "
                    "using 3-screen .directb2s on ScoreView"
                )
            if b2s_overlay_state == "active":
                scoreview_mode = "b2s-overlay"
                if not sv_disabled and ini_needs_b2s_scoreview_fix(ini_path):
                    _flag_fix(
                        "3-screen B2S ScoreView missing Priority.B2S = 40",
                        f"Set [ScoreView] Priority.B2S = 40 in {stem}.ini (and remove any conflicting PuP/Nixie or windowed ScoreView keys).",
                    )
            elif b2s_overlay_state == "native" or is_b2s_self_contained:
                scoreview_mode = "b2s-native"
                if not sv_disabled and ini_needs_b2s_scoreview_fix(ini_path):
                    _flag_fix(
                        "3-screen B2S ScoreView missing Priority.B2S = 40",
                        f"Set [ScoreView] Priority.B2S = 40 in {stem}.ini so VPX 10.9 renders the 3-screen .directb2s on ScoreView.",
                    )
            else:
                scoreview_mode = "b2s-needs-overlay"
                if b2s_overlay_state == "needs_reapply":
                    _flag_fix(
                        "Updated .directb2s missing saved DMD overlay",
                        f"Re-embed the saved <DMD Target=\"ScoreView\"> overlay into {stem}.directb2s from {stem}{B2S_OVERLAY_SIDECAR_SUFFIX}.",
                        f"Set [ScoreView] Priority.B2S = 40 in {stem}.ini.",
                    )
                else:
                    _flag_fix(
                        "3-screen B2S speaker panel without ScoreView <DMD> overlay",
                        f"Embed a reversible <DMD Target=\"ScoreView\"> cutout into {stem}.directb2s and save {stem}{B2S_OVERLAY_SIDECAR_SUFFIX}.",
                        f"Set [ScoreView] Priority.B2S = 40 in {stem}.ini so VPX 10.9 renders the 3-screen B2S speaker panel behind your DMD.",
                    )
        elif ps_real is not None and pup_dir is not None:
            if policy.is_pure_bg_only_pup:
                if ps_real.has_injected_bg:
                    scoreview_mode = "pup-video"
                    notes.append(f"Backglass PuP-Pack ({pup_dir.name}) + injected FullDMD ({ps_real.injected_bg_file})")
                    if ps_real.injected_bg_invalid:
                        _flag_fix(
                            "Injected FullDMD targets remapped Screen 5 (moves to Screen 1)",
                            f"Re-patch pupvideos/{pup_dir.name}/screens.pup, playlists.pup, and triggers.pup to move the FullDMD background onto Screen 1.",
                            f"Ensure [ScoreView] Priority.PUP = 40 in {stem}.ini.",
                        )
                    elif has_nix and not nix_is_deliberate_pup_fallback and is_migrator_generated_nix(nix_path):
                        _flag_fix(
                            "Stale migrator .nix alongside FullDMD PuP background",
                            f"Remove the obsolete migrator-generated {stem}.nix so PuP-Pack ScoreView owns the display cleanly.",
                        )
                elif has_nix:
                    if not nix_has_pic and nix_has_dmd:
                        scoreview_mode = "plain-dmd"
                    elif nix_has_dmd is False and nix_bg_source == "default-nodmd":
                        scoreview_mode = "global-default-nodmd"
                        nix_bg_source = "global-default-nodmd"
                    elif nix_has_dmd is False:
                        scoreview_mode = "nix-nodmd"
                    else:
                        scoreview_mode = "nix"
                    notes.append(f"Backglass PuP-Pack ({pup_dir.name}) + Static .nix ScoreView")
                else:
                    if not sv_disabled and has_dmd and global_dmd_active:
                        scoreview_mode = "global-default-dmd"
                        nix_bg_source = "global-default-dmd"
                    elif not sv_disabled and (not has_dmd) and global_nodmd_active:
                        scoreview_mode = "global-default-nodmd"
                        nix_bg_source = "global-default-nodmd"
                    else:
                        scoreview_mode = "plain"
                    notes.append(f"Backglass-only PuP-Pack ({pup_dir.name})")
            else:
                scoreview_mode = "pup-real"
                if ps_real.has_injected_bg:
                    notes.append(f"PuP-Pack ScoreView background injected ({ps_real.injected_bg_file})")
                if is_native_pupdmd and is_migrator_generated_displays_pup(pup_dir / "displays.pup"):
                    _flag_fix(
                        "Native PuPDMD original has stale generated displays.pup",
                        f"Remove migrator-generated pupvideos/{pup_dir.name}/displays.pup (this table draws its own native PuPDMD scores, so a separate displays.pup creates a duplicate/misaligned DMD window).",
                    )
                elif ps_real.retarget_s5_children_to_s1:
                    ch_s = ", ".join(str(s) for s in ps_real.retarget_s5_children_to_s1)
                    _flag_fix(
                        f"PuP-Pack child screen(s) ({ch_s}) target remapped Screen 5 (moves to Screen 1)",
                        f"Update CustomPos parent references for screen(s) {ch_s} in pupvideos/{pup_dir.name}/screens.pup from Screen 5 to Screen 1.",
                    )
                elif (
                    not is_native_pupdmd
                    and not sv_disabled
                    and (policy.use_pup_scoreview or not ps_real.custompos_issue)
                    and not (pup_dir / "displays.pup").is_file()
                ):
                    _flag_fix(
                        "Real PuP-Pack missing displays.pup",
                        f"Create pupvideos/{pup_dir.name}/displays.pup with your cabinet ScoreView DMD cutout so your DMD renders on top of the PuP-Pack background.",
                        f"Ensure [ScoreView] Priority.PUP = 40 in {stem}.ini.",
                    )
                elif (
                    (ps_real.scoreview_is_popup_only or policy.want_pup_topper)
                    and not is_native_pupdmd
                    and not sv_disabled
                    and not ps_real.has_injected_bg
                    and bg_media is not None
                ):
                    _flag_fix(
                        "PuP-Pack needs ScoreView background behind Topper/popups",
                        f"Inject {bg_media.name} into pupvideos/{pup_dir.name}/FullDMD_VPX109/ and patch screens.pup/playlists.pup/triggers.pup so Topper/popup clips play over a FullDMD background.",
                        f"Ensure [ScoreView] Priority.PUP = 40 in {stem}.ini.",
                    )
                elif has_nix and not nix_is_deliberate_pup_fallback and is_migrator_generated_nix(nix_path):
                    _flag_fix(
                        "Stale migrator .nix alongside PuP-Pack ScoreView",
                        f"Remove the obsolete migrator-generated {stem}.nix superseded by pupvideos/{pup_dir.name}.",
                    )
        elif pup_dir is not None and pup_is_generated:
            scoreview_mode = "pup-video"
        elif has_nix:
            if has_custom_sv_nix:
                scoreview_mode = "nix"
                if custom_nix_kind == "VPMU":
                    notes.append(
                        f"VPMU plugin ScoreView layout ({nix_path.name} via ctrl://VPMU; "
                        "uses full ScoreView automatically — 3-screen B2S Priority.B2S not needed)"
                    )
                else:
                    notes.append(f"Custom Nixie ScoreView layout ({nix_path.name})")
            elif not nix_has_pic and nix_has_dmd:
                scoreview_mode = "plain-dmd"
            elif nix_has_dmd is False and nix_bg_source == "default-nodmd":
                scoreview_mode = "global-default-nodmd"
                nix_bg_source = "global-default-nodmd"
            elif nix_has_dmd is False:
                scoreview_mode = "nix-nodmd"
            else:
                scoreview_mode = "nix"
        else:
            if sv_disabled:
                scoreview_mode = "blank-nodmd"
            elif has_dmd and global_dmd_active:
                scoreview_mode = "global-default-dmd"
                nix_bg_source = "global-default-dmd"
            else:
                scoreview_mode = "plain"

        if uses_vpmu:
            if has_nix and (custom_nix_kind == "VPMU" or has_custom_sv_nix):
                scoreview_mode = "nix"
                if custom_nix_kind == "VPMU" and not any("VPMU" in n for n in notes):
                    notes.append(
                        f"VPMU plugin ScoreView layout ({nix_path.name} via ctrl://VPMU; "
                        "uses full ScoreView automatically — 3-screen B2S Priority.B2S not needed)"
                    )
                elif has_custom_sv_nix and not any("Custom Nixie" in n for n in notes):
                    notes.append(f"Custom Nixie ScoreView layout ({nix_path.name})")
            elif not policy.use_b2s_scoreview and not policy.use_pup_scoreview and not sv_disabled:
                _flag_fix(
                    "VPMU table missing ScoreView .nix layout",
                    f"Create universal multi-resolution VPMU {comp_stem}.nix (1360x768, 1280x720, 1366x768, 1280x390, 1920x445, etc. via ctrl://VPMU/display?id=0) so VPX 10.9 renders the VPMU display on ScoreView.",
                )

        # PinMAME tables whose .directb2s already renders scores on the backglass still emit a live
        # PinMAME display in VPX 10.9 unless masked by a Picture-only .nix, ScoreViewOutput = 0, or
        # a 3-screen B2S. Reflect what VPX 10.9 actually renders right now and flag for repair.
        b2s_bg_score_unmasked = bool(
            b2s_has_backglass_scores
            and uses_vpinmame
            and not sv_disabled
            and scoreview_mode == "plain"
        )
        if b2s_bg_score_unmasked:
            if global_dmd_active:
                scoreview_mode = "global-default-dmd"
                nix_bg_source = "global-default-dmd"
            _flag_fix(
                "Backglass already renders scores — add Picture-only .nix to hide redundant DMD",
                f"Write a Picture-only {stem}.nix (using table media or Default Without-DMD) so VPX 10.9 hides the redundant PinMAME score display on ScoreView.",
            )

        # Determine PuP-Off fallback state (used when launching with [Plugin.PUP] Enable = 0 via -TableIni)
        pup_off_supported = bool((not is_desktop) and scoreview_mode in {"pup-real", "pup-video"})
        pup_off_mode = "na" if is_desktop else "same"
        if pup_off_supported:
            if sv_ini.get("priority.b2s") == "35" and b2s_path is not None and b2s_fb_capable:
                if has_tail_ov:
                    pup_off_mode = "b2s-overlay"
                elif is_b2s_self_contained:
                    pup_off_mode = "b2s-native"
                else:
                    pup_off_mode = "b2s-needs-overlay"
            elif sv_ini.get("priority.nixie") == "35" and has_nix and nix_has_pic:
                pup_off_mode = "nix"
            elif has_nix and not nix_has_pic:
                pup_off_mode = "plain"
            elif global_dmd_active and has_dmd:
                pup_off_mode = "global-default"
            else:
                pup_off_mode = "plain"

        if ps_real is not None:
            if policy.backglass_needs_b2s_priority:
                if ini_needs_b2s_backglass_fix(ini_path):
                    _flag_fix(
                        "PuP-Pack Screen 2 blanks .directb2s backglass (sets [Backglass] Priority.B2S = 40)",
                        f"Set [Backglass] Priority.B2S = 40 in {stem}.ini so VPX 10.9 displays {stem}.directb2s instead of an empty PuP Screen 2.",
                    )
                if ps_real.backglass_popup_child_count > 0:
                    notes.append(
                        f"Hybrid PuP + .directb2s backglass ({ps_real.backglass_popup_child_count} ForcePop screen(s); "
                        "uses [Backglass] Priority.B2S = 40 because VPX 10.9.0 RC4 cannot composite PuP over live B2S)"
                    )
                else:
                    notes.append("Empty PuP Screen 2 alongside .directb2s (uses [Backglass] Priority.B2S = 40)")
            elif policy.backglass_clear_stale_b2s:
                _flag_fix(
                    "Active Backglass PuP-Pack blocked by stale [Backglass] Priority.B2S = 40",
                    f"Remove stale [Backglass] Priority.B2S = 40 from {stem}.ini so the active Backglass PuP-Pack renders instead of the static .directb2s.",
                )

        if b2s_duplicate_bg_dmd:
            notes.append(
                'Ignoring .directb2s <DMDImage> (duplicates <BackglassImage> with no Parent="DMD" elements)'
            )
            if has_tail_ov or sidecar_exists or sv_has_b2s_prio:
                _flag_fix(
                    "Duplicate Backglass in .directb2s <DMDImage> — remove B2S overlay",
                    f'Strip migrator <DMD Target="ScoreView"> overlay and sidecar from {stem}.directb2s (its <DMDImage> duplicates <BackglassImage>).',
                    f"Clear [ScoreView] Priority.B2S = 40 in {stem}.ini and use a Picture-only .nix (or Default Without-DMD) so the Backglass is not duplicated on ScoreView.",
                )
            elif scoreview_mode == "plain":
                _flag_fix(
                    "Duplicate Backglass in .directb2s <DMDImage> needs Picture-only .nix (or ScoreView disable)",
                    f"Write a Picture-only {stem}.nix (Priority.Nixie = 40) or disable ScoreView so VPX 10.9 does not duplicate the Backglass onto ScoreView.",
                )

        if scoreview_mode in {"nix-nodmd", "global-default-nodmd", "blank-nodmd"}:
            dmd_visible = False
        elif scoreview_mode in {"nix", "plain-dmd", "global-default-dmd", "b2s-overlay", "pup-video"}:
            dmd_visible = True
        elif scoreview_mode == "b2s-native":
            dmd_visible = bool(is_b2s_self_contained or has_tail_ov)
        elif scoreview_mode == "pup-real":
            dmd_visible = bool(is_native_pupdmd or (pup_dir is not None and (pup_dir / "displays.pup").is_file()))
        elif scoreview_mode == "b2s-needs-overlay":
            dmd_visible = bool(has_dmd)
        else:
            dmd_visible = bool((has_dmd or b2s_bg_score_unmasked) and not sv_disabled)

        if is_desktop:
            # In 1-screen Desktop profile, suppress 3-screen-only ScoreView/Backglass/B2S/PuP attention flags
            needs_attention = False
            attention_reason = ""
            fix_details.clear()

        rom_alias_lhs, rom_alias_target, rom_variant_candidates, rom_variant_offer = _inspect_table_rom_alias(
            table_dir, rom, info_meta
        )

        if uses_vpinmame and rom:
            alias_tgt, need_alias_txt, need_tgt_zip = _builtin_alias_status(table_dir, rom)
            if alias_tgt and (need_alias_txt or need_tgt_zip):
                notes.append(
                    f"Built-in VPinMAME alias {rom} -> {alias_tgt}: VPX 10.9 libpinmame requires pinmame/alias.txt and {alias_tgt}.zip"
                )
                alias_details: list[str] = []
                if need_alias_txt:
                    alias_details.append(
                        f"Add '{rom},{alias_tgt}' to pinmame/alias.txt so VPX 10.9's libpinmame plugin resolves ROM '{rom}'."
                    )
                if need_tgt_zip:
                    alias_details.append(
                        f"Copy pinmame/roms/{rom}.zip to pinmame/roms/{alias_tgt}.zip for the aliased ROM name."
                    )
                _flag_fix(
                    f"ROM '{rom}' needs pinmame/alias.txt -> '{alias_tgt}' for VPX 10.9 PinMAME",
                    *alias_details,
                )

            pup_alias_hit = _aliased_pup_mismatch(table_dir, rom, rom_alias_target)
            if pup_alias_hit is not None:
                src_pup_dir, _, replace_synth = pup_alias_hit
                synth_note = " (replacing synthetic FullDMD folder)" if replace_synth else ""
                _flag_fix(
                    f"PuP-Pack folder 'pupvideos/{src_pup_dir.name}/' does not match script ROM '{rom}'",
                    f"Rename pupvideos/{src_pup_dir.name}/ -> pupvideos/{rom}/{synth_note} so VPX 10.9's PuP plugin loads this table's PuP-Pack and songs when aliased via pinmame/alias.txt.",
                )

        if has_pac_only:
            pac_names = ", ".join(p.name for p in pac_files[:3])
            if len(pac_files) > 3:
                pac_names += f" (+{len(pac_files) - 3} more)"
            _flag_fix(
                "Encrypted .pac colorization needs conversion to .pal/.vni",
                f"Decrypt {pac_names} inside 10.9 vni/ into native .pal + .vni files via tools/pac_convert.py (requires your vni.key; never modifies 10.8).",
            )

        lp_cnt, lp_max, lp_rel = check_tree_path_lengths(table_dir)
        if lp_cnt > 0:
            lp_msg = format_path_length_warning(lp_cnt, lp_max, lp_rel)
            notes.append(lp_msg)
            _flag_fix(
                f"{lp_cnt} file(s) exceed Windows 260-char path limit (max {lp_max} chars)",
                f"Manual check needed: {lp_msg}. Shorten the table folder or move your VPX 10.9 folder closer to drive root (e.g. C:\\VPX109\\Tables).",
            )

        in_popper_109: bool | None = None
        if ctx.popper_109_stems is not None:
            in_popper_109 = (
                stem.casefold() in ctx.popper_109_stems
                or folder_name.casefold() in ctx.popper_109_stems
            )

        # Populate editable DMD position targets ONLY for renderers that are active (or PuP-Off fallbacks)
        dmd_targets: dict[str, dict[str, Any]] = {}
        cw_def, ch_def, dx_def, dy_def, dw_def, dh_def = ctx.default_cutout
        if has_nix and scoreview_mode in {"nix", "plain-dmd", "pup-real", "pup-video"}:
            nix_info = _read_nix_dmd_info(nix_path)
            if nix_info is not None:
                dmd_targets["nix"] = {
                    "canvas": [nix_info[0], nix_info[1]],
                    "rect": [nix_info[2], nix_info[3], nix_info[4], nix_info[5]],
                    "bg_rel": nix_info[6],
                    "is_pup_fallback": bool(scoreview_mode in {"pup-real", "pup-video"}),
                }
        if (
            b2s_path is not None
            and not b2s_duplicate_bg_dmd
            and not is_b2s_self_contained
            and scoreview_mode in {"b2s-overlay", "b2s-needs-overlay", "pup-real", "pup-video"}
            and is_fullframe_b2s_dmd_image(b2s_dmd_img_size)
            and b2s_dmd_img_size is not None
        ):
            iw, ih = b2s_dmd_img_size
            cur_b2s_rect = b2s_dmd_rect
            if cur_b2s_rect is None:
                # Default to a centered speaker-panel cutout in <DMDImage> pixel space
                cur_b2s_rect = (round(iw * 0.20), round(ih * 0.28), round(iw * 0.60), round(ih * 0.44))
            dmd_targets["b2s"] = {
                "canvas": [iw, ih],
                "rect": [cur_b2s_rect[0], cur_b2s_rect[1], cur_b2s_rect[2], cur_b2s_rect[3]],
                "has_overlay": b2s_dmd_rect is not None,
                "is_pup_fallback": bool(scoreview_mode in {"pup-real", "pup-video"}),
            }
        if pup_dir is not None and not is_native_pupdmd and scoreview_mode in {"pup-real", "pup-video"}:
            pup_rect = _read_pup_dmd_rect(pup_dir, cw_def, ch_def)
            if pup_rect is not None:
                dmd_targets["pup"] = {
                    "canvas": [cw_def, ch_def],
                    "rect": [pup_rect[0], pup_rect[1], pup_rect[2], pup_rect[3]],
                }

        tbl_obj = Table109Status(
            stem=stem,
            table_dir=table_dir,
            vpx=vpx,
            folder_name=folder_name,
            companion_stem=comp_stem,
            rom=rom,
            rom_alias_lhs=rom_alias_lhs,
            rom_alias_target=rom_alias_target,
            rom_variant_candidates=rom_variant_candidates,
            rom_variant_offer=rom_variant_offer,
            uses_vpinmame=uses_vpinmame,
            uses_vpmu=uses_vpmu,
            is_native_pupdmd=is_native_pupdmd,
            has_dmd=has_dmd,
            dmd_visible=dmd_visible,
            has_colorization=has_colorization,
            colorization_kind=colorization_kind,
            b2s_has_3rd_dmd=b2s_has_3rd_dmd,
            b2s_can_overlay=b2s_can_overlay,
            b2s_self_contained=is_b2s_self_contained,
            b2s_duplicate_bg_dmd=b2s_duplicate_bg_dmd,
            b2s_has_backglass_scores=b2s_has_backglass_scores,
            scoreview_mode=scoreview_mode,
            nix_has_dmd=nix_has_dmd,
            nix_bg_source=nix_bg_source,
            pup_off_mode=pup_off_mode,
            pup_off_supported=pup_off_supported,
            b2s_fallback_capable=b2s_fb_capable,
            ini_priorities=ini_priorities,
            b2s_overlay_state=b2s_overlay_state,
            b2s_path=b2s_path,
            b2s_is_pro=b2s_is_pro,
            b2s_needs_pro_ini_sync=b2s_needs_pro_ini_sync,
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
            fix_details=fix_details,
            notes=notes,
            dmd_targets=dmd_targets,
            vpx_info=vpx_info,
            info_meta=info_meta,
            vps_status=vps_status,
            vpx_mtime=vpx_mtime,
            vpx_size=vpx_size,
        )
        for tgt_k, tgt_info in tbl_obj.dmd_targets.items():
            prev = resolve_109_dmd_preview_media(tbl_obj, tgt_k)
            if prev is not None:
                tgt_info["preview_kind"] = "video" if prev["kind"] == "video_file" else "image"
                tgt_info["preview_label"] = str(prev.get("label") or "")
            else:
                tgt_info["preview_kind"] = ""
                tgt_info["preview_label"] = ""

        # Populate a ScoreView preview descriptor for modes without an editable DMD target
        # (3-Screen B2S Native, Global Defaults, Picture-only .nix, Native PuPDMD, Plain/Blank)
        sv_prev: dict[str, Any] | None = None
        if scoreview_mode == "b2s-native" and b2s_path is not None:
            iw, ih = b2s_dmd_img_size if b2s_dmd_img_size is not None else (cw_def, ch_def)
            sv_prev = {
                "kind": "b2s",
                "canvas": [iw, ih],
                "rect": None,
                "editable": False,
                "edit_global": False,
                "label": "3-Screen B2S Native" if is_b2s_self_contained else "3-Screen B2S Panel (DMD Hidden)",
                "note": (
                    "Scores are built into this .directb2s (read-only preview)."
                    if is_b2s_self_contained
                    else "3-screen B2S speaker panel without a DMD overlay. Check 'Show DMD on ScoreView' to add one."
                ),
                "has_media": True,
            }
        elif scoreview_mode == "global-default-dmd":
            gd_rect = (
                list(ctx.nixie_defaults.dmd_rect)
                if (ctx.nixie_defaults is not None and ctx.nixie_defaults.dmd_rect is not None)
                else [dx_def, dy_def, dw_def, dh_def]
            )
            sv_prev = {
                "kind": "global-dmd",
                "canvas": [cw_def, ch_def],
                "rect": gd_rect,
                "editable": False,
                "edit_global": True,
                "label": "Global Default (With-DMD)",
                "note": "Shared across all Global Default DMD tables via Nixie LayoutFolder.",
                "has_media": bool(ctx.nixie_defaults is not None and ctx.nixie_defaults.has_dmd_default),
            }
        elif scoreview_mode == "global-default-nodmd":
            sv_prev = {
                "kind": "global-nodmd",
                "canvas": [cw_def, ch_def],
                "rect": None,
                "editable": False,
                "edit_global": True,
                "label": "Global Default (Without-DMD)",
                "note": "Shared No-DMD artwork via per-table .nix (DMD hidden).",
                "has_media": bool(ctx.nixie_defaults is not None and ctx.nixie_defaults.has_nodmd_default),
            }
        elif scoreview_mode == "nix-nodmd" and has_nix:
            pic_info = _read_nix_picture_info(nix_path)
            p_cw, p_ch, p_rel = pic_info if pic_info is not None else (cw_def, ch_def, "")
            tbl_obj.scoreview_preview = {"bg_rel": p_rel}
            nix_prev = resolve_109_dmd_preview_media(tbl_obj, "nix")
            sv_prev = {
                "kind": "nix",
                "canvas": [p_cw, p_ch],
                "rect": None,
                "bg_rel": p_rel,
                "editable": False,
                "edit_global": False,
                "label": "Static PNG (.nix — No DMD)",
                "note": "Picture-only .nix (DMD hidden). Check 'Show DMD on ScoreView' to add and position a DMD.",
                "has_media": nix_prev is not None,
            }
        elif scoreview_mode == "pup-real" and "pup" not in tbl_obj.dmd_targets:
            pup_prev = resolve_109_dmd_preview_media(tbl_obj, "pup")
            sv_prev = {
                "kind": "pup",
                "canvas": [cw_def, ch_def],
                "rect": None,
                "editable": False,
                "edit_global": False,
                "label": "Native PuPDMD" if is_native_pupdmd else "Real PuP-Pack (DMD Hidden)",
                "note": (
                    "Native PuPDMD scores are drawn by the table script (read-only preview)."
                    if is_native_pupdmd
                    else "PuP-Pack ScoreView without a displays.pup DMD overlay."
                ),
                "has_media": pup_prev is not None,
            }
        elif scoreview_mode in {"plain", "plain-dmd"}:
            sv_prev = {
                "kind": "plain",
                "canvas": [cw_def, ch_def],
                "rect": [dx_def, dy_def, dw_def, dh_def] if dmd_visible else None,
                "editable": False,
                "edit_global": False,
                "label": "Plain DMD (No Background)" if dmd_visible else "Plain ScoreView (No Background)",
                "note": (
                    "No ScoreView background image — VPX renders a plain DMD over black."
                    if dmd_visible
                    else "No background image and no DMD configured on ScoreView."
                ),
                "has_media": False,
            }
        elif scoreview_mode == "blank-nodmd":
            sv_prev = {
                "kind": "blank",
                "canvas": [cw_def, ch_def],
                "rect": None,
                "editable": False,
                "edit_global": False,
                "label": "Blank ScoreView (Off)",
                "note": "ScoreViewOutput = 0 disables the ScoreView window for this table.",
                "has_media": False,
            }
        tbl_obj.scoreview_preview = sv_prev
        results.append(tbl_obj)
        scanned_count += 1
        snap_tables[snap_key] = {
            "fp": table_fp,
            "status": _table_status_to_cache_dict(tbl_obj),
        }
        snap_dirty = True

    if not only_set and not cancelled:
        stale_vpx = [k for k in vpx_cache if k not in seen_vpx_keys]
        for k in stale_vpx:
            del vpx_cache[k]
            cache_dirty = True
        stale_b2s = [k for k in b2s_cache if k not in seen_b2s_keys]
        for k in stale_b2s:
            del b2s_cache[k]
            cache_dirty = True
        stale_snap = [k for k in snap_tables if k not in seen_snap_keys]
        for k in stale_snap:
            del snap_tables[k]
            snap_dirty = True
        if snap_cache.get("context_sig") != cur_ctx_sig:
            snap_cache["context_sig"] = cur_ctx_sig
            snap_dirty = True
    if cache_dirty or (force_full and not only_set and not cancelled):
        _save_scan_meta_cache(dest_tables, scan_cache)
    if snap_dirty:
        if snap_cache.get("context_sig") is None:
            snap_cache["context_sig"] = cur_ctx_sig
        snap_cache["tables"] = snap_tables
        _save_scan_snapshot_cache(dest_tables, snap_cache)

    if stats_out is not None:
        stats_out["total"] = len(results)
        stats_out["cached"] = cached_count
        stats_out["scanned"] = scanned_count
        stats_out["force_full"] = 1 if force_full else 0

    return results


def _aliased_pup_mismatch(
    table_dir: Path,
    rom: str,
    alias_target: str,
) -> tuple[Path, Path, bool] | None:
    """Detect a real ``pupvideos/<alias_target>/`` pack stranded under an aliased ROM name.

    VPX 10.9's ``libpinmame`` broadcasts the script ROM name (``rom``) to the PuP plugin
    even when ``pinmame/alias.txt`` maps ``rom,alias_target``. Returns
    ``(src_pup_dir, dst_pup_dir, replace_synthetic)`` when ``pupvideos/<alias_target>/``
    should be renamed to ``pupvideos/<rom>/``.
    """
    lhs = (rom or "").strip()
    rhs = (alias_target or "").strip()
    if not lhs or not rhs or lhs.casefold() == rhs.casefold():
        return None
    pup_root = _find_child_ci(table_dir, "pupvideos", want_dir=True)
    if pup_root is None or not pup_root.is_dir():
        return None
    src_pup = _find_child_ci(pup_root, rhs, want_dir=True)
    if src_pup is None or not src_pup.is_dir():
        return None
    if _find_child_ci(src_pup, FULLDMD_PUP_MARKER, want_dir=False) is not None:
        return None
    dst_existing = _find_child_ci(pup_root, lhs, want_dir=True)
    if dst_existing is None:
        return (src_pup, pup_root / lhs, False)
    if _find_child_ci(dst_existing, FULLDMD_PUP_MARKER, want_dir=False) is not None:
        return (src_pup, dst_existing, True)
    return None


def _builtin_alias_status(table_dir: Path, rom: str) -> tuple[str | None, bool, bool]:
    """Return ``(target_rom, needs_alias_txt, needs_target_zip_copy)`` for built-in or ``_``-prefix VPinMAME aliases."""
    if not rom:
        return None, False, False
    pm_dir = table_dir / "pinmame"
    alias_path = pm_dir / "alias.txt"
    has_alias = False
    if alias_path.is_file():
        try:
            for raw in read_text(alias_path).splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "," not in line:
                    continue
                lhs = line.split(",", 1)[0].strip()
                if lhs.casefold() == rom.casefold():
                    has_alias = True
                    break
        except OSError:
            pass

    roms_dir = pm_dir / "roms"
    rom_zips: dict[str, Path] = {}
    if roms_dir.is_dir():
        try:
            for p in roms_dir.iterdir():
                if p.is_file() and p.suffix.casefold() == ".zip":
                    rom_zips[p.stem.casefold()] = p
        except OSError:
            pass

    target = BUILTIN_VPM_ALIASES.get(rom.casefold())
    if target:
        has_target_zip = target.casefold() in rom_zips
        has_old_zip = rom.casefold() in rom_zips
        return target, (not has_alias), (not has_target_zip and has_old_zip)

    # Also match Migrate's PinMAME underscore-prefix rule (e.g. `poto` -> `poto_a32.zip`)
    if rom.casefold() not in rom_zips and rom_zips:
        nvram_dir = pm_dir / "nvram"
        nvram_map: dict[str, Path] = {}
        if nvram_dir.is_dir():
            try:
                for p in nvram_dir.iterdir():
                    if p.is_file():
                        nvram_map[p.stem.casefold()] = p
            except OSError:
                pass
        prefix_zip = select_prefix_rom_zip(rom, rom_zips, nvram=nvram_map)
        if prefix_zip is not None:
            return prefix_zip.stem, (not has_alias), False

    return None, False, False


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
        merge_sections=[(section, dict(non_del), note)],
    )


def _append_ini_merge(
    plan: TablePlan,
    table_dir: Path,
    stem: str,
    section: str,
    values: dict[str, str],
    note: str,
) -> None:
    """Append or combine an INI section merge into ``plan.transfers`` without clobbering prior sections."""
    ini_tr = _plan_ini_merge(table_dir, stem, section, values, note)
    if ini_tr is None:
        return
    for idx, existing in enumerate(plan.transfers):
        if existing.kind == "ini" and existing.dest == ini_tr.dest:
            prior_merges = list(existing.merge_sections or [])
            new_merges = list(ini_tr.merge_sections or [(section, dict(values), note)])
            combined_merges = prior_merges + new_merges
            combined_note = f"{existing.note}; {note}" if existing.note else note
            if existing.action == "CREATE" and existing.payload is not None:
                merged_txt = merge_ini_section(
                    existing.payload.decode("utf-8", errors="replace"),
                    section,
                    values,
                    header_comment=note,
                )
                plan.transfers[idx] = Transfer(
                    action="CREATE",
                    source=None,
                    dest=existing.dest,
                    kind="ini",
                    note=combined_note,
                    payload=merged_txt.encode("utf-8"),
                    merge_sections=combined_merges,
                )
            else:
                plan.transfers[idx] = Transfer(
                    action="UPDATE",
                    source=None,
                    dest=existing.dest,
                    kind="ini",
                    note=combined_note,
                    merge_sections=combined_merges,
                    already_exists=True,
                )
            return
    plan.transfers.append(ini_tr)


_EXTENDED_MANAGE_MODES = {"global-default", "plain-dmd", "blank-nodmd", "b2s-overlay", "b2s-native"}


def _normalize_manage_mode(raw: str | None) -> str:
    low = (raw or "").strip().casefold()
    if low in _EXTENDED_MANAGE_MODES:
        return low
    return normalize_fulldmd_mode(low)


def _normalize_fallback_override(raw: str | None) -> str:
    low = (raw or "").strip().casefold()
    if low in {"auto", "b2s", "nix", "global-default", "none"}:
        return low
    return "auto"


def plan_109_display_actions(
    tables: Sequence[Table109Status],
    ctx: Manage109Context,
    *,
    fulldmd_mode: str = "pup-video",
    stems: Sequence[str] = (),
    mode_overrides: dict[str, str] | None = None,
    pup_off_fallback: bool | None = None,
    fallback_overrides: dict[str, str] | None = None,
    dmd_overrides: dict[str, str] | None = None,
) -> list[TablePlan]:
    """Build exact per-file ``Transfer`` plans to apply display / FullDMD / PuP-Off setup on 10.9 tables.

    Delegates directly to the shared ``scoreview.plan_scoreview_setup`` orchestrator used by
    ``planner.py`` so Migrate and Manage 10.9 stay strictly in sync.
    """
    default_mode = _normalize_manage_mode(fulldmd_mode)
    ov_map = {k.casefold(): _normalize_manage_mode(v) for k, v in (mode_overrides or {}).items() if k}
    fb_map = {k.casefold(): _normalize_fallback_override(v) for k, v in (fallback_overrides or {}).items() if k}
    dmd_ov_map = {
        k.casefold(): v.strip().casefold()
        for k, v in (dmd_overrides or {}).items()
        if k and (v or "").strip().casefold() in {"show", "hide"}
    }
    eff_pup_off = ctx.pup_off_fallback if pup_off_fallback is None else bool(pup_off_fallback)
    stem_filter = {s.casefold() for s in stems if s}
    if not stem_filter and (ov_map or fb_map or dmd_ov_map):
        stem_filter = set(ov_map.keys()) | set(fb_map.keys()) | set(dmd_ov_map.keys())
    global_dmd_active = bool(
        (ctx.nixie_defaults is not None and ctx.nixie_defaults.has_dmd_default and ctx.nixie_defaults.ini_matches)
        or ctx.default_dmd_bg is not None
    )
    global_nodmd_active = bool(
        (ctx.nixie_defaults is not None and ctx.nixie_defaults.has_nodmd_default)
        or ctx.default_nodmd_bg is not None
    )
    nodmd_img_path: Path | None = None
    if ctx.nixie_defaults is not None and ctx.nixie_defaults.nodmd_image_path:
        nodmd_img_path = Path(ctx.nixie_defaults.nodmd_image_path)
    elif ctx.default_nodmd_bg is not None and ctx.nixie_layout_folder is not None:
        suf = ctx.default_nodmd_bg.suffix.casefold()
        nodmd_img_path = ctx.nixie_layout_folder / f"{DEFAULT_NODMD_IMG_STEM}{suf if suf in NIX_IMAGE_EXT else '.png'}"
    plans: list[TablePlan] = []

    for tbl in tables:
        if stem_filter and tbl.stem.casefold() not in stem_filter:
            continue
        mode = ov_map.get(tbl.stem.casefold(), default_mode)
        fb_override = fb_map.get(tbl.stem.casefold(), "auto")
        dmd_vis = dmd_ov_map.get(tbl.stem.casefold())
        plan = TablePlan(stem=tbl.stem, vpx=tbl.vpx, dest_dir=tbl.table_dir, rom=tbl.rom or None)
        tdir = tbl.table_dir
        if tbl.uses_vpinmame and tbl.rom:
            alias_tgt, need_alias_txt, need_tgt_zip = _builtin_alias_status(tdir, tbl.rom)
            if alias_tgt and need_alias_txt:
                alias_dest = tdir / "pinmame" / "alias.txt"
                existing_alias = ""
                if alias_dest.is_file():
                    try:
                        existing_alias = read_text(alias_dest)
                    except OSError:
                        existing_alias = ""
                new_line = f"{tbl.rom},{alias_tgt}\r\n"
                if existing_alias and not existing_alias.endswith(("\n", "\r")):
                    existing_alias += "\r\n"
                merged_alias = existing_alias + new_line
                plan.transfers.append(
                    Transfer(
                        "UPDATE" if alias_dest.is_file() else "CREATE",
                        None,
                        alias_dest,
                        "alias",
                        merged_alias,
                        payload=merged_alias.encode("ascii", errors="replace"),
                        already_exists=alias_dest.is_file(),
                    )
                )
            if alias_tgt and need_tgt_zip:
                roms_dir = tdir / "pinmame" / "roms"
                old_zip = next(
                    (
                        p
                        for p in (roms_dir.iterdir() if roms_dir.is_dir() else ())
                        if p.is_file() and p.stem.casefold() == tbl.rom.casefold() and p.suffix.casefold() == ".zip"
                    ),
                    None,
                )
                if old_zip is not None:
                    plan.transfers.append(
                        Transfer(
                            "COPY",
                            old_zip,
                            roms_dir / f"{alias_tgt}.zip",
                            "rom",
                            f"copied from {old_zip.name} for PinMAME alias {alias_tgt}",
                        )
                    )
            pup_alias_hit = _aliased_pup_mismatch(tdir, tbl.rom, tbl.rom_alias_target)
            if pup_alias_hit is not None:
                src_pup_dir, dst_pup_dir, replace_synth = pup_alias_hit
                if replace_synth:
                    plan.transfers.append(
                        Transfer(
                            "REMOVE",
                            None,
                            dst_pup_dir,
                            "pup_fulldmd_cleanup",
                            f"remove synthetic FullDMD folder pupvideos/{dst_pup_dir.name}/ replaced by real PuP-Pack",
                        )
                    )
                plan.transfers.append(
                    Transfer(
                        "MOVE",
                        src_pup_dir,
                        src_pup_dir.parent / tbl.rom,
                        "pup",
                        f"rename aliased PuP-Pack pupvideos/{src_pup_dir.name}/ -> pupvideos/{tbl.rom}/ for VPX 10.9",
                    )
                )
        cstem = tbl.companion_stem or tbl.stem
        cw, ch, dx, dy, dw, dh = _read_existing_cutout(tdir, cstem, tbl.rom, tbl.pup_dir, ctx)
        cutout = (dx, dy, dw, dh)

        # Shared Backglass + ScoreView ownership decision (identical to planner.py & scan_109_tables)
        ini_path = _resolve_companion_file(tdir, tbl.stem, ".ini")
        sv_disabled = False
        sv_has_pup_prio_plan = False
        if ini_path.is_file():
            try:
                sv_vals_plan = read_ini_values(ini_path).get("scoreview", {})
                sv_disabled = sv_vals_plan.get("scoreviewoutput") == "0"
                sv_has_pup_prio_plan = sv_vals_plan.get("priority.pup") == "40"
            except OSError:
                sv_disabled = False
                sv_has_pup_prio_plan = False
        ps_real = inspect_pup_screens(tbl.pup_dir) if (tbl.pup_dir is not None and not tbl.pup_is_generated) else None
        pup_claims_sv_plan = bool(
            ps_real is not None
            and sv_has_pup_prio_plan
            and (
                ps_real.has_active_scoreview
                or ps_real.has_active_topper
                or ps_real.has_injected_bg
            )
            and not (
                ps_real.scoreview_claims_empty
                and not tbl.is_native_pupdmd
                and not ps_real.has_active_topper
                and not ps_real.has_injected_bg
            )
        )
        explicit_b2s_overlay = mode == "b2s-overlay" and tbl.b2s_has_3rd_dmd and not tbl.b2s_duplicate_bg_dmd
        explicit_b2s_native = mode == "b2s-native" and tbl.b2s_has_3rd_dmd and not tbl.b2s_duplicate_bg_dmd
        explicit_non_b2s = (
            tbl.stem.casefold() in ov_map
            and mode in {"pup-video", "nix", "global-default", "plain-dmd", "blank-nodmd", "none"}
            and tbl.scoreview_mode != "pup-real"
        )
        if explicit_b2s_overlay:
            dmd_vis = "show"
        elif explicit_b2s_native:
            dmd_vis = "hide"
        b2s_claimed = (
            (not explicit_non_b2s)
            and (not tbl.b2s_duplicate_bg_dmd)
            and (
                explicit_b2s_overlay
                or explicit_b2s_native
                or tbl.b2s_overlay_state in {"active", "native", "needs_reapply", "eligible"}
            )
        )
        eff_has_dmd = False if dmd_vis == "hide" else (True if dmd_vis == "show" else tbl.has_dmd)
        eff_dmd_disabled = (
            False
            if dmd_vis == "show"
            else (
                True
                if dmd_vis == "hide"
                else (
                    tbl.b2s_has_backglass_scores
                    or (sv_disabled if mode not in {"global-default", "nix", "pup-video"} else False)
                )
            )
        )
        b2s_is_self_contained_only = (
            False
            if explicit_b2s_overlay
            else (
                True
                if explicit_b2s_native
                else bool(tbl.b2s_self_contained or (tbl.b2s_overlay_state == "native" and dmd_vis != "show"))
            )
        )
        explicit_override_mode = ov_map.get(tbl.stem.casefold(), "")
        policy = resolve_display_policy(
            pup_screens=ps_real,
            is_native_pupdmd=tbl.is_native_pupdmd,
            has_b2s=tbl.b2s_path is not None,
            b2s_has_3rd_dmd=b2s_claimed,
            b2s_self_contained_dmd=b2s_is_self_contained_only,
            b2s_dmd_img_size=tbl.b2s_dmd_img_size,
            b2s_is_parked=pup_claims_sv_plan,
            b2s_scoreview_claimed=(not explicit_non_b2s)
            and (not tbl.b2s_duplicate_bg_dmd)
            and (not pup_claims_sv_plan)
            and (
                explicit_b2s_overlay
                or explicit_b2s_native
                or tbl.b2s_overlay_state in {"active", "native", "needs_reapply"}
            ),
            dmd_disabled=eff_dmd_disabled,
            scoreview_disabled=(False if dmd_vis == "show" else sv_disabled),
            topper_on_scoreview=bool(
                ctx.topper_on_sv or (pup_claims_sv_plan and ps_real is not None and ps_real.has_active_topper)
            ),
            ini_path=ini_path,
            pup_off_fallback=eff_pup_off,
            has_dmd=eff_has_dmd,
            has_table_media=tbl.bg_media is not None,
            has_global_dmd_default=global_dmd_active,
            custom_nix_scoreview=(
                (not explicit_b2s_overlay)
                and (not explicit_b2s_native)
                and is_custom_scoreview_nix(tdir / f"{cstem}.nix")[0]
            ),
            is_vpmu=(False if (explicit_b2s_overlay or explicit_b2s_native) else tbl.uses_vpmu),
        )
        if tbl.uses_vpmu and explicit_override_mode not in {"b2s-overlay", "b2s-native", "blank-nodmd", "pup-video"}:
            if policy.backglass_needs_b2s_priority:
                _append_ini_merge(
                    plan,
                    tdir,
                    cstem,
                    "Backglass",
                    dict(B2S_BACKGLASS_INI_SETTINGS),
                    "prefer .directb2s on Backglass (PuP Screen 2 has no background media)",
                )
            elif policy.backglass_clear_stale_b2s:
                _append_ini_merge(
                    plan,
                    tdir,
                    cstem,
                    "Backglass",
                    dict(PUP_BACKGLASS_INI_CLEANUP),
                    "clear stale [Backglass] Priority.B2S so PuP-Pack Backglass renders",
                )
            nix_p = tdir / f"{cstem}.nix"
            if nix_p.is_file() and is_custom_scoreview_nix(nix_p)[0] and not is_migrator_generated_nix(nix_p):
                pass  # Preserve user's hand-crafted custom / VPMU .nix
            else:
                vpmu_nix_bytes = render_vpmu_nix_layout(table_stem=cstem).encode("utf-8")
                if not nix_p.is_file():
                    plan.transfers.append(
                        Transfer(
                            "CREATE",
                            None,
                            nix_p,
                            "nix",
                            "Universal multi-resolution VPMU ScoreView layout",
                            payload=vpmu_nix_bytes,
                        )
                    )
                else:
                    try:
                        existing_nix_bytes = nix_p.read_bytes()
                    except OSError:
                        existing_nix_bytes = b""
                    if existing_nix_bytes != vpmu_nix_bytes:
                        plan.transfers.append(
                            Transfer(
                                "UPDATE",
                                None,
                                nix_p,
                                "nix",
                                "Universal multi-resolution VPMU ScoreView layout",
                                payload=vpmu_nix_bytes,
                                already_exists=True,
                            )
                        )
            ini_p = _resolve_companion_file(tdir, cstem, ".ini")
            if ini_p.is_file():
                try:
                    cur_sv = read_ini_values(ini_p).get("scoreview", {})
                except OSError:
                    cur_sv = {}
                if cur_sv.get("priority.b2s") == "40" or cur_sv.get("scoreviewoutput") == "0":
                    _append_ini_merge(
                        plan,
                        tdir,
                        cstem,
                        "ScoreView",
                        dict(NIXIE_SCOREVIEW_INI_SETTINGS),
                        "Prefer Nixie VPMU layout on ScoreView",
                    )
            if plan.transfers or plan.warnings:
                plans.append(plan)
            continue
        if explicit_non_b2s and tbl.b2s_fallback_capable:
            from dataclasses import replace as _dc_replace

            policy = _dc_replace(
                policy,
                b2s_fallback_capable=True,
                b2s_fallback_needs_overlay=bool(tbl.b2s_can_overlay and not tbl.b2s_self_contained and not eff_dmd_disabled),
            )

        preserve_vid = (
            tbl.bg_media
            if (tbl.bg_media is not None and tbl.bg_media_kind == "video" and tbl.bg_media_source == "fulldmd-pup")
            else None
        )
        sv_res = plan_scoreview_setup(
            dest_dir=tdir,
            stem=cstem,
            rom=tbl.rom or None,
            effective_mode=mode,
            policy=policy,
            pup_off_fallback=eff_pup_off,
            fallback_override=fb_override,
            pup_screens=ps_real,
            source_pup_dir=tbl.pup_dir if ps_real is not None else None,
            dest_pup_dir=tbl.pup_dir if ps_real is not None else None,
            is_native_pupdmd=tbl.is_native_pupdmd,
            has_dmd=eff_has_dmd,
            dmd_disabled=eff_dmd_disabled,
            dmd_visibility_override=dmd_vis,
            b2s_duplicate_bg_dmd=tbl.b2s_duplicate_bg_dmd,
            prefer_nixie_prio_over_b2s=bool(explicit_non_b2s and tbl.b2s_has_3rd_dmd),
            strip_b2s_overlay_on_non_b2s=bool(explicit_non_b2s and tbl.b2s_has_3rd_dmd),
            has_global_dmd_default=global_dmd_active,
            has_global_nodmd_default=global_nodmd_active,
            default_nodmd_image_path=nodmd_img_path,
            dest_b2s=tbl.b2s_path,
            b2s_img_size=tbl.b2s_dmd_img_size,
            canvas=(cw, ch),
            cutout=cutout,
            topper_custompos=ctx.topper_on_sv,
            table_static_img=tbl.bg_media if tbl.bg_media_kind == "image" else None,
            table_video_bg=tbl.bg_media if tbl.bg_media_kind == "video" else None,
            existing_nix_png=tdir / "medias" / f"(Nixie) {cstem}.png",
            preserve_video_src=preserve_vid
            if (mode in {"nix", "none", "global-default", "plain-dmd", "blank-nodmd", "b2s-overlay", "b2s-native"} or dmd_vis == "hide")
            else None,
            ffmpeg_path=ctx.ffmpeg,
            force_update=True,
            skip_unchanged=True,
        )
        if sv_res.backglass_ini:
            _append_ini_merge(
                plan, tdir, cstem, "Backglass", sv_res.backglass_ini, sv_res.backglass_ini_note or "Update [Backglass] priority"
            )
        plan.transfers.extend(sv_res.transfers)
        plan.warnings.extend(sv_res.warnings)
        if sv_res.scoreview_ini:
            _append_ini_merge(
                plan, tdir, cstem, "ScoreView", sv_res.scoreview_ini, sv_res.scoreview_ini_note or "Update [ScoreView] priority"
            )

        if plan.transfers or plan.warnings:
            plans.append(plan)

    return plans


def manage_109_save_global_defaults_action(
    dest_tables: Path,
    ctx: Manage109Context,
    *,
    default_dmd_bg: Path | None = None,
    default_nodmd_bg: Path | None = None,
    dmd_rect: tuple[int, int, int, int] | None = None,
    layout_folder: Path | None = None,
    keep_existing_dmd_image: bool = False,
    keep_existing_nodmd_image: bool = False,
    update_vpx109_ini: bool = True,
    existing_tables: Sequence[Table109Status] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create or update centralized ``[Plugin.Nixie] LayoutFolder`` defaults & ``VPinballX.ini``.

    ``default-dmd.nix`` lives centrally in ``LayoutFolder`` (only activates when a live DMD exists, so
    VPX 10.9's Table Browser stays unaffected). The shared ``default_nodmd.<ext>`` image is also stored
    once in ``LayoutFolder`` and referenced via tiny per-table ``<TableName>.nix`` pointer files only on
    eligible EM / non-DMD tables (never via a global Picture-only ``default-nodmd.nix`` in
    ``LayoutFolder``, which would override per-table ScoreView previews in VPX 10.9's Table Browser).
    """

    target_folder = layout_folder or ctx.nixie_layout_folder or resolve_nixie_layout_folder(
        dest_tables, vpx109_ini_path=ctx.vpx109_ini_path
    )
    cw, ch, dx, dy, dw, dh = ctx.default_cutout
    if dmd_rect is not None:
        dx, dy, dw, dh = dmd_rect
    elif ctx.default_dmd_rect is not None:
        dx, dy, dw, dh = ctx.default_dmd_rect
    elif ctx.nixie_defaults is not None and ctx.nixie_defaults.dmd_rect is not None:
        dx, dy, dw, dh = ctx.nixie_defaults.dmd_rect

    builtin_dir = find_vpx109_builtin_nixie_layouts(dest_tables)
    sync_res = sync_nixie_layout_folder(
        target_folder,
        default_dmd_bg=default_dmd_bg,
        default_nodmd_bg=default_nodmd_bg,
        canvas_w=cw,
        canvas_h=ch,
        cut_x=dx,
        cut_y=dy,
        cut_w=dw,
        cut_h=dh,
        builtin_layouts_dir=builtin_dir,
        ffmpeg_path=ctx.ffmpeg,
        dry_run=dry_run,
        keep_existing_dmd_image=keep_existing_dmd_image,
        keep_existing_nodmd_image=keep_existing_nodmd_image,
    )

    # Sync tiny per-table <TableName>.nix pointers (bg-source: default-nodmd) on eligible EM / No-DMD tables.
    nodmd_tables_synced: list[str] = []
    if dest_tables.is_dir():
        table_list = list(existing_tables) if existing_tables is not None else scan_109_tables(dest_tables, ctx)
        for tbl in table_list:
            nix_p = tbl.table_dir / f"{tbl.stem}.nix"
            if sync_res.nodmd_active and sync_res.nodmd_image_path is not None:
                if (
                    not tbl.has_dmd
                    and tbl.scoreview_mode in {"plain", "global-default-dmd", "global-default-nodmd", "blank-nodmd"}
                    and tbl.b2s_overlay_state == "none"
                    and (tbl.pup_dir is None or tbl.scoreview_mode == "global-default-nodmd")
                ):
                    ini_p = tbl.table_dir / f"{tbl.stem}.ini"
                    ini_vals = read_ini_values(ini_p) if ini_p.is_file() else {}
                    had_sv_off = ini_vals.get("scoreview", {}).get("scoreviewoutput") == "0"
                    rel_img = nix_relative_image_path(tbl.table_dir, sync_res.nodmd_image_path)
                    nix_bytes = render_nix_layout(
                        cw,
                        ch,
                        rel_img,
                        (0, 0, cw, ch),
                        table_stem=tbl.stem,
                        include_dmd=False,
                        include_picture=True,
                        bg_source="default-nodmd",
                    ).encode("utf-8")
                    already_same = False
                    if nix_p.is_file():
                        try:
                            already_same = nix_p.read_bytes() == nix_bytes
                        except OSError:
                            already_same = False
                    if not already_same or had_sv_off:
                        if not dry_run:
                            if not already_same:
                                _atomic_write_bytes(nix_p, nix_bytes)
                            if had_sv_off and ini_p.is_file():
                                updated_ini = merge_ini_section(
                                    read_text(ini_p), "ScoreView", GLOBAL_DEFAULT_SCOREVIEW_INI_CLEANUP
                                )
                                _atomic_write_bytes(ini_p, updated_ini.encode("utf-8"))
                        if not already_same:
                            sync_res.written_files.append(nix_p)
                        if had_sv_off and ini_p.is_file():
                            sync_res.written_files.append(ini_p)
                        nodmd_tables_synced.append(tbl.stem)
            else:
                if nix_p.is_file() and is_migrator_generated_nix(nix_p):
                    _nhd, _nhp, bg_src = _read_nix_meta(nix_p)
                    if bg_src == "default-nodmd":
                        if not dry_run:
                            nix_p.unlink(missing_ok=True)
                        sync_res.removed_files.append(nix_p)
                        nodmd_tables_synced.append(tbl.stem)

    ini_updated = False
    ini_backup = ""
    ini_path = ctx.vpx109_ini_path
    want_ini_link = sync_res.dmd_active
    if update_vpx109_ini and want_ini_link and ini_path is not None and ini_path.is_file():
        chk = inspect_vpx109_ini(
            ini_path,
            dest_tables=dest_tables,
            cabinet_profile=ctx.cabinet_profile,
            nixie_layout_folder=target_folder,
        )
        nlf_fixes = [fx for fx in chk.fixes if fx.id == "nixie_layout_folder" and fx.needs_fix]
        if nlf_fixes and not dry_run:
            bak, _cnt = apply_vpx109_ini_fixes(ini_path, nlf_fixes)
            ini_updated = True
            ini_backup = bak.name

    status = inspect_nixie_layout_folder(
        target_folder,
        vpx109_ini_path=ini_path,
        builtin_source_dir=builtin_dir,
    )
    return {
        "ok": True,
        "dry_run": dry_run,
        "layout_folder": str(target_folder),
        "written": [str(p) for p in sync_res.written_files],
        "removed": [str(p) for p in sync_res.removed_files],
        "copied_builtins": list(sync_res.copied_builtins),
        "nodmd_tables_synced": nodmd_tables_synced,
        "warnings": list(sync_res.warnings),
        "ini_updated": ini_updated,
        "ini_backup": ini_backup,
        "ini_path": str(ini_path) if ini_path is not None else "",
        "nixie_defaults": status.to_dict(),
    }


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
    # On 'remove', also clear Priority.B2S from <Table>.ini so the table is no longer locked to B2S ScoreView
    if action == "remove" and not dry_run and int((res.get("counts") or {}).get("removed", 0)) > 0:
        only_cf = {s.casefold() for s in stems if s}
        for tdir, vpx in discover_dest_tables(dest_tables):
            if only_cf and vpx.stem.casefold() not in only_cf and tdir.name.casefold() not in only_cf:
                continue
            ini_p = _resolve_companion_file(tdir, vpx.stem, ".ini")
            sidecar_p = _resolve_companion_file(tdir, vpx.stem, B2S_OVERLAY_SIDECAR_SUFFIX)
            if ini_p.is_file() and not sidecar_p.is_file():
                try:
                    existing_txt = read_text(ini_p)
                    if read_ini_values(ini_p).get("scoreview", {}).get("priority.b2s") == "40":
                        merged = merge_ini_section(existing_txt, "ScoreView", {"Priority.B2S": INI_DELETE_KEY})
                        _atomic_write_bytes(ini_p, merged.encode("utf-8"))
                except OSError:
                    pass
    # On 'reapply', also catch brand-new eligible 3-screen .b2spro/.directb2s tables that don't have a sidecar yet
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


def sync_b2spro_table_inis(
    dest_tables: Path,
    *,
    stems: Sequence[str] = (),
    dry_run: bool = True,
) -> dict[str, Any]:
    """Mirror non-empty ``[Plugin.B2S]`` keys missing from ``[Plugin.B2SPro]`` in table ``.ini`` files."""
    wanted = {s.casefold() for s in stems if s}
    applied = 0
    skipped = 0
    errors = 0
    details: list[str] = []

    for table_dir, vpx in discover_dest_tables(dest_tables):
        stem = vpx.stem
        if wanted and stem.casefold() not in wanted and table_dir.name.casefold() not in wanted:
            continue
        ini_path = _resolve_companion_file(table_dir, stem, ".ini")
        if not ini_path.is_file():
            skipped += 1
            if wanted:
                details.append(f"[SKIP] {stem}: no .ini file found")
            continue
        try:
            text = read_text(ini_path)
            sections = read_ini_values(ini_path)
        except OSError as exc:
            errors += 1
            details.append(f"[ERR] {stem}: failed to read {ini_path.name} ({exc})")
            continue

        b2s_sec = sections.get("plugin.b2s", {})
        b2spro_sec = sections.get("plugin.b2spro", {})
        updates: dict[str, str] = {}
        for key in B2SPRO_SETTINGS_KEYS:
            k_cf = key.casefold()
            legacy_val = b2s_sec.get(k_cf, "")
            pro_val = b2spro_sec.get(k_cf, "")
            if legacy_val and not pro_val:
                updates[key] = legacy_val

        if not updates:
            skipped += 1
            if wanted or any(b2s_sec.get(k.casefold(), "") for k in B2SPRO_SETTINGS_KEYS):
                details.append(f"[OK] {stem}: {ini_path.name} [Plugin.B2SPro] already up to date")
            continue

        kv_summary = ", ".join(f"{k}={v}" for k, v in updates.items())
        if not dry_run:
            try:
                merged = merge_ini_section(
                    text,
                    "Plugin.B2SPro",
                    updates,
                    header_comment="Mirrored from [Plugin.B2S] for B2S Pro plugin",
                )
                _atomic_write_bytes(ini_path, merged.encode("utf-8"))
            except OSError as exc:
                errors += 1
                details.append(f"[ERR] {stem}: failed to write {ini_path.name} ({exc})")
                continue

        applied += 1
        prefix = "would mirror" if dry_run else "mirrored"
        details.append(f"[APPLY] {stem}: {prefix} {kv_summary} into {ini_path.name} [Plugin.B2SPro]")

    return {
        "dry_run": bool(dry_run),
        "counts": {"applied": applied, "skipped": skipped, "errors": errors},
        "details": details,
    }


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


def _describe_vertical_zone(cy_frac: float) -> str:
    if cy_frac < 0.34:
        return "Top"
    if cy_frac < 0.44:
        return "Upper"
    if cy_frac <= 0.58:
        return "Center"
    if cy_frac <= 0.68:
        return "Lower"
    return "Bottom"


def collect_cabinet_dmd_presets(
    tables: Sequence[Table109Status], ctx: Manage109Context
) -> dict[str, Any]:
    """Detect common DMD positions/sizes used across scanned 10.9 tables plus built-in presets."""

    cw, ch, _dx, _dy, _dw, _dh = ctx.default_cutout

    # Cluster ScoreView (.nix + displays.pup) rects within +/-4px
    sv_clusters: list[dict[str, Any]] = []
    for tbl in tables:
        for key in ("nix", "pup"):
            info = tbl.dmd_targets.get(key)
            if not info:
                continue
            tc = info.get("canvas") or [cw, ch]
            tr = info.get("rect") or []
            if len(tc) != 2 or len(tr) != 4 or tc[0] <= 0 or tc[1] <= 0 or tr[2] <= 0 or tr[3] <= 0:
                continue
            # Scale onto cabinet ScoreView canvas if table used another canvas size
            rx = round(tr[0] * cw / tc[0])
            ry = round(tr[1] * ch / tc[1])
            rw = round(tr[2] * cw / tc[0])
            rh = round(tr[3] * ch / tc[1])
            matched = None
            for cl in sv_clusters:
                cx, cy, cw0, ch0 = cl["rect"]
                if abs(rx - cx) <= 4 and abs(ry - cy) <= 4 and abs(rw - cw0) <= 4 and abs(rh - ch0) <= 4:
                    matched = cl
                    break
            if matched is not None:
                matched["count"] += 1
            else:
                sv_clusters.append({"rect": [rx, ry, rw, rh], "count": 1})

    sv_clusters.sort(key=lambda item: (-item["count"], item["rect"][1], item["rect"][0]))
    detected_sv: list[dict[str, Any]] = []
    for idx, cl in enumerate(sv_clusters[:6], start=1):
        rx, ry, rw, rh = cl["rect"]
        zone = _describe_vertical_zone((ry + rh / 2.0) / float(ch))
        cnt = cl["count"]
        detected_sv.append(
            {
                "id": f"cab-sv-{idx}",
                "label": f"Cabinet {zone} ({cnt} table{'s' if cnt != 1 else ''})",
                "rect": [rx, ry, rw, rh],
                "norm": [
                    round(rx / float(cw), 4),
                    round(ry / float(ch), 4),
                    round(rw / float(cw), 4),
                    round(rh / float(ch), 4),
                ],
                "count": cnt,
            }
        )

    # Cluster active 3-screen B2S overlays by normalized fractions (since <DMDImage> dimensions vary)
    b2s_clusters: list[dict[str, Any]] = []
    for tbl in tables:
        binfo = tbl.dmd_targets.get("b2s")
        if not binfo or not binfo.get("has_overlay"):
            continue
        tc = binfo.get("canvas") or []
        tr = binfo.get("rect") or []
        if len(tc) != 2 or len(tr) != 4 or tc[0] <= 0 or tc[1] <= 0 or tr[2] <= 0 or tr[3] <= 0:
            continue
        fx, fy, fw, fh = tr[0] / float(tc[0]), tr[1] / float(tc[1]), tr[2] / float(tc[0]), tr[3] / float(tc[1])
        matched = None
        for cl in b2s_clusters:
            ox, oy, ow, oh = cl["norm"]
            if abs(fx - ox) <= 0.02 and abs(fy - oy) <= 0.02 and abs(fw - ow) <= 0.02 and abs(fh - oh) <= 0.02:
                matched = cl
                break
        if matched is not None:
            matched["count"] += 1
        else:
            b2s_clusters.append({"norm": [round(fx, 4), round(fy, 4), round(fw, 4), round(fh, 4)], "count": 1})

    b2s_clusters.sort(key=lambda item: (-item["count"], item["norm"][1]))
    detected_b2s: list[dict[str, Any]] = []
    for idx, cl in enumerate(b2s_clusters[:4], start=1):
        fx, fy, fw, fh = cl["norm"]
        zone = _describe_vertical_zone(fy + fh / 2.0)
        cnt = cl["count"]
        detected_b2s.append(
            {
                "id": f"cab-b2s-{idx}",
                "label": f"B2S {zone} ({cnt} table{'s' if cnt != 1 else ''})",
                "norm": [fx, fy, fw, fh],
                "count": cnt,
            }
        )

    # Built-in ScoreView 4:1 presets scaled to cabinet canvas
    w_std = round(cw * 0.866)
    h_std = round(w_std / 4.0)
    x_std = round((cw - w_std) / 2.0)
    w_wide = round(cw * 0.925)
    h_wide = round(w_wide / 4.0)
    x_wide = round((cw - w_wide) / 2.0)

    def _sv_preset(pid: str, label: str, rx: int, ry: int, rw: int, rh: int) -> dict[str, Any]:
        ry = max(0, min(ry, max(0, ch - rh)))
        return {
            "id": pid,
            "label": label,
            "rect": [rx, ry, rw, rh],
            "norm": [
                round(rx / float(cw), 4),
                round(ry / float(ch), 4),
                round(rw / float(cw), 4),
                round(rh / float(ch), 4),
            ],
        }

    builtin_sv = [
        _sv_preset("std-center", "Center (4:1)", x_std, round((ch - h_std) / 2.0), w_std, h_std),
        _sv_preset("std-bottom", "Bottom (4:1)", x_wide, round(ch - h_wide - ch * 0.045), w_wide, h_wide),
        _sv_preset("std-top", "Top (4:1)", x_std, round(ch * 0.06), w_std, h_std),
        _sv_preset("std-wide-center", "Wide Center (4:1)", x_wide, round((ch - h_wide) / 2.0), w_wide, h_wide),
    ]
    builtin_b2s = [
        {"id": "b2s-speaker-center", "label": "Speaker Panel Center (60% × 44%)", "norm": [0.20, 0.28, 0.60, 0.44]},
        {"id": "b2s-wide-center", "label": "Wide Center (86% × 38%)", "norm": [0.07, 0.31, 0.86, 0.38]},
        {"id": "b2s-bottom", "label": "Lower Panel (86% × 38%)", "norm": [0.07, 0.54, 0.86, 0.38]},
        {"id": "b2s-top", "label": "Upper Panel (86% × 38%)", "norm": [0.07, 0.10, 0.86, 0.38]},
    ]
    return {
        "canvas": [cw, ch],
        "custom": load_custom_dmd_presets(ctx.dest_tables),
        "detected_scoreview": detected_sv,
        "detected_b2s": detected_b2s,
        "builtin_scoreview": builtin_sv,
        "builtin_b2s": builtin_b2s,
    }


def manage_109_update_dmd_position_action(
    dest_tables: Path,
    ctx: Manage109Context,
    stem: str,
    target: str,
    rect: tuple[int, int, int, int],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Update the ScoreView DMD rectangle for one table's ``nix``, ``b2s``, or ``pup`` target."""

    tgt = (target or "").strip().casefold()
    if tgt not in {"nix", "b2s", "pup"}:
        raise ValueError(f"Unsupported DMD target: {target!r} (expected 'nix', 'b2s', or 'pup')")
    x, y, w, h = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise ValueError("DMD coordinates must satisfy X >= 0, Y >= 0, W > 0, H > 0.")

    scanned = scan_109_tables(dest_tables, ctx, only=[stem])
    tbl = next((t for t in scanned if t.stem.casefold() == stem.casefold()), None)
    if tbl is None:
        raise ValueError(f"Table '{stem}' was not found in {dest_tables}.")
    tinfo = tbl.dmd_targets.get(tgt)
    if tinfo is None:
        raise ValueError(f"Target '{tgt}' is not applicable to '{tbl.stem}'.")

    tdir = tbl.table_dir
    cstem = tbl.companion_stem or tbl.stem
    plan = TablePlan(stem=tbl.stem, vpx=tbl.vpx, dest_dir=tdir, rom=tbl.rom or None)

    if tgt == "nix":
        cw, ch = int(tinfo["canvas"][0]), int(tinfo["canvas"][1])
        bg_rel = str(tinfo.get("bg_rel") or "").strip() or f"./medias/(Nixie) {cstem}.png"
        nix_text = render_nix_layout(cw, ch, bg_rel, (x, y, w, h), table_stem=cstem, exact_rect=True)
        nix_dest = _resolve_companion_file(tdir, tbl.stem, ".nix")
        if not nix_dest.is_file():
            nix_dest = tdir / f"{cstem}.nix"
        plan.transfers.append(
            Transfer(
                "UPDATE",
                None,
                nix_dest,
                "nix",
                f"update .nix DMD position ({x},{y} {w}x{h})",
                payload=nix_text.encode("utf-8"),
                already_exists=nix_dest.is_file(),
            )
        )
        # Preserve Priority.PUP when editing .nix as a non-PuP/2-screen fallback on a real ScoreView PuP-Pack table
        if not tinfo.get("is_pup_fallback"):
            ini_tr = _plan_ini_merge(
                tdir, cstem, "ScoreView", NIXIE_SCOREVIEW_INI_SETTINGS, "Prioritize Nixie static FullDMD layout on ScoreView"
            )
            if ini_tr is not None:
                plan.transfers.append(ini_tr)

    elif tgt == "b2s":
        if tbl.b2s_path is None or tbl.b2s_dmd_img_size is None:
            raise ValueError(f"Table '{tbl.stem}' has no full-frame 3-screen .directb2s.")
        img_sz = tbl.b2s_dmd_img_size
        sidecar_dest = _resolve_companion_file(tdir, tbl.stem, B2S_OVERLAY_SIDECAR_SUFFIX)
        if not sidecar_dest.is_file():
            sidecar_dest = tdir / f"{cstem}{B2S_OVERLAY_SIDECAR_SUFFIX}"
        ov_trs, _scaled, _dots = build_b2s_overlay_transfers(
            tbl.b2s_path,
            sidecar_dest,
            img_sz,
            (x, y, w, h),
            img_sz,
            force_update=True,
            skip_unchanged=False,
        )
        plan.transfers.extend(ov_trs)
        # Preserve Priority.PUP on PuP+B2S tables (e.g. TAF_L7) so PuP mode stays default while B2S mode gets the new DMD rect
        if not tinfo.get("is_pup_fallback"):
            ini_tr = _plan_ini_merge(
                tdir, cstem, "ScoreView", B2S_SCOREVIEW_INI_SETTINGS, "3-screen B2S ScoreView priority"
            )
            if ini_tr is not None:
                plan.transfers.append(ini_tr)

    elif tgt == "pup":
        if tbl.pup_dir is None:
            raise ValueError(f"Table '{tbl.stem}' has no PuP-Pack folder.")
        disp_dest = tbl.pup_dir / "displays.pup"
        plan.transfers.append(
            Transfer(
                "UPDATE",
                None,
                disp_dest,
                "pup_displays",
                f"update displays.pup DMD position ({x},{y} {w}x{h})",
                payload=render_pup_displays_json((x, y, w, h)).encode("utf-8"),
                already_exists=disp_dest.is_file(),
            )
        )

    return execute_109_plans([plan], dry_run=dry_run)


def _guess_media_mime(path: Path) -> str:
    ext = path.suffix.lower()
    explicit = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".bmp": "image/bmp",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".avi": "video/x-msvideo",
        ".mkv": "video/x-matroska",
    }
    if ext in explicit:
        return explicit[ext]
    mt, _ = mimetypes.guess_type(path.name)
    return mt or "application/octet-stream"


def _is_within_dir(child: Path, root: Path) -> bool:
    try:
        child.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _resolve_pup_media_file(pup_dir: Path, playlist: str, playfile: str) -> Path | None:
    pl = playlist.strip()
    pf = playfile.strip()
    if not pl:
        return None
    pl_dir = _find_child_ci(pup_dir, pl, want_dir=True)
    if pl_dir is None:
        return None
    if pf:
        cand = _find_child_ci(pl_dir, pf, want_dir=False)
        if cand is not None and _is_within_dir(cand, pup_dir):
            return cand
    # Fall back to first image or video in the playlist folder
    try:
        files = sorted((p for p in pl_dir.iterdir() if p.is_file()), key=lambda p: p.name.casefold())
    except OSError:
        return None
    for p in files:
        if p.suffix.lower() in NIX_IMAGE_EXT or p.suffix.lower() in NIX_VIDEO_EXT:
            if _is_within_dir(p, pup_dir):
                return p
    return None


def _find_pup_scoreview_bg_file(pup_dir: Path) -> Path | None:
    """Locate the primary ScoreView background image/video inside a 10.9 PuP-Pack folder."""
    # 1. Prefer migrator FullDMD_VPX109 or generated FullDMD folder (bg.* first)
    for sub_name in ("FullDMD_VPX109", "FullDMD"):
        fd = _find_child_ci(pup_dir, sub_name, want_dir=True)
        if fd is not None:
            try:
                files = sorted(
                    (
                        p
                        for p in fd.iterdir()
                        if p.is_file()
                        and (p.suffix.lower() in NIX_IMAGE_EXT or p.suffix.lower() in NIX_VIDEO_EXT)
                    ),
                    key=lambda p: (0 if p.stem.casefold() == "bg" else 1, p.name.casefold()),
                )
            except OSError:
                files = []
            if files:
                return files[0]

    # 2. Inspect screens.pup for active ScoreView screen (5, 1, or active child targeting 5/1)
    screens_path = _find_child_ci(pup_dir, "screens.pup", want_dir=False)
    sv_sns: list[int] = []
    if screens_path is not None:
        try:
            s_rows = list(csv.reader(read_text(screens_path).splitlines()))
        except OSError:
            s_rows = []
        candidates: list[tuple[int, int, str, str]] = []  # (priority, sn, playlist, playfile)
        for r in s_rows[1:]:
            if len(r) < 6 or not r[0].strip().isdigit():
                continue
            sn = int(r[0].strip())
            pl = r[2].strip()
            pf = r[3].strip()
            act = r[5].strip().casefold()
            cpos = r[7].strip() if len(r) > 7 else ""
            if act in {"", "off", "musiconly"}:
                continue
            src_tok = cpos.split(",", 1)[0].strip() if cpos else ""
            parent = int(src_tok) if (src_tok.isdigit() and int(src_tok) != sn) else None
            if sn == 5 and parent is None:
                candidates.append((0, sn, pl, pf))
            elif sn == 1 and parent is None:
                candidates.append((1, sn, pl, pf))
            elif parent in {5, 1}:
                candidates.append((2, sn, pl, pf))
        candidates.sort(key=lambda item: (item[0], item[1]))
        sv_sns = [c[1] for c in candidates]
        for _prio, _sn, pl, pf in candidates:
            if pl and pf:
                hit = _resolve_pup_media_file(pup_dir, pl, pf)
                if hit is not None:
                    return hit

    # 3. Inspect triggers.pup for first active D0 or SetBG trigger on a ScoreView screen
    triggers_path = _find_child_ci(pup_dir, "triggers.pup", want_dir=False)
    if triggers_path is not None and sv_sns:
        sv_set = set(sv_sns)
        try:
            t_rows = list(csv.reader(read_text(triggers_path).splitlines()))
        except OSError:
            t_rows = []
        scored: list[tuple[int, str, str]] = []
        for tr in t_rows[1:]:
            if len(tr) < 7 or tr[1].strip() != "1" or not tr[4].strip().isdigit():
                continue
            tsn = int(tr[4].strip())
            if tsn not in sv_set:
                continue
            tcode = tr[3].strip().upper()
            tloop = tr[12].strip().casefold() if len(tr) > 12 else ""
            pl = tr[5].strip()
            pf = tr[6].strip()
            if not pl:
                continue
            if tcode == "D0":
                scored.append((0, pl, pf))
            elif tloop == "setbg":
                scored.append((1, pl, pf))
            elif tloop == "loop":
                scored.append((2, pl, pf))
        scored.sort(key=lambda item: item[0])
        for _p, pl, pf in scored:
            hit = _resolve_pup_media_file(pup_dir, pl, pf)
            if hit is not None:
                return hit
    return None


def resolve_109_dmd_preview_media(
    tbl: Table109Status, target: str
) -> dict[str, Any] | None:
    """Resolve the background media descriptor for one table's ``nix``, ``b2s``, or ``pup`` preview.

    Returns a dict with ``kind`` in ``{'image_file', 'b2s_image', 'video_file'}`` or ``None``.
    """
    tgt = (target or "").strip().casefold()
    tdir = tbl.table_dir
    nix_png = tdir / "medias" / f"(Nixie) {tbl.stem}.png"
    fallback_img = nix_png if nix_png.is_file() else None

    if tgt == "nix":
        tinfo = tbl.dmd_targets.get("nix") or {}
        bg_rel = str(tinfo.get("bg_rel") or "").strip()
        if not bg_rel and isinstance(tbl.scoreview_preview, dict):
            bg_rel = str(tbl.scoreview_preview.get("bg_rel") or "").strip()
        if not bg_rel:
            pic_info = _read_nix_picture_info(tdir / f"{tbl.stem}.nix")
            if pic_info is not None:
                bg_rel = pic_info[2]
        if bg_rel:
            cand = (tdir / bg_rel).resolve()
            if cand.is_file() and _is_within_dir(cand, tdir) and cand.suffix.lower() in NIX_IMAGE_EXT:
                return {
                    "kind": "image_file",
                    "path": cand,
                    "mime": _guess_media_mime(cand),
                    "label": cand.name,
                }
        if fallback_img is not None:
            return {
                "kind": "image_file",
                "path": fallback_img,
                "mime": _guess_media_mime(fallback_img),
                "label": fallback_img.name,
            }
        return None

    if tgt == "b2s":
        if tbl.b2s_path is not None and tbl.b2s_path.is_file() and _is_within_dir(tbl.b2s_path, tdir):
            return {
                "kind": "b2s_image",
                "path": tbl.b2s_path,
                "label": tbl.b2s_path.name,
            }
        return None

    if tgt == "pup":
        cand: Path | None = None
        if tbl.pup_dir is not None and tbl.pup_dir.is_dir():
            cand = _find_pup_scoreview_bg_file(tbl.pup_dir)
        if cand is None and tbl.bg_media is not None and tbl.bg_media.is_file():
            cand = tbl.bg_media
        if cand is not None and cand.is_file():
            ext = cand.suffix.lower()
            if ext in NIX_IMAGE_EXT:
                return {
                    "kind": "image_file",
                    "path": cand,
                    "mime": _guess_media_mime(cand),
                    "label": cand.name,
                }
            if ext in NIX_VIDEO_EXT:
                return {
                    "kind": "video_file",
                    "path": cand,
                    "mime": _guess_media_mime(cand),
                    "label": cand.name,
                    "fallback_image": fallback_img,
                }
        if fallback_img is not None:
            return {
                "kind": "image_file",
                "path": fallback_img,
                "mime": _guess_media_mime(fallback_img),
                "label": fallback_img.name,
            }
        return None

    return None


def manage_109_save_vps_link_action(
    dest_tables: Path,
    ctx: Manage109Context,
    stem: str,
    *,
    vps_id: str = "",
    vps_file_id: str = "",
    version: str = "",
    updated_at: int | None = None,
    release_date: int | None = None,
    installed_at: int | None = None,
    title_sort_style: str = "preserve",
    manual_version: bool = False,
    authors: Sequence[str] = (),
    title: str = "",
    manufacturer: str = "",
    year: int | None = None,
    ipdb_id: str = "",
    update_popper: bool = False,
    sync_fields: Sequence[str] | None = None,
    fill_blank_only: bool = False,
    game_type: str = "",
    theme: str = "",
    designer: str = "",
    players: int | None = None,
    features: Sequence[str] = (),
) -> dict[str, Any]:
    """Persist a table's VPS-DB game/release association and optional manual version override."""
    scanned = scan_109_tables(dest_tables, ctx, only=[stem])
    tbl = next(
        (
            t
            for t in scanned
            if t.stem.casefold() == stem.casefold() or t.folder_name.casefold() == stem.casefold()
        ),
        None,
    )
    if tbl is None:
        raise ValueError(f"Table '{stem}' was not found in {dest_tables}.")

    cstem = tbl.companion_stem or tbl.stem
    info_path = _resolve_companion_file(tbl.table_dir, tbl.stem, ".info")
    info_exists = info_path.is_file()
    if not info_exists:
        info_path = tbl.table_dir / f"{cstem}.info"

    # Enrich missing fields from cached VPS catalog when linked
    eff_title = title.strip()
    eff_mfr = manufacturer.strip()
    eff_year = year
    eff_ipdb = ipdb_id.strip()
    eff_authors = list(authors)
    eff_ver = version.strip()
    eff_rel = release_date if release_date is not None else updated_at
    eff_type = game_type.strip()
    eff_theme = theme.strip()
    eff_designer = designer.strip()
    eff_players = players
    eff_features = [str(f).strip() for f in features if str(f).strip()]
    if vps_id and ctx.vps_catalog is not None:
        g = ctx.vps_catalog.get_game(vps_id)
        if g is not None:
            if not eff_title:
                eff_title = str(g.get("name") or "")
            if not eff_mfr:
                eff_mfr = str(g.get("manufacturer") or "")
            if eff_year is None and g.get("year") is not None:
                try:
                    eff_year = int(g["year"])
                except (TypeError, ValueError):
                    pass
            if not eff_ipdb:
                ipdb_url = str(g.get("ipdbUrl") or "")
                m_ipdb = re.search(r"id=(\d+)", ipdb_url, re.IGNORECASE)
                if m_ipdb:
                    eff_ipdb = m_ipdb.group(1)
            if not eff_type:
                eff_type = str(g.get("type") or "").strip()
            if not eff_theme:
                raw_theme = g.get("theme")
                if isinstance(raw_theme, list):
                    eff_theme = ", ".join(str(t).strip() for t in raw_theme if str(t).strip())
                elif isinstance(raw_theme, str):
                    eff_theme = raw_theme.strip()
            if not eff_designer:
                raw_des = g.get("designers")
                if isinstance(raw_des, list):
                    eff_designer = ", ".join(str(d).strip() for d in raw_des if str(d).strip())
                elif isinstance(raw_des, str):
                    eff_designer = raw_des.strip()
            if eff_players is None and g.get("players") is not None:
                try:
                    p_val = int(g["players"])
                    if p_val > 0:
                        eff_players = p_val
                except (TypeError, ValueError):
                    pass
            if vps_file_id:
                pair = ctx.vps_catalog.get_table_file(vps_file_id)
                if pair is not None:
                    tf = pair[1]
                    if not eff_authors and isinstance(tf.get("authors"), list):
                        eff_authors = [str(a).strip() for a in tf["authors"] if str(a).strip()]
                    if not eff_features and isinstance(tf.get("features"), list):
                        eff_features = [str(f).strip() for f in tf["features"] if str(f).strip()]
                    tf_ver_str = str(tf.get("version") or "").strip()
                    if not eff_ver and not manual_version:
                        eff_ver = tf_ver_str
                    # Never stamp the latest VPS release date onto an older installed version.
                    eff_ver_t = _parse_version_tuple(eff_ver)
                    tf_ver_t = _parse_version_tuple(tf_ver_str)
                    is_older_than_latest = bool(
                        eff_ver_t is not None
                        and tf_ver_t is not None
                        and _compare_version_tuples(eff_ver_t, tf_ver_t) < 0
                    )
                    raw_rel = tf.get("createdAt")
                    if raw_rel is None:
                        raw_rel = tf.get("updatedAt")
                    latest_rel_ms: int | None = None
                    if raw_rel is not None:
                        try:
                            latest_rel_ms = int(raw_rel)
                        except (TypeError, ValueError):
                            latest_rel_ms = None
                    if is_older_than_latest:
                        if eff_rel is not None and latest_rel_ms is not None and abs(eff_rel - latest_rel_ms) < 86_400_000:
                            eff_rel = None
                    elif eff_rel is None and not manual_version and latest_rel_ms is not None:
                        eff_rel = latest_rel_ms

    if sync_fields is not None:
        enabled = set(normalize_vps_sync_fields(sync_fields))
        if "title" in enabled:
            info_title = eff_title or ("" if info_exists else (tbl.folder_name or tbl.stem))
            popper_title = format_info_title(eff_title, title_sort_style) if eff_title else ""
            popper_update_display = bool(popper_title)
        else:
            info_title = "" if info_exists else (tbl.folder_name or tbl.stem)
            popper_title = ""
            popper_update_display = False
        info_authors: Sequence[str] = eff_authors if "authors" in enabled else ()
        info_mfr = eff_mfr if "manufacturer" in enabled else ""
        info_year = eff_year if "year" in enabled else None
        info_ipdb = eff_ipdb if "ipdb" in enabled else ""
        info_type = eff_type if "type" in enabled else ""
        info_theme = eff_theme if "theme" in enabled else ""
        info_designer = eff_designer if "designer" in enabled else ""
        info_players = eff_players if "players" in enabled else None
        info_tags: Sequence[str] = eff_features if "features" in enabled else ()
    else:
        # Legacy default: preserve exact prior behavior for callers omitting sync_fields.
        info_title = eff_title or tbl.folder_name or tbl.stem
        popper_title = eff_title
        popper_update_display = False
        info_authors = eff_authors
        info_mfr = eff_mfr
        info_year = eff_year
        info_ipdb = eff_ipdb
        info_type = game_type.strip()
        info_theme = theme.strip()
        info_designer = designer.strip()
        info_players = players
        info_tags = [str(f).strip() for f in features if str(f).strip()]

    write_info_vps_link(
        info_path,
        title=info_title,
        rom=tbl.rom,
        vps_id=vps_id.strip(),
        vps_file_id=vps_file_id.strip(),
        version=eff_ver,
        release_date=eff_rel,
        updated_at=eff_rel,
        installed_at=installed_at,
        title_sort_style=title_sort_style,
        manual_version=manual_version,
        authors=info_authors,
        manufacturer=info_mfr,
        year=info_year,
        ipdb_id=info_ipdb,
        game_type=info_type,
        theme=info_theme,
        designer=info_designer,
        players=info_players,
        tags=info_tags,
        fill_blank_only=bool(fill_blank_only),
    )

    # Mirror into migration_state.json as well
    state = load_migration_state(dest_tables)
    key = (tbl.folder_name or tbl.stem).casefold()
    rec = dict(state.get(key) or {})
    rec["stem"] = tbl.folder_name or tbl.stem
    rec["vps_id"] = vps_id.strip()
    rec["vps_file_id"] = vps_file_id.strip()
    rec["vps_version"] = eff_ver
    rec["vps_release_date"] = eff_rel
    rec["vps_updated_at"] = eff_rel
    rec["vps_installed_at"] = installed_at
    rec["vps_manual_version"] = bool(manual_version)
    state[key] = rec
    save_migration_state(dest_tables, state)
    ctx.migration_state = state

    popper_res: dict[str, Any] | None = None
    if update_popper and ctx.popper_db_path is not None and ctx.popper_db_path.is_file():
        from .popper import upsert_popper_109_game

        try:
            popper_res = upsert_popper_109_game(
                ctx.popper_db_path,
                dest_tables,
                folder_name=tbl.folder_name or tbl.stem,
                vpx_filename=tbl.vpx.name,
                title=popper_title,
                rom=tbl.rom,
                authors=info_authors,
                manufacturer=info_mfr,
                year=info_year,
                version=eff_ver,
                vps_id=vps_id.strip(),
                ipdb_id=info_ipdb,
                game_type=info_type,
                theme=info_theme,
                players=info_players,
                designer=info_designer,
                tags=info_tags,
                update_display=popper_update_display,
                fill_blank_only=bool(fill_blank_only),
                popper_media=ctx.popper_media_path,
                dry_run=False,
            )
        except Exception as exc:
            popper_res = {"action": "error", "error": str(exc)}

    new_status = evaluate_table_vps_status(
        ctx.vps_catalog,
        vps_id=vps_id.strip(),
        vps_file_id=vps_file_id.strip(),
        installed_version=eff_ver,
        installed_release_date=eff_rel,
        installed_at=installed_at,
        fallback_file_mtime=(tbl.vpx_mtime if tbl.vpx_mtime > 0 else None),
        manual_version=manual_version,
        exclude_vpu_patch=ctx.vps_exclude_vpu_patch,
        exclude_vr_only=ctx.vps_exclude_vr_only,
    )
    return {
        "stem": tbl.stem,
        "folder_name": tbl.folder_name,
        "info_path": str(info_path),
        "vps_status": new_status,
        "popper": popper_res,
    }


def manage_109_set_rom_alias_action(
    dest_tables: Path,
    ctx: Manage109Context,
    stem: str,
    *,
    target_rom: str = "",
    script_rom: str = "",
    central_rom_dirs: Sequence[Path] = (),
) -> dict[str, Any]:
    """Set or clear a table's ``pinmame/alias.txt`` ROM mapping and copy central ROM if needed."""
    from .installer import (
        _atomic_copy_file,
        _remove_alias_lhs,
        _scan_zip_dir,
        _upsert_alias_file,
        sync_rom_alias_assets,
    )

    scanned = scan_109_tables(dest_tables, ctx, only=[stem])
    tbl = next(
        (
            t
            for t in scanned
            if t.stem.casefold() == stem.casefold() or t.folder_name.casefold() == stem.casefold()
        ),
        None,
    )
    if tbl is None:
        raise ValueError(f"Table '{stem}' was not found in {dest_tables}.")

    lhs = (script_rom or tbl.rom_alias_lhs or tbl.rom or "").strip()
    if not lhs:
        raise ValueError("No base ROM found for this table; specify a script ROM name first.")

    target_clean = (target_rom or "").strip()
    if target_clean.casefold().endswith(".zip"):
        target_clean = target_clean[:-4].strip()

    pm_dir = _find_child_ci(tbl.table_dir, "pinmame", want_dir=True)
    existing_alias = _find_child_ci(pm_dir, "alias.txt", want_dir=False) if pm_dir is not None else None
    alias_path = existing_alias if existing_alias is not None else (tbl.table_dir / "pinmame" / "alias.txt")

    if target_clean and target_clean.casefold() != lhs.casefold():
        _upsert_alias_file(alias_path, lhs, target_clean)
        effective_target = target_clean
    else:
        _remove_alias_lhs(alias_path, lhs)
        effective_target = ""

    copied_zip_str = ""
    synced_assets: list[str] = []
    if effective_target:
        pm_dir = _find_child_ci(tbl.table_dir, "pinmame", want_dir=True)
        roms_dir = _find_child_ci(pm_dir, "roms", want_dir=True) if pm_dir is not None else None
        local_zips = _scan_zip_dir(roms_dir)
        target_cf = effective_target.casefold()
        if target_cf not in local_zips:
            for cdir in central_rom_dirs:
                hit = _scan_zip_dir(Path(cdir)).get(target_cf)
                if hit is not None and hit.is_file():
                    dest_roms_dir = roms_dir if roms_dir is not None else (tbl.table_dir / "pinmame" / "roms")
                    dest_zip = dest_roms_dir / f"{effective_target}.zip"
                    _atomic_copy_file(hit, dest_zip)
                    copied_zip_str = str(dest_zip)
                    break
        synced_assets = sync_rom_alias_assets(tbl.table_dir, lhs, effective_target)

    return {
        "ok": True,
        "stem": tbl.stem,
        "folder_name": tbl.folder_name,
        "alias_path": str(alias_path),
        "script_rom": lhs,
        "target_rom": effective_target,
        "copied_rom_zip": copied_zip_str,
        "synced_assets": synced_assets,
    }
