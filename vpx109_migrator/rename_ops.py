"""Safe atomic table folder rename engine for VPX 10.9 (single & bulk library-sort)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .installer import sanitize_folder_name
from .media_sync import VPX_MEDIA_RE
from .models import (
    _atomic_write_bytes,
    _find_child_ci,
    _temp_sibling_path,
    is_inside,
    read_text,
)
from .popper import (
    _db_has_table,
    _db_table_columns,
    _find_vpx_emulators,
    _text,
    backup_popper_db,
    is_popper_running,
    load_migration_state,
    save_migration_state,
)
from .vps import format_info_title

_MEDIA_PREFIX_RE = re.compile(r"^(\([^)]+\)\s+)(.+)$")
_NIX_IMAGE_LINE_RE = re.compile(r"^(\s*Image:\s*)(.+?)(\r?\n?)$", re.IGNORECASE)
_NIX_MEDIA_REF_RE = re.compile(r"^((?:\.[\\/])?medias[\\/])(.+)$", re.IGNORECASE)
_TRAILING_TAGS_RE = re.compile(r"^(.*?\S)((?:\s*(?:\([^()]+\)|\[[^\[\]]+\]))+)$")


def suggest_library_sort_folder(folder_name: str, style: str = "library") -> str:
    """Suggest a library-sorted or strict-article folder name for ``folder_name``."""

    raw = (folder_name or "").strip()
    if not raw:
        return ""
    formatted = format_info_title(raw, style) or raw
    return sanitize_folder_name(formatted)


def _is_valid_folder_input(raw: str) -> bool:
    s = (raw or "").strip()
    if not s or s in {".", ".."} or "/" in s or "\\" in s:
        return False
    if not s.strip(" ."):
        return False
    return True


def _strip_paren_bracket_suffix(name: str) -> str:
    clean = (name or "").strip()
    if not clean:
        return ""
    m = _TRAILING_TAGS_RE.match(clean)
    return m.group(1).strip() if m else clean


def _find_primary_vpx(table_dir: Path) -> Path | None:
    try:
        vpx_files = sorted(
            (
                p
                for p in table_dir.iterdir()
                if p.is_file() and p.suffix.casefold() == ".vpx"
            ),
            key=lambda p: p.name.casefold(),
        )
    except OSError:
        return None
    if not vpx_files:
        return None
    dir_cf = table_dir.name.casefold()
    for p in vpx_files:
        if p.stem.casefold() == dir_cf:
            return p
    return vpx_files[0]


def _inspect_info_file(
    table_dir: Path, vpx_stem: str
) -> tuple[Path | None, Path | None, str]:
    """Return ``(dir_info_path, inspect_info_path, current_title)``."""

    dir_info = _find_child_ci(table_dir, f"{table_dir.name}.info", want_dir=False)
    vpx_info = (
        _find_child_ci(table_dir, f"{vpx_stem}.info", want_dir=False)
        if vpx_stem
        else None
    )
    inspect_info = dir_info or vpx_info
    cur_title = ""
    if inspect_info is not None:
        try:
            doc = json.loads(read_text(inspect_info))
            if isinstance(doc, dict) and isinstance(doc.get("Info"), dict):
                raw_t = doc["Info"].get("Title")
                if isinstance(raw_t, str):
                    cur_title = raw_t.strip()
        except (OSError, ValueError, TypeError):
            cur_title = ""
    return dir_info, inspect_info, cur_title


def _compute_new_info_title(
    cur_title: str,
    old_folder: str,
    new_folder: str,
    vpx_stem: str,
    title_sort_style: str,
) -> str:
    if not cur_title:
        return ""
    style = (title_sort_style or "preserve").strip().casefold()
    if style in {"library", "strict"}:
        return format_info_title(cur_title, style)
    if old_folder == new_folder:
        return cur_title
    cur_cf = cur_title.casefold()
    if cur_cf == old_folder.casefold():
        return new_folder
    old_base = _strip_paren_bracket_suffix(old_folder)
    new_base = _strip_paren_bracket_suffix(new_folder)
    if old_base and cur_cf == old_base.casefold():
        return new_base or new_folder
    if vpx_stem and cur_cf == vpx_stem.casefold():
        return new_folder
    return cur_title


def _rewrite_nix_text(
    nix_text: str, media_renames: dict[str, str]
) -> tuple[str, list[dict[str, str]]]:
    """Rewrite ``Image: ./medias/<old_name>`` lines in a ``.nix`` file."""

    if not media_renames or not nix_text:
        return nix_text, []
    out_lines: list[str] = []
    changes: list[dict[str, str]] = []
    for line in nix_text.splitlines(keepends=True):
        m_line = _NIX_IMAGE_LINE_RE.match(line)
        if not m_line:
            out_lines.append(line)
            continue
        lead, raw_val, eol = m_line.group(1), m_line.group(2), m_line.group(3)
        stripped = raw_val.strip()
        quote = ""
        inner = stripped
        if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {'"', "'"}:
            quote = stripped[0]
            inner = stripped[1:-1]
        m_ref = _NIX_MEDIA_REF_RE.match(inner)
        if not m_ref:
            out_lines.append(line)
            continue
        prefix, fname = m_ref.group(1), m_ref.group(2).strip()
        new_fname = media_renames.get(fname.casefold())
        if not new_fname or new_fname == fname:
            out_lines.append(line)
            continue
        new_ref = f"{prefix}{new_fname}"
        changes.append({"old_ref": inner, "new_ref": new_ref})
        out_lines.append(f"{lead}{quote}{new_ref}{quote}{eol}")
    return "".join(out_lines), changes


def _load_popper_rename_snapshot(
    popper_db: Path | None, dest_tables: Path
) -> dict[str, Any]:
    """Read-only inspection of 10.9 and legacy 10.8 Games rows in ``PUPDatabase.db``."""

    snap: dict[str, Any] = {
        "emu109_id": None,
        "legacy_ids": [],
        "rows_109": [],
        "rows_legacy": [],
        "error": "",
    }
    if popper_db is None or not Path(popper_db).is_file():
        return snap
    db_path = Path(popper_db)
    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
        except sqlite3.Error:
            conn = sqlite3.connect(str(db_path))
        if not _db_has_table(conn, "Emulators") or not _db_has_table(conn, "Games"):
            return snap
        emu109, legacy = _find_vpx_emulators(conn, dest_tables)
        emu109_id = emu109[0] if emu109 else None
        legacy_ids = [eid for eid, _ in legacy]
        snap["emu109_id"] = emu109_id
        snap["legacy_ids"] = legacy_ids

        game_cols = _db_table_columns(conn, "Games")
        col_map = {c.casefold(): c for c in game_cols}
        req_keys = ("gameid", "emuid", "gamename", "gamefilename")
        if not all(k in col_map for k in req_keys):
            return snap
        gid_c = col_map["gameid"]
        eid_c = col_map["emuid"]
        gname_c = col_map["gamename"]
        gfile_c = col_map["gamefilename"]
        gdisp_c = col_map.get("gamedisplay")

        select_cols = [gid_c, eid_c, gname_c, gfile_c]
        if gdisp_c:
            select_cols.append(gdisp_c)
        col_sql = ", ".join(f'"{c}"' for c in select_cols)

        def _fetch_rows(emu_ids: list[int]) -> list[dict[str, Any]]:
            if not emu_ids:
                return []
            ph = ",".join("?" for _ in emu_ids)
            out: list[dict[str, Any]] = []
            for r in conn.execute(
                f"SELECT {col_sql} FROM Games WHERE \"{eid_c}\" IN ({ph}) ORDER BY \"{gid_c}\"",
                emu_ids,
            ).fetchall():
                out.append(
                    {
                        "game_id": int(r[0]),
                        "emuid": int(r[1]),
                        "game_name": _text(r[2]),
                        "game_filename": _text(r[3]),
                        "game_display": _text(r[4]) if gdisp_c else "",
                    }
                )
            return out

        if emu109_id is not None:
            snap["rows_109"] = _fetch_rows([emu109_id])
        if legacy_ids:
            snap["rows_legacy"] = _fetch_rows(legacy_ids)
    except sqlite3.Error as exc:
        snap["error"] = f"Failed reading Popper DB {db_path}: {exc}"
    finally:
        if conn is not None:
            conn.close()
    return snap


def _match_109_popper_row(
    rows_109: list[dict[str, Any]], old_folder: str, vpx_name: str
) -> dict[str, Any] | None:
    if not rows_109:
        return None
    old_cf = old_folder.casefold()
    vpx_cf = vpx_name.casefold()
    target_rel_cf = f"{old_cf}\\{vpx_cf}" if vpx_cf else ""
    prefix_cf = f"{old_cf}\\"

    if target_rel_cf:
        for row in rows_109:
            gf_norm = row["game_filename"].replace("/", "\\").strip().casefold()
            if gf_norm == target_rel_cf:
                return row

    for row in rows_109:
        gf_norm = row["game_filename"].replace("/", "\\").strip().casefold()
        if gf_norm.startswith(prefix_cf):
            return row

    for row in rows_109:
        if row["game_name"].casefold() == old_cf:
            return row

    return None


def _safe_rename_path(src: Path, dst: Path) -> None:
    """Atomically rename file or directory ``src`` -> ``dst``, handling case-only renames."""

    if src.parent == dst.parent and src.name == dst.name:
        return
    if not src.exists():
        raise FileNotFoundError(f"Source path not found: {src}")

    case_only = (
        src.parent == dst.parent and src.name.casefold() == dst.name.casefold()
    )
    if case_only:
        tmp = _temp_sibling_path(dst, ".ren")
        counter = 1
        while tmp.exists():
            tmp = _temp_sibling_path(dst, f".ren{counter}")
            counter += 1
        os.rename(src, tmp)
        try:
            os.rename(tmp, dst)
        except BaseException:
            if tmp.exists() and not src.exists():
                try:
                    os.rename(tmp, src)
                except OSError:
                    pass
            raise
        return

    existing = _find_child_ci(dst.parent, dst.name)
    if existing is not None:
        raise FileExistsError(f"Destination already exists: {existing}")
    os.rename(src, dst)


def plan_table_renames(
    dest_tables: Path,
    renames: Sequence[tuple[str, str]],
    *,
    popper_db: Path | None = None,
    popper_media: Path | None = None,
    rename_table_media: bool = True,
    rename_popper_media: bool = True,
    update_info: bool = True,
    title_sort_style: str = "preserve",
) -> dict[str, Any]:
    """Plan atomic single or bulk VPX 10.9 table folder renames with conflict detection."""

    dest_root = Path(dest_tables)
    db_path = Path(popper_db) if popper_db is not None else None
    media_root = Path(popper_media) if popper_media is not None else None

    warnings: list[str] = []
    pop_snap = _load_popper_rename_snapshot(db_path, dest_root)
    if pop_snap["error"]:
        warnings.append(str(pop_snap["error"]))

    migration_state = load_migration_state(dest_root)

    popper_media_subdirs: list[Path] = []
    if media_root is not None and media_root.is_dir():
        try:
            popper_media_subdirs = sorted(
                (
                    p
                    for p in media_root.iterdir()
                    if p.is_dir() and p.name.casefold() != "system"
                ),
                key=lambda p: p.name.casefold(),
            )
        except OSError:
            popper_media_subdirs = []

    claimed_targets: set[str] = set()
    seen_sources: set[str] = set()
    items: list[dict[str, Any]] = []

    def _conflict_item(
        old_folder: str, new_folder: str, warning: str, vpx_name: str = ""
    ) -> dict[str, Any]:
        warnings.append(warning)
        return {
            "old_folder": old_folder,
            "new_folder": new_folder,
            "vpx_name": vpx_name,
            "status": "conflict",
            "dir_rename": None,
            "info_rename": None,
            "info_title_change": None,
            "table_media_renames": [],
            "nix_updates": [],
            "popper_media_renames": [],
            "popper_db_updates": [],
            "migration_state_rename": None,
            "warning": warning,
        }

    for raw_old, raw_new in renames:
        old_clean = (raw_old or "").strip()
        if not _is_valid_folder_input(old_clean):
            items.append(
                _conflict_item(
                    old_clean,
                    (raw_new or "").strip(),
                    f"Invalid source folder name: {raw_old!r}",
                )
            )
            continue

        old_dir = _find_child_ci(dest_root, old_clean, want_dir=True)
        if old_dir is None or not old_dir.is_dir() or not is_inside(old_dir, dest_root):
            items.append(
                _conflict_item(
                    old_clean,
                    (raw_new or "").strip(),
                    f"Source table folder not found under destination: {old_clean}",
                )
            )
            continue

        if not _is_valid_folder_input(raw_new):
            items.append(
                _conflict_item(
                    old_dir.name,
                    (raw_new or "").strip(),
                    f"Invalid target folder name for '{old_dir.name}': {raw_new!r}",
                )
            )
            continue

        new_folder = sanitize_folder_name(raw_new)
        if not _is_valid_folder_input(new_folder):
            items.append(
                _conflict_item(
                    old_dir.name,
                    new_folder,
                    f"Invalid sanitized target folder name for '{old_dir.name}': {new_folder!r}",
                )
            )
            continue

        src_cf = old_dir.name.casefold()
        if src_cf in seen_sources:
            items.append(
                _conflict_item(
                    old_dir.name,
                    new_folder,
                    f"Duplicate rename source in batch: '{old_dir.name}'",
                )
            )
            continue

        same_name = old_dir.name == new_folder
        case_only = src_cf == new_folder.casefold() and not same_name
        dst_cf = new_folder.casefold()

        if not same_name and not case_only:
            existing_target = _find_child_ci(dest_root, new_folder, want_dir=True)
            if existing_target is not None or dst_cf in claimed_targets:
                reason = (
                    f"Target folder '{new_folder}' already exists"
                    if existing_target is not None
                    else f"Target folder '{new_folder}' is already claimed by another rename in this batch"
                )
                items.append(_conflict_item(old_dir.name, new_folder, reason))
                continue
        elif dst_cf in claimed_targets:
            items.append(
                _conflict_item(
                    old_dir.name,
                    new_folder,
                    f"Target folder '{new_folder}' is already claimed by another rename in this batch",
                )
            )
            continue

        seen_sources.add(src_cf)
        claimed_targets.add(dst_cf)

        vpx_path = _find_primary_vpx(old_dir)
        vpx_name = vpx_path.name if vpx_path is not None else ""
        vpx_stem = vpx_path.stem if vpx_path is not None else ""

        item_warnings: list[str] = []
        if vpx_path is None:
            item_warnings.append(f"No .vpx file found inside '{old_dir.name}'")

        dir_rename = (
            {
                "old": str(old_dir),
                "new": str(dest_root / new_folder),
                "old_name": old_dir.name,
                "new_name": new_folder,
            }
            if not same_name
            else None
        )

        # .info file rename & Info.Title update
        dir_info, inspect_info, cur_title = _inspect_info_file(old_dir, vpx_stem)
        info_rename: dict[str, str] | None = None
        if dir_info is not None and not same_name:
            target_info_name = f"{new_folder}.info"
            existing_info = _find_child_ci(old_dir, target_info_name, want_dir=False)
            if (
                existing_info is not None
                and existing_info.name.casefold() != dir_info.name.casefold()
            ):
                w = (
                    f"Cannot rename '{dir_info.name}' to '{target_info_name}' because "
                    f"'{existing_info.name}' already exists"
                )
                item_warnings.append(w)
                warnings.append(w)
            else:
                info_rename = {"old": dir_info.name, "new": target_info_name}

        new_title = ""
        info_title_change: dict[str, str] | None = None
        if update_info and inspect_info is not None and cur_title:
            new_title = _compute_new_info_title(
                cur_title, old_dir.name, new_folder, vpx_stem, title_sort_style
            )
            if new_title and new_title != cur_title:
                target_info_file = (
                    info_rename["new"] if info_rename is not None else inspect_info.name
                )
                info_title_change = {
                    "file": target_info_file,
                    "old_title": cur_title,
                    "new_title": new_title,
                }

        # Table medias/ renames & .nix Image: updates
        table_media_renames: list[dict[str, str]] = []
        media_name_map: dict[str, str] = {}
        nix_updates: list[dict[str, Any]] = []
        if rename_table_media and not same_name:
            medias_dir = _find_child_ci(old_dir, "medias", want_dir=True)
            if medias_dir is not None and medias_dir.is_dir():
                try:
                    media_entries = sorted(
                        (p for p in medias_dir.iterdir() if p.is_file()),
                        key=lambda p: p.name.casefold(),
                    )
                except OSError:
                    media_entries = []
                for entry in media_entries:
                    m_pref = _MEDIA_PREFIX_RE.match(entry.name)
                    m_vpx = VPX_MEDIA_RE.match(entry.name)
                    prefix_raw = ""
                    remainder = ""
                    if m_pref:
                        prefix_raw = m_pref.group(1)
                        remainder = m_pref.group(2)
                    elif m_vpx:
                        prefix_raw = f"({m_vpx.group(1)}) "
                        remainder = m_vpx.group(2)
                    if not prefix_raw or not remainder:
                        continue
                    rem_p = Path(remainder)
                    if rem_p.stem.casefold() != src_cf:
                        continue
                    new_media_name = f"{prefix_raw}{new_folder}{rem_p.suffix}"
                    if new_media_name == entry.name:
                        continue
                    existing_m = _find_child_ci(
                        medias_dir, new_media_name, want_dir=False
                    )
                    if (
                        existing_m is not None
                        and existing_m.name.casefold() != entry.name.casefold()
                    ):
                        w = (
                            f"Table media target already exists in '{old_dir.name}/medias': "
                            f"{existing_m.name} (skipped renaming {entry.name})"
                        )
                        item_warnings.append(w)
                        warnings.append(w)
                        continue
                    table_media_renames.append(
                        {"old": entry.name, "new": new_media_name}
                    )
                    media_name_map[entry.name.casefold()] = new_media_name

            if media_name_map:
                try:
                    nix_files = sorted(
                        (
                            p
                            for p in old_dir.iterdir()
                            if p.is_file() and p.suffix.casefold() == ".nix"
                        ),
                        key=lambda p: p.name.casefold(),
                    )
                except OSError:
                    nix_files = []
                for nix_p in nix_files:
                    try:
                        nix_text = read_text(nix_p)
                    except OSError:
                        continue
                    _, nix_changes = _rewrite_nix_text(nix_text, media_name_map)
                    if nix_changes:
                        nix_updates.append(
                            {
                                "file": nix_p.name,
                                "replacements": nix_changes,
                            }
                        )

        # Popper DB updates
        popper_db_updates: list[dict[str, Any]] = []
        row_109 = _match_109_popper_row(pop_snap["rows_109"], old_dir.name, vpx_name)
        old_pop_game_name = row_109["game_name"] if row_109 is not None else ""

        if row_109 is not None:
            changes_109: dict[str, dict[str, str]] = {}
            old_gfile = row_109["game_filename"]
            eff_vpx = vpx_name or (
                old_gfile.replace("/", "\\").split("\\")[-1] if old_gfile else ""
            )
            if eff_vpx:
                new_gfile = f"{new_folder}\\{eff_vpx}"
                if old_gfile != new_gfile:
                    changes_109["GameFileName"] = {"old": old_gfile, "new": new_gfile}
            if rename_popper_media and not same_name and old_pop_game_name != new_folder:
                changes_109["GameName"] = {"old": old_pop_game_name, "new": new_folder}
            if update_info and new_title and row_109["game_display"] != new_title:
                changes_109["GameDisplay"] = {
                    "old": row_109["game_display"],
                    "new": new_title,
                }
            if changes_109:
                popper_db_updates.append(
                    {
                        "game_id": row_109["game_id"],
                        "emuid": row_109["emuid"],
                        "role": "10.9",
                        "old_game_name": old_pop_game_name,
                        "changes": changes_109,
                    }
                )

            if rename_popper_media and not same_name and old_pop_game_name:
                old_pop_cf = old_pop_game_name.casefold()
                for row_108 in pop_snap["rows_legacy"]:
                    if (
                        row_108["game_name"].casefold() == old_pop_cf
                        and row_108["game_name"] != new_folder
                    ):
                        popper_db_updates.append(
                            {
                                "game_id": row_108["game_id"],
                                "emuid": row_108["emuid"],
                                "role": "10.8",
                                "old_game_name": row_108["game_name"],
                                "changes": {
                                    "GameName": {
                                        "old": row_108["game_name"],
                                        "new": new_folder,
                                    }
                                },
                            }
                        )

        # POPMedia files
        popper_media_renames: list[dict[str, str]] = []
        if rename_popper_media and not same_name and popper_media_subdirs:
            old_pop_stem = old_pop_game_name or old_dir.name
            old_pop_stem_cf = old_pop_stem.casefold()
            for sub in popper_media_subdirs:
                try:
                    sub_files = sorted(
                        (p for p in sub.iterdir() if p.is_file()),
                        key=lambda p: p.name.casefold(),
                    )
                except OSError:
                    continue
                for p in sub_files:
                    if p.stem.casefold() != old_pop_stem_cf:
                        continue
                    new_pm_name = f"{new_folder}{p.suffix}"
                    if new_pm_name == p.name:
                        continue
                    existing_pm = _find_child_ci(sub, new_pm_name, want_dir=False)
                    if (
                        existing_pm is not None
                        and existing_pm.name.casefold() != p.name.casefold()
                    ):
                        w = (
                            f"POPMedia target already exists in {sub.name}: "
                            f"{existing_pm.name} (skipped renaming {p.name})"
                        )
                        item_warnings.append(w)
                        warnings.append(w)
                        continue
                    popper_media_renames.append(
                        {
                            "folder": sub.name,
                            "old": p.name,
                            "new": new_pm_name,
                            "old_path": str(p),
                            "new_path": str(sub / new_pm_name),
                        }
                    )

        # migration_state.json
        migration_state_rename: dict[str, str] | None = None
        if not same_name and src_cf in migration_state:
            migration_state_rename = {
                "old_key": src_cf,
                "old_stem": migration_state[src_cf].get("stem") or old_dir.name,
                "new_key": dst_cf,
                "new_stem": new_folder,
            }

        has_changes = bool(
            dir_rename
            or info_rename
            or info_title_change
            or table_media_renames
            or nix_updates
            or popper_media_renames
            or popper_db_updates
            or migration_state_rename
        )
        status = "ready" if has_changes else "unchanged"
        items.append(
            {
                "old_folder": old_dir.name,
                "new_folder": new_folder,
                "vpx_name": vpx_name,
                "status": status,
                "dir_rename": dir_rename,
                "info_rename": info_rename,
                "info_title_change": info_title_change,
                "table_media_renames": table_media_renames,
                "nix_updates": nix_updates,
                "popper_media_renames": popper_media_renames,
                "popper_db_updates": popper_db_updates,
                "migration_state_rename": migration_state_rename,
                "warning": "; ".join(item_warnings),
            }
        )

    ready_items = [it for it in items if it["status"] == "ready"]
    summary = {
        "total_items": len(items),
        "actionable": len(ready_items),
        "dir_renames": sum(1 for it in ready_items if it["dir_rename"]),
        "table_media_renames": sum(
            len(it["table_media_renames"]) for it in ready_items
        ),
        "popper_media_renames": sum(
            len(it["popper_media_renames"]) for it in ready_items
        ),
        "info_updates": sum(
            1
            for it in ready_items
            if it["info_rename"] or it["info_title_change"]
        ),
        "popper_db_updates": sum(len(it["popper_db_updates"]) for it in ready_items),
        "conflicts": sum(1 for it in items if it["status"] == "conflict"),
    }

    return {
        "dry_run": True,
        "dest_tables": str(dest_root),
        "popper_db": str(db_path) if db_path is not None else "",
        "popper_media": str(media_root) if media_root is not None else "",
        "summary": summary,
        "warnings": warnings,
        "items": items,
    }


def plan_bulk_sort_renames(
    dest_tables: Path,
    *,
    style: str = "library",
    stems: Sequence[str] = (),
    popper_db: Path | None = None,
    popper_media: Path | None = None,
    rename_table_media: bool = True,
    rename_popper_media: bool = True,
    update_info: bool = True,
) -> dict[str, Any]:
    """Plan bulk library-sort or strict-article renames for table folders under ``dest_tables``."""

    dest_root = Path(dest_tables)
    stem_filter = {s.strip().casefold() for s in stems if s and s.strip()}
    eff_style = (style or "library").strip().casefold()
    if eff_style not in {"library", "strict"}:
        eff_style = "library"

    renames: list[tuple[str, str]] = []
    if dest_root.is_dir():
        try:
            children = sorted(
                (p for p in dest_root.iterdir() if p.is_dir()),
                key=lambda p: p.name.casefold(),
            )
        except OSError:
            children = []
        for folder in children:
            if stem_filter and folder.name.casefold() not in stem_filter:
                continue
            vpx_path = _find_primary_vpx(folder)
            if vpx_path is None:
                continue
            target = suggest_library_sort_folder(folder.name, eff_style)
            include = target != folder.name
            if not include and update_info:
                _, inspect_info, cur_title = _inspect_info_file(folder, vpx_path.stem)
                if inspect_info is not None and cur_title:
                    new_title = format_info_title(cur_title, eff_style)
                    if new_title and new_title != cur_title:
                        include = True
            if include:
                renames.append((folder.name, target))

    return plan_table_renames(
        dest_root,
        renames,
        popper_db=popper_db,
        popper_media=popper_media,
        rename_table_media=rename_table_media,
        rename_popper_media=rename_popper_media,
        update_info=update_info,
        title_sort_style=eff_style,
    )


def execute_table_renames(
    plan: dict[str, Any],
    *,
    dest_tables: Path | None = None,
    popper_db: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute a planned table rename batch atomically across disk, .info, .nix, POPMedia, DB, and state."""

    summary = plan.get("summary") or {}
    if dry_run:
        return {
            "dry_run": True,
            "renamed_dirs": int(summary.get("dir_renames") or 0),
            "renamed_table_media": int(summary.get("table_media_renames") or 0),
            "renamed_popper_media": int(summary.get("popper_media_renames") or 0),
            "updated_infos": int(summary.get("info_updates") or 0),
            "updated_popper_rows": int(summary.get("popper_db_updates") or 0),
            "failed_count": 0,
            "backup_path": "",
            "details": [],
            "errors": [],
        }

    dest_root = (
        Path(dest_tables)
        if dest_tables is not None
        else Path(str(plan.get("dest_tables") or ""))
    )
    db_raw = (
        str(popper_db)
        if popper_db is not None
        else str(plan.get("popper_db") or "")
    ).strip()
    db_path = Path(db_raw) if db_raw else None
    media_raw = str(plan.get("popper_media") or "").strip()
    media_root = Path(media_raw) if media_raw else None

    items = list(plan.get("items") or [])
    ready_items = [it for it in items if it.get("status") == "ready"]

    has_db_updates = any(bool(it.get("popper_db_updates")) for it in ready_items)
    backup_path = ""
    if has_db_updates and db_path is not None and db_path.is_file():
        running = is_popper_running()
        if running:
            raise RuntimeError(
                f"Close PinUP Popper before updating PUPDatabase.db (running: {', '.join(running)})."
            )
        backup_path = str(backup_popper_db(db_path))

    renamed_dirs = 0
    renamed_table_media = 0
    renamed_popper_media = 0
    updated_infos = 0
    updated_popper_rows = 0
    details: list[dict[str, Any]] = []
    errors: list[str] = []

    pending_db_updates: list[dict[str, Any]] = []
    pending_state_renames: list[dict[str, str]] = []

    for it in ready_items:
        old_folder = str(it.get("old_folder") or "")
        new_folder = str(it.get("new_folder") or "")
        item_detail: dict[str, Any] = {
            "old_folder": old_folder,
            "new_folder": new_folder,
            "dir_renamed": False,
            "table_media_renamed": 0,
            "popper_media_renamed": 0,
            "info_updated": False,
            "nix_updated": 0,
        }
        try:
            old_dir = _find_child_ci(dest_root, old_folder, want_dir=True) or (
                dest_root / old_folder
            )
            new_dir = dest_root / new_folder
            if not is_inside(old_dir, dest_root) or not is_inside(new_dir, dest_root):
                raise ValueError(
                    f"Rename path escapes destination folder: {old_folder} -> {new_folder}"
                )

            # 1. Rename table directory
            if it.get("dir_rename"):
                _safe_rename_path(old_dir, new_dir)
                renamed_dirs += 1
                item_detail["dir_renamed"] = True
                active_dir = new_dir
            else:
                active_dir = old_dir

            # 2. Rename table media files & update .nix image references
            table_media_list = list(it.get("table_media_renames") or [])
            media_map: dict[str, str] = {}
            if table_media_list:
                medias_dir = _find_child_ci(active_dir, "medias", want_dir=True)
                if medias_dir is not None and medias_dir.is_dir():
                    for m_ren in table_media_list:
                        old_m_name = str(m_ren.get("old") or "")
                        new_m_name = str(m_ren.get("new") or "")
                        src_m = _find_child_ci(
                            medias_dir, old_m_name, want_dir=False
                        ) or (medias_dir / old_m_name)
                        dst_m = medias_dir / new_m_name
                        _safe_rename_path(src_m, dst_m)
                        renamed_table_media += 1
                        item_detail["table_media_renamed"] += 1
                        media_map[old_m_name.casefold()] = new_m_name

            nix_list = list(it.get("nix_updates") or [])
            if nix_list:
                # Build full replacement map from nix_updates in case media_map was built above
                nix_media_map = dict(media_map)
                for nix_u in nix_list:
                    for rep in nix_u.get("replacements") or []:
                        old_ref = str(rep.get("old_ref") or "")
                        new_ref = str(rep.get("new_ref") or "")
                        old_fn = old_ref.replace("\\", "/").rsplit("/", 1)[-1]
                        new_fn = new_ref.replace("\\", "/").rsplit("/", 1)[-1]
                        if old_fn and new_fn:
                            nix_media_map[old_fn.casefold()] = new_fn
                for nix_u in nix_list:
                    nix_name = str(nix_u.get("file") or "")
                    nix_path = _find_child_ci(
                        active_dir, nix_name, want_dir=False
                    ) or (active_dir / nix_name)
                    if nix_path.is_file():
                        orig_text = read_text(nix_path)
                        updated_text, nix_changes = _rewrite_nix_text(
                            orig_text, nix_media_map
                        )
                        if nix_changes and updated_text != orig_text:
                            _atomic_write_bytes(
                                nix_path, updated_text.encode("utf-8")
                            )
                            item_detail["nix_updated"] += 1

            # 3. Rename .info file & update Info.Title atomically
            info_changed = False
            info_ren = it.get("info_rename")
            if isinstance(info_ren, dict) and info_ren.get("old") and info_ren.get("new"):
                src_info = _find_child_ci(
                    active_dir, str(info_ren["old"]), want_dir=False
                ) or (active_dir / str(info_ren["old"]))
                dst_info = active_dir / str(info_ren["new"])
                _safe_rename_path(src_info, dst_info)
                info_changed = True

            title_chg = it.get("info_title_change")
            if isinstance(title_chg, dict) and title_chg.get("file") and title_chg.get("new_title"):
                info_file_name = str(title_chg["file"])
                info_path = _find_child_ci(
                    active_dir, info_file_name, want_dir=False
                ) or (active_dir / info_file_name)
                if info_path.is_file():
                    doc = json.loads(read_text(info_path))
                    if isinstance(doc, dict):
                        info_block = doc.get("Info")
                        if not isinstance(info_block, dict):
                            info_block = {}
                            doc["Info"] = info_block
                        info_block["Title"] = str(title_chg["new_title"])
                        _atomic_write_bytes(
                            info_path,
                            (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode(
                                "utf-8"
                            ),
                        )
                        info_changed = True

            if info_changed:
                updated_infos += 1
                item_detail["info_updated"] = True

            # 4. Rename POPMedia files
            for pm_ren in it.get("popper_media_renames") or []:
                folder_sub = str(pm_ren.get("folder") or "")
                old_pm_name = str(pm_ren.get("old") or "")
                new_pm_name = str(pm_ren.get("new") or "")
                if media_root is not None and folder_sub:
                    sub_dir = _find_child_ci(media_root, folder_sub, want_dir=True) or (
                        media_root / folder_sub
                    )
                    src_pm = _find_child_ci(sub_dir, old_pm_name, want_dir=False) or (
                        sub_dir / old_pm_name
                    )
                    dst_pm = sub_dir / new_pm_name
                else:
                    src_pm = Path(str(pm_ren.get("old_path") or ""))
                    dst_pm = Path(str(pm_ren.get("new_path") or ""))
                _safe_rename_path(src_pm, dst_pm)
                renamed_popper_media += 1
                item_detail["popper_media_renamed"] += 1

            # Queue DB & migration_state updates after disk steps succeeded
            for db_upd in it.get("popper_db_updates") or []:
                pending_db_updates.append(db_upd)
            ms_ren = it.get("migration_state_rename")
            if isinstance(ms_ren, dict) and ms_ren.get("old_key") and ms_ren.get("new_key"):
                pending_state_renames.append(ms_ren)

            details.append(item_detail)
        except Exception as exc:
            errors.append(f"{old_folder} -> {new_folder}: {exc}")

    # 5. Apply all popper_db_updates in a single SQLite transaction
    if pending_db_updates and db_path is not None and db_path.is_file():
        conn = sqlite3.connect(str(db_path))
        try:
            game_cols = _db_table_columns(conn, "Games")
            col_map = {c.casefold(): c for c in game_cols}
            gid_col = col_map.get("gameid")
            if not gid_col:
                raise RuntimeError("PUPDatabase.db Games table is missing GameID column.")
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S.000")
            with conn:
                for db_upd in pending_db_updates:
                    gid = int(db_upd["game_id"])
                    changes = db_upd.get("changes") or {}
                    upd_cols: dict[str, Any] = {}
                    for logical_col, chg in changes.items():
                        actual_col = col_map.get(logical_col.casefold())
                        if actual_col:
                            upd_cols[actual_col] = chg["new"]
                    if upd_cols:
                        if "dateupdated" in col_map:
                            upd_cols[col_map["dateupdated"]] = now_str
                        set_sql = ", ".join(f'"{c}" = ?' for c in upd_cols)
                        cur = conn.execute(
                            f'UPDATE Games SET {set_sql} WHERE "{gid_col}" = ?',
                            list(upd_cols.values()) + [gid],
                        )
                        if cur.rowcount:
                            updated_popper_rows += int(cur.rowcount)
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or str(integrity[0]).casefold() != "ok":
                raise RuntimeError(
                    f"SQLite integrity check failed after rename updates: {integrity}"
                )
        finally:
            conn.close()

    # 6. Update migration_state.json keys
    if pending_state_renames:
        state = load_migration_state(dest_root)
        now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
        state_dirty = False
        for ms_ren in pending_state_renames:
            old_k = str(ms_ren["old_key"]).casefold()
            new_k = str(ms_ren["new_key"]).casefold()
            new_stem = str(ms_ren["new_stem"])
            if old_k in state:
                entry = state.pop(old_k)
                entry["stem"] = new_stem
                entry["updated_at"] = now_iso
                state[new_k] = entry
                state_dirty = True
        if state_dirty:
            save_migration_state(dest_root, state)

    return {
        "dry_run": False,
        "renamed_dirs": renamed_dirs,
        "renamed_table_media": renamed_table_media,
        "renamed_popper_media": renamed_popper_media,
        "updated_infos": updated_infos,
        "updated_popper_rows": updated_popper_rows,
        "failed_count": len(errors),
        "backup_path": backup_path,
        "details": details,
        "errors": errors,
    }


__all__ = [
    "execute_table_renames",
    "plan_bulk_sort_renames",
    "plan_table_renames",
    "suggest_library_sort_folder",
]
