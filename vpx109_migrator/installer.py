"""Guided Table Installer & Upgrader for VPX 10.9."""

from __future__ import annotations

import inspect
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence

from .cfb import read_vpx_table_info
from .diagnostics import load_vpinmame_rom_registry
from .displays import render_vpmu_nix_layout
from .discovery import (
    BUILTIN_VPM_ALIASES,
    load_aliases,
    normalize_imported_files_action,
    select_prefix_rom_zip,
)
from .executor import hardlink_execution_issue
from .manage109 import build_manage109_context, execute_109_plans, plan_109_display_actions, scan_109_tables
from .media_sync import SYNC_SLOTS
from .pup import FULLDMD_PUP_MARKER
from .models import (
    AUDIO_EXT,
    B2SPRO_DISPLAYS_SUFFIX,
    NIX_IMAGE_EXT,
    NIX_VIDEO_EXT,
    SERUM_EXT,
    VNI_EXT,
    WINDOWS_MAX_DIR_PATH,
    WINDOWS_MAX_PATH,
    _atomic_write_bytes,
    _find_child_ci,
    _temp_sibling_path,
    check_tree_path_lengths,
    clean_rom_name,
    format_path_length_warning,
    is_inside,
    path_size,
    read_text,
)
from .pac_bridge import convert_pac_via_subprocess
from .planner import load_gamelist_families, load_pinmame_clones, split_set_parents
from .popper import is_popper_running, upsert_popper_109_game
from .script_parser import extract_script, parse_script, select_script_rom
from .vps import (
    format_info_title,
    is_vps_vpmu_entry,
    normalize_vps_sync_fields,
    read_info_vps_fields,
    write_info_vps_link,
)
from .vpupatch import apply_vpu_patch, base_size_fits, estimate_base_size

ARCHIVE_EXTENSIONS: frozenset[str] = frozenset(
    {".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".cab"}
)
SEVENZIP_EXTENSIONS: frozenset[str] = frozenset(
    {".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".cab"}
)

IMAGE_MEDIA_EXT: frozenset[str] = NIX_IMAGE_EXT | {".apng", ".gif", ".bmp"}
VIDEO_MEDIA_EXT: frozenset[str] = NIX_VIDEO_EXT | {".m4v"}
DOC_EXT: frozenset[str] = frozenset({".txt", ".pdf", ".md", ".rtf", ".doc", ".docx"})
VNI_ALL_EXT: frozenset[str] = (VNI_EXT - {".pac"}) | {".fsq"}

_ROM_STEM_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,47}$", re.IGNORECASE)
_VPX_TABLE_ARCHIVE_EXT: frozenset[str] = (
    {".vpx", ".directb2s", ".b2spro", ".dif", ".vbs", ".pov", ".nix"}
    | SERUM_EXT
    | VNI_EXT
    | {".fsq"}
)
_NON_ROM_ARCHIVE_EXT: frozenset[str] = (
    _VPX_TABLE_ARCHIVE_EXT
    | {".ini"}
    | IMAGE_MEDIA_EXT
    | VIDEO_MEDIA_EXT
    | AUDIO_EXT
)
_NON_ROM_ARCHIVE_NAMES: frozenset[str] = frozenset({"screens.pup", "altsound.csv"})
_VPMU_IMAGE_EXT: frozenset[str] = frozenset(
    {
        ".spk",
        ".img",
        ".raw",
        ".ext4",
        ".squashfs",
        ".sfs",
        ".ubi",
        ".ubifs",
        ".wic",
        ".vhd",
        ".vhdx",
        ".vmdk",
        ".iso",
    }
)
_VPMU_IMAGE_NAME_PREFIXES: tuple[str, ...] = (
    "sdcard",
    "rootfs",
    "uimage",
    "zimage",
    "vmlinuz",
    "initrd",
    "boot.scr",
    "spike",
)
_LARGE_ROM_MEMBER_BYTES: int = 100 * 1024 * 1024
_LARGE_ROM_ARCHIVE_BYTES: int = 256 * 1024 * 1024

_IGNORED_DOWNLOAD_SUFFIXES: tuple[str, ...] = (
    ".crdownload",
    ".part",
    ".tmp",
    ".opdownload",
    ".download",
)
_IGNORED_DOWNLOAD_NAMES: frozenset[str] = frozenset({".ds_store", "desktop.ini", "thumbs.db"})
_IGNORED_STAGE_NAMES: frozenset[str] = frozenset({".ds_store", "desktop.ini", "thumbs.db"})

_ILLEGAL_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_TRAILING_PAREN_YEAR_RE = re.compile(r"\([^)]*\b(?:19\d{2}|20\d{2})\b[^)]*\)\s*$")
_TRAILING_BRACKET_TAG_RE = re.compile(r"(\[[^\[\]]+\])\s*$")
_WIN_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_SLOT_PREFIX_RE = re.compile(r"^\(([^)]+)\)\s*")
_SLOT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("wheel", ("wheel", "logo")),
    ("backglass", ("backglass", "b2s", "bg")),
    ("playfield", ("playfield", "table", "pf")),
    ("scoreview", ("fulldmd", "scoreview", "menu")),
    ("topper", ("topper",)),
    ("loading", ("loading",)),
    ("dmd", ("dmd",)),
    ("audio", ("audiolaunch", "audio")),
)


def _subprocess_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 120}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


# ---------------------------------------------------------------------------
# 1. 7-Zip & Archive Extraction
# ---------------------------------------------------------------------------


def find_7zip(explicit_path: Path | str | None = None) -> str | None:
    """Locate 7-Zip (explicit path, bundled ``tools/7z.exe``, PATH, or standard install dirs)."""

    if explicit_path is not None and str(explicit_path).strip():
        cand = Path(explicit_path)
        if cand.is_file():
            return str(cand)
        which_explicit = shutil.which(str(explicit_path))
        if which_explicit:
            return which_explicit

    pkg_root = Path(__file__).resolve().parent.parent
    exe_names = ("7z.exe", "7za.exe", "7zz.exe") if sys.platform == "win32" else ("7zz", "7z", "7za", "7z.exe")
    bundled_bases = (
        pkg_root / "tools",
        pkg_root,
        Path.cwd() / "tools",
        Path(sys.executable).resolve().parent / "tools",
        Path(sys.executable).resolve().parent,
    )
    seen_dirs: set[str] = set()
    for folder in bundled_bases:
        key = os.path.normcase(os.path.abspath(folder))
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        try:
            if not folder.is_dir():
                continue
        except OSError:
            continue
        for exe in exe_names:
            found = _find_child_ci(folder, exe, want_dir=False)
            if found is not None:
                return str(found)

    for cmd in ("7z", "7zz", "7za"):
        found_path = shutil.which(cmd)
        if found_path:
            return found_path

    if sys.platform == "win32":
        system_candidates = (
            Path(r"C:\Program Files\7-Zip\7z.exe"),
            Path(r"C:\Program Files (x86)\7-Zip\7z.exe"),
        )
    elif sys.platform == "darwin":
        system_candidates = (
            Path("/opt/homebrew/bin/7zz"),
            Path("/usr/local/bin/7zz"),
            Path("/opt/homebrew/bin/7z"),
            Path("/usr/local/bin/7z"),
        )
    else:
        system_candidates = (
            Path("/usr/bin/7z"),
            Path("/usr/bin/7zz"),
            Path("/usr/local/bin/7z"),
        )

    for cand in system_candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def find_archive_extractor(explicit_7z: Path | str | None = None) -> tuple[str, str | None]:
    """Return the best available archive extractor as ``(kind, binary_path)``."""

    seven_zip = find_7zip(explicit_7z)
    if seven_zip:
        return ("7z", seven_zip)
    tar_bin = shutil.which("tar")
    if tar_bin:
        return ("tar", tar_bin)
    return ("zipfile", None)


def _safe_extract_zip(archive_path: Path, dest_dir: Path) -> list[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    extracted: list[Path] = []
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            raw_name = info.filename.replace("\\", "/")
            if not raw_name or raw_name.startswith("/"):
                raise RuntimeError(f"Unsafe absolute path in zip archive {archive_path.name}: {info.filename!r}")
            if len(raw_name) >= 2 and raw_name[1] == ":":
                raise RuntimeError(f"Unsafe drive path in zip archive {archive_path.name}: {info.filename!r}")
            parts = [p for p in raw_name.split("/") if p and p != "."]
            if any(p == ".." for p in parts):
                raise RuntimeError(f"Unsafe path traversal in zip archive {archive_path.name}: {info.filename!r}")
            if not parts:
                continue
            target = (dest_dir / Path(*parts)).resolve()
            if target != dest_resolved and not is_inside(target, dest_resolved):
                raise RuntimeError(f"Zip entry escapes destination directory: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_fp, target.open("wb") as dst_fp:
                shutil.copyfileobj(src_fp, dst_fp, 65536)
            extracted.append(target)
    extracted.sort(key=lambda p: str(p).casefold())
    return extracted


def _collect_extracted_files(dest_dir: Path) -> list[Path]:
    dest_resolved = dest_dir.resolve()
    files: list[Path] = []
    for root_str, _dirs, names in os.walk(dest_dir):
        root_p = Path(root_str)
        for fn in names:
            fp = root_p / fn
            if not fp.is_file():
                continue
            if not is_inside(fp, dest_resolved):
                raise RuntimeError(f"Extracted entry escapes destination directory: {fp}")
            files.append(fp)
    files.sort(key=lambda p: str(p).casefold())
    return files


def extract_archive(
    archive_path: Path,
    dest_dir: Path,
    *,
    explicit_7z: Path | str | None = None,
) -> list[Path]:
    """Extract ``archive_path`` into ``dest_dir`` and return a sorted list of extracted regular files."""

    archive_path = Path(archive_path)
    dest_dir = Path(dest_dir)
    if not archive_path.is_file():
        raise FileNotFoundError(f"Archive not found: {archive_path}")

    suffix = archive_path.suffix.casefold()
    if suffix == ".zip":
        try:
            return _safe_extract_zip(archive_path, dest_dir)
        except NotImplementedError:
            seven_zip = find_7zip(explicit_7z)
            if not seven_zip:
                raise RuntimeError(
                    f"Archive {archive_path.name} uses an unsupported zip compression method "
                    "and 7-Zip was not found."
                )

    kind, tool_bin = find_archive_extractor(explicit_7z)
    dest_dir.mkdir(parents=True, exist_ok=True)
    if kind == "7z" and tool_bin:
        cmd = [tool_bin, "x", "-y", f"-o{dest_dir}", str(archive_path)]
        proc = subprocess.run(cmd, **_subprocess_kwargs())
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"7-Zip failed extracting {archive_path.name}: {err or f'exit {proc.returncode}'}")
        return _collect_extracted_files(dest_dir)

    if kind == "tar" and tool_bin:
        cmd = [tool_bin, "-xf", str(archive_path), "-C", str(dest_dir)]
        proc = subprocess.run(cmd, **_subprocess_kwargs())
        if proc.returncode == 0:
            return _collect_extracted_files(dest_dir)
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            f"Cannot extract {archive_path.name}: neither bundled 7z.exe nor a compatible system 7z/tar "
            f"could extract {suffix or 'archive'} ({err or f'tar exit {proc.returncode}'})."
        )

    raise RuntimeError(
        f"Cannot extract {archive_path.name}: neither bundled tools/7z.exe nor system 7z/tar is available."
    )


# ---------------------------------------------------------------------------
# 2. File & Staging Classifier
# ---------------------------------------------------------------------------


@dataclass
class StagedItem:
    """One classified table, patch, ROM, colorization, audio, or media item staged for install."""

    id: str
    source_path: Path
    display_name: str
    origin_archive: str = ""
    origin_path: str = ""
    archive_subpath: str = ""
    kind: str = "other"
    size: int = 0
    slot: str = ""
    rel_dest: str = ""
    keep_original_name: bool = False
    note: str = ""
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["source_path"] = str(self.source_path)
        return data


_NIX_IMAGE_LINE_RE = re.compile(r"(?im)^([ \t]*Image[ \t]*:[ \t]*)(.+?)[ \t]*$")


def _normalize_nix_rel_ref(raw: str) -> str:
    """Normalize a Nixie ``Image:`` relative path to clean POSIX form, or ``""`` if unsafe/external."""
    val = (raw or "").strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        val = val[1:-1].strip()
    if not val:
        return ""
    low = val.casefold()
    if low.startswith(("ctrl://", "http://", "https://")):
        return ""
    posix = val.replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    if not posix or posix.startswith("/") or (len(posix) >= 2 and posix[1] == ":"):
        return ""
    parts = [p for p in posix.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return ""
    return "/".join(parts)


def _extract_nix_image_refs(nix_path: Path) -> list[str]:
    """Return deduplicated relative POSIX paths referenced by ``Image:`` lines in ``nix_path``."""
    if not nix_path.is_file():
        return []
    try:
        text = read_text(nix_path)
    except OSError:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for match in _NIX_IMAGE_LINE_RE.finditer(text):
        rel = _normalize_nix_rel_ref(match.group(2))
        if rel and rel.casefold() not in seen:
            seen.add(rel.casefold())
            out.append(rel)
    return out


def _rewrite_nix_image_refs(text: str, rewrites_cf: dict[str, str]) -> str:
    """Rewrite matched ``Image:`` path values in a ``.nix`` file while preserving formatting."""
    if not rewrites_cf:
        return text

    def _repl(match: re.Match[str]) -> str:
        prefix, raw_val = match.group(1), match.group(2)
        rel = _normalize_nix_rel_ref(raw_val)
        if not rel:
            return match.group(0)
        replacement = rewrites_cf.get(rel.casefold())
        if not replacement:
            return match.group(0)
        return f"{prefix}{replacement}"

    return _NIX_IMAGE_LINE_RE.sub(_repl, text)


def _reclassify_nix_referenced_items(items: list[StagedItem]) -> None:
    """Keep images referenced by a staged ``.nix`` at their relative path (``kind='nix_asset'``).

    Prevents Nixie runtime artwork (such as transparent-cutout backglass masks or static
    ScoreView art under ``./backglass/``) from being renamed into ``medias/`` or synced into
    PinUP Popper browsing media, which would break the ``.nix`` layout.
    """
    nix_items = [it for it in items if it.kind == "nix" and it.source_path.is_file()]
    if not nix_items:
        return

    non_nix = [it for it in items if it.kind != "nix" and it.source_path.is_file()]
    if not non_nix:
        return

    claimed_ids: set[str] = set()
    for nix_it in nix_items:
        refs = _extract_nix_image_refs(nix_it.source_path)
        if not refs:
            continue
        nix_dir = nix_it.source_path.parent
        for ref in refs:
            ref_cf = ref.casefold()
            ref_name_cf = Path(ref).name.casefold()
            matched: StagedItem | None = None

            # 1. Exact relative path from the .nix file's directory
            for cand in non_nix:
                if cand.id in claimed_ids:
                    continue
                try:
                    cand_rel = cand.source_path.relative_to(nix_dir).as_posix().casefold()
                except ValueError:
                    continue
                if cand_rel == ref_cf:
                    matched = cand
                    break

            # 2. Trailing relative suffix match (e.g. archive nested inside a wrapper folder)
            if matched is None:
                suffix_hits: list[StagedItem] = []
                for cand in non_nix:
                    if cand.id in claimed_ids:
                        continue
                    c_posix = cand.source_path.as_posix().casefold()
                    if c_posix.endswith("/" + ref_cf):
                        suffix_hits.append(cand)
                if len(suffix_hits) == 1:
                    matched = suffix_hits[0]

            # 3. Unambiguous filename match (e.g. flat archive or loose files)
            if matched is None:
                name_hits = [
                    cand
                    for cand in non_nix
                    if cand.id not in claimed_ids
                    and cand.source_path.name.casefold() == ref_name_cf
                ]
                if len(name_hits) == 1:
                    matched = name_hits[0]

            if matched is not None:
                claimed_ids.add(matched.id)
                matched.kind = "nix_asset"
                matched.rel_dest = ref
                matched.note = f"Referenced by {nix_it.display_name} (./{ref})"


def _is_rom_only_zip(zip_path: Path) -> bool:
    """Return True if ``zip_path`` is a PinMAME or VPMU ROM archive and must not be extracted.

    Reads only the ZIP central directory (instant even on multi-GB ZIP64 VPMU ROMs).
    """

    if zip_path.suffix.casefold() != ".zip":
        return False
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            has_member = False
            has_non_rom_ext = False
            has_vpmu_image = False
            has_media_file = False
            total_uncompressed = 0
            for info in zf.infolist():
                if info.is_dir():
                    continue
                has_member = True
                total_uncompressed += max(0, int(info.file_size))
                name = info.filename.replace("\\", "/").rsplit("/", 1)[-1].casefold()
                if not name:
                    continue
                if name in _NON_ROM_ARCHIVE_NAMES or name.endswith(B2SPRO_DISPLAYS_SUFFIX):
                    return False
                ext = Path(name).suffix.casefold()
                if ext in _VPX_TABLE_ARCHIVE_EXT:
                    return False
                if ext in _NON_ROM_ARCHIVE_EXT:
                    has_non_rom_ext = True
                if ext in IMAGE_MEDIA_EXT or ext in VIDEO_MEDIA_EXT or ext in AUDIO_EXT:
                    has_media_file = True
                if (
                    ext in _VPMU_IMAGE_EXT
                    or any(name.startswith(pref) for pref in _VPMU_IMAGE_NAME_PREFIXES)
                    or (
                        int(info.file_size) >= _LARGE_ROM_MEMBER_BYTES
                        and ext not in VIDEO_MEDIA_EXT
                        and ext not in AUDIO_EXT
                        and ext not in IMAGE_MEDIA_EXT
                    )
                ):
                    has_vpmu_image = True
            if not has_member:
                return False
            # Multi-GB VPMU / SPIKE 2 / modern ROM zips (disk images or huge non-media blobs)
            if has_vpmu_image:
                return True
            if total_uncompressed >= _LARGE_ROM_ARCHIVE_BYTES and not has_media_file:
                return True
            # Standard PinMAME / VPMU ROM zips (no spaces/parens in stem, no table/media files)
            if _ROM_STEM_RE.match(zip_path.stem) and not has_non_rom_ext:
                return True
            return False
    except (OSError, zipfile.BadZipFile):
        return False


def _is_large_non_table_compressed_image(path: Path) -> bool:
    """Return True if *path* is a single-stream compressed ROM/disk image (e.g. ``.img.gz``)."""

    low = path.name.casefold()
    ext = path.suffix.casefold()
    if ext not in {".gz", ".xz", ".bz2"}:
        return False
    if low.endswith((".tar.gz", ".tar.xz", ".tar.bz2")):
        return False
    if low.endswith((".img.gz", ".img.xz", ".raw.gz", ".raw.xz", ".spk.gz", ".spk.xz", ".bin.gz")):
        return True
    return path_size(path) >= _LARGE_ROM_ARCHIVE_BYTES


def _guess_media_slot(file_path: Path, stop_root: Path | None = None) -> str:
    """Guess a VPX 10.9 / Popper media slot from filename prefix, filename, or parent folders."""

    m = _SLOT_PREFIX_RE.match(file_path.stem)
    if m:
        prefix_cf = m.group(1).strip().casefold()
        if prefix_cf == "fulldmd":
            return "scoreview"
        if prefix_cf in SYNC_SLOTS:
            return prefix_cf

    haystack_parts = [file_path.stem.casefold()]
    parent = file_path.parent
    depth = 0
    while parent and depth < 4:
        if stop_root is not None and parent == stop_root:
            break
        haystack_parts.append(parent.name.casefold())
        if parent.parent == parent:
            break
        parent = parent.parent
        depth += 1

    for part in haystack_parts:
        tokens = set(re.split(r"[^a-z0-9]+", part))
        for slot, keywords in _SLOT_KEYWORDS:
            if any(kw in tokens or (len(kw) >= 4 and kw in part) for kw in keywords):
                return slot
    return ""


def _classify_single_file(
    file_path: Path,
    *,
    item_id: str,
    origin_archive: str = "",
    origin_path: str = "",
    archive_subpath: str = "",
    stop_root: Path | None = None,
) -> StagedItem:
    ext = file_path.suffix.casefold()
    size = path_size(file_path)
    kind = "other"
    slot = ""
    note = ""

    if ext == ".vpx":
        kind = "vpx"
    elif ext == ".dif":
        kind = "vpu_patch"
    elif ext == ".directb2s":
        kind = "directb2s"
    elif ext == ".b2spro":
        kind = "b2spro"
        note = "Backglass (B2SPro)"
    elif file_path.name.casefold().endswith(B2SPRO_DISPLAYS_SUFFIX):
        kind = "b2spro_displays"
        note = "B2SPro DMD Position"
    elif ext == ".zip" and _is_rom_only_zip(file_path):
        kind = "rom"
    elif ext in SERUM_EXT:
        kind = "serum"
    elif ext == ".pac":
        kind = "pac"
    elif ext in VNI_ALL_EXT:
        kind = "vni"
    elif ext == ".vbs":
        kind = "script"
    elif ext == ".pov":
        kind = "pov"
    elif ext == ".ini":
        kind = "ini"
    elif ext == ".nix":
        kind = "nix"
    elif ext in IMAGE_MEDIA_EXT or ext in VIDEO_MEDIA_EXT:
        kind = "media"
        slot = _guess_media_slot(file_path, stop_root=stop_root)
    elif ext in AUDIO_EXT:
        guessed = _guess_media_slot(file_path, stop_root=stop_root)
        if guessed == "audio":
            kind = "media"
            slot = "audio"
        else:
            kind = "music"
    elif ext in DOC_EXT:
        kind = "doc"

    return StagedItem(
        id=item_id,
        source_path=file_path,
        display_name=file_path.name,
        origin_archive=origin_archive,
        origin_path=origin_path,
        archive_subpath=archive_subpath,
        kind=kind,
        size=size,
        slot=slot,
        note=note,
        enabled=True,
    )


def _scan_directory_for_staged_items(
    root_dir: Path,
    *,
    origin_archive: str,
    origin_path: str = "",
    counter: list[int],
) -> list[StagedItem]:
    items: list[StagedItem] = []

    def _next_id(prefix: str) -> str:
        counter[0] += 1
        return f"{prefix}_{counter[0]}"

    def _walk(current: Path) -> None:
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return
        dirs = [c for c in children if c.is_dir() and c.name != "__MACOSX"]
        files = [
            c
            for c in children
            if c.is_file() and c.name.casefold() not in _IGNORED_STAGE_NAMES
        ]
        file_names_cf = {f.name.casefold() for f in files}

        if "screens.pup" in file_names_cf:
            items.append(
                StagedItem(
                    id=_next_id("pup"),
                    source_path=current,
                    display_name=current.name,
                    origin_archive=origin_archive,
                    origin_path=origin_path,
                    kind="pup_pack",
                    size=path_size(current),
                    note="PuP-Pack folder (screens.pup)",
                )
            )
            return

        if "altsound.csv" in file_names_cf:
            items.append(
                StagedItem(
                    id=_next_id("altsound"),
                    source_path=current,
                    display_name=current.name,
                    origin_archive=origin_archive,
                    origin_path=origin_path,
                    kind="altsound",
                    size=path_size(current),
                    note="AltSound folder (altsound.csv)",
                )
            )
            return

        if current.name.casefold().endswith(".ultradmd") and current != root_dir.parent:
            items.append(
                StagedItem(
                    id=_next_id("ultradmd"),
                    source_path=current,
                    display_name=current.name,
                    origin_archive=origin_archive,
                    origin_path=origin_path,
                    kind="ultradmd",
                    size=path_size(current),
                    note="UltraDMD asset folder",
                )
            )
            return

        for f in files:
            subpath = (
                f.parent.relative_to(root_dir).as_posix()
                if f.parent != root_dir
                else ""
            )
            items.append(
                _classify_single_file(
                    f,
                    item_id=_next_id("item"),
                    origin_archive=origin_archive,
                    origin_path=origin_path,
                    archive_subpath=subpath,
                    stop_root=root_dir,
                )
            )
        for d in dirs:
            _walk(d)

    _walk(root_dir)
    return items


def _safe_stage_dirname(stem: str, idx: int) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "archive"
    return f"{idx:02d}_{clean[:40]}"


def classify_staged_paths(
    paths: Sequence[Path],
    *,
    staging_root: Path,
    explicit_7z: Path | str | None = None,
) -> tuple[list[StagedItem], list[str]]:
    """Classify dropped/selected files, directories, and archives into ``StagedItem`` entries."""

    staging_root = Path(staging_root)
    items: list[StagedItem] = []
    warnings: list[str] = []
    counter = [0]

    def _next_id(prefix: str) -> str:
        counter[0] += 1
        return f"{prefix}_{counter[0]}"

    for idx, raw_path in enumerate(paths, start=1):
        path = Path(raw_path)
        if not path.exists():
            warnings.append(f"Staged path does not exist: {path}")
            continue
        if path.is_dir():
            items.extend(
                _scan_directory_for_staged_items(
                    path,
                    origin_archive="",
                    origin_path=str(path.resolve()),
                    counter=counter,
                )
            )
            continue
        if path.name.casefold() in _IGNORED_STAGE_NAMES:
            continue

        resolved_origin = str(path.resolve())
        ext = path.suffix.casefold()
        if ext in ARCHIVE_EXTENSIONS:
            if ext == ".zip" and _is_rom_only_zip(path):
                rom_bytes = path_size(path)
                items.append(
                    StagedItem(
                        id=_next_id("rom"),
                        source_path=path,
                        display_name=path.name,
                        origin_archive="",
                        origin_path=resolved_origin,
                        kind="rom",
                        size=rom_bytes,
                        note=(
                            "VPMU / large ROM zip (kept intact, not extracted)"
                            if rom_bytes >= 50 * 1024 * 1024
                            else "ROM zip (kept intact)"
                        ),
                    )
                )
                continue
            if _is_large_non_table_compressed_image(path):
                items.append(
                    StagedItem(
                        id=_next_id("rom"),
                        source_path=path,
                        display_name=path.name,
                        origin_archive="",
                        origin_path=resolved_origin,
                        kind="rom",
                        size=path_size(path),
                        note="Compressed ROM/disk image (kept intact, not extracted)",
                    )
                )
                continue
            extract_dir = staging_root / _safe_stage_dirname(path.stem, idx)
            if extract_dir.exists():
                shutil.rmtree(extract_dir, ignore_errors=True)
            try:
                extract_archive(path, extract_dir, explicit_7z=explicit_7z)
            except Exception as exc:
                warnings.append(f"Failed to extract {path.name}: {exc}")
                continue
            extracted_items = _scan_directory_for_staged_items(
                extract_dir,
                origin_archive=path.name,
                origin_path=resolved_origin,
                counter=counter,
            )
            if not extracted_items:
                warnings.append(f"Archive {path.name} contained no usable files.")
            items.extend(extracted_items)
            continue

        items.append(
            _classify_single_file(
                path,
                item_id=_next_id("item"),
                origin_path=resolved_origin,
            )
        )

    _reclassify_nix_referenced_items(items)
    _select_single_slot_defaults(items)
    return items, warnings


_SINGLE_SLOT_BACKGLASS_KINDS: frozenset[str] = frozenset({"directb2s", "b2s", "b2spro"})
_BG_3S_RE = re.compile(r"\b3[\s_-]*scr(?:een)?\b|\b3s\b|fulldmd")
_BG_2S_WIDE_RE = re.compile(r"\b2[\s_-]*scr(?:een)?[\s_-]*wide\b|\bwide\b")
_BG_2S_RE = re.compile(r"\b2[\s_-]*scr(?:een)?\b|\b2s\b")
_VPX_VR_ONLY_RE = re.compile(r"\bvr[\s_-]*only\b")


def _append_staged_note(item: StagedItem, extra: str) -> None:
    if not item.note:
        item.note = extra
    elif extra not in item.note:
        item.note = f"{item.note}; {extra}"


def _staged_item_label_cf(item: StagedItem) -> str:
    if item.archive_subpath:
        return f"{item.archive_subpath}/{item.display_name}".casefold()
    return item.display_name.casefold()


_PAREN_TAG_RE = re.compile(r"\(([^()]{2,40})\)")
_SCRIPT_B2S_SWITCH_RE = re.compile(
    r"(?i)(?:\bb2sname\b|\bdirectb2s\b|addoption\s*\([^)]*backglass|table\.option\s*\([^)]*backglass|getoption\s*\([^)]*backglass)"
)


def _script_selects_multi_backglasses(
    script: str, backglasses: Sequence[StagedItem]
) -> bool:
    """Return True if the table's VBScript selects between multiple named backglass files at runtime."""
    if not script or len(backglasses) < 2:
        return False
    # All variants must have distinct filenames to coexist in the table folder.
    names_cf = {it.display_name.casefold() for it in backglasses}
    if len(names_cf) < len(backglasses):
        return False
    low = script.casefold()

    # 1. Explicit match: >=2 backglass stems or full filenames appear in script
    stem_hits = 0
    for it in backglasses:
        stem_cf = Path(it.display_name).stem.casefold()
        name_cf = it.display_name.casefold()
        if (stem_cf and stem_cf in low) or (name_cf and name_cf in low):
            stem_hits += 1
    if stem_hits >= 2:
        return True

    # 2. Dynamic builder: script has a backglass option / B2SName switch AND >=2
    #    distinguishing parenthetical variant tags (e.g. "(2-screen wide)", "(3-screen)") appear in script
    if _SCRIPT_B2S_SWITCH_RE.search(script):
        tag_hits = 0
        for it in backglasses:
            tags = [m.group(1).strip().casefold() for m in _PAREN_TAG_RE.finditer(it.display_name)]
            if any(t and t in low for t in tags):
                tag_hits += 1
        if tag_hits >= 2:
            return True
    return False


def _select_single_slot_defaults(items: list[StagedItem]) -> None:
    """Keep only one best default enabled per single-slot destination group.

    Exception: when the table's VBScript dynamically selects between multiple named
    backglass files at runtime (e.g. F12 Table Options -> Backglass), keep all of
    them enabled with ``keep_original_name=True`` so VPX 10.9 can switch between them.
    """

    if not items:
        return

    backglasses = [it for it in items if it.kind in _SINGLE_SLOT_BACKGLASS_KINDS]
    if len(backglasses) > 1:
        is_vpmu = False
        vpx_script = ""
        for it in items:
            if it.kind == "vpx" and it.source_path.is_file():
                try:
                    script, _reason = extract_script(it.source_path, None)
                    if script:
                        vpx_script = script
                        if parse_script(script).uses_vpmu:
                            is_vpmu = True
                        break
                except Exception:
                    pass

        if _script_selects_multi_backglasses(vpx_script, backglasses):
            for bg_it in backglasses:
                bg_it.enabled = True
                bg_it.keep_original_name = True
                _append_staged_note(bg_it, "Script-selected backglass (original filename preserved)")
        else:
            def _bg_rank_key(it: StagedItem) -> tuple[int, int, str]:
                txt = f"{it.archive_subpath} {it.display_name}".casefold()
                is_3s = bool(_BG_3S_RE.search(txt))
                is_2s_wide = bool(_BG_2S_WIDE_RE.search(txt))
                is_2s = bool(_BG_2S_RE.search(txt)) and not is_2s_wide
                if is_vpmu:
                    if is_2s:
                        rank = 0
                    elif not is_3s and not is_2s_wide:
                        rank = 1
                    elif is_2s_wide:
                        rank = 2
                    else:
                        rank = 3
                else:
                    if is_3s:
                        rank = 0
                    elif not is_2s and not is_2s_wide:
                        rank = 1
                    elif is_2s:
                        rank = 2
                    else:
                        rank = 3
                ext_rank = 0 if it.kind == "b2spro" else 1
                return (rank, ext_rank, _staged_item_label_cf(it))

            ranked_bg = sorted(backglasses, key=_bg_rank_key)
            ranked_bg[0].enabled = True
            for alt in ranked_bg[1:]:
                alt.enabled = False
                _append_staged_note(alt, "Alternate backglass variant (unchecked - check to use instead)")

    vpx_items = [it for it in items if it.kind == "vpx"]
    if len(vpx_items) > 1:
        def _vpx_rank_key(it: StagedItem) -> tuple[int, str]:
            txt = f"{it.archive_subpath} {it.display_name}".casefold()
            is_vr_only = bool(_VPX_VR_ONLY_RE.search(txt))
            return (1 if is_vr_only else 0, _staged_item_label_cf(it))

        ranked_vpx = sorted(vpx_items, key=_vpx_rank_key)
        ranked_vpx[0].enabled = True
        for alt in ranked_vpx[1:]:
            alt.enabled = False
            _append_staged_note(alt, "Alternate variant (unchecked - check to use instead)")

    for single_kind in ("nix", "ini", "pov"):
        grp = [it for it in items if it.kind == single_kind]
        if len(grp) > 1:
            ranked_grp = sorted(grp, key=_staged_item_label_cf)
            ranked_grp[0].enabled = True
            for alt in ranked_grp[1:]:
                alt.enabled = False
                _append_staged_note(alt, "Alternate variant (unchecked - check to use instead)")


# ---------------------------------------------------------------------------
# 3. Downloads Folder Watcher
# ---------------------------------------------------------------------------


def default_downloads_dir() -> Path:
    """Return the user's default Downloads folder."""

    return Path.home() / "Downloads"


def _is_ignored_download_name(name: str) -> bool:
    low = name.casefold()
    if low in _IGNORED_DOWNLOAD_NAMES or low.startswith("~$") or low.startswith("."):
        return True
    return low.endswith(_IGNORED_DOWNLOAD_SUFFIXES)


class DownloadsWatcher:
    """Lightweight polling watcher that detects newly completed downloads."""

    def __init__(
        self,
        downloads_dir: Path | None = None,
        *,
        on_file_ready: Callable[[Path], None] | None = None,
        poll_interval: float = 1.5,
    ) -> None:
        self.downloads_dir = Path(downloads_dir) if downloads_dir is not None else default_downloads_dir()
        self.on_file_ready = on_file_ready
        self.poll_interval = max(0.05, float(poll_interval))
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._initial_snapshot: dict[str, tuple[int, int]] = {}
        self._pending: dict[str, tuple[int, int]] = {}
        self._reported: dict[str, tuple[int, int]] = {}
        self.detected_files: list[Path] = []

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _scan_dir(self) -> dict[str, tuple[Path, int, int]]:
        entries: dict[str, tuple[Path, int, int]] = {}
        if not self.downloads_dir.is_dir():
            return entries
        try:
            with os.scandir(self.downloads_dir) as it:
                for entry in it:
                    if _is_ignored_download_name(entry.name):
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    entries[entry.name] = (Path(entry.path), int(st.st_size), int(st.st_mtime_ns))
        except OSError:
            pass
        return entries

    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            self._stop_event.clear()
            snap = self._scan_dir()
            self._initial_snapshot = {name: (size, mtime) for name, (_p, size, mtime) in snap.items()}
            self._pending.clear()
            self._reported.clear()
            self._thread = threading.Thread(target=self._run_loop, name="DownloadsWatcher", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._lock:
            self._thread = None

    def poll_once(self) -> list[Path]:
        """Run one poll cycle (also useful for deterministic testing)."""

        current = self._scan_dir()
        newly_ready: list[Path] = []
        with self._lock:
            # Prune removed files from pending
            for vanished in [name for name in self._pending if name not in current]:
                del self._pending[vanished]

            for name, (fpath, size, mtime) in current.items():
                sig = (size, mtime)
                init_sig = self._initial_snapshot.get(name)
                if init_sig == sig:
                    continue
                if self._reported.get(name) == sig:
                    continue
                prev_sig = self._pending.get(name)
                if prev_sig is None:
                    self._pending[name] = sig
                    continue
                if prev_sig == sig:
                    # Both size and mtime remained stable across 2 consecutive polls.
                    # On Windows, Explorer pre-allocates full size for multi-GB copies (e.g. 7 GB VPMU ROMs);
                    # verify the writer has closed its handle before classifying.
                    if sys.platform == "win32" and os.access(fpath, os.W_OK):
                        try:
                            with open(fpath, "rb+"):
                                pass
                        except PermissionError:
                            self._pending[name] = sig
                            continue
                        except OSError:
                            pass
                    self._pending.pop(name, None)
                    self._reported[name] = sig
                    self._initial_snapshot[name] = sig
                    self.detected_files.append(fpath)
                    newly_ready.append(fpath)
                else:
                    self._pending[name] = sig

        for fpath in newly_ready:
            if self.on_file_ready is not None:
                try:
                    self.on_file_ready(fpath)
                except Exception:
                    pass
        return newly_ready

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            if self._stop_event.wait(self.poll_interval):
                break


# ---------------------------------------------------------------------------
# 4. Central ROM Repository Resolver
# ---------------------------------------------------------------------------


def _scan_zip_dir(directory: Path | None) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if directory is None or not directory.is_dir():
        return found
    try:
        for p in sorted(directory.iterdir(), key=lambda x: x.name.casefold()):
            if p.is_file() and p.suffix.casefold() == ".zip":
                found.setdefault(p.stem.casefold(), p)
    except OSError:
        pass
    return found


def _find_rom_zip_in_sibling_tables(
    tables_root: Path | None,
    stem_cf: str,
    *,
    exclude_dir: Path | None = None,
) -> Path | None:
    """Search sibling VPX 10.9 table folders under ``tables_root`` for ``pinmame/roms/<stem>.zip``."""

    if tables_root is None or not stem_cf:
        return None
    root = Path(tables_root)
    if not root.is_dir():
        return None
    excl_key = ""
    if exclude_dir is not None:
        try:
            excl_key = str(Path(exclude_dir).resolve()).casefold()
        except OSError:
            excl_key = str(exclude_dir).casefold()
    target_zip_name = f"{stem_cf}.zip"
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return None
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
            if excl_key:
                try:
                    if str(entry.resolve()).casefold() == excl_key:
                        continue
                except OSError:
                    if str(entry).casefold() == excl_key:
                        continue
            pm_dir = _find_child_ci(entry, "pinmame", want_dir=True)
            if pm_dir is None:
                continue
            roms_dir = _find_child_ci(pm_dir, "roms", want_dir=True)
            if roms_dir is None:
                continue
            cand = _find_child_ci(roms_dir, target_zip_name, want_dir=False)
            if cand is not None and cand.is_file():
                return cand
        except OSError:
            continue
    return None


def resolve_central_roms(
    rom: str,
    central_rom_dirs: Sequence[Path],
    *,
    table_dir: Path | None = None,
    staged_rom_stems: set[str] = frozenset(),
    source_vpinmame: Path | None = None,
    sibling_tables_root: Path | None = None,
) -> dict[str, Any]:
    """Resolve required ROM zip(s), split-set parents, and aliases against local & central ROM dirs."""

    rom_clean = clean_rom_name(rom)

    if not rom_clean:
        return {
            "rom": "",
            "required": [],
            "found_local": [],
            "found_central": [],
            "missing": [],
            "alias_entry": None,
        }

    local_pm_dir = (
        _find_child_ci(Path(table_dir), "pinmame", want_dir=True)
        if (table_dir is not None and Path(table_dir).is_dir())
        else None
    )
    local_roms_dir = (
        _find_child_ci(local_pm_dir, "roms", want_dir=True)
        if local_pm_dir is not None
        else None
    )
    local_zips = _scan_zip_dir(local_roms_dir)
    staged_cf = {
        (s[:-4] if s.casefold().endswith(".zip") else s).strip().casefold()
        for s in staged_rom_stems
        if s and s.strip()
    }

    central_zips: dict[str, Path] = {}
    for cdir in central_rom_dirs:
        for stem_cf, zpath in _scan_zip_dir(Path(cdir)).items():
            central_zips.setdefault(stem_cf, zpath)

    combined_zips: dict[str, Path] = {}
    combined_zips.update(central_zips)
    combined_zips.update(local_zips)

    aliases: dict[str, str] = dict(BUILTIN_VPM_ALIASES)
    clone_parents: dict[str, str] = {}
    gamelist_families: dict[str, tuple[str, bool]] = {}
    if source_vpinmame is not None and Path(source_vpinmame).is_dir():
        vpm_dir = Path(source_vpinmame)
        aliases = load_aliases(vpm_dir / "VPMAlias.txt")
        clone_parents = load_pinmame_clones(vpm_dir)
        gamelist_families = load_gamelist_families(vpm_dir)

    # Overlay existing table's local pinmame/alias.txt so upgrades recognize locally aliased ROMs
    if local_pm_dir is not None:
        local_alias_file = _find_child_ci(local_pm_dir, "alias.txt", want_dir=False)
        if local_alias_file is not None and local_alias_file.is_file():
            for raw_line in read_text(local_alias_file).splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "," not in line:
                    continue
                lhs, rhs = line.split(",", 1)
                lhs_c = clean_rom_name(lhs)
                rhs_c = clean_rom_name(rhs)
                if lhs_c and rhs_c:
                    aliases[lhs_c.casefold()] = rhs_c

    # Touch registry diagnostics helper cleanly (Windows HKCU overrides if present)
    _ = load_vpinmame_rom_registry()

    rom_cf = rom_clean.casefold()
    alias_entry: tuple[str, str] | None = None
    target_rom = rom_clean

    seen: set[str] = set()
    cur = rom_clean
    while cur.casefold() not in seen:
        seen.add(cur.casefold())
        nxt = aliases.get(cur.casefold())
        if nxt and nxt.casefold() not in seen:
            cur = nxt
            continue
        break

    if cur.casefold() != rom_cf:
        target_rom = cur
        alias_entry = (rom_clean, target_rom)
    elif (
        rom_cf not in local_zips
        and rom_cf not in staged_cf
        and rom_cf not in central_zips
    ):
        prefix_zip = select_prefix_rom_zip(
            rom_clean, combined_zips, gamelist_families=gamelist_families
        )
        if prefix_zip is not None:
            target_rom = prefix_zip.stem
            alias_entry = (rom_clean, target_rom)

    target_cf = target_rom.casefold()
    required_stems: list[str] = [target_rom]

    primary_zip = combined_zips.get(target_cf)
    if primary_zip is None and alias_entry is not None:
        # Fallback if only pre-alias zip exists
        primary_zip = combined_zips.get(rom_cf)
    if primary_zip is not None:
        for parent_path, _reason in split_set_parents(
            primary_zip,
            combined_zips,
            clone_parents=clone_parents,
            gamelist_families=gamelist_families,
        ):
            if parent_path.stem.casefold() not in {s.casefold() for s in required_stems}:
                required_stems.append(parent_path.stem)

    required: list[str] = []
    found_local: list[str] = []
    found_central: list[dict[str, str]] = []
    missing: list[str] = []

    for stem in required_stems:
        zip_name = f"{stem}.zip"
        required.append(zip_name)
        stem_cf = stem.casefold()
        if stem_cf in local_zips or stem_cf in staged_cf:
            found_local.append(zip_name)
        elif stem_cf in central_zips:
            found_central.append({"name": zip_name, "source": str(central_zips[stem_cf])})
        elif alias_entry is not None and stem_cf == target_cf and rom_cf in central_zips:
            # Copy pre-alias zip under the target alias zip name
            found_central.append({"name": zip_name, "source": str(central_zips[rom_cf])})
        else:
            sib_zip = _find_rom_zip_in_sibling_tables(
                sibling_tables_root, stem_cf, exclude_dir=table_dir
            )
            if sib_zip is None and alias_entry is not None and stem_cf == target_cf:
                sib_zip = _find_rom_zip_in_sibling_tables(
                    sibling_tables_root, rom_cf, exclude_dir=table_dir
                )
            if sib_zip is not None:
                found_central.append({"name": zip_name, "source": str(sib_zip)})
            else:
                missing.append(zip_name)

    return {
        "rom": rom_clean,
        "required": required,
        "found_local": found_local,
        "found_central": found_central,
        "missing": missing,
        "alias_entry": alias_entry,
    }


# ---------------------------------------------------------------------------
# 5. Canonical Folder Naming & Install / Upgrade Planner + Executor
# ---------------------------------------------------------------------------


def sanitize_folder_name(name: str) -> str:
    """Sanitize a table folder name for Windows & cross-platform filesystems."""

    cleaned = _ILLEGAL_WIN_CHARS_RE.sub(" ", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return "Untitled Table"
    if cleaned.upper() in _WIN_RESERVED_NAMES:
        cleaned = f"{cleaned}_Table"
    return cleaned


def suggest_folder_name(
    *,
    title: str = "",
    manufacturer: str = "",
    year: int | None = None,
    vpx_stem: str = "",
    library_sort: bool = False,
    title_sort_style: str = "",
) -> str:
    """Build canonical ``Table Name (Manufacturer Year)`` folder name."""

    base = (title or "").strip() or (vpx_stem or "").strip() or "Untitled Table"
    mfg = (manufacturer or "").strip()
    yr = int(year) if year is not None and int(year) > 0 else None

    already_has_paren = bool(_TRAILING_PAREN_YEAR_RE.search(base))
    if not already_has_paren and mfg and base.casefold().endswith(f"({mfg.casefold()})"):
        already_has_paren = True

    if already_has_paren:
        candidate = base
    elif mfg and yr is not None:
        candidate = f"{base} ({mfg} {yr})"
    elif mfg:
        candidate = f"{base} ({mfg})"
    elif yr is not None:
        candidate = f"{base} ({yr})"
    else:
        candidate = base

    style = (title_sort_style or "").strip().casefold()
    if library_sort or style == "library":
        candidate = format_info_title(candidate, "library")
    elif style == "strict":
        candidate = format_info_title(candidate, "strict")
    return sanitize_folder_name(candidate)


def extract_folder_variant_suffix(folder_name: str) -> str:
    """Return trailing ``[Variant]`` substring from ``folder_name``, or ``""`` if none."""

    match = _TRAILING_BRACKET_TAG_RE.search((folder_name or "").strip())
    if not match:
        return ""
    return re.sub(r"\s+", " ", match.group(1).strip())


def _sanitize_variant_tag(raw: str, *, fallback: str = "Variant") -> str:
    stripped = (raw or "").replace("[", "").replace("]", "").strip()
    cleaned = _ILLEGAL_WIN_CHARS_RE.sub(" ", stripped)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return fallback
    sanitized = sanitize_folder_name(cleaned).replace("[", "").replace("]", "").strip()
    return sanitized or fallback


_VARIANT_PHRASE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:\bb\s*&\s*w\b|\bblack\s+(?:and|&)\s+white\b|\bbnw\b)", re.IGNORECASE), "B&W Mod"),
    (re.compile(r"\bnight\s+mod\b", re.IGNORECASE), "Night Mod"),
    (re.compile(r"\bcolou?r\s+mod\b", re.IGNORECASE), "Color Mod"),
    (re.compile(r"\bupside[\s\-]+down\b", re.IGNORECASE), "Upside Down"),
    (re.compile(r"\bgold\b", re.IGNORECASE), "Gold"),
    (re.compile(r"\bluci\b", re.IGNORECASE), "LUCI"),
    (re.compile(r"\ble\b", re.IGNORECASE), "LE"),
    (re.compile(r"\bpro\b", re.IGNORECASE), "Pro"),
    (re.compile(r"\bpremium\b", re.IGNORECASE), "Premium"),
)
_VR_TOKEN_RE = re.compile(r"\bvr\b", re.IGNORECASE)
_HYBRID_TOKEN_RE = re.compile(r"\bhybrid\b", re.IGNORECASE)
_MOD_TOKEN_RE = re.compile(r"\bmod\b", re.IGNORECASE)


def suggest_variant_tag(
    *,
    comment: str = "",
    authors: Sequence[str] = (),
    features: Sequence[str] = (),
    vpx_stem: str = "",
    base_title: str = "",
) -> str:
    """Suggest a concise variant tag (without brackets) for side-by-side table installs."""

    clean_comment = (comment or "").strip()
    clean_stem = (vpx_stem or "").strip()
    clean_base = (base_title or "").strip()
    feat_low = {str(f).strip().casefold() for f in features if f is not None and str(f).strip()}
    is_hybrid = (
        "hybrid" in feat_low
        or bool(_HYBRID_TOKEN_RE.search(clean_comment))
        or bool(_HYBRID_TOKEN_RE.search(clean_stem))
    )

    def _matches(pattern: re.Pattern[str]) -> bool:
        if clean_comment and pattern.search(clean_comment):
            return True
        if clean_stem and pattern.search(clean_stem):
            if clean_base and pattern.search(clean_base):
                return False
            return True
        return False

    for pat, label in _VARIANT_PHRASE_RULES:
        if _matches(pat):
            return _sanitize_variant_tag(label)

    if not is_hybrid and ("vr" in feat_low or _matches(_VR_TOKEN_RE)):
        return _sanitize_variant_tag("VR")

    if _matches(_MOD_TOKEN_RE):
        return _sanitize_variant_tag("Mod")

    for author in authors:
        a_text = str(author or "").strip()
        if not a_text:
            continue
        a_clean = _sanitize_variant_tag(a_text, fallback="")
        if a_clean:
            trimmed = a_clean[:24].strip(" .")
            if trimmed:
                return trimmed

    return "Variant"


def suggest_unique_folder_name(
    dest_tables: Path,
    base_folder: str,
    *,
    variant_tag: str = "",
) -> str:
    """Return a non-colliding ``Table Name (Mfg Year) [Variant]`` folder name under ``dest_tables``."""

    dest_root = Path(dest_tables)
    stripped_base = _TRAILING_BRACKET_TAG_RE.sub("", (base_folder or "").strip()).strip()
    clean_base = sanitize_folder_name(stripped_base)
    tag = _sanitize_variant_tag(variant_tag or "Variant", fallback="Variant")

    existing_names: set[str] = set()
    if dest_root.is_dir():
        try:
            existing_names = {entry.name.casefold() for entry in dest_root.iterdir()}
        except OSError:
            existing_names = set()

    candidate = sanitize_folder_name(f"{clean_base} [{tag}]")
    if candidate.casefold() not in existing_names:
        return candidate

    idx = 2
    while True:
        numbered = sanitize_folder_name(f"{clean_base} [{tag} {idx}]")
        if numbered.casefold() not in existing_names:
            return numbered
        idx += 1


def _find_existing_table_dir(dest_tables: Path, folder_name: str) -> Path:
    exact = dest_tables / folder_name
    if exact.is_dir():
        return exact
    if dest_tables.is_dir():
        ci = _find_child_ci(dest_tables, folder_name, want_dir=True)
        if ci is not None:
            return ci
    return exact


def _list_vpx_files(table_dir: Path) -> list[Path]:
    if not table_dir.is_dir():
        return []
    try:
        return sorted(
            (p for p in table_dir.iterdir() if p.is_file() and p.suffix.casefold() == ".vpx"),
            key=lambda p: p.name.casefold(),
        )
    except OSError:
        return []


def _extract_vpx_inspection(vpx_path: Path | None) -> tuple[str, list[str], dict[str, str]]:
    if vpx_path is None or not vpx_path.is_file():
        return "", [], {}
    rom = ""
    pup_packs: list[str] = []
    vpx_info: dict[str, str] = {}
    try:
        vpx_info = read_vpx_table_info(vpx_path)
    except Exception:
        vpx_info = {}
    try:
        script, _reason = extract_script(vpx_path, None)
        if script:
            sinfo = parse_script(script)
            sel_rom, _src, _alt, _warn = select_script_rom(sinfo)
            rom = sel_rom or ""
            pup_packs = list(sinfo.pup_packs)
    except Exception:
        pass
    return rom, pup_packs, vpx_info


def _alias_exists(alias_path: Path, lhs_rom: str, rhs_rom: str | None = None) -> bool:
    if not alias_path.is_file():
        return False
    lhs_cf = lhs_rom.strip().casefold()
    rhs_cf = rhs_rom.strip().casefold() if rhs_rom is not None else None
    try:
        for raw in read_text(alias_path).splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "," not in line:
                continue
            cur_lhs, cur_rhs = line.split(",", 1)
            if cur_lhs.strip().casefold() != lhs_cf:
                continue
            if rhs_cf is None or cur_rhs.strip().casefold() == rhs_cf:
                return True
    except OSError:
        return False
    return False


def _upsert_alias_file(alias_path: Path, lhs_rom: str, rhs_rom: str) -> bool:
    """Append or update a ``lhs,rhs`` line in ``alias.txt`` without duplicate lhs entries."""

    lhs_clean = lhs_rom.strip()
    rhs_clean = rhs_rom.strip()
    if not lhs_clean or not rhs_clean:
        return False
    lhs_cf = lhs_clean.casefold()
    rhs_cf = rhs_clean.casefold()
    target_line = f"{lhs_clean},{rhs_clean}"

    existing_lines = read_text(alias_path).splitlines() if alias_path.is_file() else []
    new_lines: list[str] = []
    replaced = False
    changed = not alias_path.is_file()

    for raw in existing_lines:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "," in stripped:
            cur_lhs, cur_rhs = stripped.split(",", 1)
            if cur_lhs.strip().casefold() == lhs_cf:
                if not replaced:
                    if cur_rhs.strip().casefold() != rhs_cf or stripped != target_line:
                        changed = True
                    new_lines.append(target_line)
                    replaced = True
                else:
                    changed = True
                continue
        new_lines.append(raw.rstrip("\r\n"))

    if not replaced:
        new_lines.append(target_line)
        changed = True

    if not changed:
        return False

    payload = ("\r\n".join(new_lines) + "\r\n").encode("ascii", errors="replace")
    _atomic_write_bytes(alias_path, payload)
    return True


def _remove_alias_lhs(alias_path: Path, lhs_rom: str) -> bool:
    """Remove an existing ``lhs,...`` line from ``alias.txt``, preserving other lines."""

    lhs_clean = (lhs_rom or "").strip()
    if not lhs_clean or not alias_path.is_file():
        return False
    lhs_cf = lhs_clean.casefold()
    try:
        existing_lines = read_text(alias_path).splitlines()
    except OSError:
        return False

    new_lines: list[str] = []
    removed = False
    for raw in existing_lines:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "," in stripped:
            cur_lhs, _cur_rhs = stripped.split(",", 1)
            if cur_lhs.strip().casefold() == lhs_cf:
                removed = True
                continue
        new_lines.append(raw.rstrip("\r\n"))

    if not removed:
        return False

    if not any(line.strip() for line in new_lines):
        alias_path.unlink(missing_ok=True)
        return True

    payload = ("\r\n".join(new_lines) + "\r\n").encode("ascii", errors="replace")
    _atomic_write_bytes(alias_path, payload)
    return True


def sync_rom_alias_assets(dest_dir: Path, script_rom: str, target_rom: str) -> list[str]:
    """Mirror colorization (Serum/VNI), NVRAM, CFG, AltSound, and PuP-Pack from ``target_rom`` to ``script_rom``.

    VPX 10.9's ``libpinmame`` loads ``pinmame/roms/<target_rom>.zip`` via ``alias.txt``
    (``<script_rom>,<target_rom>``), but still broadcasts ``gameId = "pinmame::<script_rom>"``
    to VNI/Serum/AltSound/PuP plugins and saves NVRAM/CFG under ``<script_rom>``. Mirroring
    existing ``<target_rom>`` assets (and renaming an aliased ``pupvideos/<target_rom>/`` pack
    in place) ensures colorized DMDs, high scores, and PuP-Pack music/videos work immediately
    without modifying the ``.vpx`` script.
    """

    lhs = (script_rom or "").strip()
    rhs = (target_rom or "").strip()
    if not dest_dir.is_dir() or not lhs or not rhs or lhs.casefold() == rhs.casefold():
        return []

    lhs_cf = lhs.casefold()
    rhs_cf = rhs.casefold()
    mirrored: list[str] = []

    pm_dir = _find_child_ci(dest_dir, "pinmame", want_dir=True)
    altcolor_dir = (
        _find_child_ci(pm_dir, "altcolor", want_dir=True) if pm_dir is not None else None
    )

    # 1) Serum (.cROMc): serum/<rhs>/ or pinmame/altcolor/<rhs>/ -> serum/<lhs>/<lhs>.cROMc
    serum_root = _find_child_ci(dest_dir, "serum", want_dir=True)
    serum_src_dirs: list[Path] = []
    for base in (serum_root, altcolor_dir):
        if base is not None:
            cand = _find_child_ci(base, rhs, want_dir=True)
            if cand is not None:
                serum_src_dirs.append(cand)
    serum_dst_dir = (
        (_find_child_ci(serum_root, lhs, want_dir=True) if serum_root is not None else None)
        or (dest_dir / "serum" / lhs)
    )
    existing_lhs_cromc = (
        _find_child_ci(serum_dst_dir, f"{lhs}.cROMc", want_dir=False)
        if serum_dst_dir.is_dir()
        else None
    )
    if existing_lhs_cromc is None:
        for sdir in serum_src_dirs:
            try:
                cromc_files = sorted(
                    (
                        p
                        for p in sdir.iterdir()
                        if p.is_file() and p.suffix.casefold() == ".cromc"
                    ),
                    key=lambda p: (0 if p.stem.casefold() == rhs_cf else 1, p.name.casefold()),
                )
            except OSError:
                cromc_files = []
            if cromc_files:
                dst_file = serum_dst_dir / f"{lhs}.cROMc"
                _atomic_copy_file(cromc_files[0], dst_file)
                mirrored.append(f"serum/{lhs}/{dst_file.name}")
                break

    # 2) VNI (.pal + optional .vni): vni/<rhs>/ or pinmame/altcolor/<rhs>/ -> vni/<lhs>/<lhs>.{pal,vni}
    vni_root = _find_child_ci(dest_dir, "vni", want_dir=True)
    vni_src_dirs: list[Path] = []
    for base in (vni_root, altcolor_dir):
        if base is not None:
            cand = _find_child_ci(base, rhs, want_dir=True)
            if cand is not None:
                vni_src_dirs.append(cand)
    vni_dst_dir = (
        (_find_child_ci(vni_root, lhs, want_dir=True) if vni_root is not None else None)
        or (dest_dir / "vni" / lhs)
    )
    existing_lhs_pal = (
        (
            _find_child_ci(vni_dst_dir, f"{lhs}.pal", want_dir=False)
            or _find_child_ci(vni_dst_dir, "pin2dmd.pal", want_dir=False)
        )
        if vni_dst_dir.is_dir()
        else None
    )
    if existing_lhs_pal is None:
        for vdir in vni_src_dirs:
            src_pal = (
                _find_child_ci(vdir, f"{rhs}.pal", want_dir=False)
                or _find_child_ci(vdir, "pin2dmd.pal", want_dir=False)
            )
            if src_pal is None:
                try:
                    pals = sorted(
                        (p for p in vdir.iterdir() if p.is_file() and p.suffix.casefold() == ".pal"),
                        key=lambda p: p.name.casefold(),
                    )
                    src_pal = pals[0] if pals else None
                except OSError:
                    src_pal = None
            if src_pal is not None:
                dst_pal = vni_dst_dir / f"{lhs}.pal"
                _atomic_copy_file(src_pal, dst_pal)
                mirrored.append(f"vni/{lhs}/{dst_pal.name}")
                src_vni = (
                    _find_child_ci(vdir, f"{rhs}.vni", want_dir=False)
                    or _find_child_ci(vdir, "pin2dmd.vni", want_dir=False)
                )
                if src_vni is None:
                    try:
                        vnis = sorted(
                            (p for p in vdir.iterdir() if p.is_file() and p.suffix.casefold() == ".vni"),
                            key=lambda p: p.name.casefold(),
                        )
                        src_vni = vnis[0] if vnis else None
                    except OSError:
                        src_vni = None
                if src_vni is not None:
                    dst_vni = vni_dst_dir / f"{lhs}.vni"
                    _atomic_copy_file(src_vni, dst_vni)
                    mirrored.append(f"vni/{lhs}/{dst_vni.name}")
                break

    # 3) PinMAME NVRAM and CFG (<rhs>.nv/.cfg -> <lhs>.nv/.cfg if missing)
    if pm_dir is not None:
        for sub_name, ext in (("nvram", ".nv"), ("cfg", ".cfg")):
            sub = _find_child_ci(pm_dir, sub_name, want_dir=True)
            if sub is None:
                continue
            src_f = _find_child_ci(sub, f"{rhs}{ext}", want_dir=False)
            dst_existing = _find_child_ci(sub, f"{lhs}{ext}", want_dir=False)
            if src_f is not None and dst_existing is None:
                dst_f = sub / f"{lhs}{ext}"
                _atomic_copy_file(src_f, dst_f)
                mirrored.append(f"pinmame/{sub_name}/{dst_f.name}")

    # 4) AltSound (altsound/<rhs>/ -> altsound/<lhs>/ if missing)
    as_root = _find_child_ci(dest_dir, "altsound", want_dir=True)
    if as_root is not None:
        src_as = _find_child_ci(as_root, rhs, want_dir=True)
        dst_as_existing = _find_child_ci(as_root, lhs, want_dir=True)
        if src_as is not None and dst_as_existing is None:
            dst_as = as_root / lhs
            _copy_dir_tree_atomic(src_as, dst_as)
            mirrored.append(f"altsound/{lhs}/")

    # 5) PuP-Pack (pupvideos/<rhs>/ -> pupvideos/<lhs>/ via instant in-place rename;
    #    replaces a synthetic migrator FullDMD folder at <lhs> if one was generated)
    pup_root = _find_child_ci(dest_dir, "pupvideos", want_dir=True)
    if pup_root is not None:
        src_pup = _find_child_ci(pup_root, rhs, want_dir=True)
        if src_pup is not None and _find_child_ci(src_pup, FULLDMD_PUP_MARKER, want_dir=False) is None:
            dst_pup_existing = _find_child_ci(pup_root, lhs, want_dir=True)
            dst_pup = pup_root / lhs
            if dst_pup_existing is None:
                try:
                    src_pup.rename(dst_pup)
                    mirrored.append(f"pupvideos/{lhs}/ (renamed from {src_pup.name}/)")
                except OSError:
                    pass
            elif _find_child_ci(dst_pup_existing, FULLDMD_PUP_MARKER, want_dir=False) is not None:
                try:
                    shutil.rmtree(dst_pup_existing)
                    src_pup.rename(dst_pup)
                    mirrored.append(
                        f"pupvideos/{lhs}/ (renamed from {src_pup.name}/, replaced synthetic FullDMD)"
                    )
                except OSError:
                    pass

    return mirrored


def _shares_rom_prefix(cand: str, script_rom: str) -> bool:
    a = cand.strip().casefold()
    b = script_rom.strip().casefold()
    if not a or not b or a == b:
        return False
    if len(b) >= 3 and a.startswith(b):
        return True
    if len(a) >= 3 and b.startswith(a):
        return True
    if "_" in a and "_" in b:
        a_pre = a.split("_", 1)[0]
        b_pre = b.split("_", 1)[0]
        if a_pre == b_pre and len(a_pre) >= 3:
            return True
    cp_len = 0
    limit = min(len(a), len(b))
    while cp_len < limit and a[cp_len] == b[cp_len]:
        cp_len += 1
    if cp_len >= 3 and ("_" in a[:cp_len] or cp_len >= 4):
        return True
    return False


def _collect_local_color_rom_names(dest_dir: Path | None) -> list[str]:
    """Return subfolder names under ``serum/``, ``vni/``, and ``pinmame/altcolor/`` containing color files."""

    if dest_dir is None or not dest_dir.is_dir():
        return []
    color_exts = {".cromc", ".crz", ".pal", ".vni", ".pac"}
    roots: list[Path] = []
    for sub_name in ("serum", "vni"):
        sub_dir = _find_child_ci(dest_dir, sub_name, want_dir=True)
        if sub_dir is not None:
            roots.append(sub_dir)
    pinmame_dir = _find_child_ci(dest_dir, "pinmame", want_dir=True)
    if pinmame_dir is not None:
        altcolor_dir = _find_child_ci(pinmame_dir, "altcolor", want_dir=True)
        if altcolor_dir is not None:
            roots.append(altcolor_dir)
    names: list[str] = []
    for root in roots:
        try:
            for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
                if not entry.is_dir():
                    continue
                try:
                    has_asset = any(
                        f.is_file() and f.suffix.casefold() in color_exts
                        for f in entry.iterdir()
                    )
                except OSError:
                    has_asset = False
                if has_asset:
                    names.append(entry.name)
        except OSError:
            pass
    return names


def list_rom_variant_candidates(
    dest_dir: Path | None,
    script_rom: str,
    existing_info: dict[str, Any] | None = None,
    central_rom_dirs: Sequence[Path] = (),
) -> list[str]:
    """List related ROM variant names ordered by local colorized, local zips, then central zips."""

    script_clean = (script_rom or "").strip()
    if not script_clean:
        return []
    script_cf = script_clean.casefold()

    color_bucket: list[str] = []
    local_zip_bucket: list[str] = []
    local_meta_bucket: list[str] = []
    central_zip_bucket: list[str] = []

    def _valid_cand(name: str) -> str:
        clean = (name or "").strip()
        if not clean or clean.casefold() == script_cf:
            return ""
        if not _shares_rom_prefix(clean, script_clean):
            return ""
        return clean

    if dest_dir is not None and dest_dir.is_dir():
        for cname in _collect_local_color_rom_names(dest_dir):
            cand = _valid_cand(cname)
            if cand:
                color_bucket.append(cand)

        pinmame_dir = _find_child_ci(dest_dir, "pinmame", want_dir=True)
        roms_dir = (
            _find_child_ci(pinmame_dir, "roms", want_dir=True)
            if pinmame_dir is not None
            else None
        )
        for _stem_cf, zpath in _scan_zip_dir(roms_dir).items():
            cand = _valid_cand(zpath.stem)
            if cand:
                local_zip_bucket.append(cand)

        alias_path = (
            _find_child_ci(pinmame_dir, "alias.txt", want_dir=False)
            if pinmame_dir is not None
            else None
        )
        if alias_path is not None:
            try:
                for raw in read_text(alias_path).splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "," not in line:
                        continue
                    lhs, rhs = line.split(",", 1)
                    if lhs.strip().casefold() == script_cf:
                        cand = _valid_cand(rhs)
                        if cand:
                            local_meta_bucket.append(cand)
            except OSError:
                pass

    info_rom = _valid_cand(str((existing_info or {}).get("rom") or ""))
    if info_rom:
        local_meta_bucket.append(info_rom)

    for cdir in central_rom_dirs:
        for _stem_cf, zpath in _scan_zip_dir(Path(cdir)).items():
            cand = _valid_cand(zpath.stem)
            if cand:
                central_zip_bucket.append(cand)

    ordered: list[str] = []
    seen: set[str] = set()
    for bucket in (color_bucket, local_zip_bucket, local_meta_bucket, central_zip_bucket):
        for item in sorted(bucket, key=lambda s: s.casefold()):
            cf = item.casefold()
            if cf not in seen:
                seen.add(cf)
                ordered.append(item)
    return ordered


def _detect_existing_rom_variant(
    dest_dir: Path,
    script_rom: str,
    existing_info: dict[str, Any],
) -> dict[str, Any] | None:
    """Detect if an existing table uses a colorized/variant ROM related to ``script_rom``."""

    script_clean = (script_rom or "").strip()
    if not dest_dir.is_dir() or not script_clean:
        return None
    script_cf = script_clean.casefold()

    candidates: dict[str, str] = {}
    color_cands: set[str] = set()
    zip_cands: set[str] = set()
    alias_cands: set[str] = set()

    def _add_cand(name: str, *, prefer_case: bool = False) -> str:
        clean = (name or "").strip()
        if not clean:
            return ""
        cf = clean.casefold()
        if cf == script_cf:
            return ""
        if prefer_case or cf not in candidates:
            candidates[cf] = clean
        return cf

    # 1) existing_info.get("rom")
    info_rom = str((existing_info or {}).get("rom") or "").strip()
    info_rom_cf = _add_cand(info_rom)

    # 2) Subfolder names under dest_dir/serum, dest_dir/vni, and dest_dir/pinmame/altcolor
    all_color_names = _collect_local_color_rom_names(dest_dir)
    has_script_color = any(cname.strip().casefold() == script_cf for cname in all_color_names)
    for cname in all_color_names:
        cf = _add_cand(cname, prefer_case=True)
        if cf:
            color_cands.add(cf)

    # 3) Zip stems under dest_dir/pinmame/roms
    pinmame_dir = _find_child_ci(dest_dir, "pinmame", want_dir=True)
    roms_dir = (
        _find_child_ci(pinmame_dir, "roms", want_dir=True)
        if pinmame_dir is not None
        else None
    )
    local_zips = _scan_zip_dir(roms_dir)
    has_script_zip = script_cf in local_zips
    for stem_cf, zpath in local_zips.items():
        if stem_cf == script_cf:
            continue
        cf = _add_cand(zpath.stem, prefer_case=True)
        if cf:
            zip_cands.add(cf)

    # 4) Target ROM already mapped from script_rom in dest_dir/pinmame/alias.txt
    alias_path = (
        _find_child_ci(pinmame_dir, "alias.txt", want_dir=False)
        if pinmame_dir is not None
        else None
    )
    if alias_path is not None:
        try:
            for raw in read_text(alias_path).splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "," not in line:
                    continue
                lhs, rhs = line.split(",", 1)
                if lhs.strip().casefold() == script_cf:
                    cf = _add_cand(rhs)
                    if cf:
                        alias_cands.add(cf)
        except OSError:
            pass

    scored: list[tuple[tuple[int, int, int, int, int, int, str], str, bool, bool]] = []
    for cf, orig_name in candidates.items():
        has_color = cf in color_cands
        has_zip = cf in zip_cands
        in_info = cf == info_rom_cf
        in_alias = cf in alias_cands
        prefix_ok = _shares_rom_prefix(orig_name, script_clean)
        if not (prefix_ok or (has_color and has_zip) or in_alias):
            continue
        # Avoid false positives on PinMAME split-set parent ROMs (e.g. frpwr_l6.zip alongside frpwr_l7.zip):
        # only suggest an alias when there is an unmirrored colorization, a missing script ROM zip,
        # or an existing explicit alias entry.
        qualifies = (
            (has_color and not has_script_color)
            or (not has_script_zip and has_zip)
            or in_alias
        )
        if not qualifies:
            continue
        rank = (
            1 if (has_color and has_zip) else 0,
            1 if in_info else 0,
            1 if has_color else 0,
            1 if has_zip else 0,
            1 if in_alias else 0,
            1 if prefix_ok else 0,
            cf,
        )
        scored.append((rank, orig_name, has_color, has_zip))

    if not scored:
        return None

    scored.sort(key=lambda item: item[0], reverse=True)
    _best_rank, best_cand, has_color, has_zip = scored[0]
    if has_color:
        reason = (
            f"Colorization for '{best_cand}' found while .vpx requests '{script_clean}'"
        )
    elif not has_script_zip:
        reason = (
            f"'{script_clean}.zip' is missing while variant ROM '{best_cand}.zip' is present"
        )
    else:
        reason = (
            f"Existing table aliases '{script_clean}' to '{best_cand}'"
        )
    return {
        "script_rom": script_clean,
        "existing_rom": best_cand,
        "alias_line": f"{script_clean},{best_cand}",
        "has_colorization": bool(has_color),
        "has_rom_zip": bool(has_zip),
        "reason": reason,
    }


def _prev_versions_dir(dest_tables: Path, folder_name: str) -> Path:
    return dest_tables.parent / "_previous_versions" / folder_name


def _resolve_preserved_base_vpx(
    dest_tables: Path,
    folder_name: str,
    base_file_ref: str,
) -> Path | None:
    if not base_file_ref:
        return None
    ref_path = Path(base_file_ref)
    if ref_path.is_file():
        return ref_path
    cand = _prev_versions_dir(dest_tables, folder_name) / ref_path.name
    if cand.is_file():
        return cand
    return None


def _check_planned_path_lengths(
    actions: Sequence[dict[str, Any]],
    dest_dir: Path,
) -> list[str]:
    offending = 0
    max_len = 0
    longest_rel = ""

    def _inspect_file(dest_path: Path) -> None:
        nonlocal offending, max_len, longest_rel
        eff_len = max(len(str(dest_path)), len(str(_temp_sibling_path(dest_path))))
        parent_len = len(str(dest_path.parent))
        if eff_len >= WINDOWS_MAX_PATH or parent_len >= WINDOWS_MAX_DIR_PATH:
            offending += 1
            reported = max(eff_len, parent_len)
            if reported > max_len:
                max_len = reported
                try:
                    longest_rel = str(dest_path.relative_to(dest_dir))
                except ValueError:
                    longest_rel = str(dest_path)

    for act in actions:
        dest_str = str(act.get("dest") or "")
        if not dest_str:
            continue
        dest_path = Path(dest_str)
        src_str = str(act.get("source") or "")
        src_path = Path(src_str) if src_str else None
        if src_path is not None and src_path.is_dir():
            has_files = False
            try:
                for root_str, _dirs, files in os.walk(src_path):
                    rel_root = os.path.relpath(root_str, src_path)
                    for fn in files:
                        has_files = True
                        rel = fn if rel_root == "." else os.path.join(rel_root, fn)
                        _inspect_file(dest_path / rel)
            except OSError:
                pass
            if not has_files and len(str(dest_path)) >= WINDOWS_MAX_DIR_PATH:
                offending += 1
                if len(str(dest_path)) > max_len:
                    max_len = len(str(dest_path))
                    longest_rel = dest_path.name
        else:
            _inspect_file(dest_path)

    if offending > 0:
        return [format_path_length_warning(offending, max_len, longest_rel)]
    return []


def _resolve_vps_sync_metadata(
    meta: dict[str, Any],
    *,
    folder_name: str,
    info_exists: bool,
    sync_fields: Sequence[str] | None,
    fill_blank_only: bool,
) -> dict[str, Any]:
    """Resolve optional VPS metadata fields for .info and Popper writes."""
    raw_title = str(meta.get("title") or "").strip()
    title_style = str(meta.get("title_sort_style") or "preserve").strip() or "preserve"
    raw_authors = list(meta.get("authors") or ())
    raw_mfr = str(meta.get("manufacturer") or "").strip()
    raw_year = meta.get("year")
    raw_ipdb = str(meta.get("ipdb_id") or "").strip()
    raw_type = str(meta.get("game_type") or meta.get("type") or "").strip()
    raw_theme = str(meta.get("theme") or "").strip()
    raw_designer = str(meta.get("designer") or "").strip()
    raw_players = meta.get("players")
    raw_tags = list(meta.get("tags") or meta.get("features") or ())

    # On brand-new installs where .info doesn't exist yet, or when sync_fields is None,
    # write all available metadata.
    if (not info_exists) or sync_fields is None:
        eff_title = raw_title or folder_name
        return {
            "info_title": eff_title,
            "popper_title": format_info_title(eff_title, title_style) if eff_title else "",
            "update_display": bool(
                sync_fields is not None
                and "title" in set(normalize_vps_sync_fields(sync_fields))
                and raw_title
            ),
            "authors": raw_authors,
            "manufacturer": raw_mfr,
            "year": raw_year,
            "ipdb_id": raw_ipdb,
            "game_type": raw_type,
            "theme": raw_theme,
            "designer": raw_designer,
            "players": raw_players,
            "tags": raw_tags,
            "fill_blank_only": bool(fill_blank_only),
        }

    enabled = set(normalize_vps_sync_fields(sync_fields))
    sync_title = raw_title if "title" in enabled else ""
    return {
        "info_title": sync_title,
        "popper_title": format_info_title(sync_title, title_style) if sync_title else "",
        "update_display": bool(sync_title),
        "authors": raw_authors if "authors" in enabled else [],
        "manufacturer": raw_mfr if "manufacturer" in enabled else "",
        "year": raw_year if "year" in enabled else None,
        "ipdb_id": raw_ipdb if "ipdb" in enabled else "",
        "game_type": raw_type if "type" in enabled else "",
        "theme": raw_theme if "theme" in enabled else "",
        "designer": raw_designer if "designer" in enabled else "",
        "players": raw_players if "players" in enabled else None,
        "tags": raw_tags if "features" in enabled else [],
        "fill_blank_only": bool(fill_blank_only),
    }


def plan_imported_files_cleanup(
    active_items: Sequence[StagedItem],
    *,
    action: str = "keep",
    archive_dir: Path | str | None = None,
    downloads_dir: Path | str | None = None,
    protected_roots: Sequence[Path | str] = (),
) -> tuple[list[dict[str, Any]], list[str]]:
    """Plan post-install archive or delete actions for original imported files/archives."""

    eff_action = normalize_imported_files_action(action)
    if eff_action == "keep" or not active_items:
        return [], []

    resolved_protected: list[Path] = []
    for root_raw in protected_roots:
        s = str(root_raw or "").strip()
        if not s:
            continue
        try:
            resolved_protected.append(Path(s).resolve())
        except OSError:
            continue

    archive_raw = str(archive_dir or "").strip()
    downloads_raw = str(downloads_dir or "").strip()
    cleanup_actions: list[dict[str, Any]] = []
    cleanup_warnings: list[str] = []
    seen_origins: set[str] = set()

    for it in active_items:
        raw_origin = str(getattr(it, "origin_path", "") or "").strip()
        if not raw_origin:
            continue
        try:
            src_path = Path(raw_origin).resolve()
        except OSError:
            continue
        if not src_path.exists():
            continue
        key = str(src_path).casefold()
        if key in seen_origins:
            continue
        seen_origins.add(key)

        if any(is_inside(src_path, prot) for prot in resolved_protected):
            cleanup_warnings.append(
                f"Skipped imported file cleanup for protected path: {src_path.name}"
            )
            continue

        if eff_action == "archive":
            if archive_raw:
                target_dir = Path(archive_raw)
            elif downloads_raw:
                target_dir = Path(downloads_raw) / "_imported_archive"
            else:
                target_dir = src_path.parent / "_imported_archive"
            if is_inside(src_path, target_dir):
                continue
            cleanup_actions.append(
                {
                    "action": "ARCHIVE_IMPORT",
                    "source": str(src_path),
                    "dest": str(target_dir / src_path.name),
                    "is_dir": src_path.is_dir(),
                    "note": f"Move imported {src_path.name} to archive",
                }
            )
        elif eff_action == "delete":
            cleanup_actions.append(
                {
                    "action": "DELETE_IMPORT",
                    "source": str(src_path),
                    "dest": "",
                    "is_dir": src_path.is_dir(),
                    "note": f"Delete imported {src_path.name}",
                }
            )

    return cleanup_actions, cleanup_warnings


def plan_table_install(
    dest_tables: Path,
    staged_items: Sequence[StagedItem],
    *,
    folder_name: str = "",
    keep_original_vpx_name: bool = True,
    existing_folder: str = "",
    base_vpx_override: Path | None = None,
    vps_meta: dict[str, Any] | None = None,
    central_rom_dirs: Sequence[Path] = (),
    popper_db: Path | None = None,
    popper_media: Path | None = None,
    update_popper: bool = True,
    popper_playlists: Sequence[int] = (),
    sync_media_to_popper: bool = True,
    pac_key: str = "",
    explicit_7z: Path | str | None = None,
    preserve_existing_rom: bool = True,
    rom_alias_target: str = "",
    title_sort_style: str = "preserve",
    library_sort_tables: bool = False,
    sync_fields: Sequence[str] | None = None,
    fill_blank_only: bool = False,
    hardlink_media: bool = False,
    allow_upgrade_existing: bool | None = None,
    imported_files_action: str = "keep",
    import_archive_dir: Path | str | None = None,
    downloads_dir: Path | str | None = None,
    protected_roots: Sequence[Path | str] = (),
    _allow_posix_hardlink: bool = False,
) -> dict[str, Any]:
    """Build a dry-run install/upgrade/VPU-patch plan for a VPX 10.9 table folder."""

    _ = explicit_7z  # retained in signature for parity with UI/CLI calls
    dest_tables = Path(dest_tables)
    active = [it for it in staged_items if it.enabled]
    meta = dict(vps_meta or {})
    warnings: list[str] = []

    staged_vpx_items = [it for it in active if it.kind == "vpx"]
    staged_dif_items = [it for it in active if it.kind == "vpu_patch"]
    staged_vpx = staged_vpx_items[0] if staged_vpx_items else None
    staged_dif = staged_dif_items[0] if staged_dif_items else None
    if len(staged_vpx_items) > 1:
        warnings.append(
            f"Multiple .vpx files staged ({len(staged_vpx_items)}); using {staged_vpx.display_name}."
        )
    if len(staged_dif_items) > 1:
        warnings.append(
            f"Multiple .dif VPU patches staged ({len(staged_dif_items)}); using {staged_dif.display_name}."
        )

    # Determine initial folder name
    norm_sort_style = (title_sort_style or "preserve").strip().casefold()
    eff_lib_sort = bool(library_sort_tables) or norm_sort_style == "library"
    if existing_folder.strip():
        resolved_folder = existing_folder.strip()
    elif folder_name.strip():
        resolved_folder = sanitize_folder_name(folder_name)
    elif meta.get("title") or meta.get("name"):
        resolved_folder = suggest_folder_name(
            title=str(meta.get("title") or meta.get("name") or ""),
            manufacturer=str(meta.get("manufacturer") or ""),
            year=meta.get("year"),
            vpx_stem=(
                staged_vpx.source_path.stem
                if staged_vpx is not None
                else (staged_dif.source_path.stem if staged_dif is not None else "")
            ),
            library_sort=eff_lib_sort,
            title_sort_style=norm_sort_style,
        )
    else:
        fallback_stem = (
            staged_vpx.source_path.stem
            if staged_vpx is not None
            else (
                staged_dif.source_path.stem
                if staged_dif is not None
                else (Path(active[0].display_name).stem if active else "Untitled Table")
            )
        )
        if eff_lib_sort:
            fallback_stem = format_info_title(fallback_stem, "library")
        elif norm_sort_style == "strict":
            fallback_stem = format_info_title(fallback_stem, "strict")
        resolved_folder = sanitize_folder_name(fallback_stem)

    dest_dir = _find_existing_table_dir(dest_tables, resolved_folder)
    resolved_folder = dest_dir.name
    existing_vpx_list = _list_vpx_files(dest_dir)
    existing_has_content = dest_dir.is_dir() and (bool(existing_vpx_list) or any(dest_dir.iterdir()))
    blocked_by_collision = False
    folder_collision: dict[str, str] | None = None
    if allow_upgrade_existing is False and existing_has_content and not existing_folder.strip():
        is_upgrade = False
        blocked_by_collision = True
        vtag = suggest_variant_tag(
            comment=str(meta.get("comment") or ""),
            authors=list(meta.get("authors") or ()),
            features=list(meta.get("features") or ()),
            vpx_stem=(staged_vpx.source_path.stem if staged_vpx is not None else ""),
            base_title=str(meta.get("title") or meta.get("name") or ""),
        )
        suggested_variant_folder = suggest_unique_folder_name(
            dest_tables, resolved_folder, variant_tag=vtag
        )
        folder_collision = {
            "existing_folder": dest_dir.name,
            "existing_vpx": existing_vpx_list[0].name if existing_vpx_list else "",
            "suggested_variant_tag": vtag,
            "suggested_variant_folder": suggested_variant_folder,
        }
        warnings.append(
            f"Folder '{dest_dir.name}' already exists. Choose a variant folder name "
            f"(e.g. '{suggested_variant_folder}') to install side-by-side, or switch to Upgrade mode."
        )
    else:
        is_upgrade = existing_has_content

    info_path = dest_dir / f"{resolved_folder}.info"
    existing_info = read_info_vps_fields(info_path) if info_path.is_file() else {}

    # Inspect VPX (staged or existing or override) for ROM, PuP, and embedded TableInfo
    inspect_vpx: Path | None = None
    if staged_vpx is not None:
        inspect_vpx = staged_vpx.source_path
    elif base_vpx_override is not None and Path(base_vpx_override).is_file():
        inspect_vpx = Path(base_vpx_override)
    elif existing_vpx_list:
        exact_vpx = next(
            (p for p in existing_vpx_list if p.stem.casefold() == resolved_folder.casefold()),
            existing_vpx_list[0],
        )
        inspect_vpx = exact_vpx

    script_rom, script_pups, vpx_table_info = _extract_vpx_inspection(inspect_vpx)

    # Resolve VPU patch base if .dif is staged
    vpu_patch_info: dict[str, Any] | None = None
    base_vpx_path: Path | None = None
    base_vpx_source_kind = ""
    if staged_dif is not None:
        dif_path = staged_dif.source_path
        est_base_size = estimate_base_size(dif_path)
        if staged_vpx is not None and staged_vpx.source_path.is_file():
            base_vpx_path = staged_vpx.source_path
            base_vpx_source_kind = "staged"
        elif base_vpx_override is not None and Path(base_vpx_override).is_file():
            base_vpx_path = Path(base_vpx_override)
            base_vpx_source_kind = "override"
        else:
            preserved = _resolve_preserved_base_vpx(
                dest_tables,
                resolved_folder,
                str(existing_info.get("base_file") or ""),
            )
            if preserved is not None:
                base_vpx_path = preserved
                base_vpx_source_kind = "preserved"
            elif existing_vpx_list:
                base_vpx_path = next(
                    (p for p in existing_vpx_list if p.stem.casefold() == resolved_folder.casefold()),
                    existing_vpx_list[0],
                )
                base_vpx_source_kind = "existing"

        base_size = base_vpx_path.stat().st_size if (base_vpx_path is not None and base_vpx_path.is_file()) else None
        fits = bool(
            base_size is not None
            and est_base_size is not None
            and base_size_fits(base_size, est_base_size)
        )
        if base_vpx_path is None:
            warnings.append(
                f"VPU patch {dif_path.name} requires a base .vpx file (drop the base .vpx or choose base_vpx_override)."
            )
        elif est_base_size is not None and not fits:
            warnings.append(
                f"Base VPX {base_vpx_path.name} ({base_size} bytes) does not match VPU patch "
                f"{dif_path.name} expected size (~{est_base_size} bytes)."
            )
        vpu_patch_info = {
            "dif_path": str(dif_path),
            "dif_name": dif_path.name,
            "base_vpx": str(base_vpx_path) if base_vpx_path is not None else "",
            "base_source": base_vpx_source_kind,
            "base_size": base_size,
            "expected_base_size": est_base_size,
            "size_fits": fits,
        }

    # Determine output VPX filename
    if staged_dif is not None:
        if keep_original_vpx_name:
            dif_stem = staged_dif.source_path.stem
            if dif_stem.casefold() not in {"patch", "vpu", "remix"}:
                vpx_filename = f"{dif_stem}.vpx"
            elif base_vpx_path is not None:
                vpx_filename = base_vpx_path.name
            else:
                vpx_filename = f"{resolved_folder}.vpx"
        else:
            vpx_filename = f"{resolved_folder}.vpx"
    elif staged_vpx is not None:
        vpx_filename = staged_vpx.source_path.name if keep_original_vpx_name else f"{resolved_folder}.vpx"
    elif existing_vpx_list:
        exact_vpx = next(
            (p for p in existing_vpx_list if p.stem.casefold() == resolved_folder.casefold()),
            existing_vpx_list[0],
        )
        vpx_filename = exact_vpx.name
    else:
        vpx_filename = f"{resolved_folder}.vpx"

    script_uses_vpmu = False
    vpmu_inspect_vpx = inspect_vpx if inspect_vpx is not None else base_vpx_path
    if (staged_vpx is not None or staged_dif is not None) and vpmu_inspect_vpx is not None and vpmu_inspect_vpx.is_file():
        try:
            vpx_script_text, _vpx_reason = extract_script(vpmu_inspect_vpx, None)
            if vpx_script_text:
                script_uses_vpmu = bool(parse_script(vpx_script_text).uses_vpmu)
        except Exception:
            script_uses_vpmu = False
    is_vpmu_table = bool(script_uses_vpmu or is_vps_vpmu_entry(meta))

    # Effective ROM & metadata
    script_rom = clean_rom_name(script_rom)
    clean_alias_target = clean_rom_name(rom_alias_target)
    alias_lhs = script_rom or clean_rom_name(meta.get("rom"))
    rom_variant_candidates = list_rom_variant_candidates(
        dest_dir if dest_dir.is_dir() else None,
        alias_lhs,
        existing_info,
        central_rom_dirs=central_rom_dirs,
    )

    rom_variant_offer: dict[str, Any] | None = None
    if is_upgrade and script_rom:
        detected_variant = _detect_existing_rom_variant(dest_dir, script_rom, existing_info)
        if detected_variant is not None:
            rom_variant_offer = dict(detected_variant)
            rom_variant_offer["active"] = bool(preserve_existing_rom)

    staged_rom_stems = {it.source_path.stem for it in active if it.kind == "rom"}
    staged_rom_stems_cf = {
        (s[:-4] if s.casefold().endswith(".zip") else s).strip().casefold()
        for s in staged_rom_stems
        if s and s.strip()
    }
    manual_alias_active = bool(
        clean_alias_target
        and alias_lhs
        and clean_alias_target.casefold() != alias_lhs.casefold()
    )
    if manual_alias_active:
        effective_rom = clean_alias_target
        target_cf = clean_alias_target.casefold()
        has_manual_color = any(
            cname.casefold() == target_cf for cname in _collect_local_color_rom_names(dest_dir)
        )
        local_pm = _find_child_ci(dest_dir, "pinmame", want_dir=True) if dest_dir.is_dir() else None
        local_roms = _find_child_ci(local_pm, "roms", want_dir=True) if local_pm is not None else None
        has_manual_zip = (
            target_cf in _scan_zip_dir(local_roms)
            or target_cf in staged_rom_stems_cf
            or any(target_cf in _scan_zip_dir(Path(cdir)) for cdir in central_rom_dirs)
        )
        if (
            rom_variant_offer is not None
            and str(rom_variant_offer.get("existing_rom") or "").casefold() == target_cf
        ):
            rom_variant_offer["active"] = True
        else:
            rom_variant_offer = {
                "script_rom": alias_lhs,
                "existing_rom": clean_alias_target,
                "alias_line": f"{alias_lhs},{clean_alias_target}",
                "has_colorization": bool(has_manual_color),
                "has_rom_zip": bool(has_manual_zip),
                "reason": f"Manual ROM alias: {alias_lhs} -> {clean_alias_target}",
                "active": True,
                "manual": True,
            }
    elif rom_variant_offer is not None and preserve_existing_rom:
        effective_rom = clean_rom_name(rom_variant_offer["existing_rom"])
    else:
        effective_rom = (
            clean_rom_name(script_rom)
            or clean_rom_name(meta.get("rom"))
            or clean_rom_name(existing_info.get("rom"))
        )
        if not effective_rom:
            staged_roms = [it for it in active if it.kind == "rom"]
            if len(staged_roms) == 1:
                effective_rom = clean_rom_name(staged_roms[0].source_path.stem)

    rom_plan = resolve_central_roms(
        effective_rom,
        central_rom_dirs,
        table_dir=dest_dir if dest_dir.is_dir() else None,
        staged_rom_stems=staged_rom_stems,
        sibling_tables_root=dest_tables,
    )
    if rom_plan["missing"]:
        warnings.append(f"Missing ROM zip(s): {', '.join(rom_plan['missing'])}")

    actions: list[dict[str, Any]] = []
    prev_dir = _prev_versions_dir(dest_tables, resolved_folder)

    # Archive existing .vpx files if replacing with a new .vpx or applying a patch
    replacing_vpx = staged_vpx is not None or staged_dif is not None
    if replacing_vpx and existing_vpx_list:
        for old_vpx in existing_vpx_list:
            actions.append(
                {
                    "action": "ARCHIVE",
                    "kind": "vpx_backup",
                    "source": str(old_vpx),
                    "dest": str(prev_dir / old_vpx.name),
                    "note": "Archive previous .vpx outside Tables/ before install",
                }
            )

    if staged_dif is not None:
        if base_vpx_path is not None:
            if base_vpx_source_kind in {"staged", "override"}:
                actions.append(
                    {
                        "action": "ARCHIVE_BASE",
                        "kind": "vpx_base",
                        "source": str(base_vpx_path),
                        "dest": str(prev_dir / base_vpx_path.name),
                        "note": "Preserve unmodified base .vpx outside Tables/ for future VPU patches",
                    }
                )
            actions.append(
                {
                    "action": "VPU_PATCH",
                    "kind": "vpx",
                    "source": str(staged_dif.source_path),
                    "dest": str(dest_dir / vpx_filename),
                    "note": f"Patch {base_vpx_path.name} with {staged_dif.display_name}",
                }
            )
    elif staged_vpx is not None:
        actions.append(
            {
                "action": "COPY",
                "kind": "vpx",
                "source": str(staged_vpx.source_path),
                "dest": str(dest_dir / vpx_filename),
                "note": "Install table .vpx",
            }
        )

    # Stage non-vpx/non-dif items
    rom_target_name = effective_rom or resolved_folder
    pup_target_name = (script_pups[0] if script_pups else "") or effective_rom
    vpx_stem = Path(vpx_filename).stem

    for it in active:
        if it.kind in {"vpx", "vpu_patch", "doc", "other"}:
            if it.kind == "doc":
                actions.append(
                    {
                        "action": "COPY",
                        "kind": "doc",
                        "source": str(it.source_path),
                        "dest": str(dest_dir / it.source_path.name),
                        "note": "Documentation / readme",
                    }
                )
            continue

        src = it.source_path
        if it.kind in {"directb2s", "b2s"}:
            dst_bg_name = src.name if it.keep_original_name else f"{resolved_folder}.directb2s"
            actions.append(
                {
                    "action": "COPY",
                    "kind": "directb2s",
                    "source": str(src),
                    "dest": str(dest_dir / dst_bg_name),
                    "note": (
                        "Script-selected backglass (original filename preserved)"
                        if it.keep_original_name
                        else "Companion backglass named after table folder"
                    ),
                }
            )
        elif it.kind == "b2spro":
            dst_pro_name = src.name if it.keep_original_name else f"{resolved_folder}.B2SPro"
            actions.append(
                {
                    "action": "COPY",
                    "kind": "b2spro",
                    "source": str(src),
                    "dest": str(dest_dir / dst_pro_name),
                    "note": (
                        "Script-selected B2SPro backglass (original filename preserved)"
                        if it.keep_original_name
                        else "Companion B2SPro backglass named after table folder"
                    ),
                }
            )
        elif it.kind == "b2spro_displays":
            actions.append(
                {
                    "action": "COPY",
                    "kind": "b2spro_displays",
                    "source": str(src),
                    "dest": str(dest_dir / f"{resolved_folder}.B2SPro.displays.xml"),
                    "note": "B2SPro DMD display position sidecar",
                }
            )
        elif it.kind == "rom":
            actions.append(
                {
                    "action": "COPY",
                    "kind": "rom",
                    "source": str(src),
                    "dest": str(dest_dir / "pinmame" / "roms" / src.name),
                    "note": "Staged PinMAME ROM",
                }
            )
        elif it.kind == "serum":
            target_dir = dest_dir / "serum" / (effective_rom or src.stem)
            out_name = f"{effective_rom}{src.suffix}" if (effective_rom and src.stem.casefold() == "pin2dmd") else src.name
            actions.append(
                {
                    "action": "COPY",
                    "kind": "serum",
                    "source": str(src),
                    "dest": str(target_dir / out_name),
                    "note": "Serum DMD colorization",
                }
            )
        elif it.kind == "vni":
            target_dir = dest_dir / "vni" / (effective_rom or src.stem)
            out_name = f"{effective_rom}{src.suffix.lower()}" if (effective_rom and src.stem.casefold() == "pin2dmd") else src.name
            actions.append(
                {
                    "action": "COPY",
                    "kind": "vni",
                    "source": str(src),
                    "dest": str(target_dir / out_name),
                    "note": "VNI/PAL DMD colorization",
                }
            )
        elif it.kind == "pac":
            target_dir = dest_dir / "vni" / (effective_rom or src.stem)
            base_out = effective_rom or src.stem
            if pac_key:
                actions.append(
                    {
                        "action": "PAC_CONVERT",
                        "kind": "pac_convert",
                        "source": str(src),
                        "dest": str(target_dir / f"{base_out}.vni"),
                        "note": f"Decrypt {src.name} -> {base_out}.pal + {base_out}.vni",
                    }
                )
            else:
                actions.append(
                    {
                        "action": "COPY",
                        "kind": "pac",
                        "source": str(src),
                        "dest": str(target_dir / src.name),
                        "note": "Encrypted .pac (supply PAC key to convert for VPX 10.9)",
                    }
                )
                warnings.append(
                    f"Staged {src.name} is an encrypted .pac; VPX 10.9 requires decryption with a PAC key."
                )
        elif it.kind == "altsound":
            actions.append(
                {
                    "action": "COPY_DIR",
                    "kind": "altsound",
                    "source": str(src),
                    "dest": str(dest_dir / "altsound" / rom_target_name),
                    "note": "AltSound folder",
                }
            )
        elif it.kind == "pup_pack":
            pup_folder_name = pup_target_name or src.name
            actions.append(
                {
                    "action": "COPY_DIR",
                    "kind": "pup_pack",
                    "source": str(src),
                    "dest": str(dest_dir / "pupvideos" / pup_folder_name),
                    "note": "PuP-Pack folder",
                }
            )
        elif it.kind == "ultradmd":
            actions.append(
                {
                    "action": "COPY_DIR",
                    "kind": "ultradmd",
                    "source": str(src),
                    "dest": str(dest_dir / src.name),
                    "note": "UltraDMD asset folder",
                }
            )
        elif it.kind == "music":
            actions.append(
                {
                    "action": "COPY",
                    "kind": "music",
                    "source": str(src),
                    "dest": str(dest_dir / "music" / src.name),
                    "note": "Table music file",
                }
            )
        elif it.kind == "script":
            actions.append(
                {
                    "action": "COPY",
                    "kind": "script",
                    "source": str(src),
                    "dest": str(dest_dir / "scripts" / src.name),
                    "note": "Table VBScript helper",
                }
            )
        elif it.kind == "pov":
            actions.append(
                {
                    "action": "COPY",
                    "kind": "pov",
                    "source": str(src),
                    "dest": str(dest_dir / f"{vpx_stem}.pov"),
                    "note": "Table POV settings",
                }
            )
        elif it.kind == "ini":
            actions.append(
                {
                    "action": "COPY",
                    "kind": "ini",
                    "source": str(src),
                    "dest": str(dest_dir / f"{vpx_stem}.ini"),
                    "note": "Table .ini settings",
                }
            )
        elif it.kind == "nix":
            actions.append(
                {
                    "action": "COPY",
                    "kind": "nix",
                    "source": str(src),
                    "dest": str(dest_dir / f"{resolved_folder}.nix"),
                    "note": "Nixie ScoreView configuration",
                }
            )
        elif it.kind == "nix_asset":
            rel_clean = _normalize_nix_rel_ref(it.rel_dest) or src.name
            actions.append(
                {
                    "action": "COPY",
                    "kind": "nix_asset",
                    "source": str(src),
                    "dest": str(dest_dir / Path(rel_clean)),
                    "note": f"Nixie layout asset (./{rel_clean})",
                }
            )
        elif it.kind == "media":
            slot_key = it.slot.casefold()
            sync_slot = SYNC_SLOTS.get(slot_key)
            if sync_slot is not None:
                vpx_media_name = f"({sync_slot.vpx_prefix}) {resolved_folder}{src.suffix.lower()}"
                actions.append(
                    {
                        "action": "COPY",
                        "kind": "media",
                        "source": str(src),
                        "dest": str(dest_dir / "medias" / vpx_media_name),
                        "note": f"Table media ({sync_slot.vpx_prefix})",
                    }
                )
                if sync_media_to_popper and popper_media is not None:
                    popper_media_stem = (
                        Path(vpx_filename.replace("\\", "/")).stem.strip()
                        if vpx_filename
                        else ""
                    ) or resolved_folder
                    popper_media_path = (
                        Path(popper_media)
                        / sync_slot.popper_folder
                        / f"{popper_media_stem}{src.suffix.lower()}"
                    )
                    can_hardlink_media = bool(hardlink_media) and (
                        bool(_allow_posix_hardlink)
                        or hardlink_execution_issue(dest_dir, Path(popper_media)) is None
                    )
                    if can_hardlink_media:
                        actions.append(
                            {
                                "action": "LINK_MEDIA",
                                "kind": "popper_media",
                                "source": str(dest_dir / "medias" / vpx_media_name),
                                "dest": str(popper_media_path),
                                "note": f"Popper {sync_slot.popper_folder} media (hardlink)",
                            }
                        )
                    else:
                        actions.append(
                            {
                                "action": "COPY",
                                "kind": "popper_media",
                                "source": str(src),
                                "dest": str(popper_media_path),
                                "note": f"Popper {sync_slot.popper_folder} media",
                            }
                        )
            else:
                actions.append(
                    {
                        "action": "COPY",
                        "kind": "media",
                        "source": str(src),
                        "dest": str(dest_dir / "medias" / src.name),
                        "note": "Table media",
                    }
                )

    # Fallback .nix Image: path rewriting — if a staged .nix references an image whose
    # staged item was placed at a different path inside dest_dir (e.g. user changed it to
    # Media -> medias/(Backglass) ...), rewrite the Image: line so the .nix stays valid.
    planned_dest_by_src: dict[str, Path] = {}
    planned_rel_cf_set: set[str] = set()
    for act in actions:
        if act.get("action") != "COPY" or act.get("kind") == "popper_media":
            continue
        dst_raw = str(act.get("dest") or "")
        src_raw = str(act.get("source") or "")
        if not dst_raw:
            continue
        dst_p = Path(dst_raw)
        try:
            rel_p = dst_p.relative_to(dest_dir).as_posix()
        except ValueError:
            continue
        planned_rel_cf_set.add(rel_p.casefold())
        if src_raw:
            planned_dest_by_src[str(Path(src_raw)).casefold()] = dst_p

    for act in actions:
        if act.get("action") != "COPY" or act.get("kind") != "nix":
            continue
        nix_src = Path(str(act.get("source") or ""))
        refs = _extract_nix_image_refs(nix_src)
        if not refs:
            continue
        nix_dir = nix_src.parent
        rewrites: dict[str, str] = {}
        for ref in refs:
            ref_cf = ref.casefold()
            if ref_cf in planned_rel_cf_set or (dest_dir / Path(ref)).is_file():
                continue
            ref_name_cf = Path(ref).name.casefold()
            matched_dst: Path | None = None
            # 1. Match staged item by rel_dest or relative path from nix_dir
            for it in active:
                if it.kind == "nix":
                    continue
                dst_p = planned_dest_by_src.get(str(it.source_path).casefold())
                if dst_p is None:
                    continue
                if _normalize_nix_rel_ref(it.rel_dest).casefold() == ref_cf:
                    matched_dst = dst_p
                    break
                try:
                    if it.source_path.relative_to(nix_dir).as_posix().casefold() == ref_cf:
                        matched_dst = dst_p
                        break
                except ValueError:
                    pass
            # 2. Unambiguous filename match among planned files in dest_dir
            if matched_dst is None:
                name_dsts = [
                    planned_dest_by_src[str(it.source_path).casefold()]
                    for it in active
                    if it.kind != "nix"
                    and it.source_path.name.casefold() == ref_name_cf
                    and str(it.source_path).casefold() in planned_dest_by_src
                ]
                if len(name_dsts) == 1:
                    matched_dst = name_dsts[0]
            if matched_dst is not None:
                try:
                    new_rel = "./" + matched_dst.relative_to(dest_dir).as_posix()
                    rewrites[ref_cf] = new_rel
                except ValueError:
                    pass
        if rewrites:
            act["nix_image_rewrites"] = rewrites
            act["note"] = f"Nixie configuration (rewriting {len(rewrites)} Image path(s))"

    # Central ROM copies & alias.txt
    for c_rom in rom_plan["found_central"]:
        actions.append(
            {
                "action": "COPY",
                "kind": "rom_central",
                "source": c_rom["source"],
                "dest": str(dest_dir / "pinmame" / "roms" / c_rom["name"]),
                "note": "Copied from central ROM repository",
            }
        )

    pinmame_dir = _find_child_ci(dest_dir, "pinmame", want_dir=True) if dest_dir.is_dir() else None
    existing_alias = (
        _find_child_ci(pinmame_dir, "alias.txt", want_dir=False)
        if pinmame_dir is not None
        else None
    )
    alias_dest = existing_alias if existing_alias is not None else (dest_dir / "pinmame" / "alias.txt")
    planned_alias_lhs: set[str] = set()

    if rom_variant_offer is not None and bool(rom_variant_offer.get("active")):
        variant_lhs = str(rom_variant_offer["script_rom"]).strip()
        variant_rhs = str(rom_variant_offer["existing_rom"]).strip()
        if variant_lhs and variant_rhs:
            planned_alias_lhs.add(variant_lhs.casefold())
            if not _alias_exists(alias_dest, variant_lhs, variant_rhs):
                actions.append(
                    {
                        "action": "WRITE_ALIAS",
                        "kind": "alias",
                        "source": "",
                        "dest": str(alias_dest),
                        "note": f"{variant_lhs},{variant_rhs}",
                    }
                )

    alias_entry = rom_plan.get("alias_entry")
    if (
        alias_entry
        and alias_entry[0].strip().casefold() not in planned_alias_lhs
        and not _alias_exists(alias_dest, alias_entry[0], alias_entry[1])
    ):
        actions.append(
            {
                "action": "WRITE_ALIAS",
                "kind": "alias",
                "source": "",
                "dest": str(alias_dest),
                "note": f"{alias_entry[0]},{alias_entry[1]}",
            }
        )

    # .info metadata action
    eff_title = str(meta.get("title") or meta.get("name") or existing_info.get("title") or vpx_table_info.get("TableName") or resolved_folder).strip()
    if not is_upgrade:
        variant_suffix = extract_folder_variant_suffix(resolved_folder)
        if variant_suffix and variant_suffix.casefold() not in eff_title.casefold():
            eff_title = f"{eff_title} {variant_suffix}"
    eff_authors = list(meta.get("authors") or existing_info.get("authors") or [])
    if not eff_authors and vpx_table_info.get("AuthorName"):
        eff_authors = [a.strip() for a in re.split(r"[,;&]+", vpx_table_info["AuthorName"]) if a.strip()]
    eff_mfg = str(meta.get("manufacturer") or existing_info.get("manufacturer") or "").strip()
    eff_year = meta.get("year") if meta.get("year") is not None else existing_info.get("year")
    eff_version = str(meta.get("version") or existing_info.get("version") or vpx_table_info.get("TableVersion") or "").strip()
    eff_vps_id = str(meta.get("vps_id") or existing_info.get("vps_id") or "").strip()
    eff_vps_file_id = str(meta.get("vps_file_id") or existing_info.get("vps_file_id") or "").strip()
    eff_updated_at = meta.get("updated_at") if meta.get("updated_at") is not None else existing_info.get("updated_at")
    eff_ipdb_id = str(meta.get("ipdb_id") or existing_info.get("ipdb_id") or "").strip()
    eff_release_date = str(meta.get("release_date") or existing_info.get("release_date") or "").strip()
    eff_installed_at = meta.get("installed_at") if meta.get("installed_at") is not None else existing_info.get("installed_at")
    eff_title_sort_style = str(title_sort_style or "preserve").strip() or "preserve"
    if library_sort_tables and eff_title_sort_style.casefold() == "preserve":
        eff_title_sort_style = "library"
    eff_game_type = str(meta.get("game_type") or meta.get("type") or "").strip()
    raw_theme = meta.get("theme")
    if isinstance(raw_theme, (list, tuple)):
        eff_theme = ", ".join(str(t).strip() for t in raw_theme if str(t).strip())
    else:
        eff_theme = str(raw_theme or "").strip()
    raw_designer = meta.get("designer") if meta.get("designer") is not None else meta.get("designers")
    if isinstance(raw_designer, (list, tuple)):
        eff_designer = ", ".join(str(d).strip() for d in raw_designer if str(d).strip())
    else:
        eff_designer = str(raw_designer or "").strip()
    raw_players = meta.get("players")
    eff_players: int | None = None
    if raw_players is not None and raw_players != "" and not isinstance(raw_players, bool):
        try:
            p_val = int(raw_players)
            if p_val > 0:
                eff_players = p_val
        except (TypeError, ValueError):
            pass
    raw_tags = meta.get("tags") if meta.get("tags") is not None else meta.get("features")
    if isinstance(raw_tags, str):
        eff_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
    elif isinstance(raw_tags, (list, tuple, set)):
        eff_tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    else:
        eff_tags = []

    norm_sync_fields = (
        list(normalize_vps_sync_fields(sync_fields)) if sync_fields is not None else None
    )
    planned_vps_meta = {
        "title": eff_title,
        "rom": effective_rom,
        "vps_id": eff_vps_id,
        "vps_file_id": eff_vps_file_id,
        "version": eff_version,
        "updated_at": eff_updated_at,
        "manual_version": bool(meta.get("manual_version") or existing_info.get("manual_version")),
        "authors": eff_authors,
        "manufacturer": eff_mfg,
        "year": eff_year,
        "ipdb_id": eff_ipdb_id,
        "game_type": eff_game_type,
        "theme": eff_theme,
        "designer": eff_designer,
        "players": eff_players,
        "tags": eff_tags,
        "base_file": str(existing_info.get("base_file") or ""),
        "release_date": eff_release_date,
        "installed_at": eff_installed_at,
        "title_sort_style": eff_title_sort_style,
    }
    resolved_sync = _resolve_vps_sync_metadata(
        planned_vps_meta,
        folder_name=resolved_folder,
        info_exists=info_path.is_file(),
        sync_fields=norm_sync_fields,
        fill_blank_only=bool(fill_blank_only),
    )

    if is_vpmu_table and active and not blocked_by_collision:
        has_staged_nix = any(it.kind == "nix" for it in active)
        has_dest_nix = False
        if dest_dir.is_dir():
            try:
                has_dest_nix = any(p.is_file() and p.suffix.casefold() == ".nix" for p in dest_dir.iterdir())
            except OSError:
                has_dest_nix = False
        if not has_staged_nix and not has_dest_nix:
            actions.append(
                {
                    "action": "WRITE_VPMU_NIX",
                    "kind": "nix",
                    "source": "",
                    "dest": str(dest_dir / f"{Path(vpx_filename).stem}.nix"),
                    "note": "Create universal multi-resolution VPMU ScoreView .nix layout",
                }
            )

    if active or actions:
        actions.append(
            {
                "action": "WRITE_INFO",
                "kind": "info",
                "source": "",
                "dest": str(info_path),
                "note": f"Update {info_path.name}",
            }
        )
    else:
        warnings.append("No files staged to install or upgrade.")

    # Duplicate destination target guard across checked items
    active_by_src: dict[str, StagedItem] = {
        str(it.source_path).casefold(): it for it in active
    }
    dest_buckets: dict[str, dict[str, Any]] = {}
    for act in actions:
        if act.get("action") not in {"COPY", "VPU_PATCH"}:
            continue
        dst_raw = str(act.get("dest") or "").strip()
        if not dst_raw:
            continue
        dst_p = Path(dst_raw)
        try:
            rel_p = dst_p.relative_to(dest_dir)
        except ValueError:
            continue
        dst_name = rel_p.as_posix()
        if not dst_name or dst_name == ".":
            continue
        src_raw = str(act.get("source") or "").strip()
        matched_it = active_by_src.get(src_raw.casefold()) if src_raw else None
        if matched_it is not None:
            src_label = (
                f"{matched_it.archive_subpath}/{matched_it.display_name}"
                if matched_it.archive_subpath
                else matched_it.display_name
            )
        elif src_raw:
            src_label = Path(src_raw).name
        else:
            src_label = ""
        key = dst_name.casefold()
        bucket = dest_buckets.get(key)
        if bucket is None:
            dest_buckets[key] = {
                "dest": dst_name,
                "kind": str(act.get("kind") or ""),
                "sources": [src_label] if src_label else [],
                "count": 1,
            }
        else:
            bucket["count"] += 1
            if src_label:
                bucket["sources"].append(src_label)

    if staged_dif is None and len(staged_vpx_items) > 1:
        vpx_key = vpx_filename.casefold()
        vpx_sources = [
            (
                f"{it.archive_subpath}/{it.display_name}"
                if it.archive_subpath
                else it.display_name
            )
            for it in staged_vpx_items
        ]
        dest_buckets[vpx_key] = {
            "dest": vpx_filename,
            "kind": "vpx",
            "sources": vpx_sources,
            "count": len(staged_vpx_items),
        }

    duplicate_targets: list[dict[str, Any]] = []
    for bucket in dest_buckets.values():
        if bucket["count"] > 1:
            dup_entry = {
                "dest": bucket["dest"],
                "kind": bucket["kind"],
                "sources": list(bucket["sources"]),
            }
            duplicate_targets.append(dup_entry)
            warnings.append(
                f"Multiple files are checked for {dup_entry['dest']} "
                f"({', '.join(dup_entry['sources'])}); uncheck all but one variant before installing."
            )
    blocked_by_duplicate_targets = bool(duplicate_targets)

    # Path length validation
    warnings.extend(_check_planned_path_lengths(actions, dest_dir))
    if dest_dir.is_dir():
        tree_cnt, tree_max, tree_rel = check_tree_path_lengths(dest_dir)
        if tree_cnt > 0:
            warnings.append(format_path_length_warning(tree_cnt, tree_max, tree_rel))

    # Popper dry-run preview
    popper_preview: dict[str, Any] | None = None
    if update_popper and popper_db is not None and Path(popper_db).is_file():
        try:
            popper_preview = upsert_popper_109_game(
                Path(popper_db),
                dest_tables,
                folder_name=resolved_folder,
                vpx_filename=vpx_filename,
                title=resolved_sync["popper_title"] or eff_title,
                rom=effective_rom,
                authors=resolved_sync["authors"],
                manufacturer=resolved_sync["manufacturer"],
                year=resolved_sync["year"],
                version=eff_version,
                vps_id=eff_vps_id,
                ipdb_id=resolved_sync["ipdb_id"],
                game_type=resolved_sync["game_type"],
                theme=resolved_sync["theme"],
                players=resolved_sync["players"],
                designer=resolved_sync["designer"],
                tags=resolved_sync["tags"],
                update_display=bool(resolved_sync["update_display"]),
                fill_blank_only=bool(resolved_sync["fill_blank_only"]),
                playlist_ids=popper_playlists,
                popper_media=Path(popper_media) if popper_media is not None else None,
                dry_run=True,
            )
        except Exception as exc:
            warnings.append(f"Popper preview failed: {exc}")

    eff_cleanup_action = normalize_imported_files_action(imported_files_action)
    eff_archive_dir_str = (
        str(import_archive_dir).strip() if import_archive_dir is not None else ""
    )
    eff_protected_roots: list[Path | str] = [
        dest_tables,
        *central_rom_dirs,
        *protected_roots,
    ]
    cleanup_actions: list[dict[str, Any]] = []
    cleanup_warnings: list[str] = []
    if active and not blocked_by_collision:
        cleanup_actions, cleanup_warnings = plan_imported_files_cleanup(
            active,
            action=eff_cleanup_action,
            archive_dir=eff_archive_dir_str or None,
            downloads_dir=downloads_dir,
            protected_roots=eff_protected_roots,
        )
        warnings.extend(cleanup_warnings)

    return {
        "folder_name": resolved_folder,
        "dest_tables": str(dest_tables),
        "dest_dir": str(dest_dir),
        "is_upgrade": is_upgrade,
        "blocked_by_collision": blocked_by_collision,
        "folder_collision": folder_collision,
        "duplicate_targets": duplicate_targets,
        "blocked_by_duplicate_targets": blocked_by_duplicate_targets,
        "vpx_filename": vpx_filename,
        "rom": effective_rom,
        "script_rom": alias_lhs,
        "rom_alias_target": clean_alias_target,
        "rom_variant_candidates": rom_variant_candidates,
        "vpu_patch_info": vpu_patch_info,
        "rom_variant_offer": rom_variant_offer,
        "rom_plan": rom_plan,
        "actions": actions,
        "popper_preview": popper_preview,
        "popper_db": str(popper_db) if popper_db is not None else "",
        "popper_media": str(popper_media) if popper_media is not None else "",
        "update_popper": bool(update_popper),
        "popper_playlists": [int(p) for p in popper_playlists],
        "sync_fields": norm_sync_fields,
        "fill_blank_only": bool(fill_blank_only),
        "hardlink_media": bool(hardlink_media),
        "imported_files_action": eff_cleanup_action,
        "import_archive_dir": eff_archive_dir_str,
        "import_cleanup_actions": cleanup_actions,
        **({"_allow_posix_hardlink": True} if _allow_posix_hardlink else {}),
        "vps_meta": planned_vps_meta,
        "warnings": warnings,
    }


def _atomic_copy_file(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_sibling_path(dest)
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _copy_dir_tree_atomic(src_dir: Path, dest_dir: Path) -> int:
    copied = 0
    dest_dir.mkdir(parents=True, exist_ok=True)
    for root_str, _dirs, files in os.walk(src_dir):
        root_p = Path(root_str)
        rel = root_p.relative_to(src_dir)
        target_root = dest_dir / rel
        target_root.mkdir(parents=True, exist_ok=True)
        for fn in files:
            if fn.casefold() in _IGNORED_STAGE_NAMES:
                continue
            _atomic_copy_file(root_p / fn, target_root / fn)
            copied += 1
    return copied


def execute_table_install(
    plan: dict[str, Any],
    *,
    ctx: Any = None,
    pac_key: str = "",
    run_scoreview_setup: bool = True,
    hardlink_media: bool = False,
    _allow_posix_hardlink: bool = False,
) -> dict[str, Any]:
    """Execute a table install/upgrade/VPU-patch plan created by ``plan_table_install``."""

    if plan.get("blocked_by_collision"):
        raise ValueError(
            "Destination folder already exists. Choose a unique variant folder name or switch to Upgrade mode."
        )
    if plan.get("blocked_by_duplicate_targets"):
        raise ValueError(
            "Multiple variant files are checked for the same destination target. Uncheck all but one variant before installing."
        )

    dest_tables = Path(plan["dest_tables"])
    dest_dir = Path(plan["dest_dir"])
    folder_name = str(plan["folder_name"])
    vpx_filename = str(plan["vpx_filename"])
    dest_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    actions = list(plan.get("actions") or [])
    vpu_info = plan.get("vpu_patch_info")
    meta = dict(plan.get("vps_meta") or {})
    warnings = list(plan.get("warnings") or [])

    archived_files: list[str] = []
    copied_files: list[str] = []
    patched_vpx = ""
    recorded_base_file = str(meta.get("base_file") or "")

    # Track the active base_vpx path if moved to _previous_versions before patching
    effective_base_vpx: Path | None = (
        Path(vpu_info["base_vpx"]) if (vpu_info and vpu_info.get("base_vpx")) else None
    )

    # 1. Execute ARCHIVE / ARCHIVE_BASE actions first so existing .vpx is safely preserved
    for act in actions:
        op = act.get("action")
        if op == "ARCHIVE":
            src = Path(act["source"])
            dst = Path(act["dest"]).with_name(f"{stamp}_{Path(act['dest']).name}")
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                archived_files.append(str(dst))
                if effective_base_vpx is not None and effective_base_vpx.resolve() == src.resolve():
                    effective_base_vpx = dst
                if vpu_info and vpu_info.get("base_source") == "existing":
                    recorded_base_file = dst.name
        elif op == "ARCHIVE_BASE":
            src = Path(act["source"])
            dst = Path(act["dest"]).with_name(f"{stamp}_{Path(act['dest']).name}")
            if src.is_file():
                _atomic_copy_file(src, dst)
                archived_files.append(str(dst))
                recorded_base_file = dst.name

    if vpu_info and vpu_info.get("base_source") == "preserved" and effective_base_vpx is not None:
        recorded_base_file = effective_base_vpx.name

    # 2. Execute VPU_PATCH, COPY, COPY_DIR, PAC_CONVERT, WRITE_ALIAS
    for act in actions:
        op = act.get("action")
        if op in {"ARCHIVE", "ARCHIVE_BASE", "WRITE_INFO"}:
            continue
        src = Path(act["source"]) if act.get("source") else None
        dst = Path(act["dest"])

        if op == "VPU_PATCH":
            if effective_base_vpx is None or not effective_base_vpx.is_file():
                raise RuntimeError(
                    f"Base VPX file missing for VPU patch {src.name if src else ''}"
                )
            assert src is not None
            apply_vpu_patch(effective_base_vpx, src, dst, validate_vpx=True)
            patched_vpx = str(dst)
            copied_files.append(str(dst))
        elif op == "COPY":
            assert src is not None
            nix_rewrites = act.get("nix_image_rewrites")
            if isinstance(nix_rewrites, dict) and nix_rewrites:
                rewritten = _rewrite_nix_image_refs(read_text(src), nix_rewrites)
                dst.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write_bytes(dst, rewritten.encode("utf-8"))
            else:
                _atomic_copy_file(src, dst)
            copied_files.append(str(dst))
        elif op == "LINK_MEDIA":
            assert src is not None
            allow_posix = bool(
                _allow_posix_hardlink or plan.get("_allow_posix_hardlink", False)
            )
            linked = False
            if sys.platform == "win32" or allow_posix:
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp = _temp_sibling_path(dst)
                try:
                    os.link(src, tmp)
                    os.replace(tmp, dst)
                    linked = True
                except OSError:
                    tmp.unlink(missing_ok=True)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
            if not linked:
                _atomic_copy_file(src, dst)
            copied_files.append(str(dst))
        elif op == "COPY_DIR":
            assert src is not None
            _copy_dir_tree_atomic(src, dst)
            copied_files.append(str(dst))
        elif op == "PAC_CONVERT":
            assert src is not None
            if not pac_key:
                raise RuntimeError(f"PAC decryption key required to convert {src.name}")
            convert_pac_via_subprocess(src, dst.parent, dst.stem, pac_key, overwrite=True)
            copied_files.append(str(dst))
        elif op == "WRITE_VPMU_NIX":
            _atomic_write_bytes(dst, render_vpmu_nix_layout(table_stem=dst.stem).encode("utf-8"))
            copied_files.append(str(dst))
        elif op == "WRITE_ALIAS":
            note_line = str(act.get("note") or "").strip()
            if note_line and "," in note_line:
                lhs, rhs = note_line.split(",", 1)
                if _upsert_alias_file(dst, lhs, rhs):
                    copied_files.append(str(dst))
                for rel_synced in sync_rom_alias_assets(dest_dir, lhs, rhs):
                    copied_files.append(str(dest_dir / rel_synced))

    # Ensure aliased colorization/NVRAM assets are synced even if alias.txt already existed
    rvo = plan.get("rom_variant_offer")
    if isinstance(rvo, dict) and rvo.get("active") and rvo.get("script_rom") and rvo.get("existing_rom"):
        for rel_synced in sync_rom_alias_assets(
            dest_dir, str(rvo["script_rom"]), str(rvo["existing_rom"])
        ):
            copied_files.append(str(dest_dir / rel_synced))

    # 3. Write/merge <FolderName>.info
    info_path = dest_dir / f"{folder_name}.info"
    info_exists_before_write = info_path.is_file()
    resolved_sync = _resolve_vps_sync_metadata(
        meta,
        folder_name=folder_name,
        info_exists=info_exists_before_write,
        sync_fields=plan.get("sync_fields"),
        fill_blank_only=bool(plan.get("fill_blank_only", False)),
    )
    info_kwargs: dict[str, Any] = {
        "title": resolved_sync["info_title"],
        "rom": str(meta.get("rom") or ""),
        "vps_id": str(meta.get("vps_id") or ""),
        "vps_file_id": str(meta.get("vps_file_id") or ""),
        "version": str(meta.get("version") or ""),
        "updated_at": meta.get("updated_at"),
        "manual_version": bool(meta.get("manual_version")),
        "authors": list(resolved_sync["authors"]),
        "manufacturer": str(resolved_sync["manufacturer"]),
        "year": resolved_sync["year"],
        "ipdb_id": str(resolved_sync["ipdb_id"]),
        "base_file": recorded_base_file,
    }
    try:
        sig_params = inspect.signature(write_info_vps_link).parameters
    except (TypeError, ValueError):
        sig_params = {}
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
    if has_var_kw or "release_date" in sig_params:
        raw_rel = meta.get("release_date")
        info_kwargs["release_date"] = raw_rel if raw_rel not in (None, "") else meta.get("updated_at")
    if has_var_kw or "installed_at" in sig_params:
        raw_inst = meta.get("installed_at")
        info_kwargs["installed_at"] = (
            raw_inst if raw_inst not in (None, "") else int(time.time() * 1000)
        )
    if has_var_kw or "title_sort_style" in sig_params:
        info_kwargs["title_sort_style"] = str(meta.get("title_sort_style") or "preserve")
    for extra_k, extra_v in (
        ("game_type", str(resolved_sync["game_type"])),
        ("theme", str(resolved_sync["theme"])),
        ("designer", str(resolved_sync["designer"])),
        ("players", resolved_sync["players"]),
        ("tags", list(resolved_sync["tags"])),
        ("fill_blank_only", bool(resolved_sync["fill_blank_only"])),
    ):
        if has_var_kw or extra_k in sig_params:
            info_kwargs[extra_k] = extra_v
    write_info_vps_link(info_path, **info_kwargs)

    # 4. Optional single-table ScoreView auto-setup
    scoreview_result: dict[str, Any] | None = None
    if run_scoreview_setup and _list_vpx_files(dest_dir):
        try:
            popper_db_p = Path(plan["popper_db"]) if plan.get("popper_db") else None
            popper_media_p = Path(plan["popper_media"]) if plan.get("popper_media") else None
            sv_ctx = ctx
            if sv_ctx is None:
                sv_ctx = build_manage109_context(
                    dest_tables,
                    popper_media=popper_media_p if (popper_media_p and popper_media_p.is_dir()) else None,
                    popper_db=popper_db_p if (popper_db_p and popper_db_p.is_file()) else None,
                )
            scanned = scan_109_tables(dest_tables, sv_ctx, only=[folder_name])
            if scanned:
                sv_plans = plan_109_display_actions(scanned, sv_ctx, stems=[scanned[0].stem])
                scoreview_result = execute_109_plans(sv_plans, dry_run=False, pac_key=pac_key)
        except Exception as exc:
            warnings.append(f"ScoreView auto-setup skipped: {exc}")

    # 5. Upsert PinUP Popper 10.9 database (graceful if Popper is running)
    popper_result: dict[str, Any] | None = None
    popper_pending = False
    popper_db_str = str(plan.get("popper_db") or "")
    if plan.get("update_popper") and popper_db_str:
        popper_db_path = Path(popper_db_str)
        if popper_db_path.is_file():
            try:
                popper_result = upsert_popper_109_game(
                    popper_db_path,
                    dest_tables,
                    folder_name=folder_name,
                    vpx_filename=vpx_filename,
                    title=resolved_sync["popper_title"] or str(meta.get("title") or folder_name),
                    rom=str(meta.get("rom") or ""),
                    authors=list(resolved_sync["authors"]),
                    manufacturer=str(resolved_sync["manufacturer"]),
                    year=resolved_sync["year"],
                    version=str(meta.get("version") or ""),
                    vps_id=str(meta.get("vps_id") or ""),
                    ipdb_id=str(resolved_sync["ipdb_id"]),
                    game_type=str(resolved_sync["game_type"]),
                    theme=str(resolved_sync["theme"]),
                    players=resolved_sync["players"],
                    designer=str(resolved_sync["designer"]),
                    tags=list(resolved_sync["tags"]),
                    update_display=bool(resolved_sync["update_display"]),
                    fill_blank_only=bool(resolved_sync["fill_blank_only"]),
                    playlist_ids=list(plan.get("popper_playlists") or ()),
                    popper_media=(
                        Path(str(plan["popper_media"]))
                        if plan.get("popper_media")
                        else None
                    ),
                    dry_run=False,
                )
            except RuntimeError as exc:
                msg = str(exc)
                if "Close PinUP Popper" in msg or is_popper_running():
                    popper_pending = True
                    warnings.append(
                        f"Popper DB update deferred because PinUP Popper is running: {msg}"
                    )
                else:
                    raise

    # 6. Post-install cleanup of imported files/archives (only after install/Popper succeeds)
    cleaned_imports: list[dict[str, Any]] = []
    for act in plan.get("import_cleanup_actions") or []:
        op = str(act.get("action") or "")
        src = Path(act["source"])
        raw_dest = str(act.get("dest") or "")
        final_dst_str = raw_dest
        try:
            if op == "ARCHIVE_IMPORT":
                dest = Path(raw_dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                final_dst = dest
                if final_dst.exists():
                    is_dir = bool(act.get("is_dir")) or src.is_dir()
                    candidate_name = (
                        f"{dest.name}_{stamp}"
                        if is_dir
                        else f"{dest.stem}_{stamp}{dest.suffix}"
                    )
                    final_dst = dest.with_name(candidate_name)
                    idx = 1
                    while final_dst.exists():
                        candidate_name = (
                            f"{dest.name}_{stamp}_{idx}"
                            if is_dir
                            else f"{dest.stem}_{stamp}_{idx}{dest.suffix}"
                        )
                        final_dst = dest.with_name(candidate_name)
                        idx += 1
                final_dst_str = str(final_dst)
                shutil.move(str(src), str(final_dst))
                cleaned_imports.append(
                    {
                        "action": op,
                        "source": str(src),
                        "dest": final_dst_str,
                        "ok": True,
                        "error": "",
                    }
                )
            elif op == "DELETE_IMPORT":
                if src.is_dir():
                    shutil.rmtree(src)
                else:
                    src.unlink()
                cleaned_imports.append(
                    {
                        "action": op,
                        "source": str(src),
                        "dest": "",
                        "ok": True,
                        "error": "",
                    }
                )
        except OSError as exc:
            err_msg = str(exc)
            warnings.append(f"Imported file cleanup failed for {src.name}: {err_msg}")
            cleaned_imports.append(
                {
                    "action": op,
                    "source": str(src),
                    "dest": final_dst_str,
                    "ok": False,
                    "error": err_msg,
                }
            )

    return {
        "ok": True,
        "folder_name": folder_name,
        "dest_dir": str(dest_dir),
        "vpx_filename": vpx_filename,
        "rom": str(plan.get("rom") or meta.get("rom") or ""),
        "is_upgrade": bool(plan.get("is_upgrade")),
        "info_path": str(info_path),
        "archived_files": archived_files,
        "copied_files": copied_files,
        "patched_vpx": patched_vpx,
        "vpu_patched": bool(patched_vpx),
        "scoreview_result": scoreview_result,
        "popper": popper_result,
        "popper_result": popper_result,
        "popper_pending": popper_pending,
        "cleaned_imports": cleaned_imports,
        "imported_files_action": str(plan.get("imported_files_action") or "keep"),
        "warnings": warnings,
    }


__all__ = [
    "ARCHIVE_EXTENSIONS",
    "DownloadsWatcher",
    "SEVENZIP_EXTENSIONS",
    "StagedItem",
    "classify_staged_paths",
    "default_downloads_dir",
    "execute_table_install",
    "extract_archive",
    "extract_folder_variant_suffix",
    "find_7zip",
    "find_archive_extractor",
    "list_rom_variant_candidates",
    "normalize_imported_files_action",
    "plan_imported_files_cleanup",
    "plan_table_install",
    "resolve_central_roms",
    "sanitize_folder_name",
    "suggest_folder_name",
    "suggest_unique_folder_name",
    "suggest_variant_tag",
]
