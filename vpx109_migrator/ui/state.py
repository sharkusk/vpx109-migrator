"""Web UI application state machine: scan, migrate, Popper 10.9 import, and retirement workflows."""

from __future__ import annotations

import argparse
import concurrent.futures
import inspect
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
from pathlib import Path
from typing import Any, Sequence

import vpx109_migrator as core
from .. import installer as _installer
from .. import manage109 as _manage109
from .. import media_sync as _media_sync
from .. import vps as _vps
from .helpers import (
    _build_checklist,
    _default_options,
    _describe_paths,
    _merge_options,
    _serialize_plan,
)

class MigratorAppState:
    """Thread-safe controller holding cabinet paths, scan plans, and background jobs."""

    def __init__(
        self,
        config_path: Path | None = None,
        scan_root: Path | None = None,
        no_config: bool = False,
        *,
        lan_mode: bool = False,
        access_pin: str | None = None,
        require_pin_always: bool = False,
    ) -> None:
        self.lock = threading.RLock()
        self.csrf_token = secrets.token_urlsafe(24)
        self.lan_mode = bool(lan_mode)
        self.access_pin = (
            access_pin.strip()
            if (access_pin and access_pin.strip())
            else (f"{secrets.randbelow(1_000_000):06d}" if self.lan_mode else "")
        )
        inherited_cookie = os.environ.pop("VPX109_RESTART_SESSION_COOKIE", "").strip()
        self.session_cookie_value = (
            inherited_cookie
            if (self.lan_mode and len(inherited_cookie) >= 24)
            else secrets.token_urlsafe(32)
        )
        self.require_pin_always = bool(require_pin_always)
        self.lan_urls: list[str] = []
        self.has_browse = True
        self.config_path = str(config_path or Path(core.DEFAULT_CONFIG_NAME))
        self.scan_root = str(scan_root) if scan_root else ""
        self.paths: dict[str, str] = {k: "" for k, _lbl, _kind in core.PATH_CONFIG_KEYS}
        self.paths["dest_tables"] = ""
        self.paths["report"] = ""
        self.paths["downloads_dir"] = ""
        self.paths["import_archive_dir"] = ""
        self.paths["central_rom_dir"] = ""
        self.paths["vpx109_exe"] = ""
        self.paths["dof_config_dir"] = ""
        self.config_loaded: bool = False
        self._last_suggested_dest: str = ""
        self.provenance: dict[str, str] = {}
        self.options: dict[str, Any] = _default_options()
        self.exclude: set[str] = set()
        self.exclude_entries: list[str] = []
        self.rom_overrides: dict[str, str] = {}
        self.pup_overrides: dict[str, str] = {}
        self.pac_key: str = ""  # In-memory only; never persisted to migration_state.json or reports
        self._dof_api_key: str = ""  # In-memory only; persisted to INI only when save_dof_api_key=True
        self._dof_api_key_source: str = ""
        self._dof_key_verified: bool = False
        self._dof_key_error: str = ""
        self._dof_api_url: str = core.DOF_CONFIGTOOL_API_URL
        self._dof_version_url: str | None = None
        self._dof_sync_state_path_override: Path | None = None
        self._vpxmedia_api_key: str = ""  # In-memory only; persisted to INI only when save_vpxmedia_api_key=True
        self._vpxmedia_api_key_source: str = ""
        self._vpxmedia_user: str = ""
        self._vpxmedia_key_error: str = ""
        self._vpxmedia_standard_types: list[str] = list(core.VPXMEDIA_DEFAULT_TYPES)
        self._vpxmedia_subtags: list[dict[str, Any]] = []
        self._vpxmedia_base_url: str = core.VPXMEDIA_BASE_URL

        self.last_plans: list[core.TablePlan] = []
        self.last_cabinet: core.Cabinet | None = None
        self.last_popper_db: Path | None = None
        self.last_popper_status: core.PopperTransitionSnapshot = core.PopperTransitionSnapshot()
        self.last_verify_state: dict[str, dict[str, str]] = {}
        self.last_local_activity: dict[str, tuple[int, str]] = {}
        self.last_retired_batches: list[dict[str, Any]] = []
        self.last_size_estimate: core.SizeEstimate | None = None
        self.last_dest: Path | None = None
        self.last_dmd_global: str | None = None
        self.last_screenres: str | None = None
        self.last_dof_check: core.DofCheckResult | None = None
        self.last_vpx109_ini_check: core.Vpx109IniCheckResult | None = None
        self.last_dmd_monitor: core.DisplayMonitor | None = None
        self.last_vpx109_display_ids: dict[tuple[int, int], str] = {}
        self.last_media_only: bool = False
        self.last_downgraded: bool = False
        self.last_skipped_ignore: int = 0
        self.last_orphans: list[str] = []
        self.last_report_paths: dict[str, str] = {}
        self.allowed_open_paths: set[str] = set()
        self.size_cache: dict[tuple[str, int], int] = {}
        self.migrated_stems: set[str] = set()
        self.partial_new_counts: dict[str, int] = {}
        self.executed_stems: set[str] = set()
        self.archived_report_paths: set[str] = set()
        self.manage109_ctx: core.Manage109Context | None = None
        self.manage109_tables: list[core.Table109Status] = []
        self._preview_cache: dict[tuple[str, int, int, str], tuple[bytes, str]] = {}
        self.vps_catalog: core.VpsCatalog | None = None
        self.vps_exclude_vpu_patch: bool = False
        self.vps_exclude_vr_only: bool = False
        self.install_session: dict[str, Any] | None = None
        self.last_media_sync_plan: _media_sync.MediaSyncPlan | None = None
        self._last_media_sync_key: tuple[Any, ...] | None = None
        self.app_root: Path = core.detect_app_root()
        self.restart_cmd: list[str] = []
        self._update_cache: dict[str, Any] | None = None
        self._update_cache_ts: float = 0.0
        self._update_api_url: str = core.GITHUB_RELEASES_API

        self.cancel_event = threading.Event()
        self._job_counter = 0
        self.job: dict[str, Any] = {
            "id": 0,
            "kind": "idle",
            "status": "idle",
            "current": 0,
            "total": 0,
            "current_item": "",
            "message": "Ready. Review cabinet paths and click Scan Cabinet.",
            "error": "",
            "result": None,
        }

        cfg = Path(self.config_path)
        if not no_config and cfg.is_file():
            self.load_config(cfg)
            self.config_loaded = True
            if not (self.paths.get("downloads_dir") or "").strip():
                try:
                    dl_def = _installer.default_downloads_dir()
                    if dl_def.is_dir():
                        self.paths["downloads_dir"] = str(dl_def)
                except OSError:
                    pass
        else:
            self.discover(scan_root=scan_root)

    def _build_args(
        self,
        paths: dict[str, str],
        options: dict[str, Any],
        *,
        media_only: bool = False,
        execute: bool = False,
    ) -> argparse.Namespace:
        parser = core.build_parser()
        args = parser.parse_args(["--no-config"])
        for key, _lbl, _kind in core.PATH_CONFIG_KEYS:
            val = (paths.get(key) or "").strip()
            setattr(args, key, val or None)
        dest_val = (paths.get("dest_tables") or "").strip() or core.DEFAULT_DEST_TABLES
        args.dest_tables = dest_val
        rep_val = (paths.get("report") or "").strip()
        args.report = rep_val or None
        args.scan_root = self.scan_root or None

        mode = str(options.get("mode", "copy")).strip().casefold()
        args.move = mode == "move"
        args.hardlink = mode == "hardlink"
        args.recursive = bool(options.get("recursive", False))
        args.include_tests = bool(options.get("include_tests", False))
        args.no_media = not bool(options.get("copy_media", True))
        args.hardlink_media = bool(options.get("hardlink_media", False))
        args.media_only = bool(media_only)
        args.update_media = bool(options.get("update_media", False))
        if args.media_only:
            args.no_media = False
        args.skip_menu_media = bool(options.get("skip_menu_media", False))
        args.empty_vpreg = bool(options.get("empty_vpreg", False))
        args.no_split_parents = not bool(options.get("split_parents", True))
        args.parked_b2s = str(options.get("parked_b2s", "auto")).strip() or "auto"
        args.profile = core.normalize_cabinet_profile(str(options.get("cabinet_profile") or "3-screen"))
        fulldmd_mode = core.normalize_fulldmd_mode(
            str(options.get("fulldmd_mode") or ""),
            generate_nix=bool(options.get("generate_nix", False)),
        )
        args.fulldmd_mode = fulldmd_mode
        args.generate_nix = fulldmd_mode == "nix"
        args.pup_off_fallback = bool(options.get("pup_off_fallback", args.profile != "desktop")) and args.profile != "desktop"
        args.default_dmd_bg = str(options.get("default_dmd_bg") or "").strip() or None
        args.default_nodmd_bg = str(options.get("default_nodmd_bg") or "").strip() or None
        args.default_dmd_rect = str(options.get("default_dmd_rect") or "").strip() or None
        args.nixie_layout_folder = str(options.get("nixie_layout_folder") or "").strip() or None
        args.migrate_dmd_positions = bool(options.get("migrate_dmd_positions", True))
        args.force_dmd_ini = bool(options.get("force_dmd_ini", False))
        args.dmd_origin = str(options.get("dmd_origin", "") or "").strip() or None
        args.pac_key = self.pac_key or None
        args.save_vni_key = bool(options.get("save_vni_key", False))
        args.no_html = not bool(options.get("html_report", True))
        args.title_sort_style = str(options.get("title_sort_style") or "preserve").strip().lower()
        args.library_sort_tables = bool(options.get("library_sort_tables", False))
        args.execute = bool(execute)
        args.dry_run = not execute

        args._config_overrides = core.ConfigOverrides(
            exclude=set(self.exclude),
            exclude_entries=list(self.exclude_entries),
            rom_overrides=dict(self.rom_overrides),
            pup_overrides=dict(self.pup_overrides),
        )
        args._layout = None
        return args

    def discover(
        self, scan_root: Path | None = None, explicit_popper_db: Path | None = None
    ) -> dict[str, Any]:
        discovered = core.discover_cabinet(
            scan_root=scan_root, explicit_popper_db=explicit_popper_db
        )
        with self.lock:
            self.scan_root = str(scan_root) if scan_root is not None else ""
            for key, _lbl, _kind in core.PATH_CONFIG_KEYS:
                item = discovered.get(key)
                if item is not None and item.path is not None:
                    self.paths[key] = str(item.path)
                    self.provenance[key] = item.source
                else:
                    self.paths[key] = ""
                    self.provenance[key] = "not found"
            suggested_dest = core.suggest_dest_tables(discovered, scan_root=scan_root)
            current_dest = (self.paths.get("dest_tables") or "").strip()
            if current_dest in {"", core.DEFAULT_DEST_TABLES, self._last_suggested_dest}:
                self.paths["dest_tables"] = suggested_dest
            self._last_suggested_dest = suggested_dest
            dest_raw = (self.paths.get("dest_tables") or "").strip()
            dest_path = Path(dest_raw) if dest_raw else None
            restored_options = False
            if dest_path is not None and (
                dest_path.is_dir() or core.migration_state_path(dest_path).is_file()
            ):
                saved_opts = core.load_last_scan_options(dest_path)
                if saved_opts:
                    saved_opts.pop("force_dmd_ini", None)
                    self.options = _merge_options(self.options, saved_opts)
                    self.options["force_dmd_ini"] = False
                    restored_options = True
            if not (self.paths.get("downloads_dir") or "").strip():
                try:
                    dl_def = _installer.default_downloads_dir()
                    if dl_def.is_dir():
                        self.paths["downloads_dir"] = str(dl_def)
                except OSError:
                    pass
            if "import_archive_dir" not in self.paths:
                self.paths["import_archive_dir"] = ""
            if "central_rom_dir" not in self.paths:
                self.paths["central_rom_dir"] = ""
            if "vpx109_exe" not in self.paths:
                self.paths["vpx109_exe"] = ""
            if "dof_config_dir" not in self.paths:
                self.paths["dof_config_dir"] = ""
            vpm_raw = (self.paths.get("source_vpinmame") or "").strip()
            dmd_ini_p = (Path(vpm_raw) / "DmdDevice.ini") if vpm_raw else None
            extra_dirs = tuple(
                p for p in (Path(vpm_raw) if vpm_raw else None, dest_path.parent if dest_path else None) if p is not None
            )
            resolved_pk, resolved_pk_src = core.resolve_pac_key(
                self.pac_key or None,
                dmd_ini=dmd_ini_p if (dmd_ini_p and dmd_ini_p.is_file()) else None,
                extra_search_dirs=extra_dirs,
            )
            resolved_exe, resolved_exe_src = self._resolved_vpx109_exe(dest_path)
            eff_dof_key, eff_dof_src = self._effective_dof_api_key()
            eff_vxm_key, eff_vxm_src = self._effective_vpxmedia_api_key()
            return {
                "paths": dict(self.paths),
                "path_meta": _describe_paths(self.paths, self.provenance),
                "scan_root": self.scan_root,
                "options": dict(self.options),
                "restored_options": restored_options,
                "resume_hint": self._resume_hint(),
                "has_pac_key": bool(resolved_pk),
                "pac_key_source": resolved_pk_src,
                "has_dof_api_key": bool(eff_dof_key),
                "dof_api_key_source": eff_dof_src,
                "has_vpxmedia_api_key": bool(eff_vxm_key),
                "vpxmedia_api_key_source": eff_vxm_src,
                "vpxmedia_user": self._vpxmedia_user,
                "vpxmedia_key_error": self._vpxmedia_key_error,
                "vpx109_exe": str(resolved_exe) if resolved_exe else "",
                "vpx109_exe_source": resolved_exe_src,
                "media_hardlink_issue": self._media_hardlink_issue(),
            }

    def load_config(self, cfg_path: Path) -> dict[str, Any]:
        loaded = core.load_config_ini(cfg_path)
        with self.lock:
            self.config_path = str(cfg_path)
            for key, _lbl, _kind in core.PATH_CONFIG_KEYS:
                val = loaded.paths.get(key, "")
                self.paths[key] = val
                self.provenance[key] = "config file" if val else "not set"
            if loaded.paths.get("dest_tables"):
                self.paths["dest_tables"] = loaded.paths["dest_tables"]
            self.paths["report"] = loaded.paths.get("report", "")
            self.paths["downloads_dir"] = loaded.paths.get("downloads_dir", "")
            self.paths["import_archive_dir"] = loaded.paths.get("import_archive_dir", "")
            self.paths["central_rom_dir"] = loaded.paths.get("central_rom_dir", "")
            self.paths["vpx109_exe"] = loaded.paths.get("vpx109_exe", "")
            self.paths["dof_config_dir"] = loaded.paths.get("dof_config_dir", "")
            self.options = _merge_options(_default_options(), loaded.options)
            self.options.pop("dof_api_key", None)
            self.options.pop("vpxmedia_api_key", None)
            # Never auto-enable destructive display overwrite when loading saved INI in Web UI
            self.options["force_dmd_ini"] = False
            cfg_pk = str(loaded.options.get("pac_key") or "").strip()
            if cfg_pk:
                try:
                    self.pac_key = core.validate_pac_key(cfg_pk)
                except ValueError:
                    pass
            cfg_dof_key = str(loaded.options.get("dof_api_key") or "").strip()
            if cfg_dof_key:
                try:
                    self._dof_api_key = core.validate_dof_api_key(cfg_dof_key)
                    self._dof_api_key_source = "config"
                    self._dof_key_error = ""
                    self._dof_key_verified = False
                except ValueError as exc:
                    self._dof_api_key = ""
                    self._dof_api_key_source = ""
                    self._dof_key_verified = False
                    self._dof_key_error = f"Saved dof_api_key in {cfg_path.name} is invalid: {exc}"
            elif self._dof_api_key_source == "config":
                self._dof_api_key = ""
                self._dof_api_key_source = ""
                self._dof_key_verified = False
                self._dof_key_error = ""
            cfg_vxm_key = str(loaded.options.get("vpxmedia_api_key") or "").strip()
            if cfg_vxm_key:
                try:
                    self._vpxmedia_api_key = core.validate_vpxmedia_api_key(cfg_vxm_key)
                    self._vpxmedia_api_key_source = "config"
                    self._vpxmedia_key_error = ""
                except ValueError as exc:
                    self._vpxmedia_api_key = ""
                    self._vpxmedia_api_key_source = ""
                    self._vpxmedia_user = ""
                    self._vpxmedia_key_error = (
                        f"Saved vpxmedia_api_key in {cfg_path.name} is invalid: {exc}"
                    )
            elif self._vpxmedia_api_key_source == "config":
                self._vpxmedia_api_key = ""
                self._vpxmedia_api_key_source = ""
                self._vpxmedia_user = ""
                self._vpxmedia_key_error = ""
            self.exclude = set(loaded.exclude)
            self.exclude_entries = list(loaded.exclude_entries)
            self.rom_overrides = dict(loaded.rom_overrides)
            self.pup_overrides = dict(loaded.pup_overrides)
            self.config_loaded = True
        return self.get_state_payload(include_tables=False)

    def save_config(
        self,
        cfg_path: Path,
        paths: dict[str, str],
        options: dict[str, Any],
    ) -> dict[str, Any]:
        with self.lock:
            self.config_path = str(cfg_path)
            for key, _lbl, _kind in core.PATH_CONFIG_KEYS:
                val = (paths.get(key) or "").strip()
                self.paths[key] = val
                if val:
                    self.provenance[key] = self.provenance.get(key, "manual")
            self.paths["dest_tables"] = (paths.get("dest_tables") or "").strip() or core.DEFAULT_DEST_TABLES
            self.paths["report"] = (paths.get("report") or "").strip()
            if "downloads_dir" in paths:
                self.paths["downloads_dir"] = (paths.get("downloads_dir") or "").strip()
            if "import_archive_dir" in paths:
                self.paths["import_archive_dir"] = (paths.get("import_archive_dir") or "").strip()
            if "central_rom_dir" in paths:
                self.paths["central_rom_dir"] = (paths.get("central_rom_dir") or "").strip()
            if "vpx109_exe" in paths:
                self.paths["vpx109_exe"] = (paths.get("vpx109_exe") or "").strip()
            if "dof_config_dir" in paths:
                self.paths["dof_config_dir"] = (paths.get("dof_config_dir") or "").strip()
            self.options = _merge_options(self.options, options)
            self.options.pop("dof_api_key", None)
            self.options.pop("vpxmedia_api_key", None)
            save_dof_key = bool(self.options.get("save_dof_api_key", False))
            if save_dof_key and self._dof_api_key:
                self._dof_api_key_source = "config"
            elif not save_dof_key and self._dof_api_key_source == "config":
                self._dof_api_key_source = "session" if self._dof_api_key else ""
            save_vxm_key = bool(self.options.get("save_vpxmedia_api_key", False))
            if save_vxm_key and self._vpxmedia_api_key:
                self._vpxmedia_api_key_source = "config"
            elif not save_vxm_key and self._vpxmedia_api_key_source == "config":
                self._vpxmedia_api_key_source = "session" if self._vpxmedia_api_key else ""

            discovered: dict[str, core.DiscoveredPath] = {}
            for key, _lbl, kind in core.PATH_CONFIG_KEYS:
                raw = self.paths.get(key, "")
                p = Path(raw) if raw else None
                exists = False
                if p is not None:
                    try:
                        exists = p.is_file() if kind == "file" else p.is_dir()
                    except OSError:
                        exists = False
                discovered[key] = core.DiscoveredPath(
                    p if raw else None,
                    self.provenance.get(key, "web ui"),
                    core._summarize_path(key, p) if exists else "",
                )
            content = core.render_config_ini(
                discovered,
                dest_tables=self.paths["dest_tables"],
                mode=str(self.options.get("mode", "copy")),
                recursive=bool(self.options.get("recursive", False)),
                include_tests=bool(self.options.get("include_tests", False)),
                copy_media=bool(self.options.get("copy_media", True)),
                hardlink_media=bool(self.options.get("hardlink_media", False)),
                skip_menu_media=bool(self.options.get("skip_menu_media", False)),
                empty_vpreg=bool(self.options.get("empty_vpreg", False)),
                split_parents=bool(self.options.get("split_parents", True)),
                parked_b2s=str(self.options.get("parked_b2s", "auto")),
                migrate_dmd_positions=bool(self.options.get("migrate_dmd_positions", True)),
                force_dmd_ini=False,
                generate_nix=bool(self.options.get("generate_nix", False)),
                dmd_origin=str(self.options.get("dmd_origin", "") or ""),
                html_report=bool(self.options.get("html_report", True)),
                fulldmd_mode=str(self.options.get("fulldmd_mode", "pup-video")),
                cabinet_profile=str(self.options.get("cabinet_profile", "3-screen")),
                pup_off_fallback=bool(self.options.get("pup_off_fallback", True)),
                default_dmd_bg=str(self.options.get("default_dmd_bg", "") or ""),
                default_nodmd_bg=str(self.options.get("default_nodmd_bg", "") or ""),
                default_dmd_rect=str(self.options.get("default_dmd_rect", "") or ""),
                nixie_layout_folder=str(self.options.get("nixie_layout_folder", "") or ""),
                report=self.paths["report"],
                downloads_dir=self.paths.get("downloads_dir", ""),
                import_archive_dir=self.paths.get("import_archive_dir", ""),
                central_rom_dir=self.paths.get("central_rom_dir", ""),
                vpx109_exe=self.paths.get("vpx109_exe", ""),
                dof_config_dir=self.paths.get("dof_config_dir", ""),
                title_sort_style=str(self.options.get("title_sort_style", "preserve") or "preserve"),
                library_sort_tables=bool(self.options.get("library_sort_tables", False)),
                vps_sync_fields=self.options.get("vps_sync_fields"),
                vps_fill_blank_only=bool(self.options.get("vps_fill_blank_only", False)),
                save_vni_key=bool(self.options.get("save_vni_key", False)),
                remove_pac=bool(self.options.get("remove_pac", True)),
                imported_files_action=str(self.options.get("imported_files_action", "keep") or "keep"),
                update_include_prereleases=bool(
                    self.options.get("update_include_prereleases", False)
                ),
                check_updates_on_startup=bool(self.options.get("check_updates_on_startup", True)),
                dof_sync_secondary=bool(self.options.get("dof_sync_secondary", True)),
                check_dof_updates_on_startup=bool(
                    self.options.get("check_dof_updates_on_startup", True)
                ),
                save_dof_api_key=save_dof_key,
                dof_api_key=(self._dof_api_key if save_dof_key else ""),
                save_vpxmedia_api_key=save_vxm_key,
                vpxmedia_api_key=(self._vpxmedia_api_key if save_vxm_key else ""),
                vpxmedia_mirror_popper=bool(self.options.get("vpxmedia_mirror_popper", True)),
                vpxmedia_convert_for_popper=bool(
                    self.options.get("vpxmedia_convert_for_popper", True)
                ),
                exclude=self.exclude_entries or sorted(self.exclude),
                rom_overrides=self.rom_overrides,
                pup_overrides=self.pup_overrides,
            )

            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            core._atomic_write_bytes(cfg_path, content.encode("utf-8"))
            self.config_loaded = True
            return {
                "saved": str(cfg_path.resolve()),
                "state": self.get_state_payload(include_tables=False),
            }

    def _hardlink_issue(self) -> str | None:
        src_key = "source_popper_media" if self.last_media_only else "source_tables"
        src_raw = (self.paths.get(src_key) or "").strip()
        dst_raw = str(self.last_dest) if self.last_dest else (self.paths.get("dest_tables") or "").strip()
        if not src_raw or not dst_raw:
            return None if sys.platform == "win32" else core.hardlink_execution_issue(Path("."), Path("."))
        return core.hardlink_execution_issue(Path(src_raw), Path(dst_raw))

    def _media_hardlink_issue(self) -> str | None:
        pop_raw = (self.paths.get("source_popper_media") or "").strip()
        dst_raw = str(self.last_dest) if self.last_dest else (self.paths.get("dest_tables") or "").strip()
        if not pop_raw or not dst_raw:
            return None if sys.platform == "win32" else core.hardlink_execution_issue(Path("."), Path("."))
        return core.hardlink_execution_issue(Path(pop_raw), Path(dst_raw))

    def _retire_staging_root(self) -> Path | None:
        if self.last_cabinet is not None:
            return core.default_retire_staging_root(self.last_cabinet.vpx_root)
        raw_vpx = (self.paths.get("source_vpx") or "").strip()
        if raw_vpx:
            return core.default_retire_staging_root(Path(raw_vpx))
        return None

    def _resolved_popper_db(self) -> Path | None:
        if self.last_popper_db is not None and self.last_popper_db.is_file():
            return self.last_popper_db
        for key in ("popper_db", "source_popper_db"):
            raw = (self.paths.get(key) or "").strip()
            if raw and Path(raw).is_file():
                return Path(raw)
        return None

    def _resolved_popper_media(self) -> Path | None:
        with self.lock:
            if (
                self.manage109_ctx is not None
                and self.manage109_ctx.popper_media_path is not None
                and self.manage109_ctx.popper_media_path.is_dir()
            ):
                return self.manage109_ctx.popper_media_path
            for key in ("popper_media", "source_popper_media"):
                raw = (self.paths.get(key) or "").strip()
                if raw and Path(raw).is_dir():
                    return Path(raw)
        return None

    def _resolve_downloads_dir(self) -> Path:
        with self.lock:
            if self.install_session is not None and self.install_session.get("downloads_dir"):
                return Path(self.install_session["downloads_dir"])
            raw = (self.paths.get("downloads_dir") or "").strip()
            if raw:
                return Path(raw)
        return _installer.default_downloads_dir()

    def _resolve_central_rom_dir(self) -> Path | None:
        with self.lock:
            central_raw = (self.paths.get("central_rom_dir") or "").strip()
            if central_raw:
                return Path(central_raw)
            raw = (self.paths.get("source_roms") or "").strip()
            if raw:
                return Path(raw)
            vpm_raw = (self.paths.get("source_vpinmame") or "").strip()
            if vpm_raw:
                cand = Path(vpm_raw) / "roms"
                if cand.is_dir():
                    return cand
        return None

    def _resolve_active_dest_tables(self, dest_override: str | Path | None = None) -> Path:
        if dest_override is not None and str(dest_override).strip():
            return Path(str(dest_override).strip())
        with self.lock:
            if self.manage109_ctx is not None:
                return Path(self.manage109_ctx.dest_tables)
            raw = (self.paths.get("dest_tables") or "").strip()
        if raw:
            return Path(raw)
        return Path(core.DEFAULT_DEST_TABLES)

    def _get_vps_catalog(self, dest_tables: str | Path | None = None) -> core.VpsCatalog | None:
        dest = self._resolve_active_dest_tables(dest_tables)
        cache_dir = core.default_vps_cache_dir(dest)
        db_file = cache_dir / "vpsdb.json"
        with self.lock:
            if (
                self.vps_catalog is not None
                and self.vps_catalog.cache_path is not None
                and self.vps_catalog.cache_path == db_file
            ):
                return self.vps_catalog
            if (
                self.vps_catalog is None
                and self.manage109_ctx is not None
                and self.manage109_ctx.vps_catalog is not None
                and Path(self.manage109_ctx.dest_tables) == dest
            ):
                self.vps_catalog = self.manage109_ctx.vps_catalog
                return self.vps_catalog
        if not db_file.is_file():
            return None
        try:
            cat = core.VpsCatalog.from_cache(cache_dir)
        except (OSError, ValueError, TypeError):
            return None
        with self.lock:
            self.vps_catalog = cat
        return cat

    def stop(self) -> None:
        """Stop background workers, active download watchers, and clean up temp staging dirs."""
        self.cancel_event.set()
        self.install_session_stop()

    def _refresh_transition_meta(self) -> None:
        dest = self.last_dest or (
            Path(self.paths["dest_tables"]) if self.paths.get("dest_tables") else None
        )
        db = self._resolved_popper_db()
        self.last_popper_status = core.load_popper_109_status(db, dest)
        self.last_verify_state = core.load_migration_state(dest)
        loc: dict[str, tuple[int, str]] = {}
        for p in self.last_plans:
            if p.stem in self.migrated_stems or self.partial_new_counts.get(p.stem, 0) > 0:
                loc[p.stem.casefold()] = core.detect_local_109_activity(p.dest_dir, p.stem)
        self.last_local_activity = loc
        self.last_retired_batches = core.list_retired_batches(self._retire_staging_root())

    def _transition_payload(self) -> dict[str, Any]:
        snap = self.last_popper_status
        db = self._resolved_popper_db()
        in_109 = 0
        verified = 0
        needs_fix = 0
        played_109 = 0
        for p in self.last_plans:
            base_cf = p.vpx.name.casefold()
            stem_cf = p.stem.casefold()
            g109 = snap.games_109.get(base_cf) or snap.games_109.get(stem_cf)
            if g109 is not None:
                in_109 += 1
                if g109.played_in_109:
                    played_109 += 1
            st = (self.last_verify_state.get(stem_cf) or {}).get("status", "")
            if st == "verified":
                verified += 1
            elif st == "needs_fix":
                needs_fix += 1
        staging = self._retire_staging_root()
        return {
            "has_popper_db": bool(db is not None and db.is_file()),
            "popper_db": str(db) if db else "",
            "emu109_id": snap.emu109_id,
            "emu109_name": snap.emu109_name or core.DEFAULT_POPPER_109_EMU_NAME,
            "in_popper_109_count": in_109,
            "verified_count": verified,
            "needs_fix_count": needs_fix,
            "played_109_count": played_109,
            "staging_root": str(staging) if staging else "",
            "retired_batches": list(self.last_retired_batches),
            "retired_count": sum(len(b.get("tables") or []) for b in self.last_retired_batches),
        }

    def _serialize_all_tables(self, mode_label: str) -> list[dict[str, Any]]:
        return [
            _serialize_plan(
                p,
                mode_label,
                migrated=(p.stem in self.migrated_stems),
                partial_new=self.partial_new_counts.get(p.stem, 0),
                popper_status=self.last_popper_status,
                verify_entry=self.last_verify_state.get(p.stem.casefold()),
                local_activity=self.last_local_activity.get(p.stem.casefold(), (0, "")),
            )
            for p in self.last_plans
        ]

    def _summary_payload(self) -> dict[str, Any] | None:
        if not self.last_plans and self.last_size_estimate is None:
            return None
        est = self.last_size_estimate or core.compute_size_estimates(self.last_plans)
        dest_p = self.last_dest or (Path(self.paths["dest_tables"]) if self.paths.get("dest_tables") else None)
        src_p = Path(self.paths["source_vpx"]) if self.paths.get("source_vpx") else None
        disk_space = (
            core.check_dest_disk_space(dest_p, est, source_root=src_p)
            if dest_p is not None
            else None
        )
        return {
            "total_tables": len(self.last_plans),
            "skipped_ignore": self.last_skipped_ignore,
            "media_only": self.last_media_only,
            "downgraded": self.last_downgraded,
            "mode_label": est.mode_label,
            "total_bytes": est.total_bytes,
            "total_fmt": core.format_bytes(est.total_bytes),
            "same_drive_bytes": est.estimated_new_same_drive,
            "same_drive_fmt": core.format_bytes(est.estimated_new_same_drive),
            "cross_drive_bytes": est.estimated_new_cross_drive,
            "cross_drive_fmt": core.format_bytes(est.estimated_new_cross_drive),
            "disk_space": disk_space,
            "dest_tables": str(self.last_dest) if self.last_dest else self.paths["dest_tables"],
            "orphans": list(self.last_orphans),
            "report_paths": dict(self.last_report_paths),
            "hardlink_issue": self._hardlink_issue(),
            "vpx109_ini_check": core.vpx109_ini_check_to_dict(self.last_vpx109_ini_check),
            "transition": self._transition_payload(),
        }

    def _resume_hint(self) -> dict[str, Any] | None:
        if self.last_plans:
            return None
        dest_raw = (self.paths.get("dest_tables") or "").strip()
        dest = Path(dest_raw) if dest_raw else None
        db = self._resolved_popper_db()
        snap = core.load_popper_109_status(db, dest)
        vstate = core.load_migration_state(dest)
        last_opts = core.load_last_scan_options(dest)
        if last_opts:
            last_opts.pop("force_dmd_ini", None)
            if "fulldmd_mode" in last_opts:
                last_opts["fulldmd_mode"] = core.normalize_fulldmd_mode(
                    str(last_opts.get("fulldmd_mode") or ""),
                    generate_nix=bool(last_opts.get("generate_nix", False)),
                )
            elif bool(last_opts.get("generate_nix", False)):
                last_opts["fulldmd_mode"] = "nix"
        batches = core.list_retired_batches(self._retire_staging_root())
        in_109 = len({g.game_id for g in snap.games_109.values()})
        verified = sum(1 for v in vstate.values() if v.get("status") == "verified")
        played = len({g.game_id for g in snap.games_109.values() if g.played_in_109})
        staged = sum(len(b.get("tables") or []) for b in batches)
        if not (snap.emu109_id is not None or in_109 or verified or staged or last_opts):
            return None
        return {
            "emu109_name": snap.emu109_name or core.DEFAULT_POPPER_109_EMU_NAME,
            "in_popper_109_count": in_109,
            "verified_count": verified,
            "played_109_count": played,
            "retired_count": staged,
            "last_options": last_opts,
        }

    def refresh_transition(self) -> dict[str, Any]:
        with self.lock:
            self._refresh_transition_meta()
            mode_label = (
                self.last_size_estimate.mode_label
                if self.last_size_estimate is not None
                else str(self.options.get("mode", "copy"))
            )
            return {
                "scan_summary": self._summary_payload(),
                "tables": self._serialize_all_tables(mode_label),
            }

    def _resolve_pac_key_locked(
        self,
        explicit: str | None = None,
        *,
        dest_override: Path | None = None,
    ) -> tuple[str, str]:
        """Resolve PAC key consistently across Migrate and Manage 10.9 (caller holds or does not mutate lock)."""
        vpm_raw = (self.paths.get("source_vpinmame") or "").strip()
        vpx_raw = (self.paths.get("source_vpx") or "").strip()
        dest_p = dest_override or (
            Path((self.paths.get("dest_tables") or "").strip())
            if (self.paths.get("dest_tables") or "").strip()
            else None
        )
        cfg_raw = (self.config_path or "").strip()
        dmd_ini_p: Path | None = None
        for dmd_cand in (
            (Path(vpm_raw) / "DmdDevice.ini") if vpm_raw else None,
            (dest_p.parent / "VPinMAME" / "DmdDevice.ini") if dest_p is not None else None,
            Path(core.DEFAULT_SOURCE_VPINMAME) / "DmdDevice.ini",
        ):
            if dmd_cand is not None and dmd_cand.is_file():
                dmd_ini_p = dmd_cand
                break
        extra_dirs: list[Path] = []
        for cand in (
            Path(vpm_raw) if vpm_raw else None,
            dest_p.parent if dest_p is not None else None,
            (dest_p.parent / "plugins" / "vni") if dest_p is not None else None,
            dest_p,
            Path(vpx_raw) if vpx_raw else None,
            Path(cfg_raw).parent if cfg_raw else None,
            Path(self.scan_root) if self.scan_root else None,
        ):
            if cand is not None:
                extra_dirs.append(cand)
        raw_explicit = (explicit or "").strip() or self.pac_key or None
        return core.resolve_pac_key(
            raw_explicit,
            dmd_ini=dmd_ini_p if (dmd_ini_p and dmd_ini_p.is_file()) else None,
            extra_search_dirs=tuple(extra_dirs),
        )

    @staticmethod
    def _dest_has_109_tables(dest_str: str) -> bool:
        raw = (dest_str or "").strip()
        if not raw:
            return False
        dest_p = Path(raw)
        try:
            if not dest_p.is_dir():
                return False
            with os.scandir(dest_p) as entries:
                for entry in entries:
                    try:
                        if entry.is_file(follow_symlinks=True) and entry.name.casefold().endswith(".vpx"):
                            return True
                        if entry.is_dir(follow_symlinks=True) and not entry.name.startswith("_"):
                            with os.scandir(entry.path) as sub_entries:
                                for sub in sub_entries:
                                    try:
                                        if sub.is_file(follow_symlinks=True) and sub.name.casefold().endswith(".vpx"):
                                            return True
                                    except OSError:
                                        continue
                    except OSError:
                        continue
        except OSError:
            return False
        return False

    def update_settings(
        self,
        paths: dict[str, str],
        options: dict[str, Any],
        *,
        pac_key: str | None = None,
    ) -> dict[str, Any]:
        """Update in-memory paths, options, and optional PAC key without writing the INI file."""
        with self.lock:
            for key, _lbl, _kind in core.PATH_CONFIG_KEYS:
                if key in paths:
                    val = (paths.get(key) or "").strip()
                    self.paths[key] = val
                    self.provenance[key] = self.provenance.get(key, "manual") if val else "not set"
            for extra_key in (
                "dest_tables",
                "report",
                "downloads_dir",
                "import_archive_dir",
                "central_rom_dir",
                "vpx109_exe",
                "dof_config_dir",
            ):
                if extra_key in paths:
                    val = (paths.get(extra_key) or "").strip()
                    if extra_key == "dest_tables" and not val:
                        val = core.DEFAULT_DEST_TABLES
                    self.paths[extra_key] = val
            if options:
                self.options = _merge_options(self.options, options)
            if pac_key is not None:
                raw_pk = str(pac_key).strip()
                self.pac_key = core.validate_pac_key(raw_pk) if raw_pk else ""
            return self.get_state_payload(include_tables=False)

    def get_state_payload(self, include_tables: bool = True) -> dict[str, Any]:
        with self.lock:
            if include_tables and self.last_plans and self.job["status"] != "running":
                self._refresh_transition_meta()
            est = self.last_size_estimate
            mode_label = est.mode_label if est is not None else str(self.options.get("mode", "copy"))
            resolved_pk, resolved_pk_src = self._resolve_pac_key_locked()
            config_exists = False
            try:
                config_exists = Path(self.config_path).is_file() if (self.config_path or "").strip() else False
            except OSError:
                config_exists = False
            dest_raw = (self.paths.get("dest_tables") or "").strip()
            has_109_tables = self._dest_has_109_tables(dest_raw)
            if not config_exists and not self.config_loaded:
                default_tab = "settings"
            elif has_109_tables:
                default_tab = "manage"
            else:
                default_tab = "migrate"

            nixie_defaults: dict[str, Any] | None = None
            if dest_raw:
                try:
                    dest_p = Path(dest_raw)
                    if dest_p.parent.is_dir():
                        detected_ini = core.find_vpx109_ini(None, dest_p)
                        explicit_nlf = str(self.options.get("nixie_layout_folder") or "").strip() or None
                        resolved_nlf = core.resolve_nixie_layout_folder(
                            dest_p,
                            explicit_folder=explicit_nlf,
                            vpx109_ini_path=detected_ini,
                        )
                        builtin_nix_dir = core.find_vpx109_builtin_nixie_layouts(dest_p)
                        nix_status = core.inspect_nixie_layout_folder(
                            resolved_nlf,
                            vpx109_ini_path=detected_ini,
                            builtin_source_dir=builtin_nix_dir,
                        )
                        nixie_defaults = nix_status.to_dict()
                except Exception:
                    nixie_defaults = None

            resolved_exe, resolved_exe_src = self._resolved_vpx109_exe(
                Path(dest_raw) if dest_raw else None
            )
            eff_dof_key, eff_dof_src = self._effective_dof_api_key()
            eff_vxm_key, eff_vxm_src = self._effective_vpxmedia_api_key()
            payload: dict[str, Any] = {
                "config_path": self.config_path,
                "config_exists": config_exists,
                "config_loaded": self.config_loaded,
                "has_109_tables": has_109_tables,
                "default_tab": default_tab,
                "default_downloads_dir": str(_installer.default_downloads_dir()),
                "nixie_defaults": nixie_defaults,
                "scan_root": self.scan_root,
                "paths": dict(self.paths),
                "path_meta": _describe_paths(self.paths, self.provenance),
                "options": dict(self.options),
                "has_browse": self.has_browse,
                "has_pac_key": bool(resolved_pk),
                "pac_key_source": resolved_pk_src,
                "has_dof_api_key": bool(eff_dof_key),
                "dof_api_key_source": eff_dof_src,
                "has_vpxmedia_api_key": bool(eff_vxm_key),
                "vpxmedia_api_key_source": eff_vxm_src,
                "vpxmedia_user": self._vpxmedia_user,
                "vpxmedia_key_error": self._vpxmedia_key_error,
                "vpx109_exe": str(resolved_exe) if resolved_exe else "",
                "vpx109_exe_source": resolved_exe_src,
                "media_hardlink_issue": self._media_hardlink_issue(),
                "job": dict(self.job),
                "scan_summary": self._summary_payload(),
                "resume_hint": self._resume_hint(),
            }
            if include_tables:
                payload["tables"] = self._serialize_all_tables(mode_label)
                payload["checklist"] = _build_checklist(
                    self.last_plans,
                    self.last_dest,
                    dmd_global=self.last_dmd_global,
                    screenres=self.last_screenres,
                    dof_check=self.last_dof_check,
                    orphans=self.last_orphans,
                )
            return payload

    def _archive_once_per_session(self, path: Path) -> Path | None:
        key = str(path.resolve())
        if key in self.archived_report_paths:
            return None
        self.archived_report_paths.add(key)
        return core.archive_existing_report(path)

    def start_scan(
        self,
        paths: dict[str, str],
        options: dict[str, Any],
        *,
        media_only: bool = False,
        pac_key: str | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            if self.job["status"] == "running":
                raise ValueError("Another scan or migration job is already running.")
            for key, _lbl, _kind in core.PATH_CONFIG_KEYS:
                if key in paths:
                    self.paths[key] = (paths.get(key) or "").strip()
            if "dest_tables" in paths:
                self.paths["dest_tables"] = (paths.get("dest_tables") or "").strip() or core.DEFAULT_DEST_TABLES
            if "report" in paths:
                self.paths["report"] = (paths.get("report") or "").strip()
            if "dof_config_dir" in paths:
                self.paths["dof_config_dir"] = (paths.get("dof_config_dir") or "").strip()
            self.options = _merge_options(self.options, options)
            if pac_key is not None:
                raw_pk = str(pac_key).strip()
                self.pac_key = core.validate_pac_key(raw_pk) if raw_pk else ""

            args = self._build_args(self.paths, self.options, media_only=media_only, execute=False)
            try:
                core.refuse_writes_into_sources(args)
            except SystemExit as exc:
                raise ValueError(str(exc)) from exc

            self.cancel_event.clear()
            self.migrated_stems.clear()
            self.partial_new_counts.clear()
            self.executed_stems.clear()
            self.archived_report_paths.clear()
            self._job_counter += 1
            job_id = self._job_counter
            self.job = {
                "id": job_id,
                "kind": "scan",
                "status": "running",
                "current": 0,
                "total": 0,
                "current_item": "Opening cabinet folders...",
                "message": "Scanning cabinet...",
                "error": "",
                "result": None,
            }

        thread = threading.Thread(
            target=self._run_scan_worker,
            args=(job_id, args, media_only),
            daemon=True,
        )
        thread.start()
        return {"job_id": job_id}

    def _run_scan_worker(self, job_id: int, args: argparse.Namespace, media_only: bool) -> None:
        try:
            cabinet = core.Cabinet.open(args)
            layout = core.layout_for(args)
            try:
                popper_games = core.load_popper_games(layout.popper_db, prefer_109=media_only)
            except sqlite3.Error:
                popper_games = {}

            plans: list[core.TablePlan] = []
            skipped_ignore = 0

            if media_only:
                dest_tables = core.discover_dest_tables(cabinet.dest)
                with self.lock:
                    self.job["total"] = len(dest_tables)
                    self.job["message"] = f"Step 1/2: Scanning {len(dest_tables)} migrated table folder(s) for media..."
                for idx, (dest_dir, vpx) in enumerate(dest_tables, start=1):
                    if self.cancel_event.is_set():
                        with self.lock:
                            self.job["status"] = "cancelled"
                            self.job["message"] = "Scan cancelled."
                        return
                    with self.lock:
                        self.job["current"] = idx
                        self.job["current_item"] = vpx.stem
                    plans.append(core.plan_media_only(dest_dir, vpx, cabinet, popper_games))
            else:
                tables, skipped_ignore = core.discover_tables(
                    cabinet,
                    args.include_tests,
                    layout.skip_stems,
                    recursive=bool(args.recursive),
                    exclude_stems=layout.exclude_stems,
                )
                with self.lock:
                    self.job["total"] = len(tables)
                    self.job["message"] = f"Step 1/2: Scanning {len(tables)} table(s)..."

                def _scan_one_ui(vpx_path: Path) -> core.TablePlan:
                    try:
                        return core.analyze_table(vpx_path, cabinet, popper_games)
                    except Exception as exc:
                        plan = core.TablePlan(
                            stem=vpx_path.stem, vpx=vpx_path, dest_dir=cabinet.dest / vpx_path.stem
                        )
                        plan.error = str(exc)
                        plan.warnings.append(f"scan failed: {exc}")
                        return plan

                if len(tables) > 4:
                    ordered: list[core.TablePlan | None] = [None] * len(tables)
                    done_tables = 0
                    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                        fut_map = {
                            pool.submit(_scan_one_ui, vpx): idx for idx, vpx in enumerate(tables)
                        }
                        for fut in concurrent.futures.as_completed(fut_map):
                            if self.cancel_event.is_set():
                                for pending in fut_map:
                                    pending.cancel()
                                with self.lock:
                                    self.job["status"] = "cancelled"
                                    self.job["message"] = "Scan cancelled."
                                return
                            idx = fut_map[fut]
                            plan = fut.result()
                            ordered[idx] = plan
                            done_tables += 1
                            with self.lock:
                                self.job["current"] = done_tables
                                self.job["current_item"] = plan.stem
                    plans.extend(p for p in ordered if p is not None)
                else:
                    for idx, vpx in enumerate(tables, start=1):
                        if self.cancel_event.is_set():
                            with self.lock:
                                self.job["status"] = "cancelled"
                                self.job["message"] = "Scan cancelled."
                            return
                        with self.lock:
                            self.job["current"] = idx
                            self.job["current_item"] = vpx.stem
                        plans.append(_scan_one_ui(vpx))

            with self.lock:
                self.job["current"] = 0
                self.job["total"] = len(plans)
                self.job["message"] = f"Step 2/2: Calculating disk sizes for {len(plans)} table(s)..."
                self.job["current_item"] = "Applying shared-asset policy..."

            downgraded = core.apply_share_policy(
                plans,
                bool(args.move),
                hardlink=bool(args.hardlink),
                hardlink_media=bool(getattr(args, "hardlink_media", False)),
            )

            def on_size_progress(idx: int, total: int, stem: str, running_bytes: int) -> None:
                with self.lock:
                    self.job["current"] = idx
                    self.job["total"] = total
                    self.job["message"] = (
                        f"Step 2/2: Calculating disk sizes ({core.format_bytes(running_bytes)} so far)..."
                    )
                    self.job["current_item"] = stem

            size_est = core.compute_size_estimates(
                plans,
                move=bool(args.move) and not downgraded,
                hardlink=bool(args.hardlink),
                progress_cb=on_size_progress,
                cancel_check=self.cancel_event.is_set,
                shared_size_cache=self.size_cache,
            )
            if self.cancel_event.is_set():
                with self.lock:
                    self.job["status"] = "cancelled"
                    self.job["message"] = "Scan cancelled."
                return
            orphans = core.find_orphan_sidecar_dirs(plans, cabinet)

            # Detect tables already present in the destination VPX 10.9 Tables folder
            existing_migrated, partial_new_counts = core.detect_existing_migrations(
                plans, media_only=media_only
            )
            for p in plans:
                if p.stem in existing_migrated:
                    p.selected = False

            already_note = (
                f" ({len(existing_migrated)} already migrated, {len(plans) - len(existing_migrated)} pending)"
                if existing_migrated
                else ""
            )

            with self.lock:
                self.last_plans = plans
                self.last_cabinet = cabinet
                self.last_popper_db = layout.popper_db
                self.last_size_estimate = size_est
                self.last_dest = cabinet.dest
                self.last_dmd_global = cabinet.dmddevice_global
                self.last_screenres = cabinet.screenres_summary
                self.last_dof_check = cabinet.dof_check
                self.last_vpx109_ini_check = cabinet.vpx109_ini_check
                self.last_dmd_monitor = cabinet.default_dmd_monitor
                self.last_vpx109_display_ids = dict(cabinet.vpx109_display_ids)
                self.last_media_only = media_only
                self.last_downgraded = downgraded
                self.last_skipped_ignore = skipped_ignore
                self.last_orphans = orphans
                self.migrated_stems = existing_migrated
                self.partial_new_counts = partial_new_counts
                if not media_only and (
                    cabinet.dest.is_dir() or core.migration_state_path(cabinet.dest).is_file()
                ):
                    try:
                        core.save_last_scan_options(cabinet.dest, dict(self.options))
                    except OSError:
                        pass
                self._refresh_transition_meta()
                self.allowed_open_paths.add(str(cabinet.dest.resolve()))
                self.job["status"] = "done"
                self.job["current"] = self.job["total"]
                self.job["current_item"] = ""
                self.job["message"] = (
                    f"Scan complete: {len(plans)} table(s){already_note}, "
                    f"{core.format_bytes(size_est.total_bytes)} total footprint."
                )
        except SystemExit as exc:
            with self.lock:
                self.job["status"] = "error"
                self.job["error"] = str(exc)
                self.job["message"] = f"Scan failed: {exc}"
        except Exception as exc:
            traceback.print_exc()
            with self.lock:
                self.job["status"] = "error"
                self.job["error"] = str(exc)
                self.job["message"] = f"Scan failed: {exc}"

    def export_reports(self, stems: list[str] | None = None, dry_run: bool = True) -> dict[str, str]:
        with self.lock:
            if not self.last_plans:
                raise ValueError("Run a scan first before exporting reports.")
            args = self._build_args(
                self.paths, self.options, media_only=self.last_media_only, execute=not dry_run
            )
            try:
                core.refuse_writes_into_sources(args)
            except SystemExit as exc:
                raise ValueError(str(exc)) from exc
            report_csv = core.layout_for(args).report
            if stems:
                wanted = {s.casefold() for s in stems}
                selected = [p for p in self.last_plans if p.stem.casefold() in wanted]
            elif self.executed_stems:
                selected = [p for p in self.last_plans if p.stem in self.executed_stems]
            else:
                selected = list(self.last_plans)
            if not selected:
                raise ValueError("No tables available to export.")
            is_dry = dry_run and not self.executed_stems
            est = core.compute_size_estimates(
                selected,
                move=bool(args.move) and not self.last_downgraded,
                hardlink=bool(args.hardlink),
                reuse_existing=True,
            )
            self._archive_once_per_session(report_csv)
            core.write_report(selected, report_csv, is_dry)
            out: dict[str, str] = {"csv_path": str(report_csv.resolve())}
            self.allowed_open_paths.add(str(report_csv.resolve()))
            if self.options.get("html_report", True):
                report_html = report_csv.with_suffix(".html")
                self._archive_once_per_session(report_html)
                core.write_html_report(
                    selected,
                    report_html,
                    is_dry,
                    est,
                    dest_tables=self.last_dest,
                    dmd_global=self.last_dmd_global,
                    screenres=self.last_screenres,
                    dof_check=self.last_dof_check,
                    vpx109_ini_check=self.last_vpx109_ini_check,
                    migrated_stems=self.migrated_stems,
                    partial_new_counts=self.partial_new_counts,
                    orphans=self.last_orphans,
                )
                out["html_path"] = str(report_html.resolve())
                self.allowed_open_paths.add(str(report_html.resolve()))
            self.last_report_paths = dict(out)
            return out

    def _active_nixie_layout_folder(
        self, dest_tables: Path | None, ini_path: Path | None, prof: str
    ) -> Path | None:
        if prof == "desktop" or dest_tables is None:
            return None
        def_dmd = str(self.options.get("default_dmd_bg") or "").strip()
        def_nodmd = str(self.options.get("default_nodmd_bg") or "").strip()
        explicit_nlf = str(self.options.get("nixie_layout_folder") or "").strip()
        resolved = core.resolve_nixie_layout_folder(
            dest_tables,
            explicit_folder=explicit_nlf or None,
            vpx109_ini_path=ini_path,
        )
        if def_dmd or def_nodmd or explicit_nlf:
            return resolved
        st = core.inspect_nixie_layout_folder(resolved, vpx109_ini_path=ini_path)
        if st.has_dmd_default or st.has_nodmd_default:
            return resolved
        return None

    def check_vpx109_ini(
        self, ini_path_str: str = "", cabinet_profile: str | None = None
    ) -> dict[str, Any]:
        """Inspect VPX 10.9 global ``VPinballX.ini`` (auto-detected or explicit path)."""

        with self.lock:
            dest_tables = self.last_dest or (
                Path(self.paths["dest_tables"]) if self.paths.get("dest_tables") else None
            )
            explicit = Path(ini_path_str.strip()) if ini_path_str.strip() else None
            ini_path = core.find_vpx109_ini(explicit, dest_tables)
            vpx_root = Path(self.paths["source_vpx"]) if self.paths.get("source_vpx") else None
            is_backup = core._is_backup_source(vpx_root, self.scan_root) if explicit is None else False
            prof = core.normalize_cabinet_profile(
                cabinet_profile if cabinet_profile is not None else str(self.options.get("cabinet_profile", "3-screen"))
            )
            nlf = self._active_nixie_layout_folder(dest_tables, ini_path, prof)
            exe_path, _ = self._resolved_vpx109_exe(dest_tables)
            has_b2spro = any(getattr(t, "b2s_is_pro", False) for t in self.manage109_tables)
            check = core.inspect_vpx109_ini(
                ini_path,
                dest_tables=dest_tables,
                dof_check=self.last_dof_check,
                default_dmd_monitor=self.last_dmd_monitor,
                display_ids_by_origin=self.last_vpx109_display_ids,
                off_cabinet=is_backup,
                cabinet_profile=prof,
                nixie_layout_folder=nlf,
                vpx109_exe=exe_path,
                has_b2spro_tables=has_b2spro,
            )
            self.last_vpx109_ini_check = check
            return {"vpx109_ini_check": core.vpx109_ini_check_to_dict(check)}

    def apply_vpx109_ini_fixes(
        self, fix_ids: list[str], ini_path_str: str = ""
    ) -> dict[str, Any]:
        """Create a timestamped backup and apply selected fixes to VPX 10.9 ``VPinballX.ini``."""

        wanted = {str(fid).strip() for fid in fix_ids if str(fid).strip()}
        if not wanted:
            raise ValueError("No fixes selected.")
        with self.lock:
            dest_tables = self.last_dest or (
                Path(self.paths["dest_tables"]) if self.paths.get("dest_tables") else None
            )
            explicit = Path(ini_path_str.strip()) if ini_path_str.strip() else None
            ini_path = explicit or (
                self.last_vpx109_ini_check.ini_path
                if self.last_vpx109_ini_check is not None
                else None
            ) or core.find_vpx109_ini(None, dest_tables)
            if ini_path is None or not ini_path.is_file():
                raise ValueError("VPinballX.ini not found. Specify its path first.")
            prof = core.normalize_cabinet_profile(
                self.last_vpx109_ini_check.cabinet_profile
                if self.last_vpx109_ini_check is not None
                else str(self.options.get("cabinet_profile", "3-screen"))
            )
            nlf = self._active_nixie_layout_folder(dest_tables, ini_path, prof)
            exe_path, _ = self._resolved_vpx109_exe(dest_tables)
            has_b2spro = any(getattr(t, "b2s_is_pro", False) for t in self.manage109_tables)
            current_check = core.inspect_vpx109_ini(
                ini_path,
                dest_tables=dest_tables,
                dof_check=self.last_dof_check,
                default_dmd_monitor=self.last_dmd_monitor,
                display_ids_by_origin=self.last_vpx109_display_ids,
                cabinet_profile=prof,
                nixie_layout_folder=nlf,
                vpx109_exe=exe_path,
                has_b2spro_tables=has_b2spro,
            )
            selected = [fx for fx in current_check.fixes if fx.id in wanted]
            if not selected:
                raise ValueError("Selected fix IDs are no longer applicable.")
            backup_path, keys_updated = core.apply_vpx109_ini_fixes(ini_path, selected)
            refreshed = core.inspect_vpx109_ini(
                ini_path,
                dest_tables=dest_tables,
                dof_check=self.last_dof_check,
                default_dmd_monitor=self.last_dmd_monitor,
                display_ids_by_origin=self.last_vpx109_display_ids,
                cabinet_profile=prof,
                nixie_layout_folder=nlf,
                vpx109_exe=exe_path,
                has_b2spro_tables=has_b2spro,
            )
            self.last_vpx109_ini_check = refreshed
            return {
                "backup_path": str(backup_path),
                "backup_name": backup_path.name,
                "keys_updated": keys_updated,
                "message": (
                    f"Updated {keys_updated} setting(s) in {ini_path.name} "
                    f"(backup saved as {backup_path.name})."
                ),
                "vpx109_ini_check": core.vpx109_ini_check_to_dict(refreshed),
            }

    def set_transfer_mode(self, mode: str) -> dict[str, Any]:
        """Re-apply copy/hardlink/move policy on already-scanned plans instantaneously (no disk I/O)."""

        cleaned = mode.strip().casefold()
        if cleaned not in {"copy", "hardlink", "move"}:
            raise ValueError(f"Unsupported transfer mode: {mode}")
        with self.lock:
            if self.job["status"] == "running":
                raise ValueError("Cannot change transfer mode while a job is running.")
            self.options["mode"] = cleaned
            if not self.last_plans:
                return {"mode": cleaned, "scan_summary": None, "tables": []}
            # Temporarily ensure all plans are included in global share/size recomputation, then restore selection.
            prev_selected = {p.stem: p.selected for p in self.last_plans}
            for p in self.last_plans:
                p.selected = True
            downgraded = core.apply_share_policy(
                self.last_plans,
                move=(cleaned == "move"),
                hardlink=(cleaned == "hardlink"),
                hardlink_media=bool(self.options.get("hardlink_media", False)),
            )
            size_est = core.compute_size_estimates(
                self.last_plans,
                move=(cleaned == "move") and not downgraded,
                hardlink=(cleaned == "hardlink"),
                reuse_existing=True,
            )
            for p in self.last_plans:
                p.selected = prev_selected.get(p.stem, True)
            self.last_downgraded = downgraded
            self.last_size_estimate = size_est
            return {
                "mode": cleaned,
                "downgraded": downgraded,
                "scan_summary": self._summary_payload(),
                "tables": self._serialize_all_tables(size_est.mode_label),
            }

    def set_table_status(self, stem: str, status: str, note: str = "") -> dict[str, Any]:
        """Persist per-table verification status/note in ``migration_state.json``."""

        cleaned_stem = stem.strip()
        if not cleaned_stem:
            raise ValueError("Table name is required.")
        with self.lock:
            dest = self.last_dest or (
                Path(self.paths["dest_tables"]) if self.paths.get("dest_tables") else None
            )
            if dest is None:
                raise ValueError("Destination VPX 10.9 Tables folder is not configured.")
            entry = core.set_table_verification_state(dest, cleaned_stem, status, note)
            self.last_verify_state = core.load_migration_state(dest)
            mode_label = (
                self.last_size_estimate.mode_label
                if self.last_size_estimate is not None
                else str(self.options.get("mode", "copy"))
            )
            return {
                "entry": entry,
                "scan_summary": self._summary_payload(),
                "tables": self._serialize_all_tables(mode_label),
            }

    def popper_add_109(
        self,
        *,
        dry_run: bool = True,
        emu_name: str = core.DEFAULT_POPPER_109_EMU_NAME,
        copy_playlists: bool = True,
        clear_keep_displays: bool = True,
        stems: list[str] | None = None,
    ) -> dict[str, Any]:
        """Preview or execute adding migrated 10.9 tables to PinUP Popper's database."""

        with self.lock:
            dest = self.last_dest or (self.manage109_ctx.dest_tables if self.manage109_ctx else None)
            all_plans: list[core.TablePlan] = list(self.last_plans)
            if self.manage109_tables:
                seen_stems = {p.stem.casefold() for p in all_plans}
                for t in self.manage109_tables:
                    if t.stem.casefold() not in seen_stems:
                        all_plans.append(core.TablePlan(stem=t.stem, vpx=t.vpx, dest_dir=t.table_dir, rom=t.rom or None))
                        seen_stems.add(t.stem.casefold())
            if not all_plans or dest is None:
                raise ValueError("Run a scan first (in Migrate or Manage 10.9) before importing tables into PinUP Popper.")
            db = self._resolved_popper_db()
            if db is None or not db.is_file():
                raise ValueError("Popper PUPDatabase.db was not found. Configure its path in Step 1.")
            if stems:
                wanted = {s.casefold() for s in stems}
                target_plans = [p for p in all_plans if p.stem.casefold() in wanted]
            else:
                target_plans = all_plans
            try:
                res = core.execute_popper_add_109(
                    db,
                    target_plans,
                    dest,
                    emu_name=emu_name.strip() or core.DEFAULT_POPPER_109_EMU_NAME,
                    copy_playlists=bool(copy_playlists),
                    create_playlist=bool(copy_playlists),
                    clear_keep_displays=bool(clear_keep_displays),
                    dry_run=bool(dry_run),
                    include_planned_unmigrated=False,
                )
            except (RuntimeError, FileNotFoundError) as exc:
                raise ValueError(str(exc)) from exc
            if not dry_run:
                if self.last_plans:
                    self._refresh_transition_meta()
                if self.manage109_ctx is not None:
                    self.manage109_ctx.popper_109_stems = {
                        k.casefold()
                        for k in core.load_popper_109_status(
                            db, dest, emu_name=emu_name.strip() or core.DEFAULT_POPPER_109_EMU_NAME
                        ).games_109
                    }
                    self.manage109_tables = core.scan_109_tables(dest, self.manage109_ctx)
            mode_label = (
                self.last_size_estimate.mode_label
                if self.last_size_estimate is not None
                else str(self.options.get("mode", "copy"))
            )
            to_add = [it for it in res.items if it.status == "add"]
            already = [it for it in res.items if it.status == "already_in_109"]
            not_mig = [it for it in res.items if it.status == "not_migrated"]
            needs_kd_clear = False
            if dry_run and bool(clear_keep_displays) and res.emu109_id is not None:
                try:
                    chk_conn = sqlite3.connect(str(db))
                    try:
                        chk_cols = {c.casefold(): c for c in core._db_table_columns(chk_conn, "Emulators")}
                        if "keepdisplays" in chk_cols:
                            kd_col = chk_cols["keepdisplays"]
                            row = chk_conn.execute(
                                f'SELECT "{kd_col}" FROM Emulators WHERE EMUID = ?',
                                (res.emu109_id,),
                            ).fetchone()
                            if row and str(row[0] or "").strip():
                                needs_kd_clear = True
                    finally:
                        chk_conn.close()
                except sqlite3.Error:
                    pass
            out: dict[str, Any] = {
                "dry_run": bool(dry_run),
                "emu_name": res.emu_name,
                "emu109_id": res.emu109_id,
                "will_create_emulator": res.will_create_emulator,
                "will_create_playlist": res.will_create_playlist and bool(copy_playlists),
                "clear_keep_displays": bool(clear_keep_displays),
                "needs_keep_displays_clear": needs_kd_clear,
                "to_add_count": len(to_add),
                "already_count": len(already),
                "not_migrated_count": len(not_mig),
                "playlists_to_copy": sum(it.playlist_count for it in to_add),
                "added_count": res.added_count,
                "playlists_copied": res.playlists_copied,
                "backup_path": str(res.backup_path) if res.backup_path else "",
                "popper_running": core.is_popper_running(),
                "sample_add": [it.stem for it in to_add[:25]],
                "warnings": list(res.warnings),
            }
            if not dry_run:
                out["scan_summary"] = self._summary_payload()
                out["tables"] = self._serialize_all_tables(mode_label)
            return out

    def popper_launch_script_action(self, *, dry_run: bool = True) -> dict[str, Any]:
        """Inspect or update the VPX 10.9 Popper emulator LaunchScript for ``[ALTMODE]`` PuP-Off."""

        with self.lock:
            db = self._resolved_popper_db()
            dest = self._resolve_active_dest_tables()
        if db is None or not db.is_file():
            return {
                "has_db": False,
                "updated": False,
                "already_up_to_date": False,
                "emu_id": None,
                "emu_name": "",
                "script": core.VPX109_POPPER_LAUNCH_SCRIPT,
                "backup_path": "",
                "note": (
                    "No PUPDatabase.db configured -- copy the script below and paste it into "
                    "PinUP Popper Setup -> Emulators -> Visual Pinball X 10.9 -> Launch Script."
                ),
            }
        try:
            res = core.update_popper_109_launch_script(
                db,
                dest_tables=dest,
                dry_run=bool(dry_run),
            )
            return {**res, "has_db": True}
        except ValueError as exc:
            if dry_run:
                return {
                    "has_db": True,
                    "emu_missing": True,
                    "updated": False,
                    "already_up_to_date": False,
                    "emu_id": None,
                    "emu_name": "",
                    "script": core.VPX109_POPPER_LAUNCH_SCRIPT,
                    "backup_path": "",
                    "note": str(exc),
                }
            raise
        except RuntimeError as exc:
            raise ValueError(str(exc)) from exc

    def popper_repair_gamenames_action(
        self,
        *,
        dry_run: bool = True,
        game_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """Preview or repair mismatched VPX 10.9 ``Games.GameName`` rows in ``PUPDatabase.db``."""

        with self.lock:
            db = self._resolved_manage109_popper_db() or self._resolved_popper_db()
            dest = self._resolve_active_dest_tables()
            pop_media = self._resolved_popper_media()
        if db is None or not db.is_file():
            return {
                "has_db": False,
                "has_emu109": False,
                "items": [],
                "mismatch_count": 0,
                "missing_stats_count": 0,
                "null_mediasearch_count": 0,
                "total_actionable": 0,
                "repaired_gamenames": 0,
                "backup_path": "",
                "note": "No PUPDatabase.db configured. Set its path in Settings first.",
            }
        try:
            res = core.execute_repair_popper_109_gamenames(
                db,
                dest,
                popper_media=pop_media,
                game_ids=game_ids,
                dry_run=bool(dry_run),
            )
            return {**res, "has_db": True}
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            raise ValueError(str(exc)) from exc

    def plan_retire(
        self,
        *,
        stems: list[str] | None = None,
        retire_popper_db: bool = True,
        retire_pupvideos: bool = True,
        merge_stats: bool = True,
    ) -> dict[str, Any]:
        """Preview retiring verified tables from 10.8 into the reversible staging folder."""

        with self.lock:
            if not self.last_plans or self.last_cabinet is None or self.last_dest is None:
                raise ValueError("Run a full cabinet scan before retiring 10.8 tables.")
            if self.last_media_only:
                raise ValueError("Retire from 10.8 requires a full cabinet scan (not Media Only).")
            self._refresh_transition_meta()
            if stems:
                target_stems = [str(s) for s in stems if str(s).strip()]
            else:
                target_stems = [
                    p.stem
                    for p in self.last_plans
                    if (self.last_verify_state.get(p.stem.casefold()) or {}).get("status") == "verified"
                ]
            db = self._resolved_popper_db()
            rplan = core.plan_retire_tables(
                target_stems,
                self.last_plans,
                self.last_cabinet,
                popper_db=db,
                retire_popper_db=bool(retire_popper_db),
                retire_pupvideos=bool(retire_pupvideos),
            )
            eligible = [it for it in rplan.items if it.eligible]
            ineligible = [it for it in rplan.items if not it.eligible]
            total_bytes = sum(it.size_bytes for it in eligible)
            eligible_payload: list[dict[str, Any]] = []
            for it in eligible:
                item_details: list[dict[str, Any]] = []
                for src, kind in it.retire_paths:
                    rel_p = core._stage_rel_path(
                        src, self.last_cabinet.vpx_root, self.last_cabinet.pup_root
                    )
                    is_dir = src.is_dir()
                    sz = core.path_size(src)
                    item_details.append(
                        {
                            "name": src.name,
                            "rel": rel_p.as_posix() + ("/" if is_dir else ""),
                            "kind": kind,
                            "is_dir": is_dir,
                            "size_bytes": sz,
                            "size": core.format_bytes(sz),
                        }
                    )
                eligible_payload.append(
                    {
                        "stem": it.stem,
                        "note": it.note,
                        "file_count": len(it.retire_paths),
                        "files": [src.name for src, _k in it.retire_paths],
                        "items": item_details,
                        "kept_shared": list(it.kept_shared),
                        "size_bytes": it.size_bytes,
                        "size": core.format_bytes(it.size_bytes),
                        "has_popper_108": it.popper_108_game_id is not None,
                        "has_popper_109": it.popper_109_game_id is not None,
                    }
                )
            return {
                "staging_root": str(rplan.staging_root),
                "retire_popper_db": bool(retire_popper_db),
                "merge_stats": bool(merge_stats),
                "popper_running": core.is_popper_running(),
                "total_bytes": total_bytes,
                "total_fmt": core.format_bytes(total_bytes),
                "eligible": eligible_payload,
                "ineligible": [
                    {"stem": it.stem, "reason": it.reason}
                    for it in ineligible
                ],
            }

    def execute_retire(
        self,
        *,
        stems: list[str] | None = None,
        retire_popper_db: bool = True,
        retire_pupvideos: bool = True,
        merge_stats: bool = True,
    ) -> dict[str, Any]:
        """Move verified 10.8 files to staging and remove their 10.8 Popper DB entries."""

        with self.lock:
            if not self.last_plans or self.last_cabinet is None or self.last_dest is None:
                raise ValueError("Run a full cabinet scan before retiring 10.8 tables.")
            if self.last_media_only:
                raise ValueError("Retire from 10.8 requires a full cabinet scan (not Media Only).")
            if stems:
                target_stems = [str(s) for s in stems if str(s).strip()]
            else:
                target_stems = [
                    p.stem
                    for p in self.last_plans
                    if (self.last_verify_state.get(p.stem.casefold()) or {}).get("status") == "verified"
                ]
            if not target_stems:
                raise ValueError("No verified tables selected to retire.")
            db = self._resolved_popper_db()
            try:
                res = core.execute_retire_tables(
                    target_stems,
                    self.last_plans,
                    self.last_cabinet,
                    popper_db=db,
                    retire_popper_db=bool(retire_popper_db),
                    retire_pupvideos=bool(retire_pupvideos),
                    merge_stats=bool(merge_stats),
                    dry_run=False,
                )
            except (RuntimeError, OSError) as exc:
                raise ValueError(str(exc)) from exc
            retired_cf = {it.stem.casefold() for it in res.items if it.eligible}
            if retired_cf:
                self.last_plans = [p for p in self.last_plans if p.stem.casefold() not in retired_cf]
                for stem_rm in [s for s in list(self.migrated_stems) if s.casefold() in retired_cf]:
                    self.migrated_stems.discard(stem_rm)
                for stem_rm in [s for s in list(self.partial_new_counts) if s.casefold() in retired_cf]:
                    self.partial_new_counts.pop(stem_rm, None)
            self._refresh_transition_meta()
            mode_label = (
                self.last_size_estimate.mode_label
                if self.last_size_estimate is not None
                else str(self.options.get("mode", "copy"))
            )
            return {
                "retired_count": res.retired_count,
                "moved_paths_count": res.moved_paths_count,
                "popper_removed_count": res.popper_removed_count,
                "stats_merged_count": res.stats_merged_count,
                "batch_dir": str(res.batch_dir) if res.batch_dir else "",
                "db_backup_path": str(res.db_backup_path) if res.db_backup_path else "",
                "scan_summary": self._summary_payload(),
                "tables": self._serialize_all_tables(mode_label),
                "checklist": _build_checklist(
                    self.last_plans,
                    self.last_dest,
                    dmd_global=self.last_dmd_global,
                    screenres=self.last_screenres,
                    dof_check=self.last_dof_check,
                    orphans=self.last_orphans,
                ),
            }

    def list_retired(self) -> dict[str, Any]:
        with self.lock:
            staging = self._retire_staging_root()
            batches = core.list_retired_batches(staging)
            self.last_retired_batches = batches
            return {"staging_root": str(staging) if staging else "", "batches": batches}

    def restore_retired(self, batch: str, stem: str) -> dict[str, Any]:
        with self.lock:
            staging = self._retire_staging_root()
            if staging is None:
                raise ValueError("Source VPX root is not configured.")
            batch_name = batch.strip()
            if not batch_name or "/" in batch_name or "\\" in batch_name or ".." in batch_name:
                raise ValueError("Invalid batch name.")
            batch_dir = staging / batch_name
            if not batch_dir.is_dir():
                raise ValueError(f"Retirement batch not found: {batch_name}")
            db = self._resolved_popper_db()
            dest = self.last_dest or (
                Path(self.paths["dest_tables"]) if self.paths.get("dest_tables") else None
            )
            try:
                res = core.restore_retired_table(
                    batch_dir, stem.strip(), popper_db=db, dest_tables=dest
                )
            except (RuntimeError, FileNotFoundError, FileExistsError, ValueError) as exc:
                raise ValueError(str(exc)) from exc
            self._refresh_transition_meta()
            return {
                "restored": res,
                "scan_summary": self._summary_payload(),
                "batches": list(self.last_retired_batches),
            }

    def clear_scan(self) -> dict[str, Any]:
        """Clear cached scan results so the user can edit cabinet paths & scan options safely."""

        with self.lock:
            if self.job["status"] == "running":
                raise ValueError("Cannot unlock options while a job is running.")
            self.last_plans = []
            self.last_size_estimate = None
            self.last_report_paths = {}
            self.migrated_stems.clear()
            self.partial_new_counts.clear()
            self.executed_stems.clear()
            self.archived_report_paths.clear()
            self.job = {
                "id": self._job_counter,
                "kind": "idle",
                "status": "idle",
                "current": 0,
                "total": 0,
                "current_item": "",
                "message": "Ready. Review cabinet paths and scan options, then click Scan Cabinet.",
                "error": "",
                "result": None,
            }
            return {"ok": True}

    def start_execute(self, stems: list[str]) -> dict[str, Any]:
        with self.lock:
            if self.job["status"] == "running":
                raise ValueError("Another scan or migration job is already running.")
            if not self.last_plans:
                raise ValueError("Run a scan before executing a migration.")
            wanted = {s.casefold() for s in stems if s}
            if not wanted:
                raise ValueError("Select at least one table to migrate.")
            selected_plans = [
                p for p in self.last_plans
                if p.stem.casefold() in wanted and p.stem not in self.migrated_stems
            ]
            if not selected_plans:
                raise ValueError(
                    "All selected tables have already been migrated. Click Edit / Rescan to re-run."
                )
            for p in self.last_plans:
                p.selected = p.stem.casefold() in wanted and p.stem not in self.migrated_stems

            args = self._build_args(
                self.paths, self.options, media_only=self.last_media_only, execute=True
            )
            try:
                core.refuse_writes_into_sources(args)
            except SystemExit as exc:
                raise ValueError(str(exc)) from exc
            if args.hardlink:
                hl_issue = self._hardlink_issue()
                if hl_issue:
                    raise ValueError(hl_issue)

            dest_chk = self.last_dest or Path(self.paths["dest_tables"])
            src_chk = Path(self.paths["source_vpx"]) if self.paths.get("source_vpx") else None
            sel_est = core.compute_size_estimates(
                self.last_plans,
                move=bool(args.move) and not self.last_downgraded,
                hardlink=bool(args.hardlink),
                reuse_existing=True,
            )
            ds_chk = core.check_dest_disk_space(dest_chk, sel_est, source_root=src_chk)
            if ds_chk.get("insufficient"):
                raise ValueError(str(ds_chk["warning"]))

            self.cancel_event.clear()
            self._job_counter += 1
            job_id = self._job_counter
            self.job = {
                "id": job_id,
                "kind": "execute",
                "status": "running",
                "current": 0,
                "total": len(selected_plans),
                "current_item": "Starting migration...",
                "message": f"Migrating {len(selected_plans)} selected table(s)...",
                "error": "",
                "result": None,
            }

        thread = threading.Thread(
            target=self._run_execute_worker,
            args=(job_id, selected_plans, args),
            daemon=True,
        )
        thread.start()
        return {"job_id": job_id}

    def _run_execute_worker(
        self, job_id: int, selected_plans: list[core.TablePlan], args: argparse.Namespace
    ) -> None:
        copied = moved = hardlinked = created = removed = skipped = failed = 0
        try:
            for idx, plan in enumerate(selected_plans, start=1):
                if self.cancel_event.is_set():
                    with self.lock:
                        self.job["status"] = "cancelled"
                        self.job["message"] = (
                            f"Migration cancelled after {idx - 1}/{len(selected_plans)} table(s)."
                        )
                    return
                with self.lock:
                    self.job["current"] = idx
                    self.job["current_item"] = plan.stem
                table_failed = 0
                eff_pac_key = (self.last_cabinet.pac_key if self.last_cabinet else "") or self.pac_key
                for transfer in plan.transfers:
                    try:
                        status = core.execute_transfer(transfer, dry_run=False, pac_key=eff_pac_key)
                    except (OSError, RuntimeError) as exc:
                        status = "error"
                        failed += 1
                        table_failed += 1
                        plan.warnings.append(f"transfer failed for {transfer.dest.name}: {exc}")
                    transfer.status = status
                    if status == "copied":
                        copied += 1
                    elif status == "moved":
                        moved += 1
                    elif status == "hardlinked":
                        hardlinked += 1
                    elif status in {"created", "updated"}:
                        created += 1
                    elif status == "removed":
                        removed += 1
                    elif status.startswith("skipped"):
                        skipped += 1
                        plan.warnings.append(f"{transfer.dest.name}: {status}")
                    elif status == "error":
                        pass
                with self.lock:
                    self.executed_stems.add(plan.stem)
                    if table_failed == 0:
                        self.migrated_stems.add(plan.stem)
                        self.partial_new_counts.pop(plan.stem, None)
                        plan.selected = False

            # Optional opt-in: save vni.key to VPX 10.9 root for future Manage 10.9 .pac conversions
            if getattr(args, "save_vni_key", False) and self.last_dest is not None:
                eff_save_key = (
                    (self.last_cabinet.pac_key if self.last_cabinet else "")
                    or self.pac_key
                )
                if eff_save_key and not (self.last_dest.parent / "vni.key").is_file():
                    try:
                        core.save_pac_key_to_vpx109_root(self.last_dest, eff_save_key)
                    except (OSError, ValueError):
                        pass

            # Sync centralized [Plugin.Nixie] LayoutFolder defaults when configured in Migrate Step 2
            cab = self.last_cabinet
            if (
                cab is not None
                and not self.last_media_only
                and cab.cabinet_profile != "desktop"
                and cab.nixie_layout_folder is not None
                and (cab.default_dmd_bg is not None or cab.default_nodmd_bg is not None)
            ):
                try:
                    cw, ch, dx, dy, dw, dh = cab.default_dmd_cutout
                    if cab.default_dmd_rect is not None:
                        dx, dy, dw, dh = cab.default_dmd_rect
                    nlf_res = core.sync_nixie_layout_folder(
                        cab.nixie_layout_folder,
                        default_dmd_bg=cab.default_dmd_bg,
                        default_nodmd_bg=cab.default_nodmd_bg,
                        canvas_w=cw,
                        canvas_h=ch,
                        cut_x=dx,
                        cut_y=dy,
                        cut_w=dw,
                        cut_h=dh,
                        builtin_layouts_dir=core.find_vpx109_builtin_nixie_layouts(cab.dest),
                        ffmpeg_path=cab.ffmpeg_path,
                        dry_run=False,
                    )
                    # Auto-link [Plugin.Nixie] LayoutFolder in local VPinballX.ini when default-dmd.nix is active
                    ini_chk = cab.vpx109_ini_check
                    if (
                        nlf_res.dmd_active
                        and ini_chk is not None
                        and ini_chk.exists
                        and not ini_chk.off_cabinet
                        and ini_chk.ini_path is not None
                        and ini_chk.ini_path.is_file()
                    ):
                        nlf_fixes = [fx for fx in ini_chk.fixes if fx.id == "nixie_layout_folder" and fx.needs_fix]
                        if nlf_fixes:
                            core.apply_vpx109_ini_fixes(ini_chk.ini_path, nlf_fixes)
                except Exception:
                    pass

            # Write cumulative execution CSV + HTML reports (preserving any pre-session report on disk)
            report_csv = core.layout_for(args).report
            with self.lock:
                cumulative_plans = [p for p in self.last_plans if p.stem in self.executed_stems]
            prev_sel = {p.stem: p.selected for p in cumulative_plans}
            for p in cumulative_plans:
                p.selected = True
            est = core.compute_size_estimates(
                cumulative_plans,
                move=bool(args.move) and not self.last_downgraded,
                hardlink=bool(args.hardlink),
                reuse_existing=True,
            )
            for p in cumulative_plans:
                p.selected = prev_sel.get(p.stem, False)
            with self.lock:
                self._archive_once_per_session(report_csv)
            core.write_report(cumulative_plans, report_csv, dry_run=False)
            report_paths: dict[str, str] = {"csv_path": str(report_csv.resolve())}
            if not args.no_html:
                report_html = report_csv.with_suffix(".html")
                with self.lock:
                    self._archive_once_per_session(report_html)
                core.write_html_report(
                    cumulative_plans,
                    report_html,
                    dry_run=False,
                    size_estimate=est,
                    dest_tables=self.last_dest,
                    dmd_global=self.last_dmd_global,
                    screenres=self.last_screenres,
                    dof_check=self.last_dof_check,
                    vpx109_ini_check=self.last_vpx109_ini_check,
                    migrated_stems=self.migrated_stems,
                    partial_new_counts=self.partial_new_counts,
                    orphans=self.last_orphans,
                )
                report_paths["html_path"] = str(report_html.resolve())

            with self.lock:
                if not self.last_media_only and self.last_dest is not None:
                    try:
                        core.save_last_scan_options(self.last_dest, dict(self.options))
                    except OSError:
                        pass
                self._refresh_transition_meta()
                for rp in report_paths.values():
                    self.allowed_open_paths.add(rp)
                if self.last_dest is not None:
                    self.allowed_open_paths.add(str(self.last_dest.resolve()))
                self.last_report_paths = report_paths
                self.job["status"] = "done"
                self.job["current"] = len(selected_plans)
                self.job["current_item"] = ""
                self.job["result"] = {
                    "tables": len(selected_plans),
                    "copied": copied,
                    "moved": moved,
                    "hardlinked": hardlinked,
                    "created": created,
                    "removed": removed,
                    "skipped": skipped,
                    "failed": failed,
                    "report_paths": report_paths,
                }
                removed_part = f", removed {removed}" if removed else ""
                self.job["message"] = (
                    f"Migration finished: {len(selected_plans)} table(s) "
                    f"(copied {copied}, hardlinked {hardlinked}, moved {moved}, "
                    f"created {created}{removed_part}, skipped {skipped}, failed {failed})."
                )
        except Exception as exc:
            traceback.print_exc()
            with self.lock:
                self.job["status"] = "error"
                self.job["error"] = str(exc)
                self.job["message"] = f"Migration failed: {exc}"

    def cancel_job(self) -> None:
        self.cancel_event.set()

    @staticmethod
    def _serialize_manage109_table(t: core.Table109Status) -> dict[str, Any]:
        return {
            "stem": t.stem,
            "folder_name": t.folder_name or t.stem,
            "companion_stem": t.companion_stem or t.stem,
            "vpx_filename": t.vpx.name,
            "vpx_mtime": int(t.vpx_mtime),
            "vpx_size": int(t.vpx_size),
            "rom": t.rom or "",
            "rom_alias_lhs": t.rom_alias_lhs or "",
            "rom_alias_target": t.rom_alias_target or "",
            "rom_variant_candidates": list(t.rom_variant_candidates),
            "rom_variant_offer": dict(t.rom_variant_offer) if t.rom_variant_offer else None,
            "uses_vpinmame": bool(t.uses_vpinmame),
            "uses_vpmu": bool(getattr(t, "uses_vpmu", False)),
            "is_native_pupdmd": bool(t.is_native_pupdmd),
            "has_dmd": bool(t.has_dmd),
            "dmd_visible": bool(t.dmd_visible),
            "has_colorization": bool(t.has_colorization),
            "colorization_kind": t.colorization_kind,
            "b2s_has_3rd_dmd": bool(t.b2s_has_3rd_dmd),
            "b2s_can_overlay": bool(t.b2s_can_overlay),
            "b2s_self_contained": bool(t.b2s_self_contained),
            "b2s_duplicate_bg_dmd": bool(t.b2s_duplicate_bg_dmd),
            "b2s_has_backglass_scores": bool(t.b2s_has_backglass_scores),
            "scoreview_mode": t.scoreview_mode,
            "nix_has_dmd": t.nix_has_dmd,
            "nix_bg_source": t.nix_bg_source,
            "pup_off_mode": t.pup_off_mode,
            "pup_off_supported": bool(t.pup_off_supported),
            "b2s_fallback_capable": bool(t.b2s_fallback_capable),
            "ini_priorities": dict(t.ini_priorities),
            "b2s_overlay_state": t.b2s_overlay_state,
            "b2s_is_pro": bool(t.b2s_is_pro),
            "b2s_needs_pro_ini_sync": bool(t.b2s_needs_pro_ini_sync),
            "has_nix": bool(t.has_nix),
            "has_info": bool(t.has_info),
            "has_pac_only": bool(t.has_pac_only),
            "pac_count": len(t.pac_files),
            "long_path_count": int(t.long_path_count),
            "max_path_len": int(t.max_path_len),
            "media_count": int(t.media_count),
            "bg_media_kind": t.bg_media_kind,
            "bg_media_source": t.bg_media_source,
            "in_popper_109": t.in_popper_109,
            "needs_attention": bool(t.needs_attention),
            "attention_reason": t.attention_reason,
            "fix_details": list(t.fix_details),
            "notes": list(t.notes),
            "dmd_targets": dict(t.dmd_targets),
            "scoreview_preview": dict(t.scoreview_preview) if t.scoreview_preview else None,
            "vpx_info": dict(t.vpx_info),
            "info_meta": dict(t.info_meta),
            "vps_status": dict(t.vps_status),
        }

    def _manage109_summary(
        self,
        dest: Path,
        tables: list[core.Table109Status],
        ctx: core.Manage109Context,
        ini_check: core.Vpx109IniCheckResult | None = None,
        scan_stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        counts: dict[str, int] = {
            "total": len(tables),
            "pup_video": 0,
            "nix": 0,
            "nix_nodmd": 0,
            "plain_dmd": 0,
            "global_default_dmd": 0,
            "global_default_nodmd": 0,
            "b2s_overlay": 0,
            "b2s_native": 0,
            "b2s_needs_overlay": 0,
            "pup_real": 0,
            "plain": 0,
            "no_dmd": 0,
            "needs_attention": 0,
            "not_in_popper": 0,
            "pac_only": 0,
            "vps_updates": 0,
            "vps_alt_newer": 0,
            "vps_unlinked": 0,
        }
        for t in tables:
            key = t.scoreview_mode.replace("-", "_")
            if key in counts:
                counts[key] += 1
            if not t.has_dmd:
                counts["no_dmd"] += 1
            if t.needs_attention:
                counts["needs_attention"] += 1
            if t.in_popper_109 is False:
                counts["not_in_popper"] += 1
            if t.has_pac_only:
                counts["pac_only"] += 1
            vps_st = t.vps_status or {}
            if vps_st.get("matched_update_available"):
                counts["vps_updates"] += 1
            if vps_st.get("alt_newer_available"):
                counts["vps_alt_newer"] += 1
            if not vps_st.get("linked"):
                counts["vps_unlinked"] += 1
        with self.lock:
            resolved_pk, resolved_pk_src = self._resolve_pac_key_locked(dest_override=dest)
        ext_kind, ext_path = _installer.find_archive_extractor()
        popper_db = ctx.popper_db_path or self._resolved_popper_db()
        dl_dir = self._resolve_downloads_dir()
        rom_dir = self._resolve_central_rom_dir()
        resolved_exe, resolved_exe_src = self._resolved_vpx109_exe(dest)
        popper_gamename_repair_count = 0
        if popper_db is not None and popper_db.is_file():
            try:
                rep_plan = core.plan_repair_popper_109_gamenames(
                    popper_db,
                    dest,
                    popper_media=ctx.popper_media_path,
                )
                popper_gamename_repair_count = int(rep_plan.get("mismatch_count") or 0)
            except Exception:
                popper_gamename_repair_count = 0
        return {
            "dest_tables": str(dest),
            "cabinet_profile": ctx.cabinet_profile,
            "pup_off_fallback": bool(ctx.pup_off_fallback),
            "default_cutout": list(ctx.default_cutout),
            "nixie_defaults": ctx.nixie_defaults.to_dict() if ctx.nixie_defaults is not None else None,
            "tables": [self._serialize_manage109_table(t) for t in tables],
            "counts": counts,
            "has_ffmpeg": bool(ctx.ffmpeg),
            "has_pac_converter": core.find_pac_converter() is not None,
            "has_pac_key": bool(resolved_pk),
            "pac_key_source": resolved_pk_src,
            "vpx109_exe": str(resolved_exe) if resolved_exe else "",
            "vpx109_exe_source": resolved_exe_src,
            "dmd_presets": core.collect_cabinet_dmd_presets(tables, ctx),
            "vpx109_ini_check": core.vpx109_ini_check_to_dict(ini_check) if ini_check is not None else None,
            "vps_cache": self.get_vps_status(dest_tables=dest),
            "extractor": {"kind": ext_kind, "path": ext_path},
            "downloads_dir": str(dl_dir),
            "central_rom_dir": str(rom_dir) if rom_dir is not None else "",
            "has_popper_db": bool(popper_db is not None and popper_db.is_file()),
            "popper_playlists": core.list_popper_playlists(popper_db),
            "popper_gamename_repair_count": popper_gamename_repair_count,
            "scan_stats": dict(scan_stats) if scan_stats is not None else None,
        }

    def _prepare_manage109_scan(
        self,
        *,
        dest_tables: str | None = None,
        popper_media: str | None = None,
        popper_db: str | None = None,
        dmd_origin: str | None = None,
        cabinet_profile: str | None = None,
    ) -> tuple[Path, str, str, str, str, str, Path | None, str]:
        with self.lock:
            dest_raw = (dest_tables if dest_tables is not None else self.paths.get("dest_tables", "")).strip()
            media_raw = (
                popper_media
                if popper_media is not None
                else (self.paths.get("popper_media") or self.paths.get("source_popper_media") or "")
            ).strip()
            db_raw = (
                popper_db
                if popper_db is not None
                else (self.paths.get("popper_db") or self.paths.get("source_popper_db") or "")
            ).strip()
            vpx_raw = (self.paths.get("source_vpx") or "").strip()
            pup_raw = (self.paths.get("pupvideos") or self.paths.get("source_pupvideos") or "").strip()
            origin_raw = (dmd_origin if dmd_origin is not None else str(self.options.get("dmd_origin") or "")).strip()
            prof = core.normalize_cabinet_profile(
                cabinet_profile if cabinet_profile is not None else str(self.options.get("cabinet_profile", "3-screen"))
            )
            if cabinet_profile is not None:
                self.options["cabinet_profile"] = prof
            if dest_tables is not None and dest_raw:
                self.paths["dest_tables"] = dest_raw
            if popper_media is not None:
                self.paths["popper_media"] = media_raw
                if media_raw and not self.paths.get("source_popper_media"):
                    self.paths["source_popper_media"] = media_raw
            if popper_db is not None:
                self.paths["popper_db"] = db_raw
                if db_raw and not self.paths.get("source_popper_db"):
                    self.paths["source_popper_db"] = db_raw
            scan_root_p = Path(self.scan_root) if self.scan_root else None

        if not dest_raw:
            raise ValueError("Set a VPX 10.9 Tables folder before scanning.")
        dest = Path(dest_raw)
        if not dest.is_dir():
            raise ValueError(f"VPX 10.9 Tables folder does not exist: {dest}")
        return dest, media_raw, db_raw, vpx_raw, pup_raw, origin_raw, scan_root_p, prof

    def _run_manage109_scan_core(
        self,
        dest: Path,
        media_raw: str,
        db_raw: str,
        vpx_raw: str,
        pup_raw: str,
        origin_raw: str,
        scan_root_p: Path | None,
        prof: str,
        *,
        progress_cb: Any = None,
        cancel_check: Any = None,
        force_full: bool = False,
        cached_only: bool = False,
    ) -> dict[str, Any] | None:
        with self.lock:
            opts_snap = dict(self.options)
        dmd_orig = core.parse_dmd_origin(origin_raw) if origin_raw else None
        def_dmd_raw = str(opts_snap.get("default_dmd_bg") or "").strip()
        def_nodmd_raw = str(opts_snap.get("default_nodmd_bg") or "").strip()
        nlf_raw = str(opts_snap.get("nixie_layout_folder") or "").strip()
        ctx = core.build_manage109_context(
            dest,
            popper_media=Path(media_raw) if media_raw else None,
            popper_db=Path(db_raw) if db_raw else None,
            source_vpx=Path(vpx_raw) if vpx_raw else None,
            pup_root=Path(pup_raw) if pup_raw else None,
            scan_root=scan_root_p,
            dmd_origin=dmd_orig,
            cabinet_profile=prof,
            pup_off_fallback=bool(opts_snap.get("pup_off_fallback", prof != "desktop")),
            default_dmd_bg=Path(def_dmd_raw) if def_dmd_raw else None,
            default_nodmd_bg=Path(def_nodmd_raw) if def_nodmd_raw else None,
            default_dmd_rect=core.parse_rect_4(opts_snap.get("default_dmd_rect")),
            nixie_layout_folder=Path(nlf_raw) if nlf_raw else None,
            skip_media_index=cached_only,
        )
        scan_stats: dict[str, Any] = {}
        if cached_only:
            tables = core.load_cached_109_tables(dest, ctx)
            if not tables:
                return {"loaded": False, "dest_tables": str(dest)}
            scan_stats = {
                "total": len(tables),
                "cached": len(tables),
                "scanned": 0,
                "force_full": False,
                "from_cache_only": True,
            }
        else:
            raw_stats: dict[str, int] = {}
            tables = core.scan_109_tables(
                dest,
                ctx,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
                force_full=force_full,
                stats_out=raw_stats,
            )
            if cancel_check is not None and cancel_check():
                return None
            scan_stats = {
                "total": int(raw_stats.get("total", len(tables))),
                "cached": int(raw_stats.get("cached", 0)),
                "scanned": int(raw_stats.get("scanned", len(tables))),
                "force_full": bool(force_full),
                "from_cache_only": False,
            }
        ini_check: core.Vpx109IniCheckResult | None = None
        try:
            dof_chk = self.last_dof_check
            if dof_chk is None and prof != "desktop":
                try:
                    dof_chk = core.inspect_dof_config(
                        Path(vpx_raw) if vpx_raw else dest.parent,
                        scan_root=scan_root_p,
                    )
                except Exception:
                    dof_chk = None
            ini_path = core.find_vpx109_ini(dest_tables=dest)
            _sv_orig, disp_ids = core.load_vpx109_display_origins(dest)
            nlf_for_check = (
                ctx.nixie_layout_folder
                if (
                    prof != "desktop"
                    and ctx.nixie_defaults is not None
                    and (ctx.nixie_defaults.has_dmd_default or ctx.nixie_defaults.has_nodmd_default or def_dmd_raw or def_nodmd_raw)
                )
                else None
            )
            exe_path, _ = self._resolved_vpx109_exe(dest)
            ini_check = core.inspect_vpx109_ini(
                ini_path,
                dest_tables=dest,
                dof_check=dof_chk,
                default_dmd_monitor=ctx.dmd_mon,
                display_ids_by_origin=disp_ids,
                off_cabinet=(sys.platform != "win32") or bool(scan_root_p),
                cabinet_profile=prof,
                nixie_layout_folder=nlf_for_check,
                vpx109_exe=exe_path,
                has_b2spro_tables=any(getattr(t, "b2s_is_pro", False) for t in tables),
            )
        except Exception:
            ini_check = None

        with self.lock:
            self.manage109_ctx = ctx
            self.manage109_tables = tables
            if ini_check is not None:
                self.last_vpx109_ini_check = ini_check
                self.last_dest = dest

        summary = self._manage109_summary(dest, tables, ctx, ini_check, scan_stats=scan_stats)
        if cached_only:
            summary["loaded"] = True
        return summary

    def manage109_scan(
        self,
        *,
        dest_tables: str | None = None,
        popper_media: str | None = None,
        popper_db: str | None = None,
        dmd_origin: str | None = None,
        cabinet_profile: str | None = None,
        force_full: bool = False,
        cached_only: bool = False,
    ) -> dict[str, Any]:
        """Scan ``10.9/Tables`` directly (no 10.8 source tables required)."""
        params = self._prepare_manage109_scan(
            dest_tables=dest_tables,
            popper_media=popper_media,
            popper_db=popper_db,
            dmd_origin=dmd_origin,
            cabinet_profile=cabinet_profile,
        )
        summary = self._run_manage109_scan_core(*params, force_full=force_full, cached_only=cached_only)
        assert summary is not None
        return summary

    def start_manage109_scan(
        self,
        *,
        dest_tables: str | None = None,
        popper_media: str | None = None,
        popper_db: str | None = None,
        dmd_origin: str | None = None,
        cabinet_profile: str | None = None,
        force_full: bool = False,
    ) -> dict[str, Any]:
        """Start an asynchronous Manage 10.9 table scan with live job progress."""
        params = self._prepare_manage109_scan(
            dest_tables=dest_tables,
            popper_media=popper_media,
            popper_db=popper_db,
            dmd_origin=dmd_origin,
            cabinet_profile=cabinet_profile,
        )
        with self.lock:
            if self.job["status"] == "running":
                raise ValueError("Another scan or migration job is already running.")
            self.cancel_event.clear()
            self._job_counter += 1
            job_id = self._job_counter
            self.job = {
                "id": job_id,
                "kind": "manage109_scan",
                "status": "running",
                "current": 0,
                "total": 0,
                "current_item": "Discovering 10.9 table folders...",
                "message": "Running full VPX 10.9 rescan..." if force_full else "Scanning VPX 10.9 tables...",
                "error": "",
                "result": None,
            }

        thread = threading.Thread(
            target=self._run_manage109_scan_worker,
            args=(job_id, params, force_full),
            daemon=True,
        )
        thread.start()
        return {"job": dict(self.job)}

    def _run_manage109_scan_worker(
        self,
        job_id: int,
        params: tuple[Path, str, str, str, str, str, Path | None, str],
        force_full: bool = False,
    ) -> None:
        dest = params[0]

        def _on_progress(idx: int, total: int, stem: str) -> None:
            with self.lock:
                self.job["current"] = idx
                self.job["total"] = total
                self.job["current_item"] = stem
                self.job["message"] = f"Scanning 10.9 table {idx} of {total}..."

        try:
            summary = self._run_manage109_scan_core(
                *params,
                progress_cb=_on_progress,
                cancel_check=self.cancel_event.is_set,
                force_full=force_full,
            )
            if self.cancel_event.is_set() or summary is None:
                with self.lock:
                    self.job["status"] = "cancelled"
                    self.job["current_item"] = ""
                    self.job["message"] = "10.9 scan cancelled."
                return
            total_found = int((summary.get("counts") or {}).get("total", 0))
            st = summary.get("scan_stats") or {}
            cached_n = int(st.get("cached", 0))
            scanned_n = int(st.get("scanned", total_found))
            if force_full:
                msg = f"Full rescan complete: {total_found} table(s) in {dest}."
            elif cached_n > 0:
                msg = f"Scanned {total_found} table(s) ({scanned_n} updated, {cached_n} cached)."
            else:
                msg = f"Scanned {total_found} table(s) in {dest}."
            with self.lock:
                self.job["status"] = "done"
                self.job["current"] = total_found
                self.job["total"] = total_found
                self.job["current_item"] = ""
                self.job["result"] = summary
                self.job["message"] = msg
        except Exception as exc:
            traceback.print_exc()
            with self.lock:
                self.job["status"] = "error"
                self.job["error"] = str(exc)
                self.job["message"] = f"10.9 scan failed: {exc}"

    def _refresh_manage109_tables(
        self,
        ctx: core.Manage109Context,
        *,
        stems: Sequence[str] | None = None,
    ) -> list[core.Table109Status]:
        """Incrementally rescan only changed 10.9 table stems (falling back to full scan when empty)."""
        clean_stems = [s for s in (stems or ()) if s]
        with self.lock:
            existing = list(self.manage109_tables)
        if clean_stems and existing:
            updated = core.scan_109_tables(ctx.dest_tables, ctx, only=clean_stems)
            by_key = {t.stem.casefold(): t for t in updated}
            merged: list[core.Table109Status] = []
            seen: set[str] = set()
            for old in existing:
                k = old.stem.casefold()
                if k in by_key:
                    merged.append(by_key[k])
                    seen.add(k)
                else:
                    merged.append(old)
            for k, t in by_key.items():
                if k not in seen:
                    merged.append(t)
            with self.lock:
                self.manage109_tables = merged
            return merged
        fresh = core.scan_109_tables(ctx.dest_tables, ctx)
        with self.lock:
            self.manage109_tables = fresh
        return fresh

    def manage109_display(
        self,
        *,
        fulldmd_mode: str = "pup-video",
        stems: list[str] | None = None,
        overrides: dict[str, str] | None = None,
        pup_off_fallback: bool | None = None,
        fallback_overrides: dict[str, str] | None = None,
        dmd_overrides: dict[str, str] | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Preview or apply FullDMD / ScoreView / PuP-Off fallback / 3-screen B2S / PuP-Pack display actions."""
        with self.lock:
            ctx = self.manage109_ctx
            tables = list(self.manage109_tables)
        if ctx is None:
            raise ValueError("Scan your 10.9 Tables folder first.")

        ext_modes = {"global-default", "plain-dmd", "blank-nodmd", "b2s-overlay", "b2s-native"}

        def _norm_m(raw: str) -> str:
            low = (raw or "").strip().casefold()
            return low if low in ext_modes else core.normalize_fulldmd_mode(low)

        mode = _norm_m(fulldmd_mode)
        clean_overrides = (
            {str(k): _norm_m(str(v)) for k, v in overrides.items() if str(k).strip()}
            if isinstance(overrides, dict) and overrides
            else None
        )
        clean_fb = (
            {str(k): str(v).strip().casefold() for k, v in fallback_overrides.items() if str(k).strip()}
            if isinstance(fallback_overrides, dict) and fallback_overrides
            else None
        )
        clean_dmd_ov = (
            {
                str(k): str(v).strip().casefold()
                for k, v in dmd_overrides.items()
                if str(k).strip() and str(v).strip().casefold() in {"show", "hide"}
            }
            if isinstance(dmd_overrides, dict) and dmd_overrides
            else None
        )
        plans = core.plan_109_display_actions(
            tables,
            ctx,
            fulldmd_mode=mode,
            stems=stems or (),
            mode_overrides=clean_overrides,
            pup_off_fallback=pup_off_fallback,
            fallback_overrides=clean_fb,
            dmd_overrides=clean_dmd_ov,
        )
        res = core.execute_109_plans(plans, dry_run=dry_run)
        payload: dict[str, Any] = {
            "fulldmd_mode": mode,
            "overrides": clean_overrides or {},
            "fallback_overrides": clean_fb or {},
            "dmd_overrides": clean_dmd_ov or {},
            "result": res,
        }
        if not dry_run:
            touched = [p.stem for p in plans]
            fresh = self._refresh_manage109_tables(ctx, stems=touched or stems)
            payload["scan"] = self._manage109_summary(ctx.dest_tables, fresh, ctx, self.last_vpx109_ini_check)
        return payload

    def manage109_save_global_defaults(
        self,
        *,
        default_dmd_bg: str | None = None,
        default_nodmd_bg: str | None = None,
        dmd_rect: list[int] | None = None,
        nixie_layout_folder: str | None = None,
        pup_off_fallback: bool | None = None,
        keep_existing_dmd_image: bool = False,
        keep_existing_nodmd_image: bool = False,
        update_vpx109_ini: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Save centralized ``[Plugin.Nixie] LayoutFolder`` global defaults & sync ``VPinballX.ini``."""
        with self.lock:
            ctx = self.manage109_ctx
            dest_raw = (self.paths.get("dest_tables") or "").strip()
            if pup_off_fallback is not None:
                self.options["pup_off_fallback"] = bool(pup_off_fallback)
            if default_dmd_bg is not None:
                self.options["default_dmd_bg"] = default_dmd_bg.strip()
            if default_nodmd_bg is not None:
                self.options["default_nodmd_bg"] = default_nodmd_bg.strip()
            if nixie_layout_folder is not None:
                self.options["nixie_layout_folder"] = nixie_layout_folder.strip()
            parsed_rect = core.parse_rect_4(dmd_rect) if dmd_rect is not None else None
            if parsed_rect is not None:
                self.options["default_dmd_rect"] = core.format_rect_4(parsed_rect)
            opts_snap = dict(self.options)

        dest = ctx.dest_tables if ctx is not None else (Path(dest_raw) if dest_raw else None)
        if dest is None:
            raise ValueError("Configure your VPX 10.9 Tables folder first.")
        if ctx is None:
            ctx = core.build_manage109_context(
                dest,
                cabinet_profile=str(opts_snap.get("cabinet_profile", "3-screen")),
                pup_off_fallback=bool(opts_snap.get("pup_off_fallback", True)),
            )

        dmd_str = (default_dmd_bg if default_dmd_bg is not None else str(opts_snap.get("default_dmd_bg") or "")).strip()
        nodmd_str = (default_nodmd_bg if default_nodmd_bg is not None else str(opts_snap.get("default_nodmd_bg") or "")).strip()
        nlf_str = (nixie_layout_folder if nixie_layout_folder is not None else str(opts_snap.get("nixie_layout_folder") or "")).strip()
        prev_dmd_active = bool(ctx.nixie_defaults and ctx.nixie_defaults.has_dmd_default and ctx.nixie_defaults.ini_matches)
        with self.lock:
            cached_tables = list(self.manage109_tables) if self.manage109_tables else None

        res = core.manage_109_save_global_defaults_action(
            dest,
            ctx,
            default_dmd_bg=Path(dmd_str) if dmd_str else None,
            default_nodmd_bg=Path(nodmd_str) if nodmd_str else None,
            dmd_rect=parsed_rect,
            layout_folder=Path(nlf_str) if nlf_str else None,
            keep_existing_dmd_image=bool(keep_existing_dmd_image),
            keep_existing_nodmd_image=bool(keep_existing_nodmd_image),
            update_vpx109_ini=bool(update_vpx109_ini),
            existing_tables=cached_tables,
            dry_run=bool(dry_run),
        )
        if not dry_run:
            # Refresh context + incrementally update affected tables (instant when only DMD rect changed)
            ctx.pup_off_fallback = bool(opts_snap.get("pup_off_fallback", True)) and ctx.cabinet_profile != "desktop"
            ctx.default_dmd_bg = Path(dmd_str) if dmd_str else None
            ctx.default_nodmd_bg = Path(nodmd_str) if nodmd_str else None
            ctx.default_dmd_rect = parsed_rect or ctx.default_dmd_rect
            ctx.nixie_layout_folder = Path(res["layout_folder"])
            ctx.nixie_defaults = core.inspect_nixie_layout_folder(
                ctx.nixie_layout_folder,
                vpx109_ini_path=ctx.vpx109_ini_path,
                builtin_source_dir=core.find_vpx109_builtin_nixie_layouts(dest),
            )
            new_dmd_active = bool(ctx.nixie_defaults.has_dmd_default and ctx.nixie_defaults.ini_matches)
            if res.get("ini_updated") and ctx.vpx109_ini_path is not None and ctx.vpx109_ini_path.is_file():
                try:
                    exe_path, _ = self._resolved_vpx109_exe(dest)
                    with self.lock:
                        has_b2spro = any(getattr(t, "b2s_is_pro", False) for t in self.manage109_tables)
                    self.last_vpx109_ini_check = core.inspect_vpx109_ini(
                        ctx.vpx109_ini_path,
                        dest_tables=dest,
                        dof_check=self.last_dof_check,
                        cabinet_profile=ctx.cabinet_profile,
                        nixie_layout_folder=ctx.nixie_layout_folder if ctx.nixie_defaults.has_dmd_default else None,
                        vpx109_exe=exe_path,
                        has_b2spro_tables=has_b2spro,
                    )
                except Exception:
                    pass
            try:
                core.save_last_scan_options(dest, opts_snap)
            except OSError:
                pass
            if self.manage109_ctx is not None:
                nodmd_touched = list(res.get("nodmd_tables_synced") or [])
                if prev_dmd_active != new_dmd_active:
                    fresh = self._refresh_manage109_tables(ctx)
                elif nodmd_touched:
                    fresh = self._refresh_manage109_tables(ctx, stems=nodmd_touched)
                else:
                    with self.lock:
                        fresh = list(self.manage109_tables)
                with self.lock:
                    self.manage109_ctx = ctx
                res["scan"] = self._manage109_summary(dest, fresh, ctx, self.last_vpx109_ini_check)
        res["options"] = opts_snap
        return res

    def get_default_bg_preview(
        self, kind: str, *, path_override: str = ""
    ) -> dict[str, Any] | None:
        """Stream a preview image (or extracted video frame) for Default With-DMD / Without-DMD."""
        k = (kind or "").strip().casefold()
        if k not in {"dmd", "nodmd"}:
            return None
        with self.lock:
            ctx = self.manage109_ctx
            opts = dict(self.options)
            dest_raw = (self.paths.get("dest_tables") or "").strip()
            vpx_raw = (self.paths.get("source_vpx") or "").strip()
            pup_raw = (self.paths.get("pupvideos") or self.paths.get("source_pupvideos") or "").strip()
            media_raw = (self.paths.get("popper_media") or self.paths.get("source_popper_media") or "").strip()

        opt_key = "default_dmd_bg" if k == "dmd" else "default_nodmd_bg"
        candidate_str = (path_override or "").strip() or str(opts.get(opt_key) or "").strip()
        cand: Path | None = Path(candidate_str) if candidate_str else None

        # Fall back to the staged image already inside centralized LayoutFolder
        if (cand is None or not cand.is_file()) and ctx is not None and ctx.nixie_defaults is not None:
            staged = ctx.nixie_defaults.dmd_image_path if k == "dmd" else ctx.nixie_defaults.nodmd_image_path
            if staged and Path(staged).is_file():
                cand = Path(staged)
        if (cand is None or not cand.is_file()) and dest_raw:
            dest_p = Path(dest_raw)
            nlf = core.resolve_nixie_layout_folder(
                dest_p, explicit_folder=str(opts.get("nixie_layout_folder") or "").strip() or None
            )
            st = core.inspect_nixie_layout_folder(nlf)
            staged = st.dmd_image_path if k == "dmd" else st.nodmd_image_path
            if staged and Path(staged).is_file():
                cand = Path(staged)

        if cand is None or not cand.is_file():
            return None
        suf = cand.suffix.casefold()
        if suf in core.NIX_IMAGE_EXT:
            mime_map = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
            }
            return {"file": cand, "mime": mime_map.get(suf, "image/png"), "label": cand.name}
        if suf in core.NIX_VIDEO_EXT:
            ffmpeg = (ctx.ffmpeg if ctx is not None else None) or core.find_ffmpeg(
                pup_root=Path(pup_raw) if pup_raw else None,
                media_root=Path(media_raw) if media_raw else None,
                vpx_root=Path(vpx_raw) if vpx_raw else None,
            )
            if ffmpeg:
                frame = core.extract_video_frame_bytes(ffmpeg, cand)
                if frame:
                    return {"bytes": frame, "mime": "image/png", "label": cand.name}
        return None

    def manage109_b2s_overlays(
        self,
        *,
        action: str = "reapply",
        stems: list[str] | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Preview or apply 3-screen B2S ScoreView overlay reapply/remove on 10.9 tables."""
        if action not in {"reapply", "remove"}:
            raise ValueError("action must be 'reapply' or 'remove'.")
        with self.lock:
            ctx = self.manage109_ctx
        if ctx is None:
            raise ValueError("Scan your 10.9 Tables folder first.")

        res = core.manage_109_b2s_overlays_action(
            ctx.dest_tables,
            action,
            ctx=ctx,
            stems=stems or (),
            dry_run=dry_run,
        )
        payload: dict[str, Any] = {"action": action, "dry_run": dry_run, "result": res}
        if not dry_run:
            fresh = self._refresh_manage109_tables(ctx, stems=stems)
            payload["scan"] = self._manage109_summary(ctx.dest_tables, fresh, ctx, self.last_vpx109_ini_check)
        return payload

    def manage109_sync_b2spro_inis(
        self,
        *,
        stems: list[str] | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Preview or mirror per-table ``[Plugin.B2S]`` keys into ``[Plugin.B2SPro]``."""

        with self.lock:
            ctx = self.manage109_ctx
        dest = ctx.dest_tables if ctx is not None else self._resolve_active_dest_tables()
        if not dest.is_dir():
            raise ValueError("Scan your 10.9 Tables folder first.")
        clean_stems = [str(s) for s in (stems or ()) if str(s).strip()]
        res = core.sync_b2spro_table_inis(
            dest,
            stems=clean_stems,
            dry_run=bool(dry_run),
        )
        payload: dict[str, Any] = {"dry_run": bool(dry_run), "result": res}
        if not dry_run and ctx is not None:
            fresh = self._refresh_manage109_tables(ctx, stems=clean_stems or None)
            payload["scan"] = self._manage109_summary(ctx.dest_tables, fresh, ctx, self.last_vpx109_ini_check)
        return payload

    def manage109_sync_media(
        self,
        *,
        stems: list[str] | None = None,
        update_media: bool = False,
        skip_menu_media: bool = False,
        dry_run: bool = True,
        title_sort_style: str | None = None,
        hardlink_media: bool | None = None,
    ) -> dict[str, Any]:
        """Preview or apply Popper media & ``.info`` sync on selected (or all) 10.9 tables."""
        with self.lock:
            ctx = self.manage109_ctx
            paths_copy = dict(self.paths)
            opts_copy = dict(self.options)
        if ctx is None:
            raise ValueError("Scan your 10.9 Tables folder first.")

        eff_title_style = (
            str(title_sort_style).strip().lower()
            if title_sort_style is not None and str(title_sort_style).strip()
            else str(opts_copy.get("title_sort_style", "preserve") or "preserve").strip().lower()
        ) or "preserve"
        eff_hardlink_media = (
            bool(hardlink_media)
            if hardlink_media is not None
            else bool(opts_copy.get("hardlink_media", False))
        )
        paths_copy["dest_tables"] = str(ctx.dest_tables)
        opts_copy["copy_media"] = True
        opts_copy["hardlink_media"] = eff_hardlink_media
        opts_copy["update_media"] = bool(update_media)
        opts_copy["skip_menu_media"] = bool(skip_menu_media)
        opts_copy["title_sort_style"] = eff_title_style
        args = self._build_args(paths_copy, opts_copy, media_only=True, execute=not dry_run)
        cabinet = core.Cabinet.open(args)
        popper_db_p = self._resolved_popper_db()
        popper_games = core.load_popper_games(popper_db_p, prefer_109=True) if popper_db_p else {}

        plan_kwargs: dict[str, Any] = {"update_media": bool(update_media)}
        try:
            sig = inspect.signature(core.plan_media_only)
            if "title_sort_style" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                plan_kwargs["title_sort_style"] = eff_title_style
        except (TypeError, ValueError):
            pass

        stem_filter = {s.casefold() for s in (stems or []) if s}
        plans: list[core.TablePlan] = []
        for table_dir, vpx in core.discover_dest_tables(ctx.dest_tables):
            if stem_filter and vpx.stem.casefold() not in stem_filter:
                continue
            plan = core.plan_media_only(table_dir, vpx, cabinet, popper_games, **plan_kwargs)
            if plan.transfers:
                plans.append(plan)

        res = core.execute_109_plans(plans, dry_run=dry_run)
        payload: dict[str, Any] = {"dry_run": dry_run, "result": res}
        if not dry_run:
            touched = [p.stem for p in plans]
            fresh = self._refresh_manage109_tables(ctx, stems=touched or stems)
            payload["scan"] = self._manage109_summary(ctx.dest_tables, fresh, ctx, self.last_vpx109_ini_check)
        return payload

    def manage109_convert_pac(
        self,
        *,
        pac_key: str | None = None,
        stems: list[str] | None = None,
        remove_pac: bool = False,
        save_vni_key: bool = False,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Preview or apply in-place ``.pac`` -> ``.pal`` + ``.vni`` conversion in 10.9 tables."""
        with self.lock:
            ctx = self.manage109_ctx
        if ctx is None:
            raise ValueError("Scan your 10.9 Tables folder first.")

        with self.lock:
            resolved_key, _src = self._resolve_pac_key_locked(pac_key, dest_override=ctx.dest_tables)
        if not resolved_key:
            raise ValueError(
                "Enter your 32-character hex PAC key (vni.key) before converting .pac files."
            )
        if pac_key and pac_key.strip():
            with self.lock:
                self.pac_key = resolved_key

        res = core.manage_109_convert_pac_action(
            ctx.dest_tables,
            resolved_key,
            stems=stems or (),
            remove_pac=bool(remove_pac),
            dry_run=dry_run,
        )
        payload: dict[str, Any] = {"dry_run": dry_run, "result": res}
        if not dry_run:
            if save_vni_key and resolved_key and not (ctx.dest_tables.parent / "vni.key").is_file():
                try:
                    core.save_pac_key_to_vpx109_root(ctx.dest_tables, resolved_key)
                    payload["vni_key_saved"] = True
                except (OSError, ValueError):
                    pass
            fresh = self._refresh_manage109_tables(ctx, stems=stems)
            payload["scan"] = self._manage109_summary(ctx.dest_tables, fresh, ctx, self.last_vpx109_ini_check)
        return payload

    def manage109_update_dmd_position(
        self,
        *,
        stem: str,
        target: str,
        x: int,
        y: int,
        w: int,
        h: int,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Preview or apply a per-table ScoreView DMD position update (``nix``, ``b2s``, or ``pup``)."""
        with self.lock:
            ctx = self.manage109_ctx
        if ctx is None:
            raise ValueError("Scan your 10.9 Tables folder first.")
        res = core.manage_109_update_dmd_position_action(
            ctx.dest_tables,
            ctx,
            stem,
            target,
            (int(x), int(y), int(w), int(h)),
            dry_run=dry_run,
        )
        payload: dict[str, Any] = {"dry_run": dry_run, "result": res}
        if not dry_run:
            fresh = self._refresh_manage109_tables(ctx, stems=[stem])
            payload["scan"] = self._manage109_summary(ctx.dest_tables, fresh, ctx, self.last_vpx109_ini_check)
        return payload

    def get_manage109_dmd_preview(
        self, stem: str, target: str, *, force_frame: bool = False
    ) -> dict[str, Any] | None:
        """Resolve preview bytes or file path for a scanned 10.9 table's ``nix``/``b2s``/``pup`` target."""
        with self.lock:
            ctx = self.manage109_ctx
            tbl = next(
                (t for t in self.manage109_tables if t.stem.casefold() == stem.casefold()),
                None,
            )
        if ctx is None or tbl is None:
            return None
        desc = core.resolve_109_dmd_preview_media(tbl, target)
        if desc is None:
            return None
        kind = desc["kind"]
        path: Path = desc["path"]
        try:
            st = path.stat()
        except OSError:
            return None

        if kind == "image_file":
            return {"file": path, "mime": str(desc["mime"]), "label": str(desc.get("label") or path.name)}

        if kind == "b2s_image":
            ckey = (str(path.resolve()), int(st.st_mtime_ns), int(st.st_size), "b2s")
            with self.lock:
                cached = self._preview_cache.get(ckey)
            if cached is not None:
                return {"bytes": cached[0], "mime": cached[1], "label": str(desc.get("label") or path.name)}
            extracted = core.extract_directb2s_dmd_image(path)
            if extracted is None:
                return None
            raw_bytes, mime = extracted
            with self.lock:
                if len(self._preview_cache) >= 8:
                    self._preview_cache.pop(next(iter(self._preview_cache)))
                self._preview_cache[ckey] = (raw_bytes, mime)
            return {"bytes": raw_bytes, "mime": mime, "label": str(desc.get("label") or path.name)}

        if kind == "video_file":
            if force_frame:
                if ctx.ffmpeg:
                    ckey = (str(path.resolve()), int(st.st_mtime_ns), int(st.st_size), "frame")
                    with self.lock:
                        cached = self._preview_cache.get(ckey)
                    if cached is not None:
                        return {"bytes": cached[0], "mime": cached[1], "label": path.name}
                    frame_png = core.extract_video_frame_bytes(ctx.ffmpeg, path)
                    if frame_png:
                        with self.lock:
                            if len(self._preview_cache) >= 8:
                                self._preview_cache.pop(next(iter(self._preview_cache)))
                            self._preview_cache[ckey] = (frame_png, "image/png")
                        return {"bytes": frame_png, "mime": "image/png", "label": path.name}
                fb = desc.get("fallback_image")
                if isinstance(fb, Path) and fb.is_file():
                    return {"file": fb, "mime": "image/png", "label": fb.name}
                return None
            return {"file": path, "mime": str(desc["mime"]), "label": str(desc.get("label") or path.name)}
        return None

    def manage109_custom_dmd_preset(
        self,
        *,
        action: str,
        label: str = "",
        scope: str = "scoreview",
        canvas: list[int] | None = None,
        rect: list[int] | None = None,
        preset_id: str = "",
    ) -> dict[str, Any]:
        """Save or delete a user-defined custom DMD preset in ``migration_state.json``."""
        with self.lock:
            ctx = self.manage109_ctx
            tables = list(self.manage109_tables)
        if ctx is None:
            raise ValueError("Scan your 10.9 Tables folder first.")
        act = (action or "").strip().casefold()
        existing = core.load_custom_dmd_presets(ctx.dest_tables)
        if act == "save":
            clean_lbl = label.strip()
            if not clean_lbl:
                raise ValueError("Enter a preset name.")
            if not (isinstance(rect, list) and len(rect) == 4):
                raise ValueError("rect must have 4 integers [x, y, w, h].")
            rx, ry, rw, rh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
            if rx < 0 or ry < 0 or rw <= 0 or rh <= 0:
                raise ValueError("DMD coordinates must satisfy X >= 0, Y >= 0, W > 0, H > 0.")
            if isinstance(canvas, list) and len(canvas) == 2 and int(canvas[0]) > 0 and int(canvas[1]) > 0:
                cw, ch = int(canvas[0]), int(canvas[1])
            else:
                cw, ch = ctx.default_cutout[0], ctx.default_cutout[1]
            sc = scope.strip().casefold()
            if sc not in {"scoreview", "b2s"}:
                sc = "scoreview"
            norm = [
                round(rx / float(cw), 4),
                round(ry / float(ch), 4),
                round(rw / float(cw), 4),
                round(rh / float(ch), 4),
            ]
            # Overwrite existing preset with same label+scope, else append
            updated = False
            for item in existing:
                if item["label"].casefold() == clean_lbl.casefold() and item["scope"] == sc:
                    item["label"] = clean_lbl
                    item["canvas"] = [cw, ch]
                    item["rect"] = [rx, ry, rw, rh]
                    item["norm"] = norm
                    updated = True
                    break
            if not updated:
                used_ids = {str(it.get("id") or "") for it in existing}
                n = len(existing) + 1
                while f"custom-{n}" in used_ids:
                    n += 1
                existing.append(
                    {
                        "id": f"custom-{n}",
                        "label": clean_lbl,
                        "scope": sc,
                        "canvas": [cw, ch],
                        "rect": [rx, ry, rw, rh],
                        "norm": norm,
                    }
                )
            core.save_custom_dmd_presets(ctx.dest_tables, existing)
        elif act == "delete":
            pid = preset_id.strip()
            existing = [it for it in existing if str(it.get("id") or "") != pid]
            core.save_custom_dmd_presets(ctx.dest_tables, existing)
        else:
            raise ValueError(f"Unsupported preset action: {action!r}")
        return {"dmd_presets": core.collect_cabinet_dmd_presets(tables, ctx)}

    # ------------------------------------------------------------------
    # v1.3.0 VPS Database, Guided Table Installer, Two-Way Media Sync
    # ------------------------------------------------------------------

    def get_vps_status(self, dest_tables: str | Path | None = None) -> dict[str, Any]:
        """Return cached VPS database status, extractor capability, and cabinet paths."""
        dest = self._resolve_active_dest_tables(dest_tables)
        cache_dir = core.default_vps_cache_dir(dest)
        cat = self._get_vps_catalog(dest)
        ext_kind, ext_path = _installer.find_archive_extractor()
        popper_db = self._resolved_popper_db()
        dl_dir = self._resolve_downloads_dir()
        rom_dir = self._resolve_central_rom_dir()
        return {
            "loaded": cat is not None,
            "games_count": len(cat.games) if cat is not None else 0,
            "last_updated": cat.last_updated if cat is not None else None,
            "cache_path": (
                str(cat.cache_path)
                if (cat is not None and cat.cache_path is not None)
                else str(cache_dir / "vpsdb.json")
            ),
            "extractor": {"kind": ext_kind, "path": ext_path},
            "downloads_dir": str(dl_dir),
            "central_rom_dir": str(rom_dir) if rom_dir is not None else "",
            "popper_playlists": core.list_popper_playlists(popper_db),
        }

    def vps_refresh(
        self,
        *,
        force: bool = False,
        dest_tables: str | Path | None = None,
    ) -> dict[str, Any]:
        """Refresh the local VPS database cache and re-evaluate scanned 10.9 tables."""
        dest = self._resolve_active_dest_tables(dest_tables)
        cache_dir = core.default_vps_cache_dir(dest)
        res = core.refresh_vps_db(cache_dir, force=bool(force))
        cat = core.VpsCatalog.from_cache(cache_dir)
        with self.lock:
            self.vps_catalog = cat
            ctx = self.manage109_ctx
            tables = list(self.manage109_tables)
            excl_vpu = self.vps_exclude_vpu_patch
            excl_vr = self.vps_exclude_vr_only
            ini_check = self.last_vpx109_ini_check
            if ctx is not None:
                ctx.vps_catalog = cat
                excl_vpu = ctx.vps_exclude_vpu_patch
                excl_vr = ctx.vps_exclude_vr_only
        for t in tables:
            st_rec = (
                (
                    ctx.migration_state.get((t.folder_name or t.stem).casefold())
                    or ctx.migration_state.get(t.stem.casefold())
                    or {}
                )
                if ctx is not None
                else {}
            )
            info_meta = t.info_meta or {}
            vps_id_val = str(
                info_meta.get("vps_id")
                or st_rec.get("vps_id")
                or (t.vps_status or {}).get("vps_id")
                or ""
            ).strip()
            vps_fid_val = str(
                info_meta.get("vps_file_id")
                or st_rec.get("vps_file_id")
                or (t.vps_status or {}).get("vps_file_id")
                or ""
            ).strip()
            vps_ver_val = str(
                info_meta.get("version")
                or st_rec.get("vps_version")
                or (t.vps_status or {}).get("installed_version")
                or t.vpx_info.get("TableVersion")
                or ""
            ).strip()
            vps_upd_val = info_meta.get("updated_at")
            if vps_upd_val is None and st_rec.get("vps_updated_at") is not None:
                try:
                    vps_upd_val = int(st_rec["vps_updated_at"])
                except (TypeError, ValueError):
                    vps_upd_val = None
            if vps_upd_val is None:
                vps_upd_val = (t.vps_status or {}).get("installed_updated_at")
            vps_rel_val = (
                info_meta.get("release_date")
                or info_meta.get("updated_at")
                or st_rec.get("vps_release_date")
                or st_rec.get("vps_updated_at")
                or (t.vps_status or {}).get("release_date")
            )
            vps_inst_val = (
                info_meta.get("installed_at")
                or st_rec.get("vps_installed_at")
                or (t.vps_status or {}).get("installed_at")
            )
            vps_manual_val = bool(
                info_meta.get("manual_version")
                or st_rec.get("vps_manual_version")
                or (t.vps_status or {}).get("manual_version")
            )
            t.vps_status = core.evaluate_table_vps_status(
                cat,
                vps_id=vps_id_val,
                vps_file_id=vps_fid_val,
                installed_version=vps_ver_val,
                installed_updated_at=vps_upd_val,
                installed_release_date=vps_rel_val,
                installed_at=vps_inst_val,
                fallback_file_mtime=(t.vpx_mtime if t.vpx_mtime > 0 else None),
                manual_version=vps_manual_val,
                exclude_vpu_patch=excl_vpu,
                exclude_vr_only=excl_vr,
            )
        count = int(res.get("games") or len(cat.games))
        payload: dict[str, Any] = {
            "updated": bool(res.get("updated")),
            "loaded": True,
            "games": count,
            "games_count": count,
            "last_updated": res.get("last_updated"),
            "cache_path": str(res.get("cache_path") or (cache_dir / "vpsdb.json")),
        }
        if ctx is not None:
            payload["manage109_summary"] = self._manage109_summary(
                ctx.dest_tables, tables, ctx, ini_check
            )
        return payload

    def vps_search(
        self,
        query: str = "",
        *,
        rom: str = "",
        table_format: str = "VPX",
        limit: int = 50,
        sort_by: str = "relevance",
    ) -> dict[str, Any]:
        """Search the cached VPS database."""
        cat = self._get_vps_catalog()
        if cat is None:
            return {"results": [], "total": 0, "loaded": False}
        results = cat.search_games(
            query=query,
            rom=rom,
            table_format=table_format,
            limit=limit,
            sort_by=sort_by,
        )
        return {"results": results, "total": len(results), "loaded": True}

    def _vps_match_signals_for_meta(
        self, meta: dict[str, Any]
    ) -> tuple[str, str, dict[str, str], list[str]]:
        """Build folder, VPX stem, table_info dict, and deduplicated known_authors from table metadata."""
        folder_name = str(meta.get("folder_name") or meta.get("stem") or "").strip()
        actual_vpx_stem = (
            Path(str(meta.get("vpx_filename") or meta.get("vpx_name") or "")).stem
            or str(meta.get("stem") or "")
        )
        vpx_info = meta.get("vpx_info") if isinstance(meta.get("vpx_info"), dict) else {}
        info_meta = meta.get("info_meta") if isinstance(meta.get("info_meta"), dict) else {}
        info_doc = meta.get("info_doc") if isinstance(meta.get("info_doc"), dict) else {}
        info_block = info_doc.get("Info") if isinstance(info_doc.get("Info"), dict) else {}
        popper_info = meta.get("popper_info") if isinstance(meta.get("popper_info"), dict) else {}

        match_table_info: dict[str, str] = {
            str(k): str(v) for k, v in vpx_info.items() if v is not None
        }
        ver_candidates = [
            str(v).strip()
            for v in (
                vpx_info.get("TableVersion"),
                info_meta.get("version"),
                info_block.get("Version"),
                popper_info.get("version") if popper_info.get("found") else "",
            )
            if v is not None and str(v).strip()
        ]
        if ver_candidates:
            best_ver = ver_candidates[0]
            best_tup = _vps._parse_version_tuple(best_ver)
            for cand_ver in ver_candidates[1:]:
                cand_tup = _vps._parse_version_tuple(cand_ver)
                if cand_tup is not None and (
                    best_tup is None or _vps._compare_version_tuples(cand_tup, best_tup) > 0
                ):
                    best_ver = cand_ver
                    best_tup = cand_tup
            match_table_info["TableVersion"] = best_ver

        raw_authors: list[str] = []
        for source_val in (
            vpx_info.get("AuthorName"),
            info_meta.get("authors"),
            info_block.get("Authors"),
            popper_info.get("authors") if popper_info.get("found") else None,
            popper_info.get("author") if popper_info.get("found") else None,
        ):
            if isinstance(source_val, (list, tuple)):
                raw_authors.extend(str(item) for item in source_val if item is not None)
            elif source_val is not None:
                raw_authors.append(str(source_val))

        known_authors = _vps._expand_author_names(raw_authors)
        return (folder_name, actual_vpx_stem, match_table_info, known_authors)

    def vps_game_details(self, vps_id: str, *, stem: str = "") -> dict[str, Any]:
        """Return full VPS game details, optional per-file match scoring, and installed 10.9 matches."""
        gid = (vps_id or "").strip()
        if not gid:
            raise ValueError("vps_id is required.")
        cat = self._get_vps_catalog()
        if cat is None:
            raise ValueError("VPS database cache is not loaded. Refresh VPS DB first.")
        raw_game = cat.get_game(gid)
        if raw_game is None:
            raise ValueError(f"VPS game '{gid}' not found.")
        game = cat.format_game_details(raw_game)
        canonical_id = str(game.get("id") or gid).strip().casefold()
        with self.lock:
            tables = list(self.manage109_tables)
        installed_matches: list[dict[str, Any]] = []
        for t in tables:
            t_vps_id = str(
                (t.vps_status or {}).get("vps_id")
                or (t.info_meta or {}).get("vps_id")
                or ""
            ).strip().casefold()
            if t_vps_id and t_vps_id == canonical_id:
                installed_matches.append(self._serialize_manage109_table(t))

        resp: dict[str, Any] = {"game": game, "installed_matches": installed_matches}
        clean_stem = (stem or "").strip()
        if clean_stem:
            meta: dict[str, Any] | None = None
            try:
                meta = self.manage109_table_metadata(clean_stem)
            except (ValueError, FileNotFoundError):
                meta = None
            if meta is not None:
                folder_name, actual_vpx_stem, match_table_info, known_authors = (
                    self._vps_match_signals_for_meta(meta)
                )
                vps_status = meta.get("vps_status") or {}
                info_meta = meta.get("info_meta") or {}
                popper_info = meta.get("popper_info") or {}
                raw_vps_id = str(
                    vps_status.get("vps_id")
                    or info_meta.get("vps_id")
                    or (popper_info.get("vps_id") if popper_info.get("found") else "")
                    or ""
                ).strip()
                parsed_gid, parsed_fid = _vps.parse_vps_ref(raw_vps_id)
                existing_file_id = ""
                if not parsed_gid or parsed_gid.casefold() == canonical_id:
                    existing_file_id = str(
                        vps_status.get("vps_file_id")
                        or info_meta.get("vps_file_id")
                        or parsed_fid
                        or ""
                    ).strip()
                ranking = core.rank_vps_game_files(
                    raw_game,
                    folder_name=folder_name,
                    vpx_stem=actual_vpx_stem,
                    table_info=match_table_info,
                    known_authors=known_authors,
                    existing_file_id=existing_file_id,
                )
                by_fid = ranking.get("by_file_id") or {}
                for tf in game.get("table_files") or ():
                    fid = str(tf.get("file_id") or "").strip()
                    f_info = by_fid.get(fid)
                    if f_info:
                        tf["match_score"] = f_info["match_score"]
                        tf["match_reasons"] = list(f_info["match_reasons"])
                        tf["matched_authors"] = list(f_info["matched_authors"])
                        tf["match_confidence"] = f_info["match_confidence"]
                        tf["is_best_match"] = bool(f_info["is_best_match"])
                    else:
                        tf["match_score"] = 0.0
                        tf["match_reasons"] = []
                        tf["matched_authors"] = []
                        tf["match_confidence"] = ""
                        tf["is_best_match"] = False
                resp["best_file_id"] = ranking.get("best_file_id", "")
                resp["best_file_confidence"] = ranking.get("best_file_confidence", "")
                resp["best_file_reasons"] = list(ranking.get("best_file_reasons") or ())
                resp["best_file_matched_authors"] = list(
                    ranking.get("best_file_matched_authors") or ()
                )
                resp["best_file_score"] = ranking.get("best_file_score", 0.0)
                resp["known_authors"] = list(known_authors)
                if ranking.get("linked_file_id"):
                    resp["linked_file_id"] = ranking["linked_file_id"]
        return resp

    def manage109_table_metadata(self, stem: str) -> dict[str, Any]:
        """Return aggregated table metadata from VPX, script, ``.info``, Popper DB, and VPS."""
        clean_stem = (stem or "").strip()
        if not clean_stem:
            raise ValueError("stem is required.")
        with self.lock:
            ctx = self.manage109_ctx
            tbl = next(
                (
                    t
                    for t in self.manage109_tables
                    if t.stem.casefold() == clean_stem.casefold()
                    or (t.folder_name and t.folder_name.casefold() == clean_stem.casefold())
                ),
                None,
            )
            cached_vpx_info = dict(tbl.vpx_info) if tbl is not None else {}
        if tbl is None:
            raise ValueError(f"Table '{clean_stem}' was not found in scanned 10.9 tables.")

        vpx_info = cached_vpx_info
        if not vpx_info and tbl.vpx.is_file():
            try:
                vpx_info = core.read_vpx_table_info(tbl.vpx)
            except Exception:
                vpx_info = {}
            if vpx_info:
                with self.lock:
                    tbl.vpx_info = dict(vpx_info)

        script_versions: list[str] = []
        if tbl.vpx.is_file():
            try:
                script, _w = core.extract_script(tbl.vpx, None)
                script_versions = core.extract_script_version_hints(script or "")
            except Exception:
                script_versions = []

        info_path: Path | None = getattr(tbl, "info_path", None)
        if info_path is None:
            cand = _manage109._resolve_companion_file(tbl.table_dir, tbl.stem, ".info")
            if cand.is_file():
                info_path = cand
            else:
                alt_stem = tbl.folder_name or tbl.companion_stem or tbl.stem
                alt_cand = tbl.table_dir / f"{alt_stem}.info"
                info_path = alt_cand if alt_cand.is_file() else cand
        info_exists = bool(info_path is not None and info_path.is_file())
        info_filename = info_path.name if (info_exists and info_path is not None) else ""
        info_doc: dict[str, Any] = {}
        if info_exists and info_path is not None:
            try:
                parsed_info = json.loads(core.read_text(info_path))
                if isinstance(parsed_info, dict):
                    info_doc = parsed_info
            except (OSError, ValueError, TypeError):
                info_doc = {}
        info_meta = (
            _vps.read_info_vps_fields(info_path)
            if (info_exists and info_path is not None)
            else dict(tbl.info_meta)
        )

        popper_db = (ctx.popper_db_path if ctx is not None else None) or self._resolved_popper_db()
        popper_configured = bool(popper_db and popper_db.is_file())
        popper_info: dict[str, Any] = {"found": False, "configured": popper_configured}
        if popper_configured and popper_db is not None:
            try:
                popper_games = core.load_popper_games(popper_db, prefer_109=True)
            except Exception:
                popper_games = {}
            rec = None
            for cand in (
                f"{tbl.folder_name}\\{tbl.vpx.name}" if tbl.folder_name else "",
                f"{tbl.folder_name}/{tbl.vpx.name}" if tbl.folder_name else "",
                tbl.vpx.name,
                f"{tbl.folder_name}.vpx" if tbl.folder_name else "",
                tbl.folder_name,
                tbl.stem,
                tbl.vpx.stem,
            ):
                if cand:
                    rec = popper_games.get(cand.casefold())
                    if rec is not None:
                        break
            if rec is None:
                want_names = {
                    s.casefold()
                    for s in (tbl.folder_name, tbl.stem, tbl.vpx.stem)
                    if s
                }
                for cand_rec in popper_games.values():
                    if cand_rec.game_name and cand_rec.game_name.casefold() in want_names:
                        rec = cand_rec
                        break
            if rec is not None:
                authors_list = list(rec.authors or ())
                popper_info = {
                    "found": True,
                    "configured": True,
                    "game_name": rec.game_name or "",
                    "display": rec.display or "",
                    "version": rec.version or "",
                    "game_ver": rec.version or "",
                    "date_file_updated": rec.date_file_updated or "",
                    "date_added": rec.date_added or "",
                    "authors": authors_list,
                    "author": ", ".join(authors_list),
                    "vps_id": rec.vps_id or "",
                    "web_game_id": rec.vps_id or "",
                    "rom": rec.rom or "",
                    "manufacturer": rec.manufacturer or "",
                    "year": rec.year,
                    "ipdb": rec.ipdb or "",
                    "game_type": rec.game_type or "",
                    "theme": rec.theme or "",
                    "designer": rec.designer or "",
                    "players": rec.players,
                    "tags": list(rec.tags or ()),
                    "start_count": rec.start_count,
                    "last_run": rec.last_run or "",
                    "run_time": rec.run_time,
                    "alt_run_mode": rec.alt_run_mode or "",
                    "alt_exe": rec.alt_exe or "",
                    "keep_displays": rec.keep_displays or "",
                }

        vps_status = dict(tbl.vps_status)
        raw_vps_id = str(
            vps_status.get("vps_id")
            or info_meta.get("vps_id")
            or (popper_info.get("vps_id") if popper_info.get("found") else "")
            or ""
        ).strip()
        existing_vps_id, parsed_fid = _vps.parse_vps_ref(raw_vps_id)
        existing_file_id = str(
            vps_status.get("vps_file_id")
            or info_meta.get("vps_file_id")
            or parsed_fid
            or ""
        ).strip()
        cat = self._get_vps_catalog(ctx.dest_tables if ctx is not None else None)
        vps_game: dict[str, Any] | None = None
        if existing_vps_id and cat is not None:
            raw_game = cat.get_game(existing_vps_id)
            if raw_game is not None:
                fmt_game = cat.format_game_details(raw_game)
                matched_file: dict[str, Any] | None = None
                if existing_file_id:
                    fid_cf = existing_file_id.casefold()
                    for tf in fmt_game.get("table_files") or ():
                        if str(tf.get("file_id") or "").strip().casefold() == fid_cf:
                            tf_urls = tf.get("urls") or []
                            matched_file = {
                                "file_id": str(tf.get("file_id") or ""),
                                "authors": list(tf.get("authors") or ()),
                                "version": str(tf.get("version") or ""),
                                "release_date": tf.get("release_date"),
                                "features": list(tf.get("features") or ()),
                                "comment": str(tf.get("comment") or ""),
                                "url": str(tf_urls[0]) if tf_urls else "",
                            }
                            break
                vps_game = {
                    "id": str(fmt_game.get("id") or ""),
                    "name": str(fmt_game.get("name") or ""),
                    "manufacturer": str(fmt_game.get("manufacturer") or ""),
                    "year": fmt_game.get("year"),
                    "ipdb_id": str(fmt_game.get("ipdb_id") or ""),
                    "type": str(fmt_game.get("type") or ""),
                    "theme": list(fmt_game.get("theme") or ()),
                    "designers": list(fmt_game.get("designers") or ()),
                    "players": fmt_game.get("players"),
                    "roms": _vps._game_roms(raw_game),
                    "matched_file": matched_file,
                }

        b2s_path = getattr(tbl, "b2s_path", None)
        return {
            "stem": tbl.stem,
            "folder_name": tbl.folder_name or tbl.stem,
            "table_dir": str(tbl.table_dir),
            "vpx_filename": tbl.vpx.name,
            "vpx_mtime": int(tbl.vpx_mtime),
            "vpx_size": int(tbl.vpx_size),
            "rom": tbl.rom or "",
            "rom_alias_lhs": getattr(tbl, "rom_alias_lhs", "") or "",
            "rom_alias_target": getattr(tbl, "rom_alias_target", "") or "",
            "has_colorization": bool(getattr(tbl, "has_colorization", False)),
            "colorization_kind": tbl.colorization_kind or "",
            "has_b2s": bool(getattr(tbl, "has_b2s", False) or b2s_path is not None),
            "has_b2spro": bool(getattr(tbl, "has_b2spro", False) or getattr(tbl, "b2s_is_pro", False)),
            "b2s_filename": Path(b2s_path).name if b2s_path is not None else "",
            "has_pup": bool(getattr(tbl, "has_pup", False) or getattr(tbl, "pup_dir", None) is not None),
            "uses_vpmu": bool(getattr(tbl, "uses_vpmu", False)),
            "scoreview_mode": getattr(tbl, "scoreview_mode", "") or "",
            "media_count": int(getattr(tbl, "media_count", 0) or 0),
            "vpx_info": dict(vpx_info),
            "script_versions": script_versions,
            "info_exists": info_exists,
            "info_filename": info_filename,
            "info_meta": info_meta,
            "info_doc": info_doc,
            "popper_info": popper_info,
            "vps_status": vps_status,
            "vps_game": vps_game,
        }

    def manage109_vps_suggest(self, stem: str) -> dict[str, Any]:
        """Return table metadata and ranked VPS game/release suggestions for a 10.9 table."""
        meta = self.manage109_table_metadata(stem)
        with self.lock:
            ctx = self.manage109_ctx
        cat = self._get_vps_catalog(ctx.dest_tables if ctx is not None else None)
        suggestions: list[dict[str, Any]] = []
        if cat is not None:
            vps_status = meta["vps_status"]
            info_meta = meta["info_meta"]
            popper_info = meta["popper_info"]
            raw_vps_id = str(
                vps_status.get("vps_id")
                or info_meta.get("vps_id")
                or (popper_info.get("vps_id") if popper_info.get("found") else "")
                or ""
            ).strip()
            existing_vps_id, parsed_fid = _vps.parse_vps_ref(raw_vps_id)
            existing_file_id = str(
                vps_status.get("vps_file_id")
                or info_meta.get("vps_file_id")
                or parsed_fid
                or ""
            ).strip()
            folder_name, actual_vpx_stem, match_table_info, known_authors = (
                self._vps_match_signals_for_meta(meta)
            )
            suggestions = core.suggest_vps_matches(
                cat,
                folder_name=folder_name,
                vpx_stem=actual_vpx_stem,
                rom=meta["rom"],
                table_info=match_table_info,
                known_authors=known_authors,
                existing_vps_id=existing_vps_id,
                existing_file_id=existing_file_id,
            )
        meta["suggestions"] = suggestions
        return meta

    def manage109_vps_link(
        self,
        stem: str,
        *,
        vps_id: str = "",
        vps_file_id: str = "",
        version: str = "",
        updated_at: int | None = None,
        release_date: int | None = None,
        installed_at: int | None = None,
        manual_version: bool = False,
        authors: Sequence[str] = (),
        title: str = "",
        manufacturer: str = "",
        year: int | None = None,
        ipdb_id: str = "",
        update_popper: bool = False,
        title_sort_style: str | None = None,
        sync_fields: Sequence[str] | None = None,
        fill_blank_only: bool = False,
        game_type: str = "",
        theme: str = "",
        designer: str = "",
        players: int | None = None,
        features: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Link/unlink a 10.9 table to a VPS game/release and refresh its status."""
        with self.lock:
            ctx = self.manage109_ctx
            ini_check = self.last_vpx109_ini_check
            eff_title_style = (
                title_sort_style
                or str(self.options.get("title_sort_style") or "preserve")
            )
        if ctx is None:
            raise ValueError("Scan your 10.9 Tables folder first.")
        if ctx.vps_catalog is None:
            ctx.vps_catalog = self._get_vps_catalog(ctx.dest_tables)
        eff_release_date = updated_at if (release_date is None and updated_at is not None) else release_date
        res = core.manage_109_save_vps_link_action(
            ctx.dest_tables,
            ctx,
            stem,
            vps_id=vps_id,
            vps_file_id=vps_file_id,
            version=version,
            updated_at=updated_at,
            release_date=eff_release_date,
            installed_at=installed_at,
            manual_version=manual_version,
            authors=authors,
            title=title,
            manufacturer=manufacturer,
            year=year,
            ipdb_id=ipdb_id,
            update_popper=update_popper,
            title_sort_style=eff_title_style,
            sync_fields=sync_fields,
            fill_blank_only=fill_blank_only,
            game_type=game_type,
            theme=theme,
            designer=designer,
            players=players,
            features=features,
        )
        fresh = self._refresh_manage109_tables(ctx, stems=[res["stem"]])
        return {
            "stem": res["stem"],
            "folder_name": res["folder_name"],
            "info_path": res["info_path"],
            "vps_status": res["vps_status"],
            "popper": res["popper"],
            "manage109_summary": self._manage109_summary(
                ctx.dest_tables, fresh, ctx, ini_check
            ),
        }

    def manage109_set_rom_alias(
        self,
        stem: str,
        *,
        target_rom: str = "",
        script_rom: str = "",
    ) -> dict[str, Any]:
        """Set or clear a 10.9 table's ``pinmame/alias.txt`` ROM mapping and refresh status."""
        with self.lock:
            ctx = self.manage109_ctx
            ini_check = self.last_vpx109_ini_check
        if ctx is None:
            raise ValueError("Scan your 10.9 Tables folder first.")
        rom_dir = self._resolve_central_rom_dir()
        central_dirs = [rom_dir] if (rom_dir is not None and rom_dir.is_dir()) else ()
        res = core.manage_109_set_rom_alias_action(
            ctx.dest_tables,
            ctx,
            stem,
            target_rom=target_rom,
            script_rom=script_rom,
            central_rom_dirs=central_dirs,
        )
        fresh = self._refresh_manage109_tables(ctx, stems=[res["stem"]])
        tbl_obj = next(
            (
                t
                for t in fresh
                if t.stem.casefold() == res["stem"].casefold()
                or (t.folder_name and t.folder_name.casefold() == res["folder_name"].casefold())
            ),
            None,
        )
        serialized_tbl = self._serialize_manage109_table(tbl_obj) if tbl_obj is not None else None
        full_summary = self._manage109_summary(ctx.dest_tables, fresh, ctx, ini_check)
        return {**res, "table": serialized_tbl, "scan": full_summary}

    def _build_vps_meta_from_catalog(
        self,
        cat: core.VpsCatalog | None,
        *,
        vps_id: str,
        vps_file_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, str]:
        """Resolve VPS game/release metadata and optional VPU parent info from catalog."""
        meta: dict[str, Any] = {}
        vpu_parent: dict[str, Any] | None = None
        resolved_vps_id = (vps_id or "").strip()
        if cat is None:
            return meta, vpu_parent, resolved_vps_id

        game_obj: dict[str, Any] | None = None
        tf_obj: dict[str, Any] | None = None
        if vps_file_id:
            pair = cat.get_table_file(vps_file_id)
            if pair is not None:
                game_obj, tf_obj = pair
                if not resolved_vps_id:
                    resolved_vps_id = str(game_obj.get("id") or "").strip()
        if game_obj is None and resolved_vps_id:
            game_obj = cat.get_game(resolved_vps_id)
        if game_obj is not None:
            resolved_vps_id = str(game_obj.get("id") or resolved_vps_id).strip()
            roms = _vps._game_roms(game_obj)
            meta["vps_id"] = resolved_vps_id
            meta["title"] = _vps._str(game_obj.get("name"))
            meta["manufacturer"] = _vps._str(game_obj.get("manufacturer"))
            meta["year"] = _vps._int_or_none(game_obj.get("year"))
            meta["ipdb_id"] = _vps._extract_ipdb_id(game_obj)
            meta["type"] = _vps._str(game_obj.get("type"))
            themes = [_vps._str(t) for t in _vps._as_list(game_obj.get("theme")) if _vps._str(t)]
            meta["theme"] = ", ".join(themes)
            designers = _vps._normalize_authors(game_obj.get("designers"))
            meta["designer"] = ", ".join(designers)
            meta["players"] = _vps._int_or_none(game_obj.get("players"))
            if roms:
                meta["rom"] = roms[0]
        if tf_obj is not None:
            meta["vps_file_id"] = _vps._str(tf_obj.get("id"))
            meta["version"] = _vps._str(tf_obj.get("version"))
            rel_ms = _vps._release_date_ms(tf_obj)
            meta["release_date"] = rel_ms
            meta["updated_at"] = rel_ms
            meta["authors"] = _vps._normalize_authors(tf_obj.get("authors"))
            meta["features"] = [_vps._str(f) for f in _vps._as_list(tf_obj.get("features")) if _vps._str(f)]
            meta["comment"] = _vps._str(tf_obj.get("comment"))
            parent_pair = cat.resolve_vpu_patch_parent(tf_obj)
            if parent_pair is not None:
                p_game, p_tf = parent_pair
                vpu_parent = {
                    "game_id": _vps._str(p_game.get("id")),
                    "game_name": _vps._str(p_game.get("name")),
                    "file_id": _vps._str(p_tf.get("id")),
                    "version": _vps._str(p_tf.get("version")),
                    "authors": _vps._normalize_authors(p_tf.get("authors")),
                    "updated_at": _vps._int_or_none(p_tf.get("updatedAt")),
                    "table_format": _vps._str(p_tf.get("tableFormat")),
                    "urls": _vps._extract_urls(p_tf.get("urls")),
                }
        return meta, vpu_parent, resolved_vps_id

    def _append_staged_items_locked(
        self,
        sess: dict[str, Any],
        new_items: Sequence[_installer.StagedItem],
        new_warnings: Sequence[str],
    ) -> None:
        """Append classified StagedItems deduplicating by resolved path and preserving unique IDs."""
        seen_paths = {it.source_path.resolve() for it in sess["staged_items"]}
        used_ids = {it.id for it in sess["staged_items"]}
        seq = sess.get("_item_seq", 0)
        for item in new_items:
            try:
                resolved = item.source_path.resolve()
            except OSError:
                resolved = item.source_path
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            if item.id in used_ids:
                while True:
                    seq += 1
                    cand = f"{item.kind}_{seq}"
                    if cand not in used_ids:
                        item.id = cand
                        break
            used_ids.add(item.id)
            sess["staged_items"].append(item)
        sess["_item_seq"] = seq
        existing_warnings = set(sess["warnings"])
        for w in new_warnings:
            if w and w not in existing_warnings:
                existing_warnings.add(w)
                sess["warnings"].append(w)
        sess["last_plan"] = None
        sess["completed"] = False
        sess["last_completed"] = None

    def _make_watcher_callback(self, session_id: str) -> Any:
        def _on_file_ready(path: Path) -> None:
            with self.lock:
                sess = self.install_session
                if sess is None or sess["id"] != session_id:
                    return
                staging_dir = Path(sess["staging_dir"])
                batch_seq = int(sess.get("_batch_seq", 0)) + 1
                sess["_batch_seq"] = batch_seq
            batch_root = staging_dir / f"watch_{batch_seq:04d}"
            items, warnings = _installer.classify_staged_paths(
                [path],
                staging_root=batch_root,
            )
            with self.lock:
                sess2 = self.install_session
                if sess2 is None or sess2["id"] != session_id:
                    return
                self._append_staged_items_locked(sess2, items, warnings)

        return _on_file_ready

    def install_session_start(
        self,
        *,
        vps_id: str = "",
        vps_file_id: str = "",
        existing_folder: str = "",
        mode: str = "new",
        folder_name: str = "",
        downloads_dir: str | None = None,
        central_rom_dir: str | None = None,
        dest_tables: str | None = None,
        popper_db: str | None = None,
        popper_media: str | None = None,
        watch_downloads: bool = False,
        preserve_existing_rom: bool = True,
        rom_alias_target: str = "",
        library_sort_tables: bool | None = None,
        imported_files_action: str | None = None,
        import_archive_dir: str | None = None,
        paths: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Start a new guided table install/upgrade session (stopping any prior session)."""
        self.install_session_stop()
        dest = self._resolve_active_dest_tables(dest_tables)
        dl_dir = (
            Path(downloads_dir.strip())
            if (downloads_dir is not None and downloads_dir.strip())
            else self._resolve_downloads_dir()
        )
        if central_rom_dir is not None and central_rom_dir.strip():
            rom_dir: Path | None = Path(central_rom_dir.strip())
        else:
            rom_dir = self._resolve_central_rom_dir()
        p_db = (
            Path(popper_db.strip())
            if (popper_db is not None and popper_db.strip())
            else self._resolved_popper_db()
        )
        p_media = (
            Path(popper_media.strip())
            if (popper_media is not None and popper_media.strip())
            else self._resolved_popper_media()
        )
        staging_dir = Path(tempfile.mkdtemp(prefix="vpx109_install_"))
        session_id = secrets.token_hex(8)
        clean_existing = (existing_folder or "").strip()
        eff_mode = (
            "upgrade"
            if (clean_existing or (mode or "").strip().casefold() == "upgrade")
            else "new"
        )
        clean_folder_name = (folder_name or "").strip()
        with self.lock:
            eff_lib_sort = (
                bool(library_sort_tables)
                if library_sort_tables is not None
                else bool(self.options.get("library_sort_tables", False))
            )
            eff_imported_action = _installer.normalize_imported_files_action(
                str(
                    imported_files_action
                    if (imported_files_action is not None and str(imported_files_action).strip())
                    else self.options.get("imported_files_action", "keep")
                )
            )
            eff_import_archive_dir = (
                import_archive_dir.strip()
                if (import_archive_dir is not None and import_archive_dir.strip())
                else (self.paths.get("import_archive_dir") or "").strip()
            )
            self.install_session = {
                "id": session_id,
                "watcher": None,
                "staging_dir": staging_dir,
                "staged_items": [],
                "warnings": [],
                "vps_id": (vps_id or "").strip(),
                "vps_file_id": (vps_file_id or "").strip(),
                "existing_folder": clean_existing,
                "mode": eff_mode,
                "folder_name": clean_folder_name,
                "downloads_dir": dl_dir,
                "central_rom_dir": rom_dir,
                "dest_tables": dest,
                "popper_db": p_db,
                "popper_media": p_media,
                "preserve_existing_rom": bool(preserve_existing_rom),
                "rom_alias_target": (rom_alias_target or "").strip(),
                "library_sort_tables": eff_lib_sort,
                "imported_files_action": eff_imported_action,
                "import_archive_dir": eff_import_archive_dir,
                "last_plan": None,
                "completed": False,
                "last_completed": None,
                "_batch_seq": 0,
                "_item_seq": 0,
            }
        if paths:
            self.install_session_add_files(paths)
        if watch_downloads:
            self.install_session_set_watch(True, downloads_dir=str(dl_dir))
        return self.install_session_status()

    def install_session_status(self) -> dict[str, Any]:
        """Return live state, staged items, VPU parent, base VPX, and ROM plan for the install session."""
        with self.lock:
            sess = self.install_session
            if sess is None:
                return {"active": False}
            session_id = str(sess["id"])
            watcher = sess.get("watcher")
            watching = bool(watcher is not None and watcher.is_running)
            items = list(sess["staged_items"])
            warnings = list(sess["warnings"])
            vps_id = str(sess.get("vps_id") or "")
            vps_file_id = str(sess.get("vps_file_id") or "")
            existing_folder = str(sess.get("existing_folder") or "").strip()
            mode = str(sess.get("mode") or ("upgrade" if existing_folder else "new")).strip().casefold()
            if mode != "upgrade":
                mode = "new"
            if existing_folder:
                mode = "upgrade"
            sess_folder_name = str(sess.get("folder_name") or "").strip()
            downloads_dir = sess.get("downloads_dir")
            central_rom_dir = sess.get("central_rom_dir")
            dest_tables = Path(sess["dest_tables"])
            popper_db = sess.get("popper_db")
            popper_media = sess.get("popper_media")
            preserve_existing_rom = bool(sess.get("preserve_existing_rom", True))
            rom_alias_target = str(sess.get("rom_alias_target") or "").strip()
            if rom_alias_target.casefold().endswith(".zip"):
                rom_alias_target = rom_alias_target[:-4].strip()
            sess_lib_sort = sess.get("library_sort_tables")
            eff_lib_sort = (
                bool(sess_lib_sort)
                if sess_lib_sort is not None
                else bool(self.options.get("library_sort_tables", False))
            )
            sess_imported_action = sess.get("imported_files_action")
            eff_imported_action = _installer.normalize_imported_files_action(
                str(
                    sess_imported_action
                    if sess_imported_action is not None
                    else self.options.get("imported_files_action", "keep")
                )
            )
            sess_archive_dir = sess.get("import_archive_dir")
            eff_import_archive_dir = (
                str(sess_archive_dir).strip()
                if sess_archive_dir is not None
                else (self.paths.get("import_archive_dir") or "").strip()
            )
            last_plan = sess.get("last_plan")
            completed = bool(sess.get("completed"))
            last_completed = sess.get("last_completed")

        cat = self._get_vps_catalog(dest_tables)
        vps_meta, vpu_parent, resolved_vps_id = self._build_vps_meta_from_catalog(
            cat, vps_id=vps_id, vps_file_id=vps_file_id
        )

        active_items = [it for it in items if it.enabled]
        staged_vpx = next((it for it in active_items if it.kind == "vpx"), None)
        staged_dif = next((it for it in active_items if it.kind == "vpu_patch"), None)

        if existing_folder:
            suggested_folder = existing_folder
        else:
            vpx_stem = (
                staged_vpx.source_path.stem
                if staged_vpx is not None
                else (staged_dif.source_path.stem if staged_dif is not None else "")
            )
            suggested_folder = _installer.suggest_folder_name(
                title=str(vps_meta.get("title") or ""),
                manufacturer=str(vps_meta.get("manufacturer") or ""),
                year=vps_meta.get("year"),
                vpx_stem=vpx_stem,
                library_sort=eff_lib_sort,
            )

        active_folder = (existing_folder or sess_folder_name or suggested_folder).strip()
        if not existing_folder and sess_folder_name:
            active_folder = _installer.sanitize_folder_name(sess_folder_name)
        dest_dir = (
            _installer._find_existing_table_dir(dest_tables, active_folder)
            if active_folder
            else None
        )
        existing_vpx_list = (
            _installer._list_vpx_files(dest_dir)
            if (dest_dir is not None and dest_dir.is_dir())
            else []
        )
        existing_has_content = bool(
            dest_dir is not None
            and dest_dir.is_dir()
            and (bool(existing_vpx_list) or any(dest_dir.iterdir()))
        )
        folder_collision: dict[str, str] | None = None
        if mode != "upgrade" and not existing_folder and existing_has_content and dest_dir is not None:
            vtag = _installer.suggest_variant_tag(
                comment=str(vps_meta.get("comment") or ""),
                authors=list(vps_meta.get("authors") or ()),
                features=list(vps_meta.get("features") or ()),
                vpx_stem=(staged_vpx.source_path.stem if staged_vpx is not None else ""),
                base_title=str(vps_meta.get("title") or ""),
            )
            suggested_variant_folder = _installer.suggest_unique_folder_name(
                dest_tables, dest_dir.name, variant_tag=vtag
            )
            folder_collision = {
                "existing_folder": dest_dir.name,
                "existing_vpx": existing_vpx_list[0].name if existing_vpx_list else "",
                "suggested_variant_tag": vtag,
                "suggested_variant_folder": suggested_variant_folder,
            }
        resolved_folder_name = dest_dir.name if dest_dir is not None else active_folder
        info_path = (
            (dest_dir / f"{resolved_folder_name}.info")
            if (dest_dir is not None and resolved_folder_name)
            else None
        )
        existing_info = (
            _vps.read_info_vps_fields(info_path)
            if (info_path is not None and info_path.is_file())
            else {}
        )

        base_vpx_detected = ""
        if resolved_folder_name:
            preserved = _installer._resolve_preserved_base_vpx(
                dest_tables,
                resolved_folder_name,
                str(existing_info.get("base_file") or ""),
            )
            if preserved is None:
                prev_dir = _installer._prev_versions_dir(dest_tables, resolved_folder_name)
                prev_vpxs = _installer._list_vpx_files(prev_dir)
                if prev_vpxs:
                    preserved = prev_vpxs[0]
            if preserved is not None:
                base_vpx_detected = str(preserved)
            elif existing_vpx_list:
                exact = next(
                    (
                        p
                        for p in existing_vpx_list
                        if p.stem.casefold() == resolved_folder_name.casefold()
                    ),
                    existing_vpx_list[0],
                )
                base_vpx_detected = str(exact)

        rom_plan: dict[str, Any] | None = None
        rom_variant_offer: dict[str, Any] | None = None
        script_rom = ""
        inspect_vpx: Path | None = None
        if staged_vpx is not None and staged_vpx.source_path.is_file():
            inspect_vpx = staged_vpx.source_path
        elif existing_folder and existing_vpx_list:
            inspect_vpx = next(
                (
                    p
                    for p in existing_vpx_list
                    if p.stem.casefold() == resolved_folder_name.casefold()
                ),
                existing_vpx_list[0],
            )
        if inspect_vpx is not None:
            script_rom, _pups, _vpx_info = _installer._extract_vpx_inspection(inspect_vpx)

        central_dirs = (
            [Path(central_rom_dir)]
            if (central_rom_dir is not None and Path(central_rom_dir).is_dir())
            else ()
        )
        alias_lhs = (script_rom or str(vps_meta.get("rom") or "")).strip()
        rom_variant_candidates = _installer.list_rom_variant_candidates(
            dest_dir if (dest_dir is not None and dest_dir.is_dir()) else None,
            alias_lhs,
            existing_info,
            central_rom_dirs=central_dirs,
        )

        if inspect_vpx is not None or rom_alias_target:
            if (
                inspect_vpx is not None
                and dest_dir is not None
                and dest_dir.is_dir()
                and existing_vpx_list
                and script_rom
            ):
                detected_variant = _installer._detect_existing_rom_variant(
                    dest_dir, script_rom, existing_info
                )
                if detected_variant is not None:
                    rom_variant_offer = dict(detected_variant)
                    rom_variant_offer["active"] = bool(preserve_existing_rom)

            staged_rom_stems = {it.source_path.stem for it in active_items if it.kind == "rom"}
            staged_rom_stems_cf = {
                (s[:-4] if s.casefold().endswith(".zip") else s).strip().casefold()
                for s in staged_rom_stems
                if s and s.strip()
            }
            manual_alias_active = bool(
                rom_alias_target
                and alias_lhs
                and rom_alias_target.casefold() != alias_lhs.casefold()
            )
            if manual_alias_active:
                eff_rom = rom_alias_target
                target_cf = rom_alias_target.casefold()
                has_manual_color = any(
                    cname.casefold() == target_cf
                    for cname in _installer._collect_local_color_rom_names(dest_dir)
                )
                local_pm = (
                    _installer._find_child_ci(dest_dir, "pinmame", want_dir=True)
                    if (dest_dir is not None and dest_dir.is_dir())
                    else None
                )
                local_roms = (
                    _installer._find_child_ci(local_pm, "roms", want_dir=True)
                    if local_pm is not None
                    else None
                )
                has_manual_zip = (
                    target_cf in _installer._scan_zip_dir(local_roms)
                    or target_cf in staged_rom_stems_cf
                    or any(target_cf in _installer._scan_zip_dir(Path(cdir)) for cdir in central_dirs)
                )
                if (
                    rom_variant_offer is not None
                    and str(rom_variant_offer.get("existing_rom") or "").casefold() == target_cf
                ):
                    rom_variant_offer["active"] = True
                else:
                    rom_variant_offer = {
                        "script_rom": alias_lhs,
                        "existing_rom": rom_alias_target,
                        "alias_line": f"{alias_lhs},{rom_alias_target}",
                        "has_colorization": bool(has_manual_color),
                        "has_rom_zip": bool(has_manual_zip),
                        "reason": f"Manual ROM alias: {alias_lhs} -> {rom_alias_target}",
                        "active": True,
                        "manual": True,
                    }
            elif rom_variant_offer is not None and preserve_existing_rom:
                eff_rom = core.clean_rom_name(str(rom_variant_offer["existing_rom"]))
            else:
                eff_rom = (
                    core.clean_rom_name(rom_alias_target)
                    or core.clean_rom_name(script_rom)
                    or core.clean_rom_name(vps_meta.get("rom"))
                    or core.clean_rom_name(existing_info.get("rom"))
                )
            if not eff_rom:
                staged_roms = [it for it in active_items if it.kind == "rom"]
                if len(staged_roms) == 1:
                    eff_rom = core.clean_rom_name(staged_roms[0].source_path.stem)
            src_vpm_raw = (self.paths.get("source_vpinmame") or "").strip()
            src_vpm_dir = Path(src_vpm_raw) if src_vpm_raw else None
            rom_plan = _installer.resolve_central_roms(
                eff_rom,
                central_dirs,
                table_dir=(dest_dir if (dest_dir is not None and dest_dir.is_dir()) else None),
                staged_rom_stems=staged_rom_stems,
                source_vpinmame=src_vpm_dir,
                sibling_tables_root=dest_tables,
            )

        return {
            "active": True,
            "id": session_id,
            "watching": watching,
            "downloads_dir": str(downloads_dir) if downloads_dir is not None else "",
            "central_rom_dir": str(central_rom_dir) if central_rom_dir is not None else "",
            "dest_tables": str(dest_tables),
            "popper_db": str(popper_db) if popper_db is not None else "",
            "popper_media": str(popper_media) if popper_media is not None else "",
            "vps_id": resolved_vps_id or vps_id,
            "vps_file_id": vps_file_id,
            "existing_folder": existing_folder,
            "mode": mode,
            "folder_name": sess_folder_name,
            "suggested_folder_name": suggested_folder,
            "folder_collision": folder_collision,
            "vpu_parent": vpu_parent,
            "base_vpx_detected": base_vpx_detected,
            "script_rom": alias_lhs,
            "rom_alias_target": rom_alias_target,
            "rom_variant_candidates": rom_variant_candidates,
            "rom_plan": rom_plan,
            "rom_variant_offer": rom_variant_offer,
            "staged_items": [it.to_dict() for it in items],
            "warnings": warnings,
            "preserve_existing_rom": preserve_existing_rom,
            "library_sort_tables": eff_lib_sort,
            "imported_files_action": eff_imported_action,
            "import_archive_dir": eff_import_archive_dir,
            "has_plan": last_plan is not None,
            "last_plan": last_plan,
            "completed": completed,
            "last_completed": last_completed,
        }

    def install_session_add_files(self, paths: Sequence[str | Path]) -> dict[str, Any]:
        """Classify and add dropped files, directories, or archives into the install session."""
        with self.lock:
            sess = self.install_session
            if sess is None:
                raise ValueError("No active install session. Start an install session first.")
            session_id = str(sess["id"])
            staging_dir = Path(sess["staging_dir"])
            batch_seq = int(sess.get("_batch_seq", 0)) + 1
            sess["_batch_seq"] = batch_seq
        clean_paths = [Path(str(p).strip()) for p in paths if str(p).strip()]
        if not clean_paths:
            raise ValueError("Select at least one file, archive, or folder to add.")
        batch_root = staging_dir / f"batch_{batch_seq:04d}"
        new_items, new_warnings = _installer.classify_staged_paths(
            clean_paths,
            staging_root=batch_root,
        )
        with self.lock:
            sess2 = self.install_session
            if sess2 is None or sess2["id"] != session_id:
                raise ValueError("Install session is no longer active.")
            self._append_staged_items_locked(sess2, new_items, new_warnings)
            sess2["completed"] = False
            sess2["last_completed"] = None
        return self.install_session_status()

    def install_session_remove_item(self, item_id: str) -> dict[str, Any]:
        """Remove one staged item by ID from the active install session."""
        target = (item_id or "").strip()
        if not target:
            raise ValueError("item_id is required.")
        with self.lock:
            sess = self.install_session
            if sess is None:
                raise ValueError("No active install session.")
            before = len(sess["staged_items"])
            sess["staged_items"] = [it for it in sess["staged_items"] if it.id != target]
            if len(sess["staged_items"]) == before:
                raise ValueError(f"Staged item '{target}' was not found.")
            sess["last_plan"] = None
            sess["completed"] = False
            sess["last_completed"] = None
        return self.install_session_status()

    def install_session_update_item(
        self,
        item_id: str,
        *,
        kind: str | None = None,
        slot: str | None = None,
        enabled: bool | None = None,
        keep_original_name: bool | None = None,
    ) -> dict[str, Any]:
        """Update kind, media slot, original-name flag, or enabled state of a staged item."""
        target = (item_id or "").strip()
        if not target:
            raise ValueError("item_id is required.")
        with self.lock:
            sess = self.install_session
            if sess is None:
                raise ValueError("No active install session.")
            item = next((it for it in sess["staged_items"] if it.id == target), None)
            if item is None:
                raise ValueError(f"Staged item '{target}' was not found.")
            if kind is not None:
                item.kind = str(kind).strip().casefold()
            if slot is not None:
                item.slot = str(slot).strip().casefold()
            if enabled is not None:
                item.enabled = bool(enabled)
            if keep_original_name is not None:
                item.keep_original_name = bool(keep_original_name)
            sess["last_plan"] = None
            sess["completed"] = False
            sess["last_completed"] = None
        return self.install_session_status()

    def install_session_update(
        self,
        *,
        enable_all: bool | None = None,
        base_vpx_override: str | None = None,
        preserve_existing_rom: bool | None = None,
        rom_alias_target: str | None = None,
        library_sort_tables: bool | None = None,
        mode: str | None = None,
        existing_folder: str | None = None,
        folder_name: str | None = None,
        imported_files_action: str | None = None,
        import_archive_dir: str | None = None,
    ) -> dict[str, Any]:
        """Update session-level options/targets on the active install session."""
        with self.lock:
            sess = self.install_session
            if sess is not None:
                if enable_all is not None:
                    en_val = bool(enable_all)
                    for it in sess.get("staged_items") or []:
                        it.enabled = en_val
                if base_vpx_override is not None:
                    sess["base_vpx_override"] = str(base_vpx_override).strip()
                if preserve_existing_rom is not None:
                    sess["preserve_existing_rom"] = bool(preserve_existing_rom)
                    sess["last_plan"] = None
                if rom_alias_target is not None:
                    sess["rom_alias_target"] = str(rom_alias_target).strip()
                    sess["last_plan"] = None
                if library_sort_tables is not None:
                    sess["library_sort_tables"] = bool(library_sort_tables)
                    sess["last_plan"] = None
                if mode is not None:
                    m_val = str(mode or "new").strip().casefold()
                    sess["mode"] = "upgrade" if m_val == "upgrade" else "new"
                    if sess["mode"] == "new" and existing_folder is None:
                        sess["existing_folder"] = ""
                    sess["last_plan"] = None
                if existing_folder is not None:
                    ef_val = str(existing_folder).strip()
                    sess["existing_folder"] = ef_val
                    if ef_val:
                        sess["mode"] = "upgrade"
                        if folder_name is None:
                            sess["folder_name"] = ef_val
                    elif sess.get("mode") == "upgrade" and mode is None:
                        sess["mode"] = "new"
                    sess["last_plan"] = None
                if folder_name is not None:
                    fn_val = str(folder_name).strip()
                    sess["folder_name"] = fn_val
                    if (
                        sess.get("mode") == "upgrade"
                        and fn_val
                        and existing_folder is None
                    ):
                        sess["existing_folder"] = fn_val
                    sess["last_plan"] = None
                if imported_files_action is not None:
                    sess["imported_files_action"] = _installer.normalize_imported_files_action(
                        str(imported_files_action)
                    )
                    sess["last_plan"] = None
                if import_archive_dir is not None:
                    sess["import_archive_dir"] = str(import_archive_dir).strip()
                    sess["last_plan"] = None
        return self.install_session_status()

    def install_session_set_watch(
        self,
        watching: bool,
        downloads_dir: str | None = None,
    ) -> dict[str, Any]:
        """Start or stop watching the Downloads folder for the active install session."""
        old_watcher: core.DownloadsWatcher | None = None
        with self.lock:
            sess = self.install_session
            if sess is None:
                raise ValueError("No active install session.")
            old_watcher = sess.get("watcher")
            sess["watcher"] = None
            if downloads_dir is not None and downloads_dir.strip():
                sess["downloads_dir"] = Path(downloads_dir.strip())
            dl_dir = sess.get("downloads_dir")
            session_id = str(sess["id"])
        if old_watcher is not None:
            old_watcher.stop()
        if watching:
            if dl_dir is None or not Path(dl_dir).is_dir():
                raise ValueError(f"Downloads directory does not exist: {dl_dir}")
            watcher = core.DownloadsWatcher(
                Path(dl_dir),
                on_file_ready=self._make_watcher_callback(session_id),
            )
            watcher.start()
            with self.lock:
                if self.install_session is not None and self.install_session["id"] == session_id:
                    self.install_session["watcher"] = watcher
                else:
                    watcher.stop()
        return self.install_session_status()

    def install_session_preview(
        self,
        *,
        folder_name: str = "",
        keep_original_vpx_name: bool = True,
        existing_folder: str | None = None,
        mode: str | None = None,
        base_vpx_override: str | None = None,
        vps_id: str | None = None,
        vps_file_id: str | None = None,
        vps_meta: dict[str, Any] | None = None,
        update_popper: bool = True,
        popper_playlists: Sequence[int] = (),
        sync_media_to_popper: bool = True,
        pac_key: str = "",
        preserve_existing_rom: bool = True,
        rom_alias_target: str | None = None,
        title_sort_style: str | None = None,
        library_sort_tables: bool | None = None,
        sync_fields: Sequence[str] | None = None,
        fill_blank_only: bool | None = None,
        hardlink_media: bool | None = None,
        imported_files_action: str | None = None,
        import_archive_dir: str | None = None,
    ) -> dict[str, Any]:
        """Compute a dry-run install/upgrade/VPU-patch plan for the active install session."""
        with self.lock:
            sess = self.install_session
            if sess is None:
                raise ValueError("No active install session.")
            if vps_id is not None:
                sess["vps_id"] = vps_id.strip()
            if vps_file_id is not None:
                sess["vps_file_id"] = vps_file_id.strip()
            if mode is not None:
                m_norm = mode.strip().casefold()
                sess["mode"] = "upgrade" if m_norm == "upgrade" else "new"
            if existing_folder is not None:
                sess["existing_folder"] = existing_folder.strip()
                if sess["existing_folder"]:
                    sess["mode"] = "upgrade"
            if folder_name and folder_name.strip():
                sess["folder_name"] = folder_name.strip()
            sess["preserve_existing_rom"] = bool(preserve_existing_rom)
            if rom_alias_target is not None:
                sess["rom_alias_target"] = rom_alias_target.strip()
            eff_rom_alias_target = str(sess.get("rom_alias_target") or "").strip()
            eff_title_style = (
                title_sort_style
                or str(self.options.get("title_sort_style", "preserve") or "preserve")
            )
            if library_sort_tables is not None:
                sess["library_sort_tables"] = bool(library_sort_tables)
                eff_lib_sort = bool(library_sort_tables)
            elif sess.get("library_sort_tables") is not None:
                eff_lib_sort = bool(sess["library_sort_tables"])
            else:
                eff_lib_sort = bool(self.options.get("library_sort_tables", False))
            eff_sync_fields = core.normalize_vps_sync_fields(
                sync_fields if sync_fields is not None else self.options.get("vps_sync_fields")
            )
            eff_fill_blank = (
                bool(fill_blank_only)
                if fill_blank_only is not None
                else bool(self.options.get("vps_fill_blank_only", False))
            )
            eff_hardlink_media = (
                bool(hardlink_media)
                if hardlink_media is not None
                else bool(self.options.get("hardlink_media", False))
            )
            if imported_files_action is not None:
                sess["imported_files_action"] = _installer.normalize_imported_files_action(
                    str(imported_files_action)
                )
            if import_archive_dir is not None:
                sess["import_archive_dir"] = str(import_archive_dir).strip()
            eff_imported_action = _installer.normalize_imported_files_action(
                str(
                    sess.get("imported_files_action")
                    if sess.get("imported_files_action") is not None
                    else self.options.get("imported_files_action", "keep")
                )
            )
            eff_import_archive_dir = (
                str(sess.get("import_archive_dir")).strip()
                if sess.get("import_archive_dir") is not None
                else (self.paths.get("import_archive_dir") or "").strip()
            )
            eff_downloads_dir = sess.get("downloads_dir")
            eff_vps_id = str(sess.get("vps_id") or "")
            eff_file_id = str(sess.get("vps_file_id") or "")
            eff_existing = str(sess.get("existing_folder") or "").strip()
            eff_mode = str(sess.get("mode") or ("upgrade" if eff_existing else "new")).strip().casefold()
            if eff_existing:
                eff_mode = "upgrade"
            eff_folder_name = folder_name.strip() or str(sess.get("folder_name") or "").strip()
            dest_tables = Path(sess["dest_tables"])
            staged_items = list(sess["staged_items"])
            central_rom_dir = sess.get("central_rom_dir")
            popper_db = sess.get("popper_db")
            popper_media = sess.get("popper_media")
            prot_roots: list[Path | str] = []
            for p_key in ("source_vpx", "source_tables"):
                p_val = (self.paths.get(p_key) or "").strip()
                if p_val:
                    prot_roots.append(p_val)
            stage_val = sess.get("staging_dir") or sess.get("staging_root")
            if stage_val:
                prot_roots.append(stage_val)
            resolved_pk, _src = self._resolve_pac_key_locked(
                pac_key or None, dest_override=dest_tables
            )
            if pac_key and pac_key.strip():
                self.pac_key = resolved_pk

        cat = self._get_vps_catalog(dest_tables)
        cat_meta, _vpu_parent, _gid = self._build_vps_meta_from_catalog(
            cat, vps_id=eff_vps_id, vps_file_id=eff_file_id
        )
        merged_meta = dict(cat_meta)
        if vps_meta:
            for k, v in vps_meta.items():
                if v is not None and v != "":
                    merged_meta[k] = v

        central_dirs = (
            [Path(central_rom_dir)]
            if (central_rom_dir is not None and Path(central_rom_dir).is_dir())
            else ()
        )
        plan = _installer.plan_table_install(
            dest_tables,
            staged_items,
            folder_name=eff_folder_name,
            keep_original_vpx_name=bool(keep_original_vpx_name),
            existing_folder=eff_existing,
            allow_upgrade_existing=(eff_mode == "upgrade" or bool(eff_existing)),
            base_vpx_override=(
                Path(base_vpx_override.strip())
                if (base_vpx_override is not None and base_vpx_override.strip())
                else None
            ),
            vps_meta=merged_meta,
            central_rom_dirs=central_dirs,
            popper_db=Path(popper_db) if popper_db is not None else None,
            popper_media=Path(popper_media) if popper_media is not None else None,
            update_popper=bool(update_popper),
            popper_playlists=[int(pid) for pid in popper_playlists],
            sync_media_to_popper=bool(sync_media_to_popper),
            pac_key=resolved_pk,
            preserve_existing_rom=bool(preserve_existing_rom),
            rom_alias_target=eff_rom_alias_target,
            title_sort_style=eff_title_style,
            library_sort_tables=eff_lib_sort,
            sync_fields=eff_sync_fields,
            fill_blank_only=eff_fill_blank,
            hardlink_media=eff_hardlink_media,
            imported_files_action=eff_imported_action,
            import_archive_dir=eff_import_archive_dir or None,
            downloads_dir=eff_downloads_dir,
            protected_roots=[dest_tables, *central_dirs, *prot_roots],
        )
        plan["library_sort_tables"] = eff_lib_sort
        with self.lock:
            if self.install_session is not None:
                self.install_session["last_plan"] = plan
        return {"plan": plan, "session": self.install_session_status()}

    def install_session_execute(
        self,
        *,
        folder_name: str = "",
        keep_original_vpx_name: bool = True,
        existing_folder: str | None = None,
        mode: str | None = None,
        base_vpx_override: str | None = None,
        vps_id: str | None = None,
        vps_file_id: str | None = None,
        vps_meta: dict[str, Any] | None = None,
        update_popper: bool = True,
        popper_playlists: Sequence[int] = (),
        sync_media_to_popper: bool = True,
        pac_key: str = "",
        run_scoreview_setup: bool = True,
        replan: bool = False,
        preserve_existing_rom: bool = True,
        rom_alias_target: str | None = None,
        title_sort_style: str | None = None,
        library_sort_tables: bool | None = None,
        sync_fields: Sequence[str] | None = None,
        fill_blank_only: bool | None = None,
        hardlink_media: bool | None = None,
        imported_files_action: str | None = None,
        import_archive_dir: str | None = None,
    ) -> dict[str, Any]:
        """Execute the staged table install/upgrade/VPU-patch plan."""
        with self.lock:
            sess = self.install_session
            if sess is None:
                raise ValueError("No active install session.")
            session_id = str(sess["id"])
            plan = sess.get("last_plan")
            dest_tables = Path(sess["dest_tables"])
            prev_preserve = bool(sess.get("preserve_existing_rom", True))
            prev_alias_target = str(sess.get("rom_alias_target") or "").strip()
            prev_mode = str(sess.get("mode") or ("upgrade" if sess.get("existing_folder") else "new")).strip().casefold()
            prev_lib_sort = (
                bool(sess["library_sort_tables"])
                if sess.get("library_sort_tables") is not None
                else bool(self.options.get("library_sort_tables", False))
            )
            eff_lib_sort = (
                bool(library_sort_tables)
                if library_sort_tables is not None
                else prev_lib_sort
            )
            eff_title_style = (
                title_sort_style
                or str(self.options.get("title_sort_style", "preserve") or "preserve")
            )
            eff_sync_fields = core.normalize_vps_sync_fields(
                sync_fields if sync_fields is not None else self.options.get("vps_sync_fields")
            )
            eff_fill_blank = (
                bool(fill_blank_only)
                if fill_blank_only is not None
                else bool(self.options.get("vps_fill_blank_only", False))
            )
            eff_hardlink_media = (
                bool(hardlink_media)
                if hardlink_media is not None
                else bool(self.options.get("hardlink_media", False))
            )
            prev_imported_action = _installer.normalize_imported_files_action(
                str(
                    sess.get("imported_files_action")
                    if sess.get("imported_files_action") is not None
                    else self.options.get("imported_files_action", "keep")
                )
            )
            eff_imported_action = (
                _installer.normalize_imported_files_action(str(imported_files_action))
                if imported_files_action is not None
                else prev_imported_action
            )
            prev_import_archive_dir = (
                str(sess.get("import_archive_dir")).strip()
                if sess.get("import_archive_dir") is not None
                else (self.paths.get("import_archive_dir") or "").strip()
            )
            eff_import_archive_dir = (
                str(import_archive_dir).strip()
                if import_archive_dir is not None
                else prev_import_archive_dir
            )
        plan_title_style = str(
            (plan or {}).get("title_sort_style")
            or ((plan or {}).get("vps_meta") or {}).get("title_sort_style")
            or "preserve"
        )
        plan_alias_target = str((plan or {}).get("rom_alias_target") or "").strip()
        plan_imported_action = _installer.normalize_imported_files_action(
            str((plan or {}).get("imported_files_action") or "keep")
        )
        plan_import_archive_dir = str((plan or {}).get("import_archive_dir") or "").strip()
        need_replan = bool(
            replan
            or folder_name
            or existing_folder is not None
            or (mode is not None and ("upgrade" if mode.strip().casefold() == "upgrade" else "new") != prev_mode)
            or base_vpx_override is not None
            or vps_id is not None
            or vps_file_id is not None
            or vps_meta is not None
            or popper_playlists
            or bool(preserve_existing_rom) != prev_preserve
            or (rom_alias_target is not None and rom_alias_target.strip() != prev_alias_target)
            or (plan is not None and prev_alias_target != plan_alias_target)
            or (plan is not None and eff_title_style.strip().lower() != plan_title_style.strip().lower())
            or (plan is not None and bool(plan.get("library_sort_tables", prev_lib_sort)) != eff_lib_sort)
            or (plan is not None and plan.get("sync_fields") != eff_sync_fields)
            or (plan is not None and bool(plan.get("fill_blank_only", False)) != eff_fill_blank)
            or (plan is not None and bool(plan.get("hardlink_media", False)) != eff_hardlink_media)
            or (plan is not None and plan_imported_action != eff_imported_action)
            or (plan is not None and plan_import_archive_dir != eff_import_archive_dir)
        )
        if plan is None or need_replan:
            prev = self.install_session_preview(
                folder_name=folder_name,
                keep_original_vpx_name=keep_original_vpx_name,
                existing_folder=existing_folder,
                mode=mode,
                base_vpx_override=base_vpx_override,
                vps_id=vps_id,
                vps_file_id=vps_file_id,
                vps_meta=vps_meta,
                update_popper=update_popper,
                popper_playlists=popper_playlists,
                sync_media_to_popper=sync_media_to_popper,
                pac_key=pac_key,
                preserve_existing_rom=bool(preserve_existing_rom),
                rom_alias_target=rom_alias_target,
                title_sort_style=eff_title_style,
                library_sort_tables=eff_lib_sort,
                sync_fields=eff_sync_fields,
                fill_blank_only=eff_fill_blank,
                hardlink_media=eff_hardlink_media,
                imported_files_action=eff_imported_action,
                import_archive_dir=eff_import_archive_dir,
            )
            plan = prev["plan"]

        with self.lock:
            resolved_pk, _src = self._resolve_pac_key_locked(
                pac_key or None, dest_override=dest_tables
            )
            if pac_key and pac_key.strip():
                self.pac_key = resolved_pk
            ctx = self.manage109_ctx
            ini_check = self.last_vpx109_ini_check
        ctx_for_exec = (
            ctx
            if (ctx is not None and Path(ctx.dest_tables) == Path(plan["dest_tables"]))
            else None
        )
        res = core.execute_table_install(
            plan,
            ctx=ctx_for_exec,
            pac_key=resolved_pk,
            run_scoreview_setup=bool(run_scoreview_setup),
        )
        if res.get("ok"):
            watcher_to_stop: core.DownloadsWatcher | None = None
            with self.lock:
                cur_sess = self.install_session
                if cur_sess is not None and cur_sess["id"] == session_id:
                    watcher_to_stop = cur_sess.get("watcher")
                    cur_sess["watcher"] = None
                    cur_sess["staged_items"] = []
                    cur_sess["rom_alias_target"] = ""
                    cur_sess["last_plan"] = None
                    cur_sess["completed"] = True
                    cur_sess["last_completed"] = res
            if watcher_to_stop is not None:
                try:
                    watcher_to_stop.stop()
                except Exception:
                    pass
        payload: dict[str, Any] = {"result": res}
        if ctx_for_exec is not None:
            new_stem = Path(res["vpx_filename"]).stem
            folder_cf = str(res["folder_name"]).casefold()
            with self.lock:
                self.manage109_tables = [
                    t
                    for t in self.manage109_tables
                    if not (
                        (t.folder_name or t.stem).casefold() == folder_cf
                        and t.stem.casefold() != new_stem.casefold()
                    )
                ]
            fresh = self._refresh_manage109_tables(
                ctx_for_exec, stems=[new_stem, res["folder_name"]]
            )
            payload["manage109_summary"] = self._manage109_summary(
                ctx_for_exec.dest_tables, fresh, ctx_for_exec, ini_check
            )
        return payload

    def install_session_stop(self) -> dict[str, Any]:
        """Stop any active DownloadsWatcher, remove temp staging dir, and clear session."""
        watcher: core.DownloadsWatcher | None = None
        staging_dir: Path | None = None
        with self.lock:
            sess = self.install_session
            self.install_session = None
            if sess is not None:
                watcher = sess.get("watcher")
                raw_stage = sess.get("staging_dir")
                staging_dir = Path(raw_stage) if raw_stage else None
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:
                pass
        if staging_dir is not None and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        return {"active": False}

    def media_sync_preview(
        self,
        *,
        stems: Sequence[str] | None = None,
        direction: str = "both",
        conflict_policy: str = "newest",
        archive_superseded: bool = True,
        include_metadata: bool = False,
        popper_media: str | None = None,
        popper_db: str | None = None,
        dest_tables: str | None = None,
        title_sort_style: str | None = None,
        hardlink_media: bool | None = None,
        dedup_identical_hardlinks: bool = False,
        verify_same_size_crc: bool = False,
        progress_cb: Any = None,
        cancel_check: Any = None,
    ) -> dict[str, Any]:
        """Plan two-way media (and optional .info metadata) sync between Popper and 10.9."""
        dest = self._resolve_active_dest_tables(dest_tables)
        if not dest.is_dir():
            raise ValueError(f"VPX 10.9 Tables folder does not exist: {dest}")
        p_media = (
            Path(popper_media.strip())
            if (popper_media is not None and popper_media.strip())
            else self._resolved_popper_media()
        )
        if p_media is None or not p_media.is_dir():
            raise ValueError("Set a valid PinUP Popper POPMedia folder before syncing media.")
        p_db = (
            Path(popper_db.strip())
            if (popper_db is not None and popper_db.strip())
            else self._resolved_popper_db()
        )
        with self.lock:
            ctx = self.manage109_ctx
            tables = list(self.manage109_tables)
            eff_title_style = (
                title_sort_style
                or str(self.options.get("title_sort_style", "preserve") or "preserve")
            ).strip().lower() or "preserve"
            eff_hardlink_media = (
                bool(hardlink_media)
                if hardlink_media is not None
                else bool(self.options.get("hardlink_media", False))
            )
            eff_dedup = bool(dedup_identical_hardlinks)
            eff_verify_crc = bool(verify_same_size_crc)
        if tables and (ctx is None or Path(ctx.dest_tables) == dest):
            table_entries = [
                {
                    "folder_name": t.folder_name or t.stem,
                    "stem": t.stem,
                    "table_dir": t.table_dir,
                }
                for t in tables
            ]
        else:
            table_entries = [
                {
                    "folder_name": table_dir.name,
                    "stem": vpx.stem,
                    "table_dir": table_dir,
                }
                for table_dir, vpx in core.discover_dest_tables(dest)
            ]
        clean_stems = tuple(str(s).strip() for s in (stems or ()) if str(s).strip())
        plan_kwargs: dict[str, Any] = {
            "table_entries": table_entries,
            "popper_db": p_db,
            "direction": direction,
            "conflict_policy": conflict_policy,
            "archive_superseded": bool(archive_superseded),
            "only_stems": clean_stems,
            "include_metadata": bool(include_metadata),
        }
        try:
            sig = inspect.signature(core.plan_two_way_media_sync)
            has_varkw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if "title_sort_style" in sig.parameters or has_varkw:
                plan_kwargs["title_sort_style"] = eff_title_style
            if "hardlink_media" in sig.parameters or has_varkw:
                plan_kwargs["hardlink_media"] = eff_hardlink_media
            if "dedup_identical_hardlinks" in sig.parameters or has_varkw:
                plan_kwargs["dedup_identical_hardlinks"] = eff_dedup
            if "verify_same_size_crc" in sig.parameters or has_varkw:
                plan_kwargs["verify_same_size_crc"] = eff_verify_crc
            if progress_cb is not None and ("progress_cb" in sig.parameters or has_varkw):
                plan_kwargs["progress_cb"] = progress_cb
            if cancel_check is not None and ("cancel_check" in sig.parameters or has_varkw):
                plan_kwargs["cancel_check"] = cancel_check
        except (TypeError, ValueError):
            pass
        plan = core.plan_two_way_media_sync(dest, p_media, **plan_kwargs)
        plan_key = (
            str(dest),
            str(p_media),
            str(p_db) if p_db is not None else "",
            plan.direction,
            plan.conflict_policy,
            bool(archive_superseded),
            tuple(s.casefold() for s in clean_stems),
            bool(include_metadata),
            eff_title_style,
            eff_hardlink_media,
            eff_dedup,
            eff_verify_crc,
        )
        if not getattr(plan, "cancelled", False):
            with self.lock:
                self.last_media_sync_plan = plan
                self._last_media_sync_key = plan_key
        return plan.to_dict()

    def start_media_sync_preview(
        self,
        *,
        stems: Sequence[str] | None = None,
        direction: str = "both",
        conflict_policy: str = "newest",
        archive_superseded: bool = True,
        include_metadata: bool = False,
        popper_media: str | None = None,
        popper_db: str | None = None,
        dest_tables: str | None = None,
        title_sort_style: str | None = None,
        hardlink_media: bool | None = None,
        dedup_identical_hardlinks: bool = False,
        verify_same_size_crc: bool = False,
    ) -> dict[str, Any]:
        """Start an asynchronous Two-Way Media Sync scan with live progress & cancellation."""
        dest = self._resolve_active_dest_tables(dest_tables)
        if not dest.is_dir():
            raise ValueError(f"VPX 10.9 Tables folder does not exist: {dest}")
        p_media = (
            Path(popper_media.strip())
            if (popper_media is not None and popper_media.strip())
            else self._resolved_popper_media()
        )
        if p_media is None or not p_media.is_dir():
            raise ValueError("Set a valid PinUP Popper POPMedia folder before syncing media.")
        with self.lock:
            if self.job["status"] == "running":
                raise ValueError("Another scan or migration job is already running.")
            self.cancel_event.clear()
            self._job_counter += 1
            job_id = self._job_counter
            self.job = {
                "id": job_id,
                "kind": "media_sync_scan",
                "status": "running",
                "current": 0,
                "total": 0,
                "current_item": "Indexing Popper media folders...",
                "message": "Scanning Popper & VPX 10.9 media...",
                "error": "",
                "result": None,
            }

        kwargs: dict[str, Any] = {
            "stems": list(stems) if stems is not None else None,
            "direction": direction,
            "conflict_policy": conflict_policy,
            "archive_superseded": bool(archive_superseded),
            "include_metadata": bool(include_metadata),
            "popper_media": popper_media,
            "popper_db": popper_db,
            "dest_tables": dest_tables,
            "title_sort_style": title_sort_style,
            "hardlink_media": hardlink_media,
            "dedup_identical_hardlinks": bool(dedup_identical_hardlinks),
            "verify_same_size_crc": bool(verify_same_size_crc),
        }
        thread = threading.Thread(
            target=self._run_media_sync_preview_worker,
            args=(job_id, kwargs),
            daemon=True,
        )
        thread.start()
        return {"job": dict(self.job)}

    def _run_media_sync_preview_worker(self, job_id: int, kwargs: dict[str, Any]) -> None:
        def _on_progress(idx: int, total: int, label: str) -> None:
            with self.lock:
                self.job["current"] = idx
                self.job["total"] = total
                self.job["current_item"] = label
                if idx <= 0:
                    self.job["message"] = label or "Indexing Popper media folders..."
                else:
                    self.job["message"] = f"Scanning media for table {idx} of {total}..."

        try:
            plan_dict = self.media_sync_preview(
                **kwargs,
                progress_cb=_on_progress,
                cancel_check=self.cancel_event.is_set,
            )
            if self.cancel_event.is_set() or plan_dict.get("cancelled"):
                with self.lock:
                    self.job["status"] = "cancelled"
                    self.job["current_item"] = ""
                    self.job["message"] = "Media sync scan cancelled."
                return
            total = int(plan_dict.get("tables_scanned", 0))
            with self.lock:
                self.job["status"] = "done"
                self.job["current"] = total
                self.job["total"] = total
                self.job["current_item"] = ""
                self.job["result"] = {"plan": plan_dict}
                self.job["message"] = f"Media scan complete ({total} table(s))."
        except Exception as exc:
            traceback.print_exc()
            with self.lock:
                self.job["status"] = "error"
                self.job["current_item"] = ""
                self.job["error"] = str(exc)
                self.job["message"] = f"Media sync scan failed: {exc}"

    def media_sync_execute(
        self,
        *,
        selected_ids: Sequence[str] | None = None,
        stems: Sequence[str] | None = None,
        direction: str | None = None,
        conflict_policy: str | None = None,
        archive_superseded: bool | None = None,
        include_metadata: bool | None = None,
        popper_media: str | None = None,
        popper_db: str | None = None,
        dest_tables: str | None = None,
        title_sort_style: str | None = None,
        hardlink_media: bool | None = None,
        dedup_identical_hardlinks: bool | None = None,
        verify_same_size_crc: bool | None = None,
    ) -> dict[str, Any]:
        """Execute all or selected items from the planned two-way media sync."""
        with self.lock:
            plan = self.last_media_sync_plan
            prev_key = self._last_media_sync_key
            default_title_style = str(self.options.get("title_sort_style", "preserve") or "preserve").strip().lower() or "preserve"
            default_hl_media = bool(self.options.get("hardlink_media", False))

        need_replan = plan is None or prev_key is None
        if not need_replan and prev_key is not None:
            (
                prev_dest,
                prev_pmedia,
                prev_pdb,
                prev_dir,
                prev_policy,
                prev_arch,
                prev_stems,
                prev_meta,
                prev_title_style,
                prev_hl_media,
                prev_dedup,
                prev_verify_crc,
            ) = prev_key
            if dest_tables is not None and str(self._resolve_active_dest_tables(dest_tables)) != prev_dest:
                need_replan = True
            elif popper_media is not None and popper_media.strip() != prev_pmedia:
                need_replan = True
            elif popper_db is not None and popper_db.strip() != prev_pdb:
                need_replan = True
            elif direction is not None and direction.strip().casefold() != prev_dir:
                need_replan = True
            elif conflict_policy is not None and conflict_policy.strip().casefold() != prev_policy:
                need_replan = True
            elif archive_superseded is not None and bool(archive_superseded) != prev_arch:
                need_replan = True
            elif include_metadata is not None and bool(include_metadata) != prev_meta:
                need_replan = True
            elif title_sort_style is not None and (title_sort_style.strip().lower() or "preserve") != prev_title_style:
                need_replan = True
            elif hardlink_media is not None and bool(hardlink_media) != prev_hl_media:
                need_replan = True
            elif dedup_identical_hardlinks is not None and bool(dedup_identical_hardlinks) != prev_dedup:
                need_replan = True
            elif verify_same_size_crc is not None and bool(verify_same_size_crc) != prev_verify_crc:
                need_replan = True
            elif stems is not None:
                cand_stems = tuple(str(s).strip().casefold() for s in stems if str(s).strip())
                if cand_stems != prev_stems:
                    need_replan = True

        if need_replan:
            eff_dir = direction if direction is not None else (prev_key[3] if prev_key else "both")
            eff_pol = conflict_policy if conflict_policy is not None else (prev_key[4] if prev_key else "newest")
            eff_arch = bool(archive_superseded) if archive_superseded is not None else (prev_key[5] if prev_key else True)
            eff_meta = bool(include_metadata) if include_metadata is not None else (prev_key[7] if prev_key else False)
            eff_stems = stems if stems is not None else (prev_key[6] if prev_key else None)
            eff_pmedia = popper_media if popper_media is not None else (prev_key[1] if prev_key else None)
            eff_pdb = popper_db if popper_db is not None else (prev_key[2] if (prev_key and prev_key[2]) else None)
            eff_dest = dest_tables if dest_tables is not None else (prev_key[0] if prev_key else None)
            eff_title_style = (
                title_sort_style
                if title_sort_style is not None
                else (prev_key[8] if prev_key else default_title_style)
            )
            eff_hl_media = (
                bool(hardlink_media)
                if hardlink_media is not None
                else (prev_key[9] if prev_key else default_hl_media)
            )
            eff_dedup = (
                bool(dedup_identical_hardlinks)
                if dedup_identical_hardlinks is not None
                else (prev_key[10] if prev_key else False)
            )
            eff_verify_crc = (
                bool(verify_same_size_crc)
                if verify_same_size_crc is not None
                else (prev_key[11] if prev_key else False)
            )
            self.media_sync_preview(
                stems=eff_stems,
                direction=eff_dir,
                conflict_policy=eff_pol,
                archive_superseded=eff_arch,
                include_metadata=eff_meta,
                popper_media=eff_pmedia,
                popper_db=eff_pdb,
                dest_tables=eff_dest,
                title_sort_style=eff_title_style,
                hardlink_media=eff_hl_media,
                dedup_identical_hardlinks=eff_dedup,
                verify_same_size_crc=eff_verify_crc,
            )
            with self.lock:
                plan = self.last_media_sync_plan

        assert plan is not None
        exec_kwargs: dict[str, Any] = {
            "selected_ids": [str(sid) for sid in selected_ids] if selected_ids is not None else None,
            "dry_run": False,
        }
        try:
            sig = inspect.signature(core.execute_two_way_media_sync)
            if "title_sort_style" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                eff_exec_style = (
                    (
                        title_sort_style
                        or getattr(plan, "title_sort_style", None)
                        or default_title_style
                    ).strip().lower()
                    or "preserve"
                )
                exec_kwargs["title_sort_style"] = eff_exec_style
        except (TypeError, ValueError):
            pass
        result = core.execute_two_way_media_sync(plan, **exec_kwargs)
        with self.lock:
            ctx = self.manage109_ctx
        if ctx is not None and (
            result.copied_to_109 > 0
            or result.dedup_hardlinked > 0
            or result.metadata_updated_info > 0
        ):
            try:
                self._refresh_manage109_tables(ctx)
            except Exception:
                pass
        return result.to_dict()

    def _resolved_vpx109_exe(self, dest_tables: Path | None = None) -> tuple[Path | None, str]:
        with self.lock:
            explicit_exe = (self.paths.get("vpx109_exe") or "").strip()
            if dest_tables is None:
                if self.manage109_ctx is not None:
                    dest_tables = Path(self.manage109_ctx.dest_tables)
                else:
                    dest_raw = (self.paths.get("dest_tables") or "").strip()
                    dest_tables = Path(dest_raw) if dest_raw else None
        return core.find_vpx109_exe(
            dest_tables,
            explicit_exe=explicit_exe or None,
            popper_db=self._resolved_popper_db(),
        )

    def play_109_table(
        self,
        stem: str,
        *,
        pup_off: bool = False,
        _launcher: Any = None,
    ) -> dict[str, Any]:
        """Launch a VPX 10.9 table directly from the Web UI (normal or PuP-Off mode)."""
        stem_clean = (stem or "").strip()
        if not stem_clean:
            raise ValueError("Table stem is required.")
        dest_tables = self._resolve_active_dest_tables()

        with self.lock:
            cached_tables = list(self.manage109_tables)

        vpx_path: Path | None = None
        for t in cached_tables:
            if (
                t.stem.casefold() == stem_clean.casefold()
                or t.table_dir.name.casefold() == stem_clean.casefold()
            ):
                if t.vpx.is_file() and core.is_inside(t.vpx, dest_tables):
                    vpx_path = t.vpx
                    break

        if (
            vpx_path is None
            and "/" not in stem_clean
            and "\\" not in stem_clean
            and stem_clean not in {".", ".."}
        ):
            table_dir: Path | None = dest_tables / stem_clean
            if not table_dir.is_dir():
                table_dir = core._find_child_ci(dest_tables, stem_clean, want_dir=True)
            if table_dir is not None and table_dir.is_dir() and core.is_inside(table_dir, dest_tables):
                preferred = core._find_child_ci(table_dir, f"{stem_clean}.vpx", want_dir=False)
                if preferred is not None and core.is_inside(preferred, dest_tables):
                    vpx_path = preferred
                else:
                    vpx_files = sorted(
                        (
                            p
                            for p in table_dir.iterdir()
                            if p.is_file() and p.suffix.casefold() == ".vpx"
                        ),
                        key=lambda p: p.name.casefold(),
                    )
                    if vpx_files and core.is_inside(vpx_files[0], dest_tables):
                        vpx_path = vpx_files[0]

        if vpx_path is None:
            raise ValueError(f"10.9 table '{stem_clean}' not found under {dest_tables}.")

        exe_path, exe_src = self._resolved_vpx109_exe(dest_tables)
        if exe_path is None:
            raise ValueError(
                "VPX 10.9 executable (VPinballX_BGFX64.exe) not found. Set its path in Settings -> Shared Cabinet Paths."
            )

        if not pup_off:
            cmd = [str(exe_path), "-play", str(vpx_path)]
        else:
            table_dir = vpx_path.parent
            ini_candidates = [
                vpx_path.with_suffix(".ini"),
                core._find_child_ci(table_dir, f"{vpx_path.stem}.ini", want_dir=False),
                table_dir / f"{table_dir.name}.ini",
                core._find_child_ci(table_dir, f"{table_dir.name}.ini", want_dir=False),
            ]
            existing_text = ""
            for cand in ini_candidates:
                if cand is not None and cand.is_file():
                    existing_text = core.read_text(cand)
                    break
            merged_ini = core.merge_ini_section(
                existing_text,
                "Plugin.PUP",
                {"Enable": "0"},
                header_comment="Temporary PuP-Off override from vpx109-migrator Play (PuP Off)",
            )
            temp_ini = Path(tempfile.gettempdir()) / "VPinballX_migrator_pupoff.ini"
            core._atomic_write_bytes(temp_ini, merged_ini.encode("utf-8"))
            cmd = [str(exe_path), "-TableIni", str(temp_ini), "-play", str(vpx_path)]

        pid: int | None = None
        if _launcher is not None:
            launched = _launcher(cmd, cwd=str(exe_path.parent))
            if isinstance(launched, int):
                pid = launched
            elif launched is not None and hasattr(launched, "pid"):
                pid = int(launched.pid)
        else:
            popen_kwargs: dict[str, Any]
            if sys.platform == "win32":
                child_env = dict(os.environ)
                # Allow SDL3 / Windows GameInput to deliver analog plunger & joystick
                # axis events immediately even before Windows transfers foreground focus
                # from the browser to Visual Pinball Player.
                child_env["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"
                popen_kwargs = {
                    "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                    "env": child_env,
                }
            else:
                popen_kwargs = {"start_new_session": True}
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(exe_path.parent),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    close_fds=True,
                    **popen_kwargs,
                )
            except OSError as exc:
                raise ValueError(f"Failed to launch VPX 10.9: {exc}") from exc
            pid = proc.pid
            if sys.platform == "win32" and pid:
                _spawn_win32_vpx_focus_helper(proc, pid)

        return {
            "ok": True,
            "stem": stem_clean,
            "vpx_path": str(vpx_path),
            "exe_path": str(exe_path),
            "exe_source": exe_src,
            "pup_off": bool(pup_off),
            "command": cmd,
            "pid": pid,
        }

    def manage109_rename_preview(
        self,
        *,
        mode: str = "bulk",
        style: str = "library",
        library_sort: bool | None = None,
        vps_only: bool = False,
        stems: Sequence[str] | None = None,
        old_folder: str = "",
        new_folder: str = "",
        renames: Sequence[dict[str, str]] | None = None,
        rename_table_media: bool = True,
        rename_popper_media: bool = True,
        update_info: bool = True,
        title_sort_style: str | None = None,
    ) -> dict[str, Any]:
        """Build a dry-run preview plan for single, bulk, normalize, or custom VPX 10.9 table renames."""
        dest = self._resolve_active_dest_tables()
        if not dest.is_dir():
            raise ValueError(f"VPX 10.9 Tables folder does not exist: {dest}")
        db = self._resolved_popper_db()
        pmedia = self._resolved_popper_media()

        eff_mode = str(mode or "bulk").strip().casefold()
        has_custom_renames = renames is not None and len(renames) > 0
        if eff_mode == "custom" or has_custom_renames:
            if not renames:
                raise ValueError("renames list is required for custom table rename.")
            pairs: list[tuple[str, str]] = []
            for idx, row in enumerate(renames):
                if not isinstance(row, dict):
                    raise ValueError(
                        f"renames[{idx}] must be an object with old_folder and new_folder."
                    )
                old_f = str(row.get("old_folder") or "").strip()
                new_f = str(row.get("new_folder") or "").strip()
                if not old_f or not new_f:
                    raise ValueError(
                        f"renames[{idx}] requires non-empty old_folder and new_folder."
                    )
                pairs.append((old_f, new_f))
            with self.lock:
                opt_lib_sort = bool(self.options.get("library_sort_tables", False))
            if title_sort_style is not None and title_sort_style.strip():
                eff_title_style = title_sort_style.strip().lower()
            elif library_sort is not None:
                eff_title_style = "library" if library_sort else "strict"
            else:
                eff_title_style = "library" if opt_lib_sort else "preserve"
            plan = core.plan_table_renames(
                dest,
                pairs,
                popper_db=db,
                popper_media=pmedia,
                rename_table_media=bool(rename_table_media),
                rename_popper_media=bool(rename_popper_media),
                update_info=bool(update_info),
                title_sort_style=eff_title_style,
            )
        elif eff_mode == "normalize":
            with self.lock:
                ctx = self.manage109_ctx
                opt_lib_sort = bool(self.options.get("library_sort_tables", False))
            eff_lib_sort = bool(library_sort) if library_sort is not None else opt_lib_sort
            vps_cat = ctx.vps_catalog if ctx is not None else None
            if vps_cat is None:
                vps_cat = self._get_vps_catalog(dest)
            plan = core.plan_bulk_normalize_renames(
                dest,
                library_sort=eff_lib_sort,
                vps_only=bool(vps_only),
                stems=list(stems or ()),
                vps_catalog=vps_cat,
                popper_db=db,
                popper_media=pmedia,
                rename_table_media=bool(rename_table_media),
                rename_popper_media=bool(rename_popper_media),
                update_info=bool(update_info),
            )
        elif eff_mode == "single":
            old_clean = (old_folder or "").strip()
            new_clean = (new_folder or "").strip()
            if not old_clean or not new_clean:
                raise ValueError("Both old_folder and new_folder are required for single table rename.")
            with self.lock:
                lib_sort = bool(self.options.get("library_sort_tables", False))
            eff_title_style = (
                (title_sort_style or ("library" if lib_sort else "preserve")).strip().lower()
                or "preserve"
            )
            plan = core.plan_table_renames(
                dest,
                [(old_clean, new_clean)],
                popper_db=db,
                popper_media=pmedia,
                rename_table_media=bool(rename_table_media),
                rename_popper_media=bool(rename_popper_media),
                update_info=bool(update_info),
                title_sort_style=eff_title_style,
            )
        elif eff_mode == "bulk":
            eff_style = "strict" if str(style or "").strip().casefold() == "strict" else "library"
            plan = core.plan_bulk_sort_renames(
                dest,
                style=eff_style,
                stems=list(stems or ()),
                popper_db=db,
                popper_media=pmedia,
                rename_table_media=bool(rename_table_media),
                rename_popper_media=bool(rename_popper_media),
                update_info=bool(update_info),
            )
        else:
            raise ValueError(
                f"Invalid rename mode: {mode!r} (expected 'single', 'bulk', 'normalize', or 'custom')."
            )
        return {"plan": plan}

    def manage109_rename_execute(
        self,
        *,
        mode: str = "bulk",
        style: str = "library",
        library_sort: bool | None = None,
        vps_only: bool = False,
        stems: Sequence[str] | None = None,
        old_folder: str = "",
        new_folder: str = "",
        renames: Sequence[dict[str, str]] | None = None,
        selected_folders: Sequence[str] | None = None,
        rename_table_media: bool = True,
        rename_popper_media: bool = True,
        update_info: bool = True,
        title_sort_style: str | None = None,
    ) -> dict[str, Any]:
        """Execute single, bulk, normalize, or custom VPX 10.9 table renames and refresh cached state."""
        dest = self._resolve_active_dest_tables()
        db = self._resolved_popper_db()
        has_custom_renames = renames is not None and len(renames) > 0
        if has_custom_renames:
            preview = self.manage109_rename_preview(
                mode="custom",
                library_sort=library_sort,
                vps_only=vps_only,
                renames=renames,
                rename_table_media=rename_table_media,
                rename_popper_media=rename_popper_media,
                update_info=update_info,
                title_sort_style=title_sort_style,
            )
        else:
            preview = self.manage109_rename_preview(
                mode=mode,
                style=style,
                library_sort=library_sort,
                vps_only=vps_only,
                stems=stems,
                old_folder=old_folder,
                new_folder=new_folder,
                renames=None,
                rename_table_media=rename_table_media,
                rename_popper_media=rename_popper_media,
                update_info=update_info,
                title_sort_style=title_sort_style,
            )
        plan = preview["plan"]
        if selected_folders is not None:
            sel_cf = {str(s).strip().casefold() for s in selected_folders if str(s).strip()}
            plan["items"] = [
                it
                for it in (plan.get("items") or [])
                if str(it.get("old_folder") or "").strip().casefold() in sel_cf
            ]
        try:
            res = core.execute_table_renames(
                plan, dest_tables=dest, popper_db=db, dry_run=False
            )
        except RuntimeError as exc:
            raise ValueError(str(exc)) from exc

        payload: dict[str, Any] = {"result": res, "plan": plan}
        with self.lock:
            ctx = self.manage109_ctx
            ini_check = self.last_vpx109_ini_check
            has_plans = bool(self.last_plans)
        if ctx is not None:
            fresh = self._refresh_manage109_tables(ctx)
            payload["scan"] = self._manage109_summary(
                ctx.dest_tables, fresh, ctx, ini_check
            )
        if has_plans:
            with self.lock:
                self._refresh_transition_meta()
        return payload

    def _configured_dest_tables(self) -> Path | None:
        with self.lock:
            if self.manage109_ctx is not None:
                return Path(self.manage109_ctx.dest_tables)
            raw = (self.paths.get("dest_tables") or "").strip()
            if raw:
                return Path(raw)
            if self.last_dest is not None:
                return Path(self.last_dest)
        return None

    def _require_dest_tables(self) -> Path:
        dest = self._configured_dest_tables()
        if dest is None:
            raise ValueError("VPX 10.9 Tables folder is not configured.")
        if not dest.is_dir():
            raise ValueError(f"VPX 10.9 Tables folder does not exist: {dest}")
        return dest

    def _resolved_manage109_popper_db(self) -> Path | None:
        with self.lock:
            ctx = self.manage109_ctx
        if ctx is not None and ctx.popper_db_path is not None and ctx.popper_db_path.is_file():
            return ctx.popper_db_path
        return self._resolved_popper_db()

    def _resolved_emu109_name(self) -> str:
        with self.lock:
            opt_name = str(self.options.get("emu109_name") or "").strip()
            snap_name = (self.last_popper_status.emu109_name or "").strip()
        return opt_name or snap_name or core.DEFAULT_POPPER_109_EMU_NAME

    def _resolve_folder_for_stem(self, stem: str, dest: Path | None = None) -> str:
        """Resolve a Manage 10.9 ``stem`` (either folder name or primary ``.vpx`` stem) to its folder name."""
        clean = (stem or "").strip()
        if not clean:
            return clean
        clean_cf = clean.casefold()
        with self.lock:
            cached = list(self.manage109_tables)
        for t in cached:
            fn = (t.folder_name or t.table_dir.name or "").strip()
            if fn and fn.casefold() == clean_cf:
                return fn
            if t.stem.casefold() == clean_cf or t.vpx.stem.casefold() == clean_cf:
                return fn or t.stem
        if dest is not None and dest.is_dir():
            direct = core._find_child_ci(dest, clean, want_dir=True)
            if direct is not None and direct.is_dir():
                return direct.name
            try:
                for child in dest.iterdir():
                    if not child.is_dir():
                        continue
                    vpx_hit = core._find_child_ci(child, f"{clean}.vpx", want_dir=False)
                    if vpx_hit is not None and vpx_hit.is_file():
                        return child.name
            except OSError:
                pass
        return clean

    def manage109_delete_preview(
        self,
        stems: list[str],
        *,
        mode: str = "trash",
        remove_popper_db: bool = True,
        remove_popper_media: bool = True,
    ) -> dict[str, Any]:
        """Preview Move-to-Trash or Permanent Delete for selected VPX 10.9 tables."""
        dest = self._require_dest_tables()
        resolved_stems = [self._resolve_folder_for_stem(s, dest) for s in stems]
        popper_db = self._resolved_manage109_popper_db()
        popper_media = self._resolved_popper_media()
        emu109_name = self._resolved_emu109_name()
        plan = core.plan_delete_109_tables(
            dest,
            resolved_stems,
            popper_db=popper_db,
            popper_media=popper_media,
            emu109_name=emu109_name,
            mode=mode,
            remove_popper_db=bool(remove_popper_db),
            remove_popper_media=bool(remove_popper_media),
        )
        return {**plan, "ok": True}

    def manage109_delete_execute(
        self,
        stems: list[str],
        *,
        mode: str = "trash",
        remove_popper_db: bool = True,
        remove_popper_media: bool = True,
        confirm_permanent: bool = False,
    ) -> dict[str, Any]:
        """Execute Move-to-Trash or Permanent Delete for selected VPX 10.9 tables."""
        dest = self._require_dest_tables()
        resolved_stems = [self._resolve_folder_for_stem(s, dest) for s in stems]
        popper_db = self._resolved_manage109_popper_db()
        popper_media = self._resolved_popper_media()
        emu109_name = self._resolved_emu109_name()
        plan = core.plan_delete_109_tables(
            dest,
            resolved_stems,
            popper_db=popper_db,
            popper_media=popper_media,
            emu109_name=emu109_name,
            mode=mode,
            remove_popper_db=bool(remove_popper_db),
            remove_popper_media=bool(remove_popper_media),
        )
        res = core.execute_delete_109_tables(
            plan, confirm_permanent=bool(confirm_permanent)
        )
        deleted_cf = {
            str(s).strip().casefold()
            for s in (res.get("deleted_tables") or [])
            if str(s).strip()
        }
        if deleted_cf:
            with self.lock:
                if self.manage109_tables:
                    self.manage109_tables = [
                        t
                        for t in self.manage109_tables
                        if t.stem.casefold() not in deleted_cf
                        and (not t.folder_name or t.folder_name.casefold() not in deleted_cf)
                    ]
                if core.default_scan_snapshot_path(dest).is_file():
                    snap_cache = _manage109._load_scan_snapshot_cache(dest)
                    snap_tables = snap_cache.get("tables")
                    if isinstance(snap_tables, dict):
                        snap_dirty = False
                        for k in [
                            key for key in snap_tables if str(key).casefold() in deleted_cf
                        ]:
                            snap_tables.pop(k, None)
                            snap_dirty = True
                        if snap_dirty:
                            _manage109._save_scan_snapshot_cache(dest, snap_cache)
                if core.default_scan_cache_path(dest).is_file():
                    meta_cache = _manage109._load_scan_meta_cache(dest)
                    meta_dirty = False
                    for sec_name in ("vpx", "b2s"):
                        sec_map = meta_cache.get(sec_name)
                        if isinstance(sec_map, dict):
                            for k in [
                                key
                                for key in sec_map
                                if str(key).split("/", 1)[0].casefold() in deleted_cf
                            ]:
                                sec_map.pop(k, None)
                                meta_dirty = True
                    if meta_dirty:
                        _manage109._save_scan_meta_cache(dest, meta_cache)
        return res

    def manage109_list_deleted(self) -> dict[str, Any]:
        """List Move-to-Trash deletion batches for the configured VPX 10.9 Tables folder."""
        dest = self._configured_dest_tables()
        trash_root = core.default_delete109_trash_root(dest) if dest is not None else None
        batches = core.list_deleted_109_batches(trash_root)
        return {
            "ok": True,
            "trash_root": str(trash_root) if trash_root is not None else "",
            "batches": batches,
        }

    def manage109_restore_deleted(
        self,
        batch_id: str,
        stem: str,
        *,
        restore_popper_db: bool = True,
        restore_popmedia: bool = True,
    ) -> dict[str, Any]:
        """Restore a deleted VPX 10.9 table from a Move-to-Trash batch."""
        dest = self._configured_dest_tables()
        if dest is None:
            raise ValueError("VPX 10.9 Tables folder is not configured.")
        trash_root = core.default_delete109_trash_root(dest)
        res = core.restore_deleted_109_table(
            trash_root,
            batch_id,
            stem,
            restore_popper_db=bool(restore_popper_db),
            restore_popmedia=bool(restore_popmedia),
        )
        with self.lock:
            ctx = self.manage109_ctx
            has_tables = bool(self.manage109_tables)
        if ctx is not None and has_tables and Path(ctx.dest_tables) == dest:
            restored_stem = str(res.get("stem") or stem).strip()
            if restored_stem:
                self._refresh_manage109_tables(ctx, stems=[restored_stem])
        return res

    def manage109_purge_deleted(self, batch_id: str) -> dict[str, Any]:
        """Permanently purge a Move-to-Trash deletion batch."""
        dest = self._configured_dest_tables()
        if dest is None:
            raise ValueError("VPX 10.9 Tables folder is not configured.")
        trash_root = core.default_delete109_trash_root(dest)
        return core.purge_deleted_109_batch(trash_root, batch_id)

    def manage109_get_info(self, stem: str) -> dict[str, Any]:
        """Read editable `.info` and PinUP Popper 10.9 metadata for one VPX 10.9 table."""
        dest = self._require_dest_tables()
        folder_stem = self._resolve_folder_for_stem(stem, dest)
        popper_db = self._resolved_manage109_popper_db()
        emu109_name = self._resolved_emu109_name()
        data = core.read_editable_table_info(
            dest,
            folder_stem,
            popper_db=popper_db,
            emu109_name=emu109_name,
        )
        return {**data, "ok": True}

    def manage109_save_info(
        self,
        stem: str,
        fields: dict[str, Any],
        *,
        update_popper: bool = True,
    ) -> dict[str, Any]:
        """Save editable metadata to `<Table>.info` and optionally `PUPDatabase.db`."""
        dest = self._require_dest_tables()
        folder_stem = self._resolve_folder_for_stem(stem, dest)
        popper_db = self._resolved_manage109_popper_db()
        emu109_name = self._resolved_emu109_name()
        res = core.save_editable_table_info(
            dest,
            folder_stem,
            fields,
            popper_db=popper_db,
            emu109_name=emu109_name,
            update_popper=bool(update_popper),
        )
        stem_cf = str(res.get("stem") or stem).strip().casefold()
        info_path_str = str(res.get("info_path") or "").strip()
        new_info_meta: dict[str, Any] | None = None
        if info_path_str and Path(info_path_str).is_file():
            try:
                new_info_meta = _vps.read_info_vps_fields(Path(info_path_str))
            except Exception:
                new_info_meta = None
        with self.lock:
            for t in self.manage109_tables:
                if t.stem.casefold() == stem_cf or (
                    t.folder_name and t.folder_name.casefold() == stem_cf
                ):
                    t.has_info = True
                    if new_info_meta is not None:
                        t.info_meta = dict(new_info_meta)
            if core.default_scan_snapshot_path(dest).is_file():
                snap_cache = _manage109._load_scan_snapshot_cache(dest)
                snap_tables = snap_cache.get("tables")
                if isinstance(snap_tables, dict):
                    entry = snap_tables.get(stem_cf)
                    if isinstance(entry, dict) and isinstance(entry.get("status"), dict):
                        entry["status"]["has_info"] = True
                        if new_info_meta is not None:
                            entry["status"]["info_meta"] = dict(new_info_meta)
                        _manage109._save_scan_snapshot_cache(dest, snap_cache)
        return res

    def _resolve_include_prereleases(
        self,
        *,
        include_prereleases: bool | None = None,
        stable_only: bool | None = None,
    ) -> bool:
        if include_prereleases is not None:
            return bool(include_prereleases)
        if stable_only is not None:
            return not bool(stable_only)
        if "update_include_prereleases" in self.options:
            return bool(self.options.get("update_include_prereleases", False))
        if "update_stable_only" in self.options:
            return not bool(self.options["update_stable_only"])
        return bool(core.default_update_include_prereleases())

    def get_update_status(self) -> dict[str, Any]:
        """Return the cached update check status (or a non-blocking default unchecked payload)."""
        with self.lock:
            include_pre = self._resolve_include_prereleases()
            stable_only = not include_pre
            check_on_startup = bool(self.options.get("check_updates_on_startup", True))
            if self._update_cache is not None:
                cached = dict(self._update_cache)
                if isinstance(cached.get("asset"), dict):
                    cached["asset"] = dict(cached["asset"])
                cached["include_prereleases"] = include_pre
                cached["stable_only"] = stable_only
                cached["check_updates_on_startup"] = check_on_startup
                return cached
            git_repo = core.is_git_checkout(self.app_root)
        return {
            "ok": True,
            "checked": False,
            "current_version": core.__version__,
            "include_prereleases": include_pre,
            "stable_only": stable_only,
            "check_updates_on_startup": check_on_startup,
            "is_git_checkout": git_repo,
            "update_available": False,
            "latest_version": "",
            "latest_tag": "",
            "is_prerelease": False,
            "release_name": "",
            "release_url": "",
            "published_at": "",
            "release_notes": "",
            "asset": None,
            "can_self_update": False,
            "preserved_items": list(core.PRESERVED_ITEMS_NOTE),
            "checked_at": "",
            "error": "",
        }

    def check_for_updates(
        self,
        *,
        include_prereleases: bool | None = None,
        stable_only: bool | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Query GitHub Releases for updates with a 5-minute TTL cache."""
        with self.lock:
            eff_include = self._resolve_include_prereleases(
                include_prereleases=include_prereleases,
                stable_only=stable_only,
            )
            eff_stable_only = not eff_include
            check_on_startup = bool(self.options.get("check_updates_on_startup", True))
            if (
                not force
                and self._update_cache is not None
                and (time.monotonic() - self._update_cache_ts) < 300.0
                and self._update_cache.get("include_prereleases") == eff_include
            ):
                cached = dict(self._update_cache)
                if isinstance(cached.get("asset"), dict):
                    cached["asset"] = dict(cached["asset"])
                cached["include_prereleases"] = eff_include
                cached["stable_only"] = eff_stable_only
                cached["check_updates_on_startup"] = check_on_startup
                return cached
            app_root = self.app_root
            api_url = self._update_api_url

        try:
            res = core.check_for_updates(
                current_version=core.__version__,
                stable_only=eff_stable_only,
                include_prereleases=eff_include,
                app_root=app_root,
                api_url=api_url,
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return {
                "ok": False,
                "checked": True,
                "current_version": core.__version__,
                "include_prereleases": eff_include,
                "stable_only": eff_stable_only,
                "check_updates_on_startup": check_on_startup,
                "is_git_checkout": core.is_git_checkout(app_root),
                "update_available": False,
                "latest_version": "",
                "latest_tag": "",
                "is_prerelease": False,
                "release_name": "",
                "release_url": "",
                "published_at": "",
                "release_notes": "",
                "asset": None,
                "can_self_update": False,
                "preserved_items": list(core.PRESERVED_ITEMS_NOTE),
                "checked_at": "",
                "error": str(exc),
            }

        res["checked"] = True
        res["check_updates_on_startup"] = check_on_startup
        res["error"] = ""
        with self.lock:
            self._update_cache = dict(res)
            self._update_cache_ts = time.monotonic()
        return dict(res)

    def apply_update(
        self,
        *,
        include_prereleases: bool | None = None,
        stable_only: bool | None = None,
        restart: bool = True,
        shutdown_fn: Any = None,
    ) -> dict[str, Any]:
        """Download, stage, and apply an available release update, then optionally restart."""
        with self.lock:
            eff_include = self._resolve_include_prereleases(
                include_prereleases=include_prereleases,
                stable_only=stable_only,
            )
            eff_stable_only = not eff_include
            app_root = self.app_root
            restart_cmd = list(self.restart_cmd)

        status = self.check_for_updates(
            include_prereleases=eff_include,
            stable_only=eff_stable_only,
            force=False,
        )
        if not status.get("ok"):
            raise RuntimeError(str(status.get("error") or "Update check failed."))
        if status.get("is_git_checkout"):
            raise RuntimeError(
                "In-place ZIP update is disabled inside a git checkout; run 'git pull' instead."
            )
        if not status.get("update_available"):
            raise ValueError(f"Already up to date (version {core.__version__}).")
        asset = status.get("asset")
        if not isinstance(asset, dict) or not asset.get("url"):
            raise RuntimeError("No downloadable update asset found for the latest release.")

        staged = core.download_and_stage_update(
            str(asset["url"]),
            expected_version=str(status.get("latest_version") or ""),
            expected_sha256=str(asset.get("sha256") or ""),
            app_root=app_root,
        )
        applied = core.apply_staged_update(
            Path(staged["payload_root"]),
            app_root,
            current_version=core.__version__,
        )

        with self.lock:
            self._update_cache = None
            self._update_cache_ts = 0.0

        will_restart = bool(restart and restart_cmd and callable(shutdown_fn))
        if will_restart:
            restart_env: dict[str, str] | None = None
            if self.lan_mode and self.session_cookie_value:
                restart_env = {"VPX109_RESTART_SESSION_COOKIE": self.session_cookie_value}

            def _trigger_restart() -> None:
                core.spawn_restart_helper(
                    app_root, restart_cmd, os.getpid(), extra_env=restart_env
                )
                shutdown_fn()

            timer = threading.Timer(0.45, _trigger_restart)
            timer.daemon = True
            timer.start()

        return {**applied, "restarting": will_restart}

    def _allow_open_path(self, raw_path: str | Path | None) -> None:
        raw = str(raw_path or "").strip()
        if not raw:
            return
        try:
            self.allowed_open_paths.add(str(Path(raw).resolve()))
        except OSError:
            pass

    def _effective_dof_api_key(self, override_key: str | None = None) -> tuple[str, str]:
        with self.lock:
            if override_key is not None and str(override_key).strip():
                return str(override_key).strip(), "session"
            if self._dof_api_key:
                return self._dof_api_key, (self._dof_api_key_source or "session")
        env_key = os.environ.get("DOF_API_KEY", "").strip()
        if env_key:
            return env_key, "env"
        return "", ""

    def _dof_sync_state_path(self) -> Path:
        with self.lock:
            if self._dof_sync_state_path_override is not None:
                return Path(self._dof_sync_state_path_override)
            cfg_raw = (self.config_path or "").strip()
            if cfg_raw:
                return Path(cfg_raw).parent / "dof_sync_state.json"
            return self.app_root / "dof_sync_state.json"

    def _detect_dof_dirs(self, explicit_override: str | None = None) -> dict[str, Any]:
        with self.lock:
            exp_raw = (
                str(explicit_override).strip()
                if explicit_override is not None and str(explicit_override).strip()
                else (self.paths.get("dof_config_dir") or "").strip()
            )
            dest_raw = (self.paths.get("dest_tables") or "").strip()
            dest_p = Path(dest_raw) if dest_raw else None
            if (
                self.last_vpx109_ini_check is not None
                and self.last_vpx109_ini_check.ini_path is not None
            ):
                vpx109_ini: Path | None = self.last_vpx109_ini_check.ini_path
            else:
                vpx109_ini = core.find_vpx109_ini(None, dest_p)
            src_vpx_raw = (self.paths.get("source_vpx") or "").strip()
            if src_vpx_raw:
                vpx_root: Path | None = Path(src_vpx_raw)
            elif dest_p is not None:
                vpx_root = dest_p.parent
            else:
                vpx_root = None
            scan_root_p = Path(self.scan_root) if (self.scan_root or "").strip() else None

        return core.detect_dof_config_dirs(
            explicit_dir=Path(exp_raw) if exp_raw else None,
            vpx109_ini=vpx109_ini,
            vpx_root=vpx_root,
            scan_root=scan_root_p,
        )

    def dof_status(self, *, dof_config_dir: str | None = None) -> dict[str, Any]:
        """Return non-blocking DOF Config Tool detection, key source, and update state."""
        dirs = self._detect_dof_dirs(dof_config_dir)
        sync_state = core.load_dof_sync_state(self._dof_sync_state_path())
        with self.lock:
            eff_key, eff_src = self._effective_dof_api_key()
            save_key = bool(self.options.get("save_dof_api_key", False))
            sync_sec = bool(self.options.get("dof_sync_secondary", True))
            check_startup = bool(self.options.get("check_dof_updates_on_startup", True))
            self._allow_open_path(dirs.get("primary_dir"))
            self._allow_open_path(dirs.get("secondary_dir"))

        remote_ver = str(sync_state.get("last_remote_version") or "").strip()
        local_last_updated = str(dirs.get("last_updated") or "").strip()
        local_ver = str(dirs.get("local_version") or "").strip()
        delta = core.compute_dof_version_delta(
            remote_ver,
            local_version=local_ver,
            sync_state=sync_state,
        )
        update_available = core.evaluate_dof_update_available(
            remote_ver,
            sync_state,
            local_last_updated=local_last_updated,
            local_version=local_ver,
        )
        return {
            "ok": True,
            "found": bool(dirs.get("found", False)),
            "dof_root": str(dirs.get("dof_root") or ""),
            "primary_dir": str(dirs.get("primary_dir") or ""),
            "secondary_dir": str(dirs.get("secondary_dir") or ""),
            "same_target": bool(dirs.get("same_target", False)),
            "source": str(dirs.get("source") or ""),
            "existing_count": int(dirs.get("existing_count") or 0),
            "existing_files": list(dirs.get("existing_files") or []),
            "last_updated": local_last_updated,
            "local_version": delta["local_version"],
            "revisions_behind": delta["revisions_behind"],
            "has_dof_api_key": bool(eff_key),
            "dof_api_key_source": eff_src,
            "dof_key_verified": bool(self._dof_key_verified and eff_key),
            "dof_key_error": str(self._dof_key_error or ""),
            "save_dof_api_key": save_key,
            "dof_sync_secondary": sync_sec,
            "check_dof_updates_on_startup": check_startup,
            "update_available": bool(update_available),
            "last_checked_at": float(sync_state.get("last_checked_at") or 0.0),
            "last_remote_version": remote_ver,
            "last_synced_at": float(sync_state.get("last_synced_at") or 0.0),
            "last_synced_version": str(sync_state.get("last_synced_version") or ""),
            "throttled": False,
            "error": "",
        }

    def dof_set_api_key(
        self,
        *,
        api_key: str = "",
        clear: bool = False,
        save_to_config: bool | None = None,
        verify: bool = True,
    ) -> dict[str, Any]:
        """Verify, store, or clear the DOF Config Tool API key in session and optionally migrate_vpx109.ini."""
        if clear:
            with self.lock:
                cfg_raw = (self.config_path or "").strip()
                cfg_path = Path(cfg_raw) if cfg_raw else None
                self._dof_api_key = ""
                self._dof_api_key_source = ""
                self._dof_key_verified = False
                self._dof_key_error = ""
                self.options["save_dof_api_key"] = False
                if cfg_path is not None and cfg_path.is_file():
                    self.save_config(cfg_path, dict(self.paths), dict(self.options))
            return self.dof_status()

        setting_new_key = bool(api_key or save_to_config is None)
        cleaned = ""
        if setting_new_key:
            cleaned = core.validate_dof_api_key(api_key)
            if verify:
                with self.lock:
                    api_url = self._dof_api_url
                try:
                    core.verify_dof_api_key(cleaned, api_url=api_url)
                except (ValueError, RuntimeError, OSError) as exc:
                    with self.lock:
                        self._dof_key_error = str(exc)
                        if not self._dof_api_key:
                            self._dof_key_verified = False
                    raise

        with self.lock:
            cfg_raw = (self.config_path or "").strip()
            cfg_path = Path(cfg_raw) if cfg_raw else None
            if setting_new_key:
                self._dof_api_key = cleaned
                self._dof_api_key_source = "session"
                self._dof_key_verified = bool(verify)
                self._dof_key_error = ""
            if save_to_config is not None:
                self.options["save_dof_api_key"] = bool(save_to_config)
                if not self.options["save_dof_api_key"] and self._dof_api_key_source == "config":
                    self._dof_api_key_source = "session" if self._dof_api_key else ""
            should_save = bool(self.options.get("save_dof_api_key", False)) or (
                save_to_config is False and cfg_path is not None and cfg_path.is_file()
            )
            if should_save and cfg_path is not None:
                self.save_config(cfg_path, dict(self.paths), dict(self.options))
        return self.dof_status()

    def dof_check_updates(
        self,
        *,
        api_key: str | None = None,
        auto: bool = False,
        dof_config_dir: str | None = None,
    ) -> dict[str, Any]:
        """Check DOF Config Tool for remote config updates, respecting daily auto-check throttling."""
        state_path = self._dof_sync_state_path()
        sync_state = core.load_dof_sync_state(state_path)
        with self.lock:
            if api_key is not None and str(api_key).strip():
                try:
                    cleaned = core.validate_dof_api_key(str(api_key))
                except ValueError as exc:
                    return {
                        **self.dof_status(dof_config_dir=dof_config_dir),
                        "ok": False,
                        "checked_now": False,
                        "throttled": False,
                        "error": str(exc),
                    }
                self._dof_api_key = cleaned
                self._dof_api_key_source = "session"
            eff_key, _eff_src = self._effective_dof_api_key(api_key)
            check_startup = bool(self.options.get("check_dof_updates_on_startup", True))
            version_url = self._dof_version_url or self._dof_api_url

        if auto:
            has_target = bool(eff_key) or bool(
                self._detect_dof_dirs(dof_config_dir).get("found")
            )
            if (
                not check_startup
                or not has_target
                or not core.is_dof_auto_check_due(sync_state)
            ):
                return {
                    **self.dof_status(dof_config_dir=dof_config_dir),
                    "checked_now": False,
                    "throttled": True,
                }

        try:
            remote_ver = core.check_dof_remote_version(
                api_key=eff_key or None,
                api_url=version_url,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            return {
                **self.dof_status(dof_config_dir=dof_config_dir),
                "ok": False,
                "checked_now": True,
                "throttled": False,
                "error": str(exc),
            }

        sync_state["last_checked_at"] = time.time()
        sync_state["last_remote_version"] = remote_ver
        core.save_dof_sync_state(state_path, sync_state)
        return {
            **self.dof_status(dof_config_dir=dof_config_dir),
            "checked_now": True,
            "throttled": False,
        }

    def dof_sync_config(
        self,
        *,
        api_key: str | None = None,
        dof_config_dir: str | None = None,
        save_api_key: bool | None = None,
        sync_secondary: bool | None = None,
    ) -> dict[str, Any]:
        """Download and safely extract the cabinet's DOF Config Tool archive."""
        explicit_key = str(api_key).strip() if (api_key is not None and str(api_key).strip()) else ""
        with self.lock:
            eff_key, _eff_src = self._effective_dof_api_key(api_key)
            if not eff_key:
                raise ValueError("Enter your DOF Config Tool API key first.")
            eff_key = core.validate_dof_api_key(eff_key)
            eff_sync_sec = (
                bool(sync_secondary)
                if sync_secondary is not None
                else bool(self.options.get("dof_sync_secondary", True))
            )
            api_url = self._dof_api_url
            version_url = self._dof_version_url or (
                self._dof_api_url
                if not str(self._dof_api_url).lower().startswith("file://")
                else None
            )

        dirs = self._detect_dof_dirs(dof_config_dir)
        primary_str = str(dirs.get("primary_dir") or "").strip()
        if not primary_str:
            raise ValueError(
                "DOF Config folder could not be detected. Set your DOF Config Folder path in Settings."
            )
        secondary_str = str(dirs.get("secondary_dir") or "").strip()
        try:
            res = core.sync_dof_config(
                eff_key,
                Path(primary_str),
                secondary_dir=(Path(secondary_str) if secondary_str else None),
                sync_secondary=eff_sync_sec,
                api_url=api_url,
            )
        except ValueError as exc:
            with self.lock:
                self._dof_key_error = str(exc)
                self._dof_key_verified = False
            raise
        with self.lock:
            self._dof_key_verified = True
            self._dof_key_error = ""

        state_path = self._dof_sync_state_path()
        sync_state = core.load_dof_sync_state(state_path)
        now = time.time()
        sync_state["last_synced_at"] = now
        sync_state["last_checked_at"] = now
        sync_state["last_file_count"] = int(res.get("file_count") or 0)
        remote_ver = str(sync_state.get("last_remote_version") or "").strip()
        if version_url:
            try:
                fetched_ver = core.check_dof_remote_version(eff_key, api_url=version_url)
                if fetched_ver:
                    remote_ver = fetched_ver
            except Exception:
                pass
        local_ver = str(res.get("local_version") or "").strip()
        if remote_ver:
            sync_state["last_remote_version"] = remote_ver
        elif local_ver:
            sync_state["last_remote_version"] = local_ver
        sync_state["last_synced_version"] = (
            local_ver or remote_ver or str(res.get("updated_at") or "").strip()
        )
        core.save_dof_sync_state(state_path, sync_state)

        changed_roms = {
            r.casefold()
            for r in (res.get("tables_added") or []) + (res.get("tables_updated") or [])
            if r
        }
        matched_set: set[str] = set()
        with self.lock:
            if changed_roms:
                for t in self.manage109_tables:
                    rom_candidates = [
                        x.strip()
                        for x in (t.rom, t.rom_alias_lhs, t.rom_alias_target)
                        if x and x.strip()
                    ]
                    rom_cfs = {x.casefold() for x in rom_candidates}
                    if rom_cfs & changed_roms:
                        matched_rom = next(
                            x for x in rom_candidates if x.casefold() in changed_roms
                        )
                        matched_set.add(f"{t.folder_name or t.stem} ({matched_rom})")
            if explicit_key:
                self._dof_api_key = eff_key
                self._dof_api_key_source = "session"
            if dof_config_dir is not None and str(dof_config_dir).strip():
                self.paths["dof_config_dir"] = str(dof_config_dir).strip()
            if save_api_key is not None:
                self.options["save_dof_api_key"] = bool(save_api_key)
                if not self.options["save_dof_api_key"] and self._dof_api_key_source == "config":
                    self._dof_api_key_source = "session" if self._dof_api_key else ""
            cfg_raw = (self.config_path or "").strip()
            cfg_path = Path(cfg_raw) if cfg_raw else None
            if cfg_path is not None:
                want_save = bool(self.options.get("save_dof_api_key", False))
                should_persist = (
                    (save_api_key is True)
                    or (save_api_key is False and cfg_path.is_file())
                    or (want_save and bool(explicit_key))
                )
                if should_persist:
                    self.save_config(cfg_path, dict(self.paths), dict(self.options))
            self._allow_open_path(res.get("primary_dir"))
            self._allow_open_path(res.get("secondary_dir"))
            self._allow_open_path(res.get("backup_dir"))

        matched_labels = sorted(matched_set, key=str.casefold)
        return {
            **res,
            "installed_changed_tables": matched_labels[:25],
            "installed_changed_count": len(matched_labels),
            "status": self.dof_status(dof_config_dir=dof_config_dir),
        }

    def _effective_vpxmedia_api_key(self, override_key: str | None = None) -> tuple[str, str]:
        with self.lock:
            if override_key is not None and str(override_key).strip():
                return str(override_key).strip(), "session"
            if self._vpxmedia_api_key:
                return self._vpxmedia_api_key, (self._vpxmedia_api_key_source or "session")
        return "", ""

    def _require_vpxmedia_api_key(self) -> str:
        eff_key, _eff_src = self._effective_vpxmedia_api_key()
        if not eff_key:
            raise ValueError("Enter your VPinPlay Media API key first.")
        return core.validate_vpxmedia_api_key(eff_key)

    def _vpxmedia_has_ffmpeg(self, pop_media: Path | None, dest: Path | None) -> bool:
        ff_kwargs: dict[str, Any] = {}
        if pop_media is not None:
            ff_kwargs["media_root"] = pop_media
        if dest is not None:
            ff_kwargs["vpx_root"] = dest.parent
        return core.find_ffmpeg(**ff_kwargs) is not None

    def _record_vpxmedia_key_error_if_auth(self, exc: Exception) -> None:
        msg = str(exc)
        low = msg.casefold()
        if (
            "rejected your api key" in low
            or "http 401" in low
            or "http 403" in low
            or "invalid api key" in low
        ):
            with self.lock:
                self._vpxmedia_key_error = msg

    def _resolve_vpxmedia_install_env(
        self,
        *,
        mirror_to_popper: bool | None = None,
        convert_for_popper: bool | None = None,
    ) -> dict[str, Any]:
        dest = self._require_dest_tables()
        pop_media = self._resolved_popper_media()
        pop_db = self._resolved_manage109_popper_db()
        with self.lock:
            hardlink_media = bool(self.options.get("hardlink_media", False))
            eff_mirror = (
                bool(mirror_to_popper)
                if mirror_to_popper is not None
                else bool(self.options.get("vpxmedia_mirror_popper", True))
            )
            eff_convert = (
                bool(convert_for_popper)
                if convert_for_popper is not None
                else bool(self.options.get("vpxmedia_convert_for_popper", True))
            )
            base_url = self._vpxmedia_base_url
        return {
            "dest": dest,
            "pop_media": pop_media,
            "pop_db": pop_db,
            "hardlink_media": hardlink_media,
            "mirror_to_popper": eff_mirror,
            "convert_for_popper": eff_convert,
            "base_url": base_url,
        }

    def _collect_vpxmedia_tables(
        self, dest: Path, stems: Sequence[str] | None = None
    ) -> list[dict[str, Any]]:
        tables: list[dict[str, Any]] = []
        with self.lock:
            ctx = self.manage109_ctx
            cached_tables = list(self.manage109_tables)

        use_cached = bool(cached_tables) and (
            ctx is None or Path(ctx.dest_tables).resolve() == dest.resolve()
        )
        if use_cached:
            mig_state = ctx.migration_state if ctx is not None else {}
            for t in cached_tables:
                folder_name = (t.folder_name or t.stem).strip()
                stem = (t.stem or folder_name).strip()
                st_rec = (
                    mig_state.get(folder_name.casefold())
                    or mig_state.get(stem.casefold())
                    or {}
                )
                info_meta = t.info_meta or {}
                raw_vps = str(
                    (t.vps_status or {}).get("vps_id")
                    or info_meta.get("vps_id")
                    or st_rec.get("vps_id")
                    or ""
                ).strip()
                vps_id, _ = _vps.parse_vps_ref(raw_vps)
                title = str(
                    info_meta.get("title")
                    or (t.vps_status or {}).get("game_name")
                    or t.vpx_info.get("TableName")
                    or folder_name
                ).strip()
                tables.append(
                    {
                        "folder_name": folder_name,
                        "stem": stem,
                        "vps_id": vps_id,
                        "vpx_name": t.vpx.name if t.vpx else "",
                        "title": title or folder_name,
                    }
                )
        else:
            mig_state = core.load_migration_state(dest)
            try:
                entries = sorted(dest.iterdir(), key=lambda p: p.name.casefold())
            except OSError:
                entries = []
            for table_dir in entries:
                if (
                    table_dir.name.startswith(".")
                    or table_dir.name == core.VPXMEDIA_BACKUP_DIRNAME
                    or not table_dir.is_dir()
                ):
                    continue
                folder_name = table_dir.name
                try:
                    children = sorted(table_dir.iterdir(), key=lambda p: p.name.casefold())
                except OSError:
                    children = []
                vpx_files = [
                    c for c in children if c.is_file() and c.suffix.casefold() == ".vpx"
                ]
                primary_vpx = vpx_files[0] if vpx_files else None
                stem = primary_vpx.stem if primary_vpx is not None else folder_name
                vpx_name = primary_vpx.name if primary_vpx is not None else ""

                info_files = [
                    c for c in children if c.is_file() and c.suffix.casefold() == ".info"
                ]
                info_path: Path | None = None
                for target_stem in (stem.casefold(), folder_name.casefold()):
                    match = next(
                        (f for f in info_files if f.stem.casefold() == target_stem), None
                    )
                    if match is not None:
                        info_path = match
                        break
                if info_path is None and info_files:
                    info_path = info_files[0]

                info_meta = (
                    _vps.read_info_vps_fields(info_path) if info_path is not None else {}
                )
                st_rec = (
                    mig_state.get(folder_name.casefold())
                    or mig_state.get(stem.casefold())
                    or {}
                )
                raw_vps = str(
                    info_meta.get("vps_id") or st_rec.get("vps_id") or ""
                ).strip()
                vps_id, _ = _vps.parse_vps_ref(raw_vps)
                title = str(info_meta.get("title") or folder_name).strip()
                tables.append(
                    {
                        "folder_name": folder_name,
                        "stem": stem,
                        "vps_id": vps_id,
                        "vpx_name": vpx_name,
                        "title": title or folder_name,
                    }
                )

        if stems is not None:
            wanted = {str(s).strip().casefold() for s in stems if str(s).strip()}
            tables = [
                row
                for row in tables
                if row["folder_name"].casefold() in wanted
                or row["stem"].casefold() in wanted
            ]
        return tables

    def vpxmedia_status(self) -> dict[str, Any]:
        """Return VPinPlay Media key, option, ffmpeg, Popper, and library cache status."""
        dest = self._configured_dest_tables()
        pop_media = self._resolved_popper_media()
        lib_cache = core.load_vpxmedia_library_cache(dest) if dest is not None else {}
        eff_key, eff_src = self._effective_vpxmedia_api_key()
        has_ffmpeg = self._vpxmedia_has_ffmpeg(pop_media, dest)
        with self.lock:
            return {
                "has_vpxmedia_api_key": bool(eff_key),
                "vpxmedia_api_key_source": eff_src,
                "save_vpxmedia_api_key": bool(
                    self.options.get("save_vpxmedia_api_key", False)
                ),
                "vpxmedia_user": self._vpxmedia_user,
                "vpxmedia_key_error": self._vpxmedia_key_error,
                "vpxmedia_mirror_popper": bool(
                    self.options.get("vpxmedia_mirror_popper", True)
                ),
                "vpxmedia_convert_for_popper": bool(
                    self.options.get("vpxmedia_convert_for_popper", True)
                ),
                "has_ffmpeg": has_ffmpeg,
                "has_popper_media": bool(pop_media is not None and pop_media.is_dir()),
                "popper_media_dir": str(pop_media) if pop_media is not None else "",
                "standard_types": list(
                    self._vpxmedia_standard_types or core.VPXMEDIA_DEFAULT_TYPES
                ),
                "bulk_default_types": list(core.VPXMEDIA_BULK_DEFAULT_TYPES),
                "subtags": list(self._vpxmedia_subtags),
                "library_cache_tables": len(lib_cache.get("tables_by_folder") or {}),
                "library_cache_fetched_at": str(
                    lib_cache.get("fetched_at") or lib_cache.get("updated_at") or ""
                ),
            }

    def vpxmedia_set_api_key(
        self,
        api_key: str | None = None,
        *,
        save_to_config: bool | None = None,
        clear: bool = False,
    ) -> dict[str, Any]:
        """Verify, store, or clear the VPinPlay Media API key in session and optionally INI."""
        if clear:
            with self.lock:
                cfg_raw = (self.config_path or "").strip()
                cfg_path = Path(cfg_raw) if cfg_raw else None
                self._vpxmedia_api_key = ""
                self._vpxmedia_api_key_source = ""
                self._vpxmedia_user = ""
                self._vpxmedia_key_error = ""
                self._vpxmedia_standard_types = list(core.VPXMEDIA_DEFAULT_TYPES)
                self._vpxmedia_subtags = []
                self.options["save_vpxmedia_api_key"] = False
                if cfg_path is not None and cfg_path.is_file():
                    self.save_config(cfg_path, dict(self.paths), dict(self.options))
            return self.vpxmedia_status()

        raw_key = "" if api_key is None else str(api_key)
        setting_new_key = bool(raw_key.strip() or (api_key is not None and save_to_config is None))
        if api_key is None and save_to_config is None:
            setting_new_key = True

        cleaned = ""
        v_res: dict[str, Any] | None = None
        if setting_new_key:
            cleaned = core.validate_vpxmedia_api_key(raw_key)
            with self.lock:
                base_url = self._vpxmedia_base_url
            try:
                v_res = core.verify_vpxmedia_api_key(cleaned, base_url=base_url)
            except (ValueError, RuntimeError, OSError) as exc:
                msg = str(exc)
                if cleaned and cleaned in msg:
                    msg = msg.replace(cleaned, "[REDACTED]")
                with self.lock:
                    self._vpxmedia_key_error = msg
                raise ValueError(msg) from None

        with self.lock:
            cfg_raw = (self.config_path or "").strip()
            cfg_path = Path(cfg_raw) if cfg_raw else None
            if setting_new_key and v_res is not None:
                self._vpxmedia_api_key = cleaned
                self._vpxmedia_api_key_source = "session"
                self._vpxmedia_user = str(v_res.get("user") or "")
                self._vpxmedia_key_error = ""
                raw_types = v_res.get("standard_types")
                if isinstance(raw_types, list) and raw_types:
                    cleaned_types = [str(t) for t in raw_types if str(t).strip()]
                    if cleaned_types:
                        self._vpxmedia_standard_types = cleaned_types
                raw_subtags = v_res.get("subtags")
                if isinstance(raw_subtags, list):
                    self._vpxmedia_subtags = list(raw_subtags)

            if save_to_config is not None:
                self.options["save_vpxmedia_api_key"] = bool(save_to_config)
                if save_to_config:
                    if self._vpxmedia_api_key:
                        self._vpxmedia_api_key_source = "config"
                        if cfg_path is not None:
                            self.save_config(cfg_path, dict(self.paths), dict(self.options))
                else:
                    if self._vpxmedia_api_key_source == "config":
                        self._vpxmedia_api_key_source = (
                            "session" if self._vpxmedia_api_key else ""
                        )
                    if cfg_path is not None and cfg_path.is_file():
                        self.save_config(cfg_path, dict(self.paths), dict(self.options))
            elif (
                setting_new_key
                and bool(self.options.get("save_vpxmedia_api_key", False))
                and self._vpxmedia_api_key
                and cfg_path is not None
            ):
                self._vpxmedia_api_key_source = "config"
                self.save_config(cfg_path, dict(self.paths), dict(self.options))

        return self.vpxmedia_status()

    def vpxmedia_table_search(
        self,
        folder_name: str,
        *,
        vps_id: str = "",
        query: str = "",
        media_types: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Search VPinPlay Media choices for one table and annotate local install status."""
        dest = self._require_dest_tables()
        eff_key = self._require_vpxmedia_api_key()
        pop_media = self._resolved_popper_media()
        has_ffmpeg = self._vpxmedia_has_ffmpeg(pop_media, dest)
        with self.lock:
            base_url = self._vpxmedia_base_url
            mirror_opt = bool(self.options.get("vpxmedia_mirror_popper", True))
            convert_opt = bool(self.options.get("vpxmedia_convert_for_popper", True))

        try:
            choices = core.get_table_vpxmedia_choices(
                eff_key,
                dest,
                folder_name,
                vps_id=vps_id,
                query=query,
                media_types=media_types,
                base_url=base_url,
            )
        except ValueError as exc:
            self._record_vpxmedia_key_error_if_auth(exc)
            raise

        with self.lock:
            self._vpxmedia_key_error = ""

        return {
            **choices,
            "has_ffmpeg": has_ffmpeg,
            "has_popper_media": bool(pop_media is not None and pop_media.is_dir()),
            "vpxmedia_mirror_popper": mirror_opt,
            "vpxmedia_convert_for_popper": convert_opt,
        }

    def vpxmedia_install_item(
        self,
        folder_name: str,
        *,
        media_type: str,
        url: str,
        size: int = 0,
        sha1: str = "",
        source_name: str = "",
        mirror_to_popper: bool | None = None,
        convert_for_popper: bool | None = None,
    ) -> dict[str, Any]:
        """Download, verify, optionally convert, and install one VPinPlay Media file."""
        env = self._resolve_vpxmedia_install_env(
            mirror_to_popper=mirror_to_popper,
            convert_for_popper=convert_for_popper,
        )
        res = core.install_vpxmedia_item(
            env["dest"],
            folder_name,
            media_type,
            url,
            size=size,
            sha1=sha1,
            source_name=source_name,
            base_url=env["base_url"],
            convert_for_popper=env["convert_for_popper"],
            mirror_to_popper=env["mirror_to_popper"],
            hardlink_media=env["hardlink_media"],
            popper_media=env["pop_media"],
            popper_db=env["pop_db"],
        )
        return {"ok": True, "item": res}

    def vpxmedia_bulk_plan(
        self,
        *,
        stems: Sequence[str] | None = None,
        media_types: Sequence[str] | None = None,
        animated_policy: str = "any",
        refresh_library: bool = True,
        update_previously_synced: bool = False,
        mirror_to_popper: bool | None = None,
        convert_for_popper: bool | None = None,
    ) -> dict[str, Any]:
        """Sync the VPinPlay library cache if requested and plan bulk fill-missing/update items."""
        env = self._resolve_vpxmedia_install_env(
            mirror_to_popper=mirror_to_popper,
            convert_for_popper=convert_for_popper,
        )
        eff_key = self._require_vpxmedia_api_key()
        dest: Path = env["dest"]

        lib_cache = core.load_vpxmedia_library_cache(dest)
        cache_empty = not bool(lib_cache.get("tables_by_folder"))
        not_modified = True
        if refresh_library or cache_empty:
            try:
                sync_res = core.sync_vpxmedia_library_cache(
                    eff_key,
                    dest,
                    base_url=env["base_url"],
                )
            except ValueError as exc:
                self._record_vpxmedia_key_error_if_auth(exc)
                raise
            with self.lock:
                self._vpxmedia_key_error = ""
            lib_cache = sync_res.get("cache") or core.load_vpxmedia_library_cache(dest)
            not_modified = bool(sync_res.get("not_modified", False))

        tables = self._collect_vpxmedia_tables(dest, stems=stems)
        eff_types = (
            list(media_types)
            if media_types is not None and len(media_types) > 0
            else list(core.VPXMEDIA_BULK_DEFAULT_TYPES)
        )
        plan = core.plan_vpxmedia_bulk_fill(
            dest,
            lib_cache,
            tables,
            media_types=eff_types,
            animated_policy=animated_policy,
            update_previously_synced=bool(update_previously_synced),
            convert_for_popper=env["convert_for_popper"],
            mirror_to_popper=env["mirror_to_popper"],
            popper_media=env["pop_media"],
            popper_db=env["pop_db"],
        )
        fetched_at = str(
            lib_cache.get("fetched_at") or lib_cache.get("updated_at") or ""
        )
        tables_in_library = len(lib_cache.get("tables_by_folder") or {})
        return {
            **plan,
            "ok": True,
            "library_sync": {
                "not_modified": not_modified,
                "tables_in_library": tables_in_library,
                "fetched_at": fetched_at,
            },
        }

    def vpxmedia_bulk_execute(
        self,
        *,
        items: Sequence[dict[str, Any]],
        mirror_to_popper: bool | None = None,
        convert_for_popper: bool | None = None,
    ) -> dict[str, Any]:
        """Execute a planned VPinPlay Media bulk fill batch."""
        env = self._resolve_vpxmedia_install_env(
            mirror_to_popper=mirror_to_popper,
            convert_for_popper=convert_for_popper,
        )
        res = core.execute_vpxmedia_bulk_fill(
            env["dest"],
            items,
            base_url=env["base_url"],
            mirror_to_popper=env["mirror_to_popper"],
            convert_for_popper=env["convert_for_popper"],
            hardlink_media=env["hardlink_media"],
            popper_media=env["pop_media"],
            popper_db=env["pop_db"],
        )
        return {"ok": True, **res}


def _spawn_win32_vpx_focus_helper(
    proc: subprocess.Popen[Any], pid: int, *, timeout_s: float = 20.0
) -> None:
    """Windows-only helper that brings a launched VPX 10.9 Player window to foreground focus.

    When launched from a background Web UI server, Windows' foreground lock can
    prevent VPX from taking foreground focus, causing SDL3 to ignore joystick /
    analog plunger events until the user Alt-Tabs to VPX.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        user32.AllowSetForegroundWindow(int(pid))
    except Exception:
        return

    VK_MENU = 0x12
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    SW_SHOW = 5

    def _focus_hwnd(hwnd: int) -> bool:
        try:
            fg_hwnd = int(user32.GetForegroundWindow())
            if fg_hwnd == hwnd:
                return True
            cur_tid = int(kernel32.GetCurrentThreadId())
            fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
            tgt_tid = int(user32.GetWindowThreadProcessId(hwnd, None))
            att_cur_fg = False
            att_cur_tgt = False
            if fg_tid and cur_tid and fg_tid != cur_tid:
                att_cur_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if tgt_tid and cur_tid and tgt_tid != cur_tid:
                att_cur_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
            try:
                # Synthetic Alt press/release unlocks Windows' foreground lock when
                # invoked from a background process (browser holds the lock).
                user32.keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY, 0)
                user32.keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
                user32.AllowSetForegroundWindow(int(pid))
                user32.ShowWindow(hwnd, SW_SHOW)
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                user32.SwitchToThisWindow(hwnd, True)
            finally:
                if att_cur_tgt:
                    user32.AttachThreadInput(cur_tid, tgt_tid, False)
                if att_cur_fg:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)
            return int(user32.GetForegroundWindow()) == hwnd
        except Exception:
            return False

    def _find_vpx_hwnd() -> tuple[int, bool]:
        matches: list[tuple[int, str, int]] = []
        enum_cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                win_pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
                if int(win_pid.value) != int(pid):
                    return True
                length = int(user32.GetWindowTextLengthW(hwnd))
                title = ""
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value
                rect = wintypes.RECT()
                area = 0
                if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    area = max(0, int(rect.right - rect.left)) * max(0, int(rect.bottom - rect.top))
                matches.append((int(hwnd), title, area))
            except Exception:
                pass
            return True

        try:
            user32.EnumWindows(enum_cb_type(_cb), 0)
        except Exception:
            return 0, False
        player_matches = [m for m in matches if "visual pinball player" in m[1].casefold()]
        if player_matches:
            # Prefer the largest Player window (playfield) over auxiliary windows
            player_matches.sort(key=lambda m: m[2], reverse=True)
            return player_matches[0][0], True
        if matches:
            matches.sort(key=lambda m: m[2], reverse=True)
            return matches[0][0], False
        return 0, False

    def _worker() -> None:
        deadline = time.monotonic() + max(1.0, float(timeout_s))
        fallback_after = time.monotonic() + 4.0
        focused = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return
            hwnd, is_player = _find_vpx_hwnd()
            if hwnd and (is_player or time.monotonic() >= fallback_after):
                _focus_hwnd(hwnd)
                if is_player:
                    focused = True
                    break
            time.sleep(0.25)
        # Re-assert after secondary windows (Backglass / ScoreView / B2S / VPMU) finish opening
        if focused and proc.poll() is None:
            for delay_s in (1.0, 2.0):
                time.sleep(delay_s)
                if proc.poll() is not None:
                    return
                hwnd, _is_player = _find_vpx_hwnd()
                if hwnd:
                    _focus_hwnd(hwnd)

    threading.Thread(target=_worker, name=f"vpx109-focus-{pid}", daemon=True).start()
