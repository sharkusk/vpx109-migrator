"""Cabinet auto-discovery and migrate_vpx109.ini configuration load/save."""

from __future__ import annotations

import argparse
import configparser
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .cfb import read_vpreg_storages
from .diagnostics import discover_windows_registry
from .models import (
    ConfigOverrides,
    DEFAULT_DEST_TABLES,
    DEFAULT_POPPER_DB,
    DEFAULT_SOURCE_TABLES,
    DEFAULT_SOURCE_VPX,
    __version__,
    existing_dir,
    normalize_cabinet_profile,
    read_text,
    source_key,
)
from .popper import _db_has_table, _find_vpx_emulators, _text, load_popper_emulator
from .pup import normalize_fulldmd_mode
from .vps import DEFAULT_VPS_SYNC_FIELDS, normalize_vps_sync_fields

def discover_alias_files(
    alias_file: Path, extra_files: Sequence[Path] = ()
) -> list[Path]:
    """Return ``VPMAlias.txt`` followed by any sibling ``VPMAlias.*.txt`` / ``VPMAlias_*.txt`` files.

    Later files override earlier ones, so custom cabinet alias files next to
    ``VPMAlias.txt`` are picked up automatically without a dedicated flag.
    """

    found: list[Path] = []
    seen: set[str] = set()

    def add_path(candidate: Path) -> None:
        if not candidate.is_file():
            return
        key = source_key(candidate)
        if key not in seen:
            seen.add(key)
            found.append(candidate)

    add_path(alias_file)
    parent = alias_file.parent
    if parent.is_dir():
        extras = sorted(
            (
                child
                for child in parent.iterdir()
                if child.is_file()
                and child.suffix.casefold() == ".txt"
                and (
                    child.name.casefold().startswith("vpmalias.")
                    or child.name.casefold().startswith("vpmalias_")
                )
            ),
            key=lambda p: p.name.casefold(),
        )
        for child in extras:
            add_path(child)
    for extra in extra_files:
        add_path(extra)
    return found


# Official built-in aliases compiled into Windows VPinMAME.dll (src/win32com/Alias.cpp
# from vpinball/pinmame release/VPMAlias.txt). VPX 10.9's libpinmame plugin does NOT
# embed this table and only reads per-table ``pinmame/alias.txt`` (CheckGameAlias), so
# tables using built-in aliases (e.g. Kingpin ``kpv106`` -> ``kpb105``, Phantom of the
# Opera ``poto`` -> ``poto_a32``) need these seeded unless overridden in VPMAlias.txt.
BUILTIN_VPM_ALIASES: dict[str, str] = {
    "acdcluci": "acd_170hc",
    "rockyle": "ali",
    "thething": "ali",
    "star_tours": "alpok_f6",
    "logansrun": "Arena",
    "blkou_hf": "blkou_l1",
    "bnzai_p1": "bnzai_pa",
    "goldfinger": "bond",
    "batmn": "btmn_101",
    "bttf": "bttf_a20",
    "cc_13d": "cc_13",
    "chkpnt": "ckpt_a17",
    "congo_11s10": "congo_20s10k",
    "blaze": "csmic_l1",
    "elektraapredator": "elektraa",
    "elvisjt": "elvis",
    "grease": "elvis",
    "greasem": "elvis",
    "eshak_l1": "esha_la1",
    "eshak_l3": "esha_la3",
    "eshak_f1": "esha_pr4",
    "freefallp": "freefall",
    "geniecbbb": "genie",
    "gnr": "gnr_300",
    "godzillabwpup": "godzilla",
    "gs_l3": "gs_la3",
    "gs_l4": "gs_lu4",
    "ff": "gw_l5",
    "harley": "harl_a10",
    "penthouse": "hglbtrtb",
    "safeaus": "HighHand_1973",
    "hook": "hook_408",
    "raya": "hothand",
    "beetljui": "ironmaid",
    "jplstwld": "jplstw22",
    "jurpark": "jupk_513",
    "missworld": "kissc",
    "kpv106": "kpb105",
    "lah": "lah_112",
    "lostwrld_gunship": "lostwrld",
    "lw3": "lw3_208",
    "lwar": "lwar_a83",
    "maverick": "mav_401",
    "mnfb": "mnfb_c27",
    "tennmnfb_c27": "mnfb_c27",
    "deathproof": "mousn_l4",
    "mousn_lx": "mousn_l4",
    "mtl_180hcm": "mtl_180hc",
    "nf_10": "nf_10f",
    "nfl_ari": "nfl",
    "nfl_atl": "nfl",
    "nfl_bal": "nfl",
    "nfl_buf": "nfl",
    "nfl_car": "nfl",
    "nfl_chi": "nfl",
    "nfl_cin": "nfl",
    "nfl_cle": "nfl",
    "nfl_dal": "nfl",
    "nfl_den": "nfl",
    "nfl_det": "nfl",
    "nfl_gre": "nfl",
    "nfl_hou": "nfl",
    "nfl_ind": "nfl",
    "nfl_jac": "nfl",
    "nfl_kan": "nfl",
    "nfl_lac": "nfl",
    "nfl_lar": "nfl",
    "nfl_mia": "nfl",
    "nfl_min": "nfl",
    "nfl_nyg": "nfl",
    "nfl_nyj": "nfl",
    "nfl_pat": "nfl",
    "nfl_phi": "nfl",
    "nfl_pit": "nfl",
    "nfl_rai": "nfl",
    "nfl_sai": "nfl",
    "nfl_san": "nfl",
    "nfl_sea": "nfl",
    "nfl_tam": "nfl",
    "nfl_ten": "nfl",
    "nfl_was": "nfl",
    "encanto": "ngndshkr",
    "incredibles": "panther7",
    "play": "play_a24",
    "christmasp": "playboy",
    "playboystentacle": "playboys",
    "poto": "poto_a32",
    "rab": "rab_130",
    "robo": "robo_a34",
    "ffdp": "rock",
    "rs_lx2p3": "rs_pa2",
    "sc_18n": "sc_18n11",
    "sc_18": "sc_18s11",
    "class1984": "seawitch",
    "simp": "simp_a27",
    "labyrinth": "skatebll",
    "onward": "skatebll",
    "southpk": "sprk_103",
    "ssvc": "ssvc_a26",
    "ratfink": "startreb",
    "startreb4": "startreb",
    "stestc": "stest",
    "stwarde": "stwr_103",
    "swrds_l2fo": "swrds_l2",
    "swtril": "swtril43",
    "t1d_123_riccione": "T1D_123",
    "tftc": "tftc_303",
    "tftc_400c": "tftc_400",
    "tmach": "tmac_a24",
    "tmnt": "tmnt_104",
    "tommy": "tomy_400",
    "torpe": "torp_e21",
    "trek": "trek_201",
    "truckstp": "trucksp2",
    "twd_156ld": "twd_156h",
    "madmax": "twst_405",
    "twister": "twst_405",
    "wwfrumb": "wwfr_103",
}


def load_aliases(
    alias_file: Path, extra_files: Sequence[Path] = ()
) -> dict[str, str]:
    """Map a script ROM name to the ROM name VPMAlias says actually runs.

    Seeds from ``BUILTIN_VPM_ALIASES`` (compiled into Windows VPinMAME.dll but
    absent in VPX 10.9's ``libpinmame``), then overlays ``VPMAlias.txt``, any
    sibling ``VPMAlias.*.txt`` / ``VPMAlias_*.txt``, and explicit
    ``--extra-vpmalias`` files in order so user entries always override.
    """

    mapping: dict[str, str] = dict(BUILTIN_VPM_ALIASES)
    for path in discover_alias_files(alias_file, extra_files):
        for line in read_text(path).splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "," not in line:
                continue
            alias, _base = line.split(",", 1)
            base = _base.strip()
            alias = alias.strip()
            if alias and base:
                mapping[alias.casefold()] = base
    return mapping


def select_prefix_rom_zip(
    rom_name: str,
    zips: dict[str, Path],
    nvram: dict[str, Path] | None = None,
    gamelist_families: dict[str, tuple[str, bool]] | None = None,
) -> Path | None:
    """Pick the best ``<rom>_*.zip`` match for PinMAME's native underscore-prefix lookup.

    Shared by Migrate (``planner.resolve_rom``) and Manage 10.9 (``manage109``) so
    both generate identical ``pinmame/alias.txt`` entries (e.g. ``poto -> poto_a32``).
    """

    prefix = (rom_name or "").casefold()
    if len(prefix) < 3:
        return None
    under = prefix + "_"
    candidates = [path for key, path in zips.items() if key.startswith(under)]
    if not candidates:
        return None
    nv_map = nvram or {}
    gl_map = gamelist_families or {}

    def score(path: Path) -> tuple[int, int, int, str]:
        key = path.stem.casefold()
        has_nv = 1 if key in nv_map else 0
        is_non_proto = 0 if (key in gl_map and gl_map[key][1]) else 1
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return (has_nv, is_non_proto, size, key)

    candidates.sort(key=score, reverse=True)
    return candidates[0]


@dataclass
class DiscoveredPath:
    """One auto-discovered cabinet path with its provenance and item summary."""

    path: Path | None
    source: str
    summary: str = ""


PATH_CONFIG_KEYS: tuple[tuple[str, str, str], ...] = (
    ("source_vpx", "Visual Pinball root", "dir"),
    ("source_tables", "Tables folder (.vpx)", "dir"),
    ("source_music", "Music folder", "dir"),
    ("source_user", "User folder (VPReg.stg)", "dir"),
    ("source_scripts", "Scripts folder (.vbs)", "dir"),
    ("source_pov", "POV folder (.pov)", "dir"),
    ("source_vpinmame", "VPinMAME root", "dir"),
    ("source_roms", "PinMAME ROM zips", "dir"),
    ("source_nvram", "PinMAME NVRAM (.nv)", "dir"),
    ("source_cfg", "PinMAME cfg (.cfg)", "dir"),
    ("source_altsound", "AltSound folder", "dir"),
    ("source_altcolor", "AltColor folder", "dir"),
    ("source_samples", "PinMAME samples", "dir"),
    ("source_vpmalias", "VPMAlias.txt (+ extras)", "file"),
    ("source_popper_db", "PinUP Popper DB", "file"),
    ("source_popper_media", "Popper POPMedia", "dir"),
    ("source_pupvideos", "PinUP PUPVideos", "dir"),
)


def _remap_under_scan_root(raw_path: str, scan_root: Path | None) -> Path | None:
    """Resolve a path directly, or remap a Windows ``C:\\...`` path under ``scan_root``."""

    if not raw_path:
        return None
    direct = existing_dir(raw_path)
    if direct is not None:
        return direct
    if scan_root is None:
        return None
    normalized = raw_path.replace("\\", "/")
    match = re.match(r"^[A-Za-z]:/(.*)$", normalized)
    if not match:
        return None
    rel = match.group(1).strip("/")
    candidate = scan_root / Path(*rel.split("/")) if rel else scan_root
    try:
        if candidate.is_dir():
            return candidate
    except OSError:
        return None
    return None


def _candidate_roots(scan_root: Path | None) -> list[Path]:
    """Candidate root directories to probe for Visual Pinball & PinUPSystem installs."""

    roots: list[Path] = []
    if scan_root is not None:
        roots.append(scan_root)
    if sys.platform == "win32":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = Path(f"{letter}:\\")
            try:
                if drive.is_dir():
                    roots.append(drive)
            except OSError:
                continue
    return roots


def _summarize_path(key: str, path: Path | None) -> str:
    if path is None:
        return ""
    try:
        if key == "source_vpmalias":
            alias_files = discover_alias_files(path)
            if not alias_files:
                return ""
            aliases = load_aliases(path)
            if len(alias_files) > 1:
                return f"{len(aliases)} alias(es) across {len(alias_files)} files"
            return f"{len(aliases)} alias(es)"
        if key == "source_popper_db":
            return "readable SQLite DB" if path.is_file() else ""
        if not path.is_dir():
            return ""
        entries = list(path.iterdir())
        if key == "source_tables":
            count = sum(1 for p in entries if p.is_file() and p.suffix.casefold() == ".vpx")
            return f"{count} .vpx tables"
        if key == "source_roms":
            count = sum(1 for p in entries if p.is_file() and p.suffix.casefold() == ".zip")
            return f"{count} ROM zips"
        if key == "source_nvram":
            count = sum(1 for p in entries if p.is_file() and p.suffix.casefold() == ".nv")
            return f"{count} .nv files"
        if key == "source_cfg":
            count = sum(1 for p in entries if p.is_file() and p.suffix.casefold() == ".cfg")
            return f"{count} .cfg files"
        if key == "source_samples":
            count = sum(1 for p in entries if p.is_file() and p.suffix.casefold() == ".zip")
            return f"{count} sample zips"
        if key in {"source_altsound", "source_altcolor", "source_pupvideos"}:
            count = sum(1 for p in entries if p.is_dir())
            return f"{count} folders"
        if key == "source_pov":
            count = sum(1 for p in entries if p.is_file() and p.suffix.casefold() == ".pov")
            return f"{count} .pov files"
        if key == "source_scripts":
            count = sum(1 for p in entries if p.is_file() and p.suffix.casefold() == ".vbs")
            return f"{count} .vbs scripts"
        if key == "source_music":
            files = sum(1 for p in entries if p.is_file())
            dirs = sum(1 for p in entries if p.is_dir())
            return f"{files} files, {dirs} subfolders"
        if key == "source_user":
            vpreg = next((p for p in entries if p.name.casefold() == "vpreg.stg" and p.is_file()), None)
            if vpreg is not None:
                try:
                    storages = read_vpreg_storages(vpreg)
                    return f"{len(entries)} files (VPReg.stg: {len(storages)} tables)"
                except Exception:
                    pass
            return f"{len(entries)} files"
        if key == "source_popper_media":
            dirs = [p.name for p in entries if p.is_dir() and p.name.casefold() != "system"]
            return f"{len(dirs)} media folders"
        return "found"
    except OSError:
        return ""


def discover_cabinet(
    scan_root: Path | None = None, explicit_popper_db: Path | None = None
) -> dict[str, DiscoveredPath]:
    """Auto-discover legacy VPX 10.8, VPinMAME, and PinUP Popper folders.

    Checks (in order):
    1. Explicit Popper DB, ``scan_root``, and common Windows Popper / Baller Installer paths.
    2. Windows Registry (VPX & VPinMAME) when Popper is absent.
    3. Drive-root scan for ``Visual Pinball`` and ``vPinball\\VisualPinball`` (Baller Installer).
    """

    roots = _candidate_roots(scan_root)
    result: dict[str, DiscoveredPath] = {}

    # 1. Locate PUPDatabase.db
    db_path: Path | None = None
    db_source = ""
    if explicit_popper_db is not None and explicit_popper_db.is_file():
        db_path = explicit_popper_db
        db_source = "explicit flag"
    else:
        db_candidates: list[tuple[Path, str]] = []
        for root in roots:
            db_candidates.append((root / "PinUPSystem" / "PUPDatabase.db", "PinUPSystem scan"))
            db_candidates.append(
                (root / "vPinball" / "PinUPSystem" / "PUPDatabase.db", "Baller Installer scan")
            )
        if scan_root is None:
            db_candidates.append((Path(DEFAULT_POPPER_DB), "default path"))
        for candidate, label in db_candidates:
            try:
                if candidate.is_file():
                    db_path = candidate
                    db_source = label
                    break
            except OSError:
                continue

    emulator = load_popper_emulator(db_path) if db_path is not None else None
    reg = {} if (emulator is not None or scan_root is not None) else discover_windows_registry()

    def pick_dir(candidates: Sequence[tuple[Path | None, str]]) -> DiscoveredPath:
        for cand, src in candidates:
            if cand is not None:
                try:
                    if cand.is_dir():
                        return DiscoveredPath(cand, src)
                except OSError:
                    continue
        return DiscoveredPath(None, "not found")

    def pick_file(candidates: Sequence[tuple[Path | None, str]]) -> DiscoveredPath:
        for cand, src in candidates:
            if cand is not None:
                try:
                    if cand.is_file():
                        return DiscoveredPath(cand, src)
                except OSError:
                    continue
        return DiscoveredPath(None, "not found")

    result["source_popper_db"] = (
        DiscoveredPath(db_path, db_source) if db_path is not None else DiscoveredPath(None, "not found")
    )

    # 2. Locate VPX root & Tables
    vpx_candidates: list[tuple[Path | None, str]] = []
    tables_candidates: list[tuple[Path | None, str]] = []
    if emulator is not None:
        vpx_candidates.append((_remap_under_scan_root(emulator.launch_dir, scan_root), "Popper DB"))
        tables_candidates.append((_remap_under_scan_root(emulator.games_dir, scan_root), "Popper DB"))
    if reg.get("tables"):
        reg_tables = existing_dir(reg["tables"])
        tables_candidates.append((reg_tables, "Windows Registry"))
        if reg_tables is not None:
            vpx_candidates.append((reg_tables.parent, "Windows Registry"))
    for root in roots:
        for sub, label in (
            (Path("Visual Pinball"), "drive scan"),
            (Path("vPinball") / "VisualPinball", "Baller Installer scan"),
            (Path("vPinball") / "Visual Pinball", "Baller Installer scan"),
        ):
            cand = root / sub
            vpx_candidates.append((cand, label))
            tables_candidates.append((cand / "Tables", label))
    if scan_root is None:
        vpx_candidates.append((Path(DEFAULT_SOURCE_VPX), "default path"))
        tables_candidates.append((Path(DEFAULT_SOURCE_TABLES), "default path"))

    vpx_found = pick_dir(vpx_candidates)
    tables_found = pick_dir(tables_candidates)
    if vpx_found.path is None and tables_found.path is not None:
        vpx_found = DiscoveredPath(tables_found.path.parent, tables_found.source)
    if tables_found.path is None and vpx_found.path is not None:
        tables_found = pick_dir([(vpx_found.path / "Tables", vpx_found.source)])
    result["source_vpx"] = vpx_found
    result["source_tables"] = tables_found

    vpx_parent = tables_found.path.parent if tables_found.path is not None else vpx_found.path
    vpx_src = tables_found.source if tables_found.path is not None else vpx_found.source
    for key, child_name, reg_key in (
        ("source_music", "Music", ""),
        ("source_user", "User", ""),
        ("source_scripts", "Scripts", ""),
        ("source_pov", "POV", "pov"),
    ):
        cands: list[tuple[Path | None, str]] = []
        if reg_key and reg.get(reg_key):
            cands.append((existing_dir(reg[reg_key]), "Windows Registry"))
        if vpx_parent is not None:
            cands.append((vpx_parent / child_name, f"under {vpx_src}"))
        if vpx_found.path is not None and vpx_found.path != vpx_parent:
            cands.append((vpx_found.path / child_name, f"under {vpx_found.source}"))
        result[key] = pick_dir(cands)

    # 3. Locate VPinMAME & children
    roms_candidates: list[tuple[Path | None, str]] = []
    vpin_candidates: list[tuple[Path | None, str]] = []
    if emulator is not None and emulator.roms_dir:
        rdir = _remap_under_scan_root(emulator.roms_dir, scan_root)
        roms_candidates.append((rdir, "Popper DB"))
        if rdir is not None:
            vpin_candidates.append((rdir.parent, "Popper DB"))
    if reg.get("roms"):
        rdir = existing_dir(reg["roms"])
        roms_candidates.append((rdir, "Windows Registry"))
        if rdir is not None:
            vpin_candidates.append((rdir.parent, "Windows Registry"))
    if vpx_found.path is not None:
        vpin_candidates.append((vpx_found.path / "VPinMAME", f"under {vpx_found.source}"))
        roms_candidates.append((vpx_found.path / "VPinMAME" / "roms", f"under {vpx_found.source}"))
    for root in roots:
        for sub, label in (
            (Path("Visual Pinball") / "VPinMAME", "drive scan"),
            (Path("vPinball") / "VisualPinball" / "VPinMAME", "Baller Installer scan"),
            (Path("VPinMAME"), "drive scan"),
        ):
            vpin_candidates.append((root / sub, label))
            roms_candidates.append((root / sub / "roms", label))

    vpin_found = pick_dir(vpin_candidates)
    roms_found = pick_dir(roms_candidates)
    if vpin_found.path is None and roms_found.path is not None:
        vpin_found = DiscoveredPath(roms_found.path.parent, roms_found.source)
    result["source_vpinmame"] = vpin_found
    result["source_roms"] = roms_found

    for key, child_name, reg_key in (
        ("source_nvram", "nvram", "nvram"),
        ("source_cfg", "cfg", "cfg"),
        ("source_altsound", "altsound", ""),
        ("source_altcolor", "altcolor", ""),
        ("source_samples", "samples", "samples"),
    ):
        cands = []
        if reg_key and reg.get(reg_key):
            cands.append((existing_dir(reg[reg_key]), "Windows Registry"))
        if vpin_found.path is not None:
            cands.append((vpin_found.path / child_name, f"under {vpin_found.source}"))
        result[key] = pick_dir(cands)

    cands = []
    if vpin_found.path is not None:
        cands.append((vpin_found.path / "VPMAlias.txt", f"under {vpin_found.source}"))
    result["source_vpmalias"] = pick_file(cands)

    # 4. Locate Popper media & PUPVideos
    media_candidates: list[tuple[Path | None, str]] = []
    pup_candidates: list[tuple[Path | None, str]] = []
    if emulator is not None and emulator.media_dir:
        mdir = _remap_under_scan_root(emulator.media_dir, scan_root)
        media_candidates.append((mdir, "Popper DB"))
        if mdir is not None and mdir.parent.name.casefold() == "popmedia":
            pup_candidates.append((mdir.parent.parent / "PUPVideos", "beside Popper media"))
    if db_path is not None:
        pup_root_cand = db_path.parent
        media_candidates.append((pup_root_cand / "POPMedia" / "Visual Pinball X", "beside Popper DB"))
        pup_candidates.append((pup_root_cand / "PUPVideos", "beside Popper DB"))
    for root in roots:
        for base, label in (
            (root / "PinUPSystem", "drive scan"),
            (root / "vPinball" / "PinUPSystem", "Baller Installer scan"),
        ):
            media_candidates.append((base / "POPMedia" / "Visual Pinball X", label))
            pup_candidates.append((base / "PUPVideos", label))
    result["source_popper_media"] = pick_dir(media_candidates)
    result["source_pupvideos"] = pick_dir(pup_candidates)

    for key, item in result.items():
        item.summary = _summarize_path(key, item.path)
    return result


def suggest_dest_tables(
    discovered: dict[str, DiscoveredPath], scan_root: Path | None = None
) -> str:
    """Choose a sensible default ``dest_tables`` folder matching the scan root or cabinet drive."""

    mount_parents = {"/Volumes", "/mnt", "/media"}
    if scan_root is not None:
        try:
            sr = scan_root.resolve()
        except OSError:
            sr = scan_root
        if sr.parent == sr or str(sr.parent) in mount_parents:
            return str(sr / "VisualPinball109" / "Tables")
        return str(sr.parent / "VisualPinball109" / "Tables")

    vpx_item = discovered.get("source_vpx") or discovered.get("source_tables")
    vpx_path = vpx_item.path if vpx_item is not None else None
    if sys.platform == "win32":
        if vpx_path is not None and vpx_path.drive:
            return f"{vpx_path.drive}\\VisualPinball109\\Tables"
        return DEFAULT_DEST_TABLES
    if vpx_path is not None:
        parent = vpx_path.parent
        if parent == vpx_path or str(parent) in mount_parents:
            return str(vpx_path / "VisualPinball109" / "Tables")
        return str(parent / "VisualPinball109" / "Tables")
    return str(Path.home() / "VisualPinball109" / "Tables")


VPX109_EXE_CANDIDATES: tuple[str, ...] = (
    "VPinballX_BGFX64.exe",
    "VPinballX64.exe",
    "VPinballX_GL64.exe",
    "VPinballX.exe",
    "VPinballX_BGFX",
    "VPinballX",
)


def _find_exe_in_dir(directory: Path) -> Path | None:
    """Case-insensitively search ``directory`` for ``VPX109_EXE_CANDIDATES`` in priority order."""

    try:
        if not directory.is_dir():
            return None
        by_name: dict[str, Path] = {}
        for entry in directory.iterdir():
            try:
                if entry.is_file():
                    by_name.setdefault(entry.name.casefold(), entry)
            except OSError:
                continue
    except OSError:
        return None
    for candidate in VPX109_EXE_CANDIDATES:
        found = by_name.get(candidate.casefold())
        if found is not None:
            return found
    return None


def find_vpx109_exe(
    dest_tables: Path | None = None,
    *,
    explicit_exe: str | Path | None = None,
    popper_db: Path | None = None,
) -> tuple[Path | None, str]:
    """Locate the VPX 10.9 executable in priority order.

    Returns ``(exe_path, source_label)`` or ``(None, "")`` when not found.
    """

    explicit_raw = str(explicit_exe).strip() if explicit_exe is not None else ""
    if explicit_raw:
        exp_path = Path(explicit_raw)
        try:
            if exp_path.is_file():
                return exp_path, "settings"
            if exp_path.is_dir():
                found = _find_exe_in_dir(exp_path)
                if found is not None:
                    return found, "settings"
        except OSError:
            pass

    if popper_db is not None:
        try:
            db_is_file = popper_db.is_file()
        except OSError:
            db_is_file = False
        if db_is_file:
            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(popper_db.as_uri() + "?mode=ro", uri=True)
            except sqlite3.Error:
                try:
                    conn = sqlite3.connect(str(popper_db))
                except sqlite3.Error:
                    conn = None
            if conn is not None:
                try:
                    if _db_has_table(conn, "Emulators"):
                        emu109, _legacy = _find_vpx_emulators(conn, dest_tables)
                        if emu109 is not None:
                            row = conn.execute(
                                "SELECT EmuLaunchDir FROM Emulators WHERE EMUID = ?",
                                (emu109[0],),
                            ).fetchone()
                            launch_dir_raw = _text(row[0]) if row else ""
                            if launch_dir_raw:
                                launch_dir = Path(launch_dir_raw)
                                if launch_dir.is_dir():
                                    found = _find_exe_in_dir(launch_dir)
                                    if found is not None:
                                        return found, "Popper 10.9 emulator"
                except (sqlite3.Error, OSError):
                    pass
                finally:
                    conn.close()

    if dest_tables is not None:
        parent1 = dest_tables.parent
        parent2 = parent1.parent
        search_dirs = [parent1]
        if parent2 != parent1:
            search_dirs.append(parent2)
        for folder in search_dirs:
            found = _find_exe_in_dir(folder)
            if found is not None:
                return found, "VPX 10.9 folder"

    if sys.platform == "win32":
        for root_str in (
            r"C:\VisualPinball109",
            r"C:\Visual Pinball 10.9",
            r"C:\VP109",
            r"C:\vPinball\VisualPinball109",
            r"C:\vPinball\VPX109",
        ):
            found = _find_exe_in_dir(Path(root_str))
            if found is not None:
                return found, "auto-detected"

    return None, ""


def _normalize_title_sort_style(value: str | None) -> str:
    low = (value or "preserve").strip().casefold()
    return low if low in {"preserve", "library", "strict"} else "preserve"


def normalize_imported_files_action(value: str | None) -> str:
    """Normalize imported-files post-install cleanup action to 'keep', 'archive', or 'delete'."""
    low = (str(value) if value is not None else "keep").strip().casefold()
    return low if low in {"archive", "delete"} else "keep"


def render_config_ini(
    discovered: dict[str, DiscoveredPath],
    dest_tables: str = DEFAULT_DEST_TABLES,
    mode: str = "copy",
    recursive: bool = False,
    include_tests: bool = False,
    copy_media: bool = True,
    skip_menu_media: bool = False,
    empty_vpreg: bool = False,
    split_parents: bool = True,
    parked_b2s: str = "auto",
    migrate_dmd_positions: bool = False,
    force_dmd_ini: bool = False,
    generate_nix: bool = False,
    dmd_origin: str = "",
    html_report: bool = True,
    fulldmd_mode: str | None = None,
    cabinet_profile: str = "3-screen",
    pup_off_fallback: bool | None = None,
    default_dmd_bg: str = "",
    default_nodmd_bg: str = "",
    default_dmd_rect: str = "",
    nixie_layout_folder: str = "",
    *,
    report: str = "",
    downloads_dir: str = "",
    import_archive_dir: str = "",
    central_rom_dir: str = "",
    vpx109_exe: str = "",
    dof_config_dir: str = "",
    title_sort_style: str = "preserve",
    library_sort_tables: bool = False,
    vps_sync_fields: Sequence[str] | None = None,
    vps_fill_blank_only: bool = False,
    save_vni_key: bool = False,
    remove_pac: bool = True,
    hardlink_media: bool = False,
    imported_files_action: str = "keep",
    update_include_prereleases: bool | None = None,
    update_stable_only: bool | None = None,
    check_updates_on_startup: bool = True,
    dof_sync_secondary: bool = True,
    check_dof_updates_on_startup: bool = True,
    save_dof_api_key: bool = False,
    dof_api_key: str = "",
    save_vpxmedia_api_key: bool = False,
    vpxmedia_api_key: str = "",
    vpxmedia_mirror_popper: bool = True,
    vpxmedia_convert_for_popper: bool = True,
    exclude: Sequence[str] = (),
    rom_overrides: dict[str, str] | None = None,
    pup_overrides: dict[str, str] | None = None,
) -> str:
    """Format a human-readable, commented ``migrate_vpx109.ini`` file."""

    resolved_fulldmd = normalize_fulldmd_mode(fulldmd_mode, generate_nix=generate_nix)
    resolved_profile = normalize_cabinet_profile(cabinet_profile)
    resolved_pup_off = (resolved_profile != "desktop") if pup_off_fallback is None else bool(pup_off_fallback)
    resolved_title_style = _normalize_title_sort_style(title_sort_style)
    resolved_vps_sync_fields = normalize_vps_sync_fields(vps_sync_fields)
    resolved_imported_action = normalize_imported_files_action(imported_files_action)
    if update_include_prereleases is not None:
        resolved_update_include_prereleases = bool(update_include_prereleases)
    elif update_stable_only is not None:
        resolved_update_include_prereleases = not bool(update_stable_only)
    else:
        resolved_update_include_prereleases = False
    clean_dof_config_dir = (dof_config_dir or "").strip()
    clean_dof_api_key = (dof_api_key or "").strip()
    clean_vpxmedia_api_key = (vpxmedia_api_key or "").strip()
    lines: list[str] = [
        "# migrate_vpx109.ini - generated by migrate_vpx109.py --init",
        "# Edit any path or option below, then run:",
        "#   python migrate_vpx109.py --dry-run",
        "#   python migrate_vpx109.py --execute",
        "# Command-line flags always override values in this file.",
        "",
        "[paths]",
    ]
    for key, label, _kind in PATH_CONFIG_KEYS:
        item = discovered.get(key)
        if item is not None and item.path is not None:
            detail = f" ({item.summary})" if item.summary else ""
            lines.append(f"# {label}: found via {item.source}{detail}")
            lines.append(f"{key} = {item.path}")
        else:
            lines.append(f"# {label}: NOT FOUND - set manually if used")
            lines.append(f"{key} =")
    lines.extend(
        [
            "",
            "# Destination folder where per-table VPX 10.9 folders will be created",
            f"dest_tables = {dest_tables}",
            "# Optional custom CSV report path (default: <dest_tables parent>/migration_report.csv)",
            f"report = {report}" if report else "report =",
            "# Optional Downloads folder for guided new-table installs (default: user Downloads)",
            f"downloads_dir = {downloads_dir}" if downloads_dir else "downloads_dir =",
            "# Optional archive folder for imported files when cleanup mode is Archive (default: <downloads_dir>/_imported_archive)",
            f"import_archive_dir = {import_archive_dir}" if import_archive_dir else "import_archive_dir =",
            "# Optional central ROM archive folder for new-table installs (default: PinMAME ROMs above)",
            f"central_rom_dir = {central_rom_dir}" if central_rom_dir else "central_rom_dir =",
            "# Optional VPX 10.9 executable path for Web UI Play launch (auto-detected if blank)",
            f"vpx109_exe = {vpx109_exe}" if vpx109_exe else "vpx109_exe =",
            "# Optional DirectOutput Config folder (containing directoutputconfig*.ini) for DOF Config Tool sync",
            f"dof_config_dir = {clean_dof_config_dir}" if clean_dof_config_dir else "dof_config_dir =",
            "",
            "[options]",
            "# Transfer mode: copy | hardlink | move",
            "#   copy     = safest, leaves 10.8 untouched",
            "#   hardlink = saves disk space on the same drive (mutable state is still copied)",
            "#   move     = moves single-table files, copies shared files",
            f"mode = {mode}",
            f"recursive = {'true' if recursive else 'false'}",
            f"include_tests = {'true' if include_tests else 'false'}",
            f"copy_media = {'true' if copy_media else 'false'}",
            "# Hardlink Popper media into 10.9 medias/ on same NTFS drive (keeps tables/ROMs as independent copies)",
            f"hardlink_media = {'true' if hardlink_media else 'false'}",
            f"skip_menu_media = {'true' if skip_menu_media else 'false'}",
            f"empty_vpreg = {'true' if empty_vpreg else 'false'}",
            f"split_parents = {'true' if split_parents else 'false'}",
            f"parked_b2s = {parked_b2s}",
            f"migrate_dmd_positions = {'true' if migrate_dmd_positions else 'false'}",
            f"force_dmd_ini = {'true' if force_dmd_ini else 'false'}",
            "# Display setup profile: 3-screen | desktop",
            f"cabinet_profile = {resolved_profile}",
            "# FullDMD background mode on ScoreView: none | nix | pup-video",
            f"fulldmd_mode = {resolved_fulldmd}",
            f"generate_nix = {'true' if generate_nix else 'false'}",
            "# Configure PuP-Off fallback (3-screen B2S or Static PNG .nix) when launching with [Plugin.PUP] Enable = 0 (-TableIni)",
            f"pup_off_fallback = {'true' if resolved_pup_off else 'false'}",
            "# Centralized [Plugin.Nixie] LayoutFolder default ScoreView backgrounds (static image or .mp4 frame)",
            f"default_dmd_bg = {default_dmd_bg}",
            f"default_nodmd_bg = {default_nodmd_bg}",
            f"default_dmd_rect = {default_dmd_rect}",
            f"nixie_layout_folder = {nixie_layout_folder}",
            "# Optional: DMD monitor origin X,Y (e.g. 6400,0) when migrating DmdDevice.ini off-cabinet",
            f"dmd_origin = {dmd_origin}",
            f"html_report = {'true' if html_report else 'false'}",
            "# .info Title article order: preserve | library ('Addams Family, The') | strict ('The Addams Family')",
            f"title_sort_style = {resolved_title_style}",
            "# Library sort table folders & .info titles ('The Addams Family' -> 'Addams Family, The')",
            f"library_sort_tables = {'true' if library_sort_tables else 'false'}",
            "# VPS metadata categories to sync into .info and Popper: title,authors,manufacturer,year,ipdb,type,theme,designer,players,features",
            f"vps_sync_fields = {','.join(resolved_vps_sync_fields)}",
            f"vps_fill_blank_only = {'true' if vps_fill_blank_only else 'false'}",
            "# Save resolved PAC key to <10.9 root>/vni.key when executing (secret key is never stored in INI)",
            f"save_vni_key = {'true' if save_vni_key else 'false'}",
            "# Remove redundant .pac inside 10.9 after converting to .pal + .vni (never touches 10.8)",
            f"remove_pac = {'true' if remove_pac else 'false'}",
            "# Post-install/upgrade cleanup for imported files/archives: keep | archive | delete",
            f"imported_files_action = {resolved_imported_action}",
            "# Auto-updater preferences",
            f"update_include_prereleases = {'true' if resolved_update_include_prereleases else 'false'}",
            f"check_updates_on_startup = {'true' if check_updates_on_startup else 'false'}",
            "# DirectOutput (DOF) Config Tool sync preferences",
            f"dof_sync_secondary = {'true' if dof_sync_secondary else 'false'}",
            f"check_dof_updates_on_startup = {'true' if check_dof_updates_on_startup else 'false'}",
            f"save_dof_api_key = {'true' if save_dof_api_key else 'false'}",
            *(
                [f"dof_api_key = {clean_dof_api_key}"]
                if save_dof_api_key and clean_dof_api_key
                else []
            ),
            "# VPinPlay Media (media.vpinplay.com) preferences",
            f"save_vpxmedia_api_key = {'true' if save_vpxmedia_api_key else 'false'}",
            *(
                [f"vpxmedia_api_key = {clean_vpxmedia_api_key}"]
                if save_vpxmedia_api_key and clean_vpxmedia_api_key
                else []
            ),
            f"vpxmedia_mirror_popper = {'true' if vpxmedia_mirror_popper else 'false'}",
            f"vpxmedia_convert_for_popper = {'true' if vpxmedia_convert_for_popper else 'false'}",
            "",
            "[exclude]",
            "# Optional: list table names (without .vpx) to skip, one per line as `Table Name = true`",
            "# Example Test Table = true",
            *(f"{name} = true" for name in exclude if str(name).strip()),
            "",
            "[rom_overrides]",
            "# Optional: force the active ROM name for a specific table",
            "# My Modded Table = afm_113b",
            *(f"{k} = {v}" for k, v in sorted((rom_overrides or {}).items())),
            "",
            "[pup_overrides]",
            "# Optional: force the PuP-Pack folder name for a specific table",
            "# My Modded Table = my_pup_folder",
            *(f"{k} = {v}" for k, v in sorted((pup_overrides or {}).items())),
            "",
        ]
    )
    return "\n".join(lines)


def _parse_bool(value: str, default: bool) -> bool:
    low = value.strip().casefold()
    if low in {"1", "true", "yes", "on"}:
        return True
    if low in {"0", "false", "no", "off"}:
        return False
    return default


def load_config_ini(path: Path) -> ConfigOverrides:
    """Read ``migrate_vpx109.ini`` without percent-interpolation surprises."""

    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # preserve table-name casing in [exclude] / overrides
    parser.read_string(read_text(path))
    cfg = ConfigOverrides()
    if parser.has_section("paths"):
        for key, val in parser.items("paths"):
            cleaned = val.strip()
            if cleaned:
                cfg.paths[key.strip().casefold()] = cleaned
    if parser.has_section("options"):
        for key, val in parser.items("options"):
            k = key.strip().casefold()
            cleaned = val.strip()
            if k == "vps_sync_fields":
                cfg.options["vps_sync_fields"] = normalize_vps_sync_fields(cleaned)
                continue
            if not cleaned:
                continue
            if k == "mode":
                cfg.options["mode"] = cleaned.casefold()
            elif k in {
                "recursive",
                "include_tests",
                "include_ignored",
                "copy_media",
                "hardlink_media",
                "skip_menu_media",
                "empty_vpreg",
                "split_parents",
                "migrate_dmd_positions",
                "force_dmd_ini",
                "generate_nix",
                "pup_off_fallback",
                "html_report",
                "library_sort_tables",
                "vps_fill_blank_only",
                "save_vni_key",
                "remove_pac",
            }:
                cfg.options["include_tests" if k == "include_ignored" else k] = _parse_bool(
                    cleaned, k == "remove_pac"
                )
            elif k == "title_sort_style":
                cfg.options["title_sort_style"] = _normalize_title_sort_style(cleaned)
            elif k == "imported_files_action":
                cfg.options["imported_files_action"] = normalize_imported_files_action(cleaned)
            elif k == "update_include_prereleases":
                cfg.options["update_include_prereleases"] = _parse_bool(cleaned, False)
            elif k == "update_stable_only":
                if "update_include_prereleases" not in cfg.options:
                    cfg.options["update_include_prereleases"] = not _parse_bool(cleaned, True)
            elif k == "check_updates_on_startup":
                cfg.options[k] = _parse_bool(cleaned, True)
            elif k == "dof_sync_secondary":
                cfg.options["dof_sync_secondary"] = _parse_bool(cleaned, True)
            elif k == "check_dof_updates_on_startup":
                cfg.options["check_dof_updates_on_startup"] = _parse_bool(cleaned, True)
            elif k == "save_dof_api_key":
                cfg.options["save_dof_api_key"] = _parse_bool(cleaned, False)
            elif k == "dof_api_key":
                cfg.options["dof_api_key"] = cleaned
                if cfg.options.get("save_dof_api_key") is not False:
                    cfg.options["save_dof_api_key"] = True
            elif k == "save_vpxmedia_api_key":
                cfg.options["save_vpxmedia_api_key"] = _parse_bool(cleaned, False)
            elif k == "vpxmedia_api_key":
                cfg.options["vpxmedia_api_key"] = cleaned
                if cfg.options.get("save_vpxmedia_api_key") is not False:
                    cfg.options["save_vpxmedia_api_key"] = True
            elif k == "vpxmedia_mirror_popper":
                cfg.options["vpxmedia_mirror_popper"] = _parse_bool(cleaned, True)
            elif k == "vpxmedia_convert_for_popper":
                cfg.options["vpxmedia_convert_for_popper"] = _parse_bool(cleaned, True)
            elif k == "parked_b2s":
                cfg.options["parked_b2s"] = cleaned
            elif k == "dmd_origin":
                cfg.options["dmd_origin"] = cleaned
            elif k in {"default_dmd_bg", "default_nodmd_bg", "default_dmd_rect", "nixie_layout_folder"}:
                cfg.options[k] = cleaned
            elif k == "fulldmd_mode":
                cfg.options["fulldmd_mode"] = normalize_fulldmd_mode(cleaned)
            elif k in {"cabinet_profile", "profile"}:
                cfg.options["cabinet_profile"] = normalize_cabinet_profile(cleaned)
            elif k in {"pac_key", "vni.key"}:
                cfg.options["pac_key"] = cleaned
    if parser.has_section("pac"):
        for key, val in parser.items("pac"):
            if key.strip().casefold() in {"pac_key", "vni.key", "key"} and val.strip():
                cfg.options["pac_key"] = val.strip()
    if parser.has_section("exclude"):
        for table_name, val in parser.items("exclude"):
            if _parse_bool(val, True):
                name = table_name.strip()
                if name:
                    cfg.exclude_entries.append(name)
                    cfg.exclude.add(name.casefold())
                    cfg.exclude.add(Path(name).stem.casefold())
    if parser.has_section("rom_overrides"):
        for table_name, rom_name in parser.items("rom_overrides"):
            if table_name.strip() and rom_name.strip():
                cfg.rom_overrides[Path(table_name.strip()).stem.casefold()] = rom_name.strip()
    if parser.has_section("pup_overrides"):
        for table_name, pup_name in parser.items("pup_overrides"):
            if table_name.strip() and pup_name.strip():
                cfg.pup_overrides[Path(table_name.strip()).stem.casefold()] = pup_name.strip()
    return cfg


def apply_config_to_args(
    args: argparse.Namespace, cfg: ConfigOverrides, explicit_dests: set[str]
) -> None:
    """Apply loaded INI settings for any argument not explicitly passed on the CLI."""

    for key, val in cfg.paths.items():
        if hasattr(args, key) and key not in explicit_dests:
            setattr(args, key, val)
    mode = str(cfg.options.get("mode", "")).casefold()
    if mode == "move" and "move" not in explicit_dests and "hardlink" not in explicit_dests:
        args.move = True
    elif mode == "hardlink" and "move" not in explicit_dests and "hardlink" not in explicit_dests:
        args.hardlink = True
    for opt_key in (
        "recursive",
        "include_tests",
        "skip_menu_media",
        "hardlink_media",
        "empty_vpreg",
        "migrate_dmd_positions",
        "force_dmd_ini",
        "generate_nix",
    ):
        if opt_key in cfg.options and opt_key not in explicit_dests:
            setattr(args, opt_key, bool(cfg.options[opt_key]))
    if "split_parents" in cfg.options and "no_split_parents" not in explicit_dests:
        args.no_split_parents = not bool(cfg.options["split_parents"])
    if "copy_media" in cfg.options and "no_media" not in explicit_dests:
        args.no_media = not bool(cfg.options["copy_media"])
    if "html_report" in cfg.options and "no_html" not in explicit_dests:
        args.no_html = not bool(cfg.options["html_report"])
    if "parked_b2s" in cfg.options and "parked_b2s" not in explicit_dests:
        args.parked_b2s = str(cfg.options["parked_b2s"])
    if "dmd_origin" in cfg.options and "dmd_origin" not in explicit_dests:
        args.dmd_origin = str(cfg.options["dmd_origin"]) or None
    if "pac_key" in cfg.options and "pac_key" not in explicit_dests:
        args.pac_key = str(cfg.options["pac_key"]) or None
    if "pup_off_fallback" in cfg.options and "pup_off_fallback" not in explicit_dests:
        args.pup_off_fallback = bool(cfg.options["pup_off_fallback"])
    for str_key in ("default_dmd_bg", "default_nodmd_bg", "default_dmd_rect", "nixie_layout_folder"):
        if str_key in cfg.options and str_key not in explicit_dests and hasattr(args, str_key):
            setattr(args, str_key, str(cfg.options[str_key]) or None)
    if (
        "fulldmd_mode" in cfg.options
        and "fulldmd_mode" not in explicit_dests
        and not ("generate_nix" in explicit_dests and str(cfg.options["fulldmd_mode"]) == "none")
    ):
        args.fulldmd_mode = str(cfg.options["fulldmd_mode"])
    if "cabinet_profile" in cfg.options and "profile" not in explicit_dests:
        args.profile = normalize_cabinet_profile(str(cfg.options["cabinet_profile"]))
    if (
        "title_sort_style" in cfg.options
        and "title_sort_style" not in explicit_dests
        and hasattr(args, "title_sort_style")
    ):
        args.title_sort_style = _normalize_title_sort_style(str(cfg.options["title_sort_style"]))
    if (
        "library_sort_tables" in cfg.options
        and "library_sort_tables" not in explicit_dests
        and hasattr(args, "library_sort_tables")
    ):
        args.library_sort_tables = bool(cfg.options["library_sort_tables"])
    if (
        "save_vni_key" in cfg.options
        and "save_vni_key" not in explicit_dests
        and hasattr(args, "save_vni_key")
    ):
        args.save_vni_key = bool(cfg.options["save_vni_key"])
    args._config_overrides = cfg


def print_discovery_summary(discovered: dict[str, DiscoveredPath]) -> None:
    print("\nDetected cabinet layout:")
    for idx, (key, label, _kind) in enumerate(PATH_CONFIG_KEYS, start=1):
        item = discovered.get(key)
        if item is not None and item.path is not None:
            detail = f"  [{item.summary}]" if item.summary else ""
            print(f"  {idx:2d}. [OK] {label:<24} {item.path}  ({item.source}){detail}")
        else:
            print(f"  {idx:2d}. [--] {label:<24} (not found)")
