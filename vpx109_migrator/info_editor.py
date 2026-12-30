"""Editable `.info` and PinUP Popper `PUPDatabase.db` metadata editor for VPX 10.9 tables."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import _atomic_write_bytes, _find_child_ci, is_inside, read_text
from .popper import (
    DEFAULT_POPPER_109_EMU_NAME,
    _csv_list,
    _db_has_table,
    _db_table_columns,
    _find_vpx_emulators,
    _positive_int,
    _text,
    backup_popper_db,
    is_popper_running,
)
from .rename_ops import _find_primary_vpx, _match_109_popper_row
from .vps import clean_version_prefix, format_info_title

# (field_key, info_section, info_key, popper_col, field_kind)
_FIELD_SPECS: tuple[tuple[str, str, str, str, str], ...] = (
    ("title", "Info", "Title", "GameDisplay", "str"),
    ("manufacturer", "Info", "Manufacturer", "Manufact", "str"),
    ("year", "Info", "Year", "GameYear", "int"),
    ("table_type", "Info", "Type", "GameType", "str"),
    ("theme", "Info", "Theme", "GameTheme", "str"),
    ("authors", "Info", "Authors", "Author", "list_comma_space"),
    ("designer", "Info", "Designer", "DesignedBy", "str"),
    ("players", "Info", "Players", "NumPlayers", "int"),
    ("version", "Info", "Version", "GAMEVER", "version"),
    ("rom", "Info", "ROM", "ROM", "str"),
    ("ipdb_id", "Info", "IPDBId", "IPDBNum", "str"),
    ("vps_id", "Info", "VPSId", "WEBGameID", "str"),
    ("tags", "User", "Tags", "TAGS", "list_comma"),
    ("description", "Info", "Description", "Notes", "str"),
)


def _empty_fields() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, _sec, _ikey, _pcol, kind in _FIELD_SPECS:
        if kind == "int":
            out[key] = None
        elif kind.startswith("list"):
            out[key] = []
        else:
            out[key] = ""
    return out


def _resolve_table_dir(dest_tables: Path, stem: str) -> Path:
    """Validate ``stem`` resolves to a direct child directory inside ``dest_tables``."""

    dest_root = Path(dest_tables)
    if not dest_root.is_dir():
        raise FileNotFoundError(f"Destination tables directory not found: {dest_root}")
    clean_stem = str(stem or "").strip()
    if (
        not clean_stem
        or clean_stem in {".", ".."}
        or "/" in clean_stem
        or "\\" in clean_stem
        or "\x00" in clean_stem
    ):
        raise ValueError(f"Invalid table stem: {stem!r}")
    table_dir = _find_child_ci(dest_root, clean_stem, want_dir=True)
    if table_dir is None or not table_dir.is_dir():
        raise FileNotFoundError(f"Table folder not found under {dest_root}: {clean_stem}")
    if not is_inside(table_dir, dest_root) or table_dir.parent.resolve() != dest_root.resolve():
        raise ValueError(f"Table folder must be a direct child of {dest_root}: {table_dir}")
    return table_dir


def _locate_info_path(table_dir: Path, vpx_stem: str) -> Path:
    """Locate ``<Table>.info`` (or ``<vpx_stem>.info``), defaulting to ``<Table>.info``."""

    candidates = [f"{table_dir.name}.info"]
    if vpx_stem and vpx_stem.casefold() != table_dir.name.casefold():
        candidates.append(f"{vpx_stem}.info")
    for candidate in candidates:
        found = _find_child_ci(table_dir, candidate, want_dir=False)
        if found is not None:
            return found
    return table_dir / f"{table_dir.name}.info"


def _load_info_doc(info_path: Path) -> dict[str, Any]:
    if not info_path.is_file():
        return {}
    try:
        parsed = json.loads(read_text(info_path))
    except (OSError, ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_int_field(value: Any, field_name: str, *, strict: bool) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        if strict:
            raise ValueError(f"Invalid integer for '{field_name}': {value!r}")
        return None
    if isinstance(value, int):
        if value > 0:
            return value
        if value == 0 or not strict:
            return None
        raise ValueError(f"Value for '{field_name}' must be positive: {value}")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            num = int(text)
        except ValueError:
            if strict:
                raise ValueError(f"Invalid integer for '{field_name}': {value!r}") from None
            return None
        if num > 0:
            return num
        if num == 0 or not strict:
            return None
        raise ValueError(f"Value for '{field_name}' must be positive: {num}")
    if strict:
        raise ValueError(f"Invalid integer for '{field_name}': {value!r}")
    return None


def _normalize_str_list(value: Any, field_name: str, *, strict: bool) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if item is not None and str(item).strip()]
    if strict:
        raise ValueError(f"Invalid list/string value for '{field_name}': {value!r}")
    return []


def _extract_info_fields(doc: dict[str, Any]) -> dict[str, Any]:
    info = doc.get("Info") if isinstance(doc.get("Info"), dict) else {}
    user = doc.get("User") if isinstance(doc.get("User"), dict) else {}
    out = _empty_fields()
    for key, sec, ikey, _pcol, kind in _FIELD_SPECS:
        block = info if sec == "Info" else user
        raw = block.get(ikey)
        if kind == "int":
            out[key] = _parse_int_field(raw, key, strict=False)
        elif kind.startswith("list"):
            out[key] = _normalize_str_list(raw, key, strict=False)
        else:
            out[key] = _text(raw)
    return out


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    try:
        return sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        return sqlite3.connect(str(db_path))


def _find_109_popper_row(
    conn: sqlite3.Connection,
    dest_tables: Path,
    folder_name: str,
    vpx_name: str,
    emu109_name: str,
) -> dict[str, Any] | None:
    """Locate the matching VPX 10.9 ``Games`` row and return its column values."""

    if not _db_has_table(conn, "Emulators") or not _db_has_table(conn, "Games"):
        return None
    emu109, _legacy = _find_vpx_emulators(conn, dest_tables, emu_name=emu109_name)
    if emu109 is None:
        return None
    emu109_id = emu109[0]

    game_cols = _db_table_columns(conn, "Games")
    col_map = {c.casefold(): c for c in game_cols}
    req_keys = ("gameid", "emuid", "gamename", "gamefilename")
    if not all(k in col_map for k in req_keys):
        return None

    select_keys = ["gameid", "emuid", "gamename", "gamefilename"]
    for _key, _sec, _ikey, pcol, _kind in _FIELD_SPECS:
        pcol_cf = pcol.casefold()
        if pcol_cf in col_map and pcol_cf not in select_keys:
            select_keys.append(pcol_cf)

    select_cols = [col_map[k] for k in select_keys]
    col_sql = ", ".join(f'"{c}"' for c in select_cols)
    gid_c = col_map["gameid"]
    eid_c = col_map["emuid"]

    rows_109: list[dict[str, Any]] = []
    for raw_row in conn.execute(
        f'SELECT {col_sql} FROM Games WHERE "{eid_c}" = ? ORDER BY "{gid_c}"',
        (emu109_id,),
    ).fetchall():
        vals = {select_keys[idx]: raw_row[idx] for idx in range(len(select_keys))}
        rows_109.append(
            {
                "game_id": int(vals["gameid"]),
                "emuid": int(vals["emuid"]),
                "game_name": _text(vals["gamename"]),
                "game_filename": _text(vals["gamefilename"]),
                "values": vals,
            }
        )

    matched = _match_109_popper_row(rows_109, folder_name, vpx_name)
    if matched is None and vpx_name:
        vpx_cf = vpx_name.casefold()
        for row in rows_109:
            gf_norm = row["game_filename"].replace("/", "\\").strip().casefold()
            if gf_norm == vpx_cf:
                matched = row
                break
    return matched


def _extract_popper_fields(row: dict[str, Any] | None) -> dict[str, Any]:
    out = _empty_fields()
    if row is None:
        return out
    vals = row.get("values") or {}
    for key, _sec, _ikey, pcol, kind in _FIELD_SPECS:
        raw = vals.get(pcol.casefold())
        if kind == "int":
            out[key] = _positive_int(raw)
        elif kind.startswith("list"):
            out[key] = _csv_list(raw)
        else:
            out[key] = _text(raw)
    return out


def read_editable_table_info(
    dest_tables: Path,
    stem: str,
    *,
    popper_db: Path | None = None,
    emu109_name: str = DEFAULT_POPPER_109_EMU_NAME,
) -> dict[str, Any]:
    """Read editable `.info` and PinUP Popper 10.9 metadata for one VPX 10.9 table."""

    dest_root = Path(dest_tables)
    table_dir = _resolve_table_dir(dest_root, stem)
    vpx_path = _find_primary_vpx(table_dir)
    vpx_name = vpx_path.name if vpx_path is not None else ""
    vpx_stem = vpx_path.stem if vpx_path is not None else ""

    info_path = _locate_info_path(table_dir, vpx_stem)
    has_info = info_path.is_file()
    doc = _load_info_doc(info_path) if has_info else {}
    info_fields = _extract_info_fields(doc)

    matched_row: dict[str, Any] | None = None
    if popper_db is not None:
        db_path = Path(popper_db)
        if db_path.is_file():
            conn: sqlite3.Connection | None = None
            try:
                conn = _open_readonly_sqlite(db_path)
                matched_row = _find_109_popper_row(
                    conn, dest_root, table_dir.name, vpx_name, emu109_name
                )
            except sqlite3.Error:
                matched_row = None
            finally:
                if conn is not None:
                    conn.close()

    popper_fields = _extract_popper_fields(matched_row)
    fields = _empty_fields()
    for key, _sec, _ikey, _pcol, kind in _FIELD_SPECS:
        i_val = info_fields[key]
        p_val = popper_fields[key]
        if kind == "int":
            fields[key] = i_val if i_val is not None else p_val
        elif kind.startswith("list"):
            fields[key] = list(i_val) if i_val else list(p_val)
        elif kind == "version":
            chosen = i_val or p_val
            fields[key] = clean_version_prefix(chosen) if chosen else ""
        else:
            fields[key] = i_val or p_val

    if not fields["title"]:
        fields["title"] = table_dir.name

    title_suggestions = {
        "library": format_info_title(fields["title"], "library"),
        "strict": format_info_title(fields["title"], "strict"),
    }

    return {
        "fields": fields,
        "info_fields": info_fields,
        "popper_fields": popper_fields,
        "has_info": has_info,
        "info_path": str(info_path),
        "in_popper_109": matched_row is not None,
        "popper_game_id": matched_row["game_id"] if matched_row is not None else None,
        "popper_game_name": matched_row["game_name"] if matched_row is not None else "",
        "popper_running": is_popper_running(),
        "vpx_name": vpx_name,
        "folder_name": table_dir.name,
        "title_suggestions": title_suggestions,
    }


def _normalize_save_inputs(fields: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(fields, dict):
        raise ValueError("fields must be a dictionary")
    normalized: dict[str, Any] = {}
    for key, _sec, _ikey, _pcol, kind in _FIELD_SPECS:
        if key not in fields:
            continue
        raw = fields[key]
        if kind == "int":
            normalized[key] = _parse_int_field(raw, key, strict=True)
        elif kind.startswith("list"):
            normalized[key] = _normalize_str_list(raw, key, strict=True)
        elif kind == "version":
            text = _text(raw)
            normalized[key] = clean_version_prefix(text) if text else ""
        else:
            normalized[key] = _text(raw)
    return normalized


def save_editable_table_info(
    dest_tables: Path,
    stem: str,
    fields: dict[str, Any],
    *,
    popper_db: Path | None = None,
    emu109_name: str = DEFAULT_POPPER_109_EMU_NAME,
    update_popper: bool = True,
) -> dict[str, Any]:
    """Save editable metadata to ``<Table>.info`` and optionally ``PUPDatabase.db``."""

    dest_root = Path(dest_tables)
    table_dir = _resolve_table_dir(dest_root, stem)
    norm_inputs = _normalize_save_inputs(fields)

    vpx_path = _find_primary_vpx(table_dir)
    vpx_name = vpx_path.name if vpx_path is not None else ""
    vpx_stem = vpx_path.stem if vpx_path is not None else ""
    info_path = _locate_info_path(table_dir, vpx_stem)

    warnings: list[str] = []
    db_path: Path | None = Path(popper_db) if popper_db is not None else None
    matched_game_id: int | None = None

    if update_popper and db_path is not None:
        if not db_path.is_file():
            warnings.append(f"Popper database not found: {db_path}")
        else:
            conn_ro: sqlite3.Connection | None = None
            try:
                conn_ro = _open_readonly_sqlite(db_path)
                matched = _find_109_popper_row(
                    conn_ro, dest_root, table_dir.name, vpx_name, emu109_name
                )
                if matched is not None:
                    matched_game_id = matched["game_id"]
                else:
                    warnings.append(
                        f"No matching VPX 10.9 row found in {db_path.name} for '{table_dir.name}'."
                    )
            finally:
                if conn_ro is not None:
                    conn_ro.close()

            if matched_game_id is not None:
                running = is_popper_running()
                if running:
                    raise RuntimeError(
                        f"PinUP Popper is currently running ({', '.join(running)}). "
                        "Close Popper first or uncheck 'Also update Popper DB'."
                    )

    orig_doc = _load_info_doc(info_path)
    doc: dict[str, Any] = json.loads(json.dumps(orig_doc))
    info_block = doc.get("Info")
    if not isinstance(info_block, dict):
        info_block = {}
        doc["Info"] = info_block

    orig_user = doc.get("User")
    user_existed = isinstance(orig_user, dict)
    user_block: dict[str, Any] = orig_user if user_existed else {}

    for key, sec, ikey, _pcol, kind in _FIELD_SPECS:
        if key not in norm_inputs:
            if key == "title" and not _text(info_block.get("Title")):
                info_block["Title"] = table_dir.name
            continue
        val = norm_inputs[key]
        target_block = info_block if sec == "Info" else user_block
        if kind == "int":
            if val is not None and val > 0:
                target_block[ikey] = val
            else:
                target_block.pop(ikey, None)
        elif kind.startswith("list"):
            if val:
                target_block[ikey] = list(val)
            else:
                target_block.pop(ikey, None)
        else:
            if val:
                target_block[ikey] = val
            else:
                target_block.pop(ikey, None)

    if user_block:
        doc["User"] = user_block
    elif user_existed or "User" in doc:
        doc.pop("User", None)

    payload = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write_bytes(info_path, payload)

    popper_updated = False
    popper_columns_updated: list[str] = []
    popper_db_backup = ""

    if update_popper and db_path is not None and matched_game_id is not None and norm_inputs:
        conn_cols = _open_readonly_sqlite(db_path)
        try:
            game_cols = _db_table_columns(conn_cols, "Games")
        finally:
            conn_cols.close()

        col_map = {c.casefold(): c for c in game_cols}
        gid_col = col_map.get("gameid")
        if not gid_col:
            raise RuntimeError("PUPDatabase.db Games table is missing GameID column.")

        upd_cols: dict[str, Any] = {}
        for key, _sec, _ikey, pcol, kind in _FIELD_SPECS:
            if key not in norm_inputs:
                continue
            actual_col = col_map.get(pcol.casefold())
            if not actual_col:
                continue
            val = norm_inputs[key]
            if kind == "int":
                upd_cols[actual_col] = val if (val is not None and val > 0) else None
            elif kind == "list_comma_space":
                upd_cols[actual_col] = ", ".join(val)
            elif kind == "list_comma":
                upd_cols[actual_col] = ",".join(val)
            else:
                upd_cols[actual_col] = val

        if upd_cols:
            backup_path = backup_popper_db(db_path)
            popper_db_backup = str(backup_path)
            conn_rw = sqlite3.connect(str(db_path))
            try:
                set_sql = ", ".join(f'"{c}" = ?' for c in upd_cols)
                with conn_rw:
                    conn_rw.execute(
                        f'UPDATE Games SET {set_sql} WHERE "{gid_col}" = ?',
                        list(upd_cols.values()) + [matched_game_id],
                    )
                integrity = conn_rw.execute("PRAGMA integrity_check").fetchone()
                if not integrity or str(integrity[0]).casefold() != "ok":
                    raise RuntimeError(
                        f"SQLite integrity check failed after metadata update: {integrity}"
                    )
                popper_updated = True
                popper_columns_updated = list(upd_cols.keys())
            finally:
                conn_rw.close()

    saved_fields = _extract_info_fields(doc)
    return {
        "ok": True,
        "stem": table_dir.name,
        "info_path": str(info_path),
        "info_updated": True,
        "popper_updated": popper_updated,
        "popper_game_id": matched_game_id,
        "popper_columns_updated": popper_columns_updated,
        "popper_db_backup": popper_db_backup,
        "fields": saved_fields,
        "warnings": warnings,
    }


__all__ = [
    "read_editable_table_info",
    "save_editable_table_info",
]
