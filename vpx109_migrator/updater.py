"""Zero-dependency GitHub Releases auto-updater for ``vpx109-migrator``."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
from typing import Any, Sequence
import urllib.parse
import urllib.request
import zipfile

from .models import __version__, _temp_sibling_path, format_bytes, is_inside

GITHUB_OWNER = "sharkusk"
GITHUB_REPO = "vpx109-migrator"
GITHUB_RELEASES_API = "https://api.github.com/repos/sharkusk/vpx109-migrator/releases?per_page=25"

MANAGED_UPDATE_DIRS: tuple[str, ...] = ("vpx109_migrator", "scripts")
MANAGED_UPDATE_FILES: tuple[str, ...] = (
    "migrate_vpx109.py",
    "migrate_vpx109_ui.py",
    "run_migrator.bat",
    "run_migrator_ui.bat",
    "run_migrator_lan.bat",
    "README.md",
    "LICENSE",
    "tools/pac_convert.py",
    "tools/PAC_CONVERT_LICENSE.txt",
)
PRESERVED_ITEMS_NOTE: tuple[str, ...] = (
    "python/",
    "tools/ffmpeg.exe",
    "tools/7z.exe",
    "migrate_vpx109.ini",
    "migration_state.json",
    "vni.key",
)

_SEMVER_RE = re.compile(
    r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-.]?(alpha|a|beta|b|rc|pre|dev)[.-]?(\d*))?(.*)$",
    re.IGNORECASE,
)
_STAGE_RANKS: dict[str, int] = {
    "dev": 0,
    "alpha": 1,
    "a": 1,
    "beta": 2,
    "b": 2,
    "pre": 3,
    "rc": 4,
}
_PRERELEASE_FALLBACK_RE = re.compile(
    r"(?:^|[-._])(alpha|beta|rc|pre|dev)\d*",
    re.IGNORECASE,
)
_VERSION_LINE_RE = re.compile(
    r'^__version__\s*=\s*["\']([^"\']+)["\']',
    re.MULTILINE,
)
_STALE_FALLBACK_SUFFIXES = {".py", ".js", ".css", ".html"}
_IGNORED_CACHE_NAMES = {"__pycache__"}
_DOWNLOAD_CHUNK_SIZE = 65536

_RESTART_HELPER_SCRIPT = (
    "import os, subprocess, sys, time\n"
    "pid = int(sys.argv[1])\n"
    "cwd = sys.argv[2]\n"
    "cmd = sys.argv[3:]\n"
    "time.sleep(0.6)\n"
    "deadline = time.monotonic() + 5.4\n"
    "while time.monotonic() < deadline and pid > 0:\n"
    "    alive = False\n"
    "    if sys.platform == 'win32':\n"
    "        import ctypes\n"
    "        k32 = ctypes.windll.kernel32\n"
    "        handle = k32.OpenProcess(0x00100000, False, pid)\n"
    "        if handle:\n"
    "            res = k32.WaitForSingleObject(handle, 200)\n"
    "            k32.CloseHandle(handle)\n"
    "            alive = (res == 0x00000102)\n"
    "    else:\n"
    "        try:\n"
    "            os.kill(pid, 0)\n"
    "            alive = True\n"
    "        except ProcessLookupError:\n"
    "            alive = False\n"
    "        except PermissionError:\n"
    "            alive = True\n"
    "        except OSError:\n"
    "            alive = False\n"
    "    if not alive:\n"
    "        break\n"
    "    time.sleep(0.2)\n"
    "kw = {'cwd': cwd, 'close_fds': True}\n"
    "if sys.platform == 'win32':\n"
    "    kw['creationflags'] = (\n"
    "        getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200)\n"
    "        | getattr(subprocess, 'DETACHED_PROCESS', 0x8)\n"
    "    )\n"
    "else:\n"
    "    kw['start_new_session'] = True\n"
    "subprocess.Popen(\n"
    "    cmd,\n"
    "    stdin=subprocess.DEVNULL,\n"
    "    stdout=subprocess.DEVNULL,\n"
    "    stderr=subprocess.DEVNULL,\n"
    "    **kw,\n"
    ")\n"
)


def _strip_version_prefix(version: str) -> str:
    return (version or "").strip().lstrip("vV").strip()


def is_prerelease_version(version: str) -> bool:
    """Return ``True`` when ``version`` contains a pre-release suffix such as ``-rc14``."""

    cleaned = _strip_version_prefix(version)
    if not cleaned:
        return False
    match = _SEMVER_RE.match(cleaned)
    if match:
        stage = match.group(4)
        rest = (match.group(6) or "").strip()
        if stage:
            return True
        if rest.startswith("-"):
            return True
        return False
    return bool(_PRERELEASE_FALLBACK_RE.search(cleaned))


def default_update_stable_only(current_version: str = __version__) -> bool:
    """Return ``True`` so updates default to stable releases (opt-in to RCs)."""

    return True


def default_update_include_prereleases() -> bool:
    """Return ``False`` so Release Candidates / pre-releases require explicit opt-in."""

    return False


def _resolve_prerelease_flags(
    *,
    stable_only: bool | None = None,
    include_prereleases: bool | None = None,
) -> tuple[bool, bool]:
    """Resolve ``(include_prereleases, stable_only)`` defaulting to stable-only."""

    if include_prereleases is not None:
        eff_include = bool(include_prereleases)
    elif stable_only is not None:
        eff_include = not bool(stable_only)
    else:
        eff_include = default_update_include_prereleases()
    return eff_include, (not eff_include)


def parse_semver(version: str) -> tuple[int, int, int, int, int, int, str]:
    """Parse a version tag into a sortable 7-tuple ``(major, minor, patch, is_stable, stage_rank, stage_num, rest)``."""

    cleaned = _strip_version_prefix(version)
    if not cleaned:
        return (0, 0, 0, 0, 0, 0, "")
    match = _SEMVER_RE.match(cleaned)
    if not match:
        return (0, 0, 0, 0, 0, 0, cleaned)

    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    patch = int(match.group(3) or 0)
    stage = (match.group(4) or "").lower()
    stage_num = int(match.group(5)) if match.group(5) else 0
    rest = (match.group(6) or "").strip()

    if stage:
        is_stable_flag = 0
        stage_rank = _STAGE_RANKS[stage]
    else:
        is_stable_flag = 1
        stage_rank = 5

    return (major, minor, patch, is_stable_flag, stage_rank, stage_num, rest)


def is_newer_version(candidate: str, current: str) -> bool:
    """Return ``True`` when ``candidate`` parses cleanly and is strictly newer than ``current``."""

    cand = parse_semver(candidate)
    curr = parse_semver(current)
    if cand[:3] == (0, 0, 0) or curr[:3] == (0, 0, 0):
        return False
    return cand > curr


def detect_app_root() -> Path:
    """Return the application root directory containing ``vpx109_migrator``."""

    return Path(__file__).resolve().parent.parent


def is_git_checkout(app_root: Path | None = None) -> bool:
    """Return ``True`` if ``app_root`` appears to be a git working tree."""

    root = app_root if app_root is not None else detect_app_root()
    return (root / ".git").exists()


def _normalize_sha256(raw: str) -> str:
    text = (raw or "").strip().lower()
    if text.startswith("sha256:"):
        text = text[len("sha256:"):].strip()
    if len(text) == 64 and all(ch in "0123456789abcdef" for ch in text):
        return text
    return ""


def pick_update_asset(release: dict[str, Any]) -> dict[str, Any] | None:
    """Select the scripts-only update zip from a GitHub release, falling back to ``zipball_url``."""

    assets = release.get("assets") or []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        low = name.lower()
        if not low.endswith(".zip"):
            continue
        if "win64" in low or "portable" in low or "ffmpeg" in low:
            continue
        url = str(asset.get("browser_download_url") or asset.get("url") or "").strip()
        if not url:
            continue
        try:
            size = int(asset.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        sha256 = _normalize_sha256(str(asset.get("digest") or ""))
        return {
            "name": name,
            "url": url,
            "size": size,
            "size_human": format_bytes(size) if size > 0 else "",
            "sha256": sha256,
            "is_scripts_bundle": True,
        }

    zipball_url = str(release.get("zipball_url") or "").strip()
    if zipball_url:
        tag = str(release.get("tag_name") or "source").strip() or "source"
        return {
            "name": f"{GITHUB_REPO}-{tag}.zip",
            "url": zipball_url,
            "size": 0,
            "size_human": "",
            "sha256": "",
            "is_scripts_bundle": False,
        }
    return None


def select_latest_release(
    releases: Sequence[dict[str, Any]],
    *,
    current_version: str = __version__,
    stable_only: bool | None = None,
    include_prereleases: bool | None = None,
    app_root: Path | None = None,
) -> dict[str, Any]:
    """Choose the newest eligible release from GitHub Releases API records."""

    eff_include, eff_stable_only = _resolve_prerelease_flags(
        stable_only=stable_only,
        include_prereleases=include_prereleases,
    )
    git_repo = is_git_checkout(app_root)
    checked_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    eligible: list[tuple[tuple[int, int, int, int, int, int, str], dict[str, Any]]] = []
    for rel in releases:
        if not isinstance(rel, dict):
            continue
        if rel.get("draft"):
            continue
        tag_name = str(rel.get("tag_name") or "").strip()
        if not tag_name:
            continue
        semver = parse_semver(tag_name)
        if semver[:3] == (0, 0, 0):
            continue
        rel_is_pre = bool(rel.get("prerelease")) or is_prerelease_version(tag_name)
        if eff_stable_only and rel_is_pre:
            continue
        eligible.append((semver, rel))

    if not eligible:
        return {
            "ok": True,
            "current_version": current_version,
            "include_prereleases": eff_include,
            "stable_only": eff_stable_only,
            "update_available": False,
            "latest_version": "",
            "latest_tag": "",
            "is_prerelease": False,
            "release_name": "",
            "release_url": "",
            "published_at": "",
            "release_notes": "",
            "asset": None,
            "is_git_checkout": git_repo,
            "can_self_update": False,
            "preserved_items": list(PRESERVED_ITEMS_NOTE),
            "checked_at": checked_at,
        }

    eligible.sort(key=lambda item: item[0], reverse=True)
    _, top = eligible[0]

    latest_tag = str(top.get("tag_name") or "").strip()
    latest_version = latest_tag.lstrip("vV")
    is_prerelease = bool(top.get("prerelease")) or is_prerelease_version(latest_tag)
    update_available = is_newer_version(latest_version, current_version)
    asset = pick_update_asset(top)
    can_self_update = bool(update_available and not git_repo and asset is not None)

    return {
        "ok": True,
        "current_version": current_version,
        "include_prereleases": eff_include,
        "stable_only": eff_stable_only,
        "update_available": update_available,
        "latest_version": latest_version,
        "latest_tag": latest_tag,
        "is_prerelease": is_prerelease,
        "release_name": str(top.get("name") or latest_tag),
        "release_url": str(top.get("html_url") or ""),
        "published_at": str(top.get("published_at") or ""),
        "release_notes": str(top.get("body") or ""),
        "asset": asset,
        "is_git_checkout": git_repo,
        "can_self_update": can_self_update,
        "preserved_items": list(PRESERVED_ITEMS_NOTE),
        "checked_at": checked_at,
    }


def check_for_updates(
    *,
    current_version: str = __version__,
    stable_only: bool | None = None,
    include_prereleases: bool | None = None,
    app_root: Path | None = None,
    timeout: float = 12.0,
    api_url: str = GITHUB_RELEASES_API,
) -> dict[str, Any]:
    """Query GitHub Releases and return the update status dictionary."""

    eff_include, eff_stable_only = _resolve_prerelease_flags(
        stable_only=stable_only,
        include_prereleases=include_prereleases,
    )
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"vpx109-migrator/{current_version}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    if isinstance(payload, dict):
        releases: Sequence[dict[str, Any]] = [payload]
    elif isinstance(payload, list):
        releases = payload
    else:
        raise ValueError("Unexpected GitHub Releases API response payload.")

    return select_latest_release(
        releases,
        current_version=current_version,
        stable_only=eff_stable_only,
        include_prereleases=eff_include,
        app_root=app_root,
    )


def read_staged_version(payload_root: Path) -> str:
    """Read ``__version__`` from ``payload_root/vpx109_migrator/models.py``."""

    models_path = Path(payload_root) / "vpx109_migrator" / "models.py"
    if not models_path.is_file():
        raise ValueError(f"Missing models.py in staged payload: {models_path}")
    text = models_path.read_text(encoding="utf-8", errors="replace")
    match = _VERSION_LINE_RE.search(text)
    if not match:
        return ""
    return match.group(1).strip()


def _handle_remove_readonly(func: Any, path: str, exc_info: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        raise


def _rmtree_force(path: Path, *, ignore_errors: bool = False) -> None:
    if not path.exists() and not path.is_symlink():
        return
    try:
        shutil.rmtree(path, onerror=_handle_remove_readonly)
    except OSError:
        if not ignore_errors:
            raise


def _validate_zip_member_path(info: zipfile.ZipInfo, extracted_dir: Path) -> Path:
    raw_name = info.filename
    if not raw_name:
        raise ValueError("Zip archive contains an empty entry path.")
    if raw_name.startswith("/") or raw_name.startswith("\\"):
        raise ValueError(f"Unsafe absolute path in update archive: {raw_name!r}")

    norm = raw_name.replace("\\", "/")
    win_path = PureWindowsPath(norm)
    if win_path.drive or win_path.is_absolute():
        raise ValueError(f"Unsafe drive/absolute path in update archive: {raw_name!r}")

    parts = [part for part in norm.split("/") if part and part != "."]
    if any(part == ".." for part in parts):
        raise ValueError(f"Unsafe path traversal in update archive: {raw_name!r}")

    # Refuse Unix symlinks embedded in zip metadata.
    mode = (info.external_attr >> 16) & 0o170000
    if mode == 0o120000:
        raise ValueError(f"Refusing symlink entry in update archive: {raw_name!r}")

    target = (extracted_dir / Path(*parts)) if parts else extracted_dir
    if not is_inside(target, extracted_dir):
        raise ValueError(f"Archive entry escapes extraction directory: {raw_name!r}")
    return target


def _safe_extract_zip(zip_path: Path, extracted_dir: Path) -> None:
    extracted_dir.mkdir(parents=True, exist_ok=True)
    extracted_resolved = extracted_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        members = zf.infolist()
        targets: list[tuple[zipfile.ZipInfo, Path, bool]] = []
        for info in members:
            target = _validate_zip_member_path(info, extracted_resolved)
            is_dir = info.is_dir() or info.filename.endswith(("/", "\\"))
            targets.append((info, target, is_dir))

        for info, target, is_dir in targets:
            if target == extracted_resolved:
                continue
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_fh, open(target, "wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, length=_DOWNLOAD_CHUNK_SIZE)


def _has_payload_markers(directory: Path) -> bool:
    return (
        (directory / "vpx109_migrator" / "models.py").is_file()
        and (directory / "migrate_vpx109.py").is_file()
    )


def _locate_payload_root(extracted_dir: Path) -> Path:
    if _has_payload_markers(extracted_dir):
        return extracted_dir
    subdirs = [
        child
        for child in extracted_dir.iterdir()
        if child.is_dir() and child.name != "__MACOSX"
    ]
    if len(subdirs) == 1 and _has_payload_markers(subdirs[0]):
        return subdirs[0]
    for child in subdirs:
        if _has_payload_markers(child):
            return child
    raise ValueError(
        "Staged update archive does not contain vpx109_migrator/models.py and migrate_vpx109.py."
    )


def download_and_stage_update(
    asset_url: str,
    *,
    expected_version: str = "",
    expected_sha256: str = "",
    app_root: Path | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Download, verify SHA-256, safely extract, and validate a staged release zip."""

    parsed = urllib.parse.urlparse((asset_url or "").strip())
    if parsed.scheme.lower() not in {"https", "http", "file"}:
        raise ValueError(f"Unsupported update URL scheme: {parsed.scheme!r}")

    root = (app_root if app_root is not None else detect_app_root()).resolve()
    staging_dir = root / "_update_staging"
    _rmtree_force(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    zip_path = staging_dir / "update.zip"
    extracted_dir = staging_dir / "extracted"

    req = urllib.request.Request(
        asset_url,
        headers={
            "Accept": "application/octet-stream, */*",
            "User-Agent": f"vpx109-migrator/{__version__}",
        },
    )

    hasher = hashlib.sha256()
    zip_size = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(zip_path, "wb") as out_fh:
            while True:
                chunk = resp.read(_DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                out_fh.write(chunk)
                hasher.update(chunk)
                zip_size += len(chunk)

        digest = hasher.hexdigest().lower()
        expected_clean = _normalize_sha256(expected_sha256)
        if expected_sha256.strip() and not expected_clean:
            raise ValueError("Invalid expected SHA-256 digest format.")
        if expected_clean and digest != expected_clean:
            raise ValueError("Downloaded update failed SHA-256 verification.")

        _safe_extract_zip(zip_path, extracted_dir)
        payload_root = _locate_payload_root(extracted_dir)
        staged_version = read_staged_version(payload_root)
        if expected_version and _strip_version_prefix(staged_version) != _strip_version_prefix(expected_version):
            raise ValueError(
                f"Staged version {staged_version!r} does not match expected version {expected_version!r}."
            )
    except Exception:
        _rmtree_force(staging_dir, ignore_errors=True)
        raise

    return {
        "ok": True,
        "staging_dir": str(staging_dir),
        "payload_root": str(payload_root),
        "staged_version": staged_version,
        "sha256": digest,
        "zip_size": zip_size,
    }


def _ignore_pycache(directory: str, names: list[str]) -> list[str]:
    ignored: list[str] = []
    for name in names:
        if name in _IGNORED_CACHE_NAMES or name.endswith((".pyc", ".pyo")):
            ignored.append(name)
    return ignored


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_sibling_path(dst, ".upd")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _sync_dir_in_place(src_dir: Path, dst_dir: Path) -> None:
    """Fallback directory sync when Windows holds a rename lock on ``dst_dir``."""

    dst_dir.mkdir(parents=True, exist_ok=True)
    expected_files: set[Path] = set()

    for root_str, dirnames, filenames in os.walk(src_dir):
        dirnames[:] = [d for d in dirnames if d not in _IGNORED_CACHE_NAMES]
        root_p = Path(root_str)
        rel_dir = root_p.relative_to(src_dir)
        target_subdir = dst_dir / rel_dir
        target_subdir.mkdir(parents=True, exist_ok=True)
        for fn in filenames:
            if fn.endswith((".pyc", ".pyo")):
                continue
            src_file = root_p / fn
            rel_file = rel_dir / fn
            expected_files.add(rel_file)
            _atomic_copy_file(src_file, dst_dir / rel_file)

    for root_str, dirnames, filenames in os.walk(dst_dir):
        dirnames[:] = [d for d in dirnames if d not in _IGNORED_CACHE_NAMES]
        root_p = Path(root_str)
        rel_dir = root_p.relative_to(dst_dir)
        for fn in filenames:
            fp = root_p / fn
            if fp.suffix.lower() not in _STALE_FALLBACK_SUFFIXES:
                continue
            rel_file = rel_dir / fn
            if rel_file not in expected_files:
                try:
                    os.chmod(fp, stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
                fp.unlink()


def _replace_managed_dir(src_dir: Path, app_root: Path, dir_name: str) -> None:
    target_dir = app_root / dir_name
    stage_new = app_root / f"{dir_name}._update_new"
    stage_old = app_root / f"{dir_name}._update_old"

    _rmtree_force(stage_new)
    _rmtree_force(stage_old)
    shutil.copytree(src_dir, stage_new, ignore=_ignore_pycache)

    moved_old = False
    try:
        if target_dir.exists():
            try:
                target_dir.rename(stage_old)
                moved_old = True
            except PermissionError:
                _rmtree_force(stage_new, ignore_errors=True)
                _sync_dir_in_place(src_dir, target_dir)
                return

        stage_new.rename(target_dir)
    except Exception:
        if moved_old and not target_dir.exists() and stage_old.exists():
            try:
                stage_old.rename(target_dir)
            except OSError:
                pass
        _rmtree_force(stage_new, ignore_errors=True)
        raise

    if moved_old:
        _rmtree_force(stage_old, ignore_errors=True)


def _rollback_from_backup(
    app_root: Path,
    backup_dir: Path,
    updated_dirs: list[str],
    updated_files: list[str],
) -> None:
    for dir_name in updated_dirs:
        target_dir = app_root / dir_name
        backup_src = backup_dir / dir_name
        _rmtree_force(target_dir, ignore_errors=True)
        if backup_src.is_dir():
            try:
                shutil.copytree(backup_src, target_dir, dirs_exist_ok=True)
            except OSError:
                pass

    for rel_file in updated_files:
        dst_file = app_root / rel_file
        backup_src = backup_dir / rel_file
        if backup_src.is_file():
            try:
                _atomic_copy_file(backup_src, dst_file)
            except OSError:
                pass
        else:
            try:
                if dst_file.exists():
                    dst_file.unlink()
            except OSError:
                pass


_PRESERVED_ROOT_FILENAMES: frozenset[str] = frozenset(
    {
        "migrate_vpx109.ini",
        "migration_state.json",
        "vni.key",
        "dof_sync_state.json",
    }
)


def _discover_managed_update_files(payload: Path) -> list[str]:
    """Return managed files to install from ``payload``, including new root launchers.

    Using payload discovery ensures future updates can introduce new root ``.bat`` /
    ``.py`` / ``.md`` files without requiring a prior version's updater allowlist to
    already know their filenames, while strictly skipping user data and bundled binaries.
    """

    found: dict[str, str] = {}
    for rel in MANAGED_UPDATE_FILES:
        norm = rel.replace("\\", "/")
        found[norm.casefold()] = norm

    try:
        for entry in sorted(payload.iterdir(), key=lambda p: p.name.casefold()):
            if not entry.is_file():
                continue
            name = entry.name
            if name.casefold() in _PRESERVED_ROOT_FILENAMES:
                continue
            if entry.suffix.casefold() in {".bat", ".py", ".md"} or name.casefold() == "license":
                found.setdefault(name.casefold(), name)
    except OSError:
        pass

    tools_dir = payload / "tools"
    if tools_dir.is_dir():
        try:
            for entry in sorted(tools_dir.iterdir(), key=lambda p: p.name.casefold()):
                if not entry.is_file():
                    continue
                if entry.suffix.casefold() in {".py", ".txt"}:
                    rel = f"tools/{entry.name}"
                    found.setdefault(rel.casefold(), rel)
        except OSError:
            pass

    return list(found.values())


def apply_staged_update(
    payload_root: Path,
    app_root: Path,
    *,
    current_version: str = __version__,
    allow_git_checkout: bool = False,
) -> dict[str, Any]:
    """Back up managed files and apply a staged update into ``app_root``."""

    payload = Path(payload_root).resolve()
    root = Path(app_root).resolve()

    if is_git_checkout(root) and not allow_git_checkout:
        raise RuntimeError(
            "In-place ZIP update is disabled inside a git checkout; run 'git pull' instead."
        )

    if not (payload / "vpx109_migrator" / "models.py").is_file():
        raise ValueError("Invalid staged update payload: missing vpx109_migrator/models.py.")

    new_version = read_staged_version(payload)
    target_files = _discover_managed_update_files(payload)

    safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "_", current_version.strip() or "unknown").strip("_") or "unknown"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup_dir = root / "_update_backup" / f"{safe_ver}-{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)

    for dir_name in MANAGED_UPDATE_DIRS:
        existing_dir = root / dir_name
        if existing_dir.is_dir():
            shutil.copytree(
                existing_dir,
                backup_dir / dir_name,
                ignore=_ignore_pycache,
                dirs_exist_ok=True,
            )

    for rel_file in target_files:
        existing_file = root / rel_file
        if existing_file.is_file():
            backup_dst = backup_dir / rel_file
            backup_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(existing_file, backup_dst)

    updated_dirs: list[str] = []
    updated_files: list[str] = []
    attempted_dirs: list[str] = []
    attempted_files: list[str] = []

    try:
        for dir_name in MANAGED_UPDATE_DIRS:
            src_dir = payload / dir_name
            if not src_dir.is_dir():
                continue
            attempted_dirs.append(dir_name)
            _replace_managed_dir(src_dir, root, dir_name)
            updated_dirs.append(dir_name)

        for rel_file in target_files:
            src_file = payload / rel_file
            if not src_file.is_file():
                continue
            attempted_files.append(rel_file)
            _atomic_copy_file(src_file, root / rel_file)
            updated_files.append(rel_file)
    except Exception:
        _rollback_from_backup(root, backup_dir, attempted_dirs, attempted_files)
        raise

    _rmtree_force(root / "_update_staging", ignore_errors=True)

    return {
        "ok": True,
        "old_version": current_version,
        "new_version": new_version,
        "backup_dir": str(backup_dir),
        "updated_dirs": updated_dirs,
        "updated_files": updated_files,
        "preserved_items": list(PRESERVED_ITEMS_NOTE),
    }


def spawn_restart_helper(
    app_root: Path,
    restart_cmd: Sequence[str],
    wait_pid: int,
    *,
    extra_env: dict[str, str] | None = None,
) -> bool:
    """Spawn a detached helper that waits for ``wait_pid`` to exit and restarts the app."""

    cmd_args = [str(part) for part in restart_cmd if str(part)]
    if not cmd_args:
        return False

    root = Path(app_root).resolve()
    helper_cmd = [
        sys.executable,
        "-c",
        _RESTART_HELPER_SCRIPT,
        str(int(wait_pid)),
        str(root),
        *cmd_args,
    ]
    kwargs: dict[str, Any] = {
        "cwd": str(root),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if extra_env:
        env = dict(os.environ)
        for key, val in extra_env.items():
            if key and val is not None:
                env[str(key)] = str(val)
        kwargs["env"] = env
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x8)
        )
    else:
        kwargs["start_new_session"] = True

    try:
        subprocess.Popen(helper_cmd, **kwargs)
    except OSError:
        return False
    return True
