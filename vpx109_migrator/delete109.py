"""Safe VPX 10.9 table deletion (Move-to-Trash & Permanent Delete), restore, and purge."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import stat
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .models import (
    _atomic_write_bytes,
    _find_child_ci,
    _norm_win_path_key,
    format_bytes,
    is_inside,
    read_text,
    source_key,
)
from .popper import (
    DEFAULT_POPPER_109_EMU_NAME,
    DEFAULT_RETIRE_STAGING_DIRNAME,
    _db_has_table,
    _db_table_columns,
    _find_vpx_emulators,
    _quote_cols,
    _text,
    backup_popper_db,
    is_popper_running,
    load_migration_state,
    migration_state_path,
    save_migration_state,
)
from .rename_ops import _find_primary_vpx

DEFAULT_DELETE_109_TRASH_DIRNAME = "_deleted_from_109"

_PROTECTED_SPECIAL_DIRS = frozenset(
    {
        DEFAULT_DELETE_109_TRASH_DIRNAME.casefold(),
        DEFAULT_RETIRE_STAGING_DIRNAME.casefold(),
    }
)

_POPMEDIA_INDEX_RE = re.compile(r"^[0-9]{2}$")


def default_delete109_trash_root(dest_tables: Path) -> Path:
    """Return the default sibling trash folder ``<dest_tables.parent>/_deleted_from_109``."""

    return Path(dest_tables).resolve().parent / DEFAULT_DELETE_109_TRASH_DIRNAME


def _is_valid_single_name(raw: str) -> bool:
    s = (raw or "").strip()
    if not s or s in {".", ".."} or "/" in s or "\\" in s:
        return False
    if not s.strip(" ."):
        return False
    if os.path.basename(s) != s:
        return False
    return True


def _measure_dir(path: Path) -> tuple[int, int]:
    """Return ``(size_bytes, file_count)`` for ``path`` without following symlinks."""

    total_bytes = 0
    file_count = 0
    stack: list[str] = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            file_count += 1
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, file_count


def _handle_remove_readonly(func: Any, path: str, exc_info: Any) -> None:
    """Windows-safe ``shutil.rmtree`` error handler that clears read-only attributes."""

    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
    func(path)


def _safe_rmtree(path: Path) -> None:
    shutil.rmtree(path, onerror=_handle_remove_readonly)


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        path.unlink()


def _json_encode_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, (bytes, bytearray)):
            out[k] = {"__b64__": base64.b64encode(bytes(v)).decode("ascii")}
        else:
            out[k] = v
    return out


def _json_decode_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if (
            isinstance(v, dict)
            and len(v) == 1
            and isinstance(v.get("__b64__"), str)
        ):
            out[k] = base64.b64decode(v["__b64__"].encode("ascii"))
        else:
            out[k] = v
    return out


def _load_popper_delete_snapshot(
    popper_db: Path | None,
    dest_tables: Path,
    *,
    emu109_name: str,
) -> dict[str, Any]:
    """Read-only inspection of ``Emulators`` and ``Games`` in ``PUPDatabase.db``."""

    snap: dict[str, Any] = {
        "configured": False,
        "emu109_id": None,
        "emu109_name": emu109_name,
        "emu109_dir_media": "",
        "emulators": {},
        "rows_109": [],
        "all_rows": [],
        "error": "",
    }
    if popper_db is None or not popper_db.is_file():
        return snap

    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = sqlite3.connect(popper_db.as_uri() + "?mode=ro", uri=True)
        except sqlite3.Error:
            conn = sqlite3.connect(str(popper_db))

        if not _db_has_table(conn, "Emulators") or not _db_has_table(conn, "Games"):
            return snap

        snap["configured"] = True
        emu_cols = {c.casefold(): c for c in _db_table_columns(conn, "Emulators")}
        eid_c = emu_cols.get("emuid")
        ename_c = emu_cols.get("emuname")
        dmedia_c = emu_cols.get("dirmedia")
        dgames_c = emu_cols.get("dirgames")

        emulators: dict[int, dict[str, str]] = {}
        if eid_c and ename_c:
            sel_media = f'"{dmedia_c}"' if dmedia_c else "''"
            sel_games = f'"{dgames_c}"' if dgames_c else "''"
            for r in conn.execute(
                f'SELECT "{eid_c}", "{ename_c}", {sel_media}, {sel_games} '
                f'FROM Emulators ORDER BY "{eid_c}"'
            ).fetchall():
                eid = int(r[0])
                emulators[eid] = {
                    "name": _text(r[1]),
                    "dir_media": _text(r[2]),
                    "dir_games": _text(r[3]),
                }
        snap["emulators"] = emulators

        emu109, _legacy = _find_vpx_emulators(conn, dest_tables, emu_name=emu109_name)
        emu109_id = emu109[0] if emu109 is not None else None
        snap["emu109_id"] = emu109_id
        if emu109 is not None:
            snap["emu109_name"] = emu109[1]
            if emu109_id in emulators:
                snap["emu109_dir_media"] = emulators[emu109_id]["dir_media"]

        game_cols = {c.casefold(): c for c in _db_table_columns(conn, "Games")}
        g_id_c = game_cols.get("gameid")
        g_eid_c = game_cols.get("emuid")
        g_name_c = game_cols.get("gamename")
        g_file_c = game_cols.get("gamefilename")
        g_disp_c = game_cols.get("gamedisplay")
        if not (g_id_c and g_eid_c and g_name_c and g_file_c):
            return snap

        sel_disp = f'"{g_disp_c}"' if g_disp_c else "''"
        all_rows: list[dict[str, Any]] = []
        rows_109: list[dict[str, Any]] = []
        for r in conn.execute(
            f'SELECT "{g_id_c}", "{g_eid_c}", "{g_name_c}", "{g_file_c}", {sel_disp} '
            f'FROM Games ORDER BY "{g_id_c}"'
        ).fetchall():
            row_dict = {
                "game_id": int(r[0]),
                "emuid": int(r[1]),
                "game_name": _text(r[2]),
                "game_filename": _text(r[3]),
                "game_display": _text(r[4]),
            }
            all_rows.append(row_dict)
            if emu109_id is not None and row_dict["emuid"] == emu109_id:
                rows_109.append(row_dict)

        snap["all_rows"] = all_rows
        snap["rows_109"] = rows_109
    except sqlite3.Error as exc:
        snap["error"] = f"Failed reading Popper DB {popper_db}: {exc}"
    finally:
        if conn is not None:
            conn.close()
    return snap


def _match_109_rows_for_table(
    rows_109: list[dict[str, Any]],
    folder_name: str,
    vpx_name: str,
    existing_folders_cf: set[str],
) -> list[dict[str, Any]]:
    if not rows_109:
        return []
    folder_cf = folder_name.casefold()
    vpx_cf = vpx_name.casefold()
    matched: list[dict[str, Any]] = []
    for row in rows_109:
        gf_norm = row["game_filename"].replace("/", "\\").strip()
        gf_parts = [p for p in gf_norm.split("\\") if p]
        gf_folder_cf = gf_parts[0].casefold() if len(gf_parts) >= 2 else ""
        gf_base_cf = gf_parts[-1].casefold() if gf_parts else ""

        if gf_folder_cf and gf_folder_cf == folder_cf:
            matched.append(row)
            continue

        belongs_to_other_folder = bool(
            gf_folder_cf
            and gf_folder_cf != folder_cf
            and gf_folder_cf in existing_folders_cf
        )
        if belongs_to_other_folder:
            continue

        if vpx_cf and gf_base_cf == vpx_cf:
            matched.append(row)
            continue
        if row["game_name"] and row["game_name"].casefold() == folder_cf:
            matched.append(row)
    return matched


def plan_delete_109_tables(
    dest_tables: Path,
    stems: Sequence[str],
    *,
    popper_db: Path | None = None,
    popper_media: Path | None = None,
    emu109_name: str = DEFAULT_POPPER_109_EMU_NAME,
    mode: str = "trash",
    remove_popper_db: bool = True,
    remove_popper_media: bool = True,
    trash_root: Path | None = None,
) -> dict[str, Any]:
    """Plan safe deletion (Move-to-Trash or Permanent Delete) of VPX 10.9 table folders."""

    mode_norm = (mode or "").strip().casefold()
    if mode_norm not in {"trash", "permanent"}:
        raise ValueError(f"Unsupported delete mode {mode!r}; expected 'trash' or 'permanent'.")

    dest_root = Path(dest_tables)
    resolved_trash = (
        Path(trash_root) if trash_root is not None else default_delete109_trash_root(dest_root)
    )
    db_path = Path(popper_db) if popper_db is not None else None
    explicit_media = Path(popper_media) if popper_media is not None else None

    warnings: list[str] = []
    skipped: list[dict[str, str]] = []

    # Deduplicate stems case-insensitively while preserving order.
    unique_stems: list[str] = []
    seen_stems_cf: set[str] = set()
    for raw in stems:
        s_str = str(raw or "").strip()
        cf = s_str.casefold()
        if cf in seen_stems_cf:
            continue
        seen_stems_cf.add(cf)
        unique_stems.append(s_str)

    # Snapshot existing immediate subdirectories under dest_tables.
    existing_folders_cf: set[str] = set()
    existing_folder_names: list[str] = []
    if dest_root.is_dir():
        try:
            for child in dest_root.iterdir():
                if child.is_dir():
                    existing_folders_cf.add(child.name.casefold())
                    existing_folder_names.append(child.name)
        except OSError:
            pass

    resolved_dest_parent: Path | None = None
    try:
        resolved_dest_parent = dest_root.resolve()
    except OSError:
        resolved_dest_parent = None

    staged_targets: list[dict[str, Any]] = []
    seen_resolved_dirs_cf: set[str] = set()

    for stem in unique_stems:
        if not _is_valid_single_name(stem):
            skipped.append({"stem": stem, "reason": f"Invalid folder name: {stem!r}"})
            continue
        if stem.casefold() in _PROTECTED_SPECIAL_DIRS:
            skipped.append(
                {
                    "stem": stem,
                    "reason": f"Protected system folder cannot be deleted: {stem}",
                }
            )
            continue
        if not dest_root.is_dir():
            skipped.append(
                {
                    "stem": stem,
                    "reason": f"Destination tables folder does not exist: {dest_root}",
                }
            )
            continue

        table_dir = _find_child_ci(dest_root, stem, want_dir=True)
        if table_dir is None or not table_dir.is_dir():
            skipped.append(
                {
                    "stem": stem,
                    "reason": f"Table folder not found under {dest_root}: {stem}",
                }
            )
            continue
        if table_dir.name.casefold() in _PROTECTED_SPECIAL_DIRS:
            skipped.append(
                {
                    "stem": stem,
                    "reason": f"Protected system folder cannot be deleted: {table_dir.name}",
                }
            )
            continue

        try:
            resolved_dir = table_dir.resolve()
        except OSError as exc:
            skipped.append({"stem": stem, "reason": f"Cannot resolve folder path: {exc}"})
            continue

        if (
            not is_inside(table_dir, dest_root)
            or resolved_dest_parent is None
            or resolved_dir.parent != resolved_dest_parent
        ):
            skipped.append(
                {
                    "stem": stem,
                    "reason": f"Folder path escapes destination tables directory: {table_dir}",
                }
            )
            continue

        dir_cf = table_dir.name.casefold()
        if dir_cf in seen_resolved_dirs_cf:
            continue
        seen_resolved_dirs_cf.add(dir_cf)

        vpx_path = _find_primary_vpx(table_dir)
        vpx_name = vpx_path.name if vpx_path is not None else ""
        size_bytes, file_count = _measure_dir(table_dir)
        staged_targets.append(
            {
                "stem": table_dir.name,
                "table_dir": table_dir,
                "vpx_name": vpx_name,
                "size_bytes": size_bytes,
                "file_count": file_count,
            }
        )

    # Inspect Popper DB read-only.
    pop_snap = _load_popper_delete_snapshot(db_path, dest_root, emu109_name=emu109_name)
    if pop_snap["error"]:
        warnings.append(str(pop_snap["error"]))

    emu109_id: int | None = pop_snap["emu109_id"]
    resolved_emu109_name = str(pop_snap["emu109_name"] or emu109_name)
    emu109_dir_media = str(pop_snap["emu109_dir_media"] or "")

    eff_media: Path | None = None
    if explicit_media is not None and explicit_media.is_dir():
        eff_media = explicit_media
    elif emu109_dir_media and Path(emu109_dir_media).is_dir():
        eff_media = Path(emu109_dir_media)

    eff_media_norm = _norm_win_path_key(str(eff_media)) if eff_media is not None else ""
    emu109_dir_media_norm = _norm_win_path_key(emu109_dir_media)

    def _shares_popmedia(other_dir_media: str) -> bool:
        other_norm = _norm_win_path_key(other_dir_media)
        if not other_norm:
            return True
        if eff_media_norm and other_norm == eff_media_norm:
            return True
        if not emu109_dir_media_norm:
            return True
        return other_norm == emu109_dir_media_norm

    # Match each target table to its 10.9 Games rows.
    deleted_game_ids: set[int] = set()
    for target in staged_targets:
        matched_rows = _match_109_rows_for_table(
            pop_snap["rows_109"],
            target["stem"],
            target["vpx_name"],
            existing_folders_cf,
        )
        target["matched_rows"] = matched_rows
        for r in matched_rows:
            deleted_game_ids.add(int(r["game_id"]))

        matched_game_name = ""
        for r in matched_rows:
            if r["game_name"]:
                matched_game_name = str(r["game_name"])
                break
        target["media_stem"] = matched_game_name or target["stem"]

    # Build protected_media_stems: stem.casefold() -> list[emulator_or_owner_name].
    protected_media_stems: dict[str, list[str]] = {}

    def _add_protected(stem_cf: str, owner: str) -> None:
        if not stem_cf:
            return
        lst = protected_media_stems.setdefault(stem_cf, [])
        if owner and owner not in lst:
            lst.append(owner)

    emulators_map: dict[int, dict[str, str]] = pop_snap["emulators"]
    all_rows: list[dict[str, Any]] = pop_snap["all_rows"]

    for row in all_rows:
        gid = int(row["game_id"])
        if gid in deleted_game_ids:
            continue
        gname_cf = row["game_name"].casefold()
        if not gname_cf:
            continue
        eid = int(row["emuid"])
        if emu109_id is not None and eid == emu109_id:
            _add_protected(gname_cf, resolved_emu109_name)
        else:
            emu_entry = emulators_map.get(eid)
            if emu_entry is None:
                _add_protected(gname_cf, f"Emulator {eid}")
            elif _shares_popmedia(emu_entry["dir_media"]):
                _add_protected(gname_cf, emu_entry["name"] or f"Emulator {eid}")

    if not pop_snap["configured"]:
        deleted_folders_cf = {t["stem"].casefold() for t in staged_targets}
        for sib_name in existing_folder_names:
            sib_cf = sib_name.casefold()
            if sib_cf in deleted_folders_cf or sib_cf in _PROTECTED_SPECIAL_DIRS:
                continue
            _add_protected(sib_cf, sib_name)

    # Scan POPMedia subdirectories once if needed.
    popmedia_subdirs: list[Path] = []
    if remove_popper_media and eff_media is not None and eff_media.is_dir():
        try:
            popmedia_subdirs = sorted(
                (
                    p
                    for p in eff_media.iterdir()
                    if p.is_dir() and not p.is_symlink() and p.name.casefold() != "system"
                ),
                key=lambda p: p.name.casefold(),
            )
        except OSError:
            popmedia_subdirs = []

    subdir_files_cache: list[tuple[Path, list[Path]]] = []
    for sub in popmedia_subdirs:
        try:
            files = sorted(
                (
                    p
                    for p in sub.iterdir()
                    if not p.is_symlink() and p.is_file() and is_inside(p, eff_media)
                ),
                key=lambda p: p.name.casefold(),
            )
        except OSError:
            files = []
        if files:
            subdir_files_cache.append((sub, files))

    all_db_game_names_by_gid: dict[int, str] = {
        int(r["game_id"]): r["game_name"].casefold()
        for r in all_rows
        if r["game_name"]
    }

    claimed_popmedia_keys: set[str] = set()
    items: list[dict[str, Any]] = []

    for idx, target in enumerate(staged_targets):
        stem = target["stem"]
        table_dir = target["table_dir"]
        matched_rows = target["matched_rows"]
        media_stem = target["media_stem"]
        media_stem_cf = media_stem.casefold()
        item_warnings: list[str] = []

        popmedia_files: list[dict[str, Any]] = []
        popmedia_size_bytes = 0
        popmedia_shared_with: list[str] = []

        if remove_popper_media and eff_media is not None:
            if media_stem_cf in protected_media_stems:
                popmedia_shared_with = list(protected_media_stems[media_stem_cf])
                if pop_snap["configured"]:
                    w = (
                        f"POPMedia kept for {stem} "
                        f"(still referenced by {', '.join(popmedia_shared_with)} in PUPDatabase.db)"
                    )
                else:
                    w = (
                        f"POPMedia kept for {stem} "
                        f"(still referenced by {', '.join(popmedia_shared_with)})"
                    )
                item_warnings.append(w)
                warnings.append(w)
            elif subdir_files_cache:
                own_gids = {int(r["game_id"]) for r in matched_rows}
                other_game_names_cf = {
                    gn for gid, gn in all_db_game_names_by_gid.items() if gid not in own_gids
                }
                for j, other_t in enumerate(staged_targets):
                    if j != idx:
                        other_game_names_cf.add(other_t["media_stem"].casefold())
                        other_game_names_cf.add(other_t["stem"].casefold())

                for sub, files in subdir_files_cache:
                    for p in files:
                        p_stem_cf = p.stem.casefold()
                        matched_media = False
                        if p_stem_cf == media_stem_cf:
                            matched_media = True
                        elif p_stem_cf.startswith(media_stem_cf) and len(p_stem_cf) > len(
                            media_stem_cf
                        ):
                            rem = p_stem_cf[len(media_stem_cf) :]
                            if (
                                _POPMEDIA_INDEX_RE.match(rem)
                                and p_stem_cf not in protected_media_stems
                                and p_stem_cf not in other_game_names_cf
                            ):
                                matched_media = True
                        if not matched_media:
                            continue
                        pkey = source_key(p)
                        if pkey in claimed_popmedia_keys:
                            continue
                        try:
                            fsize = p.stat().st_size
                        except OSError:
                            fsize = 0
                        claimed_popmedia_keys.add(pkey)
                        popmedia_files.append(
                            {
                                "folder": sub.name,
                                "name": p.name,
                                "path": str(p),
                                "size_bytes": int(fsize),
                            }
                        )
                        popmedia_size_bytes += int(fsize)

        popper_rows_out = [dict(r) for r in matched_rows] if remove_popper_db else []
        items.append(
            {
                "stem": stem,
                "table_dir": str(table_dir),
                "vpx_name": target["vpx_name"],
                "size_bytes": int(target["size_bytes"]),
                "size_human": format_bytes(int(target["size_bytes"])),
                "file_count": int(target["file_count"]),
                "popper_rows": popper_rows_out,
                "media_stem": media_stem,
                "popmedia_files": popmedia_files,
                "popmedia_size_bytes": popmedia_size_bytes,
                "popmedia_shared_with": popmedia_shared_with,
                "warnings": item_warnings,
            }
        )

    total_popper_rows = sum(len(it["popper_rows"]) for it in items)
    popper_running: list[str] = []
    if remove_popper_db and total_popper_rows > 0:
        popper_running = is_popper_running()
        if popper_running:
            warnings.append(
                "PinUP Popper is currently running "
                f"({', '.join(popper_running)}); close it before deleting PUPDatabase.db entries."
            )

    total_table_bytes = sum(int(it["size_bytes"]) for it in items)
    total_popmedia_bytes = sum(int(it["popmedia_size_bytes"]) for it in items)
    total_bytes = total_table_bytes + total_popmedia_bytes
    summary = {
        "table_count": len(items),
        "skipped_count": len(skipped),
        "total_table_bytes": total_table_bytes,
        "total_table_human": format_bytes(total_table_bytes),
        "popper_row_count": total_popper_rows,
        "popmedia_file_count": sum(len(it["popmedia_files"]) for it in items),
        "popmedia_bytes": total_popmedia_bytes,
        "popmedia_human": format_bytes(total_popmedia_bytes),
        "shared_popmedia_tables": sum(1 for it in items if it["popmedia_shared_with"]),
        "total_bytes": total_bytes,
        "total_human": format_bytes(total_bytes),
    }

    return {
        "mode": mode_norm,
        "dest_tables": str(dest_root),
        "trash_root": str(resolved_trash),
        "popper_db": str(db_path) if db_path is not None else "",
        "popper_media": str(eff_media) if eff_media is not None else "",
        "emu109_id": emu109_id,
        "emu109_name": resolved_emu109_name,
        "remove_popper_db": bool(remove_popper_db),
        "remove_popper_media": bool(remove_popper_media),
        "popper_running": popper_running,
        "items": items,
        "skipped": skipped,
        "warnings": warnings,
        "summary": summary,
    }


def _validate_plan_containment(
    items: list[dict[str, Any]],
    dest_tables: Path,
    popper_media_root: Path | None,
) -> None:
    resolved_dest = dest_tables.resolve()
    for it in items:
        raw_dir = str(it.get("table_dir") or "").strip()
        if not raw_dir:
            raise ValueError(f"Missing table_dir in plan item for {it.get('stem')!r}.")
        tdir = Path(raw_dir)
        if tdir.name.casefold() in _PROTECTED_SPECIAL_DIRS:
            raise ValueError(f"Refusing to delete protected folder: {tdir}")
        if not is_inside(tdir, dest_tables) or tdir.resolve().parent != resolved_dest:
            raise ValueError(
                f"Path containment check failed for table folder {tdir} (must be direct child of {dest_tables})."
            )
        for pm in it.get("popmedia_files") or []:
            pm_raw = str(pm.get("path") or "").strip()
            if not pm_raw:
                raise ValueError(f"Missing POPMedia file path in plan item for {it.get('stem')!r}.")
            pm_path = Path(pm_raw)
            if popper_media_root is None:
                raise ValueError(
                    f"Plan references POPMedia file {pm_path} without popper_media root."
                )
            if not is_inside(pm_path, popper_media_root) or pm_path.resolve() == popper_media_root.resolve():
                raise ValueError(
                    f"Path containment check failed for POPMedia file {pm_path} (outside {popper_media_root})."
                )


def _create_trash_batch_dir(trash_root: Path) -> Path:
    trash_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    batch_dir = trash_root / stamp
    counter = 1
    while batch_dir.exists():
        batch_dir = trash_root / f"{stamp}-{counter}"
        counter += 1
    batch_dir.mkdir(parents=True, exist_ok=True)
    return batch_dir


def execute_delete_109_tables(
    plan: dict[str, Any],
    *,
    confirm_permanent: bool = False,
) -> dict[str, Any]:
    """Execute a planned VPX 10.9 table deletion (Move-to-Trash or Permanent Delete)."""

    mode = str(plan.get("mode") or "").strip().casefold()
    if mode not in {"trash", "permanent"}:
        raise ValueError(f"Unsupported delete mode {mode!r}; expected 'trash' or 'permanent'.")
    if mode == "permanent" and not confirm_permanent:
        raise ValueError("Permanent deletion requires confirm_permanent=True.")

    dest_tables = Path(str(plan.get("dest_tables") or ""))
    trash_root_raw = str(plan.get("trash_root") or "").strip()
    trash_root = (
        Path(trash_root_raw) if trash_root_raw else default_delete109_trash_root(dest_tables)
    )
    popper_db_raw = str(plan.get("popper_db") or "").strip()
    popper_db_path = Path(popper_db_raw) if popper_db_raw else None
    popper_media_raw = str(plan.get("popper_media") or "").strip()
    popper_media_root = Path(popper_media_raw) if popper_media_raw else None

    remove_popper_db = bool(plan.get("remove_popper_db", True))
    items = list(plan.get("items") or [])
    warnings = list(plan.get("warnings") or [])

    total_planned_db_rows = sum(len(it.get("popper_rows") or []) for it in items)
    if (
        remove_popper_db
        and total_planned_db_rows > 0
        and popper_db_path is not None
        and popper_db_path.is_file()
    ):
        running = is_popper_running()
        if running:
            raise RuntimeError(
                f"Close PinUP Popper before modifying PUPDatabase.db (running: {', '.join(running)})."
            )

    # Re-verify path containment for every folder and POPMedia file before touching disk.
    _validate_plan_containment(items, dest_tables, popper_media_root)

    batch_dir: Path | None = None
    if mode == "trash" and items:
        batch_dir = _create_trash_batch_dir(trash_root)

    deleted_tables: list[str] = []
    failed_tables: list[dict[str, str]] = []
    errors: list[str] = []
    popmedia_removed = 0
    total_bytes = 0

    manifest_tables: list[dict[str, Any]] = []
    db_targets: list[tuple[str, list[dict[str, Any]]]] = []

    for it in items:
        stem = str(it.get("stem") or "")
        tdir = Path(str(it.get("table_dir") or ""))
        item_size = int(it.get("size_bytes") or 0)
        folder_moves: list[dict[str, str]] = []
        popmedia_moves: list[dict[str, Any]] = []
        pm_bytes_done = 0

        try:
            if not tdir.is_dir():
                raise FileNotFoundError(f"Table folder no longer exists: {tdir}")

            if mode == "trash":
                assert batch_dir is not None
                staged_table = batch_dir / "tables" / stem
                staged_table.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(tdir), str(staged_table))
                folder_moves.append(
                    {
                        "orig": str(tdir),
                        "trashed": f"tables/{stem}",
                    }
                )
            else:
                _safe_rmtree(tdir)

            for pm in it.get("popmedia_files") or []:
                pm_path = Path(str(pm.get("path") or ""))
                pm_folder = str(pm.get("folder") or "")
                pm_name = str(pm.get("name") or pm_path.name)
                pm_size = int(pm.get("size_bytes") or 0)
                if not pm_path.is_file():
                    continue
                if mode == "trash":
                    assert batch_dir is not None
                    rel_pm = Path("popmedia") / pm_folder / pm_name
                    staged_pm = batch_dir / rel_pm
                    staged_pm.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(pm_path), str(staged_pm))
                    popmedia_moves.append(
                        {
                            "folder": pm_folder,
                            "name": pm_name,
                            "orig": str(pm_path),
                            "trashed": rel_pm.as_posix(),
                            "size_bytes": pm_size,
                        }
                    )
                else:
                    _safe_unlink(pm_path)
                popmedia_removed += 1
                pm_bytes_done += pm_size

            deleted_tables.append(stem)
            total_bytes += item_size + pm_bytes_done

            if it.get("popper_rows"):
                db_targets.append((stem, list(it["popper_rows"])))

            if mode == "trash":
                manifest_tables.append(
                    {
                        "stem": stem,
                        "vpx_name": str(it.get("vpx_name") or ""),
                        "size_bytes": item_size,
                        "file_count": int(it.get("file_count") or 0),
                        "media_stem": str(it.get("media_stem") or stem),
                        "folder_moves": folder_moves,
                        "popmedia_moves": popmedia_moves,
                        "popmedia_size_bytes": pm_bytes_done,
                        "restored": False,
                        "restored_at": "",
                    }
                )
        except Exception as exc:
            err_msg = f"{stem}: {exc}"
            failed_tables.append({"stem": stem, "error": str(exc)})
            errors.append(err_msg)

    # Remove Popper DB rows for successfully deleted tables.
    popper_rows_removed = 0
    popper_db_backup = ""
    manifest_popper_rows: list[dict[str, Any]] = []

    if (
        remove_popper_db
        and db_targets
        and popper_db_path is not None
        and popper_db_path.is_file()
    ):
        popper_db_backup = str(backup_popper_db(popper_db_path, force=True))
        conn = sqlite3.connect(str(popper_db_path))
        try:
            game_cols = _db_table_columns(conn, "Games")
            game_col_map = {c.casefold(): c for c in game_cols}
            games_gid_col = game_col_map.get("gameid")
            if not games_gid_col:
                raise RuntimeError("PUPDatabase.db Games table is missing GameID column.")

            has_pld = _db_has_table(conn, "PlayListDetails")
            pld_cols = _db_table_columns(conn, "PlayListDetails") if has_pld else []
            pld_gid = next((c for c in pld_cols if c.casefold() == "gameid"), None)

            has_stats = _db_has_table(conn, "GamesStats")
            stats_cols = _db_table_columns(conn, "GamesStats") if has_stats else []
            stats_gid = next((c for c in stats_cols if c.casefold() == "gameid"), None)

            has_extra = _db_has_table(conn, "GamesExtra")
            extra_cols = _db_table_columns(conn, "GamesExtra") if has_extra else []
            extra_gid = next((c for c in extra_cols if c.casefold() == "gameid"), None)

            has_hs = _db_has_table(conn, "HighScores")
            hs_cols = _db_table_columns(conn, "HighScores") if has_hs else []
            hs_gid = next((c for c in hs_cols if c.casefold() == "gameid"), None)

            def _snapshot_rows(tbl: str, cols: list[str], gid_col: str | None, gid: int) -> list[dict[str, Any]]:
                if not cols or not gid_col:
                    return []
                rows = conn.execute(
                    f'SELECT {_quote_cols(cols)} FROM "{tbl}" WHERE "{gid_col}" = ?',
                    (gid,),
                ).fetchall()
                return [_json_encode_row(dict(zip(cols, r))) for r in rows]

            with conn:
                seen_gids: set[int] = set()
                for stem, rows_list in db_targets:
                    for prow in rows_list:
                        gid = int(prow["game_id"])
                        if gid in seen_gids:
                            continue
                        seen_gids.add(gid)

                        g_rows = _snapshot_rows("Games", game_cols, games_gid_col, gid)
                        if not g_rows:
                            continue
                        s_rows = _snapshot_rows("GamesStats", stats_cols, stats_gid, gid) if has_stats else []
                        p_rows = _snapshot_rows("PlayListDetails", pld_cols, pld_gid, gid) if has_pld else []
                        e_rows = _snapshot_rows("GamesExtra", extra_cols, extra_gid, gid) if has_extra else []
                        hs_rows = _snapshot_rows("HighScores", hs_cols, hs_gid, gid) if (has_hs and hs_gid) else []

                        if has_pld and pld_gid:
                            conn.execute(
                                f'DELETE FROM "PlayListDetails" WHERE "{pld_gid}" = ?',
                                (gid,),
                            )
                        if has_stats and stats_gid:
                            conn.execute(
                                f'DELETE FROM "GamesStats" WHERE "{stats_gid}" = ?',
                                (gid,),
                            )
                        if has_extra and extra_gid:
                            conn.execute(
                                f'DELETE FROM "GamesExtra" WHERE "{extra_gid}" = ?',
                                (gid,),
                            )
                        if has_hs and hs_gid:
                            conn.execute(
                                f'DELETE FROM "HighScores" WHERE "{hs_gid}" = ?',
                                (gid,),
                            )
                        cur = conn.execute(
                            f'DELETE FROM "Games" WHERE "{games_gid_col}" = ?',
                            (gid,),
                        )
                        popper_rows_removed += int(cur.rowcount or 0)

                        manifest_popper_rows.append(
                            {
                                "table": stem,
                                "game_id": gid,
                                "games": g_rows,
                                "stats": s_rows,
                                "playlists": p_rows,
                                "extra": e_rows,
                                "highscores": hs_rows,
                            }
                        )

            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or str(integrity[0]).casefold() != "ok":
                raise RuntimeError(
                    f"SQLite integrity check failed after delete: {integrity}"
                )
        finally:
            conn.close()

    # Clean up migration_state.json for deleted stems.
    if deleted_tables and migration_state_path(dest_tables).is_file():
        state = load_migration_state(dest_tables)
        dirty = False
        for stem in deleted_tables:
            if state.pop(stem.casefold(), None) is not None:
                dirty = True
        if dirty:
            save_migration_state(dest_tables, state)

    # Write manifest.json in trash mode.
    if mode == "trash" and batch_dir is not None:
        manifest = {
            "version": 1,
            "created_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "dest_tables": str(dest_tables),
            "popper_db": str(popper_db_path) if popper_db_path is not None else "",
            "popper_media": str(popper_media_root) if popper_media_root is not None else "",
            "emu109_id": plan.get("emu109_id"),
            "emu109_name": str(plan.get("emu109_name") or ""),
            "tables": manifest_tables,
            "popper_rows": manifest_popper_rows,
        }
        _atomic_write_bytes(
            batch_dir / "manifest.json",
            (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        )

    return {
        "ok": len(failed_tables) == 0 and len(errors) == 0,
        "mode": mode,
        "batch_id": batch_dir.name if batch_dir is not None else "",
        "batch_dir": str(batch_dir) if batch_dir is not None else "",
        "deleted_tables": deleted_tables,
        "failed_tables": failed_tables,
        "popper_rows_removed": popper_rows_removed,
        "popper_db_backup": popper_db_backup,
        "popmedia_removed": popmedia_removed,
        "total_bytes": total_bytes,
        "total_human": format_bytes(total_bytes),
        "warnings": warnings,
        "errors": errors,
    }


def list_deleted_109_batches(trash_root: Path | None) -> list[dict[str, Any]]:
    """List trash batches under ``trash_root`` (newest-first) with restore availability."""

    if trash_root is None:
        return []
    root = Path(trash_root)
    if not root.is_dir():
        return []

    batches: list[dict[str, Any]] = []
    try:
        children = [p for p in root.iterdir() if p.is_dir() and not p.is_symlink()]
    except OSError:
        return []

    for child in children:
        mf = child / "manifest.json"
        if not mf.is_file():
            continue
        try:
            data = json.loads(read_text(mf))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue

        popper_rows = data.get("popper_rows") or []
        popper_counts_by_table: dict[str, int] = {}
        for pr in popper_rows:
            if not isinstance(pr, dict):
                continue
            tname_cf = str(pr.get("table") or "").casefold()
            if tname_cf:
                popper_counts_by_table[tname_cf] = popper_counts_by_table.get(tname_cf, 0) + 1

        tables_out: list[dict[str, Any]] = []
        for entry in data.get("tables") or []:
            if not isinstance(entry, dict):
                continue
            stem = str(entry.get("stem") or "")
            if not stem:
                continue
            size_bytes = int(entry.get("size_bytes") or 0)
            restored = bool(entry.get("restored"))
            staged_folder = child / "tables" / stem
            can_restore = (
                not restored
                and staged_folder.is_dir()
                and is_inside(staged_folder, child)
            )
            popmedia_moves = entry.get("popmedia_moves") or []
            tables_out.append(
                {
                    "stem": stem,
                    "size_bytes": size_bytes,
                    "size_human": format_bytes(size_bytes),
                    "popmedia_count": len(popmedia_moves),
                    "popper_row_count": popper_counts_by_table.get(stem.casefold(), 0),
                    "restored": restored,
                    "can_restore": can_restore,
                }
            )

        batches.append(
            {
                "batch_id": child.name,
                "batch_dir": str(child),
                "created_at": str(data.get("created_at") or ""),
                "dest_tables": str(data.get("dest_tables") or ""),
                "popper_db": str(data.get("popper_db") or ""),
                "popper_media": str(data.get("popper_media") or ""),
                "tables": tables_out,
            }
        )

    batches.sort(key=lambda b: (b["created_at"], b["batch_id"]), reverse=True)
    return batches


def _validate_trash_batch_dir(trash_root: Path, batch_id: str) -> Path:
    if not _is_valid_single_name(batch_id):
        raise ValueError(f"Invalid batch_id: {batch_id!r}")
    root = Path(trash_root)
    batch_dir = root / batch_id.strip()
    if not is_inside(batch_dir, root) or batch_dir.resolve().parent != root.resolve():
        raise ValueError(f"Batch path escapes trash_root: {batch_id!r}")
    if not batch_dir.is_dir():
        raise FileNotFoundError(f"Trash batch not found: {batch_dir}")
    if not (batch_dir / "manifest.json").is_file():
        raise FileNotFoundError(f"Trash batch manifest not found: {batch_dir / 'manifest.json'}")
    return batch_dir


def restore_deleted_109_table(
    trash_root: Path,
    batch_id: str,
    stem: str,
    *,
    restore_popper_db: bool = True,
    restore_popmedia: bool = True,
) -> dict[str, Any]:
    """Restore a deleted VPX 10.9 table folder, POPMedia, and Popper DB rows from trash."""

    batch_dir = _validate_trash_batch_dir(trash_root, batch_id)
    mf = batch_dir / "manifest.json"
    data = json.loads(read_text(mf))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid manifest format in {mf}")

    stem_clean = (stem or "").strip()
    if not _is_valid_single_name(stem_clean):
        raise ValueError(f"Invalid table stem: {stem!r}")
    stem_cf = stem_clean.casefold()

    target_entry: dict[str, Any] | None = None
    for entry in data.get("tables") or []:
        if isinstance(entry, dict) and str(entry.get("stem") or "").casefold() == stem_cf:
            target_entry = entry
            break
    if target_entry is None:
        raise ValueError(f"Table {stem!r} not found in batch {batch_dir.name}.")
    if target_entry.get("restored"):
        raise ValueError(f"Table {stem!r} in batch {batch_dir.name} has already been restored.")

    entry_stem = str(target_entry.get("stem") or stem_clean)
    dest_tables_raw = str(data.get("dest_tables") or "").strip()
    if not dest_tables_raw:
        raise ValueError(f"Manifest {mf} is missing dest_tables.")
    dest_tables = Path(dest_tables_raw)

    src_table_dir = batch_dir / "tables" / entry_stem
    if not is_inside(src_table_dir, batch_dir) or not src_table_dir.is_dir():
        raise FileNotFoundError(f"Trashed table folder not found: {src_table_dir}")

    target_table_dir = dest_tables / entry_stem
    existing_ci = _find_child_ci(dest_tables, entry_stem) if dest_tables.is_dir() else None
    if target_table_dir.exists() or existing_ci is not None:
        raise FileExistsError(
            f"Cannot restore {entry_stem}: destination already exists at {existing_ci or target_table_dir}."
        )

    popper_db_raw = str(data.get("popper_db") or "").strip()
    popper_db_path = Path(popper_db_raw) if popper_db_raw else None
    popper_media_raw = str(data.get("popper_media") or "").strip()
    popper_media_root = Path(popper_media_raw) if popper_media_raw else None

    t_popper = [
        r
        for r in (data.get("popper_rows") or [])
        if isinstance(r, dict) and str(r.get("table") or "").casefold() == stem_cf
    ]
    if (
        restore_popper_db
        and t_popper
        and popper_db_path is not None
        and popper_db_path.is_file()
    ):
        running = is_popper_running()
        if running:
            raise RuntimeError(
                f"Close PinUP Popper before restoring PUPDatabase.db rows (running: {', '.join(running)})."
            )

    warnings: list[str] = []

    # 1. Move table folder back to dest_tables / stem.
    dest_tables.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_table_dir), str(target_table_dir))

    # 2. Restore POPMedia files if requested (never overwrite existing files).
    popmedia_restored = 0
    if restore_popmedia:
        for pm in target_entry.get("popmedia_moves") or []:
            if not isinstance(pm, dict):
                continue
            trashed_rel = str(pm.get("trashed") or "").strip()
            orig_raw = str(pm.get("orig") or "").strip()
            if not trashed_rel or not orig_raw:
                continue
            src_pm = batch_dir / trashed_rel
            if not is_inside(src_pm, batch_dir) or not src_pm.is_file():
                warnings.append(f"Trashed POPMedia file missing: {trashed_rel}")
                continue
            orig_pm = Path(orig_raw)
            if popper_media_root is not None and not is_inside(orig_pm, popper_media_root):
                warnings.append(
                    f"Skipped restoring POPMedia outside POPMedia root: {orig_pm}"
                )
                continue
            existing_pm = (
                _find_child_ci(orig_pm.parent, orig_pm.name)
                if orig_pm.parent.is_dir()
                else None
            )
            if orig_pm.exists() or existing_pm is not None:
                warnings.append(
                    f"Skipped restoring POPMedia {orig_pm.name} in {pm.get('folder', '')}: "
                    "destination already exists"
                )
                continue
            orig_pm.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src_pm), str(orig_pm))
            popmedia_restored += 1

    # 3. Restore Popper DB rows if requested.
    popper_rows_restored = 0
    popper_db_backup = ""
    if (
        restore_popper_db
        and t_popper
        and popper_db_path is not None
        and popper_db_path.is_file()
    ):
        popper_db_backup = str(backup_popper_db(popper_db_path, force=True))
        conn = sqlite3.connect(str(popper_db_path))
        try:
            game_table_info = conn.execute("PRAGMA table_info(Games)").fetchall()
            game_cols = [str(r[1]) for r in game_table_info]
            game_col_map = {c.casefold(): c for c in game_cols}
            games_gid_col = game_col_map.get("gameid")

            with conn:
                for snap_rec in t_popper:
                    effective_gid: Any = snap_rec.get("game_id")

                    if games_gid_col and snap_rec.get("games"):
                        for raw_g in snap_rec.get("games") or []:
                            g_dict = _json_decode_row(raw_g)
                            filtered_g = {
                                game_col_map[k.casefold()]: v
                                for k, v in g_dict.items()
                                if k.casefold() in game_col_map
                            }
                            if not filtered_g:
                                continue
                            orig_gid = filtered_g.get(games_gid_col)
                            gid_taken = False
                            if orig_gid is not None:
                                gid_taken = (
                                    conn.execute(
                                        f'SELECT 1 FROM "Games" WHERE "{games_gid_col}" = ?',
                                        (orig_gid,),
                                    ).fetchone()
                                    is not None
                                )
                            if gid_taken:
                                insert_g = {
                                    k: v for k, v in filtered_g.items() if k != games_gid_col
                                }
                                if insert_g:
                                    cur = conn.execute(
                                        f'INSERT INTO "Games" ({_quote_cols(list(insert_g))}) '
                                        f"VALUES ({', '.join('?' for _ in insert_g)})",
                                        list(insert_g.values()),
                                    )
                                    effective_gid = int(cur.lastrowid)
                                    popper_rows_restored += int(cur.rowcount or 0)
                                    warnings.append(
                                        f"Popper GameID {orig_gid} was already in use; "
                                        f"restored '{entry_stem}' under new GameID {effective_gid}"
                                    )
                            else:
                                cur = conn.execute(
                                    f'INSERT OR IGNORE INTO "Games" ({_quote_cols(list(filtered_g))}) '
                                    f"VALUES ({', '.join('?' for _ in filtered_g)})",
                                    list(filtered_g.values()),
                                )
                                effective_gid = orig_gid
                                popper_rows_restored += int(cur.rowcount or 0)

                    for tbl_name, snap_key in (
                        ("GamesExtra", "extra"),
                        ("PlayListDetails", "playlists"),
                        ("GamesStats", "stats"),
                        ("HighScores", "highscores"),
                    ):
                        if not _db_has_table(conn, tbl_name):
                            continue
                        tinfo = conn.execute(f"PRAGMA table_info({tbl_name})").fetchall()
                        valid_cols = [str(r[1]) for r in tinfo]
                        col_map = {c.casefold(): c for c in valid_cols}
                        if tbl_name == "HighScores" and "gameid" not in col_map:
                            continue
                        child_gid_col = col_map.get("gameid")
                        pk_cols = [
                            str(r[1])
                            for r in tinfo
                            if int(r[5] or 0) > 0 and str(r[1]).casefold() != "gameid"
                        ]

                        for raw_child in snap_rec.get(snap_key) or []:
                            c_dict = _json_decode_row(raw_child)
                            filtered = {
                                col_map[k.casefold()]: v
                                for k, v in c_dict.items()
                                if k.casefold() in col_map
                            }
                            if not filtered:
                                continue
                            if child_gid_col and effective_gid is not None:
                                filtered[child_gid_col] = effective_gid

                            # If a single non-GameID primary key (e.g. UniqueID) was reused,
                            # drop it so SQLite assigns a fresh autoincrement ID.
                            if len(pk_cols) == 1 and pk_cols[0] in filtered:
                                pk_col = pk_cols[0]
                                pk_val = filtered[pk_col]
                                if pk_val is not None:
                                    pk_taken = (
                                        conn.execute(
                                            f'SELECT 1 FROM "{tbl_name}" WHERE "{pk_col}" = ?',
                                            (pk_val,),
                                        ).fetchone()
                                        is not None
                                    )
                                    if pk_taken:
                                        del filtered[pk_col]

                            if not filtered:
                                continue
                            cur = conn.execute(
                                f'INSERT OR IGNORE INTO "{tbl_name}" ({_quote_cols(list(filtered))}) '
                                f"VALUES ({', '.join('?' for _ in filtered)})",
                                list(filtered.values()),
                            )
                            popper_rows_restored += int(cur.rowcount or 0)

            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or str(integrity[0]).casefold() != "ok":
                raise RuntimeError(
                    f"SQLite integrity check failed after restore: {integrity}"
                )
        finally:
            conn.close()

    # 4. Mark table restored in manifest.json atomically.
    target_entry["restored"] = True
    target_entry["restored_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    _atomic_write_bytes(
        mf,
        (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    )

    return {
        "ok": True,
        "stem": entry_stem,
        "batch_id": batch_dir.name,
        "restored_folder": str(target_table_dir),
        "popmedia_restored": popmedia_restored,
        "popper_rows_restored": popper_rows_restored,
        "popper_db_backup": popper_db_backup,
        "warnings": warnings,
    }


def purge_deleted_109_batch(trash_root: Path, batch_id: str) -> dict[str, Any]:
    """Permanently delete a trash batch directory under ``trash_root``."""

    batch_dir = _validate_trash_batch_dir(trash_root, batch_id)
    freed_bytes, _ = _measure_dir(batch_dir)
    _safe_rmtree(batch_dir)
    return {
        "ok": True,
        "batch_id": batch_dir.name,
        "freed_bytes": freed_bytes,
        "freed_human": format_bytes(freed_bytes),
    }


__all__ = [
    "DEFAULT_DELETE_109_TRASH_DIRNAME",
    "default_delete109_trash_root",
    "execute_delete_109_tables",
    "list_deleted_109_batches",
    "plan_delete_109_tables",
    "purge_deleted_109_batch",
    "restore_deleted_109_table",
]
