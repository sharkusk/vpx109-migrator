"""Two-way media and metadata sync engine between PinUP Popper and VPX 10.9 table folders."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence

from .executor import hardlink_execution_issue

from .models import (
    AUDIO_EXT,
    MEDIA_TYPES,
    SCOREVIEW_BROWSING_FOLDERS,
    _atomic_write_bytes,
    _find_child_ci,
    _temp_sibling_path,
    read_text,
)
from .popper import (
    PopperRecord,
    backup_popper_db,
    is_popper_running,
    load_popper_games,
    merge_table_info,
)
from .vps import clean_version_prefix, format_info_title

IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".apng", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
)
VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v"}
)
AUDIO_EXTENSIONS: frozenset[str] = frozenset(AUDIO_EXT)
ANIMATED_IMAGE_EXTENSIONS: frozenset[str] = frozenset({".apng", ".gif"})
SUPPORTED_MEDIA_EXTENSIONS: frozenset[str] = (
    IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS
)

VALID_DIRECTIONS: frozenset[str] = frozenset({"both", "to_109", "to_popper"})
VALID_CONFLICT_POLICIES: frozenset[str] = frozenset({"newest", "popper", "vpx109", "skip"})

MTIME_TOLERANCE_SECONDS: float = 2.0
REPLACED_MEDIA_DIRNAME: str = "_replaced_media"
VPX_MEDIA_RE = re.compile(r"^\(([^)]+)\)\s*(.+)$")
EXCLUDED_VPX_SLOTS: frozenset[str] = frozenset({"nixie"})


@dataclass(frozen=True)
class SyncSlot:
    """Canonical bidirectional media slot mapping between PinUP Popper and VPX 10.9."""

    key: str
    popper_folder: str
    vpx_prefix: str
    popper_read_fallbacks: tuple[str, ...] = ()

    @property
    def popper_read_folders(self) -> tuple[str, ...]:
        """Ordered Popper folders checked when reading media for this slot."""

        return (self.popper_folder, *self.popper_read_fallbacks)


SYNC_SLOTS: dict[str, SyncSlot] = {
    "playfield": SyncSlot("playfield", "PlayField", "Playfield"),
    "backglass": SyncSlot("backglass", "BackGlass", "Backglass"),
    "wheel": SyncSlot("wheel", "Wheel", "Wheel"),
    "scoreview": SyncSlot(
        "scoreview",
        "Menu",
        "ScoreView",
        popper_read_fallbacks=tuple(
            MEDIA_TYPES[f]
            for f in SCOREVIEW_BROWSING_FOLDERS
            if f in {"fulldmd", "dmd"} and f in MEDIA_TYPES
        )
        or ("FullDMD", "DMD"),
    ),
    "dmd": SyncSlot("dmd", "DMD", "DMD"),
    "topper": SyncSlot("topper", "Topper", "Topper"),
    "loading": SyncSlot("loading", "Loading", "Loading"),
    "audio": SyncSlot("audio", "Audio", "Audio"),
    "audiolaunch": SyncSlot("audiolaunch", "AudioLaunch", "AudioLaunch"),
    "gamehelp": SyncSlot("gamehelp", "GameHelp", "GameHelp"),
    "gameinfo": SyncSlot("gameinfo", "GameInfo", "GameInfo"),
}

_VPX_PREFIX_TO_SLOT: dict[str, str] = {
    slot.vpx_prefix.casefold(): key for key, slot in SYNC_SLOTS.items()
}


@dataclass
class MediaSyncItem:
    """One planned media or metadata sync entry for a table slot."""

    id: str
    table_folder: str
    table_stem: str
    table_dir: Path
    popper_game_name: str
    slot: str
    vpx_prefix: str
    popper_folder: str
    action: str
    reason: str
    popper_source_folder: str = ""
    source_path: Path | None = None
    dest_path: Path | None = None
    popper_path: Path | None = None
    vpx_path: Path | None = None
    popper_size: int | None = None
    vpx_size: int | None = None
    popper_mtime: float | None = None
    vpx_mtime: float | None = None
    superseded_paths: list[Path] = field(default_factory=list)
    archive_dir: Path | None = None
    size_bytes: int = 0
    is_conflict: bool = False
    direction: str = ""
    metadata_payload: dict[str, Any] = field(default_factory=dict)

    @property
    def size(self) -> int:
        return self.size_bytes

    def to_dict(self) -> dict[str, Any]:
        """Serialize this sync item to a JSON-friendly dictionary."""

        return {
            "id": self.id,
            "table_folder": self.table_folder,
            "table_stem": self.table_stem,
            "table_dir": str(self.table_dir),
            "popper_game_name": self.popper_game_name,
            "slot": self.slot,
            "vpx_prefix": self.vpx_prefix,
            "popper_folder": self.popper_folder,
            "popper_source_folder": self.popper_source_folder,
            "action": self.action,
            "direction": self.direction,
            "reason": self.reason,
            "source_path": str(self.source_path) if self.source_path is not None else "",
            "dest_path": str(self.dest_path) if self.dest_path is not None else "",
            "popper_path": str(self.popper_path) if self.popper_path is not None else "",
            "vpx_path": str(self.vpx_path) if self.vpx_path is not None else "",
            "popper_size": self.popper_size,
            "vpx_size": self.vpx_size,
            "popper_mtime": self.popper_mtime,
            "vpx_mtime": self.vpx_mtime,
            "superseded_paths": [str(p) for p in self.superseded_paths],
            "archive_dir": str(self.archive_dir) if self.archive_dir is not None else "",
            "size_bytes": self.size_bytes,
            "size": self.size_bytes,
            "is_conflict": self.is_conflict,
        }


@dataclass
class MediaSyncPlan:
    """Complete two-way media & metadata sync plan."""

    dest_tables: Path
    popper_media: Path
    popper_db: Path | None = None
    direction: str = "both"
    conflict_policy: str = "newest"
    archive_superseded: bool = True
    title_sort_style: str = "preserve"
    hardlink_media: bool = False
    dedup_identical_hardlinks: bool = False
    verify_same_size_crc: bool = False
    hardlink_active: bool = False
    hardlink_fallback_reason: str = ""
    _allow_posix_hardlink: bool = False
    items: list[MediaSyncItem] = field(default_factory=list)
    tables_scanned: int = 0
    cancelled: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def to_109_count(self) -> int:
        return sum(1 for it in self.items if it.action == "copy_to_109")

    @property
    def to_popper_count(self) -> int:
        return sum(1 for it in self.items if it.action == "copy_to_popper")

    @property
    def in_sync_count(self) -> int:
        return sum(1 for it in self.items if it.action == "in_sync")

    @property
    def conflict_count(self) -> int:
        return sum(1 for it in self.items if it.is_conflict)

    @property
    def skipped_count(self) -> int:
        return sum(
            1
            for it in self.items
            if it.action in {"conflict_skipped", "skipped", "one_sided_skipped"}
        )

    @property
    def upgrade_count(self) -> int:
        return sum(1 for it in self.items if it.superseded_paths)

    @property
    def hardlink_dedup_count(self) -> int:
        return sum(1 for it in self.items if it.action == "hardlink_dedup")

    @property
    def reclaimable_bytes(self) -> int:
        return sum(it.size_bytes for it in self.items if it.action == "hardlink_dedup")

    def to_dict(self) -> dict[str, Any]:
        """Serialize the sync plan and summary counters for JSON API output."""

        return {
            "dest_tables": str(self.dest_tables),
            "popper_media": str(self.popper_media),
            "popper_db": str(self.popper_db) if self.popper_db is not None else "",
            "direction": self.direction,
            "conflict_policy": self.conflict_policy,
            "archive_superseded": self.archive_superseded,
            "hardlink_media": self.hardlink_media,
            "dedup_identical_hardlinks": self.dedup_identical_hardlinks,
            "verify_same_size_crc": self.verify_same_size_crc,
            "hardlink_active": self.hardlink_active,
            "hardlink_fallback_reason": self.hardlink_fallback_reason,
            "tables_scanned": self.tables_scanned,
            "cancelled": self.cancelled,
            "summary": {
                "total_items": len(self.items),
                "to_109": self.to_109_count,
                "to_popper": self.to_popper_count,
                "in_sync": self.in_sync_count,
                "conflicts": self.conflict_count,
                "skipped": self.skipped_count,
                "upgrades": self.upgrade_count,
                "hardlink_dedup": self.hardlink_dedup_count,
                "reclaimable_bytes": self.reclaimable_bytes,
            },
            "warnings": list(self.warnings),
            "items": [it.to_dict() for it in self.items],
        }


@dataclass
class MediaSyncResult:
    """Execution summary produced by ``execute_two_way_media_sync``."""

    dry_run: bool = False
    copied_to_109: int = 0
    copied_to_popper: int = 0
    hardlinked: int = 0
    dedup_hardlinked: int = 0
    bytes_reclaimed: int = 0
    archived_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    metadata_updated_info: int = 0
    metadata_updated_popper: int = 0
    copied_files: list[dict[str, str]] = field(default_factory=list)
    archived_files: list[dict[str, str]] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize execution results for JSON API responses."""

        return {
            "dry_run": self.dry_run,
            "copied_to_109": self.copied_to_109,
            "copied_to_popper": self.copied_to_popper,
            "hardlinked": self.hardlinked,
            "dedup_hardlinked": self.dedup_hardlinked,
            "bytes_reclaimed": self.bytes_reclaimed,
            "archived_count": self.archived_count,
            "skipped_count": self.skipped_count,
            "failed_count": self.failed_count,
            "metadata_updated_info": self.metadata_updated_info,
            "metadata_updated_popper": self.metadata_updated_popper,
            "copied_files": list(self.copied_files),
            "archived_files": list(self.archived_files),
            "errors": list(self.errors),
        }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(262144)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _crc32_file(path: Path) -> int:
    """Compute unsigned 32-bit CRC over ``path`` in 256 KiB streaming chunks."""

    crc = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(262144)
            if not chunk:
                break
            crc = zlib.crc32(chunk, crc)
    return crc & 0xFFFFFFFF


_EXT_ALIASES: dict[str, str] = {
    ".jpeg": ".jpg",
    ".mpeg": ".mpg",
    ".tiff": ".tif",
}


def _canonical_media_ext(path: Path) -> str:
    """Normalize equivalent media extension aliases (e.g. ``.jpeg`` -> ``.jpg``)."""

    suf = path.suffix.casefold()
    return _EXT_ALIASES.get(suf, suf)


def _media_richness_rank(ext: str) -> int:
    """Rank media formats so animated/video wins over static images on mtime ties."""

    low = ext.casefold()
    if low in VIDEO_EXTENSIONS:
        return 3
    if low in ANIMATED_IMAGE_EXTENSIONS:
        return 2
    return 1


_SMALL_HASH_LIMIT = 524288  # 512 KB
_SAMPLE_CHUNK_SIZE = 65536  # 64 KB


def _file_edge_samples(path: Path, size: int) -> tuple[bytes, bytes, bytes]:
    """Read 64 KB chunks from the start, middle, and end of a large file."""

    chunk = _SAMPLE_CHUNK_SIZE
    mid_offset = max(0, size // 2 - 32768)
    end_offset = max(0, size - chunk)
    with path.open("rb") as handle:
        head = handle.read(chunk)
        handle.seek(mid_offset)
        mid = handle.read(chunk)
        handle.seek(end_offset)
        tail = handle.read(chunk)
    return head, mid, tail


def _files_have_identical_content(path_a: Path, stat_a: os.stat_result, path_b: Path, stat_b: os.stat_result) -> bool:
    """Compare canonical extension + size first, full SHA-256 <= 512 KB, or 3x64 KB edge samples for large files."""

    if _canonical_media_ext(path_a) != _canonical_media_ext(path_b):
        return False
    if stat_a.st_size != stat_b.st_size:
        return False
    size = stat_a.st_size
    try:
        if size <= _SMALL_HASH_LIMIT:
            return _sha256_file(path_a) == _sha256_file(path_b)
        return _file_edge_samples(path_a, size) == _file_edge_samples(path_b, size)
    except OSError:
        return False


def _index_popper_folder(
    popper_media: Path,
    folder_name: str,
    cache: dict[str, tuple[Path | None, dict[str, list[Path]]]],
) -> tuple[Path | None, dict[str, list[Path]]]:
    """Scan a Popper media subfolder once and index files by casefolded stem."""

    key = folder_name.casefold()
    if key in cache:
        return cache[key]
    folder_path = _find_child_ci(popper_media, folder_name, want_dir=True)
    by_stem: dict[str, list[Path]] = {}
    if folder_path is not None and folder_path.is_dir():
        try:
            with os.scandir(folder_path) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    try:
                        if not entry.is_file():
                            continue
                    except OSError:
                        continue
                    p = Path(entry.path)
                    if p.suffix.casefold() not in SUPPORTED_MEDIA_EXTENSIONS:
                        continue
                    by_stem.setdefault(p.stem.casefold(), []).append(p)
        except OSError:
            pass
    for stem_files in by_stem.values():
        stem_files.sort(key=lambda p: p.name.casefold())
    cache[key] = (folder_path, by_stem)
    return cache[key]


def _pick_best_candidate(
    candidates: Sequence[Path],
    preferred_stems: Sequence[str] = (),
    *,
    vpx_remainders: dict[Path, str] | None = None,
) -> Path | None:
    """Choose the primary media file when multiple extensions/variants exist for one slot."""

    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    pref_cf = {s.casefold() for s in preferred_stems if s}

    def _sort_key(path: Path) -> tuple[int, int, float, str]:
        stem_exact = 0
        if vpx_remainders is not None and path in vpx_remainders:
            rem_stem = Path(vpx_remainders[path]).stem.casefold()
            stem_exact = 1 if rem_stem in pref_cf else 0
        elif path.stem.casefold() in pref_cf:
            stem_exact = 1
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        return (stem_exact, _media_richness_rank(path.suffix), mtime, path.name.casefold())

    return max(candidates, key=_sort_key)


def _scan_vpx_medias(
    table_dir: Path,
    folder_stem: str,
    vpx_stem: str,
) -> tuple[Path, str, dict[str, list[Path]], dict[Path, str]]:
    """Scan ``<table_dir>/medias`` and group supported media files by canonical slot.

    Explicitly excludes ``(Nixie) ...`` files so they never sync to Popper.
    Returns ``(medias_dir, companion_stem, slot_files, remainder_by_path)``.
    """

    existing_medias = _find_child_ci(table_dir, "medias", want_dir=True)
    medias_dir = existing_medias if existing_medias is not None else (table_dir / "medias")
    slot_files: dict[str, list[Path]] = {}
    remainders: dict[Path, str] = {}
    matches_folder_stem = False
    matches_vpx_stem = False

    if medias_dir.is_dir():
        try:
            with os.scandir(medias_dir) as entries:
                for entry in entries:
                    if entry.name.startswith(".") or entry.name.startswith("._vpx_"):
                        continue
                    try:
                        if not entry.is_file():
                            continue
                    except OSError:
                        continue
                    path = Path(entry.path)
                    if path.suffix.casefold() not in SUPPORTED_MEDIA_EXTENSIONS:
                        continue
                    m = VPX_MEDIA_RE.match(entry.name)
                    if not m:
                        continue
                    raw_slot = m.group(1).strip().casefold()
                    if raw_slot in EXCLUDED_VPX_SLOTS:
                        continue
                    slot_key = _VPX_PREFIX_TO_SLOT.get(raw_slot)
                    if slot_key is None:
                        continue
                    remainder = m.group(2).strip()
                    rem_stem_cf = Path(remainder).stem.casefold()
                    if folder_stem and rem_stem_cf == folder_stem.casefold():
                        matches_folder_stem = True
                    if vpx_stem and rem_stem_cf == vpx_stem.casefold():
                        matches_vpx_stem = True
                    slot_files.setdefault(slot_key, []).append(path)
                    remainders[path] = remainder
        except OSError:
            pass

    for files in slot_files.values():
        files.sort(key=lambda p: p.name.casefold())

    if vpx_stem and matches_vpx_stem and not matches_folder_stem:
        companion_stem = vpx_stem
    else:
        companion_stem = folder_stem or vpx_stem

    return medias_dir, companion_stem, slot_files, remainders


def _lookup_popper_record(
    popper_games: dict[str, PopperRecord],
    table_dir: Path,
    folder_name: str,
    vpx_stem: str,
) -> PopperRecord | None:
    """Resolve a ``PopperRecord`` from ``load_popper_games`` by filename or stem."""

    if not popper_games:
        return None
    candidates: list[str] = []
    for base in (vpx_stem, folder_name):
        if not base:
            continue
        if not base.casefold().endswith(".vpx"):
            candidates.append(f"{base}.vpx".casefold())
        candidates.append(base.casefold())
    if table_dir.is_dir():
        try:
            for child in sorted(table_dir.iterdir(), key=lambda p: p.name.casefold()):
                if child.is_file() and child.suffix.casefold() == ".vpx":
                    candidates.append(child.name.casefold())
        except OSError:
            pass
    for key in candidates:
        rec = popper_games.get(key)
        if rec is not None:
            return rec
    return None


def _resolve_popper_game_name(
    entry: dict[str, Any],
    record: PopperRecord | None,
    table_dir: Path,
    vpx_stem: str,
) -> str:
    explicit = str(entry.get("popper_game_name") or "").strip()
    if explicit:
        return explicit
    if record is not None and record.game_name:
        return record.game_name
    if table_dir.name:
        return table_dir.name
    return vpx_stem


def _collect_superseded_vpx_files(
    slot_candidates: Sequence[Path],
    dest_path: Path,
    companion_stem: str,
    folder_stem: str,
    vpx_stem: str,
    remainders: dict[Path, str],
) -> list[Path]:
    """Identify existing VPX 10.9 slot files that would duplicate ``dest_path``."""

    dest_cf = dest_path.name.casefold()
    known_stems = {s.casefold() for s in (companion_stem, folder_stem, vpx_stem) if s}
    superseded: list[Path] = []
    for path in slot_candidates:
        if path.name.casefold() == dest_cf:
            continue
        rem = remainders.get(path, "")
        rem_stem_cf = Path(rem).stem.casefold() if rem else ""
        if rem_stem_cf in known_stems or len(slot_candidates) == 1:
            superseded.append(path)
    return superseded


def _collect_superseded_popper_files(
    popper_candidates: Sequence[Path],
    dest_path: Path,
) -> list[Path]:
    """Identify existing Popper files for the same game & folder with another extension."""

    dest_cf = dest_path.name.casefold()
    return [p for p in popper_candidates if p.name.casefold() != dest_cf]


def _resolve_both_exist_action(
    *,
    popper_file: Path,
    popper_stat: os.stat_result,
    vpx_file: Path,
    vpx_stat: os.stat_result,
    direction: str,
    conflict_policy: str,
    popper_source_folder: str,
) -> tuple[str, str, bool]:
    """Decide winner when both sides exist and differ.

    Returns ``(action, reason, is_conflict)``.
    """

    if conflict_policy == "skip":
        return "conflict_skipped", "differs on both sides (conflict policy: skip)", True

    if conflict_policy == "popper":
        winner = "popper"
        win_reason = f"Popper wins (conflict policy: popper, from {popper_source_folder})"
    elif conflict_policy == "vpx109":
        winner = "vpx109"
        win_reason = "VPX 10.9 wins (conflict policy: vpx109)"
    else:
        diff = popper_stat.st_mtime - vpx_stat.st_mtime
        if diff > MTIME_TOLERANCE_SECONDS:
            winner = "popper"
            win_reason = f"Popper file is newer (from {popper_source_folder})"
        elif diff < -MTIME_TOLERANCE_SECONDS:
            winner = "vpx109"
            win_reason = "VPX 10.9 file is newer"
        else:
            p_rank = _media_richness_rank(popper_file.suffix)
            v_rank = _media_richness_rank(vpx_file.suffix)
            if p_rank > v_rank:
                winner = "popper"
                win_reason = (
                    "within 2s mtime tolerance; preferred Popper video/animated over static image"
                )
            elif v_rank > p_rank:
                winner = "vpx109"
                win_reason = (
                    "within 2s mtime tolerance; preferred VPX 10.9 video/animated over static image"
                )
            else:
                return (
                    "conflict_skipped",
                    "differs on both sides within 2s mtime tolerance",
                    True,
                )

    if winner == "popper":
        if direction in {"both", "to_109"}:
            return "copy_to_109", win_reason, True
        return "conflict_skipped", f"{win_reason}, skipped because direction is to_popper", True

    if direction in {"both", "to_popper"}:
        return "copy_to_popper", win_reason, True
    return "conflict_skipped", f"{win_reason}, skipped because direction is to_109", True


def _unique_item_id(base_id: str, used_ids: set[str]) -> str:
    if base_id not in used_ids:
        used_ids.add(base_id)
        return base_id
    idx = 2
    while f"{base_id}#{idx}" in used_ids:
        idx += 1
    unique = f"{base_id}#{idx}"
    used_ids.add(unique)
    return unique


def _info_path_for_table(table_dir: Path, folder_name: str, vpx_stem: str) -> Path:
    for candidate in (f"{folder_name}.info", f"{vpx_stem}.info"):
        if candidate and candidate != ".info":
            found = _find_child_ci(table_dir, candidate, want_dir=False)
            if found is not None:
                return found
    return table_dir / f"{folder_name or vpx_stem}.info"


def _parse_info_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        doc = json.loads(read_text(path))
    except (OSError, ValueError, TypeError):
        return None
    return doc if isinstance(doc, dict) else None


def _info_to_popper_updates(doc: dict[str, Any]) -> dict[str, Any]:
    """Extract Popper ``Games`` and ``GamesStats`` update fields from a ``.info`` JSON doc."""

    info = doc.get("Info") if isinstance(doc.get("Info"), dict) else {}
    user = doc.get("User") if isinstance(doc.get("User"), dict) else {}
    updates: dict[str, Any] = {}
    if isinstance(info.get("Title"), str) and info["Title"].strip():
        updates["GameDisplay"] = info["Title"].strip()
    if isinstance(info.get("Manufacturer"), str) and info["Manufacturer"].strip():
        updates["Manufact"] = info["Manufacturer"].strip()
    if isinstance(info.get("Year"), int) and info["Year"] > 0:
        updates["GameYear"] = info["Year"]
    if isinstance(info.get("Authors"), list):
        authors = [str(a).strip() for a in info["Authors"] if str(a).strip()]
        if authors:
            updates["Author"] = ", ".join(authors)
    if isinstance(info.get("IPDBId"), str) and info["IPDBId"].strip():
        updates["IPDBNum"] = info["IPDBId"].strip()
    if isinstance(info.get("VPSId"), str) and info["VPSId"].strip():
        updates["WEBGameID"] = info["VPSId"].strip()
    if isinstance(info.get("Designer"), str) and info["Designer"].strip():
        updates["DesignedBy"] = info["Designer"].strip()
    if isinstance(info.get("Players"), int) and info["Players"] > 0:
        updates["NumPlayers"] = info["Players"]
    if isinstance(info.get("Type"), str) and info["Type"].strip():
        updates["GameType"] = info["Type"].strip()
    if isinstance(info.get("Theme"), str) and info["Theme"].strip():
        updates["GameTheme"] = info["Theme"].strip()
    if isinstance(info.get("Version"), str) and info["Version"].strip():
        updates["GAMEVER"] = clean_version_prefix(info["Version"])
    if isinstance(info.get("ROM"), str) and info["ROM"].strip():
        updates["ROM"] = info["ROM"].strip()
    if isinstance(user.get("Tags"), list):
        tags = [str(t).strip() for t in user["Tags"] if str(t).strip()]
        if tags:
            updates["TAGS"] = ",".join(tags)
    stats: dict[str, Any] = {}
    if isinstance(user.get("LastRun"), str) and user["LastRun"].strip():
        stats["LastPlayed"] = user["LastRun"].strip().replace("T", " ")
    if isinstance(user.get("StartCount"), int) and user["StartCount"] > 0:
        stats["NumberPlays"] = user["StartCount"]
    if isinstance(user.get("RunTime"), int) and user["RunTime"] > 0:
        stats["TimePlayedSecs"] = user["RunTime"]
    if stats:
        updates["_stats"] = stats
    return updates


def _plan_table_metadata_item(
    *,
    table_dir: Path,
    folder_name: str,
    vpx_stem: str,
    popper_game_name: str,
    record: PopperRecord | None,
    direction: str,
    conflict_policy: str,
    used_ids: set[str],
    title_sort_style: str = "preserve",
) -> MediaSyncItem | None:
    """Plan optional ``<FolderName>.info`` <-> ``PUPDatabase.db`` metadata sync for one table."""

    info_path = _info_path_for_table(table_dir, folder_name, vpx_stem)
    existing_text: str | None = None
    if info_path.is_file():
        try:
            existing_text = read_text(info_path)
        except OSError:
            existing_text = None
    has_info = bool(existing_text and existing_text.strip())
    has_record = record is not None

    if not has_info and not has_record:
        return None

    item_id = _unique_item_id(f"{folder_name}:metadata", used_ids)
    rom = record.rom if record and record.rom else None
    if not rom and existing_text:
        parsed = _parse_info_json(info_path)
        if parsed and isinstance(parsed.get("Info"), dict):
            raw_rom = parsed["Info"].get("ROM")
            if isinstance(raw_rom, str) and raw_rom.strip():
                rom = raw_rom.strip()

    if has_record and not has_info:
        if direction in {"both", "to_109"}:
            merged_text, _ = merge_table_info(
                None,
                record,
                folder_name or vpx_stem,
                rom,
                title_sort_style=title_sort_style,
            )
            return MediaSyncItem(
                id=item_id,
                table_folder=folder_name,
                table_stem=vpx_stem,
                table_dir=table_dir,
                popper_game_name=popper_game_name,
                slot="metadata",
                vpx_prefix="Info",
                popper_folder="PUPDatabase.db",
                action="update_info",
                reason="missing .info file; populate from PUPDatabase.db",
                dest_path=info_path,
                metadata_payload={"merged_text": merged_text},
            )
        return MediaSyncItem(
            id=item_id,
            table_folder=folder_name,
            table_stem=vpx_stem,
            table_dir=table_dir,
            popper_game_name=popper_game_name,
            slot="metadata",
            vpx_prefix="Info",
            popper_folder="PUPDatabase.db",
            action="skipped",
            reason="only in PUPDatabase.db (direction is to_popper)",
            vpx_path=info_path,
        )

    if has_info and not has_record:
        return MediaSyncItem(
            id=item_id,
            table_folder=folder_name,
            table_stem=vpx_stem,
            table_dir=table_dir,
            popper_game_name=popper_game_name,
            slot="metadata",
            vpx_prefix="Info",
            popper_folder="PUPDatabase.db",
            action="skipped",
            reason="no matching game row in PUPDatabase.db",
            vpx_path=info_path,
        )

    merged_text, info_changed = merge_table_info(
        existing_text,
        record,
        folder_name or vpx_stem,
        rom,
        title_sort_style=title_sort_style,
    )
    parsed_info = _parse_info_json(info_path) or {}
    db_updates = _info_to_popper_updates(parsed_info)

    if not info_changed and conflict_policy != "vpx109":
        return MediaSyncItem(
            id=item_id,
            table_folder=folder_name,
            table_stem=vpx_stem,
            table_dir=table_dir,
            popper_game_name=popper_game_name,
            slot="metadata",
            vpx_prefix="Info",
            popper_folder="PUPDatabase.db",
            action="in_sync",
            reason="table .info already matches PUPDatabase.db",
            vpx_path=info_path,
        )

    if conflict_policy == "skip":
        return MediaSyncItem(
            id=item_id,
            table_folder=folder_name,
            table_stem=vpx_stem,
            table_dir=table_dir,
            popper_game_name=popper_game_name,
            slot="metadata",
            vpx_prefix="Info",
            popper_folder="PUPDatabase.db",
            action="conflict_skipped",
            reason="metadata differs (conflict policy: skip)",
            vpx_path=info_path,
            is_conflict=True,
        )

    if conflict_policy == "vpx109" or (direction == "to_popper" and conflict_policy != "popper"):
        if direction in {"both", "to_popper"} and db_updates:
            return MediaSyncItem(
                id=item_id,
                table_folder=folder_name,
                table_stem=vpx_stem,
                table_dir=table_dir,
                popper_game_name=popper_game_name,
                slot="metadata",
                vpx_prefix="Info",
                popper_folder="PUPDatabase.db",
                action="update_popper_db",
                reason="push .info metadata updates to PUPDatabase.db",
                source_path=info_path,
                vpx_path=info_path,
                is_conflict=info_changed,
                metadata_payload={"db_updates": db_updates},
            )
        return MediaSyncItem(
            id=item_id,
            table_folder=folder_name,
            table_stem=vpx_stem,
            table_dir=table_dir,
            popper_game_name=popper_game_name,
            slot="metadata",
            vpx_prefix="Info",
            popper_folder="PUPDatabase.db",
            action="conflict_skipped",
            reason="VPX 10.9 metadata update skipped for direction to_109",
            vpx_path=info_path,
            is_conflict=True,
        )

    if direction in {"both", "to_109"} and info_changed:
        return MediaSyncItem(
            id=item_id,
            table_folder=folder_name,
            table_stem=vpx_stem,
            table_dir=table_dir,
            popper_game_name=popper_game_name,
            slot="metadata",
            vpx_prefix="Info",
            popper_folder="PUPDatabase.db",
            action="update_info",
            reason="merge PUPDatabase.db metadata and play stats into .info",
            dest_path=info_path,
            vpx_path=info_path,
            is_conflict=False,
            metadata_payload={"merged_text": merged_text},
        )

    return MediaSyncItem(
        id=item_id,
        table_folder=folder_name,
        table_stem=vpx_stem,
        table_dir=table_dir,
        popper_game_name=popper_game_name,
        slot="metadata",
        vpx_prefix="Info",
        popper_folder="PUPDatabase.db",
        action="in_sync",
        reason="table .info metadata is up to date",
        vpx_path=info_path,
    )


def plan_two_way_media_sync(
    dest_tables: Path,
    popper_media: Path,
    *,
    table_entries: Sequence[dict[str, Any]],
    popper_db: Path | None = None,
    direction: str = "both",
    conflict_policy: str = "newest",
    archive_superseded: bool = True,
    only_stems: Sequence[str] = (),
    include_metadata: bool = False,
    title_sort_style: str = "preserve",
    hardlink_media: bool = False,
    dedup_identical_hardlinks: bool = False,
    verify_same_size_crc: bool = False,
    _allow_posix_hardlink: bool = False,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> MediaSyncPlan:
    """Plan bidirectional media (and optional ``.info`` metadata) sync between Popper and VPX 10.9.

    ``table_entries`` items contain:
    ``{"folder_name": str, "stem": str, "table_dir": Path, "popper_game_name": str (optional)}``.
    """

    norm_dir = (direction or "both").strip().casefold()
    if norm_dir not in VALID_DIRECTIONS:
        raise ValueError(
            f"Unsupported direction {direction!r}; expected one of {sorted(VALID_DIRECTIONS)}."
        )
    norm_policy = (conflict_policy or "newest").strip().casefold()
    if norm_policy not in VALID_CONFLICT_POLICIES:
        raise ValueError(
            f"Unsupported conflict_policy {conflict_policy!r}; "
            f"expected one of {sorted(VALID_CONFLICT_POLICIES)}."
        )

    dest_tables = Path(dest_tables)
    popper_media = Path(popper_media)
    popper_db_path = Path(popper_db) if popper_db is not None else None

    only_filter = {str(s).strip().casefold() for s in only_stems if str(s).strip()}
    filtered_entries: list[tuple[str, str, Path, dict[str, Any]]] = []
    for entry in table_entries:
        raw_table_dir = entry.get("table_dir")
        folder_name = str(
            entry.get("folder_name") or (Path(raw_table_dir).name if raw_table_dir else "")
        ).strip()
        table_dir = (
            Path(raw_table_dir) if raw_table_dir is not None else (dest_tables / folder_name)
        )
        vpx_stem = str(entry.get("stem") or folder_name or table_dir.name).strip()
        if not folder_name:
            folder_name = table_dir.name or vpx_stem
        if only_filter and (
            vpx_stem.casefold() not in only_filter
            and folder_name.casefold() not in only_filter
        ):
            continue
        filtered_entries.append((folder_name, vpx_stem, table_dir, entry))
    total_tables = len(filtered_entries)

    norm_title_style = (title_sort_style or "preserve").strip().casefold()
    if norm_title_style not in {"preserve", "library", "strict"}:
        norm_title_style = "preserve"

    hardlink_issue = (
        None
        if (not hardlink_media or _allow_posix_hardlink)
        else hardlink_execution_issue(popper_media, dest_tables)
    )
    hardlink_active = bool(hardlink_media and hardlink_issue is None)
    hardlink_fallback_reason = hardlink_issue or ""

    plan = MediaSyncPlan(
        dest_tables=dest_tables,
        popper_media=popper_media,
        popper_db=popper_db_path,
        direction=norm_dir,
        conflict_policy=norm_policy,
        archive_superseded=bool(archive_superseded),
        title_sort_style=norm_title_style,
        hardlink_media=bool(hardlink_media),
        dedup_identical_hardlinks=bool(dedup_identical_hardlinks),
        verify_same_size_crc=bool(verify_same_size_crc),
        hardlink_active=hardlink_active,
        hardlink_fallback_reason=hardlink_fallback_reason,
        _allow_posix_hardlink=bool(_allow_posix_hardlink),
    )

    if progress_cb is not None:
        progress_cb(0, total_tables, "Indexing Popper media folders...")
    if cancel_check is not None and cancel_check():
        plan.cancelled = True
        return plan

    popper_games = (
        load_popper_games(popper_db_path, prefer_109=True)
        if popper_db_path is not None and popper_db_path.is_file()
        else {}
    )
    popper_folder_cache: dict[str, tuple[Path | None, dict[str, list[Path]]]] = {}

    used_ids: set[str] = set()
    slot_order = tuple(SYNC_SLOTS.keys())

    for idx, (folder_name, vpx_stem, table_dir, entry) in enumerate(filtered_entries, start=1):
        if cancel_check is not None and cancel_check():
            plan.cancelled = True
            return plan
        if progress_cb is not None:
            progress_cb(idx, total_tables, folder_name or vpx_stem)

        plan.tables_scanned += 1
        record = _lookup_popper_record(popper_games, table_dir, folder_name, vpx_stem)
        popper_game_name = _resolve_popper_game_name(entry, record, table_dir, vpx_stem)
        popper_stem_cf = popper_game_name.casefold()
        medias_dir, companion_stem, vpx_slot_files, vpx_remainders = _scan_vpx_medias(
            table_dir, folder_name, vpx_stem
        )
        archive_dir = dest_tables / REPLACED_MEDIA_DIRNAME / folder_name

        scoreview_popper_folder_used: str | None = None

        for slot_key in slot_order:
            slot = SYNC_SLOTS[slot_key]
            vpx_candidates = vpx_slot_files.get(slot_key, [])
            vpx_file = _pick_best_candidate(
                vpx_candidates,
                (companion_stem, folder_name, vpx_stem),
                vpx_remainders=vpx_remainders,
            )

            popper_source_folder = ""
            popper_candidates: list[Path] = []
            for candidate_folder in slot.popper_read_folders:
                _, by_stem = _index_popper_folder(
                    popper_media, candidate_folder, popper_folder_cache
                )
                matched = by_stem.get(popper_stem_cf, [])
                if matched:
                    popper_source_folder = candidate_folder
                    popper_candidates = matched
                    break

            if slot_key == "scoreview" and popper_source_folder:
                scoreview_popper_folder_used = popper_source_folder.casefold()

            if slot_key == "dmd":
                dmd_covered_by_scoreview = scoreview_popper_folder_used == "dmd"
                if vpx_file is None and (not popper_candidates or dmd_covered_by_scoreview):
                    continue

            popper_file = _pick_best_candidate(popper_candidates, (popper_game_name,))

            if popper_file is None and vpx_file is None:
                continue

            item_id = _unique_item_id(f"{folder_name}:{slot_key}", used_ids)

            popper_target_dir_existing, popper_target_by_stem = _index_popper_folder(
                popper_media, slot.popper_folder, popper_folder_cache
            )
            popper_target_dir = (
                popper_target_dir_existing
                if popper_target_dir_existing is not None
                else (popper_media / slot.popper_folder)
            )
            popper_target_candidates = popper_target_by_stem.get(popper_stem_cf, [])

            popper_stat: os.stat_result | None = None
            vpx_stat: os.stat_result | None = None
            if popper_file is not None:
                try:
                    popper_stat = popper_file.stat()
                except OSError:
                    popper_file = None
            if vpx_file is not None:
                try:
                    vpx_stat = vpx_file.stat()
                except OSError:
                    vpx_file = None

            if popper_file is None and vpx_file is None:
                continue

            if popper_file is not None and vpx_file is None:
                assert popper_stat is not None
                if norm_dir in {"both", "to_109"}:
                    dest_path = (
                        medias_dir / f"({slot.vpx_prefix}) {companion_stem}{popper_file.suffix}"
                    )
                    plan.items.append(
                        MediaSyncItem(
                            id=item_id,
                            table_folder=folder_name,
                            table_stem=vpx_stem,
                            table_dir=table_dir,
                            popper_game_name=popper_game_name,
                            slot=slot_key,
                            vpx_prefix=slot.vpx_prefix,
                            popper_folder=slot.popper_folder,
                            popper_source_folder=popper_source_folder,
                            action="copy_to_109",
                            reason=f"missing on VPX 10.9 (from Popper {popper_source_folder})",
                            source_path=popper_file,
                            dest_path=dest_path,
                            popper_path=popper_file,
                            popper_size=popper_stat.st_size,
                            popper_mtime=popper_stat.st_mtime,
                            archive_dir=archive_dir if archive_superseded else None,
                            size_bytes=popper_stat.st_size,
                        )
                    )
                else:
                    plan.items.append(
                        MediaSyncItem(
                            id=item_id,
                            table_folder=folder_name,
                            table_stem=vpx_stem,
                            table_dir=table_dir,
                            popper_game_name=popper_game_name,
                            slot=slot_key,
                            vpx_prefix=slot.vpx_prefix,
                            popper_folder=slot.popper_folder,
                            popper_source_folder=popper_source_folder,
                            action="skipped",
                            reason="only in Popper (direction is to_popper)",
                            popper_path=popper_file,
                            popper_size=popper_stat.st_size,
                            popper_mtime=popper_stat.st_mtime,
                        )
                    )
                continue

            if vpx_file is not None and popper_file is None:
                assert vpx_stat is not None
                if norm_dir in {"both", "to_popper"}:
                    dest_path = popper_target_dir / f"{popper_game_name}{vpx_file.suffix}"
                    plan.items.append(
                        MediaSyncItem(
                            id=item_id,
                            table_folder=folder_name,
                            table_stem=vpx_stem,
                            table_dir=table_dir,
                            popper_game_name=popper_game_name,
                            slot=slot_key,
                            vpx_prefix=slot.vpx_prefix,
                            popper_folder=slot.popper_folder,
                            popper_source_folder=popper_source_folder,
                            action="copy_to_popper",
                            reason="missing in Popper",
                            source_path=vpx_file,
                            dest_path=dest_path,
                            vpx_path=vpx_file,
                            vpx_size=vpx_stat.st_size,
                            vpx_mtime=vpx_stat.st_mtime,
                            archive_dir=archive_dir if archive_superseded else None,
                            size_bytes=vpx_stat.st_size,
                        )
                    )
                else:
                    plan.items.append(
                        MediaSyncItem(
                            id=item_id,
                            table_folder=folder_name,
                            table_stem=vpx_stem,
                            table_dir=table_dir,
                            popper_game_name=popper_game_name,
                            slot=slot_key,
                            vpx_prefix=slot.vpx_prefix,
                            popper_folder=slot.popper_folder,
                            action="skipped",
                            reason="only on VPX 10.9 (direction is to_109)",
                            vpx_path=vpx_file,
                            vpx_size=vpx_stat.st_size,
                            vpx_mtime=vpx_stat.st_mtime,
                        )
                    )
                continue

            assert popper_file is not None and popper_stat is not None
            assert vpx_file is not None and vpx_stat is not None

            try:
                already_hardlinked = os.path.samefile(vpx_file, popper_file)
            except OSError:
                already_hardlinked = False

            if already_hardlinked:
                plan.items.append(
                    MediaSyncItem(
                        id=item_id,
                        table_folder=folder_name,
                        table_stem=vpx_stem,
                        table_dir=table_dir,
                        popper_game_name=popper_game_name,
                        slot=slot_key,
                        vpx_prefix=slot.vpx_prefix,
                        popper_folder=slot.popper_folder,
                        popper_source_folder=popper_source_folder,
                        action="in_sync",
                        reason="already hardlinked",
                        popper_path=popper_file,
                        vpx_path=vpx_file,
                        popper_size=popper_stat.st_size,
                        vpx_size=vpx_stat.st_size,
                        popper_mtime=popper_stat.st_mtime,
                        vpx_mtime=vpx_stat.st_mtime,
                    )
                )
                continue

            same_size_and_ext = (
                popper_stat.st_size == vpx_stat.st_size
                and _canonical_media_ext(popper_file) == _canonical_media_ext(vpx_file)
            )
            identical_content = False
            in_sync_reason = ""
            same_size_diff_note = ""
            if same_size_and_ext:
                if verify_same_size_crc:
                    try:
                        c_p = _crc32_file(popper_file)
                        c_v = _crc32_file(vpx_file)
                        if c_p == c_v:
                            identical_content = True
                            in_sync_reason = "identical content (CRC32 match)"
                        else:
                            same_size_diff_note = f" (same size, CRC32 differs: {c_p:08x} vs {c_v:08x})"
                    except OSError:
                        pass
                else:
                    if _files_have_identical_content(popper_file, popper_stat, vpx_file, vpx_stat):
                        identical_content = True
                        in_sync_reason = "identical size & sampled content"
                    else:
                        same_size_diff_note = " (same size, content differs)"

            if identical_content:
                if hardlink_active and dedup_identical_hardlinks:
                    plan.items.append(
                        MediaSyncItem(
                            id=item_id,
                            table_folder=folder_name,
                            table_stem=vpx_stem,
                            table_dir=table_dir,
                            popper_game_name=popper_game_name,
                            slot=slot_key,
                            vpx_prefix=slot.vpx_prefix,
                            popper_folder=slot.popper_folder,
                            popper_source_folder=popper_source_folder,
                            action="hardlink_dedup",
                            direction="dedup",
                            reason="identical copies - convert 10.9 copy to hardlink to reclaim disk space",
                            source_path=popper_file,
                            dest_path=vpx_file,
                            popper_path=popper_file,
                            vpx_path=vpx_file,
                            popper_size=popper_stat.st_size,
                            vpx_size=vpx_stat.st_size,
                            popper_mtime=popper_stat.st_mtime,
                            vpx_mtime=vpx_stat.st_mtime,
                            size_bytes=vpx_stat.st_size,
                        )
                    )
                    continue
                plan.items.append(
                    MediaSyncItem(
                        id=item_id,
                        table_folder=folder_name,
                        table_stem=vpx_stem,
                        table_dir=table_dir,
                        popper_game_name=popper_game_name,
                        slot=slot_key,
                        vpx_prefix=slot.vpx_prefix,
                        popper_folder=slot.popper_folder,
                        popper_source_folder=popper_source_folder,
                        action="in_sync",
                        reason=in_sync_reason,
                        popper_path=popper_file,
                        vpx_path=vpx_file,
                        popper_size=popper_stat.st_size,
                        vpx_size=vpx_stat.st_size,
                        popper_mtime=popper_stat.st_mtime,
                        vpx_mtime=vpx_stat.st_mtime,
                    )
                )
                continue

            action, reason, is_conflict = _resolve_both_exist_action(
                popper_file=popper_file,
                popper_stat=popper_stat,
                vpx_file=vpx_file,
                vpx_stat=vpx_stat,
                direction=norm_dir,
                conflict_policy=norm_policy,
                popper_source_folder=popper_source_folder,
            )
            if same_size_diff_note:
                reason += same_size_diff_note

            if action == "copy_to_109":
                dest_path = (
                    medias_dir / f"({slot.vpx_prefix}) {companion_stem}{popper_file.suffix}"
                )
                superseded = (
                    _collect_superseded_vpx_files(
                        vpx_candidates,
                        dest_path,
                        companion_stem,
                        folder_name,
                        vpx_stem,
                        vpx_remainders,
                    )
                    if archive_superseded
                    else []
                )
                plan.items.append(
                    MediaSyncItem(
                        id=item_id,
                        table_folder=folder_name,
                        table_stem=vpx_stem,
                        table_dir=table_dir,
                        popper_game_name=popper_game_name,
                        slot=slot_key,
                        vpx_prefix=slot.vpx_prefix,
                        popper_folder=slot.popper_folder,
                        popper_source_folder=popper_source_folder,
                        action=action,
                        reason=reason,
                        source_path=popper_file,
                        dest_path=dest_path,
                        popper_path=popper_file,
                        vpx_path=vpx_file,
                        popper_size=popper_stat.st_size,
                        vpx_size=vpx_stat.st_size,
                        popper_mtime=popper_stat.st_mtime,
                        vpx_mtime=vpx_stat.st_mtime,
                        superseded_paths=superseded,
                        archive_dir=archive_dir if archive_superseded else None,
                        size_bytes=popper_stat.st_size,
                        is_conflict=is_conflict,
                    )
                )
            elif action == "copy_to_popper":
                dest_path = popper_target_dir / f"{popper_game_name}{vpx_file.suffix}"
                superseded = (
                    _collect_superseded_popper_files(popper_target_candidates, dest_path)
                    if archive_superseded
                    else []
                )
                plan.items.append(
                    MediaSyncItem(
                        id=item_id,
                        table_folder=folder_name,
                        table_stem=vpx_stem,
                        table_dir=table_dir,
                        popper_game_name=popper_game_name,
                        slot=slot_key,
                        vpx_prefix=slot.vpx_prefix,
                        popper_folder=slot.popper_folder,
                        popper_source_folder=popper_source_folder,
                        action=action,
                        reason=reason,
                        source_path=vpx_file,
                        dest_path=dest_path,
                        popper_path=popper_file,
                        vpx_path=vpx_file,
                        popper_size=popper_stat.st_size,
                        vpx_size=vpx_stat.st_size,
                        popper_mtime=popper_stat.st_mtime,
                        vpx_mtime=vpx_stat.st_mtime,
                        superseded_paths=superseded,
                        archive_dir=archive_dir if archive_superseded else None,
                        size_bytes=vpx_stat.st_size,
                        is_conflict=is_conflict,
                    )
                )
            else:
                plan.items.append(
                    MediaSyncItem(
                        id=item_id,
                        table_folder=folder_name,
                        table_stem=vpx_stem,
                        table_dir=table_dir,
                        popper_game_name=popper_game_name,
                        slot=slot_key,
                        vpx_prefix=slot.vpx_prefix,
                        popper_folder=slot.popper_folder,
                        popper_source_folder=popper_source_folder,
                        action=action,
                        reason=reason,
                        popper_path=popper_file,
                        vpx_path=vpx_file,
                        popper_size=popper_stat.st_size,
                        vpx_size=vpx_stat.st_size,
                        popper_mtime=popper_stat.st_mtime,
                        vpx_mtime=vpx_stat.st_mtime,
                        is_conflict=is_conflict,
                    )
                )

        if include_metadata:
            meta_item = _plan_table_metadata_item(
                table_dir=table_dir,
                folder_name=folder_name,
                vpx_stem=vpx_stem,
                popper_game_name=popper_game_name,
                record=record,
                direction=norm_dir,
                conflict_policy=norm_policy,
                used_ids=used_ids,
                title_sort_style=norm_title_style,
            )
            if meta_item is not None:
                plan.items.append(meta_item)

    return plan


def _unique_archive_path(archive_dir: Path, filename: str) -> Path:
    candidate = archive_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    numbered = archive_dir / f"{stem}_{stamp}{suffix}"
    counter = 1
    while numbered.exists():
        numbered = archive_dir / f"{stem}_{stamp}_{counter}{suffix}"
        counter += 1
    return numbered


def _atomic_copy_preserving_stat(source: Path, dest: Path) -> None:
    """Copy ``source`` to ``dest`` atomically and preserve timestamps/mode via ``shutil.copystat``."""

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_sibling_path(dest)
    try:
        shutil.copyfile(source, tmp)
        shutil.copystat(source, tmp)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_link_or_copy(
    source: Path,
    dest: Path,
    *,
    use_hardlink: bool,
    allow_posix_link: bool = False,
) -> str:
    """Atomically hardlink ``source`` to ``dest`` when supported, else copy preserving stat."""

    if use_hardlink and (sys.platform == "win32" or allow_posix_link):
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = _temp_sibling_path(dest)
        try:
            os.link(source, tmp)
            os.replace(tmp, dest)
            return "hardlinked"
        except OSError:
            tmp.unlink(missing_ok=True)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    _atomic_copy_preserving_stat(source, dest)
    return "copied"


def _apply_popper_db_metadata_updates(
    popper_db: Path,
    items: Sequence[MediaSyncItem],
) -> tuple[int, list[dict[str, str]]]:
    """Apply ``update_popper_db`` items safely with Popper lock check and DB backup."""

    errors: list[dict[str, str]] = []
    if not items:
        return 0, errors
    if not popper_db.is_file():
        for it in items:
            errors.append({"id": it.id, "error": f"Popper database not found: {popper_db}"})
        return 0, errors

    running = is_popper_running()
    if running:
        msg = (
            "Close PinUP Popper before updating PUPDatabase.db "
            f"(running: {', '.join(running)})."
        )
        for it in items:
            errors.append({"id": it.id, "error": msg})
        return 0, errors

    backup_popper_db(popper_db)
    updated = 0
    conn = sqlite3.connect(str(popper_db))
    try:
        game_cols = {
            str(r[1]).casefold(): str(r[1])
            for r in conn.execute("PRAGMA table_info(Games)").fetchall()
        }
        has_stats = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND lower(name)='gamesstats'"
            ).fetchone()
            is not None
        )
        with conn:
            for it in items:
                db_updates = dict(it.metadata_payload.get("db_updates") or {})
                stats_updates = dict(db_updates.pop("_stats", {}) or {})
                row = conn.execute(
                    "SELECT GameID FROM Games "
                    "WHERE lower(GameName)=lower(?) OR lower(GameFileName)=lower(?) "
                    "OR lower(GameFileName)=lower(?) "
                    "ORDER BY EMUID DESC LIMIT 1",
                    (it.popper_game_name, f"{it.table_stem}.vpx", f"{it.table_folder}.vpx"),
                ).fetchone()
                if row is None:
                    errors.append(
                        {"id": it.id, "error": f"No Games row found in {popper_db.name}"}
                    )
                    continue
                game_id = row[0]
                set_clauses: list[str] = []
                params: list[Any] = []
                for col, val in db_updates.items():
                    actual_col = game_cols.get(col.casefold())
                    if actual_col:
                        set_clauses.append(f'"{actual_col}" = ?')
                        params.append(val)
                if set_clauses:
                    params.append(game_id)
                    conn.execute(
                        f"UPDATE Games SET {', '.join(set_clauses)} WHERE GameID = ?",
                        params,
                    )
                if has_stats and stats_updates:
                    stat_row = conn.execute(
                        "SELECT UniqueID, LastPlayed, NumberPlays, TimePlayedSecs "
                        "FROM GamesStats WHERE GameID = ? ORDER BY UniqueID LIMIT 1",
                        (game_id,),
                    ).fetchone()
                    if stat_row is not None:
                        uid, cur_lp, cur_np, cur_tp = stat_row
                        new_lp = stats_updates.get("LastPlayed") or cur_lp
                        if cur_lp and new_lp and str(cur_lp) > str(new_lp):
                            new_lp = cur_lp
                        new_np = max(int(cur_np or 0), int(stats_updates.get("NumberPlays") or 0))
                        new_tp = max(
                            int(cur_tp or 0), int(stats_updates.get("TimePlayedSecs") or 0)
                        )
                        conn.execute(
                            "UPDATE GamesStats SET LastPlayed = ?, NumberPlays = ?, TimePlayedSecs = ? "
                            "WHERE UniqueID = ?",
                            (new_lp, new_np, new_tp, uid),
                        )
                updated += 1
    finally:
        conn.close()
    return updated, errors


def execute_two_way_media_sync(
    plan: MediaSyncPlan,
    *,
    selected_ids: Sequence[str] | None = None,
    dry_run: bool = False,
    title_sort_style: str = "preserve",
    _allow_posix_hardlink: bool = False,
) -> MediaSyncResult:
    """Execute all (or selected) planned media copies, hardlinks, archives, and metadata updates."""

    result = MediaSyncResult(dry_run=dry_run)
    selected_set = set(selected_ids) if selected_ids is not None else None
    popper_db_items: list[MediaSyncItem] = []
    allow_posix = bool(_allow_posix_hardlink or getattr(plan, "_allow_posix_hardlink", False))
    use_hardlink = bool(
        getattr(plan, "hardlink_active", False)
        or (_allow_posix_hardlink and getattr(plan, "hardlink_media", False))
    )
    req_style = (title_sort_style or "preserve").strip().casefold()
    eff_title_style = (
        req_style
        if req_style in {"library", "strict"}
        else getattr(plan, "title_sort_style", "preserve")
    )

    for item in plan.items:
        if selected_set is not None and item.id not in selected_set:
            result.skipped_count += 1
            continue

        if item.action in {"copy_to_109", "copy_to_popper"}:
            if item.source_path is None or item.dest_path is None:
                result.failed_count += 1
                result.errors.append(
                    {"id": item.id, "error": "Missing source_path or dest_path on sync item"}
                )
                continue

            if dry_run:
                if item.action == "copy_to_109":
                    result.copied_to_109 += 1
                else:
                    result.copied_to_popper += 1
                result.copied_files.append(
                    {
                        "id": item.id,
                        "slot": item.slot,
                        "action": item.action,
                        "source": str(item.source_path),
                        "dest": str(item.dest_path),
                    }
                )
                if plan.archive_superseded and item.superseded_paths:
                    base_archive = item.archive_dir or (
                        plan.dest_tables / REPLACED_MEDIA_DIRNAME / item.table_folder
                    )
                    for old_path in item.superseded_paths:
                        target_dir = (
                            base_archive / "popper" / old_path.parent.name
                            if item.action == "copy_to_popper"
                            else base_archive
                        )
                        result.archived_count += 1
                        result.archived_files.append(
                            {
                                "id": item.id,
                                "original": str(old_path),
                                "archived_to": str(target_dir / old_path.name),
                            }
                        )
                continue

            try:
                if not item.source_path.is_file():
                    raise FileNotFoundError(f"Source media not found: {item.source_path}")
                transfer_status = _atomic_link_or_copy(
                    item.source_path,
                    item.dest_path,
                    use_hardlink=use_hardlink,
                    allow_posix_link=allow_posix,
                )
            except BaseException as exc:
                result.failed_count += 1
                result.errors.append({"id": item.id, "error": str(exc)})
                continue

            if transfer_status == "hardlinked":
                result.hardlinked += 1
            if item.action == "copy_to_109":
                result.copied_to_109 += 1
            else:
                result.copied_to_popper += 1
            result.copied_files.append(
                {
                    "id": item.id,
                    "slot": item.slot,
                    "action": item.action,
                    "transfer": transfer_status,
                    "source": str(item.source_path),
                    "dest": str(item.dest_path),
                }
            )

            if plan.archive_superseded and item.superseded_paths:
                base_archive = item.archive_dir or (
                    plan.dest_tables / REPLACED_MEDIA_DIRNAME / item.table_folder
                )
                for old_path in item.superseded_paths:
                    if not old_path.is_file():
                        continue
                    if old_path.name.casefold() == item.dest_path.name.casefold():
                        try:
                            if old_path.resolve() == item.dest_path.resolve():
                                continue
                        except OSError:
                            pass
                    target_dir = (
                        base_archive / "popper" / old_path.parent.name
                        if item.action == "copy_to_popper"
                        else base_archive
                    )
                    try:
                        target_dir.mkdir(parents=True, exist_ok=True)
                        archived_path = _unique_archive_path(target_dir, old_path.name)
                        shutil.move(str(old_path), str(archived_path))
                        result.archived_count += 1
                        result.archived_files.append(
                            {
                                "id": item.id,
                                "original": str(old_path),
                                "archived_to": str(archived_path),
                            }
                        )
                    except OSError as exc:
                        result.failed_count += 1
                        result.errors.append({"id": item.id, "error": str(exc)})

        elif item.action == "hardlink_dedup":
            if item.source_path is None or item.dest_path is None:
                result.failed_count += 1
                result.errors.append(
                    {"id": item.id, "error": "Missing source_path or dest_path on dedup item"}
                )
                continue
            if dry_run:
                result.dedup_hardlinked += 1
                result.bytes_reclaimed += int(item.size_bytes)
                continue
            try:
                if not item.source_path.is_file():
                    raise FileNotFoundError(f"Popper media not found: {item.source_path}")
                if not item.dest_path.is_file():
                    raise FileNotFoundError(f"VPX 10.9 media not found: {item.dest_path}")
                if os.path.samefile(item.source_path, item.dest_path):
                    result.skipped_count += 1
                    continue
                if not (sys.platform == "win32" or allow_posix):
                    raise OSError("Hardlink deduplication requires Windows NTFS (same drive)")
                if (
                    item.source_path.stat().st_size != item.dest_path.stat().st_size
                    or _sha256_file(item.source_path) != _sha256_file(item.dest_path)
                ):
                    result.skipped_count += 1
                    item.reason = "skipped hardlink dedup: full SHA-256 verification failed (files differ)"
                    continue
                item.dest_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = _temp_sibling_path(item.dest_path)
                try:
                    os.link(item.source_path, tmp)
                    os.replace(tmp, item.dest_path)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
                if not os.path.samefile(item.source_path, item.dest_path):
                    raise OSError("Hardlink verification failed (files do not share inode)")
                result.dedup_hardlinked += 1
                result.bytes_reclaimed += int(item.size_bytes)
                result.copied_files.append(
                    {
                        "id": item.id,
                        "slot": item.slot,
                        "action": item.action,
                        "transfer": "hardlinked",
                        "source": str(item.source_path),
                        "dest": str(item.dest_path),
                    }
                )
            except BaseException as exc:
                result.failed_count += 1
                result.errors.append({"id": item.id, "error": str(exc)})

        elif item.action == "update_info":
            if item.dest_path is None:
                result.failed_count += 1
                result.errors.append({"id": item.id, "error": "Missing .info dest_path"})
                continue
            if dry_run:
                result.metadata_updated_info += 1
                continue
            try:
                merged_text = str(item.metadata_payload.get("merged_text") or "")
                if eff_title_style in {"library", "strict"} and merged_text.strip():
                    try:
                        parsed_doc = json.loads(merged_text)
                        if isinstance(parsed_doc, dict) and isinstance(parsed_doc.get("Info"), dict):
                            cur_title = parsed_doc["Info"].get("Title")
                            if isinstance(cur_title, str) and cur_title.strip():
                                new_title = format_info_title(cur_title, eff_title_style)
                                if new_title and new_title != cur_title:
                                    parsed_doc["Info"]["Title"] = new_title
                                    merged_text = (
                                        json.dumps(parsed_doc, indent=2, ensure_ascii=False) + "\n"
                                    )
                    except (ValueError, TypeError):
                        pass
                _atomic_write_bytes(item.dest_path, merged_text.encode("utf-8"))
                result.metadata_updated_info += 1
            except OSError as exc:
                result.failed_count += 1
                result.errors.append({"id": item.id, "error": str(exc)})

        elif item.action == "update_popper_db":
            if dry_run:
                result.metadata_updated_popper += 1
            else:
                popper_db_items.append(item)

        else:
            result.skipped_count += 1

    if popper_db_items and not dry_run:
        if plan.popper_db is None:
            for it in popper_db_items:
                result.failed_count += 1
                result.errors.append({"id": it.id, "error": "popper_db path not provided"})
        else:
            updated_cnt, db_errors = _apply_popper_db_metadata_updates(
                plan.popper_db, popper_db_items
            )
            result.metadata_updated_popper += updated_cnt
            result.failed_count += len(db_errors)
            result.errors.extend(db_errors)

    return result
