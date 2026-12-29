"""Transfer execution (copy/hardlink/move), size estimation, and incremental migration detection."""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Sequence

from .cfb import empty_compound_file
from .displays import (
    B2S_OVERLAY_SIDECAR_SUFFIX,
    extract_video_frame,
    merge_ini_section,
    patch_directb2s_scoreview_overlay,
    strip_directb2s_scoreview_overlay,
)
from .models import (
    SizeEstimate,
    TablePlan,
    Transfer,
    _atomic_write_bytes,
    _temp_sibling_path,
    format_bytes,
    is_inside,
    path_size,
    read_text,
    source_key,
)
from .pac_bridge import convert_pac_via_subprocess
from .planner import layout_for
from .pup import FULLDMD_PUP_MARKER, _dir_has_real_files

_allow_posix_hardlink_for_tests: bool = False


def execute_transfer(
    transfer: Transfer,
    dry_run: bool,
    *,
    pac_key: str = "",
    _allow_posix_hardlink_for_tests: bool = False,
) -> str:
    if transfer.action == "REMOVE":
        if dry_run:
            return "planned"
        if not transfer.dest.exists():
            return "skipped-missing"
        if (
            transfer.kind == "pac_cleanup"
            and transfer.dest.is_file()
            and transfer.dest.suffix.casefold() == ".pac"
            and any(
                p.is_file() and p.suffix.casefold() in {".pal", ".vni", ".fsq"}
                for p in transfer.dest.parent.iterdir()
            )
        ):
            transfer.dest.unlink()
            return "removed"
        if (
            transfer.kind == "pup_displays_cleanup"
            and transfer.dest.is_file()
            and transfer.dest.name.casefold() == "displays.pup"
        ):
            transfer.dest.unlink()
            return "removed"
        if (
            transfer.kind == "b2s_overlay_meta_cleanup"
            and transfer.dest.is_file()
            and transfer.dest.name.casefold().endswith(B2S_OVERLAY_SIDECAR_SUFFIX)
        ):
            transfer.dest.unlink()
            return "removed"
        if (
            transfer.kind == "nix_cleanup"
            and transfer.dest.is_file()
            and (
                transfer.dest.suffix.casefold() == ".nix"
                or transfer.dest.name.casefold().endswith("_popper.ini")
            )
        ):
            transfer.dest.unlink()
            return "removed"
        if transfer.kind == "pup_fulldmd_bg_cleanup":
            if transfer.dest.is_file() and transfer.dest.parent.name.casefold() == "fulldmd_vpx109":
                transfer.dest.unlink()
                return "removed"
            if transfer.dest.is_dir() and transfer.dest.name.casefold() == "fulldmd_vpx109":
                shutil.rmtree(transfer.dest)
                return "removed"
            return "skipped-not-empty"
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
                with os.scandir(parent) as entries:
                    has_subdirs = any(e.is_dir(follow_symlinks=False) for e in entries)
            except OSError:
                has_subdirs = True
            if not has_subdirs and not _dir_has_real_files(parent):
                shutil.rmtree(parent)
        return "removed"
    if transfer.action == "EXTRACT":
        if dry_run:
            return "planned"
        transfer.dest.parent.mkdir(parents=True, exist_ok=True)
        if transfer.kind == "pac_convert":
            if transfer.source is None or not transfer.source.is_file():
                return "skipped"
            pal_dest = transfer.dest.with_suffix(".pal")
            if transfer.dest.exists() and pal_dest.exists():
                return "skipped-exists"
            if not pac_key:
                raise RuntimeError("No PAC decryption key provided for .pac conversion")
            convert_pac_via_subprocess(
                transfer.source,
                transfer.dest.parent,
                transfer.dest.stem,
                pac_key,
            )
            return "created"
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
        if transfer.kind == "directb2s_strip_overlay":
            stripped = strip_directb2s_scoreview_overlay(transfer.dest, expected_xml=transfer.payload)
            return "updated" if stripped else "skipped"
        if transfer.payload is not None:
            _atomic_write_bytes(transfer.dest, transfer.payload)
            return "updated"
        if transfer.source is not None and transfer.source.is_file():
            _copy_file_atomic(transfer.source, transfer.dest)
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
        return _transfer_tree(
            source,
            dest,
            transfer.action,
            _allow_posix_hardlink_for_tests=_allow_posix_hardlink_for_tests,
        )
    if _allow_posix_hardlink_for_tests:
        return _transfer_file(
            source,
            dest,
            transfer.action,
            _allow_posix_hardlink_for_tests=True,
        )
    return _transfer_file(source, dest, transfer.action)


def _format_win_long_path(raw: str, *, threshold: int = 240) -> str:
    """Convert an absolute Windows drive or UNC path into ``\\\\?\\`` extended-length form when long."""

    if len(raw) < threshold or raw.startswith("\\\\?\\"):
        return raw
    norm = raw.replace("/", "\\")
    if norm.startswith("\\\\"):
        return "\\\\?\\UNC\\" + norm.lstrip("\\")
    if len(norm) >= 2 and norm[1] == ":":
        return "\\\\?\\" + norm
    return raw


def _fs_path(path: Path) -> Path:
    """Return a Windows ``\\\\?\\`` extended-length ``Path`` when approaching ``MAX_PATH``."""

    if sys.platform != "win32":
        return path
    try:
        abs_str = os.path.abspath(str(path))
    except OSError:
        return path
    ext = _format_win_long_path(abs_str)
    return Path(ext) if ext != abs_str else path


def _safe_unlink(path: Path) -> None:
    try:
        _fs_path(path).unlink(missing_ok=True)
    except OSError:
        pass


def _copy_file_atomic(source: Path, dest: Path) -> None:
    """Copy ``source`` -> temp sibling -> ``dest`` with long-path, metadata, and AV-lock resilience."""

    src_p = _fs_path(source)
    dst_p = _fs_path(dest)
    tmp = _temp_sibling_path(dest)
    tmp_p = _fs_path(tmp)
    try:
        shutil.copyfile(src_p, tmp_p)
        try:
            shutil.copystat(src_p, tmp_p)
        except OSError:
            pass  # Preserve content even if destination FS (exFAT/SMB) rejects metadata/ACL copy
        last_perm: PermissionError | None = None
        for delay in (0.0, 0.05, 0.15, 0.3):
            if delay > 0:
                time.sleep(delay)
            try:
                os.replace(tmp_p, dst_p)
                last_perm = None
                break
            except PermissionError as exc:
                last_perm = exc
        if last_perm is not None:
            raise last_perm
    except BaseException:
        _safe_unlink(tmp)
        raise


def _transfer_file(
    source: Path,
    dest: Path,
    action: str,
    *,
    overwrite: bool = False,
    _allow_posix_hardlink_for_tests: bool = False,
) -> str:
    src_p = _fs_path(source)
    dst_p = _fs_path(dest)
    _fs_path(dest.parent).mkdir(parents=True, exist_ok=True)
    should_overwrite = bool(overwrite or action == "UPDATE_LINK")
    if dst_p.exists() and not should_overwrite:
        try:
            same = dst_p.stat().st_size == src_p.stat().st_size
        except OSError:
            same = False
        return "skipped-same-size" if same else "skipped-exists"
    if action == "MOVE":
        shutil.move(str(src_p), str(dst_p))
        return "moved"
    if action in {"LINK", "UPDATE_LINK"}:
        allow_posix = bool(
            _allow_posix_hardlink_for_tests
            or globals().get("_allow_posix_hardlink_for_tests", False)
        )
        if allow_posix or hardlink_execution_issue(source, dest) is None:
            if should_overwrite:
                tmp = _temp_sibling_path(dest)
                tmp_p = _fs_path(tmp)
                try:
                    os.link(src_p, tmp_p)
                    last_perm: PermissionError | None = None
                    for delay in (0.0, 0.05, 0.15, 0.3):
                        if delay > 0:
                            time.sleep(delay)
                        try:
                            os.replace(tmp_p, dst_p)
                            last_perm = None
                            break
                        except PermissionError as exc:
                            last_perm = exc
                    if last_perm is not None:
                        raise last_perm
                    return "hardlinked"
                except OSError:
                    _safe_unlink(tmp)
            else:
                try:
                    os.link(src_p, dst_p)
                    return "hardlinked"
                except OSError:
                    pass  # Cross-volume or unsupported filesystem; fall back to atomic copy.
    _copy_file_atomic(source, dest)
    return "copied"


def _transfer_tree(
    source: Path,
    dest: Path,
    action: str,
    *,
    _allow_posix_hardlink_for_tests: bool = False,
) -> str:
    if action == "MOVE":
        if _fs_path(dest).exists():
            return "skipped-exists"
        _fs_path(dest.parent).mkdir(parents=True, exist_ok=True)
        shutil.move(str(_fs_path(source)), str(_fs_path(dest)))
        return "moved"
    file_action = "LINK" if action == "LINK" else "COPY"
    result = "hardlinked" if file_action == "LINK" else "copied"
    succeeded = 0
    failed_items: list[str] = []

    def _on_walk_err(exc: OSError) -> None:
        rel_err = getattr(exc, "filename", None) or str(source)
        failed_items.append(f"{rel_err}: {exc.strerror or exc}")

    for directory, _dirs, files in os.walk(str(_fs_path(source)), onerror=_on_walk_err):
        dir_p = Path(directory)
        try:
            relative = dir_p.relative_to(_fs_path(source))
        except ValueError:
            try:
                relative = dir_p.relative_to(source)
            except ValueError:
                relative = Path(".")
        target_dir = dest / relative
        try:
            _fs_path(target_dir).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            failed_items.append(f"{relative.as_posix()}: {exc.strerror or exc}")
            continue
        for filename in files:
            src_file = dir_p / filename
            dst_file = target_dir / filename
            try:
                if _allow_posix_hardlink_for_tests:
                    status = _transfer_file(
                        src_file,
                        dst_file,
                        file_action,
                        _allow_posix_hardlink_for_tests=True,
                    )
                else:
                    status = _transfer_file(src_file, dst_file, file_action)
                succeeded += 1
                if status == "copied" and result == "hardlinked":
                    result = "copied"
                elif status.startswith("skipped") and result in {"copied", "hardlinked"}:
                    result = status
            except OSError as exc:
                rel_f = (relative / filename).as_posix() if str(relative) != "." else filename
                failed_items.append(f"{rel_f}: {exc.strerror or exc}")

    if failed_items:
        total = succeeded + len(failed_items)
        preview = "; ".join(failed_items[:3])
        if len(failed_items) > 3:
            preview += f" (+{len(failed_items) - 3} more)"
        raise RuntimeError(
            f"{len(failed_items)} of {total} file(s) failed in {source.name} "
            f"({succeeded} succeeded): {preview}"
        )
    return result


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
        if transfer.kind == "pac_convert" and transfer.source is not None and transfer.source.is_file():
            try:
                return max(transfer.source.stat().st_size * 10, 1024 * 1024)
            except OSError:
                return 8 * 1024 * 1024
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
                and transfer.action not in {"UPDATE", "UPDATE_LINK", "REMOVE"}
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
            elif transfer.action in {"LINK", "UPDATE_LINK"}:
                estimate.link_bytes += size
            elif transfer.action in {"CREATE", "UPDATE", "EXTRACT"}:
                estimate.create_bytes += size
                table_new += size
        plan.size_bytes = table_total
        plan.new_disk_bytes = table_new
    return estimate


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
        if not plan.dest_dir.is_dir():
            continue
        has_any_dest_vpx = False
        if not media_only:
            try:
                has_any_dest_vpx = any(
                    p.is_file() and p.suffix.casefold() == ".vpx"
                    for p in plan.dest_dir.iterdir()
                )
            except OSError:
                has_any_dest_vpx = False
            if not has_any_dest_vpx:
                continue
        if not plan.transfers:
            if has_any_dest_vpx:
                already_migrated.add(plan.stem)
            continue
        missing_dest = sum(
            1
            for tr in plan.transfers
            if tr.action in {"UPDATE", "UPDATE_LINK", "REMOVE"}
            or not tr.dest.exists()
            or (tr.kind == "pac_convert" and not tr.dest.with_suffix(".pal").exists())
        )
        if missing_dest == 0:
            already_migrated.add(plan.stem)
        else:
            partial_new[plan.stem] = missing_dest
    return already_migrated, partial_new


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


def _nearest_existing_dir(path: Path) -> Path | None:
    """Walk up from ``path`` to the closest existing directory for volume/space probes."""

    cur = path
    try:
        cur = path.resolve(strict=False)
    except OSError:
        cur = path
    for cand in (cur, *cur.parents):
        try:
            if cand.exists():
                return cand if cand.is_dir() else cand.parent
        except OSError:
            continue
    return None


def _paths_same_volume(a: Path, b: Path) -> bool | None:
    """Return True/False when volume identity can be compared for ``a`` and ``b``, else None."""

    pa = _nearest_existing_dir(a)
    pb = _nearest_existing_dir(b)
    if pa is None or pb is None:
        return None
    if sys.platform == "win32":
        da = os.path.splitdrive(str(pa))[0].casefold()
        db = os.path.splitdrive(str(pb))[0].casefold()
        if da and db:
            return da == db
    try:
        return pa.stat().st_dev == pb.stat().st_dev
    except OSError:
        return None


def check_dest_disk_space(
    dest: Path,
    size_estimate: SizeEstimate,
    *,
    source_root: Path | None = None,
    margin_bytes: int = 256 * 1024 * 1024,
) -> dict[str, Any]:
    """Compare estimated migration disk usage against free space on the destination volume."""

    probe = _nearest_existing_dir(dest)
    if probe is None:
        return {
            "available": False,
            "probe_path": str(dest),
            "total_bytes": 0,
            "free_bytes": 0,
            "required_bytes": int(size_estimate.estimated_new_same_drive),
            "same_drive": None,
            "shortfall_bytes": 0,
            "insufficient": False,
            "low_headroom": False,
            "free_fmt": "",
            "required_fmt": format_bytes(size_estimate.estimated_new_same_drive),
            "shortfall_fmt": "0 B",
            "warning": "",
        }
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return {
            "available": False,
            "probe_path": str(probe),
            "total_bytes": 0,
            "free_bytes": 0,
            "required_bytes": int(size_estimate.estimated_new_same_drive),
            "same_drive": None,
            "shortfall_bytes": 0,
            "insufficient": False,
            "low_headroom": False,
            "free_fmt": "",
            "required_fmt": format_bytes(size_estimate.estimated_new_same_drive),
            "shortfall_fmt": "0 B",
            "warning": "",
        }

    same_drive = _paths_same_volume(source_root, probe) if source_root is not None else None
    if size_estimate.mode_label == "copy" or same_drive is True:
        required = int(size_estimate.estimated_new_same_drive)
    else:
        required = int(size_estimate.estimated_new_cross_drive)

    free_b = int(usage.free)
    total_b = int(usage.total)
    shortfall = max(0, required - free_b)
    insufficient = required > free_b
    low_headroom = (not insufficient) and required > 0 and (free_b - required) < margin_bytes
    drive_label = os.path.splitdrive(str(probe))[0] or str(probe)
    warning = ""
    if insufficient:
        warning = (
            f"Not enough free disk space on destination ({drive_label}): "
            f"need {format_bytes(required)}, only {format_bytes(free_b)} free "
            f"(short by {format_bytes(shortfall)})."
        )
    elif low_headroom:
        warning = (
            f"Low free disk space on destination ({drive_label}): "
            f"{format_bytes(free_b)} free vs {format_bytes(required)} needed "
            f"({format_bytes(free_b - required)} remaining after migration)."
        )
    return {
        "available": True,
        "probe_path": str(probe),
        "drive_label": drive_label,
        "total_bytes": total_b,
        "free_bytes": free_b,
        "required_bytes": required,
        "same_drive": same_drive,
        "shortfall_bytes": shortfall,
        "insufficient": insufficient,
        "low_headroom": low_headroom,
        "free_fmt": format_bytes(free_b),
        "required_fmt": format_bytes(required),
        "shortfall_fmt": format_bytes(shortfall),
        "warning": warning,
    }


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
