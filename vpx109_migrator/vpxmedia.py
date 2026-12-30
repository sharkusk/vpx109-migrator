"""vpxmedia Sync API v2.4 client, local cache, convert-once, and bulk-fill helpers."""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .displays import find_ffmpeg
from .models import (
    __version__,
    _atomic_write_bytes,
    _find_child_ci,
    is_inside,
    read_text,
)
from .popper import PopperRecord, load_popper_games

VPXMEDIA_BASE_URL = "https://media.vpinplay.com"
VPXMEDIA_API_PREFIX = "/api/v1"
VPXMEDIA_LIBRARY_CACHE_FILE = ".vpxmedia_library_cache.json"
VPXMEDIA_INSTALLED_MANIFEST_FILE = ".vpxmedia_installed.json"
VPXMEDIA_BACKUP_DIRNAME = "_vpxmedia_backup"
VPXMEDIA_DEFAULT_TYPES: tuple[str, ...] = (
    "Wheel",
    "Logo",
    "GameInfo",
    "GameHelp",
    "Audio",
    "AudioLaunch",
    "Topper",
    "RealDMD",
    "RealColorDMD",
    "Loading",
    "Other",
)
VPXMEDIA_BULK_DEFAULT_TYPES: tuple[str, ...] = (
    "Wheel",
    "Logo",
    "GameInfo",
    "GameHelp",
    "Audio",
    "AudioLaunch",
    "Loading",
)
VPXMEDIA_POPPER_SLOTS: dict[str, str] = {
    "wheel": "Wheel",
    "gameinfo": "GameInfo",
    "gamehelp": "GameHelp",
    "audio": "Audio",
    "audiolaunch": "AudioLaunch",
    "topper": "Topper",
    "loading": "Loading",
}

MAX_VPXMEDIA_API_KEY_LEN = 256
_MAX_API_JSON_BYTES = 32 * 1024 * 1024
_MAX_MEDIA_DOWNLOAD_BYTES = 512 * 1024 * 1024
_VALID_ANIMATED_POLICIES = frozenset(
    {"any", "prefer_static", "prefer_animated", "only_static", "only_animated"}
)
_SAFE_TYPE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_SAFE_EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,12}$")
_VPX_MEDIA_RE = re.compile(r"^\(([^)]+)\)\s*(.+)$")
_CANON_TYPE_BY_CF: dict[str, str] = {t.casefold(): t for t in VPXMEDIA_DEFAULT_TYPES}


class _NoCrossHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject cross-host, cross-port, or HTTPS-to-HTTP downgrade redirects."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        orig = urllib.parse.urlsplit(req.full_url)
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        target = urllib.parse.urlsplit(resolved)
        orig_scheme = orig.scheme.casefold()
        target_scheme = target.scheme.casefold()
        if target_scheme not in {"http", "https"}:
            raise ValueError("vpxmedia redirect used an unsupported URL scheme.")
        if orig_scheme == "https" and target_scheme != "https":
            raise ValueError("vpxmedia attempted an HTTPS-to-HTTP downgrade redirect.")
        orig_host = (orig.hostname or "").casefold()
        target_host = (target.hostname or "").casefold()
        if not orig_host or orig_host != target_host:
            raise ValueError("vpxmedia attempted a cross-host redirect.")
        orig_port = orig.port or (443 if orig_scheme == "https" else 80)
        target_port = target.port or (443 if target_scheme == "https" else 80)
        if orig_port != target_port:
            raise ValueError("vpxmedia attempted a cross-port redirect.")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_base_url(base_url: str) -> str:
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("vpxmedia base URL cannot be empty.")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Invalid vpxmedia base URL.")
    return cleaned


def _same_origin(url_a: str, url_b: str) -> bool:
    pa = urllib.parse.urlsplit(url_a)
    pb = urllib.parse.urlsplit(url_b)
    sa = pa.scheme.casefold()
    sb = pb.scheme.casefold()
    if sa not in {"http", "https"} or sa != sb:
        return False
    ha = (pa.hostname or "").casefold()
    hb = (pb.hostname or "").casefold()
    if not ha or ha != hb:
        return False
    port_a = pa.port or (443 if sa == "https" else 80)
    port_b = pb.port or (443 if sb == "https" else 80)
    return port_a == port_b


def _read_bounded_stream(resp: Any, max_bytes: int, limit_message: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(limit_message)
        chunks.append(chunk)
    return b"".join(chunks)


def _decode_gzip_if_needed(raw: bytes, headers: Any) -> bytes:
    cenc = ""
    if headers is not None:
        cenc = str(headers.get("Content-Encoding") or "").casefold()
    if "gzip" in cenc:
        try:
            return gzip.decompress(raw)
        except (OSError, EOFError, ValueError):
            raise ValueError("vpxmedia returned invalid gzip response data.") from None
    return raw


def _parse_retry_after(headers: Any, body: bytes = b"") -> str:
    if body:
        try:
            parsed = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict) and parsed.get("retry_after") is not None:
                return str(parsed["retry_after"]).strip()
        except (ValueError, TypeError):
            pass
    if headers is not None:
        hdr = str(headers.get("Retry-After") or "").strip()
        if hdr:
            return hdr
    return ""


def _parse_error_message(body: bytes) -> str:
    if not body:
        return ""
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
        if isinstance(parsed, dict) and parsed.get("error"):
            return str(parsed["error"]).strip()
    except (ValueError, TypeError):
        pass
    return ""


def _scrub_secret(message: str, secret: str) -> str:
    if secret and secret in message:
        return message.replace(secret, "[REDACTED]")
    return message


def validate_vpxmedia_api_key(api_key: str) -> str:
    """Validate and trim a vpxmedia API key without ever echoing it in errors."""

    if not isinstance(api_key, str):
        raise ValueError("vpxmedia API key must be a text string.")
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("vpxmedia API key cannot be empty.")
    if len(cleaned) > MAX_VPXMEDIA_API_KEY_LEN:
        raise ValueError(
            f"vpxmedia API key is too long (maximum {MAX_VPXMEDIA_API_KEY_LEN} characters)."
        )
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(
            "vpxmedia API key contains invalid whitespace or control characters."
        )
    return cleaned


def _api_get_json(
    api_key: str,
    endpoint_path: str,
    *,
    query_params: dict[str, str] | None = None,
    extra_headers: dict[str, str] | None = None,
    base_url: str = VPXMEDIA_BASE_URL,
    timeout: float = 20.0,
) -> tuple[int, dict[str, str], Any]:
    cleaned_key = validate_vpxmedia_api_key(api_key)
    norm_base = _normalize_base_url(base_url)
    url = f"{norm_base}{VPXMEDIA_API_PREFIX}{endpoint_path}"
    if query_params:
        qs = urllib.parse.urlencode(query_params)
        if qs:
            url = f"{url}?{qs}"

    headers: dict[str, str] = {
        "Authorization": f"Bearer {cleaned_key}",
        "User-Agent": f"vpx109-migrator/{__version__}",
        "Accept-Encoding": "gzip",
        "Accept": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)

    req = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(_NoCrossHostRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            resp_headers = {str(k).casefold(): str(v) for k, v in resp.headers.items()}
            raw = _read_bounded_stream(
                resp,
                _MAX_API_JSON_BYTES,
                "vpxmedia API response exceeded 32 MB safety limit.",
            )
            raw = _decode_gzip_if_needed(raw, resp.headers)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            resp_headers = (
                {str(k).casefold(): str(v) for k, v in exc.headers.items()}
                if exc.headers is not None
                else {}
            )
            return 304, resp_headers, None
        err_body = b""
        try:
            err_body = exc.read(65536)
            err_body = _decode_gzip_if_needed(err_body, exc.headers)
        except Exception:
            err_body = b""
        if exc.code in (401, 403):
            raise ValueError(
                "vpxmedia rejected your API key (HTTP "
                f"{exc.code}). Check your key on media.vpinplay.com."
            ) from None
        if exc.code == 429:
            wait = _parse_retry_after(exc.headers, err_body)
            detail = f" Retry after {wait}s." if wait else ""
            raise ValueError(f"vpxmedia rate limit reached (HTTP 429).{detail}") from None
        if exc.code == 503:
            wait = _parse_retry_after(exc.headers, err_body)
            detail = f" Retry after {wait}s." if wait else ""
            raise ValueError(
                f"vpxmedia library list is currently being built (HTTP 503).{detail}"
            ) from None
        api_err = _scrub_secret(_parse_error_message(err_body), cleaned_key)
        suffix = f": {api_err}" if api_err else ""
        raise ValueError(f"vpxmedia API returned HTTP {exc.code}{suffix}") from None
    except ValueError as exc:
        raise ValueError(_scrub_secret(str(exc), cleaned_key)) from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        raise ValueError(
            _scrub_secret(f"Could not reach vpxmedia API: {exc}", cleaned_key)
        ) from None

    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("vpxmedia returned invalid JSON.") from None
    if not isinstance(parsed, dict):
        raise ValueError("vpxmedia returned an unexpected non-object JSON payload.")
    return status, resp_headers, parsed


def verify_vpxmedia_api_key(
    api_key: str,
    *,
    base_url: str = VPXMEDIA_BASE_URL,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Verify a vpxmedia API key against ``GET /api/v1/me``."""

    _status, _headers, data = _api_get_json(
        api_key,
        "/me",
        base_url=base_url,
        timeout=timeout,
    )
    user = str(data.get("user") or "").strip()
    if not user:
        raise ValueError("vpxmedia /me response did not include a user account.")
    raw_types = data.get("standard_types")
    standard_types = (
        [str(t) for t in raw_types if str(t).strip()]
        if isinstance(raw_types, list)
        else list(VPXMEDIA_DEFAULT_TYPES)
    )
    raw_subtags = data.get("subtags")
    subtags = list(raw_subtags) if isinstance(raw_subtags, list) else []
    return {
        "ok": True,
        "verified": True,
        "user": user,
        "role": str(data.get("role") or ""),
        "server_version": str(data.get("server_version") or ""),
        "spec_version": str(data.get("spec_version") or ""),
        "standard_types": standard_types,
        "subtags": subtags,
    }


def _normalize_media_types_param(media_types: Sequence[str]) -> str:
    cleaned = [str(t).strip() for t in media_types if str(t).strip()]
    return ",".join(dict.fromkeys(cleaned))


def search_vpxmedia(
    api_key: str,
    *,
    vps_id: str = "",
    query: str = "",
    media_types: Sequence[str] = (),
    base_url: str = VPXMEDIA_BASE_URL,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Search the vpxmedia library by ``vps_id`` or ``q`` via ``GET /api/v1/media``."""

    vps_clean = (vps_id or "").strip()
    query_clean = (query or "").strip()
    params: dict[str, str] = {}
    if vps_clean:
        params["vps_id"] = vps_clean
    elif query_clean:
        if len(query_clean) < 2 or len(query_clean) > 100:
            raise ValueError("Search query must be between 2 and 100 characters.")
        params["q"] = query_clean
    else:
        raise ValueError("Provide either vps_id or query to search vpxmedia.")

    types_param = _normalize_media_types_param(media_types)
    if types_param:
        params["type"] = types_param

    _status, _headers, data = _api_get_json(
        api_key,
        "/media",
        query_params=params,
        base_url=base_url,
        timeout=timeout,
    )
    tables = data.get("tables")
    if not isinstance(tables, list):
        raise ValueError("vpxmedia /media response was missing 'tables' list.")
    return {
        "tables": [t for t in tables if isinstance(t, dict)],
        "more": bool(data.get("more", False)),
    }


def _default_library_cache() -> dict[str, Any]:
    return {
        "version": 1,
        "cursor": "",
        "etag": "",
        "updated_at": "",
        "tables_by_folder": {},
    }


def _coerce_library_cache(raw: Any) -> dict[str, Any]:
    cache = _default_library_cache()
    if not isinstance(raw, dict):
        return cache
    cache["cursor"] = str(raw.get("cursor") or "").strip()
    cache["etag"] = str(raw.get("etag") or "").strip()
    cache["updated_at"] = str(raw.get("updated_at") or "").strip()
    raw_tables = raw.get("tables_by_folder")
    if isinstance(raw_tables, dict):
        cleaned_tables: dict[str, dict[str, Any]] = {}
        for folder, entry in raw_tables.items():
            if isinstance(folder, str) and folder and isinstance(entry, dict):
                cleaned_tables[folder] = entry
        cache["tables_by_folder"] = cleaned_tables
    return cache


def vpxmedia_library_cache_path(dest_tables: Path) -> Path:
    return Path(dest_tables).parent / VPXMEDIA_LIBRARY_CACHE_FILE


def load_vpxmedia_library_cache(dest_tables: Path) -> dict[str, Any]:
    """Load the local vpxmedia whole-library cache JSON (never contains API keys)."""

    path = vpxmedia_library_cache_path(dest_tables)
    try:
        if not path.is_file():
            return _default_library_cache()
        parsed = json.loads(read_text(path))
    except (OSError, ValueError, TypeError):
        return _default_library_cache()
    return _coerce_library_cache(parsed)


def save_vpxmedia_library_cache(dest_tables: Path, cache: dict[str, Any]) -> Path:
    """Atomically save non-secret library cache state under ``dest_tables.parent``."""

    path = vpxmedia_library_cache_path(dest_tables)
    sanitized = _coerce_library_cache(cache)
    payload = (json.dumps(sanitized, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write_bytes(path, payload)
    return path


def sync_vpxmedia_library_cache(
    api_key: str,
    dest_tables: Path,
    *,
    media_types: Sequence[str] = (),
    force_full: bool = False,
    base_url: str = VPXMEDIA_BASE_URL,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Sync the local whole-library cache via ``GET /api/v1/library`` with ETag/since support."""

    cache = _default_library_cache() if force_full else load_vpxmedia_library_cache(dest_tables)
    params: dict[str, str] = {}
    extra_headers: dict[str, str] = {}

    if not force_full and cache.get("cursor"):
        params["since"] = str(cache["cursor"])
    if not force_full and cache.get("etag"):
        extra_headers["If-None-Match"] = str(cache["etag"])
    types_param = _normalize_media_types_param(media_types)
    if types_param:
        params["type"] = types_param

    status, resp_headers, data = _api_get_json(
        api_key,
        "/library",
        query_params=params,
        extra_headers=extra_headers,
        base_url=base_url,
        timeout=timeout,
    )
    cache_path = vpxmedia_library_cache_path(dest_tables)

    if status == 304:
        return {
            "ok": True,
            "not_modified": True,
            "full": False,
            "cursor": str(cache.get("cursor") or ""),
            "etag": str(cache.get("etag") or ""),
            "table_count": len(cache.get("tables_by_folder") or {}),
            "updated_count": 0,
            "removed_count": 0,
            "cache_path": str(cache_path),
            "cache": cache,
        }

    if not isinstance(data, dict):
        raise ValueError("vpxmedia /library returned an unexpected response.")

    raw_tables = data.get("tables")
    if not isinstance(raw_tables, list):
        raise ValueError("vpxmedia /library response was missing 'tables' list.")

    is_full = bool(data.get("full", False)) or force_full or not cache.get("cursor")
    tables_by_folder: dict[str, dict[str, Any]] = (
        {} if is_full else dict(cache.get("tables_by_folder") or {})
    )

    removed_list = data.get("removed") or []
    removed_count = 0
    if not is_full and isinstance(removed_list, list):
        for folder in removed_list:
            key = str(folder or "")
            if key and key in tables_by_folder:
                del tables_by_folder[key]
                removed_count += 1

    updated_count = 0
    for item in raw_tables:
        if not isinstance(item, dict):
            continue
        folder = str(item.get("folder") or "").strip()
        if not folder:
            continue
        tables_by_folder[folder] = item
        updated_count += 1

    new_cursor = str(data.get("cursor") or "").strip()
    new_etag = str(resp_headers.get("etag") or "").strip()
    if not new_etag and new_cursor:
        new_etag = f'"{new_cursor}"'

    new_cache = {
        "version": 1,
        "cursor": new_cursor,
        "etag": new_etag,
        "updated_at": _utc_now_iso(),
        "tables_by_folder": tables_by_folder,
    }
    saved_path = save_vpxmedia_library_cache(dest_tables, new_cache)
    return {
        "ok": True,
        "not_modified": False,
        "full": is_full,
        "cursor": new_cursor,
        "etag": new_etag,
        "table_count": len(tables_by_folder),
        "updated_count": updated_count,
        "removed_count": removed_count,
        "cache_path": str(saved_path),
        "cache": new_cache,
    }


def index_library_by_vps_id(cache: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Index cached library tables by case-folded ``vps_id`` and every ``also`` ID."""

    if not isinstance(cache, dict):
        return {}
    tables_map = cache.get("tables_by_folder")
    if isinstance(tables_map, dict):
        entries = list(tables_map.values())
    elif isinstance(cache.get("tables"), list):
        entries = list(cache["tables"])
    else:
        return {}

    index: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        vps_id = str(entry.get("vps_id") or "").strip().casefold()
        if vps_id:
            index.setdefault(vps_id, entry)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        also = entry.get("also") or []
        if isinstance(also, list):
            for alt_id in also:
                alt_cf = str(alt_id or "").strip().casefold()
                if alt_cf:
                    index.setdefault(alt_cf, entry)
    return index


def _default_installed_manifest() -> dict[str, Any]:
    return {"version": 1, "tables": {}}


def _coerce_installed_manifest(raw: Any) -> dict[str, Any]:
    manifest = _default_installed_manifest()
    if not isinstance(raw, dict):
        return manifest
    raw_tables = raw.get("tables")
    if isinstance(raw_tables, dict):
        tables_out: dict[str, dict[str, dict[str, str]]] = {}
        for folder_key, slot_map in raw_tables.items():
            if not isinstance(folder_key, str) or not isinstance(slot_map, dict):
                continue
            slots_out: dict[str, dict[str, str]] = {}
            for slot_key, entry in slot_map.items():
                if not isinstance(slot_key, str) or not isinstance(entry, dict):
                    continue
                slots_out[slot_key.casefold()] = {
                    "vpinplay_sha1": str(entry.get("vpinplay_sha1") or "").casefold(),
                    "local_sha1": str(entry.get("local_sha1") or "").casefold(),
                    "filename": str(entry.get("filename") or ""),
                    "popper_path": str(entry.get("popper_path") or ""),
                    "source_name": str(entry.get("source_name") or ""),
                    "converted_from": str(entry.get("converted_from") or ""),
                    "installed_at": str(entry.get("installed_at") or ""),
                }
            if slots_out:
                tables_out[folder_key.casefold()] = slots_out
        manifest["tables"] = tables_out
    return manifest


def vpxmedia_installed_manifest_path(dest_tables: Path) -> Path:
    return Path(dest_tables).parent / VPXMEDIA_INSTALLED_MANIFEST_FILE


def load_vpxmedia_installed_manifest(dest_tables: Path) -> dict[str, Any]:
    """Load the local installed-media manifest under ``dest_tables.parent``."""

    path = vpxmedia_installed_manifest_path(dest_tables)
    try:
        if not path.is_file():
            return _default_installed_manifest()
        parsed = json.loads(read_text(path))
    except (OSError, ValueError, TypeError):
        return _default_installed_manifest()
    return _coerce_installed_manifest(parsed)


def save_vpxmedia_installed_manifest(dest_tables: Path, manifest: dict[str, Any]) -> Path:
    """Atomically persist the local installed-media manifest (no secrets stored)."""

    path = vpxmedia_installed_manifest_path(dest_tables)
    sanitized = _coerce_installed_manifest(manifest)
    payload = (json.dumps(sanitized, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write_bytes(path, payload)
    return path


def _validate_safe_folder_name(folder_name: str) -> str:
    if not isinstance(folder_name, str):
        raise ValueError("Table folder name must be a string.")
    cleaned = folder_name.strip()
    if (
        not cleaned
        or cleaned in {".", ".."}
        or cleaned.startswith(".")
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
    ):
        raise ValueError(f"Unsafe table folder name: {folder_name!r}")
    return cleaned


def _validate_safe_media_type(media_type: str) -> str:
    if not isinstance(media_type, str):
        raise ValueError("Media type must be a string.")
    cleaned = media_type.strip()
    if not cleaned or not _SAFE_TYPE_RE.match(cleaned):
        raise ValueError(f"Unsafe media type: {media_type!r}")
    return _CANON_TYPE_BY_CF.get(cleaned.casefold(), cleaned)


def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(262144)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().casefold()


def _scan_local_tagged_medias(
    dest_tables: Path,
    folder_name: str,
    *,
    compute_sha1: bool = True,
) -> tuple[Path | None, dict[str, list[dict[str, Any]]]]:
    """Inspect ``dest_tables / folder_name / medias`` for tagged ``(Type) *`` files."""

    table_dir = _find_child_ci(dest_tables, folder_name, want_dir=True)
    if table_dir is None:
        return None, {}
    medias_dir = _find_child_ci(table_dir, "medias", want_dir=True)
    if medias_dir is None or not medias_dir.is_dir():
        return table_dir, {}

    by_type: dict[str, list[dict[str, Any]]] = {}
    try:
        entries = sorted(medias_dir.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return table_dir, {}

    for entry in entries:
        if entry.name.startswith(".") or entry.name.startswith("._vpx_"):
            continue
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        m = _VPX_MEDIA_RE.match(entry.name)
        if not m:
            continue
        raw_type = m.group(1).strip()
        if not raw_type or not _SAFE_TYPE_RE.match(raw_type):
            continue
        canon_type = _CANON_TYPE_BY_CF.get(raw_type.casefold(), raw_type)
        try:
            size = int(entry.stat().st_size)
        except OSError:
            size = 0
        sha1_hex = ""
        if compute_sha1:
            try:
                sha1_hex = _sha1_file(entry)
            except OSError:
                sha1_hex = ""
        by_type.setdefault(canon_type.casefold(), []).append(
            {
                "type": canon_type,
                "filename": entry.name,
                "path": str(entry),
                "ext": entry.suffix.casefold(),
                "size": size,
                "sha1": sha1_hex,
                "_path_obj": entry,
            }
        )
    return table_dir, by_type


def _is_remote_file_installed(
    remote_sha1: str,
    local_items: Sequence[dict[str, Any]],
    manifest_entry: dict[str, str] | None,
) -> bool:
    r_sha1 = (remote_sha1 or "").strip().casefold()
    if not r_sha1 or not local_items:
        return False
    disk_sha1s: list[str] = []
    for item in local_items:
        sha1_val = str(item.get("sha1") or "").casefold()
        if not sha1_val and item.get("_path_obj") is not None:
            try:
                sha1_val = _sha1_file(item["_path_obj"])
                item["sha1"] = sha1_val
            except OSError:
                sha1_val = ""
        if sha1_val:
            disk_sha1s.append(sha1_val)
    if any(ds == r_sha1 for ds in disk_sha1s):
        return True
    if manifest_entry:
        m_vp = str(manifest_entry.get("vpinplay_sha1") or "").casefold()
        m_loc = str(manifest_entry.get("local_sha1") or "").casefold()
        if m_vp and m_loc and m_vp == r_sha1 and any(ds == m_loc for ds in disk_sha1s):
            return True
    return False


def get_table_vpxmedia_choices(
    api_key: str,
    dest_tables: Path,
    folder_name: str,
    *,
    vps_id: str = "",
    query: str = "",
    media_types: Sequence[str] = (),
    base_url: str = VPXMEDIA_BASE_URL,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Fetch remote choices for one table and annotate which items are already installed locally."""

    safe_folder = _validate_safe_folder_name(folder_name)
    vps_clean = (vps_id or "").strip()
    query_clean = (query or "").strip()

    matched_by = "vps_id" if vps_clean else "query"
    if vps_clean:
        result = search_vpxmedia(
            api_key,
            vps_id=vps_clean,
            media_types=media_types,
            base_url=base_url,
            timeout=timeout,
        )
        if not result["tables"] and len(query_clean) >= 2:
            matched_by = "query"
            result = search_vpxmedia(
                api_key,
                query=query_clean,
                media_types=media_types,
                base_url=base_url,
                timeout=timeout,
            )
    else:
        result = search_vpxmedia(
            api_key,
            query=query_clean,
            media_types=media_types,
            base_url=base_url,
            timeout=timeout,
        )

    _table_dir, local_raw = _scan_local_tagged_medias(
        Path(dest_tables), safe_folder, compute_sha1=True
    )
    manifest = load_vpxmedia_installed_manifest(Path(dest_tables))
    table_manifest = manifest.get("tables", {}).get(safe_folder.casefold(), {})

    local_by_type: dict[str, dict[str, Any]] = {}
    for type_cf, items in local_raw.items():
        canon = items[0]["type"] if items else _CANON_TYPE_BY_CF.get(type_cf, type_cf)
        clean_items = [
            {k: v for k, v in item.items() if k != "_path_obj"} for item in items
        ]
        local_by_type[canon] = {
            "type": canon,
            "count": len(clean_items),
            "files": clean_items,
            "primary": clean_items[0] if clean_items else None,
        }

    annotated_tables: list[dict[str, Any]] = []
    for tbl in result["tables"]:
        tbl_copy = dict(tbl)
        raw_media = tbl.get("media")
        media_out: dict[str, list[dict[str, Any]]] = {}
        if isinstance(raw_media, dict):
            for mtype, files in raw_media.items():
                if not isinstance(files, list):
                    continue
                mtype_cf = str(mtype).casefold()
                local_items = local_raw.get(mtype_cf, [])
                m_entry = table_manifest.get(mtype_cf)
                files_out: list[dict[str, Any]] = []
                for f in files:
                    if not isinstance(f, dict):
                        continue
                    f_copy = dict(f)
                    f_copy["installed"] = _is_remote_file_installed(
                        str(f.get("sha1") or ""),
                        local_items,
                        m_entry,
                    )
                    files_out.append(f_copy)
                media_out[str(mtype)] = files_out
        tbl_copy["media"] = media_out
        annotated_tables.append(tbl_copy)

    return {
        "folder_name": safe_folder,
        "matched_by": matched_by,
        "tables": annotated_tables,
        "more": bool(result.get("more", False)),
        "local_by_type": local_by_type,
    }


def _resolve_ffmpeg_bin(
    ffmpeg_path: Path | str | None,
    *,
    popper_media: Path | None = None,
    dest_tables: Path | None = None,
) -> str | None:
    if ffmpeg_path is not None and str(ffmpeg_path).strip():
        cand = Path(str(ffmpeg_path).strip())
        if cand.is_file():
            return str(cand)
        found = shutil.which(str(ffmpeg_path).strip())
        if found:
            return found
        return None
    vpx_root = Path(dest_tables).parent if dest_tables is not None else None
    return find_ffmpeg(media_root=popper_media, vpx_root=vpx_root)


def _run_ffmpeg_convert(
    ffmpeg_bin: str,
    raw_tmp: Path,
    conv_tmp: Path,
    *,
    raw_ext: str,
    media_type: str,
) -> str | None:
    """Convert ``raw_tmp`` into ``conv_tmp`` for Popper. Returns target ext or None."""

    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
        "timeout": 120,
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    raw_cf = raw_ext.casefold()
    type_cf = media_type.casefold()
    if raw_cf == ".webp":
        commands = [
            (
                ".png",
                [ffmpeg_bin, "-y", "-v", "error", "-i", str(raw_tmp), str(conv_tmp)],
            )
        ]
    elif raw_cf == ".webm" and type_cf == "wheel":
        commands = [
            (
                ".apng",
                [
                    ffmpeg_bin,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(raw_tmp),
                    "-plays",
                    "0",
                    "-f",
                    "apng",
                    str(conv_tmp),
                ],
            )
        ]
    elif raw_cf == ".webm":
        commands = [
            (
                ".mp4",
                [
                    ffmpeg_bin,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(raw_tmp),
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-movflags",
                    "+faststart",
                    str(conv_tmp),
                ],
            ),
            (
                ".mp4",
                [
                    ffmpeg_bin,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(raw_tmp),
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-an",
                    "-movflags",
                    "+faststart",
                    str(conv_tmp),
                ],
            ),
        ]
    else:
        return None

    for target_ext, cmd in commands:
        conv_tmp.unlink(missing_ok=True)
        try:
            proc = subprocess.run(cmd, **kwargs)
        except (OSError, subprocess.SubprocessError):
            conv_tmp.unlink(missing_ok=True)
            continue
        try:
            if proc.returncode == 0 and conv_tmp.is_file() and conv_tmp.stat().st_size > 0:
                return target_ext
        except OSError:
            pass
        conv_tmp.unlink(missing_ok=True)
    return None


def _determine_companion_stem(
    table_dir: Path,
    medias_dir: Path,
    folder_name: str,
) -> tuple[str, str]:
    """Determine ``(companion_stem, primary_vpx_stem)`` consistent with ``media_sync.py``."""

    vpx_files: list[Path] = []
    try:
        vpx_files = sorted(
            [p for p in table_dir.iterdir() if p.is_file() and p.suffix.casefold() == ".vpx"],
            key=lambda p: p.name.casefold(),
        )
    except OSError:
        vpx_files = []

    primary_vpx_stem = vpx_files[0].stem if vpx_files else ""
    single_vpx_stem = vpx_files[0].stem if len(vpx_files) == 1 else ""

    matches_folder = False
    matches_vpx = False
    if medias_dir.is_dir():
        try:
            for entry in medias_dir.iterdir():
                if entry.name.startswith(".") or entry.name.startswith("._vpx_"):
                    continue
                if not entry.is_file():
                    continue
                m = _VPX_MEDIA_RE.match(entry.name)
                if not m:
                    continue
                rem_stem_cf = Path(m.group(2).strip()).stem.casefold()
                if rem_stem_cf == folder_name.casefold():
                    matches_folder = True
                if single_vpx_stem and rem_stem_cf == single_vpx_stem.casefold():
                    matches_vpx = True
        except OSError:
            pass

    if single_vpx_stem and matches_vpx and not matches_folder:
        companion_stem = single_vpx_stem
    else:
        companion_stem = folder_name or single_vpx_stem
    return companion_stem, primary_vpx_stem


def _unique_move_dest(backup_dir: Path, filename: str) -> Path:
    candidate = backup_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        numbered = backup_dir / f"{stem}_{counter}{suffix}"
        if not numbered.exists():
            return numbered
        counter += 1


def _resolve_popper_game_name(
    *,
    popper_db: Path | None,
    table_dir: Path,
    folder_name: str,
    primary_vpx_stem: str,
) -> str:
    if popper_db is not None and Path(popper_db).is_file():
        popper_games: dict[str, PopperRecord] = load_popper_games(
            Path(popper_db), prefer_109=True
        )
        if popper_games:
            candidates: list[str] = []
            try:
                for child in sorted(table_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if child.is_file() and child.suffix.casefold() == ".vpx":
                        candidates.append(child.name.casefold())
                        candidates.append(f"{folder_name}\\{child.name}".casefold())
                        candidates.append(f"{folder_name}/{child.name}".casefold())
            except OSError:
                pass
            for base in (primary_vpx_stem, folder_name):
                if not base:
                    continue
                if not base.casefold().endswith(".vpx"):
                    candidates.append(f"{base}.vpx".casefold())
                candidates.append(base.casefold())
            for key in candidates:
                rec = popper_games.get(key)
                if rec is not None and rec.game_name:
                    return rec.game_name
            folder_cf = folder_name.casefold()
            for rec in popper_games.values():
                if rec.game_name and rec.game_name.casefold() == folder_cf:
                    return rec.game_name
    if primary_vpx_stem:
        return primary_vpx_stem
    return folder_name


def _sanitize_filename_stem(name: str, fallback: str) -> str:
    cleaned = name.strip().replace("/", "_").replace("\\", "_")
    if not cleaned or cleaned in {".", ".."} or cleaned.startswith("."):
        return fallback
    return cleaned


def install_vpxmedia_item(
    dest_tables: Path,
    folder_name: str,
    media_type: str,
    url: str,
    *,
    size: int = 0,
    sha1: str = "",
    source_name: str = "",
    base_url: str = VPXMEDIA_BASE_URL,
    convert_for_popper: bool = True,
    mirror_to_popper: bool = True,
    hardlink_media: bool = True,
    popper_media: Path | None = None,
    popper_db: Path | None = None,
    ffmpeg_path: Path | str | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Safely download, verify, optionally convert, back up, and install one vpxmedia file."""

    dest_root = Path(dest_tables)
    safe_folder = _validate_safe_folder_name(folder_name)
    canon_type = _validate_safe_media_type(media_type)
    norm_base = _normalize_base_url(base_url)

    clean_url = (url or "").strip()
    if not clean_url or not _same_origin(clean_url, norm_base):
        raise ValueError("vpxmedia download URL does not match configured server origin.")

    table_dir = dest_root / safe_folder
    if not table_dir.is_dir() or not is_inside(table_dir, dest_root):
        raise ValueError(f"Table folder does not exist inside destination tables: {safe_folder}")
    if table_dir.resolve() == dest_root.resolve():
        raise ValueError("Invalid table directory.")

    raw_ext = ""
    if source_name:
        raw_ext = Path(source_name.strip()).suffix.casefold()
    if not raw_ext:
        raw_ext = Path(urllib.parse.urlsplit(clean_url).path).suffix.casefold()
    if not raw_ext or not _SAFE_EXT_RE.match(raw_ext):
        raise ValueError("vpxmedia item has an invalid or missing file extension.")

    medias_dir = _find_child_ci(table_dir, "medias", want_dir=True) or (table_dir / "medias")
    medias_dir.mkdir(parents=True, exist_ok=True)

    token = secrets.token_hex(8)
    raw_tmp = medias_dir / f".vpxmedia-{token}.part"
    conv_tmp: Path | None = None
    artifact_tmp: Path | None = None

    try:
        # Public media download: NEVER send Authorization header.
        req = urllib.request.Request(
            clean_url,
            headers={"User-Agent": f"vpx109-migrator/{__version__}"},
            method="GET",
        )
        opener = urllib.request.build_opener(_NoCrossHostRedirectHandler())
        dl_sha1 = hashlib.sha1()
        dl_size = 0
        try:
            with opener.open(req, timeout=timeout) as resp:
                with raw_tmp.open("wb") as out_handle:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        dl_size += len(chunk)
                        if dl_size > _MAX_MEDIA_DOWNLOAD_BYTES:
                            raise ValueError("vpxmedia download exceeded 512 MB safety limit.")
                        dl_sha1.update(chunk)
                        out_handle.write(chunk)
        except urllib.error.HTTPError as exc:
            raise ValueError(f"vpxmedia file download returned HTTP {exc.code}.") from None
        except ValueError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise ValueError(f"vpxmedia file download failed: {exc}") from None

        actual_raw_sha1 = dl_sha1.hexdigest().casefold()
        expected_size = int(size or 0)
        if expected_size > 0 and dl_size != expected_size:
            raise ValueError(
                f"Downloaded size mismatch ({dl_size} != expected {expected_size})."
            )
        expected_sha1 = (sha1 or "").strip().casefold()
        if expected_sha1 and actual_raw_sha1 != expected_sha1:
            raise ValueError("Downloaded SHA-1 checksum mismatch.")

        final_ext = raw_ext
        converted_from = ""
        artifact_tmp = raw_tmp

        if convert_for_popper and raw_ext in {".webp", ".webm"}:
            ffmpeg_bin = _resolve_ffmpeg_bin(
                ffmpeg_path,
                popper_media=popper_media,
                dest_tables=dest_root,
            )
            if ffmpeg_bin:
                target_ext_hint = ".png" if raw_ext == ".webp" else (
                    ".apng" if canon_type.casefold() == "wheel" else ".mp4"
                )
                conv_tmp = medias_dir / f".vpxmedia-{token}.conv{target_ext_hint}"
                converted_ext = _run_ffmpeg_convert(
                    ffmpeg_bin,
                    raw_tmp,
                    conv_tmp,
                    raw_ext=raw_ext,
                    media_type=canon_type,
                )
                if converted_ext is not None:
                    raw_tmp.unlink(missing_ok=True)
                    artifact_tmp = conv_tmp
                    final_ext = converted_ext
                    converted_from = raw_ext
                else:
                    conv_tmp.unlink(missing_ok=True)
                    conv_tmp = None

        local_sha1 = _sha1_file(artifact_tmp)
        final_size = int(artifact_tmp.stat().st_size)

        companion_stem, primary_vpx_stem = _determine_companion_stem(
            table_dir, medias_dir, safe_folder
        )
        final_filename = f"({canon_type}) {companion_stem}{final_ext}"
        final_vpx_path = medias_dir / final_filename

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_root = dest_root.parent / VPXMEDIA_BACKUP_DIRNAME / stamp
        backed_up: list[str] = []

        # Back up any existing files of the same media type in medias/ before replacing.
        existing_same_type: list[Path] = []
        type_cf = canon_type.casefold()
        for entry in sorted(medias_dir.iterdir(), key=lambda p: p.name.casefold()):
            if entry == artifact_tmp or entry == raw_tmp:
                continue
            if entry.name.startswith(".") or entry.name.startswith("._vpx_"):
                continue
            if not entry.is_file():
                continue
            m = _VPX_MEDIA_RE.match(entry.name)
            if m and m.group(1).strip().casefold() == type_cf:
                existing_same_type.append(entry)
            elif entry.name.casefold() == final_filename.casefold():
                existing_same_type.append(entry)

        if existing_same_type:
            backup_medias_dir = backup_root / safe_folder / "medias"
            backup_medias_dir.mkdir(parents=True, exist_ok=True)
            for old_path in existing_same_type:
                dst = _unique_move_dest(backup_medias_dir, old_path.name)
                shutil.move(str(old_path), str(dst))
                backed_up.append(str(dst))

        os.replace(artifact_tmp, final_vpx_path)
        artifact_tmp = None
        conv_tmp = None
        raw_tmp_exists = False
        try:
            raw_tmp_exists = raw_tmp.exists()
        except OSError:
            raw_tmp_exists = False
        if raw_tmp_exists:
            raw_tmp.unlink(missing_ok=True)

        popper_target_str = ""
        mirrored_popper = False
        hardlinked = False
        popper_slot = VPXMEDIA_POPPER_SLOTS.get(type_cf)
        if mirror_to_popper and popper_slot and popper_media is not None:
            popper_root = Path(popper_media)
            if popper_root.is_dir():
                game_name = _resolve_popper_game_name(
                    popper_db=popper_db,
                    table_dir=table_dir,
                    folder_name=safe_folder,
                    primary_vpx_stem=primary_vpx_stem,
                )
                game_name = _sanitize_filename_stem(game_name, safe_folder)
                target_dir = _find_child_ci(popper_root, popper_slot, want_dir=True) or (
                    popper_root / popper_slot
                )
                target_dir.mkdir(parents=True, exist_ok=True)
                popper_target_path = target_dir / f"{game_name}{final_ext}"

                existing_popper: list[Path] = []
                game_cf = game_name.casefold()
                for entry in sorted(target_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if entry.name.startswith(".") or not entry.is_file():
                        continue
                    if entry.stem.casefold() != game_cf:
                        continue
                    try:
                        if os.path.samefile(entry, final_vpx_path):
                            continue
                    except OSError:
                        pass
                    existing_popper.append(entry)

                if existing_popper:
                    backup_popper_dir = backup_root / "POPMedia" / popper_slot
                    backup_popper_dir.mkdir(parents=True, exist_ok=True)
                    for old_p in existing_popper:
                        dst = _unique_move_dest(backup_popper_dir, old_p.name)
                        shutil.move(str(old_p), str(dst))
                        backed_up.append(str(dst))

                if hardlink_media:
                    try:
                        os.link(final_vpx_path, popper_target_path)
                        hardlinked = True
                    except OSError:
                        shutil.copy2(final_vpx_path, popper_target_path)
                else:
                    shutil.copy2(final_vpx_path, popper_target_path)
                popper_target_str = str(popper_target_path)
                mirrored_popper = True

        manifest = load_vpxmedia_installed_manifest(dest_root)
        table_slots = manifest["tables"].setdefault(safe_folder.casefold(), {})
        table_slots[type_cf] = {
            "vpinplay_sha1": expected_sha1 or actual_raw_sha1,
            "local_sha1": local_sha1,
            "filename": final_filename,
            "popper_path": popper_target_str,
            "source_name": source_name or final_filename,
            "converted_from": converted_from,
            "installed_at": _utc_now_iso(),
        }
        save_vpxmedia_installed_manifest(dest_root, manifest)

        return {
            "ok": True,
            "folder_name": safe_folder,
            "media_type": canon_type,
            "filename": final_filename,
            "vpx_path": str(final_vpx_path),
            "popper_path": popper_target_str,
            "mirrored_popper": mirrored_popper,
            "hardlinked": hardlinked,
            "converted": bool(converted_from),
            "converted_from": converted_from,
            "vpinplay_sha1": expected_sha1 or actual_raw_sha1,
            "local_sha1": local_sha1,
            "bytes": final_size,
            "backed_up": backed_up,
        }
    finally:
        raw_tmp.unlink(missing_ok=True)
        if conv_tmp is not None:
            conv_tmp.unlink(missing_ok=True)
        if artifact_tmp is not None:
            artifact_tmp.unlink(missing_ok=True)


def pick_vpxmedia_file_for_policy(
    files: Sequence[dict[str, Any]],
    animated_policy: str = "any",
) -> dict[str, Any] | None:
    """Select one remote media file from ``files`` according to ``animated_policy``."""

    policy = (animated_policy or "any").strip().casefold()
    if policy not in _VALID_ANIMATED_POLICIES:
        raise ValueError(f"Unsupported animated_policy: {animated_policy!r}")
    candidates = [f for f in files if isinstance(f, dict)]
    if not candidates:
        return None

    def _is_animated(item: dict[str, Any]) -> bool:
        tags = item.get("tags") or []
        return any(str(t).strip().casefold() == "animated" for t in tags)

    main_file = next((f for f in candidates if bool(f.get("main"))), candidates[0])

    if policy == "any":
        return main_file
    if policy == "prefer_static":
        return next((f for f in candidates if not _is_animated(f)), main_file)
    if policy == "prefer_animated":
        return next((f for f in candidates if _is_animated(f)), main_file)
    if policy == "only_static":
        return next((f for f in candidates if not _is_animated(f)), None)
    return next((f for f in candidates if _is_animated(f)), None)


def plan_vpxmedia_bulk_fill(
    dest_tables: Path,
    library_cache: dict[str, Any],
    tables: Sequence[dict[str, Any]],
    *,
    media_types: Sequence[str] = VPXMEDIA_BULK_DEFAULT_TYPES,
    animated_policy: str = "any",
    update_previously_synced: bool = False,
    convert_for_popper: bool = True,
    mirror_to_popper: bool = True,
    popper_media: Path | None = None,
    popper_db: Path | None = None,
    ffmpeg_path: Path | str | None = None,
) -> dict[str, Any]:
    """Plan bulk fill-missing / update actions offline from ``library_cache``."""

    _ = popper_db  # Reserved for UI/executor call symmetry.
    policy = (animated_policy or "any").strip().casefold()
    if policy not in _VALID_ANIMATED_POLICIES:
        raise ValueError(f"Unsupported animated_policy: {animated_policy!r}")

    dest_root = Path(dest_tables)
    req_types_raw = list(media_types) if media_types else list(VPXMEDIA_BULK_DEFAULT_TYPES)
    req_types: list[str] = []
    seen_types: set[str] = set()
    for raw_t in req_types_raw:
        t_clean = str(raw_t or "").strip()
        if not t_clean:
            continue
        t_cf = t_clean.casefold()
        if t_cf in seen_types:
            continue
        seen_types.add(t_cf)
        req_types.append(_CANON_TYPE_BY_CF.get(t_cf, t_clean))

    ffmpeg_bin = _resolve_ffmpeg_bin(
        ffmpeg_path,
        popper_media=popper_media,
        dest_tables=dest_root,
    )
    has_ffmpeg = bool(ffmpeg_bin)
    popper_dir_ok = bool(mirror_to_popper and popper_media is not None and Path(popper_media).is_dir())

    vps_index = index_library_by_vps_id(library_cache)
    manifest = load_vpxmedia_installed_manifest(dest_root)
    manifest_tables = manifest.get("tables", {})

    items: list[dict[str, Any]] = []
    tables_matched = 0
    tables_unlinked = 0
    add_count = 0
    update_count = 0
    skipped_existing = 0
    skipped_custom = 0
    total_bytes = 0

    for entry in tables:
        if not isinstance(entry, dict):
            continue
        folder_name = str(entry.get("folder_name") or "").strip()
        vps_id = str(entry.get("vps_id") or "").strip()
        vpx_name = str(entry.get("vpx_name") or "").strip()
        title = str(entry.get("title") or folder_name).strip()

        if not folder_name or not vps_id:
            tables_unlinked += 1
            continue

        lib_table = vps_index.get(vps_id.casefold())
        if lib_table is None:
            tables_unlinked += 1
            continue

        tables_matched += 1
        _table_dir, local_raw = _scan_local_tagged_medias(
            dest_root, folder_name, compute_sha1=False
        )
        table_manifest = manifest_tables.get(folder_name.casefold(), {})
        raw_lib_media = lib_table.get("media") or {}
        if not isinstance(raw_lib_media, dict):
            continue
        lib_media_ci: dict[str, tuple[str, list[dict[str, Any]]]] = {
            str(k).casefold(): (str(k), v)
            for k, v in raw_lib_media.items()
            if isinstance(v, list)
        }

        for req_type in req_types:
            type_cf = req_type.casefold()
            pair = lib_media_ci.get(type_cf)
            if not pair:
                continue
            canon_type, remote_files = pair
            candidate = pick_vpxmedia_file_for_policy(remote_files, policy)
            if candidate is None:
                continue

            cand_sha1 = str(candidate.get("sha1") or "").strip().casefold()
            cand_size = int(candidate.get("size") or 0)
            cand_url = str(candidate.get("url") or "").strip()
            cand_name = str(candidate.get("name") or "").strip()
            cand_tags = [str(t) for t in (candidate.get("tags") or [])]
            cand_main = bool(candidate.get("main", False))
            cand_alt = int(candidate.get("alt") or 0)
            if not cand_url:
                continue

            local_items = local_raw.get(type_cf, [])
            m_entry = table_manifest.get(type_cf)

            if not local_items:
                action = "add"
                reason = "missing_local"
                add_count += 1
            else:
                if _is_remote_file_installed(cand_sha1, local_items, m_entry):
                    skipped_existing += 1
                    continue
                disk_sha1s: list[str] = []
                for loc in local_items:
                    s = str(loc.get("sha1") or "").casefold()
                    if not s and loc.get("_path_obj") is not None:
                        try:
                            s = _sha1_file(loc["_path_obj"])
                            loc["sha1"] = s
                        except OSError:
                            s = ""
                    if s:
                        disk_sha1s.append(s)
                m_loc = str((m_entry or {}).get("local_sha1") or "").casefold()
                m_vp = str((m_entry or {}).get("vpinplay_sha1") or "").casefold()
                if (
                    update_previously_synced
                    and m_entry is not None
                    and m_loc
                    and any(ds == m_loc for ds in disk_sha1s)
                    and cand_sha1 != m_vp
                ):
                    action = "update"
                    reason = "remote_updated"
                    update_count += 1
                else:
                    skipped_custom += 1
                    continue

            cand_ext = Path(cand_name).suffix.casefold()
            if not cand_ext:
                cand_ext = Path(urllib.parse.urlsplit(cand_url).path).suffix.casefold()
            will_convert = bool(
                convert_for_popper and has_ffmpeg and cand_ext in {".webp", ".webm"}
            )
            will_mirror_popper = bool(
                popper_dir_ok and type_cf in VPXMEDIA_POPPER_SLOTS
            )
            total_bytes += cand_size

            items.append(
                {
                    "folder_name": folder_name,
                    "title": title,
                    "vps_id": vps_id,
                    "vpx_name": vpx_name,
                    "library_folder": str(lib_table.get("folder") or ""),
                    "media_type": _CANON_TYPE_BY_CF.get(type_cf, canon_type),
                    "action": action,
                    "reason": reason,
                    "url": cand_url,
                    "size": cand_size,
                    "sha1": cand_sha1,
                    "source_name": cand_name,
                    "tags": cand_tags,
                    "main": cand_main,
                    "alt": cand_alt,
                    "will_convert": will_convert,
                    "will_mirror_popper": will_mirror_popper,
                }
            )

    return {
        "items": items,
        "summary": {
            "tables_scanned": len(tables),
            "tables_matched": tables_matched,
            "tables_unlinked": tables_unlinked,
            "add_count": add_count,
            "update_count": update_count,
            "skipped_existing": skipped_existing,
            "skipped_custom": skipped_custom,
            "total_bytes": total_bytes,
        },
        "has_ffmpeg": has_ffmpeg,
    }


def execute_vpxmedia_bulk_fill(
    dest_tables: Path,
    items: Sequence[dict[str, Any]],
    *,
    base_url: str = VPXMEDIA_BASE_URL,
    mirror_to_popper: bool = True,
    convert_for_popper: bool = True,
    hardlink_media: bool = True,
    popper_media: Path | None = None,
    popper_db: Path | None = None,
    ffmpeg_path: Path | str | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Sequentially download and install planned vpxmedia bulk-fill items."""

    dest_root = Path(dest_tables)
    eff_ffmpeg = _resolve_ffmpeg_bin(
        ffmpeg_path,
        popper_media=popper_media,
        dest_tables=dest_root,
    )

    installed = 0
    converted = 0
    mirrored_popper = 0
    failed = 0
    results: list[dict[str, Any]] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        folder_name = str(item.get("folder_name") or "")
        media_type = str(item.get("media_type") or "")
        url = str(item.get("url") or "")
        try:
            res = install_vpxmedia_item(
                dest_root,
                folder_name,
                media_type,
                url,
                size=int(item.get("size") or 0),
                sha1=str(item.get("sha1") or ""),
                source_name=str(item.get("source_name") or ""),
                base_url=base_url,
                convert_for_popper=convert_for_popper,
                mirror_to_popper=mirror_to_popper,
                hardlink_media=hardlink_media,
                popper_media=popper_media,
                popper_db=popper_db,
                ffmpeg_path=eff_ffmpeg,
                timeout=timeout,
            )
            installed += 1
            if res.get("converted"):
                converted += 1
            if res.get("mirrored_popper"):
                mirrored_popper += 1
            results.append(res)
        except Exception as exc:
            failed += 1
            results.append(
                {
                    "ok": False,
                    "folder_name": folder_name,
                    "media_type": media_type,
                    "error": str(exc),
                }
            )

    return {
        "installed": installed,
        "converted": converted,
        "mirrored_popper": mirrored_popper,
        "failed": failed,
        "results": results,
    }
