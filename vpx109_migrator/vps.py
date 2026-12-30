"""Virtual Pinball Spreadsheet (vps-db) cache, search, auto-matcher, and update tracker."""

from __future__ import annotations

from difflib import SequenceMatcher
import gzip
import json
from pathlib import Path
import re
import time
from typing import Any, Sequence
import urllib.error
import urllib.parse
import urllib.request

from .models import _atomic_write_bytes, clean_rom_name, read_text

VPS_METADATA_FIELDS: tuple[str, ...] = (
    "title", "authors", "manufacturer", "year", "ipdb",
    "type", "theme", "designer", "players", "features",
)
DEFAULT_VPS_SYNC_FIELDS: tuple[str, ...] = (
    "authors", "manufacturer", "year", "ipdb",
    "type", "theme", "designer", "players",
)


def normalize_vps_sync_fields(raw: Any) -> list[str]:
    """Normalize a list or comma-separated string of VPS metadata categories in canonical order."""
    if raw is None:
        return list(DEFAULT_VPS_SYNC_FIELDS)
    if isinstance(raw, str):
        tokens = {part.strip().casefold() for part in raw.split(",") if part.strip()}
    elif isinstance(raw, (list, tuple, set, frozenset)):
        tokens = {
            str(item).strip().casefold()
            for item in raw
            if item is not None and str(item).strip()
        }
    else:
        return list(DEFAULT_VPS_SYNC_FIELDS)
    return [field for field in VPS_METADATA_FIELDS if field in tokens]


VPS_LAST_UPDATED_URL = (
    "https://raw.githubusercontent.com/VirtualPinballSpreadsheet/vps-db/main/lastUpdated.json"
)
VPS_DB_URL = (
    "https://raw.githubusercontent.com/VirtualPinballSpreadsheet/vps-db/main/db/vpsdb.json"
)

_USER_AGENT = "vpx109-migrator"
_CACHE_DB_NAME = "vpsdb.json"
_CACHE_META_NAME = "vps_meta.json"

_IPDB_URL_ID_RE = re.compile(r"[?&]id=(\d+)", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_PAREN_GROUP_RE = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
_VERSION_TOKEN_RE = re.compile(r"\bv?(\d+(?:\.\d+)+[a-z]?)\b", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_VPMU_WORD_RE = re.compile(r"\bvpmu\b", re.IGNORECASE)
_AUTHOR_SPLIT_RE = re.compile(r"(?:\s*(?:,|;|/|&|\+|\|)\s*|\s+\band\b\s+)", re.IGNORECASE)
_MOD_TAG_RE = re.compile(r"\s*[\(\[\{]\s*mod\s*[\)\]\}]", re.IGNORECASE)

# Canonical equivalent sets (compact alphanumeric keys) for common VPX authors/teams.
_AUTHOR_ALIAS_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"vpw", "vpinworkshop", "vpworkshop"}),
    frozenset({"jpsalas", "jpsalasmod"}),
    frozenset({"bigus", "bigus1"}),
    frozenset({"flupper", "flupper1"}),
    frozenset({"slydog", "slydog43"}),
    frozenset({"nfozzy", "nfozz"}),
    frozenset({"rothbauer", "rothbauerw"}),
    frozenset({"siggi", "siggis"}),
    frozenset({"32assassin", "32a"}),
    frozenset({"bord", "bords"}),
)
_AUTHOR_ALIAS_MAP: dict[str, frozenset[str]] = {
    key: group for group in _AUTHOR_ALIAS_GROUPS for key in group
}

# Tokens commonly found in VPX filenames/folders that are not part of a table's title.
_NOISE_TOKENS = frozenset(
    {
        "vpx",
        "vp10",
        "vpw",
        "mod",
        "vr",
        "4k",
        "hd",
        "fss",
        "nfozzy",
        "fleep",
        "lut",
        "physics",
        "b2s",
        "pup",
        "rom",
        "altcolor",
        "altsound",
        "table",
        "release",
        "final",
        "update",
        "patch",
        "vpu",
    }
)


def default_vps_cache_dir(dest_tables: Path) -> Path:
    """Return the default ``_cache`` sibling directory next to ``dest_tables``."""

    return Path(dest_tables).parent / "_cache"


def _str(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return []


def _compact_author_key(text: str) -> str:
    """Normalize an author string to lowercase alphanumeric characters only."""
    return _NON_ALNUM_RE.sub("", (text or "").casefold())


def _author_equivalents(text: str) -> set[str]:
    """Return the compact author key and any known alias-group equivalents."""
    key = _compact_author_key(text)
    if not key:
        return set()
    group = _AUTHOR_ALIAS_MAP.get(key)
    return set(group) if group is not None else {key}


def _expand_author_names(raw_values: Sequence[str]) -> list[str]:
    """Split multi-author strings, strip mod tags/delimiters, and deduplicate preserving order."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        text = _str(raw)
        if not text:
            continue
        for part in _AUTHOR_SPLIT_RE.split(text):
            cleaned = _MOD_TAG_RE.sub(" ", part)
            cleaned = cleaned.strip(" \t\r\n()[]{}")
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if not cleaned or cleaned.casefold() == "mod":
                continue
            cf = cleaned.casefold()
            if cf not in seen:
                seen.add(cf)
                out.append(cleaned)
    return out


def _normalize_authors(value: Any) -> list[str]:
    if isinstance(value, str):
        parts = [p.strip() for p in re.split(r"[,;&]+", value) if p.strip()]
        return parts
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            text = _str(item)
            if text:
                out.append(text)
        return out
    return []


def _extract_urls(value: Any) -> list[str]:
    """Return non-broken URL strings from a VPS ``urls`` field."""

    valid: list[str] = []
    fallback: list[str] = []
    for entry in _as_list(value):
        if isinstance(entry, str):
            url = entry.strip()
            if url:
                valid.append(url)
        elif isinstance(entry, dict):
            url = _str(entry.get("url"))
            if not url:
                continue
            if entry.get("broken"):
                fallback.append(url)
            else:
                valid.append(url)
    return valid if valid else fallback


def _extract_ipdb_id(game: dict[str, Any]) -> str:
    direct = _str(game.get("ipdbId") or game.get("ipdb_id"))
    if direct:
        return direct
    ipdb_url = _str(game.get("ipdbUrl"))
    if ipdb_url:
        match = _IPDB_URL_ID_RE.search(ipdb_url)
        if match:
            return match.group(1)
    return ""


def _release_date_ms(item: dict[str, Any]) -> int | None:
    """Return VPS release timestamp in ms (``createdAt``, falling back to ``updatedAt``)."""

    created = _int_or_none(item.get("createdAt"))
    if created is not None:
        return created
    return _int_or_none(item.get("updatedAt"))


def _is_vpu_patch(table_file: dict[str, Any]) -> bool:
    for feat in _as_list(table_file.get("features")):
        if "vpu patch" in _str(feat).casefold():
            return True
    return False


def _is_vr_only(table_file: dict[str, Any]) -> bool:
    feats = {_str(f).casefold() for f in _as_list(table_file.get("features")) if _str(f)}
    comment_low = _str(table_file.get("comment")).casefold()
    if "hybrid" in feats or "hybrid" in comment_low:
        return False
    if "vr only" in comment_low or "vr-only" in comment_low:
        return True
    if "vr" in feats and not (feats & {"cabinet", "desktop", "fs", "fss", "2d"}):
        return True
    return False


def _has_vpmu_token(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_VPMU_WORD_RE.search(value))
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_vpmu_token(item) for item in value)
    return False


def is_vps_vpmu_entry(data: dict[str, Any] | None) -> bool:
    """Return True when a VPS status, info_meta, vps_meta, or table_file dict mentions ``VPMU``."""

    if not isinstance(data, dict):
        return False
    for key in ("features", "tags", "comment"):
        if _has_vpmu_token(data.get(key)):
            return True
    for nested_key in ("matched_file", "matched_release"):
        nested = data.get(nested_key)
        if isinstance(nested, dict):
            for key in ("comment", "features", "tags"):
                if _has_vpmu_token(nested.get(key)):
                    return True
    return False


def clean_version_prefix(version: str) -> str:
    """Strip a leading ``v``/``ver``/``version`` prefix before a digit, preserving any suffix."""
    text = (version or "").strip()
    if not text:
        return ""
    return re.sub(r"^(?:ver(?:sion)?|v)\s*\.?\s*(?=\d)", "", text, flags=re.IGNORECASE).strip()


def _normalize_version(version: str) -> str:
    text = clean_version_prefix(version).casefold()
    text = re.sub(r"\s+", " ", text)
    return text


def _parse_version_tuple(version: str) -> tuple[int, ...] | None:
    """Parse leading numeric dotted version into a tuple, ignoring 4-digit calendar years."""
    clean = clean_version_prefix(version)
    if not clean:
        return None
    m = re.match(r"^(\d+(?:\.\d+)*)", clean)
    if not m:
        return None
    parts = tuple(int(p) for p in m.group(1).split("."))
    if len(parts) == 1 and parts[0] >= 1900:
        return None
    return parts


def _compare_version_tuples(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    """Compare dotted version tuples with right-zero-padding, returning -1, 0, or 1."""
    n = max(len(a), len(b))
    pa = a + (0,) * (n - len(a))
    pb = b + (0,) * (n - len(b))
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def _normalize_title_text(text: str) -> str:
    raw = (text or "").strip().casefold()
    if not raw:
        return ""
    if raw.endswith(", the"):
        raw = "the " + raw[:-5].strip()
    elif raw.endswith(", a"):
        raw = "a " + raw[:-3].strip()
    elif raw.endswith(", an"):
        raw = "an " + raw[:-4].strip()
    raw = raw.replace("&", " and ")
    cleaned = _NON_ALNUM_RE.sub(" ", raw)
    return re.sub(r"\s+", " ", cleaned).strip()


def _tokenize_title(text: str) -> list[str]:
    norm = _normalize_title_text(text)
    if not norm:
        return []
    return [tok for tok in norm.split(" ") if tok]


def _strip_article_tokens(tokens: list[str]) -> list[str]:
    if tokens and tokens[0] in ("the", "a", "an"):
        return tokens[1:]
    return tokens


def _download_bytes(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Accept-Encoding": "gzip",
            "User-Agent": _USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        encoding = _str(resp.headers.get("Content-Encoding")).casefold()
    if "gzip" in encoding or data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


def refresh_vps_db(cache_dir: Path, *, force: bool = False, timeout: int = 30) -> dict[str, Any]:
    """Check upstream ``lastUpdated.json`` and refresh ``vpsdb.json`` atomically if needed."""

    cache_dir = Path(cache_dir)
    db_path = cache_dir / _CACHE_DB_NAME
    meta_path = cache_dir / _CACHE_META_NAME

    ts_raw = _download_bytes(VPS_LAST_UPDATED_URL, timeout=timeout)
    ts_val = json.loads(ts_raw.decode("utf-8-sig"))
    remote_ts = _int_or_none(ts_val)
    if remote_ts is None:
        raise ValueError(f"Invalid lastUpdated.json payload: {ts_val!r}")

    if not force and db_path.is_file() and meta_path.is_file():
        try:
            meta = json.loads(read_text(meta_path))
            if isinstance(meta, dict) and _int_or_none(meta.get("last_updated")) == remote_ts:
                count = _int_or_none(meta.get("games"))
                if count is None:
                    existing = json.loads(read_text(db_path))
                    if isinstance(existing, list):
                        count = len(existing)
                if count is not None:
                    return {
                        "updated": False,
                        "games": count,
                        "last_updated": remote_ts,
                        "cache_path": str(db_path),
                    }
        except (OSError, ValueError, TypeError):
            pass

    db_raw = _download_bytes(VPS_DB_URL, timeout=timeout)
    parsed = json.loads(db_raw.decode("utf-8-sig"))
    if not isinstance(parsed, list):
        raise ValueError("Expected vpsdb.json root to be a JSON list")

    clean_bytes = db_raw
    if clean_bytes.startswith(b"\xef\xbb\xbf"):
        clean_bytes = clean_bytes[3:]
    _atomic_write_bytes(db_path, clean_bytes)

    meta_payload = {
        "last_updated": remote_ts,
        "games": len(parsed),
        "fetched_at": int(time.time() * 1000),
        "source_url": VPS_DB_URL,
    }
    _atomic_write_bytes(
        meta_path,
        (json.dumps(meta_payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    )
    return {
        "updated": True,
        "games": len(parsed),
        "last_updated": remote_ts,
        "cache_path": str(db_path),
    }


def _summarize_table_file(
    table_file: dict[str, Any],
    *,
    parent_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    parent_id = _str(table_file.get("parentId"))
    if parent_id.casefold() == "root":
        parent_id = ""
    rel_ms = _release_date_ms(table_file)
    return {
        "file_id": _str(table_file.get("id")),
        "version": _str(table_file.get("version")),
        "release_date": rel_ms,
        "updated_at": rel_ms,
        "created_at": _int_or_none(table_file.get("createdAt")),
        "db_updated_at": _int_or_none(table_file.get("updatedAt")),
        "authors": _normalize_authors(table_file.get("authors")),
        "comment": _str(table_file.get("comment")),
        "features": [_str(f) for f in _as_list(table_file.get("features")) if _str(f)],
        "urls": _extract_urls(table_file.get("urls")),
        "table_format": _str(table_file.get("tableFormat")),
        "broken": bool(table_file.get("broken")),
        "img_url": _str(table_file.get("imgUrl")),
        "is_vpu_patch": _is_vpu_patch(table_file),
        "is_vr_only": _is_vr_only(table_file),
        "parent_id": parent_id,
        "parent_summary": parent_summary,
    }


def _summarize_release_item(table_file: dict[str, Any]) -> dict[str, Any]:
    rel_ms = _release_date_ms(table_file)
    return {
        "file_id": _str(table_file.get("id")),
        "version": _str(table_file.get("version")),
        "release_date": rel_ms,
        "updated_at": rel_ms,
        "created_at": _int_or_none(table_file.get("createdAt")),
        "db_updated_at": _int_or_none(table_file.get("updatedAt")),
        "authors": _normalize_authors(table_file.get("authors")),
        "comment": _str(table_file.get("comment")),
        "features": [_str(f) for f in _as_list(table_file.get("features")) if _str(f)],
        "urls": _extract_urls(table_file.get("urls")),
        "is_vpu_patch": _is_vpu_patch(table_file),
    }


def _summarize_companion_items(items: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in _as_list(items):
        if not isinstance(item, dict):
            continue
        rel_ms = _release_date_ms(item)
        out.append(
            {
                "id": _str(item.get("id")),
                "version": _str(item.get("version")),
                "authors": _normalize_authors(item.get("authors")),
                "release_date": rel_ms,
                "updated_at": rel_ms,
                "created_at": _int_or_none(item.get("createdAt")),
                "db_updated_at": _int_or_none(item.get("updatedAt")),
                "comment": _str(item.get("comment")),
                "urls": _extract_urls(item.get("urls")),
            }
        )
    out.sort(key=lambda r: r.get("release_date") or r.get("updated_at") or 0, reverse=True)
    return out


def _game_roms(game: dict[str, Any]) -> list[str]:
    roms: list[str] = []
    seen: set[str] = set()
    for rf in _as_list(game.get("romFiles")):
        if not isinstance(rf, dict):
            continue
        ver = clean_rom_name(_str(rf.get("version")))
        if not ver:
            continue
        key = ver.casefold()
        if key not in seen:
            seen.add(key)
            roms.append(ver)
    return roms


class VpsCatalog:
    """In-memory indexed Virtual Pinball Spreadsheet catalog."""

    def __init__(
        self,
        source: Path | Sequence[dict[str, Any]] = (),
        *,
        last_updated: int | None = None,
        cache_path: Path | None = None,
    ) -> None:
        self.last_updated = last_updated
        self.cache_path = cache_path
        raw_games: Sequence[dict[str, Any]]
        if isinstance(source, Path):
            loaded_games, loaded_ts, db_file = self._load_from_path(source)
            raw_games = loaded_games
            if self.last_updated is None:
                self.last_updated = loaded_ts
            if self.cache_path is None:
                self.cache_path = db_file
        else:
            raw_games = source

        self.games: list[dict[str, Any]] = []
        self._by_id: dict[str, dict[str, Any]] = {}
        self._by_id_ci: dict[str, dict[str, Any]] = {}
        self._files_by_id: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self._files_by_id_ci: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self._by_rom: dict[str, list[dict[str, Any]]] = {}
        self._game_meta: dict[str, dict[str, Any]] = {}

        for entry in raw_games:
            if not isinstance(entry, dict):
                continue
            gid = _str(entry.get("id"))
            if not gid:
                continue
            self.games.append(entry)
            self._by_id[gid] = entry
            self._by_id_ci.setdefault(gid.casefold(), entry)

            for tf in _as_list(entry.get("tableFiles")):
                if not isinstance(tf, dict):
                    continue
                fid = _str(tf.get("id"))
                if fid:
                    self._files_by_id[fid] = (entry, tf)
                    self._files_by_id_ci.setdefault(fid.casefold(), (entry, tf))

            roms = _game_roms(entry)
            rom_keys: set[str] = set()
            for rom_name in roms:
                key = rom_name.casefold()
                rom_keys.add(key)
                bucket = self._by_rom.setdefault(key, [])
                if not bucket or bucket[-1] is not entry:
                    if all(existing is not entry for existing in bucket):
                        bucket.append(entry)

            name = _str(entry.get("name"))
            norm_name = _normalize_title_text(name)
            tokens = _tokenize_title(name)
            mfg = _str(entry.get("manufacturer"))
            norm_mfg = _normalize_title_text(mfg)
            year = _int_or_none(entry.get("year"))
            self._game_meta[gid] = {
                "name": name,
                "norm_name": norm_name,
                "tokens": tokens,
                "core_tokens": _strip_article_tokens(tokens),
                "core_name": " ".join(_strip_article_tokens(tokens)),
                "mfg": mfg,
                "norm_mfg": norm_mfg,
                "year": year,
                "roms": roms,
                "rom_keys": rom_keys,
            }

    @staticmethod
    def _load_from_path(path: Path) -> tuple[list[dict[str, Any]], int | None, Path]:
        target = Path(path)
        meta_path: Path | None = None
        if target.is_dir():
            meta_path = target / _CACHE_META_NAME
            target = target / _CACHE_DB_NAME
        else:
            candidate_meta = target.parent / _CACHE_META_NAME
            if candidate_meta.is_file():
                meta_path = candidate_meta
        payload = json.loads(read_text(target))
        if not isinstance(payload, list):
            raise ValueError(f"Expected JSON list in {target}")
        ts: int | None = None
        if meta_path is not None and meta_path.is_file():
            try:
                meta = json.loads(read_text(meta_path))
                if isinstance(meta, dict):
                    ts = _int_or_none(meta.get("last_updated"))
            except (OSError, ValueError, TypeError):
                ts = None
        return payload, ts, target

    @classmethod
    def from_cache(cls, cache_dir: Path) -> VpsCatalog:
        """Load a ``VpsCatalog`` from ``cache_dir / 'vpsdb.json'``."""

        return cls(Path(cache_dir))

    def get_game(self, vps_id: str) -> dict[str, Any] | None:
        key = _str(vps_id)
        if not key:
            return None
        return self._by_id.get(key) or self._by_id_ci.get(key.casefold())

    def get_table_file(self, file_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        key = _str(file_id)
        if not key:
            return None
        return self._files_by_id.get(key) or self._files_by_id_ci.get(key.casefold())

    def games_for_rom(self, rom: str) -> list[dict[str, Any]]:
        key = _str(rom).casefold()
        if key.endswith(".zip"):
            key = key[:-4].strip()
        if not key:
            return []
        return list(self._by_rom.get(key, ()))

    def resolve_vpu_patch_parent(
        self, table_file: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        parent_id = _str(table_file.get("parentId"))
        if not parent_id or parent_id.casefold() == "root":
            return None
        return self.get_table_file(parent_id)

    def _summarize_game(
        self, game: dict[str, Any], *, table_format: str = "VPX"
    ) -> dict[str, Any]:
        gid = _str(game.get("id"))
        meta = self._game_meta.get(gid, {})
        fmt_cf = (table_format or "").strip().casefold()

        vpx_count = 0
        latest_updated = _release_date_ms(game) or 0
        latest_release_at = 0
        tf_summaries: list[dict[str, Any]] = []
        for tf in _as_list(game.get("tableFiles")):
            if not isinstance(tf, dict):
                continue
            tf_fmt = _str(tf.get("tableFormat"))
            if tf_fmt.casefold() == "vpx":
                vpx_count += 1
            tf_rel = _release_date_ms(tf) or 0
            if tf_rel > latest_updated:
                latest_updated = tf_rel
            if fmt_cf and tf_fmt.casefold() != fmt_cf:
                continue
            if tf_rel > latest_release_at:
                latest_release_at = tf_rel
            tf_summaries.append(_summarize_table_file(tf))
        tf_summaries.sort(key=lambda item: item.get("release_date") or item.get("updated_at") or 0, reverse=True)

        return {
            "id": gid,
            "name": _str(game.get("name")),
            "manufacturer": _str(game.get("manufacturer")),
            "year": _int_or_none(game.get("year")),
            "ipdb_id": _extract_ipdb_id(game),
            "img_url": _str(game.get("imgUrl")),
            "vpx_count": vpx_count,
            "latest_updated_at": latest_updated or None,
            "latest_release_at": latest_release_at,
            "roms": list(meta.get("roms") or _game_roms(game)),
            "table_files": tf_summaries,
        }

    def format_game_details(self, game: dict[str, Any]) -> dict[str, Any]:
        """Return full structured game metadata, table files with parent info, and companions."""

        gid = _str(game.get("id"))
        table_files_out: list[dict[str, Any]] = []
        for tf in _as_list(game.get("tableFiles")):
            if not isinstance(tf, dict):
                continue
            parent_summary: dict[str, Any] | None = None
            resolved_parent = self.resolve_vpu_patch_parent(tf)
            if resolved_parent is not None:
                p_game, p_tf = resolved_parent
                p_rel = _release_date_ms(p_tf)
                parent_summary = {
                    "game_id": _str(p_game.get("id")),
                    "game_name": _str(p_game.get("name")),
                    "file_id": _str(p_tf.get("id")),
                    "version": _str(p_tf.get("version")),
                    "authors": _normalize_authors(p_tf.get("authors")),
                    "release_date": p_rel,
                    "updated_at": p_rel,
                    "created_at": _int_or_none(p_tf.get("createdAt")),
                    "db_updated_at": _int_or_none(p_tf.get("updatedAt")),
                    "table_format": _str(p_tf.get("tableFormat")),
                }
            table_files_out.append(_summarize_table_file(tf, parent_summary=parent_summary))
        table_files_out.sort(key=lambda item: item.get("release_date") or item.get("updated_at") or 0, reverse=True)

        game_rel = _release_date_ms(game)
        return {
            "id": gid,
            "name": _str(game.get("name")),
            "manufacturer": _str(game.get("manufacturer")),
            "year": _int_or_none(game.get("year")),
            "ipdb_id": _extract_ipdb_id(game),
            "ipdb_url": _str(game.get("ipdbUrl")),
            "img_url": _str(game.get("imgUrl")),
            "type": _str(game.get("type")),
            "theme": [_str(t) for t in _as_list(game.get("theme")) if _str(t)],
            "designers": _normalize_authors(game.get("designers")),
            "players": _int_or_none(game.get("players")),
            "release_date": game_rel,
            "updated_at": game_rel,
            "db_updated_at": _int_or_none(game.get("updatedAt")),
            "table_files": table_files_out,
            "b2s": _summarize_companion_items(game.get("b2sFiles")),
            "roms": _summarize_companion_items(game.get("romFiles")),
            "pup_packs": _summarize_companion_items(game.get("pupPackFiles")),
            "alt_color": _summarize_companion_items(game.get("altColorFiles")),
            "alt_sound": _summarize_companion_items(game.get("altSoundFiles")),
            "pov": _summarize_companion_items(game.get("povFiles")),
            "wheel_art": _summarize_companion_items(game.get("wheelArtFiles")),
            "topper": _summarize_companion_items(game.get("topperFiles")),
        }

    def search_games(
        self,
        query: str = "",
        *,
        rom: str = "",
        table_format: str = "VPX",
        limit: int = 50,
        sort_by: str = "relevance",
    ) -> list[dict[str, Any]]:
        """Search and rank games by ROM, name prefix/tokens, manufacturer, and year."""

        fmt_cf = (table_format or "").strip().casefold()
        sort_mode = (sort_by or "relevance").strip().casefold()
        rom_key = _str(rom).casefold()
        if rom_key.endswith(".zip"):
            rom_key = rom_key[:-4].strip()

        q_raw = (query or "").strip()
        q_norm = _normalize_title_text(q_raw)
        q_tokens = _tokenize_title(q_raw)
        q_core_tokens = _strip_article_tokens(q_tokens)
        q_core = " ".join(q_core_tokens)
        q_cf = q_raw.casefold()

        scored: list[tuple[float, int, int, str, dict[str, Any]]] = []
        for game in self.games:
            gid = _str(game.get("id"))
            meta = self._game_meta[gid]
            tfs = _as_list(game.get("tableFiles"))
            matching_tfs = [
                tf
                for tf in tfs
                if isinstance(tf, dict)
                and (not fmt_cf or _str(tf.get("tableFormat")).casefold() == fmt_cf)
            ]
            if fmt_cf and not matching_tfs:
                continue

            score = 0.0
            rom_keys: set[str] = meta["rom_keys"]
            if rom_key:
                if rom_key in rom_keys:
                    score += 500.0
                elif any(rk.startswith(rom_key) or rom_key.startswith(rk) for rk in rom_keys):
                    score += 180.0

            if q_raw:
                norm_name: str = meta["norm_name"]
                core_name: str = meta["core_name"]
                norm_mfg: str = meta["norm_mfg"]
                year_str = str(meta["year"]) if meta["year"] is not None else ""

                if q_cf in rom_keys:
                    score += 450.0
                if q_norm == norm_name or (q_core and q_core == core_name):
                    score += 320.0
                elif norm_name.startswith(q_norm) or (q_core and core_name.startswith(q_core)):
                    score += 220.0
                elif q_norm in norm_name or (q_core and q_core in core_name):
                    score += 140.0

                haystack_tokens = set(meta["tokens"])
                if norm_mfg:
                    haystack_tokens.update(norm_mfg.split(" "))
                if year_str:
                    haystack_tokens.add(year_str)
                haystack_tokens.update(rom_keys)

                if q_tokens:
                    matched_toks = sum(1 for t in q_tokens if t in haystack_tokens)
                    prefix_toks = sum(
                        1
                        for t in q_tokens
                        if any(ht.startswith(t) for ht in haystack_tokens)
                    )
                    if matched_toks == len(q_tokens):
                        score += 120.0 + matched_toks * 10.0
                    elif prefix_toks == len(q_tokens):
                        score += 90.0 + prefix_toks * 8.0
                    elif matched_toks > 0 or prefix_toks > 0:
                        score += matched_toks * 30.0 + prefix_toks * 15.0

                if norm_mfg and (q_norm == norm_mfg or norm_mfg in q_norm):
                    score += 35.0
                if year_str and year_str in q_tokens:
                    score += 25.0

                if score <= 0.0 and rom_key == "":
                    continue
            elif rom_key and score <= 0.0:
                continue

            if not q_raw and not rom_key:
                score = 1.0

            latest_release_at = max(
                (_release_date_ms(tf) or 0 for tf in matching_tfs),
                default=0,
            )
            year_val = meta["year"] or 0
            scored.append((score, latest_release_at, year_val, meta["name"].casefold(), game))

        if sort_mode == "release_date":
            scored.sort(key=lambda item: (-item[1], -item[0], item[3]))
        elif sort_mode == "name":
            scored.sort(key=lambda item: (item[3], -item[0], -item[1]))
        elif sort_mode == "year":
            scored.sort(key=lambda item: (-item[2], item[3], -item[0]))
        else:
            scored.sort(key=lambda item: (-item[0], -item[1], item[3]))

        capped = scored[: max(0, int(limit))]
        return [self._summarize_game(item[4], table_format=table_format) for item in capped]


def parse_vps_ref(raw: str) -> tuple[str, str]:
    """Parse ``'VPSId'``, ``'VPSId#VPSFileId'``, or a VPS URL into ``(vps_id, file_id)``."""

    text = (raw or "").strip()
    if not text:
        return ("", "")

    if "://" in text or "game=" in text.casefold():
        parsed = urllib.parse.urlparse(text)
        qs = urllib.parse.parse_qs(parsed.query)
        vps_id = ""
        for key in ("game", "gameId", "vpsId", "id"):
            vals = qs.get(key)
            if vals and vals[0].strip():
                vps_id = vals[0].strip()
                break
        file_id = ""
        for key in ("fileId", "file", "tableFile", "tableFileId"):
            vals = qs.get(key)
            if vals and vals[0].strip():
                file_id = vals[0].strip()
                break
        if not file_id and parsed.fragment:
            frag = parsed.fragment.strip()
            if "=" in frag:
                frag_qs = urllib.parse.parse_qs(frag)
                for key in ("fileId", "file", "tableFile"):
                    vals = frag_qs.get(key)
                    if vals and vals[0].strip():
                        file_id = vals[0].strip()
                        break
            elif frag and "/" not in frag:
                file_id = frag
        if vps_id:
            return (vps_id, file_id)

    if "#" in text:
        left, right = text.split("#", 1)
        return (left.strip(), right.strip())
    return (text, "")


def _clean_candidate_name(raw_name: str) -> tuple[str, list[str], int | None]:
    """Extract cleaned title, parenthetical/bracket hint tokens, and year from a folder or stem."""

    text = (raw_name or "").strip()
    if not text:
        return ("", [], None)
    year: int | None = None
    year_match = _YEAR_RE.search(text)
    if year_match:
        year = int(year_match.group(1))

    extra_tokens: list[str] = []
    for grp in _PAREN_GROUP_RE.findall(text):
        extra_tokens.extend(_tokenize_title(grp))

    stripped = _PAREN_GROUP_RE.sub(" ", text)
    stripped = _VERSION_TOKEN_RE.sub(" ", stripped)
    tokens = [
        tok
        for tok in _tokenize_title(stripped)
        if tok not in _NOISE_TOKENS and not _YEAR_RE.fullmatch(tok)
    ]
    return (" ".join(tokens), extra_tokens, year)


def _file_release_date_ms(table_file: dict[str, Any]) -> int | None:
    """Return release timestamp in ms from either raw VPS or formatted table_file dicts."""
    rel = _release_date_ms(table_file)
    if rel is not None:
        return rel
    rel = _int_or_none(table_file.get("release_date"))
    if rel is not None:
        return rel
    return _int_or_none(table_file.get("updated_at"))


def _score_table_file_match(
    table_file: dict[str, Any],
    *,
    vpx_stem: str,
    folder_name: str,
    table_info: dict[str, str],
    known_authors: Sequence[str] = (),
) -> tuple[float, list[str], list[str]]:
    score = 0.0
    reasons: list[str] = []
    matched_authors: list[str] = []
    matched_seen: set[str] = set()

    tf_version_norm = _normalize_version(_str(table_file.get("version")))
    tf_comment_norm = _normalize_title_text(_str(table_file.get("comment")))

    combined_source = f"{folder_name} {vpx_stem}"
    source_norm = _normalize_title_text(combined_source)
    source_token_list = _tokenize_title(combined_source)
    source_tokens = set(source_token_list)
    source_compact = _compact_author_key(combined_source)
    source_token_equivs: set[str] = set()
    for tok in source_tokens:
        source_token_equivs.update(_author_equivalents(tok))
    for idx in range(len(source_token_list) - 1):
        bigram_key = _compact_author_key(source_token_list[idx] + source_token_list[idx + 1])
        if len(bigram_key) >= 4:
            source_token_equivs.update(_author_equivalents(bigram_key))

    expanded_vpx = _expand_author_names([table_info.get("AuthorName", "")])
    vpx_author_present = bool(expanded_vpx)
    vpx_entries: list[tuple[str, set[str], set[str]]] = []
    vpx_equiv_union: set[str] = set()
    for va in expanded_vpx:
        va_norm = _normalize_title_text(va)
        if not va_norm:
            continue
        va_toks = {t for t in va_norm.split(" ") if t}
        va_equiv = _author_equivalents(va)
        vpx_equiv_union.update(va_equiv)
        vpx_entries.append((va_norm, va_toks, va_equiv))

    expanded_secondary = [
        ka
        for ka in _expand_author_names(known_authors or ())
        if not (_author_equivalents(ka) & vpx_equiv_union)
    ]
    secondary_entries: list[tuple[str, set[str], set[str]]] = []
    for ka in expanded_secondary:
        ka_norm = _normalize_title_text(ka)
        if not ka_norm:
            continue
        ka_toks = {t for t in ka_norm.split(" ") if t}
        secondary_entries.append((ka_norm, ka_toks, _author_equivalents(ka)))

    info_version = _normalize_version(table_info.get("TableVersion", ""))
    info_date = _str(table_info.get("ReleaseDate", ""))

    # Author matching: .vpx AuthorName (primary) > filename/folder stem > .info/Popper fallback
    author_scores: list[float] = []
    matched_via_vpx = False
    for raw_a in _normalize_authors(table_file.get("authors")):
        raw_a = _str(raw_a)
        if not raw_a:
            continue
        a_norm = _normalize_title_text(raw_a)
        if not a_norm:
            continue
        a_toks = {t for t in a_norm.split(" ") if t}
        a_compact = _compact_author_key(raw_a)
        a_equiv = _author_equivalents(raw_a)

        vpx_pts = 0.0
        for va_norm, va_toks, va_equiv in vpx_entries:
            if a_equiv & va_equiv:
                vpx_pts = max(vpx_pts, 65.0)
            elif (
                len(a_norm) >= 3
                and len(va_norm) >= 3
                and (
                    a_norm in va_norm
                    or va_norm in a_norm
                    or (a_toks and va_toks and a_toks.issubset(va_toks))
                )
            ):
                vpx_pts = max(vpx_pts, 48.0)

        sec_pts = 0.0
        sec_exact = 20.0 if vpx_author_present else 50.0
        sec_sub = 14.0 if vpx_author_present else 36.0
        for ka_norm, ka_toks, ka_equiv in secondary_entries:
            if a_equiv & ka_equiv:
                sec_pts = max(sec_pts, sec_exact)
            elif (
                len(a_norm) >= 3
                and len(ka_norm) >= 3
                and (
                    a_norm in ka_norm
                    or ka_norm in a_norm
                    or (a_toks and ka_toks and a_toks.issubset(ka_toks))
                )
            ):
                sec_pts = max(sec_pts, sec_sub)

        stem_pts = 0.0
        if len(a_compact) >= 3:
            if (
                (a_equiv & source_token_equivs)
                or (len(a_norm) >= 4 and a_norm in source_norm)
                or (a_toks and a_toks.issubset(source_tokens))
                or (len(a_compact) >= 6 and a_compact in source_compact)
            ):
                stem_pts = 38.0

        best_author_pts = max(vpx_pts, sec_pts, stem_pts)
        if vpx_pts > 0.0 and vpx_pts >= sec_pts and vpx_pts >= stem_pts:
            matched_via_vpx = True

        if best_author_pts > 0.0:
            author_scores.append(best_author_pts)
            a_cf = raw_a.casefold()
            if a_cf not in matched_seen:
                matched_seen.add(a_cf)
                matched_authors.append(raw_a)

    if author_scores:
        author_scores.sort(reverse=True)
        score += author_scores[0]
        if matched_via_vpx:
            extra = min(54.0, sum(min(18.0, s) for s in author_scores[1:]))
        elif vpx_author_present and author_scores[0] < 38.0:
            extra = min(24.0, sum(min(8.0, s) for s in author_scores[1:]))
        else:
            extra = min(45.0, sum(min(15.0, s) for s in author_scores[1:]))
        score += extra
        reasons.append("author")
        if matched_via_vpx:
            reasons.append("vpx-author")

    # Version matching (tie-breaker / confirmation; never outweighs a real author match)
    stem_versions = {
        _normalize_version(m.group(1)) for m in _VERSION_TOKEN_RE.finditer(combined_source)
    }
    tf_ver_tuple = _parse_version_tuple(tf_version_norm)
    installed_ver_tuple = _parse_version_tuple(info_version)
    if installed_ver_tuple is None and stem_versions:
        for sv in stem_versions:
            sv_tup = _parse_version_tuple(sv)
            if sv_tup is not None and (
                installed_ver_tuple is None
                or _compare_version_tuples(sv_tup, installed_ver_tuple) > 0
            ):
                installed_ver_tuple = sv_tup

    if tf_version_norm:
        if info_version and tf_version_norm == info_version:
            score += 25.0
            reasons.append("version")
        elif tf_ver_tuple is not None and installed_ver_tuple is not None:
            ver_cmp = _compare_version_tuples(tf_ver_tuple, installed_ver_tuple)
            if ver_cmp == 0:
                score += 25.0
                reasons.append("version")
            elif tf_version_norm in stem_versions:
                score += 18.0
                reasons.append("version-stem")
            elif ver_cmp > 0:
                score += 8.0
            else:
                score -= 18.0
                reasons.append("version-older")
        elif tf_version_norm in stem_versions:
            score += 18.0
            reasons.append("version-stem")
        elif info_version and (
            tf_version_norm.startswith(info_version) or info_version.startswith(tf_version_norm)
        ):
            score += 10.0
            reasons.append("version-prefix")

    # Comment / edition hint matching (e.g. VPW, VR, Hybrid, FSS)
    if tf_comment_norm:
        comment_toks = {t for t in tf_comment_norm.split(" ") if len(t) >= 3}
        overlap = comment_toks & source_tokens
        if overlap:
            score += min(20.0, len(overlap) * 6.0)
            reasons.append("edition")

    # ReleaseDate year proximity
    tf_updated = _file_release_date_ms(table_file)
    if info_date and tf_updated:
        m = _YEAR_RE.search(info_date)
        if m:
            info_year = int(m.group(1))
            try:
                from datetime import datetime, timezone

                tf_year = datetime.fromtimestamp(tf_updated / 1000.0, tz=timezone.utc).year
                if tf_year == info_year:
                    score += 10.0
                    reasons.append("release-year")
            except (OverflowError, OSError, ValueError):
                pass

    if not table_file.get("broken"):
        score += 4.0
    if not (_is_vpu_patch(table_file) or bool(table_file.get("is_vpu_patch"))):
        score += 2.0

    return (score, reasons, matched_authors)


def rank_vps_game_files(
    game: dict[str, Any],
    *,
    folder_name: str = "",
    vpx_stem: str = "",
    table_info: dict[str, str] | None = None,
    known_authors: Sequence[str] = (),
    existing_file_id: str = "",
) -> dict[str, Any]:
    """Score and rank VPX ``tableFiles`` (or formatted ``table_files``) for a VPS game."""

    info_map = dict(table_info or {})
    clean_existing_fid = _str(existing_file_id)

    raw_list = game.get("tableFiles") if "tableFiles" in game else game.get("table_files")
    all_files = [tf for tf in _as_list(raw_list) if isinstance(tf, dict)]
    vpx_files = [
        tf
        for tf in all_files
        if _str(tf.get("tableFormat") or tf.get("table_format")).casefold() == "vpx"
    ]
    pool = vpx_files if vpx_files else all_files

    by_file_id: dict[str, dict[str, Any]] = {}
    ranked: list[tuple[float, int, str]] = []
    linked_file_id = ""

    for tf in pool:
        fid = _str(tf.get("id") or tf.get("file_id"))
        if not fid:
            continue
        raw_score, f_reasons, f_matched_authors = _score_table_file_match(
            tf,
            vpx_stem=vpx_stem,
            folder_name=folder_name,
            table_info=info_map,
            known_authors=known_authors,
        )
        rounded_score = round(raw_score, 1)
        is_existing = bool(clean_existing_fid and fid.casefold() == clean_existing_fid.casefold())
        if is_existing and not linked_file_id:
            linked_file_id = fid

        has_author = "author" in f_reasons
        has_version = "version" in f_reasons or "version-stem" in f_reasons
        if (has_author and has_version) or is_existing:
            conf = "exact"
        elif has_author or rounded_score >= 35.0:
            conf = "high"
        elif rounded_score >= 15.0:
            conf = "suggested"
        else:
            conf = ""

        by_file_id[fid] = {
            "match_score": rounded_score,
            "match_reasons": list(f_reasons),
            "matched_authors": list(f_matched_authors),
            "match_confidence": conf,
            "is_best_match": False,
        }
        f_ts = _file_release_date_ms(tf) or 0
        ranked.append((raw_score, f_ts, fid))

    best_fid = ""
    best_conf = ""
    best_reasons: list[str] = []
    best_authors: list[str] = []
    best_score = 0.0

    if ranked:
        ranked.sort(key=lambda item: (-item[0], -item[1]))
        top_fid = ranked[0][2]
        top_entry = by_file_id[top_fid]
        if top_entry["match_score"] >= 20.0:
            best_fid = top_fid
            best_conf = top_entry["match_confidence"]
            best_reasons = list(top_entry["match_reasons"])
            best_authors = list(top_entry["matched_authors"])
            best_score = top_entry["match_score"]
            top_entry["is_best_match"] = True

    result: dict[str, Any] = {
        "best_file_id": best_fid,
        "best_file_confidence": best_conf,
        "best_file_reasons": best_reasons,
        "best_file_matched_authors": best_authors,
        "best_file_score": best_score,
        "by_file_id": by_file_id,
    }
    if linked_file_id:
        result["linked_file_id"] = linked_file_id
    return result


def suggest_vps_matches(
    catalog: VpsCatalog,
    *,
    folder_name: str,
    vpx_stem: str = "",
    rom: str = "",
    table_info: dict[str, str] | None = None,
    known_authors: Sequence[str] = (),
    existing_vps_id: str = "",
    existing_file_id: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Suggest and rank candidate VPS games and best matching VPX tableFiles."""

    info_map = dict(table_info or {})
    parsed_vps_id, parsed_file_id = parse_vps_ref(existing_vps_id)
    target_vps_id = parsed_vps_id
    target_file_id = _str(existing_file_id) or parsed_file_id

    rom_key = _str(rom).casefold()
    if rom_key.endswith(".zip"):
        rom_key = rom_key[:-4].strip()

    clean_folder, folder_extra, folder_year = _clean_candidate_name(folder_name)
    clean_stem, stem_extra, stem_year = _clean_candidate_name(vpx_stem)
    info_title = _str(info_map.get("TableName"))
    clean_info_title, info_extra, info_year = _clean_candidate_name(info_title)

    query_titles = [t for t in (clean_folder, clean_stem, clean_info_title) if t]
    query_tokens_set = set()
    for t in query_titles:
        query_tokens_set.update(_strip_article_tokens(t.split(" ")))
    extra_tokens_set = set(folder_extra + stem_extra + info_extra)
    cand_year = folder_year or stem_year or info_year

    candidates: list[tuple[float, dict[str, Any], str, list[str], dict[str, Any]]] = []
    for game in catalog.games:
        gid = _str(game.get("id"))
        meta = catalog._game_meta[gid]
        tfs = _as_list(game.get("tableFiles"))
        vpx_files = [
            tf
            for tf in tfs
            if isinstance(tf, dict) and _str(tf.get("tableFormat")).casefold() == "vpx"
        ]
        if not vpx_files and gid != target_vps_id:
            continue

        score = 0.0
        reasons: list[str] = []

        is_existing_id = bool(target_vps_id and gid.casefold() == target_vps_id.casefold())
        if is_existing_id:
            score += 1000.0
            reasons.append("existing-vps-id")

        has_exact_rom = bool(rom_key and rom_key in meta["rom_keys"])
        has_rom_match = has_exact_rom
        if has_exact_rom:
            score += 260.0
            reasons.append("exact-rom")
        elif rom_key and len(rom_key) >= 3:
            rom_prefix = rom_key.split("_", 1)[0]
            if len(rom_prefix) >= 3 and any(
                rk == rom_prefix or rk.startswith(rom_prefix + "_") for rk in meta["rom_keys"]
            ):
                score += 65.0
                reasons.append("rom-family")
                has_rom_match = True

        core_name: str = meta["core_name"]
        core_tokens: list[str] = meta["core_tokens"]
        best_title_sim = 0.0
        exact_title_hit = False
        for qt in query_titles:
            qt_core = " ".join(_strip_article_tokens(qt.split(" ")))
            if not qt_core or not core_name:
                continue
            if qt_core == core_name:
                exact_title_hit = True
                best_title_sim = 1.0
                break
            if core_name in qt_core or qt_core in core_name:
                ratio = SequenceMatcher(None, qt_core, core_name).ratio()
                best_title_sim = max(best_title_sim, max(0.82, ratio))
            else:
                ratio = SequenceMatcher(None, qt_core, core_name).ratio()
                best_title_sim = max(best_title_sim, ratio)

        has_title_match = False
        if exact_title_hit:
            score += 200.0
            reasons.append("exact-title")
            has_title_match = True
        elif best_title_sim >= 0.72:
            score += best_title_sim * 150.0
            reasons.append("title-similarity")
            has_title_match = True

        if core_tokens and query_tokens_set:
            overlap = set(core_tokens) & query_tokens_set
            if overlap:
                cov = len(overlap) / max(1, len(core_tokens))
                score += cov * 90.0
                has_title_match = True
                if not exact_title_hit and "title-similarity" not in reasons:
                    reasons.append("token-overlap")

        norm_mfg: str = meta["norm_mfg"]
        if norm_mfg:
            mfg_tokens = set(norm_mfg.split(" "))
            if mfg_tokens and mfg_tokens.issubset(extra_tokens_set | query_tokens_set):
                score += 35.0
                reasons.append("manufacturer")

        game_year = meta["year"]
        if cand_year is not None and game_year is not None and cand_year == game_year:
            score += 35.0
            reasons.append("year")

        if score < 40.0 and not is_existing_id and not has_exact_rom:
            continue

        ranking = rank_vps_game_files(
            game,
            folder_name=folder_name,
            vpx_stem=vpx_stem,
            table_info=info_map,
            known_authors=known_authors,
            existing_file_id=target_file_id,
        )
        has_file_author_match = any(
            "author" in (entry.get("match_reasons") or ())
            for entry in (ranking.get("by_file_id") or {}).values()
        )
        if has_file_author_match and (has_title_match or has_rom_match):
            score += 15.0
            reasons.append("author")

        if is_existing_id or (has_exact_rom and (exact_title_hit or best_title_sim >= 0.85)) or (
            exact_title_hit and cand_year is not None and game_year == cand_year
        ):
            confidence = "exact"
        elif has_exact_rom or score >= 170.0:
            confidence = "high"
        else:
            confidence = "suggested"

        candidates.append((score, game, confidence, reasons, ranking))

    candidates.sort(key=lambda item: (-item[0], _str(item[1].get("name")).casefold()))
    top = candidates[: max(0, int(limit))]

    results: list[dict[str, Any]] = []
    for score, game, confidence, reasons, ranking in top:
        gid = _str(game.get("id"))
        meta = catalog._game_meta[gid]
        tfs = _as_list(game.get("tableFiles"))
        vpx_files = [
            tf
            for tf in tfs
            if isinstance(tf, dict) and _str(tf.get("tableFormat")).casefold() == "vpx"
        ]
        pool = vpx_files if vpx_files else [tf for tf in tfs if isinstance(tf, dict)]
        pool_by_id = {_str(tf.get("id")).casefold(): tf for tf in pool if _str(tf.get("id"))}
        by_fid = ranking.get("by_file_id") or {}

        best_file_summary: dict[str, Any] | None = None
        best_file_id = ""
        file_confidence = ""
        best_file_reasons: list[str] = []
        best_file_matched_authors: list[str] = []
        best_file_score = 0.0

        linked_fid = _str(ranking.get("linked_file_id"))
        if linked_fid and linked_fid.casefold() in pool_by_id:
            tf = pool_by_id[linked_fid.casefold()]
            best_file_id = _str(tf.get("id"))
            best_file_summary = _summarize_table_file(tf)
            file_confidence = "exact"
            f_info = by_fid.get(best_file_id) or {}
            best_file_reasons = list(f_info.get("match_reasons") or ())
            best_file_matched_authors = list(f_info.get("matched_authors") or ())
            best_file_score = float(f_info.get("match_score") or 0.0)
        elif ranking.get("best_file_id") and _str(ranking["best_file_id"]).casefold() in pool_by_id:
            best_file_id = _str(ranking["best_file_id"])
            best_file_summary = _summarize_table_file(pool_by_id[best_file_id.casefold()])
            file_confidence = _str(ranking.get("best_file_confidence"))
            best_file_reasons = list(ranking.get("best_file_reasons") or ())
            best_file_matched_authors = list(ranking.get("best_file_matched_authors") or ())
            best_file_score = float(ranking.get("best_file_score") or 0.0)
        elif pool:
            top_tf = max(
                pool,
                key=lambda tf: (
                    float((by_fid.get(_str(tf.get("id"))) or {}).get("match_score") or 0.0),
                    _release_date_ms(tf) or 0,
                ),
            )
            best_file_id = _str(top_tf.get("id"))
            best_file_summary = _summarize_table_file(top_tf)
            f_info = by_fid.get(best_file_id) or {}
            file_confidence = _str(f_info.get("match_confidence")) or "suggested"
            best_file_reasons = list(f_info.get("match_reasons") or ())
            best_file_matched_authors = list(f_info.get("matched_authors") or ())
            best_file_score = float(f_info.get("match_score") or 0.0)

        results.append(
            {
                "vps_id": gid,
                "name": _str(game.get("name")),
                "manufacturer": _str(game.get("manufacturer")),
                "year": meta["year"],
                "ipdb_id": _extract_ipdb_id(game),
                "img_url": _str(game.get("imgUrl")),
                "confidence": confidence,
                "score": round(score, 2),
                "match_reasons": reasons,
                "best_file_id": best_file_id,
                "file_confidence": file_confidence,
                "best_file_reasons": best_file_reasons,
                "best_file_matched_authors": best_file_matched_authors,
                "best_file_score": best_file_score,
                "best_file": best_file_summary,
                "roms": list(meta["roms"]),
                "vpx_count": len(vpx_files),
            }
        )
    return results


def format_info_title(title: str, style: str = "preserve") -> str:
    """Format a ``.info`` title according to ``preserve``, ``library``, or ``strict`` article style."""

    clean = (title or "").strip()
    if not clean:
        return ""
    mode = (style or "preserve").strip().casefold()
    if mode not in ("library", "strict"):
        return clean

    m_suffix = re.match(
        r"^(?!\s*(?:The|A|An)\s*(?:\(|\[))(.*?\S)\s*((?:\([^()]+\)|\[[^\[\]]+\]).*)$",
        clean,
        re.IGNORECASE,
    )
    if m_suffix:
        base = m_suffix.group(1).strip()
        suffix = " " + re.sub(r"\s+", " ", m_suffix.group(2).strip())
    else:
        base = clean
        suffix = ""

    if mode == "library":
        if re.search(r",\s*(?:The|A|An)$", base, re.IGNORECASE):
            return f"{base}{suffix}"
        m_lead = re.match(r"^(The|A|An)\s+(.+)$", base, re.IGNORECASE)
        if m_lead:
            rest = m_lead.group(2).strip()
            article = m_lead.group(1)
            return f"{rest}, {article}{suffix}"
        return f"{base}{suffix}"

    # mode == "strict"
    m_trail = re.match(r"^(.+?),\s*(The|A|An)$", base, re.IGNORECASE)
    if m_trail:
        rest = m_trail.group(1).strip()
        article = m_trail.group(2)
        if re.match(r"^(?:The|A|An)\s+", rest, re.IGNORECASE):
            return f"{rest}{suffix}"
        return f"{article} {rest}{suffix}"
    return f"{base}{suffix}"


def _is_newer_release_day(rel_ms: int | None, baseline_ms: int) -> bool:
    """Return True when ``rel_ms`` is strictly newer than ``baseline_ms``.

    For real epoch-millisecond timestamps (>= 1 day since epoch), compares by UTC
    calendar day so ``YYYY-MM-DD`` midnight installed/release dates do not false-trigger
    on releases published later the same day.
    """

    if rel_ms is None or rel_ms <= baseline_ms:
        return False
    if rel_ms >= 86_400_000 and baseline_ms >= 86_400_000:
        return (rel_ms // 86_400_000) > (baseline_ms // 86_400_000)
    return rel_ms > baseline_ms


def evaluate_table_vps_status(
    catalog: VpsCatalog | None,
    *,
    vps_id: str = "",
    vps_file_id: str = "",
    installed_version: str = "",
    installed_updated_at: int | None = None,
    installed_release_date: int | None = None,
    installed_at: int | None = None,
    fallback_file_mtime: int | None = None,
    manual_version: bool = False,
    exclude_vpu_patch: bool = False,
    exclude_vr_only: bool = False,
) -> dict[str, Any]:
    """Evaluate matched-file update status and newer alternative VPX releases."""

    clean_vps_id = _str(vps_id)
    clean_file_id = _str(vps_file_id)
    clean_inst_ver = _str(installed_version)
    eff_inst_release = _int_or_none(installed_release_date)
    if eff_inst_release is None:
        eff_inst_release = _int_or_none(installed_updated_at)
    eff_installed_at = _int_or_none(installed_at)
    eff_fallback_mtime = _int_or_none(fallback_file_mtime)
    if eff_fallback_mtime is not None and eff_fallback_mtime <= 0:
        eff_fallback_mtime = None

    base_result: dict[str, Any] = {
        "linked": False,
        "vps_id": clean_vps_id,
        "vps_file_id": clean_file_id,
        "game_name": "",
        "manufacturer": "",
        "year": None,
        "installed_version": clean_inst_ver,
        "release_date": eff_inst_release,
        "installed_updated_at": eff_inst_release,
        "installed_at": eff_installed_at,
        "manual_version": bool(manual_version),
        "matched_file": None,
        "matched_update_available": False,
        "matched_update": None,
        "alt_newer_count": 0,
        "alt_newer_releases": [],
        "alt_newer_available": False,
        "alt_baseline_at": None,
        "alt_baseline_source": "",
        "status": "unlinked",
    }

    if catalog is None or not clean_vps_id:
        return base_result

    game = catalog.get_game(clean_vps_id)
    if game is None:
        return base_result

    canonical_gid = _str(game.get("id"))
    base_result["linked"] = True
    base_result["vps_id"] = canonical_gid
    base_result["game_name"] = _str(game.get("name"))
    base_result["manufacturer"] = _str(game.get("manufacturer"))
    base_result["year"] = _int_or_none(game.get("year"))

    matched_raw: dict[str, Any] | None = None
    if clean_file_id:
        for tf in _as_list(game.get("tableFiles")):
            if isinstance(tf, dict) and _str(tf.get("id")).casefold() == clean_file_id.casefold():
                matched_raw = tf
                base_result["vps_file_id"] = _str(tf.get("id"))
                break

    matched_summary: dict[str, Any] | None = None
    matched_update_available = False
    matched_update: dict[str, Any] | None = None

    if matched_raw is not None:
        parent_summary: dict[str, Any] | None = None
        resolved_parent = catalog.resolve_vpu_patch_parent(matched_raw)
        if resolved_parent is not None:
            p_game, p_tf = resolved_parent
            p_rel = _release_date_ms(p_tf)
            parent_summary = {
                "game_id": _str(p_game.get("id")),
                "game_name": _str(p_game.get("name")),
                "file_id": _str(p_tf.get("id")),
                "version": _str(p_tf.get("version")),
                "authors": _normalize_authors(p_tf.get("authors")),
                "release_date": p_rel,
                "updated_at": p_rel,
                "created_at": _int_or_none(p_tf.get("createdAt")),
                "db_updated_at": _int_or_none(p_tf.get("updatedAt")),
                "table_format": _str(p_tf.get("tableFormat")),
            }
        matched_summary = _summarize_table_file(matched_raw, parent_summary=parent_summary)

        live_ver = _str(matched_raw.get("version"))
        live_release_at = _release_date_ms(matched_raw)
        same_version = bool(
            clean_inst_ver
            and live_ver
            and _normalize_version(live_ver) == _normalize_version(clean_inst_ver)
        )
        if clean_inst_ver and live_ver and not same_version:
            matched_update_available = True
        elif (
            eff_inst_release is not None
            and live_release_at is not None
            and live_release_at > eff_inst_release
        ):
            # When version strings already match, ignore sub-day differences caused by YYYY-MM-DD
            # manual dates truncating the timestamp to 00:00:00 UTC on the same calendar day.
            if same_version and live_release_at >= 86_400_000 and eff_inst_release >= 86_400_000:
                if (live_release_at // 86_400_000) > (eff_inst_release // 86_400_000):
                    matched_update_available = True
            else:
                matched_update_available = True

        if matched_update_available:
            matched_update = _summarize_release_item(matched_raw)

    base_result["matched_file"] = matched_summary
    base_result["matched_update_available"] = matched_update_available
    base_result["matched_update"] = matched_update

    # Build eligible alternative VPX releases under the same game.
    eligible_alts: list[dict[str, Any]] = []
    matched_fid_cf = _str(base_result["vps_file_id"]).casefold() if matched_raw is not None else ""
    for tf in _as_list(game.get("tableFiles")):
        if not isinstance(tf, dict):
            continue
        fid = _str(tf.get("id"))
        if matched_fid_cf and fid.casefold() == matched_fid_cf:
            continue
        if _str(tf.get("tableFormat")).casefold() != "vpx":
            continue
        if tf.get("broken"):
            continue
        if exclude_vpu_patch and _is_vpu_patch(tf):
            continue
        if exclude_vr_only and _is_vr_only(tf):
            continue
        eligible_alts.append(tf)

    alt_baseline_at: int | None = None
    alt_baseline_source = ""
    if matched_summary is not None:
        if eff_inst_release is not None:
            baseline_release_at = eff_inst_release
            alt_baseline_at = eff_inst_release
            alt_baseline_source = "release_date"
        else:
            baseline_release_at = matched_summary.get("release_date") or 0
            alt_baseline_at = baseline_release_at or None
            alt_baseline_source = "matched_release" if baseline_release_at else ""
        newer = [
            tf
            for tf in eligible_alts
            if _is_newer_release_day(_release_date_ms(tf), baseline_release_at)
        ]
        newer.sort(key=lambda tf: _release_date_ms(tf) or 0, reverse=True)
        alt_newer_count = len(newer)
        alt_newer_releases = [_summarize_release_item(tf) for tf in newer[:5]]
        alt_newer_available = alt_newer_count > 0
    else:
        if eff_inst_release is not None:
            alt_baseline_at = eff_inst_release
            alt_baseline_source = "release_date"
        elif eff_installed_at is not None:
            alt_baseline_at = eff_installed_at
            alt_baseline_source = "installed_at"
        elif eff_fallback_mtime is not None:
            alt_baseline_at = eff_fallback_mtime
            alt_baseline_source = "vpx_mtime"

        if alt_baseline_at is not None:
            newer = [
                tf
                for tf in eligible_alts
                if _is_newer_release_day(_release_date_ms(tf), alt_baseline_at)
            ]
            newer.sort(key=lambda tf: _release_date_ms(tf) or 0, reverse=True)
            alt_newer_count = len(newer)
            alt_newer_releases = [_summarize_release_item(tf) for tf in newer[:5]]
            alt_newer_available = alt_newer_count > 0
        else:
            # Linked game-only with no release, installed, or file timestamp: show latest VPX
            # releases as hints without marking the table as having an update over an unknown baseline.
            hints = sorted(
                eligible_alts,
                key=lambda tf: _release_date_ms(tf) or 0,
                reverse=True,
            )
            alt_newer_count = 0
            alt_newer_releases = [_summarize_release_item(tf) for tf in hints[:5]]
            alt_newer_available = False

    base_result["alt_newer_count"] = alt_newer_count
    base_result["alt_newer_releases"] = alt_newer_releases
    base_result["alt_newer_available"] = alt_newer_available
    base_result["alt_baseline_at"] = alt_baseline_at
    base_result["alt_baseline_source"] = alt_baseline_source

    if matched_update_available:
        status = "update"
    elif alt_newer_available:
        status = "alt-newer"
    elif matched_summary is not None:
        status = "up-to-date"
    else:
        status = "game-only"

    base_result["status"] = status
    return base_result


def read_info_vps_fields(info_path: Path) -> dict[str, Any]:
    """Read VPS-related fields from ``Info`` inside a table's ``.info`` JSON file."""

    defaults: dict[str, Any] = {
        "vps_id": "",
        "vps_file_id": "",
        "version": "",
        "release_date": None,
        "updated_at": None,
        "installed_at": None,
        "manual_version": False,
        "base_file": "",
        "authors": [],
        "title": "",
        "manufacturer": "",
        "year": None,
        "ipdb_id": "",
        "rom": "",
        "tags": [],
    }
    path = Path(info_path)
    if not path.is_file():
        return defaults
    try:
        doc = json.loads(read_text(path))
    except (OSError, ValueError, TypeError):
        return defaults
    if not isinstance(doc, dict):
        return defaults
    info = doc.get("Info")
    if not isinstance(info, dict):
        return defaults

    raw_vps_id = _str(info.get("VPSId"))
    parsed_gid, parsed_fid = parse_vps_ref(raw_vps_id)
    file_id = _str(info.get("VPSFileId")) or parsed_fid
    rel_date = _int_or_none(info.get("VPSReleaseDate"))
    if rel_date is None:
        rel_date = _int_or_none(info.get("VPSUpdatedAt"))
    installed_at = _int_or_none(info.get("VPSInstalledAt"))

    user_block = doc.get("User")
    raw_tags = user_block.get("Tags") if isinstance(user_block, dict) else None
    tags = (
        [_str(t) for t in raw_tags if _str(t)]
        if isinstance(raw_tags, (list, tuple))
        else []
    )

    return {
        "vps_id": parsed_gid,
        "vps_file_id": file_id,
        "version": _str(info.get("Version")),
        "release_date": rel_date,
        "updated_at": rel_date,
        "installed_at": installed_at,
        "manual_version": bool(info.get("VPSVersionManual")),
        "base_file": _str(info.get("VPSBaseFile")),
        "authors": _normalize_authors(info.get("Authors")),
        "title": _str(info.get("Title")),
        "manufacturer": _str(info.get("Manufacturer")),
        "year": _int_or_none(info.get("Year")),
        "ipdb_id": _str(info.get("IPDBId")),
        "rom": _str(info.get("ROM")),
        "tags": tags,
    }


def _is_blank_info_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple)):
        return not any(_str(item) for item in value)
    return not bool(value)


def write_info_vps_link(
    info_path: Path,
    *,
    title: str = "",
    rom: str = "",
    vps_id: str = "",
    vps_file_id: str = "",
    version: str = "",
    updated_at: int | None = None,
    release_date: int | None = None,
    installed_at: int | None = None,
    title_sort_style: str = "preserve",
    manual_version: bool = False,
    authors: Sequence[str] = (),
    manufacturer: str = "",
    year: int | None = None,
    ipdb_id: str = "",
    base_file: str = "",
    game_type: str = "",
    theme: str = "",
    designer: str = "",
    players: int | None = None,
    tags: Sequence[str] = (),
    fill_blank_only: bool = False,
) -> None:
    """Merge VPS link metadata into ``info_path`` atomically, preserving ``VPX`` and ``User``."""

    path = Path(info_path)
    doc: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(read_text(path))
            if isinstance(loaded, dict):
                doc = loaded
        except (OSError, ValueError, TypeError):
            doc = {}

    info = doc.get("Info")
    if not isinstance(info, dict):
        info = {}
        doc["Info"] = info

    def _can_write_meta(key: str) -> bool:
        return (not fill_blank_only) or _is_blank_info_value(info.get(key))

    clean_title = _str(title)
    if clean_title and _can_write_meta("Title"):
        info["Title"] = format_info_title(clean_title, title_sort_style)
    if _str(rom):
        info["ROM"] = _str(rom)

    clean_vps_id = _str(vps_id)
    if clean_vps_id:
        info["VPSId"] = clean_vps_id
    else:
        info.pop("VPSId", None)

    clean_file_id = _str(vps_file_id)
    if clean_file_id:
        info["VPSFileId"] = clean_file_id
    else:
        info.pop("VPSFileId", None)

    clean_version = clean_version_prefix(_str(version))
    if clean_version:
        info["Version"] = clean_version
    elif manual_version:
        info.pop("Version", None)

    eff_release = _int_or_none(release_date)
    if eff_release is None:
        eff_release = _int_or_none(updated_at)
    if eff_release is not None:
        info["VPSReleaseDate"] = eff_release
        info["VPSUpdatedAt"] = eff_release
    else:
        info.pop("VPSReleaseDate", None)
        info.pop("VPSUpdatedAt", None)

    clean_installed = _int_or_none(installed_at)
    if clean_installed is not None:
        info["VPSInstalledAt"] = clean_installed
    else:
        info.pop("VPSInstalledAt", None)

    if manual_version:
        info["VPSVersionManual"] = True
    else:
        info.pop("VPSVersionManual", None)

    clean_base_file = _str(base_file)
    if clean_base_file:
        info["VPSBaseFile"] = clean_base_file
    else:
        info.pop("VPSBaseFile", None)

    clean_authors = [a.strip() for a in authors if _str(a)]
    if clean_authors and _can_write_meta("Authors"):
        info["Authors"] = clean_authors
    for info_key, str_val in (
        ("Manufacturer", _str(manufacturer)),
        ("IPDBId", _str(ipdb_id)),
        ("Type", _str(game_type)),
        ("Theme", _str(theme)),
        ("Designer", _str(designer)),
    ):
        if str_val and _can_write_meta(info_key):
            info[info_key] = str_val
    clean_year = _int_or_none(year)
    if clean_year is not None and _can_write_meta("Year"):
        info["Year"] = clean_year
    clean_players = _int_or_none(players)
    if clean_players is not None and clean_players > 0 and _can_write_meta("Players"):
        info["Players"] = clean_players

    clean_tags = [_str(t) for t in tags if _str(t)]
    if clean_tags:
        user_block = doc.get("User")
        if not isinstance(user_block, dict):
            user_block = {}
            doc["User"] = user_block
        prev_tags = user_block.get("Tags")
        existing_list = (
            [t for t in prev_tags if isinstance(t, str) and t.strip()]
            if isinstance(prev_tags, list)
            else []
        )
        combined = list(existing_list)
        seen_cf = {t.strip().casefold() for t in existing_list}
        for tag in clean_tags:
            if tag.casefold() not in seen_cf:
                combined.append(tag)
                seen_cf.add(tag.casefold())
        user_block["Tags"] = combined

    payload = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write_bytes(path, payload)
