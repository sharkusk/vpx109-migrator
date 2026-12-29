"""Command-line parser, --init, interactive wizard, main run() orchestration, and CLI entrypoint."""

from __future__ import annotations

import argparse
import concurrent.futures
import sqlite3
import sys
import traceback
from pathlib import Path
from typing import Any, Sequence

from .diagnostics import apply_vpx109_ini_fixes, inspect_vpx109_ini
from .discovery import (
    DiscoveredPath,
    PATH_CONFIG_KEYS,
    _summarize_path,
    apply_config_to_args,
    discover_cabinet,
    load_config_ini,
    print_discovery_summary,
    render_config_ini,
    suggest_dest_tables,
)
from .displays import (
    find_vpx109_builtin_nixie_layouts,
    manage_b2s_overlays,
    parse_dmd_origin,
    sync_nixie_layout_folder,
)
from .manage109 import (
    build_manage109_context,
    execute_109_plans,
    manage_109_convert_pac_action,
    plan_109_display_actions,
    scan_109_tables,
)
from .pac_bridge import resolve_pac_key, save_pac_key_to_vpx109_root
from .executor import (
    check_dest_disk_space,
    compute_size_estimates,
    detect_existing_migrations,
    execute_transfer,
    hardlink_execution_issue,
    refuse_writes_into_sources,
)
from .models import (
    ConfigOverrides,
    DEFAULT_CONFIG_NAME,
    DEFAULT_DEST_TABLES,
    DEFAULT_POPPER_DB,
    DEFAULT_POPPER_MEDIA,
    DEFAULT_PUPVIDEOS,
    DEFAULT_SOURCE_ALTCOLOR,
    DEFAULT_SOURCE_ALTSOUND,
    DEFAULT_SOURCE_CFG,
    DEFAULT_SOURCE_MUSIC,
    DEFAULT_SOURCE_NVRAM,
    DEFAULT_SOURCE_POV,
    DEFAULT_SOURCE_ROMS,
    DEFAULT_SOURCE_SAMPLES,
    DEFAULT_SOURCE_SCRIPTS,
    DEFAULT_SOURCE_TABLES,
    DEFAULT_SOURCE_USER,
    DEFAULT_SOURCE_VPINMAME,
    DEFAULT_SOURCE_VPMALIAS,
    DEFAULT_SOURCE_VPX,
    CABINET_PROFILES,
    TablePlan,
    __version__,
    _atomic_write_bytes,
    eprint,
    format_bytes,
    normalize_cabinet_profile,
    parse_rect_4,
)
from .planner import (
    Cabinet,
    analyze_table,
    apply_share_policy,
    discover_dest_tables,
    discover_tables,
    find_orphan_sidecar_dirs,
    layout_for,
    plan_media_only,
)
from .popper import (
    DEFAULT_POPPER_109_EMU_NAME,
    DEFAULT_RETIRE_STAGING_DIRNAME,
    default_retire_staging_root,
    execute_popper_add_109,
    execute_retire_tables,
    list_retired_batches,
    load_migration_state,
    load_popper_games,
    restore_retired_table,
)
from .pup import FULLDMD_MODES, normalize_fulldmd_mode
from .reporting import (
    archive_existing_report,
    print_checklist,
    print_plan,
    print_summary,
    write_html_report,
    write_report,
)

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Migrate Visual Pinball 10.8 tables into VPX 10.9 per-table folders.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"vpx109-migrator {__version__}")
    parser.add_argument("--init", nargs="?", const=DEFAULT_CONFIG_NAME, default=None, metavar="FILE", help=f"Scan cabinet paths and write an editable config file (default: {DEFAULT_CONFIG_NAME})")
    parser.add_argument("--scan-root", default=None, help="Root folder or backup drive to scan during --init or --interactive")
    parser.add_argument("--config", default=None, help=f"Path to INI config file (default: auto-loads ./{DEFAULT_CONFIG_NAME} if present)")
    parser.add_argument("--no-config", action="store_true", help=f"Ignore any ./{DEFAULT_CONFIG_NAME} file in the current directory")
    parser.add_argument("--interactive", action="store_true", help="Launch the guided interactive setup & migration wizard")
    parser.add_argument("--web", action="store_true", help="Launch the zero-dependency Local Web UI in your browser")
    parser.add_argument("--lan", action="store_true", help="Allow remote Web UI control from another device on your LAN (implies --web; protected by a 6-digit PIN)")
    parser.add_argument("--host", default=None, help="Bind address for --web (default: 127.0.0.1, or 0.0.0.0 with --lan)")
    parser.add_argument("--pin", default=None, help="Custom session PIN for --lan mode (default: random 6-digit PIN)")
    parser.add_argument("--port", type=int, default=0, help="Port for --web (default: auto-pick, or 8090 with --lan)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the browser when running --web")
    parser.add_argument("--force", action="store_true", help="Overwrite an existing config file when running --init")
    parser.add_argument("--source-vpx", default=None, help=f"Legacy Visual Pinball root (default: Popper EmuLaunchDir, else {DEFAULT_SOURCE_VPX})")
    parser.add_argument("--source-tables", default=None, help=f".vpx folder (default: Popper DirGames, else {DEFAULT_SOURCE_TABLES}; follows --source-vpx)")
    parser.add_argument("--source-music", default=None, help=f"Music folder (default: Music next to DirGames, else {DEFAULT_SOURCE_MUSIC}; follows --source-vpx)")
    parser.add_argument("--source-user", default=None, help=f"User folder (default: User next to DirGames, else {DEFAULT_SOURCE_USER}; follows --source-vpx)")
    parser.add_argument("--source-scripts", default=None, help=f"Scripts folder (default: Scripts next to DirGames, else {DEFAULT_SOURCE_SCRIPTS}; follows --source-vpx)")
    parser.add_argument("--source-pov", default=None, help=f"POV folder (default: POV next to DirGames, else {DEFAULT_SOURCE_POV}; follows --source-vpx)")
    parser.add_argument("--source-vpinmame", default=None, help=f"Legacy VPinMAME folder (default: parent of Popper DirRoms, else {DEFAULT_SOURCE_VPINMAME})")
    parser.add_argument("--source-roms", default=None, help=f"ROM zip folder (default: Popper DirRoms, else {DEFAULT_SOURCE_ROMS}; follows --source-vpinmame)")
    parser.add_argument("--source-nvram", default=None, help=f"nvram folder (default: nvram under VPinMAME, else {DEFAULT_SOURCE_NVRAM}; follows --source-vpinmame)")
    parser.add_argument("--source-cfg", default=None, help=f"PinMAME cfg folder (default: cfg under VPinMAME, else {DEFAULT_SOURCE_CFG}; follows --source-vpinmame)")
    parser.add_argument("--source-altsound", default=None, help=f"altsound folder (default: altsound under VPinMAME, else {DEFAULT_SOURCE_ALTSOUND}; follows --source-vpinmame)")
    parser.add_argument("--source-altcolor", default=None, help=f"altcolor folder (default: altcolor under VPinMAME, else {DEFAULT_SOURCE_ALTCOLOR}; follows --source-vpinmame)")
    parser.add_argument("--source-samples", default=None, help=f"PinMAME samples folder (default: samples under VPinMAME, else {DEFAULT_SOURCE_SAMPLES}; follows --source-vpinmame)")
    parser.add_argument("--source-vpmalias", default=None, help=f"VPMAlias.txt (default: VPMAlias.txt under VPinMAME, else {DEFAULT_SOURCE_VPMALIAS}; sibling VPMAlias.*.txt files are also loaded automatically)")
    parser.add_argument("--extra-vpmalias", action="append", default=[], help="Additional VPMAlias text file to load after VPMAlias.txt (repeatable)")
    parser.add_argument("--source-popper-media", default=None, help=f"Popper media for Visual Pinball X (default: Popper DirMedia, else {DEFAULT_POPPER_MEDIA})")
    parser.add_argument("--source-pupvideos", default=None, help=f"PinUP PUPVideos folder (default: PUPVideos beside POPMedia, else {DEFAULT_PUPVIDEOS})")
    parser.add_argument("--source-popper-db", default=None, help=f"Read-only Popper database (default: {DEFAULT_POPPER_DB} when that file exists)")
    parser.add_argument("--dest-tables", default=DEFAULT_DEST_TABLES, help=f"VPX 10.9 Tables folder (default: {DEFAULT_DEST_TABLES})")
    parser.add_argument("--report", default=None, help="CSV path (default: <dest-tables> parent / migration_report.csv)")
    parser.add_argument("--no-html", action="store_true", help="Skip generating the companion migration_report.html file")
    parser.add_argument("--vpxtool", default=None, help="Path to vpxtool.exe (optional; olefile is preferred by default)")
    parser.add_argument("--move", action="store_true", help="Move files used by only one table; always copy shared files")
    parser.add_argument("--hardlink", action="store_true", help="Hardlink immutable files on the same drive to save space; mutable state is still copied")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions and write the reports only")
    parser.add_argument("--execute", action="store_true", help="Apply the copy/move/hardlink plan")
    parser.add_argument("--only", action="append", default=[], help="Exact table name to apply. Repeatable. The share scan still covers every table")
    parser.add_argument("--recursive", action="store_true", help="Also scan subfolders under --source-tables for .vpx files")
    parser.add_argument(
        "--include-ignored",
        "--include-tests",
        dest="include_tests",
        action="store_true",
        help="Also migrate tables named in Popper's IgnoreFileScan list (--include-tests is the old name)",
    )
    parser.add_argument("--no-media", action="store_true", help="Skip copying Popper media into each table's medias/ folder (useful when Popper keeps reading POPMedia)")
    parser.add_argument(
        "--hardlink-media",
        action="store_true",
        help="Hardlink Popper media into 10.9 medias/ (Windows NTFS same drive; keeps tables/ROMs as independent copies)",
    )
    parser.add_argument(
        "--title-style",
        dest="title_sort_style",
        choices=("preserve", "library", "strict"),
        default="preserve",
        help="Title formatting for .info files: preserve existing, library ('Addams Family, The'), or strict A-Z ('The Addams Family')",
    )
    parser.add_argument("--media-only", action="store_true", help="Sync Popper media and refresh .info metadata/stats into already-migrated folders under --dest-tables (fast; works even after --move)")
    parser.add_argument("--update-media", action="store_true", help="When syncing media (e.g. --media-only), replace existing medias/ files if the Popper copy is newer or a different size")
    parser.add_argument("--skip-menu-media", action="store_true", help="Skip Popper's Menu media folder instead of copying per-table Menu videos")
    parser.add_argument("--empty-vpreg", action="store_true", help="Write an empty user/VPReg.stg in every table instead of splitting/copying the shared registry")
    parser.add_argument("--no-split-parents", action="store_true", help="Do not copy split-set parent ROM zips")
    parser.add_argument("--parked-b2s", default="auto", help="Restore parked backglasses as .directb2s: 'auto' (XML-sniff any parked file, default), 'none', or comma-separated suffixes like '.BG,.directb2s.bak'")
    parser.add_argument("--migrate-dmd-positions", action="store_true", help="Convert VPinMAME/DmdDevice.ini per-ROM overrides (disabled DMDs and custom positions/sizes) into per-table [ScoreView] sections in <TableName>.ini")
    parser.add_argument("--force-dmd-ini", action="store_true", help="Also merge [ScoreView] into already-existing 10.9 <TableName>.ini files (preserves all other 10.9 table settings; implies --migrate-dmd-positions)")
    parser.add_argument(
        "--profile",
        choices=list(CABINET_PROFILES),
        default="3-screen",
        help="Display setup profile: '3-screen' (3-screen cabinet with FullDMD, default) or 'desktop' (1-screen Desktop — skips FullDMD backgrounds, 3-screen B2S overlays, and multi-monitor DMD positioning)",
    )
    parser.add_argument(
        "--fulldmd-mode",
        choices=list(FULLDMD_MODES),
        default=None,
        help="FullDMD background mode on ScoreView: 'none' (Off / 4:1 DMD only), 'nix' (Static PNG <TableName>.nix layout), or 'pup-video' (Animated Video FullDMD PuP-Pack from Popper media + automatic .nix fallback)",
    )
    parser.add_argument("--generate-nix", action="store_true", help="Generate static PNG Nixie <TableName>.nix FullDMD layouts from Popper DMD media (alias for --fulldmd-mode nix; uses ffmpeg/PinUPSystem\\Recordings\\ffmpeg.exe if present)")
    parser.add_argument("--pup-off-fallback", dest="pup_off_fallback", action="store_true", default=False, help="Configure PuP-Off ScoreView fallback (3-screen B2S Priority.B2S=35 or Static PNG .nix Priority.Nixie=35) for tables launched with [Plugin.PUP] Enable=0 via -TableIni")
    parser.add_argument("--no-pup-off-fallback", dest="pup_off_fallback", action="store_false", help="Disable automatic PuP-Off ScoreView fallback generation")
    parser.add_argument("--default-dmd-bg", default=None, metavar="PATH", help="Optional default With-DMD ScoreView background image (or .mp4 frame) written to centralized [Plugin.Nixie] LayoutFolder")
    parser.add_argument("--default-nodmd-bg", default=None, metavar="PATH", help="Optional default Without-DMD ScoreView background image (or .mp4 frame) for EM / non-DMD tables in centralized [Plugin.Nixie] LayoutFolder")
    parser.add_argument("--default-dmd-rect", default=None, metavar="X,Y,W,H", help="Optional custom DMD cutout rectangle X,Y,W,H for centralized default-dmd.nix")
    parser.add_argument("--nixie-layout-folder", default=None, metavar="DIR", help="Optional centralized [Plugin.Nixie] LayoutFolder path (default: <10.9 Root>\\NixieLayouts)")
    parser.add_argument("--dmd-origin", default=None, help="Optional DMD monitor origin X,Y (e.g. 6400,0) for --migrate-dmd-positions when running off-cabinet (auto-detected on Windows or from VPX 10.9 VPinballX.ini)")
    parser.add_argument("--vpx109-ini", default=None, help="Optional path to VPX 10.9 global VPinballX.ini (auto-detected from %%APPDATA%%\\VPinballX\\10.9\\VPinballX.ini on Windows)")
    parser.add_argument("--fix-vpx109-ini", action="store_true", help="Apply recommended Tier 1 fixes (ScoreView priorities, Windowed mode, DOFPath, Frontend TableFolders) to VPX 10.9 VPinballX.ini with an automatic timestamped backup")
    parser.add_argument("--popper-add-109", action="store_true", help="Opt-in: create/update a VPX 10.9 emulator in PUPDatabase.db (sharing existing POPMedia) and import migrated 10.9 tables (Popper must be closed; automatic SQLite backup)")
    parser.add_argument("--popper-emu-name", default=DEFAULT_POPPER_109_EMU_NAME, help=f"Emulator name to use with --popper-add-109 (default: {DEFAULT_POPPER_109_EMU_NAME!r})")
    parser.add_argument("--popper-keep-displays", action="store_true", help="With --popper-add-109, copy 10.8's KeepDisplays setting onto the 10.9 emulator instead of clearing it so Popper keeps driving overlays behind VPX 10.9")
    parser.add_argument("--no-popper-playlists", action="store_true", help="With --popper-add-109, skip cloning manual playlist memberships and creating a VPX 10.9 SQL playlist")
    parser.add_argument("--retire-from-108", action="store_true", help="Safely move verified 10.8 tables (and unshared resources) into a reversible staging folder and remove their 10.8 Popper entries (uses --only or Verified tables in migration_state.json)")
    parser.add_argument("--retire-staging", default=None, help=f"Staging folder root for --retire-from-108 / --list-retired / --restore-retired (default: <source-vpx>/{DEFAULT_RETIRE_STAGING_DIRNAME})")
    parser.add_argument("--no-merge-stats", action="store_true", help="With --retire-from-108, do not merge 10.8 play count/time into the 10.9 Popper entry before removing the 10.8 row")
    parser.add_argument("--no-retire-popper", action="store_true", help="With --retire-from-108, only move 10.8 files to staging and leave PUPDatabase.db untouched")
    parser.add_argument("--no-retire-pupvideos", action="store_true", help="With --retire-from-108, leave PinUPSystem\\PUPVideos folders in place instead of moving unshared PuP-Packs to staging")
    parser.add_argument("--list-retired", action="store_true", help="List tables currently staged in _retired_to_109/ and exit")
    parser.add_argument("--restore-retired", default=None, metavar="TABLE_OR_BATCH::TABLE", help="Restore a previously retired table (files + Popper 10.8 rows) from staging (pass --execute to apply)")
    parser.add_argument(
        "--b2s-overlays",
        choices=["reapply", "remove"],
        default=None,
        help="Re-apply (after downloading a new .directb2s) or cleanly remove migrator-embedded ScoreView DMD overlays in --dest-tables using *.b2s-overlay.json sidecars (pass --execute to apply)",
    )
    parser.add_argument(
        "--switch-fulldmd",
        choices=list(FULLDMD_MODES),
        default=None,
        help="Directly update FullDMD / ScoreView setup (pup-video, nix, or none) on migrated or new tables inside --dest-tables without needing 10.8 sources (pass --execute to apply)",
    )
    parser.add_argument(
        "--pac-key",
        default=None,
        metavar="HEX32",
        help="Optional user-supplied 32-hex-char PAC decryption key (vni.key) to convert encrypted .pac colorizations to .pal/.vni via tools/pac_convert.py (also reads VNI_KEY env var or DmdDevice.ini vni.key; never saved to reports or state)",
    )
    parser.add_argument(
        "--convert-pac",
        action="store_true",
        help="Directly convert encrypted .pac colorizations inside --dest-tables to .pal/.vni without needing 10.8 sources (requires --pac-key or VNI_KEY; pass --execute to apply)",
    )
    parser.add_argument(
        "--remove-converted-pac",
        action="store_true",
        help="With --convert-pac, remove the redundant .pac copy inside 10.9 after .pal/.vni are written (never touches 10.8)",
    )
    parser.add_argument(
        "--save-vni-key",
        action="store_true",
        help="Opt-in: with --execute, save the resolved PAC key to <dest_tables parent>\\vni.key so Manage 10.9 can still convert future .pac files after 10.8 is removed (never logged or echoed)",
    )
    parser.add_argument("--self-test", action="store_true", help="Run parser checks and exit")
    return parser


def _explicit_cli_dests(parser: argparse.ArgumentParser, argv: Sequence[str]) -> set[str]:
    """Identify which argparse destinations were explicitly supplied on the command line."""

    option_to_dest: dict[str, str] = {}
    for action in parser._actions:
        for opt in action.option_strings:
            option_to_dest[opt] = action.dest
    found: set[str] = set()
    for token in argv:
        if not token.startswith("-"):
            continue
        opt = token.split("=", 1)[0]
        dest = option_to_dest.get(opt)
        if dest:
            found.add(dest)
    return found


def run_init(args: argparse.Namespace, explicit_dests: set[str] | None = None) -> int:
    """Scan the machine (or ``--scan-root``) and write an editable ``migrate_vpx109.ini``."""

    out_path = Path(args.init or DEFAULT_CONFIG_NAME)
    if out_path.exists() and not args.force:
        raise SystemExit(
            f"{out_path} already exists. Pass --force to overwrite it, or edit it directly."
        )
    scan_root = Path(args.scan_root) if args.scan_root else None
    explicit_db = Path(args.source_popper_db) if args.source_popper_db else None
    discovered = discover_cabinet(scan_root=scan_root, explicit_popper_db=explicit_db)
    print_discovery_summary(discovered)
    dest_tables = (
        args.dest_tables
        if (explicit_dests and "dest_tables" in explicit_dests)
        else suggest_dest_tables(discovered, scan_root)
    )
    mode = "hardlink" if args.hardlink else ("move" if args.move else "copy")
    init_migrate_dmd = (
        bool(args.migrate_dmd_positions or args.force_dmd_ini)
        if (explicit_dests and ("migrate_dmd_positions" in explicit_dests or "force_dmd_ini" in explicit_dests))
        else True
    )
    init_profile = normalize_cabinet_profile(getattr(args, "profile", None))
    init_fulldmd_mode = (
        normalize_fulldmd_mode(args.fulldmd_mode, generate_nix=bool(args.generate_nix))
        if (explicit_dests and ("fulldmd_mode" in explicit_dests or "generate_nix" in explicit_dests))
        else ("none" if init_profile == "desktop" else "pup-video")
    )
    content = render_config_ini(
        discovered,
        dest_tables=dest_tables,
        mode=mode,
        recursive=bool(args.recursive),
        include_tests=bool(args.include_tests),
        copy_media=not bool(args.no_media),
        hardlink_media=bool(getattr(args, "hardlink_media", False)),
        skip_menu_media=bool(args.skip_menu_media),
        empty_vpreg=bool(args.empty_vpreg),
        split_parents=not args.no_split_parents,
        parked_b2s=args.parked_b2s,
        migrate_dmd_positions=init_migrate_dmd,
        force_dmd_ini=bool(args.force_dmd_ini),
        generate_nix=bool(args.generate_nix),
        dmd_origin=str(args.dmd_origin or ""),
        html_report=not args.no_html,
        fulldmd_mode=init_fulldmd_mode,
        cabinet_profile=init_profile,
        pup_off_fallback=(
            bool(args.pup_off_fallback)
            if (explicit_dests and "pup_off_fallback" in explicit_dests)
            else (init_profile != "desktop")
        ),
        default_dmd_bg=str(getattr(args, "default_dmd_bg", "") or ""),
        default_nodmd_bg=str(getattr(args, "default_nodmd_bg", "") or ""),
        default_dmd_rect=str(getattr(args, "default_dmd_rect", "") or ""),
        nixie_layout_folder=str(getattr(args, "nixie_layout_folder", "") or ""),
    )
    _atomic_write_bytes(out_path, content.encode("utf-8"))
    print(f"\nWrote config file: {out_path.resolve()}")
    print("Review or adjust any paths in that file, then run:")
    print(f"  python {Path(sys.argv[0]).name} --dry-run")
    print(f"  python {Path(sys.argv[0]).name} --execute")
    return 0


def _prompt(message: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{message}{suffix}: ").strip()
    except EOFError:
        return default
    return answer if answer else default


def run_interactive(args: argparse.Namespace) -> int:
    """Guided step-by-step wizard for cabinet owners who prefer not to pass CLI flags."""

    print("VPX 10.8 -> 10.9 Cabinet Migrator (Interactive Mode)")
    print("=" * 52)
    config_path = Path(args.config or DEFAULT_CONFIG_NAME)
    discovered: dict[str, DiscoveredPath]

    use_existing = False
    if config_path.is_file() and not args.no_config:
        ans = _prompt(f"Found existing config {config_path}. Load it? (y/n)", "y").casefold()
        use_existing = ans in {"y", "yes"}

    loaded_cfg: ConfigOverrides | None = None
    if use_existing:
        loaded_cfg = load_config_ini(config_path)
        apply_config_to_args(args, loaded_cfg, set())
        discovered = {}
        for key, _label, _kind in PATH_CONFIG_KEYS:
            val = loaded_cfg.paths.get(key)
            p = Path(val) if val else None
            exists = p is not None and (p.is_file() if _kind == "file" else p.is_dir())
            discovered[key] = DiscoveredPath(
                p if exists else None,
                "config file" if exists else "not found",
                _summarize_path(key, p) if exists else "",
            )
        dest_tables = loaded_cfg.paths.get("dest_tables", args.dest_tables)
        mode = str(loaded_cfg.options.get("mode", "copy"))
        copy_media = bool(loaded_cfg.options.get("copy_media", True))
        migrate_dmd = bool(loaded_cfg.options.get("migrate_dmd_positions", False))
        force_dmd = bool(loaded_cfg.options.get("force_dmd_ini", False))
        gen_nix = bool(loaded_cfg.options.get("generate_nix", False))
        fulldmd_mode = normalize_fulldmd_mode(
            str(loaded_cfg.options.get("fulldmd_mode") or ""), generate_nix=gen_nix
        )
        dmd_origin_str = str(loaded_cfg.options.get("dmd_origin", "") or "")
    else:
        scan_root_str = args.scan_root or _prompt(
            "Scan a specific backup/drive root? (leave blank to auto-detect this PC)", ""
        )
        scan_root = Path(scan_root_str) if scan_root_str else None
        explicit_db = Path(args.source_popper_db) if args.source_popper_db else None
        discovered = discover_cabinet(scan_root=scan_root, explicit_popper_db=explicit_db)
        dest_tables = (
            args.dest_tables
            if args.dest_tables != DEFAULT_DEST_TABLES
            else suggest_dest_tables(discovered, scan_root)
        )
        mode = "hardlink" if args.hardlink else ("move" if args.move else "copy")
        copy_media = not bool(args.no_media)
        force_dmd = bool(args.force_dmd_ini)
        migrate_dmd = bool(args.migrate_dmd_positions) or force_dmd
        gen_nix = bool(args.generate_nix)
        fulldmd_mode = normalize_fulldmd_mode(
            getattr(args, "fulldmd_mode", None), generate_nix=gen_nix
        )
        dmd_origin_str = str(args.dmd_origin or "")

    while True:
        print_discovery_summary(discovered)
        choice = _prompt(
            f"\nEnter a number (1-{len(PATH_CONFIG_KEYS)}) to edit a path, or press Enter to continue",
            "",
        )
        if not choice:
            break
        if choice.isdigit() and 1 <= int(choice) <= len(PATH_CONFIG_KEYS):
            key, label, kind = PATH_CONFIG_KEYS[int(choice) - 1]
            current = str(discovered[key].path) if discovered[key].path else ""
            new_val = _prompt(f"New path for {label} (type '-' to clear)", current)
            if new_val == "-":
                discovered[key] = DiscoveredPath(None, "cleared")
            elif new_val:
                p = Path(new_val)
                discovered[key] = DiscoveredPath(p, "manual", _summarize_path(key, p))
        else:
            print(f"Invalid selection. Enter a number from 1 to {len(PATH_CONFIG_KEYS)}, or press Enter.")

    dest_tables = _prompt("\nDestination VPX 10.9 Tables folder", dest_tables)

    print("\nTransfer mode:")
    print("  1. Copy     (safest - leaves your 10.8 install untouched)")
    hl_note = (
        "saves disk space on the same NTFS drive; mutable saves are still copied"
        if sys.platform == "win32"
        else "dry-run preview only on macOS/Linux — run on Windows NTFS to execute"
    )
    print(f"  2. Hardlink ({hl_note})")
    print("  3. Move     (moves single-table files; shared files stay copied in 10.8)")
    mode_default = {"copy": "1", "hardlink": "2", "move": "3"}.get(mode, "1")
    mode_pick = _prompt("Choose transfer mode (1/2/3)", mode_default)
    mode = {"1": "copy", "2": "hardlink", "3": "move"}.get(mode_pick, "copy")

    media_default = "y" if copy_media else "n"
    media_hint = (
        "hardlink uses no extra disk space"
        if mode == "hardlink"
        else "skip if PinUP Popper will keep reading POPMedia"
    )
    media_ans = _prompt(
        f"Copy Popper media into each table's medias/ folder ({media_hint})? (y/n)",
        media_default,
    ).casefold()
    copy_media = media_ans in {"y", "yes"}

    dmd_default = "y" if migrate_dmd else "n"
    dmd_ans = _prompt(
        "Migrate VPinMAME/DmdDevice.ini per-ROM overrides into per-table [ScoreView] .ini files? (y/n)",
        dmd_default,
    ).casefold()
    migrate_dmd = dmd_ans in {"y", "yes"}
    if migrate_dmd:
        force_ans = _prompt(
            "Also merge [ScoreView] into already-existing 10.9 <TableName>.ini files (preserves other 10.9 settings)? (y/n)",
            "y" if force_dmd else "n",
        ).casefold()
        force_dmd = force_ans in {"y", "yes"}
        if sys.platform != "win32":
            dmd_origin_str = _prompt(
                "Optional DMD monitor origin X,Y (e.g. 6400,0; leave blank to only convert disabled/size-only entries)",
                dmd_origin_str,
            )
    else:
        force_dmd = False

    nix_ans = _prompt(
        "Generate static PNG Nixie .nix FullDMD layouts from Popper DMD media? (y/n)",
        "y" if (gen_nix or fulldmd_mode == "nix") else "n",
    ).casefold()
    gen_nix = nix_ans in {"y", "yes"}
    if gen_nix:
        fulldmd_mode = "nix"
    elif fulldmd_mode == "nix":
        fulldmd_mode = "none"

    save_hint = " (preserves [exclude] and other existing INI options)" if use_existing else ""
    save_ans = _prompt(f"Save settings to {config_path}{save_hint}? (y/n)", "y").casefold()
    if save_ans in {"y", "yes"}:
        content = render_config_ini(
            discovered,
            dest_tables=dest_tables,
            mode=mode,
            recursive=bool(args.recursive),
            include_tests=bool(args.include_tests),
            copy_media=copy_media,
            hardlink_media=bool(getattr(args, "hardlink_media", False)),
            skip_menu_media=bool(args.skip_menu_media),
            empty_vpreg=bool(args.empty_vpreg),
            split_parents=not bool(args.no_split_parents),
            parked_b2s=str(args.parked_b2s or "auto"),
            migrate_dmd_positions=migrate_dmd,
            force_dmd_ini=force_dmd,
            fulldmd_mode=fulldmd_mode,
            generate_nix=gen_nix,
            dmd_origin=dmd_origin_str,
            html_report=not bool(args.no_html),
            report=str(args.report or ""),
            exclude=(
                loaded_cfg.exclude_entries or sorted(loaded_cfg.exclude)
                if loaded_cfg is not None
                else ()
            ),
            rom_overrides=loaded_cfg.rom_overrides if loaded_cfg is not None else None,
            pup_overrides=loaded_cfg.pup_overrides if loaded_cfg is not None else None,
        )
        _atomic_write_bytes(config_path, content.encode("utf-8"))
        print(f"Saved {config_path}")

    # Populate args from chosen settings (preserving non-prompted INI options & overrides)
    for key, _label, _kind in PATH_CONFIG_KEYS:
        item = discovered.get(key)
        setattr(args, key, str(item.path) if item and item.path else None)
    args.dest_tables = dest_tables
    args.move = mode == "move"
    args.hardlink = mode == "hardlink"
    args.no_media = not copy_media
    args.migrate_dmd_positions = migrate_dmd
    args.force_dmd_ini = force_dmd
    args.fulldmd_mode = fulldmd_mode
    args.generate_nix = gen_nix
    args.dmd_origin = dmd_origin_str or None
    args._layout = None

    print("\nWhat would you like to do now?")
    print("  1. Preview full cabinet (dry-run -> CSV + HTML report) [Recommended]")
    print("  2. Test-migrate 1 single table first (--only)")
    print("  3. Run full migration now (--execute)")
    print("  4. Sync Popper media only into existing 10.9 folders (--media-only)")
    print("  5. Exit (config saved)")
    def _run_and_offer_report() -> int:
        rc = run(args)
        if not getattr(args, "no_html", False):
            try:
                html_path = layout_for(args).report.with_suffix(".html")
                if html_path.is_file():
                    open_ans = _prompt(
                        f"\nOpen {html_path.name} in your browser now? (y/n)", "y"
                    ).casefold()
                    if open_ans in {"y", "yes"}:
                        import webbrowser

                        webbrowser.open(html_path.resolve().as_uri())
            except Exception:
                pass
        return rc

    action = _prompt("Choose an action (1/2/3/4/5)", "1")
    if action == "5":
        return 0
    if action == "4":
        args.media_only = True
        args.no_media = False
        exec_ans = _prompt("Execute media sync now (y) or dry-run preview only (n)?", "n").casefold()
        args.execute = exec_ans in {"y", "yes"}
        args.dry_run = not args.execute
        return _run_and_offer_report()
    if action == "2":
        tables_item = discovered.get("source_tables")
        if tables_item is None or tables_item.path is None or not tables_item.path.is_dir():
            print("Cannot pick a table because the Tables folder was not found.")
            return 1
        stems = sorted(
            p.stem for p in tables_item.path.iterdir() if p.is_file() and p.suffix.casefold() == ".vpx"
        )
        needle = _prompt("Enter a table name (or part of its name) to search", "")
        matches = [s for s in stems if needle.casefold() in s.casefold()] if needle else stems[:15]
        if not matches:
            print(f"No table matched '{needle}'.")
            return 1
        for idx, name in enumerate(matches[:20], start=1):
            print(f"  {idx:2d}. {name}")
        pick = _prompt("Pick table number", "1")
        if not pick.isdigit() or not (1 <= int(pick) <= min(20, len(matches))):
            print("Invalid selection.")
            return 1
        args.only = [matches[int(pick) - 1]]
        exec_ans = _prompt("Execute this 1-table test (y) or dry-run only (n)?", "n").casefold()
        args.execute = exec_ans in {"y", "yes"}
        args.dry_run = not args.execute
        return _run_and_offer_report()
    if action == "3":
        confirm = _prompt(
            f"Confirm {mode.upper()} migration into {dest_tables}? Type YES to proceed", ""
        )
        if confirm != "YES":
            print("Cancelled. Running dry-run instead.")
            args.execute = False
            args.dry_run = True
        else:
            args.execute = True
            args.dry_run = False
        return _run_and_offer_report()
    args.execute = False
    args.dry_run = True
    return _run_and_offer_report()


def select_plans(plans: Sequence[TablePlan], only: Sequence[str]) -> None:
    if not only:
        return
    wanted = {item.casefold() for item in only}
    known = {plan.stem.casefold() for plan in plans}
    missing = sorted(wanted - known)
    if missing:
        raise SystemExit("No table matches --only: " + ", ".join(missing))
    for plan in plans:
        plan.selected = plan.stem.casefold() in wanted


def run(args: argparse.Namespace) -> int:
    if args.dry_run and args.execute:
        eprint("Both --dry-run and --execute were given. Staying in dry-run.")
        args.execute = False
    if args.move and args.hardlink:
        eprint("Both --move and --hardlink were given; using --hardlink (non-destructive).")
        args.move = False
    media_only = bool(getattr(args, "media_only", False))
    if media_only and getattr(args, "no_media", False):
        args.no_media = False
    dry_run = not args.execute
    if getattr(args, "switch_fulldmd", None):
        layout = layout_for(args)
        target_mode = normalize_fulldmd_mode(args.switch_fulldmd)
        dmd_orig = parse_dmd_origin(args.dmd_origin) if getattr(args, "dmd_origin", None) else None
        ctx = build_manage109_context(
            layout.dest,
            popper_media=layout.media_root,
            popper_db=layout.popper_db,
            source_vpx=layout.vpx_root,
            pup_root=layout.pup_root,
            dmd_origin=dmd_orig,
            cabinet_profile=normalize_cabinet_profile(getattr(args, "profile", None)),
            pup_off_fallback=bool(getattr(args, "pup_off_fallback", False)),
            default_dmd_bg=Path(args.default_dmd_bg) if getattr(args, "default_dmd_bg", None) else None,
            default_nodmd_bg=Path(args.default_nodmd_bg) if getattr(args, "default_nodmd_bg", None) else None,
            default_dmd_rect=parse_rect_4(getattr(args, "default_dmd_rect", None)),
            nixie_layout_folder=Path(args.nixie_layout_folder) if getattr(args, "nixie_layout_folder", None) else None,
            vpx109_ini_path=Path(args.vpx109_ini) if getattr(args, "vpx109_ini", None) else None,
        )
        scanned = scan_109_tables(layout.dest, ctx, only=args.only or ())
        plans = plan_109_display_actions(scanned, ctx, fulldmd_mode=target_mode)
        res = execute_109_plans(plans, dry_run=dry_run)
        prefix = "[DRY-RUN] " if dry_run else ""
        print(f"{prefix}Manage 10.9 display / FullDMD ({target_mode}) in {layout.dest} ({len(scanned)} table(s) scanned):")
        for item in res["tables"]:
            print(f"  {item['stem']}:")
            for act in item["items"]:
                print(f"    {act['action']:7s} {act['name']}  ({act['note']}) [{act['status']}]")
            for w in item["warnings"]:
                print(f"    WARN    {w}")
        cnt = res["counts"]
        print(
            f"\nSummary: tables_changed={len(res['tables'])} copied={cnt['copied']} created={cnt['created']} "
            f"updated={cnt['updated']} extracted={cnt['extracted']} removed={cnt['removed']} failed={cnt['failed']}"
        )
        if dry_run:
            print("Dry-run only. Pass --execute to apply.")
        return 1 if cnt["failed"] else 0

    if getattr(args, "convert_pac", False):
        layout = layout_for(args)
        dmd_ini = layout.vpinmame / "DmdDevice.ini"
        try:
            pac_key, _src = resolve_pac_key(
                getattr(args, "pac_key", None),
                dmd_ini=dmd_ini if dmd_ini.is_file() else None,
                extra_search_dirs=(layout.vpinmame, layout.dest.parent),
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        if not pac_key:
            raise SystemExit(
                "No PAC decryption key supplied. Pass --pac-key <32-hex-chars>, set VNI_KEY, or place vni.key / pac2vni.ini next to the tool."
            )
        res = manage_109_convert_pac_action(
            layout.dest,
            pac_key,
            stems=args.only or (),
            remove_pac=bool(getattr(args, "remove_converted_pac", False)),
            dry_run=dry_run,
        )
        prefix = "[DRY-RUN] " if dry_run else ""
        print(f"{prefix}Convert .pac colorizations in {layout.dest}:")
        for item in res["tables"]:
            print(f"  {item['stem']}:")
            for act in item["items"]:
                print(f"    {act['action']:7s} {act['name']}  ({act['note']}) [{act['status']}]")
            for w in item["warnings"]:
                print(f"    WARN    {w}")
        cnt = res["counts"]
        print(
            f"\nSummary: tables={len(res['tables'])} created={cnt['created']} "
            f"removed={cnt['removed']} skipped={cnt['skipped']} failed={cnt['failed']}"
        )
        if not dry_run and getattr(args, "save_vni_key", False):
            vni_key_dest = layout.dest.parent / "vni.key"
            if not vni_key_dest.is_file():
                saved_p = save_pac_key_to_vpx109_root(layout.dest, pac_key)
                print(f"Saved vni.key to {saved_p} for future Manage 10.9 .pac conversions (key value hidden).")
        if dry_run:
            print("Dry-run only. Pass --execute to apply.")
        return 1 if cnt["failed"] else 0

    if getattr(args, "b2s_overlays", None):
        layout = layout_for(args)
        b2s_act = str(args.b2s_overlays)
        res = manage_b2s_overlays(layout.dest, b2s_act, only=args.only or (), dry_run=dry_run)
        prefix = "[DRY-RUN] " if dry_run else ""
        print(f"{prefix}B2S ScoreView overlays ({b2s_act}) in {layout.dest}:")
        for line in res["details"]:
            print("  " + line)
        cnt = res["counts"]
        print(
            f"\nSummary: applied={cnt['applied']} removed={cnt['removed']} "
            f"already_present={cnt['already_present']} skipped={cnt['skipped']} errors={cnt['errors']}"
        )
        if dry_run:
            print("Dry-run only. Pass --execute to apply.")
        return 1 if cnt["errors"] else 0

    if getattr(args, "list_retired", False):
        layout = layout_for(args)
        staging_root = (
            Path(args.retire_staging)
            if getattr(args, "retire_staging", None)
            else default_retire_staging_root(layout.vpx_root)
        )
        batches = list_retired_batches(staging_root)
        if not batches:
            print(f"No retired tables found in {staging_root}")
            return 0
        print(f"Retired tables in {staging_root}:")
        for b in batches:
            print(f"\nBatch {b['batch']} ({b['created_at']}):")
            for t in b["tables"]:
                db_tag = " + Popper 10.8 row" if t["has_popper_row"] else ""
                print(f"  - {t['stem']}  ({t['file_count']} item(s), {t['size']}{db_tag})")
        return 0

    if getattr(args, "restore_retired", None):
        layout = layout_for(args)
        staging_root = (
            Path(args.retire_staging)
            if getattr(args, "retire_staging", None)
            else default_retire_staging_root(layout.vpx_root)
        )
        spec = str(args.restore_retired).strip()
        req_batch: str | None = None
        req_stem = spec
        if "::" in spec:
            req_batch, req_stem = spec.split("::", 1)
            req_batch = req_batch.strip()
            req_stem = req_stem.strip()
        batches = list_retired_batches(staging_root)
        match_batch: Path | None = None
        match_table: dict[str, Any] | None = None
        for b in batches:
            if req_batch and b["batch"] != req_batch:
                continue
            for t in b["tables"]:
                if t["stem"].casefold() == req_stem.casefold():
                    match_batch = Path(b["batch_dir"])
                    match_table = t
                    break
            if match_batch is not None:
                break
        if match_batch is None or match_table is None:
            raise SystemExit(f"Retired table {spec!r} not found in {staging_root}")
        if dry_run:
            db_tag = " and Popper 10.8 DB row" if match_table["has_popper_row"] else ""
            print(
                f"[DRY-RUN] Would restore {match_table['stem']} from batch {match_batch.name} "
                f"({match_table['file_count']} staged item(s), {match_table['size']}{db_tag})."
            )
            print("Pass --execute to apply the restore.")
            return 0
        res = restore_retired_table(
            match_batch,
            match_table["stem"],
            popper_db=layout.popper_db,
            dest_tables=layout.dest,
        )
        print(
            f"Restored {res['stem']}: {res['restored_files']} file(s)/folder(s) moved back, "
            f"{res['restored_db_rows']} Popper DB row(s) restored."
        )
        if res.get("db_backup"):
            print(f"Popper DB backup: {res['db_backup']}")
        return 0

    if dry_run and not args.dry_run:
        eprint("No --execute flag. Previewing only. Pass --execute to apply the plan.")
    refuse_writes_into_sources(args)
    if args.execute and args.hardlink:
        hl_layout = layout_for(args)
        hl_source = hl_layout.media_root if media_only else hl_layout.tables
        hl_issue = hardlink_execution_issue(hl_source, hl_layout.dest)
        if hl_issue:
            raise SystemExit(hl_issue)
    try:
        cabinet = Cabinet.open(args)
    except SystemExit:
        raise
    except OSError as exc:
        raise SystemExit(f"Could not read the cabinet folders: {exc}") from exc
    if media_only:
        eprint(f"mode: media-only (syncing from {cabinet.media_root} into {cabinet.dest})")
    else:
        if not cabinet.vpinmame.is_dir():
            eprint(f"warning: VPinMAME folder not found: {cabinet.vpinmame}")
        if cabinet.prefer_vpxtool and cabinet.vpxtool:
            eprint(f"script extractor: vpxtool ({cabinet.vpxtool})")
        else:
            eprint("script extractor: built-in CFB reader (zero-dependency)")

    layout = layout_for(args)
    database = layout.popper_db
    try:
        popper_games = load_popper_games(database, prefer_109=media_only)
    except sqlite3.Error as exc:
        eprint(f"warning: could not read Popper database ({exc}); continuing without it")
        popper_games = {}
    if popper_games:
        eprint(f"Popper game records: {len(popper_games)}")

    plans: list[TablePlan] = []
    if media_only:
        dest_tables = discover_dest_tables(cabinet.dest)
        eprint(f"scanning {len(dest_tables)} migrated table folders under {cabinet.dest}")
        for dest_dir, vpx in dest_tables:
            plans.append(plan_media_only(dest_dir, vpx, cabinet, popper_games))
    else:
        tables, skipped = discover_tables(
            cabinet,
            args.include_tests,
            layout.skip_stems,
            recursive=bool(args.recursive),
            exclude_stems=layout.exclude_stems,
        )
        skip_lbl = "IgnoreFileScan / [exclude]" if layout.exclude_stems else "IgnoreFileScan"
        eprint(f"scanning {len(tables)} tables ({skipped} skipped from {skip_lbl})")

        def _scan_one(vpx_path: Path) -> TablePlan:
            try:
                return analyze_table(vpx_path, cabinet, popper_games)
            except Exception as exc:  # keep scanning the rest of the cabinet
                plan = TablePlan(stem=vpx_path.stem, vpx=vpx_path, dest_dir=cabinet.dest / vpx_path.stem)
                plan.error = str(exc)
                plan.warnings.append(f"scan failed: {exc}")
                traceback.print_exc()
                return plan

        if len(tables) > 4:
            ordered_plans: list[TablePlan | None] = [None] * len(tables)
            done = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                fut_map = {pool.submit(_scan_one, vpx): idx for idx, vpx in enumerate(tables)}
                for fut in concurrent.futures.as_completed(fut_map):
                    idx = fut_map[fut]
                    plan = fut.result()
                    ordered_plans[idx] = plan
                    done += 1
                    eprint(f"scan {done}/{len(tables)} {plan.stem}")
            plans.extend(p for p in ordered_plans if p is not None)
        else:
            for index, vpx in enumerate(tables, start=1):
                eprint(f"scan {index}/{len(tables)} {vpx.stem}")
                plans.append(_scan_one(vpx))
    downgraded = apply_share_policy(
        plans,
        args.move,
        hardlink=bool(args.hardlink),
        hardlink_media=bool(getattr(args, "hardlink_media", False)),
    )
    if downgraded:
        eprint(
            "warning: one or more tables failed to scan; downgraded --move to COPY so shared "
            "assets are not moved out from under failed tables"
        )
    try:
        select_plans(plans, args.only)
    except SystemExit:
        raise

    size_estimate = compute_size_estimates(
        plans, move=bool(args.move) and not downgraded, hardlink=bool(args.hardlink)
    )
    disk_space = check_dest_disk_space(cabinet.dest, size_estimate, source_root=cabinet.vpx_root)
    if args.execute and disk_space.get("insufficient"):
        eprint(f"ERROR: {disk_space['warning']}")
        eprint("Free up space on the destination drive, switch to Hardlink/Move on the same drive, or use --only to migrate fewer tables.")
        return 1
    already_migrated, partial_new_counts = detect_existing_migrations(plans, media_only=media_only)
    if already_migrated:
        selected_existing = sum(1 for p in plans if p.selected and p.stem in already_migrated)
        eprint(
            f"already migrated in destination: {len(already_migrated)} of {len(plans)} table(s) "
            f"({selected_existing} in current selection will be skipped)"
        )
    if getattr(args, "retire_from_108", False):
        if args.only:
            target_stems = [p.stem for p in plans if p.selected]
        else:
            st_map = load_migration_state(cabinet.dest)
            target_stems = [
                entry["stem"]
                for entry in st_map.values()
                if entry.get("status") == "verified"
            ]
        if not target_stems:
            eprint(
                "No tables selected to retire. Pass --only \"<TableName>\" or mark tables "
                "as Verified in the Web UI (saved in migration_state.json) first."
            )
            return 0
        staging_root = (
            Path(args.retire_staging)
            if getattr(args, "retire_staging", None)
            else default_retire_staging_root(cabinet.vpx_root)
        )
        retire_res = execute_retire_tables(
            target_stems,
            plans,
            cabinet,
            popper_db=database,
            staging_root=staging_root,
            retire_popper_db=not bool(getattr(args, "no_retire_popper", False)),
            retire_pupvideos=not bool(getattr(args, "no_retire_pupvideos", False)),
            merge_stats=not bool(getattr(args, "no_merge_stats", False)),
            dry_run=dry_run,
        )
        eligible_items = [it for it in retire_res.items if it.eligible]
        skipped_items = [it for it in retire_res.items if not it.eligible]
        prefix = "[DRY-RUN] " if dry_run else ""
        print(
            f"\n{prefix}Retire from 10.8 ({len(eligible_items)} eligible, "
            f"{len(skipped_items)} skipped, staging: {retire_res.staging_root}):"
        )
        for it in eligible_items:
            shared_note = f" | kept shared: {', '.join(it.kept_shared)}" if it.kept_shared else ""
            db_note = " | remove 10.8 Popper row" if it.popper_108_game_id is not None else ""
            print(
                f"  [OK] {it.stem}: {len(it.retire_paths)} item(s) ({format_bytes(it.size_bytes)})"
                f"{db_note}{shared_note}"
            )
        for it in skipped_items:
            print(f"  [SKIP] {it.stem}: {it.reason}")
        if not dry_run and retire_res.batch_dir is not None:
            print(
                f"\nStaged {retire_res.retired_count} table(s) ({retire_res.moved_paths_count} item(s)) "
                f"into {retire_res.batch_dir}"
            )
            if retire_res.popper_removed_count:
                print(
                    f"Removed {retire_res.popper_removed_count} 10.8 Popper row(s) "
                    f"(merged stats for {retire_res.stats_merged_count}); "
                    f"backup: {retire_res.db_backup_path}"
                )
        elif dry_run:
            print("\nDry-run only. Pass --execute to move these 10.8 files to staging.")
        return 0

    failed_transfers = 0
    for plan in plans:
        if plan.selected:
            if plan.stem in already_migrated:
                print(f"\n{plan.stem}  [already migrated - skipped]")
                continue
            print_plan(plan, dry_run)
            if args.execute:
                table_failed = 0
                for transfer in plan.transfers:
                    try:
                        status = execute_transfer(transfer, dry_run=False, pac_key=cabinet.pac_key)
                    except (OSError, RuntimeError) as exc:
                        status = "error"
                        failed_transfers += 1
                        table_failed += 1
                        plan.warnings.append(f"transfer failed for {transfer.dest.name}: {exc}")
                    transfer.status = status
                    if status not in {"copied", "moved", "hardlinked", "created", "updated", "removed", "planned"}:
                        if status != "error":
                            plan.warnings.append(f"{transfer.dest.name}: {status}")
                if table_failed == 0:
                    already_migrated.add(plan.stem)
                    partial_new_counts.pop(plan.stem, None)

    if not dry_run and getattr(args, "save_vni_key", False) and cabinet.pac_key:
        vni_key_dest = cabinet.dest.parent / "vni.key"
        if not vni_key_dest.is_file():
            try:
                saved_p = save_pac_key_to_vpx109_root(cabinet.dest, cabinet.pac_key)
                print(f"\nSaved vni.key to {saved_p} for future Manage 10.9 .pac conversions (key value hidden).")
            except OSError as exc:
                eprint(f"Warning: could not save vni.key to {vni_key_dest}: {exc}")

    if getattr(args, "popper_add_109", False):
        if database is None or not database.is_file():
            eprint("Popper database not found; cannot run --popper-add-109.")
        else:
            target_plans = [p for p in plans if p.selected] if args.only else list(plans)
            copy_pl = not bool(getattr(args, "no_popper_playlists", False))
            pop_res = execute_popper_add_109(
                database,
                target_plans,
                cabinet.dest,
                emu_name=str(getattr(args, "popper_emu_name", DEFAULT_POPPER_109_EMU_NAME)),
                copy_playlists=copy_pl,
                create_playlist=copy_pl,
                clear_keep_displays=not bool(getattr(args, "popper_keep_displays", False)),
                dry_run=dry_run,
                include_planned_unmigrated=dry_run,
            )
            to_add_n = sum(1 for it in pop_res.items if it.status == "add")
            already_n = sum(1 for it in pop_res.items if it.status == "already_in_109")
            not_mig_n = sum(1 for it in pop_res.items if it.status == "not_migrated")
            emu_action = "create emulator" if pop_res.will_create_emulator else f"use emulator ID {pop_res.emu109_id}"
            if dry_run:
                print(
                    f"\n[DRY-RUN] Popper 10.9 ({pop_res.emu_name}): would {emu_action}, "
                    f"add {to_add_n} table(s) ({already_n} already in 10.9, {not_mig_n} not migrated)"
                    + (", create SQL playlist" if (copy_pl and pop_res.will_create_playlist) else "")
                )
            else:
                print(
                    f"\nPopper 10.9 ({pop_res.emu_name}, EMUID={pop_res.emu109_id}): "
                    f"added {pop_res.added_count} table(s), copied {pop_res.playlists_copied} playlist "
                    f"membership(s) ({already_n} already in 10.9, {not_mig_n} not migrated)."
                )
                if pop_res.backup_path is not None:
                    print(f"Popper DB backup: {pop_res.backup_path}")
            for w in pop_res.warnings:
                print(f"  Note: {w}")

    if (
        cabinet.cabinet_profile != "desktop"
        and cabinet.nixie_layout_folder is not None
        and (cabinet.default_dmd_bg is not None or cabinet.default_nodmd_bg is not None)
    ):
        cw, ch, dx, dy, dw, dh = cabinet.default_dmd_cutout
        if cabinet.default_dmd_rect is not None:
            dx, dy, dw, dh = cabinet.default_dmd_rect
        nlf_res = sync_nixie_layout_folder(
            cabinet.nixie_layout_folder,
            default_dmd_bg=cabinet.default_dmd_bg,
            default_nodmd_bg=cabinet.default_nodmd_bg,
            canvas_w=cw,
            canvas_h=ch,
            cut_x=dx,
            cut_y=dy,
            cut_w=dw,
            cut_h=dh,
            builtin_layouts_dir=find_vpx109_builtin_nixie_layouts(cabinet.dest),
            ffmpeg_path=cabinet.ffmpeg_path,
            dry_run=dry_run,
        )
        prefix_nlf = "[DRY-RUN] " if dry_run else ""
        print(
            f"\n{prefix_nlf}Centralized Nixie LayoutFolder ({cabinet.nixie_layout_folder}): "
            f"{len(nlf_res.written_files)} default file(s), {len(nlf_res.copied_builtins)} built-in layout(s)"
        )
        for w in nlf_res.warnings:
            print(f"  Note: {w}")
        if (
            not dry_run
            and nlf_res.dmd_active
            and cabinet.vpx109_ini_check is not None
            and cabinet.vpx109_ini_check.exists
            and not cabinet.vpx109_ini_check.off_cabinet
            and cabinet.vpx109_ini_check.ini_path is not None
            and cabinet.vpx109_ini_check.ini_path.is_file()
        ):
            nlf_fixes = [fx for fx in cabinet.vpx109_ini_check.fixes if fx.id == "nixie_layout_folder" and fx.needs_fix]
            if nlf_fixes:
                bak_nlf, _cnt = apply_vpx109_ini_fixes(cabinet.vpx109_ini_check.ini_path, nlf_fixes)
                print(f"  Updated [Plugin.Nixie] LayoutFolder in {cabinet.vpx109_ini_check.ini_path} (backup: {bak_nlf.name})")

    if getattr(args, "fix_vpx109_ini", False):
        ini_chk = cabinet.vpx109_ini_check
        if ini_chk is None or not ini_chk.exists or ini_chk.ini_path is None:
            eprint("VPinballX.ini not found; pass --vpx109-ini PATH to specify it explicitly.")
        else:
            pending_t1 = [fx for fx in ini_chk.fixes if fx.tier == 1 and fx.needs_fix]
            if not pending_t1:
                print(f"VPinballX.ini ({ini_chk.ini_path}) already matches all recommended settings.")
            elif dry_run:
                print(f"\n[DRY-RUN] Would update {ini_chk.ini_path} (after creating timestamped .bak backup):")
                for fx in pending_t1:
                    for k, v in fx.updates.items():
                        print(f"  [{fx.section}] {k}: {fx.current.get(k, '(unset)')} -> {v}")
            else:
                bak, n_keys = apply_vpx109_ini_fixes(ini_chk.ini_path, pending_t1)
                print(f"\nUpdated {n_keys} setting(s) in {ini_chk.ini_path} (backup saved: {bak.name})")
                cabinet.vpx109_ini_check = inspect_vpx109_ini(
                    ini_chk.ini_path,
                    dest_tables=cabinet.dest,
                    dof_check=cabinet.dof_check,
                    default_dmd_monitor=cabinet.default_dmd_monitor,
                    display_ids_by_origin=cabinet.vpx109_display_ids,
                    cabinet_profile=cabinet.cabinet_profile,
                    nixie_layout_folder=cabinet.nixie_layout_folder,
                )
    report = layout_for(args).report
    orphans = find_orphan_sidecar_dirs(plans, cabinet)
    reported = [plan for plan in plans if plan.selected] if args.only else list(plans)
    archived_csv = archive_existing_report(report)
    if archived_csv is not None:
        eprint(f"archived previous CSV report -> {archived_csv.name}")
    write_report(reported, report, dry_run or not args.execute)
    html_report: Path | None = None
    if not getattr(args, "no_html", False):
        html_report = report.with_suffix(".html")
        archived_html = archive_existing_report(html_report)
        if archived_html is not None:
            eprint(f"archived previous HTML report -> {archived_html.name}")
        write_html_report(
            reported,
            html_report,
            dry_run or not args.execute,
            size_estimate,
            dest_tables=cabinet.dest,
            dmd_global=cabinet.dmddevice_global,
            screenres=cabinet.screenres_summary,
            dof_check=cabinet.dof_check,
            vpx109_ini_check=cabinet.vpx109_ini_check,
            migrated_stems=already_migrated,
            partial_new_counts=partial_new_counts,
            orphans=orphans,
            disk_space=disk_space,
        )
    if orphans:
        print(
            f"Folders next to your .vpx files that no table claimed ({len(orphans)}); "
            "review and copy by hand if needed: " + ", ".join(orphans)
        )
    print_checklist(
        cabinet.dest,
        cabinet.vpx_root,
        dmd_global=cabinet.dmddevice_global,
        screenres=cabinet.screenres_summary,
        dof_check=cabinet.dof_check,
        vpx109_ini_check=cabinet.vpx109_ini_check,
    )
    print_summary(
        plans,
        dry_run,
        report,
        size_estimate=size_estimate,
        html_report=html_report,
        disk_space=disk_space,
    )
    if dry_run:
        print("\nDry-run only. Pass --execute to apply these changes.")
    return 1 if failed_transfers else 0


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if args.self_test:
        from .tests.test_core import run_self_test

        return run_self_test()
    if args.web or args.lan:
        from .ui.server import serve_web_ui

        return serve_web_ui(
            config_path=Path(args.config) if args.config else None,
            scan_root=Path(args.scan_root) if args.scan_root else None,
            no_config=bool(args.no_config),
            port=int(args.port),
            host=args.host,
            lan=bool(args.lan),
            pin=args.pin,
            open_browser=not bool(args.no_browser),
        )
    if args.init is not None:
        return run_init(args, explicit_dests=_explicit_cli_dests(parser, raw_argv))
    if args.interactive or (not raw_argv and sys.stdin.isatty()):
        return run_interactive(args)
    if not args.no_config:
        cfg_path = Path(args.config) if args.config else Path(DEFAULT_CONFIG_NAME)
        if args.config and not cfg_path.is_file():
            raise SystemExit(f"Config file not found: {cfg_path}")
        if cfg_path.is_file():
            eprint(f"loaded config: {cfg_path}")
            explicit = _explicit_cli_dests(parser, raw_argv)
            apply_config_to_args(args, load_config_ini(cfg_path), explicit)
    return run(args)
