#!/usr/bin/env python3
"""Migrate a Visual Pinball 10.8 / PinUP Popper cabinet to VPX 10.9 table folders.

Each ``<TableName>.vpx`` becomes ``<Tables>/<TableName>/`` with the companions
VPX 10.9 looks up beside the table: backglass, POV, ini, PinMAME ROM (plus a
split-set parent zip via PinMAME ``-listclones`` / ``gamelist.txt`` / heuristic
fallback), plus all other potential ROMs from conditional branches or comments
in the script, nvram, cfg, samples, alternate sound, Serum/VNI colorization,
PuP-Pack, music, UltraDMD/FlexDMD, external scripts, Popper media, a
``<TableName>.info`` file for frontends, and ``user/VPReg.stg``. Tables that
call SaveValue or LoadValue receive a per-table split of ``User/VPReg.stg``
when their registry key can be isolated, or a copy of the shared registry
otherwise. ``--empty-vpreg`` writes an empty file instead. Parked backglasses
renamed so a PuP-Pack could run (e.g., ``.directb2s.bak``, ``.directb2s.disabled``,
``.BG``, etc.) are detected automatically via XML header inspection (``--parked-b2s auto``)
and copied back as ``<TableName>.directb2s``.

Shared files (a ROM, PuP pack, music file, script, or the shared registry
used by more than one table) are always copied, even with ``--move``, so
the next table still has them. ``--move`` moves only files that a single
table references (and downgrades to COPY if any table fails to scan).
``--hardlink`` hardlinks immutable files on the same volume while still copying
mutable state (nvram, cfg, ini, VPReg.stg, info, alias.txt).

The default is a dry-run. Nothing is written except the CSV report until you
pass ``--execute``. ``--no-split-parents`` skips split-set parent zips.

When ``PUPDatabase.db`` is readable, the Visual Pinball emulator row supplies
launch, tables, ROM, and media folders, plus the IgnoreFileScan names to
skip. An explicit flag wins. Point ``--source-vpx`` or ``--source-vpinmame``
somewhere else and the folders under that root follow it, unless you also
pass that folder's flag. On Windows without a Popper database, VPX/VPinMAME
registry keys are checked before falling back to the built-in defaults
(``C:\\Visual Pinball`` and ``C:\\PinUPSystem``).

Examples
--------
Preview every action, including which files would be moved vs copied::

    python migrate_vpx109.py --dry-run
    python migrate_vpx109.py --dry-run --move

Apply a non-destructive copy, leaving 10.8 where it is::

    python migrate_vpx109.py --execute

Move unique files and copy shared ones::

    python migrate_vpx109.py --execute --move

Hardlink immutable files on the same drive to save space::

    python migrate_vpx109.py --execute --hardlink

Prototype one table from a backup without touching that backup::

    python migrate_vpx109.py --dry-run \\
        --source-vpx "/Volumes/Backup Plus/Pinball Backup/Visual Pinball" \\
        --source-vpinmame "/Volumes/Backup Plus/Pinball Backup/Visual Pinball/VPinMAME" \\
        --source-popper-media "/Volumes/Backup Plus/Pinball Backup/PinUPSystem/POPMedia/Visual Pinball X" \\
        --source-pupvideos "/Volumes/Backup Plus/Pinball Backup/PinUPSystem/PUPVideos" \\
        --source-popper-db "/Volumes/Backup Plus/Pinball Backup/PinUPSystem/PUPDatabase.db" \\
        --dest-tables "./sample-tables" \\
        --only "Attack from Mars (Bally 1995)"

No third-party packages are required (Python 3.9+ standard library only).
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import configparser
import csv
import html
import io
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import traceback
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Iterable, Iterator, Sequence

try:
    import olefile
except ImportError:  # pure-Python CompoundFileReader handles .vpx and VPReg.stg with zero deps
    olefile = None  # type: ignore[assignment]


__version__ = "1.0.8-rc6"

# Built-in Windows paths. A Popper emulator path that exists on disk is
# preferred, and an explicit flag wins over both. Child folders follow
# --source-vpx or --source-vpinmame when that parent flag is set and the
# child flag is left unset.
DEFAULT_SOURCE_VPX = r"C:\Visual Pinball"
DEFAULT_SOURCE_TABLES = r"C:\Visual Pinball\Tables"
DEFAULT_SOURCE_MUSIC = r"C:\Visual Pinball\Music"
DEFAULT_SOURCE_USER = r"C:\Visual Pinball\User"
DEFAULT_SOURCE_SCRIPTS = r"C:\Visual Pinball\Scripts"
DEFAULT_SOURCE_POV = r"C:\Visual Pinball\POV"
DEFAULT_SOURCE_VPINMAME = r"C:\Visual Pinball\VPinMAME"
DEFAULT_SOURCE_ROMS = r"C:\Visual Pinball\VPinMAME\roms"
DEFAULT_SOURCE_NVRAM = r"C:\Visual Pinball\VPinMAME\nvram"
DEFAULT_SOURCE_CFG = r"C:\Visual Pinball\VPinMAME\cfg"
DEFAULT_SOURCE_ALTSOUND = r"C:\Visual Pinball\VPinMAME\altsound"
DEFAULT_SOURCE_ALTCOLOR = r"C:\Visual Pinball\VPinMAME\altcolor"
DEFAULT_SOURCE_SAMPLES = r"C:\Visual Pinball\VPinMAME\samples"
DEFAULT_SOURCE_VPMALIAS = r"C:\Visual Pinball\VPinMAME\VPMAlias.txt"
DEFAULT_POPPER_MEDIA = r"C:\PinUPSystem\POPMedia\Visual Pinball X"
DEFAULT_PUPVIDEOS = r"C:\PinUPSystem\PUPVideos"
DEFAULT_POPPER_DB = r"C:\PinUPSystem\PUPDatabase.db"
DEFAULT_DEST_TABLES = r"C:\VisualPinball109\Tables"
DEFAULT_CONFIG_NAME = "migrate_vpx109.ini"

# Shipped with VPX. Referenced by GetTextFile, but they belong to the 10.9
# install rather than to one table. Names are compared case-insensitively.
CORE_VBS = {
    "core.vbs",
    "controller.vbs",
    "vpmkeys.vbs",
    "b2s.vbs",
    "wpc.vbs",
    "wpc_ph.vbs",
    "s11.vbs",
    "s4.vbs",
    "s6.vbs",
    "s7.vbs",
    "s8.vbs",
    "de.vbs",
    "de2.vbs",
    "sam.vbs",
    "sega.vbs",
    "sega2.vbs",
    "stern.vbs",
    "sys80.vbs",
    "sys80a.vbs",
    "bally.vbs",
    "ballyg.vbs",
    "gts1.vbs",
    "gts3.vbs",
    "atari.vbs",
    "capcom.vbs",
    "hankin.vbs",
    "inder.vbs",
    "jvh.vbs",
    "ltd.vbs",
    "nuova.vbs",
    "peyper.vbs",
    "sleic.vbs",
    "taito.vbs",
    "zac.vbs",
    "zac1.vbs",
    "zac2.vbs",
    "play1.vbs",
    "play2.vbs",
    "play4.vbs",
    "mac.vbs",
    "mrgame.vbs",
    "spinball.vbs",
    "gameplan.vbs",
    "6803.vbs",
}

# Popper folder name -> the type prefix VPX 10.9 FileLayout.md expects.
# Any other media folder is copied under its on-disk name. Menu and System
# are launcher assets, not per-table media.
MEDIA_TYPES = {
    "backglass": "Backglass",
    "playfield": "Playfield",
    "wheel": "Wheel",
    "scoreview": "ScoreView",
    "dmd": "DMD",
    "fulldmd": "FullDMD",
    "audio": "Audio",
    "audiolaunch": "AudioLaunch",
    "gamehelp": "GameHelp",
    "gameinfo": "GameInfo",
    "loading": "Loading",
    "menu": "Menu",
    "topper": "Topper",
}

# Priority order of Popper media folders mapped to VPX 10.9 Frontend's `(ScoreView)` browsing slot.
# FullDMD / Menu (16:9 full-screen ScoreView backgrounds) take precedence over narrow 4:1 DMD clips.
SCOREVIEW_BROWSING_FOLDERS = ("scoreview", "fulldmd", "menu", "dmd")

SIDECAR_SUFFIXES = {".directb2s", ".ini", ".res", ".info", ".vbs", ".pdf", ".png", ".txt", ".jpg"}
AUDIO_EXT = {".mp3", ".ogg", ".wav", ".wma", ".flac"}
SERUM_EXT = {".crz", ".crom", ".cromc"}
VNI_EXT = {".vni", ".pal", ".pac"}
SKIP_COLOR_EXT = {".bak", ".ds_store"}
USER_DENY = {"log.txt", "user.txt", "vpreg.stg", "vpsaveedit.exe"}
VPM_HW_VBS = CORE_VBS - {"core.vbs", "controller.vbs", "vpmkeys.vbs", "b2s.vbs"}
PATH_IDENTS = {
    "curdir",
    "userdirectory",
    "tablesdirectory",
    "tablesdir",
    "tablename",
    "directory",
    "gamedirectory",
    "getmusicfolder",
    "musicdirectory",
    "musicdir",
}
GENERIC_DMD_NAMES = {"flexdmd", "ultradmd", "dmd"}
PUP_PLACEHOLDERS = {"pup-pack_name", "yourgame", "puppackname", "puppack_name"}
NIX_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
NIX_VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm"}
MUTABLE_KINDS = {
    "nvram",
    "cfg",
    "vpreg",
    "ini",
    "info",
    "alias",
    "user",
    "nix",
    "nix_bg",
    "pup_fulldmd_cfg",
    "directb2s_mutable",
    "directb2s_overlay",
    "b2s_overlay_meta",
}

SCRIPT_START = re.compile(
    r"(?i)(?:option\s+explicit|executeglobal\s+gettextfile|(?<![\w])cgamename\s*=|sub\s+table\d*_init)"
)
ASSIGN_RE = re.compile(
    r'(?i)^\s*(?:(?:Public|Private|Dim)\s+)?(?:Const\s+)?([A-Za-z_][\w]*)\s*=\s*(.+)$'
)
CGAME_ASSIGN_RE = re.compile(
    r'(?i)(?:^|\b(?:Public|Private|Dim|Const|Then)\s+)cGameName\s*=\s*(.+)$'
)
CGAME_COMPARE_RE = re.compile(r'(?i)\b(?:If|ElseIf)\b[^:]*\bcGameName\s*=\s*"([^"]+)"')
GAMENAME_ASSIGN_RE = re.compile(r'(?i)\.GameName\s*=\s*(.+)$')
PUP_RE = re.compile(r'(?i)(?:^|\b(?:Public|Private|Dim|Const|Then)\s+)cPuPPack\s*=\s*(.+)$')
PUP_B2SINIT_RE = re.compile(r'(?i)PuPlayer\.B2SInit\s*(?:\(\s*)?""\s*,\s*([^,)\r\n]+)')
PUP_INIT_RE = re.compile(r'(?i)PuPlayer\.Init\s*(?:\(\s*)?([^,)\r\n]+)')
PLAYMUSIC_CALL_RE = re.compile(r"(?i)(?<![\w])PlayMusic\b(?:\s*\(\s*|\s+)(.+)$")
PLAYMUSIC_LITERAL_RE = re.compile(r'(?i)(?<![\w])PlayMusic\s*(?:\(\s*)?"[^"]+"\s*(?:,|\)|$)')
PUP_AUDIO_CALL_RE = re.compile(r"(?i)(?<![\w])(?:playmedia|pup_audio\w*|puplayer\.|playsound\w*)\b")
AUDIO_QUOTE_RE = re.compile(r'(?i)"([^"]+\.(?:mp3|ogg|wav|wma|flac))"')
GETTEXT_RE = re.compile(r'(?i)GetTextFile\s*\(\s*"([^"]+)"')
PROJECT_RE = re.compile(r"(?i)(?:SetProjectFolder\s+|\.ProjectFolder\s*=\s*)(.+)$")
QUOTE_RE = re.compile(r'"([^"]*)"')
SAVEVALUE_CALL_RE = re.compile(r"(?i)(?<![\w])(?:SaveValue|LoadValue)\s*(?:\(\s*|\s+)([^,\r\n]+)")
SAVEVALUE_RE = re.compile(r"(?i)(?<![\w])(?:SaveValue|LoadValue)\b")
VPINSPA_RE = re.compile(r'(?i)CreateObject\s*\(\s*"VPinSPA\.Controller"\s*\)')
LOADVPM_CALL_RE = re.compile(r"(?i)^(?:Call\s+)?LoadVPM\b")
SELECT_CASE_RE = re.compile(r"(?i)^Select\s+Case\s+([A-Za-z_][\w]*)\b")
CASE_RE = re.compile(r"(?i)^Case\s+(.+)$")
IF_EQ_RE = re.compile(r"(?i)^(?:If|ElseIf)\s+([A-Za-z_][\w]*)\s*=\s*([^\s]+)\s+Then(?:\s+(.*))?$")
ELSE_RE = re.compile(r"(?i)^Else(?:\s+(.*))?$")
END_IF_RE = re.compile(r"(?i)^End\s+If\b")
END_SELECT_RE = re.compile(r"(?i)^End\s+Select\b")
MUSIC_DIR_VAR_RE = re.compile(r"(?i)^(?:MusicSubDirectory|MusicDirectory|MusicFolder|MusicDir)$")
ROM_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]{2,}$")
CONTROL_RE = re.compile(
    r"(?i)^(if|elseif|else|for|while|select|case|call|with|sub|function|end|loop|next|wend|exit|dim|redim|set)\b"
)


@dataclass
class ScriptInfo:
    """What one VBScript (a table, or a script it includes) asked for."""

    roms: list[str] = field(default_factory=list)
    conditional_roms: list[str] = field(default_factory=list)
    alternate_roms: list[str] = field(default_factory=list)
    game_name_literals: list[str] = field(default_factory=list)
    pup_packs: list[str] = field(default_factory=list)
    music: list[str] = field(default_factory=list)
    music_folders: list[str] = field(default_factory=list)
    music_prefixes: list[str] = field(default_factory=list)
    dynamic_music: int = 0
    includes: list[str] = field(default_factory=list)
    project_folders: list[str] = field(default_factory=list)
    quoted: list[str] = field(default_factory=list)
    vpreg_keys: list[str] = field(default_factory=list)
    uses_vpreg: bool = False
    uses_vpinmame: bool = False
    uses_vpinspa: bool = False


@dataclass
class Transfer:
    action: str  # COPY, MOVE, LINK, CREATE, UPDATE, EXTRACT, or REMOVE
    source: Path | None
    dest: Path
    kind: str
    note: str = ""
    shared: bool = False
    payload: bytes | None = None
    merge_sections: list[tuple[str, dict[str, str], str]] = field(default_factory=list)
    already_exists: bool = False
    status: str = ""
    size_bytes: int = 0


@dataclass
class TablePlan:
    stem: str
    vpx: Path
    dest_dir: Path
    rom: str | None = None
    rom_source: str = ""
    base_rom: str | None = None
    parent_roms: list[str] = field(default_factory=list)
    alternate_roms: list[str] = field(default_factory=list)
    pup_pack: str | None = None
    pup_explicit: bool = False
    pup_dir: Path | None = None
    transfers: list[Transfer] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    shared_overrides: list[str] = field(default_factory=list)
    source_keys: set[str] = field(default_factory=set)
    selected: bool = True
    error: str = ""
    used_popper: bool = False
    size_bytes: int = 0
    new_disk_bytes: int = 0


@dataclass
class SizeEstimate:
    """Mode-aware migration disk space estimates across all selected tables."""

    total_bytes: int = 0
    copy_bytes: int = 0
    move_bytes: int = 0
    link_bytes: int = 0
    create_bytes: int = 0
    mode_label: str = "copy"

    @property
    def estimated_new_same_drive(self) -> int:
        """Extra disk space required when destination is on the same drive as source."""

        return self.copy_bytes + self.create_bytes

    @property
    def estimated_new_cross_drive(self) -> int:
        """Destination disk space required when migrating to a different drive/volume."""

        return self.total_bytes


def eprint(message: str) -> None:
    print(message, file=sys.stderr)


def source_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def resolve_under(
    explicit: str | None,
    default_path: str,
    parent: Path,
    parent_default: str,
    child: str,
) -> Path:
    """Pick an explicit path, the cabinet default, or ``parent/child``.

    An omitted flag keeps ``default_path`` while ``parent`` is still the
    cabinet default. Moving the parent (``--source-vpx`` or
    ``--source-vpinmame``) carries the unset child along.
    """

    if explicit:
        return Path(explicit)
    if source_key(parent) == source_key(Path(parent_default)):
        return Path(default_path)
    return parent / child


def choose_child(
    explicit: str | None,
    default_path: str,
    parent: Path,
    parent_default: str,
    child: str,
    parent_explicit: bool,
    db_dir: Path | None,
) -> Path:
    """Explicit flag, then an explicit parent, then a Popper directory, then the default."""

    if explicit:
        return Path(explicit)
    followed = resolve_under(None, default_path, parent, parent_default, child)
    if parent_explicit:
        return followed
    if db_dir is not None:
        return db_dir
    return followed


def existing_dir(value: str) -> Path | None:
    if not value:
        return None
    path = Path(value)
    try:
        if path.is_dir():
            return path
    except OSError:
        return None
    return None


def ignore_keys(text: str) -> set[str]:
    """Case-folded filenames and stems from a Popper IgnoreFileScan list."""

    keys: set[str] = set()
    for line in text.splitlines():
        name = line.strip().strip('"')
        if not name or name.startswith("#"):
            continue
        keys.add(name.casefold())
        keys.add(Path(name).name.casefold())
        keys.add(Path(name).stem.casefold())
    return keys


def ignored_table(path: Path, keys: set[str]) -> bool:
    return path.name.casefold() in keys or path.stem.casefold() in keys


def parse_parked_b2s(value: str | None) -> tuple[str, tuple[str, ...]]:
    """Parse ``--parked-b2s`` into ``(mode, suffixes)``.

    ``auto`` (default) content-sniffs candidate sidecars for ``<DirectB2SData``
    XML headers. ``none`` disables parked-backglass restoration. Otherwise a
    comma-separated list of suffixes (e.g. ``.BG,.directb2s.bak``) is matched.
    """

    if value is None:
        return ("auto", ())
    cleaned = value.strip()
    low = cleaned.casefold()
    if not cleaned or low == "auto":
        return ("auto", ())
    if low in {"none", "off", "false", "disabled"}:
        return ("none", ())
    suffixes: list[str] = []
    for raw in cleaned.split(","):
        part = raw.strip()
        if not part:
            continue
        if not part.startswith("."):
            part = "." + part
        suffixes.append(part.casefold())
    return ("explicit", tuple(dict.fromkeys(suffixes))) if suffixes else ("auto", ())


def is_directb2s_file(path: Path) -> bool:
    """Return True when ``path`` begins with a DirectB2S XML header."""

    try:
        with path.open("rb") as handle:
            head = handle.read(512)
    except OSError:
        return False
    return b"directb2sdata" in head.lower()


def media_folder_label(
    folder_name: str, display_name: str, skip_menu: bool = False
) -> str | None:
    """Popper media type for one folder. System is not table media; Menu is optional."""

    key = folder_name.casefold()
    if key == "system" or (skip_menu and key == "menu"):
        return None
    return MEDIA_TYPES.get(key, display_name)


def is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except (ValueError, OSError):
        return False
    return True


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _cfb_name_key(name: str) -> tuple[int, str]:
    """MS-CFB directory sibling sort order: length first, then uppercase UTF-16."""

    return (len(name), name.upper())


def _cfb_build_bst(
    indices: list[int],
    names: dict[int, str],
    left_sib: dict[int, int],
    right_sib: dict[int, int],
    colors: dict[int, int],
) -> int:
    """Arrange sibling directory entry IDs into a valid balanced red-black tree."""

    NOSTREAM = 0xFFFFFFFF
    ordered = sorted(indices, key=lambda idx: _cfb_name_key(names[idx]))
    if not ordered:
        return NOSTREAM
    max_depth = ordered and (len(ordered).bit_length() - 1)

    def build(lo: int, hi: int, depth: int) -> int:
        if lo > hi:
            return NOSTREAM
        mid = (lo + hi) // 2
        node = ordered[mid]
        left_sib[node] = build(lo, mid - 1, depth + 1)
        right_sib[node] = build(mid + 1, hi, depth + 1)
        # Keep every complete level black; only leaves on an incomplete deepest level are red.
        colors[node] = 0 if (depth == max_depth and depth > 0) else 1
        return node

    root = build(0, len(ordered) - 1, 0)
    colors[root] = 1
    return root


def build_compound_file(storages: dict[str, dict[str, bytes]]) -> bytes:
    """Build a valid MS-CFB v3 OLE compound file for ``user/VPReg.stg``.

    ``storages`` maps top-level storage names (e.g., table registry keys) to
    ``{stream_name: data}``. Streams under 4096 bytes are stored in the Mini
    Stream per MS-CFB §2.2; larger streams use regular 512-byte sectors.
    """

    SECTOR = 512
    MINI_SECTOR = 64
    MINI_CUTOFF = 4096
    FREESECT = 0xFFFFFFFF
    ENDOFCHAIN = 0xFFFFFFFE
    FATSECT = 0xFFFFFFFD
    NOSTREAM = 0xFFFFFFFF

    regular_sectors: list[bytes] = []
    fat_entries: list[int] = []
    mini_stream = bytearray()
    minifat_entries: list[int] = []

    def alloc_regular(data: bytes) -> int:
        if not data:
            return ENDOFCHAIN
        start = len(regular_sectors)
        chunks = [data[i : i + SECTOR] for i in range(0, len(data), SECTOR)]
        for offset, chunk in enumerate(chunks):
            regular_sectors.append(chunk.ljust(SECTOR, b"\x00"))
            is_last = offset == len(chunks) - 1
            fat_entries.append(ENDOFCHAIN if is_last else start + offset + 1)
        return start

    def alloc_mini(data: bytes) -> int:
        if not data:
            return ENDOFCHAIN
        start = len(minifat_entries)
        chunks = [data[i : i + MINI_SECTOR] for i in range(0, len(data), MINI_SECTOR)]
        for offset, chunk in enumerate(chunks):
            mini_stream.extend(chunk.ljust(MINI_SECTOR, b"\x00"))
            is_last = offset == len(chunks) - 1
            minifat_entries.append(ENDOFCHAIN if is_last else start + offset + 1)
        return start

    # Directory entry records: (name, obj_type, start_sector, size)
    dir_records: list[list[object]] = [["Root Entry", 5, ENDOFCHAIN, 0]]
    names: dict[int, str] = {0: "Root Entry"}
    left_sib: dict[int, int] = {0: NOSTREAM}
    right_sib: dict[int, int] = {0: NOSTREAM}
    child_id: dict[int, int] = {0: NOSTREAM}
    colors: dict[int, int] = {0: 1}

    top_ids: list[int] = []
    for storage_name, streams in storages.items():
        storage_id = len(dir_records)
        dir_records.append([storage_name, 1, 0, 0])
        names[storage_id] = storage_name
        left_sib[storage_id] = NOSTREAM
        right_sib[storage_id] = NOSTREAM
        child_id[storage_id] = NOSTREAM
        colors[storage_id] = 1
        top_ids.append(storage_id)

        stream_ids: list[int] = []
        for stream_name, data in streams.items():
            sid = len(dir_records)
            if not data:
                start_sec = ENDOFCHAIN
            elif len(data) < MINI_CUTOFF:
                start_sec = alloc_mini(data)
            else:
                start_sec = alloc_regular(data)
            dir_records.append([stream_name, 2, start_sec, len(data)])
            names[sid] = stream_name
            left_sib[sid] = NOSTREAM
            right_sib[sid] = NOSTREAM
            child_id[sid] = NOSTREAM
            colors[sid] = 1
            stream_ids.append(sid)
        child_id[storage_id] = _cfb_build_bst(stream_ids, names, left_sib, right_sib, colors)

    child_id[0] = _cfb_build_bst(top_ids, names, left_sib, right_sib, colors)

    # Store the Mini Stream in regular sectors (if non-empty) and wire it to Root Entry.
    if mini_stream:
        mini_start = alloc_regular(bytes(mini_stream))
        dir_records[0][2] = mini_start
        dir_records[0][3] = len(mini_stream)

    # MiniFAT sectors
    minifat_start = ENDOFCHAIN
    minifat_sector_count = 0
    if minifat_entries:
        entries_per_sector = SECTOR // 4
        while len(minifat_entries) % entries_per_sector != 0:
            minifat_entries.append(FREESECT)
        minifat_bytes = b"".join(val.to_bytes(4, "little") for val in minifat_entries)
        minifat_start = alloc_regular(minifat_bytes)
        minifat_sector_count = len(minifat_bytes) // SECTOR

    # Directory sectors (4 entries of 128 bytes per 512-byte sector)
    dir_bytes = bytearray()
    for idx, (entry_name, obj_type, start_sec, size) in enumerate(dir_records):
        encoded = str(entry_name).encode("utf-16-le")[:62] + b"\x00\x00"
        entry = bytearray(128)
        entry[0:64] = encoded.ljust(64, b"\x00")
        entry[64:66] = len(encoded).to_bytes(2, "little")
        entry[66] = int(obj_type)
        entry[67] = colors[idx]
        entry[68:72] = left_sib[idx].to_bytes(4, "little")
        entry[72:76] = right_sib[idx].to_bytes(4, "little")
        entry[76:80] = child_id[idx].to_bytes(4, "little")
        entry[116:120] = int(start_sec).to_bytes(4, "little")
        entry[120:124] = int(size).to_bytes(4, "little")
        dir_bytes.extend(entry)
    while len(dir_bytes) % SECTOR != 0:
        dir_bytes.extend(bytes(128))
    dir_start = alloc_regular(bytes(dir_bytes))

    # FAT sectors (each holds 128 4-byte sector pointers; FAT sectors mark themselves FATSECT)
    entries_per_fat = SECTOR // 4
    fat_count = 1
    while (len(fat_entries) + fat_count) > fat_count * entries_per_fat:
        fat_count += 1
    if fat_count > 109:
        raise ValueError("VPReg.stg split exceeds 109 FAT sectors")
    fat_sector_ids: list[int] = []
    for _ in range(fat_count):
        fat_sector_ids.append(len(fat_entries))
        fat_entries.append(FATSECT)
    while len(fat_entries) < fat_count * entries_per_fat:
        fat_entries.append(FREESECT)
    for idx in range(fat_count):
        chunk = fat_entries[idx * entries_per_fat : (idx + 1) * entries_per_fat]
        regular_sectors.append(b"".join(val.to_bytes(4, "little") for val in chunk))

    header = bytearray(SECTOR)
    header[0:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    header[24:26] = (0x003E).to_bytes(2, "little")
    header[26:28] = (0x0003).to_bytes(2, "little")
    header[28:30] = (0xFFFE).to_bytes(2, "little")
    header[30:32] = (9).to_bytes(2, "little")
    header[32:34] = (6).to_bytes(2, "little")
    header[44:48] = fat_count.to_bytes(4, "little")
    header[48:52] = dir_start.to_bytes(4, "little")
    header[56:60] = MINI_CUTOFF.to_bytes(4, "little")
    header[60:64] = minifat_start.to_bytes(4, "little")
    header[64:68] = minifat_sector_count.to_bytes(4, "little")
    header[68:72] = ENDOFCHAIN.to_bytes(4, "little")
    for slot in range(109):
        value = fat_sector_ids[slot] if slot < len(fat_sector_ids) else FREESECT
        header[76 + slot * 4 : 80 + slot * 4] = value.to_bytes(4, "little")
    return bytes(header) + b"".join(regular_sectors)


def empty_compound_file() -> bytes:
    """A valid empty OLE compound file, which is what an empty VPReg.stg is."""

    return build_compound_file({})


class CompoundFileReader:
    """Minimal zero-dependency MS-CFB v3/v4 (OLE Compound File) reader.

    Reads streams from ``.vpx`` tables (both v3 512-byte and v4 4096-byte
    sectors, including DIFAT chains for 100+ MB tables) and ``VPReg.stg``
    without external packages. Only seeks to the sectors of requested streams.
    """

    MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    FREESECT = 0xFFFFFFFF
    ENDOFCHAIN = 0xFFFFFFFE
    NOSTREAM = 0xFFFFFFFF

    def __init__(self, path: Path) -> None:
        self._fp: BinaryIO = path.open("rb")
        try:
            header = self._fp.read(512)
            if len(header) < 512 or header[:8] != self.MAGIC:
                raise ValueError("not an OLE compound file")
            self.major_version = struct.unpack_from("<H", header, 26)[0]
            sector_shift = struct.unpack_from("<H", header, 30)[0]
            mini_shift = struct.unpack_from("<H", header, 32)[0]
            if sector_shift not in (9, 12) or mini_shift != 6:
                raise ValueError(f"unsupported CFB sector shift {sector_shift}/{mini_shift}")
            self.sector_size = 1 << sector_shift
            self.mini_sector_size = 1 << mini_shift
            self.first_dir_sector = struct.unpack_from("<I", header, 48)[0]
            self.mini_cutoff = struct.unpack_from("<I", header, 56)[0]
            self.first_minifat_sector = struct.unpack_from("<I", header, 60)[0]
            self.first_difat_sector = struct.unpack_from("<I", header, 68)[0]
            self.difat_count = struct.unpack_from("<I", header, 72)[0]

            # Build DIFAT -> FAT sector ID list
            fat_sector_ids = [
                sid
                for sid in struct.unpack_from("<109I", header, 76)
                if sid < 0xFFFFFFFA
            ]
            difat_sec = self.first_difat_sector
            seen_difat: set[int] = set()
            entries_per_difat = (self.sector_size // 4) - 1
            while difat_sec < 0xFFFFFFFA and difat_sec not in seen_difat and len(seen_difat) <= self.difat_count + 16:
                seen_difat.add(difat_sec)
                raw = self._read_sector(difat_sec)
                vals = struct.unpack_from(f"<{entries_per_difat + 1}I", raw, 0)
                fat_sector_ids.extend(sid for sid in vals[:-1] if sid < 0xFFFFFFFA)
                difat_sec = vals[-1]

            # Load FAT
            per_fat = self.sector_size // 4
            self._fat: list[int] = []
            for fsid in fat_sector_ids:
                raw = self._read_sector(fsid)
                self._fat.extend(struct.unpack_from(f"<{per_fat}I", raw, 0))

            # Load Directory entries
            dir_bytes = self._read_regular_chain(self.first_dir_sector)
            self._dir_entries: list[tuple[str, int, int, int, int, int, int]] = []
            for off in range(0, len(dir_bytes), 128):
                chunk = dir_bytes[off : off + 128]
                if len(chunk) < 128:
                    break
                name_len = struct.unpack_from("<H", chunk, 64)[0]
                obj_type = chunk[66]
                left_id, right_id, child_id = struct.unpack_from("<3I", chunk, 68)
                start_sec = struct.unpack_from("<I", chunk, 116)[0]
                if self.major_version >= 4:
                    size = struct.unpack_from("<Q", chunk, 120)[0]
                else:
                    size = struct.unpack_from("<I", chunk, 120)[0]
                if 2 <= name_len <= 64:
                    raw_name = chunk[: name_len - 2]
                    name = raw_name.decode("utf-16-le", errors="replace")
                else:
                    name = ""
                self._dir_entries.append((name, obj_type, left_id, right_id, child_id, start_sec, size))

            if not self._dir_entries or self._dir_entries[0][1] != 5:
                raise ValueError("missing CFB root entry")
            self._root_start = self._dir_entries[0][5]
            self._root_size = self._dir_entries[0][6]
            self._minifat: list[int] | None = None
            self._ministream: bytes | None = None

            # Walk directory tree into {path_tuple: (start_sector, size)}
            self._streams: dict[tuple[str, ...], tuple[int, int]] = {}
            self._walk_dir(self._dir_entries[0][4], (), set())
        except BaseException:
            self._fp.close()
            raise

    def __enter__(self) -> "CompoundFileReader":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._fp.close()

    def _read_sector(self, sector_id: int) -> bytes:
        self._fp.seek((sector_id + 1) * self.sector_size)
        return self._fp.read(self.sector_size)

    def _read_regular_chain(self, start_sector: int, max_bytes: int | None = None) -> bytes:
        if start_sector >= 0xFFFFFFFA:
            return b""
        chunks: list[bytes] = []
        total = 0
        sec = start_sector
        seen: set[int] = set()
        fat_len = len(self._fat)
        while sec < 0xFFFFFFFA and sec < fat_len and sec not in seen:
            seen.add(sec)
            data = self._read_sector(sec)
            chunks.append(data)
            total += len(data)
            if max_bytes is not None and total >= max_bytes:
                break
            sec = self._fat[sec]
        joined = b"".join(chunks)
        return joined[:max_bytes] if max_bytes is not None else joined

    def _ensure_mini(self) -> None:
        if self._minifat is not None:
            return
        if self.first_minifat_sector >= 0xFFFFFFFA or self._root_start >= 0xFFFFFFFA:
            self._minifat = []
            self._ministream = b""
            return
        mf_bytes = self._read_regular_chain(self.first_minifat_sector)
        count = len(mf_bytes) // 4
        self._minifat = list(struct.unpack_from(f"<{count}I", mf_bytes, 0))
        self._ministream = self._read_regular_chain(self._root_start, self._root_size)

    def _walk_dir(self, entry_id: int, prefix: tuple[str, ...], visited: set[int]) -> None:
        if entry_id == self.NOSTREAM or entry_id >= len(self._dir_entries) or entry_id in visited:
            return
        visited.add(entry_id)
        name, obj_type, left_id, right_id, child_id, start_sec, size = self._dir_entries[entry_id]
        self._walk_dir(left_id, prefix, visited)
        if obj_type == 1:  # storage
            self._walk_dir(child_id, prefix + (name,), set())
        elif obj_type == 2:  # stream
            self._streams[prefix + (name,)] = (start_sec, size)
        self._walk_dir(right_id, prefix, visited)

    def listdir(self) -> list[list[str]]:
        return [list(key) for key in self._streams]

    def get_size(self, entry: Sequence[str]) -> int:
        return self._streams[tuple(entry)][1]

    def read_stream(self, entry: Sequence[str]) -> bytes:
        start_sec, size = self._streams[tuple(entry)]
        if size == 0 or start_sec >= 0xFFFFFFFA:
            return b""
        if size < self.mini_cutoff:
            self._ensure_mini()
            assert self._minifat is not None and self._ministream is not None
            chunks: list[bytes] = []
            total = 0
            sec = start_sec
            seen: set[int] = set()
            msize = self.mini_sector_size
            mf_len = len(self._minifat)
            while sec < 0xFFFFFFFA and sec < mf_len and sec not in seen and total < size:
                seen.add(sec)
                off = sec * msize
                chunks.append(self._ministream[off : off + msize])
                total += msize
                sec = self._minifat[sec]
            return b"".join(chunks)[:size]
        return self._read_regular_chain(start_sec, size)


def is_cfb_file(path: Path) -> bool:
    try:
        with path.open("rb") as fp:
            return fp.read(8) == CompoundFileReader.MAGIC
    except OSError:
        return False


def read_vpreg_storages(path: Path) -> dict[str, tuple[str, dict[str, bytes]]]:
    """Read top-level storages from a shared ``User/VPReg.stg``.

    Uses the built-in zero-dependency ``CompoundFileReader`` (falling back to
    ``olefile`` only if installed and needed).
    Returns ``{casefolded_storage_name: (original_name, {stream_name: bytes})}``.
    """

    if not path.is_file() or not is_cfb_file(path):
        return {}
    result: dict[str, tuple[str, dict[str, bytes]]] = {}
    try:
        with CompoundFileReader(path) as compound:
            for entry in compound.listdir():
                if len(entry) != 2:
                    continue
                storage_name, stream_name = entry
                key = storage_name.casefold()
                if key not in result:
                    result[key] = (storage_name, {})
                result[key][1][stream_name] = compound.read_stream(entry)
        return result
    except Exception:
        if olefile is None:
            return {}
    compound_ole = olefile.OleFileIO(str(path))
    try:
        for entry in compound_ole.listdir():
            if len(entry) != 2:
                continue
            storage_name, stream_name = entry
            key = storage_name.casefold()
            if key not in result:
                result[key] = (storage_name, {})
            result[key][1][stream_name] = compound_ole.openstream(entry).read()
    finally:
        compound_ole.close()
    return result


def comment_body(line: str) -> str:
    """Return the text after a VBScript comment marker, outside strings."""

    has_quote_mark = "'" in line
    has_rem = ("rem " in line or "REM " in line or "Rem " in line or "rem " in line.lower())
    if not has_quote_mark and not has_rem:
        return ""
    if not has_rem and '"' not in line:
        return line.split("'", 1)[1]
    in_string = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == '"':
            if in_string and index + 1 < len(line) and line[index + 1] == '"':
                index += 2
                continue
            in_string = not in_string
            index += 1
            continue
        if not in_string and char == "'":
            return line[index + 1 :]
        if not in_string and line[index : index + 4].lower() == "rem " and (
            index == 0 or line[index - 1].isspace()
        ):
            return line[index + 4 :]
        index += 1
    return ""


def strip_vbs_comment(line: str) -> str:
    """Drop a VBScript comment, keeping apostrophes that sit inside strings."""

    has_quote_mark = "'" in line
    has_rem = ("rem " in line or "REM " in line or "Rem " in line or "rem " in line.lower())
    if not has_quote_mark and not has_rem:
        return line
    if not has_rem and '"' not in line:
        return line.split("'", 1)[0]
    in_string = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == '"':
            if in_string and index + 1 < len(line) and line[index + 1] == '"':
                index += 2
                continue
            in_string = not in_string
            index += 1
            continue
        if not in_string and char == "'":
            return line[:index]
        if not in_string and line[index : index + 4].lower() == "rem " and (
            index == 0 or line[index - 1].isspace()
        ):
            return line[:index]
        index += 1
    return line


def logical_lines(text: str) -> list[str]:
    """Join VBScript line continuations (a trailing `` _`` on uncommented code)."""

    lines: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            if buffer:
                lines.append(buffer)
                buffer = ""
            continue
        if " _" not in stripped:
            if buffer:
                lines.append(buffer + stripped)
                buffer = ""
            else:
                lines.append(stripped)
            continue
        code = strip_vbs_comment(stripped).rstrip()
        if code.endswith(" _"):
            buffer += code[:-2].rstrip() + " "
            continue
        buffer += stripped
        if buffer:
            lines.append(buffer)
        buffer = ""
    if buffer:
        lines.append(buffer)
    return lines


def split_top_level(line: str, delimiter: str) -> list[str]:
    """Split a VBScript expression on ``delimiter`` outside quotes and parentheses."""

    if delimiter not in line:
        stripped = line.strip()
        return [stripped] if stripped else []
    parts: list[str] = []
    buffer: list[str] = []
    in_string = False
    depth = 0
    index = 0
    while index < len(line):
        char = line[index]
        if char == '"':
            if in_string and index + 1 < len(line) and line[index + 1] == '"':
                buffer.append('""')
                index += 2
                continue
            in_string = not in_string
            buffer.append(char)
        elif not in_string and char == "(":
            depth += 1
            buffer.append(char)
        elif not in_string and char == ")" and depth > 0:
            depth -= 1
            buffer.append(char)
        elif char == delimiter and not in_string and depth == 0:
            parts.append("".join(buffer).strip())
            buffer = []
        else:
            buffer.append(char)
        index += 1
    if buffer:
        parts.append("".join(buffer).strip())
    return [part for part in parts if part]


def split_colon(line: str) -> list[str]:
    """Split a VBScript line on ``:`` statement separators, not on string contents."""

    return split_top_level(line, ":")


def _mostly_text(line: str) -> bool:
    if not line:
        return False
    if line.isascii() and (line.isprintable() or line.replace("\t", "").isprintable()):
        return True
    readable = sum(32 <= ord(char) < 127 or char == "\t" for char in line)
    return readable >= len(line) * 0.75


def code_statements(text: str) -> Iterator[str]:
    """Yield uncommented statements from the script portion of a table.

    Only gates on ``SCRIPT_START`` when binary preamble lines were stripped
    (raw GameData fallback); clean scripts from the BIFF ``CODE`` chunk,
    ``vpxtool``, or ``.vbs`` files start from line 1 so top-of-file
    declarations like ``RomSet = 0`` are never skipped.
    """

    raw_lines = logical_lines(text)
    lines = [line for line in raw_lines if _mostly_text(line)]
    had_binary_preamble = len(lines) < len(raw_lines)
    has_marker = False
    if had_binary_preamble:
        for line in lines:
            code = strip_vbs_comment(line).strip()
            if code and SCRIPT_START.search(code):
                has_marker = True
                break
    started = not has_marker
    for line in lines:
        code = strip_vbs_comment(line).strip()
        if not started:
            if code and SCRIPT_START.search(code):
                started = True
            else:
                continue
        if not code:
            continue
        for statement in split_colon(code):
            if statement:
                yield statement


def eval_vbs_expr(expr: str, env: dict[str, str], allow_unknown_paths: bool) -> str | None:
    """Evaluate a ``&`` concatenation of string literals and known constants.

    Identifiers such as ``curDir`` are directory prefixes the migration does
    not need. They are dropped only on the last pass, so a later constant can
    still fill in. Returns None when an unknown piece is not one of those.
    """

    pieces = split_top_level(expr.strip(), "&")
    output: list[str] = []
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        if len(piece) >= 2 and piece[0] == '"' and piece[-1] == '"':
            output.append(piece[1:-1].replace('""', '"'))
            continue
        if piece.endswith(",") and len(piece) >= 3 and piece[0] == '"' and piece[-2] == '"':
            output.append(piece[1:-2].replace('""', '"'))
            continue
        clean = piece.rstrip(",")
        if re.fullmatch(r"[A-Za-z_][\w]*", clean):
            known = env.get(clean.casefold())
            if known is not None:
                output.append(known)
                continue
            if allow_unknown_paths and clean.casefold() in PATH_IDENTS:
                continue
            return None
        return None
    if not output:
        return None
    return "".join(output)


def _eval_int_literal(expr: str) -> int | None:
    text = expr.strip()
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    return None


def _extract_leading_prefix(expr: str, env: dict[str, str]) -> str | None:
    """Return the static prefix of a concatenated expression like ``"gotham" & n & ".mp3"``."""

    pieces = split_top_level(expr.strip(), "&")
    prefix: list[str] = []
    for piece in pieces:
        val = eval_vbs_expr(piece, env, True)
        if val is None:
            break
        prefix.append(val)
    joined = "".join(prefix).strip()
    return joined or None


def _normalize_music_folder(value: str) -> str | None:
    """Extract a relative music subfolder from a path or MusicDirectory value."""

    cleaned = value.replace("\\", "/").strip().strip("/")
    if not cleaned:
        return None
    lower = cleaned.casefold()
    marker = "/music/"
    if marker in lower:
        idx = lower.rfind(marker)
        cleaned = cleaned[idx + len(marker) :]
    elif lower.startswith("music/"):
        cleaned = cleaned[len("music/") :]
    elif ":" in cleaned:
        # Unrecognized absolute path without /music/
        return None
    parts = safe_parts(cleaned)
    if not parts:
        return None
    return "/".join(parts)


def _split_const_decl(statement: str) -> list[str]:
    """Expand comma-separated ``Const a=1, b=2`` declarations into individual assignments."""

    match = re.match(r"(?i)^(?:(?:Public|Private)\s+)?(?:Const|Dim)\s+(.+)$", statement)
    if not match or "," not in match.group(1):
        return [statement]
    pieces = split_top_level(match.group(1), ",")
    if len(pieces) <= 1:
        return [statement]
    return pieces


def _extract_rom_value(expr: str, env: dict[str, str]) -> str | None:
    """Evaluate a ROM assignment RHS to a clean ROM token."""

    val = eval_vbs_expr(expr, env, False)
    if val is None:
        m = re.match(r'^\s*"([^"]+)"', expr.strip())
        if m:
            val = m.group(1)
    if val is None:
        return None
    val = val.strip()
    return val if ROM_TOKEN_RE.fullmatch(val) else None


def parse_script(text: str) -> ScriptInfo:
    info = ScriptInfo()
    statements = list(code_statements(text))
    env: dict[str, str] = {}
    num_env: dict[str, int] = {}
    pending: list[tuple[str, str]] = []

    def consider(expr: str, allow_unknown: bool) -> str | None:
        return eval_vbs_expr(expr, env, allow_unknown)

    # Pass 1: collect string & integer constants/variables (expanding comma-separated Const/Dim).
    for statement in statements:
        for piece in _split_const_decl(statement):
            if CONTROL_RE.match(piece) and not ASSIGN_RE.match(piece):
                continue
            match = ASSIGN_RE.match(piece)
            if not match:
                continue
            name, expr = match.group(1), match.group(2).strip()
            num = _eval_int_literal(expr)
            if num is not None:
                num_env.setdefault(name.casefold(), num)
                continue
            value = consider(expr, False)
            if value is None:
                pending.append((name, expr))
            else:
                if MUSIC_DIR_VAR_RE.match(name) and value.strip():
                    folder = _normalize_music_folder(value)
                    if folder and folder not in info.music_folders:
                        info.music_folders.append(folder)
                env[name.casefold()] = value

    for _ in range(6):
        still_pending: list[tuple[str, str]] = []
        progressed = False
        for name, expr in pending:
            value = consider(expr, False)
            if value is None:
                still_pending.append((name, expr))
            else:
                env[name.casefold()] = value
                progressed = True
        pending = still_pending
        if not progressed:
            break
    for name, expr in pending:
        value = consider(expr, True)
        if value is not None:
            env[name.casefold()] = value

    # Capture MusicDirectory / MusicSubDirectory variables resolved in later passes.
    for key, val in env.items():
        if MUSIC_DIR_VAR_RE.match(key):
            folder = _normalize_music_folder(val)
            if folder and folder not in info.music_folders:
                info.music_folders.append(folder)

    # Pass 2: walk statements with lightweight If/Select Case tracking for RomSet selection.
    select_stack: list[tuple[str, bool, bool]] = []  # (var_key, any_matched, current_active)
    if_stack: list[tuple[str | None, bool, bool]] = []  # (var_key, any_matched, current_active)

    def current_branch_state() -> str:
        """Return 'unconditional', 'active', 'inactive', or 'unknown'."""

        if not select_stack and not if_stack:
            return "unconditional"
        active = True
        unknown = False
        for var_key, _matched, branch_active in select_stack:
            if var_key not in num_env and var_key not in env:
                unknown = True
            elif not branch_active:
                active = False
        for var_key, _matched, branch_active in if_stack:
            if var_key is None or (var_key not in num_env and var_key not in env):
                unknown = True
            elif not branch_active:
                active = False
        if not active:
            return "inactive"
        return "unknown" if unknown else "active"

    def record_cgame(rom_name: str, state: str) -> None:
        if state in ("unconditional", "active"):
            info.roms.append(rom_name)
        elif state == "unknown":
            info.conditional_roms.append(rom_name)
        else:
            info.alternate_roms.append(rom_name)

    def _matches_var(var_key: str, raw_val: str) -> bool | None:
        if var_key in num_env:
            num = _eval_int_literal(raw_val)
            return None if num is None else (num_env[var_key] == num)
        if var_key in env:
            val = consider(raw_val, False)
            return None if val is None else (env[var_key].casefold() == val.casefold())
        return None

    for statement in statements:
        if VPINSPA_RE.search(statement):
            info.uses_vpinspa = True
        if LOADVPM_CALL_RE.match(statement):
            info.uses_vpinmame = True

        # Track Select Case / Case / End Select
        sel = SELECT_CASE_RE.match(statement)
        if sel:
            select_stack.append((sel.group(1).casefold(), False, False))
            continue
        if END_SELECT_RE.match(statement):
            if select_stack:
                select_stack.pop()
            continue
        case_m = CASE_RE.match(statement)
        if case_m and select_stack:
            var_key, any_matched, _ = select_stack[-1]
            expr_part = case_m.group(1).strip()
            if expr_part.casefold() == "else":
                branch_active = not any_matched
            else:
                branch_active = False
                for opt in split_top_level(expr_part, ","):
                    res = _matches_var(var_key, opt)
                    if res is True:
                        branch_active = True
                        break
            select_stack[-1] = (var_key, any_matched or branch_active, branch_active)
            continue

        # Track If / ElseIf / Else / End If
        if END_IF_RE.match(statement):
            if if_stack:
                if_stack.pop()
            continue
        if_eq = IF_EQ_RE.match(statement)
        if if_eq:
            var_key = if_eq.group(1).casefold()
            raw_val = if_eq.group(2)
            inline_body = (if_eq.group(3) or "").strip()
            is_elseif = statement.casefold().startswith("elseif")
            res = _matches_var(var_key, raw_val)
            if var_key == "cgamename":
                # Comparison like `If cGameName = "SS_01" then` — record as alternate ROM!
                cmp_rom = _extract_rom_value(raw_val, env)
                if cmp_rom:
                    info.alternate_roms.append(cmp_rom)
            if inline_body:
                # Single-line If ... Then <body> [End If]
                body_clean = re.sub(r"(?i)\s+End\s+If\s*$", "", inline_body).strip()
                cgame_in = CGAME_ASSIGN_RE.search(body_clean)
                if cgame_in:
                    rom_val = _extract_rom_value(cgame_in.group(1), env)
                    if rom_val:
                        branch_state = (
                            "active" if res is True else ("inactive" if res is False else "unknown")
                        )
                        record_cgame(rom_val, branch_state)
            else:
                if is_elseif and if_stack:
                    prev_var, prev_matched, _ = if_stack[-1]
                    branch_active = (not prev_matched) and (res is True)
                    if_stack[-1] = (prev_var or var_key, prev_matched or branch_active, branch_active)
                else:
                    if_stack.append((var_key, res is True, res is True))
            continue

        else_m = ELSE_RE.match(statement)
        if else_m and if_stack:
            var_key, prev_matched, _ = if_stack[-1]
            branch_active = not prev_matched
            if_stack[-1] = (var_key, True, branch_active)
            inline_body = (else_m.group(1) or "").strip()
            if inline_body:
                cgame_in = CGAME_ASSIGN_RE.search(inline_body)
                if cgame_in:
                    rom_val = _extract_rom_value(cgame_in.group(1), env)
                    if rom_val:
                        record_cgame(rom_val, "active" if branch_active else "inactive")
            continue

        # Check `If cGameName = "..."` in complex conditions (e.g., `If x And cGameName = "foo" Then`)
        for cmp_match in CGAME_COMPARE_RE.finditer(statement):
            cmp_rom = cmp_match.group(1).strip()
            if ROM_TOKEN_RE.fullmatch(cmp_rom):
                info.alternate_roms.append(cmp_rom)

        if SAVEVALUE_RE.search(statement):
            info.uses_vpreg = True
            for sv_match in SAVEVALUE_CALL_RE.finditer(statement):
                arg0 = sv_match.group(1).strip()
                val = consider(arg0, False)
                if val:
                    info.vpreg_keys.append(val.strip())

        # Expand comma-separated Const declarations so `Const cGameName="poto",UseSolenoids=2` works.
        for sub_stmt in _split_const_decl(statement):
            if not re.match(r"(?i)^(?:If|ElseIf)\b", sub_stmt):
                rom_m = CGAME_ASSIGN_RE.search(sub_stmt)
                if rom_m:
                    rom_val = _extract_rom_value(rom_m.group(1), env)
                    if rom_val:
                        record_cgame(rom_val, current_branch_state())

        game_m = GAMENAME_ASSIGN_RE.search(statement)
        if game_m:
            gval = _extract_rom_value(game_m.group(1), env)
            if gval:
                info.game_name_literals.append(gval)

        pup_m = PUP_RE.search(statement)
        if pup_m and not re.match(r"(?i)^(?:If|ElseIf)\b", statement):
            pval = consider(pup_m.group(1), False)
            if pval and pval.strip() and pval.strip().casefold() not in PUP_PLACEHOLDERS:
                info.pup_packs.append(pval.strip())

        for init_re in (PUP_B2SINIT_RE, PUP_INIT_RE):
            init_m = init_re.search(statement)
            if init_m:
                pval = consider(init_m.group(1).strip(), False)
                if pval and pval.strip() and pval.strip().casefold() not in PUP_PLACEHOLDERS:
                    info.pup_packs.append(pval.strip())

        pm_m = PLAYMUSIC_CALL_RE.search(statement)
        if pm_m and not PLAYMUSIC_LITERAL_RE.search(statement):
            info.dynamic_music += 1
            pm_arg = split_top_level(pm_m.group(1), ",")[0].rstrip(")") if pm_m.group(1) else ""
            prefix = _extract_leading_prefix(pm_arg, env)
            if prefix:
                if "/" in prefix or "\\" in prefix:
                    parent_part = prefix.replace("\\", "/").rsplit("/", 1)[0]
                    folder = _normalize_music_folder(parent_part)
                    if folder and folder not in info.music_folders:
                        info.music_folders.append(folder)
                if prefix not in info.music_prefixes:
                    info.music_prefixes.append(prefix)

        if not PUP_AUDIO_CALL_RE.search(statement):
            info.music.extend(match.group(1) for match in AUDIO_QUOTE_RE.finditer(statement))

        for include in GETTEXT_RE.finditer(statement):
            filename = Path(include.group(1).replace("\\", "/")).name
            if filename and "." not in filename:
                filename += ".vbs"
            if filename:
                info.includes.append(filename)
                if filename.casefold() in VPM_HW_VBS:
                    info.uses_vpinmame = True

        project = PROJECT_RE.search(statement)
        if project:
            raw_proj = project.group(1).strip()
            value = consider(raw_proj, True)
            if value is None:
                value = env.get(raw_proj.casefold())
            if value:
                cleaned_parts = [
                    p for p in value.replace("\\", "/").split("/") if p not in ("", ".", "..")
                ]
                if cleaned_parts:
                    info.project_folders.append(cleaned_parts[-1])

        info.quoted.extend(match.group(1) for match in QUOTE_RE.finditer(statement))

    info.alternate_roms.extend(commented_rom_names(text))
    return info


_COMMENT_CGAME_RE = re.compile(r'(?i)(?<![\w])(?<!if\s)cGameName\s*=\s*"([^"]+)"')
_COMMENT_GAMENAME_RE = re.compile(r'(?i)\.GameName\s*=\s*"([^"]+)"')
_COMMENT_ROM_SKIP = frozenset({"rom_name", "romname", "game_name", "gamename"})


def commented_rom_names(text: str) -> list[str]:
    """ROM assignments an author left commented out, so a player can switch.

    Only a quoted ``cGameName = "..."`` or ``.GameName = "..."`` inside a
    comment counts. A ROM name is the token PinMAME uses: letters, digits,
    underscore, dot, or hyphen.
    """

    if "gamename" not in text.lower():
        return []
    found: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if "gamename" not in low or ("'" not in line and "rem " not in low):
            continue
        if not _mostly_text(line):
            continue
        comment = comment_body(line)
        if not comment:
            continue
        for pattern in (_COMMENT_CGAME_RE, _COMMENT_GAMENAME_RE):
            for match in pattern.finditer(comment):
                name = match.group(1).strip()
                if not ROM_TOKEN_RE.fullmatch(name):
                    continue
                key = name.casefold()
                if key in seen or key in _COMMENT_ROM_SKIP:
                    continue
                seen.add(key)
                found.append(name)
    return found


def extract_biff_code(data: bytes) -> str | None:
    """Extract the exact VBScript payload from VPX's ``CODE`` BIFF chunk in GameData."""

    offset = 0
    while True:
        pos = data.find(b"CODE", offset)
        if pos == -1 or pos + 8 > len(data):
            return None
        length = int.from_bytes(data[pos + 4 : pos + 8], "little")
        if 16 <= length <= len(data) - (pos + 8):
            chunk = data[pos + 8 : pos + 8 + length]
            for encoding in ("utf-8-sig", "cp1252", "latin-1"):
                try:
                    text = chunk.decode(encoding)
                except UnicodeDecodeError:
                    continue
                if SCRIPT_START.search(text) or "Sub " in text or "End Sub" in text:
                    return text
        offset = pos + 4


def script_from_gamedata(data: bytes) -> str | None:
    """Pull the table script out of a GameData stream.

    Tries the exact BIFF ``CODE`` chunk first; falls back to heuristic decoding
    with ``cp1252`` ahead of ``latin-1`` so Windows punctuation survives.
    """

    exact = extract_biff_code(data)
    if exact is not None:
        return exact
    best: tuple[int, str] | None = None
    for encoding in ("cp1252", "utf-16-le", "latin-1"):
        text = data.decode(encoding, errors="ignore")
        score = 0
        if SCRIPT_START.search(text):
            score += 5
        score += text.count("Sub ")
        score += text.count("End Sub")
        if score and (best is None or score > best[0]):
            best = (score, text)
    if best is None:
        raw = re.search(br'(?i)cGameName\s*=\s*"([^"]+)"', data)
        if raw:
            return raw.group(0).decode("cp1252", errors="ignore")
        return None
    return best[1]


def extract_script_ole(vpx: Path) -> str | None:
    if not is_cfb_file(vpx):
        return None
    try:
        with CompoundFileReader(vpx) as compound:
            entries = compound.listdir()
            ordered = [entry for entry in entries if "/".join(entry).lower() == "gamestg/gamedata"]
            ordered.extend(
                entry
                for entry in entries
                if entry not in ordered and compound.get_size(entry) <= 2_000_000
            )
            for entry in ordered:
                text = script_from_gamedata(compound.read_stream(entry))
                if text and (SCRIPT_START.search(text) or "Sub " in text):
                    return text
            return None
    except Exception:
        if olefile is None or not olefile.isOleFile(str(vpx)):
            raise
    compound_ole = olefile.OleFileIO(str(vpx))
    try:
        entries = compound_ole.listdir()
        ordered = [entry for entry in entries if "/".join(entry).lower() == "gamestg/gamedata"]
        ordered.extend(
            entry
            for entry in entries
            if entry not in ordered and compound_ole.get_size(entry) <= 2_000_000
        )
        for entry in ordered:
            text = script_from_gamedata(compound_ole.openstream(entry).read())
            if text and (SCRIPT_START.search(text) or "Sub " in text):
                return text
    finally:
        compound_ole.close()
    return None


def extract_script_vpxtool(vpx: Path, tool: str) -> str | None:
    """Run ``vpxtool extractvbs`` without ever modifying the source Tables folder."""

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_vpx = Path(tmpdir) / vpx.name
        try:
            os.symlink(vpx.resolve(), tmp_vpx)
        except OSError:
            shutil.copy2(vpx, tmp_vpx)
        sidecar = tmp_vpx.with_suffix(".vbs")
        try:
            completed = subprocess.run(
                [tool, "extractvbs", str(tmp_vpx)],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        file_text = read_text(sidecar) if sidecar.is_file() else ""
        stdout = completed.stdout or ""
        for candidate in (stdout, file_text):
            if candidate and ("cGameName" in candidate or "Sub " in candidate):
                return candidate
    return None


def extract_script(
    vpx: Path, vpxtool: str | None, prefer_vpxtool: bool = False
) -> tuple[str | None, str]:
    """Extract the VBScript from a ``.vpx`` file.

    Prefers the built-in read-only CFB reader unless ``--vpxtool`` was
    explicitly supplied, avoiding subprocess overhead and filesystem writes.
    """

    if prefer_vpxtool and vpxtool:
        text = extract_script_vpxtool(vpx, vpxtool)
        if text:
            return text, "vpxtool"
    try:
        text = extract_script_ole(vpx)
    except Exception as exc:  # a bad OLE file should not stop the cabinet scan
        if vpxtool:
            fallback = extract_script_vpxtool(vpx, vpxtool)
            if fallback:
                return fallback, "vpxtool"
        return None, f"cfb reader failed: {exc}"
    if text:
        return text, "cfb"
    if vpxtool:
        text = extract_script_vpxtool(vpx, vpxtool)
        if text:
            return text, "vpxtool"
    return None, "no script found in the vpx file"


def find_vpxtool(explicit: str | None) -> str | None:
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(explicit)
        return found
    return shutil.which("vpxtool") or shutil.which("vpxtool.exe")


class DirCache:
    """Thread-safe case-insensitive directory listings. Listing a folder on a USB disk is slow."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, Path]] = {}
        self._lock = threading.Lock()

    def list(self, directory: Path) -> dict[str, Path]:
        key = source_key(directory)
        with self._lock:
            cached = self._entries.get(key)
        if cached is None:
            fresh: dict[str, Path] = {}
            try:
                if directory.is_dir():
                    for child in directory.iterdir():
                        fresh.setdefault(child.name.casefold(), child)
            except OSError:
                pass
            with self._lock:
                cached = self._entries.setdefault(key, fresh)
        return cached

    def resolve(self, root: Path, parts: Sequence[str]) -> Path | None:
        current = root
        for part in parts:
            current_match = self.list(current).get(part.casefold())
            if current_match is None:
                return None
            current = current_match
        return current

    def child(self, directory: Path, name: str) -> Path | None:
        return self.list(directory).get(name.casefold())


def safe_parts(relative: str) -> list[str]:
    return [part for part in re.split(r"[\\/]", relative) if part not in ("", ".", "..")]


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


def load_aliases(
    alias_file: Path, extra_files: Sequence[Path] = ()
) -> dict[str, str]:
    """Map a script ROM name to the ROM name VPMAlias says actually runs.

    Loads ``VPMAlias.txt`` first, then any sibling ``VPMAlias.*.txt`` /
    ``VPMAlias_*.txt`` and explicit ``--extra-vpmalias`` files in order so
    later files override earlier ones.
    """

    mapping: dict[str, str] = {}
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


@dataclass
class PopperRecord:
    """The Popper fields that belong in a table's ``.info`` file."""

    rom: str = ""
    game_name: str = ""
    display: str = ""
    year: int | None = None
    manufacturer: str = ""
    authors: list[str] = field(default_factory=list)
    ipdb: str = ""
    tags: list[str] = field(default_factory=list)
    designer: str = ""
    players: int | None = None
    game_type: str = ""
    theme: str = ""
    version: str = ""
    last_run: str = ""
    start_count: int | None = None
    run_time: int | None = None
    alt_run_mode: str = ""
    alt_exe: str = ""
    launch_custom_var: str = ""
    keep_displays: str = ""


def _csv_list(value: object) -> list[str]:
    if value is None:
        return []
    return [part.strip() for part in str(value).split(",") if part.strip()]


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _positive_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _popper_time(value: object) -> str:
    """Popper stores ``YYYY-MM-DD HH:MM:SS.mmm`` with no timezone."""

    text = _text(value)
    if " " not in text:
        return text
    date, clock = text.split(" ", 1)
    return f"{date}T{clock.split('.', 1)[0]}"


@dataclass
class EmulatorPaths:
    """Source folders recorded on the Visual Pinball emulator row."""

    launch_dir: str = ""
    games_dir: str = ""
    roms_dir: str = ""
    media_dir: str = ""
    ignore_file_scan: str = ""
    keep_displays: str = ""


def popper_db_path(args: argparse.Namespace) -> Path | None:
    """The database flag, or the Windows default when that file is present."""

    chosen = args.source_popper_db
    if chosen:
        return Path(chosen)
    default = Path(DEFAULT_POPPER_DB)
    return default if default.is_file() else None


def load_popper_emulator(database: Path | None) -> EmulatorPaths | None:
    """Read the legacy Visual Pinball emulator row. A 10.9 row is not the source."""

    if database is None or not database.is_file():
        return None
    try:
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        try:
            connection = sqlite3.connect(str(database))
        except sqlite3.Error:
            return None
    try:
        try:
            emu_cols = {
                str(r[1]).casefold()
                for r in connection.execute("PRAGMA table_info(Emulators)").fetchall()
            }
            col_keep = "KeepDisplays" if "keepdisplays" in emu_cols else "''"
            rows = connection.execute(
                f"""
                SELECT EmuName, EmuLaunchDir, DirGames, DirRoms, DirMedia, IgnoreFileScan, {col_keep}
                FROM Emulators
                WHERE EmuName LIKE '%Visual Pinball%'
                ORDER BY EMUID
                """
            ).fetchall()
        except sqlite3.Error:
            return None
    finally:
        connection.close()
    if not rows:
        return None
    chosen = next((row for row in rows if "10.9" not in _text(row[0])), rows[0])
    return EmulatorPaths(
        launch_dir=_text(chosen[1]),
        games_dir=_text(chosen[2]),
        roms_dir=_text(chosen[3]),
        media_dir=_text(chosen[4]),
        ignore_file_scan=_text(chosen[5]),
        keep_displays=_text(chosen[6]),
    )


def load_popper_games(
    database: Path | None, *, prefer_109: bool = False
) -> dict[str, PopperRecord]:
    """Map a table filename to the Popper row for that Visual Pinball game.

    Play stats are summed when a game has more than one ``GamesStats`` row.
    When ``prefer_109=True`` (used for post-migration media/``.info`` sync),
    rows from a VPX 10.9 emulator overlay any 10.8 row while preserving the
    newest ``last_run`` and highest ``start_count``/``run_time``.
    The database is opened read-only.
    """

    if database is None or not database.is_file():
        return {}
    found: dict[str, PopperRecord] = {}
    try:
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        connection = sqlite3.connect(str(database))
    try:
        emu_rows = connection.execute(
            "SELECT EMUID, EmuName FROM Emulators WHERE EmuName LIKE '%Visual Pinball%' ORDER BY EMUID"
        ).fetchall()
        legacy_ids = [row[0] for row in emu_rows if "10.9" not in _text(row[1])]
        vpx109_ids = [row[0] for row in emu_rows if "10.9" in _text(row[1])]
        if prefer_109:
            emu_groups = [g for g in (legacy_ids, vpx109_ids) if g]
        else:
            emu_ids = legacy_ids or ([emu_rows[0][0]] if emu_rows else [])
            emu_groups = [emu_ids] if emu_ids else []
        if not emu_groups:
            return {}
        game_cols = {
            str(r[1]).casefold()
            for r in connection.execute("PRAGMA table_info(Games)").fetchall()
        }
        col_altrun = "g.AltRunMode" if "altrunmode" in game_cols else "''"
        col_altexe = "g.ALTEXE" if "altexe" in game_cols else "''"
        col_launchvar = "g.LaunchCustomVar" if "launchcustomvar" in game_cols else "''"
        col_gkeep = "g.GKeepDisplays" if "gkeepdisplays" in game_cols else "''"
        for group_idx, emu_ids in enumerate(emu_groups):
            placeholders = ",".join("?" for _ in emu_ids)
            query = f"""
                SELECT g.GameFileName, g.GameDisplay, g.ROM, g.GameYear, g.Manufact,
                       g.Author, g.IPDBNum, g.TAGS, g.DesignedBy, g.CUSTOM2,
                       g.NumPlayers, g.GameType, g.GameTheme, g.GAMEVER,
                       MAX(s.LastPlayed), SUM(s.NumberPlays), SUM(s.TimePlayedSecs),
                       g.GameName, {col_altrun}, {col_altexe}, {col_launchvar}, {col_gkeep}
                FROM Games g
                LEFT JOIN GamesStats s ON s.GameID = g.GameID
                WHERE g.EMUID IN ({placeholders})
                GROUP BY g.GameID
            """
            for row in connection.execute(query, emu_ids):
                filename = _text(row[0])
                if not filename:
                    continue
                designer = _text(row[8]) or _text(row[9])
                record = PopperRecord(
                    rom=_text(row[2]),
                    game_name=_text(row[17]),
                    display=_text(row[1]),
                    year=_positive_int(row[3]),
                    manufacturer=_text(row[4]),
                    authors=_csv_list(row[5]),
                    ipdb=_text(row[6]),
                    tags=_csv_list(row[7]),
                    designer=designer,
                    players=_positive_int(row[10]),
                    game_type=_text(row[11]),
                    theme=_text(row[12]),
                    version=_text(row[13]),
                    last_run=_popper_time(row[14]),
                    start_count=_positive_int(row[15]),
                    run_time=_positive_int(row[16]),
                    alt_run_mode=_text(row[18]),
                    alt_exe=_text(row[19]),
                    launch_custom_var=_text(row[20]),
                    keep_displays=_text(row[21]),
                )
                key_full = filename.casefold()
                base_name = Path(filename.replace("\\", "/")).name.casefold()
                if group_idx > 0:
                    # Overlay 10.9 record onto any legacy 10.8 record, keeping best stats/fallback metadata.
                    prev = found.get(base_name) or found.get(key_full)
                    if prev is not None:
                        record = PopperRecord(
                            rom=record.rom or prev.rom,
                            game_name=record.game_name or prev.game_name,
                            display=record.display or prev.display,
                            year=record.year if record.year is not None else prev.year,
                            manufacturer=record.manufacturer or prev.manufacturer,
                            authors=record.authors or prev.authors,
                            ipdb=record.ipdb or prev.ipdb,
                            tags=list(dict.fromkeys([*prev.tags, *record.tags])),
                            designer=record.designer or prev.designer,
                            players=record.players if record.players is not None else prev.players,
                            game_type=record.game_type or prev.game_type,
                            theme=record.theme or prev.theme,
                            version=record.version or prev.version,
                            last_run=max(filter(None, [prev.last_run, record.last_run]), default=None),
                            start_count=(
                                max(prev.start_count or 0, record.start_count or 0) or None
                            ),
                            run_time=(max(prev.run_time or 0, record.run_time or 0) or None),
                            alt_run_mode=record.alt_run_mode or prev.alt_run_mode,
                            alt_exe=record.alt_exe or prev.alt_exe,
                            launch_custom_var=record.launch_custom_var or prev.launch_custom_var,
                            keep_displays=record.keep_displays or prev.keep_displays,
                        )
                    found[key_full] = record
                    found[base_name] = record
                else:
                    found[key_full] = record
                    found.setdefault(base_name, record)
    finally:
        connection.close()
    return found


def build_table_info(record: PopperRecord | None, stem: str, rom: str | None) -> str:
    """JSON ``.info`` document. The ``VPX`` block is left out for Visual Pinball to fill."""

    info: dict[str, object] = {"Title": record.display if record and record.display else stem}
    if record is not None:
        if record.authors:
            info["Authors"] = record.authors
        if record.manufacturer:
            info["Manufacturer"] = record.manufacturer
        if record.year is not None:
            info["Year"] = record.year
        if record.ipdb:
            info["IPDBId"] = record.ipdb
        if record.designer:
            info["Designer"] = record.designer
        if record.players is not None:
            info["Players"] = record.players
        if record.game_type:
            info["Type"] = record.game_type
        if record.theme:
            info["Theme"] = record.theme
        if record.version:
            info["Version"] = record.version
    if rom:
        info["ROM"] = rom
    document: dict[str, object] = {"Info": info}
    user: dict[str, object] = {}
    if record is not None:
        if record.last_run:
            user["LastRun"] = record.last_run
        if record.start_count is not None:
            user["StartCount"] = record.start_count
        if record.run_time is not None:
            user["RunTime"] = record.run_time
        if record.tags:
            user["Tags"] = record.tags
    if user:
        document["User"] = user
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def merge_table_info(
    existing_text: str | None,
    record: PopperRecord | None,
    stem: str,
    rom: str | None,
) -> tuple[str, bool]:
    """Merge Popper metadata and play stats into an existing ``.info`` JSON document.

    Preserves VPX-owned sections (such as ``VPX``) and any user-added keys.
    Returns ``(merged_json_text, changed)``.
    """

    fresh_doc = json.loads(build_table_info(record, stem, rom))
    if not existing_text or not existing_text.strip():
        return json.dumps(fresh_doc, indent=2, ensure_ascii=False) + "\n", True
    try:
        orig_doc = json.loads(existing_text)
    except (ValueError, TypeError):
        return json.dumps(fresh_doc, indent=2, ensure_ascii=False) + "\n", True
    if not isinstance(orig_doc, dict):
        return json.dumps(fresh_doc, indent=2, ensure_ascii=False) + "\n", True

    merged = json.loads(json.dumps(orig_doc))
    info_block = merged.get("Info")
    if not isinstance(info_block, dict):
        info_block = {}
        merged["Info"] = info_block
    for key, val in fresh_doc.get("Info", {}).items():
        if key == "Title" and info_block.get("Title") and (record is None or not record.display):
            continue
        info_block[key] = val

    fresh_user = fresh_doc.get("User")
    if isinstance(fresh_user, dict) and fresh_user:
        user_block = merged.get("User")
        if not isinstance(user_block, dict):
            user_block = {}
            merged["User"] = user_block
        if "LastRun" in fresh_user:
            prev_lr = user_block.get("LastRun")
            if not isinstance(prev_lr, str) or fresh_user["LastRun"] > prev_lr:
                user_block["LastRun"] = fresh_user["LastRun"]
        for num_key in ("StartCount", "RunTime"):
            if num_key in fresh_user:
                prev_v = user_block.get(num_key)
                prev_num = prev_v if isinstance(prev_v, int) else 0
                if fresh_user[num_key] > prev_num:
                    user_block[num_key] = fresh_user[num_key]
        if "Tags" in fresh_user:
            prev_tags = user_block.get("Tags")
            existing_list = [t for t in prev_tags if isinstance(t, str)] if isinstance(prev_tags, list) else []
            combined: list[str] = list(existing_list)
            seen_cf = {t.casefold() for t in existing_list}
            for tag in fresh_user["Tags"]:
                if isinstance(tag, str) and tag.casefold() not in seen_cf:
                    combined.append(tag)
                    seen_cf.add(tag.casefold())
            user_block["Tags"] = combined

    changed = merged != orig_doc
    return json.dumps(merged, indent=2, ensure_ascii=False) + "\n", changed


# ---------------------------------------------------------------------------
# PinUP Popper 10.9 Importer, Multi-Day Verification State & Retire-to-Staging
# ---------------------------------------------------------------------------

POPPER_PROCESS_NAMES = frozenset(
    {
        "pinupmenu.exe",
        "pinupmenusetup.exe",
        "pinupdisplay.exe",
        "pinupdisplayx.exe",
        "pinupplayer.exe",
        "popperconfig.exe",
        "popperdoctor.exe",
        "popperoperatoredit.exe",
        "popperautorecord.exe",
        "popperautoqa.exe",
        "poprunsql.exe",
    }
)
DEFAULT_POPPER_109_EMU_NAME = "Visual Pinball X 10.9"
DEFAULT_RETIRE_STAGING_DIRNAME = "_retired_to_109"
MIGRATION_STATE_FILENAME = "migration_state.json"
VPX109_POPPER_LAUNCH_SCRIPT = (
    'START "" "[STARTDIR]Launch\\VPXSTARTER.exe" 30 10 60 "Visual Pinball Player" 2\r\n'
    'CD /d "[DIREMU]"\r\n'
    'START /min "" VPinballX_BGFX64.exe -play "[GAMEFULLNAME]"\r\n'
)
VPX109_POPPER_POST_SCRIPT = (
    'START "" "[STARTDIR]LAUNCH\\PUPCLOSER.EXE" WINTIT "Visual Pinball" 10 1\r\n'
)


def is_popper_running() -> list[str]:
    """On Windows, return any active PinUP Popper process names (empty when safe to edit DB)."""

    if sys.platform != "win32":
        return []
    try:
        kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 10}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        res = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], **kwargs)
    except Exception:
        return []
    if res.returncode != 0:
        return []
    running: list[str] = []
    for row in csv.reader(res.stdout.splitlines()):
        if not row:
            continue
        proc = row[0].strip()
        if proc.casefold() in POPPER_PROCESS_NAMES and proc not in running:
            running.append(proc)
    return running


def backup_popper_db(db_path: Path) -> Path:
    """Create a consistent timestamped SQLite backup of ``PUPDatabase.db`` before any write."""

    if not db_path.is_file():
        raise FileNotFoundError(f"Popper database not found: {db_path}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = db_path.with_name(f"{db_path.name}.bak-{stamp}")
    counter = 1
    while backup_path.exists():
        backup_path = db_path.with_name(f"{db_path.name}.bak-{stamp}-{counter}")
        counter += 1
    src = sqlite3.connect(str(db_path))
    try:
        dst = sqlite3.connect(str(backup_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return backup_path


def _quote_cols(cols: Sequence[str]) -> str:
    return ", ".join(f'"{c}"' for c in cols)


def _db_table_columns(conn: sqlite3.Connection, table_name: str) -> list[str]:
    return [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()]


def _db_has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND lower(name)=lower(?)",
        (table_name,),
    ).fetchone()
    return row is not None


def _find_vpx_emulators(
    conn: sqlite3.Connection, dest_tables: Path | None, emu_name: str = DEFAULT_POPPER_109_EMU_NAME
) -> tuple[tuple[int, str] | None, list[tuple[int, str]]]:
    """Return ``(emu109, legacy_emus)`` from ``Emulators``."""

    rows = conn.execute(
        "SELECT EMUID, EmuName, DirGames FROM Emulators ORDER BY EMUID"
    ).fetchall()
    dest_norm = _norm_win_path_key(str(dest_tables)) if dest_tables is not None else ""
    emu_name_cf = emu_name.strip().casefold()
    emu109: tuple[int, str] | None = None
    legacy: list[tuple[int, str]] = []
    for emu_id, name_raw, dir_raw in rows:
        name = _text(name_raw)
        name_cf = name.casefold()
        dir_norm = _norm_win_path_key(_text(dir_raw))
        is_109 = (
            name_cf == emu_name_cf
            or ("10.9" in name_cf and "visual pinball" in name_cf)
            or (dest_norm and dir_norm == dest_norm)
        )
        if is_109 and emu109 is None:
            emu109 = (int(emu_id), name)
        elif "visual pinball" in name_cf and "10.9" not in name_cf:
            legacy.append((int(emu_id), name))
    return emu109, legacy


@dataclass
class PopperGameStatus:
    game_id: int
    emuid: int
    game_name: str
    game_filename: str
    plays: int = 0
    last_played: str = ""
    time_secs: int = 0


@dataclass
class PopperTransitionSnapshot:
    emu109_id: int | None = None
    emu109_name: str = ""
    legacy_emu_ids: list[int] = field(default_factory=list)
    games_109: dict[str, PopperGameStatus] = field(default_factory=dict)
    games_108: dict[str, PopperGameStatus] = field(default_factory=dict)


def load_popper_109_status(
    database: Path | None,
    dest_tables: Path | None = None,
    emu_name: str = DEFAULT_POPPER_109_EMU_NAME,
) -> PopperTransitionSnapshot:
    """Read-only snapshot of 10.8 vs 10.9 games and play stats in ``PUPDatabase.db``."""

    snap = PopperTransitionSnapshot()
    if database is None or not database.is_file():
        return snap
    try:
        conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        try:
            conn = sqlite3.connect(str(database))
        except sqlite3.Error:
            return snap
    try:
        if not _db_has_table(conn, "Emulators") or not _db_has_table(conn, "Games"):
            return snap
        emu109, legacy = _find_vpx_emulators(conn, dest_tables, emu_name=emu_name)
        if emu109 is not None:
            snap.emu109_id, snap.emu109_name = emu109
        snap.legacy_emu_ids = [eid for eid, _ in legacy]
        has_stats = _db_has_table(conn, "GamesStats")

        def _load_for_emus(emu_ids: list[int]) -> dict[str, PopperGameStatus]:
            if not emu_ids:
                return {}
            ph = ",".join("?" for _ in emu_ids)
            if has_stats:
                q = (
                    f"SELECT g.GameID, g.EMUID, g.GameName, g.GameFileName, "
                    f"COALESCE(SUM(s.NumberPlays), 0), COALESCE(MAX(s.LastPlayed), ''), "
                    f"COALESCE(SUM(s.TimePlayedSecs), 0) "
                    f"FROM Games g LEFT JOIN GamesStats s ON s.GameID = g.GameID "
                    f"WHERE g.EMUID IN ({ph}) GROUP BY g.GameID"
                )
            else:
                q = (
                    f"SELECT g.GameID, g.EMUID, g.GameName, g.GameFileName, 0, '', 0 "
                    f"FROM Games g WHERE g.EMUID IN ({ph})"
                )
            out: dict[str, PopperGameStatus] = {}
            for gid, eid, gname, gfile, plays, last_p, secs in conn.execute(q, emu_ids):
                fn = _text(gfile)
                if not fn:
                    continue
                st = PopperGameStatus(
                    game_id=int(gid),
                    emuid=int(eid),
                    game_name=_text(gname),
                    game_filename=fn,
                    plays=int(plays or 0),
                    last_played=_popper_time(last_p) or _text(last_p),
                    time_secs=int(secs or 0),
                )
                base = Path(fn.replace("\\", "/")).name.casefold()
                out[base] = st
                out[Path(fn.replace("\\", "/")).stem.casefold()] = st
            return out

        if snap.emu109_id is not None:
            snap.games_109 = _load_for_emus([snap.emu109_id])
        if snap.legacy_emu_ids:
            snap.games_108 = _load_for_emus(snap.legacy_emu_ids)
    except sqlite3.Error:
        return snap
    finally:
        conn.close()
    return snap


@dataclass
class PopperImportItem:
    stem: str
    vpx_name: str
    rel_filename: str
    status: str  # "add", "already_in_109", "not_migrated"
    source_game_id: int | None = None
    playlist_count: int = 0
    note: str = ""


@dataclass
class PopperImportPlan:
    db_path: Path
    dest_tables: Path
    emu_name: str
    emu109_id: int | None
    will_create_emulator: bool
    will_create_playlist: bool
    items: list[PopperImportItem] = field(default_factory=list)
    backup_path: Path | None = None
    added_count: int = 0
    playlists_copied: int = 0
    warnings: list[str] = field(default_factory=list)


def plan_popper_add_109(
    database: Path,
    plans: Sequence[TablePlan],
    dest_tables: Path,
    *,
    emu_name: str = DEFAULT_POPPER_109_EMU_NAME,
    include_planned_unmigrated: bool = False,
) -> PopperImportPlan:
    """Preview which migrated tables would be added to the VPX 10.9 Popper emulator."""

    if not database.is_file():
        raise FileNotFoundError(f"Popper database not found: {database}")
    conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        if not _db_has_table(conn, "Emulators") or not _db_has_table(conn, "Games"):
            raise ValueError("Database does not contain PinUP Popper Emulators/Games tables.")
        emu109, legacy = _find_vpx_emulators(conn, dest_tables, emu_name=emu_name)
        emu109_id = emu109[0] if emu109 is not None else None
        resolved_name = emu109[1] if emu109 is not None else emu_name
        legacy_ids = [eid for eid, _ in legacy]

        existing_109_bases: set[str] = set()
        if emu109_id is not None:
            for (gfile,) in conn.execute(
                "SELECT GameFileName FROM Games WHERE EMUID = ?", (emu109_id,)
            ):
                fn = _text(gfile)
                if fn:
                    existing_109_bases.add(Path(fn.replace("\\", "/")).name.casefold())

        legacy_by_base: dict[str, int] = {}
        if legacy_ids:
            ph = ",".join("?" for _ in legacy_ids)
            for gid, gfile in conn.execute(
                f"SELECT GameID, GameFileName FROM Games WHERE EMUID IN ({ph}) ORDER BY GameID",
                legacy_ids,
            ):
                fn = _text(gfile)
                if fn:
                    legacy_by_base.setdefault(
                        Path(fn.replace("\\", "/")).name.casefold(), int(gid)
                    )

        pl_counts: dict[int, int] = {}
        if _db_has_table(conn, "PlayListDetails") and legacy_by_base:
            for gid, cnt in conn.execute(
                "SELECT GameID, COUNT(*) FROM PlayListDetails GROUP BY GameID"
            ):
                pl_counts[int(gid)] = int(cnt)

        will_create_playlist = False
        if _db_has_table(conn, "PlayLists"):
            if emu109_id is None:
                will_create_playlist = True
            else:
                sql_rows = conn.execute(
                    "SELECT PlayListSQL FROM PlayLists WHERE PlayListType = 1"
                ).fetchall()
                pat = re.compile(rf"\bEMUID\s*=\s*'?{emu109_id}'?\b", re.I)
                if not any(pat.search(_text(r[0])) for r in sql_rows):
                    will_create_playlist = True

        warnings: list[str] = []
        if emu109_id is None and legacy_ids:
            emu_cols_cf = {c.casefold(): c for c in _db_table_columns(conn, "Emulators")}
            ls_col = emu_cols_cf.get("launchscript")
            ps_col = emu_cols_cf.get("postscript")
            custom_reasons: list[str] = []
            if ls_col or ps_col:
                sel_cols = [c for c in (ls_col, ps_col) if c]
                row_sc = conn.execute(
                    f"SELECT {_quote_cols(sel_cols)} FROM Emulators WHERE EMUID = ?",
                    (legacy_ids[0],),
                ).fetchone()
                if row_sc:
                    combined = "\n".join(_text(v) for v in row_sc)
                    if re.search(r"^\s*call\s+", combined, re.I | re.M):
                        custom_reasons.append("custom CALL batch script(s)")
                    if "[altmode]" in combined.casefold():
                        custom_reasons.append("[ALTMODE] switching")
                    if any(tok in combined.casefold() for tok in ("[custom1]", "[custom2]", "[custom3]")):
                        custom_reasons.append("[CUSTOM1..3] launch vars")
            game_cols_cf = {c.casefold() for c in _db_table_columns(conn, "Games")}
            if "altrunmode" in game_cols_cf and legacy_ids:
                ph = ",".join("?" for _ in legacy_ids)
                alt_cnt = conn.execute(
                    f"SELECT COUNT(*) FROM Games WHERE EMUID IN ({ph}) "
                    "AND AltRunMode IS NOT NULL AND TRIM(AltRunMode) != ''",
                    legacy_ids,
                ).fetchone()[0]
                if alt_cnt and "[ALTMODE] switching" not in custom_reasons:
                    custom_reasons.append(f"{alt_cnt} table(s) with AltRunMode")
            if custom_reasons:
                warnings.append(
                    "Your 10.8 Popper emulator uses "
                    + ", ".join(custom_reasons)
                    + ". Those legacy 10.8 scripts are not copied because VPX 10.9 uses per-table "
                    "folders and built-in plugins (customize the new 10.9 emulator once in Popper "
                    "Setup if needed, e.g. -c Plugin.PUP.Enable=0 or -c Plugin.AltSound.Enable=0; "
                    "future imports will not overwrite your scripts)."
                )

        items: list[PopperImportItem] = []
        for plan in plans:
            vpx_name = plan.vpx.name
            base_cf = vpx_name.casefold()
            rel_fn = f"{plan.stem}\\{vpx_name}"
            migrated_on_disk = (plan.dest_dir / vpx_name).is_file()
            src_gid = legacy_by_base.get(base_cf)
            if base_cf in existing_109_bases:
                items.append(
                    PopperImportItem(
                        stem=plan.stem,
                        vpx_name=vpx_name,
                        rel_filename=rel_fn,
                        status="already_in_109",
                        source_game_id=src_gid,
                        note="already in Popper 10.9 emulator",
                    )
                )
            elif migrated_on_disk or (include_planned_unmigrated and plan.selected):
                items.append(
                    PopperImportItem(
                        stem=plan.stem,
                        vpx_name=vpx_name,
                        rel_filename=rel_fn,
                        status="add",
                        source_game_id=src_gid,
                        playlist_count=pl_counts.get(src_gid, 0) if src_gid is not None else 0,
                        note=(
                            "clone metadata from 10.8"
                            if src_gid is not None
                            else "new Popper entry (no 10.8 row)"
                        ),
                    )
                )
            else:
                items.append(
                    PopperImportItem(
                        stem=plan.stem,
                        vpx_name=vpx_name,
                        rel_filename=rel_fn,
                        status="not_migrated",
                        source_game_id=src_gid,
                        note="not yet migrated to 10.9 destination",
                    )
                )
    finally:
        conn.close()

    return PopperImportPlan(
        db_path=database,
        dest_tables=dest_tables,
        emu_name=resolved_name,
        emu109_id=emu109_id,
        will_create_emulator=(emu109_id is None),
        will_create_playlist=will_create_playlist,
        items=items,
        warnings=warnings,
    )


def execute_popper_add_109(
    database: Path,
    plans: Sequence[TablePlan],
    dest_tables: Path,
    *,
    emu_name: str = DEFAULT_POPPER_109_EMU_NAME,
    copy_playlists: bool = True,
    create_playlist: bool = True,
    clear_keep_displays: bool = True,
    dry_run: bool = False,
    include_planned_unmigrated: bool = False,
) -> PopperImportPlan:
    """Add migrated VPX 10.9 tables to PinUP Popper's ``PUPDatabase.db`` inside a single transaction.

    Refuses to run while PinUP Popper is open, always writes a timestamped backup first,
    shares the existing 10.8 ``POPMedia`` folder, clones ``Games`` + ``PlayListDetails`` + ``GamesExtra``,
    and runs ``PRAGMA integrity_check`` after commit.
    """

    import_plan = plan_popper_add_109(
        database,
        plans,
        dest_tables,
        emu_name=emu_name,
        include_planned_unmigrated=include_planned_unmigrated,
    )
    to_add = [it for it in import_plan.items if it.status == "add"]
    if dry_run:
        return import_plan
    needs_keep_displays_clear = False
    if (
        not to_add
        and not import_plan.will_create_emulator
        and clear_keep_displays
        and import_plan.emu109_id is not None
    ):
        try:
            chk_conn = sqlite3.connect(str(database))
            try:
                chk_cols = {c.casefold(): c for c in _db_table_columns(chk_conn, "Emulators")}
                if "keepdisplays" in chk_cols:
                    kd_col = chk_cols["keepdisplays"]
                    row = chk_conn.execute(
                        f'SELECT "{kd_col}" FROM Emulators WHERE EMUID = ?',
                        (import_plan.emu109_id,),
                    ).fetchone()
                    if row and str(row[0] or "").strip():
                        needs_keep_displays_clear = True
            finally:
                chk_conn.close()
        except sqlite3.Error:
            pass
    if not to_add and not import_plan.will_create_emulator and not needs_keep_displays_clear:
        return import_plan

    running = is_popper_running()
    if running:
        raise RuntimeError(
            f"Close PinUP Popper before modifying PUPDatabase.db (running: {', '.join(running)})."
        )

    backup_path = backup_popper_db(database)
    import_plan.backup_path = backup_path

    plan_by_stem = {p.stem.casefold(): p for p in plans}
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S.000")

    conn = sqlite3.connect(str(database))
    try:
        emu_cols = _db_table_columns(conn, "Emulators")
        emu_col_map = {c.casefold(): c for c in emu_cols}
        game_cols = _db_table_columns(conn, "Games")
        game_col_map = {c.casefold(): c for c in game_cols}
        has_pld = _db_has_table(conn, "PlayListDetails")
        pld_cols = _db_table_columns(conn, "PlayListDetails") if has_pld else []
        has_pl = _db_has_table(conn, "PlayLists")
        pl_cols = _db_table_columns(conn, "PlayLists") if has_pl else []
        has_extra = _db_has_table(conn, "GamesExtra")
        extra_cols = _db_table_columns(conn, "GamesExtra") if has_extra else []

        with conn:
            emu109, legacy = _find_vpx_emulators(conn, dest_tables, emu_name=emu_name)
            legacy_emu_row: dict[str, Any] = {}
            if legacy:
                r = conn.execute(
                    f"SELECT {_quote_cols(emu_cols)} FROM Emulators WHERE EMUID = ?",
                    (legacy[0][0],),
                ).fetchone()
                if r:
                    legacy_emu_row = dict(zip(emu_cols, r))

            if emu109 is None:
                # Create the new VPX 10.9 emulator sharing the existing POPMedia folder.
                emu_vals: dict[str, Any] = {}
                for col in emu_cols:
                    cl = col.casefold()
                    if cl == "emuid":
                        continue
                    elif cl in {"emuname", "description", "emudisplay"}:
                        emu_vals[col] = emu_name
                    elif cl == "dirgames":
                        emu_vals[col] = str(dest_tables)
                    elif cl == "emulaunchdir":
                        emu_vals[col] = str(dest_tables.parent)
                    elif cl == "dirroms":
                        emu_vals[col] = ""
                    elif cl == "dirmedia":
                        emu_vals[col] = legacy_emu_row.get(col) or DEFAULT_POPPER_MEDIA
                    elif cl == "dirmediashare":
                        emu_vals[col] = legacy_emu_row.get(col)
                    elif cl in {"dirgamesshare", "dirromsshare"}:
                        emu_vals[col] = None
                    elif cl == "gamesext":
                        emu_vals[col] = "vpx"
                    elif cl == "imageext":
                        emu_vals[col] = legacy_emu_row.get(col) or "png"
                    elif cl == "videoext":
                        emu_vals[col] = legacy_emu_row.get(col) or "mp4"
                    elif cl == "visible":
                        emu_vals[col] = 1
                    elif cl == "launchscript":
                        emu_vals[col] = VPX109_POPPER_LAUNCH_SCRIPT
                    elif cl == "postscript":
                        emu_vals[col] = VPX109_POPPER_POST_SCRIPT
                    elif cl == "keepdisplays":
                        emu_vals[col] = "" if clear_keep_displays else legacy_emu_row.get(col, "")
                    elif cl == "escapekeycode":
                        emu_vals[col] = legacy_emu_row.get(col, 27)
                    elif cl == "emuvolume":
                        emu_vals[col] = legacy_emu_row.get(col, -1)
                    elif cl in {"canpause", "autoscanstartup", "safelaunch", "safereturn"}:
                        emu_vals[col] = 0
                    elif cl == "ignorefilescan":
                        emu_vals[col] = legacy_emu_row.get(col)
                    elif cl in emu_col_map:
                        emu_vals[col] = None
                cols_sql = ", ".join(f'"{c}"' for c in emu_vals)
                ph_sql = ", ".join("?" for _ in emu_vals)
                cur = conn.execute(
                    f"INSERT INTO Emulators ({cols_sql}) VALUES ({ph_sql})",
                    list(emu_vals.values()),
                )
                emu109_id = int(cur.lastrowid)
                import_plan.emu109_id = emu109_id
            else:
                emu109_id = emu109[0]
                import_plan.emu109_id = emu109_id
                if clear_keep_displays and "keepdisplays" in emu_col_map:
                    kd_col = emu_col_map["keepdisplays"]
                    conn.execute(
                        f'UPDATE Emulators SET "{kd_col}" = ? WHERE EMUID = ?',
                        ("", emu109_id),
                    )

            added = 0
            pl_copied = 0
            for item in to_add:
                tplan = plan_by_stem.get(item.stem.casefold())
                gvals: dict[str, Any] = {}
                if item.source_game_id is not None:
                    src_row = conn.execute(
                        f"SELECT {_quote_cols(game_cols)} FROM Games WHERE GameID = ?",
                        (item.source_game_id,),
                    ).fetchone()
                    if src_row:
                        for col, val in zip(game_cols, src_row):
                            cl = col.casefold()
                            if cl == "gameid":
                                continue
                            gvals[col] = val
                if not gvals:
                    for col in game_cols:
                        cl = col.casefold()
                        if cl == "gameid":
                            continue
                        if cl in {"gamename", "gamedisplay"}:
                            gvals[col] = item.stem
                        elif cl == "visible":
                            gvals[col] = 1
                        elif cl == "rom":
                            gvals[col] = (tplan.rom or "") if tplan else ""
                        else:
                            gvals[col] = None

                # Override identity/path/timestamp fields for the 10.9 emulator.
                for key_cf, val in (
                    ("emuid", emu109_id),
                    ("gamefilename", item.rel_filename),
                    ("dateadded", now_str),
                    ("dateupdated", now_str),
                    ("altexe", None),
                ):
                    if key_cf in game_col_map:
                        gvals[game_col_map[key_cf]] = val
                if clear_keep_displays and "gkeepdisplays" in game_col_map:
                    gvals[game_col_map["gkeepdisplays"]] = None
                if "gamename" in game_col_map and not gvals.get(game_col_map["gamename"]):
                    gvals[game_col_map["gamename"]] = item.stem
                if "gamedisplay" in game_col_map and not gvals.get(game_col_map["gamedisplay"]):
                    gvals[game_col_map["gamedisplay"]] = item.stem

                cols_sql = ", ".join(f'"{c}"' for c in gvals)
                ph_sql = ", ".join("?" for _ in gvals)
                cur = conn.execute(
                    f"INSERT INTO Games ({cols_sql}) VALUES ({ph_sql})",
                    list(gvals.values()),
                )
                new_game_id = int(cur.lastrowid)
                added += 1

                if has_extra and extra_cols and item.source_game_id is not None:
                    ex_rows = conn.execute(
                        f"SELECT {_quote_cols(extra_cols)} FROM GamesExtra WHERE GameID = ?",
                        (item.source_game_id,),
                    ).fetchall()
                    for er in ex_rows:
                        evals: dict[str, Any] = {}
                        for col, val in zip(extra_cols, er):
                            cl = col.casefold()
                            if cl == "uniqueid":
                                continue
                            if cl == "gameid":
                                evals[col] = new_game_id
                            else:
                                evals[col] = val
                        if evals:
                            e_cols_sql = ", ".join(f'"{c}"' for c in evals)
                            e_ph_sql = ", ".join("?" for _ in evals)
                            conn.execute(
                                f"INSERT OR REPLACE INTO GamesExtra ({e_cols_sql}) VALUES ({e_ph_sql})",
                                list(evals.values()),
                            )

                if copy_playlists and has_pld and item.source_game_id is not None:
                    pl_rows = conn.execute(
                        f"SELECT {_quote_cols(pld_cols)} FROM PlayListDetails WHERE GameID = ?",
                        (item.source_game_id,),
                    ).fetchall()
                    for pr in pl_rows:
                        pvals: dict[str, Any] = {}
                        for col, val in zip(pld_cols, pr):
                            cl = col.casefold()
                            if cl == "uniqueid":
                                continue
                            if cl == "gameid":
                                pvals[col] = new_game_id
                            elif cl == "numplayed":
                                pvals[col] = 0
                            elif cl == "lastplayed":
                                pvals[col] = None
                            else:
                                pvals[col] = val
                        p_cols_sql = ", ".join(f'"{c}"' for c in pvals)
                        p_ph_sql = ", ".join("?" for _ in pvals)
                        conn.execute(
                            f"INSERT INTO PlayListDetails ({p_cols_sql}) VALUES ({p_ph_sql})",
                            list(pvals.values()),
                        )
                        pl_copied += 1

            # Create a dedicated VPX 10.9 SQL playlist if none references this EMUID yet.
            if create_playlist and has_pl and import_plan.will_create_playlist:
                pl_col_map = {c.casefold(): c for c in pl_cols}
                pl_vals: dict[str, Any] = {}
                for col in pl_cols:
                    cl = col.casefold()
                    if cl == "playlistid":
                        continue
                    if cl in {"playname", "playdisplay"}:
                        pl_vals[col] = emu_name
                    elif cl == "visible":
                        pl_vals[col] = 1
                    elif cl == "displayorder":
                        pl_vals[col] = 1005
                    elif cl == "playlistparent":
                        pl_vals[col] = 0
                    elif cl == "playlisttype":
                        pl_vals[col] = 1
                    elif cl == "playlistsql":
                        pl_vals[col] = (
                            f"SELECT * FROM Games WHERE EMUID = '{emu109_id}' "
                            "AND VISIBLE = '1' ORDER BY GameDisplay;"
                        )
                    elif cl == "usedefaults":
                        pl_vals[col] = 1
                    elif cl in {"uglylist", "hidesyslists"}:
                        pl_vals[col] = 0
                    elif cl in pl_col_map:
                        pl_vals[col] = None
                pl_cols_sql = ", ".join(f'"{c}"' for c in pl_vals)
                pl_ph_sql = ", ".join("?" for _ in pl_vals)
                conn.execute(
                    f"INSERT INTO PlayLists ({pl_cols_sql}) VALUES ({pl_ph_sql})",
                    list(pl_vals.values()),
                )

            import_plan.added_count = added
            import_plan.playlists_copied = pl_copied

        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).casefold() != "ok":
            raise RuntimeError(f"SQLite integrity check failed after write: {integrity}")
    finally:
        conn.close()
    return import_plan


def migration_state_path(dest_tables: Path) -> Path:
    return dest_tables.parent / MIGRATION_STATE_FILENAME


def load_migration_state(dest_tables: Path | None) -> dict[str, dict[str, str]]:
    """Load per-table verification state (``verified``, ``needs_fix``, ``retired``, ``note``)."""

    if dest_tables is None:
        return {}
    path = migration_state_path(dest_tables)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(read_text(path))
    except (OSError, ValueError):
        return {}
    tables = raw.get("tables") if isinstance(raw, dict) else None
    if not isinstance(tables, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for key, entry in tables.items():
        if not isinstance(entry, dict):
            continue
        out[str(key).casefold()] = {
            "stem": str(entry.get("stem") or key),
            "status": str(entry.get("status") or ""),
            "note": str(entry.get("note") or ""),
            "updated_at": str(entry.get("updated_at") or ""),
        }
    return out


def load_last_scan_options(dest_tables: Path | None) -> dict[str, Any]:
    """Load last-used Web UI scan options stored in ``migration_state.json``."""

    if dest_tables is None:
        return {}
    path = migration_state_path(dest_tables)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(read_text(path))
    except (OSError, ValueError):
        return {}
    opts = raw.get("last_options") if isinstance(raw, dict) else None
    return dict(opts) if isinstance(opts, dict) else {}


def save_migration_state(
    dest_tables: Path,
    state: dict[str, dict[str, str]],
    *,
    last_options: dict[str, Any] | None = None,
) -> Path:
    path = migration_state_path(dest_tables)
    opts = load_last_scan_options(dest_tables) if last_options is None else dict(last_options)
    payload: dict[str, Any] = {
        "version": 1,
        "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tables": state,
    }
    if opts:
        payload["last_options"] = opts
    _atomic_write_bytes(path, (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return path


def save_last_scan_options(dest_tables: Path, options: dict[str, Any]) -> Path:
    """Persist last-used scan options in ``migration_state.json`` alongside per-table verification state."""

    state = load_migration_state(dest_tables)
    return save_migration_state(dest_tables, state, last_options=dict(options))


def set_table_verification_state(
    dest_tables: Path, stem: str, status: str, note: str = ""
) -> dict[str, str]:
    """Persist a single table's testing/verification status in ``migration_state.json``."""

    cleaned = status.strip().casefold()
    if cleaned not in {"", "verified", "needs_fix", "retired"}:
        raise ValueError(f"Unsupported verification status: {status!r}")
    state = load_migration_state(dest_tables)
    key = stem.casefold()
    entry = {
        "stem": stem,
        "status": cleaned,
        "note": note.strip(),
        "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if not cleaned and not entry["note"]:
        state.pop(key, None)
    else:
        state[key] = entry
    save_migration_state(dest_tables, state)
    return entry


def detect_local_109_activity(dest_dir: Path, stem: str) -> tuple[int, str]:
    """Inspect a migrated 10.9 table folder for local play activity (``.info`` stats)."""

    info_path = dest_dir / f"{stem}.info"
    if not info_path.is_file():
        return 0, ""
    try:
        doc = json.loads(read_text(info_path))
    except (OSError, ValueError):
        return 0, ""
    user = doc.get("User") if isinstance(doc, dict) else None
    if not isinstance(user, dict):
        return 0, ""
    plays = user.get("StartCount")
    last_run = user.get("LastRun")
    return (int(plays) if isinstance(plays, int) and plays > 0 else 0), (
        str(last_run) if isinstance(last_run, str) else ""
    )


def default_retire_staging_root(vpx_root: Path) -> Path:
    return vpx_root / DEFAULT_RETIRE_STAGING_DIRNAME


@dataclass
class RetireTablePlan:
    stem: str
    eligible: bool
    reason: str = ""
    retire_paths: list[tuple[Path, str]] = field(default_factory=list)  # (source_path, kind)
    kept_shared: list[str] = field(default_factory=list)
    popper_108_game_id: int | None = None
    popper_109_game_id: int | None = None
    size_bytes: int = 0


@dataclass
class RetirePlan:
    staging_root: Path
    items: list[RetireTablePlan] = field(default_factory=list)
    batch_dir: Path | None = None
    db_backup_path: Path | None = None
    retired_count: int = 0
    moved_paths_count: int = 0
    popper_removed_count: int = 0
    stats_merged_count: int = 0


_NEVER_RETIRE_KINDS = frozenset({"media", "nix_bg", "pup_fulldmd", "vpreg", "alias"})


def plan_retire_tables(
    stems: Sequence[str],
    all_plans: Sequence[TablePlan],
    cabinet: "Cabinet",
    *,
    popper_db: Path | None = None,
    staging_root: Path | None = None,
    retire_popper_db: bool = True,
    require_popper_109: bool = True,
) -> RetirePlan:
    """Plan safe retirement of verified tables from 10.8 into a reversible staging folder.

    Recomputes shared-asset reference counts against *only* the remaining unretired 10.8
    tables, never touches ``POPMedia`` or shared ``VPReg.stg``, and verifies every table's
    10.9 copy exists (and matches size for the ``.vpx``) before allowing retirement.
    """

    target_set = {s.casefold() for s in stems}
    resolved_staging = staging_root or default_retire_staging_root(cabinet.vpx_root)
    snap = load_popper_109_status(popper_db, cabinet.dest) if popper_db else PopperTransitionSnapshot()

    remaining_plans = [p for p in all_plans if p.stem.casefold() not in target_set]
    still_needed_keys: set[str] = set()
    for rem in remaining_plans:
        for tr in rem.transfers:
            if tr.source is not None and tr.kind not in _NEVER_RETIRE_KINDS:
                still_needed_keys.add(source_key(tr.source))
        # Also protect any remaining table's .vpx itself even if scan had warnings.
        still_needed_keys.add(source_key(rem.vpx))

    plan_by_cf = {p.stem.casefold(): p for p in all_plans}
    claimed_for_retire: set[str] = set()
    items: list[RetireTablePlan] = []
    for raw_stem in stems:
        plan = plan_by_cf.get(raw_stem.casefold())
        if plan is None:
            items.append(RetireTablePlan(stem=raw_stem, eligible=False, reason="table not found in 10.8 scan"))
            continue
        dest_vpx = plan.dest_dir / plan.vpx.name
        if not dest_vpx.is_file():
            items.append(
                RetireTablePlan(
                    stem=plan.stem,
                    eligible=False,
                    reason="10.9 table file missing in destination; migrate first",
                )
            )
            continue
        if plan.vpx.is_file():
            try:
                if dest_vpx.stat().st_size != plan.vpx.stat().st_size:
                    items.append(
                        RetireTablePlan(
                            stem=plan.stem,
                            eligible=False,
                            reason="10.9 .vpx file size does not match 10.8 source; verify migration first",
                        )
                    )
                    continue
            except OSError:
                pass
        missing_in_109 = [
            tr.dest.name
            for tr in plan.transfers
            if tr.action not in {"UPDATE", "REMOVE"} and not tr.dest.exists()
        ]
        if missing_in_109:
            items.append(
                RetireTablePlan(
                    stem=plan.stem,
                    eligible=False,
                    reason=f"10.9 folder is missing {len(missing_in_109)} migrated item(s) (e.g. {missing_in_109[0]})",
                )
            )
            continue

        base_cf = plan.vpx.name.casefold()
        g108 = snap.games_108.get(base_cf) or snap.games_108.get(plan.stem.casefold())
        g109 = snap.games_109.get(base_cf) or snap.games_109.get(plan.stem.casefold())
        if retire_popper_db and require_popper_109 and g108 is not None and g109 is None:
            items.append(
                RetireTablePlan(
                    stem=plan.stem,
                    eligible=False,
                    reason="no matching 10.9 entry in PUPDatabase.db yet (add to Popper 10.9 first)",
                    popper_108_game_id=g108.game_id,
                )
            )
            continue

        retire_paths: list[tuple[Path, str]] = []
        kept_shared: list[str] = []
        seen_local: set[str] = set()
        total_bytes = 0
        for tr in plan.transfers:
            if tr.source is None or tr.kind in _NEVER_RETIRE_KINDS:
                continue
            skey = source_key(tr.source)
            if skey in seen_local:
                continue
            seen_local.add(skey)
            if not tr.source.exists():
                continue
            if skey in still_needed_keys:
                kept_shared.append(tr.source.name)
                continue
            if skey in claimed_for_retire:
                continue
            claimed_for_retire.add(skey)
            retire_paths.append((tr.source, tr.kind))
            total_bytes += path_size(tr.source)

        items.append(
            RetireTablePlan(
                stem=plan.stem,
                eligible=True,
                retire_paths=retire_paths,
                kept_shared=sorted(set(kept_shared), key=str.casefold),
                popper_108_game_id=g108.game_id if g108 else None,
                popper_109_game_id=g109.game_id if g109 else None,
                size_bytes=total_bytes,
            )
        )
    return RetirePlan(staging_root=resolved_staging, items=items)


def _stage_rel_path(source: Path, vpx_root: Path, pup_root: Path) -> Path:
    """Compute a collision-free relative path inside a staging batch folder."""

    for anchor, prefix in (
        (vpx_root, "VisualPinball"),
        (pup_root.parent if pup_root.name.casefold() == "pupvideos" else pup_root, "PinUPSystem"),
    ):
        try:
            rel = source.resolve().relative_to(anchor.resolve())
            return Path(prefix) / rel
        except (ValueError, OSError):
            continue
    return Path("Other") / source.parent.name / source.name


def execute_retire_tables(
    stems: Sequence[str],
    all_plans: Sequence[TablePlan],
    cabinet: "Cabinet",
    *,
    popper_db: Path | None = None,
    staging_root: Path | None = None,
    retire_popper_db: bool = True,
    merge_stats: bool = True,
    require_popper_109: bool = True,
    dry_run: bool = False,
) -> RetirePlan:
    """Move verified 10.8 table files + unique resources to staging and remove 10.8 Popper rows."""

    retire_plan = plan_retire_tables(
        stems,
        all_plans,
        cabinet,
        popper_db=popper_db,
        staging_root=staging_root,
        retire_popper_db=retire_popper_db,
        require_popper_109=require_popper_109,
    )
    eligible = [it for it in retire_plan.items if it.eligible]
    if dry_run or not eligible:
        return retire_plan

    need_db_write = bool(
        retire_popper_db
        and popper_db is not None
        and popper_db.is_file()
        and any(it.popper_108_game_id is not None for it in eligible)
    )
    if need_db_write:
        running = is_popper_running()
        if running:
            raise RuntimeError(
                f"Close PinUP Popper before retiring entries from PUPDatabase.db (running: {', '.join(running)})."
            )

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    batch_dir = retire_plan.staging_root / stamp
    counter = 1
    while batch_dir.exists():
        batch_dir = retire_plan.staging_root / f"{stamp}_{counter}"
        counter += 1
    batch_dir.mkdir(parents=True, exist_ok=True)
    retire_plan.batch_dir = batch_dir

    manifest_moves: list[dict[str, Any]] = []
    manifest_popper: list[dict[str, Any]] = []
    moved_count = 0

    # 1. Stage 10.8 files & unique resources first (non-destructive move into batch_dir).
    for item in eligible:
        for src, kind in item.retire_paths:
            if not src.exists():
                continue
            rel_stage = _stage_rel_path(src, cabinet.vpx_root, cabinet.pup_root)
            staged = batch_dir / rel_stage
            staged.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(staged))
            manifest_moves.append(
                {
                    "table": item.stem,
                    "kind": kind,
                    "orig": str(src),
                    "staged": rel_stage.as_posix(),
                }
            )
            moved_count += 1

    # 2. Remove 10.8 rows from PUPDatabase.db (with backup, stats merge, and JSON snapshot for Restore).
    if need_db_write and popper_db is not None:
        retire_plan.db_backup_path = backup_popper_db(popper_db)
        conn = sqlite3.connect(str(popper_db))
        try:
            game_cols = _db_table_columns(conn, "Games")
            has_stats = _db_has_table(conn, "GamesStats")
            stats_cols = _db_table_columns(conn, "GamesStats") if has_stats else []
            stats_col_map = {c.casefold(): c for c in stats_cols}
            hs_col = stats_col_map.get("highscores")
            has_pld = _db_has_table(conn, "PlayListDetails")
            pld_cols = _db_table_columns(conn, "PlayListDetails") if has_pld else []
            has_extra = _db_has_table(conn, "GamesExtra")
            extra_cols = _db_table_columns(conn, "GamesExtra") if has_extra else []

            with conn:
                for item in eligible:
                    gid108 = item.popper_108_game_id
                    if gid108 is None:
                        continue
                    g_rows = [
                        dict(zip(game_cols, r))
                        for r in conn.execute(
                            f"SELECT {_quote_cols(game_cols)} FROM Games WHERE GameID = ?",
                            (gid108,),
                        ).fetchall()
                    ]
                    if not g_rows:
                        continue
                    s_rows = (
                        [
                            dict(zip(stats_cols, r))
                            for r in conn.execute(
                                f"SELECT {_quote_cols(stats_cols)} FROM GamesStats WHERE GameID = ?",
                                (gid108,),
                            ).fetchall()
                        ]
                        if has_stats
                        else []
                    )
                    p_rows = (
                        [
                            dict(zip(pld_cols, r))
                            for r in conn.execute(
                                f"SELECT {_quote_cols(pld_cols)} FROM PlayListDetails WHERE GameID = ?",
                                (gid108,),
                            ).fetchall()
                        ]
                        if has_pld
                        else []
                    )
                    e_rows = (
                        [
                            dict(zip(extra_cols, r))
                            for r in conn.execute(
                                f"SELECT {_quote_cols(extra_cols)} FROM GamesExtra WHERE GameID = ?",
                                (gid108,),
                            ).fetchall()
                        ]
                        if has_extra
                        else []
                    )

                    merged_plays = 0
                    merged_secs = 0
                    if merge_stats and has_stats and s_rows and item.popper_109_game_id is not None:
                        merged_plays = sum(int(r.get("NumberPlays") or 0) for r in s_rows)
                        merged_secs = sum(int(r.get("TimePlayedSecs") or 0) for r in s_rows)
                        last_108 = max(
                            (str(r.get("LastPlayed") or "") for r in s_rows), default=""
                        )
                        hs_108 = ""
                        if hs_col:
                            for r in s_rows:
                                raw_hs = r.get(hs_col)
                                if raw_hs is not None and str(raw_hs).strip():
                                    hs_108 = str(raw_hs)
                                    break
                        if merged_plays > 0 or merged_secs > 0 or bool(hs_108):
                            existing_109_stat = conn.execute(
                                "SELECT UniqueID, NumberPlays, TimePlayedSecs, LastPlayed "
                                "FROM GamesStats WHERE GameID = ? ORDER BY UniqueID LIMIT 1",
                                (item.popper_109_game_id,),
                            ).fetchone()
                            did_merge = False
                            if existing_109_stat is not None:
                                uid, cur_p, cur_s, cur_lp = existing_109_stat
                                new_lp = max(str(cur_lp or ""), last_108) or None
                                cur_hs = ""
                                if hs_col:
                                    cur_hs_row = conn.execute(
                                        f'SELECT "{hs_col}" FROM GamesStats WHERE UniqueID = ?',
                                        (uid,),
                                    ).fetchone()
                                    cur_hs = str(cur_hs_row[0] or "").strip() if cur_hs_row else ""
                                carry_hs = bool(hs_col and hs_108 and not cur_hs)
                                if carry_hs and hs_col:
                                    conn.execute(
                                        f'UPDATE GamesStats SET NumberPlays = ?, TimePlayedSecs = ?, LastPlayed = ?, "{hs_col}" = ? '
                                        "WHERE UniqueID = ?",
                                        (
                                            int(cur_p or 0) + merged_plays,
                                            int(cur_s or 0) + merged_secs,
                                            new_lp,
                                            hs_108,
                                            uid,
                                        ),
                                    )
                                    did_merge = True
                                elif merged_plays > 0 or merged_secs > 0:
                                    conn.execute(
                                        "UPDATE GamesStats SET NumberPlays = ?, TimePlayedSecs = ?, LastPlayed = ? "
                                        "WHERE UniqueID = ?",
                                        (
                                            int(cur_p or 0) + merged_plays,
                                            int(cur_s or 0) + merged_secs,
                                            new_lp,
                                            uid,
                                        ),
                                    )
                                    did_merge = True
                            else:
                                if hs_col and hs_108:
                                    conn.execute(
                                        f'INSERT INTO GamesStats (GameID, LastPlayed, NumberPlays, TimePlayedSecs, "{hs_col}") '
                                        "VALUES (?, ?, ?, ?, ?)",
                                        (
                                            item.popper_109_game_id,
                                            last_108 or None,
                                            merged_plays,
                                            merged_secs,
                                            hs_108,
                                        ),
                                    )
                                else:
                                    conn.execute(
                                        "INSERT INTO GamesStats (GameID, LastPlayed, NumberPlays, TimePlayedSecs) "
                                        "VALUES (?, ?, ?, ?)",
                                        (
                                            item.popper_109_game_id,
                                            last_108 or None,
                                            merged_plays,
                                            merged_secs,
                                        ),
                                    )
                                did_merge = True
                            if did_merge:
                                retire_plan.stats_merged_count += 1

                    if has_pld:
                        conn.execute("DELETE FROM PlayListDetails WHERE GameID = ?", (gid108,))
                    if has_stats:
                        conn.execute("DELETE FROM GamesStats WHERE GameID = ?", (gid108,))
                    if has_extra:
                        conn.execute("DELETE FROM GamesExtra WHERE GameID = ?", (gid108,))
                    conn.execute("DELETE FROM Games WHERE GameID = ?", (gid108,))
                    retire_plan.popper_removed_count += 1
                    manifest_popper.append(
                        {
                            "table": item.stem,
                            "games": g_rows,
                            "stats": s_rows,
                            "playlists": p_rows,
                            "extra": e_rows,
                            "merged_into_109_game_id": item.popper_109_game_id,
                            "merged_plays": merged_plays,
                            "merged_secs": merged_secs,
                        }
                    )

            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or str(integrity[0]).casefold() != "ok":
                raise RuntimeError(f"SQLite integrity check failed after retire: {integrity}")
        finally:
            conn.close()

    # 3. Write reversible manifest.json & update migration_state.json
    manifest = {
        "version": 1,
        "created_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "popper_db": str(popper_db) if popper_db else "",
        "tables": [
            {
                "stem": it.stem,
                "size_bytes": it.size_bytes,
                "kept_shared": it.kept_shared,
                "restored": False,
            }
            for it in eligible
        ],
        "moves": manifest_moves,
        "popper_rows": manifest_popper,
    }
    _atomic_write_bytes(
        batch_dir / "manifest.json",
        (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    )

    state = load_migration_state(cabinet.dest)
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    for it in eligible:
        prev = state.get(it.stem.casefold(), {})
        state[it.stem.casefold()] = {
            "stem": it.stem,
            "status": "retired",
            "note": prev.get("note", ""),
            "updated_at": now_iso,
        }
    save_migration_state(cabinet.dest, state)

    retire_plan.retired_count = len(eligible)
    retire_plan.moved_paths_count = moved_count
    return retire_plan


def list_retired_batches(staging_root: Path | None) -> list[dict[str, Any]]:
    """List staged retirement batches and their restorable tables."""

    if staging_root is None or not staging_root.is_dir():
        return []
    batches: list[dict[str, Any]] = []
    for child in sorted(staging_root.iterdir(), key=lambda p: p.name, reverse=True):
        mf = child / "manifest.json"
        if not child.is_dir() or not mf.is_file():
            continue
        try:
            data = json.loads(read_text(mf))
        except (OSError, ValueError):
            continue
        moves = data.get("moves") or []
        popper_rows = data.get("popper_rows") or []
        popper_tables = {str(r.get("table", "")).casefold() for r in popper_rows}
        tables_out: list[dict[str, Any]] = []
        for entry in data.get("tables") or []:
            stem = str(entry.get("stem") or "")
            if not stem or entry.get("restored"):
                continue
            t_moves = [m for m in moves if str(m.get("table", "")).casefold() == stem.casefold()]
            tables_out.append(
                {
                    "stem": stem,
                    "batch": child.name,
                    "batch_dir": str(child),
                    "created_at": str(data.get("created_at") or ""),
                    "file_count": len(t_moves),
                    "size_bytes": int(entry.get("size_bytes") or 0),
                    "size": format_bytes(int(entry.get("size_bytes") or 0)),
                    "has_popper_row": stem.casefold() in popper_tables,
                }
            )
        if tables_out:
            batches.append(
                {
                    "batch": child.name,
                    "batch_dir": str(child),
                    "created_at": str(data.get("created_at") or ""),
                    "tables": tables_out,
                }
            )
    return batches


def restore_retired_table(
    batch_dir: Path,
    stem: str,
    *,
    popper_db: Path | None = None,
    dest_tables: Path | None = None,
) -> dict[str, Any]:
    """Restore a single table's staged 10.8 files and 10.8 Popper DB rows from a retirement batch."""

    mf = batch_dir / "manifest.json"
    if not mf.is_file():
        raise FileNotFoundError(f"Retirement manifest not found: {mf}")
    data = json.loads(read_text(mf))
    stem_cf = stem.casefold()
    t_moves = [m for m in (data.get("moves") or []) if str(m.get("table", "")).casefold() == stem_cf]
    t_popper = [
        r for r in (data.get("popper_rows") or []) if str(r.get("table", "")).casefold() == stem_cf
    ]
    if not t_moves and not t_popper:
        raise ValueError(f"Table {stem!r} not found in batch {batch_dir.name}.")

    resolved_db = popper_db or (Path(data["popper_db"]) if data.get("popper_db") else None)
    if t_popper and resolved_db is not None and resolved_db.is_file():
        running = is_popper_running()
        if running:
            raise RuntimeError(
                f"Close PinUP Popper before restoring PUPDatabase.db rows (running: {', '.join(running)})."
            )

    # Check for destination collisions before moving anything back.
    for m in t_moves:
        orig = Path(m["orig"])
        staged = batch_dir / m["staged"]
        if not staged.exists():
            raise FileNotFoundError(f"Staged file missing: {staged}")
        if orig.exists():
            raise FileExistsError(f"Cannot restore {orig}: path already exists in 10.8.")

    restored_files = 0
    for m in t_moves:
        orig = Path(m["orig"])
        staged = batch_dir / m["staged"]
        orig.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staged), str(orig))
        restored_files += 1

    restored_db_rows = 0
    db_backup: Path | None = None
    if t_popper and resolved_db is not None and resolved_db.is_file():
        db_backup = backup_popper_db(resolved_db)
        conn = sqlite3.connect(str(resolved_db))
        try:
            with conn:
                for snap_rec in t_popper:
                    for tbl_name, key in (
                        ("Games", "games"),
                        ("GamesStats", "stats"),
                        ("PlayListDetails", "playlists"),
                        ("GamesExtra", "extra"),
                    ):
                        if not _db_has_table(conn, tbl_name):
                            continue
                        valid_cols = set(_db_table_columns(conn, tbl_name))
                        for row_dict in snap_rec.get(key) or []:
                            filtered = {k: v for k, v in row_dict.items() if k in valid_cols}
                            if not filtered:
                                continue
                            cols_sql = ", ".join(f'"{c}"' for c in filtered)
                            ph_sql = ", ".join("?" for _ in filtered)
                            conn.execute(
                                f"INSERT OR REPLACE INTO {tbl_name} ({cols_sql}) VALUES ({ph_sql})",
                                list(filtered.values()),
                            )
                            restored_db_rows += 1
                    # Roll back any stats that were merged into the 10.9 GamesStats row.
                    gid109 = snap_rec.get("merged_into_109_game_id")
                    m_plays = int(snap_rec.get("merged_plays") or 0)
                    m_secs = int(snap_rec.get("merged_secs") or 0)
                    if gid109 is not None and (m_plays > 0 or m_secs > 0) and _db_has_table(conn, "GamesStats"):
                        row109 = conn.execute(
                            "SELECT UniqueID, NumberPlays, TimePlayedSecs FROM GamesStats "
                            "WHERE GameID = ? ORDER BY UniqueID LIMIT 1",
                            (gid109,),
                        ).fetchone()
                        if row109 is not None:
                            uid, cur_p, cur_s = row109
                            conn.execute(
                                "UPDATE GamesStats SET NumberPlays = ?, TimePlayedSecs = ? WHERE UniqueID = ?",
                                (max(0, int(cur_p or 0) - m_plays), max(0, int(cur_s or 0) - m_secs), uid),
                            )
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or str(integrity[0]).casefold() != "ok":
                raise RuntimeError(f"SQLite integrity check failed after restore: {integrity}")
        finally:
            conn.close()

    for entry in data.get("tables") or []:
        if str(entry.get("stem") or "").casefold() == stem_cf:
            entry["restored"] = True
            entry["restored_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    _atomic_write_bytes(mf, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))

    if dest_tables is not None:
        state = load_migration_state(dest_tables)
        if stem_cf in state and state[stem_cf].get("status") == "retired":
            state[stem_cf]["status"] = ""
            state[stem_cf]["updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
            save_migration_state(dest_tables, state)

    return {
        "stem": stem,
        "restored_files": restored_files,
        "restored_db_rows": restored_db_rows,
        "db_backup": str(db_backup) if db_backup else "",
    }


def index_files(directory: Path, cache: DirCache) -> dict[str, Path]:
    """Map a case-folded file name to the file. The first name wins."""

    return dict(cache.list(directory)) if directory.is_dir() else {}


def zip_index(roms_dir: Path, cache: DirCache) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for name, path in index_files(roms_dir, cache).items():
        if name.endswith(".zip") and path.is_file():
            found[Path(name).stem.casefold()] = path
    return found


def stem_index(directory: Path, suffix: str, cache: DirCache) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for name, path in index_files(directory, cache).items():
        if name.endswith(suffix) and path.is_file():
            found.setdefault(Path(name).stem.casefold(), path)
    return found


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


def parse_b2s_table_settings_xml(xml_text: str) -> dict[str, dict[str, str]]:
    """Parse ``B2STableSettings.xml`` and return case-folded ROM -> VPX 10.9 ``[Plugin.B2S]`` overrides.

    Boilerplate per-table blocks that B2S Server writes automatically with only default values
    (e.g. ``HideGrill=2``, ``UsedLEDType=0``, empty ``<Animations />``) are omitted so they do not
    trigger false-positive warnings or unnecessary ``.ini`` files.
    """

    global_tags = {
        "arepluginson",
        "defaultstartmode",
        "disablefuzzymatching",
        "logpath",
        "islampsstatelogon",
        "issolenoidsstatelogon",
        "isgistringsstatelogon",
        "isledsstatelogon",
        "ispaintinglogon",
        "isstatisticsbackglasson",
        "showstartuperror",
        "screenshotpath",
        "screenshotfiletype",
        "formtofront",
        "formtoback",
        "formnodisplay",
    }
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    overrides: dict[str, dict[str, str]] = {}
    for child in root:
        tag = child.tag.strip().casefold()
        if not tag or tag in global_tags or len(child) == 0:
            continue
        settings: dict[str, str] = {}
        child_map = {sub.tag.strip().casefold(): sub for sub in child}
        # HideGrill: 0 = Visible (ShowGrill=1), 1 = Hidden (ShowGrill=0), 2 = Default (skip)
        hg = child_map.get("hidegrill")
        if hg is not None and hg.text:
            hg_val = hg.text.strip()
            if hg_val == "0":
                settings["ShowGrill"] = "1"
            elif hg_val == "1":
                settings["ShowGrill"] = "0"
        # DualMode: 0 = NotSet, 1 = Authentic, 2 = Fantasy (same enum in VPX 10.9 [Plugin.B2S])
        dm = child_map.get("dualmode")
        if dm is not None and dm.text:
            dm_val = dm.text.strip()
            if dm_val in {"1", "2"}:
                settings["DualMode"] = dm_val
        # UsedLEDType: 0 = Undefined/Auto, 1 = Rendered, 2 = Dream7 (same enum in VPX 10.9 [Plugin.B2S])
        led = child_map.get("usedledtype")
        if led is not None and led.text:
            led_val = led.text.strip()
            if led_val in {"1", "2"}:
                settings["UsedLEDType"] = led_val
        # <Animations>: <AllAnimations SlowDown="N" /> and <Animation Name="X" SlowDown="N" />
        anims = child_map.get("animations")
        if anims is not None and len(anims) > 0:
            anim_pairs: list[str] = []
            for anim in anims:
                atag = anim.tag.strip().casefold()
                if atag == "allanimations":
                    raw_sd = (anim.attrib.get("SlowDown") or anim.attrib.get("slowdown") or "").strip()
                    try:
                        sd = int(raw_sd)
                    except ValueError:
                        sd = 0
                    if sd > 1:
                        settings["AllAnimationSlowDown"] = str(min(sd, 100))
                elif atag == "animation":
                    aname = (anim.attrib.get("Name") or anim.attrib.get("name") or "").strip()
                    raw_sd = (anim.attrib.get("SlowDown") or anim.attrib.get("slowdown") or "").strip()
                    try:
                        sd = int(raw_sd)
                    except ValueError:
                        sd = 0
                    if aname and sd > 1:
                        anim_pairs.append(f"{aname}={sd}")
            if anim_pairs:
                settings["AnimationSlowDowns"] = ";".join(anim_pairs)
        if settings:
            overrides[tag] = settings
    return overrides


def load_b2s_settings(tables_dir: Path) -> dict[str, dict[str, str]]:
    """Load non-default per-ROM B2S overrides from ``B2STableSettings.xml``."""

    xml_path = tables_dir / "B2STableSettings.xml"
    if not xml_path.is_file():
        return {}
    try:
        return parse_b2s_table_settings_xml(read_text(xml_path))
    except OSError:
        return {}


def load_b2s_hide_dmd_roms(tables_dir: Path) -> set[str]:
    """Return case-folded ROM names that explicitly set ``<HideB2SDMD>1</HideB2SDMD>`` in ``B2STableSettings.xml``."""

    xml_path = _find_child_ci(tables_dir, "B2STableSettings.xml", want_dir=False)
    if xml_path is None:
        return set()
    try:
        root = ET.fromstring(read_text(xml_path))
    except (OSError, ET.ParseError):
        return set()
    hidden: set[str] = set()
    for child in root:
        tag = child.tag.strip().casefold()
        if not tag or len(child) == 0:
            continue
        for sub in child:
            if sub.tag.strip().casefold() == "hideb2sdmd" and (sub.text or "").strip() == "1":
                hidden.add(tag)
                break
    return hidden


DMDDEVICE_GLOBAL_SECTIONS = {
    "global",
    "video",
    "pinup",
    "virtualdmd",
    "pindmd1",
    "pindmd2",
    "pindmd3",
    "pin2dmd",
    "pixelcade",
    "networkstream",
    "browserstream",
    "vpdbstream",
    "alphanumeric",
    "zedmd",
    "zedmdhd",
    "zedmdwifi",
    "zedmdhdwifi",
    "serum",
    "vni",
    "pinballx",
    "settings",
}


@dataclass(frozen=True)
class DmdDeviceOverride:
    """Structured per-ROM or global ``[virtualdmd]`` entry from ``VPinMAME/DmdDevice.ini``."""

    section: str
    summary: str
    enabled: bool | None = None
    left: int | None = None
    top: int | None = None
    width: int | None = None
    height: int | None = None
    has_other_keys: bool = False


@dataclass(frozen=True)
class DisplayMonitor:
    """Physical screen rectangle detected from Windows ``EnumDisplayMonitors`` or ``PinUpPlayer.ini``."""

    name: str
    left: int
    top: int
    width: int
    height: int
    is_primary: bool = False
    role: str = ""  # Playfield, Backglass, FullDMD, DMD, Topper, or ""


@dataclass(frozen=True)
class ScoreViewMigrationPlan:
    """Result of translating a ``DmdDevice.ini`` override into VPX 10.9 ``[ScoreView]`` keys."""

    status: str  # migrated | migrated_diff_display | matches_global | diff_display_unknown | needs_origin | unmigrated
    settings: dict[str, str] = field(default_factory=dict)
    description: str = ""
    note: str = ""


def _parse_ini_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return int(round(float(text)))
    except ValueError:
        return None


def parse_dmd_origin(raw: str | None) -> tuple[int, int] | None:
    """Parse an explicit DMD monitor origin such as ``'6400,0'`` into ``(x, y)``."""

    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    m = re.match(r"^\s*(-?\d+)\s*[,xX]\s*(-?\d+)\s*$", text)
    if not m:
        raise ValueError(f"Invalid DMD monitor origin '{text}' (expected X,Y such as 6400,0)")
    return int(m.group(1)), int(m.group(2))


def detect_windows_monitors() -> list[DisplayMonitor]:
    """On Windows, enumerate physical display monitor rectangles via ``EnumDisplayMonitors``."""

    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        # Opt into per-monitor DPI awareness so monitor rects are physical pixels matching VPX 10.9.
        try:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)  # type: ignore[attr-defined]
            except Exception:
                pass

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        monitors: list[DisplayMonitor] = []
        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )

        def _cb(hmon: Any, _hdc: Any, _lprect: Any, _lparam: Any) -> bool:
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                w = int(r.right - r.left)
                h = int(r.bottom - r.top)
                if w > 0 and h > 0:
                    monitors.append(
                        DisplayMonitor(
                            name=info.szDevice,
                            left=int(r.left),
                            top=int(r.top),
                            width=w,
                            height=h,
                            is_primary=bool(info.dwFlags & 1),
                        )
                    )
            return True

        cb = MONITORENUMPROC(_cb)
        user32.EnumDisplayMonitors(None, None, cb, 0)
        return monitors
    except Exception:
        return []


def _rect_contains_rect(outer: DisplayMonitor, inner_l: int, inner_t: int, inner_w: int, inner_h: int) -> bool:
    return (
        outer.left <= inner_l
        and outer.top <= inner_t
        and (inner_l + inner_w) <= (outer.left + outer.width)
        and (inner_t + inner_h) <= (outer.top + outer.height)
    )


def _find_pinup_player_ini(
    *,
    pup_root: Path | None = None,
    media_root: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
) -> Path | None:
    """Locate ``PinUPSystem/PinUpPlayer.ini`` (ignoring ``PuPDefaultDisplays`` templates)."""

    candidate_dirs: list[Path] = []
    if pup_root is not None:
        candidate_dirs.extend([pup_root.parent, pup_root])
    if media_root is not None:
        candidate_dirs.extend([media_root.parent.parent, media_root.parent])
    if scan_root is not None:
        candidate_dirs.extend([scan_root / "PinUPSystem", scan_root / "vPinball" / "PinUPSystem", scan_root])
    if vpx_root is not None:
        candidate_dirs.extend(
            [vpx_root.parent / "PinUPSystem", vpx_root.parent.parent / "PinUPSystem"]
        )
    if sys.platform == "win32":
        candidate_dirs.extend([Path(r"C:\PinUPSystem"), Path(r"C:\vPinball\PinUPSystem")])

    seen: set[str] = set()
    for folder in candidate_dirs:
        key = str(folder).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            if not folder.is_dir():
                continue
        except OSError:
            continue
        found = _find_child_ci(folder, "PinUpPlayer.ini", want_dir=False)
        if found is not None and found.parent.name.casefold() != "pupdefaultdisplays":
            return found
    return None


def load_pinup_monitors(
    *,
    pup_root: Path | None = None,
    media_root: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
    ini_path: Path | None = None,
) -> tuple[list[DisplayMonitor], tuple[int, int, int, int] | None]:
    """Read physical monitor rects and DMD screen rect from ``PinUPSystem/PinUpPlayer.ini``.

    Returns ``(monitors, dmd_rect)`` where ``dmd_rect`` is ``(left, top, width, height)``
    from ``[INFO1]`` (DMD) or ``[INFO5]`` (FullDMD), used to identify which physical monitor
    acts as the cabinet's DMD display.
    """

    path = ini_path or _find_pinup_player_ini(
        pup_root=pup_root, media_root=media_root, vpx_root=vpx_root, scan_root=scan_root
    )
    if path is None or not path.is_file():
        return [], None
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(read_text(path))
    except (OSError, configparser.Error):
        return [], None

    sec_map = {s.strip().casefold(): s for s in parser.sections()}
    # PinUP Player screen index roles (ordered full-screen monitors first, overlays after)
    role_specs = (
        ("info3", "Playfield"),
        ("info2", "Backglass"),
        ("info5", "FullDMD"),
        ("info4", "FullDMD"),
        ("info", "Topper"),
        ("info1", "DMD"),
    )
    parsed_rects: dict[str, tuple[int, int, int, int]] = {}
    for sec_cf, _role in role_specs:
        sec = sec_map.get(sec_cf)
        if not sec:
            continue
        items = {k.strip().casefold(): v.strip() for k, v in parser.items(sec)}
        x = _parse_ini_int(items.get("screenxpos"))
        y = _parse_ini_int(items.get("screenypos"))
        w = _parse_ini_int(items.get("screenwidth"))
        h = _parse_ini_int(items.get("screenheight"))
        if x is not None and y is not None and w is not None and h is not None and w > 0 and h > 0:
            parsed_rects[sec_cf] = (x, y, w, h)

    dmd_rect = parsed_rects.get("info1") or parsed_rects.get("info5") or parsed_rects.get("info4")

    # Build deduplicated physical monitor list (skip overlays strictly contained inside a larger screen).
    monitors: list[DisplayMonitor] = []
    for sec_cf, role in role_specs:
        rect = parsed_rects.get(sec_cf)
        if rect is None:
            continue
        x, y, w, h = rect
        if any(_rect_contains_rect(existing, x, y, w, h) for existing in monitors):
            continue
        # If this larger screen contains a previously added smaller rect, replace it.
        monitors = [
            m
            for m in monitors
            if not (x <= m.left and y <= m.top and (m.left + m.width) <= (x + w) and (m.top + m.height) <= (y + h))
        ]
        monitors.append(
            DisplayMonitor(
                name=f"PinUP {role}",
                left=x,
                top=y,
                width=w,
                height=h,
                is_primary=(role == "Playfield" or (x == 0 and y == 0)),
                role=role,
            )
        )
    return monitors, dmd_rect


def load_pinup_topper_on_scoreview(
    *,
    pup_root: Path | None = None,
    media_root: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
    ini_path: Path | None = None,
) -> str | None:
    """Return a VPX 10.9 PuP ``CustomPos`` string if ``PinUpPlayer.ini`` places Topper inside FullDMD.

    On 3-screen cabinets without a dedicated 4th topper monitor, ``PinUpPlayer.ini`` often places
    ``[INFO]`` (Screen 0 = Topper) in the upper portion of ``[INFO5]`` / ``[INFO4]`` (the 3rd
    FullDMD/ScoreView display). Returns ``"5,<x%>,<y%>,<w%>,<h%>"`` in that case, or ``None``
    when Topper lives on its own physical monitor or is not configured.
    """

    path = ini_path or _find_pinup_player_ini(
        pup_root=pup_root, media_root=media_root, vpx_root=vpx_root, scan_root=scan_root
    )
    if path is None or not path.is_file():
        return None
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(read_text(path))
    except (OSError, configparser.Error):
        return None

    sec_map = {s.strip().casefold(): s for s in parser.sections()}

    def _read_rect(sec_cf: str) -> tuple[int, int, int, int] | None:
        sec = sec_map.get(sec_cf)
        if not sec:
            return None
        items = {k.strip().casefold(): v.strip() for k, v in parser.items(sec)}
        x = _parse_ini_int(items.get("screenxpos"))
        y = _parse_ini_int(items.get("screenypos"))
        w = _parse_ini_int(items.get("screenwidth"))
        h = _parse_ini_int(items.get("screenheight"))
        if x is not None and y is not None and w is not None and h is not None and w > 0 and h > 0:
            return (x, y, w, h)
        return None

    topper = _read_rect("info")
    fulldmd = _read_rect("info5") or _read_rect("info4")
    if topper is None or fulldmd is None:
        return None
    tx, ty, tw, th = topper
    fx, fy, fw, fh = fulldmd
    if not (fx <= tx and fy <= ty and (tx + tw) <= (fx + fw) and (ty + th) <= (fy + fh)):
        return None
    if tw >= fw and th >= fh:
        return None
    x_pct = round(((tx - fx) / fw) * 100.0, 2)
    y_pct = round(((ty - fy) / fh) * 100.0, 2)
    w_pct = round((tw / fw) * 100.0, 2)
    h_pct = round((th / fh) * 100.0, 2)
    return f"5,{x_pct:g},{y_pct:g},{w_pct:g},{h_pct:g}"


def resolve_cabinet_monitors(
    win_monitors: Sequence[DisplayMonitor],
    pinup_monitors: Sequence[DisplayMonitor],
    pinup_dmd_rect: tuple[int, int, int, int] | None = None,
    global_override: DmdDeviceOverride | None = None,
) -> tuple[list[DisplayMonitor], DisplayMonitor | None]:
    """Cross-check live Windows monitors with ``PinUpPlayer.ini`` roles to find physical bounds + DMD display.

    - When ``win_monitors`` is non-empty (Windows), its OS bounds stay authoritative while
      ``PinUpPlayer.ini`` attaches cabinet roles (``Playfield``, ``Backglass``, ``FullDMD``, ``Topper``)
      and identifies which monitor is the cabinet's DMD screen.
    - When ``win_monitors`` is empty (macOS/Linux or offline backup scan), ``pinup_monitors``
      provides the full multi-monitor layout automatically.
    """

    if win_monitors:
        labeled: list[DisplayMonitor] = []
        for wm in win_monitors:
            matched_role = wm.role
            for pm in pinup_monitors:
                cx = pm.left + pm.width // 2
                cy = pm.top + pm.height // 2
                if wm.left <= cx < wm.left + wm.width and wm.top <= cy < wm.top + wm.height:
                    matched_role = pm.role
                    break
            labeled.append(
                DisplayMonitor(
                    name=wm.name,
                    left=wm.left,
                    top=wm.top,
                    width=wm.width,
                    height=wm.height,
                    is_primary=wm.is_primary,
                    role=matched_role,
                )
            )
        monitors = labeled
    else:
        monitors = list(pinup_monitors)

    default_dmd_mon: DisplayMonitor | None = None
    if monitors and pinup_dmd_rect is not None:
        dx, dy, dw, dh = pinup_dmd_rect
        default_dmd_mon = _find_containing_monitor(monitors, dx, dy, dw, dh)
    if default_dmd_mon is None and monitors:
        default_dmd_mon = next((m for m in monitors if m.role in {"FullDMD", "DMD"}), None)
    if (
        default_dmd_mon is None
        and monitors
        and global_override is not None
        and global_override.left is not None
        and global_override.top is not None
    ):
        default_dmd_mon = _find_containing_monitor(
            monitors, global_override.left, global_override.top, global_override.width, global_override.height
        )
    return monitors, default_dmd_mon


def load_vpx109_display_origins(
    dest_tables: Path | None = None,
) -> tuple[tuple[int, int] | None, dict[tuple[int, int], str]]:
    """Read configured VPX 10.9 display IDs (``Name [X, Y]``) from ``VPinballX.ini`` if present."""

    candidates: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "VPinballX" / "10.9" / "VPinballX.ini")
    if dest_tables is not None:
        candidates.append(dest_tables.parent / "VPinballX.ini")

    scoreview_origin: tuple[int, int] | None = None
    display_ids: dict[tuple[int, int], str] = {}
    origin_re = re.compile(r"\[(-?\d+)\s*,\s*(-?\d+)\]\s*$")

    for ini_path in candidates:
        if not ini_path.is_file():
            continue
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(read_text(ini_path))
        except (OSError, configparser.Error):
            continue
        sec_map = {s.strip().casefold(): s for s in parser.sections()}
        for sec_cf, key_cf, is_sv in (
            ("scoreview", "scoreviewdisplay", True),
            ("backglass", "backglassdisplay", False),
            ("player", "playfielddisplay", False),
            ("topper", "topperdisplay", False),
        ):
            sec = sec_map.get(sec_cf)
            if not sec:
                continue
            items = {k.strip().casefold(): v.strip() for k, v in parser.items(sec)}
            val = items.get(key_cf, "")
            if not val:
                continue
            m = origin_re.search(val)
            if m:
                orig = (int(m.group(1)), int(m.group(2)))
                display_ids.setdefault(orig, val)
                if is_sv and scoreview_origin is None:
                    scoreview_origin = orig
        if scoreview_origin is not None or display_ids:
            break
    return scoreview_origin, display_ids


def load_dmddevice_overrides(
    vpinmame_dir: Path,
) -> tuple[DmdDeviceOverride | None, dict[str, DmdDeviceOverride]]:
    """Parse ``VPinMAME/DmdDevice.ini`` into global ``[virtualdmd]`` + structured per-ROM overrides."""

    ini_path = _find_child_ci(vpinmame_dir, "DmdDevice.ini", want_dir=False)
    if ini_path is None:
        return None, {}
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(read_text(ini_path))
    except (OSError, configparser.Error):
        return None, {}

    sec_map = {s.strip().casefold(): s for s in parser.sections()}
    global_override: DmdDeviceOverride | None = None
    if "virtualdmd" in sec_map:
        g_items = {
            k.strip().casefold(): v.strip()
            for k, v in parser.items(sec_map["virtualdmd"])
            if v.strip()
        }
        g_en_raw = g_items.get("enabled", "").casefold()
        g_en = False if g_en_raw in {"false", "0", "no"} else (True if g_en_raw in {"true", "1", "yes"} else None)
        global_override = DmdDeviceOverride(
            section=sec_map["virtualdmd"],
            summary="global [virtualdmd]",
            enabled=g_en,
            left=_parse_ini_int(g_items.get("left")),
            top=_parse_ini_int(g_items.get("top")),
            width=_parse_ini_int(g_items.get("width")),
            height=_parse_ini_int(g_items.get("height")),
        )
    elif "global" in sec_map:
        g_items = {
            k.strip().casefold(): v.strip()
            for k, v in parser.items(sec_map["global"])
            if v.strip()
        }
        g_en_raw = g_items.get("virtualdmd enabled", "").casefold()
        g_en = False if g_en_raw in {"false", "0", "no"} else (True if g_en_raw in {"true", "1", "yes"} else None)
        global_override = DmdDeviceOverride(
            section=sec_map["global"],
            summary="global [global]",
            enabled=g_en,
            left=_parse_ini_int(g_items.get("virtualdmd left")),
            top=_parse_ini_int(g_items.get("virtualdmd top")),
            width=_parse_ini_int(g_items.get("virtualdmd width")),
            height=_parse_ini_int(g_items.get("virtualdmd height")),
        )

    known_geom_keys = {
        "virtualdmd enabled",
        "virtualdmd left",
        "virtualdmd top",
        "virtualdmd width",
        "virtualdmd height",
    }
    overrides: dict[str, DmdDeviceOverride] = {}
    for section in parser.sections():
        key = section.strip().casefold()
        if not key or key in DMDDEVICE_GLOBAL_SECTIONS:
            continue
        items = {k.strip().casefold(): v.strip() for k, v in parser.items(section) if v.strip()}
        if not items:
            continue
        notes: list[str] = []
        enabled_val = items.get("virtualdmd enabled", "").casefold()
        enabled: bool | None = None
        if enabled_val in {"false", "0", "no"}:
            enabled = False
            notes.append("virtualdmd disabled")
        elif enabled_val in {"true", "1", "yes"}:
            enabled = True
        left = _parse_ini_int(items.get("virtualdmd left"))
        top = _parse_ini_int(items.get("virtualdmd top"))
        width = _parse_ini_int(items.get("virtualdmd width"))
        height = _parse_ini_int(items.get("virtualdmd height"))
        geom_parts: list[str] = []
        if "virtualdmd left" in items or "virtualdmd top" in items:
            geom_parts.append(
                f"pos={items.get('virtualdmd left', '?')},{items.get('virtualdmd top', '?')}"
            )
        if "virtualdmd width" in items or "virtualdmd height" in items:
            geom_parts.append(
                f"size={items.get('virtualdmd width', '?')}x{items.get('virtualdmd height', '?')}"
            )
        if geom_parts:
            notes.append("custom virtualdmd " + " ".join(geom_parts))
        if not notes:
            notes.append(", ".join(sorted(items)[:3]))
        has_other = any(k not in known_geom_keys for k in items)
        overrides[key] = DmdDeviceOverride(
            section=section.strip(),
            summary="; ".join(notes),
            enabled=enabled,
            left=left,
            top=top,
            width=width,
            height=height,
            has_other_keys=has_other,
        )
    return global_override, overrides


def load_dmddevice_settings(vpinmame_dir: Path) -> dict[str, str]:
    """Parse ``VPinMAME/DmdDevice.ini`` for per-ROM ``virtualdmd`` / display overrides.

    Returns ``{casefolded_rom: concise_summary}``.
    """

    _global, overrides = load_dmddevice_overrides(vpinmame_dir)
    return {key: ov.summary for key, ov in overrides.items()}


def load_dmddevice_global_geometry(vpinmame_dir: Path) -> str | None:
    """Read global ``[virtualdmd]`` (or ``[global]``) position/size from ``DmdDevice.ini``."""

    global_ov, _overrides = load_dmddevice_overrides(vpinmame_dir)
    if global_ov is None:
        return None
    parts: list[str] = []
    if global_ov.left is not None or global_ov.top is not None:
        lx = str(global_ov.left) if global_ov.left is not None else "?"
        ty = str(global_ov.top) if global_ov.top is not None else "?"
        parts.append(f"X={lx}, Y={ty}")
    if global_ov.width is not None or global_ov.height is not None:
        w = str(global_ov.width) if global_ov.width is not None else "?"
        h = str(global_ov.height) if global_ov.height is not None else "?"
        parts.append(f"Size={w}x{h}")
    return ", ".join(parts) if parts else None


def _find_containing_monitor(
    monitors: Sequence[DisplayMonitor],
    left: int,
    top: int,
    width: int | None,
    height: int | None,
) -> DisplayMonitor | None:
    cx = left + (width // 2 if width and width > 0 else 0)
    cy = top + (height // 2 if height and height > 0 else 0)
    for mon in monitors:
        if mon.left <= cx < mon.left + mon.width and mon.top <= cy < mon.top + mon.height:
            return mon
    for mon in monitors:
        if mon.left <= left < mon.left + mon.width and mon.top <= top < mon.top + mon.height:
            return mon
    return None


def directb2s_dmd_info(path: Path) -> tuple[bool, bool]:
    """Inspect a ``.directb2s`` file for 3rd-screen DMD art and self-contained B2S scores/overlays.

    Returns ``(has_dmd, self_contained)``:
    - ``has_dmd``: True when ``<DMDImage Value="...">`` is non-empty or ``Parent="DMD"`` bulbs exist
      (matching VPX 10.9 ``B2SRenderer::RenderScoreView()``).
    - ``self_contained``: True when ``<Score ... Parent="DMD">`` digits (Type A: Taxi/FunHouse/BK2K)
      or a VPX 10.9 ``<DMD ... Target="ScoreView">`` overlay are embedded in the ``.directb2s``.
      Type B ``.directb2s`` files (speaker-panel frames with ``has_dmd=True`` and ``self_contained=False``,
      like Fish Tales or Big Bang Bar) expect PinMAME's DMD on top and should stay on ``Nixie``.
    """

    if not path.is_file():
        return False, False
    dmd_img_re = re.compile(rb'<DMDImage\b[^>]*\bValue\s*=\s*"[^"\s]')
    dmd_score_re = re.compile(rb'<Score\b[^>]*\bParent\s*=\s*["\']DMD["\']')
    sv_overlay_re = re.compile(rb'<DMD\b[^>]*\bTarget\s*=\s*["\']ScoreView["\']')
    chunk_size = 262144
    overlap = 512
    tail = b""
    has_dmd = False
    self_contained = False
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                buf = tail + chunk
                if not has_dmd:
                    if b'Parent="DMD"' in buf or b"Parent='DMD'" in buf:
                        has_dmd = True
                    elif b"<DMDImage" in buf and dmd_img_re.search(buf):
                        has_dmd = True
                if not self_contained:
                    if b"<Score" in buf and dmd_score_re.search(buf):
                        self_contained = True
                        has_dmd = True
                    elif b"ScoreView" in buf and sv_overlay_re.search(buf):
                        self_contained = True
                        has_dmd = True
                if has_dmd and self_contained:
                    return True, True
                tail = buf[-overlap:] if len(buf) > overlap else buf
    except OSError:
        return False, False
    return has_dmd, self_contained


def directb2s_has_dmd(path: Path) -> bool:
    """Return True if a ``.directb2s`` file defines a 3rd-screen DMD image or DMD illuminations."""

    return directb2s_dmd_info(path)[0]


def _parse_image_header_size(raw: bytes) -> tuple[int, int] | None:
    """Parse ``(width, height)`` from raw PNG, BMP, or JPEG header bytes."""

    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", raw[16:24])
        return (w, h) if w > 0 and h > 0 else None
    if len(raw) >= 26 and raw[:2] == b"BM":
        w, h = struct.unpack("<ii", raw[18:26])
        h = abs(h)
        return (w, h) if w > 0 and h > 0 else None
    if len(raw) >= 4 and raw[:2] == b"\xff\xd8":
        i = 2
        n = len(raw)
        while i + 4 <= n:
            if raw[i] != 0xFF:
                i += 1
                continue
            while i < n and raw[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = raw[i]
            i += 1
            if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", raw[i : i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                if seg_len >= 7:
                    h, w = struct.unpack(">HH", raw[i + 3 : i + 7])
                    return (w, h) if w > 0 and h > 0 else None
                break
            i += seg_len
    return None


def directb2s_dmd_image_size(path: Path) -> tuple[int, int] | None:
    """Return ``(width, height)`` of a ``.directb2s`` embedded ``<DMDImage>`` without decoding the full image."""

    if not path.is_file():
        return None
    val_re = re.compile(rb'<DMDImage\b[^>]*\bValue\s*=\s*"')
    chunk_size = 262144
    overlap = 512
    tail = b""
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                buf = tail + chunk
                if b"<DMDImage" in buf:
                    m = val_re.search(buf)
                    if m is not None:
                        sample = buf[m.end() : m.end() + 24576]
                        if len(sample) < 24576:
                            sample += fh.read(24576 - len(sample))
                        end_q = sample.find(b'"')
                        if end_q != -1:
                            sample = sample[:end_q]
                        b64 = re.sub(rb"&#x[0-9A-Fa-f]+;|\s+", b"", sample)
                        b64 = b64[: (len(b64) // 4) * 4]
                        if not b64:
                            return None
                        try:
                            raw = base64.b64decode(b64, validate=False)
                        except Exception:
                            return None
                        return _parse_image_header_size(raw)
                tail = buf[-overlap:] if len(buf) > overlap else buf
    except OSError:
        return None
    return None


def render_b2s_dmd_overlay_xml(
    canvas_size: tuple[int, int],
    cutout: tuple[int, int, int, int],
    dmd_img_size: tuple[int, int],
) -> tuple[bytes, tuple[int, int, int, int], str]:
    """Build VPX 10.9 ``<Displays><DMD Target="ScoreView" .../></Displays>`` XML in ``<DMDImage>`` pixel space."""

    cw, ch = max(1, int(canvas_size[0])), max(1, int(canvas_size[1]))
    cx, cy, dw, dh = cutout
    iw, ih = max(1, int(dmd_img_size[0])), max(1, int(dmd_img_size[1]))
    sx = iw / cw
    sy = ih / ch
    bx = max(0, int(round(cx * sx)))
    by = max(0, int(round(cy * sy)))
    bw = max(1, min(iw - bx, int(round(dw * sx))))
    bh = max(1, min(ih - by, int(round(dh * sy))))
    aspect = dw / max(1, dh)
    if aspect > 5.5:
        dots = "128,16"
    elif aspect < 3.0:
        dots = "192,64"
    else:
        dots = "128,32"
    snippet = (
        "  <Displays>\r\n"
        f'    <DMD Target="ScoreView" X="{bx}" Y="{by}" W="{bw}" H="{bh}" Style="Neon Plasma" Dots="{dots}"/>\r\n'
        "  </Displays>"
    ).encode("utf-8")
    return snippet, (bx, by, bw, bh), dots


def _directb2s_tail_has_overlay(path: Path, expected_snippet: bytes | None = None) -> bool:
    """Fast tail check for whether a migrated ``.directb2s`` already contains a ScoreView ``<DMD>`` overlay."""

    if not path.is_file():
        return False
    try:
        sz = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, sz - 8192))
            tail = fh.read()
    except OSError:
        return False
    if expected_snippet is not None:
        return expected_snippet.strip() in tail
    return bool(re.search(rb'<DMD\b[^>]*\bTarget\s*=\s*["\']ScoreView["\']', tail))


def patch_directb2s_scoreview_overlay(dest: Path, overlay_xml: bytes) -> None:
    """Atomically splice ``overlay_xml`` into ``dest`` before its closing root tag (streams, never mutates hardlinks)."""

    if not dest.is_file():
        raise FileNotFoundError(f"missing .directb2s file to patch: {dest}")
    sz = dest.stat().st_size
    tail_len = min(sz, 16384)
    with dest.open("rb") as fh:
        fh.seek(sz - tail_len)
        tail = fh.read()
    end_match = re.search(rb"</[A-Za-z0-9_]+>\s*$", tail)
    if end_match is None:
        raise ValueError(f"cannot locate closing XML tag in {dest.name}")
    closing_tag = tail[end_match.start() :]
    prefix_tail = tail[: end_match.start()]
    # Replace an existing <Displays>...</Displays> block at the tail if updating coordinates
    disp_match = re.search(rb"\r?\n?[ \t]*<Displays\b[^>]*>.*?</Displays>\s*$", prefix_tail, re.S)
    if disp_match is not None:
        cut_in_tail = disp_match.start()
    else:
        cut_in_tail = end_match.start()
    copy_until = (sz - tail_len) + cut_in_tail

    tmp = dest.with_name(f".{dest.name}.migrate_tmp")
    try:
        with dest.open("rb") as src_fh, tmp.open("wb") as out_fh:
            remaining = copy_until
            while remaining > 0:
                chunk = src_fh.read(min(262144, remaining))
                if not chunk:
                    break
                out_fh.write(chunk)
                remaining -= len(chunk)
            out_fh.write(b"\r\n")
            out_fh.write(overlay_xml)
            out_fh.write(b"\r\n")
            out_fh.write(closing_tag)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


B2S_OVERLAY_SIDECAR_SUFFIX = ".b2s-overlay.json"


def render_b2s_overlay_sidecar_json(
    canvas_size: tuple[int, int],
    cutout: tuple[int, int, int, int],
    dmd_img_size: tuple[int, int],
    dots: str,
    overlay_xml: bytes,
) -> bytes:
    """Serialize a lightweight sidecar describing a migrator-embedded B2S ScoreView DMD overlay."""

    payload = {
        "canvas": [int(canvas_size[0]), int(canvas_size[1])],
        "cutout": [int(cutout[0]), int(cutout[1]), int(cutout[2]), int(cutout[3])],
        "dmd_img_size": [int(dmd_img_size[0]), int(dmd_img_size[1])],
        "dots": str(dots),
        "overlay_xml": overlay_xml.decode("utf-8"),
    }
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def strip_directb2s_scoreview_overlay(dest: Path, expected_xml: bytes | None = None) -> bool:
    """Remove a migrator-embedded ``<Displays>`` tail block from ``dest`` atomically.

    When ``expected_xml`` is supplied, only strips the block if it matches ``expected_xml``
    (ignoring CRLF/LF differences) so author-supplied or hand-edited overlays are never touched.
    """

    if not dest.is_file():
        return False
    sz = dest.stat().st_size
    tail_len = min(sz, 16384)
    with dest.open("rb") as fh:
        fh.seek(sz - tail_len)
        tail = fh.read()
    end_match = re.search(rb"</[A-Za-z0-9_]+>\s*$", tail)
    if end_match is None:
        return False
    closing_tag = tail[end_match.start() :]
    prefix_tail = tail[: end_match.start()]
    disp_match = re.search(rb"(\r?\n)([ \t]*<Displays\b[^>]*>.*?</Displays>)(\r?\n)$", prefix_tail, re.S)
    if disp_match is None:
        return False
    matched_block = disp_match.group(2)
    if expected_xml is not None:
        norm_found = re.sub(rb"\r\n?", b"\n", matched_block).strip()
        norm_exp = re.sub(rb"\r\n?", b"\n", expected_xml).strip()
        if norm_found != norm_exp:
            return False
    copy_until = (sz - tail_len) + disp_match.start()
    newline_before_close = disp_match.group(3)
    tmp = dest.with_name(f".{dest.name}.migrate_tmp")
    try:
        with dest.open("rb") as src_fh, tmp.open("wb") as out_fh:
            remaining = copy_until
            while remaining > 0:
                chunk = src_fh.read(min(262144, remaining))
                if not chunk:
                    break
                out_fh.write(chunk)
                remaining -= len(chunk)
            if not (copy_until >= 1 and prefix_tail[: disp_match.start()].endswith((b"\n", b"\r"))):
                out_fh.write(newline_before_close)
            out_fh.write(closing_tag)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return True


def manage_b2s_overlays(
    dest_tables: Path,
    action: str,
    *,
    only: Sequence[str] = (),
    dry_run: bool = False,
) -> dict[str, Any]:
    """Re-apply or cleanly remove migrator-embedded B2S ScoreView overlays using ``*.b2s-overlay.json`` sidecars."""

    if action not in {"reapply", "remove"}:
        raise ValueError(f"Unsupported b2s overlay action: {action!r}")
    wanted = {s.casefold() for s in only if s.strip()}
    counts = {
        "applied": 0,
        "removed": 0,
        "already_present": 0,
        "skipped": 0,
        "errors": 0,
    }
    details: list[str] = []
    if not dest_tables.is_dir():
        return {"counts": counts, "details": details}

    for folder in sorted(dest_tables.iterdir(), key=lambda p: p.name.casefold()):
        if not folder.is_dir():
            continue
        if wanted and folder.name.casefold() not in wanted:
            continue
        sidecars = sorted(
            (p for p in folder.iterdir() if p.is_file() and p.name.casefold().endswith(B2S_OVERLAY_SIDECAR_SUFFIX)),
            key=lambda p: p.name.casefold(),
        )
        for sidecar in sidecars:
            stem = sidecar.name[: -len(B2S_OVERLAY_SIDECAR_SUFFIX)]
            b2s_path = _find_child_ci(folder, f"{stem}.directb2s", want_dir=False)
            if b2s_path is None:
                counts["skipped"] += 1
                details.append(f"[SKIP] {stem}: no {stem}.directb2s found")
                continue
            try:
                meta = json.loads(read_text(sidecar))
            except (OSError, ValueError) as exc:
                counts["errors"] += 1
                details.append(f"[ERR] {stem}: invalid sidecar {sidecar.name} ({exc})")
                continue

            if action == "reapply":
                if _directb2s_tail_has_overlay(b2s_path):
                    counts["already_present"] += 1
                    details.append(f"[OK] {stem}: {b2s_path.name} already has a ScoreView <DMD> overlay")
                    continue
                canvas_raw = meta.get("canvas")
                cutout_raw = meta.get("cutout")
                if not (isinstance(canvas_raw, list) and len(canvas_raw) == 2 and isinstance(cutout_raw, list) and len(cutout_raw) == 4):
                    counts["errors"] += 1
                    details.append(f"[ERR] {stem}: sidecar missing canvas/cutout coordinates")
                    continue
                img_size = directb2s_dmd_image_size(b2s_path)
                if img_size is None or img_size[0] < 400 or img_size[1] < 200 or (img_size[0] / img_size[1]) > 3.0:
                    counts["skipped"] += 1
                    details.append(f"[SKIP] {stem}: {b2s_path.name} does not have a full-frame <DMDImage>")
                    continue
                new_xml, (bx, by, bw, bh), dots = render_b2s_dmd_overlay_xml(
                    (int(canvas_raw[0]), int(canvas_raw[1])),
                    (int(cutout_raw[0]), int(cutout_raw[1]), int(cutout_raw[2]), int(cutout_raw[3])),
                    img_size,
                )
                if not dry_run:
                    try:
                        patch_directb2s_scoreview_overlay(b2s_path, new_xml)
                        new_sidecar = render_b2s_overlay_sidecar_json(
                            (int(canvas_raw[0]), int(canvas_raw[1])),
                            (int(cutout_raw[0]), int(cutout_raw[1]), int(cutout_raw[2]), int(cutout_raw[3])),
                            img_size,
                            dots,
                            new_xml,
                        )
                        _atomic_write_bytes(sidecar, new_sidecar)
                    except (OSError, ValueError) as exc:
                        counts["errors"] += 1
                        details.append(f"[ERR] {stem}: failed to patch {b2s_path.name} ({exc})")
                        continue
                counts["applied"] += 1
                prefix = "would embed" if dry_run else "embedded"
                details.append(
                    f"[APPLY] {stem}: {prefix} <DMD Target=\"ScoreView\"> ({bx},{by} {bw}x{bh}) into {b2s_path.name} ({img_size[0]}x{img_size[1]})"
                )
            else:
                ov_xml_str = str(meta.get("overlay_xml") or "")
                if not ov_xml_str:
                    counts["skipped"] += 1
                    details.append(f"[SKIP] {stem}: sidecar missing overlay_xml")
                    continue
                ov_bytes = ov_xml_str.encode("utf-8")
                has_exact = _directb2s_tail_has_overlay(b2s_path, expected_snippet=ov_bytes)
                if not has_exact:
                    counts["skipped"] += 1
                    details.append(
                        f"[SKIP] {stem}: {b2s_path.name} does not contain the recorded migrator overlay (left untouched)"
                    )
                    continue
                if not dry_run:
                    try:
                        stripped = strip_directb2s_scoreview_overlay(b2s_path, expected_xml=ov_bytes)
                        if stripped:
                            sidecar.unlink(missing_ok=True)
                    except OSError as exc:
                        counts["errors"] += 1
                        details.append(f"[ERR] {stem}: failed to strip overlay from {b2s_path.name} ({exc})")
                        continue
                counts["removed"] += 1
                prefix = "would remove" if dry_run else "removed"
                details.append(f"[REMOVE] {stem}: {prefix} embedded overlay from {b2s_path.name} and {sidecar.name}")
    return {"counts": counts, "details": details}


def find_ffmpeg(
    *,
    pup_root: Path | None = None,
    media_root: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
    script_dir: Path | None = None,
) -> str | None:
    """Locate ``ffmpeg`` (bundled ``tools/ffmpeg.exe``, PATH, or ``PinUPSystem/Recordings/ffmpeg.exe``)."""

    base_dir = script_dir or Path(__file__).resolve().parent
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    for local_dir in (base_dir / "tools", base_dir):
        try:
            if local_dir.is_dir():
                found = _find_child_ci(local_dir, exe_name, want_dir=False)
                if found is not None:
                    return str(found)
        except OSError:
            pass
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path
    if sys.platform != "win32":
        return None
    candidate_dirs: list[Path] = []
    if pup_root is not None:
        candidate_dirs.extend([pup_root.parent / "Recordings", pup_root.parent])
    if media_root is not None:
        candidate_dirs.extend([media_root.parent.parent / "Recordings", media_root.parent.parent])
    if scan_root is not None:
        candidate_dirs.extend([scan_root / "PinUPSystem" / "Recordings", scan_root / "PinUPSystem"])
    if vpx_root is not None:
        candidate_dirs.extend(
            [vpx_root.parent / "PinUPSystem" / "Recordings", vpx_root.parent.parent / "PinUPSystem" / "Recordings"]
        )
    candidate_dirs.extend([Path(r"C:\PinUPSystem\Recordings"), Path(r"C:\vPinball\PinUPSystem\Recordings")])
    seen: set[str] = set()
    for folder in candidate_dirs:
        key = str(folder).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            if not folder.is_dir():
                continue
        except OSError:
            continue
        found = _find_child_ci(folder, "ffmpeg.exe", want_dir=False)
        if found is not None:
            return str(found)
    return None


def extract_video_frame(ffmpeg_bin: str, video_path: Path, dest_png: Path) -> None:
    """Extract a single PNG frame from ``video_path`` into ``dest_png`` using ``ffmpeg``."""

    dest_png.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_png.with_name(f".{dest_png.name}.migrate_tmp.png")
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
        "timeout": 30,
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    last_err = ""
    try:
        for seek in ("2", "0"):
            tmp.unlink(missing_ok=True)
            cmd = [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                seek,
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                str(tmp),
            ]
            proc = subprocess.run(cmd, **kwargs)
            if proc.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                os.replace(tmp, dest_png)
                return
            last_err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise OSError(f"ffmpeg could not extract frame from {video_path.name}: {last_err or 'no frame produced'}")
    except subprocess.SubprocessError as exc:
        tmp.unlink(missing_ok=True)
        raise OSError(f"ffmpeg failed on {video_path.name}: {exc}") from exc
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def resolve_default_dmd_cutout(
    default_dmd_mon: DisplayMonitor | None,
    global_override: DmdDeviceOverride | None,
    pinup_dmd_rect: tuple[int, int, int, int] | None,
    dmd_origin: tuple[int, int] | None = None,
) -> tuple[int, int, int, int, int, int]:
    """Return ``(canvas_w, canvas_h, dmd_x, dmd_y, dmd_w, dmd_h)`` for FullDMD ``.nix`` layouts."""

    canvas_w = default_dmd_mon.width if (default_dmd_mon and default_dmd_mon.width > 0) else 1920
    canvas_h = default_dmd_mon.height if (default_dmd_mon and default_dmd_mon.height > 0) else 1080
    mon_x = default_dmd_mon.left if default_dmd_mon is not None else (dmd_origin[0] if dmd_origin else 0)
    mon_y = default_dmd_mon.top if default_dmd_mon is not None else (dmd_origin[1] if dmd_origin else 0)

    if (
        global_override is not None
        and global_override.left is not None
        and global_override.top is not None
        and global_override.width is not None
        and global_override.height is not None
        and global_override.width > 0
        and global_override.height > 0
    ):
        gx = global_override.left - mon_x
        gy = global_override.top - mon_y
        if 0 <= gx < canvas_w and 0 <= gy < canvas_h:
            gw = min(global_override.width, canvas_w - gx)
            gh = min(global_override.height, canvas_h - gy)
            if gw > 0 and gh > 0:
                return canvas_w, canvas_h, gx, gy, gw, gh

    if pinup_dmd_rect is not None:
        px, py, pw, ph = pinup_dmd_rect
        rx = px - mon_x
        ry = py - mon_y
        if 0 <= rx < canvas_w and 0 <= ry < canvas_h and (pw < canvas_w or ph < canvas_h):
            rw = min(pw, canvas_w - rx)
            rh = min(ph, canvas_h - ry)
            if rw > 0 and rh > 0:
                return canvas_w, canvas_h, rx, ry, rw, rh

    # Sensible default: centered 4:1 lower-half DMD strip on 16:9 FullDMD
    dw = max(64, int(round(canvas_w * 0.925)))
    dh = max(16, dw // 4)
    dx = max(0, (canvas_w - dw) // 2)
    dy = max(0, min(canvas_h - dh, int(round(canvas_h * 0.544))))
    return canvas_w, canvas_h, dx, dy, dw, dh


def _fit_aspect_rect(x: int, y: int, w: int, h: int, aspect_w: int, aspect_h: int) -> tuple[int, int, int, int]:
    """Fit an ``aspect_w : aspect_h`` rectangle centered inside ``(x, y, w, h)``."""

    if w <= 0 or h <= 0 or aspect_w <= 0 or aspect_h <= 0:
        return x, y, max(1, w), max(1, h)
    if w * aspect_h > h * aspect_w:
        fit_h = h
        fit_w = max(1, int(round(h * aspect_w / aspect_h)))
    else:
        fit_w = w
        fit_h = max(1, int(round(w * aspect_h / aspect_w)))
    fit_x = x + (w - fit_w) // 2
    fit_y = y + (h - fit_h) // 2
    return fit_x, fit_y, fit_w, fit_h


PUP_KEEP_DISPLAY_TO_MEDIA = {
    "5": "menu",      # PinUP Popper Apron / FullDMD screen (KeepDisplays=5)
    "9": "other2",
    "8": "other1",
    "1": "dmd",
    "0": "topper",
}


def keep_displays_media_folders(game_keep: str, emu_keep: str) -> list[str] | None:
    """Resolve which Popper ``POPMedia`` folder(s) hold the in-game 3rd-screen background.

    - Returns ``[]`` when Popper explicitly sets ``NONE`` (table hides the background).
    - Returns ordered folder keys (e.g. ``['menu']`` for ``KeepDisplays=5``) when configured.
    - Returns ``None`` when no ``KeepDisplays`` setting was available (fallback to FullDMD/Menu/DMD).
    """

    raw = (game_keep or "").strip() or (emu_keep or "").strip()
    if not raw:
        return None
    if raw.upper() == "NONE":
        return []
    folders: list[str] = []
    for token in re.split(r"[\s,;]+", raw):
        t = token.strip().upper()
        if not t or t in {"2", "3", "4", "6", "7", "10"}:
            continue
        if t == "NONE":
            return []
        folder = PUP_KEEP_DISPLAY_TO_MEDIA.get(t)
        if folder and folder not in folders:
            folders.append(folder)
    return folders


def render_nix_layout(
    canvas_w: int,
    canvas_h: int,
    bg_rel_path: str,
    dmd_rect: tuple[int, int, int, int],
    *,
    table_stem: str = "",
) -> str:
    """Generate a dual-mode VPX 10.9 Nixie ``.nix`` layout (16:9 static FullDMD + DMD-only fallback).

    - On a 16:9 Fullscreen ScoreView window (direct VPX launch), ``Nixie::Select()`` picks the
      ``canvas_w x canvas_h`` section and draws ``bg_rel_path`` behind the DMD cutout.
    - On a windowed 4:1/8:1/3:1 ScoreView cutout (PinUP Popper launch over an animated ``.mp4``),
      ``Nixie::Select()`` picks the matching DMD-only section so Popper's video stays visible.
    """

    dx, dy, dw, dh = dmd_rect
    bg_posix = bg_rel_path.replace("\\", "/")
    header = f"# Dual-mode FullDMD layout for {table_stem} (generated by vpx109-migrator)\n" if table_stem else "# Dual-mode FullDMD layout (generated by vpx109-migrator)\n"
    blocks: list[str] = [
        header
        + "# Direct launch (16:9 Fullscreen ScoreView) -> static background image + DMD cutout\n"
        + "# Popper launch (windowed 4:1 ScoreView)    -> DMD-only over Popper animated .mp4\n"
    ]
    for sw, sh in ((128, 32), (128, 16), (192, 64)):
        fx, fy, fw, fh = _fit_aspect_rect(dx, dy, dw, dh, sw, sh)
        blocks.append(
            f"- ScoreView\n"
            f"\tWidth: {canvas_w}\n"
            f"\tHeight: {canvas_h}\n"
            f"\tFit: Contain\n"
            f"\n"
            f"\tVisuals:\n"
            f"\t\t- Picture:\n"
            f"\t\t\tRect: [0, 0, {canvas_w}, {canvas_h}]\n"
            f"\t\t\tImage: {bg_posix}\n"
            f"\t\t- DMD:\n"
            f"\t\t\tRect: [{fx}, {fy}, {fw}, {fh}]\n"
            f"\t\t\tStyle: Neon Plasma\n"
            f"\t\t\tSize: [{sw}, {sh}]\n"
        )
        blocks.append(
            f"- ScoreView\n"
            f"\tWidth: {sw}\n"
            f"\tHeight: {sh}\n"
            f"\tFit: Contain\n"
            f"\n"
            f"\tVisuals:\n"
            f"\t\t- DMD:\n"
            f"\t\t\tRect: [0, 0, {sw}, {sh}]\n"
            f"\t\t\tStyle: Neon Plasma\n"
            f"\t\t\tSize: [{sw}, {sh}]\n"
        )
    return "\n".join(blocks)


def build_scoreview_override(
    override: DmdDeviceOverride,
    *,
    global_override: DmdDeviceOverride | None = None,
    monitors: Sequence[DisplayMonitor] = (),
    default_dmd_monitor: DisplayMonitor | None = None,
    dmd_origin: tuple[int, int] | None = None,
    display_ids_by_origin: dict[tuple[int, int], str] | None = None,
    b2s_has_dmd: bool = False,
) -> ScoreViewMigrationPlan:
    """Translate a legacy ``DmdDevice.ini`` entry into VPX 10.9 ``[ScoreView]`` table INI keys."""

    if override.enabled is False:
        if b2s_has_dmd:
            return ScoreViewMigrationPlan(
                status="migrated",
                settings={"Priority.B2S": "40"},
                description="Priority.B2S=40 (3-screen B2S DMD)",
            )
        return ScoreViewMigrationPlan(
            status="migrated",
            settings={"ScoreViewOutput": "0"},
            description="ScoreViewOutput=0 (disabled)",
        )

    has_pos = override.left is not None or override.top is not None
    has_size = override.width is not None or override.height is not None
    if not has_pos and not has_size:
        return ScoreViewMigrationPlan(status="unmigrated")

    eff_left = override.left if override.left is not None else (global_override.left if global_override else None)
    eff_top = override.top if override.top is not None else (global_override.top if global_override else None)
    eff_width = override.width if override.width is not None else (global_override.width if global_override else None)
    eff_height = override.height if override.height is not None else (global_override.height if global_override else None)

    if (
        global_override is not None
        and not override.has_other_keys
        and eff_left == global_override.left
        and eff_top == global_override.top
        and eff_width == global_override.width
        and eff_height == global_override.height
    ):
        return ScoreViewMigrationPlan(
            status="matches_global",
            description="matches global [virtualdmd]",
        )

    # Size-only override (e.g. half-height 128x16 DMD like Hook_500): inherits global position.
    if not has_pos and has_size:
        settings: dict[str, str] = {
            "ScoreViewOutput": "1",
            "ScoreViewFullScreen": "0",
        }
        if eff_width is not None and eff_width > 0:
            settings["ScoreViewWidth"] = str(eff_width)
        if eff_height is not None and eff_height > 0:
            settings["ScoreViewHeight"] = str(eff_height)
        return ScoreViewMigrationPlan(
            status="migrated",
            settings=settings,
            description=f"size {eff_width or '?'}x{eff_height or '?'}",
        )

    # Position override: needs monitor origin to convert virtual-desktop -> monitor-relative coords.
    if eff_left is None or eff_top is None:
        return ScoreViewMigrationPlan(status="unmigrated")

    id_map = display_ids_by_origin or {}
    if monitors:
        mon = _find_containing_monitor(monitors, eff_left, eff_top, eff_width, eff_height)
        if mon is None:
            return ScoreViewMigrationPlan(
                status="diff_display_unknown",
                note=f"pos={eff_left},{eff_top} did not match any connected monitor",
            )
        rel_x = max(0, eff_left - mon.left)
        rel_y = max(0, eff_top - mon.top)
        global_mon: DisplayMonitor | None = default_dmd_monitor
        if (
            global_mon is None
            and global_override is not None
            and global_override.left is not None
            and global_override.top is not None
        ):
            global_mon = _find_containing_monitor(
                monitors, global_override.left, global_override.top, global_override.width, global_override.height
            )
        settings = {
            "ScoreViewOutput": "1",
            "ScoreViewFullScreen": "0",
            "ScoreViewWndX": str(rel_x),
            "ScoreViewWndY": str(rel_y),
        }
        if eff_width is not None and eff_width > 0:
            settings["ScoreViewWidth"] = str(eff_width)
        if eff_height is not None and eff_height > 0:
            settings["ScoreViewHeight"] = str(eff_height)
        desc = f"X={rel_x}, Y={rel_y}, Size={eff_width or '?'}x{eff_height or '?'}"
        if global_mon is not None and (mon.left, mon.top) != (global_mon.left, global_mon.top):
            matched_id = id_map.get((mon.left, mon.top))
            if matched_id:
                settings["ScoreViewDisplay"] = matched_id
                return ScoreViewMigrationPlan(
                    status="migrated",
                    settings=settings,
                    description=f"{desc} on {matched_id}",
                )
            mon_label = f"{mon.role} monitor" if mon.role else "monitor"
            dmd_label = f"{global_mon.role} display" if global_mon.role else "global DMD display"
            return ScoreViewMigrationPlan(
                status="migrated_diff_display",
                settings=settings,
                description=desc,
                note=f"{mon_label} ({mon.left},{mon.top}) differs from {dmd_label} ({global_mon.left},{global_mon.top})",
            )
        return ScoreViewMigrationPlan(status="migrated", settings=settings, description=desc)

    # Non-Windows / offline mode: use explicit --dmd-origin or VPinballX.ini ScoreViewDisplay origin.
    if dmd_origin is not None:
        ox, oy = dmd_origin
        rel_x = eff_left - ox
        rel_y = eff_top - oy
        if rel_x >= 0 and rel_y >= 0:
            settings = {
                "ScoreViewOutput": "1",
                "ScoreViewFullScreen": "0",
                "ScoreViewWndX": str(rel_x),
                "ScoreViewWndY": str(rel_y),
            }
            if eff_width is not None and eff_width > 0:
                settings["ScoreViewWidth"] = str(eff_width)
            if eff_height is not None and eff_height > 0:
                settings["ScoreViewHeight"] = str(eff_height)
            desc = f"X={rel_x}, Y={rel_y}, Size={eff_width or '?'}x{eff_height or '?'}"
            return ScoreViewMigrationPlan(status="migrated", settings=settings, description=desc)
        # Coordinates are outside the primary DMD monitor origin — check other known VPX displays.
        best_alt: tuple[tuple[int, int], str] | None = None
        for orig, disp_id in id_map.items():
            if eff_left >= orig[0] and eff_top >= orig[1]:
                if best_alt is None or (eff_left - orig[0]) + (eff_top - orig[1]) < (
                    eff_left - best_alt[0][0]
                ) + (eff_top - best_alt[0][1]):
                    best_alt = (orig, disp_id)
        if best_alt is not None:
            alt_orig, alt_id = best_alt
            rel_x = eff_left - alt_orig[0]
            rel_y = eff_top - alt_orig[1]
            settings = {
                "ScoreViewOutput": "1",
                "ScoreViewFullScreen": "0",
                "ScoreViewDisplay": alt_id,
                "ScoreViewWndX": str(rel_x),
                "ScoreViewWndY": str(rel_y),
            }
            if eff_width is not None and eff_width > 0:
                settings["ScoreViewWidth"] = str(eff_width)
            if eff_height is not None and eff_height > 0:
                settings["ScoreViewHeight"] = str(eff_height)
            return ScoreViewMigrationPlan(
                status="migrated",
                settings=settings,
                description=f"X={rel_x}, Y={rel_y}, Size={eff_width or '?'}x{eff_height or '?'} on {alt_id}",
            )
        return ScoreViewMigrationPlan(
            status="diff_display_unknown",
            note=f"pos={eff_left},{eff_top} is outside DMD monitor origin ({ox},{oy}) — likely on a different display",
        )

    return ScoreViewMigrationPlan(
        status="needs_origin",
        note="monitor origin unknown on this OS; run on Windows cabinet or pass --dmd-origin X,Y",
    )


INI_DELETE_KEY = "__VPX_INI_DELETE__"


def merge_ini_section(
    existing_text: str | None,
    section: str,
    updates: dict[str, str],
    *,
    header_comment: str | None = None,
) -> str:
    """Merge ``updates`` into ``[section]`` while preserving existing comments, sections, and casing.

    Keys mapped to ``INI_DELETE_KEY`` are removed from ``[section]`` if present (and never added).
    """

    if not existing_text or not existing_text.strip():
        visible = [(k, v) for k, v in updates.items() if v != INI_DELETE_KEY]
        if not visible:
            return ""
        lines: list[str] = []
        if header_comment:
            lines.append(f"; {header_comment}")
        lines.append(f"[{section}]")
        for key, val in visible:
            lines.append(f"{key} = {val}")
        return "\n".join(lines) + "\n"

    eol = "\r\n" if "\r\n" in existing_text else "\n"
    raw_lines = existing_text.splitlines()
    sec_target = section.casefold()
    remaining = {k.casefold(): (k, v) for k, v in updates.items()}

    out: list[str] = []
    in_target = False
    found_section = False
    sec_header_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")

    for line in raw_lines:
        m = sec_header_re.match(line)
        if m:
            if in_target and remaining:
                for orig_k, orig_v in remaining.values():
                    if orig_v != INI_DELETE_KEY:
                        out.append(f"{orig_k} = {orig_v}")
                remaining.clear()
            in_target = m.group(1).strip().casefold() == sec_target
            if in_target:
                found_section = True
            out.append(line)
            continue
        if in_target and "=" in line and not line.lstrip().startswith((";", "#")):
            k_part = line.split("=", 1)[0].strip()
            k_cf = k_part.casefold()
            if k_cf in remaining:
                orig_k, orig_v = remaining.pop(k_cf)
                if orig_v != INI_DELETE_KEY:
                    out.append(f"{orig_k} = {orig_v}")
                continue
        out.append(line)

    if in_target and remaining:
        for orig_k, orig_v in remaining.values():
            if orig_v != INI_DELETE_KEY:
                out.append(f"{orig_k} = {orig_v}")
        remaining.clear()

    if not found_section:
        visible = [(k, v) for k, v in updates.items() if v != INI_DELETE_KEY]
        if visible:
            if out and out[-1].strip():
                out.append("")
            if header_comment:
                out.append(f"; {header_comment}")
            out.append(f"[{section}]")
            for orig_k, orig_v in visible:
                out.append(f"{orig_k} = {orig_v}")

    return eol.join(out) + eol


def ini_section_matches(path: Path, section: str, expected: dict[str, str]) -> bool:
    """Return True if ``path`` exists and ``[section]`` already matches all ``expected`` entries."""

    if not path.is_file() or not expected:
        return False
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(read_text(path))
    except (OSError, configparser.Error):
        return False
    sec_map = {s.strip().casefold(): s for s in parser.sections()}
    sec_name = sec_map.get(section.casefold())
    if sec_name is None:
        return False
    existing = {k.strip().casefold(): v.strip() for k, v in parser.items(sec_name)}
    for key, val in expected.items():
        if val == INI_DELETE_KEY:
            if existing.get(key.casefold(), ""):
                return False
        elif existing.get(key.casefold()) != val.strip():
            return False
    return True


def load_screenres_summary(tables_dir: Path) -> str | None:
    """Summarize playfield, backglass, and optional B2S DMD dimensions from legacy ``ScreenRes.txt``."""

    for candidate in (
        tables_dir / "ScreenRes.txt",
        tables_dir.parent / "B2SServer" / "ScreenRes.txt",
        tables_dir.parent / "ScreenRes.txt",
    ):
        if not candidate.is_file():
            continue
        vals: list[str] = []
        try:
            for raw in read_text(candidate).splitlines():
                stripped = raw.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                vals.append(stripped)
                if len(vals) >= 12:
                    break
        except OSError:
            continue
        if len(vals) >= 4 and all(v.lstrip("-").isdigit() for v in vals[:4]):
            pf = f"Playfield {vals[0]}x{vals[1]}"
            bg = f"Backglass {vals[2]}x{vals[3]}"
            if len(vals) >= 7 and vals[5].lstrip("-").isdigit() and vals[6].lstrip("-").isdigit():
                bg += f" at X={vals[5]}, Y={vals[6]}"
            parts = [pf, bg]
            if (
                len(vals) >= 9
                and vals[7].isdigit()
                and vals[8].isdigit()
                and int(vals[7]) > 0
                and int(vals[8]) > 0
            ):
                parts.append(f"DMD {vals[7]}x{vals[8]}")
            return ", ".join(parts)
    return None


@dataclass
class DofCheckResult:
    """Read-only diagnostic summary of a cabinet's DirectOutput (DOF) setup for VPX 10.9."""

    dof_root: Path
    display_root: str
    config_dir: Path | None
    has_directoutputconfig: bool
    global_config_path: Path | None
    ini_files_path: str | None
    cabinet_config_pattern: str | None
    ini_file_count: int
    issues: list[str] = field(default_factory=list)
    files_to_update: list[str] = field(default_factory=list)
    junction_cmd: str | None = None
    recommended_ini_path: str | None = None


def _find_child_ci(parent: Path, name: str, want_dir: bool | None = None) -> Path | None:
    """Find a direct child of ``parent`` matching ``name`` case-insensitively."""

    target = name.casefold()
    try:
        for entry in parent.iterdir():
            if entry.name.casefold() != target:
                continue
            if want_dir is True and not entry.is_dir():
                continue
            if want_dir is False and not entry.is_file():
                continue
            return entry
    except OSError:
        return None
    return None


def _looks_like_dof_root(path: Path) -> bool:
    """Return True if ``path`` looks like a DirectOutput installation folder."""

    if not path.is_dir():
        return False
    for marker, want_dir in (
        ("directoutputconfig", True),
        ("config", True),
        ("GlobalConfig_B2SServer.xml", False),
        ("DirectOutput.dll", False),
        ("GlobalConfigEditor.exe", False),
    ):
        if _find_child_ci(path, marker, want_dir=want_dir) is not None:
            return True
    return False


def _find_dof_root(vpx_root: Path, scan_root: Path | None = None) -> Path | None:
    """Locate a cabinet's ``DirectOutput`` folder near VPX or ``scan_root``."""

    parent_candidates: list[Path] = []
    for cand in (vpx_root.parent, vpx_root.parent.parent):
        if cand and cand not in parent_candidates:
            parent_candidates.append(cand)
    if scan_root is not None:
        for cand in (scan_root, scan_root / "vPinball"):
            if cand not in parent_candidates:
                parent_candidates.append(cand)
    if sys.platform == "win32":
        if vpx_root.drive:
            drv_root = Path(f"{vpx_root.drive}\\")
            if drv_root not in parent_candidates:
                parent_candidates.append(drv_root)
        for win_parent in (Path("C:\\"), Path("C:\\vPinball")):
            if win_parent not in parent_candidates:
                parent_candidates.append(win_parent)

    seen: set[str] = set()
    for parent in parent_candidates:
        try:
            if not parent.is_dir():
                continue
        except OSError:
            continue
        dof_dir = _find_child_ci(parent, "DirectOutput", want_dir=True)
        if dof_dir is None:
            continue
        key = str(dof_dir).casefold()
        if key in seen:
            continue
        seen.add(key)
        if _looks_like_dof_root(dof_dir):
            return dof_dir
    return None


def _dof_path_exists(
    raw_value: str,
    dof_root: Path,
    global_config_dir: Path | None,
    *,
    want_dir: bool,
) -> bool:
    """Check whether a Windows/DOF path or pattern resolves on disk or relative to ``dof_root``."""

    expanded = raw_value.strip()
    if not expanded:
        return False
    if global_config_dir is not None:
        expanded = re.sub(
            r"\{GlobalConfigDir(?:ectory)?\}",
            lambda _m: str(global_config_dir),
            expanded,
            flags=re.IGNORECASE,
        )
    expanded = re.sub(
        r"\{(?:DllDir(?:ectory)?|AssemblyDir(?:ectory)?|InstallDir|BinDir)\}",
        lambda _m: str(dof_root),
        expanded,
        flags=re.IGNORECASE,
    )
    if "{" in expanded and "}" in expanded:
        return True  # Dynamic placeholder (e.g. {TableName}/{RomName}) — cannot verify statically.

    direct = Path(expanded)
    if (direct.is_dir() if want_dir else direct.is_file()):
        return True
    if global_config_dir is not None and not direct.is_absolute():
        rel_gc = global_config_dir / expanded.replace("\\", os.sep)
        if (rel_gc.is_dir() if want_dir else rel_gc.is_file()):
            return True

    # Support dry-runs on macOS/Linux against a Windows backup drive by remapping
    # paths containing "DirectOutput\" under ``dof_root`` case-insensitively.
    norm = expanded.replace("\\", "/")
    m = re.search(r"(?:^|/)directoutput(?:/(.*))?$", norm, flags=re.IGNORECASE)
    if m:
        tail = (m.group(1) or "").strip("/")
        cur = dof_root
        if not tail:
            return cur.is_dir() if want_dir else False
        parts = [p for p in tail.split("/") if p and p != "."]
        for idx, part in enumerate(parts):
            is_last = idx == len(parts) - 1
            child = _find_child_ci(cur, part, want_dir=(want_dir if is_last else True))
            if child is None:
                return False
            cur = child
        return cur.is_dir() if want_dir else cur.is_file()
    return False


def _infer_dof_display_root(
    dof_root: Path,
    cabinet_pattern: str | None,
    doflinx_path: Path | None,
) -> str:
    """Return Windows cabinet path (e.g. ``C:\\DirectOutput``) when inspecting a backup on non-Windows."""

    if sys.platform == "win32":
        return str(dof_root)
    samples: list[str] = []
    if cabinet_pattern:
        samples.append(cabinet_pattern)
    if doflinx_path is not None and doflinx_path.is_file():
        try:
            for line in read_text(doflinx_path).splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    samples.append(stripped.split("=", 1)[1].strip())
        except OSError:
            pass
    for sample in samples:
        m = re.match(r"^([A-Za-z]:\\(?:[^\\]+\\)*DirectOutput)(?:\\|$)", sample, flags=re.IGNORECASE)
        if m:
            # Normalize drive letter uppercase for readability.
            prefix = m.group(1)
            return prefix[0].upper() + prefix[1:]
    return str(dof_root)


def inspect_dof_config(vpx_root: Path, scan_root: Path | None = None) -> DofCheckResult | None:
    """Inspect a cabinet's ``DirectOutput`` folder for VPX 10.9 ``libdof`` compatibility issues."""

    dof_root = _find_dof_root(vpx_root, scan_root=scan_root)
    if dof_root is None:
        return None

    directoutputconfig_dir = _find_child_ci(dof_root, "directoutputconfig", want_dir=True)
    legacy_config_dir = _find_child_ci(dof_root, "config", want_dir=True)
    has_directoutputconfig = directoutputconfig_dir is not None

    # Locate GlobalConfig_B2SServer.xml (case-insensitive) across expected and custom subfolders.
    global_config_path: Path | None = None
    search_dirs: list[Path] = []
    for cand in (directoutputconfig_dir, legacy_config_dir, dof_root):
        if cand is not None and cand not in search_dirs:
            search_dirs.append(cand)
    try:
        for entry in sorted(dof_root.iterdir(), key=lambda p: p.name.casefold()):
            if entry.is_dir() and entry not in search_dirs:
                search_dirs.append(entry)
    except OSError:
        pass
    for folder in search_dirs:
        found_xml = _find_child_ci(folder, "GlobalConfig_B2SServer.xml", want_dir=False)
        if found_xml is not None:
            global_config_path = found_xml
            break

    # Choose the active config directory.
    config_dir: Path | None = None
    if directoutputconfig_dir is not None:
        config_dir = directoutputconfig_dir
    elif global_config_path is not None and global_config_path.parent != dof_root:
        config_dir = global_config_path.parent
    elif legacy_config_dir is not None:
        config_dir = legacy_config_dir
    else:
        for folder in search_dirs:
            if folder == dof_root:
                continue
            try:
                if any(
                    f.is_file()
                    and f.suffix.casefold() == ".ini"
                    and (
                        f.name.casefold().startswith("directoutputconfig")
                        or f.name.casefold().startswith("ledcontrol")
                    )
                    for f in folder.iterdir()
                ):
                    config_dir = folder
                    break
            except OSError:
                continue

    ini_dir = config_dir or dof_root
    ini_file_count = 0
    try:
        ini_file_count = sum(
            1
            for f in ini_dir.iterdir()
            if f.is_file()
            and f.suffix.casefold() == ".ini"
            and (
                f.name.casefold().startswith("directoutputconfig")
                or f.name.casefold().startswith("ledcontrol")
            )
        )
    except OSError:
        ini_file_count = 0

    ini_files_path: str | None = None
    cabinet_pattern: str | None = None
    xml_parse_error: str | None = None
    if global_config_path is not None:
        try:
            tree = ET.parse(global_config_path)
            root = tree.getroot()
            for child in root:
                tag = child.tag.split("}", 1)[-1].casefold()
                text = (child.text or "").strip()
                if tag == "inifilespath":
                    ini_files_path = text
                elif tag == "cabinetconfigfilepattern":
                    cabinet_pattern = text
        except (ET.ParseError, OSError) as exc:
            xml_parse_error = str(exc)

    doflinx_path = _find_child_ci(dof_root, "DOFLinx.ini", want_dir=False)
    display_root = _infer_dof_display_root(dof_root, cabinet_pattern, doflinx_path)
    sep = "\\" if (sys.platform == "win32" or "\\" in display_root) else os.sep
    display_config_dir = (
        f"{display_root}{sep}{config_dir.name}" if config_dir is not None else f"{display_root}{sep}directoutputconfig"
    )
    display_target_dir = f"{display_root}{sep}directoutputconfig"

    issues: list[str] = []
    files_to_update: list[str] = []
    junction_cmd: str | None = None
    recommended_ini_path: str | None = None

    if not has_directoutputconfig:
        if config_dir is not None:
            old_name = config_dir.name
            junction_cmd = f'mklink /J "{display_target_dir}" "{display_config_dir}"'
            # Identify every local file referencing the old folder name if the user renames it.
            if global_config_path is not None:
                xml_tags = ["<IniFilesPath>"]
                if cabinet_pattern and re.search(
                    rf"[\\/]{re.escape(old_name)}(?:[\\/]|$)", cabinet_pattern, flags=re.IGNORECASE
                ):
                    xml_tags.append("<CabinetConfigFilePattern>")
                files_to_update.append(f"{global_config_path.name} ({' & '.join(xml_tags)})")
            else:
                files_to_update.append("GlobalConfig_B2SServer.xml (<IniFilesPath> & <CabinetConfigFilePattern>)")

            # Check other GlobalConfig_*.xml files in config_dir.
            try:
                for other_xml in sorted(config_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if not other_xml.is_file() or other_xml == global_config_path:
                        continue
                    low_name = other_xml.name.casefold()
                    if low_name.startswith("globalconfig_") and low_name.endswith(".xml"):
                        try:
                            body = read_text(other_xml)
                        except OSError:
                            continue
                        if re.search(rf"[\\/]{re.escape(old_name)}(?:[\\/]|<)", body, flags=re.IGNORECASE):
                            files_to_update.append(other_xml.name)
            except OSError:
                pass

            # Check DOFLinx.ini for DIRECTOUTPUTCONFIG / DIRECTOUTPUTGLOBAL pointing at old folder.
            if doflinx_path is not None:
                doflinx_keys: list[str] = []
                try:
                    for raw_line in read_text(doflinx_path).splitlines():
                        line = raw_line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        key, val = line.split("=", 1)
                        if re.search(rf"[\\/]{re.escape(old_name)}(?:[\\/]|$)", val.strip(), flags=re.IGNORECASE):
                            doflinx_keys.append(key.strip())
                except OSError:
                    pass
                if doflinx_keys:
                    files_to_update.append(f"DOFLinx.ini ({', '.join(doflinx_keys[:4])})")

            # Check DirectOutputTesterSettings.xml if it references the old folder.
            tester_xml = _find_child_ci(config_dir, "DirectOutputTesterSettings.xml", want_dir=False)
            if tester_xml is not None:
                try:
                    body = read_text(tester_xml)
                    if re.search(rf"[\\/]{re.escape(old_name)}(?:[\\/]|<)", body, flags=re.IGNORECASE):
                        files_to_update.append(tester_xml.name)
                except OSError:
                    pass

            issues.append(
                f"Config folder is named '{old_name}' instead of 'directoutputconfig' "
                f"(current VPX 10.9 builds look for '{display_target_dir}{sep}GlobalConfig_B2SServer.xml' "
                "under DOF Folder / DOFPath; newer libdof PR #113 adds a 'Config' fallback)."
            )
        else:
            issues.append(
                f"No 'directoutputconfig' folder found under '{display_root}'."
            )

    if global_config_path is None:
        issues.append(
            f"GlobalConfig_B2SServer.xml was not found under '{display_root}' "
            "(create or save it with GlobalConfigEditor.exe inside 'directoutputconfig')."
        )
    elif xml_parse_error is not None:
        issues.append(
            f"Could not parse {global_config_path.name} as XML ({xml_parse_error})."
        )
    else:
        recommended_ini_path = display_config_dir
        if not ini_files_path:
            issues.append(
                f"{global_config_path.name} has an empty/unset <IniFilesPath /> — set "
                f"<IniFilesPath>{display_config_dir}</IniFilesPath> (via GlobalConfigEditor.exe -> Ini Files "
                "or editing the XML) so VPX 10.9's DOF plugin reliably loads your directoutputconfig*.ini files."
            )
        elif not _dof_path_exists(ini_files_path, dof_root, global_config_path.parent, want_dir=True):
            issues.append(
                f"{global_config_path.name} <IniFilesPath> points to '{ini_files_path}', which was not found "
                f"— update it to '{display_config_dir}'."
            )

        if cabinet_pattern and not _dof_path_exists(
            cabinet_pattern, dof_root, global_config_path.parent, want_dir=False
        ):
            issues.append(
                f"{global_config_path.name} <CabinetConfigFilePattern> points to '{cabinet_pattern}', "
                "which was not found — update it to match your Cabinet.xml path."
            )

    return DofCheckResult(
        dof_root=dof_root,
        display_root=display_root,
        config_dir=config_dir,
        has_directoutputconfig=has_directoutputconfig,
        global_config_path=global_config_path,
        ini_files_path=ini_files_path,
        cabinet_config_pattern=cabinet_pattern,
        ini_file_count=ini_file_count,
        issues=issues,
        files_to_update=files_to_update,
        junction_cmd=junction_cmd,
        recommended_ini_path=recommended_ini_path,
    )


def format_dof_checklist_html(dof_check: DofCheckResult | None) -> str:
    """Format the Post-Migration Checklist DOF step as HTML (shared by HTML report and Web UI)."""

    esc = html.escape
    if dof_check is None:
        return (
            "Keep DirectOutput (DOF), <code>Cabinet.xml</code>, and <code>directoutputconfig*.ini</code> "
            "global (usually <code>C:\\DirectOutput</code>), set VPX 10.9's <strong>DOF Folder (DOFPath)</strong> "
            "to that root, and ensure it has a <code>directoutputconfig</code> folder (or a junction to "
            "<code>Config</code>) plus an explicit <code>&lt;IniFilesPath&gt;</code> in "
            "<code>GlobalConfig_B2SServer.xml</code>."
        )

    if not dof_check.issues:
        xml_name = dof_check.global_config_path.name if dof_check.global_config_path else "GlobalConfig_B2SServer.xml"
        return (
            f"Keep DirectOutput (DOF) global and set VPX 10.9's <strong>DOF Folder (DOFPath)</strong> to "
            f"<code>{esc(dof_check.display_root)}</code>. "
            f"<em>(Detected <code>directoutputconfig</code>, <code>{esc(xml_name)}</code>, and "
            f"{dof_check.ini_file_count} DOF .ini file(s) &mdash; looks ready.)</em>"
        )

    bullets = "".join(f"<li>{esc(issue)}</li>" for issue in dof_check.issues)
    fix_bits: list[str] = []
    if dof_check.junction_cmd:
        files_str = (
            ", ".join(f"<code>{esc(f)}</code>" for f in dof_check.files_to_update)
            if dof_check.files_to_update
            else "<code>GlobalConfig_B2SServer.xml</code>"
        )
        old_name = dof_check.config_dir.name if dof_check.config_dir else "Config"
        fix_bits.append(
            f"<strong>Option A (non-breaking &mdash; keeps 10.8 &amp; DOFLinx working):</strong> "
            f"create a Windows junction: <code>{esc(dof_check.junction_cmd)}</code>"
        )
        fix_bits.append(
            f"<strong>Option B (if you rename <code>{esc(old_name)}</code> &rarr; "
            f"<code>directoutputconfig</code>):</strong> update paths in {files_str} "
            "(plus your DOF Config Tool download folder and any 10.8 B2S/DOF shortcuts)."
        )
    fix_html = "".join(f"<li>{bit}</li>" for bit in fix_bits)
    return (
        f"<strong>DirectOutput (DOF) pre-flight check</strong> "
        f"<span class='badge b-shared'>DOF action needed</span> &mdash; set VPX 10.9's "
        f"<strong>DOF Folder (DOFPath)</strong> to <code>{esc(dof_check.display_root)}</code> and fix:"
        f"<ul style='margin:6px 0 4px 18px;padding:0'>{bullets}{fix_html}</ul>"
    )


def format_dof_checklist_cli(dof_check: DofCheckResult | None) -> str:
    """Format the Post-Migration Checklist DOF step for CLI output."""

    if dof_check is None:
        return (
            "DirectOutput (DOF), Cabinet.xml, and directoutputconfig*.ini stay global.\n"
            "     Set VPX 10.9's DOF Folder (DOFPath) to your DirectOutput root (e.g.\n"
            "     C:\\DirectOutput), ensure a 'directoutputconfig' folder (or junction to\n"
            "     'Config') exists, and set <IniFilesPath> in GlobalConfig_B2SServer.xml."
        )
    if not dof_check.issues:
        xml_name = dof_check.global_config_path.name if dof_check.global_config_path else "GlobalConfig_B2SServer.xml"
        return (
            f"DirectOutput (DOF) stays global — set VPX 10.9 DOF Folder (DOFPath) to\n"
            f"     {dof_check.display_root} (detected directoutputconfig + {xml_name} +\n"
            f"     {dof_check.ini_file_count} .ini file(s))."
        )
    lines = [
        f"DirectOutput (DOF) stays global — set VPX 10.9 DOF Folder (DOFPath) to {dof_check.display_root}.",
        "     [DOF ACTION NEEDED]",
    ]
    for issue in dof_check.issues:
        lines.append(f"     - {issue}")
    if dof_check.junction_cmd:
        lines.append(f"     - Non-breaking fix (keeps 10.8 & DOFLinx working): {dof_check.junction_cmd}")
        if dof_check.files_to_update:
            old_name = dof_check.config_dir.name if dof_check.config_dir else "Config"
            lines.append(
                f"     - Or if renaming '{old_name}' -> 'directoutputconfig', update: "
                + ", ".join(dof_check.files_to_update)
            )
    return "\n".join(lines)


@dataclass
class Vpx109IniFix:
    """One checkable / auto-fixable setting group in VPX 10.9's global ``VPinballX.ini``."""

    id: str
    title: str
    tier: int  # 1 = recommended (checked by default), 2 = optional (unchecked by default)
    section: str
    updates: dict[str, str]
    current: dict[str, str]
    reason: str
    needs_fix: bool = True


@dataclass
class Vpx109IniCheckResult:
    """Inspection result for VPX 10.9's global ``VPinballX.ini``."""

    ini_path: Path | None
    exists: bool
    fixes: list[Vpx109IniFix] = field(default_factory=list)
    error: str = ""
    off_cabinet: bool = False

    @property
    def pending_tier1_count(self) -> int:
        return sum(1 for fx in self.fixes if fx.tier == 1 and fx.needs_fix)

    @property
    def pending_total_count(self) -> int:
        return sum(1 for fx in self.fixes if fx.needs_fix)


def _is_backup_source(vpx_root: Path | None = None, scan_root: Path | None = None) -> bool:
    """Return True when scanning off-cabinet (non-Windows, explicit scan_root, or removable/backup drive)."""

    if sys.platform != "win32":
        return True
    if scan_root is not None:
        return True
    if vpx_root is not None:
        if any("backup" in part.casefold() for part in vpx_root.parts):
            return True
        drive = vpx_root.drive
        if drive:
            try:
                import ctypes

                drive_type = ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\")  # type: ignore[attr-defined]
                if drive_type == 2:  # DRIVE_REMOVABLE
                    return True
            except Exception:
                pass
    return False


def find_vpx109_ini(
    explicit: Path | None = None,
    dest_tables: Path | None = None,
) -> Path | None:
    """Locate VPX 10.9's global ``VPinballX.ini`` (explicit path, ``%APPDATA%\\VPinballX\\10.9``, or dest parent)."""

    if explicit is not None:
        return explicit
    appdata = os.environ.get("APPDATA")
    if appdata:
        cand = Path(appdata) / "VPinballX" / "10.9" / "VPinballX.ini"
        if cand.is_file():
            return cand
    if dest_tables is not None:
        cand = dest_tables.parent / "VPinballX.ini"
        if cand.is_file():
            return cand
    return None


def read_ini_values(path: Path) -> dict[str, dict[str, str]]:
    """Read an INI file into ``{section_lower: {key_lower: raw_value}}`` without configparser quirks."""

    sections: dict[str, dict[str, str]] = {}
    cur = ""
    for raw in read_text(path).splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1].strip().casefold()
            sections.setdefault(cur, {})
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            sections.setdefault(cur, {})[k.strip().casefold()] = v.strip()
    return sections


def _norm_win_path_key(raw: str) -> str:
    return raw.strip().strip('"').rstrip("\\/").replace("/", "\\").casefold()


def inspect_vpx109_ini(
    ini_path: Path | None,
    *,
    dest_tables: Path | None = None,
    dof_check: DofCheckResult | None = None,
    default_dmd_monitor: DisplayMonitor | None = None,
    display_ids_by_origin: dict[tuple[int, int], str] | None = None,
    off_cabinet: bool = False,
) -> Vpx109IniCheckResult:
    """Inspect VPX 10.9's global ``VPinballX.ini`` for common cabinet misconfigurations."""

    if ini_path is None:
        return Vpx109IniCheckResult(ini_path=None, exists=False, off_cabinet=off_cabinet)
    if not ini_path.is_file():
        return Vpx109IniCheckResult(ini_path=ini_path, exists=False, off_cabinet=off_cabinet)
    try:
        ini = read_ini_values(ini_path)
    except OSError as exc:
        return Vpx109IniCheckResult(
            ini_path=ini_path, exists=True, error=str(exc), off_cabinet=off_cabinet
        )

    def _get(sec: str, key: str) -> str:
        return ini.get(sec.casefold(), {}).get(key.casefold(), "")

    def _make_fix(
        fix_id: str,
        title: str,
        tier: int,
        section: str,
        updates: dict[str, str],
        reason: str,
        *,
        needs_fix_override: bool | None = None,
    ) -> Vpx109IniFix:
        current = {k: (_get(section, k) or "(unset)") for k in updates}
        if needs_fix_override is not None:
            needs = needs_fix_override
        else:
            needs = any(_get(section, k).casefold() != v.casefold() for k, v in updates.items())
        return Vpx109IniFix(
            id=fix_id,
            title=title,
            tier=tier,
            section=section,
            updates=updates,
            current=current,
            reason=reason,
            needs_fix=needs,
        )

    fixes: list[Vpx109IniFix] = []

    # Tier 1: [ScoreView] Renderer priorities
    fixes.append(
        _make_fix(
            "scoreview_priorities",
            "ScoreView Renderer Priorities (Nixie=30, B2S=20, PUP=10, Frontend=0)",
            1,
            "ScoreView",
            {
                "Priority.Nixie": "30",
                "Priority.B2S": "20",
                "Priority.PUP": "10",
                "Priority.VPX.Frontend": "0",
            },
            "Keeps PinMAME/FlexDMD DMDs visible on 2-screen and frame-only 3-screen B2S tables; "
            "self-contained 3-screen B2S tables (like Taxi/Diner) override with per-table Priority.B2S = 40.",
        )
    )

    # Tier 1: [Backglass] Renderer priorities
    fixes.append(
        _make_fix(
            "backglass_priorities",
            "Backglass Renderer Priorities (PUP=30, B2S=20, Nixie=10, Frontend=0)",
            1,
            "Backglass",
            {
                "Priority.PUP": "30",
                "Priority.B2S": "20",
                "Priority.Nixie": "10",
                "Priority.VPX.Frontend": "0",
            },
            "Prevents the Mini Frontend's static (Backglass) image from covering live animated "
            ".directb2s or PUP backglasses after an in-place table launch (when PUP has no "
            "backglass screen it falls through to B2S).",
        )
    )

    # Tier 1: [Topper] Renderer priorities
    fixes.append(
        _make_fix(
            "topper_priorities",
            "Topper Renderer Priorities (PUP=20, Nixie=10, Frontend=0)",
            1,
            "Topper",
            {
                "Priority.PUP": "20",
                "Priority.Nixie": "10",
                "Priority.VPX.Frontend": "0",
            },
            "Prevents the Mini Frontend's static (Topper) image from covering live PUP or Nixie "
            "toppers during gameplay (B2S does not register a Topper renderer).",
        )
    )

    # Tier 1: [ScoreView] Windowed Floating mode
    fixes.append(
        _make_fix(
            "scoreview_windowed",
            "ScoreView Windowed Floating Mode (ScoreViewOutput=1, ScoreViewFullScreen=0)",
            1,
            "ScoreView",
            {
                "ScoreViewOutput": "1",
                "ScoreViewFullScreen": "0",
            },
            "Windowed floating mode lets ScoreView coexist cleanly with PinUP Popper overlays "
            "and dual-mode .nix layouts (Borderless Fullscreen blocks overlays and steals focus).",
        )
    )

    # Tier 1: [Plugin.AlphaDMD] Enable = 1 (Freezy-equivalent alphanumeric -> DMD conversion)
    fixes.append(
        _make_fix(
            "alphadmd_enable",
            "Enable AlphaDMD Plugin ([Plugin.AlphaDMD] Enable = 1)",
            1,
            "Plugin.AlphaDMD",
            {"Enable": "1"},
            "Converts alphanumeric segment displays into virtual DMDs (like Freezy in 10.8) so "
            "displays.pup, .nix, and B2S overlays render them. Idle on standard DMD tables; "
            "self-contained 3-screen B2S tables remain on Priority.B2S=40.",
        )
    )

    # Tier 1: [Plugin.DOF] DOFPath (when DirectOutput was detected)
    if dof_check is not None and dof_check.display_root:
        cur_dof = _get("Plugin.DOF", "DOFPath")
        cur_dof_ok = bool(cur_dof) and (
            _norm_win_path_key(cur_dof) == _norm_win_path_key(dof_check.display_root)
            or Path(cur_dof).is_dir()
        )
        fixes.append(
            _make_fix(
                "dof_path",
                f"DirectOutput Folder ([Plugin.DOF] DOFPath = {dof_check.display_root})",
                1,
                "Plugin.DOF",
                {"DOFPath": dof_check.display_root},
                "Points VPX 10.9's built-in DOF plugin at your global DirectOutput folder.",
                needs_fix_override=not cur_dof_ok,
            )
        )

    # Tier 1: [Frontend] TableFolders (ensure migrated 10.9 Tables folder is included)
    if dest_tables is not None:
        dest_str = str(dest_tables)
        cur_folders = _get("Frontend", "TableFolders")
        existing_parts = [p.strip() for p in cur_folders.split(";") if p.strip()]
        dest_norm = _norm_win_path_key(dest_str)
        already_listed = any(_norm_win_path_key(p) == dest_norm for p in existing_parts)
        new_folders = cur_folders if already_listed else (
            f"{cur_folders};{dest_str}" if existing_parts else dest_str
        )
        fixes.append(
            _make_fix(
                "frontend_tables",
                "VPX 10.9 Frontend Table Folder ([Frontend] TableFolders)",
                1,
                "Frontend",
                {"TableFolders": new_folders},
                "Lets VPX 10.9's built-in Mini Frontend discover your migrated 10.9 tables.",
                needs_fix_override=not already_listed,
            )
        )

    # Tier 2: [ScoreView] initial FullDMD monitor & full-monitor Windowed geometry (ONLY if unset/disabled)
    cur_sv_disp = _get("ScoreView", "ScoreViewDisplay")
    cur_sv_out = _get("ScoreView", "ScoreViewOutput")
    if default_dmd_monitor is not None and (not cur_sv_disp or cur_sv_out in {"", "0"}):
        geom_updates: dict[str, str] = {
            "ScoreViewWndX": "0",
            "ScoreViewWndY": "0",
            "ScoreViewWidth": str(default_dmd_monitor.width),
            "ScoreViewHeight": str(default_dmd_monitor.height),
        }
        disp_id = (display_ids_by_origin or {}).get(
            (default_dmd_monitor.left, default_dmd_monitor.top)
        )
        if disp_id:
            geom_updates["ScoreViewDisplay"] = disp_id
        fixes.append(
            _make_fix(
                "scoreview_geometry",
                f"Initial FullDMD Windowed Geometry (0,0 {default_dmd_monitor.width}x{default_dmd_monitor.height})",
                2,
                "ScoreView",
                geom_updates,
                "Optional: initializes ScoreView to fill your DMD display in Windowed mode "
                "(fixes oversized top-left DMD on fresh 10.9 installs).",
            )
        )

    # Tier 2: [Input] RawKeyboard = 0 (optional for older PinUpMenu.exe builds)
    fixes.append(
        _make_fix(
            "raw_keyboard",
            "Disable Raw Keyboard Input ([Input] RawKeyboard = 0)",
            2,
            "Input",
            {"RawKeyboard": "0"},
            "Optional: only enable if an older PinUpMenu.exe fails to send exit/pause keys to VPX 10.9.",
        )
    )

    return Vpx109IniCheckResult(
        ini_path=ini_path, exists=True, fixes=fixes, off_cabinet=off_cabinet
    )


def apply_vpx109_ini_fixes(
    ini_path: Path,
    selected_fixes: Sequence[Vpx109IniFix],
) -> tuple[Path, int]:
    """Back up ``VPinballX.ini`` with a timestamp and merge selected fixes in place.

    Returns ``(backup_path, keys_updated)``.
    """

    if not ini_path.is_file():
        raise FileNotFoundError(f"VPinballX.ini not found: {ini_path}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = ini_path.with_name(f"{ini_path.name}.bak-{stamp}")
    counter = 1
    while backup_path.exists():
        backup_path = ini_path.with_name(f"{ini_path.name}.bak-{stamp}-{counter}")
        counter += 1
    shutil.copy2(ini_path, backup_path)

    text: str | None = read_text(ini_path)
    by_section: dict[str, dict[str, str]] = {}
    keys_updated = 0
    for fx in selected_fixes:
        sec_map = by_section.setdefault(fx.section, {})
        for k, v in fx.updates.items():
            sec_map[k] = v
            keys_updated += 1
    for sec, updates in by_section.items():
        text = merge_ini_section(text, sec, updates)
    _atomic_write_bytes(ini_path, (text or "").encode("utf-8"))
    return backup_path, keys_updated


def vpx109_ini_check_to_dict(check: Vpx109IniCheckResult | None) -> dict[str, Any] | None:
    """Serialize ``Vpx109IniCheckResult`` for the Web UI JSON payload."""

    if check is None:
        return None
    return {
        "ini_path": str(check.ini_path) if check.ini_path is not None else "",
        "exists": check.exists,
        "error": check.error,
        "off_cabinet": bool(check.off_cabinet),
        "pending_tier1": check.pending_tier1_count,
        "pending_total": check.pending_total_count,
        "fixes": [
            {
                "id": fx.id,
                "title": fx.title,
                "tier": fx.tier,
                "section": fx.section,
                "updates": dict(fx.updates),
                "current": dict(fx.current),
                "reason": fx.reason,
                "needs_fix": fx.needs_fix,
            }
            for fx in check.fixes
        ],
    }


def format_vpx109_ini_checklist_html(check: Vpx109IniCheckResult | None) -> str | None:
    """Format a read-only ``VPinballX.ini`` health summary item for the HTML report."""

    if check is None:
        return None
    esc = html.escape
    if not check.exists or check.ini_path is None:
        if check.off_cabinet:
            return (
                "<strong>VPX 10.9 <code>VPinballX.ini</code> health check</strong> "
                "<span class='badge b-shared'>Not verified (backup / off-cabinet)</span> &mdash; "
                "cannot inspect your cabinet's <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code> "
                "from a backup drive or non-Windows machine. <strong>Recommended:</strong> install and "
                "launch VPX 10.9 once on your cabinet, then run the migrator there (or pass "
                "<code>--vpx109-ini</code> pointing to a copy of your cabinet's <code>VPinballX.ini</code>) "
                "so ScoreView/Backglass/Topper priorities, Windowed ScoreView, DOFPath, and display IDs can be verified."
            )
        return (
            "<strong>VPX 10.9 <code>VPinballX.ini</code> health check</strong> "
            "<span class='badge b-shared'>Not found</span> &mdash; "
            "<code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code> does not exist yet. "
            "<strong>Recommended:</strong> install and launch VPX 10.9 once before migrating so it "
            "creates <code>VPinballX.ini</code> with your cabinet displays, then re-run (or click "
            "<strong>Re-check</strong> in the Web UI) to review and auto-fix rendering priorities, "
            "Windowed ScoreView, DOFPath, and Frontend folder."
        )
    pending = [fx for fx in check.fixes if fx.tier == 1 and fx.needs_fix]
    backup_note = (
        " <em>(Scanning a backup source &mdash; confirm this INI belongs to your cabinet.)</em>"
        if check.off_cabinet
        else ""
    )
    if not pending:
        return (
            f"<strong>VPX 10.9 <code>VPinballX.ini</code> health check</strong> "
            f"<span class='badge b-split'>OK</span> &mdash; "
            f"<code>{esc(str(check.ini_path))}</code> already has the recommended "
            f"ScoreView/Backglass/Topper priorities, Windowed mode, DOF path, and Frontend folder.{backup_note}"
        )
    items_html: list[str] = []
    for fx in pending:
        diffs = ", ".join(
            f"<code>{esc(k)}: {esc(fx.current.get(k, '(unset)'))} &rarr; {esc(v)}</code>"
            for k, v in fx.updates.items()
            if fx.current.get(k, "(unset)").casefold() != v.casefold()
        )
        items_html.append(f"<li><strong>{esc(fx.title)}:</strong> {diffs}</li>")
    return (
        f"<strong>VPX 10.9 <code>VPinballX.ini</code> health check</strong> "
        f"<span class='badge b-shared'>{len(pending)} recommended fix(es)</span> &mdash; "
        f"inspected <code>{esc(str(check.ini_path))}</code>{backup_note} (re-run with <code>--fix-vpx109-ini</code> "
        f"or click <strong>Apply Selected Fixes</strong> in the Web UI to update with an automatic backup):"
        f"<ul style='margin:6px 0 4px 18px;padding:0'>{''.join(items_html)}</ul>"
    )


def format_vpx109_ini_checklist_cli(check: Vpx109IniCheckResult | None) -> str | None:
    """Format a read-only ``VPinballX.ini`` health summary block for CLI output."""

    if check is None:
        return None
    if not check.exists or check.ini_path is None:
        if check.off_cabinet:
            return (
                "VPX 10.9 VPinballX.ini health check [WARNING: NOT VERIFIED - BACKUP / OFF-CABINET]:\n"
                "     Running against a backup drive or non-Windows system; %APPDATA%\\VPinballX\\10.9\\VPinballX.ini\n"
                "     could not be inspected. Install and launch VPX 10.9 once on your cabinet, then run on the\n"
                "     cabinet (or pass --vpx109-ini PATH) to verify rendering priorities, DOFPath, and display IDs."
            )
        return (
            "VPX 10.9 VPinballX.ini health check [WARNING: NOT FOUND]:\n"
            "     %APPDATA%\\VPinballX\\10.9\\VPinballX.ini does not exist yet. Recommended: install and launch\n"
            "     VPX 10.9 once before migrating so it creates VPinballX.ini with your monitors, then re-run\n"
            "     to verify ScoreView/Backglass/Topper priorities, Windowed ScoreView, and DOFPath."
        )
    pending = [fx for fx in check.fixes if fx.tier == 1 and fx.needs_fix]
    if not pending:
        return (
            f"VPX 10.9 VPinballX.ini health check ({check.ini_path}): "
            "all recommended ScoreView / Backglass / Topper / DOF / Frontend settings look good."
        )
    lines = [
        f"VPX 10.9 VPinballX.ini health check ({check.ini_path}) [RECOMMENDED FIXES: {len(pending)}]:"
    ]
    for fx in pending:
        diffs = ", ".join(
            f"{k}: {fx.current.get(k, '(unset)')} -> {v}"
            for k, v in fx.updates.items()
            if fx.current.get(k, "(unset)").casefold() != v.casefold()
        )
        lines.append(f"     - [{fx.section}] {diffs}")
    lines.append("     Pass --fix-vpx109-ini (with --execute) to apply with an automatic timestamped backup.")
    return "\n".join(lines)


@dataclass
class VpmRegistryOverride:
    """Actionable per-ROM settings from Windows ``HKCU\\Software\\Freeware\\Visual PinMame\\<rom>``.

    Note: ``rol``, ``ror``, and ``ignore_rom_crc`` are deprecated/unused in VPX 10.9's PinMAME
    plugin (``libpinmame``), and ``sound_mode=1`` (AltSound) activates automatically whenever an
    ``altsound/<rom>`` folder exists beside the table. Only ``cheat=1`` (migratable to
    ``[Plugin.PinMAME] Cheat = 1``) and ``sound_mode >= 2`` (PinSound Studio/hardware) matter.
    """

    rom: str
    cheat: bool = False
    pinsound_mode: int = 0


def load_vpinmame_rom_registry() -> dict[str, VpmRegistryOverride]:
    """On Windows, inspect ``HKCU\\Software\\Freeware\\Visual PinMame\\<rom>`` for 10.9-relevant overrides."""

    if sys.platform != "win32":
        return {}
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return {}
    found: dict[str, VpmRegistryOverride] = {}
    base_path = r"Software\Freeware\Visual PinMame"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base_path) as root_key:
            idx = 0
            while True:
                try:
                    sub = winreg.EnumKey(root_key, idx)
                except OSError:
                    break
                idx += 1
                sub_cf = sub.casefold()
                if sub_cf in {"globals", "default"}:
                    continue
                cheat = False
                pinsound_mode = 0
                try:
                    with winreg.OpenKey(root_key, sub) as rom_key:
                        try:
                            val, _ = winreg.QueryValueEx(rom_key, "cheat")
                            if val:
                                cheat = True
                        except OSError:
                            pass
                        try:
                            sm, _ = winreg.QueryValueEx(rom_key, "sound_mode")
                            if isinstance(sm, int) and sm >= 2:
                                pinsound_mode = sm
                        except OSError:
                            pass
                except OSError:
                    continue
                if cheat or pinsound_mode >= 2:
                    found[sub_cf] = VpmRegistryOverride(
                        rom=sub,
                        cheat=cheat,
                        pinsound_mode=pinsound_mode,
                    )
    except OSError:
        return {}
    return found


def discover_windows_registry() -> dict[str, str]:
    """On Windows without a Popper DB, read legacy VPX/VPinMAME paths from the registry."""

    if sys.platform != "win32":
        return {}
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return {}
    found: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Visual Pinball\VP10\RecentDir") as key:
            for reg_name, out_key in (("LoadDir", "tables"), ("POVDir", "pov")):
                try:
                    val, _ = winreg.QueryValueEx(key, reg_name)
                    if isinstance(val, str) and val.strip():
                        found[out_key] = val.strip()
                except OSError:
                    pass
    except OSError:
        pass
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Freeware\Visual PinMame\globals"
        ) as key:
            for reg_name, out_key in (
                ("rompath", "roms"),
                ("nvram_directory", "nvram"),
                ("cfg_directory", "cfg"),
                ("samplepath", "samples"),
            ):
                try:
                    val, _ = winreg.QueryValueEx(key, reg_name)
                    if isinstance(val, str) and val.strip():
                        # VPinMAME allows semicolon-separated paths; use the first existing one.
                        first = val.split(";", 1)[0].strip()
                        if first:
                            found[out_key] = first
                except OSError:
                    pass
    except OSError:
        pass
    return found


@dataclass
class DiscoveredPath:
    """One auto-discovered cabinet path with its provenance and item summary."""

    path: Path | None
    source: str
    summary: str = ""


@dataclass
class ConfigOverrides:
    """Settings and per-table overrides loaded from ``migrate_vpx109.ini``."""

    paths: dict[str, str] = field(default_factory=dict)
    options: dict[str, object] = field(default_factory=dict)
    exclude: set[str] = field(default_factory=set)
    rom_overrides: dict[str, str] = field(default_factory=dict)
    pup_overrides: dict[str, str] = field(default_factory=dict)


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
) -> str:
    """Format a human-readable, commented ``migrate_vpx109.ini`` file."""

    resolved_fulldmd = normalize_fulldmd_mode(fulldmd_mode, generate_nix=generate_nix)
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
            "report =",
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
            f"skip_menu_media = {'true' if skip_menu_media else 'false'}",
            f"empty_vpreg = {'true' if empty_vpreg else 'false'}",
            f"split_parents = {'true' if split_parents else 'false'}",
            f"parked_b2s = {parked_b2s}",
            f"migrate_dmd_positions = {'true' if migrate_dmd_positions else 'false'}",
            f"force_dmd_ini = {'true' if force_dmd_ini else 'false'}",
            "# FullDMD background mode on ScoreView: none | nix | pup-video",
            f"fulldmd_mode = {resolved_fulldmd}",
            f"generate_nix = {'true' if generate_nix else 'false'}",
            "# Optional: DMD monitor origin X,Y (e.g. 6400,0) when migrating DmdDevice.ini off-cabinet",
            f"dmd_origin = {dmd_origin}",
            f"html_report = {'true' if html_report else 'false'}",
            "",
            "[exclude]",
            "# Optional: list table names (without .vpx) to skip, one per line as `Table Name = true`",
            "# Example Test Table = true",
            "",
            "[rom_overrides]",
            "# Optional: force the active ROM name for a specific table",
            "# My Modded Table = afm_113b",
            "",
            "[pup_overrides]",
            "# Optional: force the PuP-Pack folder name for a specific table",
            "# My Modded Table = my_pup_folder",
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
            if not cleaned:
                continue
            if k == "mode":
                cfg.options["mode"] = cleaned.casefold()
            elif k in {
                "recursive",
                "include_tests",
                "include_ignored",
                "copy_media",
                "skip_menu_media",
                "empty_vpreg",
                "split_parents",
                "migrate_dmd_positions",
                "force_dmd_ini",
                "generate_nix",
                "html_report",
            }:
                cfg.options["include_tests" if k == "include_ignored" else k] = _parse_bool(cleaned, False)
            elif k == "parked_b2s":
                cfg.options["parked_b2s"] = cleaned
            elif k == "dmd_origin":
                cfg.options["dmd_origin"] = cleaned
            elif k == "fulldmd_mode":
                cfg.options["fulldmd_mode"] = normalize_fulldmd_mode(cleaned)
    if parser.has_section("exclude"):
        for table_name, val in parser.items("exclude"):
            if _parse_bool(val, True):
                name = table_name.strip()
                if name:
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
    if (
        "fulldmd_mode" in cfg.options
        and "fulldmd_mode" not in explicit_dests
        and not ("generate_nix" in explicit_dests and str(cfg.options["fulldmd_mode"]) == "none")
    ):
        args.fulldmd_mode = str(cfg.options["fulldmd_mode"])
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
    while current.casefold() not in seen:
        seen.add(current.casefold())
        owned = zips.get(current.casefold())
        if owned is not None:
            return owned, chain
        target = aliases.get(current.casefold())
        if not target:
            break
        chain.append(target)
        current = target

    # PinMAME native underscore-prefix fallback (e.g. `poto` -> `poto_a32`, `simp` -> `simp_a27`).
    prefix = current.casefold()
    if len(prefix) >= 3:
        under = prefix + "_"
        candidates = [path for key, path in zips.items() if key.startswith(under)]
        if candidates:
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
            return candidates[0], chain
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
    included: list[str] = []
    seen_includes: set[str] = set()
    queue = list(info.includes)
    while queue and len(seen_includes) < 30:
        filename = queue.pop(0)
        key = filename.casefold()
        if key in seen_includes:
            continue
        seen_includes.add(key)
        if key in CORE_VBS:
            continue
        path = cabinet.scripts.get(key)
        if path is None:
            plan.missing.append(f"external script {filename}")
            continue
        included.append(filename)
        extra_text = read_text(path)
        extra = parse_script(extra_text)
        info.music.extend(extra.music)
        info.music_folders.extend(extra.music_folders)
        info.music_prefixes.extend(extra.music_prefixes)
        info.dynamic_music += extra.dynamic_music
        info.project_folders.extend(extra.project_folders)
        info.quoted.extend(extra.quoted)
        info.pup_packs.extend(extra.pup_packs)
        info.conditional_roms.extend(extra.conditional_roms)
        info.alternate_roms.extend(extra.alternate_roms)
        info.vpreg_keys.extend(extra.vpreg_keys)
        info.uses_vpreg = info.uses_vpreg or extra.uses_vpreg
        info.uses_vpinmame = info.uses_vpinmame or extra.uses_vpinmame
        info.uses_vpinspa = info.uses_vpinspa or extra.uses_vpinspa
        if not info.roms:
            info.roms.extend(extra.roms)
        queue.extend(extra.includes)
        # The included file is itself part of the text searched for DMD folder names.
        text = (text or "") + "\n" + extra_text

    rel_key = ""
    try:
        rel_key = str(vpx.relative_to(cabinet.tables)).replace("/", "\\").casefold()
    except ValueError:
        pass
    popper = popper_games.get(rel_key) or popper_games.get(vpx.name.casefold())
    plan.used_popper = popper is not None
    popper_rom = popper.rom if popper and popper.rom else None

    active_candidates = list(dict.fromkeys(info.roms))
    conditional_candidates = list(dict.fromkeys(info.conditional_roms))
    if active_candidates:
        distinct_ci = {name.casefold(): name for name in active_candidates}
        if len(distinct_ci) > 1 and popper_rom and popper_rom.casefold() in distinct_ci:
            plan.rom = distinct_ci[popper_rom.casefold()]
        else:
            plan.rom = active_candidates[-1]
        plan.rom_source = plan.rom_source or "script"
        if len(distinct_ci) > 1:
            plan.warnings.append(
                "multiple cGameName values ({}); active {} (all potential ROMs copied)".format(
                    ", ".join(active_candidates), plan.rom
                )
            )
        # Copy every other candidate ROM from the script too.
        for candidate in active_candidates + conditional_candidates:
            if candidate.casefold() != plan.rom.casefold():
                info.alternate_roms.append(candidate)
    elif conditional_candidates:
        distinct_ci = {name.casefold(): name for name in conditional_candidates}
        if popper_rom and popper_rom.casefold() in distinct_ci:
            plan.rom = distinct_ci[popper_rom.casefold()]
        else:
            plan.rom = conditional_candidates[0]
        plan.rom_source = plan.rom_source or "script (conditional)"
        if len(distinct_ci) > 1:
            plan.warnings.append(
                "conditional cGameName values ({}); active {} (all potential ROMs copied)".format(
                    ", ".join(conditional_candidates), plan.rom
                )
            )
        for candidate in conditional_candidates:
            if candidate.casefold() != plan.rom.casefold():
                info.alternate_roms.append(candidate)
    elif info.game_name_literals:
        literals = list(dict.fromkeys(info.game_name_literals))
        plan.rom = literals[-1]
        plan.rom_source = "script .GameName"
        for candidate in literals[:-1]:
            if candidate.casefold() != plan.rom.casefold():
                info.alternate_roms.append(candidate)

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
    _add(plan, "COPY", plan.vpx, dest / plan.vpx.name, "vpx")

    for name, path in cabinet.cache.list(plan.vpx.parent).items():
        if not path.is_file():
            continue
        if Path(name).stem.casefold() != plan.stem.casefold():
            continue
        if path.suffix.casefold() not in SIDECAR_SUFFIXES:
            continue
        if path.suffix.casefold() == ".vbs" and path.stem.casefold() == plan.stem.casefold():
            _add(plan, "COPY", path, dest / path.name, "sidecar-vbs")
            continue
        if path.suffix.casefold() == ".vbs":
            continue
        _add(plan, "COPY", path, dest / path.name, path.suffix.casefold().lstrip(".") or "sidecar")

    # Parked backglasses (renamed so a PuP-Pack could run, e.g. .directb2s.bak, .BG, .directb2s.disabled).
    parked_hits = _find_parked_backglasses(plan, cabinet)
    for parked, suffix_label in parked_hits:
        has_b2s = any(item.kind == "directb2s" for item in plan.transfers)
        if has_b2s:
            _add(plan, "COPY", parked, dest / parked.name, "directb2s-parked")
            plan.warnings.append(
                f"found both .directb2s and parked backglass {parked.name}; kept both"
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

    if not any(item.kind == "directb2s" for item in plan.transfers):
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
        )
        _plan_color_and_sound(plan, cabinet)
        _plan_pup(plan, cabinet)
    elif plan.pup_explicit and plan.pup_pack:
        _plan_pup(plan, cabinet)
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

    effective_fulldmd = normalize_fulldmd_mode(
        cabinet.fulldmd_mode if cabinet.fulldmd_mode != "none" else None,
        generate_nix=cabinet.generate_nix,
    )
    has_fulldmd = effective_fulldmd in {"nix", "pup-video"}

    b2s_tr = next((tr for tr in plan.transfers if tr.kind == "directb2s" and tr.source is not None), None)
    b2s_is_parked = bool(b2s_tr is not None and (b2s_tr.note or "").startswith("restored from"))
    b2s_dmd_hidden = bool(
        cabinet.b2s_hide_dmd_roms
        and any(c and c.casefold() in cabinet.b2s_hide_dmd_roms for c in (plan.rom, plan.base_rom))
    )
    b2s_has_3rd_dmd, b2s_self_contained_dmd = (
        directb2s_dmd_info(b2s_tr.source)
        if (
            (cabinet.migrate_dmd_positions or has_fulldmd)
            and b2s_tr is not None
            and b2s_tr.source is not None
            and not b2s_dmd_hidden
        )
        else (False, False)
    )
    b2s_dmd_img_size: tuple[int, int] | None = None
    if (
        b2s_has_3rd_dmd
        and not b2s_self_contained_dmd
        and b2s_tr is not None
        and b2s_tr.source is not None
    ):
        b2s_dmd_img_size = directb2s_dmd_image_size(b2s_tr.source)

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
        folder_order = keep_folders if keep_folders is not None else ["fulldmd", "menu", "dmd"]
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
        # For profile variants like `<TableName>_Popper.ini`, seed from the legacy `<TableName>.ini`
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
            if (cabinet.migrate_dmd_positions or has_fulldmd) and matched_dmd_ov is not None:
                matched_sv_plan = build_scoreview_override(
                    matched_dmd_ov,
                    global_override=cabinet.dmddevice_global_override,
                    monitors=cabinet.display_monitors,
                    default_dmd_monitor=cabinet.default_dmd_monitor,
                    dmd_origin=cabinet.dmd_origin,
                    display_ids_by_origin=cabinet.vpx109_display_ids,
                    b2s_has_dmd=b2s_has_3rd_dmd,
                )

    pup_screens: PupScreensInfo | None = (
        inspect_pup_screens(plan.pup_dir) if plan.pup_dir is not None else None
    )
    if pup_screens is not None and pup_screens.custompos_issue:
        plan.warnings.append(
            f"{pup_screens.custompos_issue}; review in VPX 10.9 (or report upstream to vpinball)"
        )
    use_pup_scoreview = bool(pup_screens is not None and pup_screens.has_active_scoreview)

    # B2S owns the ScoreView window for:
    # - Type A: self-contained 3-screen B2S (embedded <Score Parent="DMD"> or <DMD Target="ScoreView">)
    # - Type B: full-frame 3-screen B2S (<DMDImage> >= 400x200 with aspect <= 3.0, e.g. 24 / Big Bang Bar),
    #   when active (not parked behind a PuP-Pack) and not hidden via <HideB2SDMD>1</HideB2SDMD>; we inject
    #   a native VPX 10.9 <Displays><DMD Target="ScoreView" .../></Displays> overlay into the migrated
    #   .directb2s copy (scaled to <DMDImage> pixel dimensions) so both B2S art/lights and PinMAME DMD render.
    # - Disabled virtualdmd alongside a 3-screen B2S (e.g. Centaur).
    b2s_type_b_fullframe = bool(
        (not use_pup_scoreview)
        and b2s_has_3rd_dmd
        and not b2s_self_contained_dmd
        and b2s_tr is not None
        and not (b2s_is_parked and plan.pup_dir is not None)
        and not (matched_dmd_ov is not None and matched_dmd_ov.enabled is False)
        and b2s_dmd_img_size is not None
        and b2s_dmd_img_size[0] >= 400
        and b2s_dmd_img_size[1] >= 200
        and (b2s_dmd_img_size[0] / b2s_dmd_img_size[1]) <= 3.0
    )
    use_b2s_scoreview = (not use_pup_scoreview) and b2s_has_3rd_dmd and (
        b2s_self_contained_dmd
        or b2s_type_b_fullframe
        or (matched_dmd_ov is not None and matched_dmd_ov.enabled is False)
    )

    if b2s_type_b_fullframe and b2s_tr is not None and b2s_dmd_img_size is not None:
        cw, ch, def_dx, def_dy, def_dw, def_dh = cabinet.default_dmd_cutout
        cut_x, cut_y, cut_w, cut_h = def_dx, def_dy, def_dw, def_dh
        if matched_sv_plan is not None and matched_sv_plan.status == "migrated" and matched_sv_plan.settings:
            svs = matched_sv_plan.settings
            if "ScoreViewWndX" in svs and "ScoreViewWndY" in svs and "ScoreViewDisplay" not in svs:
                cut_x = int(svs["ScoreViewWndX"])
                cut_y = int(svs["ScoreViewWndY"])
            if "ScoreViewWidth" in svs:
                cut_w = int(svs["ScoreViewWidth"])
            if "ScoreViewHeight" in svs:
                cut_h = int(svs["ScoreViewHeight"])
        overlay_xml, (bx, by, bw, bh), dots = render_b2s_dmd_overlay_xml(
            (cw, ch), (cut_x, cut_y, cut_w, cut_h), b2s_dmd_img_size
        )
        # Never hardlink a .directb2s that we patch in the 10.9 destination
        b2s_tr.kind = "directb2s_mutable"
        dest_b2s = b2s_tr.dest
        sidecar_dest = dest / f"{plan.stem}{B2S_OVERLAY_SIDECAR_SUFFIX}"
        sidecar_bytes = render_b2s_overlay_sidecar_json(
            (cw, ch), (cut_x, cut_y, cut_w, cut_h), b2s_dmd_img_size, dots, overlay_xml
        )
        already_patched = _directb2s_tail_has_overlay(
            dest_b2s, expected_snippet=overlay_xml if cabinet.force_dmd_ini else None
        )
        plan.transfers.append(
            Transfer(
                "CREATE" if already_patched else "UPDATE",
                None,
                dest_b2s,
                "directb2s_overlay",
                f"embed ScoreView DMD overlay ({bx},{by} {bw}x{bh} {dots}) in migrated .directb2s",
                payload=overlay_xml,
            )
        )
        if not already_patched or sidecar_dest.is_file():
            sidecar_same = False
            if sidecar_dest.is_file():
                try:
                    sidecar_same = sidecar_dest.read_bytes() == sidecar_bytes
                except OSError:
                    sidecar_same = False
            plan.transfers.append(
                Transfer(
                    "CREATE" if (sidecar_same or not sidecar_dest.is_file()) else "UPDATE",
                    None,
                    sidecar_dest,
                    "b2s_overlay_meta",
                    "reversible/re-applicable B2S overlay record",
                    payload=sidecar_bytes,
                )
            )
        b2s_sv_settings = {
            "Priority.B2S": "40",
            "Priority.PUP": INI_DELETE_KEY,
            "ScoreViewDisplay": INI_DELETE_KEY,
            "ScoreViewWndX": INI_DELETE_KEY,
            "ScoreViewWndY": INI_DELETE_KEY,
            "ScoreViewWidth": INI_DELETE_KEY,
            "ScoreViewHeight": INI_DELETE_KEY,
            "ScoreViewFullScreen": INI_DELETE_KEY,
            "ScoreViewOutput": INI_DELETE_KEY,
        }
        existing_ini_path = dest / f"{plan.stem}.ini"
        needs_ini_fix = False
        if existing_ini_path.is_file():
            try:
                cur_sv = read_ini_values(existing_ini_path).get("scoreview", {})
                needs_ini_fix = (
                    cur_sv.get("priority.b2s", "") != "40"
                    or bool(cur_sv.get("priority.pup", ""))
                    or bool(cur_sv.get("scoreviewwidth", ""))
                    or bool(cur_sv.get("scoreviewwndx", ""))
                )
            except OSError:
                needs_ini_fix = True
        _apply_scoreview_ini(
            b2s_sv_settings,
            f"Priority.B2S=40 (3-screen B2S with DMD overlay {bx},{by} {bw}x{bh})",
            "Prioritize 3-screen B2S on ScoreView (DMD overlay embedded in .directb2s)",
            "3-screen B2S",
            force_update=bool(cabinet.force_dmd_ini) or needs_ini_fix,
        )
        dmd_ini_handled = True
        plan.warnings.append(
            f"detected 3-screen B2S ({b2s_dmd_img_size[0]}x{b2s_dmd_img_size[1]}): "
            f"embedded VPX 10.9 <DMD Target=\"ScoreView\"> overlay ({bx},{by} {bw}x{bh}) in migrated "
            f"{dest_b2s.name} and set Priority.B2S=40 in {plan.stem}.ini (ignored Popper Menu video)"
        )

    def _apply_pup_scoreview_ini(desc: str, header_comment: str, origin_label: str) -> None:
        pup_sv_settings = {
            "Priority.PUP": "40",
            "Priority.B2S": INI_DELETE_KEY,
            "ScoreViewDisplay": INI_DELETE_KEY,
            "ScoreViewWndX": INI_DELETE_KEY,
            "ScoreViewWndY": INI_DELETE_KEY,
            "ScoreViewWidth": INI_DELETE_KEY,
            "ScoreViewHeight": INI_DELETE_KEY,
            "ScoreViewFullScreen": INI_DELETE_KEY,
            "ScoreViewOutput": INI_DELETE_KEY,
        }
        existing_ini_path = dest / f"{plan.stem}.ini"
        needs_fix = False
        if existing_ini_path.is_file():
            try:
                cur_sv = read_ini_values(existing_ini_path).get("scoreview", {})
                needs_fix = (
                    cur_sv.get("priority.pup", "") != "40"
                    or bool(cur_sv.get("priority.b2s", ""))
                    or bool(cur_sv.get("scoreviewwidth", ""))
                    or bool(cur_sv.get("scoreviewheight", ""))
                    or bool(cur_sv.get("scoreviewwndx", ""))
                    or bool(cur_sv.get("scoreviewwndy", ""))
                )
            except OSError:
                needs_fix = True
        _apply_scoreview_ini(
            pup_sv_settings,
            desc,
            header_comment,
            origin_label,
            force_update=bool(cabinet.force_dmd_ini) or needs_fix,
        )

    if use_pup_scoreview and plan.pup_dir is not None and pup_screens is not None:
        dmd_ini_handled = True
        _apply_pup_scoreview_ini(
            f"Priority.PUP=40 (PuP-Pack ScoreView Screen {pup_screens.scoreview_screen_num})",
            "Prioritize PuP-Pack videos on ScoreView",
            "PuP-Pack",
        )
        displays_note = ""
        displays_dest = dest / "pupvideos" / plan.pup_dir.name / "displays.pup"
        is_pupdmd_table = (not info.uses_vpinmame) and bool(
            re.search(r"\b(?:LabelNew|LabelSet|PuPDMD|PuPDMDDriverType)\b", script_text, re.I)
        )
        if is_pupdmd_table:
            if not pup_screens.has_displays_pup and displays_dest.is_file():
                try:
                    existing_disp = json.loads(read_text(displays_dest))
                    disp_list = existing_disp.get("Displays") if isinstance(existing_disp, dict) else None
                    is_gen_single = (
                        isinstance(disp_list, list)
                        and len(disp_list) == 1
                        and isinstance(disp_list[0], dict)
                        and disp_list[0].get("Target") == "ScoreView"
                    )
                except (OSError, ValueError):
                    is_gen_single = False
                if is_gen_single:
                    plan.transfers.append(
                        Transfer(
                            "REMOVE",
                            None,
                            displays_dest,
                            "pup_displays_cleanup",
                            "remove generated displays.pup (table renders native PuPDMD)",
                        )
                    )
                    displays_note = f" and scheduled removal of generated pupvideos/{plan.pup_dir.name}/displays.pup (native PuPDMD)"
            if not displays_note:
                displays_note = " (skipped displays.pup DMD overlay: table renders native PuPDMD)"
        elif not pup_screens.has_displays_pup and not (matched_dmd_ov and matched_dmd_ov.enabled is False):
            _cw, _ch, def_dx, def_dy, def_dw, def_dh = cabinet.default_dmd_cutout
            cut_x, cut_y, cut_w, cut_h = def_dx, def_dy, def_dw, def_dh
            if matched_sv_plan is not None and matched_sv_plan.status == "migrated" and matched_sv_plan.settings:
                svs = matched_sv_plan.settings
                if "ScoreViewWndX" in svs and "ScoreViewWndY" in svs and "ScoreViewDisplay" not in svs:
                    cut_x = int(svs["ScoreViewWndX"])
                    cut_y = int(svs["ScoreViewWndY"])
                if "ScoreViewWidth" in svs:
                    cut_w = int(svs["ScoreViewWidth"])
                if "ScoreViewHeight" in svs:
                    cut_h = int(svs["ScoreViewHeight"])
            displays_payload = render_pup_displays_json((cut_x, cut_y, cut_w, cut_h)).encode("utf-8")
            plan.transfers.append(
                Transfer(
                    "CREATE",
                    None,
                    displays_dest,
                    "pup_displays",
                    f"ScoreView DMD overlay ({cut_x},{cut_y} {cut_w}x{cut_h})",
                    payload=displays_payload,
                )
            )
            displays_note = (
                f" and created pupvideos/{plan.pup_dir.name}/displays.pup "
                f"(DMD overlay {cut_x},{cut_y} {cut_w}x{cut_h})"
            )
        topper_note = ""
        want_topper_sv = bool(
            pup_screens.has_active_topper
            and pup_screens.scoreview_screen_num != 5
            and cabinet.pinup_topper_custompos
            and not pup_screens.custompos_issue
        )
        sv_bg_video: Path | None = None
        if (
            pup_screens.scoreview_is_popup_only
            and not is_pupdmd_table
            and effective_fulldmd == "pup-video"
            and not pup_screens.custompos_issue
        ):
            _st_sv, sv_bg_video, _ex_sv = _find_dmd_bg_media()
        if want_topper_sv or sv_bg_video is not None:
            vid_name_sv = f"bg{sv_bg_video.suffix.casefold()}" if sv_bg_video is not None else None
            patched_sv, bg_sn_sv = patch_pup_pack_for_scoreview(
                plan.pup_dir,
                topper_custompos=cabinet.pinup_topper_custompos if want_topper_sv else None,
                bg_video_filename=vid_name_sv,
                cutout=(0, 0, 0, 0),
                include_displays_pup=False,
            )
            pup_dest_dir = dest / "pupvideos" / plan.pup_dir.name
            did_sv_bg = bg_sn_sv is not None and sv_bg_video is not None and vid_name_sv is not None
            if did_sv_bg and sv_bg_video is not None and vid_name_sv is not None:
                vid_dest_sv = pup_dest_dir / "FullDMD_VPX109" / vid_name_sv
                if cabinet.force_dmd_ini and vid_dest_sv.is_file() and _media_needs_update(sv_bg_video, vid_dest_sv):
                    _add(plan, "UPDATE", sv_bg_video, vid_dest_sv, "pup_fulldmd", "update FullDMD video background")
                else:
                    _add(plan, "COPY", sv_bg_video, vid_dest_sv, "pup_fulldmd", "FullDMD video background")
            for fname, fbytes in patched_sv.items():
                fdest = pup_dest_dir / fname
                already_same = False
                if fdest.is_file():
                    try:
                        already_same = fdest.read_bytes() == fbytes
                    except OSError:
                        already_same = False
                plan.transfers.append(
                    Transfer(
                        "CREATE" if already_same else "UPDATE",
                        None,
                        fdest,
                        "pup_fulldmd_cfg",
                        f"patch {fname} for VPX 10.9 ScoreView",
                        payload=fbytes,
                    )
                )
            sv_bits: list[str] = []
            if want_topper_sv and cabinet.pinup_topper_custompos and patched_sv:
                sv_bits.append(f"remapped Screen 0 Topper onto ScoreView ({cabinet.pinup_topper_custompos})")
            if did_sv_bg and sv_bg_video is not None:
                sv_bits.append(f"added FullDMD video {sv_bg_video.name} on Screen {bg_sn_sv}")
            if sv_bits:
                topper_note = "; " + " & ".join(sv_bits)
        plan.warnings.append(
            f"detected PuP-Pack ScoreView (Screen {pup_screens.scoreview_screen_num}): "
            f"set Priority.PUP=40 in {plan.stem}.ini [ScoreView]{displays_note}{topper_note}"
        )

    # Clean up generated FullDMD video PuP-Pack folders when switching back to 'none'/'nix' or when B2S owns ScoreView
    if (effective_fulldmd in {"none", "nix"} and cabinet.force_dmd_ini) or use_b2s_scoreview:
        dest_pup_root = dest / "pupvideos"
        if dest_pup_root.is_dir():
            try:
                pup_children = sorted(
                    (Path(e.path) for e in os.scandir(dest_pup_root) if e.is_dir(follow_symlinks=False)),
                    key=lambda p: p.name.casefold(),
                )
            except OSError:
                pup_children = []
            for child in pup_children:
                if (child / FULLDMD_PUP_MARKER).is_file():
                    plan.transfers.append(
                        Transfer(
                            "REMOVE",
                            None,
                            child,
                            "pup_fulldmd_cleanup",
                            "remove generated FullDMD video PuP-Pack",
                        )
                    )

    # Plan optional animated video FullDMD PuP-Pack (single-config animated background + displays.pup DMD overlay)
    pup_video_planned = False
    if (
        effective_fulldmd == "pup-video"
        and plan.rom
        and plan.pup_dir is None
        and not use_b2s_scoreview
        and not use_pup_scoreview
        and not (matched_dmd_ov and matched_dmd_ov.enabled is False)
    ):
        _static_img, video_bg, _existing_bg = _find_dmd_bg_media()
        pup_gen_dir = dest / "pupvideos" / plan.rom
        has_real_user_pup = (
            pup_gen_dir.is_dir()
            and not (pup_gen_dir / FULLDMD_PUP_MARKER).is_file()
            and _dir_has_real_files(pup_gen_dir)
        )
        if video_bg is not None and not has_real_user_pup:
            _cw, _ch, def_dx, def_dy, def_dw, def_dh = cabinet.default_dmd_cutout
            cut_x, cut_y, cut_w, cut_h = def_dx, def_dy, def_dw, def_dh
            if matched_sv_plan is not None and matched_sv_plan.status == "migrated" and matched_sv_plan.settings:
                svs = matched_sv_plan.settings
                if "ScoreViewWndX" in svs and "ScoreViewWndY" in svs and "ScoreViewDisplay" not in svs:
                    cut_x = int(svs["ScoreViewWndX"])
                    cut_y = int(svs["ScoreViewWndY"])
                if "ScoreViewWidth" in svs:
                    cut_w = int(svs["ScoreViewWidth"])
                if "ScoreViewHeight" in svs:
                    cut_h = int(svs["ScoreViewHeight"])
            vid_name = f"bg{video_bg.suffix.casefold()}"
            vid_dest = pup_gen_dir / "FullDMD" / vid_name
            if cabinet.force_dmd_ini and vid_dest.is_file() and _media_needs_update(video_bg, vid_dest):
                _add(plan, "UPDATE", video_bg, vid_dest, "pup_fulldmd", "update FullDMD video background")
            else:
                _add(plan, "COPY", video_bg, vid_dest, "pup_fulldmd", "FullDMD video background")
            for fname, fbytes in render_fulldmd_pup_files(vid_name, (cut_x, cut_y, cut_w, cut_h)).items():
                fdest = pup_gen_dir / fname
                if cabinet.force_dmd_ini and fdest.is_file():
                    try:
                        changed = fdest.read_bytes() != fbytes
                    except OSError:
                        changed = True
                    if changed:
                        plan.transfers.append(
                            Transfer(
                                "UPDATE",
                                None,
                                fdest,
                                "pup_fulldmd_cfg",
                                "update FullDMD video PuP-Pack config",
                                payload=fbytes,
                            )
                        )
                    else:
                        _add(plan, "CREATE", None, fdest, "pup_fulldmd_cfg", "FullDMD video PuP-Pack", payload=fbytes)
                else:
                    _add(plan, "CREATE", None, fdest, "pup_fulldmd_cfg", "FullDMD video PuP-Pack", payload=fbytes)
            _apply_pup_scoreview_ini(
                "Priority.PUP=40 (FullDMD video PuP-Pack)",
                "Prioritize FullDMD video PuP-Pack on ScoreView",
                "FullDMD PuP-Pack",
            )
            pup_video_planned = True
            dmd_ini_handled = True
            plan.warnings.append(
                f"generated pupvideos/{plan.rom} FullDMD video PuP-Pack from {video_bg.name} "
                f"(Priority.PUP=40; DMD overlay {cut_x},{cut_y} {cut_w}x{cut_h})"
            )

    # Patch existing PuP-Packs that do not yet own ScoreView:
    # 1. Virtual Topper (Screen 0) mapped inside FullDMD in PinUpPlayer.ini (3-screen cabs like Batman)
    # 2. Backglass-only PuP-Packs with a Popper Menu FullDMD background video under fulldmd_mode=pup-video
    if (
        not pup_video_planned
        and plan.pup_dir is not None
        and pup_screens is not None
        and pup_screens.has_screens_pup
        and not use_pup_scoreview
        and not pup_screens.custompos_issue
        and not use_b2s_scoreview
        and not (matched_dmd_ov and matched_dmd_ov.enabled is False)
    ):
        want_topper_remap = bool(pup_screens.has_active_topper and cabinet.pinup_topper_custompos)
        patch_video_bg: Path | None = None
        if effective_fulldmd == "pup-video":
            _st_img, patch_video_bg, _ex_bg = _find_dmd_bg_media()
        if want_topper_remap or patch_video_bg is not None:
            _cw, _ch, def_dx, def_dy, def_dw, def_dh = cabinet.default_dmd_cutout
            cut_x, cut_y, cut_w, cut_h = def_dx, def_dy, def_dw, def_dh
            if matched_sv_plan is not None and matched_sv_plan.status == "migrated" and matched_sv_plan.settings:
                svs = matched_sv_plan.settings
                if "ScoreViewWndX" in svs and "ScoreViewWndY" in svs and "ScoreViewDisplay" not in svs:
                    cut_x = int(svs["ScoreViewWndX"])
                    cut_y = int(svs["ScoreViewWndY"])
                if "ScoreViewWidth" in svs:
                    cut_w = int(svs["ScoreViewWidth"])
                if "ScoreViewHeight" in svs:
                    cut_h = int(svs["ScoreViewHeight"])
            vid_name_p = f"bg{patch_video_bg.suffix.casefold()}" if patch_video_bg is not None else None
            patched_files, bg_sn = patch_pup_pack_for_scoreview(
                plan.pup_dir,
                topper_custompos=cabinet.pinup_topper_custompos if want_topper_remap else None,
                bg_video_filename=vid_name_p,
                cutout=(cut_x, cut_y, cut_w, cut_h),
                include_displays_pup=not pup_screens.has_displays_pup,
            )
            did_bg_inject = bg_sn is not None and patch_video_bg is not None and vid_name_p is not None
            if patched_files and (want_topper_remap or did_bg_inject):
                pup_dest_dir = dest / "pupvideos" / plan.pup_dir.name
                if did_bg_inject and patch_video_bg is not None and vid_name_p is not None:
                    vid_dest = pup_dest_dir / "FullDMD_VPX109" / vid_name_p
                    if cabinet.force_dmd_ini and vid_dest.is_file() and _media_needs_update(patch_video_bg, vid_dest):
                        _add(plan, "UPDATE", patch_video_bg, vid_dest, "pup_fulldmd", "update FullDMD video background")
                    else:
                        _add(plan, "COPY", patch_video_bg, vid_dest, "pup_fulldmd", "FullDMD video background")
                for fname, fbytes in patched_files.items():
                    fdest = pup_dest_dir / fname
                    if fname == "displays.pup":
                        if cabinet.force_dmd_ini and fdest.is_file():
                            try:
                                changed = fdest.read_bytes() != fbytes
                            except OSError:
                                changed = True
                            act = "UPDATE" if changed else "CREATE"
                        else:
                            act = "CREATE"
                        plan.transfers.append(
                            Transfer(
                                act,
                                None,
                                fdest,
                                "pup_displays",
                                f"ScoreView DMD overlay ({cut_x},{cut_y} {cut_w}x{cut_h})",
                                payload=fbytes,
                            )
                        )
                    else:
                        already_same = False
                        if fdest.is_file():
                            try:
                                already_same = fdest.read_bytes() == fbytes
                            except OSError:
                                already_same = False
                        act = "CREATE" if already_same else "UPDATE"
                        plan.transfers.append(
                            Transfer(
                                act,
                                None,
                                fdest,
                                "pup_fulldmd_cfg",
                                f"patch {fname} for VPX 10.9 ScoreView",
                                payload=fbytes,
                            )
                        )
                _apply_pup_scoreview_ini(
                    "Priority.PUP=40 (PuP-Pack ScoreView)",
                    "Prioritize PuP-Pack on ScoreView",
                    "PuP-Pack",
                )
                pup_video_planned = True
                dmd_ini_handled = True
                notes_bits: list[str] = []
                if want_topper_remap and cabinet.pinup_topper_custompos:
                    notes_bits.append(f"remapped Screen 0 Topper onto ScoreView ({cabinet.pinup_topper_custompos})")
                if did_bg_inject and patch_video_bg is not None:
                    notes_bits.append(f"added FullDMD video {patch_video_bg.name} on Screen {bg_sn}")
                plan.warnings.append(
                    f"patched migrated pupvideos/{plan.pup_dir.name}: "
                    + " & ".join(notes_bits)
                    + f" (Priority.PUP=40; DMD overlay {cut_x},{cut_y} {cut_w}x{cut_h})"
                )

    # Plan optional dual-mode Nixie .nix FullDMD layout (static PNG on direct launch, DMD-only on Popper,
    # or fallback under pup-video for non-ROM tables, static PNG backgrounds, and Backglass-only PuP-Packs)
    nix_planned = False
    if (
        effective_fulldmd in {"nix", "pup-video"}
        and not pup_video_planned
        and not use_b2s_scoreview
        and not use_pup_scoreview
        and not (matched_dmd_ov and matched_dmd_ov.enabled is False)
    ):
        static_img, video_bg, existing_bg_rel = _find_dmd_bg_media()
        nix_bg_rel: str | None = existing_bg_rel
        if static_img is not None:
            # Reuse existing planned media copy if copy_media already scheduled it; else copy just this image.
            existing_media_tr = next(
                (tr for tr in plan.transfers if tr.source is not None and source_key(tr.source) == source_key(static_img)),
                None,
            )
            if existing_media_tr is not None:
                nix_bg_rel = f"./medias/{existing_media_tr.dest.name}"
            else:
                img_dest_name = f"(Nixie) {plan.stem}{static_img.suffix}"
                _add(plan, "COPY", static_img, dest / "medias" / img_dest_name, "nix_bg", "static FullDMD background for .nix")
                nix_bg_rel = f"./medias/{img_dest_name}"
        elif nix_bg_rel is None and video_bg is not None:
            if cabinet.ffmpeg_path:
                png_dest = dest / "medias" / f"(Nixie) {plan.stem}.png"
                plan.transfers.append(
                    Transfer(
                        "EXTRACT",
                        video_bg,
                        png_dest,
                        "nix_bg",
                        f"extract PNG frame from {video_bg.name} via ffmpeg",
                        payload=cabinet.ffmpeg_path.encode("utf-8"),
                    )
                )
                nix_bg_rel = f"./medias/{png_dest.name}"
            else:
                plan.warnings.append(
                    f"Popper DMD media {video_bg.name} is a video; install ffmpeg (or PinUPSystem\\Recordings\\ffmpeg.exe) to extract a static PNG for {plan.stem}.nix"
                )
        if nix_bg_rel is not None:
            canvas_w, canvas_h, def_dx, def_dy, def_dw, def_dh = cabinet.default_dmd_cutout
            cut_x, cut_y, cut_w, cut_h = def_dx, def_dy, def_dw, def_dh
            if matched_sv_plan is not None and matched_sv_plan.status == "migrated" and matched_sv_plan.settings:
                svs = matched_sv_plan.settings
                if "ScoreViewWndX" in svs and "ScoreViewWndY" in svs and "ScoreViewDisplay" not in svs:
                    cut_x = int(svs["ScoreViewWndX"])
                    cut_y = int(svs["ScoreViewWndY"])
                if "ScoreViewWidth" in svs:
                    cut_w = int(svs["ScoreViewWidth"])
                if "ScoreViewHeight" in svs:
                    cut_h = int(svs["ScoreViewHeight"])
            nix_text = render_nix_layout(
                canvas_w,
                canvas_h,
                nix_bg_rel,
                (cut_x, cut_y, cut_w, cut_h),
                table_stem=plan.stem,
            )
            nix_dest = dest / f"{plan.stem}.nix"
            nix_payload = nix_text.encode("utf-8")
            if cabinet.force_dmd_ini and nix_dest.is_file():
                try:
                    same_nix = read_text(nix_dest) == nix_text
                except OSError:
                    same_nix = False
                if not same_nix:
                    plan.transfers.append(
                        Transfer(
                            "UPDATE",
                            None,
                            nix_dest,
                            "nix",
                            f"update FullDMD layout ({cut_x},{cut_y} {cut_w}x{cut_h})",
                            payload=nix_payload,
                        )
                    )
                else:
                    plan.transfers.append(
                        Transfer(
                            "CREATE",
                            None,
                            nix_dest,
                            "nix",
                            f"FullDMD layout ({cut_x},{cut_y} {cut_w}x{cut_h})",
                            payload=nix_payload,
                        )
                    )
            else:
                plan.transfers.append(
                    Transfer(
                        "CREATE",
                        None,
                        nix_dest,
                        "nix",
                        f"FullDMD layout ({cut_x},{cut_y} {cut_w}x{cut_h})",
                        payload=nix_payload,
                    )
                )
            nix_planned = True
            plan.warnings.append(
                f"generated {plan.stem}.nix FullDMD layout (16:9 static background + 4:1 Popper DMD-only; cutout {cut_x},{cut_y} {cut_w}x{cut_h})"
            )

    if not use_pup_scoreview and not b2s_type_b_fullframe and (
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
                # When a FullDMD .nix layout is active AND this override sets a windowed cutout on the
                # DMD monitor, write the windowed cutout into `<TableName>_Popper.ini` so direct launches
                # keep Fullscreen 16:9 (.nix static PNG) while Popper launches use the 4:1 windowed cutout!
                # When a FullDMD video PuP-Pack is planned, `displays.pup` already positions the DMD on
                # the 1920x1080 ScoreView, so no windowed cutout INI override is written.
                is_windowed_cutout = sv.settings.get("ScoreViewFullScreen") == "0" and "ScoreViewDisplay" not in sv.settings
                if not (pup_video_planned and is_windowed_cutout):
                    target_ini = f"{plan.stem}_Popper.ini" if (nix_planned and is_windowed_cutout) else f"{plan.stem}.ini"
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

    if cabinet.migrate_dmd_positions and use_b2s_scoreview and not dmd_ini_handled:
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
                f"{info.dynamic_music} PlayMusic call(s) build the filename in code; "
                f"copied {copied_music} matching audio file(s)"
            )
        else:
            plan.warnings.append(
                f"{info.dynamic_music} PlayMusic call(s) build the filename in code; "
                "no music file was copied"
            )

    for filename in included:
        path = cabinet.scripts.get(filename.casefold())
        if path is not None:
            _add(plan, "COPY", path, dest / "scripts" / path.name, "script")

    _plan_dmd(plan, cabinet, info, script_text)
    _plan_user_files(plan, cabinet, info)
    if cabinet.copy_media:
        _plan_media(plan, cabinet, popper)
    _plan_info(plan, popper)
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
    for name, path in sorted(cabinet.cache.list(plan.vpx.parent).items()):
        if not path.is_file():
            continue
        ext = path.suffix.casefold()
        if ext == ".directb2s" or ext == ".vpx":
            continue
        is_exact_stem = Path(name).stem.casefold() == stem_cf and ext not in skip_exts
        is_b2s_suffixed = name.startswith(b2s_prefix)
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


def _plan_info(plan: TablePlan, popper: PopperRecord | None) -> None:
    """Write ``<TableName>.info`` unless the table already ships one."""

    dest = plan.dest_dir / f"{plan.stem}.info"
    dest_key = str(dest).casefold()
    for transfer in plan.transfers:
        if transfer.kind == "info" or str(transfer.dest).casefold() == dest_key:
            return
    document = build_table_info(popper, plan.stem, plan.rom)
    plan.transfers.append(Transfer("CREATE", None, dest, "info", document))


def _plan_rom(
    plan: TablePlan,
    cabinet: "Cabinet",
    alternate_names: Sequence[str],
    uses_vpinmame: bool = True,
    uses_vpinspa: bool = False,
) -> None:
    assert plan.rom is not None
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
        # One alias file per table. Later lines override earlier ones in PinMAME.
        unique_lines = list(dict.fromkeys(alias_lines))
        alias_text = "\r\n".join(unique_lines) + "\r\n"
        plan.transfers.append(
            Transfer(
                "CREATE",
                None,
                plan.dest_dir / "pinmame" / "alias.txt",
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
        if not note:
            plan.base_rom = rom_zip.stem
        names_for_state.append(rom_zip.stem)
        zip_note = note
        if not chain and rom_zip.stem.casefold() != rom_name.casefold():
            prefix_note = f"PinMAME prefix match for {rom_name}"
            zip_note = f"{note}; {prefix_note}" if note else prefix_note
        _add(plan, "COPY", rom_zip, plan.dest_dir / "pinmame" / "roms" / rom_zip.name, "rom", zip_note)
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


def _plan_color_and_sound(plan: TablePlan, cabinet: "Cabinet") -> None:
    assert plan.rom is not None
    lookup_names = [plan.rom, plan.base_rom or "", *plan.parent_roms]
    sound = lookup_named_dir(cabinet.altsound, *lookup_names)
    if sound is not None:
        _add(
            plan,
            "COPY",
            sound,
            plan.dest_dir / "altsound" / plan.rom,
            "altsound",
            "" if sound.name.casefold() == plan.rom.casefold() else f"from {sound.name}",
        )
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
    if serum:
        _plan_color_files(plan, color, serum + other, plan.dest_dir / "serum" / plan.rom, "serum")
    if vni:
        extras = other if not serum else [path for path in other if path.suffix.casefold() == ".txt"]
        _plan_color_files(plan, color, vni + extras, plan.dest_dir / "vni" / plan.rom, "vni")
    has_unencrypted_vni = any(p.suffix.casefold() in {".vni", ".pal"} for p in vni)
    has_serum_cromc = any(p.suffix.casefold() == ".cromc" for p in serum)
    if serum and not has_serum_cromc and not has_unencrypted_vni:
        legacy_exts = "/".join(sorted({p.suffix for p in serum}))
        plan.warnings.append(
            f"altcolor folder {color.name} only has legacy Serum {legacy_exts} colorization; "
            "VPX 10.9 (libserum 3.0+) requires a .cROMc file (download an updated .cROMc or .pal/.vni pack)"
        )
    if pac and not has_serum_cromc and not has_unencrypted_vni:
        plan.warnings.append(
            f"altcolor folder {color.name} only has encrypted .pac colorization, which VPX 10.9's "
            "native vni plugin does not support (replace with .pal/.vni or Serum .cROMc)"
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


@dataclass
class PupScreensInfo:
    """VPX 10.9 ScoreView & CustomPos inspection summary for a PuP-Pack's ``screens.pup``."""

    has_screens_pup: bool = False
    has_active_scoreview: bool = False
    scoreview_screen_num: int | None = None
    scoreview_is_popup_only: bool = False
    has_active_topper: bool = False
    custompos_issue: str = ""
    has_displays_pup: bool = False


FULLDMD_MODES = ("none", "nix", "pup-video")
FULLDMD_PUP_MARKER = ".vpx109-fulldmd-pup"


def normalize_fulldmd_mode(raw: str | None, *, generate_nix: bool = False) -> str:
    """Normalize a FullDMD background mode string to ``'none'``, ``'nix'``, or ``'pup-video'``."""

    val = (raw or "").strip().casefold()
    if not val:
        return "nix" if generate_nix else "none"
    if val in {"none", "off", "false", "0"}:
        return "none"
    if val in {"nix", "static", "png"}:
        return "nix"
    if val in {"pup-video", "pup_video", "pup", "video", "animated"}:
        return "pup-video"
    return "nix" if generate_nix else "none"


def render_pup_displays_json(cutout: tuple[int, int, int, int]) -> str:
    """Render a VPX 10.9 ``displays.pup`` JSON file placing the default DMD over ScoreView."""

    x, y, w, h = cutout
    payload = {
        "Displays": [
            {
                "Target": "ScoreView",
                "X": int(x),
                "Y": int(y),
                "W": int(w),
                "H": int(h),
            }
        ]
    }
    return json.dumps(payload, indent=4) + "\n"


def render_fulldmd_pup_files(
    video_filename: str, cutout: tuple[int, int, int, int]
) -> dict[str, bytes]:
    """Render minimal FullDMD background PuP-Pack CSVs + ``displays.pup`` + cleanup marker."""

    screens = (
        "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
        "5,FullDMD,FullDMD," + video_filename + ",1,ForceBack,,\r\n"
    ).encode("utf-8")
    playlists = (
        "ScreenNum,Folder,Descript,AlphaSort,RestSeconds,Volume,Priority,Function\r\n"
        "5,FullDMD,FullDMD,1,0,0,1,0\r\n"
    ).encode("utf-8")
    triggers = (
        "ID,Active,Descript,Trigger,ScreenNum,PlayList,PlayFile,Volume,Priority,Length,Counter,RestSeconds,Loop,Defaults\r\n"
        "1,1,FullDMD BG,D0,5,FullDMD," + video_filename + ",0,1,,,,SetBG,0\r\n"
    ).encode("utf-8")
    displays = render_pup_displays_json(cutout).encode("utf-8")
    marker = (
        b"Generated by vpx109-migrator (FullDMD video background).\n"
        b"Safe to remove when switching FullDMD mode to Static PNG or Off.\n"
    )
    return {
        "screens.pup": screens,
        "playlists.pup": playlists,
        "triggers.pup": triggers,
        "displays.pup": displays,
        FULLDMD_PUP_MARKER: marker,
    }


def inspect_pup_screens(pup_dir: Path) -> PupScreensInfo:
    """Inspect ``screens.pup`` (and ``displays.pup``) for VPX 10.9 ScoreView ownership & CustomPos issues."""

    info = PupScreensInfo(
        has_displays_pup=_find_child_ci(pup_dir, "displays.pup", want_dir=False) is not None
    )
    screens_path = _find_child_ci(pup_dir, "screens.pup", want_dir=False)
    if screens_path is None:
        return info
    info.has_screens_pup = True
    # sn -> (active_cf, parent_sn_or_None)
    screens: dict[int, tuple[str, int | None]] = {}
    try:
        text = read_text(screens_path)
    except OSError:
        return info
    rows = list(csv.reader(text.splitlines()))
    for row in rows[1:]:
        if len(row) < 6:
            continue
        raw_num = row[0].strip()
        if not raw_num.isdigit():
            continue
        sn = int(raw_num)
        active = row[5].strip().casefold()
        cpos = row[7].strip() if len(row) > 7 else ""
        src_tok = cpos.split(",", 1)[0].strip() if cpos else ""
        src = int(src_tok) if src_tok.isdigit() else None
        parent = src if (src is not None and src != sn) else None
        screens[sn] = (active, parent)

    def _is_visual_active(act: str) -> bool:
        return act not in {"", "off", "musiconly"}

    # 1. Detect CustomPos cycles (e.g. eatpm_l4_pup Screen 5 <-> Screen 2), which VPX 10.9 rejects
    for sn in sorted(screens):
        visited: list[int] = []
        cur: int | None = sn
        while cur is not None and cur in screens:
            if cur in visited:
                cycle = visited[visited.index(cur) :] + [cur]
                info.custompos_issue = (
                    f"pupvideos/{pup_dir.name}/screens.pup has a CustomPos cycle "
                    f"(screens {' -> '.join(str(x) for x in cycle)}); VPX 10.9's PUP plugin "
                    "rejects cyclic CustomPos and may not render ScoreView videos"
                )
                break
            visited.append(cur)
            cur = screens[cur][1]
        if info.custompos_issue:
            break

    # 2. Detect Screen 5 remapped onto Backglass (2/6) while active child screens target Screen 5
    if not info.custompos_issue and 5 in screens and screens[5][1] in {2, 6}:
        children_on_5 = [
            sn
            for sn, (act, parent) in screens.items()
            if sn != 5 and parent == 5 and _is_visual_active(act)
        ]
        if children_on_5:
            info.custompos_issue = (
                f"pupvideos/{pup_dir.name}/screens.pup positions Screen 5 onto Backglass while "
                f"active FullDMD child screen(s) ({', '.join(str(s) for s in sorted(children_on_5))}) "
                "target Screen 5; VPX 10.9's PUP plugin will not render ScoreView"
            )

    # 3. Check whether PUP has a valid active ScoreView root (Screen 5 preferred, else Screen 1),
    # including packs whose Screen 5 row is 'off' while active child screens target Screen 5 (e.g. taf_L7_bw).
    if not info.custompos_issue:
        for sv_id in (5, 1):
            direct_active = False
            remapped_away = False
            if sv_id in screens:
                act, parent = screens[sv_id]
                remapped_away = parent is not None
                direct_active = (not remapped_away) and _is_visual_active(act)
            if direct_active:
                info.has_active_scoreview = True
                info.scoreview_screen_num = sv_id
                if sv_id == 1 and screens[sv_id][0] in {"forcepop", "forcepopback"}:
                    info.scoreview_is_popup_only = True
                break
            if not remapped_away:
                has_active_child = any(
                    sn != sv_id and parent == sv_id and _is_visual_active(act)
                    for sn, (act, parent) in screens.items()
                )
                if has_active_child:
                    info.has_active_scoreview = True
                    info.scoreview_screen_num = sv_id
                    break

    # 4. Check whether Screen 0 (Topper) is visually active and not already remapped via CustomPos
    if 0 in screens:
        t_act, t_parent = screens[0]
        if t_parent is None and _is_visual_active(t_act):
            info.has_active_topper = True
    return info


def _csv_dump_bytes(rows: Sequence[Sequence[str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    for row in rows:
        writer.writerow(row)
    return buf.getvalue().encode("utf-8")


def patch_pup_pack_for_scoreview(
    pup_dir: Path,
    *,
    topper_custompos: str | None = None,
    bg_video_filename: str | None = None,
    cutout: tuple[int, int, int, int],
    include_displays_pup: bool = True,
) -> tuple[dict[str, bytes], int | None]:
    """Build patched PuP-Pack CSVs (and ``displays.pup``) for a migrated 10.9 PuP-Pack copy.

    - If ``topper_custompos`` is provided, remaps Screen 0 (Topper) onto ScoreView (Screen 5)
      using the cabinet's ``PinUpPlayer.ini`` coordinates so 3-screen cabinets render Topper videos
      above the DMD without a separate 4th display.
    - If ``bg_video_filename`` is provided, injects a looping ``FullDMD_VPX109`` background screen
      on Screen 5 (if free/off) or an unused high screen number (19..7) targeting Screen 5, along
      with matching ``playlists.pup`` and ``triggers.pup`` entries.
    """

    screens_path = _find_child_ci(pup_dir, "screens.pup", want_dir=False)
    if screens_path is None:
        return {}, None
    try:
        screen_rows = list(csv.reader(read_text(screens_path).splitlines()))
    except OSError:
        return {}, None
    if not screen_rows:
        return {}, None

    header = list(screen_rows[0])
    while len(header) < 8:
        defaults = ["ScreenNum", "ScreenDes", "PlayList", "PlayFile", "Loopit", "Active", "Priority", "CustomPos"]
        header.append(defaults[len(header)])
    body = [list(r) + [""] * max(0, len(header) - len(r)) for r in screen_rows[1:] if any(c.strip() for c in r)]

    def _is_vis(act: str) -> bool:
        return act.strip().casefold() not in {"", "off", "musiconly"}

    row_by_sn: dict[int, list[str]] = {}
    for r in body:
        tok = r[0].strip()
        if tok.isdigit():
            row_by_sn[int(tok)] = r

    # Inspect triggers.pup to avoid reusing a screen number referenced by existing triggers
    triggers_path = _find_child_ci(pup_dir, "triggers.pup", want_dir=False)
    trigger_rows: list[list[str]] = []
    triggered_screens: set[int] = set()
    max_trig_id = 0
    if triggers_path is not None:
        try:
            trigger_rows = [r for r in csv.reader(read_text(triggers_path).splitlines()) if any(c.strip() for c in r)]
        except OSError:
            trigger_rows = []
    for tr in trigger_rows[1:]:
        if len(tr) >= 1 and tr[0].strip().isdigit():
            max_trig_id = max(max_trig_id, int(tr[0].strip()))
        if len(tr) >= 5 and tr[4].strip().isdigit():
            triggered_screens.add(int(tr[4].strip()))

    bg_sn: int | None = None
    if bg_video_filename:
        s5 = row_by_sn.get(5)
        s5_cpos = s5[7].strip() if (s5 is not None and len(s5) > 7) else ""
        s5_src = s5_cpos.split(",", 1)[0].strip() if s5_cpos else ""
        s5_remapped = s5_src.isdigit() and int(s5_src) != 5
        if s5 is None or (not s5_remapped and not _is_vis(s5[5]) and 5 not in triggered_screens):
            bg_sn = 5
        else:
            for cand in range(19, 6, -1):
                cr = row_by_sn.get(cand)
                if cand in triggered_screens:
                    continue
                if cr is None or not _is_vis(cr[5]):
                    bg_sn = cand
                    break

    modified_screens = False
    if topper_custompos and 0 in row_by_sn:
        r0 = row_by_sn[0]
        r0[7] = topper_custompos
        if bg_sn is not None and r0[5].strip().casefold() in {"show", "forceback"}:
            r0[5] = "ForceOn"
        modified_screens = True

    patched: dict[str, bytes] = {}
    if bg_sn is not None and bg_video_filename:
        bg_cpos = "" if bg_sn == 5 else "5,0,0,100,100"
        bg_row = [str(bg_sn), "FullDMD", "FullDMD_VPX109", bg_video_filename, "1", "ForceBack", "", bg_cpos]
        if len(header) > 8:
            bg_row.extend([""] * (len(header) - 8))
        if bg_sn in row_by_sn:
            target_r = row_by_sn[bg_sn]
            target_r[: len(bg_row)] = bg_row
        else:
            body.append(bg_row)
            row_by_sn[bg_sn] = bg_row
        modified_screens = True

        # Patch playlists.pup
        pl_path = _find_child_ci(pup_dir, "playlists.pup", want_dir=False)
        pl_rows: list[list[str]] = []
        if pl_path is not None:
            try:
                pl_rows = [r for r in csv.reader(read_text(pl_path).splitlines()) if any(c.strip() for c in r)]
            except OSError:
                pl_rows = []
        if not pl_rows:
            pl_rows = [["ScreenNum", "Folder", "Descript", "AlphaSort", "RestSeconds", "Volume", "Priority", "Function"]]
        has_pl = any(len(r) >= 2 and r[1].strip().casefold() == "fulldmd_vpx109" for r in pl_rows[1:])
        if not has_pl:
            pl_len = max(7, len(pl_rows[0]))
            new_pl = [str(bg_sn), "FullDMD_VPX109", "FullDMD Background", "1", "0", "0", "1", "0"][:pl_len]
            if len(new_pl) < pl_len:
                new_pl.extend([""] * (pl_len - len(new_pl)))
            pl_rows.append(new_pl)
        patched[pl_path.name if pl_path is not None else "playlists.pup"] = _csv_dump_bytes(pl_rows)

        # Patch triggers.pup
        if not trigger_rows:
            trigger_rows = [
                [
                    "ID", "Active", "Descript", "Trigger", "ScreenNum", "PlayList",
                    "PlayFile", "Volume", "Priority", "Length", "Counter", "RestSeconds", "Loop", "Defaults",
                ]
            ]
        has_tr = any(len(r) >= 6 and r[5].strip().casefold() == "fulldmd_vpx109" for r in trigger_rows[1:])
        if not has_tr:
            tr_len = max(14, len(trigger_rows[0]))
            new_tr = [
                str(max_trig_id + 1), "1", "FullDMD BG", "D0", str(bg_sn),
                "FullDMD_VPX109", bg_video_filename, "0", "1", "", "", "", "SetBG", "0",
            ][:tr_len]
            if len(new_tr) < tr_len:
                new_tr.extend([""] * (tr_len - len(new_tr)))
            trigger_rows.append(new_tr)
        patched[triggers_path.name if triggers_path is not None else "triggers.pup"] = _csv_dump_bytes(trigger_rows)

    if modified_screens:
        patched[screens_path.name] = _csv_dump_bytes([header, *body])
        if include_displays_pup:
            patched["displays.pup"] = render_pup_displays_json(cutout).encode("utf-8")
    return patched, bg_sn


_PUP_PLACEHOLDER_FILES = frozenset({"thumbs.db", "desktop.ini", ".ds_store", "puphidenext.txt"})


def _dir_has_real_files(
    path: Path, *, ignore_names: frozenset[str] = _PUP_PLACEHOLDER_FILES
) -> bool:
    """Return True if *path* contains at least one real file (ignoring OS junk / PuP placeholders)."""

    if not path.is_dir():
        return False
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            if entry.name.casefold() not in ignore_names:
                                return True
                    except OSError:
                        continue
        except OSError:
            continue
    return False


def _plan_pup(plan: TablePlan, cabinet: "Cabinet") -> None:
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
    _add(plan, "COPY", folder, plan.dest_dir / "pupvideos" / folder.name, "pup")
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
                _add(plan, "UPDATE", path, dest_path, "media", "updated in Popper")
            else:
                _add(plan, "COPY", path, dest_path, "media")
            found_types.add(label)
    for required in ("Backglass", "Playfield", "Wheel"):
        if required not in found_types:
            plan.missing.append(f"Popper {required}")


def apply_share_policy(
    plans: Sequence[TablePlan], move: bool, hardlink: bool = False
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
            if transfer.source is None or transfer.action in {"CREATE", "UPDATE", "EXTRACT", "REMOVE"}:
                continue
            shared = counts.get(source_key(transfer.source), 0) > 1
            transfer.shared = shared
            if hardlink and transfer.kind not in MUTABLE_KINDS:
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
        skip_stems=(
            (ignore_keys(emulator.ignore_file_scan) if emulator else set())
            | (
                getattr(args, "_config_overrides", ConfigOverrides()).exclude
                if isinstance(getattr(args, "_config_overrides", None), ConfigOverrides)
                else set()
            )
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
    vpx109_ini_check: Vpx109IniCheckResult | None = None
    vpm_rom_registry: dict[str, VpmRegistryOverride] = field(default_factory=dict)
    vpreg_storages: dict[str, tuple[str, dict[str, bytes]]] = field(default_factory=dict)
    pup_audio_cache: dict[str, set[str]] = field(default_factory=dict)
    rom_overrides: dict[str, str] = field(default_factory=dict)
    pup_overrides: dict[str, str] = field(default_factory=dict)
    copy_media: bool = True
    update_media: bool = False
    prefer_vpxtool: bool = False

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
        fulldmd_mode = normalize_fulldmd_mode(
            getattr(args, "fulldmd_mode", None),
            generate_nix=bool(getattr(args, "generate_nix", False)),
        )
        gen_nix = fulldmd_mode in {"nix", "pup-video"}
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
        if gen_nix and not media_only:
            ffmpeg_bin = find_ffmpeg(
                pup_root=layout.pup_root,
                media_root=layout.media_root,
                vpx_root=layout.vpx_root,
                scan_root=Path(args.scan_root) if getattr(args, "scan_root", None) else None,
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
            )
        )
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
            vpx109_ini_check=vpx109_ini_res,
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
            update_media=bool(getattr(args, "update_media", False)),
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
            merged_json, changed = merge_table_info(existing_text, popper, plan.stem, rom_val)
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
            document = build_table_info(popper, plan.stem, rom_val)
            plan.transfers.append(Transfer("CREATE", None, info_dest, "info", document))
    return plan


def discover_tables(
    cabinet: Cabinet,
    include_tests: bool,
    skip_stems: set[str],
    recursive: bool = False,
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
    if include_tests:
        return tables, 0
    kept = [path for path in tables if not ignored_table(path, skip_stems)]
    return kept, len(tables) - len(kept)


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.migrate_tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def execute_transfer(transfer: Transfer, dry_run: bool) -> str:
    if transfer.action == "REMOVE":
        if dry_run:
            return "planned"
        if not transfer.dest.exists():
            return "skipped-missing"
        if (
            transfer.kind == "pup_displays_cleanup"
            and transfer.dest.is_file()
            and transfer.dest.name.casefold() == "displays.pup"
        ):
            transfer.dest.unlink()
            return "removed"
        is_marked_fulldmd_pup = (
            transfer.kind == "pup_fulldmd_cleanup"
            and transfer.dest.is_dir()
            and (transfer.dest / FULLDMD_PUP_MARKER).is_file()
        )
        if not is_marked_fulldmd_pup and (not transfer.dest.is_dir() or _dir_has_real_files(transfer.dest)):
            return "skipped-not-empty"
        shutil.rmtree(transfer.dest)
        parent = transfer.dest.parent
        if parent.name.casefold() == "pupvideos" and parent.is_dir():
            try:
                has_subdirs = any(e.is_dir(follow_symlinks=False) for e in os.scandir(parent))
            except OSError:
                has_subdirs = True
            if not has_subdirs and not _dir_has_real_files(parent):
                shutil.rmtree(parent)
        return "removed"
    if transfer.action == "EXTRACT":
        if dry_run:
            return "planned"
        transfer.dest.parent.mkdir(parents=True, exist_ok=True)
        if transfer.dest.exists():
            return "skipped-exists"
        if transfer.source is None or transfer.payload is None:
            return "skipped"
        ffmpeg_bin = transfer.payload.decode("utf-8", errors="replace")
        extract_video_frame(ffmpeg_bin, transfer.source, transfer.dest)
        return "created"
    if transfer.action == "UPDATE":
        if dry_run:
            return "planned"
        transfer.dest.parent.mkdir(parents=True, exist_ok=True)
        if transfer.merge_sections:
            merged = read_text(transfer.dest) if transfer.dest.is_file() else None
            for sec, updates, comment in transfer.merge_sections:
                merged = merge_ini_section(merged, sec, updates, header_comment=comment)
            _atomic_write_bytes(transfer.dest, (merged or "").encode("utf-8"))
            return "updated"
        if transfer.kind == "directb2s_overlay" and transfer.payload is not None:
            patch_directb2s_scoreview_overlay(transfer.dest, transfer.payload)
            return "updated"
        if transfer.payload is not None:
            _atomic_write_bytes(transfer.dest, transfer.payload)
            return "updated"
        if transfer.source is not None and transfer.source.is_file():
            tmp = transfer.dest.with_name(f".{transfer.dest.name}.migrate_tmp")
            try:
                shutil.copy2(transfer.source, tmp)
                os.replace(tmp, transfer.dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            return "updated"
        return "skipped"
    if transfer.action == "CREATE":
        if dry_run:
            return "planned"
        transfer.dest.parent.mkdir(parents=True, exist_ok=True)
        if transfer.dest.exists():
            return "skipped-exists"
        if transfer.kind == "alias":
            _atomic_write_bytes(transfer.dest, transfer.note.encode("ascii", errors="replace"))
            return "created"
        if transfer.kind == "info":
            _atomic_write_bytes(transfer.dest, transfer.note.encode("utf-8"))
            return "created"
        if transfer.kind == "vpreg":
            data = transfer.payload if transfer.payload is not None else empty_compound_file()
            _atomic_write_bytes(transfer.dest, data)
            return "created"
        if transfer.kind in {"ini", "nix", "pup_displays", "pup_fulldmd_cfg", "b2s_overlay_meta"} and transfer.payload is not None:
            _atomic_write_bytes(transfer.dest, transfer.payload)
            return "created"
        return "skipped"
    assert transfer.source is not None
    source = transfer.source
    dest = transfer.dest
    if dry_run:
        return "planned"
    if source.is_dir():
        return _transfer_tree(source, dest, transfer.action)
    return _transfer_file(source, dest, transfer.action)


def _transfer_file(source: Path, dest: Path, action: str) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        try:
            same = dest.stat().st_size == source.stat().st_size
        except OSError:
            same = False
        return "skipped-same-size" if same else "skipped-exists"
    if action == "MOVE":
        shutil.move(str(source), str(dest))
        return "moved"
    if action == "LINK":
        try:
            os.link(source, dest)
            return "hardlinked"
        except OSError:
            pass  # Cross-volume or unsupported filesystem; fall back to atomic copy.
    tmp = dest.with_name(f".{dest.name}.migrate_tmp")
    try:
        shutil.copy2(source, tmp)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return "copied"


def _transfer_tree(source: Path, dest: Path, action: str) -> str:
    if action == "MOVE":
        if dest.exists():
            return "skipped-exists"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
        return "moved"
    file_action = "LINK" if action == "LINK" else "COPY"
    result = "hardlinked" if file_action == "LINK" else "copied"
    for directory, _dirs, files in os.walk(source):
        relative = Path(directory).relative_to(source)
        target_dir = dest / relative
        target_dir.mkdir(parents=True, exist_ok=True)
        for filename in files:
            status = _transfer_file(Path(directory) / filename, target_dir / filename, file_action)
            if status == "copied" and result == "hardlinked":
                result = "copied"
            elif status.startswith("skipped") and result in {"copied", "hardlinked"}:
                result = status
    return result


def path_size(path: Path, cancel_check: Any = None) -> int:
    """Measure file or recursive directory size using fast ``os.scandir`` traversal."""

    try:
        st = path.stat()
    except OSError:
        return 0
    if not os.path.isdir(path):
        return st.st_size
    total = 0
    stack: list[str] = [str(path)]
    while stack:
        if cancel_check is not None and cancel_check():
            return total
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{size} B"


def transfer_mode(plan: TablePlan) -> str:
    actions = {item.action for item in plan.transfers if item.action in {"COPY", "MOVE", "LINK"}}
    if len(actions) == 1:
        return next(iter(actions))
    if len(actions) > 1:
        return "MIXED"
    return "COPY"


def _transfer_create_size(transfer: Transfer) -> int:
    if transfer.kind == "vpreg":
        if transfer.payload is not None:
            return len(transfer.payload)
        return len(empty_compound_file())
    if transfer.kind == "info":
        if transfer.payload is not None:
            return len(transfer.payload)
        return len(transfer.note.encode("utf-8"))
    if transfer.kind == "alias":
        return len(transfer.note.encode("ascii", errors="replace"))
    if transfer.action == "EXTRACT":
        return 262144  # Estimated ~256 KB PNG extracted frame
    if transfer.kind in {"ini", "nix", "pup_displays", "pup_fulldmd_cfg"} and transfer.payload is not None:
        return len(transfer.payload)
    return 0


def _cached_path_size(
    path: Path,
    shared_size_cache: dict[tuple[str, int], int] | None = None,
    cancel_check: Any = None,
) -> int:
    try:
        st = path.stat()
    except OSError:
        return 0
    if not os.path.isdir(path):
        return st.st_size
    cache_key = (source_key(path), st.st_mtime_ns)
    if shared_size_cache is not None:
        hit = shared_size_cache.get(cache_key)
        if hit is not None:
            return hit
    measured = path_size(path, cancel_check=cancel_check)
    if shared_size_cache is not None and not (cancel_check is not None and cancel_check()):
        shared_size_cache[cache_key] = measured
    return measured


def compute_size_estimates(
    plans: Sequence[TablePlan],
    move: bool = False,
    hardlink: bool = False,
    *,
    reuse_existing: bool = False,
    progress_cb: Any = None,
    cancel_check: Any = None,
    shared_size_cache: dict[tuple[str, int], int] | None = None,
    workers: int = 4,
) -> SizeEstimate:
    """Populate per-transfer and per-table byte sizes and compute mode-aware totals.

    Caches ``path_size`` per unique source path (and optionally across rescans
    by ``(path, mtime_ns)`` in ``shared_size_cache``) and measures distinct
    directories in parallel for faster scans. When ``reuse_existing`` is True,
    reuses already-measured ``transfer.size_bytes`` values in milliseconds.
    """

    mode_label = "hardlink" if hardlink else ("move" if move else "copy")
    estimate = SizeEstimate(mode_label=mode_label)
    size_cache: dict[str, int] = {}
    selected_plans = [plan for plan in plans if plan.selected]
    total_selected = len(selected_plans)

    # Pre-measure unique source paths in parallel when not reusing existing sizes.
    if not reuse_existing and selected_plans:
        unique_paths: dict[str, tuple[Path, str]] = {}
        for plan in selected_plans:
            for transfer in plan.transfers:
                if transfer.source is not None:
                    skey = source_key(transfer.source)
                    if skey not in unique_paths:
                        unique_paths[skey] = (transfer.source, plan.stem)
        total_unique = len(unique_paths)
        if workers > 1 and total_unique > 8:
            done_count = 0
            running_bytes = 0
            items_list = list(unique_paths.items())
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {
                    pool.submit(
                        _cached_path_size, path, shared_size_cache, cancel_check
                    ): (skey, stem)
                    for skey, (path, stem) in items_list
                }
                for fut in concurrent.futures.as_completed(future_map):
                    if cancel_check is not None and cancel_check():
                        for pending in future_map:
                            pending.cancel()
                        return estimate
                    skey, stem = future_map[fut]
                    try:
                        sz = fut.result()
                    except Exception:
                        sz = 0
                    size_cache[skey] = sz
                    running_bytes += sz
                    done_count += 1
                    if progress_cb is not None and (done_count % 5 == 0 or done_count == total_unique):
                        progress_cb(done_count, total_unique, stem, running_bytes)

    for idx, plan in enumerate(selected_plans, start=1):
        if cancel_check is not None and cancel_check():
            return estimate
        if progress_cb is not None and not size_cache:
            progress_cb(idx, total_selected, plan.stem, estimate.total_bytes)
        table_total = 0
        table_new = 0
        dest_dir_exists = plan.dest_dir.is_dir()
        for transfer in plan.transfers:
            if reuse_existing and transfer.size_bytes:
                size = transfer.size_bytes
            elif transfer.source is None or transfer.action == "EXTRACT":
                size = _transfer_create_size(transfer)
            else:
                skey = source_key(transfer.source)
                cached = size_cache.get(skey)
                if cached is None:
                    cached = _cached_path_size(
                        transfer.source, shared_size_cache, cancel_check=cancel_check
                    )
                    if cancel_check is not None and cancel_check():
                        return estimate
                    size_cache[skey] = cached
                size = cached
            transfer.size_bytes = size
            exists_in_dest = (
                dest_dir_exists
                and transfer.action not in {"UPDATE", "REMOVE"}
                and transfer.dest.exists()
            )
            transfer.already_exists = exists_in_dest
            table_total += size
            estimate.total_bytes += size
            if exists_in_dest:
                continue
            if transfer.action == "COPY":
                estimate.copy_bytes += size
                table_new += size
            elif transfer.action == "MOVE":
                estimate.move_bytes += size
            elif transfer.action == "LINK":
                estimate.link_bytes += size
            elif transfer.action in {"CREATE", "UPDATE", "EXTRACT"}:
                estimate.create_bytes += size
                table_new += size
        plan.size_bytes = table_total
        plan.new_disk_bytes = table_new
    return estimate


ACTION_WARNING_MARKERS = (
    "VPinSPA",
    ".pac",
    "requires a .cROMc",
    "screens.pup",
    "DmdDevice.ini has",
    "DmdDevice.ini override needs",
    "B2STableSettings.xml; review",
    "Popper AltRunMode",
    "Popper custom launch",
    "VPinMAME registry has",
    "legacy B2S .res",
    "no music file was copied",
    "no .cROMc/.cRZ/.vni/.pal/.pac files",
    "no .cRZ/.vni/.pal/.pac files",
    "cfb reader failed",
    "no script found",
    "scan failed",
    "transfer failed",
    "created empty",
)


def classify_warning(message: str) -> str:
    """Classify a warning string as ``'action'`` (needs user review/fix) or ``'info'`` (FYI)."""

    if any(marker in message for marker in ACTION_WARNING_MARKERS):
        return "action"
    return "info"


def split_warnings(warnings: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split a table's warnings into ``(action_items, info_notes)``."""

    actions: list[str] = []
    infos: list[str] = []
    for msg in warnings:
        if classify_warning(msg) == "action":
            actions.append(msg)
        else:
            infos.append(msg)
    return actions, infos


def detect_existing_migrations(
    plans: Sequence[TablePlan], *, media_only: bool = False
) -> tuple[set[str], dict[str, int]]:
    """Inspect destination table folders to detect already-migrated and partial tables.

    Returns ``(already_migrated_stems, partial_new_counts)`` where
    ``already_migrated_stems`` have every planned destination file present on
    disk, and ``partial_new_counts`` maps tables already in destination to the
    number of new transfers not yet copied there.
    """

    already_migrated: set[str] = set()
    partial_new: dict[str, int] = {}
    for plan in plans:
        if not plan.transfers or not plan.dest_dir.is_dir():
            continue
        if not media_only and not (plan.dest_dir / plan.vpx.name).is_file():
            continue
        missing_dest = sum(
            1
            for tr in plan.transfers
            if tr.action in {"UPDATE", "REMOVE"} or not tr.dest.exists()
        )
        if missing_dest == 0:
            already_migrated.add(plan.stem)
        else:
            partial_new[plan.stem] = missing_dest
    return already_migrated, partial_new


def archive_existing_report(path: Path) -> Path | None:
    """If ``path`` already exists, rename it with a timestamp so prior reports are never lost."""

    if not path.is_file():
        return None
    try:
        stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d_%H%M%S")
    except OSError:
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    candidate = path.with_name(f"{path.stem}_{stamp}{path.suffix}")
    counter = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{stamp}_{counter}{path.suffix}")
        counter += 1
    try:
        path.rename(candidate)
        return candidate
    except OSError:
        return None


def write_report(plans: Sequence[TablePlan], report: Path, dry_run: bool) -> None:
    report.parent.mkdir(parents=True, exist_ok=True)
    with report.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "table",
                "mode",
                "transfer_mode",
                "size",
                "size_bytes",
                "estimated_new_disk_bytes",
                "detected_rom",
                "rom_source",
                "resolved_base_rom",
                "parent_roms",
                "alternate_roms",
                "pup_pack",
                "transferred_items",
                "shared_asset_overrides",
                "action_items",
                "info_notes",
                "missing",
            ],
        )
        writer.writeheader()
        for plan in plans:
            items = []
            for transfer in plan.transfers:
                relative = transfer.dest.relative_to(plan.dest_dir).as_posix()
                if transfer.kind == "info":
                    note = " (from Popper)" if plan.used_popper else " (generated)"
                elif transfer.note and transfer.kind != "alias":
                    note = f" ({transfer.note})"
                else:
                    note = ""
                items.append(f"{transfer.action} {relative}{note}")
            actions, infos = split_warnings(plan.warnings)
            writer.writerow(
                {
                    "table": plan.stem,
                    "mode": "DRY-RUN" if dry_run or not plan.selected else "EXECUTE",
                    "transfer_mode": transfer_mode(plan),
                    "size": format_bytes(plan.size_bytes),
                    "size_bytes": plan.size_bytes,
                    "estimated_new_disk_bytes": plan.new_disk_bytes,
                    "detected_rom": plan.rom or "",
                    "rom_source": plan.rom_source,
                    "resolved_base_rom": plan.base_rom or "",
                    "parent_roms": " ".join(plan.parent_roms),
                    "alternate_roms": " ".join(plan.alternate_roms),
                    "pup_pack": plan.pup_pack or "",
                    "transferred_items": "; ".join(items),
                    "shared_asset_overrides": "; ".join(plan.shared_overrides),
                    "action_items": " | ".join(actions),
                    "info_notes": " | ".join(infos),
                    "missing": " | ".join(plan.missing),
                }
            )


def write_html_report(
    plans: Sequence[TablePlan],
    html_path: Path,
    dry_run: bool,
    size_estimate: SizeEstimate | int,
    dest_tables: Path | None = None,
    *,
    dmd_global: str | None = None,
    screenres: str | None = None,
    dof_check: DofCheckResult | None = None,
    vpx109_ini_check: Vpx109IniCheckResult | None = None,
    migrated_stems: set[str] | None = None,
    partial_new_counts: dict[str, int] | None = None,
    orphans: Sequence[str] | None = None,
) -> None:
    """Write a self-contained, offline HTML report with Action vs Info separation and checklist."""

    if isinstance(size_estimate, int):
        size_estimate = SizeEstimate(
            total_bytes=size_estimate, copy_bytes=size_estimate, mode_label="copy"
        )
    html_path.parent.mkdir(parents=True, exist_ok=True)
    esc = html.escape
    total_tables = len(plans)
    CONFIG_OVERRIDE_MARKERS = (
        "DmdDevice.ini has",
        "DmdDevice.ini override needs",
        "B2STableSettings.xml; review",
        "Popper AltRunMode",
        "Popper custom launch",
        "VPinMAME registry has",
        "legacy B2S .res",
    )

    action_tables = 0
    info_tables = 0
    missing_rom_tables = 0
    missing_b2s_tables = 0
    pac_tables = 0
    vpinspa_tables = 0
    dyn_music_tables = 0
    config_override_tables = 0
    split_vpreg_tables = 0
    error_tables = 0
    migrated_set = migrated_stems or set()
    partial_map = partial_new_counts or {}
    migrated_tables = 0
    pending_tables = 0

    mode_label = "DRY-RUN" if dry_run else "EXECUTE"
    xfer_mode_label = size_estimate.mode_label.upper()
    same_drive_est = size_estimate.estimated_new_same_drive
    cross_drive_est = size_estimate.estimated_new_cross_drive
    if size_estimate.mode_label == "copy":
        space_sub = f"Mode: {xfer_mode_label} &middot; Estimated disk space: {esc(format_bytes(same_drive_est))}"
        est_card_lbl = f"Est. Disk Space ({xfer_mode_label})"
    else:
        space_sub = (
            f"Mode: {xfer_mode_label} &middot; Total footprint: {esc(format_bytes(cross_drive_est))} "
            f"&middot; Est. new space (same drive): {esc(format_bytes(same_drive_est))}"
        )
        est_card_lbl = f"Est. New Space ({xfer_mode_label}, same drive)"

    rows_html: list[str] = []
    for plan in plans:
        actions, infos = split_warnings(plan.warnings)
        tags: list[str] = []
        is_migrated = plan.stem in migrated_set
        partial_cnt = partial_map.get(plan.stem, 0)
        if is_migrated:
            tags.append("migrated")
            migrated_tables += 1
        else:
            tags.append("pending")
            pending_tables += 1
        if actions or plan.error:
            tags.append("action-needed")
            action_tables += 1
        if infos:
            tags.append("info-notes")
            info_tables += 1
        if any(m.startswith("ROM ") for m in plan.missing):
            tags.append("missing-rom")
            missing_rom_tables += 1
        if "directb2s" in plan.missing:
            tags.append("missing-b2s")
            missing_b2s_tables += 1
        if any(".pac" in w for w in plan.warnings):
            tags.append("pac")
            pac_tables += 1
        if any("VPinSPA" in w for w in plan.warnings):
            tags.append("vpinspa")
            vpinspa_tables += 1
        if any("PlayMusic" in w for w in plan.warnings):
            tags.append("dyn-music")
            dyn_music_tables += 1
        if any(any(m in w for m in CONFIG_OVERRIDE_MARKERS) for w in plan.warnings):
            tags.append("config-override")
            config_override_tables += 1
        vpreg_tr = next((t for t in plan.transfers if t.kind == "vpreg"), None)
        vpreg_badge = "empty"
        if vpreg_tr is not None:
            if "split from" in vpreg_tr.note:
                tags.append("split-vpreg")
                vpreg_badge = "split"
                split_vpreg_tables += 1
            elif "shared" in vpreg_tr.note:
                vpreg_badge = "shared"
        if plan.error or any(t.status == "error" for t in plan.transfers):
            tags.append("errors")
            error_tables += 1

        rom_bits: list[str] = []
        if plan.rom:
            rom_bits.append(f"<code>{esc(plan.rom)}</code>")
            if plan.rom_source == "non-ROM (Original/EM)":
                rom_bits.append("<div class='sub'>non-ROM (Original/EM)</div>")
            elif plan.base_rom and plan.base_rom.casefold() != plan.rom.casefold():
                rom_bits.append(f"&rarr; <code>{esc(plan.base_rom)}</code>")
        else:
            rom_bits.append("<span class='muted'>(none)</span>")
        if plan.parent_roms:
            rom_bits.append(
                "<div class='sub'>parents: "
                + ", ".join(f"<code>{esc(p)}</code>" for p in plan.parent_roms)
                + "</div>"
            )
        if plan.alternate_roms:
            rom_bits.append(
                "<div class='sub'>alternates: "
                + ", ".join(f"<code>{esc(a)}</code>" for a in plan.alternate_roms)
                + "</div>"
            )

        action_cards: list[str] = []
        if plan.error:
            action_cards.append(
                f"<div class='msg msg-err'><span class='tag tag-err'>ERROR</span>"
                f"<span>{esc(plan.error)}</span></div>"
            )
        for msg in actions:
            action_cards.append(
                f"<div class='msg msg-act'><span class='tag tag-act'>ACTION</span>"
                f"<span>{esc(msg)}</span></div>"
            )
        info_cards = [
            f"<div class='msg msg-info'><span class='tag tag-info'>INFO</span>"
            f"<span>{esc(msg)}</span></div>"
            for msg in infos
        ]
        miss_cards = [
            f"<div class='msg msg-miss'><span class='tag tag-miss'>MISSING</span>"
            f"<span>{esc(m)}</span></div>"
            for m in plan.missing
        ]

        transfer_lines: list[str] = []
        ordered_transfers = (
            sorted(plan.transfers, key=lambda t: (1 if t.already_exists else 0))
            if partial_cnt > 0
            else plan.transfers
        )
        for tr in ordered_transfers:
            rel = tr.dest.relative_to(plan.dest_dir).as_posix()
            note = ""
            if tr.kind == "info":
                if tr.action == "UPDATE" and tr.note:
                    note = f" ({tr.note})"
                else:
                    note = " (from Popper)" if plan.used_popper else " (generated)"
            elif tr.note and tr.kind != "alias":
                note = f" ({tr.note})"
            status_tag = f" [{tr.status}]" if tr.status else ""
            size_tag = f" <span class='muted'>({esc(format_bytes(tr.size_bytes))})</span>" if tr.size_bytes else ""
            if partial_cnt > 0 and not tr.already_exists:
                if tr.action == "REMOVE":
                    prefix = "<span class='badge b-shared' style='font-size:10px;padding:1px 5px;margin-right:4px;color:#ff8078;'>CLEANUP</span>"
                else:
                    prefix = "<span class='badge b-split' style='font-size:10px;padding:1px 5px;margin-right:4px;'>NEW</span>"
                li_style = ""
                exists_tag = ""
            elif partial_cnt > 0 and tr.already_exists:
                prefix = ""
                li_style = " style='opacity:.55'"
                exists_tag = " <span class='muted'>[already in 10.9]</span>"
            else:
                prefix = ""
                li_style = ""
                exists_tag = ""
            transfer_lines.append(
                f"<li{li_style}>{prefix}<span class='act act-{esc(tr.action.lower())}'>{esc(tr.action)}</span> "
                f"<code>{esc(rel)}</code>{esc(note)}{size_tag}{esc(status_tag)}{exists_tag}</li>"
            )
        summary_lbl = (
            f"{partial_cnt} new / {len(plan.transfers)} items"
            if partial_cnt > 0
            else f"{len(plan.transfers)} items"
        )
        details_html = (
            f"<details><summary>{summary_lbl}</summary>"
            f"<ul class='xfer-list'>{''.join(transfer_lines)}</ul></details>"
        )

        size_cell = f"<strong>{esc(format_bytes(plan.size_bytes))}</strong>"
        if size_estimate.mode_label != "copy" or plan.new_disk_bytes < plan.size_bytes:
            size_cell += f"<div class='sub'>new: {esc(format_bytes(plan.new_disk_bytes))}</div>"

        search_blob = " ".join(
            [
                plan.stem,
                plan.rom or "",
                plan.base_rom or "",
                *plan.parent_roms,
                *plan.alternate_roms,
                plan.pup_pack or "",
            ]
        ).casefold()
        pup_cell = (
            f"<code>{esc(plan.pup_pack)}</code>"
            if plan.pup_pack
            else '<span class="muted">-</span>'
        )
        action_cell = "".join(action_cards) or '<span class="muted">-</span>'
        info_cell = "".join(info_cards) or '<span class="muted">-</span>'
        miss_cell = "".join(miss_cards) or '<span class="muted">-</span>'
        status_badge = ""
        if is_migrated:
            status_badge = " <span class='badge b-split'>already migrated</span>"
        elif partial_cnt > 0:
            status_badge = f" <span class='badge b-shared'>in 10.9 (+{partial_cnt} new)</span>"
        rows_html.append(
            f"<tr data-tags='{esc(' '.join(tags))}' data-search='{esc(search_blob)}' "
            f"data-name='{esc(plan.stem.casefold())}' data-size='{plan.size_bytes}'>"
            f"<td><strong>{esc(plan.stem)}</strong>{status_badge}{details_html}</td>"
            f"<td class='size-col'>{size_cell}</td>"
            f"<td>{''.join(rom_bits)}</td>"
            f"<td>{pup_cell}</td>"
            f"<td><span class='badge b-{vpreg_badge}'>{vpreg_badge}</span></td>"
            f"<td class='msg-col'>{action_cell}</td>"
            f"<td class='msg-col'>{info_cell}</td>"
            f"<td class='msg-col'>{miss_cell}</td>"
            f"</tr>"
        )

    dest_label = str(dest_tables) if dest_tables else r"C:\VisualPinball109\Tables"
    root_label = str(dest_tables.parent) if dest_tables else r"C:\VisualPinball109"
    screenres_note = (
        f" <em>(Legacy <code>ScreenRes.txt</code>: <code>{esc(screenres)}</code>)</em>"
        if screenres
        else ""
    )
    dmd_note = (
        f" <em>(Legacy <code>DmdDevice.ini [virtualdmd]</code>: <code>{esc(dmd_global)}</code>)</em>"
        if dmd_global
        else ""
    )
    checklist_items: list[tuple[str, str, str | None]] = [
        (
            "install-109",
            f"Verify VPX 10.9 x64 (BGFX) is installed in <code>{esc(root_label)}</code> alongside your existing 10.8 install (if not already installed, install and launch it once so it creates <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code>). Settings stay isolated from 10.8; for a custom local folder pass <code>-PrefPath \"&lt;folder&gt;\"</code> instead of placing an empty <code>VPinballX.ini</code> next to the exe.",
            None,
        ),
        (
            "configure-109",
            f"Launch <code>VPinballX_BGFX64.exe</code> once, point Tables to <code>{esc(dest_label)}</code>, and configure <strong>Displays (F12)</strong>, <strong>SDL Input</strong>, <strong>Audio/SSF</strong>, and built-in <strong>Plugins</strong> (PinMAME, B2S, ScoreView, Serum, VNI, AltSound, FlexDMD, PUP, DOF).{screenres_note}",
            None,
        ),
        (
            "configure-scoreview",
            f"<strong>Set Display &amp; Renderer Priorities once globally (Windowed ScoreView):</strong> VPX 10.9 renders PinMAME, FlexDMD, and 3-screen B2S DMDs through its built-in <strong>ScoreView</strong> window (not Freezy's <code>DmdDevice.ini</code>). Launch a B2S table, press <strong>F12</strong> (so <strong>B2S Backglass &amp; FullDMD</strong> appears), keep ScoreView in <strong>Windowed</strong> mode, and set global <strong>Renderer priorities</strong>: <strong>ScoreView</strong> (<code>Nixie = 30</code>, <code>B2S = 20</code>, <code>PUP = 10</code>, <code>Frontend = 0</code>; self-contained 3-screen B2S tables like Taxi/Diner get per-table <code>Priority.B2S = 40</code>), <strong>Backglass</strong> (<code>PUP = 30</code>, <code>B2S = 20</code>, <code>Nixie = 10</code>, <code>Frontend = 0</code> so Frontend images never cover live B2S/PUP backglasses), and <strong>Topper</strong> (<code>PUP = 20</code>, <code>Nixie = 10</code>, <code>Frontend = 0</code>). <strong>Save globally</strong> to <code>VPinballX.ini</code>.{dmd_note}",
            None,
        ),
        (
            "dof-global",
            format_dof_checklist_html(dof_check),
            None,
        ),
    ]
    vpx109_ini_html = format_vpx109_ini_checklist_html(vpx109_ini_check)
    if vpx109_ini_html:
        checklist_items.insert(3, ("vpx109-ini", vpx109_ini_html, None))
    checklist_items.extend([
        (
            "popper-emu",
            "<strong>Add VPX 10.9 to PinUP Popper:</strong> With Popper closed, use opt-in "
            "<strong>Add Migrated to Popper 10.9</strong> in the Web UI (or <code>--popper-add-109 --execute</code>) "
            "to automatically create <code>Visual Pinball X 10.9</code> sharing your existing "
            "<code>POPMedia</code> folder, clear <code>KeepDisplays</code> on 10.9 (pass "
            "<code>--popper-keep-displays</code> to keep 10.8's overlays), clone playlists + "
            "<code>GamesExtra</code>, and add a 10.9 SQL playlist (with an automatic <code>PUPDatabase.db</code> backup) "
            "&mdash; <em>or</em> add the emulator manually launching "
            "<code>VPinballX_BGFX64.exe -play \"[GAMEFULLNAME]\"</code> with <strong>subfolder scanning</strong> enabled.",
            None,
        ),
        (
            "popper-sql",
            "<strong>Verify &amp; Retire from 10.8 gradually:</strong> Test migrated tables in VPX 10.9 across sessions "
            "and mark them <strong>Verified</strong> (saved in <code>migration_state.json</code>), then use "
            "<strong>Retire Verified from 10.8</strong> in the Web UI (or <code>--retire-from-108 --execute</code>) "
            "to stage verified 10.8 files into <code>_retired_to_109/</code> (with <strong>1-click Restore</strong> / "
            "<code>--restore-retired</code>) and merge play stats &amp; <code>HighScores</code> into 10.9 "
            "&mdash; or optionally widen your 10.8 Popper playlist SQL manually to include both emulator IDs while testing.",
            None,
        ),
    ])
    pup_fulldmd_tables = sum(1 for p in plans if any(t.kind == "pup_fulldmd_cfg" for t in p.transfers))
    nix_tables = sum(1 for p in plans if any(t.kind == "nix" for t in p.transfers))
    orphan_html = format_orphan_sidecars_html(orphans or [])
    if orphan_html:
        checklist_items.append(("orphan-sidecars", orphan_html, None))
    if pup_fulldmd_tables:
        checklist_items.append(
            (
                "fulldmd-pup-video",
                f"<strong>Animated Video FullDMD PuP-Packs for {pup_fulldmd_tables} table(s):</strong> "
                "These tables use native VPX 10.9 looping Screen 5 PuP-Packs (<code>pupvideos/&lt;rom&gt;/</code>, "
                "per-table <code>Priority.PUP = 40</code>, and <code>displays.pup</code>) &mdash; "
                "<strong>no <code>VPinballX_Popper.ini</code> dual-profile needed</strong>. Just leave "
                "<code>KeepDisplays</code> cleared on your 10.9 Popper emulator (the default in "
                "<strong>Add Migrated to Popper 10.9</strong> / <code>--popper-add-109</code>) so Popper doesn't "
                "decode videos underneath VPX.",
                None,
            )
        )
    if nix_tables:
        checklist_items.append(
            (
                "nix-dual-mode",
                f"<strong>Static PNG FullDMD (<code>.nix</code>) for {nix_tables} table(s):</strong> "
                "With ScoreView in <strong>Windowed</strong> mode sized to your full 3rd screen (e.g. "
                "<code>1920x1080</code> at <code>X=0, Y=0</code>), VPX 10.9 displays the 16:9 static "
                "<code>(Nixie)</code> PNG background from <code>&lt;TableName&gt;.nix</code> out of the box with "
                "<strong>no extra INI needed</strong>. A separate <code>VPinballX_Popper.ini</code> "
                "(<code>[Global] ProfileName = _Popper</code> + 4:1 Windowed ScoreView cutout, launched with "
                "<code>-Ini \"%APPDATA%\\VPinballX\\10.9\\VPinballX_Popper.ini\" -play \"[GAMEFULLNAME]\"</code>) "
                "is <strong>only needed if</strong> you keep Popper's <code>KeepDisplays</code> animated video "
                "playing behind the DMD instead of the static 16:9 PNG.",
                None,
            )
        )
    if missing_rom_tables:
        checklist_items.append(
            (
                "review-roms",
                f"Resolve <strong>{missing_rom_tables}</strong> table(s) with missing PinMAME ROMs (add missing ROM zips or <code>VPMAlias.txt</code> entries).",
                "missing-rom",
            )
        )
    if pac_tables:
        checklist_items.append(
            (
                "review-pac",
                f"Replace or decrypt <strong>{pac_tables}</strong> encrypted <code>.pac</code> colorization(s) with <code>.pal</code>+<code>.vni</code> or Serum <code>.cRZ</code> (VPX 10.9's native VNI plugin does not load <code>.pac</code>).",
                "pac",
            )
        )
    if vpinspa_tables:
        checklist_items.append(
            (
                "review-vpinspa",
                f"Check <strong>{vpinspa_tables}</strong> legacy <code>VPinSPA.Controller</code> table(s) (not supported by VPX 10.9's built-in PinMAME plugin).",
                "vpinspa",
            )
        )
    if config_override_tables:
        checklist_items.append(
            (
                "review-overrides",
                f"Review <strong>{config_override_tables}</strong> table(s) with legacy config overrides (<code>DmdDevice.ini</code>, <code>B2STableSettings.xml</code>, Popper <code>AltRunMode</code>/<code>ALTEXE</code>, or <code>.res</code>). Setting ScoreView globally above covers most <code>DmdDevice.ini</code> entries &mdash; only add per-table F12 overrides for special layouts (e.g., hiding the DMD for a PuP-Pack).",
                "config-override",
            )
        )
    if dyn_music_tables:
        checklist_items.append(
            (
                "review-music",
                f"Verify audio playback on <strong>{dyn_music_tables}</strong> table(s) with dynamic <code>PlayMusic</code> calls.",
                "dyn-music",
            )
        )

    checklist_html_parts: list[str] = []
    for cid, text_html, filter_target in checklist_items:
        jump = (
            f" <button type='button' class='jump-btn' data-jump='{esc(filter_target)}'>Show tables &rarr;</button>"
            if filter_target
            else ""
        )
        checklist_html_parts.append(
            f"<label class='chk-row'><input type='checkbox' data-chk='{esc(cid)}'>"
            f"<span>{text_html}{jump}</span></label>"
        )

    migrated_card_html = (
        f'  <div class="card"><div class="num" style="color:var(--ok);">{migrated_tables}</div><div class="lbl">Already Migrated</div></div>\n'
        if migrated_tables
        else ""
    )
    migrated_pills_html = (
        f'  <button class="pill" data-filter="pending">Pending ({pending_tables})</button>\n'
        f'  <button class="pill" data-filter="migrated">Already Migrated ({migrated_tables})</button>\n'
        if migrated_tables
        else ""
    )
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VPX 10.9 Migration Report ({mode_label})</title>
<style>
  :root {{ --bg:#0f131a; --card:#171d27; --border:#283244; --text:#e6edf3; --muted:#8b97a8; --accent:#58a6ff; --warn:#e3b341; --err:#f85149; --ok:#3fb950; --miss:#ff9b71; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:20px; background:var(--bg); color:var(--text); font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }}
  h1 {{ margin:0 0 4px; font-size:20px; }}
  .subtitle {{ color:var(--muted); margin-bottom:16px; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:10px; margin-bottom:16px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:12px; }}
  .card .num {{ font-size:22px; font-weight:700; }}
  .card .lbl {{ color:var(--muted); font-size:12px; margin-top:2px; }}
  .card-act .num {{ color:var(--warn); }}
  .checklist-box {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:12px 14px; margin-bottom:16px; }}
  .checklist-box > summary {{ cursor:pointer; font-weight:600; font-size:14px; color:var(--text); display:flex; align-items:center; gap:8px; }}
  .chk-progress {{ font-size:12px; color:var(--muted); font-weight:400; }}
  .chk-list {{ display:flex; flex-direction:column; gap:8px; margin-top:12px; }}
  .chk-row {{ display:flex; align-items:flex-start; gap:10px; font-size:13px; cursor:pointer; padding:6px 8px; border-radius:6px; background:#121720; border:1px solid #202938; }}
  .chk-row input {{ margin-top:3px; accent-color:var(--ok); }}
  .chk-row.done span {{ text-decoration:line-through; color:var(--muted); }}
  .jump-btn {{ margin-left:6px; background:#1f3a5f; color:#9ecbff; border:1px solid #2d5180; border-radius:4px; padding:1px 7px; font-size:11px; cursor:pointer; }}
  .jump-btn:hover {{ background:#294c7a; }}
  .toolbar {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:14px; }}
  input[type=search] {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:6px; padding:7px 10px; min-width:240px; font-size:13px; }}
  .pill {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:999px; padding:5px 11px; cursor:pointer; font-size:12px; }}
  .pill.active {{ background:var(--accent); color:#0b1117; border-color:var(--accent); font-weight:600; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:8px; overflow:hidden; }}
  th, td {{ text-align:left; vertical-align:top; padding:10px; border-bottom:1px solid var(--border); }}
  th {{ background:#121822; font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); position:sticky; top:0; z-index:2; }}
  th.sortable {{ cursor:pointer; user-select:none; }}
  th.sortable:hover {{ color:var(--text); }}
  .size-col {{ white-space:nowrap; }}
  .msg-col {{ min-width:200px; }}
  tr.hidden {{ display:none; }}
  code {{ background:#0c1016; padding:1px 5px; border-radius:4px; font-size:12px; }}
  .muted {{ color:var(--muted); }}
  .sub {{ font-size:12px; color:var(--muted); margin-top:3px; }}
  .msg {{ display:flex; align-items:flex-start; gap:6px; font-size:12px; line-height:1.4; padding:5px 7px; border-radius:5px; margin-bottom:6px; }}
  .msg:last-child {{ margin-bottom:0; }}
  .msg-act {{ background:rgba(227,179,65,.10); border:1px solid rgba(227,179,65,.28); color:#f2cc60; }}
  .msg-info {{ background:rgba(88,166,255,.08); border:1px solid rgba(88,166,255,.22); color:#b6c7dc; }}
  .msg-miss {{ background:rgba(255,155,113,.10); border:1px solid rgba(255,155,113,.25); color:#ffb190; }}
  .msg-err {{ background:rgba(248,81,73,.14); border:1px solid rgba(248,81,73,.38); color:#ff8078; font-weight:600; }}
  .tag {{ flex:0 0 auto; font-size:9px; font-weight:700; letter-spacing:.04em; padding:1px 5px; border-radius:3px; margin-top:1px; }}
  .tag-act {{ background:rgba(227,179,65,.25); color:#ffd66b; }}
  .tag-info {{ background:rgba(88,166,255,.22); color:#8cc4ff; }}
  .tag-miss {{ background:rgba(255,155,113,.22); color:#ffb190; }}
  .tag-err {{ background:rgba(248,81,73,.3); color:#ffa198; }}
  .badge {{ display:inline-block; padding:2px 7px; border-radius:999px; font-size:11px; font-weight:600; }}
  .b-split {{ background:rgba(63,185,80,.18); color:var(--ok); }}
  .b-shared {{ background:rgba(227,179,65,.18); color:var(--warn); }}
  .b-empty {{ background:rgba(139,151,168,.15); color:var(--muted); }}
  details {{ margin-top:4px; }}
  summary {{ cursor:pointer; color:var(--accent); font-size:12px; }}
  .xfer-list {{ margin:6px 0 0; padding-left:16px; font-size:12px; }}
  .xfer-list li {{ margin:2px 0; }}
  .act {{ display:inline-block; min-width:46px; font-size:10px; font-weight:700; text-align:center; border-radius:3px; padding:1px 4px; }}
  .act-copy {{ background:#1f3a5f; color:#8cc4ff; }}
  .act-link {{ background:#22432f; color:#7ee787; }}
  .act-move {{ background:#4a2b17; color:#ffa657; }}
  .act-create {{ background:#352550; color:#d2a8ff; }}
  .act-update {{ background:#3d2f14; color:#ffd66b; }}
  .act-extract {{ background:#1d3a4a; color:#79c0ff; }}
  .act-remove {{ background:#4a1d24; color:#ff8078; }}
</style>
</head>
<body>
<h1>VPX 10.9 Migration Report <span class="badge b-split">{esc(mode_label)}</span> <span class="badge b-empty">v{esc(__version__)}</span></h1>
<div class="subtitle">Showing <span id="visible-count">{total_tables}</span> of {total_tables} tables (<span id="visible-size">{esc(format_bytes(cross_drive_est))}</span>) &middot; {space_sub}</div>
<div class="cards">
  <div class="card"><div class="num">{total_tables}</div><div class="lbl">Tables</div></div>
{migrated_card_html}  <div class="card"><div class="num">{esc(format_bytes(cross_drive_est))}</div><div class="lbl">Total Footprint</div></div>
  <div class="card"><div class="num">{esc(format_bytes(same_drive_est))}</div><div class="lbl">{esc(est_card_lbl)}</div></div>
  <div class="card card-act"><div class="num">{action_tables}</div><div class="lbl">Action Needed</div></div>
  <div class="card"><div class="num">{info_tables}</div><div class="lbl">Info Notes</div></div>
  <div class="card"><div class="num">{config_override_tables}</div><div class="lbl">Config Overrides</div></div>
  <div class="card"><div class="num">{split_vpreg_tables}</div><div class="lbl">VPReg.stg Split</div></div>
  <div class="card"><div class="num">{missing_rom_tables}</div><div class="lbl">Missing ROM</div></div>
  <div class="card"><div class="num">{pac_tables}</div><div class="lbl">.pac Warnings</div></div>
  <div class="card"><div class="num">{error_tables}</div><div class="lbl">Errors</div></div>
</div>
<details class="checklist-box" open>
  <summary>Post-Migration Checklist <span class="chk-progress" id="chk-progress">(0/{len(checklist_items)} completed)</span></summary>
  <div class="chk-list">
    {''.join(checklist_html_parts)}
  </div>
</details>
<div class="toolbar" id="table-toolbar">
  <input id="q" type="search" placeholder="Filter by table name, ROM, or PuP pack...">
  <button class="pill active" data-filter="all">All ({total_tables})</button>
{migrated_pills_html}  <button class="pill" data-filter="action-needed">Action Needed ({action_tables})</button>
  <button class="pill" data-filter="info-notes">Info Notes ({info_tables})</button>
  <button class="pill" data-filter="config-override">Config Overrides ({config_override_tables})</button>
  <button class="pill" data-filter="missing-rom">Missing ROM ({missing_rom_tables})</button>
  <button class="pill" data-filter="missing-b2s">Missing Backglass ({missing_b2s_tables})</button>
  <button class="pill" data-filter="pac">.pac Colorization ({pac_tables})</button>
  {f'<button class="pill" data-filter="vpinspa">VPinSPA ({vpinspa_tables})</button>' if vpinspa_tables else ''}
  <button class="pill" data-filter="dyn-music">Dynamic Music ({dyn_music_tables})</button>
  <button class="pill" data-filter="split-vpreg">Split VPReg ({split_vpreg_tables})</button>
  <button class="pill" data-filter="errors">Errors ({error_tables})</button>
</div>
<table>
  <thead>
    <tr>
      <th class="sortable" data-sort="name">Table &#x21D5;</th>
      <th class="sortable" data-sort="size">Size &#x21D5;</th>
      <th>ROMs</th>
      <th>PuP-Pack</th>
      <th>VPReg</th>
      <th>Action Needed</th>
      <th>Info Notes</th>
      <th>Missing</th>
    </tr>
  </thead>
  <tbody id="rows">
    {''.join(rows_html)}
  </tbody>
</table>
<script>
(() => {{
  const q = document.getElementById('q');
  const pills = Array.from(document.querySelectorAll('.pill'));
  const tbody = document.getElementById('rows');
  let rows = Array.from(tbody.querySelectorAll('tr'));
  const vis = document.getElementById('visible-count');
  const visSize = document.getElementById('visible-size');
  let active = 'all';
  let sortKey = 'name';
  let sortAsc = true;
  function fmtBytes(n) {{
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let v = n;
    for (const u of units) {{
      if (v < 1024 || u === 'TB') return u === 'B' ? `${{Math.round(v)}} B` : `${{v.toFixed(1)}} ${{u}}`;
      v /= 1024;
    }}
    return `${{n}} B`;
  }}
  function apply() {{
    const needle = q.value.trim().toLowerCase();
    let shown = 0;
    let totalBytes = 0;
    for (const row of rows) {{
      const tags = (row.dataset.tags || '').split(' ');
      const matchTag = active === 'all' || tags.includes(active);
      const matchText = !needle || (row.dataset.search || '').includes(needle);
      const ok = matchTag && matchText;
      row.classList.toggle('hidden', !ok);
      if (ok) {{
        shown++;
        totalBytes += Number(row.dataset.size || 0);
      }}
    }}
    vis.textContent = shown;
    visSize.textContent = fmtBytes(totalBytes);
  }}
  function setFilter(filterName) {{
    active = filterName;
    pills.forEach(x => x.classList.toggle('active', x.dataset.filter === filterName));
    apply();
  }}
  document.querySelectorAll('th.sortable').forEach(th => th.addEventListener('click', () => {{
    const key = th.dataset.sort;
    if (sortKey === key) sortAsc = !sortAsc;
    else {{ sortKey = key; sortAsc = key === 'name'; }}
    rows.sort((a, b) => {{
      if (sortKey === 'size') {{
        const diff = Number(a.dataset.size || 0) - Number(b.dataset.size || 0);
        return sortAsc ? diff : -diff;
      }}
      const cmp = (a.dataset.name || '').localeCompare(b.dataset.name || '');
      return sortAsc ? cmp : -cmp;
    }});
    rows.forEach(r => tbody.appendChild(r));
  }}));
  q.addEventListener('input', apply);
  pills.forEach(p => p.addEventListener('click', () => setFilter(p.dataset.filter)));
  document.querySelectorAll('.jump-btn').forEach(btn => btn.addEventListener('click', (ev) => {{
    ev.preventDefault();
    ev.stopPropagation();
    setFilter(btn.dataset.jump);
    document.getElementById('table-toolbar').scrollIntoView({{ behavior: 'smooth' }});
  }}));

  // Persist post-migration checklist state in localStorage
  const storeKey = 'vpx109_checklist_' + location.pathname;
  let saved = {{}};
  try {{ saved = JSON.parse(localStorage.getItem(storeKey) || '{{}}'); }} catch (_e) {{}}
  const boxes = Array.from(document.querySelectorAll('input[data-chk]'));
  const prog = document.getElementById('chk-progress');
  function updateChecklist() {{
    let done = 0;
    for (const box of boxes) {{
      const isDone = box.checked;
      box.closest('.chk-row').classList.toggle('done', isDone);
      saved[box.dataset.chk] = isDone;
      if (isDone) done++;
    }}
    prog.textContent = `(${{done}}/${{boxes.length}} completed)`;
    try {{ localStorage.setItem(storeKey, JSON.stringify(saved)); }} catch (_e) {{}}
  }}
  for (const box of boxes) {{
    if (saved[box.dataset.chk]) box.checked = true;
    box.addEventListener('change', updateChecklist);
  }}
  updateChecklist();
}})();
</script>
</body>
</html>
"""
    _atomic_write_bytes(html_path, page.encode("utf-8"))


def print_plan(plan: TablePlan, dry_run: bool) -> None:
    prefix = "DRY-RUN " if dry_run else ""
    if plan.size_bytes and plan.new_disk_bytes != plan.size_bytes:
        size_note = f"  [{format_bytes(plan.size_bytes)} total, {format_bytes(plan.new_disk_bytes)} new on same drive]"
    elif plan.size_bytes:
        size_note = f"  [{format_bytes(plan.size_bytes)}]"
    else:
        size_note = ""
    print(f"\n{plan.stem}{size_note}")
    rom = plan.rom or "(none)"
    base = plan.base_rom or "(none)"
    print(f"  ROM {rom} -> {base}  source={plan.rom_source or 'n/a'}")
    if plan.parent_roms:
        print(f"  split-set parents: {', '.join(plan.parent_roms)}")
    if plan.alternate_roms:
        print(f"  alternate ROMs: {', '.join(plan.alternate_roms)}")
    if plan.pup_explicit:
        print(f"  PuP pack: {plan.pup_pack}")
    for transfer in plan.transfers:
        relative = transfer.dest.relative_to(plan.dest_dir).as_posix()
        sz = f" ({format_bytes(transfer.size_bytes)})" if transfer.size_bytes else ""
        if transfer.source is None:
            print(f"  {prefix}{transfer.action:6} {relative}{sz}")
        else:
            print(f"  {prefix}{transfer.action:6} {transfer.source} -> {relative}{sz}")
    actions, infos = split_warnings(plan.warnings)
    for msg in actions:
        print(f"  action:  {msg}")
    for msg in infos:
        print(f"  info:    {msg}")
    for missing in plan.missing:
        print(f"  missing: {missing}")
    if plan.error:
        print(f"  error:   {plan.error}")


def planned_payload_bytes(plans: Sequence[TablePlan]) -> int:
    """Measure total payload bytes across selected plans."""

    return compute_size_estimates(plans).total_bytes


def print_summary(
    plans: Sequence[TablePlan],
    dry_run: bool,
    report: Path,
    size_estimate: SizeEstimate | None = None,
    html_report: Path | None = None,
) -> None:
    selected = [plan for plan in plans if plan.selected]
    missing = sum(len(plan.missing) for plan in selected)
    action_count = 0
    info_count = 0
    for plan in selected:
        actions, infos = split_warnings(plan.warnings)
        action_count += len(actions)
        info_count += len(infos)
    shared = sum(len(plan.shared_overrides) for plan in selected)
    if size_estimate is None:
        size_estimate = compute_size_estimates(selected)
    print("\nSummary")
    print(f"  tables selected: {len(selected)} of {len(plans)} scanned")
    if dry_run:
        copy_count = sum(1 for plan in selected for item in plan.transfers if item.action == "COPY")
        move_count = sum(1 for plan in selected for item in plan.transfers if item.action == "MOVE")
        link_count = sum(1 for plan in selected for item in plan.transfers if item.action == "LINK")
        create_count = sum(1 for plan in selected for item in plan.transfers if item.action == "CREATE")
        update_count = sum(1 for plan in selected for item in plan.transfers if item.action == "UPDATE")
        extract_count = sum(1 for plan in selected for item in plan.transfers if item.action == "EXTRACT")
        remove_count = sum(1 for plan in selected for item in plan.transfers if item.action == "REMOVE")
        parts = [f"COPY: {copy_count}", f"MOVE: {move_count}"]
        if link_count:
            parts.append(f"LINK: {link_count}")
        parts.append(f"CREATE: {create_count}")
        if update_count:
            parts.append(f"UPDATE: {update_count}")
        if extract_count:
            parts.append(f"EXTRACT: {extract_count}")
        if remove_count:
            parts.append(f"REMOVE: {remove_count}")
        print("  Planned " + "   ".join(parts))
    else:
        copied = sum(1 for plan in selected for item in plan.transfers if item.status == "copied")
        moved = sum(1 for plan in selected for item in plan.transfers if item.status == "moved")
        linked = sum(1 for plan in selected for item in plan.transfers if item.status == "hardlinked")
        created = sum(1 for plan in selected for item in plan.transfers if item.status == "created")
        updated = sum(1 for plan in selected for item in plan.transfers if item.status == "updated")
        removed = sum(1 for plan in selected for item in plan.transfers if item.status == "removed")
        skipped = sum(
            1 for plan in selected for item in plan.transfers if item.status.startswith("skipped")
        )
        failed = sum(1 for plan in selected for item in plan.transfers if item.status == "error")
        parts = [f"copied: {copied}", f"moved: {moved}"]
        if linked:
            parts.append(f"hardlinked: {linked}")
        parts.append(f"created: {created}")
        if updated:
            parts.append(f"updated: {updated}")
        if removed:
            parts.append(f"removed: {removed}")
        parts.extend([f"skipped: {skipped}", f"failed: {failed}"])
        print("  Completed " + "   ".join(parts))
    print(
        f"  total table footprint: {format_bytes(size_estimate.total_bytes)} "
        "(shared files counted once per selected table)"
    )
    if size_estimate.mode_label == "copy":
        print(
            f"  estimated new disk space (copy): {format_bytes(size_estimate.estimated_new_same_drive)}"
        )
    else:
        breakdown: list[str] = []
        if size_estimate.copy_bytes:
            breakdown.append(f"COPY {format_bytes(size_estimate.copy_bytes)}")
        if size_estimate.move_bytes:
            breakdown.append(f"MOVE {format_bytes(size_estimate.move_bytes)}")
        if size_estimate.link_bytes:
            breakdown.append(f"LINK {format_bytes(size_estimate.link_bytes)}")
        if size_estimate.create_bytes:
            breakdown.append(f"CREATE {format_bytes(size_estimate.create_bytes)}")
        print(
            f"  estimated new disk space ({size_estimate.mode_label}): "
            f"{format_bytes(size_estimate.estimated_new_same_drive)} on same drive / "
            f"{format_bytes(size_estimate.estimated_new_cross_drive)} on different drive"
        )
        if breakdown:
            print("  size breakdown: " + " | ".join(breakdown))
    print(
        f"  missing items: {missing}   action items: {action_count}   "
        f"info notes: {info_count}   shared-asset overrides: {shared}"
    )
    print(f"  report (CSV):  {report}")
    if html_report is not None:
        print(f"  report (HTML): {html_report}")


def print_checklist(
    dest: Path,
    source_vpx: Path,
    *,
    dmd_global: str | None = None,
    screenres: str | None = None,
    dof_check: DofCheckResult | None = None,
    vpx109_ini_check: Vpx109IniCheckResult | None = None,
) -> None:
    root = dest.parent
    dmd_line = f"\n     Legacy DmdDevice.ini [virtualdmd]: {dmd_global}" if dmd_global else ""
    sr_line = f"\n     Legacy ScreenRes.txt: {screenres}" if screenres else ""
    dof_block = format_dof_checklist_cli(dof_check)
    ini_cli = format_vpx109_ini_checklist_cli(vpx109_ini_check)
    ini_block = f"\n  9. {ini_cli}" if ini_cli else ""
    print(
        f"""
Post-migration & PinUP Popper checklist (PUPDatabase.db is read-only unless you run --popper-add-109 or --retire-from-108)
  1. Verify VPX 10.9 x64 (BGFX) is installed in {root} alongside {source_vpx}
     (if not already installed, install and launch it once so it creates
     %AppData%\\VPinballX\\10.9\\VPinballX.ini isolated from 10.8). To use a
     custom local settings folder instead, pass -PrefPath "<folder>" (do not
     place an empty VPinballX.ini next to the exe).
  2. Run VPinballX_BGFX64.exe once. Set the Tables folder to {dest} and lay out
     the playfield, backglass, and ScoreView (DMD) once globally via F12 /
     Display Settings (keep ScoreView in Windowed mode). While a B2S table is
     running, set global Renderer priorities in F12 -> Display Settings and save
     globally:
       ScoreView: Nixie = 30, B2S = 20, PUP = 10, Frontend = 0 (self-contained
                  3-screen B2S tables like Taxi/Diner use per-table Priority.B2S = 40)
       Backglass: PUP = 30, B2S = 20, Nixie = 10, Frontend = 0 (prevents static
                  Frontend images from covering live B2S/PUP backglasses)
       Topper:    PUP = 20, Nixie = 10, Frontend = 0
     ScreenRes.txt is not copied.{sr_line}{dmd_line}
  3. Popper 10.9 emulator (point at {root}; do not reuse Scripts\\vpx_launch.bat):
     - Automated (opt-in, with Popper closed): run --popper-add-109 --execute (or
       "Add Migrated to Popper 10.9" in the Web UI) to create "Visual Pinball X 10.9"
       sharing POPMedia, clear KeepDisplays on 10.9 (pass --popper-keep-displays to
       keep 10.8's overlays), clone playlists + GamesExtra, and add a 10.9 SQL playlist.
     - Manual alternative: add a new emulator in Popper launching
       VPinballX_BGFX64.exe -play "[GAMEFULLNAME]" with subfolder scanning enabled.
     - FullDMD backgrounds: Animated Video FullDMD PuP-Packs (--fulldmd-mode pup-video)
       play .mp4 natively inside VPX 10.9 with no VPinballX_Popper.ini needed (just
       keep Popper KeepDisplays cleared on 10.9); Static PNG .nix only needs a separate
       VPinballX_Popper.ini if you keep Popper's KeepDisplays video behind a 4:1 cutout.
  4. Multi-day transition & retiring 10.8 copies: mark tested 10.9 tables Verified
     across sessions (saved in migration_state.json) and retire verified 10.8 copies
     safely into _retired_to_109/ (with 1-click Restore and stats/HighScores merge)
     via --retire-from-108 --execute or the Web UI -- or widen your 10.8 playlist SQL
     manually to include both the 10.8 and 10.9 emulator IDs while testing.
  5. Update PinUpMenu.exe for 10.9 raw keyboard input, or set RawKeyboard=0 in
     the 10.9 VPinballX.ini under %AppData%\\VPinballX\\10.9.
  6. {dof_block}
     Per-table PinMAME cfg files are copied; the binary VPinMAME cfg\\default.cfg
     is not. ROM nvram is copied, so ROM high scores and adjustments come along.
     Tables that call SaveValue or LoadValue get a per-table split of
     User/VPReg.stg when their registry key can be isolated, or a copy of the
     shared registry otherwise. Pass --empty-vpreg for an empty registry.
  7. Launch each table from 10.9 by itself before adding it to Popper.
  8. Tables named in the Popper emulator IgnoreFileScan list are skipped
     unless you pass --include-ignored. With no database, nothing is skipped.{ini_block}
"""
    )


def windows_filesystem_type(path: Path) -> str | None:
    """On Windows, return the volume filesystem name (e.g. ``'NTFS'``, ``'EXFAT'``, ``'FAT32'``)."""

    if sys.platform != "win32":
        return None
    try:
        import ctypes

        resolved = path.resolve()
        drive = resolved.drive
        if not drive:
            return None
        root_path = drive + "\\"
        fs_buf = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
            ctypes.c_wchar_p(root_path),
            None,
            0,
            None,
            None,
            None,
            fs_buf,
            len(fs_buf),
        )
        if ok:
            return fs_buf.value.strip().upper() or None
    except Exception:
        return None
    return None


def hardlink_execution_issue(source_path: Path, dest_path: Path) -> str | None:
    """Return an explanation if executing ``--hardlink`` is unsupported, or ``None`` if safe.

    Hardlink dry-run/preview is always allowed; execution requires Windows NTFS
    with source and destination on the same drive.
    """

    if sys.platform != "win32":
        return (
            "Hardlink execution requires Windows NTFS (hardlinks created on macOS/Linux do not "
            "carry over to Windows cabinets). Use --dry-run / preview here, or switch to Copy or Move Tables."
        )
    for label, target in (("source", source_path), ("destination", dest_path)):
        fs = windows_filesystem_type(target)
        if fs is not None and fs != "NTFS":
            try:
                drive_label = target.resolve().drive or str(target)
            except OSError:
                drive_label = str(target)
            return (
                f"Hardlink execution requires NTFS, but the {label} drive ({drive_label}) is "
                f"formatted as {fs}. Preview space savings here, or switch to Copy or Move Tables."
            )
    try:
        src_drive = source_path.resolve().drive.casefold()
        dst_drive = dest_path.resolve().drive.casefold()
        if src_drive and dst_drive and src_drive != dst_drive:
            return (
                f"Hardlink requires source ({src_drive.upper()}) and destination ({dst_drive.upper()}) "
                "to be on the same NTFS drive. Switch to Copy or Move Tables to execute across drives."
            )
    except OSError:
        pass
    return None


def refuse_writes_into_sources(args: argparse.Namespace) -> None:
    layout = layout_for(args)
    for source in layout.source_dirs():
        if not source.exists():
            continue
        for target in (layout.dest, layout.report):
            if is_inside(target, source) or source_key(target) == source_key(source):
                raise SystemExit(
                    f"Refusing to write {target} inside the legacy source {source}."
                )
        if is_inside(source, layout.dest):
            raise SystemExit(
                f"Refusing to use {layout.dest} because it contains the legacy source {source}."
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Migrate Visual Pinball 10.8 tables into VPX 10.9 per-table folders.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"vpx109-migrator {__version__}")
    parser.add_argument("--init", nargs="?", const=DEFAULT_CONFIG_NAME, default=None, metavar="FILE", help=f"Scan cabinet paths and write an editable config file (default: {DEFAULT_CONFIG_NAME})")
    parser.add_argument("--scan-root", default=None, help="Root folder or backup drive to scan during --init or --interactive")
    parser.add_argument("--config", default=None, help=f"Path to INI config file (default: auto-loads ./{DEFAULT_CONFIG_NAME} if present)")
    parser.add_argument("--no-config", action="store_true", help=f"Ignore any ./{DEFAULT_CONFIG_NAME} file in the current directory")
    parser.add_argument("--interactive", action="store_true", help="Launch the guided interactive setup & migration wizard")
    parser.add_argument("--web", action="store_true", help="Launch the zero-dependency Local Web UI in your browser")
    parser.add_argument("--lan", action="store_true", help="Allow remote Web UI control from another device on your LAN (implies --web; protected by a 6-digit PIN)")
    parser.add_argument("--host", default=None, help="Bind address for --web (default: 127.0.0.1, or 0.0.0.0 with --lan)")
    parser.add_argument("--pin", default=None, help="Custom session PIN for --lan mode (default: random 6-digit PIN)")
    parser.add_argument("--port", type=int, default=0, help="Port for --web (default: auto-pick, or 8090 with --lan)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the browser when running --web")
    parser.add_argument("--force", action="store_true", help="Overwrite an existing config file when running --init")
    parser.add_argument("--source-vpx", default=None, help=f"Legacy Visual Pinball root (default: Popper EmuLaunchDir, else {DEFAULT_SOURCE_VPX})")
    parser.add_argument("--source-tables", default=None, help=f".vpx folder (default: Popper DirGames, else {DEFAULT_SOURCE_TABLES}; follows --source-vpx)")
    parser.add_argument("--source-music", default=None, help=f"Music folder (default: Music next to DirGames, else {DEFAULT_SOURCE_MUSIC}; follows --source-vpx)")
    parser.add_argument("--source-user", default=None, help=f"User folder (default: User next to DirGames, else {DEFAULT_SOURCE_USER}; follows --source-vpx)")
    parser.add_argument("--source-scripts", default=None, help=f"Scripts folder (default: Scripts next to DirGames, else {DEFAULT_SOURCE_SCRIPTS}; follows --source-vpx)")
    parser.add_argument("--source-pov", default=None, help=f"POV folder (default: POV next to DirGames, else {DEFAULT_SOURCE_POV}; follows --source-vpx)")
    parser.add_argument("--source-vpinmame", default=None, help=f"Legacy VPinMAME folder (default: parent of Popper DirRoms, else {DEFAULT_SOURCE_VPINMAME})")
    parser.add_argument("--source-roms", default=None, help=f"ROM zip folder (default: Popper DirRoms, else {DEFAULT_SOURCE_ROMS}; follows --source-vpinmame)")
    parser.add_argument("--source-nvram", default=None, help=f"nvram folder (default: nvram under VPinMAME, else {DEFAULT_SOURCE_NVRAM}; follows --source-vpinmame)")
    parser.add_argument("--source-cfg", default=None, help=f"PinMAME cfg folder (default: cfg under VPinMAME, else {DEFAULT_SOURCE_CFG}; follows --source-vpinmame)")
    parser.add_argument("--source-altsound", default=None, help=f"altsound folder (default: altsound under VPinMAME, else {DEFAULT_SOURCE_ALTSOUND}; follows --source-vpinmame)")
    parser.add_argument("--source-altcolor", default=None, help=f"altcolor folder (default: altcolor under VPinMAME, else {DEFAULT_SOURCE_ALTCOLOR}; follows --source-vpinmame)")
    parser.add_argument("--source-samples", default=None, help=f"PinMAME samples folder (default: samples under VPinMAME, else {DEFAULT_SOURCE_SAMPLES}; follows --source-vpinmame)")
    parser.add_argument("--source-vpmalias", default=None, help=f"VPMAlias.txt (default: VPMAlias.txt under VPinMAME, else {DEFAULT_SOURCE_VPMALIAS}; sibling VPMAlias.*.txt files are also loaded automatically)")
    parser.add_argument("--extra-vpmalias", action="append", default=[], help="Additional VPMAlias text file to load after VPMAlias.txt (repeatable)")
    parser.add_argument("--source-popper-media", default=None, help=f"Popper media for Visual Pinball X (default: Popper DirMedia, else {DEFAULT_POPPER_MEDIA})")
    parser.add_argument("--source-pupvideos", default=None, help=f"PinUP PUPVideos folder (default: PUPVideos beside POPMedia, else {DEFAULT_PUPVIDEOS})")
    parser.add_argument("--source-popper-db", default=None, help=f"Read-only Popper database (default: {DEFAULT_POPPER_DB} when that file exists)")
    parser.add_argument("--dest-tables", default=DEFAULT_DEST_TABLES, help=f"VPX 10.9 Tables folder (default: {DEFAULT_DEST_TABLES})")
    parser.add_argument("--report", default=None, help="CSV path (default: <dest-tables> parent / migration_report.csv)")
    parser.add_argument("--no-html", action="store_true", help="Skip generating the companion migration_report.html file")
    parser.add_argument("--vpxtool", default=None, help="Path to vpxtool.exe (optional; olefile is preferred by default)")
    parser.add_argument("--move", action="store_true", help="Move files used by only one table; always copy shared files")
    parser.add_argument("--hardlink", action="store_true", help="Hardlink immutable files on the same drive to save space; mutable state is still copied")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions and write the reports only")
    parser.add_argument("--execute", action="store_true", help="Apply the copy/move/hardlink plan")
    parser.add_argument("--only", action="append", default=[], help="Exact table name to apply. Repeatable. The share scan still covers every table")
    parser.add_argument("--recursive", action="store_true", help="Also scan subfolders under --source-tables for .vpx files")
    parser.add_argument(
        "--include-ignored",
        "--include-tests",
        dest="include_tests",
        action="store_true",
        help="Also migrate tables named in Popper's IgnoreFileScan list (--include-tests is the old name)",
    )
    parser.add_argument("--no-media", action="store_true", help="Skip copying Popper media into each table's medias/ folder (useful when Popper keeps reading POPMedia)")
    parser.add_argument("--media-only", action="store_true", help="Sync Popper media and refresh .info metadata/stats into already-migrated folders under --dest-tables (fast; works even after --move)")
    parser.add_argument("--update-media", action="store_true", help="When syncing media (e.g. --media-only), replace existing medias/ files if the Popper copy is newer or a different size")
    parser.add_argument("--skip-menu-media", action="store_true", help="Skip Popper's Menu media folder instead of copying per-table Menu videos")
    parser.add_argument("--empty-vpreg", action="store_true", help="Write an empty user/VPReg.stg in every table instead of splitting/copying the shared registry")
    parser.add_argument("--no-split-parents", action="store_true", help="Do not copy split-set parent ROM zips")
    parser.add_argument("--parked-b2s", default="auto", help="Restore parked backglasses as .directb2s: 'auto' (XML-sniff any parked file, default), 'none', or comma-separated suffixes like '.BG,.directb2s.bak'")
    parser.add_argument("--migrate-dmd-positions", action="store_true", help="Convert VPinMAME/DmdDevice.ini per-ROM overrides (disabled DMDs and custom positions/sizes) into per-table [ScoreView] sections in <TableName>.ini")
    parser.add_argument("--force-dmd-ini", action="store_true", help="Also merge [ScoreView] into already-existing 10.9 <TableName>.ini files (preserves all other 10.9 table settings; implies --migrate-dmd-positions)")
    parser.add_argument(
        "--fulldmd-mode",
        choices=list(FULLDMD_MODES),
        default=None,
        help="FullDMD background mode on ScoreView: 'none' (Off / 4:1 DMD only), 'nix' (Static PNG <TableName>.nix layout), or 'pup-video' (Animated Video FullDMD PuP-Pack from Popper media + automatic .nix fallback)",
    )
    parser.add_argument("--generate-nix", action="store_true", help="Generate dual-mode Nixie <TableName>.nix FullDMD layouts from Popper DMD media (16:9 static PNG for direct launch + 4:1 DMD-only for Popper .mp4; uses ffmpeg/PinUPSystem\\Recordings\\ffmpeg.exe if present)")
    parser.add_argument("--dmd-origin", default=None, help="Optional DMD monitor origin X,Y (e.g. 6400,0) for --migrate-dmd-positions when running off-cabinet (auto-detected on Windows or from VPX 10.9 VPinballX.ini)")
    parser.add_argument("--vpx109-ini", default=None, help="Optional path to VPX 10.9 global VPinballX.ini (auto-detected from %%APPDATA%%\\VPinballX\\10.9\\VPinballX.ini on Windows)")
    parser.add_argument("--fix-vpx109-ini", action="store_true", help="Apply recommended Tier 1 fixes (ScoreView priorities, Windowed mode, DOFPath, Frontend TableFolders) to VPX 10.9 VPinballX.ini with an automatic timestamped backup")
    parser.add_argument("--popper-add-109", action="store_true", help="Opt-in: create/update a VPX 10.9 emulator in PUPDatabase.db (sharing existing POPMedia) and import migrated 10.9 tables (Popper must be closed; automatic SQLite backup)")
    parser.add_argument("--popper-emu-name", default=DEFAULT_POPPER_109_EMU_NAME, help=f"Emulator name to use with --popper-add-109 (default: {DEFAULT_POPPER_109_EMU_NAME!r})")
    parser.add_argument("--popper-keep-displays", action="store_true", help="With --popper-add-109, copy 10.8's KeepDisplays setting onto the 10.9 emulator instead of clearing it so Popper keeps driving overlays behind VPX 10.9")
    parser.add_argument("--no-popper-playlists", action="store_true", help="With --popper-add-109, skip cloning manual playlist memberships and creating a VPX 10.9 SQL playlist")
    parser.add_argument("--retire-from-108", action="store_true", help="Safely move verified 10.8 tables (and unshared resources) into a reversible staging folder and remove their 10.8 Popper entries (uses --only or Verified tables in migration_state.json)")
    parser.add_argument("--retire-staging", default=None, help=f"Staging folder root for --retire-from-108 / --list-retired / --restore-retired (default: <source-vpx>/{DEFAULT_RETIRE_STAGING_DIRNAME})")
    parser.add_argument("--no-merge-stats", action="store_true", help="With --retire-from-108, do not merge 10.8 play count/time into the 10.9 Popper entry before removing the 10.8 row")
    parser.add_argument("--no-retire-popper", action="store_true", help="With --retire-from-108, only move 10.8 files to staging and leave PUPDatabase.db untouched")
    parser.add_argument("--list-retired", action="store_true", help="List tables currently staged in _retired_to_109/ and exit")
    parser.add_argument("--restore-retired", default=None, metavar="TABLE_OR_BATCH::TABLE", help="Restore a previously retired table (files + Popper 10.8 rows) from staging (pass --execute to apply)")
    parser.add_argument(
        "--b2s-overlays",
        choices=["reapply", "remove"],
        default=None,
        help="Re-apply (after downloading a new .directb2s) or cleanly remove migrator-embedded ScoreView DMD overlays in --dest-tables using *.b2s-overlay.json sidecars (pass --execute to apply)",
    )
    parser.add_argument("--self-test", action="store_true", help="Run parser checks and exit")
    return parser


def _explicit_cli_dests(parser: argparse.ArgumentParser, argv: Sequence[str]) -> set[str]:
    """Identify which argparse destinations were explicitly supplied on the command line."""

    option_to_dest: dict[str, str] = {}
    for action in parser._actions:
        for opt in action.option_strings:
            option_to_dest[opt] = action.dest
    found: set[str] = set()
    for token in argv:
        if not token.startswith("-"):
            continue
        opt = token.split("=", 1)[0]
        dest = option_to_dest.get(opt)
        if dest:
            found.add(dest)
    return found


def run_init(args: argparse.Namespace, explicit_dests: set[str] | None = None) -> int:
    """Scan the machine (or ``--scan-root``) and write an editable ``migrate_vpx109.ini``."""

    out_path = Path(args.init or DEFAULT_CONFIG_NAME)
    if out_path.exists() and not args.force:
        raise SystemExit(
            f"{out_path} already exists. Pass --force to overwrite it, or edit it directly."
        )
    scan_root = Path(args.scan_root) if args.scan_root else None
    explicit_db = Path(args.source_popper_db) if args.source_popper_db else None
    discovered = discover_cabinet(scan_root=scan_root, explicit_popper_db=explicit_db)
    print_discovery_summary(discovered)
    dest_tables = (
        args.dest_tables
        if (explicit_dests and "dest_tables" in explicit_dests)
        else suggest_dest_tables(discovered, scan_root)
    )
    mode = "hardlink" if args.hardlink else ("move" if args.move else "copy")
    init_migrate_dmd = (
        bool(args.migrate_dmd_positions or args.force_dmd_ini)
        if (explicit_dests and ("migrate_dmd_positions" in explicit_dests or "force_dmd_ini" in explicit_dests))
        else True
    )
    init_fulldmd_mode = (
        normalize_fulldmd_mode(args.fulldmd_mode, generate_nix=bool(args.generate_nix))
        if (explicit_dests and ("fulldmd_mode" in explicit_dests or "generate_nix" in explicit_dests))
        else "pup-video"
    )
    content = render_config_ini(
        discovered,
        dest_tables=dest_tables,
        mode=mode,
        recursive=bool(args.recursive),
        include_tests=bool(args.include_tests),
        copy_media=not bool(args.no_media),
        skip_menu_media=bool(args.skip_menu_media),
        empty_vpreg=bool(args.empty_vpreg),
        split_parents=not args.no_split_parents,
        parked_b2s=args.parked_b2s,
        migrate_dmd_positions=init_migrate_dmd,
        force_dmd_ini=bool(args.force_dmd_ini),
        generate_nix=bool(args.generate_nix),
        dmd_origin=str(args.dmd_origin or ""),
        html_report=not args.no_html,
        fulldmd_mode=init_fulldmd_mode,
    )
    _atomic_write_bytes(out_path, content.encode("utf-8"))
    print(f"\nWrote config file: {out_path.resolve()}")
    print("Review or adjust any paths in that file, then run:")
    print(f"  python {Path(sys.argv[0]).name} --dry-run")
    print(f"  python {Path(sys.argv[0]).name} --execute")
    return 0


def _prompt(message: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{message}{suffix}: ").strip()
    except EOFError:
        return default
    return answer if answer else default


def run_interactive(args: argparse.Namespace) -> int:
    """Guided step-by-step wizard for cabinet owners who prefer not to pass CLI flags."""

    print("VPX 10.8 -> 10.9 Cabinet Migrator (Interactive Mode)")
    print("=" * 52)
    config_path = Path(args.config or DEFAULT_CONFIG_NAME)
    discovered: dict[str, DiscoveredPath]

    use_existing = False
    if config_path.is_file() and not args.no_config:
        ans = _prompt(f"Found existing config {config_path}. Load it? (y/n)", "y").casefold()
        use_existing = ans in {"y", "yes"}

    if use_existing:
        cfg = load_config_ini(config_path)
        discovered = {}
        for key, _label, _kind in PATH_CONFIG_KEYS:
            val = cfg.paths.get(key)
            p = Path(val) if val else None
            exists = p is not None and (p.is_file() if _kind == "file" else p.is_dir())
            discovered[key] = DiscoveredPath(
                p if exists else None,
                "config file" if exists else "not found",
                _summarize_path(key, p) if exists else "",
            )
        dest_tables = cfg.paths.get("dest_tables", args.dest_tables)
        mode = str(cfg.options.get("mode", "copy"))
        copy_media = bool(cfg.options.get("copy_media", True))
        migrate_dmd = bool(cfg.options.get("migrate_dmd_positions", False))
        force_dmd = bool(cfg.options.get("force_dmd_ini", False))
        gen_nix = bool(cfg.options.get("generate_nix", False))
        dmd_origin_str = str(cfg.options.get("dmd_origin", "") or "")
    else:
        scan_root_str = args.scan_root or _prompt(
            "Scan a specific backup/drive root? (leave blank to auto-detect this PC)", ""
        )
        scan_root = Path(scan_root_str) if scan_root_str else None
        explicit_db = Path(args.source_popper_db) if args.source_popper_db else None
        discovered = discover_cabinet(scan_root=scan_root, explicit_popper_db=explicit_db)
        dest_tables = (
            args.dest_tables
            if args.dest_tables != DEFAULT_DEST_TABLES
            else suggest_dest_tables(discovered, scan_root)
        )
        mode = "hardlink" if args.hardlink else ("move" if args.move else "copy")
        copy_media = not bool(args.no_media)
        force_dmd = bool(args.force_dmd_ini)
        migrate_dmd = bool(args.migrate_dmd_positions) or force_dmd
        gen_nix = bool(args.generate_nix)
        dmd_origin_str = str(args.dmd_origin or "")

    while True:
        print_discovery_summary(discovered)
        choice = _prompt(
            f"\nEnter a number (1-{len(PATH_CONFIG_KEYS)}) to edit a path, or press Enter to continue",
            "",
        )
        if not choice:
            break
        if choice.isdigit() and 1 <= int(choice) <= len(PATH_CONFIG_KEYS):
            key, label, kind = PATH_CONFIG_KEYS[int(choice) - 1]
            current = str(discovered[key].path) if discovered[key].path else ""
            new_val = _prompt(f"New path for {label} (type '-' to clear)", current)
            if new_val == "-":
                discovered[key] = DiscoveredPath(None, "cleared")
            elif new_val:
                p = Path(new_val)
                discovered[key] = DiscoveredPath(p, "manual", _summarize_path(key, p))
        else:
            print(f"Invalid selection. Enter a number from 1 to {len(PATH_CONFIG_KEYS)}, or press Enter.")

    dest_tables = _prompt("\nDestination VPX 10.9 Tables folder", dest_tables)

    print("\nTransfer mode:")
    print("  1. Copy     (safest - leaves your 10.8 install untouched)")
    hl_note = (
        "saves disk space on the same NTFS drive; mutable saves are still copied"
        if sys.platform == "win32"
        else "dry-run preview only on macOS/Linux — run on Windows NTFS to execute"
    )
    print(f"  2. Hardlink ({hl_note})")
    print("  3. Move     (moves single-table files; shared files stay copied in 10.8)")
    mode_default = {"copy": "1", "hardlink": "2", "move": "3"}.get(mode, "1")
    mode_pick = _prompt("Choose transfer mode (1/2/3)", mode_default)
    mode = {"1": "copy", "2": "hardlink", "3": "move"}.get(mode_pick, "copy")

    media_default = "y" if copy_media else "n"
    media_hint = (
        "hardlink uses no extra disk space"
        if mode == "hardlink"
        else "skip if PinUP Popper will keep reading POPMedia"
    )
    media_ans = _prompt(
        f"Copy Popper media into each table's medias/ folder ({media_hint})? (y/n)",
        media_default,
    ).casefold()
    copy_media = media_ans in {"y", "yes"}

    dmd_default = "y" if migrate_dmd else "n"
    dmd_ans = _prompt(
        "Migrate VPinMAME/DmdDevice.ini per-ROM overrides into per-table [ScoreView] .ini files? (y/n)",
        dmd_default,
    ).casefold()
    migrate_dmd = dmd_ans in {"y", "yes"}
    if migrate_dmd:
        force_ans = _prompt(
            "Also merge [ScoreView] into already-existing 10.9 <TableName>.ini files (preserves other 10.9 settings)? (y/n)",
            "y" if force_dmd else "n",
        ).casefold()
        force_dmd = force_ans in {"y", "yes"}
        if sys.platform != "win32":
            dmd_origin_str = _prompt(
                "Optional DMD monitor origin X,Y (e.g. 6400,0; leave blank to only convert disabled/size-only entries)",
                dmd_origin_str,
            )
    else:
        force_dmd = False

    nix_ans = _prompt(
        "Generate dual-mode Nixie .nix FullDMD layouts from Popper DMD media (static PNG direct + .mp4 via Popper)? (y/n)",
        "y" if gen_nix else "n",
    ).casefold()
    gen_nix = nix_ans in {"y", "yes"}

    save_ans = _prompt(f"Save settings to {config_path}? (y/n)", "y").casefold()
    if save_ans in {"y", "yes"}:
        content = render_config_ini(
            discovered,
            dest_tables=dest_tables,
            mode=mode,
            copy_media=copy_media,
            migrate_dmd_positions=migrate_dmd,
            force_dmd_ini=force_dmd,
            fulldmd_mode=fulldmd_mode,
            generate_nix=gen_nix,
            dmd_origin=dmd_origin_str,
        )
        _atomic_write_bytes(config_path, content.encode("utf-8"))
        print(f"Saved {config_path}")

    # Populate args from chosen settings
    for key, _label, _kind in PATH_CONFIG_KEYS:
        item = discovered.get(key)
        setattr(args, key, str(item.path) if item and item.path else None)
    args.dest_tables = dest_tables
    args.move = mode == "move"
    args.hardlink = mode == "hardlink"
    args.no_media = not copy_media
    args.migrate_dmd_positions = migrate_dmd
    args.force_dmd_ini = force_dmd
    args.generate_nix = gen_nix
    args.dmd_origin = dmd_origin_str or None
    args._layout = None

    print("\nWhat would you like to do now?")
    print("  1. Preview full cabinet (dry-run -> CSV + HTML report) [Recommended]")
    print("  2. Test-migrate 1 single table first (--only)")
    print("  3. Run full migration now (--execute)")
    print("  4. Sync Popper media only into existing 10.9 folders (--media-only)")
    print("  5. Exit (config saved)")
    def _run_and_offer_report() -> int:
        rc = run(args)
        if not getattr(args, "no_html", False):
            try:
                html_path = layout_for(args).report.with_suffix(".html")
                if html_path.is_file():
                    open_ans = _prompt(
                        f"\nOpen {html_path.name} in your browser now? (y/n)", "y"
                    ).casefold()
                    if open_ans in {"y", "yes"}:
                        import webbrowser

                        webbrowser.open(html_path.resolve().as_uri())
            except Exception:
                pass
        return rc

    action = _prompt("Choose an action (1/2/3/4/5)", "1")
    if action == "5":
        return 0
    if action == "4":
        args.media_only = True
        args.no_media = False
        exec_ans = _prompt("Execute media sync now (y) or dry-run preview only (n)?", "n").casefold()
        args.execute = exec_ans in {"y", "yes"}
        args.dry_run = not args.execute
        return _run_and_offer_report()
    if action == "2":
        tables_item = discovered.get("source_tables")
        if tables_item is None or tables_item.path is None or not tables_item.path.is_dir():
            print("Cannot pick a table because the Tables folder was not found.")
            return 1
        stems = sorted(
            p.stem for p in tables_item.path.iterdir() if p.is_file() and p.suffix.casefold() == ".vpx"
        )
        needle = _prompt("Enter a table name (or part of its name) to search", "")
        matches = [s for s in stems if needle.casefold() in s.casefold()] if needle else stems[:15]
        if not matches:
            print(f"No table matched '{needle}'.")
            return 1
        for idx, name in enumerate(matches[:20], start=1):
            print(f"  {idx:2d}. {name}")
        pick = _prompt("Pick table number", "1")
        if not pick.isdigit() or not (1 <= int(pick) <= min(20, len(matches))):
            print("Invalid selection.")
            return 1
        args.only = [matches[int(pick) - 1]]
        exec_ans = _prompt("Execute this 1-table test (y) or dry-run only (n)?", "n").casefold()
        args.execute = exec_ans in {"y", "yes"}
        args.dry_run = not args.execute
        return _run_and_offer_report()
    if action == "3":
        confirm = _prompt(
            f"Confirm {mode.upper()} migration into {dest_tables}? Type YES to proceed", ""
        )
        if confirm != "YES":
            print("Cancelled. Running dry-run instead.")
            args.execute = False
            args.dry_run = True
        else:
            args.execute = True
            args.dry_run = False
        return _run_and_offer_report()
    args.execute = False
    args.dry_run = True
    return _run_and_offer_report()


def select_plans(plans: Sequence[TablePlan], only: Sequence[str]) -> None:
    if not only:
        return
    wanted = {item.casefold() for item in only}
    known = {plan.stem.casefold() for plan in plans}
    missing = sorted(wanted - known)
    if missing:
        raise SystemExit("No table matches --only: " + ", ".join(missing))
    for plan in plans:
        plan.selected = plan.stem.casefold() in wanted


def run(args: argparse.Namespace) -> int:
    if args.dry_run and args.execute:
        eprint("Both --dry-run and --execute were given. Staying in dry-run.")
        args.execute = False
    if args.move and args.hardlink:
        eprint("Both --move and --hardlink were given; using --hardlink (non-destructive).")
        args.move = False
    media_only = bool(getattr(args, "media_only", False))
    if media_only and getattr(args, "no_media", False):
        args.no_media = False
    dry_run = not args.execute
    if getattr(args, "b2s_overlays", None):
        layout = layout_for(args)
        b2s_act = str(args.b2s_overlays)
        res = manage_b2s_overlays(layout.dest, b2s_act, only=args.only or (), dry_run=dry_run)
        prefix = "[DRY-RUN] " if dry_run else ""
        print(f"{prefix}B2S ScoreView overlays ({b2s_act}) in {layout.dest}:")
        for line in res["details"]:
            print("  " + line)
        cnt = res["counts"]
        print(
            f"\nSummary: applied={cnt['applied']} removed={cnt['removed']} "
            f"already_present={cnt['already_present']} skipped={cnt['skipped']} errors={cnt['errors']}"
        )
        if dry_run:
            print("Dry-run only. Pass --execute to apply.")
        return 1 if cnt["errors"] else 0

    if getattr(args, "list_retired", False):
        layout = layout_for(args)
        staging_root = (
            Path(args.retire_staging)
            if getattr(args, "retire_staging", None)
            else default_retire_staging_root(layout.vpx_root)
        )
        batches = list_retired_batches(staging_root)
        if not batches:
            print(f"No retired tables found in {staging_root}")
            return 0
        print(f"Retired tables in {staging_root}:")
        for b in batches:
            print(f"\nBatch {b['batch']} ({b['created_at']}):")
            for t in b["tables"]:
                db_tag = " + Popper 10.8 row" if t["has_popper_row"] else ""
                print(f"  - {t['stem']}  ({t['file_count']} item(s), {t['size']}{db_tag})")
        return 0

    if getattr(args, "restore_retired", None):
        layout = layout_for(args)
        staging_root = (
            Path(args.retire_staging)
            if getattr(args, "retire_staging", None)
            else default_retire_staging_root(layout.vpx_root)
        )
        spec = str(args.restore_retired).strip()
        req_batch: str | None = None
        req_stem = spec
        if "::" in spec:
            req_batch, req_stem = spec.split("::", 1)
            req_batch = req_batch.strip()
            req_stem = req_stem.strip()
        batches = list_retired_batches(staging_root)
        match_batch: Path | None = None
        match_table: dict[str, Any] | None = None
        for b in batches:
            if req_batch and b["batch"] != req_batch:
                continue
            for t in b["tables"]:
                if t["stem"].casefold() == req_stem.casefold():
                    match_batch = Path(b["batch_dir"])
                    match_table = t
                    break
            if match_batch is not None:
                break
        if match_batch is None or match_table is None:
            raise SystemExit(f"Retired table {spec!r} not found in {staging_root}")
        if dry_run:
            db_tag = " and Popper 10.8 DB row" if match_table["has_popper_row"] else ""
            print(
                f"[DRY-RUN] Would restore {match_table['stem']} from batch {match_batch.name} "
                f"({match_table['file_count']} staged item(s), {match_table['size']}{db_tag})."
            )
            print("Pass --execute to apply the restore.")
            return 0
        res = restore_retired_table(
            match_batch,
            match_table["stem"],
            popper_db=layout.popper_db,
            dest_tables=layout.dest,
        )
        print(
            f"Restored {res['stem']}: {res['restored_files']} file(s)/folder(s) moved back, "
            f"{res['restored_db_rows']} Popper DB row(s) restored."
        )
        if res.get("db_backup"):
            print(f"Popper DB backup: {res['db_backup']}")
        return 0

    if dry_run and not args.dry_run:
        eprint("No --execute flag. Previewing only. Pass --execute to apply the plan.")
    refuse_writes_into_sources(args)
    if args.execute and args.hardlink:
        hl_layout = layout_for(args)
        hl_source = hl_layout.media_root if media_only else hl_layout.tables
        hl_issue = hardlink_execution_issue(hl_source, hl_layout.dest)
        if hl_issue:
            raise SystemExit(hl_issue)
    try:
        cabinet = Cabinet.open(args)
    except SystemExit:
        raise
    except OSError as exc:
        raise SystemExit(f"Could not read the cabinet folders: {exc}") from exc
    if media_only:
        eprint(f"mode: media-only (syncing from {cabinet.media_root} into {cabinet.dest})")
    else:
        if not cabinet.vpinmame.is_dir():
            eprint(f"warning: VPinMAME folder not found: {cabinet.vpinmame}")
        if cabinet.prefer_vpxtool and cabinet.vpxtool:
            eprint(f"script extractor: vpxtool ({cabinet.vpxtool})")
        else:
            eprint("script extractor: built-in CFB reader (zero-dependency)")

    layout = layout_for(args)
    database = layout.popper_db
    try:
        popper_games = load_popper_games(database, prefer_109=media_only)
    except sqlite3.Error as exc:
        eprint(f"warning: could not read Popper database ({exc}); continuing without it")
        popper_games = {}
    if popper_games:
        eprint(f"Popper game records: {len(popper_games)}")

    plans: list[TablePlan] = []
    if media_only:
        dest_tables = discover_dest_tables(cabinet.dest)
        eprint(f"scanning {len(dest_tables)} migrated table folders under {cabinet.dest}")
        for dest_dir, vpx in dest_tables:
            plans.append(plan_media_only(dest_dir, vpx, cabinet, popper_games))
    else:
        tables, skipped = discover_tables(
            cabinet, args.include_tests, layout.skip_stems, recursive=bool(args.recursive)
        )
        eprint(f"scanning {len(tables)} tables ({skipped} skipped from IgnoreFileScan)")

        def _scan_one(vpx_path: Path) -> TablePlan:
            try:
                return analyze_table(vpx_path, cabinet, popper_games)
            except Exception as exc:  # keep scanning the rest of the cabinet
                plan = TablePlan(stem=vpx_path.stem, vpx=vpx_path, dest_dir=cabinet.dest / vpx_path.stem)
                plan.error = str(exc)
                plan.warnings.append(f"scan failed: {exc}")
                traceback.print_exc()
                return plan

        if len(tables) > 4:
            ordered_plans: list[TablePlan | None] = [None] * len(tables)
            done = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                fut_map = {pool.submit(_scan_one, vpx): idx for idx, vpx in enumerate(tables)}
                for fut in concurrent.futures.as_completed(fut_map):
                    idx = fut_map[fut]
                    plan = fut.result()
                    ordered_plans[idx] = plan
                    done += 1
                    eprint(f"scan {done}/{len(tables)} {plan.stem}")
            plans.extend(p for p in ordered_plans if p is not None)
        else:
            for index, vpx in enumerate(tables, start=1):
                eprint(f"scan {index}/{len(tables)} {vpx.stem}")
                plans.append(_scan_one(vpx))
    downgraded = apply_share_policy(plans, args.move, hardlink=bool(args.hardlink))
    if downgraded:
        eprint(
            "warning: one or more tables failed to scan; downgraded --move to COPY so shared "
            "assets are not moved out from under failed tables"
        )
    try:
        select_plans(plans, args.only)
    except SystemExit:
        raise

    size_estimate = compute_size_estimates(
        plans, move=bool(args.move) and not downgraded, hardlink=bool(args.hardlink)
    )
    already_migrated, partial_new_counts = detect_existing_migrations(plans, media_only=media_only)
    if already_migrated:
        selected_existing = sum(1 for p in plans if p.selected and p.stem in already_migrated)
        eprint(
            f"already migrated in destination: {len(already_migrated)} of {len(plans)} table(s) "
            f"({selected_existing} in current selection will be skipped)"
        )
    if getattr(args, "retire_from_108", False):
        if args.only:
            target_stems = [p.stem for p in plans if p.selected]
        else:
            st_map = load_migration_state(cabinet.dest)
            target_stems = [
                entry["stem"]
                for entry in st_map.values()
                if entry.get("status") == "verified"
            ]
        if not target_stems:
            eprint(
                "No tables selected to retire. Pass --only \"<TableName>\" or mark tables "
                "as Verified in the Web UI (saved in migration_state.json) first."
            )
            return 0
        staging_root = (
            Path(args.retire_staging)
            if getattr(args, "retire_staging", None)
            else default_retire_staging_root(cabinet.vpx_root)
        )
        retire_res = execute_retire_tables(
            target_stems,
            plans,
            cabinet,
            popper_db=database,
            staging_root=staging_root,
            retire_popper_db=not bool(getattr(args, "no_retire_popper", False)),
            merge_stats=not bool(getattr(args, "no_merge_stats", False)),
            dry_run=dry_run,
        )
        eligible_items = [it for it in retire_res.items if it.eligible]
        skipped_items = [it for it in retire_res.items if not it.eligible]
        prefix = "[DRY-RUN] " if dry_run else ""
        print(
            f"\n{prefix}Retire from 10.8 ({len(eligible_items)} eligible, "
            f"{len(skipped_items)} skipped, staging: {retire_res.staging_root}):"
        )
        for it in eligible_items:
            shared_note = f" | kept shared: {', '.join(it.kept_shared)}" if it.kept_shared else ""
            db_note = " | remove 10.8 Popper row" if it.popper_108_game_id is not None else ""
            print(
                f"  [OK] {it.stem}: {len(it.retire_paths)} item(s) ({format_bytes(it.size_bytes)})"
                f"{db_note}{shared_note}"
            )
        for it in skipped_items:
            print(f"  [SKIP] {it.stem}: {it.reason}")
        if not dry_run and retire_res.batch_dir is not None:
            print(
                f"\nStaged {retire_res.retired_count} table(s) ({retire_res.moved_paths_count} item(s)) "
                f"into {retire_res.batch_dir}"
            )
            if retire_res.popper_removed_count:
                print(
                    f"Removed {retire_res.popper_removed_count} 10.8 Popper row(s) "
                    f"(merged stats for {retire_res.stats_merged_count}); "
                    f"backup: {retire_res.db_backup_path}"
                )
        elif dry_run:
            print("\nDry-run only. Pass --execute to move these 10.8 files to staging.")
        return 0

    failed_transfers = 0
    for plan in plans:
        if plan.selected:
            if plan.stem in already_migrated:
                print(f"\n{plan.stem}  [already migrated - skipped]")
                continue
            print_plan(plan, dry_run)
            if args.execute:
                table_failed = 0
                for transfer in plan.transfers:
                    try:
                        status = execute_transfer(transfer, dry_run=False)
                    except OSError as exc:
                        status = "error"
                        failed_transfers += 1
                        table_failed += 1
                        plan.warnings.append(f"transfer failed for {transfer.dest.name}: {exc}")
                    transfer.status = status
                    if status not in {"copied", "moved", "hardlinked", "created", "updated", "removed", "planned"}:
                        if status != "error":
                            plan.warnings.append(f"{transfer.dest.name}: {status}")
                if table_failed == 0:
                    already_migrated.add(plan.stem)
                    partial_new_counts.pop(plan.stem, None)

    if getattr(args, "popper_add_109", False):
        if database is None or not database.is_file():
            eprint("Popper database not found; cannot run --popper-add-109.")
        else:
            target_plans = [p for p in plans if p.selected] if args.only else list(plans)
            copy_pl = not bool(getattr(args, "no_popper_playlists", False))
            pop_res = execute_popper_add_109(
                database,
                target_plans,
                cabinet.dest,
                emu_name=str(getattr(args, "popper_emu_name", DEFAULT_POPPER_109_EMU_NAME)),
                copy_playlists=copy_pl,
                create_playlist=copy_pl,
                clear_keep_displays=not bool(getattr(args, "popper_keep_displays", False)),
                dry_run=dry_run,
                include_planned_unmigrated=dry_run,
            )
            to_add_n = sum(1 for it in pop_res.items if it.status == "add")
            already_n = sum(1 for it in pop_res.items if it.status == "already_in_109")
            not_mig_n = sum(1 for it in pop_res.items if it.status == "not_migrated")
            emu_action = "create emulator" if pop_res.will_create_emulator else f"use emulator ID {pop_res.emu109_id}"
            if dry_run:
                print(
                    f"\n[DRY-RUN] Popper 10.9 ({pop_res.emu_name}): would {emu_action}, "
                    f"add {to_add_n} table(s) ({already_n} already in 10.9, {not_mig_n} not migrated)"
                    + (", create SQL playlist" if (copy_pl and pop_res.will_create_playlist) else "")
                )
            else:
                print(
                    f"\nPopper 10.9 ({pop_res.emu_name}, EMUID={pop_res.emu109_id}): "
                    f"added {pop_res.added_count} table(s), copied {pop_res.playlists_copied} playlist "
                    f"membership(s) ({already_n} already in 10.9, {not_mig_n} not migrated)."
                )
                if pop_res.backup_path is not None:
                    print(f"Popper DB backup: {pop_res.backup_path}")
            for w in pop_res.warnings:
                print(f"  Note: {w}")

    if getattr(args, "fix_vpx109_ini", False):
        ini_chk = cabinet.vpx109_ini_check
        if ini_chk is None or not ini_chk.exists or ini_chk.ini_path is None:
            eprint("VPinballX.ini not found; pass --vpx109-ini PATH to specify it explicitly.")
        else:
            pending_t1 = [fx for fx in ini_chk.fixes if fx.tier == 1 and fx.needs_fix]
            if not pending_t1:
                print(f"VPinballX.ini ({ini_chk.ini_path}) already matches all recommended settings.")
            elif dry_run:
                print(f"\n[DRY-RUN] Would update {ini_chk.ini_path} (after creating timestamped .bak backup):")
                for fx in pending_t1:
                    for k, v in fx.updates.items():
                        print(f"  [{fx.section}] {k}: {fx.current.get(k, '(unset)')} -> {v}")
            else:
                bak, n_keys = apply_vpx109_ini_fixes(ini_chk.ini_path, pending_t1)
                print(f"\nUpdated {n_keys} setting(s) in {ini_chk.ini_path} (backup saved: {bak.name})")
                cabinet.vpx109_ini_check = inspect_vpx109_ini(
                    ini_chk.ini_path,
                    dest_tables=cabinet.dest,
                    dof_check=cabinet.dof_check,
                    default_dmd_monitor=cabinet.default_dmd_monitor,
                    display_ids_by_origin=cabinet.vpx109_display_ids,
                )
    report = layout_for(args).report
    orphans = find_orphan_sidecar_dirs(plans, cabinet)
    reported = [plan for plan in plans if plan.selected] if args.only else list(plans)
    archived_csv = archive_existing_report(report)
    if archived_csv is not None:
        eprint(f"archived previous CSV report -> {archived_csv.name}")
    write_report(reported, report, dry_run or not args.execute)
    html_report: Path | None = None
    if not getattr(args, "no_html", False):
        html_report = report.with_suffix(".html")
        archived_html = archive_existing_report(html_report)
        if archived_html is not None:
            eprint(f"archived previous HTML report -> {archived_html.name}")
        write_html_report(
            reported,
            html_report,
            dry_run or not args.execute,
            size_estimate,
            dest_tables=cabinet.dest,
            dmd_global=cabinet.dmddevice_global,
            screenres=cabinet.screenres_summary,
            dof_check=cabinet.dof_check,
            vpx109_ini_check=cabinet.vpx109_ini_check,
            migrated_stems=already_migrated,
            partial_new_counts=partial_new_counts,
            orphans=orphans,
        )
    if orphans:
        print(
            f"Folders next to your .vpx files that no table claimed ({len(orphans)}); "
            "review and copy by hand if needed: " + ", ".join(orphans)
        )
    print_checklist(
        cabinet.dest,
        cabinet.vpx_root,
        dmd_global=cabinet.dmddevice_global,
        screenres=cabinet.screenres_summary,
        dof_check=cabinet.dof_check,
        vpx109_ini_check=cabinet.vpx109_ini_check,
    )
    print_summary(plans, dry_run, report, size_estimate=size_estimate, html_report=html_report)
    if dry_run:
        print("\nDry-run only. Pass --execute to apply these changes.")
    return 1 if failed_transfers else 0


def run_self_test() -> int:
    """Check the script parser, alias resolution, and the empty VPReg document."""

    medieval = """
    'Const cGameName = "mm_10"
    Const cGameName="mm_109c" 'Unofficial
    .GameName = cGameName
    ExecuteGlobal GetTextFile("core.vbs")
    ExecuteGlobal GetTextFile("controller.vbs")
    """
    info = parse_script(medieval)
    assert info.roms == ["mm_109c"], info.roms
    assert info.alternate_roms == ["mm_10"], info.alternate_roms
    switched = """
    'Const cGameName = "mm_10"
    'Const cGameName = "mm_109"
    '  If cGameName = "jd_l1" Then
    '  cGameName = "rom_name"
    Const cGameName = "mm_109c"
    """
    switched_info = parse_script(switched)
    assert switched_info.roms == ["mm_109c"]
    assert switched_info.alternate_roms == ["mm_10", "mm_109"], switched_info.alternate_roms

    sample = PopperRecord(
        rom="afm_113",
        display="Attack from Mars (Bally 1995)",
        year=1995,
        manufacturer="Bally",
        authors=["G5k", "DJRobX"],
        ipdb="3781",
        tags=["FastFlips", "PuP-Pack"],
        designer="Brian Eddy",
        players=4,
        game_type="SS",
        theme="Aliens - Martians - Fantasy",
        version="1.1",
        last_run="2025-10-26T20:14:05",
        start_count=53,
        run_time=6881,
    )
    document = json.loads(build_table_info(sample, sample.display, "afm_113b"))
    assert document["Info"]["Title"] == sample.display
    assert document["Info"]["ROM"] == "afm_113b"
    assert document["Info"]["Year"] == 1995
    assert document["Info"]["Designer"] == "Brian Eddy"
    assert document["User"]["StartCount"] == 53
    assert document["User"]["Tags"] == ["FastFlips", "PuP-Pack"]
    assert "VPX" not in document
    assert "Description" not in document["Info"]
    bare = json.loads(build_table_info(None, "No Database", None))
    assert bare == {"Info": {"Title": "No Database"}}
    assert [name.casefold() for name in info.includes] == ["core.vbs", "controller.vbs"]

    wizard = r"""
    Const cGameName = "woz_original"
    Const tempcGameName = "WoZ"
    DirName = curDir & "\" & tempcGameName & ".UltraDMD"
    UltraDMD.SetProjectFolder DirName
    """
    info = parse_script(wizard)
    assert info.roms == ["woz_original"], info.roms
    assert info.project_folders == ["WoZ.UltraDMD"], info.project_folders

    jaws = r"""
    Const cGameName = "Jaws"
    Sub myPlayMusicForMode(Mode)
    Case 1: song = "Jaws\Music_Theme.mp3": endmusic: playmusic song
    End Sub
    UltraDMD.SetProjectFolder curDir & "\Jaws.UltraDMD"
    """
    info = parse_script(jaws)
    assert info.roms == ["Jaws"]
    assert info.music == [r"Jaws\Music_Theme.mp3"], info.music
    assert info.dynamic_music == 1, info.dynamic_music
    assert info.project_folders == ["Jaws.UltraDMD"], info.project_folders

    kiss = """
    ExecuteGlobal GetTextFile("core.vbs")
    ExecuteGlobal GetTextFile("KISSMusic.vbs")
    Const cGameName = "kiss_original_2016"
    """
    info = parse_script(kiss)
    assert "KISSMusic.vbs" in info.includes
    assert "core.vbs" in info.includes

    # Scared Stiff: `If cGameName = "SS_01" then` is a comparison, not an active override,
    # while SS_01 is still collected into alternate_roms so all potential ROMs are copied.
    scared = """
    'Const cGameName = "SS_01"
    Const cGameName = "SS_15"
    If cGameName = "SS_01" then
        x = 1
    End If
    """
    scared_info = parse_script(scared)
    assert scared_info.roms == ["SS_15"], scared_info.roms
    assert "SS_01" in scared_info.alternate_roms, scared_info.alternate_roms

    # Twilight Zone: Select Case Romset evaluates Romset = 0 -> tz_94ch active, tz_94h alternate.
    tz = """
    Romset = 0
    Select Case Romset
    Case 0: cGameName = "tz_94ch"
    Case 1: cGameName = "tz_94h"
    End Select
    """
    tz_info = parse_script(tz)
    assert tz_info.roms == ["tz_94ch"], tz_info.roms
    assert tz_info.alternate_roms == ["tz_94h"], tz_info.alternate_roms

    # Black Hole: single-line If RomSet = N then cGameName=...
    bh = """
    RomSet = 5
    If RomSet = 1 then cGameName="blckhole":DisplayTimer6.Enabled = true End If
    If RomSet = 5 then cGameName="blkhole7":DisplayTimer7.Enabled = true End If
    If RomSet = 6 then cGameName="blkhol7s":DisplayTimer7.Enabled = true End If
    """
    bh_info = parse_script(bh)
    assert bh_info.roms == ["blkhole7"], bh_info.roms
    assert set(bh_info.alternate_roms) == {"blckhole", "blkhol7s"}, bh_info.alternate_roms

    # Haunted House: multi-line If/Else/End If
    hh = """
    Dim RomSet: RomSet = 1
    If RomSet = 1 then
        cGameName = "hh"
    Else
        cGameName = "hh7"
    End If
    """
    hh_info = parse_script(hh)
    assert hh_info.roms == ["hh"], hh_info.roms
    assert hh_info.alternate_roms == ["hh7"], hh_info.alternate_roms

    # Comma-separated Const, `&` inside quotes, comment ending with ` _`, FlexDMD, PuP, VPinSPA
    misc = r"""
    ' A comment ending in underscore _
    Const cGameName="poto",UseSolenoids=2
    Const myGameName = "gameofthrones"
    Const pGameName = "IM_LOTB"
    cPuPPack = "pup-pack_name"
    PuPlayer.B2SInit "", pGameName
    .ProjectFolder = ".\" & myGameName & ".FlexDMD\"
    Dim MusicSubDirectory : MusicSubDirectory = "TNA\"
    playmedia "player1.wav", "Music", pAudio
    PlayMusic "gotham" & INT(RND*4)+1 & ".mp3"
    SaveValue cGameName, "HighScore1", 100
    Set Controller = CreateObject("VPinSPA.Controller")
    """
    misc_info = parse_script(misc)
    assert misc_info.roms == ["poto"], misc_info.roms
    assert misc_info.pup_packs == ["IM_LOTB"], misc_info.pup_packs
    assert "gameofthrones.FlexDMD" in misc_info.project_folders, misc_info.project_folders
    assert "TNA" in misc_info.music_folders, misc_info.music_folders
    assert "gotham" in misc_info.music_prefixes, misc_info.music_prefixes
    assert "player1.wav" not in misc_info.music, misc_info.music
    assert "poto" in misc_info.vpreg_keys, misc_info.vpreg_keys
    assert misc_info.uses_vpinspa is True
    assert eval_vbs_expr('"Cheech & Chong" & " - Trip"', {}, False) == "Cheech & Chong - Trip"

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        roms = root / "roms"
        roms.mkdir()
        parent = roms / "afm_113.zip"
        child = roms / "afm_113b.zip"
        parent.write_bytes(b"p" * 1000)
        child.write_bytes(b"c" * 100)
        (roms / "mm_10.zip").write_bytes(b"p" * 5000)
        (roms / "mm_109.zip").write_bytes(b"s" * 100)
        (roms / "mm_109c.zip").write_bytes(b"c" * 100)
        (roms / "acd_170.zip").write_bytes(b"p" * 1000)
        (roms / "acd_170hc.zip").write_bytes(b"f" * 900)
        zips = zip_index(roms, DirCache())
        aliases = {"afm_113bw": "afm_113", "taf_l7_bw": "taf_l7"}
        owned, chain = resolve_rom("afm_113b", aliases, zips)
        assert owned == child and chain == [], (owned, chain)
        parents = split_set_parents(child, zips)
        assert [path.name for path, _reason in parents] == ["afm_113.zip"], parents
        medieval = zips["mm_109c"]
        assert [path.name for path, _reason in split_set_parents(medieval, zips)] == ["mm_10.zip"]
        full, _chain = resolve_rom("acd_170hc", aliases, zips)
        assert full is not None and split_set_parents(full, zips) == []
        aliased, chain = resolve_rom("afm_113bw", aliases, zips)
        assert aliased == parent and chain == ["afm_113"], (aliased, chain)
        missing, chain = resolve_rom("taf_l7_bw", aliases, zips)
        assert missing is None and chain == ["taf_l7"]

        # gamelist.txt family split-set parent resolution (non-prefix tz_94h -> tz_92, ignoring tz_p4)
        for zname, members in [
            ("tz_92.zip", {"tzone9_2.rom": b"a" * 300, "tzu14_l2.rom": b"b" * 1000}),
            ("tz_94h.zip", {"tz_94h.rom": b"c" * 300}),
            ("tz_p4.zip", {"tz_p4.rom": b"d" * 300, "u14.rom": b"e" * 1500, "u15.rom": b"f" * 500}),
        ]:
            with zipfile.ZipFile(roms / zname, "w") as zf:
                for mname, mdata in members.items():
                    zf.writestr(mname, mdata)
        gamelist_path = root / "gamelist.txt"
        gamelist_path.write_text(
            "| Twilight Zone (9.2)              |  Yes  |  Yes  | Yes(2)|  Yes  | tz_92    |\n"
            "| Twilight Zone (9.4H)             |  Yes  |  Yes  | Yes(2)|  Yes  | tz_94h   |\n"
            "| Twilight Zone (P-4 Prototype)    |  Yes  |  Yes  | Yes(2)|  Yes  | tz_p4    |\n",
            encoding="utf-8",
        )
        zips_tz = zip_index(roms, DirCache())
        families = load_gamelist_families(root)
        tz_parents = split_set_parents(zips_tz["tz_94h"], zips_tz, gamelist_families=families)
        assert [p.name for p, _r in tz_parents] == ["tz_92.zip"], tz_parents

        def make_cabinet(**overrides: object) -> Cabinet:
            values: dict[str, object] = dict(
                vpx_root=root,
                vpinmame=root,
                tables=root,
                music=root,
                pov_dir=root,
                scripts_dir=root,
                user_dir=root,
                media_root=root,
                pup_root=root,
                dest=root / "out",
                vpxtool=None,
                cache=DirCache(),
                aliases={},
                zips=zips,
                nvram={},
                cfg={},
                altsound={},
                altcolor={},
                pupvideos={},
                povs={},
                scripts={},
                user_files={},
                dmd_dirs={},
                media={},
                media_labels={},
                music_by_name={},
                empty_vpreg=False,
                parked_b2s=("auto", ()),
                split_parents=True,
            )
            values.update(overrides)
            return Cabinet(**values)  # type: ignore[arg-type]

        active = TablePlan(stem="Medieval Madness", vpx=root / "MM.vpx", dest_dir=root / "out" / "MM")
        active.rom = "mm_109c"
        _attach_rom(active, make_cabinet(), "mm_109c", "")
        assert active.parent_roms == ["mm_10"], active.parent_roms
        parent_notes = [item.note for item in active.transfers if item.kind == "rom-parent"]
        assert parent_notes == [
            "split-set parent (zip under 2 MB and parent more than twice as large)"
        ], parent_notes
        disabled = TablePlan(
            stem="Medieval Madness", vpx=root / "MM.vpx", dest_dir=root / "out" / "MM2"
        )
        disabled.rom = "mm_109c"
        _attach_rom(disabled, make_cabinet(split_parents=False), "mm_109c", "")
        assert disabled.parent_roms == []
        assert any(item.kind == "rom" for item in disabled.transfers)

        # Aliased ROM NVRAM seeding & aliased colorization file renaming & .pac warning
        nv_file = root / "afm_113.nv"
        nv_file.write_bytes(b"nv")
        ac_dir = root / "altcolor" / "afm_113"
        ac_dir.mkdir(parents=True)
        (ac_dir / "afm_113.cRZ").write_bytes(b"serum")
        pac_dir = root / "altcolor" / "gw_l5"
        pac_dir.mkdir(parents=True)
        (pac_dir / "pin2dmd.pac").write_bytes(b"pac")
        alias_plan = TablePlan(stem="AFM BW", vpx=root / "AFM.vpx", dest_dir=root / "out" / "AFM")
        alias_plan.rom = "afm_113bw"
        cab_alias = make_cabinet(
            aliases={"afm_113bw": "afm_113"},
            nvram={"afm_113": nv_file},
            altcolor={"afm_113": ac_dir, "gw_l5": pac_dir},
        )
        _attach_rom(alias_plan, cab_alias, "afm_113bw", "")
        _plan_color_and_sound(alias_plan, cab_alias)
        alias_dests = [t.dest.relative_to(alias_plan.dest_dir).as_posix() for t in alias_plan.transfers]
        assert "pinmame/nvram/afm_113bw.nv" in alias_dests, alias_dests
        assert "serum/afm_113bw/afm_113bw.cRZ" in alias_dests, alias_dests
        pac_plan = TablePlan(stem="GW", vpx=root / "GW.vpx", dest_dir=root / "out" / "GW")
        pac_plan.rom = "gw_l5"
        _plan_color_and_sound(pac_plan, cab_alias)
        assert any(".pac" in w for w in pac_plan.warnings), pac_plan.warnings

        # Pure-Python OLE compound file round-trip (mini-stream + regular-sector stream) & VPReg split
        vpreg_data = build_compound_file(
            {
                "MyTable": {"HighScore1": b"123456", "BigBlob": b"X" * 5000},
                "OtherTable": {"Credits": b"\x01\x00"},
            }
        )
        shared = root / "User" / "VPReg.stg"
        shared.parent.mkdir()
        shared.write_bytes(vpreg_data)
        parsed_storages = read_vpreg_storages(shared)
        assert "mytable" in parsed_storages and "othertable" in parsed_storages
        assert parsed_storages["mytable"][1]["HighScore1"] == b"123456"
        assert parsed_storages["mytable"][1]["BigBlob"] == b"X" * 5000
        if olefile is not None:
            ole_check = olefile.OleFileIO(str(shared))
            try:
                assert ole_check.openstream(["MyTable", "HighScore1"]).read() == b"123456"
                assert ole_check.openstream(["MyTable", "BigBlob"]).read() == b"X" * 5000
            finally:
                ole_check.close()

        split_plan = TablePlan(stem="T", vpx=root / "T.vpx", dest_dir=root / "out" / "TSplit")
        _plan_vpreg(
            split_plan,
            make_cabinet(user_files={"vpreg.stg": shared}, vpreg_storages=parsed_storages),
            ScriptInfo(uses_vpreg=True, vpreg_keys=["MyTable"]),
        )
        assert split_plan.transfers[0].action == "CREATE"
        assert split_plan.transfers[0].payload is not None
        assert split_plan.warnings == []
        split_out = root / "split_out.stg"
        split_out.write_bytes(split_plan.transfers[0].payload)
        split_back = read_vpreg_storages(split_out)
        assert set(split_back.keys()) == {"mytable"}, split_back.keys()
        assert split_back["mytable"][1]["HighScore1"] == b"123456"
        assert split_back["mytable"][1]["BigBlob"] == b"X" * 5000

        saving = ScriptInfo(uses_vpreg=True)
        copied = TablePlan(stem="T", vpx=root / "T.vpx", dest_dir=root / "out" / "T")
        _plan_vpreg(copied, make_cabinet(user_files={"vpreg.stg": shared}), saving)
        assert copied.transfers[0].source == shared and copied.transfers[0].action == "COPY"
        assert "every table" in copied.warnings[0]
        emptied = TablePlan(stem="T", vpx=root / "T.vpx", dest_dir=root / "out" / "T2")
        _plan_vpreg(
            emptied, make_cabinet(user_files={"vpreg.stg": shared}, empty_vpreg=True), saving
        )
        assert emptied.transfers[0].action == "CREATE" and emptied.transfers[0].source is None
        assert "created empty" in emptied.warnings[0]
        quiet = TablePlan(stem="T", vpx=root / "T.vpx", dest_dir=root / "out" / "T3")
        _plan_vpreg(quiet, make_cabinet(user_files={"vpreg.stg": shared}), ScriptInfo())
        assert quiet.transfers[0].action == "CREATE" and quiet.warnings == []
        only = TablePlan(stem="Only", vpx=root / "Only.vpx", dest_dir=root / "out" / "Only")
        only_vpx = root / "Only.vpx"
        only_vpx.write_bytes(b"vpx")
        _add(only, "COPY", only_vpx, only.dest_dir / only_vpx.name, "vpx")
        _add(only, "COPY", shared, only.dest_dir / "user" / "VPReg.stg", "vpreg", "shared registry")
        apply_share_policy([only], move=True)
        kept = {item.kind: item.action for item in only.transfers}
        assert kept["vpx"] == "MOVE" and kept["vpreg"] == "COPY", kept

        # Hardlink mode links immutable assets and copies mutable state; scan error downgrades --move.
        apply_share_policy([only], move=False, hardlink=True)
        linked = {item.kind: item.action for item in only.transfers}
        assert linked["vpx"] == "LINK" and linked["vpreg"] == "COPY", linked
        est_link = compute_size_estimates([only], hardlink=True)
        assert est_link.link_bytes == 3 and est_link.copy_bytes == shared.stat().st_size
        assert est_link.estimated_new_same_drive == shared.stat().st_size
        assert est_link.estimated_new_cross_drive == 3 + shared.stat().st_size
        assert only.size_bytes == 3 + shared.stat().st_size
        assert only.new_disk_bytes == shared.stat().st_size

        apply_share_policy([only], move=True, hardlink=False)
        est_move = compute_size_estimates([only], move=True)
        assert est_move.move_bytes == 3 and est_move.estimated_new_same_drive == shared.stat().st_size

        failed_plan = TablePlan(stem="Bad", vpx=root / "Bad.vpx", dest_dir=root / "out" / "Bad", error="boom")
        downgraded = apply_share_policy([only, failed_plan], move=True)
        assert downgraded is True
        assert all(t.action == "COPY" for t in only.transfers)

        media_root = root / "POPMedia" / "Visual Pinball X"
        (media_root / "Menu").mkdir(parents=True)
        (media_root / "Menu" / "Attack.mp4").write_bytes(b"m")
        (media_root / "System").mkdir()
        (media_root / "Topper").mkdir()
        (media_root / "Topper" / "Attack.mp4").write_bytes(b"t")
        (media_root / "Backglass").mkdir()
        (media_root / "Backglass" / "Attack.mp4").write_bytes(b"b")
        (media_root / "Backglass" / "Attack(1).mp4").write_bytes(b"b2")
        indexed, labels = index_media(media_root, DirCache(), skip_menu=False)
        assert "system" not in indexed and "menu" in indexed
        assert labels["topper"] == "Topper" and labels["backglass"] == "Backglass" and labels["menu"] == "Menu"
        indexed_skip, _ = index_media(media_root, DirCache(), skip_menu=True)
        assert "menu" not in indexed_skip
        media_plan = TablePlan(stem="Attack v2", vpx=root / "Attack v2.vpx", dest_dir=root / "out" / "Attack v2")
        _plan_media(
            media_plan,
            make_cabinet(media=indexed, media_labels=labels),
            PopperRecord(game_name="Attack"),
        )
        copied_names = [item.dest.name for item in media_plan.transfers]
        assert "(Topper) Attack v2.mp4" in copied_names, copied_names
        assert "(Backglass) Attack v2.mp4" in copied_names, copied_names
        assert "(Backglass) Attack v2(1).mp4" in copied_names, copied_names
        # Menu promotes to (ScoreView) when FullDMD is absent
        assert "(ScoreView) Attack v2.mp4" in copied_names, copied_names
        assert "Popper Playfield" in media_plan.missing and "Popper Wheel" in media_plan.missing
        # When both Menu and DMD are present, Menu (full-screen ScoreView bg) promotes to (ScoreView) and DMD stays (DMD)
        (media_root / "DMD").mkdir()
        (media_root / "DMD" / "Attack.mp4").write_bytes(b"dmd")
        indexed2, labels2 = index_media(media_root, DirCache(), skip_menu=False)
        media_plan2 = TablePlan(stem="Attack v2", vpx=root / "Attack v2.vpx", dest_dir=root / "out" / "Attack v2")
        _plan_media(
            media_plan2,
            make_cabinet(media=indexed2, media_labels=labels2),
            PopperRecord(game_name="Attack"),
        )
        sv_tr = next(tr for tr in media_plan2.transfers if tr.dest.name == "(ScoreView) Attack v2.mp4")
        assert sv_tr.source is not None and sv_tr.source.parent.name == "Menu"
        assert any(tr.dest.name == "(DMD) Attack v2.mp4" for tr in media_plan2.transfers)
        # When Menu is skipped/absent, DMD falls back to (ScoreView)
        indexed3, labels3 = index_media(media_root, DirCache(), skip_menu=True)
        media_plan3 = TablePlan(stem="Attack v2", vpx=root / "Attack v2.vpx", dest_dir=root / "out" / "Attack v2")
        _plan_media(
            media_plan3,
            make_cabinet(media=indexed3, media_labels=labels3),
            PopperRecord(game_name="Attack"),
        )
        sv_tr3 = next(tr for tr in media_plan3.transfers if tr.dest.name == "(ScoreView) Attack v2.mp4")
        assert sv_tr3.source is not None and sv_tr3.source.parent.name == "DMD"

        # Music subfolder preservation & dynamic music folder/prefix discovery
        music_root = root / "Music"
        (music_root / "Blood Machines OST").mkdir(parents=True)
        (music_root / "Blood Machines OST" / "01 Intro.mp3").write_bytes(b"mp3")
        (music_root / "TNA").mkdir()
        (music_root / "TNA" / "TNA1.mp3").write_bytes(b"tna1")
        (music_root / "gotham1.mp3").write_bytes(b"g1")
        bm_plan = TablePlan(stem="BM", vpx=root / "BM.vpx", dest_dir=root / "out" / "BM")
        bm_cab = make_cabinet(
            music=music_root,
            music_by_name={"01 intro.mp3": [music_root / "Blood Machines OST" / "01 Intro.mp3"]},
        )
        _plan_music(bm_plan, bm_cab, "01 Intro.mp3")
        assert bm_plan.transfers[0].dest == bm_plan.dest_dir / "music" / "Blood Machines OST" / "01 Intro.mp3"
        dyn_info = ScriptInfo(music_folders=["TNA"], music_prefixes=["gotham"])
        dyn_plan = TablePlan(stem="Dyn", vpx=root / "Dyn.vpx", dest_dir=root / "out" / "Dyn")
        assert _plan_dynamic_music(dyn_plan, bm_cab, dyn_info) == 2
        dyn_dests = {t.dest.relative_to(dyn_plan.dest_dir).as_posix() for t in dyn_plan.transfers}
        assert dyn_dests == {"music/TNA/TNA1.mp3", "music/gotham1.mp3"}, dyn_dests

        # Generic parked backglass detection (auto XML sniff, explicit list, none) & VPMAlias.*.txt
        park_dir = root / "park_tables"
        park_dir.mkdir()
        b2s_xml = b'<?xml version="1.0" encoding="utf-8"?><DirectB2SData Version="1.0"></DirectB2SData>'
        (park_dir / "TableA.vpx").write_bytes(b"vpx")
        (park_dir / "TableA.BG").write_bytes(b2s_xml)
        (park_dir / "TableA.bak").write_bytes(b"not a backglass")
        (park_dir / "TableB.vpx").write_bytes(b"vpx")
        (park_dir / "TableB.directb2s.disabled").write_bytes(b2s_xml)
        park_cab = make_cabinet(tables=park_dir, parked_b2s=("auto", ()))
        plan_a = TablePlan(stem="TableA", vpx=park_dir / "TableA.vpx", dest_dir=root / "out" / "TableA")
        hits_a = _find_parked_backglasses(plan_a, park_cab)
        assert [p.name for p, _ in hits_a] == ["TableA.BG"], hits_a
        plan_b = TablePlan(stem="TableB", vpx=park_dir / "TableB.vpx", dest_dir=root / "out" / "TableB")
        hits_b = _find_parked_backglasses(plan_b, park_cab)
        assert [p.name for p, _ in hits_b] == ["TableB.directb2s.disabled"], hits_b
        assert _find_parked_backglasses(plan_a, make_cabinet(tables=park_dir, parked_b2s=("none", ()))) == []
        explicit_hits = _find_parked_backglasses(
            plan_b, make_cabinet(tables=park_dir, parked_b2s=parse_parked_b2s(".BG,.directb2s.disabled"))
        )
        assert [p.name for p, _ in explicit_hits] == ["TableB.directb2s.disabled"], explicit_hits

        alias_dir = root / "alias_test"
        alias_dir.mkdir()
        (alias_dir / "VPMAlias.txt").write_text("foo_mod,foo_base\nbar_mod,bar_old\n", encoding="utf-8")
        (alias_dir / "VPMAlias.custom.txt").write_text("bar_mod,bar_new\nbaz_mod,baz_base\n", encoding="utf-8")
        merged_aliases = load_aliases(alias_dir / "VPMAlias.txt")
        assert merged_aliases["foo_mod"] == "foo_base"
        assert merged_aliases["bar_mod"] == "bar_new"
        assert merged_aliases["baz_mod"] == "baz_base"

        # Original/EM tables with cGameName but no LoadVPM or hardware VBS should not flag missing ROM.
        orig_script = """
        Const cGameName = "woz_original"
        ExecuteGlobal GetTextFile("core.vbs")
        ExecuteGlobal GetTextFile("controller.vbs")
        Sub LoadVPM(a, b, c)
            Set Controller = CreateObject("VPinMAME.Controller")
        End Sub
        """
        orig_info = parse_script(orig_script)
        assert orig_info.uses_vpinmame is False
        orig_plan = TablePlan(stem="WoZ", vpx=root / "WoZ.vpx", dest_dir=root / "out" / "WoZ")
        orig_plan.rom = "woz_original"
        _plan_rom(orig_plan, make_cabinet(zips={}), [], uses_vpinmame=orig_info.uses_vpinmame)
        assert orig_plan.missing == [], orig_plan.missing
        assert orig_plan.rom_source == "non-ROM (Original/EM)"

        vpm_script = """
        Const cGameName = "poto"
        LoadVPM "01120100", "de.vbs", 3.12
        """
        vpm_info = parse_script(vpm_script)
        assert vpm_info.uses_vpinmame is True
        vpm_plan = TablePlan(stem="POTO", vpx=root / "POTO.vpx", dest_dir=root / "out" / "POTO")
        vpm_plan.rom = "poto"
        _plan_rom(vpm_plan, make_cabinet(zips={}), [], uses_vpinmame=vpm_info.uses_vpinmame)
        assert vpm_plan.missing == ["ROM zip poto"], vpm_plan.missing

        # PinMAME underscore-prefix resolution (e.g. `poto` -> `poto_a32`, `simp` -> `simp_a27`).
        (roms / "poto_a29.zip").write_bytes(b"a" * 300)
        (roms / "poto_a32.zip").write_bytes(b"b" * 1500)
        zips_poto = zip_index(roms, DirCache())
        poto_zip, poto_chain = resolve_rom("poto", {}, zips_poto)
        assert poto_zip is not None and poto_zip.name == "poto_a32.zip" and poto_chain == []

        # DmdDevice.ini per-ROM parsing (ignoring global sections)
        dmd_ini = root / "DmdDevice.ini"
        dmd_ini.write_text(
            "[global]\nresize = fit\n[virtualdmd]\nenabled = true\n"
            "[taxi_l4]\nvirtualdmd enabled = false\n"
            "[pizzatime]\nvirtualdmd left = 6472\nvirtualdmd top = 318\n"
            "virtualdmd width = 1776\nvirtualdmd height = 444\n",
            encoding="utf-8",
        )
        dmd_overrides = load_dmddevice_settings(root)
        assert "global" not in dmd_overrides and "virtualdmd" not in dmd_overrides
        assert dmd_overrides["taxi_l4"] == "virtualdmd disabled", dmd_overrides
        assert "pos=6472,318" in dmd_overrides["pizzatime"] and "1776x444" in dmd_overrides["pizzatime"]

        document = root / "VPReg.stg"
        document.write_bytes(empty_compound_file())
        with CompoundFileReader(document) as compound:
            assert compound.listdir() == []
        if olefile is not None:
            compound_ole = olefile.OleFileIO(str(document))
            try:
                assert compound_ole.listdir() == []
            finally:
                compound_ole.close()
    defaults = argparse.Namespace(
        source_vpx=DEFAULT_SOURCE_VPX,
        source_tables=None,
        source_music=None,
        source_user=None,
        source_scripts=None,
        source_pov=None,
        source_vpinmame=DEFAULT_SOURCE_VPINMAME,
        source_roms=None,
        source_nvram=None,
        source_cfg=None,
        source_altsound=None,
        source_altcolor=None,
        source_vpmalias=None,
        source_popper_media=DEFAULT_POPPER_MEDIA,
        source_pupvideos=DEFAULT_PUPVIDEOS,
        source_popper_db=DEFAULT_POPPER_DB,
        dest_tables=DEFAULT_DEST_TABLES,
        report=None,
    )
    cabinet_defaults = resolve_layout(defaults)
    assert cabinet_defaults.tables == Path(DEFAULT_SOURCE_TABLES)
    assert cabinet_defaults.roms == Path(DEFAULT_SOURCE_ROMS)
    assert cabinet_defaults.alias_file == Path(DEFAULT_SOURCE_VPMALIAS)
    assert cabinet_defaults.report == Path(DEFAULT_DEST_TABLES).parent / "migration_report.csv"
    moved = Path(temp) / "Visual Pinball"
    defaults.source_vpx = str(moved)
    defaults.source_vpinmame = str(moved / "VPinMAME")
    defaults._layout = None
    followed = resolve_layout(defaults)
    assert followed.tables == moved / "Tables"
    assert followed.music == moved / "Music"
    assert followed.pov_dir == moved / "POV"
    assert followed.roms == moved / "VPinMAME" / "roms"
    assert followed.alias_file == moved / "VPinMAME" / "VPMAlias.txt"
    defaults.source_tables = str(moved / "CustomTables")
    defaults.source_roms = str(moved / "CustomRoms")
    explicit = resolve_layout(defaults)
    assert explicit.tables == moved / "CustomTables"
    assert explicit.music == moved / "Music"
    assert explicit.roms == moved / "CustomRoms"

    assert parse_parked_b2s(None) == ("auto", ())
    assert parse_parked_b2s("auto") == ("auto", ())
    assert parse_parked_b2s("none") == ("none", ())
    assert parse_parked_b2s(" BG , .directb2s.bak ") == ("explicit", (".bg", ".directb2s.bak"))
    skipped_names = ignore_keys(
        "Nudge Test and Calibration.vpx\r\nJP's VPX7 Elasticity_Test.vpx\r\n"
    )
    assert ignored_table(Path("Nudge Test and Calibration.vpx"), skipped_names)
    assert ignored_table(Path("JP's VPX7 Elasticity_Test.vpx"), skipped_names)
    assert not ignored_table(Path("JP's VPX7 Rev2 Elasticity_Test.vpx"), skipped_names)
    assert not ignored_table(Path("Screen Size Calibration.vpx"), skipped_names)

    def blank_args(**overrides: object) -> argparse.Namespace:
        values: dict[str, object] = {
            name: None
            for name in (
                "source_vpx",
                "source_tables",
                "source_music",
                "source_user",
                "source_scripts",
                "source_pov",
                "source_vpinmame",
                "source_roms",
                "source_nvram",
                "source_cfg",
                "source_altsound",
                "source_altcolor",
                "source_vpmalias",
                "source_popper_media",
                "source_pupvideos",
                "source_popper_db",
            )
        }
        values["dest_tables"] = DEFAULT_DEST_TABLES
        values["report"] = None
        values.update(overrides)
        return argparse.Namespace(**values)

    bare = resolve_layout(blank_args())
    assert bare.vpx_root == Path(DEFAULT_SOURCE_VPX)
    assert bare.tables == Path(DEFAULT_SOURCE_TABLES)
    assert bare.vpinmame == Path(DEFAULT_SOURCE_VPINMAME)
    assert bare.roms == Path(DEFAULT_SOURCE_ROMS)
    assert bare.media_root == Path(DEFAULT_POPPER_MEDIA)
    assert bare.pup_root == Path(DEFAULT_PUPVIDEOS)
    assert bare.skip_stems == set()
    if Path(DEFAULT_POPPER_DB).is_file():
        assert bare.popper_db == Path(DEFAULT_POPPER_DB)
    else:
        assert bare.popper_db is None

    with tempfile.TemporaryDirectory() as cabinet_root:
        cabinet_path = Path(cabinet_root)
        launch = cabinet_path / "Visual Pinball"
        games = launch / "Tables"
        rom_dir = launch / "VPinMAME" / "zipfiles"
        media = cabinet_path / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        pup = cabinet_path / "PinUPSystem" / "PUPVideos"
        for path in (games, rom_dir, media, pup, launch / "Music"):
            path.mkdir(parents=True)
        other = cabinet_path / "other" / "Visual Pinball"
        (other / "Tables").mkdir(parents=True)
        database = cabinet_path / "PUPDatabase.db"
        connection = sqlite3.connect(str(database))
        connection.execute(
            """
            CREATE TABLE Emulators (
                EMUID INTEGER PRIMARY KEY,
                EmuName TEXT,
                EmuLaunchDir TEXT,
                DirGames TEXT,
                DirRoms TEXT,
                DirMedia TEXT,
                IgnoreFileScan TEXT
            )
            """
        )
        connection.execute(
            "INSERT INTO Emulators VALUES (1, ?, ?, ?, ?, ?, ?)",
            (
                "Visual Pinball X",
                str(launch),
                str(games),
                str(rom_dir),
                str(media),
                "Nudge Test and Calibration.vpx\r\nJP's VPX7 Elasticity_Test.vpx\r\n",
            ),
        )
        connection.execute(
            "INSERT INTO Emulators VALUES (9, ?, ?, ?, ?, ?, ?)",
            (
                "Visual Pinball X 10.9",
                str(other),
                str(other / "Tables"),
                "",
                str(media),
                "Screen Size Calibration.vpx",
            ),
        )
        connection.commit()
        connection.close()
        found = resolve_layout(blank_args(source_popper_db=str(database)))
        assert found.vpx_root == launch
        assert found.tables == games
        assert found.music == launch / "Music"
        assert found.user_dir == launch / "User"
        assert found.vpinmame == rom_dir.parent
        assert found.roms == rom_dir
        assert found.nvram == rom_dir.parent / "nvram"
        assert found.media_root == media
        assert found.pup_root == pup
        assert ignored_table(Path("Nudge Test and Calibration.vpx"), found.skip_stems)
        assert not ignored_table(Path("Screen Size Calibration.vpx"), found.skip_stems)
        backup = cabinet_path / "backup" / "Visual Pinball"
        (backup / "Tables").mkdir(parents=True)
        forced = resolve_layout(
            blank_args(source_popper_db=str(database), source_vpx=str(backup))
        )
        assert forced.tables == backup / "Tables"
        assert forced.music == backup / "Music"
        assert forced.vpinmame == backup / "VPinMAME"
        assert forced.roms == backup / "VPinMAME" / "roms"
        assert forced.media_root == media
        assert forced.pup_root == pup

        # Auto-discovery scan, INI config round-trip, CLI precedence, and HTML report
        (games / "Sample & Test.vpx").write_bytes(b"vpx")
        discovered = discover_cabinet(scan_root=cabinet_path)
        assert discovered["source_vpx"].path == launch, discovered["source_vpx"]
        assert discovered["source_tables"].path == games
        assert discovered["source_popper_media"].path == media
        assert discovered["source_pupvideos"].path == pup
        ini_text = render_config_ini(
            discovered,
            dest_tables=str(cabinet_path / "109" / "Tables"),
            mode="hardlink",
            copy_media=False,
        )
        ini_text = (
            ini_text.replace("# Example Test Table = true", "Skip Me 100% = true")
            .replace("# My Modded Table = afm_113b", "Sample & Test = afm_113b")
            .replace("# My Modded Table = my_pup_folder", "Sample & Test = custom_pup")
        )
        ini_path = cabinet_path / DEFAULT_CONFIG_NAME
        ini_path.write_text(ini_text, encoding="utf-8")
        loaded_cfg = load_config_ini(ini_path)
        assert loaded_cfg.options["mode"] == "hardlink"
        assert loaded_cfg.options["copy_media"] is False
        assert "skip me 100%" in loaded_cfg.exclude
        assert loaded_cfg.rom_overrides["sample & test"] == "afm_113b"
        assert loaded_cfg.pup_overrides["sample & test"] == "custom_pup"
        parser = build_parser()
        cli_args = parser.parse_args(["--dest-tables", str(cabinet_path / "cli_out")])
        apply_config_to_args(cli_args, loaded_cfg, _explicit_cli_dests(parser, ["--dest-tables", "x"]))
        assert cli_args.dest_tables == str(cabinet_path / "cli_out")
        assert cli_args.hardlink is True
        assert cli_args.no_media is True
        assert cli_args.source_tables == str(games)

        html_out = cabinet_path / "report.html"
        # --media-only syncs Popper media into existing destination table folders even when source Tables is empty.
        mo_dest = cabinet_path / "migrated_109" / "Tables"
        (mo_dest / "Attack").mkdir(parents=True)
        (mo_dest / "Attack" / "Attack.vpx").write_bytes(b"vpx")
        (media / "BackGlass").mkdir(parents=True, exist_ok=True)
        (media / "BackGlass" / "Attack.mp4").write_bytes(b"bg-video")
        (media / "PlayField").mkdir(parents=True, exist_ok=True)
        (media / "PlayField" / "Attack.mp4").write_bytes(b"pf-video")
        (media / "Wheel").mkdir(parents=True, exist_ok=True)
        (media / "Wheel" / "Attack.png").write_bytes(b"wheel-img")
        mo_args = build_parser().parse_args(
            [
                "--media-only",
                "--execute",
                "--no-config",
                "--no-html",
                "--source-tables",
                str(cabinet_path / "nonexistent_source_tables"),
                "--source-popper-media",
                str(media),
                "--dest-tables",
                str(mo_dest),
            ]
        )
        assert run(mo_args) == 0
        assert (mo_dest / "Attack" / "medias" / "(Backglass) Attack.mp4").read_bytes() == b"bg-video"
        assert (mo_dest / "Attack" / "medias" / "(Playfield) Attack.mp4").read_bytes() == b"pf-video"
        assert (mo_dest / "Attack" / "medias" / "(Wheel) Attack.png").read_bytes() == b"wheel-img"

        sample_plan = TablePlan(
            stem="Cheech & Chong <Test>",
            vpx=games / "Sample & Test.vpx",
            dest_dir=cabinet_path / "109" / "Tables" / "Cheech & Chong <Test>",
            rom="che_cho",
            base_rom="che_cho",
            warnings=["altcolor folder che_cho only has encrypted .pac colorization"],
            missing=["directb2s"],
        )
        sample_plan.transfers.append(
            Transfer("CREATE", None, sample_plan.dest_dir / "user" / "VPReg.stg", "vpreg", "split from VPReg.stg (che_cho)")
        )
        sample_plan.size_bytes = 4096
        sample_plan.new_disk_bytes = 1024
        write_html_report(
            [sample_plan],
            html_out,
            dry_run=True,
            size_estimate=SizeEstimate(
                total_bytes=4096, link_bytes=3072, create_bytes=1024, mode_label="hardlink"
            ),
        )
        rendered_html = html_out.read_text(encoding="utf-8")
        assert "Cheech &amp; Chong &lt;Test&gt;" in rendered_html
        assert 'data-tags=\'pending action-needed missing-b2s pac split-vpreg\'' in rendered_html
        assert 'data-size=\'4096\'' in rendered_html
        assert "4.0 KB" in rendered_html and "1.0 KB" in rendered_html
        assert "Post-Migration Checklist" in rendered_html
        assert classify_warning("DmdDevice.ini has per-ROM override (virtualdmd disabled)") == "action"
        assert classify_warning("parked backglass A.BG was restored as A.directb2s") == "info"
        suggested = suggest_dest_tables(discovered, scan_root=cabinet_path)
        assert Path(suggested) == cabinet_path.resolve().parent / "VisualPinball109" / "Tables", suggested
        if sys.platform != "win32":
            assert hardlink_execution_issue(games, mo_dest) is not None
        archived_prev = archive_existing_report(html_out)
        assert archived_prev is not None and archived_prev.is_file() and not html_out.exists()
        (rom_dir.parent / "DmdDevice.ini").write_text("[virtualdmd]\nleft = 1920\ntop = 1080\nwidth = 1280\nheight = 320\n", encoding="utf-8")
        assert load_dmddevice_global_geometry(rom_dir.parent) == "X=1920, Y=1080, Size=1280x320"
        (games / "ScreenRes.txt").write_text("3840\n2160\n1920\n1080\n2\n0\n0\n", encoding="utf-8")
        assert load_screenres_summary(games) == "Playfield 3840x2160, Backglass 1920x1080 at X=0, Y=0"

        # DirectOutput (DOF) pre-flight check tests
        assert "-PrefPath" in rendered_html and "%APPDATA%\\VPinballX\\10.9\\VPinballX.ini" in rendered_html
        dof_root = cabinet_path / "DirectOutput"
        dof_cfg = dof_root / "Config"
        dof_cfg.mkdir(parents=True)
        (dof_cfg / "Cabinet.xml").write_text("<Cabinet />", encoding="utf-8")
        (dof_cfg / "directoutputconfig30.ini").write_text("[Config DOF]\n", encoding="utf-8")
        (dof_cfg / "GlobalConfig_b2SServer.xml").write_text(
            "<GlobalConfig><IniFilesPath />"
            "<CabinetConfigFilePattern>C:\\DirectOutput\\Config\\Cabinet.xml</CabinetConfigFilePattern>"
            "</GlobalConfig>",
            encoding="utf-8",
        )
        (dof_root / "DOFLinx.ini").write_text(
            "DIRECTOUTPUTCONFIG=c:\\DirectOutput\\config\\directoutputconfig30.ini\n"
            "DIRECTOUTPUTGLOBAL=C:\\DirectOutput\\config\\GlobalConfig_b2SServer.xml\n",
            encoding="utf-8",
        )
        dof_res = inspect_dof_config(games.parent, scan_root=cabinet_path)
        assert dof_res is not None
        assert not dof_res.has_directoutputconfig
        assert len(dof_res.issues) == 2, dof_res.issues
        assert any("named 'Config' instead of 'directoutputconfig'" in i for i in dof_res.issues)
        assert any("empty/unset <IniFilesPath />" in i for i in dof_res.issues)
        assert dof_res.junction_cmd and "mklink /J" in dof_res.junction_cmd
        assert any("GlobalConfig_b2SServer.xml" in f for f in dof_res.files_to_update)
        assert any("DOFLinx.ini" in f and "DIRECTOUTPUTCONFIG" in f for f in dof_res.files_to_update)
        dof_html = format_dof_checklist_html(dof_res)
        assert "DOF action needed" in dof_html and "mklink /J" in dof_html and "DOFLinx.ini" in dof_html
        dof_cli = format_dof_checklist_cli(dof_res)
        assert "[DOF ACTION NEEDED]" in dof_cli and "DOFLinx.ini" in dof_cli

        # Rename Config -> directoutputconfig without updating CabinetConfigFilePattern
        dof_direct = dof_root / "directoutputconfig"
        dof_cfg.rename(dof_direct)
        (dof_direct / "GlobalConfig_b2SServer.xml").write_text(
            "<GlobalConfig>"
            "<IniFilesPath>C:\\DirectOutput\\directoutputconfig</IniFilesPath>"
            "<CabinetConfigFilePattern>C:\\DirectOutput\\Config\\Cabinet.xml</CabinetConfigFilePattern>"
            "</GlobalConfig>",
            encoding="utf-8",
        )
        dof_broken = inspect_dof_config(games.parent, scan_root=cabinet_path)
        assert dof_broken is not None and dof_broken.has_directoutputconfig
        assert len(dof_broken.issues) == 1 and "CabinetConfigFilePattern" in dof_broken.issues[0]

        # Fully valid directoutputconfig setup -> zero issues
        (dof_direct / "GlobalConfig_b2SServer.xml").write_text(
            "<GlobalConfig>"
            "<IniFilesPath>C:\\DirectOutput\\directoutputconfig</IniFilesPath>"
            "<CabinetConfigFilePattern>C:\\DirectOutput\\directoutputconfig\\Cabinet.xml</CabinetConfigFilePattern>"
            "</GlobalConfig>",
            encoding="utf-8",
        )
        dof_clean = inspect_dof_config(games.parent, scan_root=cabinet_path)
        assert dof_clean is not None and dof_clean.has_directoutputconfig and not dof_clean.issues
        assert "looks ready" in format_dof_checklist_html(dof_clean)

        # DmdDevice.ini -> VPX 10.9 [ScoreView] migration tests
        assert parse_dmd_origin("6400, 0") == (6400, 0)
        assert parse_dmd_origin("3840x1080") == (3840, 1080)
        sv_dmd_ini = rom_dir.parent / "DmdDevice.ini"
        sv_dmd_ini.write_text(
            "[virtualdmd]\n"
            "enabled = true\n"
            "left = 6472\n"
            "top = 588\n"
            "width = 1776\n"
            "height = 444\n\n"
            "[taxi_l4]\n"
            "virtualdmd enabled = false\n\n"
            "[Hook_500]\n"
            "virtualdmd width = 1776\n"
            "virtualdmd height = 222\n\n"
            "[bbb109]\n"
            "virtualdmd left = 6491\n"
            "virtualdmd top = 613\n"
            "virtualdmd width = 1735\n"
            "virtualdmd height = 433.75\n\n"
            "[diner_l4]\n"
            "virtualdmd enabled = true\n"
            "virtualdmd left = 4745\n"
            "virtualdmd top = 1240\n"
            "virtualdmd width = 764\n"
            "virtualdmd height = 191\n\n"
            "[same_global]\n"
            "virtualdmd left = 6472\n"
            "virtualdmd top = 588\n"
            "virtualdmd width = 1776\n"
            "virtualdmd height = 444\n",
            encoding="utf-8",
        )
        g_ov, ovs = load_dmddevice_overrides(rom_dir.parent)
        assert g_ov is not None and g_ov.left == 6472 and g_ov.height == 444
        assert ovs["bbb109"].height == 434
        # Disabled -> ScoreViewOutput = 0 (works with zero monitor info)
        sv_off = build_scoreview_override(ovs["taxi_l4"], global_override=g_ov)
        assert sv_off.status == "migrated" and sv_off.settings == {"ScoreViewOutput": "0"}
        # Size-only -> inherits global position, works without origin
        sv_hook = build_scoreview_override(ovs["hook_500"], global_override=g_ov)
        assert sv_hook.status == "migrated" and sv_hook.settings["ScoreViewHeight"] == "222"
        assert "ScoreViewWndX" not in sv_hook.settings
        # Matches global -> skip redundant .ini
        sv_same = build_scoreview_override(ovs["same_global"], global_override=g_ov)
        assert sv_same.status == "matches_global"
        # Position with Windows monitor rects (playfield + backglass + DMD)
        fake_mons = [
            DisplayMonitor("DISPLAY1", 0, 0, 3840, 2160, True),
            DisplayMonitor("DISPLAY2", 3840, 0, 2560, 1440, False),
            DisplayMonitor("DISPLAY3", 6400, 0, 1920, 1080, False),
        ]
        sv_bbb = build_scoreview_override(ovs["bbb109"], global_override=g_ov, monitors=fake_mons)
        assert sv_bbb.status == "migrated"
        assert sv_bbb.settings["ScoreViewWndX"] == "91" and sv_bbb.settings["ScoreViewWndY"] == "613"
        assert sv_bbb.settings["ScoreViewWidth"] == "1735" and sv_bbb.settings["ScoreViewHeight"] == "434"
        # Different monitor without VPinballX.ini display ID -> migrated_diff_display
        sv_diner = build_scoreview_override(ovs["diner_l4"], global_override=g_ov, monitors=fake_mons)
        assert sv_diner.status == "migrated_diff_display"
        assert sv_diner.settings["ScoreViewWndX"] == "905" and sv_diner.settings["ScoreViewWndY"] == "1240"
        # Different monitor WITH VPinballX.ini display ID -> sets ScoreViewDisplay cleanly
        sv_diner2 = build_scoreview_override(
            ovs["diner_l4"],
            global_override=g_ov,
            monitors=fake_mons,
            display_ids_by_origin={(3840, 0): "Backglass Mon [3840, 0]"},
        )
        assert sv_diner2.status == "migrated"
        assert sv_diner2.settings["ScoreViewDisplay"] == "Backglass Mon [3840, 0]"
        # Offline --dmd-origin works for DMD monitor and refuses negative coords for other monitor
        sv_bbb_off = build_scoreview_override(ovs["bbb109"], global_override=g_ov, dmd_origin=(6400, 0))
        assert sv_bbb_off.status == "migrated" and sv_bbb_off.settings["ScoreViewWndX"] == "91"
        sv_diner_off = build_scoreview_override(ovs["diner_l4"], global_override=g_ov, dmd_origin=(6400, 0))
        assert sv_diner_off.status == "diff_display_unknown"
        # INI merge preserves existing sections, comments, and casing
        merged = merge_ini_section(
            "; keep comment\n[Player]\nDayNight = 50\n[ScoreView]\nScoreViewAlpha = 255\nScoreViewOutput = 1\n",
            "ScoreView",
            {"ScoreViewOutput": "0", "ScoreViewFullScreen": "0"},
        )
        assert "; keep comment" in merged and "DayNight = 50" in merged and "ScoreViewAlpha = 255" in merged
        assert "ScoreViewOutput = 0" in merged and "ScoreViewFullScreen = 0" in merged
        assert merged.count("ScoreViewOutput") == 1
        # End-to-end plan + execute merging legacy table .ini + creating new .ini
        legacy_ini = games / "Attack.ini"
        legacy_ini.write_text("[TableOption]\nLUT = 3\n", encoding="utf-8")
        sv_dest = cabinet_path / "sv_out" / "Tables"
        sv_cab = make_cabinet(
            tables=games,
            dest=sv_dest,
            dmddevice_settings={k: v.summary for k, v in ovs.items()},
            dmddevice_overrides=ovs,
            dmddevice_global_override=g_ov,
            migrate_dmd_positions=True,
            dmd_origin=(6400, 0),
        )
        taxi_vpx = games / "Taxi.vpx"
        taxi_vpx.write_bytes(b"fake")
        sv_cab.rom_overrides["attack"] = "bbb109"
        sv_cab.rom_overrides["taxi"] = "taxi_l4"
        attack_vpx = games / "Attack.vpx"
        attack_vpx.write_bytes(b"fake")
        p_atk = analyze_table(attack_vpx, sv_cab, {})
        p_taxi = analyze_table(taxi_vpx, sv_cab, {})
        atk_ini_tr = next(tr for tr in p_atk.transfers if tr.kind == "ini")
        taxi_ini_tr = next(tr for tr in p_taxi.transfers if tr.kind == "ini")
        assert atk_ini_tr.action == "CREATE" and atk_ini_tr.payload is not None
        assert execute_transfer(atk_ini_tr, dry_run=False) == "created"
        assert execute_transfer(taxi_ini_tr, dry_run=False) == "created"
        atk_written = (sv_dest / "Attack" / "Attack.ini").read_text(encoding="utf-8")
        assert "LUT = 3" in atk_written and "ScoreViewWndX = 91" in atk_written and "ScoreViewHeight = 434" in atk_written
        assert "[ScoreView]" not in legacy_ini.read_text(encoding="utf-8")  # legacy untouched!
        taxi_written = (sv_dest / "Taxi" / "Taxi.ini").read_text(encoding="utf-8")
        assert "ScoreViewOutput = 0" in taxi_written
        assert classify_warning("migrated DmdDevice.ini [bbb109] override to Attack.ini [ScoreView] (X=91)") == "info"
        assert classify_warning("DmdDevice.ini override needs display check: wrote Diner.ini") == "action"

        # --force-dmd-ini updates existing 10.9 .ini in-place without clobbering 10.9 table settings
        (sv_dest / "Attack" / "Attack.vpx").write_bytes(b"fake")
        (sv_dest / "Attack" / "Attack.ini").write_text("[TableOption]\nDayNight = 42\n", encoding="utf-8")
        sv_cab_force = make_cabinet(
            tables=games,
            dest=sv_dest,
            dmddevice_settings={k: v.summary for k, v in ovs.items()},
            dmddevice_overrides=ovs,
            dmddevice_global_override=g_ov,
            migrate_dmd_positions=True,
            force_dmd_ini=True,
            dmd_origin=(6400, 0),
        )
        sv_cab_force.rom_overrides["attack"] = "bbb109"
        p_atk_force = analyze_table(attack_vpx, sv_cab_force, {})
        upd_tr = next(tr for tr in p_atk_force.transfers if tr.kind == "ini")
        assert upd_tr.action == "UPDATE"
        # Populate other dest files so only the UPDATE transfer is pending
        for tr in p_atk_force.transfers:
            if tr.kind != "ini":
                tr.dest.parent.mkdir(parents=True, exist_ok=True)
                tr.dest.write_bytes(b"x")
        mig_before, part_before = detect_existing_migrations([p_atk_force])
        assert "Attack" not in mig_before and part_before.get("Attack") == 1
        assert execute_transfer(upd_tr, dry_run=False) == "updated"
        updated_text = (sv_dest / "Attack" / "Attack.ini").read_text(encoding="utf-8")
        assert "DayNight = 42" in updated_text and "ScoreViewWndX = 91" in updated_text
        # Subsequent scan sees matching [ScoreView] and marks table cleanly migrated
        p_atk_after = analyze_table(attack_vpx, sv_cab_force, {})
        after_tr = next(tr for tr in p_atk_after.transfers if tr.kind == "ini")
        assert after_tr.action == "CREATE"
        mig_after, part_after = detect_existing_migrations([p_atk_after])
        assert "Attack" in mig_after and "Attack" not in part_after

        # PinUpPlayer.ini monitor extraction + Windows cross-check tests
        pup_ini = cabinet_path / "PinUPSystem" / "PinUpPlayer.ini"
        pup_ini.parent.mkdir(parents=True, exist_ok=True)
        pup_ini.write_text(
            "[INFO]\nScreenXPos=6636\nScreenYPos=50\nScreenWidth=1460\nScreenHeight=365\n"
            "[INFO1]\nScreenXPos=6468\nScreenYPos=588\nScreenWidth=1776\nScreenHeight=445\n"
            "[INFO2]\nScreenXPos=3840\nScreenYPos=0\nScreenWidth=2560\nScreenHeight=1440\n"
            "[INFO3]\nScreenXPos=0\nScreenYPos=0\nScreenWidth=3840\nScreenHeight=2160\n"
            "[INFO5]\nScreenXPos=6400\nScreenYPos=0\nScreenWidth=1920\nScreenHeight=1080\n",
            encoding="utf-8",
        )
        pmons, pdmd = load_pinup_monitors(ini_path=pup_ini)
        assert len(pmons) == 3 and pdmd == (6468, 588, 1776, 445)
        assert [m.role for m in pmons] == ["Playfield", "Backglass", "FullDMD"]
        # Cross-checking live Windows monitors attaches roles and identifies FullDMD as default DMD
        merged_mons, def_dmd = resolve_cabinet_monitors(fake_mons, pmons, pdmd, None)
        assert [m.role for m in merged_mons] == ["Playfield", "Backglass", "FullDMD"]
        assert def_dmd is not None and def_dmd.role == "FullDMD" and (def_dmd.left, def_dmd.top) == (6400, 0)
        sv_diner_labeled = build_scoreview_override(
            ovs["diner_l4"], global_override=None, monitors=merged_mons, default_dmd_monitor=def_dmd
        )
        assert sv_diner_labeled.status == "migrated_diff_display"
        assert "Backglass monitor" in sv_diner_labeled.note and "FullDMD display" in sv_diner_labeled.note

        # 3-screen B2S DMD detection: Type A (with B2S scores) vs Type B (frame-only expecting PinMAME DMD)
        b2s_3scr = games / "Taxi3.directb2s"
        b2s_3scr.write_text(
            '<DirectB2SData><Scores><Score Parent="DMD" ID="1" /></Scores>'
            '<Images><DMDImage Value="AAAA" /></Images></DirectB2SData>',
            encoding="utf-8",
        )
        b2s_type_b = games / "FishFrame.directb2s"
        b2s_type_b.write_text(
            '<DirectB2SData><Images><DMDImage Value="CCCC" /></Images></DirectB2SData>',
            encoding="utf-8",
        )
        b2s_2scr = games / "Drac2.directb2s"
        b2s_2scr.write_text(
            '<DirectB2SData><Images><BackglassImage Value="BBBB" /></Images></DirectB2SData>',
            encoding="utf-8",
        )
        assert directb2s_dmd_info(b2s_3scr) == (True, True)
        assert directb2s_dmd_info(b2s_type_b) == (True, False)
        assert directb2s_dmd_info(b2s_2scr) == (False, False)
        sv_taxi_3scr = build_scoreview_override(ovs["taxi_l4"], global_override=g_ov, b2s_has_dmd=True)
        assert sv_taxi_3scr.status == "migrated" and sv_taxi_3scr.settings == {"Priority.B2S": "40"}
        taxi3_vpx = games / "Taxi3.vpx"
        taxi3_vpx.write_bytes(b"fake")
        fish_vpx = games / "FishFrame.vpx"
        fish_vpx.write_bytes(b"fake")
        sv_cab_force.cache = DirCache()
        sv_cab_force.rom_overrides["taxi3"] = "taxi_l4"
        p_taxi3 = analyze_table(taxi3_vpx, sv_cab_force, {})
        t3_ini = next(tr for tr in p_taxi3.transfers if tr.kind == "ini")
        assert t3_ini.payload is not None and b"Priority.B2S = 40" in t3_ini.payload
        assert b"ScoreViewOutput = 0" not in t3_ini.payload
        # Type B frame-only 3-screen B2S (no B2S scores, virtualdmd not disabled) stays on Nixie!
        p_fish = analyze_table(fish_vpx, sv_cab_force, {})
        assert not any(tr.kind == "ini" and tr.payload and b"Priority.B2S" in tr.payload for tr in p_fish.transfers)

        # KeepDisplays mapping tests (Popper screen 5 = Menu, GKeepDisplays=NONE skips .nix)
        assert keep_displays_media_folders("", "5") == ["menu"]
        assert keep_displays_media_folders("NONE", "5") == []
        assert keep_displays_media_folders("2,5", "") == ["menu"]
        assert keep_displays_media_folders("", "") is None

        # Dual-mode Nixie .nix FullDMD layout + Popper _Popper.ini profile tests
        cut = resolve_default_dmd_cutout(def_dmd, g_ov, pdmd)
        assert cut == (1920, 1080, 72, 588, 1776, 444), cut
        nix_sample = render_nix_layout(1920, 1080, "./medias/(DMD) Attack.png", (91, 613, 1735, 434), table_stem="Attack")
        assert "\tWidth: 1920\n\tHeight: 1080" in nix_sample
        assert "\t\t\tImage: ./medias/(DMD) Attack.png" in nix_sample
        assert "\t\t\tRect: [91, 613, 1735, 434]" in nix_sample
        assert "\tWidth: 128\n\tHeight: 32" in nix_sample and "\tWidth: 128\n\tHeight: 16" in nix_sample
        nix_media_dir = cabinet_path / "PinUPSystem" / "POPMedia" / "Visual Pinball X" / "DMD"
        nix_media_dir.mkdir(parents=True, exist_ok=True)
        atk_dmd_png = nix_media_dir / "Attack.png"
        atk_dmd_png.write_bytes(b"\x89PNG\r\n\x1a\n")
        vid_vpx = games / "VideoTable.vpx"
        vid_vpx.write_bytes(b"fake")
        vid_mp4 = nix_media_dir / "VideoTable.mp4"
        vid_mp4.write_bytes(b"mp4bytes")
        nix_dest = cabinet_path / "nix_out" / "Tables"
        nix_cab = make_cabinet(
            tables=games,
            dest=nix_dest,
            dmddevice_settings={k: v.summary for k, v in ovs.items()},
            dmddevice_overrides=ovs,
            dmddevice_global_override=g_ov,
            migrate_dmd_positions=True,
            generate_nix=True,
            ffmpeg_path="/usr/bin/ffmpeg",
            default_dmd_cutout=cut,
            display_monitors=merged_mons,
            default_dmd_monitor=def_dmd,
            dmd_origin=(6400, 0),
            media={"dmd": {"attack": [atk_dmd_png], "videotable": [vid_mp4]}},
            media_labels={"dmd": "DMD"},
            copy_media=False,
        )
        nix_cab.rom_overrides["attack"] = "bbb109"
        nix_cab.rom_overrides["taxi3"] = "taxi_l4"
        p_nix_atk = analyze_table(attack_vpx, nix_cab, {})
        p_nix_vid = analyze_table(vid_vpx, nix_cab, {})
        p_nix_taxi = analyze_table(taxi3_vpx, nix_cab, {})
        # Attack gets Attack.nix + Attack_Popper.ini (NOT windowed ScoreView in Attack.ini!)
        atk_nix_tr = next(tr for tr in p_nix_atk.transfers if tr.kind == "nix")
        assert atk_nix_tr.dest.name == "Attack.nix" and atk_nix_tr.payload is not None
        assert b"Rect: [91, 613, 1735, 434]" in atk_nix_tr.payload
        assert b"Image: ./medias/(Nixie) Attack.png" in atk_nix_tr.payload
        atk_pop_ini = next(tr for tr in p_nix_atk.transfers if tr.dest.name == "Attack_Popper.ini")
        assert atk_pop_ini.payload is not None and b"ScoreViewFullScreen = 0" in atk_pop_ini.payload and b"LUT = 3" in atk_pop_ini.payload
        # VideoTable gets EXTRACT transfer + VideoTable.nix; apply_share_policy preserves EXTRACT
        vid_ext_tr = next(tr for tr in p_nix_vid.transfers if tr.action == "EXTRACT")
        assert vid_ext_tr.dest.name == "(Nixie) VideoTable.png"
        apply_share_policy([p_nix_atk, p_nix_vid], move=True, hardlink=False)
        assert vid_ext_tr.action == "EXTRACT"
        # 3-screen B2S Taxi3 skips .nix and sets Priority.B2S=20
        assert not any(tr.kind == "nix" for tr in p_nix_taxi.transfers)
        # Execute Attack.nix + Attack_Popper.ini
        assert execute_transfer(atk_nix_tr, dry_run=False) == "created"
        assert execute_transfer(atk_pop_ini, dry_run=False) == "created"
        assert (nix_dest / "Attack" / "Attack.nix").is_file()
        assert (nix_dest / "Attack" / "Attack_Popper.ini").is_file()
        # Size estimates exclude already-existing destination files from new_disk_bytes
        est_after_nix = compute_size_estimates([p_nix_atk])
        assert atk_nix_tr.already_exists and atk_pop_ini.already_exists
        assert p_nix_atk.new_disk_bytes < p_nix_atk.size_bytes
        assert est_after_nix.estimated_new_same_drive == p_nix_atk.new_disk_bytes
        # Verify Popper KeepDisplays=5 reads Menu (ignoring browsing DMD videos) and GKeepDisplays=NONE skips .nix
        nix_menu_dir = cabinet_path / "PinUPSystem" / "POPMedia" / "Visual Pinball X" / "Menu"
        nix_menu_dir.mkdir(parents=True, exist_ok=True)
        menu_vid = nix_menu_dir / "VideoTable.mp4"
        menu_vid.write_bytes(b"menump4")
        nix_cab.keep_displays = "5"
        nix_cab.nix_media = {"menu": {"videotable": [menu_vid]}, "dmd": {"videotable": [vid_mp4]}}
        p_menu_vid = analyze_table(vid_vpx, nix_cab, {})
        menu_ext = next(tr for tr in p_menu_vid.transfers if tr.action == "EXTRACT")
        assert menu_ext.source == menu_vid
        p_keep_none = analyze_table(vid_vpx, nix_cab, {"videotable.vpx": PopperRecord(keep_displays="NONE")})
        assert not any(tr.kind == "nix" for tr in p_keep_none.transfers)
        # Bundled tools/ffmpeg(.exe) discovery
        fake_bundle = cabinet_path / "portable_bundle"
        (fake_bundle / "tools").mkdir(parents=True, exist_ok=True)
        fake_ff = fake_bundle / "tools" / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
        fake_ff.write_bytes(b"bin")
        assert find_ffmpeg(script_dir=fake_bundle) == str(fake_ff)

        # B2STableSettings.xml parsing: boilerplate defaults ignored, real overrides mapped to [Plugin.B2S]
        b2s_xml = """<B2STableSettings>
          <ArePluginsOn>1</ArePluginsOn>
          <acd_168hc>
            <HideGrill>2</HideGrill>
            <UsedLEDType>0</UsedLEDType>
            <DualMode>0</DualMode>
            <Animations />
          </acd_168hc>
          <taxi_l4>
            <HideGrill>0</HideGrill>
            <DualMode>2</DualMode>
            <UsedLEDType>2</UsedLEDType>
            <Animations>
              <AllAnimations SlowDown="3" />
              <Animation Name="Spinner" SlowDown="2" />
            </Animations>
          </taxi_l4>
        </B2STableSettings>"""
        parsed_b2s = parse_b2s_table_settings_xml(b2s_xml)
        assert "acd_168hc" not in parsed_b2s, parsed_b2s
        assert parsed_b2s["taxi_l4"] == {
            "ShowGrill": "1",
            "DualMode": "2",
            "UsedLEDType": "2",
            "AllAnimationSlowDown": "3",
            "AnimationSlowDowns": "Spinner=2",
        }, parsed_b2s

        # Multi-section .ini merge: [ScoreView] + [Plugin.B2S] + [Plugin.PinMAME] Cheat=1
        multi_cab = make_cabinet(
            dest=cabinet_path / "multi_out",
            b2s_settings=parsed_b2s,
            vpm_rom_registry={"taxi_l4": VpmRegistryOverride(rom="taxi_l4", cheat=True, pinsound_mode=2)},
            migrate_dmd_positions=True,
        )
        multi_cab.rom_overrides["taxi3"] = "taxi_l4"
        p_multi = analyze_table(taxi3_vpx, multi_cab, {})
        m_ini = next(tr for tr in p_multi.transfers if tr.dest.name == "Taxi3.ini")
        assert m_ini.payload is not None
        m_txt = m_ini.payload.decode("utf-8")
        assert "Priority.B2S = 40" in m_txt and "[Plugin.B2S]" in m_txt and "ShowGrill = 1" in m_txt
        assert "[Plugin.PinMAME]" in m_txt and "Cheat = 1" in m_txt
        m_actions, m_infos = split_warnings(p_multi.warnings)
        assert any("PinSound" in w for w in m_actions), m_actions
        assert not any("cheat=1" in w for w in m_actions), m_actions
        assert any("B2STableSettings.xml" in w for w in m_infos), m_infos
        assert any("cheat=1" in w for w in m_infos), m_infos

        # VPX 10.9 global VPinballX.ini Health Check & Fixer (with timestamped backup)
        fake_vpx_ini = cabinet_path / "VPinballX_109_test.ini"
        fake_vpx_ini.write_text(
            "[Player]\nSyncMode = 3\n\n[ScoreView]\nScoreViewOutput = 1\nScoreViewFullScreen = 1\n"
            "ScoreViewDisplay = K3A8F HDMI [6400, 0]\nPriority.B2S = 30\nPriority.Nixie = 20\n",
            encoding="utf-8",
        )
        fake_dof = DofCheckResult(
            dof_root=cabinet_path / "DirectOutput",
            display_root=r"C:\DirectOutput",
            config_dir=cabinet_path / "DirectOutput" / "directoutputconfig",
            has_directoutputconfig=True,
            global_config_path=None,
            ini_files_path="",
            cabinet_config_pattern=None,
            ini_file_count=2,
        )
        ini_chk = inspect_vpx109_ini(
            fake_vpx_ini,
            dest_tables=Path(r"C:\VisualPinball109\Tables"),
            dof_check=fake_dof,
        )
        assert ini_chk.exists and ini_chk.pending_tier1_count == 7, ini_chk.fixes
        tier1_fixes = [fx for fx in ini_chk.fixes if fx.tier == 1 and fx.needs_fix]
        bak_path, n_upd = apply_vpx109_ini_fixes(fake_vpx_ini, tier1_fixes)
        assert bak_path.is_file() and ".bak-" in bak_path.name and n_upd >= 9
        updated_txt = read_text(fake_vpx_ini)
        assert "SyncMode = 3" in updated_txt
        assert "Priority.Nixie = 30" in updated_txt and "Priority.B2S = 20" in updated_txt
        assert "Priority.PUP = 10" in updated_txt and "Priority.VPX.Frontend = 0" in updated_txt
        assert "[Backglass]" in updated_txt and "Priority.PUP = 30" in updated_txt
        assert "[Topper]" in updated_txt and "Priority.PUP = 20" in updated_txt
        assert "ScoreViewFullScreen = 0" in updated_txt
        assert "[Plugin.AlphaDMD]" in updated_txt and "Enable = 1" in updated_txt
        assert "DOFPath = C:\\DirectOutput" in updated_txt
        assert "TableFolders = C:\\VisualPinball109\\Tables" in updated_txt
        ini_chk_after = inspect_vpx109_ini(
            fake_vpx_ini,
            dest_tables=Path(r"C:\VisualPinball109\Tables"),
            dof_check=fake_dof,
        )
        assert ini_chk_after.pending_tier1_count == 0, ini_chk_after.fixes
        # Off-cabinet / missing VPinballX.ini warning formatting
        backup_ini_chk = inspect_vpx109_ini(None, off_cabinet=True)
        assert not backup_ini_chk.exists and backup_ini_chk.off_cabinet
        backup_html = format_vpx109_ini_checklist_html(backup_ini_chk)
        backup_cli = format_vpx109_ini_checklist_cli(backup_ini_chk)
        assert backup_html and "Not verified" in backup_html and "backup" in backup_html.lower()
        assert backup_cli and "NOT VERIFIED" in backup_cli
        fresh_cab_chk = inspect_vpx109_ini(None, off_cabinet=False)
        fresh_html = format_vpx109_ini_checklist_html(fresh_cab_chk)
        assert fresh_html and "launch VPX 10.9 once" in fresh_html

        # Serum legacy .cRZ/.cROM vs .cROMc warning test
        ac_root = cabinet_path / "altcolor_test"
        (ac_root / "diner_l4").mkdir(parents=True)
        (ac_root / "diner_l4" / "diner_l4.cRZ").write_bytes(b"PKlegacy")
        (ac_root / "afm_113b").mkdir(parents=True)
        (ac_root / "afm_113b" / "afm_113b.cROMc").write_bytes(b"SERUMV2")
        ac_cab = Cabinet(
            vpx_root=cabinet_path,
            vpinmame=cabinet_path,
            tables=cabinet_path,
            music=cabinet_path,
            pov_dir=cabinet_path,
            scripts_dir=cabinet_path,
            user_dir=cabinet_path,
            media_root=cabinet_path,
            pup_root=cabinet_path,
            dest=cabinet_path / "ac_dest",
            vpxtool=None,
            cache=DirCache(),
            aliases={},
            zips={},
            nvram={},
            cfg={},
            altsound={},
            altcolor={"diner_l4": ac_root / "diner_l4", "afm_113b": ac_root / "afm_113b"},
            pupvideos={},
            povs={},
            scripts={},
            user_files={},
            dmd_dirs={},
            media={},
            media_labels={},
            music_by_name={},
            empty_vpreg=False,
            parked_b2s=("off", ()),
            split_parents=False,
        )
        p_crz = TablePlan(stem="Diner", vpx=cabinet_path / "Diner.vpx", dest_dir=cabinet_path / "ac_dest" / "Diner", rom="diner_l4")
        _plan_color_and_sound(p_crz, ac_cab)
        crz_actions, _ = split_warnings(p_crz.warnings)
        assert any("requires a .cROMc" in w for w in crz_actions), p_crz.warnings
        p_cromc = TablePlan(stem="AFM", vpx=cabinet_path / "AFM.vpx", dest_dir=cabinet_path / "ac_dest" / "AFM", rom="afm_113b")
        _plan_color_and_sound(p_cromc, ac_cab)
        assert not any("requires a .cROMc" in w for w in p_cromc.warnings), p_cromc.warnings

        # merge_ini_section INI_DELETE_KEY & Diner-style 3-screen B2S off-DMD-screen auto-fix
        stale_diner_ini = cabinet_path / "stale_diner.ini"
        stale_diner_ini.write_text(
            "[TableOverride]\nLUT = 1\n\n[ScoreView]\nScoreViewOutput = 1\nScoreViewFullScreen = 0\n"
            "ScoreViewWndX = 905\nScoreViewWndY = 1240\nScoreViewWidth = 764\nScoreViewHeight = 191\n"
            "ScoreViewDisplay = LEN C32q-20 [3840, 0]\n",
            encoding="utf-8",
        )
        clean_sv = {
            "Priority.B2S": "40",
            "ScoreViewDisplay": INI_DELETE_KEY,
            "ScoreViewWndX": INI_DELETE_KEY,
            "ScoreViewWndY": INI_DELETE_KEY,
            "ScoreViewWidth": INI_DELETE_KEY,
            "ScoreViewHeight": INI_DELETE_KEY,
            "ScoreViewFullScreen": INI_DELETE_KEY,
            "ScoreViewOutput": INI_DELETE_KEY,
        }
        assert not ini_section_matches(stale_diner_ini, "ScoreView", clean_sv)
        fixed_diner_txt = merge_ini_section(read_text(stale_diner_ini), "ScoreView", clean_sv)
        assert "LUT = 1" in fixed_diner_txt
        assert "Priority.B2S = 40" in fixed_diner_txt
        assert "ScoreViewDisplay" not in fixed_diner_txt
        assert "ScoreViewWndX" not in fixed_diner_txt
        stale_diner_ini.write_text(fixed_diner_txt, encoding="utf-8")
        assert ini_section_matches(stale_diner_ini, "ScoreView", clean_sv)
        fresh_diner_txt = merge_ini_section(None, "ScoreView", clean_sv)
        assert "Priority.B2S = 40" in fresh_diner_txt and "ScoreViewDisplay" not in fresh_diner_txt

        # PUP screens.pup inspection: cycle warning, Backglass-only overlay, and active FullDMD auto-fix
        pup_sv_root = cabinet_path / "pup_screens_test"
        # 1. Cycle (eatpm_l4_pup style)
        cyc_dir = pup_sv_root / "eatpm_l4_pup"
        cyc_dir.mkdir(parents=True)
        (cyc_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            '5,Overlay,,,0,ForceBack,,"2,0,0,100,100"\n'
            '7,FullDMD,FullDMD,bg.mp4,0,ForceBack,,"5,0,0,100,100"\n'
            '2,Topper,,,0,ForceOn,,"5,12,50,75,35"\n',
            encoding="utf-8",
        )
        cyc_info = inspect_pup_screens(cyc_dir)
        assert cyc_info.custompos_issue and "cycle" in cyc_info.custompos_issue.lower()
        assert not cyc_info.has_active_scoreview
        assert classify_warning(cyc_info.custompos_issue) == "action"

        # 2. Backglass-only overlay (bttf_a27 style: Screen 5 on 2, NO children on 5)
        bg_only_dir = pup_sv_root / "bttf_a27"
        bg_only_dir.mkdir(parents=True)
        (bg_only_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            '2,Backglass,,,0,show,,"2,6,9,89,75"\n'
            '5,Overlay,,,0,ForcePop,,"2,0,0,100,100"\n',
            encoding="utf-8",
        )
        bg_info = inspect_pup_screens(bg_only_dir)
        assert not bg_info.custompos_issue and not bg_info.has_active_scoreview

        # 3. Standard FullDMD PUP pack (IM_LOTB / gotg style) -> Priority.PUP=40 + displays.pup
        fdmd_dir = pup_sv_root / "im_lotb"
        fdmd_dir.mkdir(parents=True)
        (fdmd_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            "2,Backglass,,,0,ForceBack,,\n"
            "5,FullDMD,,,0,ForceBack,,\n",
            encoding="utf-8",
        )
        fdmd_info = inspect_pup_screens(fdmd_dir)
        assert fdmd_info.has_active_scoreview and fdmd_info.scoreview_screen_num == 5
        assert not fdmd_info.custompos_issue and not fdmd_info.has_displays_pup
        disp_json = json.loads(render_pup_displays_json((72, 588, 1776, 444)))
        assert disp_json["Displays"] == [{"Target": "ScoreView", "X": 72, "Y": 588, "W": 1776, "H": 444}]

        pup_dest_dir = cabinet_path / "pup_sv_dest" / "Iron Maiden"
        pup_sv_cab = Cabinet(
            vpx_root=cabinet_path,
            vpinmame=cabinet_path,
            tables=cabinet_path,
            music=cabinet_path,
            pov_dir=cabinet_path,
            scripts_dir=cabinet_path,
            user_dir=cabinet_path,
            media_root=cabinet_path,
            pup_root=pup_sv_root,
            dest=cabinet_path / "pup_sv_dest",
            vpxtool=None,
            cache=DirCache(),
            aliases={},
            zips={},
            nvram={},
            cfg={},
            altsound={},
            altcolor={},
            pupvideos={"im_lotb": fdmd_dir},
            povs={},
            scripts={},
            user_files={},
            dmd_dirs={},
            media={},
            media_labels={},
            music_by_name={},
            empty_vpreg=False,
            parked_b2s=("off", ()),
            split_parents=False,
            default_dmd_cutout=(1920, 1080, 72, 588, 1776, 444),
        )
        im_plan = TablePlan(
            stem="Iron Maiden",
            vpx=cabinet_path / "Iron Maiden.vpx",
            dest_dir=pup_dest_dir,
            rom="im_lotb",
            pup_pack="im_lotb",
            pup_explicit=True,
        )
        _table_file_transfers(im_plan, pup_sv_cab, ScriptInfo(pup_packs=["im_lotb"]), [], "", None)
        im_ini_tr = next((tr for tr in im_plan.transfers if tr.kind == "ini"), None)
        im_disp_tr = next((tr for tr in im_plan.transfers if tr.kind == "pup_displays"), None)
        assert im_ini_tr is not None and im_ini_tr.payload is not None
        assert "Priority.PUP = 40" in im_ini_tr.payload.decode("utf-8")
        assert im_disp_tr is not None and im_disp_tr.dest == pup_dest_dir / "pupvideos" / "im_lotb" / "displays.pup"
        assert execute_transfer(im_disp_tr, dry_run=False) == "created"
        assert json.loads(im_disp_tr.dest.read_text(encoding="utf-8"))["Displays"][0]["W"] == 1776

        # Sibling sidecar folders next to the .vpx (UltraDMD/Flex/named/quoted) move with their table
        sc_tables = cabinet_path / "sidecar_tables"
        for folder in ("Taxi (Williams 1988).UltraDMD", "Taxi (Williams 1988).Flex", "TheATeam", "Stray Folder", "Music"):
            (sc_tables / folder).mkdir(parents=True)
            (sc_tables / folder / "asset.png").write_bytes(b"png")
        (sc_tables / "TheATeam" / "sfx.wav").write_bytes(b"wav")
        (sc_tables / "Jaws").mkdir(parents=True)
        (sc_tables / "Jaws" / "theme.mp3").write_bytes(b"mp3")
        (sc_tables / "Jaws" / "Thumbs.db").write_bytes(b"junk")
        (sc_tables / "StrayMusic").mkdir(parents=True)
        (sc_tables / "StrayMusic" / "song.mp3").write_bytes(b"mp3")
        assert _dir_is_music_only(sc_tables / "Jaws")
        assert _dir_is_music_only(sc_tables / "StrayMusic")
        assert not _dir_is_music_only(sc_tables / "TheATeam")
        (sc_tables / "Taxi (Williams 1988).vpx").write_bytes(b"vpx")
        sc_cab = Cabinet(
            vpx_root=cabinet_path, vpinmame=cabinet_path, tables=sc_tables, music=cabinet_path,
            pov_dir=cabinet_path, scripts_dir=cabinet_path, user_dir=cabinet_path,
            media_root=cabinet_path, pup_root=cabinet_path, dest=cabinet_path / "sc_dest",
            vpxtool=None, cache=DirCache(), aliases={}, zips={}, nvram={}, cfg={}, altsound={},
            altcolor={}, pupvideos={}, povs={}, scripts={}, user_files={}, dmd_dirs={}, media={},
            media_labels={}, music_by_name={}, empty_vpreg=False, parked_b2s=("off", ()),
            split_parents=False,
        )
        sc_plan = TablePlan(
            stem="Taxi (Williams 1988)", vpx=sc_tables / "Taxi (Williams 1988).vpx",
            dest_dir=cabinet_path / "sc_dest" / "Taxi (Williams 1988)",
        )
        sc_info = ScriptInfo(quoted=[".\\\\TheATeam", "Jaws", "asset.png"])
        assert {p.name for p in find_sibling_sidecars(sc_plan, sc_cab, sc_info).values()} == {
            "Taxi (Williams 1988).UltraDMD",
            "Taxi (Williams 1988).Flex",
            "TheATeam",
        }
        _plan_dmd(sc_plan, sc_cab, sc_info, "")
        sc_names = {tr.dest.name for tr in sc_plan.transfers if tr.kind in {"dmd", "sidecar"}}
        assert sc_names == {"Taxi (Williams 1988).UltraDMD", "Taxi (Williams 1988).Flex", "TheATeam"}, sc_names
        assert find_orphan_sidecar_dirs([sc_plan], sc_cab) == ["Jaws", "Stray Folder", "StrayMusic"]
        assert _plan_music(sc_plan, sc_cab, "Jaws/theme.mp3")
        sc_orphans = find_orphan_sidecar_dirs([sc_plan], sc_cab)
        assert sc_orphans == ["Stray Folder", "StrayMusic"], sc_orphans
        assert "Stray Folder" in (format_orphan_sidecars_html(sc_orphans) or "")
        apply_share_policy([sc_plan], True)
        assert all(
            tr.action == "MOVE" for tr in sc_plan.transfers if tr.kind in {"dmd", "sidecar"}
        ), [(tr.dest.name, tr.action) for tr in sc_plan.transfers]
        cfg_ini = cabinet_path / "include_ignored.ini"
        cfg_ini.write_text("[options]\ninclude_ignored = true\n", encoding="utf-8")
        assert load_config_ini(cfg_ini).options.get("include_tests") is True
        assert build_parser().parse_args(["--include-ignored"]).include_tests is True
        assert build_parser().parse_args(["--include-tests"]).include_tests is True

        # Empty and placeholder-only PUPVideos folders: skip on fresh runs, remove on subsequent runs
        pup_src = cabinet_path / "pup_test_src"
        pup_dest = cabinet_path / "pup_test_dest"
        (pup_src / "bcats_l5" / "nested_empty").mkdir(parents=True)
        (pup_src / "bcats_l5" / "Thumbs.db").write_bytes(b"junk")
        (pup_src / "diner_l4").mkdir(parents=True)
        (pup_src / "diner_l4" / "PUPHideNext.txt").write_text("", encoding="utf-8")
        (pup_src / "real_pack").mkdir(parents=True)
        (pup_src / "real_pack" / "screens.pup").write_text("1,2,3\n", encoding="utf-8")
        (pup_src / "script_pack" / "audioattract").mkdir(parents=True)
        (pup_src / "script_pack" / "audioattract" / "intro.mp3").write_bytes(b"mp3")
        assert not _dir_has_real_files(pup_src / "bcats_l5")
        assert not _dir_has_real_files(pup_src / "diner_l4")
        assert _dir_has_real_files(pup_src / "real_pack")
        assert _dir_has_real_files(pup_src / "script_pack")

        pup_cab = Cabinet(
            vpx_root=cabinet_path,
            vpinmame=cabinet_path,
            tables=cabinet_path,
            music=cabinet_path,
            pov_dir=cabinet_path,
            scripts_dir=cabinet_path,
            user_dir=cabinet_path,
            media_root=cabinet_path,
            pup_root=pup_src,
            dest=pup_dest,
            vpxtool=None,
            cache=DirCache(),
            aliases={},
            zips={},
            nvram={},
            cfg={},
            altsound={},
            altcolor={},
            pupvideos={
                "bcats_l5": pup_src / "bcats_l5",
                "diner_l4": pup_src / "diner_l4",
                "real_pack": pup_src / "real_pack",
                "script_pack": pup_src / "script_pack",
            },
            povs={},
            scripts={},
            user_files={},
            dmd_dirs={},
            media={},
            media_labels={},
            music_by_name={},
            empty_vpreg=False,
            parked_b2s=("off", ()),
            split_parents=False,
        )
        # 1. Fresh run skips empty & PUPHideNext-only folders, keeps real & script-only packs
        for stem_name, rom_name, expect_copy in [
            ("Bad Cats", "bcats_l5", False),
            ("Diner", "diner_l4", False),
            ("RealPackTable", "real_pack", True),
            ("ScriptPackTable", "script_pack", True),
        ]:
            t_plan = TablePlan(
                stem=stem_name,
                vpx=cabinet_path / f"{stem_name}.vpx",
                dest_dir=pup_dest / stem_name,
                rom=rom_name,
                pup_pack=rom_name,
            )
            _plan_pup(t_plan, pup_cab)
            _plan_cleanup_empty_pup(t_plan)
            pup_trs = [tr for tr in t_plan.transfers if tr.kind == "pup"]
            if expect_copy:
                assert len(pup_trs) == 1 and pup_trs[0].action == "COPY", pup_trs
                assert t_plan.pup_pack == rom_name
            else:
                assert not pup_trs, pup_trs
                assert t_plan.pup_pack is None

        # 2. Polluted destination from prior run: detects cleanup, executes REMOVE + prunes empty pupvideos/
        polluted_dir = pup_dest / "Bad Cats"
        polluted_vpx = polluted_dir / "Bad Cats.vpx"
        polluted_dir.mkdir(parents=True, exist_ok=True)
        polluted_vpx.write_bytes(b"vpx")
        (polluted_dir / "pupvideos" / "bcats_l5").mkdir(parents=True)
        (polluted_dir / "pupvideos" / "diner_l4").mkdir(parents=True)
        (polluted_dir / "pupvideos" / "diner_l4" / "PUPHideNext.txt").write_text("", encoding="utf-8")
        p_clean = TablePlan(
            stem="Bad Cats",
            vpx=cabinet_path / "Bad Cats.vpx",
            dest_dir=polluted_dir,
            rom="bcats_l5",
            pup_pack="bcats_l5",
        )
        _add(p_clean, "COPY", polluted_vpx, polluted_vpx, "vpx")
        _plan_pup(p_clean, pup_cab)
        _plan_cleanup_empty_pup(p_clean)
        rm_trs = [tr for tr in p_clean.transfers if tr.action == "REMOVE"]
        assert len(rm_trs) == 2, rm_trs
        mig_before, part_before = detect_existing_migrations([p_clean])
        assert "Bad Cats" not in mig_before and part_before.get("Bad Cats") == 2, (mig_before, part_before)
        # Dry-run leaves disk untouched
        for tr in rm_trs:
            assert execute_transfer(tr, dry_run=True) == "planned"
        assert (polluted_dir / "pupvideos" / "bcats_l5").is_dir()
        # Safety check: if user puts a real file inside before execute, refuse to delete
        (polluted_dir / "pupvideos" / "bcats_l5" / "custom.mp4").write_bytes(b"video")
        assert execute_transfer(rm_trs[0], dry_run=False) == "skipped-not-empty"
        assert (polluted_dir / "pupvideos" / "bcats_l5" / "custom.mp4").is_file()
        (polluted_dir / "pupvideos" / "bcats_l5" / "custom.mp4").unlink()
        # Real execute removes both empty subfolders and prunes empty pupvideos/ parent
        assert execute_transfer(rm_trs[0], dry_run=False) == "removed"
        assert (polluted_dir / "pupvideos").is_dir()  # diner_l4 still there
        assert execute_transfer(rm_trs[1], dry_run=False) == "removed"
        assert not (polluted_dir / "pupvideos").exists()
        # Subsequent scan sees table as already migrated
        p_after = TablePlan(
            stem="Bad Cats",
            vpx=cabinet_path / "Bad Cats.vpx",
            dest_dir=polluted_dir,
            rom="bcats_l5",
            pup_pack="bcats_l5",
        )
        _add(p_after, "COPY", polluted_vpx, polluted_vpx, "vpx")
        _plan_pup(p_after, pup_cab)
        _plan_cleanup_empty_pup(p_after)
        mig_after, part_after = detect_existing_migrations([p_after])
        assert "Bad Cats" in mig_after and not part_after, (mig_after, part_after)

        # Transition workflow tests: .info merge, --update-media, Popper 10.9 importer,
        # verification state, retire-to-staging with shared-ROM protection, and 1-click restore.
        tr_root = cabinet_path / "transition_test"
        tr_vpx = tr_root / "Visual Pinball"
        tr_tables = tr_vpx / "Tables"
        tr_roms = tr_vpx / "VPinMAME" / "roms"
        tr_media = tr_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        tr_dest = tr_root / "VisualPinball109" / "Tables"
        tr_db = tr_root / "PinUPSystem" / "PUPDatabase.db"
        for d in (tr_tables, tr_roms, tr_media / "Wheel", tr_dest, tr_db.parent):
            d.mkdir(parents=True, exist_ok=True)

        # Build a realistic synthetic PUPDatabase.db
        tconn = sqlite3.connect(str(tr_db))
        try:
            tconn.executescript(
                """
                CREATE TABLE Emulators (
                    EMUID INTEGER PRIMARY KEY AUTOINCREMENT,
                    EmuName TEXT, Description TEXT, EmuDisplay TEXT,
                    DirGames TEXT, DirMedia TEXT, DirMediaShare TEXT,
                    DirGamesShare TEXT, DirRoms TEXT, DirRomsShare TEXT,
                    EmuLaunchDir TEXT, GamesExt TEXT, ImageExt TEXT, VideoExt TEXT,
                    Visible INTEGER, LaunchScript TEXT, PostScript TEXT,
                    KeepDisplays TEXT, EscapeKeyCode INTEGER, EmuVolume INTEGER,
                    CanPause INTEGER, AutoScanStartup INTEGER, SafeLaunch INTEGER,
                    SafeReturn INTEGER, IgnoreFileScan TEXT
                );
                CREATE TABLE Games (
                    GameID INTEGER PRIMARY KEY AUTOINCREMENT,
                    EMUID INTEGER, GameName TEXT, GameFileName TEXT, GameDisplay TEXT,
                    GameType TEXT, GameTheme TEXT, GameYear INTEGER, Manufact TEXT,
                    NumPlayers INTEGER, Author TEXT, GAMEVER TEXT, IPDBNum TEXT,
                    DesignedBy TEXT, CUSTOM2 TEXT,
                    TAGS TEXT, ROM TEXT, VISIBLE INTEGER, ALTEXE TEXT,
                    DateAdded TEXT, DateUpdated TEXT, GKeepDisplays TEXT
                );
                CREATE TABLE GamesStats (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT,
                    GameID INTEGER, LastPlayed TEXT, NumberPlays INTEGER,
                    TimePlayedSecs INTEGER, HighScores TEXT
                );
                CREATE TABLE PlayLists (
                    PlayListID INTEGER PRIMARY KEY AUTOINCREMENT,
                    PlayName TEXT, PlayDisplay TEXT, Visible INTEGER,
                    DisplayOrder INTEGER, PlayListParent INTEGER,
                    PlayListType INTEGER, PlayListSQL TEXT, UseDefaults INTEGER,
                    UglyList INTEGER, HideSysLists INTEGER
                );
                CREATE TABLE PlayListDetails (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT,
                    PlayListID INTEGER, GameID INTEGER, Visible INTEGER,
                    DisplayOrder INTEGER, LastPlayed TEXT, NumPlayed INTEGER, isFav INTEGER
                );
                CREATE TABLE GamesExtra (
                    GameID INTEGER PRIMARY KEY,
                    gNotes TEXT
                );
                """
            )
            tconn.execute(
                "INSERT INTO Emulators (EMUID, EmuName, DirGames, DirMedia, EmuLaunchDir, GamesExt, Visible, KeepDisplays, LaunchScript) "
                "VALUES (1, 'Visual Pinball X', ?, ?, ?, 'vpx', 1, '5', 'CALL [STARTDIR]Scripts\\vpx_launch.bat \"[ALTMODE]\"')",
                (str(tr_tables), str(tr_media), str(tr_vpx)),
            )
            tconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, GameYear, Manufact, TAGS, ROM, VISIBLE, ALTEXE, GKeepDisplays) "
                "VALUES (10, 1, 'Alpha', 'Alpha.vpx', 'Alpha Table', 1995, 'Bally', 'WPC', 'shared_rom', 1, 'VPinballX_GL.exe', '5')"
            )
            tconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, GameYear, Manufact, TAGS, ROM, VISIBLE, ALTEXE) "
                "VALUES (11, 1, 'Beta', 'Beta.vpx', 'Beta Table', 1996, 'Williams', 'WPC', 'shared_rom', 1, NULL)"
            )
            tconn.execute(
                "INSERT INTO GamesStats (GameID, LastPlayed, NumberPlays, TimePlayedSecs, HighScores) "
                "VALUES (10, '2026-01-10 12:00:00', 7, 1400, '1. GC 50,000,000')"
            )
            tconn.execute(
                "INSERT INTO GamesExtra (GameID, gNotes) VALUES (10, 'Custom cabinet note for Alpha')"
            )
            tconn.execute(
                "INSERT INTO PlayLists (PlayListID, PlayName, PlayDisplay, Visible, PlayListType) "
                "VALUES (2, 'Favorites', 'Favorites', 1, 0)"
            )
            tconn.execute(
                "INSERT INTO PlayListDetails (PlayListID, GameID, Visible, DisplayOrder, isFav) "
                "VALUES (2, 10, 1, 1, 1)"
            )
            tconn.commit()
        finally:
            tconn.close()

        # 1. merge_table_info preserves VPX-owned sections and merges Popper updates
        orig_info = json.dumps(
            {
                "Info": {"Title": "Old Title", "Year": 1995},
                "User": {"StartCount": 2, "Tags": ["CustomTag"]},
                "VPX": {"TableHash": "abc123"},
            },
            indent=2,
        )
        pop_recs = load_popper_games(tr_db)
        merged_txt, changed = merge_table_info(orig_info, pop_recs["alpha.vpx"], "Alpha", "shared_rom")
        assert changed is True
        merged_doc = json.loads(merged_txt)
        assert merged_doc["VPX"] == {"TableHash": "abc123"}
        assert merged_doc["Info"]["Title"] == "Alpha Table"
        assert merged_doc["User"]["StartCount"] == 7
        assert set(merged_doc["User"]["Tags"]) == {"CustomTag", "WPC"}
        _again_txt, changed2 = merge_table_info(merged_txt, pop_recs["alpha.vpx"], "Alpha", "shared_rom")
        assert changed2 is False

        # Create 2 legacy 10.8 tables sharing one ROM + POPMedia wheel
        vpx_a_bytes = build_compound_file({"GameStg": {"GameData": b'Const cGameName = "shared_rom"\n'}})
        vpx_b_bytes = build_compound_file({"GameStg": {"GameData": b'Const cGameName = "shared_rom"\n'}})
        (tr_tables / "Alpha.vpx").write_bytes(vpx_a_bytes)
        (tr_tables / "Alpha.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (tr_tables / "Beta.vpx").write_bytes(vpx_b_bytes)
        (tr_tables / "Beta.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (tr_roms / "shared_rom.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (tr_media / "Wheel" / "Alpha.png").write_bytes(b"old-png")

        tr_args = build_parser().parse_args(
            [
                "--no-config",
                "--source-vpx", str(tr_vpx),
                "--source-tables", str(tr_tables),
                "--source-vpinmame", str(tr_vpx / "VPinMAME"),
                "--source-roms", str(tr_roms),
                "--source-popper-media", str(tr_media),
                "--source-popper-db", str(tr_db),
                "--dest-tables", str(tr_dest),
            ]
        )
        tr_cab = Cabinet.open(tr_args)
        p_alpha = analyze_table(tr_tables / "Alpha.vpx", tr_cab, pop_recs)
        p_beta = analyze_table(tr_tables / "Beta.vpx", tr_cab, pop_recs)
        apply_share_policy([p_alpha, p_beta], move=False, hardlink=False)
        for tplan in (p_alpha, p_beta):
            for tr in tplan.transfers:
                execute_transfer(tr, dry_run=False)

        # 2. --update-media detects updated Wheel PNG & refreshed .info
        (tr_media / "Wheel" / "Alpha.png").write_bytes(b"new-larger-wheel-png-bytes")
        (tr_dest / "Alpha" / "Alpha.info").write_text(orig_info, encoding="utf-8")
        tr_args_upd = build_parser().parse_args(
            [
                "--no-config", "--media-only", "--update-media",
                "--source-vpx", str(tr_vpx),
                "--source-popper-media", str(tr_media),
                "--source-popper-db", str(tr_db),
                "--dest-tables", str(tr_dest),
            ]
        )
        tr_cab_upd = Cabinet.open(tr_args_upd)
        mplan = plan_media_only(tr_dest / "Alpha", tr_dest / "Alpha" / "Alpha.vpx", tr_cab_upd, pop_recs)
        upd_actions = {(tr.kind, tr.action) for tr in mplan.transfers}
        assert ("media", "UPDATE") in upd_actions and ("info", "UPDATE") in upd_actions, upd_actions
        for tr in mplan.transfers:
            assert execute_transfer(tr, dry_run=False) == "updated"
        assert (tr_dest / "Alpha" / "medias" / "(Wheel) Alpha.png").read_bytes() == b"new-larger-wheel-png-bytes"
        assert json.loads((tr_dest / "Alpha" / "Alpha.info").read_text(encoding="utf-8"))["VPX"] == {"TableHash": "abc123"}

        # 3. Popper 10.9 importer creates emulator sharing POPMedia, clones Games (ALTEXE cleared) + playlists, idempotent
        pop_dry = execute_popper_add_109(tr_db, [p_alpha, p_beta], tr_dest, dry_run=True)
        assert pop_dry.will_create_emulator is True and pop_dry.backup_path is None
        assert any("custom CALL" in w and "[ALTMODE]" in w for w in pop_dry.warnings), pop_dry.warnings
        pop_run = execute_popper_add_109(tr_db, [p_alpha, p_beta], tr_dest, dry_run=False)
        assert pop_run.added_count == 2 and pop_run.playlists_copied == 1
        assert pop_run.emu109_id is not None and pop_run.backup_path is not None and pop_run.backup_path.is_file()
        # Verify cloned row details in DB
        vconn = sqlite3.connect(str(tr_db))
        try:
            row_a109 = vconn.execute(
                "SELECT GameFileName, ALTEXE, GameName, GKeepDisplays FROM Games WHERE EMUID = ? AND GameName = 'Alpha'",
                (pop_run.emu109_id,),
            ).fetchone()
            assert row_a109 == ("Alpha\\Alpha.vpx", None, "Alpha", None), row_a109
            emu_media = vconn.execute(
                "SELECT DirMedia, KeepDisplays FROM Emulators WHERE EMUID = ?", (pop_run.emu109_id,)
            ).fetchone()
            assert emu_media == (str(tr_media), ""), emu_media
            # Record 10.9 play stat for Alpha so stats merge & prefer_109 can be tested
            gid_a109 = vconn.execute(
                "SELECT GameID FROM Games WHERE EMUID = ? AND GameName = 'Alpha'", (pop_run.emu109_id,)
            ).fetchone()[0]
            extra_a109 = vconn.execute(
                "SELECT gNotes FROM GamesExtra WHERE GameID = ?", (gid_a109,)
            ).fetchone()
            assert extra_a109 == ("Custom cabinet note for Alpha",), extra_a109
            # Simulate an older rc1..rc3 10.9 emulator with KeepDisplays='5' and verify re-run clears it
            vconn.execute("UPDATE Emulators SET KeepDisplays = '5' WHERE EMUID = ?", (pop_run.emu109_id,))
            vconn.execute(
                "INSERT INTO GamesStats (GameID, LastPlayed, NumberPlays, TimePlayedSecs) "
                "VALUES (?, '2026-02-01 18:00:00', 2, 300)",
                (gid_a109,),
            )
            vconn.commit()
        finally:
            vconn.close()
        # Idempotent re-run adds 0 and clears stale KeepDisplays on existing 10.9 emulator
        pop_rerun = execute_popper_add_109(tr_db, [p_alpha, p_beta], tr_dest, dry_run=False)
        assert pop_rerun.added_count == 0
        vconn = sqlite3.connect(str(tr_db))
        try:
            kd_after = vconn.execute(
                "SELECT KeepDisplays FROM Emulators WHERE EMUID = ?", (pop_run.emu109_id,)
            ).fetchone()
            assert kd_after == ("",), kd_after
        finally:
            vconn.close()
        # prefer_109 picks up newer 10.9 last_run while keeping max start_count
        pop_pref = load_popper_games(tr_db, prefer_109=True)
        assert pop_pref["alpha.vpx"].start_count == 7
        assert pop_pref["alpha.vpx"].last_run == "2026-02-01T18:00:00"

        # 4. Verification state + last_options persistence (mutual preservation)
        assert load_last_scan_options(tr_dest) == {}
        save_last_scan_options(tr_dest, {"recursive": True, "skip_menu_media": True, "mode": "copy"})
        assert load_last_scan_options(tr_dest) == {
            "recursive": True,
            "skip_menu_media": True,
            "mode": "copy",
        }
        set_table_verification_state(tr_dest, "Alpha", "verified", "plays great")
        loaded_st = load_migration_state(tr_dest)
        assert loaded_st["alpha"]["status"] == "verified" and loaded_st["alpha"]["note"] == "plays great"
        assert load_last_scan_options(tr_dest)["recursive"] is True
        save_last_scan_options(tr_dest, {"recursive": True, "generate_nix": True, "mode": "copy"})
        assert load_migration_state(tr_dest)["alpha"]["status"] == "verified"
        assert load_last_scan_options(tr_dest)["generate_nix"] is True

        # 5. Retire Alpha only -> stages Alpha.vpx + Alpha.directb2s, KEEPS shared_rom.zip & POPMedia, merges 10.8 stats into 10.9
        ret_res = execute_retire_tables(
            ["Alpha"], [p_alpha, p_beta], tr_cab, popper_db=tr_db, dry_run=False
        )
        assert ret_res.retired_count == 1 and ret_res.popper_removed_count == 1 and ret_res.stats_merged_count == 1
        assert not (tr_tables / "Alpha.vpx").exists()
        assert (tr_roms / "shared_rom.zip").is_file(), "Shared ROM must stay in 10.8 while Beta still needs it"
        assert (tr_media / "Wheel" / "Alpha.png").is_file(), "POPMedia must never be deleted on retire"
        vconn = sqlite3.connect(str(tr_db))
        try:
            assert vconn.execute("SELECT COUNT(*) FROM Games WHERE GameID = 10").fetchone()[0] == 0
            st109 = vconn.execute(
                "SELECT NumberPlays, TimePlayedSecs, HighScores FROM GamesStats WHERE GameID = ?", (gid_a109,)
            ).fetchone()
            assert st109 == (9, 1700, "1. GC 50,000,000"), st109
        finally:
            vconn.close()

        # 6. List retired batches & 1-click Restore brings back files, 10.8 DB row, and rolls back merged stats
        batches = list_retired_batches(default_retire_staging_root(tr_vpx))
        assert len(batches) == 1 and batches[0]["tables"][0]["stem"] == "Alpha", batches
        restored = restore_retired_table(
            Path(batches[0]["batch_dir"]), "Alpha", popper_db=tr_db, dest_tables=tr_dest
        )
        assert restored["restored_files"] >= 2 and restored["restored_db_rows"] >= 3, restored
        assert (tr_tables / "Alpha.vpx").is_file()
        assert list_retired_batches(default_retire_staging_root(tr_vpx)) == []
        vconn = sqlite3.connect(str(tr_db))
        try:
            assert vconn.execute("SELECT COUNT(*) FROM Games WHERE GameID = 10").fetchone()[0] == 1
            st109_after = vconn.execute(
                "SELECT NumberPlays, TimePlayedSecs FROM GamesStats WHERE GameID = ?", (gid_a109,)
            ).fetchone()
            assert st109_after == (2, 300), st109_after
        finally:
            vconn.close()

        # 7. Retiring BOTH Alpha and Beta together retires shared_rom.zip too
        ret_both = execute_retire_tables(
            ["Alpha", "Beta"], [p_alpha, p_beta], tr_cab, popper_db=tr_db, dry_run=False
        )
        assert ret_both.retired_count == 2
        assert not (tr_roms / "shared_rom.zip").exists(), "Shared ROM should retire once no 10.8 table remains"

        # 8. FullDMD pup-video mode: ROM + Menu .mp4 -> PuP-Pack + displays.pup + Priority.PUP=40;
        #    non-ROM / static PNG -> .nix fallback; never touches real PuP-Pack; marker-only cleanup
        assert normalize_fulldmd_mode(None, generate_nix=False) == "none"
        assert normalize_fulldmd_mode(None, generate_nix=True) == "nix"
        assert normalize_fulldmd_mode("animated") == "pup-video"
        fd_root = cabinet_path / "fulldmd_test"
        fd_tables = fd_root / "Visual Pinball" / "Tables"
        fd_vpm = fd_root / "Visual Pinball" / "VPinMAME"
        fd_roms = fd_vpm / "roms"
        fd_media = fd_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        fd_pup = fd_root / "PinUPSystem" / "PUPVideos"
        fd_dest = fd_root / "VPX109" / "Tables"
        for p in (fd_tables, fd_roms, fd_media / "Menu", fd_pup):
            p.mkdir(parents=True, exist_ok=True)
        (fd_roms / "afm_113b.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (fd_roms / "mm_109c.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (fd_roms / "tz_94h.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (fd_vpm / "DmdDevice.ini").write_text(
            "[virtualdmd]\nleft = 6472\ntop = 588\nwidth = 1776\nheight = 444\n\n"
            "[afm_113b]\nvirtualdmd left = 6510\nvirtualdmd top = 620\nvirtualdmd width = 1696\nvirtualdmd height = 424\n",
            encoding="utf-8",
        )
        # ROM table with Menu .mp4
        (fd_tables / "AFM.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "afm_113b"\n'}})
        )
        (fd_tables / "AFM.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (fd_media / "Menu" / "AFM.mp4").write_bytes(b"fake-mp4-video")
        # Non-ROM table with static Menu .png -> falls back to .nix
        (fd_tables / "OrigTable.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b"Sub Table1_Init\nEnd Sub\n"}})
        )
        (fd_tables / "OrigTable.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (fd_media / "Menu" / "OrigTable.png").write_bytes(b"fake-png")
        # ROM table with static Menu .png -> falls back to .nix
        (fd_tables / "MMStatic.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "mm_109c"\n'}})
        )
        (fd_tables / "MMStatic.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (fd_media / "Menu" / "MMStatic.png").write_bytes(b"fake-png-mm")
        # ROM table with pre-existing real user PuP-Pack in destination (no marker) -> NEVER overwritten
        (fd_tables / "TZRealPup.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "tz_94h"\n'}})
        )
        (fd_tables / "TZRealPup.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (fd_media / "Menu" / "TZRealPup.mp4").write_bytes(b"tz-mp4")
        real_pup_dest = fd_dest / "TZRealPup" / "pupvideos" / "tz_94h"
        real_pup_dest.mkdir(parents=True, exist_ok=True)
        (real_pup_dest / "screens.pup").write_text("user-real-screens\r\n", encoding="utf-8")

        fd_args = build_parser().parse_args(
            [
                "--no-config",
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
                "--dmd-origin", "6400,0",
                "--source-vpx", str(fd_root / "Visual Pinball"),
                "--source-tables", str(fd_tables),
                "--source-vpinmame", str(fd_vpm),
                "--source-roms", str(fd_roms),
                "--source-popper-media", str(fd_media),
                "--source-pupvideos", str(fd_pup),
                "--dest-tables", str(fd_dest),
            ]
        )
        fd_cab = Cabinet.open(fd_args)
        assert fd_cab.fulldmd_mode == "pup-video" and fd_cab.generate_nix is True
        fd_cab.ffmpeg_path = None  # keep self-test deterministic across hosts with/without ffmpeg
        fd_cab.display_monitors = []  # keep --dmd-origin 6400,0 deterministic on single-monitor Windows CI runners
        fd_cab.default_dmd_monitor = None
        p_afm = analyze_table(fd_tables / "AFM.vpx", fd_cab, {})
        p_orig = analyze_table(fd_tables / "OrigTable.vpx", fd_cab, {})
        p_mm_png = analyze_table(fd_tables / "MMStatic.vpx", fd_cab, {})
        p_tz_real = analyze_table(fd_tables / "TZRealPup.vpx", fd_cab, {})

        # Verify --move never moves pup_fulldmd out of POPMedia, while --hardlink links it
        apply_share_policy([p_afm], move=True, hardlink=False)
        afm_vid_tr = next(t for t in p_afm.transfers if t.kind == "pup_fulldmd")
        assert afm_vid_tr.action == "COPY", afm_vid_tr.action
        apply_share_policy([p_afm], move=False, hardlink=True)
        assert afm_vid_tr.action == "LINK", afm_vid_tr.action
        apply_share_policy([p_afm, p_orig, p_mm_png, p_tz_real], move=False, hardlink=False)
        for tplan in (p_afm, p_orig, p_mm_png, p_tz_real):
            for tr in tplan.transfers:
                execute_transfer(tr, dry_run=False)

        afm_pup = fd_dest / "AFM" / "pupvideos" / "afm_113b"
        assert (afm_pup / "FullDMD" / "bg.mp4").read_bytes() == b"fake-mp4-video"
        assert (afm_pup / FULLDMD_PUP_MARKER).is_file()
        assert "5,FullDMD,FullDMD,bg.mp4,1,ForceBack,," in (afm_pup / "screens.pup").read_text(encoding="utf-8")
        assert "5,FullDMD,FullDMD,1,0,0,1,0" in (afm_pup / "playlists.pup").read_text(encoding="utf-8")
        assert "1,1,FullDMD BG,D0,5,FullDMD,bg.mp4,0,1,,,,SetBG,0" in (afm_pup / "triggers.pup").read_text(encoding="utf-8")
        disp_json = json.loads((afm_pup / "displays.pup").read_text(encoding="utf-8"))
        assert disp_json == {
            "Displays": [{"Target": "ScoreView", "X": 110, "Y": 620, "W": 1696, "H": 424}]
        }, disp_json
        afm_ini_vals = read_ini_values(fd_dest / "AFM" / "AFM.ini").get("scoreview", {})
        assert afm_ini_vals.get("priority.pup") == "40", afm_ini_vals
        assert "scoreviewwndx" not in afm_ini_vals
        assert not (fd_dest / "AFM" / "AFM_Popper.ini").exists()
        assert not (fd_dest / "AFM" / "AFM.nix").exists()

        # Non-ROM and static PNG tables fell back to .nix
        assert (fd_dest / "OrigTable" / "OrigTable.nix").is_file()
        assert (fd_dest / "MMStatic" / "MMStatic.nix").is_file()
        # Real user PuP-Pack without marker was NOT overwritten
        assert (real_pup_dest / "screens.pup").read_text(encoding="utf-8").strip() == "user-real-screens"
        assert not (real_pup_dest / FULLDMD_PUP_MARKER).exists()

        # Switching back to fulldmd_mode="none" with force_dmd_ini=True cleans up ONLY marker folders
        fd_off_args = build_parser().parse_args(
            [
                "--no-config",
                "--fulldmd-mode", "none",
                "--force-dmd-ini",
                "--source-vpx", str(fd_root / "Visual Pinball"),
                "--source-tables", str(fd_tables),
                "--source-vpinmame", str(fd_vpm),
                "--source-roms", str(fd_roms),
                "--source-popper-media", str(fd_media),
                "--source-pupvideos", str(fd_pup),
                "--dest-tables", str(fd_dest),
            ]
        )
        fd_off_cab = Cabinet.open(fd_off_args)
        p_afm_off = analyze_table(fd_tables / "AFM.vpx", fd_off_cab, {})
        p_tz_off = analyze_table(fd_tables / "TZRealPup.vpx", fd_off_cab, {})
        assert not any(t.kind == "pup_fulldmd_cleanup" for t in p_tz_off.transfers)
        cleanup_trs = [t for t in p_afm_off.transfers if t.kind == "pup_fulldmd_cleanup"]
        assert len(cleanup_trs) == 1 and cleanup_trs[0].action == "REMOVE"
        assert execute_transfer(cleanup_trs[0], dry_run=False) == "removed"
        assert not afm_pup.exists()
        assert (real_pup_dest / "screens.pup").is_file()

        # Verify large >256KB <DMDImage> detection in directb2s_dmd_info()
        tbase = fd_root.parent
        big_b2s = tbase / "big_dmd.directb2s"
        big_b2s.write_bytes(
            b'<B2SBackglassData><Images><DMDImage Value="' + (b"A" * 320000) + b'" /></Images></B2SBackglassData>'
        )
        assert directb2s_dmd_info(big_b2s) == (True, False), directb2s_dmd_info(big_b2s)

        # Verify inspect_pup_screens() detects active children on Screen 5 even when Screen 5 itself is 'off'
        child_pup = tbase / "pup_child_s5"
        child_pup.mkdir()
        (child_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            "2,Backglass,BG,bg.png,,ForceBack,,\n"
            "5,Menu,,,0,off,,\n"
            "12,FullDMD,FullDMD,FullDMD_Default.mp4,,ForceBack,,\"5,0,0,100,100\"\n",
            encoding="utf-8",
        )
        c_info = inspect_pup_screens(child_pup)
        assert c_info.has_active_scoreview and c_info.scoreview_screen_num == 5, c_info

        # Verify load_pinup_topper_on_scoreview(): 3-screen virtual topper vs 4-screen dedicated topper
        ini_3scr = tbase / "PinUpPlayer_3scr.ini"
        ini_3scr.write_text(
            "[INFO]\nScreenXPos=6636\nScreenYPos=50\nScreenWidth=1460\nScreenHeight=365\n"
            "[INFO5]\nScreenXPos=6400\nScreenYPos=0\nScreenWidth=1920\nScreenHeight=1080\n",
            encoding="utf-8",
        )
        assert load_pinup_topper_on_scoreview(ini_path=ini_3scr) == "5,12.29,4.63,76.04,33.8"
        ini_4scr = tbase / "PinUpPlayer_4scr.ini"
        ini_4scr.write_text(
            "[INFO]\nScreenXPos=8320\nScreenYPos=0\nScreenWidth=1920\nScreenHeight=540\n"
            "[INFO5]\nScreenXPos=6400\nScreenYPos=0\nScreenWidth=1920\nScreenHeight=1080\n",
            encoding="utf-8",
        )
        assert load_pinup_topper_on_scoreview(ini_path=ini_4scr) is None

        # Verify virtual Topper remap (btmn_106 style) + Backglass-only PuP-Pack FullDMD video injection (TAF_L7 style)
        p2_root = tbase / "pup_patch_cab"
        p2_tables = p2_root / "Visual Pinball" / "Tables"
        p2_vpm = p2_root / "Visual Pinball" / "VPinMAME"
        p2_roms = p2_vpm / "roms"
        p2_pup = p2_root / "PinUPSystem" / "PUPVideos"
        p2_media = p2_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        p2_dest = p2_root / "Dest"
        for d in (p2_tables, p2_roms, p2_pup / "btmn_106", p2_pup / "taf_l7", p2_media / "Menu"):
            d.mkdir(parents=True)
        (p2_root / "PinUPSystem" / "PinUpPlayer.ini").write_text(ini_3scr.read_text(encoding="utf-8"), encoding="utf-8")
        (p2_tables / "Batman.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "btmn_106"'}})
        )
        (p2_tables / "TAF.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "taf_l7"'}})
        )
        (p2_roms / "btmn_106.zip").write_bytes(b"zip")
        (p2_roms / "taf_l7.zip").write_bytes(b"zip")
        (p2_pup / "btmn_106" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority\n"
            "0,Topper,topper,Idle.m4v,0,show,\n"
            "2,Backglass,Idle,,0,show,\n",
            encoding="utf-8",
        )
        (p2_pup / "taf_l7" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            "2,Backglass,Backglass,mansion.mp4,0,show,,\"2,19.5,0,62,77\"\n"
            "5,backglass dmd,dmd,spider.mp4,0,ForceBack,,\"2,21,72.5,60,30\"\n"
            "19,PuP 19,,,0,off,,\n",
            encoding="utf-8",
        )
        (p2_pup / "taf_l7" / "playlists.pup").write_text(
            "ScreenNum,Folder,Des,AlphaSort,RestSeconds,Volume,Priority\n0,Backglass,,0,30,100,0\n",
            encoding="utf-8",
        )
        (p2_pup / "taf_l7" / "triggers.pup").write_text(
            "ID,Active,Descript,Trigger,ScreenNum,PlayList,PlayFile,Volume,Priority,Length,Counter,RestSeconds,Loop,Defaults\n"
            "1,1,Startup,D0,2,Backglass,mansion.mp4,,,,,,,0\n",
            encoding="utf-8",
        )
        (p2_media / "Menu" / "TAF.mp4").write_bytes(b"taf-menu-video")
        p2_args = build_parser().parse_args(
            [
                "--no-config",
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
                "--dmd-origin", "6400,0",
                "--source-vpx", str(p2_root / "Visual Pinball"),
                "--source-tables", str(p2_tables),
                "--source-vpinmame", str(p2_vpm),
                "--source-roms", str(p2_roms),
                "--source-popper-media", str(p2_media),
                "--source-pupvideos", str(p2_pup),
                "--dest-tables", str(p2_dest),
            ]
        )
        p2_cab = Cabinet.open(p2_args)
        assert p2_cab.pinup_topper_custompos == "5,12.29,4.63,76.04,33.8", p2_cab.pinup_topper_custompos
        p_btmn = analyze_table(p2_tables / "Batman.vpx", p2_cab, {})
        p_taf = analyze_table(p2_tables / "TAF.vpx", p2_cab, {})
        apply_share_policy([p_btmn, p_taf], move=False, hardlink=False)
        for tplan in (p_btmn, p_taf):
            for tr in tplan.transfers:
                execute_transfer(tr, dry_run=False)
        btmn_scr = (p2_dest / "Batman" / "pupvideos" / "btmn_106" / "screens.pup").read_text(encoding="utf-8")
        assert "5,12.29,4.63,76.04,33.8" in btmn_scr, btmn_scr
        assert (p2_dest / "Batman" / "pupvideos" / "btmn_106" / "displays.pup").is_file()
        assert read_ini_values(p2_dest / "Batman" / "Batman.ini").get("scoreview", {}).get("priority.pup") == "40"
        # Source 10.8 screens.pup was never modified
        assert "5,12.29" not in (p2_pup / "btmn_106" / "screens.pup").read_text(encoding="utf-8")

        taf_scr = (p2_dest / "TAF" / "pupvideos" / "taf_l7" / "screens.pup").read_text(encoding="utf-8")
        assert "19,FullDMD,FullDMD_VPX109,bg.mp4,1,ForceBack,," in taf_scr and "5,0,0,100,100" in taf_scr, taf_scr
        assert "2,21,72.5,60,30" in taf_scr  # existing Screen 5 on Backglass preserved
        assert (p2_dest / "TAF" / "pupvideos" / "taf_l7" / "FullDMD_VPX109" / "bg.mp4").read_bytes() == b"taf-menu-video"
        assert (p2_dest / "TAF" / "pupvideos" / "taf_l7" / "displays.pup").is_file()
        assert read_ini_values(p2_dest / "TAF" / "TAF.ini").get("scoreview", {}).get("priority.pup") == "40"
        # Rescan after execution detects both tables as already migrated (idempotent!)
        p_btmn_re = analyze_table(p2_tables / "Batman.vpx", p2_cab, {})
        p_taf_re = analyze_table(p2_tables / "TAF.vpx", p2_cab, {})
        already_m, partial_m = detect_existing_migrations([p_btmn_re, p_taf_re])
        assert already_m == {"Batman", "TAF"} and not partial_m, (already_m, partial_m)

        # Verify Type B 3-screen B2S auto-embeds <Displays><DMD Target="ScoreView"/></Displays> scaled to DMDImage
        b2s_png_hdr = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">IIBBBBB", 1929, 1028, 8, 2, 0, 0, 0)
            + b"\x00\x00\x00\x00"
        )
        b2s_b64 = base64.b64encode(b2s_png_hdr).decode("ascii")
        t24_vpx = p2_tables / "24Test.vpx"
        t24_vpx.write_bytes(build_compound_file({"GameStg": {"GameData": b'Const cGameName = "twenty4_150"'}}))
        (p2_roms / "twenty4_150.zip").write_bytes(b"zip")
        t24_b2s_src = p2_tables / "24Test.directb2s"
        t24_b2s_src.write_bytes(
            f'<DirectB2SData>\r\n  <Images>\r\n    <DMDImage Value="{b2s_b64}" />\r\n  </Images>\r\n</DirectB2SData>'.encode("utf-8")
        )
        (p2_media / "Menu" / "24Test.mp4").write_bytes(b"popper-hiscore-video")
        (p2_vpm / "DmdDevice.ini").write_text(
            "[virtualdmd]\nleft = 6472\ntop = 588\nwidth = 1776\nheight = 444\n"
            "[twenty4_150]\nvirtualdmd left = 6522\nvirtualdmd top = 339\nvirtualdmd width = 1692\nvirtualdmd height = 423\n",
            encoding="utf-8",
        )
        p2_cab2 = Cabinet.open(p2_args)
        p2_cab2.display_monitors = []
        p2_cab2.default_dmd_monitor = None
        p_t24 = analyze_table(t24_vpx, p2_cab2, {})
        # Must NOT hardlink patched .directb2s, must NOT generate Popper Menu FullDMD PuP-Pack
        apply_share_policy([p_t24], move=False, hardlink=True)
        b2s_copy_tr = next(tr for tr in p_t24.transfers if tr.kind == "directb2s_mutable")
        assert b2s_copy_tr.action == "COPY", b2s_copy_tr.action
        assert not any(tr.kind == "pup_fulldmd" for tr in p_t24.transfers)
        for tr in p_t24.transfers:
            execute_transfer(tr, dry_run=False)
        t24_dest_b2s = p2_dest / "24Test" / "24Test.directb2s"
        t24_b2s_txt = t24_dest_b2s.read_text(encoding="utf-8")
        assert '<DMD Target="ScoreView" X="123" Y="323" W="1700" H="403" Style="Neon Plasma" Dots="128,32"/>' in t24_b2s_txt, t24_b2s_txt
        assert "<Displays>" not in t24_b2s_src.read_text(encoding="utf-8")  # 10.8 source untouched!
        t24_ini_sv = read_ini_values(p2_dest / "24Test" / "24Test.ini").get("scoreview", {})
        assert t24_ini_sv.get("priority.b2s") == "40" and "scoreviewwidth" not in t24_ini_sv, t24_ini_sv
        # Rescan is idempotent -> Already Migrated!
        p_t24_re = analyze_table(t24_vpx, p2_cab2, {})
        already_24, partial_24 = detect_existing_migrations([p_t24_re])
        assert already_24 == {"24Test"} and not partial_24, (already_24, partial_24)

        # Verify *.b2s-overlay.json sidecar + reapply on new .directb2s + clean removal
        t24_sidecar = p2_dest / "24Test" / f"24Test{B2S_OVERLAY_SIDECAR_SUFFIX}"
        assert t24_sidecar.is_file(), t24_sidecar
        new_png_hdr = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">IIBBBBB", 1920, 1080, 8, 2, 0, 0, 0)
            + b"\x00\x00\x00\x00"
        )
        new_b2s_orig = (
            f'<DirectB2SData>\r\n  <Images>\r\n    <DMDImage Value="{base64.b64encode(new_png_hdr).decode("ascii")}" />\r\n  </Images>\r\n</DirectB2SData>'
        ).encode("utf-8")
        t24_dest_b2s.write_bytes(new_b2s_orig)
        re_res = manage_b2s_overlays(p2_dest, "reapply", dry_run=False)
        assert re_res["counts"]["applied"] == 1, re_res
        re_txt = t24_dest_b2s.read_text(encoding="utf-8")
        assert '<DMD Target="ScoreView" X="122" Y="339" W="1692" H="423" Style="Neon Plasma" Dots="128,32"/>' in re_txt, re_txt
        # Re-applying again skips because overlay is already present
        re_res2 = manage_b2s_overlays(p2_dest, "reapply", dry_run=False)
        assert re_res2["counts"]["already_present"] == 1, re_res2
        # Cleanly removes the exact migrator overlay and restores original bytes + removes sidecar
        rm_res = manage_b2s_overlays(p2_dest, "remove", dry_run=False)
        assert rm_res["counts"]["removed"] == 1, rm_res
        assert t24_dest_b2s.read_bytes() == new_b2s_orig, repr(t24_dest_b2s.read_bytes())
        assert not t24_sidecar.exists()

        # Verify native PuPDMD original tables (e.g. Blood Machines) skip displays.pup and clean up stale ones
        (p2_pup / "bloodmach").mkdir(parents=True, exist_ok=True)
        (p2_pup / "bloodmach" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            "1,DMD,,,0,ForceOn,,\"5,0,0,100,100\"\n"
            "5,overlay,PuPOverlays,Reset.png,0,show,,\n",
            encoding="utf-8",
        )
        bm_vpx = p2_tables / "BloodTest.vpx"
        bm_vpx.write_bytes(
            build_compound_file(
                {
                    "GameStg": {
                        "GameData": (
                            b'Const cGameName = "bloodmach"\n'
                            b'Const HasPuP = true\n'
                            b'dim PuPDMDDriverType: PuPDMDDriverType = 2\n'
                            b'PuPlayer.LabelNew 1, "Score"\n'
                        )
                    }
                }
            )
        )
        p2_cab3 = Cabinet.open(p2_args)
        p_bm = analyze_table(bm_vpx, p2_cab3, {})
        assert not any(tr.kind == "pup_displays" for tr in p_bm.transfers), p_bm.transfers
        for tr in p_bm.transfers:
            execute_transfer(tr, dry_run=False)
        bm_disp = p2_dest / "BloodTest" / "pupvideos" / "bloodmach" / "displays.pup"
        assert not bm_disp.exists()
        assert read_ini_values(p2_dest / "BloodTest" / "BloodTest.ini").get("scoreview", {}).get("priority.pup") == "40"
        # Simulate stale rc5 displays.pup from an earlier run -> rescan schedules REMOVE and cleans it up
        bm_disp.write_text(render_pup_displays_json((72, 588, 1776, 444)), encoding="utf-8")
        p_bm2 = analyze_table(bm_vpx, p2_cab3, {})
        rm_disp_trs = [tr for tr in p_bm2.transfers if tr.kind == "pup_displays_cleanup" and tr.action == "REMOVE"]
        assert len(rm_disp_trs) == 1, p_bm2.transfers
        assert execute_transfer(rm_disp_trs[0], dry_run=False) == "removed"
        assert not bm_disp.exists()

        # Regression: secondary INI section (e.g. [Plugin.PinMAME] Cheat=1) must NOT downgrade
        # a prior forced [ScoreView] UPDATE back to CREATE when force_dmd_ini=False (Godzilla bug)
        t24_ini_path = p2_dest / "24Test" / "24Test.ini"
        t24_ini_path.write_text(
            "[ScoreView]\nScoreViewWidth = 1692\nScoreViewHeight = 423\n\n[Plugin.PinMAME]\nCheat = 1\n",
            encoding="utf-8",
        )
        p2_cab2.force_dmd_ini = False
        p2_cab2.vpm_rom_registry = {"twenty4_150": VpmRegistryOverride(rom="twenty4_150", cheat=True)}
        p_t24_cheat = analyze_table(t24_vpx, p2_cab2, {})
        t24_ini_tr = next(tr for tr in p_t24_cheat.transfers if tr.kind == "ini")
        assert t24_ini_tr.action == "UPDATE", t24_ini_tr
        assert execute_transfer(t24_ini_tr, dry_run=False) == "updated"
        t24_ini_after = read_ini_values(t24_ini_path)
        assert t24_ini_after.get("scoreview", {}).get("priority.b2s") == "40", t24_ini_after
        assert "scoreviewwidth" not in t24_ini_after.get("scoreview", {}), t24_ini_after
        assert t24_ini_after.get("plugin.pinmame", {}).get("cheat") == "1", t24_ini_after

        # Regression: PuP-Pack ScoreView clears stale windowed ScoreView geometry from older rc runs (Scared Stiff)
        bm_ini_path = p2_dest / "BloodTest" / "BloodTest.ini"
        bm_ini_path.write_text(
            "[ScoreView]\nScoreViewWndX = 269\nScoreViewWndY = 815\nScoreViewWidth = 1385\nScoreViewHeight = 269\nPriority.PUP = 40\n",
            encoding="utf-8",
        )
        p_bm_stale = analyze_table(bm_vpx, p2_cab3, {})
        bm_ini_tr = next(tr for tr in p_bm_stale.transfers if tr.kind == "ini")
        assert bm_ini_tr.action == "UPDATE", bm_ini_tr
        assert execute_transfer(bm_ini_tr, dry_run=False) == "updated"
        bm_sv_after = read_ini_values(bm_ini_path).get("scoreview", {})
        assert bm_sv_after.get("priority.pup") == "40" and "scoreviewwidth" not in bm_sv_after, bm_sv_after
    print("self-test passed")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if args.self_test:
        return run_self_test()
    if args.web or args.lan:
        script_dir = str(Path(__file__).resolve().parent)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        import migrate_vpx109_ui

        return migrate_vpx109_ui.serve_web_ui(
            config_path=Path(args.config) if args.config else None,
            scan_root=Path(args.scan_root) if args.scan_root else None,
            no_config=bool(args.no_config),
            port=int(args.port),
            host=args.host,
            lan=bool(args.lan),
            pin=args.pin,
            open_browser=not bool(args.no_browser),
        )
    if args.init is not None:
        return run_init(args, explicit_dests=_explicit_cli_dests(parser, raw_argv))
    if args.interactive or (not raw_argv and sys.stdin.isatty()):
        return run_interactive(args)
    if not args.no_config:
        cfg_path = Path(args.config) if args.config else Path(DEFAULT_CONFIG_NAME)
        if args.config and not cfg_path.is_file():
            raise SystemExit(f"Config file not found: {cfg_path}")
        if cfg_path.is_file():
            eprint(f"loaded config: {cfg_path}")
            explicit = _explicit_cli_dests(parser, raw_argv)
            apply_config_to_args(args, load_config_ini(cfg_path), explicit)
    return run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        eprint("interrupted")
        sys.exit(130)
    except BrokenPipeError:
        sys.exit(0)
