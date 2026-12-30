"""DirectOutput (DOF) Config Tool synchronization and version-check helpers."""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import shutil
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .diagnostics import _find_dof_root
from .models import (
    __version__,
    _atomic_write_bytes,
    _find_child_ci,
    _temp_sibling_path,
    format_bytes,
    is_inside,
    read_text,
)

DOF_CONFIGTOOL_API_URL = "https://configtool.vpuniverse.com/api.php"
MAX_DOF_API_KEY_LEN = 256
MAX_DOF_ZIP_BYTES = 64 * 1024 * 1024
DOF_AUTO_CHECK_INTERVAL_SECS = 86400

_MAX_VERSION_RESPONSE_BYTES = 64 * 1024
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_REMOTE_DATETIME_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2}))?")
_REMOTE_COMPACT_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")

_STATE_KEYS: tuple[str, ...] = (
    "last_checked_at",
    "last_remote_version",
    "last_synced_at",
    "last_synced_version",
    "last_file_count",
)


class _NoCrossHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject cross-host redirects and HTTPS-to-HTTP downgrades so the API key never leaks."""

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
            raise RuntimeError("DOF Config Tool redirect used an unsupported URL scheme.")
        if orig_scheme == "https" and target_scheme != "https":
            raise RuntimeError("DOF Config Tool attempted an HTTPS-to-HTTP downgrade redirect.")
        orig_host = (orig.hostname or "").casefold()
        target_host = (target.hostname or "").casefold()
        if not orig_host or orig_host != target_host:
            raise RuntimeError("DOF Config Tool attempted a cross-host redirect.")
        orig_port = orig.port or (443 if orig_scheme == "https" else 80)
        target_port = target.port or (443 if target_scheme == "https" else 80)
        if orig_port != target_port:
            raise RuntimeError("DOF Config Tool attempted a cross-port redirect.")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def validate_dof_api_key(api_key: str) -> str:
    """Validate and trim a DOF Config Tool API key without echoing it in errors."""

    if not isinstance(api_key, str):
        raise ValueError("DOF Config Tool API key must be a text string.")
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("DOF Config Tool API key cannot be empty.")
    if len(cleaned) > MAX_DOF_API_KEY_LEN:
        raise ValueError(
            f"DOF Config Tool API key is too long (maximum {MAX_DOF_API_KEY_LEN} characters)."
        )
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(
            "DOF Config Tool API key contains invalid whitespace or control characters."
        )
    return cleaned


def read_dof_path_from_vpx109_ini(vpx109_ini: Path | None) -> Path | None:
    """Parse ``[Plugin.DOF] DOFPath`` (case-insensitive) from ``VPinballX.ini``."""

    if vpx109_ini is None:
        return None
    ini_path = Path(vpx109_ini)
    try:
        if not ini_path.is_file():
            return None
        content = read_text(ini_path)
    except OSError:
        return None

    in_dof_section = False
    found_val = ""
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_dof_section = line[1:-1].strip().casefold() == "plugin.dof"
            continue
        if in_dof_section and "=" in line:
            key, val = line.split("=", 1)
            if key.strip().casefold() == "dofpath":
                cleaned = val.strip()
                if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
                    cleaned = cleaned[1:-1].strip()
                found_val = cleaned
    return Path(found_val) if found_val else None


def _is_same_dir(a: Path, b: Path) -> bool:
    """Return True when ``a`` and ``b`` point to the same directory (including junctions/symlinks)."""

    try:
        return os.path.samefile(a, b)
    except OSError:
        try:
            return a.resolve() == b.resolve()
        except OSError:
            return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _config_file_tier(name_cf: str) -> int | None:
    if name_cf.startswith("directoutputconfig") and name_cf.endswith(".ini"):
        return 0
    if name_cf == "tablemappings.xml":
        return 1
    if name_cf.startswith("ledcontrol") and name_cf.endswith(".ini"):
        return 2
    if name_cf.endswith((".ini", ".xml")):
        return 3
    return None


def _inspect_config_dir(d: Path) -> tuple[int, str, list[str]]:
    """Count DOF config files in ``d`` and return ``(count, newest_iso_utc, sample_names[:8])``."""

    try:
        if not d.is_dir():
            return 0, "", []
        entries = list(d.iterdir())
    except OSError:
        return 0, "", []

    matched: list[tuple[int, str, str]] = []
    max_mtime: float | None = None
    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        name_cf = entry.name.casefold()
        tier = _config_file_tier(name_cf)
        if tier is None:
            continue
        matched.append((tier, name_cf, entry.name))
        try:
            mtime = entry.stat().st_mtime
            if max_mtime is None or mtime > max_mtime:
                max_mtime = mtime
        except OSError:
            continue

    matched.sort(key=lambda item: (item[0], item[1]))
    newest_iso = ""
    if max_mtime is not None:
        newest_iso = datetime.fromtimestamp(max_mtime, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    return len(matched), newest_iso, [item[2] for item in matched[:8]]


def _dir_contains_dof_configs(d: Path) -> bool:
    """Return True if ``d`` is a directory containing ``directoutputconfig*.ini`` or ``tablemappings.xml``."""

    try:
        if not d.is_dir():
            return False
        for entry in d.iterdir():
            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue
            name_cf = entry.name.casefold()
            if (name_cf.startswith("directoutputconfig") and name_cf.endswith(".ini")) or (
                name_cf == "tablemappings.xml"
            ):
                return True
    except OSError:
        return False
    return False


def _resolve_dirs_from_root(dof_root: Path) -> tuple[Path, Path | None, bool]:
    """Resolve ``(primary_dir, secondary_dir, same_target)`` under ``dof_root``."""

    doc_dir = _find_child_ci(dof_root, "directoutputconfig", want_dir=True)
    cfg_dir = _find_child_ci(dof_root, "Config", want_dir=True)
    if doc_dir is not None and cfg_dir is not None:
        if _is_same_dir(doc_dir, cfg_dir):
            return doc_dir, None, True
        return doc_dir, cfg_dir, False
    if doc_dir is not None:
        return doc_dir, None, False
    if cfg_dir is not None:
        return cfg_dir, None, False
    return dof_root / "directoutputconfig", None, False


def detect_dof_config_dirs(
    *,
    explicit_dir: Path | None = None,
    vpx109_ini: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
) -> dict[str, Any]:
    """Locate the cabinet's DOF configuration directories in priority order."""

    dof_root: Path | None = None
    primary_dir: Path | None = None
    secondary_dir: Path | None = None
    same_target = False
    source = ""

    explicit_str = str(explicit_dir).strip() if explicit_dir is not None else ""
    if explicit_str:
        exp_path = Path(explicit_str)
        source = "explicit"
        exp_name_cf = exp_path.name.casefold()
        if exp_name_cf in {"directoutputconfig", "config"} or _dir_contains_dof_configs(exp_path):
            primary_dir = exp_path
            dof_root = exp_path.parent
            doc_dir = _find_child_ci(dof_root, "directoutputconfig", want_dir=True)
            cfg_dir = _find_child_ci(dof_root, "Config", want_dir=True)
            if exp_name_cf == "directoutputconfig":
                sibling = cfg_dir
            elif exp_name_cf == "config":
                sibling = doc_dir
            else:
                sibling = next(
                    (
                        cand
                        for cand in (doc_dir, cfg_dir)
                        if cand is not None and not _is_same_dir(primary_dir, cand)
                    ),
                    None,
                )
            if sibling is not None:
                if _is_same_dir(primary_dir, sibling):
                    same_target = True
                    secondary_dir = None
                else:
                    secondary_dir = sibling
        else:
            dof_root = exp_path
            primary_dir, secondary_dir, same_target = _resolve_dirs_from_root(dof_root)
    else:
        ini_dof = read_dof_path_from_vpx109_ini(vpx109_ini)
        if ini_dof is not None:
            dof_root = ini_dof
            source = "VPinballX.ini DOFPath"
        elif vpx_root is not None:
            detected = _find_dof_root(Path(vpx_root), scan_root=scan_root)
            if detected is not None:
                dof_root = detected
                source = "auto-detected"

        if dof_root is None and sys.platform == "win32":
            win_default = Path(r"C:\DirectOutput")
            try:
                if win_default.is_dir():
                    dof_root = win_default
                    source = r"C:\DirectOutput"
            except OSError:
                pass

        if dof_root is not None:
            primary_dir, secondary_dir, same_target = _resolve_dirs_from_root(dof_root)

    if dof_root is None or primary_dir is None:
        return {
            "found": False,
            "dof_root": "",
            "primary_dir": "",
            "secondary_dir": "",
            "same_target": False,
            "source": "",
            "existing_count": 0,
            "existing_files": [],
            "last_updated": "",
            "local_version": "",
        }

    existing_count, last_updated, existing_files = _inspect_config_dir(primary_dir)
    return {
        "found": True,
        "dof_root": str(dof_root),
        "primary_dir": str(primary_dir),
        "secondary_dir": str(secondary_dir) if secondary_dir is not None else "",
        "same_target": bool(same_target),
        "source": source,
        "existing_count": existing_count,
        "existing_files": existing_files,
        "last_updated": last_updated,
        "local_version": read_local_dof_version(primary_dir),
    }


def _iter_dof_ini_files(
    config_dir: Path | None, *, include_ledcontrol: bool = False
) -> list[Path]:
    """Return sorted DOF INI paths in ``config_dir`` (``directoutputconfig.ini`` first)."""

    if config_dir is None:
        return []
    cfg_dir = Path(config_dir)
    try:
        if not cfg_dir.is_dir():
            return []
        entries = list(cfg_dir.iterdir())
    except OSError:
        return []

    ranked: list[tuple[int, str, Path]] = []
    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        name_cf = entry.name.casefold()
        if name_cf == "directoutputconfig.ini":
            ranked.append((0, name_cf, entry))
        elif name_cf.startswith("directoutputconfig") and name_cf.endswith(".ini"):
            ranked.append((1, name_cf, entry))
        elif include_ledcontrol and name_cf == "ledcontrol.ini":
            ranked.append((2, name_cf, entry))

    ranked.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in ranked]


def read_local_dof_version(config_dir: Path | None) -> str:
    """Parse ``[version] version = ...`` from local DOF INI files, or return ``""``."""

    for path in _iter_dof_ini_files(config_dir, include_ledcontrol=True):
        try:
            content = read_text(path)
        except OSError:
            continue
        in_version = False
        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith((";", "#")):
                continue
            if line.startswith("[") and "]" in line:
                end_idx = line.index("]")
                trailing = line[end_idx + 1 :].strip()
                if not trailing or trailing.startswith((";", "#")):
                    in_version = line[1:end_idx].strip().casefold() == "version"
                    continue
            if not in_version or "=" not in line:
                continue
            key, val = line.split("=", 1)
            if key.strip().casefold() != "version":
                continue
            for comment_sep in (";", "#"):
                if comment_sep in val:
                    val = val.split(comment_sep, 1)[0]
            cleaned = val.strip()
            if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
                cleaned = cleaned[1:-1].strip()
            if cleaned:
                return cleaned
    return ""


def _read_bounded_response(resp: Any, max_bytes: int, limit_message: str) -> bytes:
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


def _fetch_dof_endpoint(
    api_key: str | None = None,
    *,
    query: str,
    api_url: str,
    timeout: float,
    max_bytes: int,
    limit_message: str,
) -> bytes:
    """Fetch a DOF Config Tool endpoint without ever leaking the API key or URL."""

    cleaned_key = "" if query == "version" else validate_dof_api_key(api_key or "")
    api_url_clean = (api_url or "").strip()
    if not api_url_clean:
        raise ValueError("DOF Config Tool URL cannot be empty.")

    is_file_url = api_url_clean.casefold().startswith("file://")
    if is_file_url:
        try:
            with urllib.request.urlopen(api_url_clean, timeout=timeout) as resp:
                return _read_bounded_response(resp, max_bytes, limit_message)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise ValueError(
                    "DOF Config Tool rejected your API key (HTTP 401). "
                    "Copy the key again from configtool.vpuniverse.com -> Cabinets."
                ) from None
            raise RuntimeError(f"DOF Config Tool returned HTTP {exc.code}.") from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            raise RuntimeError(
                "Could not reach DOF Config Tool (configtool.vpuniverse.com). "
                "Check your internet connection and try again."
            ) from None

    parsed_api = urllib.parse.urlsplit(api_url_clean)
    if parsed_api.scheme.casefold() not in {"http", "https"} or not parsed_api.hostname:
        raise ValueError("Invalid DOF Config Tool URL.")

    if "?" in api_url_clean:
        sep = "" if api_url_clean.endswith(("?", "&")) else "&"
    else:
        sep = "?"
    quoted_query = urllib.parse.quote(query, safe="")
    if query == "version":
        request_url = f"{api_url_clean}{sep}query={quoted_query}"
    else:
        quoted_key = urllib.parse.quote(cleaned_key, safe="")
        request_url = f"{api_url_clean}{sep}query={quoted_query}&apikey={quoted_key}"

    req = urllib.request.Request(
        request_url,
        headers={"User-Agent": f"vpx109-migrator/{__version__}"},
    )
    opener = urllib.request.build_opener(_NoCrossHostRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            return _read_bounded_response(resp, max_bytes, limit_message)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError(
                "DOF Config Tool rejected your API key (HTTP 401). "
                "Copy the key again from configtool.vpuniverse.com -> Cabinets."
            ) from None
        raise RuntimeError(f"DOF Config Tool returned HTTP {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        raise RuntimeError(
            "Could not reach DOF Config Tool (configtool.vpuniverse.com). "
            "Check your internet connection and try again."
        ) from None


def verify_dof_api_key(
    api_key: str,
    *,
    api_url: str = DOF_CONFIGTOOL_API_URL,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Verify that ``api_key`` is accepted by DOF Config Tool without saving any files.

    Uses HTTP ``HEAD`` on ``query=getconfig`` (falling back to a 4-byte ``GET`` peek if
    ``HEAD`` returns 405), never echoing the key or URL in errors.
    """

    cleaned_key = validate_dof_api_key(api_key)
    api_url_clean = (api_url or "").strip()
    if not api_url_clean:
        raise ValueError("DOF Config Tool URL cannot be empty.")

    if api_url_clean.casefold().startswith("file://"):
        try:
            with urllib.request.urlopen(api_url_clean, timeout=timeout) as resp:
                head = resp.read(4)
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            raise RuntimeError(
                "Could not reach DOF Config Tool (configtool.vpuniverse.com). "
                "Check your internet connection and try again."
            ) from None
        if head != b"PK\x03\x04":
            raise ValueError(
                "DOF Config Tool rejected your API key (invalid response). "
                "Copy the key again from configtool.vpuniverse.com -> Cabinets."
            )
        return {"ok": True, "verified": True}

    parsed_api = urllib.parse.urlsplit(api_url_clean)
    if parsed_api.scheme.casefold() not in {"http", "https"} or not parsed_api.hostname:
        raise ValueError("Invalid DOF Config Tool URL.")

    sep = "" if api_url_clean.endswith(("?", "&")) else ("&" if "?" in api_url_clean else "?")
    quoted_key = urllib.parse.quote(cleaned_key, safe="")
    request_url = f"{api_url_clean}{sep}query=getconfig&apikey={quoted_key}"
    headers = {"User-Agent": f"vpx109-migrator/{__version__}"}
    opener = urllib.request.build_opener(_NoCrossHostRedirectHandler())

    def _handle_http_error(exc: urllib.error.HTTPError) -> None:
        if exc.code in (401, 403):
            raise ValueError(
                "DOF Config Tool rejected your API key (HTTP 401). "
                "Copy the key again from configtool.vpuniverse.com -> Cabinets."
            ) from None
        raise RuntimeError(f"DOF Config Tool returned HTTP {exc.code}.") from None

    req_head = urllib.request.Request(request_url, headers=headers, method="HEAD")
    try:
        with opener.open(req_head, timeout=timeout) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").casefold()
            cdisp = str(resp.headers.get("Content-Disposition") or "").casefold()
            if ("text/html" in ctype or "text/plain" in ctype) and "attachment" not in cdisp:
                raise ValueError(
                    "DOF Config Tool rejected your API key (unexpected HTML/text response). "
                    "Copy the key again from configtool.vpuniverse.com -> Cabinets."
                )
            return {"ok": True, "verified": True}
    except urllib.error.HTTPError as exc:
        if exc.code != 405:
            _handle_http_error(exc)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        raise RuntimeError(
            "Could not reach DOF Config Tool (configtool.vpuniverse.com). "
            "Check your internet connection and try again."
        ) from None

    # Fallback when HEAD is not allowed (HTTP 405): peek first 4 bytes of GET for ZIP magic.
    req_get = urllib.request.Request(request_url, headers=headers, method="GET")
    try:
        with opener.open(req_get, timeout=timeout) as resp:
            magic = resp.read(4)
            if magic != b"PK\x03\x04":
                raise ValueError(
                    "DOF Config Tool rejected your API key (did not return a ZIP archive). "
                    "Copy the key again from configtool.vpuniverse.com -> Cabinets."
                )
            return {"ok": True, "verified": True}
    except urllib.error.HTTPError as exc:
        _handle_http_error(exc)
        raise RuntimeError("DOF Config Tool verification failed.") from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        raise RuntimeError(
            "Could not reach DOF Config Tool (configtool.vpuniverse.com). "
            "Check your internet connection and try again."
        ) from None


def download_dof_config_zip(
    api_key: str,
    *,
    api_url: str = DOF_CONFIGTOOL_API_URL,
    timeout: float = 60.0,
) -> bytes:
    """Download and verify the DOF Config Tool ZIP archive for ``api_key``."""

    data = _fetch_dof_endpoint(
        api_key,
        query="getconfig",
        api_url=api_url,
        timeout=timeout,
        max_bytes=MAX_DOF_ZIP_BYTES,
        limit_message=(
            f"DOF Config Tool download exceeded the {format_bytes(MAX_DOF_ZIP_BYTES)} safety limit."
        ),
    )
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            if zf.testzip() is not None:
                raise ValueError("Corrupt ZIP member")
    except (zipfile.BadZipFile, ValueError, OSError):
        raise ValueError(
            "DOF Config Tool did not return a valid ZIP archive "
            "(check your API key and cabinet configuration)."
        ) from None
    return data


def _validate_zip_member_rel_path(info: zipfile.ZipInfo) -> Path | None:
    """Return safe relative ``Path`` for a ZIP member, None to skip, or raise ``ValueError`` on traversal."""

    raw_name = info.filename
    if not raw_name or "\x00" in raw_name:
        raise ValueError("DOF Config Tool ZIP archive contains an invalid empty or NUL path.")
    if raw_name.startswith(("/", "\\")) or _WINDOWS_DRIVE_RE.match(raw_name):
        raise ValueError("DOF Config Tool ZIP archive contains an unsafe absolute or drive path.")

    normalized = raw_name.replace("\\", "/")
    raw_parts = normalized.split("/")
    if any(part == ".." for part in raw_parts):
        raise ValueError("DOF Config Tool ZIP archive contains an unsafe path traversal entry.")

    parts = [part for part in raw_parts if part not in ("", ".")]
    if not parts:
        return None
    if parts[0].casefold() == "__macosx" or parts[-1].casefold() == ".ds_store":
        return None
    if info.is_dir():
        return None
    if stat.S_ISLNK(info.external_attr >> 16):
        raise ValueError("DOF Config Tool ZIP archive contains an unsafe symbolic link.")

    return Path(*parts)


def _allocate_backup_dir(backup_root: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = backup_root / stamp
    suffix = 1
    while candidate.exists():
        candidate = backup_root / f"{stamp}-{suffix}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def _backup_existing_files(
    target_dir: Path,
    rel_paths: list[Path],
    dest_backup_root: Path,
) -> bool:
    copied_any = False
    for rel_path in rel_paths:
        src = target_dir / rel_path
        if src.is_file():
            dst = dest_backup_root / rel_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied_any = True
    return copied_any


def _write_extracted_files(target_dir: Path, files: list[tuple[Path, bytes]]) -> None:
    for rel_path, payload in files:
        dest = target_dir / rel_path
        # Touch _temp_sibling_path check via _atomic_write_bytes to keep sibling temp naming consistent.
        _ = _temp_sibling_path(dest)
        _atomic_write_bytes(dest, payload)


def parse_dof_config_tables(config_dir: Path | None) -> dict[str, str]:
    """Parse ``[Config DOF]`` rows across ``directoutputconfig*.ini`` keyed by ROM."""

    tables: dict[str, str] = {}
    for path in _iter_dof_ini_files(config_dir, include_ledcontrol=False):
        try:
            content = read_text(path)
        except OSError:
            continue
        fname = path.name
        in_section = False
        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line.startswith("[") and "]" in line:
                end_idx = line.index("]")
                trailing = line[end_idx + 1 :].strip()
                if not trailing or trailing.startswith((";", "#")):
                    in_section = line[1:end_idx].strip().casefold() == "config dof"
                    continue
            if not in_section:
                continue
            parts = line.split(",", 1)
            rom_key = parts[0].strip().casefold()
            if not rom_key:
                continue
            entry = f"{fname}:{line}"
            if rom_key in tables:
                tables[rom_key] = f"{tables[rom_key]}\n{entry}"
            else:
                tables[rom_key] = entry
    return tables


def diff_dof_config_tables(before: dict[str, str], after: dict[str, str]) -> dict[str, Any]:
    """Compute added, updated, and removed ROM entries between two DOF table snapshots."""

    tables_added = sorted(k for k in after if k not in before)
    tables_updated = sorted(k for k in after if k in before and before[k] != after[k])
    tables_removed = sorted(k for k in before if k not in after)
    return {
        "tables_added": tables_added,
        "tables_updated": tables_updated,
        "tables_removed": tables_removed,
        "tables_changed_count": len(tables_added) + len(tables_updated),
    }


def apply_dof_config_zip(
    zip_bytes: bytes,
    primary_dir: Path,
    *,
    secondary_dir: Path | None = None,
    sync_secondary: bool = True,
    create_backup: bool = True,
) -> dict[str, Any]:
    """Safely validate, back up, and atomically extract a DOF Config Tool ZIP archive."""

    if len(zip_bytes) > MAX_DOF_ZIP_BYTES:
        raise ValueError(
            f"DOF Config Tool ZIP exceeds the {format_bytes(MAX_DOF_ZIP_BYTES)} safety limit."
        )

    primary = Path(primary_dir)
    primary_resolved = primary.resolve()
    secondary_path = Path(secondary_dir) if secondary_dir is not None else None

    extracted: dict[str, tuple[Path, bytes]] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            if zf.testzip() is not None:
                raise ValueError("DOF Config Tool ZIP archive failed CRC verification.")
            for info in zf.infolist():
                rel_path = _validate_zip_member_rel_path(info)
                if rel_path is None:
                    continue
                dest_resolved = (primary_resolved / rel_path).resolve()
                if dest_resolved == primary_resolved or not is_inside(dest_resolved, primary_resolved):
                    raise ValueError("DOF Config Tool ZIP archive resolved outside target directory.")
                extracted[rel_path.as_posix()] = (rel_path, zf.read(info.filename))
    except zipfile.BadZipFile:
        raise ValueError("DOF Config Tool data is not a valid ZIP archive.") from None

    if not extracted:
        raise ValueError("DOF Config Tool ZIP contained no configuration files.")

    before_tables = parse_dof_config_tables(primary)
    primary.mkdir(parents=True, exist_ok=True)
    will_sync_secondary = False
    if sync_secondary and secondary_path is not None:
        try:
            if secondary_path.is_dir() and not _is_same_dir(primary, secondary_path):
                secondary_resolved = secondary_path.resolve()
                for rel_path, _payload in extracted.values():
                    sec_dest = (secondary_resolved / rel_path).resolve()
                    if sec_dest == secondary_resolved or not is_inside(sec_dest, secondary_resolved):
                        raise ValueError(
                            "DOF Config Tool ZIP archive resolved outside secondary directory."
                        )
                will_sync_secondary = True
        except OSError:
            will_sync_secondary = False

    rel_paths = [item[0] for item in extracted.values()]
    backup_dir: Path | None = None
    if create_backup:
        primary_needs_backup = any((primary / rel).is_file() for rel in rel_paths)
        secondary_needs_backup = will_sync_secondary and secondary_path is not None and any(
            (secondary_path / rel).is_file() for rel in rel_paths
        )
        if primary_needs_backup or secondary_needs_backup:
            backup_dir = _allocate_backup_dir(primary.parent / "_dof_backup")
            if primary_needs_backup:
                _backup_existing_files(primary, rel_paths, backup_dir)
            if secondary_needs_backup and secondary_path is not None:
                _backup_existing_files(secondary_path, rel_paths, backup_dir / "secondary")

    file_items = list(extracted.values())
    _write_extracted_files(primary, file_items)
    if will_sync_secondary and secondary_path is not None:
        _write_extracted_files(secondary_path, file_items)

    after_tables = parse_dof_config_tables(primary)
    diff = diff_dof_config_tables(before_tables, after_tables)
    new_local_ver = read_local_dof_version(primary)
    rel_names = sorted(extracted.keys())
    return {
        "ok": True,
        "primary_dir": str(primary),
        "secondary_dir": str(secondary_path) if will_sync_secondary and secondary_path is not None else "",
        "synced_secondary": bool(will_sync_secondary),
        "files_written": rel_names,
        "file_count": len(rel_names),
        "zip_bytes": len(zip_bytes),
        "zip_human": format_bytes(len(zip_bytes)),
        "backup_dir": str(backup_dir) if backup_dir is not None else "",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "local_version": new_local_ver,
        "tables_added": diff["tables_added"],
        "tables_updated": diff["tables_updated"],
        "tables_removed": diff["tables_removed"],
        "tables_changed_count": diff["tables_changed_count"],
    }


def sync_dof_config(
    api_key: str,
    primary_dir: Path,
    *,
    secondary_dir: Path | None = None,
    sync_secondary: bool = True,
    create_backup: bool = True,
    api_url: str = DOF_CONFIGTOOL_API_URL,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Download and apply the latest DOF Config Tool configuration archive."""

    zip_bytes = download_dof_config_zip(api_key, api_url=api_url, timeout=timeout)
    return apply_dof_config_zip(
        zip_bytes,
        primary_dir,
        secondary_dir=secondary_dir,
        sync_secondary=sync_secondary,
        create_backup=create_backup,
    )


def check_dof_remote_version(
    api_key: str | None = None,
    *,
    api_url: str = DOF_CONFIGTOOL_API_URL,
    timeout: float = 15.0,
) -> str:
    """Query DOF Config Tool for the cabinet's latest config version string."""

    raw_bytes = _fetch_dof_endpoint(
        api_key,
        query="version",
        api_url=api_url,
        timeout=timeout,
        max_bytes=_MAX_VERSION_RESPONSE_BYTES,
        limit_message="DOF Config Tool version response exceeded safety limit.",
    )
    text = raw_bytes.decode("utf-8", errors="replace").strip()
    low = text.casefold()
    if not text or text.startswith("<") or "<html" in low or "<!doctype" in low:
        raise ValueError(
            "DOF Config Tool did not return a valid version string "
            "(check your API key and cabinet configuration)."
        )
    return text


def _default_sync_state() -> dict[str, Any]:
    return {
        "last_checked_at": 0.0,
        "last_remote_version": "",
        "last_synced_at": 0.0,
        "last_synced_version": "",
        "last_file_count": 0,
    }


def _coerce_sync_state(raw: Any) -> dict[str, Any]:
    state = _default_sync_state()
    if not isinstance(raw, dict):
        return state
    for key in ("last_checked_at", "last_synced_at"):
        val = raw.get(key)
        try:
            state[key] = float(val) if val is not None else 0.0
        except (TypeError, ValueError):
            state[key] = 0.0
    for key in ("last_remote_version", "last_synced_version"):
        val = raw.get(key)
        state[key] = str(val).strip() if val is not None else ""
    try:
        cnt = raw.get("last_file_count")
        state["last_file_count"] = int(cnt) if cnt is not None else 0
    except (TypeError, ValueError):
        state["last_file_count"] = 0
    return state


def load_dof_sync_state(state_path: Path | None) -> dict[str, Any]:
    """Load non-secret DOF sync metadata JSON (never stores API keys)."""

    if state_path is None:
        return _default_sync_state()
    path = Path(state_path)
    try:
        if not path.is_file():
            return _default_sync_state()
        parsed = json.loads(read_text(path))
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return _default_sync_state()
    return _coerce_sync_state(parsed)


def save_dof_sync_state(state_path: Path, state: dict[str, Any]) -> None:
    """Atomically persist ONLY non-secret DOF sync metadata to ``state_path``."""

    sanitized = {k: _coerce_sync_state(state)[k] for k in _STATE_KEYS}
    payload = (json.dumps(sanitized, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write_bytes(Path(state_path), payload)


def is_dof_auto_check_due(
    sync_state: dict[str, Any],
    *,
    now: float | None = None,
    min_interval_secs: float = DOF_AUTO_CHECK_INTERVAL_SECS,
) -> bool:
    """Return True when the daily automatic DOF update check is due."""

    current = time.time() if now is None else float(now)
    if not isinstance(sync_state, dict):
        return True
    try:
        last_checked = float(sync_state.get("last_checked_at") or 0.0)
    except (TypeError, ValueError):
        return True
    if last_checked <= 0.0:
        return True
    return (current - last_checked) >= float(min_interval_secs)


def _parse_remote_datetime(value: str) -> datetime | None:
    text = value.strip()
    m = _REMOTE_DATETIME_RE.match(text)
    if m:
        try:
            year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
            hour = int(m.group(4) or 0)
            minute = int(m.group(5) or 0)
            second = int(m.group(6) or 0)
            return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
        except ValueError:
            return None
    m_compact = _REMOTE_COMPACT_DATE_RE.match(text)
    if m_compact:
        try:
            return datetime(
                int(m_compact.group(1)),
                int(m_compact.group(2)),
                int(m_compact.group(3)),
                tzinfo=timezone.utc,
            )
        except ValueError:
            return None
    return None


def _parse_iso_utc(value: str) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_dof_version_delta(
    remote_version: str,
    *,
    local_version: str = "",
    sync_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute local/remote DOF versions and numeric ``revisions_behind`` if available."""

    remote = (remote_version or "").strip()
    state_dict = sync_state if isinstance(sync_state, dict) else {}
    eff_local = (local_version or "").strip() or str(
        state_dict.get("last_synced_version") or ""
    ).strip()
    revisions_behind: int | None = None
    if remote.isdigit() and eff_local.isdigit():
        revisions_behind = int(remote) - int(eff_local)
    return {
        "local_version": eff_local,
        "remote_version": remote,
        "revisions_behind": revisions_behind,
    }


def evaluate_dof_update_available(
    remote_version: str,
    sync_state: dict[str, Any],
    *,
    local_last_updated: str = "",
    local_version: str = "",
) -> bool:
    """Compare remote DOF version against local revision, sync state, or file mtime."""

    remote = (remote_version or "").strip()
    if not remote:
        return False

    state_dict = sync_state if isinstance(sync_state, dict) else {}
    eff_local = (local_version or "").strip() or str(
        state_dict.get("last_synced_version") or ""
    ).strip()
    if remote.isdigit() and eff_local.isdigit():
        return int(remote) > int(eff_local)
    if eff_local:
        return remote != eff_local

    local_str = (local_last_updated or "").strip()
    if not local_str:
        return True

    remote_dt = _parse_remote_datetime(remote)
    local_dt = _parse_iso_utc(local_str)
    if remote_dt is not None and local_dt is not None:
        return (remote_dt - local_dt).total_seconds() > 60.0
    return False
