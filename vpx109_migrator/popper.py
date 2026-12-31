"""PinUP Popper database reading, 10.9 emulator import, migration state, and table retirement/restore."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

from .models import (
    DEFAULT_POPPER_DB,
    DEFAULT_POPPER_MEDIA,
    TablePlan,
    _atomic_write_bytes,
    _norm_win_path_key,
    clean_rom_name,
    format_bytes,
    path_size,
    read_text,
    source_key,
)
from .vps import clean_version_prefix, format_info_title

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
    vps_id: str = ""
    tags: list[str] = field(default_factory=list)
    designer: str = ""
    players: int | None = None
    game_type: str = ""
    theme: str = ""
    version: str = ""
    date_file_updated: str = ""
    date_added: str = ""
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


def _parse_popper_datetime(value: object) -> datetime | None:
    """Parse Popper timestamp strings (ISO or common locale dates) into naive ``datetime``."""

    raw = _text(value)
    if not raw:
        return None
    norm = raw.replace("T", " ").strip()
    if norm.endswith("Z"):
        norm = norm[:-1].strip()
    if "." in norm:
        head, tail = norm.split(".", 1)
        tail_parts = tail.split(" ", 1)
        if tail_parts[0].isdigit():
            norm = f"{head} {tail_parts[1]}" if len(tail_parts) > 1 else head
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%Y",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y",
    ):
        try:
            return datetime.strptime(norm, fmt)
        except ValueError:
            continue
    return None


def _is_played_after_added(plays: int, last_played: str, date_added: str) -> bool:
    """Return True when a 10.9 Popper entry has actually been played after being added.

    Distinguishes real 10.9 play sessions from historical 10.8 play counts carried
    over during retirement or metadata sync. Requires a valid ``last_played``
    timestamp, and when ``date_added`` is present requires ``last_played > date_added``.
    """

    if plays <= 0:
        return False
    played_dt = _parse_popper_datetime(last_played)
    if played_dt is None:
        return False
    added_dt = _parse_popper_datetime(date_added)
    if added_dt is None:
        return True
    return played_dt > added_dt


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
        col_webgameid = "g.WEBGameID" if "webgameid" in game_cols else "''"
        col_datefileupd = "g.DateFileUpdated" if "datefileupdated" in game_cols else "''"
        col_dateadded = "g.DateAdded" if "dateadded" in game_cols else "''"
        for group_idx, emu_ids in enumerate(emu_groups):
            placeholders = ",".join("?" for _ in emu_ids)
            query = f"""
                SELECT g.GameFileName, g.GameDisplay, g.ROM, g.GameYear, g.Manufact,
                       g.Author, g.IPDBNum, g.TAGS, g.DesignedBy, g.CUSTOM2,
                       g.NumPlayers, g.GameType, g.GameTheme, g.GAMEVER,
                       MAX(s.LastPlayed), SUM(s.NumberPlays), SUM(s.TimePlayedSecs),
                       g.GameName, {col_altrun}, {col_altexe}, {col_launchvar}, {col_gkeep},
                       {col_webgameid}, {col_datefileupd}, {col_dateadded}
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
                    rom=clean_rom_name(_text(row[2])),
                    game_name=_text(row[17]),
                    display=_text(row[1]),
                    year=_positive_int(row[3]),
                    manufacturer=_text(row[4]),
                    authors=_csv_list(row[5]),
                    ipdb=_text(row[6]),
                    vps_id=_text(row[22]),
                    tags=_csv_list(row[7]),
                    designer=designer,
                    players=_positive_int(row[10]),
                    game_type=_text(row[11]),
                    theme=_text(row[12]),
                    version=_text(row[13]),
                    date_file_updated=_popper_time(row[23]),
                    date_added=_popper_time(row[24]),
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
                            vps_id=record.vps_id or prev.vps_id,
                            tags=list(dict.fromkeys([*prev.tags, *record.tags])),
                            designer=record.designer or prev.designer,
                            players=record.players if record.players is not None else prev.players,
                            game_type=record.game_type or prev.game_type,
                            theme=record.theme or prev.theme,
                            version=record.version or prev.version,
                            date_file_updated=record.date_file_updated or prev.date_file_updated,
                            date_added=record.date_added or prev.date_added,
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


def build_table_info(
    record: PopperRecord | None,
    stem: str,
    rom: str | None,
    *,
    title_sort_style: str = "preserve",
) -> str:
    """JSON ``.info`` document. The ``VPX`` block is left out for Visual Pinball to fill."""

    raw_title = record.display if record and record.display else stem
    formatted_title = format_info_title(raw_title, title_sort_style) or raw_title
    info: dict[str, object] = {"Title": formatted_title}
    if record is not None:
        if record.authors:
            info["Authors"] = record.authors
        if record.manufacturer:
            info["Manufacturer"] = record.manufacturer
        if record.year is not None:
            info["Year"] = record.year
        if record.vps_id:
            info["VPSId"] = record.vps_id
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
            info["Version"] = clean_version_prefix(record.version)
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
    *,
    title_sort_style: str = "preserve",
) -> tuple[str, bool]:
    """Merge Popper metadata and play stats into an existing ``.info`` JSON document.

    Preserves VPX-owned sections (such as ``VPX``) and any user-added keys.
    Returns ``(merged_json_text, changed)``.
    """

    fresh_doc = json.loads(
        build_table_info(record, stem, rom, title_sort_style=title_sort_style)
    )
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

    style_norm = (title_sort_style or "preserve").strip().casefold()
    if style_norm in {"library", "strict"}:
        existing_title = info_block.get("Title")
        if isinstance(existing_title, str) and existing_title.strip():
            reformatted = format_info_title(existing_title, style_norm)
            if reformatted:
                info_block["Title"] = reformatted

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
    '\r\n'
    'SET "VPXARGS="\r\n'
    'SET "ALT_PATCH="\r\n'
    'IF /I "[ALTMODE]"=="backglass" SET "ALT_PATCH=Plugin.PUP=0"\r\n'
    'IF /I "[ALTMODE]"=="origsound" SET "ALT_PATCH=Plugin.AltSound=0;Plugin.PUP=0"\r\n'
    'IF /I "[ALTMODE]"=="altsound"  SET "ALT_PATCH=Plugin.AltSound=1"\r\n'
    '\r\n'
    'IF NOT DEFINED ALT_PATCH GOTO :LAUNCH\r\n'
    '\r\n'
    'SET "VPX_FILE=[GAMEFULLNAME]"\r\n'
    'SET "ALT_INI=%TEMP%\\VPinballX_altmode_table.ini"\r\n'
    '\r\n'
    '''powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$src=[System.IO.Path]::ChangeExtension($env:VPX_FILE,'.ini'); $dst=$env:ALT_INI; $lines=if(Test-Path -LiteralPath $src){[System.IO.File]::ReadAllLines($src)}else{@()}; foreach($kv in ($env:ALT_PATCH -split ';')){ $s,$v=$kv -split '='; $hdr='['+$s+']'; $in=$false; $sec=$false; $done=$false; $out=@(); foreach($l in $lines){ $t=$l.Trim(); if($t -match '^\\[.*\\]$'){ if($in -and -not $done){ $out+=('Enable = '+$v); $done=$true }; $in=($t -ieq $hdr); if($in){ $sec=$true }; $out+=$l } elseif($in -and $t -match '^Enable\\s*='){ $out+=('Enable = '+$v); $done=$true } else { $out+=$l } }; if($in -and -not $done){ $out+=('Enable = '+$v); $done=$true }; if(-not $sec){ $out+=''; $out+=$hdr; $out+=('Enable = '+$v) }; $lines=$out }; [System.IO.File]::WriteAllLines($dst, [string[]]$lines, [System.Text.UTF8Encoding]::new($false))"'''
    '\r\n'
    '\r\n'
    'IF EXIST "%ALT_INI%" SET VPXARGS=-TableIni "%ALT_INI%"\r\n'
    '\r\n'
    ':LAUNCH\r\n'
    'START /min "" VPinballX_BGFX64.exe %VPXARGS% -play "[GAMEFULLNAME]"\r\n'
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


POPPER_BACKUP_DIRNAME = "_vpx109_db_backups"
POPPER_BACKUP_COOLDOWN_SECONDS = 15 * 60
POPPER_BACKUP_KEEP_RECENT = 5
POPPER_BACKUP_KEEP_DAYS = 7

_POPPER_BACKUP_STAMP_RE = re.compile(r"\.bak-(\d{8})-(\d{6})(?:-(\d+))?$", re.IGNORECASE)


def _sha256_file(path: Path) -> str:
    """Hash *path*, normalizing SQLite's page-1 commit counter bytes so ``sqlite3.backup()`` matches."""

    h = hashlib.sha256()
    with path.open("rb") as fh:
        first = fh.read(1024 * 1024)
        if not first:
            return h.hexdigest()
        if len(first) >= 100 and first[:16] == b"SQLite format 3\x00":
            hdr = bytearray(first[:100])
            hdr[24:28] = b"\x00\x00\x00\x00"  # file change counter
            hdr[92:100] = b"\x00" * 8  # version-valid-for + sqlite version
            h.update(hdr)
            h.update(first[100:])
        else:
            h.update(first)
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _popper_backup_sort_key(path: Path) -> tuple[float, int, str]:
    m = _POPPER_BACKUP_STAMP_RE.search(path.name)
    if m:
        try:
            dt = datetime.strptime(f"{m.group(1)}-{m.group(2)}", "%Y%m%d-%H%M%S")
            seq = int(m.group(3) or 0)
            return (dt.timestamp(), seq, path.name.casefold())
        except ValueError:
            pass
    try:
        mt = float(path.stat().st_mtime)
    except OSError:
        mt = 0.0
    return (mt, 0, path.name.casefold())


def _popper_backup_day(path: Path) -> date | None:
    m = _POPPER_BACKUP_STAMP_RE.search(path.name)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y%m%d").date()
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).date()
    except OSError:
        return None


def _sweep_legacy_popper_backups(db_path: Path, backup_dir: Path) -> list[Path]:
    """Move legacy ``PUPDatabase.db.bak-*`` files from *db_path.parent* into *backup_dir*."""

    prefix_cf = f"{db_path.name}.bak-".casefold()
    moved: list[Path] = []
    try:
        entries = list(db_path.parent.iterdir())
    except OSError:
        return moved
    for entry in entries:
        if not entry.is_file() or not entry.name.casefold().startswith(prefix_cf):
            continue
        target = backup_dir / entry.name
        counter = 1
        while target.exists():
            target = backup_dir / f"{entry.name}-{counter}"
            counter += 1
        try:
            shutil.move(str(entry), str(target))
            moved.append(target)
        except OSError:
            pass
    return moved


def _list_popper_backups(db_path: Path, backup_dir: Path) -> list[Path]:
    prefix_cf = f"{db_path.name}.bak-".casefold()
    if not backup_dir.is_dir():
        return []
    found: list[Path] = []
    try:
        for entry in backup_dir.iterdir():
            if entry.is_file() and entry.name.casefold().startswith(prefix_cf):
                found.append(entry)
    except OSError:
        return []
    found.sort(key=_popper_backup_sort_key, reverse=True)
    return found


def _prune_popper_backups(
    db_path: Path,
    backup_dir: Path,
    *,
    keep_recent: int = POPPER_BACKUP_KEEP_RECENT,
    keep_days: int = POPPER_BACKUP_KEEP_DAYS,
    pinned: Path | None = None,
) -> int:
    """Keep *keep_recent* newest backups plus 1 daily backup for the last *keep_days* days."""

    backups = _list_popper_backups(db_path, backup_dir)
    if not backups:
        return 0
    keep_set: set[Path] = set()
    if pinned is not None:
        keep_set.add(pinned)
    n_recent = max(1, int(keep_recent))
    for p in backups[:n_recent]:
        keep_set.add(p)

    n_days = max(0, int(keep_days))
    if n_days > 0:
        today = date.today()
        cutoff = today - timedelta(days=n_days - 1)
        kept_days: set[date] = set()
        for p in backups:
            d = _popper_backup_day(p)
            if d is None or d < cutoff:
                continue
            if d not in kept_days:
                keep_set.add(p)
                kept_days.add(d)

    removed = 0
    for p in backups:
        if p in keep_set:
            continue
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def backup_popper_db(
    db_path: Path,
    *,
    force: bool = False,
    cooldown_seconds: float = POPPER_BACKUP_COOLDOWN_SECONDS,
    keep_recent: int = POPPER_BACKUP_KEEP_RECENT,
    keep_days: int = POPPER_BACKUP_KEEP_DAYS,
) -> Path:
    """Create or reuse a consistent SQLite backup of ``PUPDatabase.db`` in ``_vpx109_db_backups/``.

    - Stores backups in ``<db_dir>/_vpx109_db_backups/`` and sweeps legacy root
      ``PUPDatabase.db.bak-*`` clutter into that folder automatically.
    - Deduplicates if the newest backup is byte-identical to ``db_path``.
    - Coalesces routine writes within *cooldown_seconds* (default 15 minutes) unless
      ``force=True`` (used before destructive/structural operations).
    - Prunes old backups using rolling retention (*keep_recent* newest + 1/day for *keep_days*).
    """

    if not db_path.is_file():
        raise FileNotFoundError(f"Popper database not found: {db_path}")

    backup_dir = db_path.parent / POPPER_BACKUP_DIRNAME
    backup_dir.mkdir(parents=True, exist_ok=True)
    _sweep_legacy_popper_backups(db_path, backup_dir)

    existing = _list_popper_backups(db_path, backup_dir)
    if existing:
        newest = existing[0]
        try:
            db_st = db_path.stat()
            bak_st = newest.stat()
            same_bytes = (
                db_st.st_size == bak_st.st_size
                and _sha256_file(db_path) == _sha256_file(newest)
            )
            if same_bytes:
                _prune_popper_backups(
                    db_path,
                    backup_dir,
                    keep_recent=keep_recent,
                    keep_days=keep_days,
                    pinned=newest,
                )
                return newest
            if (
                not force
                and cooldown_seconds > 0
                and (time.time() - float(bak_st.st_mtime)) < float(cooldown_seconds)
            ):
                _prune_popper_backups(
                    db_path,
                    backup_dir,
                    keep_recent=keep_recent,
                    keep_days=keep_days,
                    pinned=newest,
                )
                return newest
        except OSError:
            pass

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = backup_dir / f"{db_path.name}.bak-{stamp}"
    counter = 1
    while backup_path.exists():
        backup_path = backup_dir / f"{db_path.name}.bak-{stamp}-{counter}"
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

    _prune_popper_backups(
        db_path,
        backup_dir,
        keep_recent=keep_recent,
        keep_days=keep_days,
        pinned=backup_path,
    )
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
    date_added: str = ""
    played_in_109: bool = False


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
    *,
    emu109_name: str | None = None,
) -> PopperTransitionSnapshot:
    """Read-only snapshot of 10.8 vs 10.9 games and play stats in ``PUPDatabase.db``."""

    snap = PopperTransitionSnapshot()
    if database is None or not database.is_file():
        return snap
    eff_emu_name = (emu109_name or "").strip() or emu_name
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
        emu109, legacy = _find_vpx_emulators(conn, dest_tables, emu_name=eff_emu_name)
        if emu109 is not None:
            snap.emu109_id, snap.emu109_name = emu109
        snap.legacy_emu_ids = [eid for eid, _ in legacy]
        has_stats = _db_has_table(conn, "GamesStats")
        game_cols_cf = {c.casefold() for c in _db_table_columns(conn, "Games")}
        date_added_sql = "COALESCE(g.DateAdded, '')" if "dateadded" in game_cols_cf else "''"

        def _load_for_emus(emu_ids: list[int]) -> dict[str, PopperGameStatus]:
            if not emu_ids:
                return {}
            ph = ",".join("?" for _ in emu_ids)
            if has_stats:
                q = (
                    f"SELECT g.GameID, g.EMUID, g.GameName, g.GameFileName, "
                    f"COALESCE(SUM(s.NumberPlays), 0), COALESCE(MAX(s.LastPlayed), ''), "
                    f"COALESCE(SUM(s.TimePlayedSecs), 0), {date_added_sql} "
                    f"FROM Games g LEFT JOIN GamesStats s ON s.GameID = g.GameID "
                    f"WHERE g.EMUID IN ({ph}) GROUP BY g.GameID"
                )
            else:
                q = (
                    f"SELECT g.GameID, g.EMUID, g.GameName, g.GameFileName, 0, '', 0, {date_added_sql} "
                    f"FROM Games g WHERE g.EMUID IN ({ph})"
                )
            out: dict[str, PopperGameStatus] = {}
            for gid, eid, gname, gfile, plays, last_p, secs, added_raw in conn.execute(q, emu_ids):
                fn = _text(gfile)
                if not fn:
                    continue
                plays_int = int(plays or 0)
                last_norm = _popper_time(last_p) or _text(last_p)
                added_norm = _popper_time(added_raw) or _text(added_raw)
                st = PopperGameStatus(
                    game_id=int(gid),
                    emuid=int(eid),
                    game_name=_text(gname),
                    game_filename=fn,
                    plays=plays_int,
                    last_played=last_norm,
                    time_secs=int(secs or 0),
                    date_added=added_norm,
                    played_in_109=_is_played_after_added(plays_int, last_norm, added_norm),
                )
                norm_p = Path(fn.replace("\\", "/"))
                base = norm_p.name.casefold()
                out[base] = st
                out[norm_p.stem.casefold()] = st
                parent_name = norm_p.parent.name.strip()
                if parent_name and parent_name != ".":
                    out.setdefault(parent_name.casefold(), st)
                if st.game_name:
                    out.setdefault(st.game_name.casefold(), st)
            return out

        if snap.emu109_id is not None:
            snap.games_109 = _load_for_emus([snap.emu109_id])
        if snap.legacy_emu_ids:
            snap.games_108 = _load_for_emus(snap.legacy_emu_ids)
        # Also ignore any 10.9 entry whose LastPlayed is not strictly newer than its 10.8 counterpart
        if snap.games_109 and snap.games_108:
            seen_ids: set[int] = set()
            for key, g109 in snap.games_109.items():
                if g109.game_id in seen_ids or not g109.played_in_109:
                    continue
                g108 = snap.games_108.get(key)
                if g108 is not None and g108.last_played:
                    dt_109 = _parse_popper_datetime(g109.last_played)
                    dt_108 = _parse_popper_datetime(g108.last_played)
                    if dt_109 is not None and dt_108 is not None and dt_109 <= dt_108:
                        g109.played_in_109 = False
                seen_ids.add(g109.game_id)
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
                    "Setup if needed, e.g. scripts/vpx109_altmode_launch.bat using -TableIni with [Plugin.PUP] Enable=0; "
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

    backup_path = backup_popper_db(database, force=True)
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
                    vpx_stem_fallback = Path(item.vpx_name.replace("\\", "/")).stem or item.stem
                    for col in game_cols:
                        cl = col.casefold()
                        if cl == "gameid":
                            continue
                        if cl == "gamename":
                            gvals[col] = vpx_stem_fallback
                        elif cl == "gamedisplay":
                            gvals[col] = item.stem
                        elif cl == "visible":
                            gvals[col] = 1
                        elif cl == "rom":
                            gvals[col] = (tplan.rom or "") if tplan else ""
                        elif cl in {"mediasearch", "launchcustomvar", "ipdbnum"}:
                            gvals[col] = ""
                        elif cl == "datefileupdated":
                            gvals[col] = now_str
                        elif cl in {"gameyear", "numplayers"}:
                            gvals[col] = 0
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


def update_popper_109_launch_script(
    database: Path,
    *,
    dest_tables: Path | None = None,
    emu_name: str = DEFAULT_POPPER_109_EMU_NAME,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Upgrade an existing VPX 10.9 Popper emulator's ``LaunchScript`` to the ``[ALTMODE]`` script."""

    if not database.is_file():
        raise ValueError(f"Popper database not found: {database}")

    try:
        ro_conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        ro_conn = sqlite3.connect(str(database))
    try:
        if not _db_has_table(ro_conn, "Emulators"):
            raise ValueError("Database does not contain PinUP Popper Emulators table.")
        emu109, _ = _find_vpx_emulators(ro_conn, dest_tables, emu_name=emu_name)
        if emu109 is None:
            raise ValueError("Visual Pinball X 10.9 emulator not found in PUPDatabase.db.")
        emu_id, emu_label = emu109
        emu_cols = {c.casefold(): c for c in _db_table_columns(ro_conn, "Emulators")}
        ls_col = emu_cols.get("launchscript")
        if ls_col is None:
            raise ValueError("Emulators table is missing LaunchScript column.")
        row = ro_conn.execute(
            f'SELECT "{ls_col}" FROM Emulators WHERE EMUID = ?',
            (emu_id,),
        ).fetchone()
        cur_script = str(row[0] or "") if row else ""
    finally:
        ro_conn.close()

    already_up_to_date = "-TableIni" in cur_script and "Plugin.PUP=0" in cur_script
    if dry_run or already_up_to_date:
        return {
            "updated": False,
            "already_up_to_date": already_up_to_date,
            "emu_id": emu_id,
            "emu_name": emu_label,
            "script": VPX109_POPPER_LAUNCH_SCRIPT,
            "backup_path": "",
        }

    running = is_popper_running()
    if running:
        raise RuntimeError(
            f"Close PinUP Popper before modifying PUPDatabase.db (running: {', '.join(running)})."
        )

    backup_path = backup_popper_db(database, force=True)
    conn = sqlite3.connect(str(database))
    try:
        with conn:
            conn.execute(
                f'UPDATE Emulators SET "{ls_col}" = ? WHERE EMUID = ?',
                (VPX109_POPPER_LAUNCH_SCRIPT, emu_id),
            )
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).casefold() != "ok":
            raise RuntimeError(f"SQLite integrity check failed after write: {integrity}")
    finally:
        conn.close()

    return {
        "updated": True,
        "already_up_to_date": False,
        "emu_id": emu_id,
        "emu_name": emu_label,
        "script": VPX109_POPPER_LAUNCH_SCRIPT,
        "backup_path": str(backup_path),
    }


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


def load_custom_dmd_presets(dest_tables: Path | None) -> list[dict[str, Any]]:
    """Load user-saved custom DMD presets stored in ``migration_state.json``."""

    if dest_tables is None:
        return []
    path = migration_state_path(dest_tables)
    if not path.is_file():
        return []
    try:
        raw = json.loads(read_text(path))
    except (OSError, ValueError):
        return []
    items = raw.get("custom_dmd_presets") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        rect = item.get("rect")
        canvas = item.get("canvas")
        norm = item.get("norm")
        if not label or not (isinstance(rect, list) and len(rect) == 4):
            continue
        if not (isinstance(canvas, list) and len(canvas) == 2 and int(canvas[0]) > 0 and int(canvas[1]) > 0):
            canvas = [1920, 1080]
        if not (isinstance(norm, list) and len(norm) == 4):
            cw, ch = float(canvas[0]), float(canvas[1])
            norm = [
                round(int(rect[0]) / cw, 4),
                round(int(rect[1]) / ch, 4),
                round(int(rect[2]) / cw, 4),
                round(int(rect[3]) / ch, 4),
            ]
        scope = str(item.get("scope") or "scoreview").strip().casefold()
        if scope not in {"scoreview", "b2s"}:
            scope = "scoreview"
        out.append(
            {
                "id": str(item.get("id") or f"custom-{len(out) + 1}"),
                "label": label,
                "scope": scope,
                "canvas": [int(canvas[0]), int(canvas[1])],
                "rect": [int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])],
                "norm": [float(norm[0]), float(norm[1]), float(norm[2]), float(norm[3])],
            }
        )
    return out


def save_migration_state(
    dest_tables: Path,
    state: dict[str, dict[str, str]],
    *,
    last_options: dict[str, Any] | None = None,
    custom_dmd_presets: list[dict[str, Any]] | None = None,
) -> Path:
    path = migration_state_path(dest_tables)
    opts = load_last_scan_options(dest_tables) if last_options is None else dict(last_options)
    presets = load_custom_dmd_presets(dest_tables) if custom_dmd_presets is None else list(custom_dmd_presets)
    # Never persist sensitive keys (e.g. user-supplied PAC key) into migration_state.json
    for secret_k in ("pac_key", "vni.key", "vni_key"):
        opts.pop(secret_k, None)
    payload: dict[str, Any] = {
        "version": 1,
        "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tables": state,
    }
    if opts:
        payload["last_options"] = opts
    if presets:
        payload["custom_dmd_presets"] = presets
    _atomic_write_bytes(path, (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return path


def save_custom_dmd_presets(dest_tables: Path, presets: list[dict[str, Any]]) -> Path:
    """Persist user-saved custom DMD presets in ``migration_state.json``."""

    state = load_migration_state(dest_tables)
    return save_migration_state(dest_tables, state, custom_dmd_presets=presets)


def save_last_scan_options(dest_tables: Path, options: dict[str, Any]) -> Path:
    """Persist last-used scan options in ``migration_state.json`` alongside per-table verification state."""

    state = load_migration_state(dest_tables)
    cleaned = dict(options)
    # Never stick one-shot destructive display overwrite across sessions
    cleaned.pop("force_dmd_ini", None)
    return save_migration_state(dest_tables, state, last_options=cleaned)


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
    note: str = ""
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


def _find_nonempty_vpx_in_dir(
    folder: Path, preferred_name: str
) -> tuple[Path | None, bool]:
    """Return ``(vpx_path, found_empty_only)`` for a VPX 10.9 table folder.

    Checks ``preferred_name`` first, then falls back to any top-level ``.vpx`` file
    inside ``folder`` (supporting tables upgraded in 10.9 to a new ``.vpx`` filename).
    """

    if not folder.is_dir():
        return None, False
    found_empty = False
    direct = folder / preferred_name
    if direct.is_file():
        try:
            if direct.stat().st_size > 0:
                return direct, False
            found_empty = True
        except OSError:
            pass
    pref_cf = preferred_name.casefold()
    candidates: list[Path] = []
    try:
        for child in folder.iterdir():
            if not child.is_file() or child.suffix.casefold() != ".vpx":
                continue
            try:
                sz = child.stat().st_size
            except OSError:
                continue
            if sz > 0:
                if child.name.casefold() == pref_cf:
                    return child, False
                candidates.append(child)
            else:
                found_empty = True
    except OSError:
        pass
    if candidates:
        candidates.sort(key=lambda p: p.name.casefold())
        return candidates[0], False
    return None, found_empty


def _resolve_109_dest_for_retire(
    plan: TablePlan,
    dest_root: Path,
    dir_by_cf: dict[str, Path],
    folder_by_vpx_cf: dict[str, tuple[Path, Path]],
    snap: PopperTransitionSnapshot,
) -> tuple[Path | None, Path | None, bool]:
    """Locate the migrated/upgraded/renamed 10.9 folder and ``.vpx`` for a 10.8 ``TablePlan``.

    Returns ``(resolved_dir, resolved_vpx, found_empty_only)``.
    """

    found_empty = False

    # 1. Exact destination folder (handles in-place .vpx upgrades with new name or new size)
    vpx_hit, emp = _find_nonempty_vpx_in_dir(plan.dest_dir, plan.vpx.name)
    if vpx_hit is not None:
        return plan.dest_dir, vpx_hit, False
    found_empty = found_empty or emp

    # 2. Renamed folder via Library Sort / Strict A-Z / case variant
    cand_dir_names = [plan.stem]
    try:
        from .vps import format_info_title

        cand_dir_names.append(format_info_title(plan.stem, "library"))
        cand_dir_names.append(format_info_title(plan.stem, "strict"))
    except Exception:
        pass
    seen_cf: set[str] = set()
    for cand_name in cand_dir_names:
        cf = (cand_name or "").strip().casefold()
        if not cf or cf in seen_cf:
            continue
        seen_cf.add(cf)
        folder = dir_by_cf.get(cf)
        if folder is not None and folder != plan.dest_dir:
            vpx_hit, emp = _find_nonempty_vpx_in_dir(folder, plan.vpx.name)
            if vpx_hit is not None:
                return folder, vpx_hit, False
            found_empty = found_empty or emp

    # 3. Folder renamed/normalized to a new title while keeping the original .vpx filename
    by_vpx = folder_by_vpx_cf.get(plan.vpx.name.casefold())
    if by_vpx is not None:
        return by_vpx[0], by_vpx[1], False

    # 4. Popper 10.9 entry pointing to a renamed/upgraded 10.9 path
    g109_hint = (
        snap.games_109.get(plan.vpx.name.casefold())
        or snap.games_109.get(plan.stem.casefold())
    )
    if g109_hint is not None and g109_hint.game_filename:
        rel_p = Path(g109_hint.game_filename.replace("\\", "/"))
        hint_vpx = dest_root / rel_p
        if hint_vpx.is_file():
            try:
                if hint_vpx.stat().st_size > 0:
                    return hint_vpx.parent, hint_vpx, False
                found_empty = True
            except OSError:
                pass
        elif hint_vpx.parent.is_dir():
            vpx_hit, emp = _find_nonempty_vpx_in_dir(hint_vpx.parent, plan.vpx.name)
            if vpx_hit is not None:
                return hint_vpx.parent, vpx_hit, False
            found_empty = found_empty or emp

    # 5. Folder was both renamed AND later upgraded (original .vpx moved into _archive/)
    vpx_name_cf = plan.vpx.name.casefold()
    for folder in dir_by_cf.values():
        arch_dir = folder / "_archive"
        if not arch_dir.is_dir():
            continue
        matched_archive = False
        try:
            for item in arch_dir.iterdir():
                if not item.is_file():
                    continue
                nm_cf = item.name.casefold()
                if nm_cf == vpx_name_cf or nm_cf.endswith("_" + vpx_name_cf):
                    matched_archive = True
                    break
        except OSError:
            continue
        if matched_archive:
            vpx_hit, emp = _find_nonempty_vpx_in_dir(folder, plan.vpx.name)
            if vpx_hit is not None:
                return folder, vpx_hit, False
            found_empty = found_empty or emp

    return None, None, found_empty


def plan_retire_tables(
    stems: Sequence[str],
    all_plans: Sequence[TablePlan],
    cabinet: "Cabinet",
    *,
    popper_db: Path | None = None,
    staging_root: Path | None = None,
    retire_popper_db: bool = True,
    retire_pupvideos: bool = True,
    require_popper_109: bool = True,
) -> RetirePlan:
    """Plan safe retirement of verified tables from 10.8 into a reversible staging folder.

    Recomputes shared-asset reference counts against *only* the remaining unretired 10.8
    tables, never touches ``POPMedia`` or shared ``VPReg.stg``, and verifies every table
    has a valid non-empty 10.9 ``.vpx`` copy (including tables upgraded to a newer
    ``.vpx`` or renamed in 10.9) before allowing retirement.
    """

    target_set = {s.casefold() for s in stems}
    resolved_staging = staging_root or default_retire_staging_root(cabinet.vpx_root)
    snap = load_popper_109_status(popper_db, cabinet.dest) if popper_db else PopperTransitionSnapshot()

    # Build a fast one-level index of 10.9 destination table folders so upgraded/renamed
    # 10.9 tables are recognized cleanly when retiring their 10.8 originals.
    dir_by_cf: dict[str, Path] = {}
    folder_by_vpx_cf: dict[str, tuple[Path, Path]] = {}
    if cabinet.dest.is_dir():
        try:
            for child in cabinet.dest.iterdir():
                if not child.is_dir():
                    continue
                dir_by_cf[child.name.casefold()] = child
                try:
                    for sub in child.iterdir():
                        if sub.is_file() and sub.suffix.casefold() == ".vpx":
                            try:
                                if sub.stat().st_size > 0:
                                    folder_by_vpx_cf.setdefault(sub.name.casefold(), (child, sub))
                            except OSError:
                                pass
                except OSError:
                    pass
        except OSError:
            pass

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
        resolved_dir, dest_vpx, found_empty = _resolve_109_dest_for_retire(
            plan, cabinet.dest, dir_by_cf, folder_by_vpx_cf, snap
        )
        if resolved_dir is None or dest_vpx is None:
            reason = (
                "10.9 table file is empty (0 B); verify migration first"
                if found_empty
                else "10.9 table file missing in destination; migrate first"
            )
            items.append(
                RetireTablePlan(
                    stem=plan.stem,
                    eligible=False,
                    reason=reason,
                )
            )
            continue

        folder_changed = resolved_dir.name.casefold() != plan.dest_dir.name.casefold()
        vpx_name_changed = dest_vpx.name.casefold() != plan.vpx.name.casefold()
        vpx_size_changed = False
        if plan.vpx.is_file():
            try:
                vpx_size_changed = dest_vpx.stat().st_size != plan.vpx.stat().st_size
            except OSError:
                vpx_size_changed = False
        is_upgraded_or_renamed = folder_changed or vpx_name_changed or vpx_size_changed
        note = ""
        if folder_changed and vpx_name_changed:
            note = f"Upgraded/renamed in 10.9: {resolved_dir.name}/{dest_vpx.name}"
        elif folder_changed:
            note = f"Renamed in 10.9: {resolved_dir.name}"
        elif vpx_name_changed:
            note = f"Upgraded in 10.9: {dest_vpx.name}"
        elif vpx_size_changed:
            note = "Upgraded in 10.9 (updated .vpx)"

        # When the 10.9 table has NOT been upgraded/renamed, verify that required ROMs
        # arrived (still allowing ROM swaps/aliases if any .zip is present in pinmame/roms).
        if not is_upgraded_or_renamed:
            roms_dir = resolved_dir / "pinmame" / "roms"
            has_any_rom_zip = roms_dir.is_dir() and any(
                p.is_file() and p.suffix.casefold() == ".zip" for p in roms_dir.iterdir()
            )
            missing_roms = [
                tr.dest.name
                for tr in plan.transfers
                if tr.kind == "rom"
                and tr.action not in {"UPDATE", "REMOVE"}
                and not tr.dest.exists()
                and not has_any_rom_zip
            ]
            if missing_roms:
                items.append(
                    RetireTablePlan(
                        stem=plan.stem,
                        eligible=False,
                        reason=f"10.9 folder is missing {len(missing_roms)} migrated ROM(s) (e.g. {missing_roms[0]})",
                    )
                )
                continue

        base_cf = plan.vpx.name.casefold()
        g108 = snap.games_108.get(base_cf) or snap.games_108.get(plan.stem.casefold())
        g109 = None
        for key109 in (
            dest_vpx.name.casefold(),
            dest_vpx.stem.casefold(),
            resolved_dir.name.casefold(),
            base_cf,
            plan.stem.casefold(),
        ):
            g109 = snap.games_109.get(key109)
            if g109 is not None:
                break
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
            if tr.kind == "pup":
                if not retire_pupvideos:
                    continue
                pup_dest_109 = tr.dest if tr.dest.is_dir() else (resolved_dir / "pupvideos" / tr.dest.name)
                if not pup_dest_109.is_dir() or not any(p.is_file() for p in pup_dest_109.rglob("*")):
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
                note=note,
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
    retire_pupvideos: bool = True,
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
        retire_pupvideos=retire_pupvideos,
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
        retire_plan.db_backup_path = backup_popper_db(popper_db, force=True)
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
        db_backup = backup_popper_db(resolved_db, force=True)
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


def list_popper_playlists(database: Path | None) -> list[dict[str, Any]]:
    """Return non-SQL static PinUP Popper playlists ``[{id, name, visible}]`` (read-only)."""
    if database is None or not database.is_file():
        return []
    try:
        conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        try:
            conn = sqlite3.connect(str(database))
        except sqlite3.Error:
            return []
    try:
        if not _db_has_table(conn, "PlayLists"):
            return []
        cols = {c.casefold(): c for c in _db_table_columns(conn, "PlayLists")}
        id_col = cols.get("playid")
        name_col = cols.get("playname")
        if not id_col or not name_col:
            return []
        sql_col = cols.get("issqlplay")
        vis_col = cols.get("visible")
        sel = f'"{id_col}", "{name_col}", ' + (f'"{sql_col}"' if sql_col else "0") + ", " + (f'"{vis_col}"' if vis_col else "1")
        out: list[dict[str, Any]] = []
        for pid, pname, is_sql, vis in conn.execute(f"SELECT {sel} FROM PlayLists ORDER BY \"{name_col}\" COLLATE NOCASE"):
            if int(is_sql or 0) != 0:
                continue
            name = _text(pname)
            if name:
                out.append({"id": int(pid), "name": name, "visible": bool(int(vis if vis is not None else 1))})
        return out
    except sqlite3.Error:
        return []
    finally:
        conn.close()


_POPPER_FILL_BLANK_METADATA_COLS = frozenset(
    {
        "gamedisplay",
        "author",
        "manufact",
        "gameyear",
        "ipdbnum",
        "gametype",
        "gametheme",
        "numplayers",
        "designedby",
    }
)


def _is_db_blank(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return val == 0
    s = str(val).strip()
    return not s or s == "0"


def _popper_vpx_stem(vpx_filename: str, fallback: str = "") -> str:
    """Return the PinUP Popper ``GameName`` stem for a ``.vpx`` filename.

    PinUP Popper's Games Manager and Media Manager expect ``Games.GameName``
    to equal the base filename stem of ``Games.GameFileName`` (without subfolder
    or ``.vpx`` extension). When they diverge, Popper's Media Manager downloads
    files named after ``GameFileName``'s stem while displaying media matched
    against ``GameName``, causing downloaded media to appear unsaved.
    """
    raw = str(vpx_filename or "").replace("\\", "/").strip()
    if raw:
        name = raw.rsplit("/", 1)[-1].strip()
        stem = Path(name).stem.strip()
        if stem:
            return stem
    return str(fallback or "").strip()


def _popper_media_suffix_after_gamename(filename: str, game_name: str) -> str | None:
    """If *filename* belongs to Popper *game_name*, return the suffix after *game_name*.

    Matches PinUP Popper's filename convention (exact ``<GameName>.<ext>``,
    multi-asset ``<GameName>01.<ext>``, or screen-tagged ``<GameName>(Screen).<ext>``),
    case-insensitively.
    """
    gn = str(game_name or "").strip()
    if not gn or not filename:
        return None
    if len(filename) <= len(gn) or filename[: len(gn)].casefold() != gn.casefold():
        return None
    tail = filename[len(gn) :]
    if re.fullmatch(r"\d{0,2}(?:\([^)]*\))?\.[A-Za-z0-9]+", tail):
        return tail
    return None


def _resolve_emu_dir_media(
    conn: sqlite3.Connection,
    emu109_id: int | None,
    explicit_media: Path | None = None,
) -> Path | None:
    """Resolve the active PinUP Popper ``POPMedia`` directory for the 10.9 emulator."""
    if explicit_media is not None:
        p = Path(explicit_media)
        if p.is_dir():
            return p
    if emu109_id is not None and _db_has_table(conn, "Emulators"):
        emu_cols = {c.casefold(): c for c in _db_table_columns(conn, "Emulators")}
        dm_col = emu_cols.get("dirmedia")
        if dm_col:
            row = conn.execute(
                f'SELECT "{dm_col}" FROM Emulators WHERE EMUID = ?',
                (emu109_id,),
            ).fetchone()
            if row and _text(row[0]):
                p = Path(_text(row[0]))
                if p.is_dir():
                    return p
    return None


def _other_games_use_gamename(
    conn: sqlite3.Connection,
    old_game_name: str,
    exclude_game_ids: Sequence[int],
) -> bool:
    """Return True if any other ``Games`` row (e.g. unretired 10.8) still uses *old_game_name*."""
    gn = str(old_game_name or "").strip()
    if not gn:
        return False
    game_cols = {c.casefold(): c for c in _db_table_columns(conn, "Games")}
    gn_col = game_cols.get("gamename")
    gid_col = game_cols.get("gameid")
    if not gn_col or not gid_col:
        return False
    excl = [int(g) for g in exclude_game_ids]
    if excl:
        ph = ",".join("?" for _ in excl)
        row = conn.execute(
            f'SELECT 1 FROM Games WHERE lower("{gn_col}") = lower(?) '
            f'AND "{gid_col}" NOT IN ({ph}) LIMIT 1',
            [gn, *excl],
        ).fetchone()
    else:
        row = conn.execute(
            f'SELECT 1 FROM Games WHERE lower("{gn_col}") = lower(?) LIMIT 1',
            (gn,),
        ).fetchone()
    return row is not None


def _plan_popper_media_gamename_migration(
    popper_media_dir: Path | None,
    old_game_name: str,
    new_game_name: str,
    *,
    shared_with_other_game: bool = False,
) -> list[dict[str, str]]:
    """Plan POPMedia file renames/hardlinks when a 10.9 game's ``GameName`` changes.

    Skips ``pthumbs`` thumbnail cache directories and never overwrites an existing
    target file (for example, media already downloaded by Popper Media Manager
    under the new ``.vpx`` stem).
    """
    old_gn = str(old_game_name or "").strip()
    new_gn = str(new_game_name or "").strip()
    if (
        popper_media_dir is None
        or not popper_media_dir.is_dir()
        or not old_gn
        or not new_gn
        or old_gn.casefold() == new_gn.casefold()
    ):
        return []

    ops: list[dict[str, str]] = []
    try:
        subdirs = sorted(
            (p for p in popper_media_dir.iterdir() if p.is_dir()),
            key=lambda p: p.name.casefold(),
        )
    except OSError:
        return []

    for sub in subdirs:
        if sub.name.casefold() == "pthumbs":
            continue
        try:
            entries = sorted(
                (p for p in sub.iterdir() if p.is_file()),
                key=lambda p: p.name.casefold(),
            )
        except OSError:
            continue
        existing_cf = {p.name.casefold() for p in entries}
        for src in entries:
            tail = _popper_media_suffix_after_gamename(src.name, old_gn)
            if tail is None:
                continue
            dest_name = f"{new_gn}{tail}"
            dest = sub / dest_name
            if dest_name.casefold() in existing_cf:
                ops.append(
                    {
                        "action": "skip_exists",
                        "slot": sub.name,
                        "source": str(src),
                        "dest": str(dest),
                    }
                )
                continue
            ops.append(
                {
                    "action": "hardlink" if shared_with_other_game else "rename",
                    "slot": sub.name,
                    "source": str(src),
                    "dest": str(dest),
                }
            )
            existing_cf.add(dest_name.casefold())
    return ops


def _execute_popper_media_gamename_migration(
    ops: Sequence[dict[str, str]],
) -> list[dict[str, str]]:
    """Execute planned POPMedia rename/hardlink operations safely."""
    executed: list[dict[str, str]] = []
    for op in ops:
        act = str(op.get("action") or "")
        src = Path(op["source"])
        dst = Path(op["dest"])
        rec = dict(op)
        if act == "skip_exists" or not src.is_file():
            executed.append(rec)
            continue
        if dst.exists():
            rec["action"] = "skip_exists"
            executed.append(rec)
            continue
        if act == "hardlink":
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
                rec["action"] = "copy"
        elif act == "rename":
            src.rename(dst)
        executed.append(rec)
    return executed


def _ensure_games_stats_row(conn: sqlite3.Connection, game_id: int) -> bool:
    """Ensure a ``GamesStats`` row exists for *game_id* (matching VPin Studio).

    Returns True if a new row was inserted.
    """
    if not _db_has_table(conn, "GamesStats"):
        return False
    stats_cols = {c.casefold(): c for c in _db_table_columns(conn, "GamesStats")}
    gid_c = stats_cols.get("gameid")
    if not gid_c:
        return False
    exists = conn.execute(
        f'SELECT 1 FROM GamesStats WHERE "{gid_c}" = ? LIMIT 1',
        (int(game_id),),
    ).fetchone()
    if exists is not None:
        return False
    ins: dict[str, Any] = {gid_c: int(game_id)}
    if "numberplays" in stats_cols:
        ins[stats_cols["numberplays"]] = 0
    if "timeplayedsecs" in stats_cols:
        ins[stats_cols["timeplayedsecs"]] = 0
    conn.execute(
        f"INSERT INTO GamesStats ({_quote_cols(list(ins.keys()))}) VALUES ({','.join('?' for _ in ins)})",
        list(ins.values()),
    )
    return True


def upsert_popper_109_game(
    database: Path,
    dest_tables: Path,
    *,
    folder_name: str,
    vpx_filename: str,
    title: str = "",
    rom: str = "",
    authors: Sequence[str] = (),
    manufacturer: str = "",
    year: int | None = None,
    version: str = "",
    vps_id: str = "",
    ipdb_id: str = "",
    game_type: str = "",
    theme: str = "",
    players: int | None = None,
    designer: str = "",
    tags: Sequence[str] = (),
    update_display: bool = False,
    fill_blank_only: bool = False,
    playlist_ids: Sequence[int] = (),
    popper_media: Path | None = None,
    emu_name: str = DEFAULT_POPPER_109_EMU_NAME,
    clear_keep_displays: bool = True,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Insert a new VPX 10.9 table or update an existing 10.9 table in ``PUPDatabase.db``.

    Keeps ``Games.GameName`` aligned with ``Path(vpx_filename).stem`` so PinUP Popper's
    Media Manager saves and displays media under the same filename stem. When upgrading
    an existing table to a new ``.vpx`` filename, carries over existing ``POPMedia``
    assets (renaming if unshared, hardlinking if another emulator such as 10.8 still
    uses the old ``GameName``, and never overwriting existing target files), while
    preserving ``GameID``, play stats, HighScores, playlists, and custom launch fields.
    Refuses to write while PinUP Popper is running and writes a timestamped SQLite backup first.
    """
    if not database.is_file():
        raise FileNotFoundError(f"Popper database not found: {database}")

    rel_filename = f"{folder_name}\\{vpx_filename}"
    vpx_stem = _popper_vpx_stem(vpx_filename, fallback=folder_name)
    authors_str = ", ".join(a.strip() for a in authors if a and a.strip())
    clean_title = title.strip()
    display_name = clean_title or folder_name
    clean_designer = designer.strip()
    clean_tags = [str(t).strip() for t in tags if t is not None and str(t).strip()]
    folder_cf = folder_name.strip().casefold()
    vpx_cf = vpx_filename.strip().casefold()
    vpx_stem_cf = vpx_stem.casefold()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S.000")

    def _find_existing_row(conn: sqlite3.Connection, emu109_id: int | None, game_cols: list[str]) -> dict[str, Any] | None:
        if emu109_id is None:
            return None
        rows = conn.execute(
            f"SELECT {_quote_cols(game_cols)} FROM Games WHERE EMUID = ?",
            (emu109_id,),
        ).fetchall()
        for r in rows:
            d = dict(zip(game_cols, r))
            gname = _text(d.get("GameName")).casefold()
            gfile = _text(d.get("GameFileName")).replace("\\", "/")
            gparts = [p for p in gfile.split("/") if p]
            gparent = gparts[0].casefold() if len(gparts) >= 2 else ""
            gbase = gparts[-1].casefold() if gparts else ""
            if (
                gname == folder_cf
                or (vpx_stem_cf and gname == vpx_stem_cf)
                or (gparent and gparent == folder_cf)
                or (gbase and gbase == vpx_cf)
            ):
                return d
        return None

    def _build_desired_updates(
        col_map: dict[str, str], existing_row: dict[str, Any] | None
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if "gamefilename" in col_map:
            updates[col_map["gamefilename"]] = rel_filename
        if vpx_stem and "gamename" in col_map:
            updates[col_map["gamename"]] = vpx_stem
        if update_display and clean_title and "gamedisplay" in col_map:
            updates[col_map["gamedisplay"]] = clean_title
        clean_ver = clean_version_prefix(version)
        if clean_ver and "gamever" in col_map:
            updates[col_map["gamever"]] = clean_ver
        if authors_str and "author" in col_map:
            updates[col_map["author"]] = authors_str
        if vps_id and "webgameid" in col_map:
            updates[col_map["webgameid"]] = vps_id
        if rom and "rom" in col_map:
            updates[col_map["rom"]] = rom
        if manufacturer and "manufact" in col_map:
            updates[col_map["manufact"]] = manufacturer
        if year is not None and year > 0 and "gameyear" in col_map:
            updates[col_map["gameyear"]] = int(year)
        if ipdb_id and "ipdbnum" in col_map:
            updates[col_map["ipdbnum"]] = str(ipdb_id)
        if game_type and "gametype" in col_map:
            updates[col_map["gametype"]] = game_type
        if theme and "gametheme" in col_map:
            updates[col_map["gametheme"]] = theme
        if players is not None and players > 0 and "numplayers" in col_map:
            updates[col_map["numplayers"]] = int(players)
        if clean_designer and "designedby" in col_map:
            updates[col_map["designedby"]] = clean_designer
        if clean_tags and "tags" in col_map:
            tags_col = col_map["tags"]
            existing_tags = _csv_list(existing_row.get(tags_col)) if existing_row is not None else []
            combined_tags = list(existing_tags)
            seen_cf = {t.casefold() for t in existing_tags}
            added_any = False
            for t in clean_tags:
                if t.casefold() not in seen_cf:
                    combined_tags.append(t)
                    seen_cf.add(t.casefold())
                    added_any = True
            if added_any:
                updates[tags_col] = ",".join(combined_tags)

        if existing_row is not None and fill_blank_only:
            updates = {
                col: val
                for col, val in updates.items()
                if col.casefold() not in _POPPER_FILL_BLANK_METADATA_COLS
                or _is_db_blank(existing_row.get(col))
            }
        return updates

    # Read-only inspection pass (used for both dry_run and pre-flight diff)
    ro_conn = sqlite3.connect(str(database))
    try:
        if not _db_has_table(ro_conn, "Emulators") or not _db_has_table(ro_conn, "Games"):
            raise RuntimeError("PUPDatabase.db is missing Emulators or Games tables.")
        emu109, _legacy = _find_vpx_emulators(ro_conn, dest_tables, emu_name=emu_name)
        emu109_id = emu109[0] if emu109 else None
        resolved_emu_name = emu109[1] if emu109 else emu_name
        game_cols = _db_table_columns(ro_conn, "Games")
        existing = _find_existing_row(ro_conn, emu109_id, game_cols)
        resolved_media_dir = _resolve_emu_dir_media(ro_conn, emu109_id, popper_media)
        preview_media_migrations: list[dict[str, str]] = []
        if existing is not None:
            col_map_ro = {c.casefold(): c for c in game_cols}
            old_gn_ro = _text(existing.get(col_map_ro.get("gamename", "GameName")))
            gid_ro = (
                int(existing[col_map_ro["gameid"]])
                if "gameid" in col_map_ro and existing.get(col_map_ro["gameid"]) is not None
                else None
            )
            if old_gn_ro and vpx_stem and old_gn_ro.casefold() != vpx_stem.casefold():
                shared_ro = _other_games_use_gamename(
                    ro_conn, old_gn_ro, [gid_ro] if gid_ro is not None else []
                )
                preview_media_migrations = _plan_popper_media_gamename_migration(
                    resolved_media_dir,
                    old_gn_ro,
                    vpx_stem,
                    shared_with_other_game=shared_ro,
                )
    finally:
        ro_conn.close()

    running = is_popper_running()
    col_map = {c.casefold(): c for c in game_cols}
    desired_updates = _build_desired_updates(col_map, existing)

    if existing is not None:
        changes: dict[str, tuple[Any, Any]] = {}
        for col, new_val in desired_updates.items():
            old_val = existing.get(col)
            if str(old_val or "").strip() != str(new_val or "").strip():
                changes[col] = (old_val, new_val)
        action = "update" if changes else "noop"
        result: dict[str, Any] = {
            "action": action,
            "emu_name": resolved_emu_name,
            "emu109_id": emu109_id,
            "will_create_emulator": False,
            "game_id": int(existing[col_map["gameid"]]) if "gameid" in col_map and existing.get(col_map["gameid"]) is not None else None,
            "game_name": vpx_stem or _text(existing.get(col_map.get("gamename", "GameName"))) or folder_name,
            "game_filename": rel_filename,
            "changes": {k: {"old": v[0], "new": v[1]} for k, v in changes.items()},
            "playlists_added": [],
            "media_migrations": preview_media_migrations,
            "popper_running": running,
            "backup_path": "",
        }
        if dry_run or action == "noop":
            return result
    else:
        action = "insert"
        result = {
            "action": "insert",
            "emu_name": resolved_emu_name,
            "emu109_id": emu109_id,
            "will_create_emulator": emu109_id is None,
            "game_id": None,
            "game_name": vpx_stem or folder_name,
            "game_filename": rel_filename,
            "changes": {k: {"old": None, "new": v} for k, v in desired_updates.items()},
            "playlists_added": [int(p) for p in playlist_ids],
            "media_migrations": [],
            "popper_running": running,
            "backup_path": "",
        }
        if dry_run:
            return result

    if running:
        raise RuntimeError(
            f"Close PinUP Popper before updating PUPDatabase.db (running: {', '.join(running)})."
        )

    backup_path = backup_popper_db(database)
    result["backup_path"] = str(backup_path)

    executed_media_ops: list[dict[str, str]] = []
    conn = sqlite3.connect(str(database))
    try:
        emu_cols = _db_table_columns(conn, "Emulators")
        game_cols = _db_table_columns(conn, "Games")
        col_map = {c.casefold(): c for c in game_cols}
        has_pld = _db_has_table(conn, "PlayListDetails")
        pld_cols = _db_table_columns(conn, "PlayListDetails") if has_pld else []

        with conn:
            emu109, legacy = _find_vpx_emulators(conn, dest_tables, emu_name=emu_name)
            if emu109 is None:
                legacy_emu_row: dict[str, Any] = {}
                if legacy:
                    r = conn.execute(
                        f"SELECT {_quote_cols(emu_cols)} FROM Emulators WHERE EMUID = ?",
                        (legacy[0][0],),
                    ).fetchone()
                    if r:
                        legacy_emu_row = dict(zip(emu_cols, r))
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
                    elif col in legacy_emu_row:
                        emu_vals[col] = legacy_emu_row[col]
                cur = conn.execute(
                    f"INSERT INTO Emulators ({_quote_cols(list(emu_vals.keys()))}) VALUES ({','.join('?' for _ in emu_vals)})",
                    list(emu_vals.values()),
                )
                emu109_id = int(cur.lastrowid)
                result["emu109_id"] = emu109_id
            else:
                emu109_id = emu109[0]
                result["emu109_id"] = emu109_id

            media_dir_now = _resolve_emu_dir_media(conn, emu109_id, popper_media)
            existing_now = _find_existing_row(conn, emu109_id, game_cols)
            if existing_now is not None and "gameid" in col_map:
                gid = int(existing_now[col_map["gameid"]])
                old_gn_now = _text(existing_now.get(col_map.get("gamename", "GameName")))
                row_updates = _build_desired_updates(col_map, existing_now)
                upd_cols: dict[str, Any] = {}
                for col, new_val in row_updates.items():
                    if str(existing_now.get(col) or "").strip() != str(new_val or "").strip():
                        upd_cols[col] = new_val
                if upd_cols:
                    if "dateupdated" in col_map:
                        upd_cols[col_map["dateupdated"]] = now_str
                    file_or_name_changed = any(
                        c.casefold() in {"gamefilename", "gamename"} for c in upd_cols
                    )
                    if file_or_name_changed and "datefileupdated" in col_map:
                        upd_cols[col_map["datefileupdated"]] = now_str
                    set_sql = ", ".join(f'"{c}" = ?' for c in upd_cols)
                    conn.execute(
                        f'UPDATE Games SET {set_sql} WHERE "{col_map["gameid"]}" = ?',
                        list(upd_cols.values()) + [gid],
                    )
                if old_gn_now and vpx_stem and old_gn_now.casefold() != vpx_stem.casefold():
                    shared_now = _other_games_use_gamename(conn, old_gn_now, [gid])
                    planned_ops = _plan_popper_media_gamename_migration(
                        media_dir_now,
                        old_gn_now,
                        vpx_stem,
                        shared_with_other_game=shared_now,
                    )
                    executed_media_ops = _execute_popper_media_gamename_migration(planned_ops)
                result["game_id"] = gid
            else:
                row_updates = _build_desired_updates(col_map, None)
                ins_vals: dict[str, Any] = {}
                if "emuid" in col_map:
                    ins_vals[col_map["emuid"]] = emu109_id
                if "gamename" in col_map:
                    ins_vals[col_map["gamename"]] = vpx_stem or folder_name
                if "gamedisplay" in col_map:
                    ins_vals[col_map["gamedisplay"]] = display_name
                if "visible" in col_map:
                    ins_vals[col_map["visible"]] = 1
                if "dateadded" in col_map:
                    ins_vals[col_map["dateadded"]] = now_str
                if "dateupdated" in col_map:
                    ins_vals[col_map["dateupdated"]] = now_str
                if "datefileupdated" in col_map:
                    ins_vals[col_map["datefileupdated"]] = now_str
                if "mediasearch" in col_map:
                    ins_vals[col_map["mediasearch"]] = ""
                if "launchcustomvar" in col_map:
                    ins_vals[col_map["launchcustomvar"]] = ""
                if "ipdbnum" in col_map:
                    ins_vals[col_map["ipdbnum"]] = ""
                if "gameyear" in col_map:
                    ins_vals[col_map["gameyear"]] = 0
                if "numplayers" in col_map:
                    ins_vals[col_map["numplayers"]] = 0
                ins_vals.update(row_updates)
                cur = conn.execute(
                    f"INSERT INTO Games ({_quote_cols(list(ins_vals.keys()))}) VALUES ({','.join('?' for _ in ins_vals)})",
                    list(ins_vals.values()),
                )
                gid = int(cur.lastrowid)
                _ensure_games_stats_row(conn, gid)
                result["game_id"] = gid

            # Optionally add to requested static playlists
            added_pls: list[int] = []
            if has_pld and playlist_ids and result["game_id"] is not None:
                pld_map = {c.casefold(): c for c in pld_cols}
                if "playid" in pld_map and "gameid" in pld_map:
                    pid_c = pld_map["playid"]
                    gid_c = pld_map["gameid"]
                    for pid in playlist_ids:
                        exists = conn.execute(
                            f'SELECT 1 FROM PlayListDetails WHERE "{pid_c}" = ? AND "{gid_c}" = ?',
                            (int(pid), int(result["game_id"])),
                        ).fetchone()
                        if exists is None:
                            row_d: dict[str, Any] = {pid_c: int(pid), gid_c: int(result["game_id"])}
                            if "displayorder" in pld_map:
                                row_d[pld_map["displayorder"]] = 0
                            if "visible" in pld_map:
                                row_d[pld_map["visible"]] = 1
                            conn.execute(
                                f"INSERT INTO PlayListDetails ({_quote_cols(list(row_d.keys()))}) VALUES ({','.join('?' for _ in row_d)})",
                                list(row_d.values()),
                            )
                            added_pls.append(int(pid))
            result["playlists_added"] = added_pls
            result["media_migrations"] = executed_media_ops

        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).casefold() != "ok":
            raise RuntimeError(f"SQLite integrity check failed after Popper upsert: {integrity}")
    finally:
        conn.close()
    return result


def plan_repair_popper_109_gamenames(
    database: Path,
    dest_tables: Path,
    *,
    popper_media: Path | None = None,
    emu_name: str = DEFAULT_POPPER_109_EMU_NAME,
) -> dict[str, Any]:
    """Inspect VPX 10.9 rows in ``PUPDatabase.db`` for ``GameName`` mismatches and missing defaults.

    Finds every 10.9 ``Games`` row where ``GameName`` does not match the ``.vpx``
    filename stem of ``GameFileName`` (which prevents PinUP Popper's Media Manager
    from showing downloaded media), plus rows missing a ``GamesStats`` entry or
    having ``MediaSearch IS NULL``.
    """
    if not database.is_file():
        raise FileNotFoundError(f"Popper database not found: {database}")

    conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        if not _db_has_table(conn, "Emulators") or not _db_has_table(conn, "Games"):
            raise ValueError("PUPDatabase.db is missing Emulators or Games tables.")
        emu109, _legacy = _find_vpx_emulators(conn, dest_tables, emu_name=emu_name)
        if emu109 is None:
            return {
                "has_emu109": False,
                "emu109_id": None,
                "emu_name": emu_name,
                "popper_media": str(popper_media) if popper_media else "",
                "items": [],
                "mismatch_count": 0,
                "missing_stats_count": 0,
                "null_mediasearch_count": 0,
                "total_actionable": 0,
                "popper_running": is_popper_running(),
            }
        emu109_id, resolved_emu_name = emu109
        media_dir = _resolve_emu_dir_media(conn, emu109_id, popper_media)
        game_cols = _db_table_columns(conn, "Games")
        col_map = {c.casefold(): c for c in game_cols}
        gid_c = col_map.get("gameid")
        gn_c = col_map.get("gamename")
        gf_c = col_map.get("gamefilename")
        gd_c = col_map.get("gamedisplay")
        ms_c = col_map.get("mediasearch")
        if not gid_c or not gn_c or not gf_c:
            raise ValueError("PUPDatabase.db Games table is missing required columns.")

        stats_gids: set[int] = set()
        has_stats = _db_has_table(conn, "GamesStats")
        if has_stats:
            scols = {c.casefold(): c for c in _db_table_columns(conn, "GamesStats")}
            sgid = scols.get("gameid")
            if sgid:
                stats_gids = {
                    int(r[0])
                    for r in conn.execute(f'SELECT DISTINCT "{sgid}" FROM GamesStats WHERE "{sgid}" IS NOT NULL')
                }

        rows = conn.execute(
            f"SELECT {_quote_cols(game_cols)} FROM Games WHERE EMUID = ? ORDER BY GameID",
            (emu109_id,),
        ).fetchall()

        # Track all 10.9 GameIDs per old GameName so if multiple 10.9 rows won't keep old_gn
        # we only check whether external/other rows still reference it.
        items: list[dict[str, Any]] = []
        mismatch_count = 0
        missing_stats_count = 0
        null_mediasearch_count = 0
        for r in rows:
            d = dict(zip(game_cols, r))
            gid = int(d[gid_c])
            old_gn = _text(d.get(gn_c))
            gfile = _text(d.get(gf_c))
            gdisp = _text(d.get(gd_c)) if gd_c else ""
            expected_gn = _popper_vpx_stem(gfile)
            if not expected_gn:
                continue
            gn_mismatch = old_gn.casefold() != expected_gn.casefold()
            missing_stats = has_stats and (gid not in stats_gids)
            null_ms = bool(ms_c) and (d.get(ms_c) is None)
            if not gn_mismatch and not missing_stats and not null_ms:
                continue
            if gn_mismatch:
                mismatch_count += 1
            if missing_stats:
                missing_stats_count += 1
            if null_ms:
                null_mediasearch_count += 1

            shared = (
                _other_games_use_gamename(conn, old_gn, [gid])
                if gn_mismatch and old_gn
                else False
            )
            media_ops = (
                _plan_popper_media_gamename_migration(
                    media_dir,
                    old_gn,
                    expected_gn,
                    shared_with_other_game=shared,
                )
                if gn_mismatch and old_gn
                else []
            )
            items.append(
                {
                    "game_id": gid,
                    "game_display": gdisp or expected_gn,
                    "game_filename": gfile,
                    "old_game_name": old_gn,
                    "new_game_name": expected_gn,
                    "gamename_mismatch": gn_mismatch,
                    "missing_stats": missing_stats,
                    "null_mediasearch": null_ms,
                    "shared_with_other_game": shared,
                    "media_migrations": media_ops,
                    "media_rename_count": sum(1 for m in media_ops if m["action"] == "rename"),
                    "media_hardlink_count": sum(1 for m in media_ops if m["action"] == "hardlink"),
                    "media_keep_existing_count": sum(1 for m in media_ops if m["action"] == "skip_exists"),
                }
            )
    finally:
        conn.close()

    return {
        "has_emu109": True,
        "emu109_id": emu109_id,
        "emu_name": resolved_emu_name,
        "popper_media": str(media_dir) if media_dir else "",
        "items": items,
        "mismatch_count": mismatch_count,
        "missing_stats_count": missing_stats_count,
        "null_mediasearch_count": null_mediasearch_count,
        "total_actionable": len(items),
        "popper_running": is_popper_running(),
    }


def execute_repair_popper_109_gamenames(
    database: Path,
    dest_tables: Path,
    *,
    popper_media: Path | None = None,
    emu_name: str = DEFAULT_POPPER_109_EMU_NAME,
    game_ids: Sequence[int] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Repair mismatched VPX 10.9 ``Games.GameName`` rows and carry over ``POPMedia`` assets."""
    plan = plan_repair_popper_109_gamenames(
        database,
        dest_tables,
        popper_media=popper_media,
        emu_name=emu_name,
    )
    items = list(plan.get("items") or [])
    if game_ids is not None:
        wanted = {int(g) for g in game_ids}
        items = [it for it in items if int(it["game_id"]) in wanted]
        plan = {
            **plan,
            "items": items,
            "mismatch_count": sum(1 for it in items if it["gamename_mismatch"]),
            "missing_stats_count": sum(1 for it in items if it["missing_stats"]),
            "null_mediasearch_count": sum(1 for it in items if it["null_mediasearch"]),
            "total_actionable": len(items),
        }

    if dry_run or not items:
        return {
            **plan,
            "repaired_gamenames": 0,
            "created_stats": 0,
            "fixed_mediasearch": 0,
            "media_renamed": 0,
            "media_hardlinked": 0,
            "media_copied": 0,
            "media_kept_existing": 0,
            "backup_path": "",
        }

    running = is_popper_running()
    if running:
        raise RuntimeError(
            f"Close PinUP Popper before modifying PUPDatabase.db (running: {', '.join(running)})."
        )

    backup_path = backup_popper_db(database, force=True)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S.000")

    repaired_gamenames = 0
    created_stats = 0
    fixed_mediasearch = 0
    media_renamed = 0
    media_hardlinked = 0
    media_copied = 0
    media_kept_existing = 0

    conn = sqlite3.connect(str(database))
    try:
        game_cols = _db_table_columns(conn, "Games")
        col_map = {c.casefold(): c for c in game_cols}
        gid_c = col_map["gameid"]
        gn_c = col_map["gamename"]
        ms_c = col_map.get("mediasearch")
        du_c = col_map.get("dateupdated")
        dfu_c = col_map.get("datefileupdated")
        media_dir = _resolve_emu_dir_media(conn, plan["emu109_id"], popper_media)

        with conn:
            for it in items:
                gid = int(it["game_id"])
                upd: dict[str, Any] = {}
                if it["gamename_mismatch"]:
                    upd[gn_c] = it["new_game_name"]
                    if dfu_c:
                        upd[dfu_c] = now_str
                    repaired_gamenames += 1
                if it["null_mediasearch"] and ms_c:
                    upd[ms_c] = ""
                    fixed_mediasearch += 1
                if upd:
                    if du_c:
                        upd[du_c] = now_str
                    set_sql = ", ".join(f'"{c}" = ?' for c in upd)
                    conn.execute(
                        f'UPDATE Games SET {set_sql} WHERE "{gid_c}" = ?',
                        list(upd.values()) + [gid],
                    )
                if it["missing_stats"]:
                    if _ensure_games_stats_row(conn, gid):
                        created_stats += 1
                if it["gamename_mismatch"] and it["old_game_name"]:
                    # Check whether any *remaining* Games row still uses old_game_name
                    shared_now = _other_games_use_gamename(conn, it["old_game_name"], [gid])
                    planned_ops = _plan_popper_media_gamename_migration(
                        media_dir,
                        it["old_game_name"],
                        it["new_game_name"],
                        shared_with_other_game=shared_now,
                    )
                    exec_ops = _execute_popper_media_gamename_migration(planned_ops)
                    it["media_migrations"] = exec_ops
                    for op in exec_ops:
                        if op["action"] == "rename":
                            media_renamed += 1
                        elif op["action"] == "hardlink":
                            media_hardlinked += 1
                        elif op["action"] == "copy":
                            media_copied += 1
                        elif op["action"] == "skip_exists":
                            media_kept_existing += 1

        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).casefold() != "ok":
            raise RuntimeError(f"SQLite integrity check failed after Popper repair: {integrity}")
    finally:
        conn.close()

    return {
        **plan,
        "repaired_gamenames": repaired_gamenames,
        "created_stats": created_stats,
        "fixed_mediasearch": fixed_mediasearch,
        "media_renamed": media_renamed,
        "media_hardlinked": media_hardlinked,
        "media_copied": media_copied,
        "media_kept_existing": media_kept_existing,
        "backup_path": str(backup_path),
    }
