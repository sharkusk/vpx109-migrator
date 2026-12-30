"""Cabinet indexing, table analysis, transfer planning, share policy, and media-only syncing."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .cfb import build_compound_file, read_vpreg_storages
from .diagnostics import (
    DofCheckResult,
    VpmRegistryOverride,
    Vpx109IniCheckResult,
    _is_backup_source,
    discover_windows_registry,
    find_vpx109_ini,
    inspect_dof_config,
    inspect_vpx109_ini,
    load_vpinmame_rom_registry,
    read_ini_values,
)
from .discovery import load_aliases, select_prefix_rom_zip
from .displays import (
    B2S_OVERLAY_SIDECAR_SUFFIX,
    DisplayMonitor,
    DEFAULT_NODMD_IMG_STEM,
    NIX_IMAGE_EXT,
    DmdDeviceOverride,
    INI_DELETE_KEY,
    ScoreViewMigrationPlan,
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
    is_b2spro_enabled_in_ini,
    is_b2spro_path,
    keep_displays_media_folders,
    load_b2s_hide_dmd_roms,
    load_b2s_settings,
    load_dmddevice_overrides,
    load_pinup_monitors,
    load_pinup_topper_on_scoreview,
    load_screenres_summary,
    load_vpx109_display_origins,
    merge_ini_section,
    parse_dmd_origin,
    render_vpmu_nix_layout,
    resolve_cabinet_monitors,
    resolve_default_dmd_cutout,
    resolve_nixie_layout_folder,
)
from .scoreview import (
    B2S_BACKGLASS_INI_SETTINGS,
    B2S_SCOREVIEW_INI_SETTINGS,
    NIXIE_SCOREVIEW_INI_SETTINGS,
    PLAIN_SCOREVIEW_INI_CLEANUP,
    PUP_BACKGLASS_INI_CLEANUP,
    PUP_SCOREVIEW_INI_SETTINGS,
    ini_needs_b2s_backglass_fix,
    ini_needs_b2s_scoreview_fix,
    ini_needs_nixie_scoreview_fix,
    ini_needs_pup_scoreview_fix,
    is_custom_scoreview_nix,
    is_fullframe_b2s_dmd_image,
    is_native_pupdmd_script,
    plan_scoreview_setup,
    resolve_cutout_with_override,
    resolve_display_policy,
)
from .models import (
    AUDIO_EXT,
    B2SPRO_DISPLAYS_SUFFIX,
    ConfigOverrides,
    DEFAULT_POPPER_MEDIA,
    DEFAULT_PUPVIDEOS,
    DEFAULT_SOURCE_ALTCOLOR,
    DEFAULT_SOURCE_ALTSOUND,
    DEFAULT_SOURCE_CFG,
    DEFAULT_SOURCE_MUSIC,
    DEFAULT_SOURCE_NVRAM,
    DEFAULT_SOURCE_POV,
    DEFAULT_SOURCE_ROMS,
    DEFAULT_SOURCE_SAMPLES,
    DEFAULT_SOURCE_SCRIPTS,
    DEFAULT_SOURCE_TABLES,
    DEFAULT_SOURCE_USER,
    DEFAULT_SOURCE_VPINMAME,
    DEFAULT_SOURCE_VPMALIAS,
    DEFAULT_SOURCE_VPX,
    DirCache,
    GENERIC_DMD_NAMES,
    MEDIA_TYPES,
    MUTABLE_KINDS,
    NIX_IMAGE_EXT,
    NIX_VIDEO_EXT,
    SCOREVIEW_BROWSING_FOLDERS,
    SERUM_EXT,
    SIDECAR_SUFFIXES,
    SKIP_COLOR_EXT,
    ScriptInfo,
    TablePlan,
    Transfer,
    USER_DENY,
    VNI_EXT,
    choose_child,
    check_plan_path_lengths,
    eprint,
    existing_dir,
    format_path_length_warning,
    ignore_keys,
    ignored_table,
    is_directb2s_file,
    media_folder_label,
    normalize_cabinet_profile,
    parse_parked_b2s,
    parse_rect_4,
    read_text,
    resolve_under,
    safe_parts,
    source_key,
    stem_index,
    zip_index,
)
from .pac_bridge import find_pac_converter, resolve_pac_key
from .popper import (
    PopperRecord,
    build_table_info,
    load_popper_emulator,
    merge_table_info,
    popper_db_path,
)
from .pup import (
    FULLDMD_PUP_MARKER,
    PupScreensInfo,
    _PUP_PLACEHOLDER_FILES,
    _dir_has_real_files,
    inspect_pup_screens,
    normalize_fulldmd_mode,
    patch_pup_pack_for_scoreview,
    render_fulldmd_pup_files,
    render_pup_displays_json,
)
from .script_parser import (
    extract_script,
    find_vpxtool,
    merge_included_scripts,
    parse_script,
    select_script_rom,
    table_has_dmd,
)

def load_pinmame_clones(vpinmame_dir: Path) -> dict[str, str]:
    """Query ``PinMAME -listclones`` on Windows for exact clone -> parent ROM pairs."""

    if sys.platform != "win32" or not vpinmame_dir.is_dir():
        return {}
    exe = None
    for candidate in ("PinMAME64.exe", "PinMAME.exe"):
        path = vpinmame_dir / candidate
        if path.is_file():
            exe = str(path)
            break
    if exe is None:
        return {}
    try:
        completed = subprocess.run(
            [exe, "-listclones"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    clones: dict[str, str] = {}
    for line in (completed.stdout or "").splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[0].casefold() != "name":
            clones[parts[0].casefold()] = parts[1].casefold()
    return clones


def load_gamelist_families(vpinmame_dir: Path) -> dict[str, tuple[str, bool]]:
    """Parse ``VPinMAME/gamelist.txt`` into ``{rom_key: (family_key, is_prototype)}``."""

    gamelist = vpinmame_dir / "gamelist.txt"
    if not gamelist.is_file():
        return {}
    families: dict[str, tuple[str, bool]] = {}
    row_re = re.compile(r"^\|\s*([^|]+?)\s*\|[^|]*\|[^|]*\|[^|]*\|[^|]*\|\s*([A-Za-z0-9_.-]+)\s*\|")
    for line in read_text(gamelist).splitlines():
        match = row_re.match(line)
        if not match:
            continue
        desc = match.group(1).strip()
        rom = match.group(2).strip().casefold()
        if rom == "romset":
            continue
        family = desc.split("(", 1)[0].strip().casefold()
        if not family:
            continue
        is_proto = "prototype" in desc.casefold() or bool(re.search(r"\bP-?\d+\b", desc))
        families[rom] = (family, is_proto)
    return families


def _zip_member_count(path: Path, cache: dict[str, int]) -> int:
    key = source_key(path)
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        with zipfile.ZipFile(path) as archive:
            count = len(archive.namelist())
    except (OSError, zipfile.BadZipFile):
        count = 0
    cache[key] = count
    return count


def split_set_parents(
    rom_zip: Path,
    zips: dict[str, Path],
    clone_parents: dict[str, str] | None = None,
    gamelist_families: dict[str, tuple[str, bool]] | None = None,
    member_counts: dict[str, int] | None = None,
) -> list[tuple[Path, str]]:
    """Parent zips a split PinMAME set still needs.

    Resolution order:
    1. Authoritative ``PinMAME -listclones`` map (when available on Windows).
    2. ``VPinMAME/gamelist.txt`` game-family matching using zip member count & size,
       excluding prototype ROMs (catches non-prefix parents like ``tz_94h -> tz_92``
       and small Gottlieb parents like ``blkhole7 -> blckhole``).
    3. Prefix + size heuristic fallback when neither metadata source knows the ROM.
    """

    key = rom_zip.stem.casefold()
    counts = member_counts if member_counts is not None else {}

    # 1. Exact PinMAME -listclones lookup
    if clone_parents and key in clone_parents:
        parent_key = clone_parents[key]
        parent_path = zips.get(parent_key)
        if parent_path is not None and source_key(parent_path) != source_key(rom_zip):
            return [(parent_path, "split-set parent (PinMAME)")]
        return []

    # 2. VPinMAME/gamelist.txt family lookup
    if gamelist_families and key in gamelist_families:
        family, _is_proto = gamelist_families[key]
        rom_size = rom_zip.stat().st_size
        rom_members = _zip_member_count(rom_zip, counts)
        candidates: list[tuple[int, int, Path]] = []
        for other_key, (other_family, other_proto) in gamelist_families.items():
            if other_key == key or other_family != family or other_proto:
                continue
            other_path = zips.get(other_key)
            if other_path is None:
                continue
            other_members = _zip_member_count(other_path, counts)
            other_size = other_path.stat().st_size
            if (other_members > rom_members and other_size > rom_size) or (
                rom_size < 2_000_000 and other_size > rom_size * 2
            ):
                candidates.append((other_members, other_size, other_path))
        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
            best_path = candidates[0][2]
            return [(best_path, "split-set parent (gamelist family)")]
        return []

    # 3. Prefix + size heuristic fallback
    current_size = rom_zip.stat().st_size
    parents: list[tuple[Path, str]] = []
    seen: set[str] = set()
    prefixes: list[Path] = []
    for length in range(len(key) - 1, 2, -1):
        candidate = key[:length]
        path = zips.get(candidate)
        if path is not None and candidate not in seen:
            seen.add(candidate)
            prefixes.append(path)
    for parent in prefixes:
        parent_size = parent.stat().st_size
        if current_size < 2_000_000 and parent_size > current_size * 2:
            parents.append(
                (parent, "split-set parent (zip under 2 MB and parent more than twice as large)")
            )
            current_size = parent_size
            if parent_size >= 2_000_000:
                break
    return parents


def resolve_rom(
    script_rom: str,
    aliases: dict[str, str],
    zips: dict[str, Path],
    nvram: dict[str, Path] | None = None,
    gamelist_families: dict[str, tuple[str, bool]] | None = None,
) -> tuple[Path | None, list[str]]:
    """Find the zip for a script ROM, following VPMAlias and PinMAME ``<rom>_*`` prefix lookup.

    The returned chain is the alias steps from the script name to the zip name.
    It is empty when the script name has its own zip or resolves via PinMAME's
    native ``<short_name>_*`` revision lookup (e.g. ``poto`` -> ``poto_a32``).
    """

    seen: set[str] = set()
    current = script_rom
    chain: list[str] = []
    # PinMAME always resolves aliases BEFORE driver/ROM lookup (CheckGameAlias in libpinmame.cpp).
    while current.casefold() not in seen:
        seen.add(current.casefold())
        target = aliases.get(current.casefold())
        if target and target.casefold() not in seen:
            chain.append(target)
            current = target
            continue
        break

    owned = zips.get(current.casefold())
    if owned is not None:
        return owned, chain

    # If the aliased target zip isn't present (e.g. older pre-rename kpv106.zip without kpb105.zip),
    # fall back to the original script ROM zip so _attach_rom can stage it under the target name.
    if chain:
        pre_rename = zips.get(script_rom.casefold())
        if pre_rename is not None:
            return pre_rename, chain

    # PinMAME native underscore-prefix fallback (e.g. `poto` -> `poto_a32`, `simp` -> `simp_a27`).
    prefix_match = select_prefix_rom_zip(
        current, zips, nvram=nvram, gamelist_families=gamelist_families
    )
    if prefix_match is not None:
        return prefix_match, chain
    return None, chain


def dmd_directories(tables_dir: Path, cache: DirCache) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for name, path in cache.list(tables_dir).items():
        if not path.is_dir():
            continue
        if name in GENERIC_DMD_NAMES:
            continue
        if name.endswith("dmd"):
            found[name] = path
    return found


# Folders that belong to the VPX/VPinMAME install itself and must never be treated as a
# table's resource folder (case-folded).
RESERVED_TABLE_SUBDIRS = frozenset(
    {
        "music", "user", "scripts", "pov", "vpinmame", "pinmame", "roms", "nvram", "cfg",
        "altsound", "altcolor", "samples", "pupvideos", "medias", "tables", "cache",
        "backup", "backups", "docs", "plugins", "assets", "serum", "vni", "b2sserver",
        "directoutput", "pinupsystem", "__macosx", "$recycle.bin", "system volume information",
    }
)

_IGNORED_SIDECAR_FILES = frozenset({"thumbs.db", ".ds_store", "desktop.ini"})


def _dir_is_music_only(path: Path) -> bool:
    """True when ``path`` contains at least one file and every non-junk file is in ``AUDIO_EXT``."""

    def _on_error(err: OSError) -> None:
        raise err

    has_audio = False
    try:
        for _root, _dirs, files in os.walk(path, onerror=_on_error):
            for fn in files:
                if fn.casefold() in _IGNORED_SIDECAR_FILES:
                    continue
                if Path(fn).suffix.casefold() not in AUDIO_EXT:
                    return False
                has_audio = True
    except OSError:
        return False
    return has_audio


def _dir_has_vpx(path: Path) -> bool:
    """True when ``path`` directly contains a ``.vpx`` (i.e. it is a table folder, not a sidecar)."""

    try:
        with os.scandir(path) as entries:
            return any(
                entry.is_file(follow_symlinks=False) and entry.name.casefold().endswith(".vpx")
                for entry in entries
            )
    except OSError:
        return False


def _sidecar_scan_dirs(vpx_parents: Sequence[Path]) -> list[Path]:
    dirs: list[Path] = []
    seen: set[str] = set()
    for directory in vpx_parents:
        key = source_key(directory)
        if key in seen or not directory.is_dir():
            continue
        seen.add(key)
        dirs.append(directory)
    return dirs


def find_sibling_sidecars(
    plan: "TablePlan", cabinet: "Cabinet", info: "ScriptInfo"
) -> dict[str, Path]:
    """Resource folders sitting flat next to a ``.vpx`` that belong to this table.

    A folder is claimed when it is named after the table (``<stem>``, ``<stem>.UltraDMD``,
    ``<stem>.Flex``, ``<stem>_*``) or when its name appears as a quoted path in the script
    (e.g. ``"TheATeam"``, ``".\\\\TheATeam.UltraDMD"``). Table folders, install folders,
    music-only folders (handled by the music migrator) and the generic ``UltraDMD``/``FlexDMD``
    folders are never claimed.
    """

    stem_cf = plan.stem.casefold()
    quoted: set[str] = set()
    for literal in info.quoted:
        last = literal.replace("\\", "/").rstrip("/").split("/")[-1].strip().casefold()
        if last:
            quoted.add(last)
    found: dict[str, Path] = {}
    for directory in _sidecar_scan_dirs([plan.vpx.parent, cabinet.tables]):
        for name, path in cabinet.cache.list(directory).items():
            if not path.is_dir() or name in GENERIC_DMD_NAMES or name in RESERVED_TABLE_SUBDIRS:
                continue
            by_stem = name == stem_cf or (
                name.startswith(stem_cf) and name[len(stem_cf) : len(stem_cf) + 1] in {".", "_"}
            )
            if not (by_stem or name in quoted):
                continue
            if _dir_has_vpx(path) or _dir_is_music_only(path):
                continue
            found[source_key(path)] = path
    return found


def find_orphan_sidecar_dirs(plans: Sequence["TablePlan"], cabinet: "Cabinet") -> list[str]:
    """Folders next to the scanned ``.vpx`` files that no table claimed (for review)."""

    claimed = {
        source_key(tr.source)
        for plan in plans
        for tr in plan.transfers
        if tr.kind in {"dmd", "sidecar"} and tr.source is not None
    }
    scan_dirs = _sidecar_scan_dirs([plan.vpx.parent for plan in plans] + [cabinet.tables])
    stop_keys = {source_key(d) for d in scan_dirs}
    music_claimed_keys: set[str] = set()
    music_claimed_names: set[str] = set()
    for plan in plans:
        music_root = plan.dest_dir / "music"
        for tr in plan.transfers:
            if tr.kind != "music":
                continue
            if tr.source is not None:
                cur = tr.source.parent
                for _ in range(4):
                    ckey = source_key(cur)
                    if ckey in stop_keys or cur == cur.parent:
                        break
                    music_claimed_keys.add(ckey)
                    cur = cur.parent
            try:
                rel = tr.dest.relative_to(music_root)
            except ValueError:
                continue
            if len(rel.parts) >= 2:
                music_claimed_names.add(rel.parts[0].casefold())

    orphans: dict[str, str] = {}
    for directory in scan_dirs:
        for name, path in cabinet.cache.list(directory).items():
            if not path.is_dir() or name in GENERIC_DMD_NAMES or name in RESERVED_TABLE_SUBDIRS:
                continue
            pkey = source_key(path)
            if pkey in claimed or _dir_has_vpx(path):
                continue
            if _dir_is_music_only(path) and (
                pkey in music_claimed_keys or name in music_claimed_names
            ):
                continue
            orphans[pkey] = path.name
    return sorted(orphans.values(), key=str.casefold)


def format_orphan_sidecars_html(orphans: Sequence[str], limit: int = 60) -> str | None:
    if not orphans:
        return None
    shown = ", ".join(f"<code>{html.escape(n)}</code>" for n in orphans[:limit])
    more = f" and {len(orphans) - limit} more" if len(orphans) > limit else ""
    return (
        f"<strong>Review {len(orphans)} unclaimed folder(s) next to your 10.8 <code>.vpx</code> files:</strong> "
        "no table's name or script referenced these (UltraDMD/FlexDMD/resource folders?), so they were "
        f"not migrated. Copy any you need into the matching table folder by hand: {shown}{more}."
    )


def lookup_named_dir(index: dict[str, Path], *names: str) -> Path | None:
    for name in names:
        if not name:
            continue
        found = index.get(name.casefold())
        if found is not None:
            return found
    return None


def analyze_table(
    vpx: Path,
    cabinet: "Cabinet",
    popper_games: dict[str, PopperRecord],
) -> TablePlan:
    plan = TablePlan(stem=vpx.stem, vpx=vpx, dest_dir=cabinet.dest / vpx.stem)
    text, how = extract_script(vpx, cabinet.vpxtool, cabinet.prefer_vpxtool)
    if text is None:
        plan.warnings.append(how)
    else:
        plan.rom_source = how

    info = parse_script(text or "")
    text, included, missing_includes = merge_included_scripts(text or "", info, cabinet.scripts)
    for filename in missing_includes:
        plan.missing.append(f"external script {filename}")

    rel_key = ""
    try:
        rel_key = str(vpx.relative_to(cabinet.tables)).replace("/", "\\").casefold()
    except ValueError:
        pass
    popper = popper_games.get(rel_key) or popper_games.get(vpx.name.casefold())
    plan.used_popper = popper is not None
    popper_rom = popper.rom if popper and popper.rom else None

    sel_rom, sel_source, sel_extras, sel_warn = select_script_rom(info, preferred_rom=popper_rom)
    if sel_rom:
        plan.rom = sel_rom
        plan.rom_source = sel_source if sel_source == "script .GameName" else (plan.rom_source or sel_source)
        if sel_warn:
            plan.warnings.append(sel_warn)
        info.alternate_roms.extend(sel_extras)

    if plan.rom is None and popper_rom:
        plan.rom = popper_rom
        plan.rom_source = "popper database"
        plan.warnings.append("ROM taken from Popper because the script did not name one")
    elif plan.rom and popper_rom and plan.rom.casefold() != popper_rom.casefold():
        plan.warnings.append(
            f"script ROM {plan.rom} differs from Popper ROM {popper_rom}; using the script"
        )

    if info.uses_vpinspa:
        plan.warnings.append(
            "script uses legacy VPinSPA.Controller (not supported by VPX 10.9's built-in PinMAME plugin)"
        )

    rom_override = cabinet.rom_overrides.get(plan.stem.casefold())
    if rom_override:
        if plan.rom and plan.rom.casefold() != rom_override.casefold():
            info.alternate_roms.append(plan.rom)
        plan.rom = rom_override
        plan.rom_source = "config override"

    pup_override = cabinet.pup_overrides.get(plan.stem.casefold())
    if pup_override:
        plan.pup_pack = pup_override
        plan.pup_explicit = True
    elif info.pup_packs:
        plan.pup_pack = info.pup_packs[-1]
        plan.pup_explicit = True
    elif plan.rom:
        plan.pup_pack = plan.rom

    _table_file_transfers(plan, cabinet, info, included, text or "", popper)
    lp_cnt, lp_max, lp_rel = check_plan_path_lengths(
        plan,
        dir_walk_cache=cabinet.dir_walk_cache,
        dir_walk_lock=cabinet.dir_walk_lock,
    )
    if lp_cnt > 0:
        plan.warnings.append(format_path_length_warning(lp_cnt, lp_max, lp_rel))
    return plan


def _add(
    plan: TablePlan,
    action: str,
    source: Path | None,
    dest: Path,
    kind: str,
    note: str = "",
    payload: bytes | None = None,
) -> bool:
    dest_key = str(dest).casefold()
    for existing in plan.transfers:
        if str(existing.dest).casefold() == dest_key:
            # Windows and the cabinet disk are case-insensitive. Two script
            # spellings of one music file must not be copied twice.
            return False
    if source is not None:
        plan.source_keys.add(source_key(source))
    plan.transfers.append(Transfer(action, source, dest, kind, note, payload=payload))
    return True


def _existing_dest_vpx_files(dest_dir: Path) -> list[Path]:
    """Return sorted ``.vpx`` files directly inside ``dest_dir`` (empty list if missing)."""

    if not dest_dir.is_dir():
        return []
    try:
        return sorted(
            (
                p
                for p in dest_dir.iterdir()
                if p.is_file() and p.suffix.casefold() == ".vpx"
            ),
            key=lambda p: p.name.casefold(),
        )
    except OSError:
        return []


def _dir_has_suffix(dest_dir: Path, suffix: str) -> bool:
    """Return True when ``dest_dir`` directly contains at least one file with ``suffix``."""

    if not dest_dir.is_dir():
        return False
    suf_cf = suffix.casefold()
    try:
        return any(p.is_file() and p.suffix.casefold() == suf_cf for p in dest_dir.iterdir())
    except OSError:
        return False


def _dest_has_subdir_files(dest_dir: Path, rel_subdir: str) -> bool:
    """Return True when ``dest_dir / rel_subdir`` exists and contains any non-hidden file."""

    sub = dest_dir / rel_subdir
    if not sub.is_dir():
        return False
    try:
        for p in sub.rglob("*"):
            if p.is_file() and not p.name.startswith("."):
                return True
    except OSError:
        return False
    return False


def _dest_has_colorization(dest_dir: Path) -> bool:
    """Return True when ``dest_dir`` already contains VPX 10.9 VNI or Serum color files."""

    color_exts = SERUM_EXT | VNI_EXT | {".fsq"}
    for subname in ("vni", "serum"):
        sub = dest_dir / subname
        if not sub.is_dir():
            continue
        try:
            for p in sub.rglob("*"):
                if p.is_file() and p.suffix.casefold() in color_exts:
                    return True
        except OSError:
            continue
    return False


def _table_file_transfers(
    plan: TablePlan,
    cabinet: "Cabinet",
    info: ScriptInfo,
    included: list[str],
    script_text: str,
    popper: PopperRecord | None,
) -> list[Transfer]:
    """Record the files this table needs. MOVE/LINK vs COPY is decided after the scan."""

    dest = plan.dest_dir
    existing_dest_vpx = _existing_dest_vpx_files(dest)
    already_migrated_dest = bool(existing_dest_vpx)
    vpx_in_dest = plan.vpx.name.casefold() in {p.name.casefold() for p in existing_dest_vpx}
    upgraded_in_109 = already_migrated_dest and not vpx_in_dest
    dest_has_info = already_migrated_dest and _dir_has_suffix(dest, ".info")
    dest_has_ini = already_migrated_dest and _dir_has_suffix(dest, ".ini")
    dest_has_b2s = already_migrated_dest and (
        _dir_has_suffix(dest, ".b2spro") or _dir_has_suffix(dest, ".directb2s")
    )
    protect_109_display = already_migrated_dest and (upgraded_in_109 or not cabinet.force_dmd_ini)
    protect_109_ini = dest_has_ini and (upgraded_in_109 or not cabinet.force_dmd_ini)

    if upgraded_in_109:
        plan.warnings.append(
            f"Already migrated and upgraded in 10.9 ({existing_dest_vpx[0].name}); keeping 10.9 .vpx and customizations"
        )
    else:
        _add(plan, "COPY", plan.vpx, dest / plan.vpx.name, "vpx")

    b2spro_displays_name_cf = f"{plan.stem}{B2SPRO_DISPLAYS_SUFFIX}".casefold()
    for name, path in cabinet.cache.list(plan.vpx.parent).items():
        if not path.is_file():
            continue
        if name == b2spro_displays_name_cf:
            if upgraded_in_109 and dest_has_b2s:
                continue
            dest_displays = dest / path.name
            if already_migrated_dest and (
                dest_displays.is_file()
                or _find_child_ci(dest, path.name, want_dir=False) is not None
            ):
                continue
            _add(plan, "COPY", path, dest_displays, "b2spro_displays")
            continue
        if Path(name).stem.casefold() != plan.stem.casefold():
            continue
        suf_cf = path.suffix.casefold()
        if suf_cf not in SIDECAR_SUFFIXES:
            continue
        if suf_cf == ".info" and dest_has_info:
            continue
        if suf_cf == ".ini" and protect_109_ini:
            continue
        if suf_cf in {".directb2s", ".b2spro"} and upgraded_in_109 and dest_has_b2s:
            continue
        if suf_cf == ".vbs" and path.stem.casefold() == plan.stem.casefold():
            _add(plan, "COPY", path, dest / path.name, "sidecar-vbs")
            continue
        if suf_cf == ".vbs":
            continue
        _add(plan, "COPY", path, dest / path.name, suf_cf.lstrip(".") or "sidecar")

    # Parked backglasses (renamed so a PuP-Pack could run, e.g. .directb2s.bak, .BG, .directb2s.disabled).
    parked_hits = [] if (upgraded_in_109 and dest_has_b2s) else _find_parked_backglasses(plan, cabinet)
    for parked, suffix_label in parked_hits:
        has_b2s = any(item.kind in {"directb2s", "b2spro"} for item in plan.transfers)
        if has_b2s:
            _add(plan, "COPY", parked, dest / parked.name, "directb2s-parked")
            plan.warnings.append(
                f"found both backglass and parked backglass {parked.name}; kept both"
            )
        else:
            _add(
                plan,
                "COPY",
                parked,
                dest / f"{plan.stem}.directb2s",
                "directb2s",
                f"restored from {suffix_label}",
            )
            plan.warnings.append(
                f"parked backglass {parked.name} was restored as {plan.stem}.directb2s"
            )

    if not any(item.kind in {"directb2s", "b2spro"} for item in plan.transfers) and not (upgraded_in_109 and dest_has_b2s):
        plan.missing.append("directb2s")

    pov = cabinet.povs.get(plan.stem.casefold())
    if pov is not None:
        _add(plan, "COPY", pov, dest / f"{plan.stem}.pov", "pov")

    if plan.rom:
        _plan_rom(
            plan,
            cabinet,
            info.alternate_roms,
            uses_vpinmame=info.uses_vpinmame,
            uses_vpinspa=info.uses_vpinspa,
            already_migrated_dest=already_migrated_dest,
            upgraded_in_109=upgraded_in_109,
        )
        _plan_color_and_sound(plan, cabinet, already_migrated_dest=already_migrated_dest)
        _plan_pup(plan, cabinet, already_migrated_dest=already_migrated_dest)
    elif plan.pup_explicit and plan.pup_pack:
        _plan_pup(plan, cabinet, already_migrated_dest=already_migrated_dest)
    _plan_cleanup_empty_pup(plan)

    # Gottlieb System 80/80A tables rely on VPinMAME's s3250u3 sample zip when present.
    if any(inc.casefold() in {"sys80.vbs", "sys80a.vbs"} for inc in info.includes):
        sample = cabinet.samples.get("s3250u3")
        if sample is not None:
            _add(plan, "COPY", sample, dest / "pinmame" / "samples" / sample.name, "sample")

    b2s_rom_override: dict[str, str] | None = None
    if cabinet.b2s_settings:
        for candidate in (plan.rom, plan.base_rom):
            if candidate and candidate.casefold() in cabinet.b2s_settings:
                b2s_rom_override = cabinet.b2s_settings[candidate.casefold()]
                break

    is_desktop = normalize_cabinet_profile(cabinet.cabinet_profile) == "desktop"
    effective_fulldmd = (
        "none"
        if is_desktop
        else normalize_fulldmd_mode(
            cabinet.fulldmd_mode if cabinet.fulldmd_mode != "none" else None,
            generate_nix=cabinet.generate_nix,
        )
    )
    has_fulldmd = effective_fulldmd in {"nix", "pup-video"}

    b2s_tr = next(
        (tr for tr in plan.transfers if tr.kind == "b2spro" and tr.source is not None),
        None,
    ) or next(
        (tr for tr in plan.transfers if tr.kind == "directb2s" and tr.source is not None),
        None,
    )
    b2s_is_parked = bool(b2s_tr is not None and (b2s_tr.note or "").startswith("restored from"))
    b2s_dmd_hidden = bool(
        cabinet.b2s_hide_dmd_roms
        and any(c and c.casefold() in cabinet.b2s_hide_dmd_roms for c in (plan.rom, plan.base_rom))
    )
    b2s_insp = (
        directb2s_inspect(b2s_tr.source)
        if ((not is_desktop) and b2s_tr is not None and b2s_tr.source is not None)
        else None
    )
    has_colorization = any(
        tr.kind in {"serum", "vni", "pac_convert"}
        and tr.dest.suffix.casefold() in (SERUM_EXT | VNI_EXT | {".fsq"})
        for tr in plan.transfers
    ) or (dest.is_dir() and bool(detect_table_colorization(dest)))
    b2s_duplicate_bg_dmd = bool(b2s_insp is not None and b2s_insp.is_duplicate_bg_dmd)
    b2s_has_bg_only_scores = bool(b2s_insp is not None and b2s_insp.has_backglass_only_scores)
    if (
        (not is_desktop)
        and (cabinet.migrate_dmd_positions or has_fulldmd)
        and b2s_insp is not None
        and not b2s_dmd_hidden
        and not b2s_duplicate_bg_dmd
    ):
        b2s_has_3rd_dmd = bool(
            b2s_insp.has_dmd_image or b2s_insp.has_dmd_elements or b2s_insp.has_dmd_scores or b2s_insp.has_sv_overlay
        )
        b2s_self_contained_dmd = bool(b2s_insp.has_dmd_scores or b2s_insp.has_sv_overlay)
    else:
        b2s_has_3rd_dmd, b2s_self_contained_dmd = False, False
    b2s_dmd_img_size: tuple[int, int] | None = None
    if b2s_has_3rd_dmd and b2s_tr is not None and b2s_tr.source is not None:
        b2s_dmd_img_size = directb2s_dmd_image_size(b2s_tr.source)
    if (
        has_colorization
        and b2s_insp is not None
        and b2s_insp.has_dmd_scores
        and not b2s_insp.has_sv_overlay
        and is_fullframe_b2s_dmd_image(b2s_dmd_img_size)
    ):
        # Colorized segmented ROM (Serum/VNI) on a full-frame 3-screen B2S speaker panel:
        # default to B2S + ScoreView <DMD> overlay so the colorized DMD renders on the 3rd screen.
        b2s_self_contained_dmd = False

    def _find_dmd_bg_media() -> tuple[Path | None, Path | None, str | None]:
        """Return ``(static_img_src, video_src, existing_dest_rel)`` for the in-game ScoreView background.

        Uses Popper's ``Emulators.KeepDisplays`` / ``Games.GKeepDisplays`` (e.g. screen ``5`` -> ``Menu``)
        so browsing-only ``DMD`` attract/high-score videos are not mistaken for in-game backgrounds.
        """

        keep_folders = keep_displays_media_folders(
            popper.keep_displays if popper else "", cabinet.keep_displays
        )
        if keep_folders == []:
            return None, None, None  # Popper explicitly hides background (GKeepDisplays=NONE)
        if keep_folders is not None:
            folder_order = [f for f in keep_folders if f.casefold() != "dmd"]
        else:
            folder_order = ["fulldmd", "menu"]
        if not folder_order:
            return None, None, None
        media_index = cabinet.nix_media or cabinet.media

        stem_keys = [plan.stem.casefold()]
        if popper and popper.game_name and popper.game_name.casefold() not in stem_keys:
            stem_keys.append(popper.game_name.casefold())
        static_src: Path | None = None
        video_src: Path | None = None
        for folder_key in folder_order:
            files = media_index.get(folder_key)
            if not files:
                continue
            matches: list[Path] = []
            for skey in stem_keys:
                matches = files.get(skey, [])
                if matches:
                    break
            for path in matches:
                suf = path.suffix.casefold()
                if suf in NIX_IMAGE_EXT and static_src is None:
                    static_src = path
                elif suf in NIX_VIDEO_EXT and video_src is None:
                    video_src = path
            if static_src is not None or video_src is not None:
                break
        existing_rel: str | None = None
        medias_dir = dest / "medias"
        allowed_prefixes = tuple(
            f"({MEDIA_TYPES.get(fk, fk).casefold()})" for fk in folder_order
        ) + ("(nixie)",)
        if static_src is None and medias_dir.is_dir():
            try:
                for entry in sorted(medias_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if not entry.is_file():
                        continue
                    low = entry.name.casefold()
                    suf = entry.suffix.casefold()
                    if suf in NIX_IMAGE_EXT and low.startswith(allowed_prefixes):
                        existing_rel = f"./medias/{entry.name}"
                        break
                    if video_src is None and suf in NIX_VIDEO_EXT and low.startswith(allowed_prefixes):
                        video_src = entry
            except OSError:
                pass
        return static_src, video_src, existing_rel

    def _apply_table_ini_section(
        section_name: str,
        section_settings: dict[str, str],
        desc: str,
        header_comment: str,
        origin_label: str,
        *,
        ini_filename: str | None = None,
        force_update: bool = False,
    ) -> None:
        if protect_109_ini:
            return
        target_name = ini_filename or f"{plan.stem}.ini"
        ini_dest = dest / target_name
        existing_idx = next(
            (
                idx
                for idx, tr in enumerate(plan.transfers)
                if tr.kind == "ini" and tr.dest == ini_dest
            ),
            None,
        )
        # When merging a named table .ini variant, fall back to the legacy `<TableName>.ini` if present.
        # so Popper inherits all table POV/LUT overrides as well as the windowed ScoreView cutout.
        base_ini_tr = (
            plan.transfers[existing_idx]
            if existing_idx is not None
            else next(
                (tr for tr in plan.transfers if tr.kind == "ini" and tr.dest == dest / f"{plan.stem}.ini"),
                None,
            )
        )
        existing_text: str | None = None
        src_label = ""
        prior_merges: list[tuple[str, dict[str, str], str]] = []
        prior_was_update = False
        if base_ini_tr is not None:
            if existing_idx is not None:
                prior_merges = list(base_ini_tr.merge_sections)
                prior_was_update = base_ini_tr.action == "UPDATE"
            if base_ini_tr.payload is not None:
                try:
                    existing_text = base_ini_tr.payload.decode("utf-8", errors="replace")
                except Exception:
                    existing_text = None
            elif base_ini_tr.source is not None and base_ini_tr.source.is_file():
                try:
                    existing_text = read_text(base_ini_tr.source)
                    src_label = base_ini_tr.source.name
                except OSError:
                    existing_text = None
        needs_force_update = (
            ini_dest.is_file()
            and (
                prior_was_update
                or (
                    (cabinet.force_dmd_ini or force_update)
                    and not ini_section_matches(ini_dest, section_name, section_settings)
                )
            )
        )
        if needs_force_update:
            if existing_text is not None and prior_was_update:
                dest_text: str | None = existing_text
            else:
                try:
                    dest_text = read_text(ini_dest)
                except OSError:
                    dest_text = existing_text
                for prev_sec, prev_vals, prev_comment in prior_merges:
                    dest_text = merge_ini_section(
                        dest_text, prev_sec, prev_vals, header_comment=prev_comment
                    )
            merged_ini = merge_ini_section(
                dest_text,
                section_name,
                section_settings,
                header_comment=header_comment,
            )
            all_merges = [*prior_merges, (section_name, dict(section_settings), header_comment)]
            note_text = (
                f"{base_ini_tr.note}; update [{section_name}] ({desc})"
                if (base_ini_tr is not None and existing_idx is not None and base_ini_tr.note and prior_was_update)
                else f"update [{section_name}] in existing {target_name} ({desc})"
            )
            new_tr = Transfer(
                "UPDATE",
                None,
                ini_dest,
                "ini",
                note_text,
                payload=merged_ini.encode("utf-8"),
                merge_sections=all_merges,
            )
        else:
            merged_ini = merge_ini_section(
                existing_text,
                section_name,
                section_settings,
                header_comment=header_comment,
            )
            if base_ini_tr is not None and existing_idx is not None and base_ini_tr.payload is not None and base_ini_tr.note:
                note_text = f"{base_ini_tr.note}; + {origin_label} [{section_name}] ({desc})"
            elif src_label:
                note_text = f"merged {src_label} + {origin_label} [{section_name}] ({desc})"
            else:
                note_text = f"from {origin_label} [{section_name}] ({desc})"
            new_tr = Transfer(
                "CREATE",
                None,
                ini_dest,
                "ini",
                note_text,
                payload=merged_ini.encode("utf-8"),
                merge_sections=[*prior_merges, (section_name, dict(section_settings), header_comment)],
            )
        if existing_idx is not None:
            plan.transfers[existing_idx] = new_tr
        else:
            plan.transfers.append(new_tr)

    def _apply_scoreview_ini(
        sv_settings: dict[str, str],
        sv_desc: str,
        header_comment: str,
        origin_label: str,
        *,
        ini_filename: str | None = None,
        force_update: bool = False,
    ) -> None:
        _apply_table_ini_section(
            "ScoreView",
            sv_settings,
            sv_desc,
            header_comment,
            origin_label,
            ini_filename=ini_filename,
            force_update=force_update,
        )

    dmd_ini_handled = False
    matched_dmd_ov: DmdDeviceOverride | None = None
    matched_sv_plan: ScoreViewMigrationPlan | None = None
    if cabinet.dmddevice_overrides or cabinet.dmddevice_settings:
        matched_key: str | None = None
        for candidate in (plan.rom, plan.base_rom, plan.pup_pack, plan.stem):
            if not candidate:
                continue
            cand_cf = candidate.casefold()
            if cand_cf in cabinet.dmddevice_overrides or cand_cf in cabinet.dmddevice_settings:
                matched_key = cand_cf
                break
        if matched_key is not None:
            matched_dmd_ov = cabinet.dmddevice_overrides.get(matched_key)
            summary = matched_dmd_ov.summary if matched_dmd_ov is not None else cabinet.dmddevice_settings[matched_key]
            if (not is_desktop) and (cabinet.migrate_dmd_positions or has_fulldmd) and matched_dmd_ov is not None:
                matched_sv_plan = build_scoreview_override(
                    matched_dmd_ov,
                    global_override=cabinet.dmddevice_global_override,
                    monitors=cabinet.display_monitors,
                    default_dmd_monitor=cabinet.default_dmd_monitor,
                    dmd_origin=cabinet.dmd_origin,
                    display_ids_by_origin=cabinet.vpx109_display_ids,
                    b2s_has_dmd=b2s_has_3rd_dmd,
                )

    eff_pup_inspect_dir: Path | None = None
    if plan.pup_dir is not None:
        dest_pup_dir = dest / "pupvideos" / plan.pup_dir.name
        # If the user already migrated and customized 10.9's screens.pup (e.g. switched PuP-Pack Option .bat
        # in 10.9), inspect 10.9's copy so .ini priorities always match the screens.pup that VPX 10.9 will run.
        eff_pup_inspect_dir = dest_pup_dir if (dest_pup_dir / "screens.pup").is_file() else plan.pup_dir
    pup_screens: PupScreensInfo | None = (
        inspect_pup_screens(eff_pup_inspect_dir) if eff_pup_inspect_dir is not None else None
    )
    if pup_screens is not None and plan.pup_dir is not None and eff_pup_inspect_dir != plan.pup_dir:
        # Preserve whether the *source* community PuP-Pack authored its own displays.pup
        pup_screens.has_displays_pup = (plan.pup_dir / "displays.pup").is_file()
    if pup_screens is not None and pup_screens.custompos_issue:
        plan.warnings.append(
            f"{pup_screens.custompos_issue}; review in VPX 10.9 (or report upstream to vpinball)"
        )
    is_pupdmd_table = is_native_pupdmd_script(script_text, info.uses_vpinmame)
    b2s_bg_score_hides_dmd = bool(
        b2s_has_bg_only_scores and not info.uses_flex_or_ultradmd and not is_pupdmd_table and not has_colorization
    )
    dmd_is_disabled = bool((matched_dmd_ov and matched_dmd_ov.enabled is False) or b2s_bg_score_hides_dmd)
    has_dmd = table_has_dmd(
        info, script_text, rom=plan.rom, dmd_disabled=dmd_is_disabled, is_native_pupdmd=is_pupdmd_table
    )
    keep_folders = keep_displays_media_folders(
        popper.keep_displays if popper else "", cabinet.keep_displays
    )
    keep_displays_none = keep_folders == []
    table_static_img, table_video_bg, existing_nix_bg_rel = (
        (None, None, None) if is_desktop else _find_dmd_bg_media()
    )
    has_global_dmd_default = bool((not is_desktop) and cabinet.default_dmd_bg is not None)
    has_global_nodmd_default = bool((not is_desktop) and cabinet.default_nodmd_bg is not None)
    default_nodmd_img_dest: Path | None = None
    if has_global_nodmd_default and cabinet.nixie_layout_folder is not None and cabinet.default_nodmd_bg is not None:
        suf = cabinet.default_nodmd_bg.suffix.casefold()
        img_ext = suf if suf in NIX_IMAGE_EXT else ".png"
        default_nodmd_img_dest = cabinet.nixie_layout_folder / f"{DEFAULT_NODMD_IMG_STEM}{img_ext}"
    has_custom_sv_nix = bool(
        is_custom_scoreview_nix(plan.vpx.parent / f"{plan.stem}.nix")[0]
        or is_custom_scoreview_nix(dest / f"{plan.stem}.nix")[0]
    )
    is_vpmu = bool(
        info.uses_vpmu
        or (is_custom_scoreview_nix(plan.vpx.parent / f"{plan.stem}.nix")[1] == "VPMU")
        or (is_custom_scoreview_nix(dest / f"{plan.stem}.nix")[1] == "VPMU")
    )
    policy = resolve_display_policy(
        pup_screens=pup_screens,
        is_native_pupdmd=is_pupdmd_table,
        has_b2s=b2s_tr is not None,
        b2s_has_3rd_dmd=b2s_has_3rd_dmd,
        b2s_self_contained_dmd=b2s_self_contained_dmd,
        b2s_dmd_img_size=b2s_dmd_img_size,
        b2s_is_parked=b2s_is_parked,
        dmd_disabled=dmd_is_disabled,
        topper_on_scoreview=bool(cabinet.pinup_topper_custompos),
        ini_path=dest / f"{plan.stem}.ini",
        pup_off_fallback=bool((not is_desktop) and cabinet.pup_off_fallback),
        has_dmd=has_dmd,
        has_table_media=bool(table_static_img or table_video_bg or existing_nix_bg_rel),
        has_global_dmd_default=has_global_dmd_default,
        custom_nix_scoreview=has_custom_sv_nix,
        is_vpmu=is_vpmu,
    )

    use_pup_scoreview = (not is_desktop) and policy.use_pup_scoreview
    b2s_type_b_fullframe = (not is_desktop) and policy.b2s_type_b_fullframe
    use_b2s_scoreview = (not is_desktop) and policy.use_b2s_scoreview

    cw, ch, cut_x, cut_y, cut_w, cut_h = resolve_cutout_with_override(
        cabinet.default_dmd_cutout, matched_sv_plan
    )
    cutout_rect = (cut_x, cut_y, cut_w, cut_h)
    existing_nix_png = dest / "medias" / f"(Nixie) {plan.stem}.png"
    pup_video_planned = False
    nix_planned = False

    if is_vpmu and (not is_desktop):
        has_existing_nix = bool(
            any(tr.dest.suffix.casefold() == ".nix" for tr in plan.transfers)
            or _dir_has_suffix(dest, ".nix")
            or cabinet.cache.child(plan.vpx.parent, f"{plan.stem}.nix") is not None
        )
        if not has_existing_nix:
            _add(
                plan,
                "CREATE",
                None,
                dest / f"{plan.stem}.nix",
                "nix",
                "Universal multi-resolution VPMU ScoreView layout",
                payload=render_vpmu_nix_layout(table_stem=plan.stem).encode("utf-8"),
            )
            nix_planned = True
        dmd_ini_handled = True

    if not is_desktop and not protect_109_display and not is_vpmu:
        # Guard against overwriting an existing user-installed PuP-Pack under dest/pupvideos/<rom>
        eff_mode_for_sv = effective_fulldmd
        if eff_mode_for_sv == "pup-video" and plan.pup_dir is None and plan.rom:
            pup_gen_dir = dest / "pupvideos" / plan.rom
            if (
                pup_gen_dir.is_dir()
                and not (pup_gen_dir / FULLDMD_PUP_MARKER).is_file()
                and _dir_has_real_files(pup_gen_dir)
            ):
                eff_mode_for_sv = "nix"

        sv_res = plan_scoreview_setup(
            dest_dir=dest,
            stem=plan.stem,
            rom=plan.rom,
            effective_mode=eff_mode_for_sv,
            policy=policy,
            pup_off_fallback=bool(cabinet.pup_off_fallback),
            pup_screens=pup_screens,
            source_pup_dir=plan.pup_dir,
            dest_pup_dir=(dest / "pupvideos" / plan.pup_dir.name) if plan.pup_dir is not None else None,
            is_native_pupdmd=is_pupdmd_table,
            has_dmd=has_dmd,
            dmd_disabled=dmd_is_disabled,
            b2s_duplicate_bg_dmd=b2s_duplicate_bg_dmd,
            keep_displays_none=keep_displays_none,
            has_global_dmd_default=has_global_dmd_default,
            has_global_nodmd_default=has_global_nodmd_default,
            default_nodmd_image_path=default_nodmd_img_dest,
            dest_b2s=None if dest_has_b2s else (b2s_tr.dest if b2s_tr is not None else None),
            b2s_img_size=b2s_dmd_img_size,
            canvas=(cw, ch),
            cutout=cutout_rect,
            topper_custompos=cabinet.pinup_topper_custompos,
            table_static_img=table_static_img,
            table_video_bg=table_video_bg,
            existing_nix_bg_rel=existing_nix_bg_rel,
            existing_nix_png=existing_nix_png,
            planned_transfers=plan.transfers,
            ffmpeg_path=cabinet.ffmpeg_path,
            force_update=bool(cabinet.force_dmd_ini),
            skip_unchanged=False,
        )

        # Backglass priority INI
        if sv_res.backglass_ini:
            if policy.backglass_needs_b2s_priority and pup_screens is not None and b2s_tr is not None:
                _apply_table_ini_section(
                    "Backglass",
                    sv_res.backglass_ini,
                    "Priority.B2S=40 (PuP Screen 2 has no background; prioritize .directb2s)",
                    "Prioritize .directb2s over empty/popup-only PuP-Pack Backglass",
                    "B2S Backglass",
                    force_update=bool(cabinet.force_dmd_ini) or ini_needs_b2s_backglass_fix(dest / f"{plan.stem}.ini"),
                )
                if pup_screens.backglass_popup_child_count > 0:
                    plan.warnings.append(
                        f"detected PuP-Pack Backglass Screen 2 with no background "
                        f"({pup_screens.backglass_popup_child_count} ForcePop overlay screen(s)) alongside {b2s_tr.dest.name}: "
                        f"set [Backglass] Priority.B2S=40 in {plan.stem}.ini so VPX 10.9 renders the .directb2s backglass "
                        "instead of black (VPX 10.9.0 RC4 cannot composite PuP ForcePop clips over live B2S)"
                    )
                else:
                    plan.warnings.append(
                        f"detected PuP-Pack Backglass Screen 2 active/ForceBack with no media or triggers alongside {b2s_tr.dest.name}: "
                        f"set [Backglass] Priority.B2S=40 in {plan.stem}.ini so VPX 10.9 renders the .directb2s backglass instead of black"
                    )
            else:
                _apply_table_ini_section(
                    "Backglass",
                    sv_res.backglass_ini,
                    "clear stale [Backglass] Priority.B2S=40 (active Backglass PuP-Pack)",
                    "Restore Backglass PuP-Pack priority",
                    "PuP Backglass",
                    force_update=True,
                )

        # Never hardlink a .directb2s that we patch in the 10.9 destination (primary OR PuP-Off fallback);
        # .B2SPro files are never mutated (overlays go into .B2SPro.displays.xml), so they stay link-safe.
        if (
            sv_res.used_b2s_overlay
            or any(tr.kind == "directb2s_strip_overlay" for tr in sv_res.transfers)
        ) and b2s_tr is not None and not is_b2spro_path(b2s_tr.dest):
            b2s_tr.kind = "directb2s_mutable"

        # Add planned transfers & warnings (skip plain-mode removals unless force_dmd_ini or duplicate-BG B2S fix)
        if sv_res.used_pup_scoreview or use_b2s_scoreview or sv_res.used_nix or b2s_duplicate_bg_dmd or cabinet.force_dmd_ini:
            plan.transfers.extend(sv_res.transfers)
        else:
            # Even without force_dmd_ini, keep non-cleanup transfers (if any)
            plan.transfers.extend(tr for tr in sv_res.transfers if tr.action != "REMOVE")
        plan.warnings.extend(sv_res.warnings)

        # Apply [ScoreView] INI section
        ini_dest = dest / f"{plan.stem}.ini"
        if sv_res.used_pup_scoreview:
            pup_video_planned = True
            dmd_ini_handled = True
            _apply_scoreview_ini(
                sv_res.scoreview_ini or PUP_SCOREVIEW_INI_SETTINGS,
                sv_res.scoreview_ini_note or "Priority.PUP=40",
                "Prioritize PuP-Pack on ScoreView",
                "PuP-Pack",
                force_update=bool(cabinet.force_dmd_ini)
                or ini_needs_pup_scoreview_fix(ini_dest, expected_fallback=sv_res.pup_off_mode_applied),
            )
            fb_msg = (
                f" (PuP-Off fallback: {sv_res.pup_off_mode_applied})"
                if sv_res.pup_off_mode_applied in {"b2s", "nix", "global-default"}
                else ""
            )
            if use_pup_scoreview and pup_screens is not None:
                plan.warnings.append(
                    f"detected PuP-Pack ScoreView (Screen {pup_screens.scoreview_screen_num}): "
                    f"set Priority.PUP=40 in {plan.stem}.ini [ScoreView]{fb_msg}"
                )
            elif plan.pup_dir is None and plan.rom:
                plan.warnings.append(
                    f"generated pupvideos/{plan.rom} FullDMD video PuP-Pack "
                    f"(Priority.PUP=40; DMD overlay {cut_x},{cut_y} {cut_w}x{cut_h}){fb_msg}"
                )
        elif b2s_type_b_fullframe and sv_res.used_b2s_overlay and b2s_tr is not None and b2s_dmd_img_size is not None:
            dmd_ini_handled = True
            _apply_scoreview_ini(
                sv_res.scoreview_ini or B2S_SCOREVIEW_INI_SETTINGS,
                "Priority.B2S=40 (3-screen B2S with DMD overlay)",
                "Prioritize 3-screen B2S on ScoreView (DMD overlay embedded in .directb2s)",
                "3-screen B2S",
                force_update=bool(cabinet.force_dmd_ini) or ini_needs_b2s_scoreview_fix(ini_dest),
            )
            b2s_target_desc = (
                b2spro_displays_xml_path(b2s_tr.dest).name
                if is_b2spro_path(b2s_tr.dest)
                else f"migrated {b2s_tr.dest.name}"
            )
            plan.warnings.append(
                f"detected 3-screen B2S ({b2s_dmd_img_size[0]}x{b2s_dmd_img_size[1]}): "
                f"embedded VPX 10.9 <DMD Target=\"ScoreView\"> overlay in "
                f"{b2s_target_desc} and set Priority.B2S=40 in {plan.stem}.ini (ignored Popper Menu video)"
            )
        elif sv_res.used_nix:
            nix_planned = True
            dmd_ini_handled = True
            ini_has_sv_off = (
                ini_dest.is_file()
                and read_ini_values(ini_dest).get("scoreview", {}).get("scoreviewoutput") == "0"
            )
            _apply_scoreview_ini(
                sv_res.scoreview_ini or NIXIE_SCOREVIEW_INI_SETTINGS,
                sv_res.scoreview_ini_note or "Priority.Nixie=40 (Static PNG .nix FullDMD)",
                "Prioritize Nixie static FullDMD layout on ScoreView",
                "Nixie FullDMD",
                force_update=bool(cabinet.force_dmd_ini) or ini_needs_nixie_scoreview_fix(ini_dest) or ini_has_sv_off,
            )
            plan.warnings.append(
                f"generated {plan.stem}.nix ({sv_res.scoreview_ini_note}; cutout {cut_x},{cut_y} {cut_w}x{cut_h})"
            )
        elif sv_res.scoreview_ini and b2s_duplicate_bg_dmd:
            dmd_ini_handled = True
            _apply_scoreview_ini(
                sv_res.scoreview_ini,
                sv_res.scoreview_ini_note or "hide duplicate Backglass <DMDImage> on ScoreView",
                "Prevent duplicate Backglass <DMDImage> from rendering on ScoreView",
                "Duplicate B2S Guard",
                force_update=True,
            )
        elif sv_res.scoreview_ini and ini_dest.is_file():
            try:
                cur_sv = read_ini_values(ini_dest).get("scoreview", {})
            except OSError:
                cur_sv = {}
            needs_cleanup = bool(
                cur_sv.get("priority.pup")
                or cur_sv.get("priority.nixie")
                or (
                    (has_global_dmd_default or has_global_nodmd_default)
                    and (cur_sv.get("priority.b2s") or cur_sv.get("scoreviewwndx"))
                )
            )
            if needs_cleanup and (cabinet.force_dmd_ini or has_global_dmd_default or has_global_nodmd_default):
                _apply_scoreview_ini(
                    sv_res.scoreview_ini,
                    sv_res.scoreview_ini_note or "clear ScoreView priorities",
                    "Restore global ScoreView priorities",
                    "ScoreView Cleanup",
                    force_update=True,
                )

    if not is_desktop and not protect_109_display and not use_pup_scoreview and not b2s_type_b_fullframe and (
        matched_dmd_ov is not None
        or (
            cabinet.dmddevice_settings
            and any(
                c and c.casefold() in cabinet.dmddevice_settings
                for c in (plan.rom, plan.base_rom, plan.pup_pack, plan.stem)
            )
        )
    ):
        summary = (
            matched_dmd_ov.summary
            if matched_dmd_ov is not None
            else next(
                cabinet.dmddevice_settings[c.casefold()]
                for c in (plan.rom, plan.base_rom, plan.pup_pack, plan.stem)
                if c and c.casefold() in cabinet.dmddevice_settings
            )
        )
        if cabinet.migrate_dmd_positions and matched_dmd_ov is not None and matched_sv_plan is not None:
            sv = matched_sv_plan
            is_off_dmd_screen = (
                sv.status in {"migrated_diff_display", "diff_display_unknown"}
                or "ScoreViewDisplay" in sv.settings
            )
            if use_b2s_scoreview and is_off_dmd_screen:
                # 3-screen self-contained B2S table (e.g. Diner) whose legacy DmdDevice.ini put the
                # Virtual DMD on another display (typically Backglass). VPX 10.9 only has one
                # ScoreView window, so moving ScoreView off the 3rd screen blanks the 3rd-screen
                # B2S scores. Auto-fix by keeping ScoreView on the 3rd screen with Priority.B2S=40
                # and stripping any stale ScoreViewDisplay/geometry keys from an earlier run.
                dmd_ini_handled = True
                b2s_sv_fix = {
                    "Priority.B2S": "40",
                    "ScoreViewDisplay": INI_DELETE_KEY,
                    "ScoreViewWndX": INI_DELETE_KEY,
                    "ScoreViewWndY": INI_DELETE_KEY,
                    "ScoreViewWidth": INI_DELETE_KEY,
                    "ScoreViewHeight": INI_DELETE_KEY,
                    "ScoreViewFullScreen": INI_DELETE_KEY,
                    "ScoreViewOutput": INI_DELETE_KEY,
                }
                existing_ini_path = dest / f"{plan.stem}.ini"
                had_stale_sv_display = False
                if existing_ini_path.is_file():
                    try:
                        existing_vals = read_ini_values(existing_ini_path)
                        had_stale_sv_display = bool(
                            existing_vals.get("scoreview", {}).get("scoreviewdisplay", "")
                        )
                    except OSError:
                        had_stale_sv_display = False
                _apply_scoreview_ini(
                    b2s_sv_fix,
                    "Priority.B2S=40 (keep 3rd-screen B2S scores; clear off-screen ScoreView override)",
                    "Prioritize 3-screen B2S DMD on ScoreView",
                    "3-screen B2S",
                    force_update=had_stale_sv_display,
                )
                plan.warnings.append(
                    f"kept ScoreView on 3rd screen with Priority.B2S=40 in {plan.stem}.ini "
                    f"(skipped DmdDevice.ini [{matched_dmd_ov.section}] off-DMD-screen position so "
                    "3rd-screen B2S scores stay visible; to also overlay a DMD on the backglass, "
                    "use F12 -> B2S -> Edit Backglass)"
                )
            elif sv.status in {"migrated", "migrated_diff_display"} and sv.settings:
                dmd_ini_handled = True
                # When a FullDMD video PuP-Pack or static PNG .nix layout is planned, `displays.pup` /
                # `<TableName>.nix` already positions the DMD inside the full 3rd-screen ScoreView, so
                # skip writing a windowed 4:1 cutout into `<TableName>.ini`.
                is_windowed_cutout = sv.settings.get("ScoreViewFullScreen") == "0" and "ScoreViewDisplay" not in sv.settings
                if not ((pup_video_planned or nix_planned or (has_dmd and has_global_dmd_default)) and is_windowed_cutout):
                    target_ini = f"{plan.stem}.ini"
                    _apply_scoreview_ini(
                        sv.settings,
                        sv.description,
                        f"Migrated from VPinMAME/DmdDevice.ini [{matched_dmd_ov.section}]",
                        "DmdDevice.ini",
                        ini_filename=target_ini,
                    )
                    if sv.status == "migrated":
                        plan.warnings.append(
                            f"migrated DmdDevice.ini [{matched_dmd_ov.section}] override to {target_ini} [ScoreView] ({sv.description})"
                        )
                    else:
                        plan.warnings.append(
                            f"DmdDevice.ini override needs display check: wrote {target_ini} [ScoreView] ({sv.description}), but {sv.note}"
                        )
            elif sv.status == "matches_global":
                if use_b2s_scoreview:
                    dmd_ini_handled = True
                    _apply_scoreview_ini(
                        {"Priority.B2S": "40"},
                        "Priority.B2S=40 (3-screen B2S DMD)",
                        "Prioritize 3-screen B2S DMD on ScoreView",
                        "3-screen B2S",
                    )
                    plan.warnings.append(
                        f"detected 3-screen B2S DMD: set Priority.B2S=40 in {plan.stem}.ini [ScoreView]"
                    )
                else:
                    plan.warnings.append(
                        f"DmdDevice.ini [{matched_dmd_ov.section}] matches global [virtualdmd]; covered by global ScoreView settings"
                    )
            elif sv.status == "needs_origin":
                plan.warnings.append(
                    f"DmdDevice.ini has per-ROM override ({summary}); {sv.note}"
                )
            elif sv.status == "diff_display_unknown":
                plan.warnings.append(
                    f"DmdDevice.ini override needs display check ({summary}); {sv.note}"
                )
            else:
                plan.warnings.append(
                    f"DmdDevice.ini has per-ROM override ({summary}); review 10.9 ScoreView settings"
                )
        elif not nix_planned and not pup_video_planned:
            plan.warnings.append(
                f"DmdDevice.ini has per-ROM override ({summary}); review 10.9 ScoreView settings"
            )

    if cabinet.migrate_dmd_positions and use_b2s_scoreview and not dmd_ini_handled and not protect_109_display:
        _apply_scoreview_ini(
            {"Priority.B2S": "40"},
            "Priority.B2S=40 (3-screen B2S DMD)",
            "Prioritize 3-screen B2S DMD on ScoreView",
            "3-screen B2S",
        )
        plan.warnings.append(
            f"detected 3-screen B2S DMD: set Priority.B2S=40 in {plan.stem}.ini [ScoreView]"
        )

    if b2s_rom_override:
        b2s_desc = ", ".join(f"{k}={v}" for k, v in b2s_rom_override.items())
        _apply_table_ini_section(
            "Plugin.B2S",
            b2s_rom_override,
            b2s_desc,
            "Migrated from B2STableSettings.xml",
            "B2STableSettings.xml",
        )
        write_b2spro_ini = bool(
            (b2s_tr is not None and is_b2spro_path(b2s_tr.dest))
            or cabinet.b2spro_active
            or (cabinet.vpx109_ini_check is not None and cabinet.vpx109_ini_check.b2spro_active)
            or is_b2spro_enabled_in_ini(cabinet.vpx109_ini_path)
        )
        if write_b2spro_ini:
            _apply_table_ini_section(
                "Plugin.B2SPro",
                b2s_rom_override,
                b2s_desc,
                "Migrated from B2STableSettings.xml",
                "B2STableSettings.xml",
            )
            plan.warnings.append(
                f"migrated B2STableSettings.xml overrides to {plan.stem}.ini [Plugin.B2S] and [Plugin.B2SPro] ({b2s_desc})"
            )
        else:
            plan.warnings.append(
                f"migrated B2STableSettings.xml overrides to {plan.stem}.ini [Plugin.B2S] ({b2s_desc})"
            )

    if cabinet.vpm_rom_registry:
        for candidate in (plan.rom, plan.base_rom):
            if candidate and candidate.casefold() in cabinet.vpm_rom_registry:
                reg_ov = cabinet.vpm_rom_registry[candidate.casefold()]
                if isinstance(reg_ov, VpmRegistryOverride):
                    if reg_ov.cheat:
                        _apply_table_ini_section(
                            "Plugin.PinMAME",
                            {"Cheat": "1"},
                            "Cheat=1",
                            "Migrated from VPinMAME registry",
                            "VPinMAME registry",
                        )
                        plan.warnings.append(
                            f"migrated VPinMAME registry cheat=1 to {plan.stem}.ini [Plugin.PinMAME]"
                        )
                    if reg_ov.pinsound_mode >= 2:
                        plan.warnings.append(
                            f"VPinMAME registry has per-ROM override (sound_mode={reg_ov.pinsound_mode} PinSound); review 10.9 audio/PinSound settings"
                        )
                else:
                    plan.warnings.append(
                        f"VPinMAME registry has per-ROM override ({reg_ov}); review 10.9 PinMAME settings"
                    )
                break

    if any(item.kind == "res" for item in plan.transfers):
        plan.warnings.append(
            "has a legacy B2S .res screen-res override; VPX 10.9 BGFX uses Display/ScoreView settings instead"
        )

    if popper is not None:
        if popper.alt_run_mode:
            plan.warnings.append(
                f"Popper AltRunMode='{popper.alt_run_mode}'; review per-table 10.9 B2S/PuP/AltSound settings"
            )
        launch_bits: list[str] = []
        if popper.alt_exe:
            launch_bits.append(f"ALTEXE='{popper.alt_exe}'")
        if popper.launch_custom_var:
            launch_bits.append(f"LaunchCustomVar='{popper.launch_custom_var}'")
        if launch_bits:
            plan.warnings.append(
                "Popper custom launch override ("
                + ", ".join(launch_bits)
                + "); verify compatibility with VPX 10.9 x64"
            )

    # Plan music AFTER PuP so audio files living inside the matched PuP-Pack are not flagged missing.
    copied_music = 0
    for relative in dict.fromkeys(info.music):
        if _plan_music(plan, cabinet, relative):
            copied_music += 1
    copied_music += _plan_dynamic_music(plan, cabinet, info)
    if info.dynamic_music:
        if copied_music:
            plan.warnings.append(
                f"{info.dynamic_music} PlayMusic call(s) build filenames dynamically in VBScript; "
                f"copied {copied_music} matching audio file(s) into {plan.stem}\\music\\ (verify audio in-game)"
            )
        else:
            plan.warnings.append(
                f"{info.dynamic_music} PlayMusic call(s) build filenames dynamically in VBScript, so no music file was copied; "
                f"if this table uses external MP3/OGG music (not ROM/AltSound/PuP audio), copy its files from 10.8 Music\\ into {plan.stem}\\music\\"
            )

    for filename in included:
        path = cabinet.scripts.get(filename.casefold())
        if path is not None:
            _add(plan, "COPY", path, dest / "scripts" / path.name, "script")

    _plan_dmd(plan, cabinet, info, script_text)
    _plan_user_files(plan, cabinet, info)
    if cabinet.copy_media:
        _plan_media(plan, cabinet, popper)
    _plan_info(
        plan,
        popper,
        title_sort_style=cabinet.title_sort_style,
        already_migrated_dest=already_migrated_dest,
    )
    _plan_vpreg(plan, cabinet, info, popper)
    return plan.transfers


def _find_parked_backglasses(
    plan: TablePlan, cabinet: "Cabinet"
) -> list[tuple[Path, str]]:
    """Locate parked ``.directb2s`` files beside ``plan.vpx``.

    In ``auto`` mode, inspects any non-standard sidecar matching ``<stem>.<ext>``
    or ``<stem>.directb2s.<ext>`` for a ``<DirectB2SData`` XML header.
    """

    mode, suffixes = cabinet.parked_b2s
    if mode == "none":
        return []
    stem_cf = plan.stem.casefold()
    found: list[tuple[Path, str]] = []
    if mode == "explicit":
        for suf in suffixes:
            cand = cabinet.cache.child(plan.vpx.parent, f"{plan.stem}{suf}")
            if cand is not None and cand.is_file():
                found.append((cand, suf))
        return found

    # Auto mode: sniff candidate sidecars for DirectB2S XML header.
    skip_exts = SIDECAR_SUFFIXES | {".vpx", ".pov"}
    b2s_prefix = f"{stem_cf}.directb2s."
    b2spro_prefix = f"{stem_cf}.b2spro."
    b2spro_displays_name = f"{stem_cf}{B2SPRO_DISPLAYS_SUFFIX}"
    for name, path in sorted(cabinet.cache.list(plan.vpx.parent).items()):
        if not path.is_file():
            continue
        ext = path.suffix.casefold()
        if ext in {".directb2s", ".b2spro", ".vpx"} or name == b2spro_displays_name:
            continue
        is_exact_stem = Path(name).stem.casefold() == stem_cf and ext not in skip_exts
        is_b2s_suffixed = name.startswith(b2s_prefix) or name.startswith(b2spro_prefix)
        if not (is_exact_stem or is_b2s_suffixed):
            continue
        if is_directb2s_file(path):
            label = path.name[len(plan.stem) :] if len(path.name) > len(plan.stem) else ext
            found.append((path, label))
    return found


def _match_vpreg_storages(
    plan: TablePlan,
    cabinet: "Cabinet",
    info: ScriptInfo,
    popper: PopperRecord | None,
) -> dict[str, dict[str, bytes]]:
    """Find top-level storages inside the shared ``VPReg.stg`` that belong to this table."""

    if not cabinet.vpreg_storages:
        return {}
    candidates: list[str] = []
    candidates.extend(info.vpreg_keys)
    for extra in (
        plan.rom,
        plan.base_rom,
        plan.pup_pack,
        plan.stem,
        popper.game_name if popper else "",
        popper.rom if popper else "",
    ):
        if extra:
            candidates.append(extra)
    # Also check quoted string literals in the script against known VPReg storage names.
    for literal in info.quoted:
        stripped = literal.strip()
        if stripped and stripped.casefold() in cabinet.vpreg_storages:
            candidates.append(stripped)

    matched: dict[str, dict[str, bytes]] = {}
    for candidate in candidates:
        hit = cabinet.vpreg_storages.get(candidate.casefold())
        if hit is not None:
            orig_name, streams = hit
            matched[orig_name] = streams
    return matched


def _plan_vpreg(
    plan: TablePlan,
    cabinet: "Cabinet",
    info: ScriptInfo,
    popper: PopperRecord | None = None,
) -> None:
    """Split per-table storages out of ``User/VPReg.stg`` when possible, else copy or create empty."""

    dest = plan.dest_dir / "user" / "VPReg.stg"
    source = cabinet.user_files.get("vpreg.stg")
    if info.uses_vpreg and not cabinet.empty_vpreg:
        matched = _match_vpreg_storages(plan, cabinet, info, popper)
        if matched:
            try:
                payload = build_compound_file(matched)
            except ValueError:
                payload = None
            if payload is not None:
                names = ", ".join(sorted(matched))
                _add(
                    plan,
                    "CREATE",
                    None,
                    dest,
                    "vpreg",
                    f"split from VPReg.stg ({names})",
                    payload=payload,
                )
                return
        if source is not None and source.is_file():
            _add(plan, "COPY", source, dest, "vpreg", "shared registry")
            plan.warnings.append(
                "script calls SaveValue/LoadValue; could not isolate its key, so copied the shared "
                "VPReg.stg (still holds every table's scores)"
            )
            return
    if info.uses_vpreg and cabinet.empty_vpreg:
        plan.warnings.append("script calls SaveValue/LoadValue; user/VPReg.stg is created empty")
    elif info.uses_vpreg:
        plan.warnings.append(
            "script calls SaveValue/LoadValue but User/VPReg.stg was not found; "
            "user/VPReg.stg is created empty"
        )
    _add(plan, "CREATE", None, dest, "vpreg", "empty registry")


def _plan_info(
    plan: TablePlan,
    popper: PopperRecord | None,
    *,
    title_sort_style: str = "preserve",
    already_migrated_dest: bool = False,
) -> None:
    """Write ``<TableName>.info`` unless the table already ships one."""

    if already_migrated_dest and _dir_has_suffix(plan.dest_dir, ".info"):
        return
    dest = plan.dest_dir / f"{plan.stem}.info"
    dest_key = str(dest).casefold()
    for transfer in plan.transfers:
        if transfer.kind == "info" or str(transfer.dest).casefold() == dest_key:
            return
    document = build_table_info(popper, plan.stem, plan.rom, title_sort_style=title_sort_style)
    plan.transfers.append(Transfer("CREATE", None, dest, "info", document))


def _plan_rom(
    plan: TablePlan,
    cabinet: "Cabinet",
    alternate_names: Sequence[str],
    uses_vpinmame: bool = True,
    uses_vpinspa: bool = False,
    already_migrated_dest: bool = False,
    upgraded_in_109: bool = False,
) -> None:
    assert plan.rom is not None
    alias_dest = plan.dest_dir / "pinmame" / "alias.txt"
    if (
        already_migrated_dest
        and _dest_has_subdir_files(plan.dest_dir, "pinmame/roms")
        and (upgraded_in_109 or alias_dest.is_file())
    ):
        return
    alias_lines: list[str] = []
    alias_lines.extend(
        _attach_rom(
            plan,
            cabinet,
            plan.rom,
            "",
            uses_vpinmame=uses_vpinmame,
            uses_vpinspa=uses_vpinspa,
        )
    )
    seen = {plan.rom.casefold()}
    if plan.base_rom:
        seen.add(plan.base_rom.casefold())
    for name in alternate_names:
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        plan.alternate_roms.append(name)
        alias_lines.extend(
            _attach_rom(
                plan,
                cabinet,
                name,
                f"alternate ROM {name}",
                uses_vpinmame=uses_vpinmame,
                uses_vpinspa=uses_vpinspa,
            )
        )
    if alias_lines:
        alias_dest = plan.dest_dir / "pinmame" / "alias.txt"
        if not (already_migrated_dest and alias_dest.is_file()):
            # One alias file per table. Later lines override earlier ones in PinMAME.
            unique_lines = list(dict.fromkeys(alias_lines))
            alias_text = "\r\n".join(unique_lines) + "\r\n"
            plan.transfers.append(
                Transfer(
                    "CREATE",
                    None,
                    alias_dest,
                    "alias",
                    alias_text,
                )
            )


def _attach_rom(
    plan: TablePlan,
    cabinet: "Cabinet",
    rom_name: str,
    note: str,
    uses_vpinmame: bool = True,
    uses_vpinspa: bool = False,
) -> list[str]:
    """Copy one ROM zip, its split-set parent, samples, and its nvram and cfg.

    ``note`` is empty for the active ROM. Alternate/commented ROMs keep that
    note on the copy. Returns ``alias.txt`` lines when the name is aliased.
    """

    rom_zip, chain = resolve_rom(
        rom_name,
        cabinet.aliases,
        cabinet.zips,
        nvram=cabinet.nvram,
        gamelist_families=cabinet.gamelist_families,
    )
    names_for_state = [rom_name]
    known_vpm_rom = (
        rom_name.casefold() in cabinet.gamelist_families
        or (bool(chain) and chain[-1].casefold() in cabinet.gamelist_families)
        or bool(chain)
    )
    expect_rom = uses_vpinmame or known_vpm_rom
    if rom_zip is None:
        if expect_rom and (not uses_vpinspa or note):
            label = f"alternate ROM zip {rom_name}" if note else f"ROM zip {rom_name}"
            plan.missing.append(label)
        elif not expect_rom and not note and not uses_vpinspa:
            plan.rom_source = "non-ROM (Original/EM)"
        if not note:
            plan.base_rom = chain[-1] if chain else rom_name
    else:
        target_rom = chain[-1] if chain else rom_zip.stem
        if not note:
            plan.base_rom = target_rom
        names_for_state.append(target_rom)
        if rom_zip.stem.casefold() != target_rom.casefold():
            names_for_state.append(rom_zip.stem)
        zip_note = note
        dest_zip_name = rom_zip.name
        if chain and rom_zip.stem.casefold() != target_rom.casefold():
            dest_zip_name = f"{target_rom}.zip"
            ren_note = f"renamed from {rom_zip.name} for PinMAME alias {target_rom}"
            zip_note = f"{note}; {ren_note}" if note else ren_note
        elif not chain and rom_zip.stem.casefold() != rom_name.casefold():
            prefix_note = f"PinMAME prefix match for {rom_name}"
            zip_note = f"{note}; {prefix_note}" if note else prefix_note
        _add(plan, "COPY", rom_zip, plan.dest_dir / "pinmame" / "roms" / dest_zip_name, "rom", zip_note)
        parents = (
            split_set_parents(
                rom_zip,
                cabinet.zips,
                cabinet.clone_parents,
                cabinet.gamelist_families,
                cabinet.zip_member_counts,
            )
            if cabinet.split_parents
            else []
        )
        for parent, reason in parents:
            if not note:
                plan.parent_roms.append(parent.stem)
            names_for_state.append(parent.stem)
            parent_note = reason if not note else f"{note} parent"
            _add(
                plan,
                "COPY",
                parent,
                plan.dest_dir / "pinmame" / "roms" / parent.name,
                "rom-parent",
                parent_note,
            )
    lines: list[str] = []
    if chain:
        previous = rom_name
        for target in chain:
            lines.append(f"{previous},{target}")
            previous = target
            names_for_state.append(target)
    elif rom_zip is not None and rom_zip.stem.casefold() != rom_name.casefold():
        # VPX 10.9 libpinmame requires exact driver matching after alias.txt (no _ prefix lookup).
        lines.append(f"{rom_name},{rom_zip.stem}")

    # Under VPMAlias / alias.txt, PinMAME stores NVRAM and CFG under the aliased name.
    # If the alias has no NVRAM/CFG of its own yet, seed it from the base ROM's state.
    if chain:
        alias_key = rom_name.casefold()
        base_key = chain[-1].casefold()
        if alias_key not in cabinet.nvram and base_key in cabinet.nvram:
            base_nv = cabinet.nvram[base_key]
            seed_note = f"seeded from {base_nv.name}" if not note else f"{note}; seeded from {base_nv.name}"
            _add(
                plan,
                "COPY",
                base_nv,
                plan.dest_dir / "pinmame" / "nvram" / f"{rom_name}.nv",
                "nvram",
                seed_note,
            )
        if alias_key not in cabinet.cfg and base_key in cabinet.cfg:
            base_cfg = cabinet.cfg[base_key]
            if base_cfg.stem.casefold() != "default":
                seed_note = (
                    f"seeded from {base_cfg.name}" if not note else f"{note}; seeded from {base_cfg.name}"
                )
                _add(
                    plan,
                    "COPY",
                    base_cfg,
                    plan.dest_dir / "pinmame" / "cfg" / f"{rom_name}.cfg",
                    "cfg",
                    seed_note,
                )

    seen_state: set[str] = set()
    for name in names_for_state:
        key = name.casefold()
        if key in seen_state:
            continue
        seen_state.add(key)
        nvram = cabinet.nvram.get(key)
        if nvram is not None:
            _add(
                plan,
                "COPY",
                nvram,
                plan.dest_dir / "pinmame" / "nvram" / nvram.name,
                "nvram",
                note,
            )
        cfg = cabinet.cfg.get(key)
        if cfg is not None and cfg.stem.casefold() != "default":
            _add(plan, "COPY", cfg, plan.dest_dir / "pinmame" / "cfg" / cfg.name, "cfg", note)
        sample = cabinet.samples.get(key)
        if sample is not None:
            _add(
                plan,
                "COPY",
                sample,
                plan.dest_dir / "pinmame" / "samples" / sample.name,
                "sample",
                note,
            )
    return lines


def _plan_color_and_sound(
    plan: TablePlan, cabinet: "Cabinet", *, already_migrated_dest: bool = False
) -> None:
    assert plan.rom is not None
    lookup_names = [plan.rom, plan.base_rom or "", *plan.parent_roms]
    sound = lookup_named_dir(cabinet.altsound, *lookup_names)
    if sound is not None and not (
        already_migrated_dest and _dest_has_subdir_files(plan.dest_dir, "altsound")
    ):
        _add(
            plan,
            "COPY",
            sound,
            plan.dest_dir / "altsound" / plan.rom,
            "altsound",
            "" if sound.name.casefold() == plan.rom.casefold() else f"from {sound.name}",
        )
    if already_migrated_dest and _dest_has_colorization(plan.dest_dir):
        return
    color = lookup_named_dir(cabinet.altcolor, *lookup_names)
    if color is None:
        return
    serum: list[Path] = []
    vni: list[Path] = []
    pac: list[Path] = []
    other: list[Path] = []
    for path in color.rglob("*"):
        if not path.is_file():
            continue
        extension = path.suffix.casefold()
        if extension in SKIP_COLOR_EXT or path.name.casefold() == ".ds_store":
            continue
        if extension in SERUM_EXT:
            serum.append(path)
        elif extension == ".pac":
            pac.append(path)
            vni.append(path)
        elif extension in VNI_EXT:
            vni.append(path)
        else:
            other.append(path)
    has_unencrypted_vni = any(p.suffix.casefold() in {".vni", ".pal"} for p in vni)
    has_serum_cromc = any(p.suffix.casefold() == ".cromc" for p in serum)
    can_convert_pac = bool(
        pac
        and not has_unencrypted_vni
        and cabinet.pac_key
        and cabinet.pac_converter is not None
    )
    if can_convert_pac and len(pac) == 1:
        # Decrypt .pac into native <rom>.pal + <rom>.vni via isolated tools/pac_convert.py subprocess
        # instead of copying the unsupported .pac into VPX 10.9.
        pac_src = pac[0]
        vni_without_pac = [p for p in vni if p != pac_src]
        if serum:
            _plan_color_files(plan, color, serum + other, plan.dest_dir / "serum" / plan.rom, "serum")
        vni_dest_dir = plan.dest_dir / "vni" / plan.rom
        if vni_without_pac:
            extras = other if not serum else [path for path in other if path.suffix.casefold() == ".txt"]
            _plan_color_files(plan, color, vni_without_pac + extras, vni_dest_dir, "vni")
        elif other:
            extras = other if not serum else [path for path in other if path.suffix.casefold() == ".txt"]
            if extras:
                _plan_color_files(plan, color, extras, vni_dest_dir, "vni")
        _add(
            plan,
            "EXTRACT",
            pac_src,
            vni_dest_dir / f"{plan.rom}.vni",
            "pac_convert",
            f"decrypt {pac_src.name} -> {plan.rom}.pal + {plan.rom}.vni",
        )
        plan.warnings.append(
            f"will decrypt {pac_src.name} -> vni/{plan.rom}/{plan.rom}.pal + {plan.rom}.vni"
        )
    else:
        if serum:
            _plan_color_files(plan, color, serum + other, plan.dest_dir / "serum" / plan.rom, "serum")
        if vni:
            extras = other if not serum else [path for path in other if path.suffix.casefold() == ".txt"]
            _plan_color_files(plan, color, vni + extras, plan.dest_dir / "vni" / plan.rom, "vni")
    if serum and not has_serum_cromc and not has_unencrypted_vni and not (can_convert_pac and len(pac) == 1):
        legacy_exts = "/".join(sorted({p.suffix for p in serum}))
        plan.warnings.append(
            f"altcolor folder {color.name} only has legacy Serum {legacy_exts} colorization; "
            "VPX 10.9 (libserum 3.0+) requires a .cROMc file (download an updated .cROMc or .pal/.vni pack)"
        )
    if pac and not has_serum_cromc and not has_unencrypted_vni:
        if can_convert_pac and len(pac) > 1:
            plan.warnings.append(
                f"altcolor folder {color.name} has multiple .pac files ({len(pac)}); "
                "skipped automatic .pac conversion"
            )
        elif not can_convert_pac:
            plan.warnings.append(
                f"altcolor folder {color.name} only has encrypted .pac colorization, which VPX 10.9's "
                "native vni plugin does not support (supply a PAC key via --pac-key / Web UI to convert to .pal/.vni, or replace with Serum .cROMc)"
            )
    if not serum and not vni and other:
        plan.warnings.append(f"altcolor folder {color.name} has no .cROMc/.cRZ/.vni/.pal/.pac files")


def _plan_color_files(
    plan: TablePlan, root: Path, files: list[Path], dest_root: Path, kind: str
) -> None:
    assert plan.rom is not None
    used_names: set[str] = set()
    source_rom_key = root.name.casefold()
    rom_differs = source_rom_key != plan.rom.casefold()
    color_exts = SERUM_EXT | VNI_EXT
    for path in files:
        relative = path.relative_to(root)
        renamed = relative
        rename_note = ""
        if path.name.casefold() in {"pin2dmd.vni", "pin2dmd.pal", "pin2dmd.pac"}:
            renamed = relative.with_name(plan.rom + path.suffix.lower())
            rename_note = "renamed from pin2dmd"
        elif rom_differs and path.stem.casefold() == source_rom_key and path.suffix.casefold() in color_exts:
            # Preserve exact suffix case for Serum (.cRZ / .cROM), lowercase for VNI.
            ext = path.suffix if path.suffix.casefold() in SERUM_EXT else path.suffix.lower()
            renamed = relative.with_name(plan.rom + ext)
            rename_note = f"renamed from {path.name}"
        if any(
            other.relative_to(root).name.casefold() == renamed.name.casefold() and other != path
            for other in files
        ):
            # A rom-named file already exists next to the generic pin2dmd file.
            if path.name.casefold().startswith("pin2dmd."):
                plan.warnings.append(
                    f"skipped {path.name} because {renamed.name} is already in the pack"
                )
                continue
        key = str(renamed).casefold()
        if key in used_names:
            continue
        used_names.add(key)
        _add(plan, "COPY", path, dest_root / renamed, kind, rename_note)


def _plan_pup(
    plan: TablePlan, cabinet: "Cabinet", *, already_migrated_dest: bool = False
) -> None:
    if not plan.pup_pack:
        return
    names = [plan.pup_pack]
    if plan.rom and plan.rom.casefold() != plan.pup_pack.casefold():
        names.append(plan.rom)
    if plan.base_rom:
        names.append(plan.base_rom)
    folder: Path | None = None
    empty_match: Path | None = None
    for name in names:
        cand = lookup_named_dir(cabinet.pupvideos, name)
        if cand is None:
            continue
        if _dir_has_real_files(cand):
            folder = cand
            break
        if empty_match is None:
            empty_match = cand
    if folder is None:
        if plan.pup_explicit:
            if empty_match is not None:
                plan.warnings.append(
                    f"skipped empty PUPVideos/{empty_match.name} folder (no PuP-Pack files inside)"
                )
            else:
                plan.missing.append(f"PuP pack {plan.pup_pack}")
        else:
            plan.pup_pack = None
        return
    dest_pup = plan.dest_dir / "pupvideos" / folder.name
    if not (already_migrated_dest and dest_pup.is_dir() and _dir_has_real_files(dest_pup)):
        _add(plan, "COPY", folder, dest_pup, "pup")
    plan.pup_pack = folder.name
    plan.pup_dir = folder


def _plan_cleanup_empty_pup(plan: TablePlan) -> None:
    """Plan removal of empty/placeholder ``pupvideos`` folders left in destination by prior runs."""

    dest_pup_root = plan.dest_dir / "pupvideos"
    if not dest_pup_root.is_dir():
        return
    active_pup_dests = {
        tr.dest.name.casefold()
        for tr in plan.transfers
        if tr.kind == "pup" and tr.action != "REMOVE" and tr.dest.parent == dest_pup_root
    }
    try:
        entries = list(os.scandir(dest_pup_root))
    except OSError:
        return
    subdirs = [Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)]
    real_root_files = any(
        e.is_file(follow_symlinks=False) and e.name.casefold() not in _PUP_PLACEHOLDER_FILES
        for e in entries
    )
    if not subdirs:
        if not real_root_files:
            plan.transfers.append(
                Transfer(
                    "REMOVE",
                    None,
                    dest_pup_root,
                    "pup",
                    "remove empty pupvideos folder from prior run",
                )
            )
        return
    for sub in sorted(subdirs, key=lambda p: p.name.casefold()):
        if sub.name.casefold() in active_pup_dests:
            continue
        if not _dir_has_real_files(sub):
            plan.transfers.append(
                Transfer(
                    "REMOVE",
                    None,
                    sub,
                    "pup",
                    "remove empty pupvideos folder from prior run",
                )
            )


def _index_pup_audio(pup_dir: Path) -> set[str]:
    """Return case-folded audio filenames present inside a matched PuP-Pack tree."""

    found: set[str] = set()
    if not pup_dir.is_dir():
        return found
    for _root, _dirs, files in os.walk(pup_dir):
        for filename in files:
            if Path(filename).suffix.casefold() in AUDIO_EXT:
                found.add(filename.casefold())
    return found


def _plan_music(plan: TablePlan, cabinet: "Cabinet", relative: str) -> bool:
    parts = safe_parts(relative)
    if not parts:
        return False
    found = cabinet.cache.resolve(cabinet.music, parts) if cabinet.music.is_dir() else None
    dest_rel = Path(*parts)
    if found is None and cabinet.tables.is_dir():
        found = cabinet.cache.resolve(cabinet.tables, parts)
    if found is None and len(parts) == 1 and cabinet.music.is_dir():
        found = cabinet.cache.child(cabinet.music, parts[0])
    note = ""
    if (found is None or not found.is_file()) and parts:
        # PlayMusic was given a bare filename. The file may live in a Music subfolder.
        hits = [path for path in cabinet.music_by_name.get(parts[-1].casefold(), []) if path.is_file()]
        if len(hits) == 1:
            found = hits[0]
            try:
                dest_rel = found.relative_to(cabinet.music)
            except ValueError:
                dest_rel = Path(*parts)
            if len(dest_rel.parts) > 1:
                note = f"from {found.parent.name}"
    if found is None or not found.is_file():
        # Lazily check the matched PuP-Pack tree before reporting missing music.
        if plan.pup_dir is not None:
            pkey = source_key(plan.pup_dir)
            pup_audio = cabinet.pup_audio_cache.get(pkey)
            if pup_audio is None:
                pup_audio = _index_pup_audio(plan.pup_dir)
                cabinet.pup_audio_cache[pkey] = pup_audio
            if parts[-1].casefold() in pup_audio:
                return False
        plan.missing.append(f"music {relative}")
        return False
    return _add(plan, "COPY", found, plan.dest_dir / "music" / dest_rel, "music", note)


def _plan_dynamic_music(plan: TablePlan, cabinet: "Cabinet", info: ScriptInfo) -> int:
    """Copy audio files for dynamic ``PlayMusic`` calls referencing a subfolder or filename prefix."""

    added = 0
    # 1. Explicit MusicDirectory / MusicSubDirectory folders (e.g., Music/TNA or Tables/Jaws)
    for folder_rel in dict.fromkeys(info.music_folders):
        parts = safe_parts(folder_rel)
        if not parts:
            continue
        source_dir = cabinet.cache.resolve(cabinet.music, parts) if cabinet.music.is_dir() else None
        base_root = cabinet.music
        if source_dir is None or not source_dir.is_dir():
            source_dir = (
                cabinet.cache.resolve(cabinet.tables, parts) if cabinet.tables.is_dir() else None
            )
            base_root = cabinet.tables
        if source_dir is None or not source_dir.is_dir():
            continue
        for root_str, _dirs, files in os.walk(source_dir):
            for filename in sorted(files):
                if Path(filename).suffix.casefold() not in AUDIO_EXT:
                    continue
                src_file = Path(root_str) / filename
                rel = src_file.relative_to(base_root)
                if _add(plan, "COPY", src_file, plan.dest_dir / "music" / rel, "music", "dynamic folder"):
                    added += 1

    # 2. Static prefixes in dynamic PlayMusic calls (e.g., `PlayMusic "gotham" & n & ".mp3"`)
    for raw_prefix in dict.fromkeys(info.music_prefixes):
        norm = raw_prefix.replace("\\", "/").lstrip("/")
        if not norm:
            continue
        parts = safe_parts(norm)
        if not parts:
            continue
        if len(parts) > 1:
            search_dir = (
                cabinet.cache.resolve(cabinet.music, parts[:-1]) if cabinet.music.is_dir() else None
            )
            file_prefix = parts[-1].casefold()
            rel_dir = Path(*parts[:-1])
        else:
            search_dir = cabinet.music if cabinet.music.is_dir() else None
            file_prefix = parts[0].casefold()
            rel_dir = Path()
        if search_dir is None or not search_dir.is_dir() or len(file_prefix) < 3:
            continue
        for name, path in sorted(cabinet.cache.list(search_dir).items()):
            if not path.is_file() or path.suffix.casefold() not in AUDIO_EXT:
                continue
            if name.startswith(file_prefix):
                dest_rel = rel_dir / path.name if rel_dir.parts else Path(path.name)
                if _add(plan, "COPY", path, plan.dest_dir / "music" / dest_rel, "music", "dynamic prefix"):
                    added += 1
    return added


def _plan_dmd(plan: TablePlan, cabinet: "Cabinet", info: ScriptInfo, script_text: str) -> None:
    wanted: dict[str, Path] = {}
    for folder_name in info.project_folders:
        match = cabinet.cache.child(cabinet.tables, folder_name)
        if match is not None and match.is_dir():
            wanted[source_key(match)] = match
        elif folder_name.casefold().endswith("dmd"):
            plan.missing.append(f"DMD folder {folder_name}")
    searchable = script_text
    for name, path in cabinet.dmd_dirs.items():
        if re.search(r"(?i)(?<![\w])" + re.escape(path.name) + r"(?![\w])", searchable):
            wanted[source_key(path)] = path
    for path in wanted.values():
        _add(plan, "COPY", path, plan.dest_dir / path.name, "dmd")
    for key, path in find_sibling_sidecars(plan, cabinet, info).items():
        if key in wanted:
            continue
        kind = "dmd" if path.name.casefold().endswith(("dmd", ".flex")) else "sidecar"
        _add(plan, "COPY", path, plan.dest_dir / path.name, kind, "folder next to .vpx")


def _plan_user_files(plan: TablePlan, cabinet: "Cabinet", info: ScriptInfo) -> None:
    for quoted in dict.fromkeys(info.quoted):
        filename = Path(quoted.replace("\\", "/")).name
        key = filename.casefold()
        if key in USER_DENY or key not in cabinet.user_files:
            continue
        path = cabinet.user_files[key]
        if path.is_file():
            _add(plan, "COPY", path, plan.dest_dir / "user" / path.name, "user")


def _media_needs_update(source: Path, dest: Path) -> bool:
    """Return True if ``dest`` exists and ``source`` differs in size or is newer (>2s)."""

    if not dest.is_file():
        return False
    try:
        if os.path.samefile(source, dest):
            return False
    except OSError:
        pass
    try:
        src_st = source.stat()
        dst_st = dest.stat()
    except OSError:
        return False
    return src_st.st_size != dst_st.st_size or src_st.st_mtime > dst_st.st_mtime + 2.0


def _plan_media(
    plan: TablePlan,
    cabinet: "Cabinet",
    popper: PopperRecord | None = None,
    *,
    update_existing: bool = False,
) -> None:
    stem_keys = [plan.stem.casefold()]
    if popper and popper.game_name and popper.game_name.casefold() not in stem_keys:
        stem_keys.append(popper.game_name.casefold())

    def _matches_for(files: dict[str, list[Path]]) -> list[Path]:
        for skey in stem_keys:
            found = files.get(skey, [])
            if found:
                return found
        return []

    # VPX 10.9 Frontend displays `(ScoreView) <TableName>.*` on the ScoreView window while browsing
    # (never in-game). Pick the highest-priority Popper DMD/FullDMD/Menu folder that has media for
    # this table and promote it to `(ScoreView)` without duplicating the file.
    scoreview_source_folder: str | None = None
    for candidate_folder in SCOREVIEW_BROWSING_FOLDERS:
        files = cabinet.media.get(candidate_folder)
        if files and _matches_for(files):
            scoreview_source_folder = candidate_folder
            break

    found_types: set[str] = set()
    for folder_key, files in cabinet.media.items():
        label = cabinet.media_labels.get(folder_key)
        if not label:
            continue
        if folder_key == scoreview_source_folder:
            label = "ScoreView"
        matches = _matches_for(files)
        for path in matches:
            # Preserve any multi-file suffix (e.g., `Table(2).mp4` -> `(Backglass) Table(2).mp4`).
            matched_stem = path.stem
            extra_suffix = ""
            for skey in stem_keys:
                if matched_stem.casefold().startswith(skey) and len(matched_stem) > len(skey):
                    extra_suffix = matched_stem[len(skey) :]
                    break
            dest_name = f"({label}) {plan.stem}{extra_suffix}{path.suffix}"
            dest_path = plan.dest_dir / "medias" / dest_name
            if update_existing and _media_needs_update(path, dest_path):
                upd_action = "UPDATE_LINK" if cabinet.hardlink_media else "UPDATE"
                _add(plan, upd_action, path, dest_path, "media", "updated in Popper")
            else:
                add_action = "LINK" if cabinet.hardlink_media else "COPY"
                _add(plan, add_action, path, dest_path, "media")
            found_types.add(label)
    for required in ("Backglass", "Playfield", "Wheel"):
        if required not in found_types:
            plan.missing.append(f"Popper {required}")


def apply_share_policy(
    plans: Sequence[TablePlan],
    move: bool,
    hardlink: bool = False,
    hardlink_media: bool | None = None,
) -> bool:
    """Decide COPY vs MOVE vs LINK for every planned file.

    Files used by more than one table stay put and are copied (or hardlinked
    with ``--hardlink``). Mutable per-table state (nvram, cfg, ini, VPReg,
    info, alias, user files) is never hardlinked. If any table failed to scan,
    ``--move`` is downgraded to ``COPY`` so unrecorded shared assets are never
    moved out from under the failed table. Returns True if ``--move`` had to
    be downgraded for safety.
    """

    has_scan_errors = any(plan.error for plan in plans)
    downgraded_move = move and has_scan_errors
    effective_move = move and not has_scan_errors

    counts: dict[str, int] = {}
    for plan in plans:
        for key in plan.source_keys:
            counts[key] = counts.get(key, 0) + 1
    for plan in plans:
        plan.shared_overrides.clear()
        for transfer in plan.transfers:
            if transfer.source is None or transfer.action in {"CREATE", "UPDATE", "UPDATE_LINK", "EXTRACT", "REMOVE"}:
                continue
            shared = counts.get(source_key(transfer.source), 0) > 1
            transfer.shared = shared
            keep_media_link = (
                transfer.kind == "media"
                and (
                    hardlink_media is True
                    or (hardlink_media is None and not hardlink and transfer.action == "LINK")
                )
            )
            if (hardlink and transfer.kind not in MUTABLE_KINDS) or keep_media_link:
                transfer.action = "LINK"
            elif effective_move and not shared and transfer.kind not in {"vpreg", "pup_fulldmd", "nix_bg"}:
                transfer.action = "MOVE"
            else:
                transfer.action = "COPY"
            if shared:
                relative = transfer.dest.relative_to(plan.dest_dir).as_posix()
                plan.shared_overrides.append(relative)
    return downgraded_move


@dataclass
class SourceLayout:
    """Every directory and file the migration reads or writes."""

    vpx_root: Path
    tables: Path
    music: Path
    user_dir: Path
    scripts_dir: Path
    pov_dir: Path
    vpinmame: Path
    roms: Path
    nvram: Path
    cfg: Path
    altsound: Path
    altcolor: Path
    samples: Path
    alias_file: Path
    media_root: Path
    pup_root: Path
    popper_db: Path | None
    dest: Path
    report: Path
    skip_stems: set[str] = field(default_factory=set)
    exclude_stems: set[str] = field(default_factory=set)
    extra_alias_files: tuple[Path, ...] = ()
    keep_displays: str = ""

    def source_dirs(self) -> list[Path]:
        """Directories that must not receive the destination or the report."""

        dirs = [
            self.vpx_root,
            self.tables,
            self.music,
            self.user_dir,
            self.scripts_dir,
            self.pov_dir,
            self.vpinmame,
            self.roms,
            self.nvram,
            self.cfg,
            self.altsound,
            self.altcolor,
            self.samples,
            self.alias_file.parent,
            self.media_root,
            self.pup_root,
        ]
        if self.popper_db is not None:
            dirs.append(self.popper_db.parent)
        return dirs


def resolve_layout(args: argparse.Namespace) -> SourceLayout:
    """Resolve every source path for this run.

    An explicit flag wins. If ``--source-vpx`` or ``--source-vpinmame`` was
    passed, unset children follow that parent. Otherwise a Popper path (or on
    Windows without Popper, the VPX/VPinMAME registry) is used when that folder
    exists. Anything still unset keeps the Windows default.
    """

    database = popper_db_path(args)
    emulator = load_popper_emulator(database)
    reg = {} if emulator is not None else discover_windows_registry()

    vpx_explicit = bool(args.source_vpx)
    games_dir = (
        existing_dir(emulator.games_dir)
        if emulator
        else existing_dir(reg.get("tables", ""))
    )
    games_parent = games_dir.parent if games_dir is not None else None
    roms_dir = (
        existing_dir(emulator.roms_dir)
        if emulator
        else existing_dir(reg.get("roms", ""))
    )
    reg_pov = existing_dir(reg.get("pov", ""))
    reg_nvram = existing_dir(reg.get("nvram", ""))
    reg_cfg = existing_dir(reg.get("cfg", ""))
    reg_samples = existing_dir(reg.get("samples", ""))

    if vpx_explicit:
        vpx_root = Path(args.source_vpx)
    else:
        launch = existing_dir(emulator.launch_dir) if emulator else None
        if launch is not None:
            vpx_root = launch
        elif games_parent is not None:
            vpx_root = games_parent
        else:
            vpx_root = Path(DEFAULT_SOURCE_VPX)

    def vpx_child(explicit: str | None, default_path: str, child: str, db_dir: Path | None) -> Path:
        return choose_child(
            explicit, default_path, vpx_root, DEFAULT_SOURCE_VPX, child, vpx_explicit, db_dir
        )

    if args.source_vpinmame:
        vpinmame = Path(args.source_vpinmame)
    elif not vpx_explicit and roms_dir is not None:
        vpinmame = roms_dir.parent
    else:
        vpinmame = resolve_under(
            None, DEFAULT_SOURCE_VPINMAME, vpx_root, DEFAULT_SOURCE_VPX, "VPinMAME"
        )
    sibling = vpx_root / "VPinMAME"
    if (
        not vpinmame.is_dir()
        and source_key(vpinmame) == source_key(Path(DEFAULT_SOURCE_VPINMAME))
        and sibling.is_dir()
        and source_key(sibling) != source_key(vpinmame)
    ):
        eprint(f"warning: {vpinmame} not found; using {sibling}")
        vpinmame = sibling

    vpin_parent_explicit = bool(args.source_vpinmame) or vpx_explicit

    def vpin_child(explicit: str | None, default_path: str, child: str, db_dir: Path | None) -> Path:
        return choose_child(
            explicit,
            default_path,
            vpinmame,
            DEFAULT_SOURCE_VPINMAME,
            child,
            vpin_parent_explicit,
            db_dir,
        )

    if args.source_popper_media:
        media_root = Path(args.source_popper_media)
    else:
        media_db = existing_dir(emulator.media_dir) if emulator else None
        media_root = media_db if media_db is not None else Path(DEFAULT_POPPER_MEDIA)
    if args.source_pupvideos:
        pup_root = Path(args.source_pupvideos)
    else:
        pup_root = Path(DEFAULT_PUPVIDEOS)
        if media_root.parent.name.casefold() == "popmedia":
            pup_sibling = media_root.parent.parent / "PUPVideos"
            if pup_sibling.is_dir():
                pup_root = pup_sibling

    dest = Path(args.dest_tables)
    source_samples = getattr(args, "source_samples", None)
    return SourceLayout(
        vpx_root=vpx_root,
        tables=vpx_child(args.source_tables, DEFAULT_SOURCE_TABLES, "Tables", games_dir),
        music=vpx_child(
            args.source_music,
            DEFAULT_SOURCE_MUSIC,
            "Music",
            None if games_parent is None else games_parent / "Music",
        ),
        user_dir=vpx_child(
            args.source_user,
            DEFAULT_SOURCE_USER,
            "User",
            None if games_parent is None else games_parent / "User",
        ),
        scripts_dir=vpx_child(
            args.source_scripts,
            DEFAULT_SOURCE_SCRIPTS,
            "Scripts",
            None if games_parent is None else games_parent / "Scripts",
        ),
        pov_dir=vpx_child(
            args.source_pov,
            DEFAULT_SOURCE_POV,
            "POV",
            reg_pov if reg_pov is not None else (None if games_parent is None else games_parent / "POV"),
        ),
        vpinmame=vpinmame,
        roms=vpin_child(args.source_roms, DEFAULT_SOURCE_ROMS, "roms", roms_dir),
        nvram=vpin_child(args.source_nvram, DEFAULT_SOURCE_NVRAM, "nvram", reg_nvram),
        cfg=vpin_child(args.source_cfg, DEFAULT_SOURCE_CFG, "cfg", reg_cfg),
        altsound=vpin_child(args.source_altsound, DEFAULT_SOURCE_ALTSOUND, "altsound", None),
        altcolor=vpin_child(args.source_altcolor, DEFAULT_SOURCE_ALTCOLOR, "altcolor", None),
        samples=vpin_child(source_samples, DEFAULT_SOURCE_SAMPLES, "samples", reg_samples),
        alias_file=vpin_child(args.source_vpmalias, DEFAULT_SOURCE_VPMALIAS, "VPMAlias.txt", None),
        extra_alias_files=tuple(
            Path(p) for p in (getattr(args, "extra_vpmalias", None) or []) if p
        ),
        media_root=media_root,
        pup_root=pup_root,
        popper_db=database,
        dest=dest,
        report=Path(args.report) if args.report else dest.parent / "migration_report.csv",
        skip_stems=ignore_keys(emulator.ignore_file_scan) if emulator else set(),
        exclude_stems=(
            set(args._config_overrides.exclude)
            if isinstance(getattr(args, "_config_overrides", None), ConfigOverrides)
            else set(getattr(args, "_config_exclude", ()) or ())
        ),
        keep_displays=emulator.keep_displays if emulator else "",
    )


def layout_for(args: argparse.Namespace) -> SourceLayout:
    """Resolve paths once per run so the VPinMAME fallback warning is not repeated."""

    cached = getattr(args, "_layout", None)
    if isinstance(cached, SourceLayout):
        return cached
    cached = resolve_layout(args)
    args._layout = cached
    return cached


@dataclass
class Cabinet:
    vpx_root: Path
    vpinmame: Path
    tables: Path
    music: Path
    pov_dir: Path
    scripts_dir: Path
    user_dir: Path
    media_root: Path
    pup_root: Path
    dest: Path
    vpxtool: str | None
    cache: DirCache
    aliases: dict[str, str]
    zips: dict[str, Path]
    nvram: dict[str, Path]
    cfg: dict[str, Path]
    altsound: dict[str, Path]
    altcolor: dict[str, Path]
    pupvideos: dict[str, Path]
    povs: dict[str, Path]
    scripts: dict[str, Path]
    user_files: dict[str, Path]
    dmd_dirs: dict[str, Path]
    media: dict[str, dict[str, list[Path]]]
    media_labels: dict[str, str]
    music_by_name: dict[str, list[Path]]
    empty_vpreg: bool
    parked_b2s: tuple[str, tuple[str, ...]]
    split_parents: bool
    samples: dict[str, Path] = field(default_factory=dict)
    clone_parents: dict[str, str] = field(default_factory=dict)
    gamelist_families: dict[str, tuple[str, bool]] = field(default_factory=dict)
    zip_member_counts: dict[str, int] = field(default_factory=dict)
    b2s_settings: dict[str, dict[str, str]] = field(default_factory=dict)
    b2s_hide_dmd_roms: set[str] = field(default_factory=set)
    dmddevice_settings: dict[str, str] = field(default_factory=dict)
    dmddevice_overrides: dict[str, DmdDeviceOverride] = field(default_factory=dict)
    dmddevice_global_override: DmdDeviceOverride | None = None
    dmddevice_global: str | None = None
    migrate_dmd_positions: bool = False
    force_dmd_ini: bool = False
    fulldmd_mode: str = "none"
    cabinet_profile: str = "3-screen"
    pup_off_fallback: bool = False
    default_dmd_bg: Path | None = None
    default_nodmd_bg: Path | None = None
    default_dmd_rect: tuple[int, int, int, int] | None = None
    nixie_layout_folder: Path | None = None
    generate_nix: bool = False
    ffmpeg_path: str | None = None
    default_dmd_cutout: tuple[int, int, int, int, int, int] = (1920, 1080, 72, 588, 1776, 444)
    pinup_topper_custompos: str | None = None
    keep_displays: str = ""
    nix_media: dict[str, dict[str, list[Path]]] = field(default_factory=dict)
    dmd_origin: tuple[int, int] | None = None
    display_monitors: list[DisplayMonitor] = field(default_factory=list)
    default_dmd_monitor: DisplayMonitor | None = None
    vpx109_display_ids: dict[tuple[int, int], str] = field(default_factory=dict)
    screenres_summary: str | None = None
    dof_check: DofCheckResult | None = None
    vpx109_ini_path: Path | None = None
    vpx109_ini_check: Vpx109IniCheckResult | None = None
    b2spro_active: bool = False
    vpm_rom_registry: dict[str, VpmRegistryOverride] = field(default_factory=dict)
    vpreg_storages: dict[str, tuple[str, dict[str, bytes]]] = field(default_factory=dict)
    pup_audio_cache: dict[str, set[str]] = field(default_factory=dict)
    rom_overrides: dict[str, str] = field(default_factory=dict)
    pup_overrides: dict[str, str] = field(default_factory=dict)
    copy_media: bool = True
    hardlink_media: bool = False
    update_media: bool = False
    title_sort_style: str = "preserve"
    prefer_vpxtool: bool = False
    pac_key: str = ""
    pac_key_source: str = ""
    pac_converter: Path | None = None
    dir_walk_cache: dict[str, list[str]] = field(default_factory=dict)
    dir_walk_lock: Any = field(default_factory=lambda: __import__("threading").Lock())

    @classmethod
    def open(cls, args: argparse.Namespace) -> "Cabinet":
        cache = DirCache()
        layout = layout_for(args)
        media_only = bool(getattr(args, "media_only", False))
        if not media_only and not layout.tables.is_dir():
            raise SystemExit(f"Tables folder not found: {layout.tables}")
        if media_only and not layout.dest.is_dir():
            raise SystemExit(f"Destination Tables folder not found: {layout.dest}")
        if media_only and not layout.media_root.is_dir():
            raise SystemExit(f"Popper media folder not found: {layout.media_root}")
        skip_menu = bool(getattr(args, "skip_menu_media", False))
        copy_media = True if media_only else (not bool(getattr(args, "no_media", False)))
        force_dmd = bool(getattr(args, "force_dmd_ini", False))
        migrate_dmd = bool(getattr(args, "migrate_dmd_positions", False)) or force_dmd
        cabinet_profile = normalize_cabinet_profile(getattr(args, "profile", None))
        is_desktop = cabinet_profile == "desktop"
        fulldmd_mode = (
            "none"
            if is_desktop
            else normalize_fulldmd_mode(
                getattr(args, "fulldmd_mode", None),
                generate_nix=bool(getattr(args, "generate_nix", False)),
            )
        )
        gen_nix = fulldmd_mode in {"nix", "pup-video"}
        pup_off_fallback = (not is_desktop) and bool(getattr(args, "pup_off_fallback", False))
        raw_def_dmd = getattr(args, "default_dmd_bg", None)
        raw_def_nodmd = getattr(args, "default_nodmd_bg", None)
        default_dmd_bg_p = Path(str(raw_def_dmd)) if (not is_desktop and raw_def_dmd and str(raw_def_dmd).strip()) else None
        default_nodmd_bg_p = Path(str(raw_def_nodmd)) if (not is_desktop and raw_def_nodmd and str(raw_def_nodmd).strip()) else None
        default_dmd_rect = parse_rect_4(getattr(args, "default_dmd_rect", None))
        raw_nlf = getattr(args, "nixie_layout_folder", None)
        raw_dmd_origin = getattr(args, "dmd_origin", None)
        explicit_dmd_origin: tuple[int, int] | None = None
        if raw_dmd_origin:
            try:
                explicit_dmd_origin = parse_dmd_origin(str(raw_dmd_origin))
            except ValueError as exc:
                raise SystemExit(str(exc)) from exc
        dmd_global_ov: DmdDeviceOverride | None = None
        dmd_overrides: dict[str, DmdDeviceOverride] = {}
        if not media_only:
            dmd_global_ov, dmd_overrides = load_dmddevice_overrides(layout.vpinmame)
        dmd_global_str: str | None = None
        if dmd_global_ov is not None:
            g_parts: list[str] = []
            if dmd_global_ov.left is not None or dmd_global_ov.top is not None:
                lx = str(dmd_global_ov.left) if dmd_global_ov.left is not None else "?"
                ty = str(dmd_global_ov.top) if dmd_global_ov.top is not None else "?"
                g_parts.append(f"X={lx}, Y={ty}")
            if dmd_global_ov.width is not None or dmd_global_ov.height is not None:
                gw = str(dmd_global_ov.width) if dmd_global_ov.width is not None else "?"
                gh = str(dmd_global_ov.height) if dmd_global_ov.height is not None else "?"
                g_parts.append(f"Size={gw}x{gh}")
            dmd_global_str = ", ".join(g_parts) if g_parts else None
        resolved_monitors: list[DisplayMonitor] = []
        default_dmd_mon: DisplayMonitor | None = None
        pinup_dmd_rect: tuple[int, int, int, int] | None = None
        sv_origin: tuple[int, int] | None = explicit_dmd_origin
        vpx_display_ids: dict[tuple[int, int], str] = {}
        ffmpeg_bin: str | None = None
        raw_vpx109_ini = getattr(args, "vpx109_ini", None)
        explicit_vpx109_ini = Path(str(raw_vpx109_ini)) if raw_vpx109_ini else None
        detected_vpx109_ini = None if media_only else find_vpx109_ini(explicit_vpx109_ini, layout.dest)
        if (migrate_dmd or gen_nix or detected_vpx109_ini is not None) and not media_only:
            win_monitors = detect_windows_monitors()
            pinup_monitors, pinup_dmd_rect = load_pinup_monitors(
                pup_root=layout.pup_root,
                media_root=layout.media_root,
                vpx_root=layout.vpx_root,
                scan_root=Path(args.scan_root) if getattr(args, "scan_root", None) else None,
            )
            resolved_monitors, default_dmd_mon = resolve_cabinet_monitors(
                win_monitors, pinup_monitors, pinup_dmd_rect, dmd_global_ov
            )
            ini_sv_origin, vpx_display_ids = load_vpx109_display_origins(layout.dest)
            if sv_origin is None:
                sv_origin = ini_sv_origin
                if sv_origin is None and default_dmd_mon is not None:
                    sv_origin = (default_dmd_mon.left, default_dmd_mon.top)
        need_ffmpeg = gen_nix or (
            default_dmd_bg_p is not None and default_dmd_bg_p.suffix.casefold() in NIX_VIDEO_EXT
        ) or (
            default_nodmd_bg_p is not None and default_nodmd_bg_p.suffix.casefold() in NIX_VIDEO_EXT
        )
        if need_ffmpeg and not media_only:
            ffmpeg_bin = find_ffmpeg(
                pup_root=layout.pup_root,
                media_root=layout.media_root,
                vpx_root=layout.vpx_root,
                scan_root=Path(args.scan_root) if getattr(args, "scan_root", None) else None,
            )
        resolved_nixie_folder: Path | None = None
        if (not is_desktop) and (default_dmd_bg_p is not None or default_nodmd_bg_p is not None or (raw_nlf and str(raw_nlf).strip())):
            resolved_nixie_folder = resolve_nixie_layout_folder(
                layout.dest,
                explicit_folder=raw_nlf,
                vpx109_ini_path=detected_vpx109_ini,
            )
        default_cutout = resolve_default_dmd_cutout(
            default_dmd_mon, dmd_global_ov, pinup_dmd_rect, sv_origin
        )
        pinup_topper_cpos = (
            None
            if media_only
            else load_pinup_topper_on_scoreview(
                pup_root=layout.pup_root,
                media_root=layout.media_root,
                vpx_root=layout.vpx_root,
                scan_root=Path(args.scan_root) if getattr(args, "scan_root", None) else None,
            )
        )
        dof_check_res = (
            None
            if media_only
            else inspect_dof_config(
                layout.vpx_root,
                scan_root=Path(args.scan_root) if getattr(args, "scan_root", None) else None,
            )
        )
        scan_root_path = Path(args.scan_root) if getattr(args, "scan_root", None) else None
        is_backup = _is_backup_source(layout.vpx_root, scan_root_path)
        has_b2spro_src = False
        if not media_only and layout.tables.is_dir():
            has_b2spro_src = any(
                name.endswith(".b2spro") and path.is_file()
                for name, path in cache.list(layout.tables).items()
            )
        vpx109_ini_res = (
            None
            if media_only
            else inspect_vpx109_ini(
                detected_vpx109_ini,
                dest_tables=layout.dest,
                dof_check=dof_check_res,
                default_dmd_monitor=default_dmd_mon,
                display_ids_by_origin=vpx_display_ids,
                off_cabinet=is_backup,
                cabinet_profile=cabinet_profile,
                nixie_layout_folder=resolved_nixie_folder,
                has_b2spro_tables=has_b2spro_src,
            )
        )
        b2spro_active = bool(
            (vpx109_ini_res is not None and vpx109_ini_res.b2spro_active)
            or is_b2spro_enabled_in_ini(detected_vpx109_ini)
        )
        raw_pac_key = getattr(args, "pac_key", None)
        dmd_ini_path = layout.vpinmame / "DmdDevice.ini"
        try:
            resolved_pac_key, resolved_pac_source = resolve_pac_key(
                str(raw_pac_key) if raw_pac_key else None,
                dmd_ini=dmd_ini_path if dmd_ini_path.is_file() else None,
                extra_search_dirs=(layout.vpinmame, layout.dest.parent),
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        pac_conv_path = find_pac_converter() if resolved_pac_key else None
        cabinet = cls(
            vpx_root=layout.vpx_root,
            vpinmame=layout.vpinmame,
            tables=layout.tables,
            music=layout.music,
            pov_dir=layout.pov_dir,
            scripts_dir=layout.scripts_dir,
            user_dir=layout.user_dir,
            media_root=layout.media_root,
            pup_root=layout.pup_root,
            dest=layout.dest,
            vpxtool=None if media_only else find_vpxtool(args.vpxtool),
            cache=cache,
            aliases={} if media_only else load_aliases(layout.alias_file, layout.extra_alias_files),
            zips={} if (media_only or not layout.roms.is_dir()) else zip_index(layout.roms, cache),
            nvram={} if (media_only or not layout.nvram.is_dir()) else stem_index(layout.nvram, ".nv", cache),
            cfg={} if (media_only or not layout.cfg.is_dir()) else stem_index(layout.cfg, ".cfg", cache),
            altsound={},
            altcolor={},
            pupvideos={},
            povs={} if (media_only or not layout.pov_dir.is_dir()) else stem_index(layout.pov_dir, ".pov", cache),
            scripts={},
            user_files={},
            dmd_dirs={},
            media={},
            media_labels={},
            music_by_name={},
            empty_vpreg=bool(args.empty_vpreg),
            parked_b2s=parse_parked_b2s(args.parked_b2s),
            split_parents=not args.no_split_parents,
            samples={} if (media_only or not layout.samples.is_dir()) else zip_index(layout.samples, cache),
            clone_parents={} if media_only else load_pinmame_clones(layout.vpinmame),
            gamelist_families={} if media_only else load_gamelist_families(layout.vpinmame),
            b2s_settings={} if media_only else load_b2s_settings(layout.tables),
            b2s_hide_dmd_roms=set() if media_only else load_b2s_hide_dmd_roms(layout.tables),
            dmddevice_settings={k: v.summary for k, v in dmd_overrides.items()},
            dmddevice_overrides=dmd_overrides,
            dmddevice_global_override=dmd_global_ov,
            dmddevice_global=dmd_global_str,
            migrate_dmd_positions=migrate_dmd,
            force_dmd_ini=force_dmd,
            fulldmd_mode=fulldmd_mode,
            cabinet_profile=cabinet_profile,
            pup_off_fallback=pup_off_fallback,
            default_dmd_bg=default_dmd_bg_p,
            default_nodmd_bg=default_nodmd_bg_p,
            default_dmd_rect=default_dmd_rect,
            nixie_layout_folder=resolved_nixie_folder,
            generate_nix=gen_nix,
            ffmpeg_path=ffmpeg_bin,
            default_dmd_cutout=default_cutout,
            pinup_topper_custompos=pinup_topper_cpos,
            keep_displays=layout.keep_displays,
            dmd_origin=sv_origin,
            display_monitors=resolved_monitors,
            default_dmd_monitor=default_dmd_mon,
            vpx109_display_ids=vpx_display_ids,
            screenres_summary=None if media_only else load_screenres_summary(layout.tables),
            dof_check=dof_check_res,
            pac_key=resolved_pac_key,
            pac_key_source=resolved_pac_source,
            pac_converter=pac_conv_path,
            vpx109_ini_path=detected_vpx109_ini,
            vpx109_ini_check=vpx109_ini_res,
            b2spro_active=b2spro_active,
            vpm_rom_registry={} if media_only else load_vpinmame_rom_registry(),
            rom_overrides=(
                dict(args._config_overrides.rom_overrides)
                if isinstance(getattr(args, "_config_overrides", None), ConfigOverrides)
                else {}
            ),
            pup_overrides=(
                dict(args._config_overrides.pup_overrides)
                if isinstance(getattr(args, "_config_overrides", None), ConfigOverrides)
                else {}
            ),
            copy_media=copy_media,
            hardlink_media=bool(getattr(args, "hardlink_media", False)),
            update_media=bool(getattr(args, "update_media", False)),
            title_sort_style=str(getattr(args, "title_sort_style", "preserve") or "preserve"),
            prefer_vpxtool=bool(args.vpxtool),
        )
        if not media_only:
            if layout.altsound.is_dir():
                cabinet.altsound = {
                    name: path
                    for name, path in cache.list(layout.altsound).items()
                    if path.is_dir()
                }
            if layout.altcolor.is_dir():
                cabinet.altcolor = {
                    name: path
                    for name, path in cache.list(layout.altcolor).items()
                    if path.is_dir()
                }
            if layout.pup_root.is_dir():
                cabinet.pupvideos = {
                    name: path for name, path in cache.list(layout.pup_root).items() if path.is_dir()
                }
            if cabinet.scripts_dir.is_dir():
                cabinet.scripts = {
                    name: path
                    for name, path in cache.list(cabinet.scripts_dir).items()
                    if path.is_file() and name.endswith(".vbs")
                }
            if cabinet.user_dir.is_dir():
                cabinet.user_files = {
                    name: path
                    for name, path in cache.list(cabinet.user_dir).items()
                    if path.is_file()
                }
                vpreg_path = cabinet.user_files.get("vpreg.stg")
                if vpreg_path is not None and not cabinet.empty_vpreg:
                    try:
                        cabinet.vpreg_storages = read_vpreg_storages(vpreg_path)
                    except Exception:
                        cabinet.vpreg_storages = {}
            cabinet.dmd_dirs = dmd_directories(layout.tables, cache)
            if cabinet.music.is_dir():
                for directory, _dirs, files in os.walk(cabinet.music):
                    for filename in files:
                        cabinet.music_by_name.setdefault(filename.casefold(), []).append(
                            Path(directory) / filename
                        )
        if cabinet.copy_media and layout.media_root.is_dir():
            cabinet.media, cabinet.media_labels = index_media(
                layout.media_root, cache, skip_menu=skip_menu
            )
        if cabinet.generate_nix and layout.media_root.is_dir():
            # Always index Menu/FullDMD/Other1/Other2/DMD (even if --skip-menu-media is set)
            # so Popper KeepDisplays (e.g. screen 5 = Menu) can supply in-game .nix backgrounds.
            cabinet.nix_media, _nix_labels = index_media(
                layout.media_root, cache, skip_menu=False
            )
        return cabinet


MEDIA_MULTI_SUFFIX_RE = re.compile(r"\s*\(\d+\)$")


def index_media(
    root: Path, cache: DirCache, skip_menu: bool = False
) -> tuple[dict[str, dict[str, list[Path]]], dict[str, str]]:
    """Index Popper media folders (skipping System, and optionally Menu)."""

    media: dict[str, dict[str, list[Path]]] = {}
    labels: dict[str, str] = {}
    if not root.is_dir():
        return media, labels
    for folder_name, folder in cache.list(root).items():
        label = media_folder_label(folder_name, folder.name, skip_menu=skip_menu)
        if label is None or not folder.is_dir():
            continue
        by_stem: dict[str, list[Path]] = {}
        for filename, path in cache.list(folder).items():
            if not path.is_file():
                continue
            stem = Path(filename).stem
            key = stem.casefold()
            by_stem.setdefault(key, []).append(path)
            # Also index Popper multi-file suffixes like `Table(1).mp4` under `table`.
            base = MEDIA_MULTI_SUFFIX_RE.sub("", stem).strip().casefold()
            if base and base != key:
                by_stem.setdefault(base, []).append(path)
        media[folder_name] = by_stem
        labels[folder_name] = label
    return media, labels


def discover_dest_tables(dest_tables: Path) -> list[tuple[Path, Path]]:
    """Find already-migrated per-table folders under ``dest_tables`` for ``--media-only``.

    Returns ``[(table_dir, vpx_path), ...]`` sorted by folder name.
    """

    found: list[tuple[Path, Path]] = []
    if not dest_tables.is_dir():
        return found
    for child in sorted(dest_tables.iterdir(), key=lambda p: p.name.casefold()):
        if not child.is_dir():
            continue
        vpx_files = sorted(
            (p for p in child.iterdir() if p.is_file() and p.suffix.casefold() == ".vpx"),
            key=lambda p: p.name.casefold(),
        )
        if not vpx_files:
            continue
        exact = next((p for p in vpx_files if p.stem.casefold() == child.name.casefold()), None)
        found.append((child, exact or vpx_files[0]))
    return found


def plan_media_only(
    dest_dir: Path,
    vpx: Path,
    cabinet: Cabinet,
    popper_games: dict[str, PopperRecord],
    *,
    update_media: bool | None = None,
) -> TablePlan:
    """Plan Popper media sync and ``.info`` metadata/stats refresh for an already-migrated table."""

    plan = TablePlan(stem=vpx.stem, vpx=vpx, dest_dir=dest_dir, rom_source="media-only")
    popper = popper_games.get(vpx.name.casefold()) or popper_games.get(
        f"{dest_dir.name}.vpx".casefold()
    )
    plan.used_popper = popper is not None
    effective_update = cabinet.update_media if update_media is None else update_media
    _plan_media(plan, cabinet, popper, update_existing=effective_update)
    if popper is not None:
        info_dest = dest_dir / f"{plan.stem}.info"
        rom_val = popper.rom or None
        if info_dest.is_file():
            try:
                existing_text = read_text(info_dest)
            except OSError:
                existing_text = None
            merged_json, changed = merge_table_info(
                existing_text,
                popper,
                plan.stem,
                rom_val,
                title_sort_style=cabinet.title_sort_style,
            )
            if changed:
                plan.transfers.append(
                    Transfer(
                        "UPDATE",
                        None,
                        info_dest,
                        "info",
                        "sync Popper metadata & stats",
                        payload=merged_json.encode("utf-8"),
                    )
                )
        else:
            document = build_table_info(
                popper, plan.stem, rom_val, title_sort_style=cabinet.title_sort_style
            )
            plan.transfers.append(Transfer("CREATE", None, info_dest, "info", document))
    lp_cnt, lp_max, lp_rel = check_plan_path_lengths(
        plan,
        dir_walk_cache=cabinet.dir_walk_cache,
        dir_walk_lock=cabinet.dir_walk_lock,
    )
    if lp_cnt > 0:
        plan.warnings.append(format_path_length_warning(lp_cnt, lp_max, lp_rel))
    return plan


def discover_tables(
    cabinet: Cabinet,
    include_tests: bool,
    skip_stems: set[str],
    recursive: bool = False,
    *,
    exclude_stems: set[str] | None = None,
) -> tuple[list[Path], int]:
    if recursive:
        tables = [
            Path(root_str) / filename
            for root_str, _dirs, files in os.walk(cabinet.tables)
            for filename in files
            if Path(filename).suffix.casefold() == ".vpx"
        ]
    else:
        tables = [
            path
            for path in cabinet.cache.list(cabinet.tables).values()
            if path.is_file() and path.suffix.casefold() == ".vpx"
        ]
    tables.sort(key=lambda path: path.name.casefold())
    effective_skip: set[str] = set(exclude_stems or ())
    if not include_tests:
        effective_skip |= set(skip_stems or ())
    if not effective_skip:
        return tables, 0
    kept = [path for path in tables if not ignored_table(path, effective_skip)]
    return kept, len(tables) - len(kept)
