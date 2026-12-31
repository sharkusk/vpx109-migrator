"""Comprehensive built-in self-test suite for vpx109_migrator core modules."""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from ..cfb import (
    CompoundFileReader,
    build_compound_file,
    empty_compound_file,
    olefile,
    read_vpx_table_info,
    read_vpreg_storages,
)
from ..cli import _explicit_cli_dests, build_parser, run, run_interactive
from ..delete109 import (
    DEFAULT_DELETE_109_TRASH_DIRNAME,
    default_delete109_trash_root,
    execute_delete_109_tables,
    list_deleted_109_batches,
    plan_delete_109_tables,
    purge_deleted_109_batch,
    restore_deleted_109_table,
)
from ..diagnostics import (
    DofCheckResult,
    VpmRegistryOverride,
    apply_vpx109_ini_fixes,
    format_dof_checklist_cli,
    format_dof_checklist_html,
    format_vpx109_ini_checklist_cli,
    format_vpx109_ini_checklist_html,
    inspect_dof_config,
    inspect_vpx109_ini,
    read_ini_values,
)
from ..dof_sync import (
    apply_dof_config_zip,
    check_dof_remote_version,
    compute_dof_version_delta,
    detect_dof_config_dirs,
    diff_dof_config_tables,
    download_dof_config_zip,
    evaluate_dof_update_available,
    is_dof_auto_check_due,
    load_dof_sync_state,
    parse_dof_config_tables,
    read_local_dof_version,
    save_dof_sync_state,
    sync_dof_config,
    validate_dof_api_key,
    verify_dof_api_key,
)
from ..discovery import (
    VPX109_EXE_CANDIDATES,
    apply_config_to_args,
    discover_cabinet,
    find_vpx109_exe,
    load_aliases,
    load_config_ini,
    render_config_ini,
    suggest_dest_tables,
)
from ..displays import (
    B2S_OVERLAY_SIDECAR_SUFFIX,
    B2SPRO_SETTINGS_KEYS,
    DisplayMonitor,
    INI_DELETE_KEY,
    b2spro_displays_xml_path,
    build_scoreview_override,
    detect_b2spro_plugin_installed,
    directb2s_dmd_info,
    extract_directb2s_dmd_image,
    find_ffmpeg,
    ini_section_matches,
    is_b2spro_enabled_in_ini,
    is_b2spro_path,
    keep_displays_media_folders,
    load_dmddevice_global_geometry,
    load_dmddevice_overrides,
    load_dmddevice_settings,
    load_pinup_monitors,
    load_pinup_topper_on_scoreview,
    load_screenres_summary,
    manage_b2s_overlays,
    merge_ini_section,
    parse_b2s_table_settings_xml,
    parse_dmd_origin,
    render_b2spro_displays_xml,
    render_nix_layout,
    render_vpmu_nix_layout,
    resolve_cabinet_monitors,
    resolve_default_dmd_cutout,
)
from ..executor import (
    compute_size_estimates,
    detect_existing_migrations,
    execute_transfer,
    hardlink_execution_issue,
)
from ..manage109 import (
    _read_b2s_dmd_rect,
    build_manage109_context,
    collect_cabinet_dmd_presets,
    execute_109_plans,
    manage_109_b2s_overlays_action,
    manage_109_convert_pac_action,
    manage_109_save_vps_link_action,
    manage_109_set_rom_alias_action,
    manage_109_update_dmd_position_action,
    plan_109_display_actions,
    resolve_109_dmd_preview_media,
    scan_109_tables,
    sync_b2spro_table_inis,
)
from ..info_editor import (
    read_editable_table_info,
    save_editable_table_info,
)
from ..installer import (
    StagedItem,
    classify_staged_paths,
    execute_table_install,
    extract_folder_variant_suffix,
    list_rom_variant_candidates,
    normalize_imported_files_action,
    plan_table_install,
    resolve_central_roms,
    suggest_folder_name,
    suggest_unique_folder_name,
    suggest_variant_tag,
)
from ..rename_ops import (
    execute_table_renames,
    plan_bulk_normalize_renames,
    plan_bulk_sort_renames,
    plan_table_renames,
    suggest_library_sort_folder,
)
from ..media_sync import (
    execute_two_way_media_sync,
    plan_two_way_media_sync,
)
from ..vps import (
    DEFAULT_VPS_SYNC_FIELDS,
    VPS_METADATA_FIELDS,
    VpsCatalog,
    _is_vpu_patch,
    _release_date_ms,
    evaluate_table_vps_status,
    format_info_title,
    is_vps_vpmu_entry,
    normalize_vps_sync_fields,
    rank_vps_game_files,
    read_info_vps_fields,
    suggest_vps_matches,
    write_info_vps_link,
)
from ..vpupatch import (
    BKT,
    DEL,
    EQL,
    ESC,
    INS,
    MOD,
    VpuPatchMismatchError,
    apply_vpu_patch,
)
from ..pac_bridge import (
    find_pac_converter,
    load_pac_key_from_file,
    load_vni_key_from_dmddevice,
    resolve_pac_key,
    validate_pac_key,
)
from ..models import (
    DEFAULT_CONFIG_NAME,
    DEFAULT_DEST_TABLES,
    DEFAULT_POPPER_DB,
    DEFAULT_POPPER_MEDIA,
    DEFAULT_PUPVIDEOS,
    DEFAULT_SOURCE_ROMS,
    DEFAULT_SOURCE_TABLES,
    DEFAULT_SOURCE_VPINMAME,
    DEFAULT_SOURCE_VPMALIAS,
    DEFAULT_SOURCE_VPX,
    DirCache,
    ScriptInfo,
    SizeEstimate,
    TablePlan,
    Transfer,
    WINDOWS_MAX_PATH,
    _temp_sibling_path,
    check_plan_path_lengths,
    check_tree_path_lengths,
    classify_warning,
    format_path_length_warning,
    ignore_keys,
    ignored_table,
    normalize_cabinet_profile,
    parse_parked_b2s,
    read_text,
    split_warnings,
    zip_index,
)
from ..planner import (
    Cabinet,
    _add,
    _attach_rom,
    _dir_is_music_only,
    _find_parked_backglasses,
    _plan_cleanup_empty_pup,
    _plan_color_and_sound,
    _plan_dmd,
    _plan_dynamic_music,
    _plan_media,
    _plan_music,
    _plan_pup,
    _plan_rom,
    _plan_vpreg,
    _table_file_transfers,
    analyze_table,
    apply_share_policy,
    discover_tables,
    find_orphan_sidecar_dirs,
    find_sibling_sidecars,
    format_orphan_sidecars_html,
    index_media,
    layout_for,
    load_gamelist_families,
    plan_media_only,
    resolve_layout,
    resolve_rom,
    split_set_parents,
)
from ..popper import (
    POPPER_BACKUP_DIRNAME,
    PopperRecord,
    VPX109_POPPER_LAUNCH_SCRIPT,
    backup_popper_db,
    build_table_info,
    default_retire_staging_root,
    execute_popper_add_109,
    execute_repair_popper_109_gamenames,
    execute_retire_tables,
    list_retired_batches,
    load_last_scan_options,
    load_migration_state,
    load_popper_games,
    merge_table_info,
    migration_state_path,
    plan_repair_popper_109_gamenames,
    restore_retired_table,
    save_last_scan_options,
    save_migration_state,
    set_table_verification_state,
    update_popper_109_launch_script,
    upsert_popper_109_game,
)
from ..pup import (
    FULLDMD_PUP_MARKER,
    _dir_has_real_files,
    inspect_pup_screens,
    normalize_fulldmd_mode,
    patch_pup_pack_for_scoreview,
    render_pup_displays_json,
)
from ..reporting import archive_existing_report, write_html_report
from ..scoreview import is_custom_scoreview_nix
from ..script_parser import (
    eval_vbs_expr,
    extract_script_version_hints,
    merge_included_scripts,
    parse_script,
    table_has_dmd,
)
from ..updater import (
    apply_staged_update,
    default_update_include_prereleases,
    default_update_stable_only,
    download_and_stage_update,
    is_newer_version,
    select_latest_release,
)
from ..vpxmedia import (
    MAX_VPXMEDIA_API_KEY_LEN,
    VPXMEDIA_BACKUP_DIRNAME,
    VPXMEDIA_BASE_URL,
    VPXMEDIA_BULK_DEFAULT_TYPES,
    VPXMEDIA_DEFAULT_TYPES,
    VPXMEDIA_INSTALLED_MANIFEST_FILE,
    VPXMEDIA_LIBRARY_CACHE_FILE,
    execute_vpxmedia_bulk_fill,
    get_table_vpxmedia_choices,
    index_library_by_vps_id,
    install_vpxmedia_item,
    load_vpxmedia_installed_manifest,
    load_vpxmedia_library_cache,
    pick_vpxmedia_file_for_policy,
    plan_vpxmedia_bulk_fill,
    save_vpxmedia_installed_manifest,
    save_vpxmedia_library_cache,
    search_vpxmedia,
    sync_vpxmedia_library_cache,
    validate_vpxmedia_api_key,
    verify_vpxmedia_api_key,
    vpxmedia_installed_manifest_path,
    vpxmedia_library_cache_path,
)

def run_self_test() -> int:
    """Check the script parser, alias resolution, and the empty VPReg document."""

    medieval = """
    'Const cGameName = "mm_10"
    Const cGameName="mm_109c" 'Unofficial
    .GameName = cGameName
    ExecuteGlobal GetTextFile("core.vbs")
    ExecuteGlobal GetTextFile("controller.vbs")
    """
    info = parse_script(medieval)
    assert info.roms == ["mm_109c"], info.roms
    assert info.alternate_roms == ["mm_10"], info.alternate_roms
    switched = """
    'Const cGameName = "mm_10"
    'Const cGameName = "mm_109"
    '  If cGameName = "jd_l1" Then
    '  cGameName = "rom_name"
    Const cGameName = "mm_109c"
    """
    switched_info = parse_script(switched)
    assert switched_info.roms == ["mm_109c"]
    assert switched_info.alternate_roms == ["mm_10", "mm_109"], switched_info.alternate_roms

    sample = PopperRecord(
        rom="afm_113",
        display="Attack from Mars (Bally 1995)",
        year=1995,
        manufacturer="Bally",
        authors=["G5k", "DJRobX"],
        ipdb="3781",
        vps_id="S8s42gK5",
        tags=["FastFlips", "PuP-Pack"],
        designer="Brian Eddy",
        players=4,
        game_type="SS",
        theme="Aliens - Martians - Fantasy",
        version="1.1",
        last_run="2025-10-26T20:14:05",
        start_count=53,
        run_time=6881,
    )
    document = json.loads(build_table_info(sample, sample.display, "afm_113b"))
    assert document["Info"]["Title"] == sample.display
    assert document["Info"]["ROM"] == "afm_113b"
    assert document["Info"]["Year"] == 1995
    assert document["Info"]["VPSId"] == "S8s42gK5"
    assert document["Info"]["IPDBId"] == "3781"
    assert document["Info"]["Designer"] == "Brian Eddy"
    assert document["User"]["StartCount"] == 53
    assert document["User"]["Tags"] == ["FastFlips", "PuP-Pack"]
    assert "VPX" not in document
    assert "Description" not in document["Info"]
    bare = json.loads(build_table_info(None, "No Database", None))
    assert bare == {"Info": {"Title": "No Database"}}
    assert [name.casefold() for name in info.includes] == ["core.vbs", "controller.vbs"]

    wizard = r"""
    Const cGameName = "woz_original"
    Const tempcGameName = "WoZ"
    DirName = curDir & "\" & tempcGameName & ".UltraDMD"
    UltraDMD.SetProjectFolder DirName
    """
    info = parse_script(wizard)
    assert info.roms == ["woz_original"], info.roms
    assert info.project_folders == ["WoZ.UltraDMD"], info.project_folders

    jaws = r"""
    Const cGameName = "Jaws"
    Sub myPlayMusicForMode(Mode)
    Case 1: song = "Jaws\Music_Theme.mp3": endmusic: playmusic song
    End Sub
    UltraDMD.SetProjectFolder curDir & "\Jaws.UltraDMD"
    """
    info = parse_script(jaws)
    assert info.roms == ["Jaws"]
    assert info.music == [r"Jaws\Music_Theme.mp3"], info.music
    assert info.dynamic_music == 1, info.dynamic_music
    assert info.project_folders == ["Jaws.UltraDMD"], info.project_folders

    kiss = """
    ExecuteGlobal GetTextFile("core.vbs")
    ExecuteGlobal GetTextFile("KISSMusic.vbs")
    Const cGameName = "kiss_original_2016"
    """
    info = parse_script(kiss)
    assert "KISSMusic.vbs" in info.includes
    assert "core.vbs" in info.includes

    # Scared Stiff: `If cGameName = "SS_01" then` is a comparison, not an active override,
    # while SS_01 is still collected into alternate_roms so all potential ROMs are copied.
    scared = """
    'Const cGameName = "SS_01"
    Const cGameName = "SS_15"
    If cGameName = "SS_01" then
        x = 1
    End If
    """
    scared_info = parse_script(scared)
    assert scared_info.roms == ["SS_15"], scared_info.roms
    assert "SS_01" in scared_info.alternate_roms, scared_info.alternate_roms

    # Twilight Zone: Select Case Romset evaluates Romset = 0 -> tz_94ch active, tz_94h alternate.
    tz = """
    Romset = 0
    Select Case Romset
    Case 0: cGameName = "tz_94ch"
    Case 1: cGameName = "tz_94h"
    End Select
    """
    tz_info = parse_script(tz)
    assert tz_info.roms == ["tz_94ch"], tz_info.roms
    assert tz_info.alternate_roms == ["tz_94h"], tz_info.alternate_roms

    # Black Hole: single-line If RomSet = N then cGameName=...
    bh = """
    RomSet = 5
    If RomSet = 1 then cGameName="blckhole":DisplayTimer6.Enabled = true End If
    If RomSet = 5 then cGameName="blkhole7":DisplayTimer7.Enabled = true End If
    If RomSet = 6 then cGameName="blkhol7s":DisplayTimer7.Enabled = true End If
    """
    bh_info = parse_script(bh)
    assert bh_info.roms == ["blkhole7"], bh_info.roms
    assert set(bh_info.alternate_roms) == {"blckhole", "blkhol7s"}, bh_info.alternate_roms

    # Haunted House: multi-line If/Else/End If
    hh = """
    Dim RomSet: RomSet = 1
    If RomSet = 1 then
        cGameName = "hh"
    Else
        cGameName = "hh7"
    End If
    """
    hh_info = parse_script(hh)
    assert hh_info.roms == ["hh"], hh_info.roms
    assert hh_info.alternate_roms == ["hh7"], hh_info.alternate_roms

    # Comma-separated Const, `&` inside quotes, comment ending with ` _`, FlexDMD, PuP, VPinSPA
    misc = r"""
    ' A comment ending in underscore _
    Const cGameName="poto",UseSolenoids=2
    Const myGameName = "gameofthrones"
    Const pGameName = "IM_LOTB"
    cPuPPack = "pup-pack_name"
    PuPlayer.B2SInit "", pGameName
    .ProjectFolder = ".\" & myGameName & ".FlexDMD\"
    Dim MusicSubDirectory : MusicSubDirectory = "TNA\"
    playmedia "player1.wav", "Music", pAudio
    PlayMusic "gotham" & INT(RND*4)+1 & ".mp3"
    SaveValue cGameName, "HighScore1", 100
    Set Controller = CreateObject("VPinSPA.Controller")
    """
    misc_info = parse_script(misc)
    assert misc_info.roms == ["poto"], misc_info.roms
    assert misc_info.pup_packs == ["IM_LOTB"], misc_info.pup_packs
    assert "gameofthrones.FlexDMD" in misc_info.project_folders, misc_info.project_folders
    assert "TNA" in misc_info.music_folders, misc_info.music_folders
    assert "gotham" in misc_info.music_prefixes, misc_info.music_prefixes
    assert "player1.wav" not in misc_info.music, misc_info.music
    assert "poto" in misc_info.vpreg_keys, misc_info.vpreg_keys
    assert misc_info.uses_vpinspa is True
    assert eval_vbs_expr('"Cheech & Chong" & " - Trip"', {}, False) == "Cheech & Chong - Trip"

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        roms = root / "roms"
        roms.mkdir()
        parent = roms / "afm_113.zip"
        child = roms / "afm_113b.zip"
        parent.write_bytes(b"p" * 1000)
        child.write_bytes(b"c" * 100)
        (roms / "mm_10.zip").write_bytes(b"p" * 5000)
        (roms / "mm_109.zip").write_bytes(b"s" * 100)
        (roms / "mm_109c.zip").write_bytes(b"c" * 100)
        (roms / "acd_170.zip").write_bytes(b"p" * 1000)
        (roms / "acd_170hc.zip").write_bytes(b"f" * 900)
        zips = zip_index(roms, DirCache())
        aliases = {"afm_113bw": "afm_113", "taf_l7_bw": "taf_l7"}
        owned, chain = resolve_rom("afm_113b", aliases, zips)
        assert owned == child and chain == [], (owned, chain)
        parents = split_set_parents(child, zips)
        assert [path.name for path, _reason in parents] == ["afm_113.zip"], parents
        medieval = zips["mm_109c"]
        assert [path.name for path, _reason in split_set_parents(medieval, zips)] == ["mm_10.zip"]
        full, _chain = resolve_rom("acd_170hc", aliases, zips)
        assert full is not None and split_set_parents(full, zips) == []
        aliased, chain = resolve_rom("afm_113bw", aliases, zips)
        assert aliased == parent and chain == ["afm_113"], (aliased, chain)
        missing, chain = resolve_rom("taf_l7_bw", aliases, zips)
        assert missing is None and chain == ["taf_l7"]

        # gamelist.txt family split-set parent resolution (non-prefix tz_94h -> tz_92, ignoring tz_p4)
        for zname, members in [
            ("tz_92.zip", {"tzone9_2.rom": b"a" * 300, "tzu14_l2.rom": b"b" * 1000}),
            ("tz_94h.zip", {"tz_94h.rom": b"c" * 300}),
            ("tz_p4.zip", {"tz_p4.rom": b"d" * 300, "u14.rom": b"e" * 1500, "u15.rom": b"f" * 500}),
        ]:
            with zipfile.ZipFile(roms / zname, "w") as zf:
                for mname, mdata in members.items():
                    zf.writestr(mname, mdata)
        gamelist_path = root / "gamelist.txt"
        gamelist_path.write_text(
            "| Twilight Zone (9.2)              |  Yes  |  Yes  | Yes(2)|  Yes  | tz_92    |\n"
            "| Twilight Zone (9.4H)             |  Yes  |  Yes  | Yes(2)|  Yes  | tz_94h   |\n"
            "| Twilight Zone (P-4 Prototype)    |  Yes  |  Yes  | Yes(2)|  Yes  | tz_p4    |\n",
            encoding="utf-8",
        )
        zips_tz = zip_index(roms, DirCache())
        families = load_gamelist_families(root)
        tz_parents = split_set_parents(zips_tz["tz_94h"], zips_tz, gamelist_families=families)
        assert [p.name for p, _r in tz_parents] == ["tz_92.zip"], tz_parents

        def make_cabinet(**overrides: object) -> Cabinet:
            values: dict[str, object] = dict(
                vpx_root=root,
                vpinmame=root,
                tables=root,
                music=root,
                pov_dir=root,
                scripts_dir=root,
                user_dir=root,
                media_root=root,
                pup_root=root,
                dest=root / "out",
                vpxtool=None,
                cache=DirCache(),
                aliases={},
                zips=zips,
                nvram={},
                cfg={},
                altsound={},
                altcolor={},
                pupvideos={},
                povs={},
                scripts={},
                user_files={},
                dmd_dirs={},
                media={},
                media_labels={},
                music_by_name={},
                empty_vpreg=False,
                parked_b2s=("auto", ()),
                split_parents=True,
            )
            values.update(overrides)
            return Cabinet(**values)  # type: ignore[arg-type]

        active = TablePlan(stem="Medieval Madness", vpx=root / "MM.vpx", dest_dir=root / "out" / "MM")
        active.rom = "mm_109c"
        _attach_rom(active, make_cabinet(), "mm_109c", "")
        assert active.parent_roms == ["mm_10"], active.parent_roms
        parent_notes = [item.note for item in active.transfers if item.kind == "rom-parent"]
        assert parent_notes == [
            "split-set parent (zip under 2 MB and parent more than twice as large)"
        ], parent_notes
        disabled = TablePlan(
            stem="Medieval Madness", vpx=root / "MM.vpx", dest_dir=root / "out" / "MM2"
        )
        disabled.rom = "mm_109c"
        _attach_rom(disabled, make_cabinet(split_parents=False), "mm_109c", "")
        assert disabled.parent_roms == []
        assert any(item.kind == "rom" for item in disabled.transfers)

        # Aliased ROM NVRAM seeding & aliased colorization file renaming & .pac warning
        nv_file = root / "afm_113.nv"
        nv_file.write_bytes(b"nv")
        ac_dir = root / "altcolor" / "afm_113"
        ac_dir.mkdir(parents=True)
        (ac_dir / "afm_113.cRZ").write_bytes(b"serum")
        pac_dir = root / "altcolor" / "gw_l5"
        pac_dir.mkdir(parents=True)
        (pac_dir / "pin2dmd.pac").write_bytes(b"pac")
        alias_plan = TablePlan(stem="AFM BW", vpx=root / "AFM.vpx", dest_dir=root / "out" / "AFM")
        alias_plan.rom = "afm_113bw"
        cab_alias = make_cabinet(
            aliases={"afm_113bw": "afm_113"},
            nvram={"afm_113": nv_file},
            altcolor={"afm_113": ac_dir, "gw_l5": pac_dir},
        )
        _attach_rom(alias_plan, cab_alias, "afm_113bw", "")
        _plan_color_and_sound(alias_plan, cab_alias)
        alias_dests = [t.dest.relative_to(alias_plan.dest_dir).as_posix() for t in alias_plan.transfers]
        assert "pinmame/nvram/afm_113bw.nv" in alias_dests, alias_dests
        assert "serum/afm_113bw/afm_113bw.cRZ" in alias_dests, alias_dests
        pac_plan = TablePlan(stem="GW", vpx=root / "GW.vpx", dest_dir=root / "out" / "GW")
        pac_plan.rom = "gw_l5"
        _plan_color_and_sound(pac_plan, cab_alias)
        assert any(".pac" in w for w in pac_plan.warnings), pac_plan.warnings

        # Pure-Python OLE compound file round-trip (mini-stream + regular-sector stream) & VPReg split
        vpreg_data = build_compound_file(
            {
                "MyTable": {"HighScore1": b"123456", "BigBlob": b"X" * 5000},
                "OtherTable": {"Credits": b"\x01\x00"},
            }
        )
        shared = root / "User" / "VPReg.stg"
        shared.parent.mkdir()
        shared.write_bytes(vpreg_data)
        parsed_storages = read_vpreg_storages(shared)
        assert "mytable" in parsed_storages and "othertable" in parsed_storages
        assert parsed_storages["mytable"][1]["HighScore1"] == b"123456"
        assert parsed_storages["mytable"][1]["BigBlob"] == b"X" * 5000
        if olefile is not None:
            ole_check = olefile.OleFileIO(str(shared))
            try:
                assert ole_check.openstream(["MyTable", "HighScore1"]).read() == b"123456"
                assert ole_check.openstream(["MyTable", "BigBlob"]).read() == b"X" * 5000
            finally:
                ole_check.close()

        split_plan = TablePlan(stem="T", vpx=root / "T.vpx", dest_dir=root / "out" / "TSplit")
        _plan_vpreg(
            split_plan,
            make_cabinet(user_files={"vpreg.stg": shared}, vpreg_storages=parsed_storages),
            ScriptInfo(uses_vpreg=True, vpreg_keys=["MyTable"]),
        )
        assert split_plan.transfers[0].action == "CREATE"
        assert split_plan.transfers[0].payload is not None
        assert split_plan.warnings == []
        split_out = root / "split_out.stg"
        split_out.write_bytes(split_plan.transfers[0].payload)
        split_back = read_vpreg_storages(split_out)
        assert set(split_back.keys()) == {"mytable"}, split_back.keys()
        assert split_back["mytable"][1]["HighScore1"] == b"123456"
        assert split_back["mytable"][1]["BigBlob"] == b"X" * 5000

        saving = ScriptInfo(uses_vpreg=True)
        copied = TablePlan(stem="T", vpx=root / "T.vpx", dest_dir=root / "out" / "T")
        _plan_vpreg(copied, make_cabinet(user_files={"vpreg.stg": shared}), saving)
        assert copied.transfers[0].source == shared and copied.transfers[0].action == "COPY"
        assert "every table" in copied.warnings[0]
        emptied = TablePlan(stem="T", vpx=root / "T.vpx", dest_dir=root / "out" / "T2")
        _plan_vpreg(
            emptied, make_cabinet(user_files={"vpreg.stg": shared}, empty_vpreg=True), saving
        )
        assert emptied.transfers[0].action == "CREATE" and emptied.transfers[0].source is None
        assert "created empty" in emptied.warnings[0]
        quiet = TablePlan(stem="T", vpx=root / "T.vpx", dest_dir=root / "out" / "T3")
        _plan_vpreg(quiet, make_cabinet(user_files={"vpreg.stg": shared}), ScriptInfo())
        assert quiet.transfers[0].action == "CREATE" and quiet.warnings == []
        only = TablePlan(stem="Only", vpx=root / "Only.vpx", dest_dir=root / "out" / "Only")
        only_vpx = root / "Only.vpx"
        only_vpx.write_bytes(b"vpx")
        _add(only, "COPY", only_vpx, only.dest_dir / only_vpx.name, "vpx")
        _add(only, "COPY", shared, only.dest_dir / "user" / "VPReg.stg", "vpreg", "shared registry")
        apply_share_policy([only], move=True)
        kept = {item.kind: item.action for item in only.transfers}
        assert kept["vpx"] == "MOVE" and kept["vpreg"] == "COPY", kept

        # Hardlink mode links immutable assets and copies mutable state; scan error downgrades --move.
        apply_share_policy([only], move=False, hardlink=True)
        linked = {item.kind: item.action for item in only.transfers}
        assert linked["vpx"] == "LINK" and linked["vpreg"] == "COPY", linked
        est_link = compute_size_estimates([only], hardlink=True)
        assert est_link.link_bytes == 3 and est_link.copy_bytes == shared.stat().st_size
        assert est_link.estimated_new_same_drive == shared.stat().st_size
        assert est_link.estimated_new_cross_drive == 3 + shared.stat().st_size
        assert only.size_bytes == 3 + shared.stat().st_size
        assert only.new_disk_bytes == shared.stat().st_size

        apply_share_policy([only], move=True, hardlink=False)
        est_move = compute_size_estimates([only], move=True)
        assert est_move.move_bytes == 3 and est_move.estimated_new_same_drive == shared.stat().st_size

        failed_plan = TablePlan(stem="Bad", vpx=root / "Bad.vpx", dest_dir=root / "out" / "Bad", error="boom")
        downgraded = apply_share_policy([only, failed_plan], move=True)
        assert downgraded is True
        assert all(t.action == "COPY" for t in only.transfers)

        media_root = root / "POPMedia" / "Visual Pinball X"
        (media_root / "Menu").mkdir(parents=True)
        (media_root / "Menu" / "Attack.mp4").write_bytes(b"m")
        (media_root / "System").mkdir()
        (media_root / "Topper").mkdir()
        (media_root / "Topper" / "Attack.mp4").write_bytes(b"t")
        (media_root / "Backglass").mkdir()
        (media_root / "Backglass" / "Attack.mp4").write_bytes(b"b")
        (media_root / "Backglass" / "Attack(1).mp4").write_bytes(b"b2")
        indexed, labels = index_media(media_root, DirCache(), skip_menu=False)
        assert "system" not in indexed and "menu" in indexed
        assert labels["topper"] == "Topper" and labels["backglass"] == "Backglass" and labels["menu"] == "Menu"
        indexed_skip, _ = index_media(media_root, DirCache(), skip_menu=True)
        assert "menu" not in indexed_skip
        media_plan = TablePlan(stem="Attack v2", vpx=root / "Attack v2.vpx", dest_dir=root / "out" / "Attack v2")
        _plan_media(
            media_plan,
            make_cabinet(media=indexed, media_labels=labels),
            PopperRecord(game_name="Attack"),
        )
        copied_names = [item.dest.name for item in media_plan.transfers]
        assert "(Topper) Attack v2.mp4" in copied_names, copied_names
        assert "(Backglass) Attack v2.mp4" in copied_names, copied_names
        assert "(Backglass) Attack v2(1).mp4" in copied_names, copied_names
        # Menu promotes to (ScoreView) when FullDMD is absent
        assert "(ScoreView) Attack v2.mp4" in copied_names, copied_names
        assert "Popper Playfield" in media_plan.missing and "Popper Wheel" in media_plan.missing
        # When both Menu and DMD are present, Menu (full-screen ScoreView bg) promotes to (ScoreView) and DMD stays (DMD)
        (media_root / "DMD").mkdir()
        (media_root / "DMD" / "Attack.mp4").write_bytes(b"dmd")
        indexed2, labels2 = index_media(media_root, DirCache(), skip_menu=False)
        media_plan2 = TablePlan(stem="Attack v2", vpx=root / "Attack v2.vpx", dest_dir=root / "out" / "Attack v2")
        _plan_media(
            media_plan2,
            make_cabinet(media=indexed2, media_labels=labels2),
            PopperRecord(game_name="Attack"),
        )
        sv_tr = next(tr for tr in media_plan2.transfers if tr.dest.name == "(ScoreView) Attack v2.mp4")
        assert sv_tr.source is not None and sv_tr.source.parent.name == "Menu"
        assert any(tr.dest.name == "(DMD) Attack v2.mp4" for tr in media_plan2.transfers)
        # When Menu is skipped/absent, DMD NEVER promotes to (ScoreView) — it stays strictly (DMD)
        indexed3, labels3 = index_media(media_root, DirCache(), skip_menu=True)
        media_plan3 = TablePlan(stem="Attack v2", vpx=root / "Attack v2.vpx", dest_dir=root / "out" / "Attack v2")
        _plan_media(
            media_plan3,
            make_cabinet(media=indexed3, media_labels=labels3),
            PopperRecord(game_name="Attack"),
        )
        assert not any(tr.dest.name.startswith("(ScoreView)") for tr in media_plan3.transfers), media_plan3.transfers
        dmd_tr3 = next(tr for tr in media_plan3.transfers if tr.dest.name == "(DMD) Attack v2.mp4")
        assert dmd_tr3.source is not None and dmd_tr3.source.parent.name == "DMD"

        # Music subfolder preservation & dynamic music folder/prefix discovery
        music_root = root / "Music"
        (music_root / "Blood Machines OST").mkdir(parents=True)
        (music_root / "Blood Machines OST" / "01 Intro.mp3").write_bytes(b"mp3")
        (music_root / "TNA").mkdir()
        (music_root / "TNA" / "TNA1.mp3").write_bytes(b"tna1")
        (music_root / "gotham1.mp3").write_bytes(b"g1")
        bm_plan = TablePlan(stem="BM", vpx=root / "BM.vpx", dest_dir=root / "out" / "BM")
        bm_cab = make_cabinet(
            music=music_root,
            music_by_name={"01 intro.mp3": [music_root / "Blood Machines OST" / "01 Intro.mp3"]},
        )
        _plan_music(bm_plan, bm_cab, "01 Intro.mp3")
        assert bm_plan.transfers[0].dest == bm_plan.dest_dir / "music" / "Blood Machines OST" / "01 Intro.mp3"
        dyn_info = ScriptInfo(music_folders=["TNA"], music_prefixes=["gotham"])
        dyn_plan = TablePlan(stem="Dyn", vpx=root / "Dyn.vpx", dest_dir=root / "out" / "Dyn")
        assert _plan_dynamic_music(dyn_plan, bm_cab, dyn_info) == 2
        dyn_dests = {t.dest.relative_to(dyn_plan.dest_dir).as_posix() for t in dyn_plan.transfers}
        assert dyn_dests == {"music/TNA/TNA1.mp3", "music/gotham1.mp3"}, dyn_dests

        # Generic parked backglass detection (auto XML sniff, explicit list, none) & VPMAlias.*.txt
        park_dir = root / "park_tables"
        park_dir.mkdir()
        b2s_xml = b'<?xml version="1.0" encoding="utf-8"?><DirectB2SData Version="1.0"></DirectB2SData>'
        (park_dir / "TableA.vpx").write_bytes(b"vpx")
        (park_dir / "TableA.BG").write_bytes(b2s_xml)
        (park_dir / "TableA.bak").write_bytes(b"not a backglass")
        (park_dir / "TableB.vpx").write_bytes(b"vpx")
        (park_dir / "TableB.directb2s.disabled").write_bytes(b2s_xml)
        park_cab = make_cabinet(tables=park_dir, parked_b2s=("auto", ()))
        plan_a = TablePlan(stem="TableA", vpx=park_dir / "TableA.vpx", dest_dir=root / "out" / "TableA")
        hits_a = _find_parked_backglasses(plan_a, park_cab)
        assert [p.name for p, _ in hits_a] == ["TableA.BG"], hits_a
        plan_b = TablePlan(stem="TableB", vpx=park_dir / "TableB.vpx", dest_dir=root / "out" / "TableB")
        hits_b = _find_parked_backglasses(plan_b, park_cab)
        assert [p.name for p, _ in hits_b] == ["TableB.directb2s.disabled"], hits_b
        assert _find_parked_backglasses(plan_a, make_cabinet(tables=park_dir, parked_b2s=("none", ()))) == []
        explicit_hits = _find_parked_backglasses(
            plan_b, make_cabinet(tables=park_dir, parked_b2s=parse_parked_b2s(".BG,.directb2s.disabled"))
        )
        assert [p.name for p, _ in explicit_hits] == ["TableB.directb2s.disabled"], explicit_hits

        alias_dir = root / "alias_test"
        alias_dir.mkdir()
        (alias_dir / "VPMAlias.txt").write_text("foo_mod,foo_base\nbar_mod,bar_old\n", encoding="utf-8")
        (alias_dir / "VPMAlias.custom.txt").write_text("bar_mod,bar_new\nbaz_mod,baz_base\n", encoding="utf-8")
        merged_aliases = load_aliases(alias_dir / "VPMAlias.txt")
        assert merged_aliases["foo_mod"] == "foo_base"
        assert merged_aliases["bar_mod"] == "bar_new"
        assert merged_aliases["baz_mod"] == "baz_base"

        # Original/EM tables with cGameName but no LoadVPM or hardware VBS should not flag missing ROM.
        orig_script = """
        Const cGameName = "woz_original"
        ExecuteGlobal GetTextFile("core.vbs")
        ExecuteGlobal GetTextFile("controller.vbs")
        Sub LoadVPM(a, b, c)
            Set Controller = CreateObject("VPinMAME.Controller")
        End Sub
        """
        orig_info = parse_script(orig_script)
        assert orig_info.uses_vpinmame is False
        orig_plan = TablePlan(stem="WoZ", vpx=root / "WoZ.vpx", dest_dir=root / "out" / "WoZ")
        orig_plan.rom = "woz_original"
        _plan_rom(orig_plan, make_cabinet(zips={}), [], uses_vpinmame=orig_info.uses_vpinmame)
        assert orig_plan.missing == [], orig_plan.missing
        assert orig_plan.rom_source == "non-ROM (Original/EM)"

        vpm_script = """
        Const cGameName = "poto"
        LoadVPM "01120100", "de.vbs", 3.12
        """
        vpm_info = parse_script(vpm_script)
        assert vpm_info.uses_vpinmame is True
        vpm_plan = TablePlan(stem="POTO", vpx=root / "POTO.vpx", dest_dir=root / "out" / "POTO")
        vpm_plan.rom = "poto"
        _plan_rom(vpm_plan, make_cabinet(zips={}), [], uses_vpinmame=vpm_info.uses_vpinmame)
        assert vpm_plan.missing == ["ROM zip poto"], vpm_plan.missing

        # PinMAME underscore-prefix resolution (e.g. `poto` -> `poto_a32`, `simp` -> `simp_a27`).
        (roms / "poto_a29.zip").write_bytes(b"a" * 300)
        (roms / "poto_a32.zip").write_bytes(b"b" * 1500)
        zips_poto = zip_index(roms, DirCache())
        poto_zip, poto_chain = resolve_rom("poto", {}, zips_poto)
        assert poto_zip is not None and poto_zip.name == "poto_a32.zip" and poto_chain == []

        # DmdDevice.ini per-ROM parsing (ignoring global sections)
        dmd_ini = root / "DmdDevice.ini"
        dmd_ini.write_text(
            "[global]\nresize = fit\n[virtualdmd]\nenabled = true\n"
            "[taxi_l4]\nvirtualdmd enabled = false\n"
            "[pizzatime]\nvirtualdmd left = 6472\nvirtualdmd top = 318\n"
            "virtualdmd width = 1776\nvirtualdmd height = 444\n",
            encoding="utf-8",
        )
        dmd_overrides = load_dmddevice_settings(root)
        assert "global" not in dmd_overrides and "virtualdmd" not in dmd_overrides
        assert dmd_overrides["taxi_l4"] == "virtualdmd disabled", dmd_overrides
        assert "pos=6472,318" in dmd_overrides["pizzatime"] and "1776x444" in dmd_overrides["pizzatime"]

        document = root / "VPReg.stg"
        document.write_bytes(empty_compound_file())
        with CompoundFileReader(document) as compound:
            assert compound.listdir() == []
        if olefile is not None:
            compound_ole = olefile.OleFileIO(str(document))
            try:
                assert compound_ole.listdir() == []
            finally:
                compound_ole.close()
    defaults = argparse.Namespace(
        source_vpx=DEFAULT_SOURCE_VPX,
        source_tables=None,
        source_music=None,
        source_user=None,
        source_scripts=None,
        source_pov=None,
        source_vpinmame=DEFAULT_SOURCE_VPINMAME,
        source_roms=None,
        source_nvram=None,
        source_cfg=None,
        source_altsound=None,
        source_altcolor=None,
        source_vpmalias=None,
        source_popper_media=DEFAULT_POPPER_MEDIA,
        source_pupvideos=DEFAULT_PUPVIDEOS,
        source_popper_db=DEFAULT_POPPER_DB,
        dest_tables=DEFAULT_DEST_TABLES,
        report=None,
    )
    cabinet_defaults = resolve_layout(defaults)
    assert cabinet_defaults.tables == Path(DEFAULT_SOURCE_TABLES)
    assert cabinet_defaults.roms == Path(DEFAULT_SOURCE_ROMS)
    assert cabinet_defaults.alias_file == Path(DEFAULT_SOURCE_VPMALIAS)
    assert cabinet_defaults.report == Path(DEFAULT_DEST_TABLES).parent / "migration_report.csv"
    moved = Path(temp) / "Visual Pinball"
    defaults.source_vpx = str(moved)
    defaults.source_vpinmame = str(moved / "VPinMAME")
    defaults._layout = None
    followed = resolve_layout(defaults)
    assert followed.tables == moved / "Tables"
    assert followed.music == moved / "Music"
    assert followed.pov_dir == moved / "POV"
    assert followed.roms == moved / "VPinMAME" / "roms"
    assert followed.alias_file == moved / "VPinMAME" / "VPMAlias.txt"
    defaults.source_tables = str(moved / "CustomTables")
    defaults.source_roms = str(moved / "CustomRoms")
    explicit = resolve_layout(defaults)
    assert explicit.tables == moved / "CustomTables"
    assert explicit.music == moved / "Music"
    assert explicit.roms == moved / "CustomRoms"

    assert parse_parked_b2s(None) == ("auto", ())
    assert parse_parked_b2s("auto") == ("auto", ())
    assert parse_parked_b2s("none") == ("none", ())
    assert parse_parked_b2s(" BG , .directb2s.bak ") == ("explicit", (".bg", ".directb2s.bak"))
    skipped_names = ignore_keys(
        "Nudge Test and Calibration.vpx\r\nJP's VPX7 Elasticity_Test.vpx\r\n"
    )
    assert ignored_table(Path("Nudge Test and Calibration.vpx"), skipped_names)
    assert ignored_table(Path("JP's VPX7 Elasticity_Test.vpx"), skipped_names)
    assert not ignored_table(Path("JP's VPX7 Rev2 Elasticity_Test.vpx"), skipped_names)
    assert not ignored_table(Path("Screen Size Calibration.vpx"), skipped_names)

    def blank_args(**overrides: object) -> argparse.Namespace:
        values: dict[str, object] = {
            name: None
            for name in (
                "source_vpx",
                "source_tables",
                "source_music",
                "source_user",
                "source_scripts",
                "source_pov",
                "source_vpinmame",
                "source_roms",
                "source_nvram",
                "source_cfg",
                "source_altsound",
                "source_altcolor",
                "source_vpmalias",
                "source_popper_media",
                "source_pupvideos",
                "source_popper_db",
            )
        }
        values["dest_tables"] = DEFAULT_DEST_TABLES
        values["report"] = None
        values.update(overrides)
        return argparse.Namespace(**values)

    bare = resolve_layout(blank_args())
    assert bare.vpx_root == Path(DEFAULT_SOURCE_VPX)
    assert bare.tables == Path(DEFAULT_SOURCE_TABLES)
    assert bare.vpinmame == Path(DEFAULT_SOURCE_VPINMAME)
    assert bare.roms == Path(DEFAULT_SOURCE_ROMS)
    assert bare.media_root == Path(DEFAULT_POPPER_MEDIA)
    assert bare.pup_root == Path(DEFAULT_PUPVIDEOS)
    assert bare.skip_stems == set()
    if Path(DEFAULT_POPPER_DB).is_file():
        assert bare.popper_db == Path(DEFAULT_POPPER_DB)
    else:
        assert bare.popper_db is None

    with tempfile.TemporaryDirectory() as cabinet_root:
        cabinet_path = Path(cabinet_root)
        launch = cabinet_path / "Visual Pinball"
        games = launch / "Tables"
        rom_dir = launch / "VPinMAME" / "zipfiles"
        media = cabinet_path / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        pup = cabinet_path / "PinUPSystem" / "PUPVideos"
        for path in (games, rom_dir, media, pup, launch / "Music"):
            path.mkdir(parents=True)
        other = cabinet_path / "other" / "Visual Pinball"
        (other / "Tables").mkdir(parents=True)
        database = cabinet_path / "PUPDatabase.db"
        connection = sqlite3.connect(str(database))
        connection.execute(
            """
            CREATE TABLE Emulators (
                EMUID INTEGER PRIMARY KEY,
                EmuName TEXT,
                EmuLaunchDir TEXT,
                DirGames TEXT,
                DirRoms TEXT,
                DirMedia TEXT,
                IgnoreFileScan TEXT
            )
            """
        )
        connection.execute(
            "INSERT INTO Emulators VALUES (1, ?, ?, ?, ?, ?, ?)",
            (
                "Visual Pinball X",
                str(launch),
                str(games),
                str(rom_dir),
                str(media),
                "Nudge Test and Calibration.vpx\r\nJP's VPX7 Elasticity_Test.vpx\r\n",
            ),
        )
        connection.execute(
            "INSERT INTO Emulators VALUES (9, ?, ?, ?, ?, ?, ?)",
            (
                "Visual Pinball X 10.9",
                str(other),
                str(other / "Tables"),
                "",
                str(media),
                "Screen Size Calibration.vpx",
            ),
        )
        connection.commit()
        connection.close()
        found = resolve_layout(blank_args(source_popper_db=str(database)))
        assert found.vpx_root == launch
        assert found.tables == games
        assert found.music == launch / "Music"
        assert found.user_dir == launch / "User"
        assert found.vpinmame == rom_dir.parent
        assert found.roms == rom_dir
        assert found.nvram == rom_dir.parent / "nvram"
        assert found.media_root == media
        assert found.pup_root == pup
        assert ignored_table(Path("Nudge Test and Calibration.vpx"), found.skip_stems)
        assert not ignored_table(Path("Screen Size Calibration.vpx"), found.skip_stems)
        backup = cabinet_path / "backup" / "Visual Pinball"
        (backup / "Tables").mkdir(parents=True)
        forced = resolve_layout(
            blank_args(source_popper_db=str(database), source_vpx=str(backup))
        )
        assert forced.tables == backup / "Tables"
        assert forced.music == backup / "Music"
        assert forced.vpinmame == backup / "VPinMAME"
        assert forced.roms == backup / "VPinMAME" / "roms"
        assert forced.media_root == media
        assert forced.pup_root == pup

        # Auto-discovery scan, INI config round-trip, CLI precedence, and HTML report
        (games / "Sample & Test.vpx").write_bytes(b"vpx")
        discovered = discover_cabinet(scan_root=cabinet_path)
        assert discovered["source_vpx"].path == launch, discovered["source_vpx"]
        assert discovered["source_tables"].path == games
        assert discovered["source_popper_media"].path == media
        assert discovered["source_pupvideos"].path == pup
        ini_text = render_config_ini(
            discovered,
            dest_tables=str(cabinet_path / "109" / "Tables"),
            mode="hardlink",
            copy_media=False,
        )
        ini_text = (
            ini_text.replace("# Example Test Table = true", "Skip Me 100% = true")
            .replace("# My Modded Table = afm_113b", "Sample & Test = afm_113b")
            .replace("# My Modded Table = my_pup_folder", "Sample & Test = custom_pup")
        )
        ini_path = cabinet_path / DEFAULT_CONFIG_NAME
        ini_path.write_text(ini_text, encoding="utf-8")
        loaded_cfg = load_config_ini(ini_path)
        assert loaded_cfg.options["mode"] == "hardlink"
        assert loaded_cfg.options["copy_media"] is False
        assert "skip me 100%" in loaded_cfg.exclude
        assert loaded_cfg.rom_overrides["sample & test"] == "afm_113b"
        assert loaded_cfg.pup_overrides["sample & test"] == "custom_pup"
        parser = build_parser()
        cli_args = parser.parse_args(["--dest-tables", str(cabinet_path / "cli_out")])
        apply_config_to_args(cli_args, loaded_cfg, _explicit_cli_dests(parser, ["--dest-tables", "x"]))
        assert cli_args.dest_tables == str(cabinet_path / "cli_out")
        assert cli_args.hardlink is True
        assert cli_args.no_media is True
        assert cli_args.source_tables == str(games)

        html_out = cabinet_path / "report.html"
        # --media-only syncs Popper media into existing destination table folders even when source Tables is empty.
        mo_dest = cabinet_path / "migrated_109" / "Tables"
        (mo_dest / "Attack").mkdir(parents=True)
        (mo_dest / "Attack" / "Attack.vpx").write_bytes(b"vpx")
        (media / "BackGlass").mkdir(parents=True, exist_ok=True)
        (media / "BackGlass" / "Attack.mp4").write_bytes(b"bg-video")
        (media / "PlayField").mkdir(parents=True, exist_ok=True)
        (media / "PlayField" / "Attack.mp4").write_bytes(b"pf-video")
        (media / "Wheel").mkdir(parents=True, exist_ok=True)
        (media / "Wheel" / "Attack.png").write_bytes(b"wheel-img")
        mo_args = build_parser().parse_args(
            [
                "--media-only",
                "--execute",
                "--no-config",
                "--no-html",
                "--source-tables",
                str(cabinet_path / "nonexistent_source_tables"),
                "--source-popper-media",
                str(media),
                "--dest-tables",
                str(mo_dest),
            ]
        )
        assert run(mo_args) == 0
        assert (mo_dest / "Attack" / "medias" / "(Backglass) Attack.mp4").read_bytes() == b"bg-video"
        assert (mo_dest / "Attack" / "medias" / "(Playfield) Attack.mp4").read_bytes() == b"pf-video"
        assert (mo_dest / "Attack" / "medias" / "(Wheel) Attack.png").read_bytes() == b"wheel-img"

        sample_plan = TablePlan(
            stem="Cheech & Chong <Test>",
            vpx=games / "Sample & Test.vpx",
            dest_dir=cabinet_path / "109" / "Tables" / "Cheech & Chong <Test>",
            rom="che_cho",
            base_rom="che_cho",
            warnings=["altcolor folder che_cho only has encrypted .pac colorization"],
            missing=["directb2s"],
        )
        sample_plan.transfers.append(
            Transfer("CREATE", None, sample_plan.dest_dir / "user" / "VPReg.stg", "vpreg", "split from VPReg.stg (che_cho)")
        )
        sample_plan.size_bytes = 4096
        sample_plan.new_disk_bytes = 1024
        write_html_report(
            [sample_plan],
            html_out,
            dry_run=True,
            size_estimate=SizeEstimate(
                total_bytes=4096, link_bytes=3072, create_bytes=1024, mode_label="hardlink"
            ),
        )
        rendered_html = html_out.read_text(encoding="utf-8")
        assert "Cheech &amp; Chong &lt;Test&gt;" in rendered_html
        assert 'data-tags=\'pending action-needed missing-b2s pac split-vpreg\'' in rendered_html
        assert 'data-size=\'4096\'' in rendered_html
        assert "4.0 KB" in rendered_html and "1.0 KB" in rendered_html
        assert "Post-Migration Checklist" in rendered_html
        assert classify_warning("DmdDevice.ini has per-ROM override (virtualdmd disabled)") == "action"
        assert classify_warning("parked backglass A.BG was restored as A.directb2s") == "info"
        suggested = suggest_dest_tables(discovered, scan_root=cabinet_path)
        assert Path(suggested) == cabinet_path.resolve().parent / "VisualPinball109" / "Tables", suggested
        if sys.platform != "win32":
            assert hardlink_execution_issue(games, mo_dest) is not None
        archived_prev = archive_existing_report(html_out)
        assert archived_prev is not None and archived_prev.is_file() and not html_out.exists()
        (rom_dir.parent / "DmdDevice.ini").write_text("[virtualdmd]\nleft = 1920\ntop = 1080\nwidth = 1280\nheight = 320\n", encoding="utf-8")
        assert load_dmddevice_global_geometry(rom_dir.parent) == "X=1920, Y=1080, Size=1280x320"
        (games / "ScreenRes.txt").write_text("3840\n2160\n1920\n1080\n2\n0\n0\n", encoding="utf-8")
        assert load_screenres_summary(games) == "Playfield 3840x2160, Backglass 1920x1080 at X=0, Y=0"

        # DirectOutput (DOF) pre-flight check tests
        assert "-PrefPath" in rendered_html and "%APPDATA%\\VPinballX\\10.9\\VPinballX.ini" in rendered_html
        dof_root = cabinet_path / "DirectOutput"
        dof_cfg = dof_root / "Config"
        dof_cfg.mkdir(parents=True)
        (dof_cfg / "Cabinet.xml").write_text("<Cabinet />", encoding="utf-8")
        (dof_cfg / "directoutputconfig30.ini").write_text("[Config DOF]\n", encoding="utf-8")
        (dof_cfg / "GlobalConfig_b2SServer.xml").write_text(
            "<GlobalConfig><IniFilesPath />"
            "<CabinetConfigFilePattern>C:\\DirectOutput\\Config\\Cabinet.xml</CabinetConfigFilePattern>"
            "</GlobalConfig>",
            encoding="utf-8",
        )
        (dof_root / "DOFLinx.ini").write_text(
            "DIRECTOUTPUTCONFIG=c:\\DirectOutput\\config\\directoutputconfig30.ini\n"
            "DIRECTOUTPUTGLOBAL=C:\\DirectOutput\\config\\GlobalConfig_b2SServer.xml\n",
            encoding="utf-8",
        )
        dof_res = inspect_dof_config(games.parent, scan_root=cabinet_path)
        assert dof_res is not None
        assert not dof_res.has_directoutputconfig
        assert len(dof_res.issues) == 2, dof_res.issues
        assert any("named 'Config' instead of 'directoutputconfig'" in i for i in dof_res.issues)
        assert any("empty/unset <IniFilesPath />" in i for i in dof_res.issues)
        assert dof_res.junction_cmd and "mklink /J" in dof_res.junction_cmd
        assert any("GlobalConfig_b2SServer.xml" in f for f in dof_res.files_to_update)
        assert any("DOFLinx.ini" in f and "DIRECTOUTPUTCONFIG" in f for f in dof_res.files_to_update)
        dof_html = format_dof_checklist_html(dof_res)
        assert "DOF action needed" in dof_html and "mklink /J" in dof_html and "DOFLinx.ini" in dof_html
        dof_cli = format_dof_checklist_cli(dof_res)
        assert "[DOF ACTION NEEDED]" in dof_cli and "DOFLinx.ini" in dof_cli

        # Rename Config -> directoutputconfig without updating CabinetConfigFilePattern
        dof_direct = dof_root / "directoutputconfig"
        dof_cfg.rename(dof_direct)
        (dof_direct / "GlobalConfig_b2SServer.xml").write_text(
            "<GlobalConfig>"
            "<IniFilesPath>C:\\DirectOutput\\directoutputconfig</IniFilesPath>"
            "<CabinetConfigFilePattern>C:\\DirectOutput\\Config\\Cabinet.xml</CabinetConfigFilePattern>"
            "</GlobalConfig>",
            encoding="utf-8",
        )
        dof_broken = inspect_dof_config(games.parent, scan_root=cabinet_path)
        assert dof_broken is not None and dof_broken.has_directoutputconfig
        assert len(dof_broken.issues) == 1 and "CabinetConfigFilePattern" in dof_broken.issues[0]

        # Fully valid directoutputconfig setup -> zero issues
        (dof_direct / "GlobalConfig_b2SServer.xml").write_text(
            "<GlobalConfig>"
            "<IniFilesPath>C:\\DirectOutput\\directoutputconfig</IniFilesPath>"
            "<CabinetConfigFilePattern>C:\\DirectOutput\\directoutputconfig\\Cabinet.xml</CabinetConfigFilePattern>"
            "</GlobalConfig>",
            encoding="utf-8",
        )
        dof_clean = inspect_dof_config(games.parent, scan_root=cabinet_path)
        assert dof_clean is not None and dof_clean.has_directoutputconfig and not dof_clean.issues
        assert "looks ready" in format_dof_checklist_html(dof_clean)

        # DmdDevice.ini -> VPX 10.9 [ScoreView] migration tests
        assert parse_dmd_origin("6400, 0") == (6400, 0)
        assert parse_dmd_origin("3840x1080") == (3840, 1080)
        sv_dmd_ini = rom_dir.parent / "DmdDevice.ini"
        sv_dmd_ini.write_text(
            "[virtualdmd]\n"
            "enabled = true\n"
            "left = 6472\n"
            "top = 588\n"
            "width = 1776\n"
            "height = 444\n\n"
            "[taxi_l4]\n"
            "virtualdmd enabled = false\n\n"
            "[Hook_500]\n"
            "virtualdmd width = 1776\n"
            "virtualdmd height = 222\n\n"
            "[bbb109]\n"
            "virtualdmd left = 6491\n"
            "virtualdmd top = 613\n"
            "virtualdmd width = 1735\n"
            "virtualdmd height = 433.75\n\n"
            "[diner_l4]\n"
            "virtualdmd enabled = true\n"
            "virtualdmd left = 4745\n"
            "virtualdmd top = 1240\n"
            "virtualdmd width = 764\n"
            "virtualdmd height = 191\n\n"
            "[same_global]\n"
            "virtualdmd left = 6472\n"
            "virtualdmd top = 588\n"
            "virtualdmd width = 1776\n"
            "virtualdmd height = 444\n",
            encoding="utf-8",
        )
        g_ov, ovs = load_dmddevice_overrides(rom_dir.parent)
        assert g_ov is not None and g_ov.left == 6472 and g_ov.height == 444
        assert ovs["bbb109"].height == 434
        # Disabled -> ScoreViewOutput = 0 (works with zero monitor info)
        sv_off = build_scoreview_override(ovs["taxi_l4"], global_override=g_ov)
        assert sv_off.status == "migrated" and sv_off.settings == {"ScoreViewOutput": "0"}
        # Size-only -> inherits global position, works without origin
        sv_hook = build_scoreview_override(ovs["hook_500"], global_override=g_ov)
        assert sv_hook.status == "migrated" and sv_hook.settings["ScoreViewHeight"] == "222"
        assert "ScoreViewWndX" not in sv_hook.settings
        # Matches global -> skip redundant .ini
        sv_same = build_scoreview_override(ovs["same_global"], global_override=g_ov)
        assert sv_same.status == "matches_global"
        # Position with Windows monitor rects (playfield + backglass + DMD)
        fake_mons = [
            DisplayMonitor("DISPLAY1", 0, 0, 3840, 2160, True),
            DisplayMonitor("DISPLAY2", 3840, 0, 2560, 1440, False),
            DisplayMonitor("DISPLAY3", 6400, 0, 1920, 1080, False),
        ]
        sv_bbb = build_scoreview_override(ovs["bbb109"], global_override=g_ov, monitors=fake_mons)
        assert sv_bbb.status == "migrated"
        assert sv_bbb.settings["ScoreViewWndX"] == "91" and sv_bbb.settings["ScoreViewWndY"] == "613"
        assert sv_bbb.settings["ScoreViewWidth"] == "1735" and sv_bbb.settings["ScoreViewHeight"] == "434"
        # Different monitor without VPinballX.ini display ID -> migrated_diff_display
        sv_diner = build_scoreview_override(ovs["diner_l4"], global_override=g_ov, monitors=fake_mons)
        assert sv_diner.status == "migrated_diff_display"
        assert sv_diner.settings["ScoreViewWndX"] == "905" and sv_diner.settings["ScoreViewWndY"] == "1240"
        # Different monitor WITH VPinballX.ini display ID -> sets ScoreViewDisplay cleanly
        sv_diner2 = build_scoreview_override(
            ovs["diner_l4"],
            global_override=g_ov,
            monitors=fake_mons,
            display_ids_by_origin={(3840, 0): "Backglass Mon [3840, 0]"},
        )
        assert sv_diner2.status == "migrated"
        assert sv_diner2.settings["ScoreViewDisplay"] == "Backglass Mon [3840, 0]"
        # Offline --dmd-origin works for DMD monitor and refuses negative coords for other monitor
        sv_bbb_off = build_scoreview_override(ovs["bbb109"], global_override=g_ov, dmd_origin=(6400, 0))
        assert sv_bbb_off.status == "migrated" and sv_bbb_off.settings["ScoreViewWndX"] == "91"
        sv_diner_off = build_scoreview_override(ovs["diner_l4"], global_override=g_ov, dmd_origin=(6400, 0))
        assert sv_diner_off.status == "diff_display_unknown"
        # INI merge preserves existing sections, comments, and casing
        merged = merge_ini_section(
            "; keep comment\n[Player]\nDayNight = 50\n[ScoreView]\nScoreViewAlpha = 255\nScoreViewOutput = 1\n",
            "ScoreView",
            {"ScoreViewOutput": "0", "ScoreViewFullScreen": "0"},
        )
        assert "; keep comment" in merged and "DayNight = 50" in merged and "ScoreViewAlpha = 255" in merged
        assert "ScoreViewOutput = 0" in merged and "ScoreViewFullScreen = 0" in merged
        assert merged.count("ScoreViewOutput") == 1
        # End-to-end plan + execute merging legacy table .ini + creating new .ini
        legacy_ini = games / "Attack.ini"
        legacy_ini.write_text("[TableOption]\nLUT = 3\n", encoding="utf-8")
        sv_dest = cabinet_path / "sv_out" / "Tables"
        sv_cab = make_cabinet(
            tables=games,
            dest=sv_dest,
            dmddevice_settings={k: v.summary for k, v in ovs.items()},
            dmddevice_overrides=ovs,
            dmddevice_global_override=g_ov,
            migrate_dmd_positions=True,
            dmd_origin=(6400, 0),
        )
        taxi_vpx = games / "Taxi.vpx"
        taxi_vpx.write_bytes(b"fake")
        sv_cab.rom_overrides["attack"] = "bbb109"
        sv_cab.rom_overrides["taxi"] = "taxi_l4"
        attack_vpx = games / "Attack.vpx"
        attack_vpx.write_bytes(b"fake")
        p_atk = analyze_table(attack_vpx, sv_cab, {})
        p_taxi = analyze_table(taxi_vpx, sv_cab, {})
        atk_ini_tr = next(tr for tr in p_atk.transfers if tr.kind == "ini")
        taxi_ini_tr = next(tr for tr in p_taxi.transfers if tr.kind == "ini")
        assert atk_ini_tr.action == "CREATE" and atk_ini_tr.payload is not None
        assert execute_transfer(atk_ini_tr, dry_run=False) == "created"
        assert execute_transfer(taxi_ini_tr, dry_run=False) == "created"
        atk_written = (sv_dest / "Attack" / "Attack.ini").read_text(encoding="utf-8")
        assert "LUT = 3" in atk_written and "ScoreViewWndX = 91" in atk_written and "ScoreViewHeight = 434" in atk_written
        assert "[ScoreView]" not in legacy_ini.read_text(encoding="utf-8")  # legacy untouched!
        taxi_written = (sv_dest / "Taxi" / "Taxi.ini").read_text(encoding="utf-8")
        assert "ScoreViewOutput = 0" in taxi_written
        assert classify_warning("migrated DmdDevice.ini [bbb109] override to Attack.ini [ScoreView] (X=91)") == "info"
        assert classify_warning("DmdDevice.ini override needs display check: wrote Diner.ini") == "action"

        # --force-dmd-ini updates existing 10.9 .ini in-place without clobbering 10.9 table settings
        (sv_dest / "Attack" / "Attack.vpx").write_bytes(b"fake")
        (sv_dest / "Attack" / "Attack.ini").write_text("[TableOption]\nDayNight = 42\n", encoding="utf-8")
        sv_cab_force = make_cabinet(
            tables=games,
            dest=sv_dest,
            dmddevice_settings={k: v.summary for k, v in ovs.items()},
            dmddevice_overrides=ovs,
            dmddevice_global_override=g_ov,
            migrate_dmd_positions=True,
            force_dmd_ini=True,
            dmd_origin=(6400, 0),
        )
        sv_cab_force.rom_overrides["attack"] = "bbb109"
        p_atk_force = analyze_table(attack_vpx, sv_cab_force, {})
        upd_tr = next(tr for tr in p_atk_force.transfers if tr.kind == "ini")
        assert upd_tr.action == "UPDATE"
        # Populate other dest files so only the UPDATE transfer is pending
        for tr in p_atk_force.transfers:
            if tr.kind != "ini":
                tr.dest.parent.mkdir(parents=True, exist_ok=True)
                tr.dest.write_bytes(b"x")
        mig_before, part_before = detect_existing_migrations([p_atk_force])
        assert "Attack" not in mig_before and part_before.get("Attack") == 1
        assert execute_transfer(upd_tr, dry_run=False) == "updated"
        updated_text = (sv_dest / "Attack" / "Attack.ini").read_text(encoding="utf-8")
        assert "DayNight = 42" in updated_text and "ScoreViewWndX = 91" in updated_text
        # Subsequent scan sees matching [ScoreView] and marks table cleanly migrated
        p_atk_after = analyze_table(attack_vpx, sv_cab_force, {})
        after_tr = next(tr for tr in p_atk_after.transfers if tr.kind == "ini")
        assert after_tr.action == "CREATE"
        mig_after, part_after = detect_existing_migrations([p_atk_after])
        assert "Attack" in mig_after and "Attack" not in part_after

        # PinUpPlayer.ini monitor extraction + Windows cross-check tests
        pup_ini = cabinet_path / "PinUPSystem" / "PinUpPlayer.ini"
        pup_ini.parent.mkdir(parents=True, exist_ok=True)
        pup_ini.write_text(
            "[INFO]\nScreenXPos=6636\nScreenYPos=50\nScreenWidth=1460\nScreenHeight=365\n"
            "[INFO1]\nScreenXPos=6468\nScreenYPos=588\nScreenWidth=1776\nScreenHeight=445\n"
            "[INFO2]\nScreenXPos=3840\nScreenYPos=0\nScreenWidth=2560\nScreenHeight=1440\n"
            "[INFO3]\nScreenXPos=0\nScreenYPos=0\nScreenWidth=3840\nScreenHeight=2160\n"
            "[INFO5]\nScreenXPos=6400\nScreenYPos=0\nScreenWidth=1920\nScreenHeight=1080\n",
            encoding="utf-8",
        )
        pmons, pdmd = load_pinup_monitors(ini_path=pup_ini)
        assert len(pmons) == 3 and pdmd == (6468, 588, 1776, 445)
        assert [m.role for m in pmons] == ["Playfield", "Backglass", "FullDMD"]
        # Cross-checking live Windows monitors attaches roles and identifies FullDMD as default DMD
        merged_mons, def_dmd = resolve_cabinet_monitors(fake_mons, pmons, pdmd, None)
        assert [m.role for m in merged_mons] == ["Playfield", "Backglass", "FullDMD"]
        assert def_dmd is not None and def_dmd.role == "FullDMD" and (def_dmd.left, def_dmd.top) == (6400, 0)
        sv_diner_labeled = build_scoreview_override(
            ovs["diner_l4"], global_override=None, monitors=merged_mons, default_dmd_monitor=def_dmd
        )
        assert sv_diner_labeled.status == "migrated_diff_display"
        assert "Backglass monitor" in sv_diner_labeled.note and "FullDMD display" in sv_diner_labeled.note

        # 3-screen B2S DMD detection: Type A (with B2S scores) vs Type B (frame-only expecting PinMAME DMD)
        b2s_3scr = games / "Taxi3.directb2s"
        b2s_3scr.write_text(
            '<DirectB2SData><Scores><Score Parent="DMD" ID="1" /></Scores>'
            '<Images><DMDImage Value="AAAA" /></Images></DirectB2SData>',
            encoding="utf-8",
        )
        b2s_type_b = games / "FishFrame.directb2s"
        b2s_type_b.write_text(
            '<DirectB2SData><Images><DMDImage Value="CCCC" /></Images></DirectB2SData>',
            encoding="utf-8",
        )
        b2s_2scr = games / "Drac2.directb2s"
        b2s_2scr.write_text(
            '<DirectB2SData><Images><BackglassImage Value="BBBB" /></Images></DirectB2SData>',
            encoding="utf-8",
        )
        assert directb2s_dmd_info(b2s_3scr) == (True, True)
        assert directb2s_dmd_info(b2s_type_b) == (True, False)
        assert directb2s_dmd_info(b2s_2scr) == (False, False)
        sv_taxi_3scr = build_scoreview_override(ovs["taxi_l4"], global_override=g_ov, b2s_has_dmd=True)
        assert sv_taxi_3scr.status == "migrated" and sv_taxi_3scr.settings == {"Priority.B2S": "40"}
        taxi3_vpx = games / "Taxi3.vpx"
        taxi3_vpx.write_bytes(b"fake")
        fish_vpx = games / "FishFrame.vpx"
        fish_vpx.write_bytes(b"fake")
        sv_cab_force.cache = DirCache()
        sv_cab_force.rom_overrides["taxi3"] = "taxi_l4"
        p_taxi3 = analyze_table(taxi3_vpx, sv_cab_force, {})
        t3_ini = next(tr for tr in p_taxi3.transfers if tr.kind == "ini")
        assert t3_ini.payload is not None and b"Priority.B2S = 40" in t3_ini.payload
        assert b"ScoreViewOutput = 0" not in t3_ini.payload
        # Type B frame-only 3-screen B2S (no B2S scores, virtualdmd not disabled) stays on Nixie!
        p_fish = analyze_table(fish_vpx, sv_cab_force, {})
        assert not any(tr.kind == "ini" and tr.payload and b"Priority.B2S" in tr.payload for tr in p_fish.transfers)

        # KeepDisplays mapping tests (Popper screen 5 = Menu, GKeepDisplays=NONE skips .nix)
        assert keep_displays_media_folders("", "5") == ["menu"]
        assert keep_displays_media_folders("NONE", "5") == []
        assert keep_displays_media_folders("2,5", "") == ["menu"]
        assert keep_displays_media_folders("", "") is None

        # Static PNG Nixie .nix FullDMD layout tests (no _Popper.ini dual-mode clutter)
        cut = resolve_default_dmd_cutout(def_dmd, g_ov, pdmd)
        assert cut == (1920, 1080, 72, 588, 1776, 444), cut
        nix_sample = render_nix_layout(1920, 1080, "./medias/(DMD) Attack.png", (91, 613, 1735, 434), table_stem="Attack")
        assert "\tWidth: 1920\n\tHeight: 1080" in nix_sample
        assert "\t\t\tImage: ./medias/(DMD) Attack.png" in nix_sample
        assert "\t\t\tRect: [91, 613, 1735, 434]" in nix_sample
        assert "\t\t\tSize: [128, 32]" in nix_sample and "\t\t\tSize: [128, 16]" in nix_sample
        assert "\tWidth: 128\n\tHeight: 32" not in nix_sample
        nix_media_dir = cabinet_path / "PinUPSystem" / "POPMedia" / "Visual Pinball X" / "Menu"
        nix_media_dir.mkdir(parents=True, exist_ok=True)
        atk_dmd_png = nix_media_dir / "Attack.png"
        atk_dmd_png.write_bytes(b"\x89PNG\r\n\x1a\n")
        vid_vpx = games / "VideoTable.vpx"
        vid_vpx.write_bytes(b"fake")
        vid_mp4 = nix_media_dir / "VideoTable.mp4"
        vid_mp4.write_bytes(b"mp4bytes")
        dmd_only_vpx = games / "DmdOnlyTable.vpx"
        dmd_only_vpx.write_bytes(b"fake")
        dmd_attract_dir = cabinet_path / "PinUPSystem" / "POPMedia" / "Visual Pinball X" / "DMD"
        dmd_attract_dir.mkdir(parents=True, exist_ok=True)
        dmd_only_mp4 = dmd_attract_dir / "DmdOnlyTable.mp4"
        dmd_only_mp4.write_bytes(b"highscore_dmd_video")
        nix_dest = cabinet_path / "nix_out" / "Tables"
        nix_cab = make_cabinet(
            tables=games,
            dest=nix_dest,
            dmddevice_settings={k: v.summary for k, v in ovs.items()},
            dmddevice_overrides=ovs,
            dmddevice_global_override=g_ov,
            migrate_dmd_positions=True,
            generate_nix=True,
            ffmpeg_path="/usr/bin/ffmpeg",
            default_dmd_cutout=cut,
            display_monitors=merged_mons,
            default_dmd_monitor=def_dmd,
            dmd_origin=(6400, 0),
            media={
                "menu": {"attack": [atk_dmd_png], "videotable": [vid_mp4]},
                "dmd": {"dmdonlytable": [dmd_only_mp4]},
            },
            media_labels={"menu": "Menu", "dmd": "DMD"},
            copy_media=False,
        )
        nix_cab.rom_overrides["attack"] = "bbb109"
        nix_cab.rom_overrides["taxi3"] = "taxi_l4"
        p_nix_atk = analyze_table(attack_vpx, nix_cab, {})
        p_nix_vid = analyze_table(vid_vpx, nix_cab, {})
        p_nix_taxi = analyze_table(taxi3_vpx, nix_cab, {})
        p_nix_dmd_only = analyze_table(dmd_only_vpx, nix_cab, {})
        assert not any(tr.kind in {"nix", "nix_bg", "pup_fulldmd"} for tr in p_nix_dmd_only.transfers), (
            "POPMedia\\DMD high-score clip must never trigger FullDMD / Nixie background"
        )
        # Attack gets Attack.nix with the DmdDevice.ini cutout and NO Attack_Popper.ini
        atk_nix_tr = next(tr for tr in p_nix_atk.transfers if tr.kind == "nix")
        assert atk_nix_tr.dest.name == "Attack.nix" and atk_nix_tr.payload is not None
        assert b"Rect: [91, 613, 1735, 434]" in atk_nix_tr.payload
        assert b"Image: ./medias/(Nixie) Attack.png" in atk_nix_tr.payload
        assert not any(tr.dest.name == "Attack_Popper.ini" for tr in p_nix_atk.transfers)
        # VideoTable gets EXTRACT transfer + VideoTable.nix; apply_share_policy preserves EXTRACT
        vid_ext_tr = next(tr for tr in p_nix_vid.transfers if tr.action == "EXTRACT")
        assert vid_ext_tr.dest.name == "(Nixie) VideoTable.png"
        apply_share_policy([p_nix_atk, p_nix_vid], move=True, hardlink=False)
        assert vid_ext_tr.action == "EXTRACT"
        # 3-screen B2S Taxi3 skips .nix and sets Priority.B2S=40
        assert not any(tr.kind == "nix" for tr in p_nix_taxi.transfers)
        # Execute Attack.nix
        assert execute_transfer(atk_nix_tr, dry_run=False) == "created"
        assert (nix_dest / "Attack" / "Attack.nix").is_file()
        assert not (nix_dest / "Attack" / "Attack_Popper.ini").exists()
        # Size estimates exclude already-existing destination files from new_disk_bytes
        est_after_nix = compute_size_estimates([p_nix_atk])
        assert atk_nix_tr.already_exists
        assert p_nix_atk.new_disk_bytes < p_nix_atk.size_bytes
        assert est_after_nix.estimated_new_same_drive == p_nix_atk.new_disk_bytes
        # Verify Popper KeepDisplays=5 reads Menu (ignoring browsing DMD videos) and GKeepDisplays=NONE skips .nix
        nix_menu_dir = cabinet_path / "PinUPSystem" / "POPMedia" / "Visual Pinball X" / "Menu"
        nix_menu_dir.mkdir(parents=True, exist_ok=True)
        menu_vid = nix_menu_dir / "VideoTable.mp4"
        menu_vid.write_bytes(b"menump4")
        nix_cab.keep_displays = "5"
        nix_cab.nix_media = {"menu": {"videotable": [menu_vid]}, "dmd": {"videotable": [vid_mp4]}}
        p_menu_vid = analyze_table(vid_vpx, nix_cab, {})
        menu_ext = next(tr for tr in p_menu_vid.transfers if tr.action == "EXTRACT")
        assert menu_ext.source == menu_vid
        p_keep_none = analyze_table(vid_vpx, nix_cab, {"videotable.vpx": PopperRecord(keep_displays="NONE")})
        assert not any(tr.kind == "nix" for tr in p_keep_none.transfers)
        # Bundled tools/ffmpeg(.exe) discovery
        fake_bundle = cabinet_path / "portable_bundle"
        (fake_bundle / "tools").mkdir(parents=True, exist_ok=True)
        fake_ff = fake_bundle / "tools" / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
        fake_ff.write_bytes(b"bin")
        assert find_ffmpeg(script_dir=fake_bundle) == str(fake_ff)

        # B2STableSettings.xml parsing: boilerplate defaults ignored, real overrides mapped to [Plugin.B2S]
        b2s_xml = """<B2STableSettings>
          <ArePluginsOn>1</ArePluginsOn>
          <acd_168hc>
            <HideGrill>2</HideGrill>
            <UsedLEDType>0</UsedLEDType>
            <DualMode>0</DualMode>
            <Animations />
          </acd_168hc>
          <taxi_l4>
            <HideGrill>0</HideGrill>
            <DualMode>2</DualMode>
            <UsedLEDType>2</UsedLEDType>
            <Animations>
              <AllAnimations SlowDown="3" />
              <Animation Name="Spinner" SlowDown="2" />
            </Animations>
          </taxi_l4>
        </B2STableSettings>"""
        parsed_b2s = parse_b2s_table_settings_xml(b2s_xml)
        assert "acd_168hc" not in parsed_b2s, parsed_b2s
        assert parsed_b2s["taxi_l4"] == {
            "ShowGrill": "1",
            "DualMode": "2",
            "UsedLEDType": "2",
            "AllAnimationSlowDown": "3",
            "AnimationSlowDowns": "Spinner=2",
        }, parsed_b2s

        # Multi-section .ini merge: [ScoreView] + [Plugin.B2S] + [Plugin.PinMAME] Cheat=1
        multi_cab = make_cabinet(
            dest=cabinet_path / "multi_out",
            b2s_settings=parsed_b2s,
            vpm_rom_registry={"taxi_l4": VpmRegistryOverride(rom="taxi_l4", cheat=True, pinsound_mode=2)},
            migrate_dmd_positions=True,
        )
        multi_cab.rom_overrides["taxi3"] = "taxi_l4"
        p_multi = analyze_table(taxi3_vpx, multi_cab, {})
        m_ini = next(tr for tr in p_multi.transfers if tr.dest.name == "Taxi3.ini")
        assert m_ini.payload is not None
        m_txt = m_ini.payload.decode("utf-8")
        assert "Priority.B2S = 40" in m_txt and "[Plugin.B2S]" in m_txt and "ShowGrill = 1" in m_txt
        assert "[Plugin.PinMAME]" in m_txt and "Cheat = 1" in m_txt
        m_actions, m_infos = split_warnings(p_multi.warnings)
        assert any("PinSound" in w for w in m_actions), m_actions
        assert not any("cheat=1" in w for w in m_actions), m_actions
        assert any("B2STableSettings.xml" in w for w in m_infos), m_infos
        assert any("cheat=1" in w for w in m_infos), m_infos

        # VPX 10.9 global VPinballX.ini Health Check & Fixer (with timestamped backup)
        fake_vpx_ini = cabinet_path / "VPinballX_109_test.ini"
        fake_vpx_ini.write_text(
            "[Player]\nSyncMode = 3\n\n[ScoreView]\nScoreViewOutput = 1\nScoreViewFullScreen = 1\n"
            "ScoreViewDisplay = K3A8F HDMI [6400, 0]\nPriority.B2S = 30\nPriority.Nixie = 20\n",
            encoding="utf-8",
        )
        fake_dof = DofCheckResult(
            dof_root=cabinet_path / "DirectOutput",
            display_root=r"C:\DirectOutput",
            config_dir=cabinet_path / "DirectOutput" / "directoutputconfig",
            has_directoutputconfig=True,
            global_config_path=None,
            ini_files_path="",
            cabinet_config_pattern=None,
            ini_file_count=2,
        )
        ini_chk = inspect_vpx109_ini(
            fake_vpx_ini,
            dest_tables=Path(r"C:\VisualPinball109\Tables"),
            dof_check=fake_dof,
        )
        assert ini_chk.exists and ini_chk.pending_tier1_count == 7, ini_chk.fixes
        tier1_fixes = [fx for fx in ini_chk.fixes if fx.tier == 1 and fx.needs_fix]
        bak_path, n_upd = apply_vpx109_ini_fixes(fake_vpx_ini, tier1_fixes)
        assert bak_path.is_file() and ".bak-" in bak_path.name and n_upd >= 9
        updated_txt = read_text(fake_vpx_ini)
        assert "SyncMode = 3" in updated_txt
        assert "Priority.Nixie = 30" in updated_txt and "Priority.B2S = 20" in updated_txt
        assert "Priority.PUP = 10" in updated_txt and "Priority.VPX.Frontend = 0" in updated_txt
        assert "[Backglass]" in updated_txt and "Priority.PUP = 30" in updated_txt
        assert "[Topper]" in updated_txt and "Priority.PUP = 20" in updated_txt
        assert "ScoreViewFullScreen = 0" in updated_txt
        assert "[Plugin.AlphaDMD]" in updated_txt and "Enable = 1" in updated_txt
        assert "DOFPath = C:\\DirectOutput" in updated_txt
        assert "TableFolders = C:\\VisualPinball109\\Tables" in updated_txt
        ini_chk_after = inspect_vpx109_ini(
            fake_vpx_ini,
            dest_tables=Path(r"C:\VisualPinball109\Tables"),
            dof_check=fake_dof,
        )
        assert ini_chk_after.pending_tier1_count == 0, ini_chk_after.fixes
        # Off-cabinet / missing VPinballX.ini warning formatting
        backup_ini_chk = inspect_vpx109_ini(None, off_cabinet=True)
        assert not backup_ini_chk.exists and backup_ini_chk.off_cabinet
        backup_html = format_vpx109_ini_checklist_html(backup_ini_chk)
        backup_cli = format_vpx109_ini_checklist_cli(backup_ini_chk)
        assert backup_html and "Not verified" in backup_html and "backup" in backup_html.lower()
        assert backup_cli and "NOT VERIFIED" in backup_cli
        fresh_cab_chk = inspect_vpx109_ini(None, off_cabinet=False)
        fresh_html = format_vpx109_ini_checklist_html(fresh_cab_chk)
        assert fresh_html and "launch VPX 10.9 once" in fresh_html

        # Serum legacy .cRZ/.cROM vs .cROMc warning test
        ac_root = cabinet_path / "altcolor_test"
        (ac_root / "diner_l4").mkdir(parents=True)
        (ac_root / "diner_l4" / "diner_l4.cRZ").write_bytes(b"PKlegacy")
        (ac_root / "afm_113b").mkdir(parents=True)
        (ac_root / "afm_113b" / "afm_113b.cROMc").write_bytes(b"SERUMV2")
        ac_cab = Cabinet(
            vpx_root=cabinet_path,
            vpinmame=cabinet_path,
            tables=cabinet_path,
            music=cabinet_path,
            pov_dir=cabinet_path,
            scripts_dir=cabinet_path,
            user_dir=cabinet_path,
            media_root=cabinet_path,
            pup_root=cabinet_path,
            dest=cabinet_path / "ac_dest",
            vpxtool=None,
            cache=DirCache(),
            aliases={},
            zips={},
            nvram={},
            cfg={},
            altsound={},
            altcolor={"diner_l4": ac_root / "diner_l4", "afm_113b": ac_root / "afm_113b"},
            pupvideos={},
            povs={},
            scripts={},
            user_files={},
            dmd_dirs={},
            media={},
            media_labels={},
            music_by_name={},
            empty_vpreg=False,
            parked_b2s=("off", ()),
            split_parents=False,
        )
        p_crz = TablePlan(stem="Diner", vpx=cabinet_path / "Diner.vpx", dest_dir=cabinet_path / "ac_dest" / "Diner", rom="diner_l4")
        _plan_color_and_sound(p_crz, ac_cab)
        crz_actions, _ = split_warnings(p_crz.warnings)
        assert any("requires a .cROMc" in w for w in crz_actions), p_crz.warnings
        p_cromc = TablePlan(stem="AFM", vpx=cabinet_path / "AFM.vpx", dest_dir=cabinet_path / "ac_dest" / "AFM", rom="afm_113b")
        _plan_color_and_sound(p_cromc, ac_cab)
        assert not any("requires a .cROMc" in w for w in p_cromc.warnings), p_cromc.warnings

        # merge_ini_section INI_DELETE_KEY & Diner-style 3-screen B2S off-DMD-screen auto-fix
        stale_diner_ini = cabinet_path / "stale_diner.ini"
        stale_diner_ini.write_text(
            "[TableOverride]\nLUT = 1\n\n[ScoreView]\nScoreViewOutput = 1\nScoreViewFullScreen = 0\n"
            "ScoreViewWndX = 905\nScoreViewWndY = 1240\nScoreViewWidth = 764\nScoreViewHeight = 191\n"
            "ScoreViewDisplay = LEN C32q-20 [3840, 0]\n",
            encoding="utf-8",
        )
        clean_sv = {
            "Priority.B2S": "40",
            "ScoreViewDisplay": INI_DELETE_KEY,
            "ScoreViewWndX": INI_DELETE_KEY,
            "ScoreViewWndY": INI_DELETE_KEY,
            "ScoreViewWidth": INI_DELETE_KEY,
            "ScoreViewHeight": INI_DELETE_KEY,
            "ScoreViewFullScreen": INI_DELETE_KEY,
            "ScoreViewOutput": INI_DELETE_KEY,
        }
        assert not ini_section_matches(stale_diner_ini, "ScoreView", clean_sv)
        fixed_diner_txt = merge_ini_section(read_text(stale_diner_ini), "ScoreView", clean_sv)
        assert "LUT = 1" in fixed_diner_txt
        assert "Priority.B2S = 40" in fixed_diner_txt
        assert "ScoreViewDisplay" not in fixed_diner_txt
        assert "ScoreViewWndX" not in fixed_diner_txt
        stale_diner_ini.write_text(fixed_diner_txt, encoding="utf-8")
        assert ini_section_matches(stale_diner_ini, "ScoreView", clean_sv)
        fresh_diner_txt = merge_ini_section(None, "ScoreView", clean_sv)
        assert "Priority.B2S = 40" in fresh_diner_txt and "ScoreViewDisplay" not in fresh_diner_txt

        # PUP screens.pup inspection: cycle warning, Backglass-only overlay, and active FullDMD auto-fix
        pup_sv_root = cabinet_path / "pup_screens_test"
        # 1. Cycle (eatpm_l4_pup style)
        cyc_dir = pup_sv_root / "eatpm_l4_pup"
        cyc_dir.mkdir(parents=True)
        (cyc_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            '5,Overlay,,,0,ForceBack,,"2,0,0,100,100"\n'
            '7,FullDMD,FullDMD,bg.mp4,0,ForceBack,,"5,0,0,100,100"\n'
            '2,Topper,,,0,ForceOn,,"5,12,50,75,35"\n',
            encoding="utf-8",
        )
        cyc_info = inspect_pup_screens(cyc_dir)
        assert cyc_info.custompos_issue and "cycle" in cyc_info.custompos_issue.lower()
        assert not cyc_info.has_active_scoreview
        assert classify_warning(cyc_info.custompos_issue) == "action"

        # 2. Backglass-only overlay (bttf_a27 style: Screen 5 on 2, NO children on 5)
        bg_only_dir = pup_sv_root / "bttf_a27"
        bg_only_dir.mkdir(parents=True)
        (bg_only_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            '2,Backglass,,,0,show,,"2,6,9,89,75"\n'
            '5,Overlay,,,0,ForcePop,,"2,0,0,100,100"\n',
            encoding="utf-8",
        )
        bg_info = inspect_pup_screens(bg_only_dir)
        assert not bg_info.custompos_issue and not bg_info.has_active_scoreview

        # 3. Standard FullDMD PUP pack (IM_LOTB / gotg style) -> Priority.PUP=40 + displays.pup
        fdmd_dir = pup_sv_root / "im_lotb"
        fdmd_dir.mkdir(parents=True)
        (fdmd_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            "2,Backglass,,,0,ForceBack,,\n"
            "5,FullDMD,,,0,ForceBack,,\n",
            encoding="utf-8",
        )
        fdmd_info = inspect_pup_screens(fdmd_dir)
        assert fdmd_info.has_active_scoreview and fdmd_info.scoreview_screen_num == 5
        assert not fdmd_info.custompos_issue and not fdmd_info.has_displays_pup
        disp_json = json.loads(render_pup_displays_json((72, 588, 1776, 444)))
        assert disp_json["Displays"] == [{"Target": "ScoreView", "X": 72, "Y": 588, "W": 1776, "H": 444}]

        pup_dest_dir = cabinet_path / "pup_sv_dest" / "Iron Maiden"
        pup_sv_cab = Cabinet(
            vpx_root=cabinet_path,
            vpinmame=cabinet_path,
            tables=cabinet_path,
            music=cabinet_path,
            pov_dir=cabinet_path,
            scripts_dir=cabinet_path,
            user_dir=cabinet_path,
            media_root=cabinet_path,
            pup_root=pup_sv_root,
            dest=cabinet_path / "pup_sv_dest",
            vpxtool=None,
            cache=DirCache(),
            aliases={},
            zips={},
            nvram={},
            cfg={},
            altsound={},
            altcolor={},
            pupvideos={"im_lotb": fdmd_dir},
            povs={},
            scripts={},
            user_files={},
            dmd_dirs={},
            media={},
            media_labels={},
            music_by_name={},
            empty_vpreg=False,
            parked_b2s=("off", ()),
            split_parents=False,
            default_dmd_cutout=(1920, 1080, 72, 588, 1776, 444),
        )
        im_plan = TablePlan(
            stem="Iron Maiden",
            vpx=cabinet_path / "Iron Maiden.vpx",
            dest_dir=pup_dest_dir,
            rom="im_lotb",
            pup_pack="im_lotb",
            pup_explicit=True,
        )
        _table_file_transfers(im_plan, pup_sv_cab, ScriptInfo(pup_packs=["im_lotb"]), [], "", None)
        im_ini_tr = next((tr for tr in im_plan.transfers if tr.kind == "ini"), None)
        im_disp_tr = next((tr for tr in im_plan.transfers if tr.kind == "pup_displays"), None)
        assert im_ini_tr is not None and im_ini_tr.payload is not None
        assert "Priority.PUP = 40" in im_ini_tr.payload.decode("utf-8")
        assert im_disp_tr is not None and im_disp_tr.dest == pup_dest_dir / "pupvideos" / "im_lotb" / "displays.pup"
        assert execute_transfer(im_disp_tr, dry_run=False) == "created"
        assert json.loads(im_disp_tr.dest.read_text(encoding="utf-8"))["Displays"][0]["W"] == 1776

        # Sibling sidecar folders next to the .vpx (UltraDMD/Flex/named/quoted) move with their table
        sc_tables = cabinet_path / "sidecar_tables"
        for folder in ("Taxi (Williams 1988).UltraDMD", "Taxi (Williams 1988).Flex", "TheATeam", "Stray Folder", "Music"):
            (sc_tables / folder).mkdir(parents=True)
            (sc_tables / folder / "asset.png").write_bytes(b"png")
        (sc_tables / "TheATeam" / "sfx.wav").write_bytes(b"wav")
        (sc_tables / "Jaws").mkdir(parents=True)
        (sc_tables / "Jaws" / "theme.mp3").write_bytes(b"mp3")
        (sc_tables / "Jaws" / "Thumbs.db").write_bytes(b"junk")
        (sc_tables / "StrayMusic").mkdir(parents=True)
        (sc_tables / "StrayMusic" / "song.mp3").write_bytes(b"mp3")
        assert _dir_is_music_only(sc_tables / "Jaws")
        assert _dir_is_music_only(sc_tables / "StrayMusic")
        assert not _dir_is_music_only(sc_tables / "TheATeam")
        (sc_tables / "Taxi (Williams 1988).vpx").write_bytes(b"vpx")
        sc_cab = Cabinet(
            vpx_root=cabinet_path, vpinmame=cabinet_path, tables=sc_tables, music=cabinet_path,
            pov_dir=cabinet_path, scripts_dir=cabinet_path, user_dir=cabinet_path,
            media_root=cabinet_path, pup_root=cabinet_path, dest=cabinet_path / "sc_dest",
            vpxtool=None, cache=DirCache(), aliases={}, zips={}, nvram={}, cfg={}, altsound={},
            altcolor={}, pupvideos={}, povs={}, scripts={}, user_files={}, dmd_dirs={}, media={},
            media_labels={}, music_by_name={}, empty_vpreg=False, parked_b2s=("off", ()),
            split_parents=False,
        )
        sc_plan = TablePlan(
            stem="Taxi (Williams 1988)", vpx=sc_tables / "Taxi (Williams 1988).vpx",
            dest_dir=cabinet_path / "sc_dest" / "Taxi (Williams 1988)",
        )
        sc_info = ScriptInfo(quoted=[".\\\\TheATeam", "Jaws", "asset.png"])
        assert {p.name for p in find_sibling_sidecars(sc_plan, sc_cab, sc_info).values()} == {
            "Taxi (Williams 1988).UltraDMD",
            "Taxi (Williams 1988).Flex",
            "TheATeam",
        }
        _plan_dmd(sc_plan, sc_cab, sc_info, "")
        sc_names = {tr.dest.name for tr in sc_plan.transfers if tr.kind in {"dmd", "sidecar"}}
        assert sc_names == {"Taxi (Williams 1988).UltraDMD", "Taxi (Williams 1988).Flex", "TheATeam"}, sc_names
        assert find_orphan_sidecar_dirs([sc_plan], sc_cab) == ["Jaws", "Stray Folder", "StrayMusic"]
        assert _plan_music(sc_plan, sc_cab, "Jaws/theme.mp3")
        sc_orphans = find_orphan_sidecar_dirs([sc_plan], sc_cab)
        assert sc_orphans == ["Stray Folder", "StrayMusic"], sc_orphans
        assert "Stray Folder" in (format_orphan_sidecars_html(sc_orphans) or "")
        apply_share_policy([sc_plan], True)
        assert all(
            tr.action == "MOVE" for tr in sc_plan.transfers if tr.kind in {"dmd", "sidecar"}
        ), [(tr.dest.name, tr.action) for tr in sc_plan.transfers]
        cfg_ini = cabinet_path / "include_ignored.ini"
        cfg_ini.write_text("[options]\ninclude_ignored = true\n", encoding="utf-8")
        assert load_config_ini(cfg_ini).options.get("include_tests") is True
        assert build_parser().parse_args(["--include-ignored"]).include_tests is True
        assert build_parser().parse_args(["--include-tests"]).include_tests is True

        # Empty and placeholder-only PUPVideos folders: skip on fresh runs, remove on subsequent runs
        pup_src = cabinet_path / "pup_test_src"
        pup_dest = cabinet_path / "pup_test_dest"
        (pup_src / "bcats_l5" / "nested_empty").mkdir(parents=True)
        (pup_src / "bcats_l5" / "Thumbs.db").write_bytes(b"junk")
        (pup_src / "diner_l4").mkdir(parents=True)
        (pup_src / "diner_l4" / "PUPHideNext.txt").write_text("", encoding="utf-8")
        (pup_src / "real_pack").mkdir(parents=True)
        (pup_src / "real_pack" / "screens.pup").write_text("1,2,3\n", encoding="utf-8")
        (pup_src / "script_pack" / "audioattract").mkdir(parents=True)
        (pup_src / "script_pack" / "audioattract" / "intro.mp3").write_bytes(b"mp3")
        assert not _dir_has_real_files(pup_src / "bcats_l5")
        assert not _dir_has_real_files(pup_src / "diner_l4")
        assert _dir_has_real_files(pup_src / "real_pack")
        assert _dir_has_real_files(pup_src / "script_pack")

        pup_cab = Cabinet(
            vpx_root=cabinet_path,
            vpinmame=cabinet_path,
            tables=cabinet_path,
            music=cabinet_path,
            pov_dir=cabinet_path,
            scripts_dir=cabinet_path,
            user_dir=cabinet_path,
            media_root=cabinet_path,
            pup_root=pup_src,
            dest=pup_dest,
            vpxtool=None,
            cache=DirCache(),
            aliases={},
            zips={},
            nvram={},
            cfg={},
            altsound={},
            altcolor={},
            pupvideos={
                "bcats_l5": pup_src / "bcats_l5",
                "diner_l4": pup_src / "diner_l4",
                "real_pack": pup_src / "real_pack",
                "script_pack": pup_src / "script_pack",
            },
            povs={},
            scripts={},
            user_files={},
            dmd_dirs={},
            media={},
            media_labels={},
            music_by_name={},
            empty_vpreg=False,
            parked_b2s=("off", ()),
            split_parents=False,
        )
        # 1. Fresh run skips empty & PUPHideNext-only folders, keeps real & script-only packs
        for stem_name, rom_name, expect_copy in [
            ("Bad Cats", "bcats_l5", False),
            ("Diner", "diner_l4", False),
            ("RealPackTable", "real_pack", True),
            ("ScriptPackTable", "script_pack", True),
        ]:
            t_plan = TablePlan(
                stem=stem_name,
                vpx=cabinet_path / f"{stem_name}.vpx",
                dest_dir=pup_dest / stem_name,
                rom=rom_name,
                pup_pack=rom_name,
            )
            _plan_pup(t_plan, pup_cab)
            _plan_cleanup_empty_pup(t_plan)
            pup_trs = [tr for tr in t_plan.transfers if tr.kind == "pup"]
            if expect_copy:
                assert len(pup_trs) == 1 and pup_trs[0].action == "COPY", pup_trs
                assert t_plan.pup_pack == rom_name
            else:
                assert not pup_trs, pup_trs
                assert t_plan.pup_pack is None

        # 2. Polluted destination from prior run: detects cleanup, executes REMOVE + prunes empty pupvideos/
        polluted_dir = pup_dest / "Bad Cats"
        polluted_vpx = polluted_dir / "Bad Cats.vpx"
        polluted_dir.mkdir(parents=True, exist_ok=True)
        polluted_vpx.write_bytes(b"vpx")
        (polluted_dir / "pupvideos" / "bcats_l5").mkdir(parents=True)
        (polluted_dir / "pupvideos" / "diner_l4").mkdir(parents=True)
        (polluted_dir / "pupvideos" / "diner_l4" / "PUPHideNext.txt").write_text("", encoding="utf-8")
        p_clean = TablePlan(
            stem="Bad Cats",
            vpx=cabinet_path / "Bad Cats.vpx",
            dest_dir=polluted_dir,
            rom="bcats_l5",
            pup_pack="bcats_l5",
        )
        _add(p_clean, "COPY", polluted_vpx, polluted_vpx, "vpx")
        _plan_pup(p_clean, pup_cab)
        _plan_cleanup_empty_pup(p_clean)
        rm_trs = [tr for tr in p_clean.transfers if tr.action == "REMOVE"]
        assert len(rm_trs) == 2, rm_trs
        mig_before, part_before = detect_existing_migrations([p_clean])
        assert "Bad Cats" not in mig_before and part_before.get("Bad Cats") == 2, (mig_before, part_before)
        # Dry-run leaves disk untouched
        for tr in rm_trs:
            assert execute_transfer(tr, dry_run=True) == "planned"
        assert (polluted_dir / "pupvideos" / "bcats_l5").is_dir()
        # Safety check: if user puts a real file inside before execute, refuse to delete
        (polluted_dir / "pupvideos" / "bcats_l5" / "custom.mp4").write_bytes(b"video")
        assert execute_transfer(rm_trs[0], dry_run=False) == "skipped-not-empty"
        assert (polluted_dir / "pupvideos" / "bcats_l5" / "custom.mp4").is_file()
        (polluted_dir / "pupvideos" / "bcats_l5" / "custom.mp4").unlink()
        # Real execute removes both empty subfolders and prunes empty pupvideos/ parent
        assert execute_transfer(rm_trs[0], dry_run=False) == "removed"
        assert (polluted_dir / "pupvideos").is_dir()  # diner_l4 still there
        assert execute_transfer(rm_trs[1], dry_run=False) == "removed"
        assert not (polluted_dir / "pupvideos").exists()
        # Subsequent scan sees table as already migrated
        p_after = TablePlan(
            stem="Bad Cats",
            vpx=cabinet_path / "Bad Cats.vpx",
            dest_dir=polluted_dir,
            rom="bcats_l5",
            pup_pack="bcats_l5",
        )
        _add(p_after, "COPY", polluted_vpx, polluted_vpx, "vpx")
        _plan_pup(p_after, pup_cab)
        _plan_cleanup_empty_pup(p_after)
        mig_after, part_after = detect_existing_migrations([p_after])
        assert "Bad Cats" in mig_after and not part_after, (mig_after, part_after)

        # Transition workflow tests: .info merge, --update-media, Popper 10.9 importer,
        # verification state, retire-to-staging with shared-ROM protection, and 1-click restore.
        tr_root = cabinet_path / "transition_test"
        tr_vpx = tr_root / "Visual Pinball"
        tr_tables = tr_vpx / "Tables"
        tr_roms = tr_vpx / "VPinMAME" / "roms"
        tr_media = tr_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        tr_dest = tr_root / "VisualPinball109" / "Tables"
        tr_db = tr_root / "PinUPSystem" / "PUPDatabase.db"
        for d in (tr_tables, tr_roms, tr_media / "Wheel", tr_dest, tr_db.parent):
            d.mkdir(parents=True, exist_ok=True)

        # Build a realistic synthetic PUPDatabase.db
        tconn = sqlite3.connect(str(tr_db))
        try:
            tconn.executescript(
                """
                CREATE TABLE Emulators (
                    EMUID INTEGER PRIMARY KEY AUTOINCREMENT,
                    EmuName TEXT, Description TEXT, EmuDisplay TEXT,
                    DirGames TEXT, DirMedia TEXT, DirMediaShare TEXT,
                    DirGamesShare TEXT, DirRoms TEXT, DirRomsShare TEXT,
                    EmuLaunchDir TEXT, GamesExt TEXT, ImageExt TEXT, VideoExt TEXT,
                    Visible INTEGER, LaunchScript TEXT, PostScript TEXT,
                    KeepDisplays TEXT, EscapeKeyCode INTEGER, EmuVolume INTEGER,
                    CanPause INTEGER, AutoScanStartup INTEGER, SafeLaunch INTEGER,
                    SafeReturn INTEGER, IgnoreFileScan TEXT
                );
                CREATE TABLE Games (
                    GameID INTEGER PRIMARY KEY AUTOINCREMENT,
                    EMUID INTEGER, GameName TEXT, GameFileName TEXT, GameDisplay TEXT,
                    GameType TEXT, GameTheme TEXT, GameYear INTEGER, Manufact TEXT,
                    NumPlayers INTEGER, Author TEXT, GAMEVER TEXT, IPDBNum TEXT,
                    DesignedBy TEXT, CUSTOM2 TEXT,
                    TAGS TEXT, ROM TEXT, VISIBLE INTEGER, ALTEXE TEXT,
                    DateAdded TEXT, DateUpdated TEXT, GKeepDisplays TEXT, WEBGameID TEXT
                );
                CREATE TABLE GamesStats (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT,
                    GameID INTEGER, LastPlayed TEXT, NumberPlays INTEGER,
                    TimePlayedSecs INTEGER, HighScores TEXT
                );
                CREATE TABLE PlayLists (
                    PlayListID INTEGER PRIMARY KEY AUTOINCREMENT,
                    PlayName TEXT, PlayDisplay TEXT, Visible INTEGER,
                    DisplayOrder INTEGER, PlayListParent INTEGER,
                    PlayListType INTEGER, PlayListSQL TEXT, UseDefaults INTEGER,
                    UglyList INTEGER, HideSysLists INTEGER
                );
                CREATE TABLE PlayListDetails (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT,
                    PlayListID INTEGER, GameID INTEGER, Visible INTEGER,
                    DisplayOrder INTEGER, LastPlayed TEXT, NumPlayed INTEGER, isFav INTEGER
                );
                CREATE TABLE GamesExtra (
                    GameID INTEGER PRIMARY KEY,
                    gNotes TEXT
                );
                """
            )
            tconn.execute(
                "INSERT INTO Emulators (EMUID, EmuName, DirGames, DirMedia, EmuLaunchDir, GamesExt, Visible, KeepDisplays, LaunchScript) "
                "VALUES (1, 'Visual Pinball X', ?, ?, ?, 'vpx', 1, '5', 'CALL [STARTDIR]Scripts\\vpx_launch.bat \"[ALTMODE]\"')",
                (str(tr_tables), str(tr_media), str(tr_vpx)),
            )
            tconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, GameYear, Manufact, TAGS, ROM, VISIBLE, ALTEXE, GKeepDisplays, WEBGameID) "
                "VALUES (10, 1, 'Alpha', 'Alpha.vpx', 'Alpha Table', 1995, 'Bally', 'WPC', 'shared_rom', 1, 'VPinballX_GL.exe', '5', 'vpsAlpha123')"
            )
            tconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, GameYear, Manufact, TAGS, ROM, VISIBLE, ALTEXE) "
                "VALUES (11, 1, 'Beta', 'Beta.vpx', 'Beta Table', 1996, 'Williams', 'WPC', 'shared_rom', 1, NULL)"
            )
            tconn.execute(
                "INSERT INTO GamesStats (GameID, LastPlayed, NumberPlays, TimePlayedSecs, HighScores) "
                "VALUES (10, '2026-01-10 12:00:00', 7, 1400, '1. GC 50,000,000')"
            )
            tconn.execute(
                "INSERT INTO GamesExtra (GameID, gNotes) VALUES (10, 'Custom cabinet note for Alpha')"
            )
            tconn.execute(
                "INSERT INTO PlayLists (PlayListID, PlayName, PlayDisplay, Visible, PlayListType) "
                "VALUES (2, 'Favorites', 'Favorites', 1, 0)"
            )
            tconn.execute(
                "INSERT INTO PlayListDetails (PlayListID, GameID, Visible, DisplayOrder, isFav) "
                "VALUES (2, 10, 1, 1, 1)"
            )
            tconn.commit()
        finally:
            tconn.close()

        # 1. merge_table_info preserves VPX-owned sections and merges Popper updates
        orig_info = json.dumps(
            {
                "Info": {"Title": "Old Title", "Year": 1995},
                "User": {"StartCount": 2, "Tags": ["CustomTag"]},
                "VPX": {"TableHash": "abc123"},
            },
            indent=2,
        )
        pop_recs = load_popper_games(tr_db)
        merged_txt, changed = merge_table_info(orig_info, pop_recs["alpha.vpx"], "Alpha", "shared_rom")
        assert changed is True
        merged_doc = json.loads(merged_txt)
        assert merged_doc["VPX"] == {"TableHash": "abc123"}
        assert merged_doc["Info"]["Title"] == "Alpha Table"
        assert merged_doc["Info"]["VPSId"] == "vpsAlpha123"
        assert "VPSId" not in json.loads(build_table_info(pop_recs["beta.vpx"], "Beta", "shared_rom"))["Info"]
        assert merged_doc["User"]["StartCount"] == 7
        assert set(merged_doc["User"]["Tags"]) == {"CustomTag", "WPC"}
        _again_txt, changed2 = merge_table_info(merged_txt, pop_recs["alpha.vpx"], "Alpha", "shared_rom")
        assert changed2 is False

        # Create 2 legacy 10.8 tables sharing one ROM + POPMedia wheel
        vpx_a_bytes = build_compound_file({"GameStg": {"GameData": b'Const cGameName = "shared_rom"\n'}})
        vpx_b_bytes = build_compound_file({"GameStg": {"GameData": b'Const cGameName = "shared_rom"\n'}})
        (tr_tables / "Alpha.vpx").write_bytes(vpx_a_bytes)
        (tr_tables / "Alpha.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (tr_tables / "Beta.vpx").write_bytes(vpx_b_bytes)
        (tr_tables / "Beta.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (tr_roms / "shared_rom.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (tr_media / "Wheel" / "Alpha.png").write_bytes(b"old-png")

        tr_args = build_parser().parse_args(
            [
                "--no-config",
                "--source-vpx", str(tr_vpx),
                "--source-tables", str(tr_tables),
                "--source-vpinmame", str(tr_vpx / "VPinMAME"),
                "--source-roms", str(tr_roms),
                "--source-popper-media", str(tr_media),
                "--source-popper-db", str(tr_db),
                "--dest-tables", str(tr_dest),
            ]
        )
        tr_cab = Cabinet.open(tr_args)
        p_alpha = analyze_table(tr_tables / "Alpha.vpx", tr_cab, pop_recs)
        p_beta = analyze_table(tr_tables / "Beta.vpx", tr_cab, pop_recs)
        apply_share_policy([p_alpha, p_beta], move=False, hardlink=False)
        for tplan in (p_alpha, p_beta):
            for tr in tplan.transfers:
                execute_transfer(tr, dry_run=False)

        # 2. --update-media detects updated Wheel PNG & refreshed .info
        (tr_media / "Wheel" / "Alpha.png").write_bytes(b"new-larger-wheel-png-bytes")
        (tr_dest / "Alpha" / "Alpha.info").write_text(orig_info, encoding="utf-8")
        tr_args_upd = build_parser().parse_args(
            [
                "--no-config", "--media-only", "--update-media",
                "--source-vpx", str(tr_vpx),
                "--source-popper-media", str(tr_media),
                "--source-popper-db", str(tr_db),
                "--dest-tables", str(tr_dest),
            ]
        )
        tr_cab_upd = Cabinet.open(tr_args_upd)
        mplan = plan_media_only(tr_dest / "Alpha", tr_dest / "Alpha" / "Alpha.vpx", tr_cab_upd, pop_recs)
        upd_actions = {(tr.kind, tr.action) for tr in mplan.transfers}
        assert ("media", "UPDATE") in upd_actions and ("info", "UPDATE") in upd_actions, upd_actions
        for tr in mplan.transfers:
            assert execute_transfer(tr, dry_run=False) == "updated"
        assert (tr_dest / "Alpha" / "medias" / "(Wheel) Alpha.png").read_bytes() == b"new-larger-wheel-png-bytes"
        assert json.loads((tr_dest / "Alpha" / "Alpha.info").read_text(encoding="utf-8"))["VPX"] == {"TableHash": "abc123"}

        # 3. Popper 10.9 importer creates emulator sharing POPMedia, clones Games (ALTEXE cleared) + playlists, idempotent
        pop_dry = execute_popper_add_109(tr_db, [p_alpha, p_beta], tr_dest, dry_run=True)
        assert pop_dry.will_create_emulator is True and pop_dry.backup_path is None
        assert any("custom CALL" in w and "[ALTMODE]" in w for w in pop_dry.warnings), pop_dry.warnings
        pop_run = execute_popper_add_109(tr_db, [p_alpha, p_beta], tr_dest, dry_run=False)
        assert pop_run.added_count == 2 and pop_run.playlists_copied == 1
        assert pop_run.emu109_id is not None and pop_run.backup_path is not None and pop_run.backup_path.is_file()
        # Verify cloned row details in DB
        vconn = sqlite3.connect(str(tr_db))
        try:
            row_a109 = vconn.execute(
                "SELECT GameFileName, ALTEXE, GameName, GKeepDisplays FROM Games WHERE EMUID = ? AND GameName = 'Alpha'",
                (pop_run.emu109_id,),
            ).fetchone()
            assert row_a109 == ("Alpha\\Alpha.vpx", None, "Alpha", None), row_a109
            emu_media = vconn.execute(
                "SELECT DirMedia, KeepDisplays FROM Emulators WHERE EMUID = ?", (pop_run.emu109_id,)
            ).fetchone()
            assert emu_media == (str(tr_media), ""), emu_media
            # Record 10.9 play stat for Alpha so stats merge & prefer_109 can be tested
            gid_a109 = vconn.execute(
                "SELECT GameID FROM Games WHERE EMUID = ? AND GameName = 'Alpha'", (pop_run.emu109_id,)
            ).fetchone()[0]
            extra_a109 = vconn.execute(
                "SELECT gNotes FROM GamesExtra WHERE GameID = ?", (gid_a109,)
            ).fetchone()
            assert extra_a109 == ("Custom cabinet note for Alpha",), extra_a109
            # Simulate an older rc1..rc3 10.9 emulator with KeepDisplays='5' and verify re-run clears it
            vconn.execute("UPDATE Emulators SET KeepDisplays = '5' WHERE EMUID = ?", (pop_run.emu109_id,))
            vconn.execute(
                "INSERT INTO GamesStats (GameID, LastPlayed, NumberPlays, TimePlayedSecs) "
                "VALUES (?, '2026-02-01 18:00:00', 2, 300)",
                (gid_a109,),
            )
            vconn.commit()
        finally:
            vconn.close()
        # Idempotent re-run adds 0 and clears stale KeepDisplays on existing 10.9 emulator
        pop_rerun = execute_popper_add_109(tr_db, [p_alpha, p_beta], tr_dest, dry_run=False)
        assert pop_rerun.added_count == 0
        vconn = sqlite3.connect(str(tr_db))
        try:
            kd_after = vconn.execute(
                "SELECT KeepDisplays FROM Emulators WHERE EMUID = ?", (pop_run.emu109_id,)
            ).fetchone()
            assert kd_after == ("",), kd_after
        finally:
            vconn.close()
        # prefer_109 picks up newer 10.9 last_run while keeping max start_count
        pop_pref = load_popper_games(tr_db, prefer_109=True)
        assert pop_pref["alpha.vpx"].start_count == 7
        assert pop_pref["alpha.vpx"].last_run == "2026-02-01T18:00:00"

        # 4. Verification state + last_options persistence (mutual preservation)
        assert load_last_scan_options(tr_dest) == {}
        save_last_scan_options(tr_dest, {"recursive": True, "skip_menu_media": True, "mode": "copy"})
        assert load_last_scan_options(tr_dest) == {
            "recursive": True,
            "skip_menu_media": True,
            "mode": "copy",
        }
        set_table_verification_state(tr_dest, "Alpha", "verified", "plays great")
        loaded_st = load_migration_state(tr_dest)
        assert loaded_st["alpha"]["status"] == "verified" and loaded_st["alpha"]["note"] == "plays great"
        assert load_last_scan_options(tr_dest)["recursive"] is True
        save_last_scan_options(tr_dest, {"recursive": True, "generate_nix": True, "mode": "copy"})
        assert load_migration_state(tr_dest)["alpha"]["status"] == "verified"
        assert load_last_scan_options(tr_dest)["generate_nix"] is True

        # 5. Retire Alpha only -> stages Alpha.vpx + Alpha.directb2s, KEEPS shared_rom.zip & POPMedia, merges 10.8 stats into 10.9
        ret_res = execute_retire_tables(
            ["Alpha"], [p_alpha, p_beta], tr_cab, popper_db=tr_db, dry_run=False
        )
        assert ret_res.retired_count == 1 and ret_res.popper_removed_count == 1 and ret_res.stats_merged_count == 1
        assert not (tr_tables / "Alpha.vpx").exists()
        assert (tr_roms / "shared_rom.zip").is_file(), "Shared ROM must stay in 10.8 while Beta still needs it"
        assert (tr_media / "Wheel" / "Alpha.png").is_file(), "POPMedia must never be deleted on retire"
        vconn = sqlite3.connect(str(tr_db))
        try:
            assert vconn.execute("SELECT COUNT(*) FROM Games WHERE GameID = 10").fetchone()[0] == 0
            st109 = vconn.execute(
                "SELECT NumberPlays, TimePlayedSecs, HighScores FROM GamesStats WHERE GameID = ?", (gid_a109,)
            ).fetchone()
            assert st109 == (9, 1700, "1. GC 50,000,000"), st109
        finally:
            vconn.close()

        # 6. List retired batches & 1-click Restore brings back files, 10.8 DB row, and rolls back merged stats
        batches = list_retired_batches(default_retire_staging_root(tr_vpx))
        assert len(batches) == 1 and batches[0]["tables"][0]["stem"] == "Alpha", batches
        restored = restore_retired_table(
            Path(batches[0]["batch_dir"]), "Alpha", popper_db=tr_db, dest_tables=tr_dest
        )
        assert restored["restored_files"] >= 2 and restored["restored_db_rows"] >= 3, restored
        assert (tr_tables / "Alpha.vpx").is_file()
        assert list_retired_batches(default_retire_staging_root(tr_vpx)) == []
        vconn = sqlite3.connect(str(tr_db))
        try:
            assert vconn.execute("SELECT COUNT(*) FROM Games WHERE GameID = 10").fetchone()[0] == 1
            st109_after = vconn.execute(
                "SELECT NumberPlays, TimePlayedSecs FROM GamesStats WHERE GameID = ?", (gid_a109,)
            ).fetchone()
            assert st109_after == (2, 300), st109_after
        finally:
            vconn.close()

        # 7. Retiring BOTH Alpha and Beta together retires shared_rom.zip too
        ret_both = execute_retire_tables(
            ["Alpha", "Beta"], [p_alpha, p_beta], tr_cab, popper_db=tr_db, dry_run=False
        )
        assert ret_both.retired_count == 2
        assert not (tr_roms / "shared_rom.zip").exists(), "Shared ROM should retire once no 10.8 table remains"

        # 7b. Retiring PUPVideos option: respects retire_pupvideos=False vs True (and restores cleanly)
        rp_root = cabinet_path / "retire_pup_test"
        rp_vpx = rp_root / "Visual Pinball"
        rp_tables = rp_vpx / "Tables"
        rp_pup = rp_root / "PinUPSystem" / "PUPVideos" / "afm_pup"
        rp_dest = rp_root / "VPX109" / "Tables"
        for d in (rp_tables, rp_pup, rp_dest):
            d.mkdir(parents=True, exist_ok=True)
        (rp_pup / "screens.pup").write_text("ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n2,Backglass,BG,bg.mp4,1,Show,,\n", encoding="utf-8")
        (rp_pup / "bg.mp4").write_bytes(b"MP4")
        (rp_tables / "PupRetire.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Option Explicit\nConst cPuPPack = "afm_pup"\n'}})
        )
        rp_args = build_parser().parse_args(
            [
                "--source-vpx", str(rp_vpx),
                "--source-tables", str(rp_tables),
                "--source-pupvideos", str(rp_pup.parent),
                "--dest-tables", str(rp_dest),
                "--no-media",
            ]
        )
        rp_cab = Cabinet.open(rp_args)
        rp_plan = analyze_table(rp_tables / "PupRetire.vpx", rp_cab, {})
        for tr in rp_plan.transfers:
            execute_transfer(tr, dry_run=False)
        assert (rp_dest / "PupRetire" / "pupvideos" / "afm_pup" / "bg.mp4").is_file()
        # With retire_pupvideos=False, PinUPSystem\PUPVideos\afm_pup is NOT staged
        rp_keep = execute_retire_tables(
            ["PupRetire"], [rp_plan], rp_cab, retire_popper_db=False, retire_pupvideos=False, dry_run=True
        )
        assert all(kind != "pup" for _p, kind in rp_keep.items[0].retire_paths), rp_keep.items[0].retire_paths
        # With retire_pupvideos=True, PinUPSystem\PUPVideos\afm_pup IS moved to staging & restored cleanly
        rp_move = execute_retire_tables(
            ["PupRetire"], [rp_plan], rp_cab, retire_popper_db=False, retire_pupvideos=True, dry_run=False
        )
        assert rp_move.retired_count == 1 and not rp_pup.exists() and rp_move.batch_dir is not None
        restore_retired_table(rp_move.batch_dir, "PupRetire", popper_db=None, dest_tables=rp_dest)
        assert (rp_pup / "bg.mp4").is_file()

        # 7c. Retiring 10.8 tables after upgrading (.vpx size change, new .vpx filename) or renaming in 10.9
        ur_root = cabinet_path / "retire_upgraded_test"
        ur_tables = ur_root / "Visual Pinball" / "Tables"
        ur_dest = ur_root / "VP109" / "Tables"
        ur_db = ur_root / "PinUPSystem" / "PUPDatabase.db"
        ur_tables.mkdir(parents=True)
        ur_dest.mkdir(parents=True)
        ur_db.parent.mkdir(parents=True)
        for nm, payload in (
            ("24 (Stern 2009).vpx", b"old_24_vpx"),
            ("Back to the Future (Data East 1990).vpx", b"old_bttf_vpx"),
            ("The Addams Family (Bally 1992).vpx", b"old_taf_vpx"),
            ("NotMigrated (Bally 1990).vpx", b"unmigrated_vpx"),
        ):
            (ur_tables / nm).write_bytes(payload)
        # 1) Same filename, upgraded (different size)
        (ur_dest / "24 (Stern 2009)").mkdir(parents=True)
        (ur_dest / "24 (Stern 2009)" / "24 (Stern 2009).vpx").write_bytes(b"upgraded_24_vpx_much_larger")
        # 2) Same folder, upgraded to new .vpx filename (old .vpx removed)
        (ur_dest / "Back to the Future (Data East 1990)").mkdir(parents=True)
        (ur_dest / "Back to the Future (Data East 1990)" / "Back To The Future (Data East 1990)_Bigus(MOD)2.3.vpx").write_bytes(b"upgraded_bttf_bigus")
        # 3) Folder renamed via Library Sort in 10.9
        (ur_dest / "Addams Family, The (Bally 1992)").mkdir(parents=True)
        (ur_dest / "Addams Family, The (Bally 1992)" / "The Addams Family (Bally 1992).vpx").write_bytes(b"upgraded_taf")
        # Seed Popper DB with 10.8 + upgraded 10.9 entries
        uconn = sqlite3.connect(str(ur_db))
        try:
            uconn.executescript(
                """
                CREATE TABLE Emulators (EMUID INTEGER PRIMARY KEY, EmuName TEXT, DirGames TEXT, DirMedia TEXT, DirRoms TEXT, LaunchScript TEXT, KeepDisplays TEXT);
                CREATE TABLE Games (GameID INTEGER PRIMARY KEY, EMUID INTEGER, GameName TEXT, GameFileName TEXT, GameDisplay TEXT, DateAdded TEXT);
                CREATE TABLE GamesStats (GameID INTEGER, NumberPlays INTEGER, LastPlayed TEXT, TimePlayedSecs INTEGER);
                """
            )
            uconn.execute("INSERT INTO Emulators VALUES (1, 'Visual Pinball X', ?, '', '', '', '')", (str(ur_tables),))
            uconn.execute("INSERT INTO Emulators VALUES (2, 'Visual Pinball X 10.9', ?, '', '', '', '')", (str(ur_dest),))
            uconn.execute("INSERT INTO Games VALUES (10, 1, '24 (Stern 2009)', '24 (Stern 2009).vpx', '24', '2024-01-01')")
            uconn.execute("INSERT INTO Games VALUES (11, 1, 'Back to the Future (Data East 1990)', 'Back to the Future (Data East 1990).vpx', 'BTTF', '2024-01-01')")
            uconn.execute("INSERT INTO Games VALUES (12, 1, 'The Addams Family (Bally 1992)', 'The Addams Family (Bally 1992).vpx', 'TAF', '2024-01-01')")
            uconn.execute("INSERT INTO Games VALUES (20, 2, '24 (Stern 2009)', '24 (Stern 2009)\\24 (Stern 2009).vpx', '24', '2026-01-01')")
            uconn.execute("INSERT INTO Games VALUES (21, 2, 'Back to the Future (Data East 1990)', 'Back to the Future (Data East 1990)\\Back To The Future (Data East 1990)_Bigus(MOD)2.3.vpx', 'BTTF', '2026-01-01')")
            uconn.execute("INSERT INTO Games VALUES (22, 2, 'Addams Family, The (Bally 1992)', 'Addams Family, The (Bally 1992)\\The Addams Family (Bally 1992).vpx', 'TAF', '2026-01-01')")
            uconn.commit()
        finally:
            uconn.close()
        ur_args = build_parser().parse_args(["--source-vpx", str(ur_root / "Visual Pinball"), "--dest", str(ur_dest), "--no-media"])
        ur_cab = Cabinet.open(ur_args)
        ur_plans = [
            analyze_table(ur_tables / nm, ur_cab, {})
            for nm in (
                "24 (Stern 2009).vpx",
                "Back to the Future (Data East 1990).vpx",
                "The Addams Family (Bally 1992).vpx",
                "NotMigrated (Bally 1990).vpx",
            )
        ]
        ur_ret = execute_retire_tables(
            [p.stem for p in ur_plans],
            ur_plans,
            ur_cab,
            popper_db=ur_db,
            dry_run=True,
        )
        ur_by_stem = {it.stem: it for it in ur_ret.items}
        assert ur_by_stem["24 (Stern 2009)"].eligible is True, ur_by_stem["24 (Stern 2009)"]
        assert ur_by_stem["24 (Stern 2009)"].popper_109_game_id == 20, ur_by_stem["24 (Stern 2009)"]
        assert "Upgraded in 10.9" in ur_by_stem["24 (Stern 2009)"].note
        assert ur_by_stem["Back to the Future (Data East 1990)"].eligible is True, ur_by_stem["Back to the Future (Data East 1990)"]
        assert ur_by_stem["Back to the Future (Data East 1990)"].popper_109_game_id == 21, ur_by_stem["Back to the Future (Data East 1990)"]
        assert "_Bigus(MOD)2.3.vpx" in ur_by_stem["Back to the Future (Data East 1990)"].note
        assert ur_by_stem["The Addams Family (Bally 1992)"].eligible is True, ur_by_stem["The Addams Family (Bally 1992)"]
        assert ur_by_stem["The Addams Family (Bally 1992)"].popper_109_game_id == 22, ur_by_stem["The Addams Family (Bally 1992)"]
        assert ur_by_stem["NotMigrated (Bally 1990)"].eligible is False, ur_by_stem["NotMigrated (Bally 1990)"]

        # 8. FullDMD pup-video mode: ROM + Menu .mp4 -> PuP-Pack + displays.pup + Priority.PUP=40;
        #    non-ROM / static PNG -> .nix fallback; never touches real PuP-Pack; marker-only cleanup
        assert normalize_fulldmd_mode(None, generate_nix=False) == "none"
        assert normalize_fulldmd_mode(None, generate_nix=True) == "nix"
        assert normalize_fulldmd_mode("animated") == "pup-video"
        fd_root = cabinet_path / "fulldmd_test"
        fd_tables = fd_root / "Visual Pinball" / "Tables"
        fd_vpm = fd_root / "Visual Pinball" / "VPinMAME"
        fd_roms = fd_vpm / "roms"
        fd_media = fd_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        fd_pup = fd_root / "PinUPSystem" / "PUPVideos"
        fd_dest = fd_root / "VPX109" / "Tables"
        for p in (fd_tables, fd_roms, fd_media / "Menu", fd_pup):
            p.mkdir(parents=True, exist_ok=True)
        (fd_roms / "afm_113b.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (fd_roms / "mm_109c.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (fd_roms / "tz_94h.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (fd_vpm / "DmdDevice.ini").write_text(
            "[virtualdmd]\nleft = 6472\ntop = 588\nwidth = 1776\nheight = 444\n\n"
            "[afm_113b]\nvirtualdmd left = 6510\nvirtualdmd top = 620\nvirtualdmd width = 1696\nvirtualdmd height = 424\n",
            encoding="utf-8",
        )
        # ROM table with Menu .mp4
        (fd_tables / "AFM.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "afm_113b"\n'}})
        )
        (fd_tables / "AFM.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (fd_media / "Menu" / "AFM.mp4").write_bytes(b"fake-mp4-video")
        # Non-ROM table with static Menu .png -> falls back to .nix
        (fd_tables / "OrigTable.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b"Sub Table1_Init\nEnd Sub\n"}})
        )
        (fd_tables / "OrigTable.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (fd_media / "Menu" / "OrigTable.png").write_bytes(b"fake-png")
        # ROM table with static Menu .png -> falls back to .nix
        (fd_tables / "MMStatic.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "mm_109c"\n'}})
        )
        (fd_tables / "MMStatic.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (fd_media / "Menu" / "MMStatic.png").write_bytes(b"fake-png-mm")
        # ROM table with pre-existing real user PuP-Pack in destination (no marker) -> NEVER overwritten
        (fd_tables / "TZRealPup.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "tz_94h"\n'}})
        )
        (fd_tables / "TZRealPup.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (fd_media / "Menu" / "TZRealPup.mp4").write_bytes(b"tz-mp4")
        real_pup_dest = fd_dest / "TZRealPup" / "pupvideos" / "tz_94h"
        real_pup_dest.mkdir(parents=True, exist_ok=True)
        (real_pup_dest / "screens.pup").write_text("user-real-screens\r\n", encoding="utf-8")

        fd_args = build_parser().parse_args(
            [
                "--no-config",
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
                "--dmd-origin", "6400,0",
                "--source-vpx", str(fd_root / "Visual Pinball"),
                "--source-tables", str(fd_tables),
                "--source-vpinmame", str(fd_vpm),
                "--source-roms", str(fd_roms),
                "--source-popper-media", str(fd_media),
                "--source-pupvideos", str(fd_pup),
                "--dest-tables", str(fd_dest),
            ]
        )
        fd_cab = Cabinet.open(fd_args)
        assert fd_cab.fulldmd_mode == "pup-video" and fd_cab.generate_nix is True
        fd_cab.ffmpeg_path = None  # keep self-test deterministic across hosts with/without ffmpeg
        fd_cab.display_monitors = []  # keep --dmd-origin 6400,0 deterministic on single-monitor Windows CI runners
        fd_cab.default_dmd_monitor = None
        p_afm = analyze_table(fd_tables / "AFM.vpx", fd_cab, {})
        p_orig = analyze_table(fd_tables / "OrigTable.vpx", fd_cab, {})
        p_mm_png = analyze_table(fd_tables / "MMStatic.vpx", fd_cab, {})
        p_tz_real = analyze_table(fd_tables / "TZRealPup.vpx", fd_cab, {})

        # Verify --move never moves pup_fulldmd out of POPMedia, while --hardlink links it
        apply_share_policy([p_afm], move=True, hardlink=False)
        afm_vid_tr = next(t for t in p_afm.transfers if t.kind == "pup_fulldmd")
        assert afm_vid_tr.action == "COPY", afm_vid_tr.action
        apply_share_policy([p_afm], move=False, hardlink=True)
        assert afm_vid_tr.action == "LINK", afm_vid_tr.action
        apply_share_policy([p_afm, p_orig, p_mm_png, p_tz_real], move=False, hardlink=False)
        for tplan in (p_afm, p_orig, p_mm_png, p_tz_real):
            for tr in tplan.transfers:
                execute_transfer(tr, dry_run=False)

        afm_pup = fd_dest / "AFM" / "pupvideos" / "afm_113b"
        assert (afm_pup / "FullDMD" / "bg.mp4").read_bytes() == b"fake-mp4-video"
        assert (afm_pup / FULLDMD_PUP_MARKER).is_file()
        assert "5,FullDMD,FullDMD,bg.mp4,1,ForceBack,," in (afm_pup / "screens.pup").read_text(encoding="utf-8")
        assert "5,FullDMD,FullDMD,1,0,0,1,0" in (afm_pup / "playlists.pup").read_text(encoding="utf-8")
        assert "1,1,FullDMD BG,D0,5,FullDMD,bg.mp4,0,1,,,,SetBG,0" in (afm_pup / "triggers.pup").read_text(encoding="utf-8")
        disp_json = json.loads((afm_pup / "displays.pup").read_text(encoding="utf-8"))
        assert disp_json == {
            "Displays": [{"Target": "ScoreView", "X": 110, "Y": 620, "W": 1696, "H": 424}]
        }, disp_json
        afm_ini_vals = read_ini_values(fd_dest / "AFM" / "AFM.ini").get("scoreview", {})
        assert afm_ini_vals.get("priority.pup") == "40", afm_ini_vals
        assert "scoreviewwndx" not in afm_ini_vals
        assert not (fd_dest / "AFM" / "AFM_Popper.ini").exists()
        assert not (fd_dest / "AFM" / "AFM.nix").exists()

        # Non-ROM and static PNG tables fell back to .nix
        assert (fd_dest / "OrigTable" / "OrigTable.nix").is_file()
        assert (fd_dest / "MMStatic" / "MMStatic.nix").is_file()
        # Real user PuP-Pack without marker was NOT overwritten
        assert (real_pup_dest / "screens.pup").read_text(encoding="utf-8").strip() == "user-real-screens"
        assert not (real_pup_dest / FULLDMD_PUP_MARKER).exists()

        # Switching back to fulldmd_mode="none" with force_dmd_ini=True cleans up ONLY marker folders
        fd_off_args = build_parser().parse_args(
            [
                "--no-config",
                "--fulldmd-mode", "none",
                "--force-dmd-ini",
                "--source-vpx", str(fd_root / "Visual Pinball"),
                "--source-tables", str(fd_tables),
                "--source-vpinmame", str(fd_vpm),
                "--source-roms", str(fd_roms),
                "--source-popper-media", str(fd_media),
                "--source-pupvideos", str(fd_pup),
                "--dest-tables", str(fd_dest),
            ]
        )
        fd_off_cab = Cabinet.open(fd_off_args)
        p_afm_off = analyze_table(fd_tables / "AFM.vpx", fd_off_cab, {})
        p_tz_off = analyze_table(fd_tables / "TZRealPup.vpx", fd_off_cab, {})
        assert not any(t.kind == "pup_fulldmd_cleanup" for t in p_tz_off.transfers)
        cleanup_trs = [t for t in p_afm_off.transfers if t.kind == "pup_fulldmd_cleanup"]
        assert len(cleanup_trs) == 1 and cleanup_trs[0].action == "REMOVE"
        assert execute_transfer(cleanup_trs[0], dry_run=False) == "removed"
        assert not afm_pup.exists()
        assert (real_pup_dest / "screens.pup").is_file()

        # Verify large >256KB <DMDImage> detection in directb2s_dmd_info()
        tbase = fd_root.parent
        big_b2s = tbase / "big_dmd.directb2s"
        big_b2s.write_bytes(
            b'<B2SBackglassData><Images><DMDImage Value="' + (b"A" * 320000) + b'" /></Images></B2SBackglassData>'
        )
        assert directb2s_dmd_info(big_b2s) == (True, False), directb2s_dmd_info(big_b2s)

        # Verify inspect_pup_screens() detects active children on Screen 5 even when Screen 5 itself is 'off'
        child_pup = tbase / "pup_child_s5"
        child_pup.mkdir()
        (child_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            "2,Backglass,BG,bg.png,,ForceBack,,\n"
            "5,Menu,,,0,off,,\n"
            "12,FullDMD,FullDMD,FullDMD_Default.mp4,,ForceBack,,\"5,0,0,100,100\"\n",
            encoding="utf-8",
        )
        c_info = inspect_pup_screens(child_pup)
        assert c_info.has_active_scoreview and c_info.scoreview_screen_num == 5, c_info

        # Verify load_pinup_topper_on_scoreview(): 3-screen virtual topper vs 4-screen dedicated topper
        ini_3scr = tbase / "PinUpPlayer_3scr.ini"
        ini_3scr.write_text(
            "[INFO]\nScreenXPos=6636\nScreenYPos=50\nScreenWidth=1460\nScreenHeight=365\n"
            "[INFO5]\nScreenXPos=6400\nScreenYPos=0\nScreenWidth=1920\nScreenHeight=1080\n",
            encoding="utf-8",
        )
        assert load_pinup_topper_on_scoreview(ini_path=ini_3scr) == "5,12.29,4.63,76.04,33.8"
        ini_4scr = tbase / "PinUpPlayer_4scr.ini"
        ini_4scr.write_text(
            "[INFO]\nScreenXPos=8320\nScreenYPos=0\nScreenWidth=1920\nScreenHeight=540\n"
            "[INFO5]\nScreenXPos=6400\nScreenYPos=0\nScreenWidth=1920\nScreenHeight=1080\n",
            encoding="utf-8",
        )
        assert load_pinup_topper_on_scoreview(ini_path=ini_4scr) is None

        # Verify virtual Topper remap (btmn_106 style) + Backglass-only PuP-Pack FullDMD video injection (TAF_L7 style)
        p2_root = tbase / "pup_patch_cab"
        p2_tables = p2_root / "Visual Pinball" / "Tables"
        p2_vpm = p2_root / "Visual Pinball" / "VPinMAME"
        p2_roms = p2_vpm / "roms"
        p2_pup = p2_root / "PinUPSystem" / "PUPVideos"
        p2_media = p2_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        p2_dest = p2_root / "Dest"
        for d in (p2_tables, p2_roms, p2_pup / "btmn_106", p2_pup / "taf_l7", p2_media / "Menu"):
            d.mkdir(parents=True)
        (p2_root / "PinUPSystem" / "PinUpPlayer.ini").write_text(ini_3scr.read_text(encoding="utf-8"), encoding="utf-8")
        (p2_tables / "Batman.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "btmn_106"'}})
        )
        (p2_tables / "TAF.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "taf_l7"'}})
        )
        (p2_roms / "btmn_106.zip").write_bytes(b"zip")
        (p2_roms / "taf_l7.zip").write_bytes(b"zip")
        (p2_pup / "btmn_106" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority\n"
            "0,Topper,topper,Idle.m4v,0,show,\n"
            "2,Backglass,Idle,,0,show,\n",
            encoding="utf-8",
        )
        (p2_pup / "taf_l7" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            "2,Backglass,Backglass,mansion.mp4,0,show,,\"2,19.5,0,62,77\"\n"
            "5,backglass dmd,dmd,spider.mp4,0,ForceBack,,\"2,21,72.5,60,30\"\n"
            "19,PuP 19,,,0,off,,\n",
            encoding="utf-8",
        )
        (p2_pup / "taf_l7" / "playlists.pup").write_text(
            "ScreenNum,Folder,Des,AlphaSort,RestSeconds,Volume,Priority\n0,Backglass,,0,30,100,0\n",
            encoding="utf-8",
        )
        (p2_pup / "taf_l7" / "triggers.pup").write_text(
            "ID,Active,Descript,Trigger,ScreenNum,PlayList,PlayFile,Volume,Priority,Length,Counter,RestSeconds,Loop,Defaults\n"
            "1,1,Startup,D0,2,Backglass,mansion.mp4,,,,,,,0\n",
            encoding="utf-8",
        )
        (p2_media / "Menu" / "TAF.mp4").write_bytes(b"taf-menu-video")
        p2_args = build_parser().parse_args(
            [
                "--no-config",
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
                "--dmd-origin", "6400,0",
                "--source-vpx", str(p2_root / "Visual Pinball"),
                "--source-tables", str(p2_tables),
                "--source-vpinmame", str(p2_vpm),
                "--source-roms", str(p2_roms),
                "--source-popper-media", str(p2_media),
                "--source-pupvideos", str(p2_pup),
                "--dest-tables", str(p2_dest),
            ]
        )
        p2_cab = Cabinet.open(p2_args)
        assert p2_cab.pinup_topper_custompos == "5,12.29,4.63,76.04,33.8", p2_cab.pinup_topper_custompos
        p_btmn = analyze_table(p2_tables / "Batman.vpx", p2_cab, {})
        p_taf = analyze_table(p2_tables / "TAF.vpx", p2_cab, {})
        apply_share_policy([p_btmn, p_taf], move=False, hardlink=False)
        for tplan in (p_btmn, p_taf):
            for tr in tplan.transfers:
                execute_transfer(tr, dry_run=False)
        btmn_scr = (p2_dest / "Batman" / "pupvideos" / "btmn_106" / "screens.pup").read_text(encoding="utf-8")
        assert "5,12.29,4.63,76.04,33.8" in btmn_scr, btmn_scr
        assert (p2_dest / "Batman" / "pupvideos" / "btmn_106" / "displays.pup").is_file()
        assert read_ini_values(p2_dest / "Batman" / "Batman.ini").get("scoreview", {}).get("priority.pup") == "40"
        # Source 10.8 screens.pup was never modified
        assert "5,12.29" not in (p2_pup / "btmn_106" / "screens.pup").read_text(encoding="utf-8")

        taf_scr = (p2_dest / "TAF" / "pupvideos" / "taf_l7" / "screens.pup").read_text(encoding="utf-8")
        # Screen 5 is remapped onto Backglass (2,...), so FullDMD_VPX109 must go on Screen 1 (VPX 10.9's ScoreView fallback root)
        assert "1,FullDMD,FullDMD_VPX109,bg.mp4,1,ForceBack,," in taf_scr, taf_scr
        assert "19,FullDMD" not in taf_scr, taf_scr
        assert "2,21,72.5,60,30" in taf_scr  # existing Screen 5 on Backglass preserved
        assert (p2_dest / "TAF" / "pupvideos" / "taf_l7" / "FullDMD_VPX109" / "bg.mp4").read_bytes() == b"taf-menu-video"
        assert (p2_dest / "TAF" / "pupvideos" / "taf_l7" / "displays.pup").is_file()
        assert read_ini_values(p2_dest / "TAF" / "TAF.ini").get("scoreview", {}).get("priority.pup") == "40"

        # Auto-repair test: an old rc5/rc6 TAF_L7 with Screen 19 -> remapped Screen 5 is flagged and moved to Screen 1
        broken_taf_dir = p2_root / "broken_taf" / "TAF_Old" / "pupvideos" / "taf_l7"
        broken_taf_dir.mkdir(parents=True)
        (broken_taf_dir.parent.parent / "TAF_Old.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "taf_l7"\n'}})
        )
        (broken_taf_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "1,DMD,,,0,off,,\r\n"
            "2,Backglass,Backglass,mansion.mp4,0,show,,\"2,19.5,0,62,77\"\r\n"
            "5,backglass dmd,dmd,spider.mp4,0,ForceBack,,\"2,21,72.5,60,30\"\r\n"
            "19,FullDMD,FullDMD_VPX109,bg.mp4,1,ForceBack,,\"5,0,0,100,100\"\r\n",
            encoding="utf-8",
        )
        (broken_taf_dir / "FullDMD_VPX109").mkdir()
        (broken_taf_dir / "FullDMD_VPX109" / "bg.mp4").write_bytes(b"taf-menu-video")
        ps_broken = inspect_pup_screens(broken_taf_dir)
        assert ps_broken.has_injected_bg and ps_broken.injected_bg_invalid, ps_broken
        fixed_files, fixed_sn = patch_pup_pack_for_scoreview(
            broken_taf_dir, bg_video_filename="bg.mp4", cutout=(72, 588, 1776, 444)
        )
        assert fixed_sn == 1, fixed_sn
        fixed_scr = fixed_files["screens.pup"].decode("utf-8")
        assert "1,FullDMD,FullDMD_VPX109,bg.mp4,1,ForceBack,," in fixed_scr, fixed_scr
        assert "19,FullDMD" not in fixed_scr, fixed_scr
        assert "1,FullDMD_VPX109" in fixed_files["playlists.pup"].decode("utf-8")
        assert ",D0,1,FullDMD_VPX109,bg.mp4," in fixed_files["triggers.pup"].decode("utf-8")

        # When BOTH Screen 5 and Screen 1 are remapped onto Backglass, do not inject a broken child
        both_remap_dir = p2_root / "both_remap"
        both_remap_dir.mkdir()
        (both_remap_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "1,DMD,,,0,ForceOn,,\"2,33,1,34,16\"\r\n"
            "5,FullDMD,,,0,ForceBack,,\"2,0,0,100,100\"\r\n",
            encoding="utf-8",
        )
        _br_files, br_sn = patch_pup_pack_for_scoreview(
            both_remap_dir, bg_video_filename="bg.mp4", cutout=(72, 588, 1776, 444)
        )
        assert br_sn is None, br_sn
        # Rescan after execution detects both tables as already migrated (idempotent!)
        p_btmn_re = analyze_table(p2_tables / "Batman.vpx", p2_cab, {})
        p_taf_re = analyze_table(p2_tables / "TAF.vpx", p2_cab, {})
        already_m, partial_m = detect_existing_migrations([p_btmn_re, p_taf_re])
        assert already_m == {"Batman", "TAF"} and not partial_m, (already_m, partial_m)

        # Verify Type B 3-screen B2S auto-embeds <Displays><DMD Target="ScoreView"/></Displays> scaled to DMDImage
        b2s_png_hdr = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">IIBBBBB", 1929, 1028, 8, 2, 0, 0, 0)
            + b"\x00\x00\x00\x00"
        )
        b2s_b64 = base64.b64encode(b2s_png_hdr).decode("ascii")
        t24_vpx = p2_tables / "24Test.vpx"
        t24_vpx.write_bytes(build_compound_file({"GameStg": {"GameData": b'Const cGameName = "twenty4_150"'}}))
        (p2_roms / "twenty4_150.zip").write_bytes(b"zip")
        t24_b2s_src = p2_tables / "24Test.directb2s"
        t24_b2s_src.write_bytes(
            f'<DirectB2SData>\r\n  <Images>\r\n    <DMDImage Value="{b2s_b64}" />\r\n  </Images>\r\n</DirectB2SData>'.encode("utf-8")
        )
        (p2_media / "Menu" / "24Test.mp4").write_bytes(b"popper-hiscore-video")
        (p2_vpm / "DmdDevice.ini").write_text(
            "[virtualdmd]\nleft = 6472\ntop = 588\nwidth = 1776\nheight = 444\n"
            "[twenty4_150]\nvirtualdmd left = 6522\nvirtualdmd top = 339\nvirtualdmd width = 1692\nvirtualdmd height = 423\n",
            encoding="utf-8",
        )
        p2_cab2 = Cabinet.open(p2_args)
        p2_cab2.display_monitors = []
        p2_cab2.default_dmd_monitor = None
        p_t24 = analyze_table(t24_vpx, p2_cab2, {})
        # Must NOT hardlink patched .directb2s, must NOT generate Popper Menu FullDMD PuP-Pack
        apply_share_policy([p_t24], move=False, hardlink=True)
        b2s_copy_tr = next(tr for tr in p_t24.transfers if tr.kind == "directb2s_mutable")
        assert b2s_copy_tr.action == "COPY", b2s_copy_tr.action
        assert not any(tr.kind == "pup_fulldmd" for tr in p_t24.transfers)
        for tr in p_t24.transfers:
            execute_transfer(tr, dry_run=False)
        t24_dest_b2s = p2_dest / "24Test" / "24Test.directb2s"
        t24_b2s_txt = t24_dest_b2s.read_text(encoding="utf-8")
        assert '<DMD Target="ScoreView" X="123" Y="323" W="1700" H="403" Style="Neon Plasma" Dots="128,32"/>' in t24_b2s_txt, t24_b2s_txt
        assert "<Displays>" not in t24_b2s_src.read_text(encoding="utf-8")  # 10.8 source untouched!
        t24_ini_sv = read_ini_values(p2_dest / "24Test" / "24Test.ini").get("scoreview", {})
        assert t24_ini_sv.get("priority.b2s") == "40" and "scoreviewwidth" not in t24_ini_sv, t24_ini_sv
        # Rescan is idempotent -> Already Migrated!
        p_t24_re = analyze_table(t24_vpx, p2_cab2, {})
        already_24, partial_24 = detect_existing_migrations([p_t24_re])
        assert already_24 == {"24Test"} and not partial_24, (already_24, partial_24)

        # Verify *.b2s-overlay.json sidecar + reapply on new .directb2s + clean removal
        t24_sidecar = p2_dest / "24Test" / f"24Test{B2S_OVERLAY_SIDECAR_SUFFIX}"
        assert t24_sidecar.is_file(), t24_sidecar
        new_png_hdr = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">IIBBBBB", 1920, 1080, 8, 2, 0, 0, 0)
            + b"\x00\x00\x00\x00"
        )
        new_b2s_orig = (
            f'<DirectB2SData>\r\n  <Images>\r\n    <DMDImage Value="{base64.b64encode(new_png_hdr).decode("ascii")}" />\r\n  </Images>\r\n</DirectB2SData>'
        ).encode("utf-8")
        t24_dest_b2s.write_bytes(new_b2s_orig)
        re_res = manage_b2s_overlays(p2_dest, "reapply", dry_run=False)
        assert re_res["counts"]["applied"] == 1, re_res
        re_txt = t24_dest_b2s.read_text(encoding="utf-8")
        assert '<DMD Target="ScoreView" X="122" Y="339" W="1692" H="423" Style="Neon Plasma" Dots="128,32"/>' in re_txt, re_txt
        # Re-applying again skips because overlay is already present
        re_res2 = manage_b2s_overlays(p2_dest, "reapply", dry_run=False)
        assert re_res2["counts"]["already_present"] == 1, re_res2
        # Cleanly removes the exact migrator overlay and restores original bytes + removes sidecar
        rm_res = manage_b2s_overlays(p2_dest, "remove", dry_run=False)
        assert rm_res["counts"]["removed"] == 1, rm_res
        assert t24_dest_b2s.read_bytes() == new_b2s_orig, repr(t24_dest_b2s.read_bytes())
        assert not t24_sidecar.exists()

        # Verify native PuPDMD original tables (e.g. Blood Machines) skip displays.pup and clean up stale ones
        (p2_pup / "bloodmach").mkdir(parents=True, exist_ok=True)
        (p2_pup / "bloodmach" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\n"
            "1,DMD,,,0,ForceOn,,\"5,0,0,100,100\"\n"
            "5,overlay,PuPOverlays,Reset.png,0,show,,\n",
            encoding="utf-8",
        )
        bm_vpx = p2_tables / "BloodTest.vpx"
        bm_vpx.write_bytes(
            build_compound_file(
                {
                    "GameStg": {
                        "GameData": (
                            b'Const cGameName = "bloodmach"\n'
                            b'Const HasPuP = true\n'
                            b'dim PuPDMDDriverType: PuPDMDDriverType = 2\n'
                            b'PuPlayer.LabelNew 1, "Score"\n'
                        )
                    }
                }
            )
        )
        p2_cab3 = Cabinet.open(p2_args)
        p_bm = analyze_table(bm_vpx, p2_cab3, {})
        assert not any(tr.kind == "pup_displays" for tr in p_bm.transfers), p_bm.transfers
        for tr in p_bm.transfers:
            execute_transfer(tr, dry_run=False)
        bm_disp = p2_dest / "BloodTest" / "pupvideos" / "bloodmach" / "displays.pup"
        assert not bm_disp.exists()
        assert read_ini_values(p2_dest / "BloodTest" / "BloodTest.ini").get("scoreview", {}).get("priority.pup") == "40"
        # Simulate stale rc5 displays.pup from an earlier run -> protected when force_dmd_ini=False,
        # and scheduled REMOVE when force_dmd_ini=True
        bm_disp.write_text(render_pup_displays_json((72, 588, 1776, 444)), encoding="utf-8")
        p_bm_prot = analyze_table(bm_vpx, p2_cab3, {})
        assert not any(tr.kind == "pup_displays_cleanup" for tr in p_bm_prot.transfers), p_bm_prot.transfers
        p2_cab3.force_dmd_ini = True
        p_bm2 = analyze_table(bm_vpx, p2_cab3, {})
        rm_disp_trs = [tr for tr in p_bm2.transfers if tr.kind == "pup_displays_cleanup" and tr.action == "REMOVE"]
        assert len(rm_disp_trs) == 1, p_bm2.transfers
        assert execute_transfer(rm_disp_trs[0], dry_run=False) == "removed"
        assert not bm_disp.exists()

        # Regression: secondary INI section (e.g. [Plugin.PinMAME] Cheat=1) must NOT downgrade
        # a prior forced [ScoreView] UPDATE back to CREATE when force_dmd_ini=False (Godzilla bug)
        t24_ini_path = p2_dest / "24Test" / "24Test.ini"
        t24_ini_path.write_text(
            "[ScoreView]\nScoreViewWidth = 1692\nScoreViewHeight = 423\n\n[Plugin.PinMAME]\nCheat = 1\n",
            encoding="utf-8",
        )
        t24_dest_vpx = p2_dest / "24Test" / "24Test.vpx"
        t24_vpx_bak = t24_dest_vpx.with_suffix(".vpx.bak")
        t24_dest_vpx.rename(t24_vpx_bak)
        p2_cab2.force_dmd_ini = False
        p2_cab2.vpm_rom_registry = {"twenty4_150": VpmRegistryOverride(rom="twenty4_150", cheat=True)}
        p_t24_cheat = analyze_table(t24_vpx, p2_cab2, {})
        t24_vpx_bak.rename(t24_dest_vpx)
        t24_ini_tr = next(tr for tr in p_t24_cheat.transfers if tr.kind == "ini")
        assert t24_ini_tr.action == "UPDATE", t24_ini_tr
        assert execute_transfer(t24_ini_tr, dry_run=False) == "updated"
        t24_ini_after = read_ini_values(t24_ini_path)
        assert t24_ini_after.get("scoreview", {}).get("priority.b2s") == "40", t24_ini_after
        assert "scoreviewwidth" not in t24_ini_after.get("scoreview", {}), t24_ini_after
        assert t24_ini_after.get("plugin.pinmame", {}).get("cheat") == "1", t24_ini_after

        # Regression: PuP-Pack ScoreView clears stale windowed ScoreView geometry when force_dmd_ini=True (Scared Stiff)
        bm_ini_path = p2_dest / "BloodTest" / "BloodTest.ini"
        bm_ini_path.write_text(
            "[ScoreView]\nScoreViewWndX = 269\nScoreViewWndY = 815\nScoreViewWidth = 1385\nScoreViewHeight = 269\nPriority.PUP = 40\n",
            encoding="utf-8",
        )
        p2_cab3.force_dmd_ini = True
        p_bm_stale = analyze_table(bm_vpx, p2_cab3, {})
        bm_ini_tr = next(tr for tr in p_bm_stale.transfers if tr.kind == "ini")
        assert bm_ini_tr.action == "UPDATE", bm_ini_tr
        assert execute_transfer(bm_ini_tr, dry_run=False) == "updated"
        bm_sv_after = read_ini_values(bm_ini_path).get("scoreview", {})
        assert bm_sv_after.get("priority.pup") == "40" and "scoreviewwidth" not in bm_sv_after, bm_sv_after

        # Manage 10.9 direct post-retirement / new-table workflow (zero 10.8 dependency!)
        m109_root = p2_dest.parent / "manage109_dest"
        # Table A: Retired table with FullDMD video in medias/(ScoreView) -> switch pup-video -> none -> pup-video
        ta_dir = m109_root / "AFM_Direct"
        (ta_dir / "medias").mkdir(parents=True)
        (ta_dir / "AFM_Direct.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "afm_113b"\nLoadVPM "01560000", "WPC.VBS", 3.26\n'}})
        )
        (ta_dir / "medias" / "(ScoreView) AFM_Direct.mp4").write_bytes(b"MP4VIDEO")
        # Table B: Brand-new 3-screen B2S table dropped straight into 10.9 (no sidecar yet)
        tb_dir = m109_root / "New3ScreenB2S"
        tb_dir.mkdir(parents=True)
        (tb_dir / "New3ScreenB2S.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "tw24_150"\nLoadVPM "01560000", "SAM.VBS", 3.26\n'}})
        )
        # Minimal valid 1920x1080 PNG header inside <DMDImage Value="..."/>
        png_1920 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            + (1920).to_bytes(4, "big")
            + (1080).to_bytes(4, "big")
            + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00"
        )
        tb_b2s = tb_dir / "New3ScreenB2S.directb2s"
        tb_b2s.write_bytes(
            b"<DirectB2SData><Images><DMDImage Value=\""
            + base64.b64encode(png_1920)
            + b"\"/></Images></DirectB2SData>"
        )

        mctx = build_manage109_context(m109_root)
        mscanned = scan_109_tables(m109_root, mctx)
        by_stem = {t.stem: t for t in mscanned}
        assert by_stem["AFM_Direct"].scoreview_mode == "plain", by_stem["AFM_Direct"]
        assert by_stem["New3ScreenB2S"].b2s_overlay_state == "eligible", by_stem["New3ScreenB2S"]
        assert by_stem["New3ScreenB2S"].needs_attention is True

        # Apply Animated Video + 3-screen B2S overlay directly in 10.9
        m_plans = plan_109_display_actions(mscanned, mctx, fulldmd_mode="pup-video")
        m_exec = execute_109_plans(m_plans, dry_run=False)
        assert m_exec["counts"]["failed"] == 0, m_exec
        assert (ta_dir / "pupvideos" / "afm_113b" / FULLDMD_PUP_MARKER).is_file()
        assert (ta_dir / "pupvideos" / "afm_113b" / "displays.pup").is_file()
        assert (tb_dir / f"New3ScreenB2S{B2S_OVERLAY_SIDECAR_SUFFIX}").is_file()
        assert b'Target="ScoreView"' in tb_b2s.read_bytes()

        # Re-scan confirms both upgraded cleanly
        mscanned2 = scan_109_tables(m109_root, mctx)
        by_stem2 = {t.stem: t for t in mscanned2}
        assert by_stem2["AFM_Direct"].scoreview_mode == "pup-video", by_stem2["AFM_Direct"]
        assert by_stem2["New3ScreenB2S"].scoreview_mode == "b2s-overlay", by_stem2["New3ScreenB2S"]

        # Switch AFM_Direct to Off -> removes generated FullDMD PuP-Pack and clears Priority.PUP
        m_off = execute_109_plans(
            plan_109_display_actions(mscanned2, mctx, fulldmd_mode="none", stems=["AFM_Direct"]),
            dry_run=False,
        )
        assert m_off["counts"]["failed"] == 0 and not (ta_dir / "pupvideos" / "afm_113b").exists(), m_off
        assert "priority.pup" not in read_ini_values(ta_dir / "AFM_Direct.ini").get("scoreview", {})

        # Remove & re-apply 3-screen B2S overlay via manage_109_b2s_overlays_action
        rm_ov = manage_109_b2s_overlays_action(m109_root, "remove", ctx=mctx, stems=["New3ScreenB2S"], dry_run=False)
        assert rm_ov["counts"]["removed"] == 1 and b'Target="ScoreView"' not in tb_b2s.read_bytes(), rm_ov
        re_ov = manage_109_b2s_overlays_action(m109_root, "reapply", ctx=mctx, stems=["New3ScreenB2S"], dry_run=False)
        assert re_ov["counts"]["applied"] == 1 and b'Target="ScoreView"' in tb_b2s.read_bytes(), re_ov

        # CLI --switch-fulldmd dry-run + execute smoke test
        cli_rc = run(
            build_parser().parse_args(
                ["--dest-tables", str(m109_root), "--switch-fulldmd", "pup-video", "--only", "AFM_Direct", "--execute"]
            )
        )
        assert cli_rc == 0 and (ta_dir / "pupvideos" / "afm_113b" / FULLDMD_PUP_MARKER).is_file()

        # Encrypted .pac conversion via isolated GPL-3.0 subprocess (synthetic dummy key only)
        pac_conv = find_pac_converter()
        assert pac_conv is not None and pac_conv.is_file()
        st_proc = subprocess.run([sys.executable, str(pac_conv), "--selftest"], capture_output=True, text=True)
        assert st_proc.returncode == 0, st_proc.stderr

        dummy_key = "00112233445566778899aabbccddeeff"
        assert validate_pac_key("0x00112233-4455-6677-8899-AABBCCDDEEFF") == dummy_key
        dmd_key_ini = m109_root.parent / "DmdDevice_key_test.ini"
        dmd_key_ini.write_text(f"[vni]\nvni.key = {dummy_key}\n", encoding="utf-8")
        assert load_vni_key_from_dmddevice(dmd_key_ini) == dummy_key
        rk, rsrc = resolve_pac_key(None, dmd_ini=dmd_key_ini)
        assert rk == dummy_key and rsrc == "DmdDevice.ini"

        # Standalone vni.key (plain hex, key=value, raw 16-byte binary) & pac2vni.ini auto-detection
        key_dir_txt = m109_root.parent / "key_dir_txt"
        key_dir_txt.mkdir()
        (key_dir_txt / "vni.key").write_text(f"# comment\n{dummy_key.upper()}\n", encoding="utf-8")
        assert load_pac_key_from_file(key_dir_txt / "vni.key") == dummy_key
        rk2, rsrc2 = resolve_pac_key(None, extra_search_dirs=(key_dir_txt,))
        assert rk2 == dummy_key and rsrc2 == "vni.key", (rk2, rsrc2)

        key_dir_bin = m109_root.parent / "key_dir_bin"
        key_dir_bin.mkdir()
        (key_dir_bin / "vni.key").write_bytes(bytes.fromhex(dummy_key))
        assert load_pac_key_from_file(key_dir_bin / "vni.key") == dummy_key

        key_dir_ini = m109_root.parent / "key_dir_ini"
        key_dir_ini.mkdir()
        (key_dir_ini / "pac2vni.ini").write_text(f"[pac2vni]\nvni.key = {dummy_key}\n", encoding="utf-8")
        rk3, rsrc3 = resolve_pac_key(None, extra_search_dirs=(key_dir_ini,))
        assert rk3 == dummy_key and rsrc3 == "pac2vni.ini", (rk3, rsrc3)

        # 1) Migrate flow with --pac-key converts 10.8 altcolor/<rom>/pin2dmd.pac -> 10.9 vni/<rom>/<rom>.pal+.vni
        pac_src_root = m109_root.parent / "pac_mig_src"
        pac_src_tables = pac_src_root / "Tables"
        pac_src_alt = pac_src_root / "VPinMAME" / "altcolor" / "gw_l5"
        pac_dest_tables = m109_root.parent / "pac_mig_dest" / "Tables"
        pac_src_tables.mkdir(parents=True)
        pac_src_alt.mkdir(parents=True)
        (pac_src_tables / "Getaway.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "gw_l5"\n'}})
        )
        synth_env = dict(os.environ, VNI_KEY=dummy_key)
        enc_proc = subprocess.run(
            [sys.executable, str(pac_conv), "--encode-synthetic-test", str(pac_src_alt / "pin2dmd.pac"), "--version", "2"],
            env=synth_env,
            capture_output=True,
            text=True,
        )
        assert enc_proc.returncode == 0, enc_proc.stderr
        pac_args = build_parser().parse_args(
            [
                "--source-vpx", str(pac_src_root),
                "--source-tables", str(pac_src_tables),
                "--source-vpinmame", str(pac_src_root / "VPinMAME"),
                "--dest-tables", str(pac_dest_tables),
                "--no-media",
                "--pac-key", dummy_key,
            ]
        )
        pac_cab = Cabinet.open(pac_args)
        pac_plan = analyze_table(pac_src_tables / "Getaway.vpx", pac_cab, {})
        pac_trs = [tr for tr in pac_plan.transfers if tr.kind == "pac_convert"]
        assert len(pac_trs) == 1, pac_plan.transfers
        assert not any(classify_warning(w) == "action" and ".pac" in w for w in pac_plan.warnings), pac_plan.warnings
        pac_html_path = m109_root.parent / "pac_report_check.html"
        write_html_report([pac_plan], pac_html_path, True, compute_size_estimates([pac_plan]))
        pac_html = pac_html_path.read_text(encoding="utf-8")
        assert ".pac Colorization (1)" in pac_html, "Option B: .pac pill includes planned .pac conversions"
        assert '<div class="num">0</div><div class="lbl">.pac Warnings</div>' in pac_html
        assert execute_transfer(pac_trs[0], dry_run=False, pac_key=pac_cab.pac_key) == "created"
        assert (pac_dest_tables / "Getaway" / "vni" / "gw_l5" / "gw_l5.pal").is_file()
        assert (pac_dest_tables / "Getaway" / "vni" / "gw_l5" / "gw_l5.vni").is_file()
        assert not (pac_dest_tables / "Getaway" / "vni" / "gw_l5" / "gw_l5.pac").exists()

        # 2) Manage 10.9 in-place .pac detection + conversion + cleanup
        m109_vni_dir = ta_dir / "vni" / "afm_113b"
        m109_vni_dir.mkdir(parents=True, exist_ok=True)
        enc2 = subprocess.run(
            [sys.executable, str(pac_conv), "--encode-synthetic-test", str(m109_vni_dir / "afm_113b.pac"), "--version", "1"],
            env=synth_env,
            capture_output=True,
            text=True,
        )
        assert enc2.returncode == 0, enc2.stderr
        mscanned_pac = {t.stem: t for t in scan_109_tables(m109_root, mctx)}
        assert mscanned_pac["AFM_Direct"].has_pac_only is True
        pac_res = manage_109_convert_pac_action(
            m109_root, dummy_key, stems=["AFM_Direct"], remove_pac=True, dry_run=False
        )
        assert pac_res["counts"]["created"] == 1 and pac_res["counts"]["removed"] == 1 and pac_res["counts"]["failed"] == 0, pac_res
        assert (m109_vni_dir / "afm_113b.pal").is_file() and (m109_vni_dir / "afm_113b.vni").is_file()
        assert not (m109_vni_dir / "afm_113b.pac").exists()

        # 3) Ensure pac_key is never written into migration_state.json
        save_last_scan_options(m109_root, {"mode": "copy", "pac_key": dummy_key})
        assert dummy_key not in migration_state_path(m109_root).read_text(encoding="utf-8")

        # 4) Windows 260-char path-length check + short temp sibling filenames
        long_file = Path("C:/VisualPinball109/Tables/Some Very Long Pinball Table Name (Manufacturer 2026)/pupvideos/pack/VeryLongSubfolderName/A_Very_Long_Media_Filename_That_Exceeds_Windows_Limit.mp4")
        tmp_sib = _temp_sibling_path(long_file)
        assert len(tmp_sib.name) == 14 and tmp_sib.name.startswith("._vpx_"), tmp_sib
        assert len(str(tmp_sib)) < len(str(long_file))

        # Direct transfer exceeding 260 chars + directory transfer with nested long file
        deep_dir_src = m109_root.parent / "deep_pup_src"
        (deep_dir_src / ("sub_" * 15)).mkdir(parents=True, exist_ok=True)
        nested_long_file = deep_dir_src / ("sub_" * 15) / ("video_" * 12 + ".mp4")
        nested_long_file.write_bytes(b"mp4")
        lp_dest_root = m109_root.parent / ("Table_" + "X" * 90)
        lp_plan = TablePlan(stem="LongPathTable", vpx=Path("LongPathTable.vpx"), dest_dir=lp_dest_root)
        lp_plan.transfers.append(Transfer("COPY", deep_dir_src, lp_dest_root / "pupvideos" / "deep_pup_src", "pup"))
        lp_plan.transfers.append(Transfer("COPY", None, lp_dest_root / ("A" * 200 + ".vpx"), "vpx"))
        lp_cnt, lp_max, lp_rel = check_plan_path_lengths(lp_plan)
        assert lp_cnt == 2 and lp_max >= WINDOWS_MAX_PATH and lp_rel, (lp_cnt, lp_max, lp_rel)
        lp_warn = format_path_length_warning(lp_cnt, lp_max, lp_rel)
        assert classify_warning(lp_warn) == "action", lp_warn

        # Short filename in a deep dir where the 14-char temp sibling crosses 260
        short_in_deep = Path("C:/" + ("d" * 245) + "/a.b")
        lp_plan2 = TablePlan(stem="DeepDir", vpx=Path("DeepDir.vpx"), dest_dir=short_in_deep.parent)
        lp_plan2.transfers.append(Transfer("COPY", None, short_in_deep, "vpx"))
        lp_cnt2, lp_max2, _ = check_plan_path_lengths(lp_plan2)
        assert lp_cnt2 == 1 and lp_max2 >= WINDOWS_MAX_PATH, (lp_cnt2, lp_max2)

        # Manage 10.9 tree path-length check flags offending files
        tree_cnt, tree_max, _ = check_tree_path_lengths(deep_dir_src, max_path=60, max_dir_path=50)
        assert tree_cnt == 1 and tree_max >= 60, (tree_cnt, tree_max)

        # 5) Issue #2 regression tests: [exclude] vs include_tests + interactive wizard INI load/save
        iss2_root = m109_root.parent / "issue2_test"
        iss2_tables = iss2_root / "Tables"
        iss2_dest = iss2_root / "dest109" / "Tables"
        iss2_tables.mkdir(parents=True)
        for nm in ("GoodTable", "PopperIgnored", "JunkExcluded"):
            (iss2_tables / f"{nm}.vpx").write_bytes(
                build_compound_file({"GameStg": {"GameData": b'Const cGameName = "afm_113b"\n'}})
            )
        iss2_ini = iss2_root / "migrate_vpx109.ini"
        iss2_ini.write_text(
            f"[paths]\nsource_vpx = {iss2_root}\nsource_tables = {iss2_tables}\ndest_tables = {iss2_dest}\n\n"
            "[options]\nmode = copy\ninclude_tests = true\nrecursive = true\nfulldmd_mode = pup-video\n\n"
            "[exclude]\nJunkExcluded = true\n\n"
            "[rom_overrides]\nGoodTable = custom_rom\n",
            encoding="utf-8",
        )
        iss2_cfg = load_config_ini(iss2_ini)
        iss2_args = build_parser().parse_args(["--config", str(iss2_ini)])
        apply_config_to_args(iss2_args, iss2_cfg, set())
        iss2_layout = layout_for(iss2_args)
        assert "junkexcluded" in iss2_layout.exclude_stems
        iss2_cab = Cabinet.open(iss2_args)
        # Bug 4: include_tests=True includes PopperIgnored, yet STILL excludes JunkExcluded
        kept_inc, skipped_inc = discover_tables(
            iss2_cab,
            include_tests=True,
            skip_stems={"popperignored"},
            exclude_stems=iss2_layout.exclude_stems,
        )
        assert [p.stem for p in kept_inc] == ["GoodTable", "PopperIgnored"], kept_inc
        assert skipped_inc == 1
        kept_def, skipped_def = discover_tables(
            iss2_cab,
            include_tests=False,
            skip_stems={"popperignored"},
            exclude_stems=iss2_layout.exclude_stems,
        )
        assert [p.stem for p in kept_def] == ["GoodTable"], kept_def
        assert skipped_def == 2

        # Bug 2 & Bug 3: run_interactive loads include_tests + [exclude] and preserves them when saving
        import io as _io
        wiz_args = build_parser().parse_args(["--config", str(iss2_ini)])
        old_stdin = sys.stdin
        try:
            # Answers: load=y, edit="", dest="", mode="", media="", dmd="", nix="", save=y, action=5(exit)
            sys.stdin = _io.StringIO("y\n\n\n\n\n\n\ny\n5\n")
            assert run_interactive(wiz_args) == 0
        finally:
            sys.stdin = old_stdin
        assert wiz_args.include_tests is True and wiz_args.recursive is True
        reloaded_cfg = load_config_ini(iss2_ini)
        assert reloaded_cfg.options.get("include_tests") is True
        assert reloaded_cfg.options.get("recursive") is True
        assert "junkexcluded" in reloaded_cfg.exclude
        assert reloaded_cfg.exclude_entries == ["JunkExcluded"], reloaded_cfg.exclude_entries
        assert reloaded_cfg.rom_overrides.get("goodtable") == "custom_rom"

        # 6) ScoreView priority symmetry (Priority.Nixie=40), stale migrator .nix cleanup,
        #    popup/empty-bg PuP detection, and static PNG vs animated video PuP-Pack handling
        sv_root = m109_root.parent / "sv_pup_nix_test"
        sv_vpx = sv_root / "vpx108"
        sv_tables = sv_vpx / "Tables"
        sv_roms = sv_vpx / "VPinMAME" / "roms"
        sv_pups = sv_root / "PUPVideos"
        sv_media = sv_root / "POPMedia"
        sv_dest = sv_root / "dest109" / "Tables"
        for p in (sv_tables, sv_roms, sv_pups, sv_media / "Menu", sv_dest):
            p.mkdir(parents=True, exist_ok=True)

        # 6a. inspect_pup_screens detects Screen 5 ForcePop and empty 'show' packs as popup-only
        fp5_dir = sv_pups / "fp5_rom"
        fp5_dir.mkdir()
        (fp5_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            "5,FullDMD,,,0,ForcePop,,\r\n",
            encoding="utf-8",
        )
        assert inspect_pup_screens(fp5_dir).scoreview_is_popup_only is True

        voodoo_dir = sv_pups / "voodoo_rom"
        voodoo_dir.mkdir()
        (voodoo_dir / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "0,Topper,topper,,0,off,,\r\n"
            "1,DMD,,,0,show,,\r\n",
            encoding="utf-8",
        )
        assert inspect_pup_screens(voodoo_dir).scoreview_is_popup_only is True

        # 6b. Pure backglass-only PuP-Pack (TAF-like) with leftover legacy dual-mode .nix
        taf_pup = sv_pups / "taf_bg"
        taf_pup.mkdir()
        (taf_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            "5,FullDMD,,,0,off,,\r\n",
            encoding="utf-8",
        )
        (sv_tables / "TafTest.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "taf_bg"\n'}})
        )
        (sv_roms / "taf_bg.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (sv_media / "Menu" / "TafTest.mp4").write_bytes(b"fake-mp4-video")
        # Seed a stale legacy dual-mode .nix in 10.9 destination (simulating an older migration run)
        taf_dest_dir = sv_dest / "TafTest"
        taf_dest_dir.mkdir(parents=True)
        stale_nix = taf_dest_dir / "TafTest.nix"
        stale_nix.write_text(
            "# Dual-mode FullDMD layout for TafTest (generated by vpx109-migrator)\n- ScoreView\n",
            encoding="utf-8",
        )
        # Also create a table with a user-authored custom .nix (must NOT be auto-removed)
        custom_pup = sv_pups / "cust_bg"
        custom_pup.mkdir()
        (custom_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            "5,FullDMD,,,0,off,,\r\n",
            encoding="utf-8",
        )
        (sv_tables / "CustomNix.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "cust_bg"\n'}})
        )
        (sv_roms / "cust_bg.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (sv_media / "Menu" / "CustomNix.mp4").write_bytes(b"fake-mp4-video")
        (sv_dest / "CustomNix").mkdir(parents=True)
        user_nix = sv_dest / "CustomNix" / "CustomNix.nix"
        user_nix.write_text("# My hand-crafted Quixie VPMU layout\n- ScoreView\n", encoding="utf-8")

        sv_args_vid = build_parser().parse_args(
            [
                "--no-config",
                "--source-vpx", str(sv_vpx),
                "--source-tables", str(sv_tables),
                "--source-vpinmame", str(sv_vpx / "VPinMAME"),
                "--source-roms", str(sv_roms),
                "--source-pup", str(sv_pups),
                "--source-popper-media", str(sv_media),
                "--dest-tables", str(sv_dest),
                "--fulldmd-mode", "pup-video",
                "--dmd-origin", "6400,0",
            ]
        )
        sv_cab_vid = Cabinet.open(sv_args_vid)
        p_taf = analyze_table(sv_tables / "TafTest.vpx", sv_cab_vid, {})
        for tr in p_taf.transfers:
            execute_transfer(tr, dry_run=False)
        # Stale migrator .nix was automatically removed and FullDMD_VPX109/bg.mp4 injected
        assert not stale_nix.exists(), "Stale migrator .nix should be removed when PuP takes ScoreView"
        assert (taf_dest_dir / "pupvideos" / "taf_bg" / "FullDMD_VPX109" / "bg.mp4").is_file()
        assert "Priority.PUP = 40" in (taf_dest_dir / "TafTest.ini").read_text(encoding="utf-8")
        # User-authored custom .nix is preserved
        p_cust = analyze_table(sv_tables / "CustomNix.vpx", sv_cab_vid, {})
        for tr in p_cust.transfers:
            execute_transfer(tr, dry_run=False)
        assert user_nix.is_file(), "User-authored custom .nix must not be deleted"

        # 6c. In Manage 10.9, pure backglass-only PuP-Pack shows as 'pup-video' and switches cleanly to 'nix'
        #     with Priority.Nixie = 40, deleting Priority.PUP, unpatching FullDMD_VPX109, and preserving bg.mp4
        (taf_dest_dir / "medias").mkdir(exist_ok=True)
        (taf_dest_dir / "medias" / "(Nixie) TafTest.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        m_ctx_sv = build_manage109_context(sv_dest, dmd_origin=(6400, 0))
        scanned_sv = scan_109_tables(sv_dest, m_ctx_sv)
        taf_st = next(t for t in scanned_sv if t.stem == "TafTest")
        assert taf_st.scoreview_mode == "pup-video", taf_st.scoreview_mode
        # Remove medias/(ScoreView) first so preservation from FullDMD_VPX109 is tested too
        for f in (taf_dest_dir / "medias").iterdir():
            if f.name.lower().startswith("(scoreview)"):
                f.unlink()
        scanned_sv2 = scan_109_tables(sv_dest, m_ctx_sv)
        taf_st2 = next(t for t in scanned_sv2 if t.stem == "TafTest")
        assert taf_st2.bg_media_source == "fulldmd-pup", taf_st2.bg_media_source
        # Switch to Static PNG (.nix) using existing (Nixie) png
        taf_st2.bg_media = taf_dest_dir / "medias" / "(Nixie) TafTest.png"
        taf_st2.bg_media_kind = "image"
        taf_st2.bg_media_source = "table-medias"
        nix_plans = plan_109_display_actions([taf_st2], m_ctx_sv, fulldmd_mode="nix", stems=["TafTest"])
        assert nix_plans, "Expected Manage 10.9 plan to switch pure backglass PuP-Pack to .nix"
        for pl in nix_plans:
            for tr in pl.transfers:
                execute_transfer(tr, dry_run=False)
        assert (taf_dest_dir / "TafTest.nix").is_file()
        assert not (taf_dest_dir / "pupvideos" / "taf_bg" / "FullDMD_VPX109").exists()
        assert not (taf_dest_dir / "pupvideos" / "taf_bg" / "displays.pup").exists()
        taf_ini_after_nix = (taf_dest_dir / "TafTest.ini").read_text(encoding="utf-8")
        assert "Priority.Nixie = 40" in taf_ini_after_nix, taf_ini_after_nix
        assert "Priority.PUP" not in taf_ini_after_nix, taf_ini_after_nix
        assert not inspect_pup_screens(taf_dest_dir / "pupvideos" / "taf_bg").has_injected_bg

        # 6d. Virtual-Topper PuP-Pack in Static PNG mode injects static bg.png (Loopit=0) inside PuP-Pack
        #     so Topper stays visible (Priority.PUP=40, no .nix), and updates in-place when swapping bg.mp4 <-> bg.png
        top_pup = sv_dest / "TopperPup" / "pupvideos" / "top_rom"
        top_pup.mkdir(parents=True)
        (sv_dest / "TopperPup" / "TopperPup.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "top_rom"\n'}})
        )
        (top_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "0,Topper,Topper,,1,ForceBack,,\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            "5,FullDMD,,,0,off,,\r\n",
            encoding="utf-8",
        )
        (sv_dest / "TopperPup" / "medias").mkdir()
        (sv_dest / "TopperPup" / "medias" / "(ScoreView) TopperPup.png").write_bytes(b"\x89PNG\r\n\x1a\nstatic")
        m_ctx_top = build_manage109_context(sv_dest, dmd_origin=(6400, 0))
        m_ctx_top.topper_on_sv = "5,10,2,80,35"
        top_scanned = scan_109_tables(sv_dest, m_ctx_top)
        top_st = next(t for t in top_scanned if t.stem == "TopperPup")
        assert top_st.scoreview_mode == "pup-real" and top_st.needs_attention is True
        top_plans = plan_109_display_actions([top_st], m_ctx_top, fulldmd_mode="nix", stems=["TopperPup"])
        assert top_plans
        for pl in top_plans:
            for tr in pl.transfers:
                execute_transfer(tr, dry_run=False)
        assert (top_pup / "FullDMD_VPX109" / "bg.png").is_file()
        assert not (sv_dest / "TopperPup" / "TopperPup.nix").exists()
        top_screens_txt = (top_pup / "screens.pup").read_text(encoding="utf-8")
        assert "5,FullDMD,FullDMD_VPX109,bg.png,0,ForceBack,," in top_screens_txt, top_screens_txt
        assert "Priority.PUP = 40" in (sv_dest / "TopperPup" / "TopperPup.ini").read_text(encoding="utf-8")
        # Swapping to bg.mp4 updates the existing FullDMD_VPX109 row in-place (no duplicate rows) and removes bg.png
        (sv_dest / "TopperPup" / "medias" / "(ScoreView) TopperPup.mp4").write_bytes(b"mp4-bytes")
        top_st_v = next(t for t in scan_109_tables(sv_dest, m_ctx_top) if t.stem == "TopperPup")
        top_plans_v = plan_109_display_actions([top_st_v], m_ctx_top, fulldmd_mode="pup-video", stems=["TopperPup"])
        for pl in top_plans_v:
            for tr in pl.transfers:
                execute_transfer(tr, dry_run=False)
        assert (top_pup / "FullDMD_VPX109" / "bg.mp4").is_file()
        assert not (top_pup / "FullDMD_VPX109" / "bg.png").exists()
        top_trigs_txt = (top_pup / "triggers.pup").read_text(encoding="utf-8")
        assert top_trigs_txt.count("FullDMD_VPX109") == 1, top_trigs_txt

        # 7) bttf_a27-style auto-fix (Screen 5 remapped to Backglass with child Screen 13 -> Screen 5)
        bttf_dest = sv_dest / "BttfAutoFix"
        bttf_pup = bttf_dest / "pupvideos" / "bttf_a27"
        bttf_pup.mkdir(parents=True)
        (bttf_dest / "BttfAutoFix.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "bttf_a27"\n'}})
        )
        (bttf_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "1,DMD,,,0,off,,\r\n"
            "2,Backglass,BackToGlass,,0,show,,\"2,6,9,89,75\"\r\n"
            "5,Overlay,PuPOverlays,OVERSTART.png,0,ForcePop,,\"2,0,0,100,100\"\r\n"
            "13,FullDmds,FullDmds,delorean.mp4,0,show,,\"5,0,0,100,100\"\r\n",
            encoding="utf-8",
        )
        ps_bttf = inspect_pup_screens(bttf_pup)
        assert not ps_bttf.custompos_issue and ps_bttf.retarget_s5_children_to_s1 == [13], ps_bttf
        assert ps_bttf.has_active_scoreview and ps_bttf.scoreview_screen_num == 1
        bttf_ctx = build_manage109_context(sv_dest, dmd_origin=(6400, 0))
        bttf_scanned = scan_109_tables(sv_dest, bttf_ctx, only=["BttfAutoFix"])
        assert bttf_scanned[0].needs_attention and "remapped Screen 5" in bttf_scanned[0].attention_reason
        bttf_plans = plan_109_display_actions(bttf_scanned, bttf_ctx, fulldmd_mode="pup-video", stems=["BttfAutoFix"])
        for pl in bttf_plans:
            for tr in pl.transfers:
                execute_transfer(tr, dry_run=False)
        bttf_scr_fixed = (bttf_pup / "screens.pup").read_text(encoding="utf-8")
        assert "\"1,0,0,100,100\"" in bttf_scr_fixed and "\"2,0,0,100,100\"" in bttf_scr_fixed, bttf_scr_fixed
        assert (bttf_pup / "displays.pup").is_file()
        assert not inspect_pup_screens(bttf_pup).retarget_s5_children_to_s1

        # 8) Manage 10.9 DMD position targets, cabinet presets, and independent PuP vs B2S updates
        # Add a full-frame 800x300 3-screen .directb2s onto BttfAutoFix (PuP + B2S table like TAF_L7)
        b2s_800x300_hdr = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">IIBBBBB", 800, 300, 8, 2, 0, 0, 0)
            + b"\x00\x00\x00\x00"
        )
        (bttf_dest / "BttfAutoFix.directb2s").write_text(
            f'<DirectB2SData><Images><DMDImage Value="{base64.b64encode(b2s_800x300_hdr).decode("ascii")}"/></Images></DirectB2SData>\n',
            encoding="utf-8",
        )
        all_sv = scan_109_tables(sv_dest, bttf_ctx)
        bttf_st = next(t for t in all_sv if t.stem == "BttfAutoFix")
        assert "pup" in bttf_st.dmd_targets and "b2s" in bttf_st.dmd_targets and "nix" not in bttf_st.dmd_targets, bttf_st.dmd_targets
        assert bttf_st.dmd_targets["b2s"]["is_pup_fallback"] is True
        assert bttf_st.dmd_targets["b2s"]["canvas"] == [800, 300]
        taf_st_cur = next(t for t in all_sv if t.stem == "TafTest")
        assert "nix" in taf_st_cur.dmd_targets and "b2s" not in taf_st_cur.dmd_targets, taf_st_cur.dmd_targets
        presets = collect_cabinet_dmd_presets(all_sv, bttf_ctx)
        assert presets["detected_scoreview"] and presets["builtin_b2s"] and presets["builtin_scoreview"], presets

        # Update B2S DMD position on PuP+B2S table: embeds <DMD Target="ScoreView"> without clobbering Priority.PUP or displays.pup
        orig_pup_disp = (bttf_pup / "displays.pup").read_text(encoding="utf-8")
        res_b2s_pos = manage_109_update_dmd_position_action(
            sv_dest, bttf_ctx, "BttfAutoFix", "b2s", (160, 84, 480, 132), dry_run=False
        )
        assert res_b2s_pos["counts"]["failed"] == 0
        bttf_b2s_txt = (bttf_dest / "BttfAutoFix.directb2s").read_text(encoding="utf-8")
        assert 'X="160" Y="84" W="480" H="132"' in bttf_b2s_txt, bttf_b2s_txt
        assert (bttf_pup / "displays.pup").read_text(encoding="utf-8") == orig_pup_disp
        assert "Priority.PUP = 40" in (bttf_dest / "BttfAutoFix.ini").read_text(encoding="utf-8")

        # Update .nix DMD position on TafTest
        res_nix_pos = manage_109_update_dmd_position_action(
            sv_dest, bttf_ctx, "TafTest", "nix", (128, 340, 1664, 416), dry_run=False
        )
        assert res_nix_pos["counts"]["failed"] == 0
        assert "[128, 340, 1664, 416]" in (taf_dest_dir / "TafTest.nix").read_text(encoding="utf-8")
        assert "Priority.Nixie = 40" in (taf_dest_dir / "TafTest.ini").read_text(encoding="utf-8")

        # 9) v1.2.0 live DMD preview media resolution & B2S <DMDImage> extraction
        b2s_extracted = extract_directb2s_dmd_image(bttf_dest / "BttfAutoFix.directb2s")
        assert b2s_extracted is not None and b2s_extracted[1] == "image/png" and b2s_extracted[0] == b2s_800x300_hdr
        (bttf_pup / "FullDmds").mkdir(exist_ok=True)
        (bttf_pup / "FullDmds" / "delorean.mp4").write_bytes(b"0123456789fake-delorean-mp4")
        all_sv_prev = scan_109_tables(sv_dest, bttf_ctx)
        bttf_prev_tbl = next(t for t in all_sv_prev if t.stem == "BttfAutoFix")
        assert bttf_prev_tbl.dmd_targets["b2s"]["preview_kind"] == "image"
        assert bttf_prev_tbl.dmd_targets["pup"]["preview_kind"] == "video"
        prev_b2s = resolve_109_dmd_preview_media(bttf_prev_tbl, "b2s")
        prev_pup = resolve_109_dmd_preview_media(bttf_prev_tbl, "pup")
        assert prev_b2s is not None and prev_b2s["kind"] == "b2s_image"
        assert prev_pup is not None and prev_pup["kind"] == "video_file" and prev_pup["path"].name == "delorean.mp4"
        taf_prev_tbl = next(t for t in all_sv_prev if t.stem == "TafTest")
        prev_nix = resolve_109_dmd_preview_media(taf_prev_tbl, "nix")
        assert prev_nix is not None and prev_nix["kind"] == "image_file" and prev_nix["mime"] == "image/png"

        # 10) v1.2.0 PuP + .nix fallback (2-screen B2S fallback preserves Priority.PUP = 40)
        (bttf_dest / "BttfAutoFix.nix").write_text(
            render_nix_layout(1920, 1080, "./medias/(Nixie) BttfAutoFix.png", (72, 588, 1776, 444), table_stem="BttfAutoFix"),
            encoding="utf-8",
        )
        all_sv_pupnix = scan_109_tables(sv_dest, bttf_ctx)
        bttf_pn = next(t for t in all_sv_pupnix if t.stem == "BttfAutoFix")
        assert bttf_pn.dmd_targets["nix"]["is_pup_fallback"] is True, bttf_pn.dmd_targets
        res_pn = manage_109_update_dmd_position_action(
            sv_dest, bttf_ctx, "BttfAutoFix", "nix", (100, 600, 1720, 430), dry_run=False
        )
        assert res_pn["counts"]["failed"] == 0
        assert "[100, 600, 1720, 430]" in (bttf_dest / "BttfAutoFix.nix").read_text(encoding="utf-8")
        bttf_ini_after = (bttf_dest / "BttfAutoFix.ini").read_text(encoding="utf-8")
        assert "Priority.PUP = 40" in bttf_ini_after and "Priority.Nixie" not in bttf_ini_after, bttf_ini_after

        # 11) v1.2.0 1-Screen Desktop profile (config round-trip, VPinballX.ini health check, Migrate & Manage 10.9)
        assert normalize_cabinet_profile("desktop") == "desktop"
        assert normalize_cabinet_profile("1-screen") == "desktop"
        assert normalize_cabinet_profile("3-screen") == "3-screen"
        dt_cfg_path = sv_root / "desktop_cfg.ini"
        dt_cfg_path.write_text(
            render_config_ini({}, dest_tables=str(sv_dest), cabinet_profile="desktop", fulldmd_mode="none"),
            encoding="utf-8",
        )
        dt_cfg_loaded = load_config_ini(dt_cfg_path)
        assert dt_cfg_loaded.options.get("cabinet_profile") == "desktop", dt_cfg_loaded.options
        dt_ini = sv_root / "VPinballX_desktop.ini"
        dt_ini.write_text("[ScoreView]\nScoreViewOutput = 0\n[Frontend]\nTableFolders =\n", encoding="utf-8")
        dt_chk = inspect_vpx109_ini(dt_ini, dest_tables=sv_dest, cabinet_profile="desktop")
        dt_fix_ids = {fx.id for fx in dt_chk.fixes}
        assert dt_chk.cabinet_profile == "desktop"
        assert "frontend_tables" in dt_fix_ids and "desktop_scoreview_embedded" in dt_fix_ids, dt_fix_ids
        assert "scoreview_windowed" not in dt_fix_ids and "backglass_priorities" not in dt_fix_ids, dt_fix_ids
        # Desktop Manage 10.9 suppresses 3-screen-only attention flags
        dt_ctx = build_manage109_context(sv_dest, cabinet_profile="desktop")
        dt_tables = scan_109_tables(sv_dest, dt_ctx)
        assert all(not t.needs_attention for t in dt_tables), [(t.stem, t.attention_reason) for t in dt_tables]
        # Desktop Migrate skips 3-screen B2S overlay and FullDMD generation while keeping table/B2S/ROM transfers
        dt_src = sv_root / "dt_src"
        (dt_src / "Tables").mkdir(parents=True)
        (dt_src / "VPinMAME" / "roms").mkdir(parents=True)
        (dt_src / "Tables" / "DeskTbl.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "desk_rom"\n'}})
        )
        (dt_src / "Tables" / "DeskTbl.directb2s").write_text(
            f'<DirectB2SData><Images><DMDImage Value="{base64.b64encode(b2s_800x300_hdr).decode("ascii")}"/></Images></DirectB2SData>\n',
            encoding="utf-8",
        )
        (dt_src / "VPinMAME" / "roms" / "desk_rom.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        dt_dest = sv_root / "dt_dest"
        dt_args = build_parser().parse_args(
            [
                "--no-config",
                "--profile", "desktop",
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
                "--source-vpx", str(dt_src),
                "--source-tables", str(dt_src / "Tables"),
                "--source-vpinmame", str(dt_src / "VPinMAME"),
                "--source-roms", str(dt_src / "VPinMAME" / "roms"),
                "--dest-tables", str(dt_dest),
            ]
        )
        dt_cab = Cabinet.open(dt_args)
        dt_plan = analyze_table(dt_src / "Tables" / "DeskTbl.vpx", dt_cab, {})
        dt_kinds = {tr.kind for tr in dt_plan.transfers}
        assert "vpx" in dt_kinds and "rom" in dt_kinds and "directb2s" in dt_kinds, dt_kinds
        assert "directb2s_overlay" not in dt_kinds and "nix" not in dt_kinds and "pup_displays" not in dt_kinds, dt_kinds

        # 12) Hybrid .directb2s + empty/ForcePop-only Screen 2 PuP-Pack (e.g. Wizard of OZ, Megadeth):
        #    Must detect backglass_claims_empty, set [Backglass] Priority.B2S=40 (preserving [ScoreView] Priority.PUP=40),
        #    emit a clear table note, and flag/patch in Manage 10.9 — without false-positiving real PuP backglasses!
        woz_root = sv_root / "woz_hybrid_test"
        woz_tables = woz_root / "Tables"
        woz_pup_root = woz_root / "PUPVideos"
        woz_dest = woz_root / "dest109"
        woz_tables.mkdir(parents=True)
        woz_pup = woz_pup_root / "woz_test"
        woz_pup.mkdir(parents=True)
        (woz_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "0,Topper,,,1,ForceOn,,\r\n"
            '2,"Backglass-No Videos!","","",,ForceBack,,""\r\n'
            '5,"Fullscreen Videos","","",,ForcePop,,"2,0,0,100,100"\r\n'
            '7,"Top Left","","",,ForcePop,,"2,0,0,50,45.7"\r\n',
            encoding="utf-8",
        )
        (woz_pup / "triggers.pup").write_text(
            "ID,Active,Descript,Trigger,ScreenNum,PlayList,PlayFile,Volume,Priority,Length,Counter,RestSeconds,Loop,Defaults\r\n"
            "1,1,Attract,E100,5,Attract,Attract.mp4,,1,,,3,normal,0\r\n"
            "2,1,Mode,E28,5,TNPLH,TNPLH.mp4,,1,,,3,Loop,0\r\n",
            encoding="utf-8",
        )
        woz_ps = inspect_pup_screens(woz_pup)
        assert woz_ps.backglass_claims_empty is True and woz_ps.backglass_popup_child_count == 2, woz_ps
        # Real PuP backglass with ForceBack child overlay (like Barbwire) must NOT trigger backglass_claims_empty
        real_bg_pup = woz_pup_root / "real_bg_test"
        real_bg_pup.mkdir()
        (real_bg_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            '13,Overlays,,,0,ForceBack,,"2,0,0,100,100"\r\n',
            encoding="utf-8",
        )
        assert inspect_pup_screens(real_bg_pup).backglass_claims_empty is False
        # End-to-end Migrate check for Wizard of OZ pattern (including ScoreView Topper remap + Backglass B2S priority)
        (woz_tables / "WozHybrid.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "woz_test"\n'}})
        )
        (woz_tables / "WozHybrid.directb2s").write_text(
            "<DirectB2SData><Images><BackglassImage Value=\"AA==\"/></Images></DirectB2SData>\n",
            encoding="utf-8",
        )
        woz_args = build_parser().parse_args(
            [
                "--no-config",
                "--source-vpx", str(woz_root),
                "--source-tables", str(woz_tables),
                "--source-pupvideos", str(woz_pup_root),
                "--dest-tables", str(woz_dest),
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
            ]
        )
        woz_cab = Cabinet.open(woz_args)
        woz_cab.pinup_topper_custompos = "5,10,2,80,35"
        woz_plan = analyze_table(woz_tables / "WozHybrid.vpx", woz_cab, {})
        assert any("[Backglass] Priority.B2S=40" in w and "ForcePop" in w for w in woz_plan.warnings), woz_plan.warnings
        for tr in woz_plan.transfers:
            execute_transfer(tr, dry_run=False)
        woz_ini_vals = read_ini_values(woz_dest / "WozHybrid" / "WozHybrid.ini")
        assert woz_ini_vals.get("backglass", {}).get("priority.b2s") == "40", woz_ini_vals
        assert woz_ini_vals.get("scoreview", {}).get("priority.pup") == "40", woz_ini_vals
        # Manage 10.9 detects already-migrated table missing [Backglass] Priority.B2S=40 and patches it cleanly
        (woz_dest / "WozHybrid" / "WozHybrid.ini").write_text("[ScoreView]\nPriority.PUP = 40\n", encoding="utf-8")
        woz_m_ctx = build_manage109_context(woz_dest, pup_root=woz_pup_root)
        woz_m_ctx.topper_on_sv = "5,10,2,80,35"
        woz_scan1 = scan_109_tables(woz_dest, woz_m_ctx, only=["WozHybrid"])
        assert len(woz_scan1) == 1 and woz_scan1[0].needs_attention is True, woz_scan1
        assert "Priority.B2S = 40" in woz_scan1[0].attention_reason, woz_scan1[0].attention_reason
        woz_m_plans = plan_109_display_actions(woz_scan1, woz_m_ctx, fulldmd_mode="pup-video")
        woz_m_exec = execute_109_plans(woz_m_plans, dry_run=False)
        assert woz_m_exec["counts"]["failed"] == 0, woz_m_exec
        woz_ini_fixed = read_ini_values(woz_dest / "WozHybrid" / "WozHybrid.ini")
        assert woz_ini_fixed.get("backglass", {}).get("priority.b2s") == "40", woz_ini_fixed
        assert woz_ini_fixed.get("scoreview", {}).get("priority.pup") == "40", woz_ini_fixed
        woz_scan2 = scan_109_tables(woz_dest, woz_m_ctx, only=["WozHybrid"])
        assert woz_scan2[0].needs_attention is False, woz_scan2[0]

        # 10) Built-in VPinMAME aliases (e.g. Kingpin kpv106 -> kpb105, POTO poto -> poto_a32):
        #     VPX 10.9 libpinmame does not embed win32com/Alias.cpp, so aliases MUST resolve BEFORE
        #     checking zips (even when pre-rename kpv106.zip exists alongside kpb105.zip) and emit pinmame/alias.txt!
        kp_root = sv_root / "kingpin_alias_test"
        kp_tables = kp_root / "Tables"
        kp_roms = kp_root / "VPinMAME" / "roms"
        kp_dest = kp_root / "dest109"
        kp_tables.mkdir(parents=True)
        kp_roms.mkdir(parents=True)
        (kp_tables / "Kingpin (Capcom 1996).vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'LoadVPM "01130000","CAPCOM.VBS",3.10\nConst cGameName = "kpv106"\n'}})
        )
        (kp_roms / "kpv106.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (kp_roms / "kpb105.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 20)
        kp_args = build_parser().parse_args(
            [
                "--no-config",
                "--source-vpx", str(kp_root),
                "--source-tables", str(kp_tables),
                "--source-vpinmame", str(kp_root / "VPinMAME"),
                "--source-roms", str(kp_roms),
                "--dest-tables", str(kp_dest),
            ]
        )
        kp_cab = Cabinet.open(kp_args)
        assert kp_cab.aliases.get("kpv106") == "kpb105" and kp_cab.aliases.get("poto") == "poto_a32"
        kp_plan = analyze_table(kp_tables / "Kingpin (Capcom 1996).vpx", kp_cab, {})
        for tr in kp_plan.transfers:
            execute_transfer(tr, dry_run=False)
        kp_out = kp_dest / "Kingpin (Capcom 1996)"
        assert (kp_out / "pinmame" / "roms" / "kpb105.zip").is_file()
        assert (kp_out / "pinmame" / "alias.txt").is_file()
        assert "kpv106,kpb105" in (kp_out / "pinmame" / "alias.txt").read_text(encoding="utf-8")
        # Also works when ONLY pre-rename kpv106.zip exists (copied as kpb105.zip)
        (kp_roms / "kpb105.zip").unlink()
        kp_dest2 = kp_root / "dest109_prerename"
        kp_args2 = build_parser().parse_args(
            [
                "--no-config",
                "--source-vpx", str(kp_root),
                "--source-tables", str(kp_tables),
                "--source-vpinmame", str(kp_root / "VPinMAME"),
                "--source-roms", str(kp_roms),
                "--dest-tables", str(kp_dest2),
            ]
        )
        kp_cab2 = Cabinet.open(kp_args2)
        kp_plan2 = analyze_table(kp_tables / "Kingpin (Capcom 1996).vpx", kp_cab2, {})
        for tr in kp_plan2.transfers:
            execute_transfer(tr, dry_run=False)
        kp_out2 = kp_dest2 / "Kingpin (Capcom 1996)"
        assert (kp_out2 / "pinmame" / "roms" / "kpb105.zip").is_file()
        assert "kpv106,kpb105" in (kp_out2 / "pinmame" / "alias.txt").read_text(encoding="utf-8")
        # Manage 10.9 flags an already-migrated Kingpin missing alias.txt / kpb105.zip and repairs it in-place
        (kp_out2 / "pinmame" / "alias.txt").unlink()
        (kp_out2 / "pinmame" / "roms" / "kpb105.zip").rename(kp_out2 / "pinmame" / "roms" / "kpv106.zip")
        kp_m_ctx = build_manage109_context(kp_dest2)
        kp_m_scan = scan_109_tables(kp_dest2, kp_m_ctx)
        assert len(kp_m_scan) == 1 and kp_m_scan[0].needs_attention is True, kp_m_scan
        kp_m_plans = plan_109_display_actions(kp_m_scan, kp_m_ctx, fulldmd_mode="none")
        kp_m_res = execute_109_plans(kp_m_plans, dry_run=False)
        assert kp_m_res["counts"]["failed"] == 0
        assert (kp_out2 / "pinmame" / "roms" / "kpb105.zip").is_file()
        assert "kpv106,kpb105" in (kp_out2 / "pinmame" / "alias.txt").read_text(encoding="utf-8")
        assert scan_109_tables(kp_dest2, kp_m_ctx)[0].needs_attention is False

        # 11) Empty ForceBack ScoreView PuP-Pack alongside 3-screen .directb2s (Megadeth Option 4 pattern)
        #     vs native PuP-DMD with empty CSV Screen 1 (Pizza Time pattern):
        import base64 as _b64
        import struct as _struct
        import zlib as _zlib

        def _make_png_bytes(w: int, h: int) -> bytes:
            def _chunk(tag: bytes, data: bytes) -> bytes:
                return _struct.pack(">I", len(data)) + tag + data + _struct.pack(">I", _zlib.crc32(tag + data) & 0xFFFFFFFF)
            ihdr = _struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
            raw = b"\x00" + b"\x00\x00\x00" * w
            return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", _zlib.compress(raw * h)) + _chunk(b"IEND", b"")

        mg_root = sv_root / "megadeth_opt4_test"
        mg_tables = mg_root / "Tables"
        mg_pups = mg_root / "PUPVideos"
        mg_dest = mg_root / "dest109"
        mg_tables.mkdir(parents=True)
        mg_pup = mg_pups / "MegadethOpt4"
        mg_pup.mkdir(parents=True)
        (mg_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "0,Topper,,,0,off,,\r\n"
            "1,DMD,,,0,ForceBack,,\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            "5,Music2,,,0,ForceBack,,\r\n"
            '11,Overlay,,,0,ForceBack,,"2,0,0,100,100"\r\n'
            '12,MusicVideos,,,0,ForceBack,,"2,13.9,16.3,72.3,67.3"\r\n',
            encoding="utf-8",
        )
        (mg_pup / "triggers.pup").write_text(
            "ID,Active,Descript,Trigger,ScreenNum,PlayList,PlayFile,Volume,Priority,Length,Counter,RestSeconds,Loop,Defaults\r\n"
            "1,1,BG Overlay,D0,11,PuPOverlays,overlay.png,,1,,,,SetBG,0\r\n",
            encoding="utf-8",
        )
        mg_ps = inspect_pup_screens(mg_pup)
        assert mg_ps.scoreview_claims_empty is True and mg_ps.backglass_claims_empty is False, mg_ps
        (mg_tables / "MegadethOpt4.vpx").write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'Const cGameName = "MegadethOpt4"\nSet FlexDMD = CreateObject("FlexDMD.FlexDMD")\n'}}
            )
        )
        b2s_dmd_b64 = _b64.b64encode(_make_png_bytes(640, 360)).decode("ascii")
        b2s_xml_plain = (
            f'<DirectB2SData><DMDType Value="3" /><Images><BackglassImage Value="AA=="/>'
            f'<DMDImage Value="{b2s_dmd_b64}"/></Images></DirectB2SData>\n'
        )
        (mg_tables / "MegadethOpt4.directb2s").write_text(b2s_xml_plain, encoding="utf-8")
        mg_args = build_parser().parse_args(
            [
                "--no-config",
                "--source-vpx", str(mg_root),
                "--source-tables", str(mg_tables),
                "--source-pupvideos", str(mg_pups),
                "--dest-tables", str(mg_dest),
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
            ]
        )
        mg_cab = Cabinet.open(mg_args)
        mg_plan = analyze_table(mg_tables / "MegadethOpt4.vpx", mg_cab, {})
        for tr in mg_plan.transfers:
            execute_transfer(tr, dry_run=False)
        mg_out = mg_dest / "MegadethOpt4"
        mg_ini_vals = read_ini_values(mg_out / "MegadethOpt4.ini")
        assert mg_ini_vals.get("scoreview", {}).get("priority.b2s") == "40", mg_ini_vals
        assert '<DMD Target="ScoreView"' in (mg_out / "MegadethOpt4.directb2s").read_text(encoding="utf-8")
        # Manage 10.9 detects already-migrated Megadeth Option 4 (old Priority.PUP=40 + stale [Backglass] Priority.B2S=40 + unpatched .directb2s) and fixes BOTH
        (mg_out / "MegadethOpt4.directb2s").write_text(b2s_xml_plain, encoding="utf-8")
        (mg_out / "MegadethOpt4.ini").write_text("[ScoreView]\nPriority.PUP = 40\n\n[Backglass]\nPriority.B2S = 40\n", encoding="utf-8")
        if (mg_out / "MegadethOpt4.b2s-overlay.json").is_file():
            (mg_out / "MegadethOpt4.b2s-overlay.json").unlink()
        mg_m_ctx = build_manage109_context(mg_dest, pup_root=mg_pups)
        mg_m_scan = scan_109_tables(mg_dest, mg_m_ctx)
        assert len(mg_m_scan) == 1 and mg_m_scan[0].needs_attention is True, mg_m_scan
        assert mg_m_scan[0].scoreview_mode == "b2s-needs-overlay", mg_m_scan[0]
        mg_m_plans = plan_109_display_actions(mg_m_scan, mg_m_ctx, fulldmd_mode="pup-video")
        mg_m_res = execute_109_plans(mg_m_plans, dry_run=False)
        assert mg_m_res["counts"]["failed"] == 0, mg_m_res
        mg_fixed_ini = read_ini_values(mg_out / "MegadethOpt4.ini")
        assert mg_fixed_ini.get("scoreview", {}).get("priority.b2s") == "40", mg_fixed_ini
        assert "priority.b2s" not in mg_fixed_ini.get("backglass", {}), mg_fixed_ini
        assert '<DMD Target="ScoreView"' in (mg_out / "MegadethOpt4.directb2s").read_text(encoding="utf-8")
        assert scan_109_tables(mg_dest, mg_m_ctx)[0].needs_attention is False

        # 12) Refined is_native_pupdmd_script() — Thundercats/Goonies disabled PuPDMD, CyberRace comments,
        #     Stranger Things/Voodoos Backglass-only labels + turnonultradmd=1, vs true native PuPDMD:
        from vpx109_migrator.scoreview import is_native_pupdmd_script

        assert is_native_pupdmd_script(
            'Const EnableFlexDMD = True\nConst EnablePuPDMD = False\nPuPlayer.LabelNew pDMD,"Score",f,20,0,0,1,1,0,0,1,0\n',
            False,
        ) is False
        assert is_native_pupdmd_script(
            "' PuPlayer.LabelSet pDMD, \"Score\", 0, 1, \"\"\nSet FlexDMD = CreateObject(\"FlexDMD.FlexDMD\")\n",
            False,
        ) is False
        assert is_native_pupdmd_script(
            'turnonultradmd = 1\nPuPlayer.LabelNew pBackglass,"Play1",f,20,0,0,1,1,0,0,1,0\n',
            False,
        ) is False
        # True native PuP-DMD cases MUST remain True
        assert is_native_pupdmd_script(
            'Dim bUsePUPDMD\nbUsePUPDMD = False\nIf HasPuP Then bUsePUPDMD = True\nPuPlayer.LabelShowPage pDMD,1,0,""\n',
            False,
        ) is True
        assert is_native_pupdmd_script(
            'turnonultradmd = 0\nPuPlayer.LabelNew pBackglass,"Play1",f,20,0,0,1,1,0,0,1,0\n',
            False,
        ) is True
        assert is_native_pupdmd_script(
            'Const HasPuP = True\nPuPlayer.LabelNew pDMD,"CurScore",f,60,0,0,1,1,0,0,1,0\n',
            False,
        ) is True
        # End-to-end Thundercats check: disabled PuPDMD boilerplate must STILL get displays.pup in Migrate + Manage 10.9
        tc_root = sv_root / "thundercats_test"
        tc_tables = tc_root / "Tables"
        tc_pups = tc_root / "PUPVideos"
        tc_dest = tc_root / "dest109"
        tc_tables.mkdir(parents=True)
        tc_pup = tc_pups / "thundercats"
        tc_pup.mkdir(parents=True)
        (tc_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            "5,Music2,,,0,off,,\r\n"
            '13,"DMD Underlay",,,0,ForceBack,,"5,0,0,100,100"\r\n',
            encoding="utf-8",
        )
        (tc_tables / "Thundercats.vpx").write_bytes(
            build_compound_file(
                {
                    "GameStg": {
                        "GameData": (
                            b'Const cGameName = "thundercats"\n'
                            b"Const EnableFlexDMD = True\n"
                            b"Const EnablePuPDMD = False\n"
                            b'If EnablePuPDMD Then PuPlayer.LabelNew pDMD,"Score",f,20,0,0,1,1,0,0,1,0\n'
                        )
                    }
                }
            )
        )
        tc_args = build_parser().parse_args(
            [
                "--no-config",
                "--source-vpx", str(tc_root),
                "--source-tables", str(tc_tables),
                "--source-pupvideos", str(tc_pups),
                "--dest-tables", str(tc_dest),
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
            ]
        )
        tc_plan = analyze_table(tc_tables / "Thundercats.vpx", Cabinet.open(tc_args), {})
        for tr in tc_plan.transfers:
            execute_transfer(tr, dry_run=False)
        tc_disp = tc_dest / "Thundercats" / "pupvideos" / "thundercats" / "displays.pup"
        assert tc_disp.is_file(), "Thundercats with EnablePuPDMD=False must receive displays.pup"
        # Manage 10.9 detects missing displays.pup on already-migrated Thundercats and creates it via Patch
        tc_disp.unlink()
        tc_m_ctx = build_manage109_context(tc_dest, pup_root=tc_pups)
        tc_m_scan = scan_109_tables(tc_dest, tc_m_ctx)
        assert len(tc_m_scan) == 1 and tc_m_scan[0].needs_attention is True, tc_m_scan
        assert "displays.pup" in tc_m_scan[0].attention_reason
        tc_m_res = execute_109_plans(plan_109_display_actions(tc_m_scan, tc_m_ctx, fulldmd_mode="pup-video"), dry_run=False)
        assert tc_m_res["counts"]["failed"] == 0 and tc_disp.is_file()
        assert scan_109_tables(tc_dest, tc_m_ctx)[0].needs_attention is False

        # 13) Manage 10.9 false-positive guards:
        #     (a) Non-DMD 3-screen B2S artwork panel already having [ScoreView] Priority.B2S=40 (e.g. Flash/Xenon/Defender)
        #     (b) Topper-only PuP-Pack alongside Native 3-screen B2S (e.g. Taxi/Tom & Jerry)
        #     (c) Backglass-only PuP-Pack in Plain mode (e.g. Beatles with ScoreViewOutput=0)
        fp_dest = sv_root / "m109_fp_dest"
        # (a) Non-DMD 3-screen B2S artwork panel
        fp_a = fp_dest / "FlashNonDmd"
        fp_a.mkdir(parents=True)
        (fp_a / "FlashNonDmd.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b'Const cGameName = "flash_l1"\n'}}))
        (fp_a / "FlashNonDmd.directb2s").write_text(b2s_xml_plain, encoding="utf-8")
        (fp_a / "FlashNonDmd.ini").write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")
        # (b) Topper-only PuP + Native 3-screen B2S
        fp_b = fp_dest / "TaxiTopperB2S"
        (fp_b / "pupvideos" / "taxi_l4").mkdir(parents=True)
        (fp_b / "TaxiTopperB2S.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b'Const cGameName = "taxi_l4"\n'}}))
        (fp_b / "TaxiTopperB2S.directb2s").write_text(b2s_xml_plain, encoding="utf-8")
        (fp_b / "TaxiTopperB2S.ini").write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")
        (fp_b / "pupvideos" / "taxi_l4" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "0,Topper,,,0,ForceBack,,\r\n"
            "2,Backglass,BG,bg.mp4,1,ForceBack,,\r\n"
            "5,FullDMD,,,0,off,,\r\n",
            encoding="utf-8",
        )
        # (c) Backglass-only PuP in Plain mode with browsing video in medias/ + ScoreViewOutput=0
        fp_c = fp_dest / "BeatlesPlain"
        (fp_c / "pupvideos" / "seawitfp").mkdir(parents=True)
        (fp_c / "medias").mkdir(parents=True)
        (fp_c / "BeatlesPlain.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b'Const cGameName = "seawitfp"\n'}}))
        (fp_c / "BeatlesPlain.ini").write_text("[ScoreView]\nScoreViewOutput = 0\n", encoding="utf-8")
        (fp_c / "medias" / "(ScoreView) BeatlesPlain.mp4").write_bytes(b"MP4")
        (fp_c / "pupvideos" / "seawitfp" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            "5,FullDMD,,,0,off,,\r\n",
            encoding="utf-8",
        )
        fp_ctx = build_manage109_context(fp_dest)
        fp_ctx.topper_on_sv = "5,10,2,80,35"
        fp_res = {t.stem: t for t in scan_109_tables(fp_dest, fp_ctx)}
        assert fp_res["FlashNonDmd"].scoreview_mode == "b2s-native" and not fp_res["FlashNonDmd"].needs_attention, fp_res["FlashNonDmd"]
        assert fp_res["TaxiTopperB2S"].scoreview_mode == "b2s-native" and not fp_res["TaxiTopperB2S"].needs_attention, fp_res["TaxiTopperB2S"]
        assert fp_res["BeatlesPlain"].scoreview_mode == "plain" and not fp_res["BeatlesPlain"].needs_attention, fp_res["BeatlesPlain"]

        # 14) Shared Migrate / Manage 10.9 parity:
        #     (a) Manage 10.9 resolves conditional/last cGameName + local scripts/*.vbs includes
        #     (b) Manage 10.9 detects missing <Table>.ini on standalone native 3-screen B2S and creates Priority.B2S=40
        #     (c) Manage 10.9 detects underscore-prefix ROM zips needing pinmame/alias.txt (e.g. poto -> poto_a32)
        par_dest = sv_root / "m109_parity_dest"
        # (a) Local scripts/*.vbs + conditional ROM + prefix zip (poto -> poto_a32)
        par_a = par_dest / "PhantomDirect"
        (par_a / "scripts").mkdir(parents=True)
        (par_a / "pinmame" / "roms").mkdir(parents=True)
        (par_a / "scripts" / "phantom_defs.vbs").write_text(
            'If True Then\n  cGameName = "poto"\nEnd If\n', encoding="utf-8"
        )
        (par_a / "PhantomDirect.vpx").write_bytes(
            build_compound_file(
                {
                    "GameStg": {
                        "GameData": (
                            b'ExecuteGlobal GetTextFile("phantom_defs.vbs")\n'
                            b'LoadVPM "01560000", "de.vbs", 3.26\n'
                        )
                    }
                }
            )
        )
        (par_a / "pinmame" / "roms" / "poto_a32.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        # (b) Standalone native 3-screen B2S with NO .ini file at all
        par_b = par_dest / "DinerNoIni"
        par_b.mkdir(parents=True)
        (par_b / "DinerNoIni.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "diner_l4"\n'}})
        )
        b2s_self_contained_xml = (
            '<DirectB2SData Version="1.0"><Scores><Score Parent="DMD" Digits="7" /></Scores>'
            '<Images><DMDImage Value="' + base64.b64encode(png_1920).decode("ascii") + '" /></Images></DirectB2SData>'
        )
        (par_b / "DinerNoIni.directb2s").write_text(b2s_self_contained_xml, encoding="utf-8")

        par_ctx = build_manage109_context(par_dest)
        par_scan = {t.stem: t for t in scan_109_tables(par_dest, par_ctx)}
        assert par_scan["PhantomDirect"].rom == "poto", par_scan["PhantomDirect"]
        assert par_scan["PhantomDirect"].needs_attention is True, par_scan["PhantomDirect"]
        assert "poto_a32" in par_scan["PhantomDirect"].attention_reason, par_scan["PhantomDirect"]
        assert par_scan["DinerNoIni"].scoreview_mode == "b2s-native", par_scan["DinerNoIni"]
        assert par_scan["DinerNoIni"].needs_attention is True, par_scan["DinerNoIni"]
        assert "Priority.B2S" in par_scan["DinerNoIni"].attention_reason, par_scan["DinerNoIni"]

        par_res = execute_109_plans(
            plan_109_display_actions(list(par_scan.values()), par_ctx, fulldmd_mode="none"),
            dry_run=False,
        )
        assert par_res["counts"]["failed"] == 0, par_res
        assert "poto,poto_a32" in (par_a / "pinmame" / "alias.txt").read_text(encoding="utf-8")
        assert read_ini_values(par_b / "DinerNoIni.ini").get("scoreview", {}).get("priority.b2s") == "40"
        par_rescan = {t.stem: t for t in scan_109_tables(par_dest, par_ctx)}
        assert not par_rescan["PhantomDirect"].needs_attention, par_rescan["PhantomDirect"]
        assert not par_rescan["DinerNoIni"].needs_attention, par_rescan["DinerNoIni"]

        # 15) Native PuPDMD Topper-only table (e.g. Jurassic Park LE / Munsters) with stale migrator displays.pup:
        #     Manage 10.9 flags it with fix_details AND Fix actually removes displays.pup (not 0 actions!).
        jp_dest = sv_root / "m109_jp_dest"
        jp_dir = jp_dest / "MunstersTest"
        jp_pup = jp_dir / "pupvideos" / "mmunsters"
        jp_pup.mkdir(parents=True)
        (jp_dir / "MunstersTest.vpx").write_bytes(
            build_compound_file(
                {
                    "GameStg": {
                        "GameData": (
                            b'Const cGameName = "mmunsters"\n'
                            b'turnonultradmd = 0\n'
                            b'PuPlayer.Init pBackglass, cGameName\n'
                            b'PuPlayer.LabelNew pBackglass, "curscore", "Arial", 7, 12971496, 0, 1, 1, 50, 87, 1, 1\n'
                        )
                    }
                }
            )
        )
        (jp_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "0,Topper,,,0,show,,\"5,10,2,80,35\"\r\n"
            "2,Backglass,,,0,ForceBack,,\r\n"
            "5,FullDMD,,,0,off,,\r\n",
            encoding="utf-8",
        )
        (jp_pup / "displays.pup").write_text(
            render_pup_displays_json((128, 340, 1664, 416)),
            encoding="utf-8",
        )
        jp_ctx = build_manage109_context(jp_dest)
        jp_ctx.topper_on_sv = "5,10,2,80,35"
        jp_scan = scan_109_tables(jp_dest, jp_ctx)
        assert len(jp_scan) == 1 and jp_scan[0].needs_attention is True, jp_scan
        assert jp_scan[0].fix_details and any("displays.pup" in d for d in jp_scan[0].fix_details), jp_scan[0]
        jp_plans = plan_109_display_actions(jp_scan, jp_ctx, fulldmd_mode="pup-video")
        assert jp_plans and any(tr.action == "REMOVE" and tr.dest.name == "displays.pup" for tr in jp_plans[0].transfers), jp_plans
        jp_res = execute_109_plans(jp_plans, dry_run=False)
        assert jp_res["counts"]["removed"] >= 1 and not (jp_pup / "displays.pup").exists(), jp_res
        assert scan_109_tables(jp_dest, jp_ctx)[0].needs_attention is False

        # 16) Centralized [Plugin.Nixie] LayoutFolder sync + built-in non-DMD preservation + VPinballX.ini Health Check
        from ..displays import (
            inspect_nixie_layout_folder,
            sync_nixie_layout_folder,
        )
        from ..script_parser import table_has_dmd

        nlf_root = sv_root / "nixie_defaults_test"
        builtin_dir = nlf_root / "vpx109" / "plugins" / "nixie" / "layouts"
        builtin_dir.mkdir(parents=True)
        (builtin_dir / "lay4x1-dmd128x32.nix").write_text("- ScoreView\n\tWidth: 128\n", encoding="utf-8")
        (builtin_dir / "lay16x9-lcd.nix").write_text("- ScoreView\n\tWidth: 16\n", encoding="utf-8")
        (builtin_dir / "Glass-LCD.webp").write_bytes(b"RIFFWEBP")
        def_dmd_img = nlf_root / "my_dmd_bezel.png"
        def_nodmd_img = nlf_root / "my_em_bg.png"
        def_dmd_img.write_bytes(png_1920)
        def_nodmd_img.write_bytes(png_1920)
        layout_folder = nlf_root / "vpx109" / "NixieLayouts"
        vpx_ini_nlf = nlf_root / "VPinballX.ini"
        vpx_ini_nlf.write_text("[ScoreView]\nPriority.Nixie = 30\n", encoding="utf-8")

        # Seed a stale rc1-era default-nodmd.nix to verify sync automatically cleans it up (prevents Table Browser hijack)
        layout_folder.mkdir(parents=True, exist_ok=True)
        (layout_folder / "default-nodmd.nix").write_text(
            "# generated by vpx109-migrator\n- ScoreView\n\tWidth: 1920\n\tHeight: 1080\n",
            encoding="utf-8",
        )
        sync1 = sync_nixie_layout_folder(
            layout_folder,
            default_dmd_bg=def_dmd_img,
            default_nodmd_bg=def_nodmd_img,
            canvas_w=1920,
            canvas_h=1080,
            cut_x=100,
            cut_y=500,
            cut_w=1720,
            cut_h=430,
            builtin_layouts_dir=builtin_dir,
        )
        assert sync1.dmd_active and sync1.nodmd_active and sync1.nodmd_image_path is not None, sync1
        assert (layout_folder / "default-dmd.nix").is_file()
        assert not (layout_folder / "default-nodmd.nix").exists()  # Never left in global LayoutFolder
        assert (layout_folder / "default_nodmd.png").is_file()
        assert (layout_folder / "lay16x9-lcd.nix").is_file() and (layout_folder / "Glass-LCD.webp").is_file()
        assert not (layout_folder / "lay4x1-dmd128x32.nix").exists()
        dmd_nix_txt = (layout_folder / "default-dmd.nix").read_text(encoding="utf-8")
        assert "- Picture:" in dmd_nix_txt and "- DMD:" in dmd_nix_txt and "Rect: [100, 500, 1720, 430]" in dmd_nix_txt

        # Tier-1 VPinballX.ini check detects missing [Plugin.Nixie] LayoutFolder and fixes it cleanly
        chk_nlf = inspect_vpx109_ini(vpx_ini_nlf, nixie_layout_folder=layout_folder)
        nlf_fix = next((fx for fx in chk_nlf.fixes if fx.id == "nixie_layout_folder"), None)
        assert nlf_fix is not None and nlf_fix.needs_fix and nlf_fix.tier == 1, chk_nlf
        apply_vpx109_ini_fixes(vpx_ini_nlf, [nlf_fix])
        nlf_status = inspect_nixie_layout_folder(layout_folder, vpx109_ini_path=vpx_ini_nlf, builtin_source_dir=builtin_dir)
        assert nlf_status.ini_matches and nlf_status.has_dmd_default and nlf_status.has_nodmd_default
        assert nlf_status.dmd_rect == (100, 500, 1720, 430)

        # Clearing Default With-DMD removes default-dmd.nix and restores built-in lay4x1-dmd128x32.nix
        sync2 = sync_nixie_layout_folder(
            layout_folder,
            default_dmd_bg=None,
            default_nodmd_bg=def_nodmd_img,
            builtin_layouts_dir=builtin_dir,
        )
        assert not sync2.dmd_active and sync2.nodmd_active
        assert not (layout_folder / "default-dmd.nix").exists()
        assert (layout_folder / "lay4x1-dmd128x32.nix").is_file()
        assert (layout_folder / "default_nodmd.png").is_file()

        # Re-enable both defaults for Test 17
        sync_nixie_layout_folder(
            layout_folder,
            default_dmd_bg=def_dmd_img,
            default_nodmd_bg=def_nodmd_img,
            builtin_layouts_dir=builtin_dir,
        )

        # 17) Dual-State ScoreView (PuP ON + PuP OFF 40->35->30) + EM No-DMD + Plain-DMD Opt-Out across Migrate & Manage 10.9
        # Verify table_has_dmd() accurately distinguishes PinMAME, FlexDMD, and EM tables
        em_script = "Option Explicit\nSub Table1_Init()\n  Score = 0\nEnd Sub\n"
        flex_script = 'Set FlexDMD = CreateObject("FlexDMD.FlexDMD")\nFlexDMD.Run = True\n'
        assert table_has_dmd(parse_script(em_script), em_script) is False
        assert table_has_dmd(parse_script(flex_script), flex_script) is True

        ds_root = sv_root / "dual_state_test"
        ds_src_tables = ds_root / "src108" / "Tables"
        ds_src_pup = ds_root / "PinUPSystem" / "PUPVideos"
        ds_src_media = ds_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X" / "Menu"
        ds_dest_mig = ds_root / "dest_mig" / "Tables"
        ds_dest_m109 = ds_root / "dest_m109" / "Tables"
        for d in (ds_src_tables, ds_src_pup / "taf_l7", ds_src_media, ds_dest_mig, ds_dest_m109):
            d.mkdir(parents=True, exist_ok=True)

        # Table A: Real PuP-Pack + 3-screen Type B .directb2s (should get Priority.PUP=40, Priority.B2S=35 + B2S <DMD> overlay)
        taf_vpx_bytes = build_compound_file(
            {"GameStg": {"GameData": b'Const cGameName = "taf_l7"\nLoadVPM "01560000", "wpc.vbs", 3.26\n'}}
        )
        (ds_src_tables / "AddamsDual.vpx").write_bytes(taf_vpx_bytes)
        taf_b2s_xml = (
            '<DirectB2SData Version="1.0"><Images><DMDImage Value="'
            + base64.b64encode(png_1920).decode("ascii")
            + '" /></Images></DirectB2SData>'
        )
        (ds_src_tables / "AddamsDual.directb2s").write_text(taf_b2s_xml, encoding="utf-8")
        (ds_src_pup / "taf_l7" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,BG,bg.mp4,1,ForceBack,,\r\n"
            "5,FullDMD,DMD,sv.mp4,1,ForceBack,,\r\n",
            encoding="utf-8",
        )
        # Table B: Standard DMD with NO table media (inherits centralized default-dmd.nix)
        (ds_src_tables / "PlainDmdCab.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "afm_113b"\nLoadVPM "01560000", "wpc.vbs", 3.26\n'}})
        )
        # Table C: EM / No-DMD table with NO table media (inherits centralized default-nodmd.nix)
        (ds_src_tables / "ClassicEM.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": em_script.encode("utf-8")}})
        )

        # Run Migrate with pup_off_fallback=True and global defaults
        ds_cab = make_cabinet(
            tables=ds_src_tables,
            dest=ds_dest_mig,
            pupvideos={"taf_l7": ds_src_pup / "taf_l7"},
            fulldmd_mode="pup-video",
            pup_off_fallback=True,
            default_dmd_bg=def_dmd_img,
            default_nodmd_bg=def_nodmd_img,
            nixie_layout_folder=layout_folder,
            copy_media=False,
        )
        p_taf = analyze_table(ds_src_tables / "AddamsDual.vpx", ds_cab, {})
        b2s_tr_taf = next(tr for tr in p_taf.transfers if tr.dest.name == "AddamsDual.directb2s" and tr.action != "UPDATE")
        assert b2s_tr_taf.kind == "directb2s_mutable", b2s_tr_taf
        assert any(tr.kind == "directb2s_overlay" for tr in p_taf.transfers), p_taf.transfers
        for tr in p_taf.transfers:
            execute_transfer(tr, dry_run=False)
        taf_sv_ini = read_ini_values(ds_dest_mig / "AddamsDual" / "AddamsDual.ini").get("scoreview", {})
        assert taf_sv_ini.get("priority.pup") == "40" and taf_sv_ini.get("priority.b2s") == "35", taf_sv_ini

        # Migrate ClassicEM too: should receive tiny per-table ClassicEM.nix pointing to shared default_nodmd.png
        p_em = analyze_table(ds_src_tables / "ClassicEM.vpx", ds_cab, {})
        for tr in p_em.transfers:
            execute_transfer(tr, dry_run=False)
        em_nix_file = ds_dest_mig / "ClassicEM" / "ClassicEM.nix"
        assert em_nix_file.is_file(), p_em.transfers
        em_nix_txt = em_nix_file.read_text(encoding="utf-8")
        assert "# bg-source: default-nodmd" in em_nix_txt and "default_nodmd.png" in em_nix_txt and "- DMD:" not in em_nix_txt

        # Parity check in Manage 10.9 on identical 10.9 folders
        (ds_dest_mig / "PlainDmdCab").mkdir(parents=True, exist_ok=True)
        (ds_dest_mig / "PlainDmdCab" / "PlainDmdCab.vpx").write_bytes((ds_src_tables / "PlainDmdCab.vpx").read_bytes())

        ds_ctx = build_manage109_context(
            ds_dest_mig,
            pup_off_fallback=True,
            default_dmd_bg=def_dmd_img,
            default_nodmd_bg=def_nodmd_img,
            nixie_layout_folder=layout_folder,
            vpx109_ini_path=vpx_ini_nlf,
        )
        ds_scan = {t.stem: t for t in scan_109_tables(ds_dest_mig, ds_ctx)}
        assert ds_scan["AddamsDual"].scoreview_mode == "pup-real", ds_scan["AddamsDual"]
        assert ds_scan["AddamsDual"].pup_off_mode == "b2s-overlay", ds_scan["AddamsDual"]
        assert ds_scan["PlainDmdCab"].scoreview_mode == "global-default-dmd", ds_scan["PlainDmdCab"]
        assert ds_scan["ClassicEM"].has_dmd is False and ds_scan["ClassicEM"].scoreview_mode == "global-default-nodmd", ds_scan["ClassicEM"]

        # Per-table Plain-DMD opt-out overrides LayoutFolder with picture-less .nix, then Global Default reset cleans it back up
        optout_plans = plan_109_display_actions(
            [ds_scan["PlainDmdCab"]], ds_ctx, mode_overrides={"PlainDmdCab": "plain-dmd"}
        )
        execute_109_plans(optout_plans, dry_run=False)
        plain_nix = (ds_dest_mig / "PlainDmdCab" / "PlainDmdCab.nix").read_text(encoding="utf-8")
        assert "# bg-source: plain-dmd" in plain_nix and "- DMD:" in plain_nix and "- Picture:" not in plain_nix
        assert scan_109_tables(ds_dest_mig, ds_ctx, only=["PlainDmdCab"])[0].scoreview_mode == "plain-dmd"

        reset_plans = plan_109_display_actions(
            scan_109_tables(ds_dest_mig, ds_ctx, only=["PlainDmdCab"]),
            ds_ctx,
            mode_overrides={"PlainDmdCab": "global-default"},
        )
        execute_109_plans(reset_plans, dry_run=False)
        assert not (ds_dest_mig / "PlainDmdCab" / "PlainDmdCab.nix").exists()
        assert scan_109_tables(ds_dest_mig, ds_ctx, only=["PlainDmdCab"])[0].scoreview_mode == "global-default-dmd"

        # Legacy ScoreViewOutput=0 table (e.g. from DmdDevice.ini enabled=false): saving Global Defaults
        # replaces ScoreViewOutput=0 with a Picture-only .nix pointing to default_nodmd.png (hides DMD, shows art)
        from ..manage109 import manage_109_save_global_defaults_action

        svoff_dir = ds_dest_mig / "HiddenDmdSS"
        svoff_dir.mkdir(parents=True, exist_ok=True)
        (svoff_dir / "HiddenDmdSS.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "f14_l1"\nLoadVPM "01560000", "s11.vbs", 3.26\n'}})
        )
        (svoff_dir / "HiddenDmdSS.ini").write_text("[ScoreView]\nScoreViewOutput = 0\n", encoding="utf-8")
        svoff_before = scan_109_tables(ds_dest_mig, ds_ctx, only=["HiddenDmdSS"])[0]
        assert svoff_before.has_dmd is False and svoff_before.scoreview_mode == "blank-nodmd", svoff_before
        save_nodmd_res = manage_109_save_global_defaults_action(
            ds_dest_mig,
            ds_ctx,
            default_dmd_bg=def_dmd_img,
            default_nodmd_bg=def_nodmd_img,
            layout_folder=layout_folder,
            update_vpx109_ini=False,
        )
        assert "HiddenDmdSS" in save_nodmd_res["nodmd_tables_synced"], save_nodmd_res
        svoff_nix = (svoff_dir / "HiddenDmdSS.nix").read_text(encoding="utf-8")
        assert "# bg-source: default-nodmd" in svoff_nix and "default_nodmd.png" in svoff_nix and "- DMD:" not in svoff_nix
        svoff_ini_after = read_ini_values(svoff_dir / "HiddenDmdSS.ini").get("scoreview", {})
        assert svoff_ini_after.get("scoreviewoutput") != "0", svoff_ini_after
        assert scan_109_tables(ds_dest_mig, ds_ctx, only=["HiddenDmdSS"])[0].scoreview_mode == "global-default-nodmd"

        # Config INI round-trip for v1.2.0 + Settings persistence options (never writes pac_key)
        dl_custom = ds_root / "custom_downloads"
        rom_archive = ds_root / "central_roms"
        cfg_120 = render_config_ini(
            {},
            dest_tables=str(ds_dest_mig),
            pup_off_fallback=True,
            default_dmd_bg=str(def_dmd_img),
            default_nodmd_bg=str(def_nodmd_img),
            default_dmd_rect="100,500,1720,430",
            nixie_layout_folder=str(layout_folder),
            downloads_dir=str(dl_custom),
            central_rom_dir=str(rom_archive),
            title_sort_style="library",
            save_vni_key=True,
            remove_pac=False,
        )
        assert "pac_key =" not in cfg_120.casefold(), cfg_120
        assert "vni.key =" not in cfg_120.casefold(), cfg_120
        cfg_120_path = ds_root / "migrate_vpx109.ini"
        cfg_120_path.write_text(cfg_120, encoding="utf-8")
        loaded_120 = load_config_ini(cfg_120_path)
        assert loaded_120.paths.get("downloads_dir") == str(dl_custom), loaded_120.paths
        assert loaded_120.paths.get("central_rom_dir") == str(rom_archive), loaded_120.paths
        assert loaded_120.options.get("pup_off_fallback") is True
        assert loaded_120.options.get("default_dmd_bg") == str(def_dmd_img)
        assert loaded_120.options.get("default_nodmd_bg") == str(def_nodmd_img)
        assert loaded_120.options.get("default_dmd_rect") == "100,500,1720,430"
        assert loaded_120.options.get("nixie_layout_folder") == str(layout_folder)
        assert loaded_120.options.get("title_sort_style") == "library", loaded_120.options
        assert loaded_120.options.get("save_vni_key") is True, loaded_120.options
        assert loaded_120.options.get("remove_pac") is False, loaded_120.options
        ini_args = build_parser().parse_args(["--no-config"])
        apply_config_to_args(ini_args, loaded_120, set())
        assert ini_args.title_sort_style == "library", ini_args.title_sort_style
        assert ini_args.save_vni_key is True, ini_args.save_vni_key

        # 17) Duplicate-Backglass <DMDImage> detection & Backglass-Score B2S (Aerosmith / IT Pinball Madness)
        #     vs legitimate self-contained B2S with <Score Parent="DMD"> (Space Oddity / Swords of Fury),
        #     plus Manage 10.9 Show / Hide DMD toggle (dmd_overrides)
        from ..displays import directb2s_inspect, render_b2s_overlay_sidecar_json

        dup_b64 = base64.b64encode(
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">IIBBBBB", 1260, 945, 8, 2, 0, 0, 0)
            + b"\x00\x00\x00\x00"
            + (b"AEROSMITH_BG_PIXELS_" * 40)
        ).decode("ascii")
        aero_dir = ds_dest_mig / "AerosmithDup"
        (aero_dir / "medias").mkdir(parents=True, exist_ok=True)
        (aero_dir / "AerosmithDup.vpx").write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'Const cGameName = "frpwr_b7"\nLoadVPM "01560000", "s6.vbs", 3.26\n'}}
            )
        )
        (aero_dir / "medias" / "(ScoreView) AerosmithDup.png").write_bytes(b"\x89PNG\r\n\x1a\nfakeart")
        old_ov_xml = (
            b"  <Displays>\r\n"
            b'    <DMD Target="ScoreView" X="47" Y="514" W="1165" H="388" Style="Neon Plasma" Dots="128,32"/>\r\n'
            b"  </Displays>"
        )
        aero_b2s = aero_dir / "AerosmithDup.directb2s"
        aero_b2s.write_bytes(
            (
                '<?xml version="1.0" encoding="utf-8"?>\r\n'
                '<DirectB2SData Version="1.2">\r\n'
                '  <DMDType Value="0" />\r\n'
                '  <Scores>\r\n'
                '    <Score ID="1" Parent="Backglass" Digits="7" />\r\n'
                '  </Scores>\r\n'
                '  <Images>\r\n'
                f'    <BackglassImage Value="{dup_b64}" />\r\n'
                f'    <DMDImage Value="{base64.b64encode(b"DIFFERENT_DRAFT_BG_" * 40).decode("ascii")}" />\r\n'
                '  </Images>\r\n'
                + old_ov_xml.decode("utf-8")
                + "\r\n</DirectB2SData>\r\n"
            ).encode("utf-8")
        )
        aero_sidecar = aero_dir / f"AerosmithDup{B2S_OVERLAY_SIDECAR_SUFFIX}"
        aero_sidecar.write_bytes(
            render_b2s_overlay_sidecar_json((1920, 1080), (72, 588, 1776, 444), (1260, 945), "128,32", old_ov_xml)
        )
        (aero_dir / "AerosmithDup.ini").write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")

        aero_insp = directb2s_inspect(aero_b2s)
        assert aero_insp.is_duplicate_bg_dmd is True and aero_insp.has_backglass_only_scores is True, aero_insp
        assert directb2s_dmd_info(aero_b2s) == (False, False)

        # Legitimate self-contained B2S sharing the same image MUST still be recognized as (True, True)
        space_b2s = ds_root / "SpaceOdditySelf.directb2s"
        space_b2s.write_text(
            '<?xml version="1.0" encoding="utf-8"?>\r\n'
            '<DirectB2SData Version="1.3">\r\n'
            '  <Scores>\r\n'
            '    <Score ID="1" Parent="Backglass" Digits="7" />\r\n'
            '    <Score ID="2" Parent="DMD" Digits="7" />\r\n'
            '  </Scores>\r\n'
            '  <Images>\r\n'
            f'    <BackglassImage Value="{dup_b64}" />\r\n'
            f'    <DMDImage Value="{dup_b64}" />\r\n'
            '  </Images>\r\n'
            '</DirectB2SData>\r\n',
            encoding="utf-8",
        )
        assert directb2s_inspect(space_b2s).is_duplicate_bg_dmd is False
        assert directb2s_dmd_info(space_b2s) == (True, True)

        # Manage 10.9 flags AerosmithDup and repairs it cleanly (strips overlay, writes Picture-only .nix, Priority.Nixie=40)
        aero_st_before = scan_109_tables(ds_dest_mig, ds_ctx, only=["AerosmithDup"])[0]
        assert aero_st_before.b2s_duplicate_bg_dmd is True and aero_st_before.has_dmd is False
        assert aero_st_before.needs_attention is True and "b2s" not in aero_st_before.dmd_targets, aero_st_before
        aero_fix_plans = plan_109_display_actions(
            [aero_st_before], ds_ctx, fulldmd_mode="nix", mode_overrides={"AerosmithDup": "nix"}
        )
        aero_fix_res = execute_109_plans(aero_fix_plans, dry_run=False)
        assert aero_fix_res["counts"]["failed"] == 0, aero_fix_res
        assert b'Target="ScoreView"' not in aero_b2s.read_bytes()
        assert not aero_sidecar.exists()
        aero_nix_txt = (aero_dir / "AerosmithDup.nix").read_text(encoding="utf-8")
        assert "- Picture:" in aero_nix_txt and "- DMD:" not in aero_nix_txt, aero_nix_txt
        aero_ini_sv = read_ini_values(aero_dir / "AerosmithDup.ini").get("scoreview", {})
        assert aero_ini_sv.get("priority.nixie") == "40" and "priority.b2s" not in aero_ini_sv, aero_ini_sv
        aero_st_after = scan_109_tables(ds_dest_mig, ds_ctx, only=["AerosmithDup"])[0]
        assert aero_st_after.needs_attention is False and aero_st_after.dmd_visible is False, aero_st_after

        # Manage 10.9 Show / Hide DMD toggle (dmd_overrides="show" -> restores - DMD:, then "hide" -> Picture-only)
        show_plans = plan_109_display_actions(
            [aero_st_after],
            ds_ctx,
            fulldmd_mode="nix",
            mode_overrides={"AerosmithDup": "nix"},
            dmd_overrides={"AerosmithDup": "show"},
        )
        execute_109_plans(show_plans, dry_run=False)
        assert "- DMD:" in (aero_dir / "AerosmithDup.nix").read_text(encoding="utf-8")
        aero_st_shown = scan_109_tables(ds_dest_mig, ds_ctx, only=["AerosmithDup"])[0]
        assert aero_st_shown.dmd_visible is True and "nix" in aero_st_shown.dmd_targets, aero_st_shown

        hide_plans = plan_109_display_actions(
            [aero_st_shown],
            ds_ctx,
            fulldmd_mode="nix",
            mode_overrides={"AerosmithDup": "nix"},
            dmd_overrides={"AerosmithDup": "hide"},
        )
        execute_109_plans(hide_plans, dry_run=False)
        assert "- DMD:" not in (aero_dir / "AerosmithDup.nix").read_text(encoding="utf-8")
        aero_st_hidden = scan_109_tables(ds_dest_mig, ds_ctx, only=["AerosmithDup"])[0]
        assert aero_st_hidden.dmd_visible is False and aero_st_hidden.scoreview_mode == "nix-nodmd", aero_st_hidden
        assert aero_st_hidden.scoreview_preview is not None and aero_st_hidden.scoreview_preview["kind"] == "nix"
        assert aero_st_hidden.scoreview_preview["has_media"] is True and aero_st_hidden.scoreview_preview["rect"] is None

        # Read-only ScoreView previews for Global Default (With-DMD & Without-DMD) and 3-Screen B2S Native
        gd_dmd_st = scan_109_tables(ds_dest_mig, ds_ctx, only=["PlainDmdCab"])[0]
        assert gd_dmd_st.scoreview_preview is not None and gd_dmd_st.scoreview_preview["kind"] == "global-dmd"
        assert gd_dmd_st.scoreview_preview["edit_global"] is True and gd_dmd_st.scoreview_preview["rect"] is not None
        gd_nodmd_st = scan_109_tables(ds_dest_mig, ds_ctx, only=["HiddenDmdSS"])[0]
        assert gd_nodmd_st.scoreview_preview is not None and gd_nodmd_st.scoreview_preview["kind"] == "global-nodmd"
        assert gd_nodmd_st.scoreview_preview["edit_global"] is True and gd_nodmd_st.scoreview_preview["rect"] is None
        b2s_nat_dir = ds_dest_mig / "TaxiNativePrev"
        b2s_nat_dir.mkdir(parents=True, exist_ok=True)
        (b2s_nat_dir / "TaxiNativePrev.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "taxi_l4"\n'}})
        )
        (b2s_nat_dir / "TaxiNativePrev.directb2s").write_text(space_b2s.read_text(encoding="utf-8"), encoding="utf-8")
        (b2s_nat_dir / "TaxiNativePrev.ini").write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")
        b2s_nat_st = scan_109_tables(ds_dest_mig, ds_ctx, only=["TaxiNativePrev"])[0]
        assert b2s_nat_st.scoreview_mode == "b2s-native" and b2s_nat_st.b2s_self_contained is True
        assert b2s_nat_st.scoreview_preview is not None and b2s_nat_st.scoreview_preview["kind"] == "b2s"
        assert b2s_nat_st.scoreview_preview["has_media"] is True and b2s_nat_st.scoreview_preview["canvas"] == [1260, 945]

        # 18) Virtual-Topper PuP-Pack + restored 3-screen B2S PuP-Off fallback (e.g., AC-DC LUCI Premium):
        #     Priority.PUP=40 + Priority.B2S=35 with embedded B2S overlay must stay pup-real / b2s-overlay
        #     and NOT be falsely flagged as "3-screen B2S ScoreView missing Priority.B2S = 40"
        acdc_dir = ds_dest_mig / "ACDC_Luci_Fallback"
        acdc_pup = acdc_dir / "pupvideos" / "acd_170hc"
        acdc_pup.mkdir(parents=True, exist_ok=True)
        (acdc_dir / "ACDC_Luci_Fallback.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "acd_170hc"\n'}})
        )
        (acdc_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "0,Topper,,,0,ForceBack,,\"5,10,2,80,35\"\r\n"
            "2,Backglass,Backglass,ACDC.mp4,1,ForceBack,,\r\n"
            "5,FullDMD,FullDMD_VPX109,bg.mp4,1,ForceBack,,\r\n",
            encoding="utf-8",
        )
        (acdc_pup / "displays.pup").write_text(
            '{"Displays":[{"Target":"ScoreView","X":72,"Y":588,"W":1776,"H":444}]}\n', encoding="utf-8"
        )
        acdc_b2s = acdc_dir / "ACDC_Luci_Fallback.directb2s"
        acdc_b2s.write_bytes(
            (
                '<?xml version="1.0" encoding="utf-8"?>\r\n'
                '<DirectB2SData Version="1.3">\r\n'
                '  <DMDType Value="3" />\r\n'
                '  <Images>\r\n'
                f'    <BackglassImage Value="{base64.b64encode(b"ACDC_BG_" * 40).decode("ascii")}" />\r\n'
                f'    <DMDImage Value="{dup_b64}" />\r\n'
                '  </Images>\r\n'
                + old_ov_xml.decode("utf-8")
                + "\r\n</DirectB2SData>\r\n"
            ).encode("utf-8")
        )
        (acdc_dir / f"ACDC_Luci_Fallback{B2S_OVERLAY_SIDECAR_SUFFIX}").write_bytes(
            render_b2s_overlay_sidecar_json((1920, 1080), (72, 588, 1776, 444), (1260, 945), "128,32", old_ov_xml)
        )
        (acdc_dir / "ACDC_Luci_Fallback.ini").write_text(
            "[ScoreView]\nPriority.PUP = 40\nPriority.B2S = 35\n", encoding="utf-8"
        )
        acdc_st = scan_109_tables(ds_dest_mig, ds_ctx, only=["ACDC_Luci_Fallback"])[0]
        assert acdc_st.scoreview_mode == "pup-real", acdc_st
        assert acdc_st.pup_off_mode == "b2s-overlay", acdc_st
        assert acdc_st.needs_attention is False, acdc_st

        # 19) Regressions from v1.2.0-rc3 cabinet testing:
        #   a) Hook (8:1 Data East 1776x222 and Free 1500x300 .nix rects must not revert to 4:1 888x222)
        tiny_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            + struct.pack(">II", 1920, 1080)
            + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00"
        )
        hook_dir = ds_dest_mig / "Hook_DE_1992"
        (hook_dir / "medias").mkdir(parents=True, exist_ok=True)
        (hook_dir / "Hook_DE_1992.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "hook_500"\n'}})
        )
        (hook_dir / "medias" / "(Nixie) Hook_DE_1992.png").write_bytes(tiny_png)
        # Legacy .nix (without # dmd-rect:) written with 4:1/8:1/3:1 blocks from 1776x222 -> must read back 1776x222
        legacy_hook_nix = (
            "# Static FullDMD layout for Hook_DE_1992 (generated by vpx109-migrator)\n"
            "# bg-source: table\n\n"
            "- ScoreView\n\tWidth: 1920\n\tHeight: 1080\n\tFit: Contain\n\n\tVisuals:\n"
            "\t\t- Picture:\n\t\t\tRect: [0, 0, 1920, 1080]\n\t\t\tImage: ./medias/(Nixie) Hook_DE_1992.png\n"
            "\t\t- DMD:\n\t\t\tRect: [516, 429, 888, 222]\n\t\t\tStyle: Neon Plasma\n\t\t\tSize: [128, 32]\n\n"
            "- ScoreView\n\tWidth: 1920\n\tHeight: 1080\n\tFit: Contain\n\n\tVisuals:\n"
            "\t\t- Picture:\n\t\t\tRect: [0, 0, 1920, 1080]\n\t\t\tImage: ./medias/(Nixie) Hook_DE_1992.png\n"
            "\t\t- DMD:\n\t\t\tRect: [72, 429, 1776, 222]\n\t\t\tStyle: Neon Plasma\n\t\t\tSize: [128, 16]\n"
        )
        (hook_dir / "Hook_DE_1992.nix").write_text(legacy_hook_nix, encoding="utf-8")
        hook_st0 = scan_109_tables(ds_dest_mig, ds_ctx, only=["Hook_DE_1992"])[0]
        assert hook_st0.dmd_targets["nix"]["rect"] == [72, 429, 1776, 222], hook_st0.dmd_targets
        # Updating to 8:1 (1776x222) and Free (1500x300) preserves exact rect across rescan
        manage_109_update_dmd_position_action(ds_dest_mig, ds_ctx, "Hook_DE_1992", "nix", (72, 400, 1776, 222), dry_run=False)
        hook_st1 = scan_109_tables(ds_dest_mig, ds_ctx, only=["Hook_DE_1992"])[0]
        assert hook_st1.dmd_targets["nix"]["rect"] == [72, 400, 1776, 222], hook_st1.dmd_targets
        manage_109_update_dmd_position_action(ds_dest_mig, ds_ctx, "Hook_DE_1992", "nix", (210, 390, 1500, 300), dry_run=False)
        hook_st2 = scan_109_tables(ds_dest_mig, ds_ctx, only=["Hook_DE_1992"])[0]
        assert hook_st2.dmd_targets["nix"]["rect"] == [210, 390, 1500, 300], hook_st2.dmd_targets
        hook_nix_txt = (hook_dir / "Hook_DE_1992.nix").read_text(encoding="utf-8")
        assert "# dmd-rect: 210,390,1500,300" in hook_nix_txt and "Rect: [210, 390, 1500, 300]" in hook_nix_txt

        #   b) El Dorado (non-full-frame 586x134 B2S 3rd screen + backglass scores + stale .nix/empty PuP):
        #      must classify as b2s-native with dmd_visible=False, no DMD targets, and B2S 3rd-screen preview
        eld_dir = ds_dest_mig / "ElDorado_B2S3"
        (eld_dir / "medias").mkdir(parents=True, exist_ok=True)
        (eld_dir / "pupvideos" / "eldorado").mkdir(parents=True, exist_ok=True)
        (eld_dir / "ElDorado_B2S3.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "eldorado"\n'}})
        )
        (eld_dir / "medias" / "(Nixie) ElDorado_B2S3.png").write_bytes(tiny_png)
        (eld_dir / "ElDorado_B2S3.nix").write_text(
            render_nix_layout(1920, 1080, "./medias/(Nixie) ElDorado_B2S3.png", (72, 588, 1776, 444), table_stem="ElDorado_B2S3"),
            encoding="utf-8",
        )
        (eld_dir / "pupvideos" / "eldorado" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,,,0,Off,,\r\n",
            encoding="utf-8",
        )
        (eld_dir / "pupvideos" / "eldorado" / "displays.pup").write_text(
            '{"Displays":[{"Target":"ScoreView","X":72,"Y":588,"W":1776,"H":444}]}\n', encoding="utf-8"
        )
        eld_dmd_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            + struct.pack(">II", 586, 134)
            + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00"
        )
        (eld_dir / "ElDorado_B2S3.directb2s").write_bytes(
            (
                '<?xml version="1.0" encoding="utf-8"?>\r\n'
                '<DirectB2SData Version="1.3">\r\n'
                '  <DMDType Value="3" />\r\n'
                '  <Scores><Score ID="1" Parent="Backglass" Digits="6" /></Scores>\r\n'
                '  <Images>\r\n'
                f'    <BackglassImage Value="{base64.b64encode(b"ELD_BG_" * 40).decode("ascii")}" />\r\n'
                f'    <DMDImage Value="{base64.b64encode(eld_dmd_png).decode("ascii")}" />\r\n'
                '  </Images>\r\n'
                '</DirectB2SData>\r\n'
            ).encode("utf-8")
        )
        (eld_dir / "ElDorado_B2S3.ini").write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")
        eld_st = scan_109_tables(ds_dest_mig, ds_ctx, only=["ElDorado_B2S3"])[0]
        assert eld_st.scoreview_mode == "b2s-native", eld_st
        assert eld_st.dmd_visible is False, eld_st
        assert eld_st.dmd_targets == {}, eld_st.dmd_targets
        assert eld_st.scoreview_preview is not None and eld_st.scoreview_preview["kind"] == "b2s", eld_st.scoreview_preview
        assert eld_st.scoreview_preview["canvas"] == [586, 134] and eld_st.scoreview_preview["rect"] is None
        assert eld_st.needs_attention is False, eld_st

        #   c) Elvira House of Horrors (Backglass-only PuP + default-nodmd .nix):
        #      must classify as global-default-nodmd (not nix-nodmd) with global-nodmd preview
        elv_dir = ds_dest_mig / "Elvira_BG_PuP"
        elv_pup = elv_dir / "pupvideos" / "eatpm_l4_pup"
        elv_pup.mkdir(parents=True, exist_ok=True)
        (elv_dir / "Elvira_BG_PuP.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "eatpm_l4"\nConst cPuPPack = "eatpm_l4_pup"\n'}})
        )
        (elv_pup / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,BG,bg.mp4,1,ForceBack,,\r\n",
            encoding="utf-8",
        )
        from ..displays import nix_relative_image_path

        nodmd_rel = nix_relative_image_path(elv_dir, ds_ctx.nixie_defaults.nodmd_image_path)
        (elv_dir / "Elvira_BG_PuP.nix").write_text(
            render_nix_layout(
                1920,
                1080,
                nodmd_rel,
                (0, 0, 1920, 1080),
                table_stem="Elvira_BG_PuP",
                include_dmd=False,
                include_picture=True,
                bg_source="default-nodmd",
            ),
            encoding="utf-8",
        )
        elv_st = scan_109_tables(ds_dest_mig, ds_ctx, only=["Elvira_BG_PuP"])[0]
        assert elv_st.scoreview_mode == "global-default-nodmd", elv_st
        assert elv_st.dmd_visible is False and elv_st.dmd_targets == {}, elv_st
        assert elv_st.scoreview_preview is not None and elv_st.scoreview_preview["kind"] == "global-nodmd", elv_st.scoreview_preview
        assert elv_st.scoreview_preview["has_media"] is True

        #   d) Firepower (PinMAME SS table with backglass scores and NO .nix on disk yet):
        #      must honestly report dmd_visible=True + preview + needs_attention, and Fix writes Picture-only .nix
        fp_dir = ds_dest_mig / "Firepower_SS_1980"
        (fp_dir / "medias").mkdir(parents=True, exist_ok=True)
        (fp_dir / "Firepower_SS_1980.vpx").write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'Const cGameName = "frpwr_b7"\nLoadVPM "01560000", "S6.VBS", 3.26\n'}}
            )
        )
        (fp_dir / "medias" / "(Nixie) Firepower_SS_1980.png").write_bytes(tiny_png)
        (fp_dir / "Firepower_SS_1980.directb2s").write_bytes(
            (
                '<?xml version="1.0" encoding="utf-8"?>\r\n'
                '<DirectB2SData Version="1.3">\r\n'
                '  <DMDType Value="0" />\r\n'
                '  <Scores><Score ID="1" Parent="Backglass" Digits="6" /></Scores>\r\n'
                '  <Images>\r\n'
                f'    <BackglassImage Value="{base64.b64encode(b"FP_BG_" * 40).decode("ascii")}" />\r\n'
                '  </Images>\r\n'
                '</DirectB2SData>\r\n'
            ).encode("utf-8")
        )
        fp_st_before = scan_109_tables(ds_dest_mig, ds_ctx, only=["Firepower_SS_1980"])[0]
        assert fp_st_before.b2s_has_backglass_scores is True and fp_st_before.uses_vpinmame is True
        assert fp_st_before.scoreview_mode == "global-default-dmd", fp_st_before
        assert fp_st_before.dmd_visible is True and fp_st_before.needs_attention is True, fp_st_before
        assert fp_st_before.scoreview_preview is not None and fp_st_before.scoreview_preview["kind"] == "global-dmd"
        fp_fix_plans = plan_109_display_actions(
            [fp_st_before],
            ds_ctx,
            fulldmd_mode="nix",
            mode_overrides={"Firepower_SS_1980": "nix"},
            dmd_overrides={"Firepower_SS_1980": "hide"},
        )
        execute_109_plans(fp_fix_plans, dry_run=False)
        fp_st_after = scan_109_tables(ds_dest_mig, ds_ctx, only=["Firepower_SS_1980"])[0]
        assert fp_st_after.scoreview_mode == "nix-nodmd", fp_st_after
        assert fp_st_after.dmd_visible is False and fp_st_after.needs_attention is False, fp_st_after
        assert fp_st_after.scoreview_preview is not None and fp_st_after.scoreview_preview["kind"] == "nix"
        assert fp_st_after.scoreview_preview["has_media"] is True and fp_st_after.scoreview_preview["rect"] is None

        # 20) Colorized alphanumeric/segmented ROM (Serum .cROMc) on 3-screen B2S with <Score Parent="DMD">
        #     (e.g. Bad Cats with new full-frame speaker-panel B2S):
        #     defaults to B2S + ScoreView <DMD> overlay with editable location, AND supports switching
        #     cleanly to Nixie (.nix), Animated Video (pup-video + B2S fallback), Global Default, and back to B2S.
        bc_dir = ds_dest_mig / "BadCats_Serum"
        (bc_dir / "medias").mkdir(parents=True, exist_ok=True)
        (bc_dir / "serum" / "bcats_l5").mkdir(parents=True, exist_ok=True)
        (bc_dir / "BadCats_Serum.vpx").write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'Const cGameName = "bcats_l5"\nLoadVPM "01560000", "S11.VBS", 3.26\n'}}
            )
        )
        (bc_dir / "serum" / "bcats_l5" / "bcats_l5.cROMc").write_bytes(b"SERUM_DUMMY")
        (bc_dir / "medias" / "(Nixie) BadCats_Serum.png").write_bytes(tiny_png)
        (bc_dir / "medias" / "(ScoreView) BadCats_Serum.mp4").write_bytes(b"FAKE_MP4")
        bc_b2s_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            + struct.pack(">II", 1280, 720)
            + b"\x08\x02\x00\x00\x00\x00\x00\x00\x00"
        )
        (bc_dir / "BadCats_Serum.directb2s").write_bytes(
            (
                '<?xml version="1.0" encoding="utf-8"?>\r\n'
                '<DirectB2SData Version="1.3">\r\n'
                '  <DMDType Value="4" />\r\n'
                '  <Scores><Score Parent="DMD" ID="1" Digits="16" LocX="40" LocY="40" Width="1200" Height="90" /></Scores>\r\n'
                '  <Images>\r\n'
                f'    <BackglassImage Value="{base64.b64encode(b"BC_BG_" * 40).decode("ascii")}" />\r\n'
                f'    <DMDImage Value="{base64.b64encode(bc_b2s_png).decode("ascii")}" />\r\n'
                '  </Images>\r\n'
                '</DirectB2SData>\r\n'
            ).encode("utf-8")
        )
        (bc_dir / "BadCats_Serum.ini").write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")
        bc_st0 = scan_109_tables(ds_dest_mig, ds_ctx, only=["BadCats_Serum"])[0]
        assert bc_st0.has_colorization is True and bc_st0.colorization_kind == "serum", bc_st0
        assert bc_st0.b2s_self_contained is False and bc_st0.b2s_can_overlay is True, bc_st0
        assert bc_st0.scoreview_mode == "b2s-needs-overlay" and "b2s" in bc_st0.dmd_targets, bc_st0
        # Position colorized DMD directly on the new B2S 3rd screen (preserves <Score Parent="DMD"> too)
        manage_109_update_dmd_position_action(ds_dest_mig, ds_ctx, "BadCats_Serum", "b2s", (130, 420, 1020, 255), dry_run=False)
        bc_b2s_txt = (bc_dir / "BadCats_Serum.directb2s").read_text(encoding="utf-8")
        assert 'Parent="DMD"' in bc_b2s_txt and 'Target="ScoreView"' in bc_b2s_txt
        bc_st_b2s = scan_109_tables(ds_dest_mig, ds_ctx, only=["BadCats_Serum"])[0]
        assert bc_st_b2s.scoreview_mode == "b2s-overlay" and bc_st_b2s.needs_attention is False, bc_st_b2s
        assert bc_st_b2s.dmd_targets["b2s"]["rect"] == [130, 420, 1020, 255], bc_st_b2s.dmd_targets
        # Switch to Static PNG (.nix) -> overrides B2S cleanly without false Priority.B2S warning
        bc_nix_plans = plan_109_display_actions(
            [bc_st_b2s], ds_ctx, fulldmd_mode="nix", mode_overrides={"BadCats_Serum": "nix"}
        )
        execute_109_plans(bc_nix_plans, dry_run=False)
        bc_st_nix = scan_109_tables(ds_dest_mig, ds_ctx, only=["BadCats_Serum"])[0]
        assert bc_st_nix.scoreview_mode == "nix" and bc_st_nix.needs_attention is False, bc_st_nix
        assert "nix" in bc_st_nix.dmd_targets and bc_st_nix.b2s_has_3rd_dmd is True, bc_st_nix
        assert "Target=\"ScoreView\"" not in (bc_dir / "BadCats_Serum.directb2s").read_text(encoding="utf-8")
        # Switch to Animated Video (pup-video) with B2S PuP-Off fallback
        bc_pup_plans = plan_109_display_actions(
            [bc_st_nix],
            ds_ctx,
            fulldmd_mode="pup-video",
            mode_overrides={"BadCats_Serum": "pup-video"},
            pup_off_fallback=True,
            fallback_overrides={"BadCats_Serum": "b2s"},
        )
        execute_109_plans(bc_pup_plans, dry_run=False)
        bc_st_pup = scan_109_tables(ds_dest_mig, ds_ctx, only=["BadCats_Serum"])[0]
        assert bc_st_pup.scoreview_mode == "pup-video" and bc_st_pup.pup_off_mode == "b2s-overlay", bc_st_pup
        assert bc_st_pup.needs_attention is False and "pup" in bc_st_pup.dmd_targets and "b2s" in bc_st_pup.dmd_targets, bc_st_pup
        # Switch to Global Default -> prefers Nixie over B2S cleanly
        bc_gd_plans = plan_109_display_actions(
            [bc_st_pup], ds_ctx, fulldmd_mode="global-default", mode_overrides={"BadCats_Serum": "global-default"}
        )
        execute_109_plans(bc_gd_plans, dry_run=False)
        bc_st_gd = scan_109_tables(ds_dest_mig, ds_ctx, only=["BadCats_Serum"])[0]
        assert bc_st_gd.scoreview_mode == "global-default-dmd" and bc_st_gd.needs_attention is False, bc_st_gd
        # Switch back to 3-Screen B2S + DMD Overlay
        bc_back_plans = plan_109_display_actions(
            [bc_st_gd], ds_ctx, fulldmd_mode="b2s-overlay", mode_overrides={"BadCats_Serum": "b2s-overlay"}
        )
        execute_109_plans(bc_back_plans, dry_run=False)
        bc_st_back = scan_109_tables(ds_dest_mig, ds_ctx, only=["BadCats_Serum"])[0]
        assert bc_st_back.scoreview_mode == "b2s-overlay" and bc_st_back.needs_attention is False, bc_st_back
        assert "b2s" in bc_st_back.dmd_targets, bc_st_back

        # 2-screen backglass-score table with Serum colorization keeps has_dmd=True (does not mask color DMD)
        hs_dir = ds_dest_mig / "HighSpeed_Serum2S"
        (hs_dir / "serum" / "hs_l4").mkdir(parents=True, exist_ok=True)
        (hs_dir / "HighSpeed_Serum2S.vpx").write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'Const cGameName = "hs_l4"\nLoadVPM "01560000", "S11.VBS", 3.26\n'}}
            )
        )
        (hs_dir / "serum" / "hs_l4" / "hs_l4.cROMc").write_bytes(b"SERUM_HS")
        (hs_dir / "HighSpeed_Serum2S.directb2s").write_bytes(
            (
                '<?xml version="1.0" encoding="utf-8"?>\r\n'
                '<DirectB2SData Version="1.3">\r\n'
                '  <DMDType Value="0" />\r\n'
                '  <Scores><Score ID="1" Parent="Backglass" Digits="7" /></Scores>\r\n'
                '  <Images>\r\n'
                f'    <BackglassImage Value="{base64.b64encode(b"HS_BG_" * 40).decode("ascii")}" />\r\n'
                '  </Images>\r\n'
                '</DirectB2SData>\r\n'
            ).encode("utf-8")
        )
        hs_st = scan_109_tables(ds_dest_mig, ds_ctx, only=["HighSpeed_Serum2S"])[0]
        assert hs_st.has_colorization is True and hs_st.has_dmd is True and hs_st.dmd_visible is True, hs_st
        assert hs_st.scoreview_mode == "global-default-dmd" and hs_st.needs_attention is False, hs_st

        # 21) v1.3.0: TableInfo, folder-name companions, VPS dual-level updates, VPU JojoDiff patching,
        #     Table Installer/Upgrader + Popper upsert, and Two-Way Media Sync
        v13_root = tbase / "v13_test"
        v13_dest = v13_root / "VPX109" / "Tables"
        v13_roms = v13_root / "CentralROMs"
        v13_pop_media = v13_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        v13_pop_db = v13_root / "PinUPSystem" / "PUPDatabase.db"
        v13_cache = v13_dest.parent / "_cache"
        for d in (v13_dest, v13_roms, v13_pop_media / "Wheel", v13_pop_media / "BackGlass", v13_pop_media / "Topper", v13_cache):
            d.mkdir(parents=True, exist_ok=True)

        # 21a. read_vpx_table_info() on synthetic CFB with UTF-16LE TableInfo streams
        ti_vpx_path = v13_root / "tableinfo_sample.vpx"
        ti_vpx_path.write_bytes(
            build_compound_file(
                {
                    "TableInfo": {
                        "TableName": "Medieval Madness".encode("utf-16-le"),
                        "AuthorName": "VPW".encode("utf-16-le"),
                        "TableVersion": "1.0.1".encode("utf-16-le"),
                        "ReleaseDate": "2024-05-01".encode("utf-16-le"),
                    },
                    "GameStg": {"GameData": b'Const cGameName = "mm_109c"\n'},
                }
            )
        )
        ti_parsed = read_vpx_table_info(ti_vpx_path)
        assert ti_parsed == {
            "TableName": "Medieval Madness",
            "AuthorName": "VPW",
            "TableVersion": "1.0.1",
            "ReleaseDate": "2024-05-01",
        }, ti_parsed

        # 21b. Folder-name companion resolution in scan_109_tables
        mm_folder_name = "Medieval Madness (Williams 1997)"
        mm_dir = v13_dest / mm_folder_name
        mm_dir.mkdir(parents=True, exist_ok=True)
        (mm_dir / "Medieval Madness VPW v1.0.1.vpx").write_bytes(ti_vpx_path.read_bytes())
        (mm_dir / f"{mm_folder_name}.directb2s").write_text(
            '<DirectB2SData Version="1.3"><DMDType Value="0" /></DirectB2SData>',
            encoding="utf-8",
        )
        (mm_dir / f"{mm_folder_name}.ini").write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")
        (mm_dir / f"{mm_folder_name}.nix").write_text("[Nix]\nVersion = 1\n", encoding="utf-8")
        (mm_dir / f"{mm_folder_name}.info").write_text(
            json.dumps(
                {
                    "Info": {"Title": "Old MM Title", "ROM": "mm_109c"},
                    "VPX": {"TableHash": "keep-vpx-hash"},
                    "User": {"Tags": ["Favorite"], "StartCount": 5},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        v13_ctx = build_manage109_context(v13_dest)
        mm_scanned = scan_109_tables(v13_dest, v13_ctx, only=[mm_folder_name])
        assert len(mm_scanned) == 1, mm_scanned
        mm_st = mm_scanned[0]
        assert mm_st.folder_name == mm_folder_name, mm_st
        assert mm_st.companion_stem == mm_folder_name, mm_st
        assert mm_st.stem == "Medieval Madness VPW v1.0.1", mm_st
        assert mm_st.has_info is True and mm_st.has_nix is True, mm_st
        assert mm_st.b2s_path == mm_dir / f"{mm_folder_name}.directb2s", mm_st.b2s_path
        # TableInfo/* is deferred from bulk scan (lazy-loaded on-demand in VPS Match modal)
        assert mm_st.vpx_info == {}, mm_st.vpx_info

        # 21b-2. Two-tier persistent scan cache (Tier 1 snapshot + Tier 2 binary meta)
        from .. import manage109 as _m109_mod
        cache_file = _m109_mod.default_scan_cache_path(v13_dest)
        snap_file = _m109_mod.default_scan_snapshot_path(v13_dest)
        assert cache_file.is_file(), f"expected scan cache at {cache_file}"
        assert snap_file.is_file(), f"expected scan snapshot cache at {snap_file}"
        _orig_extract = _m109_mod.extract_script
        _orig_b2s_insp = _m109_mod.directb2s_inspect
        _orig_lp_chk = _m109_mod.check_tree_path_lengths
        _call_counts = {"vpx": 0, "b2s": 0, "walk": 0}

        def _counting_extract(*a, **kw):
            _call_counts["vpx"] += 1
            return _orig_extract(*a, **kw)

        def _counting_b2s_insp(*a, **kw):
            _call_counts["b2s"] += 1
            return _orig_b2s_insp(*a, **kw)

        def _counting_lp_chk(*a, **kw):
            _call_counts["walk"] += 1
            return _orig_lp_chk(*a, **kw)

        _m109_mod.extract_script = _counting_extract
        _m109_mod.directb2s_inspect = _counting_b2s_insp
        _m109_mod.check_tree_path_lengths = _counting_lp_chk
        try:
            # Second scan on unchanged files hits Tier 1 snapshot (0 VPX, 0 B2S, 0 os.walk)
            st_hit: dict = {}
            mm_cached = scan_109_tables(v13_dest, v13_ctx, only=[mm_folder_name], stats_out=st_hit)
            assert len(mm_cached) == 1 and mm_cached[0].rom == mm_st.rom == "mm_109c", mm_cached
            assert st_hit == {"total": 1, "cached": 1, "scanned": 0, "force_full": 0}, st_hit
            assert _call_counts == {"vpx": 0, "b2s": 0, "walk": 0}, f"expected snapshot hit, got {_call_counts}"

            # load_cached_109_tables restores immediately with live Popper/VPS refresh
            v13_ctx.popper_109_stems = {mm_folder_name.casefold()}
            loaded_cached = _m109_mod.load_cached_109_tables(v13_dest, v13_ctx)
            assert len(loaded_cached) == 1 and loaded_cached[0].in_popper_109 is True, loaded_cached
            assert _call_counts == {"vpx": 0, "b2s": 0, "walk": 0}, _call_counts
            v13_ctx.popper_109_stems = None

            # Modifying .ini invalidates Tier 1 snapshot but still hits Tier 2 binary cache
            ini_mm = mm_dir / f"{mm_folder_name}.ini"
            ini_mm.write_text("[ScoreView]\nPriority.B2S = 40\n; updated\n", encoding="utf-8")
            st_ini: dict = {}
            mm_re_ini = scan_109_tables(v13_dest, v13_ctx, only=[mm_folder_name], stats_out=st_ini)
            assert len(mm_re_ini) == 1 and st_ini["scanned"] == 1 and st_ini["cached"] == 0, st_ini
            assert _call_counts == {"vpx": 0, "b2s": 0, "walk": 1}, f"expected Tier 2 hit on .ini edit, got {_call_counts}"

            # Updating .directb2s size invalidates ONLY the B2S binary cache entry
            b2s_mm = mm_dir / f"{mm_folder_name}.directb2s"
            b2s_mm.write_text(
                '<DirectB2SData Version="1.3"><DMDType Value="3" /><DMDImage Value="AAAA" /></DirectB2SData>',
                encoding="utf-8",
            )
            mm_re_b2s = scan_109_tables(v13_dest, v13_ctx, only=[mm_folder_name])
            assert len(mm_re_b2s) == 1 and mm_re_b2s[0].b2s_has_3rd_dmd is True, mm_re_b2s[0]
            assert _call_counts == {"vpx": 0, "b2s": 1, "walk": 2}, f"expected B2S-only reparse, got {_call_counts}"

            # Adding a local scripts/*.vbs invalidates ONLY the VPX binary cache entry
            (mm_dir / "scripts").mkdir(exist_ok=True)
            (mm_dir / "scripts" / "helper.vbs").write_text("' helper include\n", encoding="utf-8")
            mm_re_vpx = scan_109_tables(v13_dest, v13_ctx, only=[mm_folder_name])
            assert len(mm_re_vpx) == 1 and mm_re_vpx[0].rom == "mm_109c", mm_re_vpx[0]
            assert _call_counts == {"vpx": 1, "b2s": 1, "walk": 3}, f"expected VPX-only reparse, got {_call_counts}"

            # force_full=True bypasses BOTH Tier 1 and Tier 2 caches
            st_full: dict = {}
            mm_full = scan_109_tables(v13_dest, v13_ctx, only=[mm_folder_name], force_full=True, stats_out=st_full)
            assert len(mm_full) == 1 and st_full == {"total": 1, "cached": 0, "scanned": 1, "force_full": 1}, st_full
            assert _call_counts == {"vpx": 2, "b2s": 2, "walk": 4}, f"expected full reparse, got {_call_counts}"
        finally:
            _m109_mod.extract_script = _orig_extract
            _m109_mod.directb2s_inspect = _orig_b2s_insp
            _m109_mod.check_tree_path_lengths = _orig_lp_chk
            # Restore original files & clean up scripts/ for downstream tests
            (mm_dir / f"{mm_folder_name}.ini").write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")
            (mm_dir / f"{mm_folder_name}.directb2s").write_text(
                '<DirectB2SData Version="1.3"><DMDType Value="0" /></DirectB2SData>',
                encoding="utf-8",
            )
            (mm_dir / "scripts" / "helper.vbs").unlink(missing_ok=True)
            if (mm_dir / "scripts").is_dir():
                (mm_dir / "scripts").rmdir()

        # 21c. VPS-DB & Dual-Level Update Tracking (vps.py + manage_109_save_vps_link_action)
        vps_games = [
            {
                "id": "mm1997",
                "name": "Medieval Madness",
                "manufacturer": "Williams",
                "year": 1997,
                "ipdbUrl": "https://www.ipdb.org/machine.cgi?id=4032",
                "romFiles": [{"id": "r1", "version": "mm_109c"}],
                "tableFiles": [
                    {
                        "id": "tf_author_a",
                        "authors": ["Author A"],
                        "version": "1.0",
                        "updatedAt": 1000,
                        "tableFormat": "VPX",
                        "urls": [{"url": "https://example.com/mm-a"}],
                    },
                    {
                        "id": "tf_vpw",
                        "authors": ["VPW"],
                        "version": "1.2",
                        "updatedAt": 3000,
                        "tableFormat": "VPX",
                        "urls": [{"url": "https://example.com/mm-vpw"}],
                    },
                    {
                        "id": "tf_vpu",
                        "authors": ["Remixer"],
                        "version": "1.1",
                        "updatedAt": 2500,
                        "tableFormat": "VPX",
                        "features": ["VPU Patch"],
                        "comment": "VPU Remix patch",
                        "parentId": "tf_author_a",
                        "urls": [{"url": "https://example.com/mm-vpu"}],
                    },
                    {
                        "id": "tf_broken",
                        "authors": ["BrokenAuthor"],
                        "version": "9.9",
                        "updatedAt": 9999,
                        "tableFormat": "VPX",
                        "broken": True,
                    },
                    {
                        "id": "tf_fp",
                        "authors": ["FPAuthor"],
                        "version": "5.0",
                        "updatedAt": 8888,
                        "tableFormat": "FP",
                    },
                ],
            }
        ]
        (v13_cache / "vpsdb.json").write_text(json.dumps(vps_games), encoding="utf-8")
        (v13_cache / "vps_meta.json").write_text(json.dumps({"last_updated": 3500}), encoding="utf-8")
        vps_cat = VpsCatalog.from_cache(v13_cache)
        assert vps_cat.last_updated == 3500 and len(vps_cat.games) == 1

        sugg = suggest_vps_matches(
            vps_cat,
            folder_name=mm_folder_name,
            vpx_stem="Medieval Madness Author A v1.0",
            rom="mm_109c",
            table_info={"TableName": "Medieval Madness", "AuthorName": "Author A", "TableVersion": "1.0"},
        )
        assert len(sugg) == 1 and sugg[0]["vps_id"] == "mm1997", sugg
        assert sugg[0]["confidence"] == "exact" and "exact-rom" in sugg[0]["match_reasons"], sugg[0]
        assert sugg[0]["best_file_id"] == "tf_author_a", sugg[0]

        st_alt_newer = evaluate_table_vps_status(
            vps_cat,
            vps_id="mm1997",
            vps_file_id="tf_author_a",
            installed_version="1.0",
            installed_updated_at=1000,
        )
        # Same-day UTC midnight truncation must NOT trigger Update Available when version matches
        real_day_cat = VpsCatalog(
            [
                {
                    "id": "daytest",
                    "name": "Day Test",
                    "tableFiles": [
                        {
                            "id": "tf_day",
                            "authors": ["VPW"],
                            "version": "2.0",
                            "updatedAt": 1750012345000,  # 2025-06-15T18:32:25Z
                            "tableFormat": "VPX",
                        }
                    ],
                }
            ]
        )
        st_old_ver = evaluate_table_vps_status(
            real_day_cat,
            vps_id="daytest",
            vps_file_id="tf_day",
            installed_version="1.5",
            installed_updated_at=1749945600000,  # 2025-06-15T00:00:00Z
            manual_version=True,
        )
        assert st_old_ver["matched_update_available"] is True, st_old_ver
        st_back_cur = evaluate_table_vps_status(
            real_day_cat,
            vps_id="daytest",
            vps_file_id="tf_day",
            installed_version="2.0",
            installed_updated_at=1749945600000,  # same UTC day midnight
            manual_version=True,
        )
        assert st_back_cur["matched_update_available"] is False and st_back_cur["status"] == "up-to-date", st_back_cur
        assert st_alt_newer["matched_update_available"] is False, st_alt_newer
        assert st_alt_newer["alt_newer_available"] is True, st_alt_newer
        assert st_alt_newer["status"] == "alt-newer", st_alt_newer
        alt_ids = [r["file_id"] for r in st_alt_newer["alt_newer_releases"]]
        assert alt_ids == ["tf_vpw", "tf_vpu"], alt_ids  # ignores broken and FP

        st_manual_upd = evaluate_table_vps_status(
            vps_cat,
            vps_id="mm1997",
            vps_file_id="tf_author_a",
            installed_version="0.9",
            installed_updated_at=1000,
            manual_version=True,
        )
        assert st_manual_upd["matched_update_available"] is True and st_manual_upd["status"] == "update", st_manual_upd

        st_game_only = evaluate_table_vps_status(
            vps_cat,
            vps_id="mm1997",
            vps_file_id="",
        )
        assert st_game_only["status"] == "game-only", st_game_only
        assert st_game_only["alt_newer_available"] is False, st_game_only
        assert st_game_only["alt_baseline_source"] == "", st_game_only
        hint_ids = [r["file_id"] for r in st_game_only["alt_newer_releases"]]
        assert hint_ids == ["tf_vpw", "tf_vpu", "tf_author_a"], hint_ids

        # Game-only fallback baseline: installed_at -> fallback_file_mtime (with UTC calendar-day tolerance)
        st_game_inst_older = evaluate_table_vps_status(
            real_day_cat,
            vps_id="daytest",
            vps_file_id="",
            installed_at=1749859200000,  # 2025-06-14T00:00:00Z (1 day before tf_day)
        )
        assert st_game_inst_older["alt_newer_available"] is True, st_game_inst_older
        assert st_game_inst_older["status"] == "alt-newer", st_game_inst_older
        assert st_game_inst_older["alt_baseline_source"] == "installed_at", st_game_inst_older
        assert st_game_inst_older["alt_baseline_at"] == 1749859200000, st_game_inst_older

        st_game_inst_sameday = evaluate_table_vps_status(
            real_day_cat,
            vps_id="daytest",
            vps_file_id="",
            installed_at=1749945600000,  # 2025-06-15T00:00:00Z (same calendar day as tf_day)
        )
        assert st_game_inst_sameday["alt_newer_available"] is False, st_game_inst_sameday
        assert st_game_inst_sameday["status"] == "game-only", st_game_inst_sameday

        st_game_mtime_older = evaluate_table_vps_status(
            real_day_cat,
            vps_id="daytest",
            vps_file_id="",
            fallback_file_mtime=1749859200000,  # 2025-06-14
        )
        assert st_game_mtime_older["alt_newer_available"] is True, st_game_mtime_older
        assert st_game_mtime_older["status"] == "alt-newer", st_game_mtime_older
        assert st_game_mtime_older["alt_baseline_source"] == "vpx_mtime", st_game_mtime_older

        # Explicit installed_at takes priority over older fallback_file_mtime
        st_game_prio = evaluate_table_vps_status(
            real_day_cat,
            vps_id="daytest",
            vps_file_id="",
            installed_at=1749945600000,  # same day -> no update
            fallback_file_mtime=1749859200000,  # older -> ignored because installed_at exists
        )
        assert st_game_prio["alt_newer_available"] is False, st_game_prio
        assert st_game_prio["alt_baseline_source"] == "installed_at", st_game_prio

        st_no_vpu = evaluate_table_vps_status(
            vps_cat,
            vps_id="mm1997",
            vps_file_id="tf_author_a",
            installed_version="1.0",
            installed_updated_at=1000,
            exclude_vpu_patch=True,
        )
        assert [r["file_id"] for r in st_no_vpu["alt_newer_releases"]] == ["tf_vpw"], st_no_vpu

        # manage_109_save_vps_link_action preserves VPX and User blocks and updates migration_state.json
        v13_ctx.vps_catalog = vps_cat
        link_res = manage_109_save_vps_link_action(
            v13_dest,
            v13_ctx,
            mm_folder_name,
            vps_id="mm1997",
            vps_file_id="tf_author_a",
        )
        assert link_res["vps_status"]["status"] == "alt-newer", link_res
        saved_info_doc = json.loads((mm_dir / f"{mm_folder_name}.info").read_text(encoding="utf-8"))
        assert saved_info_doc["VPX"] == {"TableHash": "keep-vpx-hash"}, saved_info_doc
        assert saved_info_doc["User"] == {"Tags": ["Favorite"], "StartCount": 5}, saved_info_doc
        assert saved_info_doc["Info"]["VPSId"] == "mm1997", saved_info_doc
        assert saved_info_doc["Info"]["VPSFileId"] == "tf_author_a", saved_info_doc
        assert saved_info_doc["Info"]["Version"] == "1.0", saved_info_doc
        mig_raw = json.loads(migration_state_path(v13_dest).read_text(encoding="utf-8"))["tables"]
        assert mig_raw[mm_folder_name.casefold()]["vps_id"] == "mm1997", mig_raw
        assert mig_raw[mm_folder_name.casefold()]["vps_file_id"] == "tf_author_a", mig_raw

        # 21d. Pure-Python JojoDiff VPU Patcher (vpupatch.py)
        def _jdiff_len(n: int) -> bytes:
            assert n >= 1
            if n <= 252:
                return bytes((n - 1,))
            if n <= 508:
                return bytes((252, n - 253))
            if n <= 65535:
                return bytes((253,)) + struct.pack(">H", n)
            return bytes((254,)) + struct.pack(">I", n)

        def _jdiff_escape(data: bytes) -> bytes:
            return data.replace(bytes((ESC,)), bytes((ESC, ESC)))

        def _build_synthetic_vpu_dif(base_bytes: bytes, target_bytes: bytes, marker_token: bytes) -> bytes:
            """Build a valid JojoDiff .dif covering EQL, MOD, INS, DEL, BKT, and ESC ESC."""
            assert len(base_bytes) == len(target_bytes)
            b_idx = base_bytes.index(marker_token)
            t_idx = b_idx
            # Verify bytes outside the marker line are identical
            seg_end = base_bytes.index(b"\n", b_idx) + 1
            assert base_bytes[:b_idx] == target_bytes[:t_idx]
            assert base_bytes[seg_end:] == target_bytes[seg_end:]
            b_seg = base_bytes[b_idx:seg_end]
            t_seg = target_bytes[t_idx:seg_end]
            assert len(b_seg) == len(t_seg) and len(b_seg) >= 24

            out = bytearray()
            # 1) EQL up to marker start
            if b_idx > 0:
                out.extend((ESC, EQL))
                out.extend(_jdiff_len(b_idx))
            # 2) MOD first 6 bytes (contains ESC byte 0xA7 so ESC ESC escaping is exercised)
            mod_part = t_seg[:6]
            out.extend((ESC, MOD))
            out.extend(_jdiff_escape(mod_part))
            # 3) DEL next 10 bytes from base
            out.extend((ESC, DEL))
            out.extend(_jdiff_len(10))
            # 4) BKT 4 bytes and EQL 4 bytes (net pos_org unchanged at b_idx + 16), then DEL 2 more?
            # Simpler: BKT 4 -> EQL 4 advances right back to pos_org = b_idx + 16,
            # while emitting those 4 base bytes into output!
            # We match target_bytes[t_idx + 6 : t_idx + 10] to base_bytes[b_idx + 12 : b_idx + 16].
            out.extend((ESC, BKT))
            out.extend(_jdiff_len(4))
            out.extend((ESC, EQL))
            out.extend(_jdiff_len(4))
            # 5) INS remaining bytes of target segment (len(t_seg) - 10) and DEL remaining base bytes (len(b_seg) - 16)
            rem_ins = t_seg[10:]
            out.extend((ESC, INS))
            out.extend(_jdiff_escape(rem_ins))
            rem_del = len(b_seg) - 16
            if rem_del > 0:
                out.extend((ESC, DEL))
                out.extend(_jdiff_len(rem_del))
            # 6) EQL tail of file
            tail_len = len(base_bytes) - seg_end
            if tail_len > 0:
                out.extend((ESC, EQL))
                out.extend(_jdiff_len(tail_len))
            return bytes(out)

        # Notice: bytes[12:16] of base_seg is b"COPY", which BKT 4 + EQL 4 copies into target[6:10]!
        base_script_line = b"' PATCH_LINECOPY1234_TAIL_BASE_PAD______\n"
        targ_script_line = b"' \xa7MODCOPY_INS_REMIX_VPU_LINE_1234______\n"
        assert len(base_script_line) == len(targ_script_line)
        base_cfb_bytes = build_compound_file(
            {
                "TableInfo": {"TableName": "PatchTable".encode("utf-16-le")},
                "GameStg": {"GameData": b'Const cGameName = "mm_109c"\n' + base_script_line},
            }
        )
        targ_cfb_bytes = build_compound_file(
            {
                "TableInfo": {"TableName": "PatchTable".encode("utf-16-le")},
                "GameStg": {"GameData": b'Const cGameName = "mm_109c"\n' + targ_script_line},
            }
        )
        patch_base_p = v13_root / "base_patch.vpx"
        patch_dif_p = v13_root / "remix.dif"
        patch_out_p = v13_root / "patched_out.vpx"
        patch_base_p.write_bytes(base_cfb_bytes)
        dif_bytes = _build_synthetic_vpu_dif(base_cfb_bytes, targ_cfb_bytes, b"' PATCH_LINE")
        assert bytes((ESC, ESC)) in dif_bytes, "Expected ESC ESC escaping in synthetic patch"
        patch_dif_p.write_bytes(dif_bytes)

        res_patch = apply_vpu_patch(patch_base_p, patch_dif_p, patch_out_p, validate_vpx=True)
        assert res_patch == patch_out_p and patch_out_p.read_bytes() == targ_cfb_bytes

        # Mismatched base (truncated AND wrong same-size non-CFB) must raise VpuPatchMismatchError and leave no output
        bad_short = v13_root / "wrong_short.vpx"
        bad_short.write_bytes(b"too-short")
        bad_out = v13_root / "should_not_exist.vpx"
        try:
            apply_vpu_patch(bad_short, patch_dif_p, bad_out, validate_vpx=True)
            raise AssertionError("Expected VpuPatchMismatchError for short base file")
        except VpuPatchMismatchError:
            pass
        assert not bad_out.exists(), "Failed patch must not leave stray output file"

        bad_corrupt = v13_root / "wrong_same_size.vpx"
        bad_corrupt.write_bytes(b"X" * len(base_cfb_bytes))
        try:
            apply_vpu_patch(bad_corrupt, patch_dif_p, bad_out, validate_vpx=True)
            raise AssertionError("Expected VpuPatchMismatchError for invalid CFB output")
        except VpuPatchMismatchError:
            pass
        assert not bad_out.exists(), "Failed CFB validation must not leave stray output file"

        # 21e. Guided Table Installer & Upgrader + Central ROM Bank + Popper Upsert (installer.py & popper.py)
        (v13_roms / "mm_109c.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (v13_roms / "poto_a32.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        alias_check = resolve_central_roms("poto", [v13_roms])
        assert alias_check["alias_entry"] == ("poto", "poto_a32"), alias_check
        assert [c["name"] for c in alias_check["found_central"]] == ["poto_a32.zip"], alias_check

        # Fresh SQLite PUPDatabase.db matching Popper's Emulators, Games, PlayLists, PlayListDetails schema
        pconn = sqlite3.connect(str(v13_pop_db))
        try:
            pconn.executescript(
                """
                CREATE TABLE Emulators (
                    EMUID INTEGER PRIMARY KEY AUTOINCREMENT,
                    EmuName TEXT, Description TEXT, EmuDisplay TEXT,
                    DirGames TEXT, DirMedia TEXT, DirMediaShare TEXT,
                    DirGamesShare TEXT, DirRoms TEXT, DirRomsShare TEXT,
                    EmuLaunchDir TEXT, GamesExt TEXT, ImageExt TEXT, VideoExt TEXT,
                    Visible INTEGER, LaunchScript TEXT, PostScript TEXT,
                    KeepDisplays TEXT, EscapeKeyCode INTEGER, EmuVolume INTEGER,
                    CanPause INTEGER, AutoScanStartup INTEGER, SafeLaunch INTEGER,
                    SafeReturn INTEGER, IgnoreFileScan TEXT
                );
                CREATE TABLE Games (
                    GameID INTEGER PRIMARY KEY AUTOINCREMENT,
                    EMUID INTEGER, GameName TEXT, GameFileName TEXT, GameDisplay TEXT,
                    GameType TEXT, GameTheme TEXT, GameYear INTEGER, Manufact TEXT,
                    NumPlayers INTEGER, Author TEXT, GAMEVER TEXT, IPDBNum TEXT,
                    DesignedBy TEXT, CUSTOM2 TEXT,
                    TAGS TEXT, ROM TEXT, VISIBLE INTEGER, ALTEXE TEXT,
                    DateAdded TEXT, DateUpdated TEXT, GKeepDisplays TEXT, WEBGameID TEXT
                );
                CREATE TABLE PlayLists (
                    PlayListID INTEGER PRIMARY KEY AUTOINCREMENT,
                    PlayName TEXT, PlayDisplay TEXT, Visible INTEGER,
                    DisplayOrder INTEGER, PlayListParent INTEGER,
                    PlayListType INTEGER, PlayListSQL TEXT, UseDefaults INTEGER,
                    UglyList INTEGER, HideSysLists INTEGER
                );
                CREATE TABLE PlayListDetails (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT,
                    PlayListID INTEGER, GameID INTEGER, Visible INTEGER,
                    DisplayOrder INTEGER, LastPlayed TEXT, NumPlayed INTEGER, isFav INTEGER
                );
                INSERT INTO Emulators (EMUID, EmuName, DirGames, DirMedia, EmuLaunchDir, GamesExt, Visible, KeepDisplays)
                VALUES (1, 'Visual Pinball X', 'C:\\VPX\\Tables', 'C:\\PinUPSystem\\POPMedia\\Visual Pinball X', 'C:\\VPX', 'vpx', 1, '5');
                INSERT INTO PlayLists (PlayListID, PlayName, PlayDisplay, Visible, PlayListType)
                VALUES (1, 'Favorites', 'Favorites', 1, 0);
                """
            )
            pconn.commit()
        finally:
            pconn.close()

        inst_dest = v13_root / "InstallDest" / "Tables"
        inst_dest.mkdir(parents=True, exist_ok=True)
        inst_v1_vpx = build_compound_file(
            {
                "TableInfo": {
                    "TableName": "Medieval Madness".encode("utf-16-le"),
                    "AuthorName": "VPW".encode("utf-16-le"),
                    "TableVersion": "1.0.1".encode("utf-16-le"),
                },
                "GameStg": {"GameData": b'Const cGameName = "mm_109c"\n' + base_script_line},
            }
        )
        inst_zip = v13_root / "mm_vpw_101.zip"
        with zipfile.ZipFile(inst_zip, "w") as zf:
            zf.writestr("Medieval Madness VPW v1.0.1.vpx", inst_v1_vpx)
            zf.writestr("mm.directb2s", "<DirectB2SData><DMDType Value=\"0\" /></DirectB2SData>")
            zf.writestr("wheel.png", tiny_png)

        stage_root1 = v13_root / "stage1"
        items1, warn1 = classify_staged_paths([inst_zip], staging_root=stage_root1)
        assert not warn1 and len(items1) == 3, (items1, warn1)
        plan1 = plan_table_install(
            inst_dest,
            items1,
            vps_meta={
                "title": "Medieval Madness",
                "manufacturer": "Williams",
                "year": 1997,
                "version": "1.0.1",
                "authors": ["VPW"],
                "vps_id": "mm1997",
                "vps_file_id": "tf_vpw",
                "updated_at": 2000,
                "ipdb_id": "4032",
            },
            central_rom_dirs=[v13_roms],
            popper_db=v13_pop_db,
            popper_media=v13_pop_media,
            popper_playlists=[1],
        )
        assert plan1["is_upgrade"] is False and plan1["folder_name"] == mm_folder_name, plan1
        assert plan1["vpx_filename"] == "Medieval Madness VPW v1.0.1.vpx", plan1
        res1 = execute_table_install(plan1, run_scoreview_setup=False)
        assert res1["ok"] is True, res1

        inst_mm_dir = inst_dest / mm_folder_name
        assert (inst_mm_dir / "Medieval Madness VPW v1.0.1.vpx").is_file()
        assert (inst_mm_dir / f"{mm_folder_name}.directb2s").is_file()
        assert (inst_mm_dir / f"{mm_folder_name}.info").is_file()
        assert (inst_mm_dir / "medias" / f"(Wheel) {mm_folder_name}.png").read_bytes() == tiny_png
        assert (inst_mm_dir / "pinmame" / "roms" / "mm_109c.zip").is_file()
        assert (v13_pop_media / "Wheel" / "Medieval Madness VPW v1.0.1.png").read_bytes() == tiny_png

        pconn = sqlite3.connect(str(v13_pop_db))
        try:
            row1 = pconn.execute(
                "SELECT GameID, GameName, GameFileName, GAMEVER FROM Games WHERE GameName = ?",
                ("Medieval Madness VPW v1.0.1",),
            ).fetchone()
            assert row1 is not None, "Expected Popper Games row inserted with GameName == .vpx stem"
            gid1, gname1, gfile1, gver1 = row1
            assert gname1 == "Medieval Madness VPW v1.0.1", row1
            assert gfile1 == f"{mm_folder_name}\\Medieval Madness VPW v1.0.1.vpx", row1
            assert gver1 == "1.0.1", row1
        finally:
            pconn.close()

        # Upgrade to Medieval Madness VPW v1.0.2.vpx -> archives v1.0.1 outside Tables/, preserves companions, updates Popper GameName + POPMedia in place
        inst_v2_vpx_bytes = build_compound_file(
            {
                "TableInfo": {
                    "TableName": "Medieval Madness".encode("utf-16-le"),
                    "AuthorName": "VPW".encode("utf-16-le"),
                    "TableVersion": "1.0.2".encode("utf-16-le"),
                },
                "GameStg": {"GameData": b'Const cGameName = "mm_109c"\n' + base_script_line},
            }
        )
        v2_src_p = v13_root / "Medieval Madness VPW v1.0.2.vpx"
        v2_src_p.write_bytes(inst_v2_vpx_bytes)
        items2, warn2 = classify_staged_paths([v2_src_p], staging_root=v13_root / "stage2")
        assert not warn2 and len(items2) == 1
        plan2 = plan_table_install(
            inst_dest,
            items2,
            existing_folder=mm_folder_name,
            vps_meta={"version": "1.0.2", "updated_at": 3000},
            central_rom_dirs=[v13_roms],
            popper_db=v13_pop_db,
            popper_media=v13_pop_media,
        )
        assert plan2["is_upgrade"] is True, plan2
        res2 = execute_table_install(plan2, run_scoreview_setup=False)
        assert res2["ok"] is True and len(res2["archived_files"]) == 1, res2
        prev_mm_dir = inst_dest.parent / "_previous_versions" / mm_folder_name
        assert any(p.name.endswith("_Medieval Madness VPW v1.0.1.vpx") for p in prev_mm_dir.iterdir())
        assert not (inst_mm_dir / "Medieval Madness VPW v1.0.1.vpx").exists()
        assert (inst_mm_dir / "Medieval Madness VPW v1.0.2.vpx").is_file()
        assert (inst_mm_dir / f"{mm_folder_name}.directb2s").is_file()
        assert (inst_mm_dir / "medias" / f"(Wheel) {mm_folder_name}.png").is_file()
        assert (v13_pop_media / "Wheel" / "Medieval Madness VPW v1.0.2.png").read_bytes() == tiny_png
        assert not (v13_pop_media / "Wheel" / "Medieval Madness VPW v1.0.1.png").exists()

        pconn = sqlite3.connect(str(v13_pop_db))
        try:
            rows2 = pconn.execute(
                "SELECT GameID, GameName, GameFileName, GAMEVER FROM Games WHERE GameID = ?",
                (gid1,),
            ).fetchall()
            assert len(rows2) == 1 and rows2[0][0] == gid1, rows2
            assert rows2[0][1] == "Medieval Madness VPW v1.0.2", rows2
            assert rows2[0][2] == f"{mm_folder_name}\\Medieval Madness VPW v1.0.2.vpx", rows2
            assert rows2[0][3] == "1.0.2", rows2
        finally:
            pconn.close()

        # Auto VPU-Patch upgrade using a .dif patch against the installed v1.0.2 .vpx
        inst_v3_patched_bytes = build_compound_file(
            {
                "TableInfo": {
                    "TableName": "Medieval Madness".encode("utf-16-le"),
                    "AuthorName": "VPW".encode("utf-16-le"),
                    "TableVersion": "1.0.2".encode("utf-16-le"),
                },
                "GameStg": {"GameData": b'Const cGameName = "mm_109c"\n' + targ_script_line},
            }
        )
        v3_dif_p = v13_root / "Medieval Madness Remix v1.0.3.dif"
        v3_dif_p.write_bytes(_build_synthetic_vpu_dif(inst_v2_vpx_bytes, inst_v3_patched_bytes, b"' PATCH_LINE"))
        items3, warn3 = classify_staged_paths([v3_dif_p], staging_root=v13_root / "stage3")
        assert not warn3 and len(items3) == 1 and items3[0].kind == "vpu_patch", items3
        plan3 = plan_table_install(
            inst_dest,
            items3,
            existing_folder=mm_folder_name,
            vps_meta={"version": "1.0.3", "updated_at": 4000},
            central_rom_dirs=[v13_roms],
            popper_db=v13_pop_db,
            popper_media=v13_pop_media,
        )
        assert plan3["vpu_patch_info"] is not None and plan3["vpu_patch_info"]["size_fits"] is True, plan3["vpu_patch_info"]
        res3 = execute_table_install(plan3, run_scoreview_setup=False)
        assert res3["ok"] is True and res3["patched_vpx"].endswith("Medieval Madness Remix v1.0.3.vpx"), res3
        assert (inst_mm_dir / "Medieval Madness Remix v1.0.3.vpx").read_bytes() == inst_v3_patched_bytes
        assert any(p.name.endswith("_Medieval Madness VPW v1.0.2.vpx") for p in prev_mm_dir.iterdir())
        v3_info = read_info_vps_fields(inst_mm_dir / f"{mm_folder_name}.info")
        assert v3_info["base_file"].endswith("_Medieval Madness VPW v1.0.2.vpx"), v3_info

        # 21f. Two-Way Media Sync (media_sync.py)
        ms_root = v13_root / "media_sync_test"
        ms_dest = ms_root / "VPX109" / "Tables"
        ms_pop_media = ms_root / "POPMedia" / "Visual Pinball X"
        ms_foo_dir = ms_dest / "Foo"
        ms_foo_medias = ms_foo_dir / "medias"
        for d in (ms_foo_medias, ms_pop_media / "BackGlass", ms_pop_media / "Topper", ms_pop_media / "Wheel", ms_pop_media / "DMD"):
            d.mkdir(parents=True, exist_ok=True)
        (ms_foo_dir / "Foo.vpx").write_bytes(b"foo-vpx")

        # Popper-only -> 10.9 (BackGlass/Foo.mp4 -> medias/(Backglass) Foo.mp4)
        (ms_pop_media / "BackGlass" / "Foo.mp4").write_bytes(b"bg-mp4-data")
        # POPMedia\DMD holds Popper's generated high-score videos and must NEVER sync to VPX 10.9 medias/(DMD)
        (ms_pop_media / "DMD" / "Foo.mp4").write_bytes(b"popper-highscore-dmd-never-sync")
        # 10.9-only -> Popper (medias/(Topper) Foo.png -> Topper/Foo.png)
        (ms_foo_medias / "(Topper) Foo.png").write_bytes(b"topper-png-data")
        # (Nixie) Foo.png must NEVER sync to Popper
        (ms_foo_medias / "(Nixie) Foo.png").write_bytes(b"nixie-never-sync")
        # Conflict with 'newest' policy & extension upgrade (.png -> .mp4 archived to _replaced_media/)
        old_wheel = ms_foo_medias / "(Wheel) Foo.png"
        old_wheel.write_bytes(b"old-wheel-png")
        new_wheel = ms_pop_media / "Wheel" / "Foo.mp4"
        new_wheel.write_bytes(b"new-wheel-mp4")
        now_ts = time.time()
        os.utime(old_wheel, (now_ts - 120.0, now_ts - 120.0))
        os.utime(new_wheel, (now_ts, now_ts))

        ms_entries = [{"folder_name": "Foo", "stem": "Foo", "table_dir": ms_foo_dir}]
        ms_plan = plan_two_way_media_sync(
            ms_dest,
            ms_pop_media,
            table_entries=ms_entries,
            direction="both",
            conflict_policy="newest",
            archive_superseded=True,
        )
        assert all(it.slot not in {"nixie", "dmd"} and "(Nixie)" not in str(it.source_path or "") and "(DMD)" not in str(it.dest_path or "") for it in ms_plan.items), ms_plan.items
        by_slot = {it.slot: it for it in ms_plan.items}
        assert by_slot["backglass"].action == "copy_to_109", by_slot["backglass"]
        assert by_slot["topper"].action == "copy_to_popper", by_slot["topper"]
        assert by_slot["wheel"].action == "copy_to_109" and by_slot["wheel"].superseded_paths == [old_wheel], by_slot["wheel"]

        ms_exec = execute_two_way_media_sync(ms_plan, dry_run=False)
        assert ms_exec.failed_count == 0 and ms_exec.copied_to_109 == 2 and ms_exec.copied_to_popper == 1, ms_exec
        assert ms_exec.archived_count == 1, ms_exec
        assert (ms_foo_medias / "(Backglass) Foo.mp4").read_bytes() == b"bg-mp4-data"
        assert (ms_pop_media / "Topper" / "Foo.png").read_bytes() == b"topper-png-data"
        assert not (ms_pop_media / "Nixie").exists()
        assert (ms_foo_medias / "(Wheel) Foo.mp4").read_bytes() == b"new-wheel-mp4"
        assert not old_wheel.exists()
        assert (ms_dest / "_replaced_media" / "Foo" / "(Wheel) Foo.png").read_bytes() == b"old-wheel-png"

        # Post-sync re-plan shows everything in_sync
        ms_replan = plan_two_way_media_sync(
            ms_dest,
            ms_pop_media,
            table_entries=ms_entries,
            direction="both",
            conflict_policy="newest",
            archive_superseded=True,
        )
        assert ms_replan.to_109_count == 0 and ms_replan.to_popper_count == 0, ms_replan.items
        assert ms_replan.in_sync_count == 3, ms_replan.items

        # 22. Destination free disk space check & clarified PlayMusic guidance
        from ..executor import check_dest_disk_space
        nested_dest = v13_root / "brand_new_109" / "Tables"
        ds_ok = check_dest_disk_space(
            nested_dest,
            SizeEstimate(total_bytes=4096, copy_bytes=4096, mode_label="copy"),
            source_root=v13_root,
        )
        assert ds_ok["available"] is True and ds_ok["insufficient"] is False and ds_ok["free_bytes"] > 0, ds_ok
        ds_short = check_dest_disk_space(
            nested_dest,
            SizeEstimate(total_bytes=10**18, copy_bytes=10**18, mode_label="copy"),
            source_root=v13_root,
        )
        assert ds_short["available"] is True and ds_short["insufficient"] is True, ds_short
        assert ds_short["shortfall_bytes"] > 0 and "Not enough free disk space" in ds_short["warning"], ds_short
        ds_hl = check_dest_disk_space(
            nested_dest,
            SizeEstimate(total_bytes=10**18, copy_bytes=1024, link_bytes=10**18 - 1024, mode_label="hardlink"),
            source_root=v13_root,
        )
        assert ds_hl["same_drive"] is True and ds_hl["insufficient"] is False, ds_hl
        assert classify_warning(
            "4 PlayMusic call(s) build filenames dynamically in VBScript, so no music file was copied; "
            "if this table uses external MP3/OGG music (not ROM/AltSound/PuP audio), copy its files from 10.8 Music\\ into Foo\\music\\"
        ) == "action"

        # 23. Opt-in save_pac_key_to_vpx109_root() round-trip with synthetic dummy key
        from ..pac_bridge import resolve_pac_key as _rpk, save_pac_key_to_vpx109_root as _spk
        dummy_key = "0123456789abcdef0123456789abcdef"
        saved_key_path = _spk(nested_dest, dummy_key)
        assert saved_key_path == nested_dest.parent / "vni.key" and saved_key_path.is_file()
        got_key, got_src = _rpk(extra_search_dirs=(nested_dest.parent,))
        assert got_key == dummy_key and got_src == "vni.key", (got_key, got_src)

        # 24. Windows long-path formatting & resilient directory copy
        from .. import executor as _exec_mod
        short_win = "C:\\VP109\\Tables\\AFM\\afm.vpx"
        assert _exec_mod._format_win_long_path(short_win) == short_win
        long_win = "C:\\VP109\\Tables\\" + ("A" * 240) + "\\clip.wav"
        assert _exec_mod._format_win_long_path(long_win) == "\\\\?\\" + long_win
        assert _exec_mod._format_win_long_path("\\\\?\\" + long_win) == "\\\\?\\" + long_win
        long_unc = "\\\\pinballnas\\share\\" + ("B" * 240) + "\\clip.wav"
        assert _exec_mod._format_win_long_path(long_unc) == "\\\\?\\UNC\\pinballnas\\share\\" + ("B" * 240) + "\\clip.wav"

        # _copy_file_atomic succeeds even if copystat raises PermissionError
        cs_src = v13_root / "cs_src.bin"
        cs_dst = v13_root / "cs_dst.bin"
        cs_src.write_bytes(b"copy-resilience-test")
        _orig_copystat = _exec_mod.shutil.copystat
        try:
            def _fail_copystat(*_a, **_kw):
                raise PermissionError("simulated exFAT copystat denied")
            _exec_mod.shutil.copystat = _fail_copystat
            _exec_mod._copy_file_atomic(cs_src, cs_dst)
        finally:
            _exec_mod.shutil.copystat = _orig_copystat
        assert cs_dst.read_bytes() == b"copy-resilience-test"

        # _transfer_tree copies all healthy files even when one file fails with OSError
        tr_src = v13_root / "resilient_src"
        tr_dst = v13_root / "resilient_dst"
        (tr_src / "sub").mkdir(parents=True, exist_ok=True)
        (tr_src / "a_good.wav").write_bytes(b"good-a")
        (tr_src / "b_bad.wav").write_bytes(b"bad-b")
        (tr_src / "sub" / "c_good.wav").write_bytes(b"good-c")
        _orig_tf = _exec_mod._transfer_file
        try:
            def _flaky_tf(s, d, act):
                if s.name == "b_bad.wav":
                    raise OSError(206, "Filename too long")
                return _orig_tf(s, d, act)
            _exec_mod._transfer_file = _flaky_tf
            tree_err = ""
            try:
                _exec_mod._transfer_tree(tr_src, tr_dst, "COPY")
            except RuntimeError as exc:
                tree_err = str(exc)
        finally:
            _exec_mod._transfer_file = _orig_tf
        assert "1 of 3 file(s) failed" in tree_err and "2 succeeded" in tree_err and "b_bad.wav" in tree_err, tree_err
        assert (tr_dst / "a_good.wav").read_bytes() == b"good-a"
        assert (tr_dst / "sub" / "c_good.wav").read_bytes() == b"good-c"
        assert not (tr_dst / "b_bad.wav").exists()

        # 25. v1.3.0-rc3 backend features
        # 25a. _is_vpu_patch: parentId without "VPU Patch" feature is False; with "VPU Patch" is True
        assert _is_vpu_patch({"id": "tf_mod", "parentId": "tf_base", "features": ["VR", "Hybrid"]}) is False
        assert _is_vpu_patch({"id": "tf_mod_empty", "parentId": "tf_base"}) is False
        assert _is_vpu_patch({"id": "tf_patch", "parentId": "tf_base", "features": ["VPU Patch"]}) is True
        assert _is_vpu_patch({"id": "tf_patch_ci", "features": ["vpu patch"]}) is True

        # 25b. VPS release date uses createdAt (2022) over updatedAt (2026), falling back to updatedAt if missing
        ts_2022 = 1651363200000  # 2022-05-01T00:00:00Z
        ts_2026 = 1767225600000  # 2026-01-01T00:00:00Z
        assert _release_date_ms({"createdAt": ts_2022, "updatedAt": ts_2026}) == ts_2022
        assert _release_date_ms({"updatedAt": ts_2026}) == ts_2026

        rc3_cat = VpsCatalog(
            [
                {
                    "id": "g_alpha",
                    "name": "Alpha Pinball",
                    "manufacturer": "Bally",
                    "year": 1991,
                    "tableFiles": [
                        {
                            "id": "tf_alpha",
                            "authors": ["Author1"],
                            "version": "1.2",
                            "createdAt": ts_2022,
                            "updatedAt": ts_2026,
                            "tableFormat": "VPX",
                        }
                    ],
                },
                {
                    "id": "g_zeta",
                    "name": "Zeta Pinball",
                    "manufacturer": "Williams",
                    "year": 1999,
                    "tableFiles": [
                        {
                            "id": "tf_zeta",
                            "authors": ["Author2"],
                            "version": "2.0",
                            "createdAt": 1704067200000,  # 2024-01-01
                            "updatedAt": 1704067200000,
                            "tableFormat": "VPX",
                        }
                    ],
                },
                {
                    "id": "g_beta",
                    "name": "Beta Pinball",
                    "manufacturer": "Stern",
                    "year": 1995,
                    "tableFiles": [
                        {
                            "id": "tf_beta",
                            "authors": ["Author3"],
                            "version": "1.0",
                            "updatedAt": 1735689600000,  # 2025-01-01 (no createdAt -> fallback)
                            "tableFormat": "VPX",
                        }
                    ],
                },
            ]
        )
        alpha_det = rc3_cat.format_game_details(rc3_cat.get_game("g_alpha"))
        assert alpha_det["table_files"][0]["release_date"] == ts_2022, alpha_det["table_files"][0]
        assert alpha_det["table_files"][0]["updated_at"] == ts_2022, alpha_det["table_files"][0]
        beta_det = rc3_cat.format_game_details(rc3_cat.get_game("g_beta"))
        assert beta_det["table_files"][0]["release_date"] == 1735689600000, beta_det["table_files"][0]

        # 25c. Separated VPSReleaseDate vs VPSInstalledAt round-trip and status evaluation
        rc3_info_path = v13_root / "rc3_link_test.info"
        today_ms = 1798502400000  # 2026-12-29T00:00:00Z
        write_info_vps_link(
            rc3_info_path,
            title="Alpha Pinball",
            vps_id="g_alpha",
            vps_file_id="tf_alpha",
            version="1.2",
            release_date=ts_2022,
            installed_at=today_ms,
        )
        raw_rc3_info = json.loads(rc3_info_path.read_text(encoding="utf-8"))
        assert raw_rc3_info["Info"]["VPSReleaseDate"] == ts_2022, raw_rc3_info
        assert raw_rc3_info["Info"]["VPSInstalledAt"] == today_ms, raw_rc3_info
        parsed_rc3_info = read_info_vps_fields(rc3_info_path)
        assert parsed_rc3_info["release_date"] == ts_2022, parsed_rc3_info
        assert parsed_rc3_info["installed_at"] == today_ms, parsed_rc3_info
        st_rc3_cur = evaluate_table_vps_status(
            rc3_cat,
            vps_id="g_alpha",
            vps_file_id="tf_alpha",
            installed_version=parsed_rc3_info["version"],
            installed_release_date=parsed_rc3_info["release_date"],
            installed_at=parsed_rc3_info["installed_at"],
        )
        assert st_rc3_cur["status"] == "up-to-date", st_rc3_cur
        assert st_rc3_cur["matched_update_available"] is False, st_rc3_cur

        # 25d. format_info_title idempotency for library, strict, and preserve
        taf_strict = "The Addams Family (Bally 1992)"
        taf_lib = "Addams Family, The (Bally 1992)"
        assert format_info_title(taf_strict, "library") == taf_lib
        assert format_info_title(taf_lib, "library") == taf_lib
        assert format_info_title(taf_lib, "strict") == taf_strict
        assert format_info_title(taf_strict, "strict") == taf_strict
        assert format_info_title(taf_strict, "preserve") == taf_strict
        assert format_info_title(taf_lib, "preserve") == taf_lib

        noes_strict = "A Nightmare on Elm Street"
        noes_lib = "Nightmare on Elm Street, A"
        assert format_info_title(noes_strict, "library") == noes_lib
        assert format_info_title(noes_lib, "library") == noes_lib
        assert format_info_title(noes_lib, "strict") == noes_strict
        assert format_info_title(noes_strict, "strict") == noes_strict
        assert format_info_title(noes_strict, "preserve") == noes_strict
        assert format_info_title(noes_lib, "preserve") == noes_lib
        assert format_info_title("The Addams Family [B&W Mod]", "library") == "Addams Family, The [B&W Mod]"
        assert format_info_title("Addams Family, The [B&W Mod]", "strict") == "The Addams Family [B&W Mod]"
        assert format_info_title("The Addams Family (Bally 1992) [B&W Mod]", "library") == "Addams Family, The (Bally 1992) [B&W Mod]"
        assert format_info_title("Addams Family, The (Bally 1992) [B&W Mod]", "strict") == "The Addams Family (Bally 1992) [B&W Mod]"
        assert format_info_title("The Who's Tommy Pinball Wizard (Data East 1994) VPWMod 1.2.1", "library") == "Who's Tommy Pinball Wizard, The (Data East 1994) VPWMod 1.2.1"
        assert format_info_title("Who's Tommy Pinball Wizard, The (Data East 1994) VPWMod 1.2.1", "strict") == "The Who's Tommy Pinball Wizard (Data East 1994) VPWMod 1.2.1"

        # 25e. extract_script_version_hints
        sample_ver_script = (
            "' VPX 10.9\n"
            "' Visual Pinball X 10.9.0 RC4\n"
            "' LoadVPM \"01560000\", \"WPC.VBS\", 3.55\n"
            "' Version 2.1\n"
            'Const TableVersion = "1.3"\n'
            'Const VPMVersion = "3.55"\n'
            "Sub Table1_Init()\n"
            '    LoadVPM "01560000", "WPC.VBS", 3.55\n'
            "End Sub\n"
        )
        ver_hints = extract_script_version_hints(sample_ver_script)
        assert "1.3 (Const TableVersion)" in ver_hints, ver_hints
        assert "Version 2.1 (header comment)" in ver_hints, ver_hints
        assert all("10.9" not in h and "LoadVPM" not in h and "3.55" not in h for h in ver_hints), ver_hints

        # 25f. VpsCatalog.search_games(sort_by=...)
        by_name = [g["id"] for g in rc3_cat.search_games("", table_format="VPX", sort_by="name")]
        assert by_name == ["g_alpha", "g_beta", "g_zeta"], by_name
        by_year = [g["id"] for g in rc3_cat.search_games("", table_format="VPX", sort_by="year")]
        assert by_year == ["g_zeta", "g_beta", "g_alpha"], by_year
        by_rel = [g["id"] for g in rc3_cat.search_games("", table_format="VPX", sort_by="release_date")]
        assert by_rel == ["g_beta", "g_zeta", "g_alpha"], by_rel

        # 25g. Color/variant ROM preservation on upgrade & title_sort_style="library" in .info
        acdc_dest = v13_root / "acdc_upgrade_tables"
        acdc_folder = "AC-DC (Stern 2012)"
        acdc_dir = acdc_dest / acdc_folder
        (acdc_dir / "pinmame" / "roms").mkdir(parents=True, exist_ok=True)
        (acdc_dir / "serum" / "acd_170hc").mkdir(parents=True, exist_ok=True)
        (acdc_dir / "pinmame" / "roms" / "acd_170hc.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (acdc_dir / "serum" / "acd_170hc" / "acd_170hc.cRZ").write_bytes(b"serum-color")
        old_acdc_vpx = build_compound_file(
            {
                "TableInfo": {"TableName": "The AC-DC Table".encode("utf-16-le")},
                "GameStg": {"GameData": b'Const cGameName = "acd_170hc"\n'},
            }
        )
        (acdc_dir / f"{acdc_folder}.vpx").write_bytes(old_acdc_vpx)

        new_acdc_vpx = build_compound_file(
            {
                "TableInfo": {"TableName": "The AC-DC Table".encode("utf-16-le")},
                "GameStg": {"GameData": b'Const cGameName = "acd_170h"\n'},
            }
        )
        new_acdc_src = v13_root / "AC-DC VPW v2.0.vpx"
        new_acdc_src.write_bytes(new_acdc_vpx)
        acdc_staged, acdc_warn = classify_staged_paths([new_acdc_src], staging_root=v13_root / "acdc_stage")
        assert not acdc_warn and len(acdc_staged) == 1, acdc_warn

        acdc_plan = plan_table_install(
            acdc_dest,
            acdc_staged,
            existing_folder=acdc_folder,
            vps_meta={
                "title": "The AC-DC Table",
                "version": "2.0",
                "release_date": ts_2022,
                "installed_at": today_ms,
            },
            preserve_existing_rom=True,
            title_sort_style="library",
        )
        offer = acdc_plan["rom_variant_offer"]
        assert offer is not None, acdc_plan
        assert offer["script_rom"] == "acd_170h" and offer["existing_rom"] == "acd_170hc", offer
        assert offer["active"] is True and offer["has_colorization"] is True and offer["has_rom_zip"] is True, offer

        acdc_res = execute_table_install(acdc_plan, run_scoreview_setup=False)
        assert acdc_res["ok"] is True, acdc_res
        alias_txt = (acdc_dir / "pinmame" / "alias.txt").read_text(encoding="utf-8")
        assert "acd_170h,acd_170hc" in alias_txt, alias_txt
        assert (acdc_dir / "AC-DC VPW v2.0.vpx").read_bytes() == new_acdc_vpx
        acdc_info_doc = json.loads((acdc_dir / f"{acdc_folder}.info").read_text(encoding="utf-8"))
        assert acdc_info_doc["Info"]["Title"] == "AC-DC Table, The", acdc_info_doc

        # 25h. Explicit rom_alias_target in plan_table_install + execute_table_install & altcolor detection
        manual_alias_dest = v13_root / "manual_alias_tables"
        central_roms = v13_root / "central_roms_alias"
        central_roms.mkdir(parents=True, exist_ok=True)
        (central_roms / "acd_170hc.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (central_roms / "acd_170h.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        manual_plan = plan_table_install(
            manual_alias_dest,
            acdc_staged,
            folder_name="AC-DC Manual (Stern 2012)",
            central_rom_dirs=[central_roms],
            rom_alias_target="acd_170hc",
        )
        assert manual_plan["script_rom"] == "acd_170h", manual_plan
        assert manual_plan["rom_alias_target"] == "acd_170hc", manual_plan
        assert manual_plan["rom"] == "acd_170hc", manual_plan
        assert "acd_170hc" in manual_plan["rom_variant_candidates"], manual_plan["rom_variant_candidates"]
        assert manual_plan["rom_variant_offer"] is not None and manual_plan["rom_variant_offer"]["active"] is True, manual_plan["rom_variant_offer"]
        assert manual_plan["rom_variant_offer"].get("manual") is True, manual_plan["rom_variant_offer"]
        manual_res = execute_table_install(manual_plan, run_scoreview_setup=False)
        assert manual_res["ok"] is True, manual_res
        manual_dir = manual_alias_dest / "AC-DC Manual (Stern 2012)"
        assert (manual_dir / "pinmame" / "roms" / "acd_170hc.zip").is_file()
        assert "acd_170h,acd_170hc" in (manual_dir / "pinmame" / "alias.txt").read_text(encoding="utf-8")

        # 25i. manage_109_set_rom_alias_action (set + clear) & pinmame/altcolor candidate discovery
        alt_tbl_dir = manual_alias_dest / "AC-DC AltColor (Stern 2012)"
        (alt_tbl_dir / "pinmame" / "altcolor" / "acd_170hc").mkdir(parents=True, exist_ok=True)
        (alt_tbl_dir / "pinmame" / "altcolor" / "acd_170hc" / "pin2dmd.pal").write_bytes(b"pal")
        (alt_tbl_dir / "pinmame" / "altcolor" / "acd_170hc" / "pin2dmd.vni").write_bytes(b"vni")
        (alt_tbl_dir / "serum" / "acd_170hc").mkdir(parents=True, exist_ok=True)
        (alt_tbl_dir / "serum" / "acd_170hc" / "acd_170hc.cROMc").write_bytes(b"cromc")
        (alt_tbl_dir / "pinmame" / "nvram").mkdir(parents=True, exist_ok=True)
        (alt_tbl_dir / "pinmame" / "nvram" / "acd_170hc.nv").write_bytes(b"nvram")
        (alt_tbl_dir / "AC-DC AltColor (Stern 2012).vpx").write_bytes(new_acdc_vpx)
        cands = list_rom_variant_candidates(alt_tbl_dir, "acd_170h", central_rom_dirs=[central_roms])
        assert cands == ["acd_170hc"], cands

        m109_alias_ctx = build_manage109_context(manual_alias_dest)
        scanned_alias_0 = {
            t.folder_name: t for t in scan_109_tables(manual_alias_dest, m109_alias_ctx)
        }
        alt_t0 = scanned_alias_0["AC-DC AltColor (Stern 2012)"]
        assert alt_t0.rom_alias_target == "" and alt_t0.rom_variant_offer is not None, alt_t0
        assert alt_t0.rom_variant_offer["existing_rom"] == "acd_170hc" and alt_t0.rom_variant_offer["has_colorization"] is True

        set_alias_res = manage_109_set_rom_alias_action(
            manual_alias_dest,
            m109_alias_ctx,
            "AC-DC AltColor (Stern 2012)",
            target_rom="acd_170hc",
            central_rom_dirs=[central_roms],
        )
        assert set_alias_res["ok"] is True and set_alias_res["target_rom"] == "acd_170hc", set_alias_res
        assert set_alias_res["script_rom"] == "acd_170h", set_alias_res
        assert Path(set_alias_res["copied_rom_zip"]).is_file(), set_alias_res
        assert "acd_170h,acd_170hc" in (alt_tbl_dir / "pinmame" / "alias.txt").read_text(encoding="utf-8")
        # VPX 10.9 libpinmame broadcasts gameId = pinmame::<script_rom>; colorization & NVRAM must be mirrored under acd_170h
        assert (alt_tbl_dir / "vni" / "acd_170h" / "acd_170h.pal").read_bytes() == b"pal", set_alias_res
        assert (alt_tbl_dir / "vni" / "acd_170h" / "acd_170h.vni").read_bytes() == b"vni", set_alias_res
        assert (alt_tbl_dir / "serum" / "acd_170h" / "acd_170h.cROMc").read_bytes() == b"cromc", set_alias_res
        assert (alt_tbl_dir / "pinmame" / "nvram" / "acd_170h.nv").read_bytes() == b"nvram", set_alias_res
        assert len(set_alias_res.get("synced_assets") or []) == 4, set_alias_res

        scanned_alias_1 = {
            t.folder_name: t for t in scan_109_tables(manual_alias_dest, m109_alias_ctx)
        }
        alt_t1 = scanned_alias_1["AC-DC AltColor (Stern 2012)"]
        assert alt_t1.rom_alias_lhs == "acd_170h" and alt_t1.rom_alias_target == "acd_170hc", alt_t1
        assert alt_t1.rom_variant_offer is None, alt_t1.rom_variant_offer

        clear_alias_res = manage_109_set_rom_alias_action(
            manual_alias_dest,
            m109_alias_ctx,
            "AC-DC AltColor (Stern 2012)",
            target_rom="",
        )
        assert clear_alias_res["ok"] is True and clear_alias_res["target_rom"] == "", clear_alias_res
        assert not (alt_tbl_dir / "pinmame" / "alias.txt").exists()
        scanned_alias_2 = {
            t.folder_name: t for t in scan_109_tables(manual_alias_dest, m109_alias_ctx)
        }
        alt_t2 = scanned_alias_2["AC-DC AltColor (Stern 2012)"]
        # After mirroring vni/acd_170h + serum/acd_170h, clearing alias still flags missing acd_170h.zip while acd_170hc.zip is present
        assert alt_t2.rom_alias_target == "" and alt_t2.rom_variant_offer is not None, alt_t2

        # 25j. Split-set parent ROM (e.g. Firepower/Aerosmith: frpwr_l7.zip + parent frpwr_l6.zip) must NOT trigger a false ROM Alias offer
        fp_dir = manual_alias_dest / "Aerosmith (Original 2019)"
        (fp_dir / "pinmame" / "roms").mkdir(parents=True, exist_ok=True)
        (fp_dir / "pinmame" / "roms" / "frpwr_l7.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (fp_dir / "pinmame" / "roms" / "frpwr_l6.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        fp_vpx = build_compound_file(
            {"GameStg": {"GameData": b'Const cGameName = "frpwr_l7"\n'}}
        )
        (fp_dir / "Aerosmith (Original 2019).vpx").write_bytes(fp_vpx)
        scanned_fp = {
            t.folder_name: t for t in scan_109_tables(manual_alias_dest, m109_alias_ctx, only=["Aerosmith (Original 2019)"])
        }
        fp_t = scanned_fp["Aerosmith (Original 2019)"]
        assert fp_t.rom == "frpwr_l7", fp_t
        assert fp_t.rom_variant_offer is None, fp_t.rom_variant_offer

        # 25k. clean_version_prefix strips leading 'v'/'ver' before a digit while preserving author suffixes
        from ..vps import clean_version_prefix
        assert clean_version_prefix("v1.1") == "1.1"
        assert clean_version_prefix("V1.4.2b") == "1.4.2b"
        assert clean_version_prefix("ver. 2.0 VPW Mod") == "2.0 VPW Mod"
        assert clean_version_prefix("1.3 RC4") == "1.3 RC4"
        assert clean_version_prefix("Final") == "Final"

        # 25l. Selectable VPS metadata import categories (vps_sync_fields + vps_fill_blank_only) & INI round-trip
        assert normalize_vps_sync_fields(None) == list(DEFAULT_VPS_SYNC_FIELDS)
        assert normalize_vps_sync_fields([]) == []
        assert normalize_vps_sync_fields("") == []
        assert normalize_vps_sync_fields("features, title, bogustoken, year") == [
            "title", "year", "features"
        ]
        assert VPS_METADATA_FIELDS[0] == "title" and "features" in VPS_METADATA_FIELDS

        sync_root = v13_root / "vps_sync_fields_test"
        sync_dest = sync_root / "Tables"
        sync_tbl_dir = sync_dest / "Medieval Madness (Williams 1997)"
        sync_tbl_dir.mkdir(parents=True, exist_ok=True)
        sync_vpx_bytes = build_compound_file(
            {"GameStg": {"GameData": b'Const cGameName = "mm_109c"\n'}}
        )
        (sync_tbl_dir / "Medieval Madness (Williams 1997).vpx").write_bytes(sync_vpx_bytes)
        sync_info_path = sync_tbl_dir / "Medieval Madness (Williams 1997).info"
        sync_info_path.write_text(
            json.dumps(
                {
                    "Info": {
                        "Title": "My Custom MM Title",
                        "Authors": ["Custom Author"],
                    },
                    "User": {
                        "Tags": ["Favorite", "mod"],
                        "StartCount": 3,
                    },
                    "VPX": {"TableHash": "keep-sync-hash"},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        sync_pop_db = sync_root / "PUPDatabase.db"
        sconn = sqlite3.connect(str(sync_pop_db))
        try:
            sconn.execute(
                "CREATE TABLE Emulators (EMUID INTEGER PRIMARY KEY AUTOINCREMENT, EmuName TEXT, DirGames TEXT, EmuLaunchDir TEXT, DirRoms TEXT, DirMedia TEXT, GamesExt TEXT, ImageExt TEXT, VideoExt TEXT, VISIBLE INTEGER, LaunchScript TEXT, PostScript TEXT, KeepDisplays TEXT)"
            )
            sconn.execute(
                "CREATE TABLE Games (GameID INTEGER PRIMARY KEY AUTOINCREMENT, EMUID INTEGER, GameName TEXT, GameFileName TEXT, GameDisplay TEXT, GameYear INTEGER, Manufact TEXT, Author TEXT, IPDBNum TEXT, GameType TEXT, GameTheme TEXT, NumPlayers INTEGER, DesignedBy TEXT, TAGS TEXT, ROM TEXT, GAMEVER TEXT, WEBGameID TEXT, VISIBLE INTEGER, DateAdded TEXT, DateUpdated TEXT)"
            )
            sconn.execute(
                "INSERT INTO Emulators (EMUID, EmuName, DirGames) VALUES (1, 'Visual Pinball X 10.9', ?)",
                (str(sync_dest),),
            )
            sconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, Author, TAGS, VISIBLE) "
                "VALUES (10, 1, 'Medieval Madness (Williams 1997)', 'Medieval Madness (Williams 1997)\\Medieval Madness (Williams 1997).vpx', 'My Custom Popper Display', 'Custom Author', 'Favorite,Classic', 1)"
            )
            sconn.commit()
        finally:
            sconn.close()

        sync_cat = VpsCatalog(
            [
                {
                    "id": "mm1997",
                    "name": "Medieval Madness",
                    "manufacturer": "Williams",
                    "year": 1997,
                    "ipdbUrl": "https://www.ipdb.org/machine.cgi?id=4032",
                    "type": "SS",
                    "theme": ["Fantasy", "Medieval"],
                    "designers": ["Brian Eddy"],
                    "players": 4,
                    "tableFiles": [
                        {
                            "id": "tf_vpw_sync",
                            "authors": ["VPW"],
                            "version": "1.2",
                            "createdAt": 3000,
                            "tableFormat": "VPX",
                            "features": ["Hybrid", "Mod"],
                        }
                    ],
                }
            ]
        )
        sync_ctx = build_manage109_context(sync_dest, popper_db=sync_pop_db)
        sync_ctx.vps_catalog = sync_cat
        sync_res = manage_109_save_vps_link_action(
            sync_dest,
            sync_ctx,
            "Medieval Madness (Williams 1997)",
            vps_id="mm1997",
            vps_file_id="tf_vpw_sync",
            update_popper=True,
            sync_fields=["manufacturer", "year", "type", "theme", "designer", "players", "features"],
        )
        assert sync_res["popper"]["action"] == "update", sync_res["popper"]
        sync_doc = json.loads(sync_info_path.read_text(encoding="utf-8"))
        assert sync_doc["Info"]["Title"] == "My Custom MM Title", sync_doc
        assert sync_doc["Info"]["Authors"] == ["Custom Author"], sync_doc
        assert "IPDBId" not in sync_doc["Info"], sync_doc
        assert sync_doc["Info"]["Manufacturer"] == "Williams", sync_doc
        assert sync_doc["Info"]["Year"] == 1997, sync_doc
        assert sync_doc["Info"]["Type"] == "SS", sync_doc
        assert sync_doc["Info"]["Theme"] == "Fantasy, Medieval", sync_doc
        assert sync_doc["Info"]["Designer"] == "Brian Eddy", sync_doc
        assert sync_doc["Info"]["Players"] == 4, sync_doc
        assert sync_doc["User"]["Tags"] == ["Favorite", "mod", "Hybrid"], sync_doc
        assert sync_doc["User"]["StartCount"] == 3, sync_doc
        assert sync_doc["VPX"] == {"TableHash": "keep-sync-hash"}, sync_doc

        sconn = sqlite3.connect(str(sync_pop_db))
        try:
            prow = sconn.execute(
                "SELECT GameDisplay, Author, Manufact, GameYear, IPDBNum, GameType, GameTheme, NumPlayers, DesignedBy, TAGS, GAMEVER, WEBGameID FROM Games WHERE GameID = 10"
            ).fetchone()
            assert prow[0] == "My Custom Popper Display", prow
            assert prow[1] == "Custom Author", prow
            assert prow[2] == "Williams", prow
            assert prow[3] == 1997, prow
            assert prow[4] is None, prow
            assert prow[5] == "SS", prow
            assert prow[6] == "Fantasy, Medieval", prow
            assert prow[7] == 4, prow
            assert prow[8] == "Brian Eddy", prow
            assert prow[9] == "Favorite,Classic,Hybrid,Mod", prow
            assert prow[10] == "1.2", prow
            assert prow[11] == "mm1997", prow
        finally:
            sconn.close()

        # fill_blank_only=True preserves existing Manufacturer/Manufact while filling blank Year/Type/Players/IPDB
        sync_info_path.write_text(
            json.dumps(
                {
                    "Info": {
                        "Title": "Keep Title",
                        "Manufacturer": "Existing Mfg",
                        "Year": 0,
                        "Type": "",
                        "Players": 0,
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        sconn = sqlite3.connect(str(sync_pop_db))
        try:
            sconn.execute(
                "UPDATE Games SET Manufact = 'Existing Mfg', GameYear = 0, GameType = '', NumPlayers = NULL, IPDBNum = '' WHERE GameID = 10"
            )
            sconn.commit()
        finally:
            sconn.close()
        manage_109_save_vps_link_action(
            sync_dest,
            sync_ctx,
            "Medieval Madness (Williams 1997)",
            vps_id="mm1997",
            vps_file_id="tf_vpw_sync",
            update_popper=True,
            sync_fields=["title", "manufacturer", "year", "ipdb", "type", "players"],
            fill_blank_only=True,
        )
        blank_doc = json.loads(sync_info_path.read_text(encoding="utf-8"))
        assert blank_doc["Info"]["Title"] == "Keep Title", blank_doc
        assert blank_doc["Info"]["Manufacturer"] == "Existing Mfg", blank_doc
        assert blank_doc["Info"]["Year"] == 1997, blank_doc
        assert blank_doc["Info"]["IPDBId"] == "4032", blank_doc
        assert blank_doc["Info"]["Type"] == "SS", blank_doc
        assert blank_doc["Info"]["Players"] == 4, blank_doc
        sconn = sqlite3.connect(str(sync_pop_db))
        try:
            prow2 = sconn.execute(
                "SELECT GameDisplay, Manufact, GameYear, IPDBNum, GameType, NumPlayers FROM Games WHERE GameID = 10"
            ).fetchone()
            assert prow2[0] == "My Custom Popper Display", prow2
            assert prow2[1] == "Existing Mfg", prow2
            assert prow2[2] == 1997, prow2
            assert prow2[3] == "4032", prow2
            assert prow2[4] == "SS", prow2
            assert prow2[5] == 4, prow2
        finally:
            sconn.close()

        # render_config_ini + load_config_ini round-trip for vps_sync_fields (including empty []) and vps_fill_blank_only
        ini_sync_custom = sync_root / "sync_custom.ini"
        ini_sync_custom.write_text(
            render_config_ini(
                {},
                dest_tables=str(sync_dest),
                vps_sync_fields=["title", "year", "features"],
                vps_fill_blank_only=True,
            ),
            encoding="utf-8",
        )
        loaded_sync_custom = load_config_ini(ini_sync_custom)
        assert loaded_sync_custom.options.get("vps_sync_fields") == ["title", "year", "features"], loaded_sync_custom.options
        assert loaded_sync_custom.options.get("vps_fill_blank_only") is True, loaded_sync_custom.options

        ini_sync_empty = sync_root / "sync_empty.ini"
        ini_sync_empty.write_text(
            render_config_ini(
                {},
                dest_tables=str(sync_dest),
                vps_sync_fields=[],
                vps_fill_blank_only=False,
            ),
            encoding="utf-8",
        )
        loaded_sync_empty = load_config_ini(ini_sync_empty)
        assert loaded_sync_empty.options.get("vps_sync_fields") == [], loaded_sync_empty.options
        assert loaded_sync_empty.options.get("vps_fill_blank_only") is False, loaded_sync_empty.options

        # Installer brand-new install writes all metadata; upgrade respects sync_fields & fill_blank_only
        inst_sync_dest = sync_root / "inst_sync_tables"
        inst_sync_vpx = sync_root / "Medieval Madness Sync v1.0.vpx"
        inst_sync_vpx.write_bytes(sync_vpx_bytes)
        inst_sync_items, inst_sync_warn = classify_staged_paths(
            [inst_sync_vpx], staging_root=sync_root / "inst_sync_stage1"
        )
        assert not inst_sync_warn and len(inst_sync_items) == 1
        inst_new_plan = plan_table_install(
            inst_sync_dest,
            inst_sync_items,
            vps_meta={
                "title": "Medieval Madness",
                "manufacturer": "Williams",
                "year": 1997,
                "version": "1.0",
                "authors": ["VPW"],
                "vps_id": "mm1997",
                "vps_file_id": "tf_vpw_sync",
                "type": "SS",
                "theme": "Fantasy, Medieval",
                "designer": "Brian Eddy",
                "players": 4,
                "features": ["Hybrid", "Mod"],
            },
            sync_fields=["authors", "year"],
            fill_blank_only=True,
        )
        inst_new_res = execute_table_install(inst_new_plan, run_scoreview_setup=False)
        assert inst_new_res["ok"] is True
        inst_new_info = json.loads(
            (inst_sync_dest / "Medieval Madness (Williams 1997)" / "Medieval Madness (Williams 1997).info").read_text(encoding="utf-8")
        )
        assert inst_new_info["Info"]["Title"] == "Medieval Madness", inst_new_info
        assert inst_new_info["Info"]["Manufacturer"] == "Williams", inst_new_info
        assert inst_new_info["Info"]["Type"] == "SS", inst_new_info
        assert inst_new_info["Info"]["Theme"] == "Fantasy, Medieval", inst_new_info
        assert inst_new_info["Info"]["Designer"] == "Brian Eddy", inst_new_info
        assert inst_new_info["Info"]["Players"] == 4, inst_new_info
        assert inst_new_info["User"]["Tags"] == ["Hybrid", "Mod"], inst_new_info

        # Upgrade on existing .info respects sync_fields & fill_blank_only
        inst_upg_vpx = sync_root / "Medieval Madness Sync v1.1.vpx"
        inst_upg_vpx.write_bytes(sync_vpx_bytes)
        inst_upg_items, inst_upg_warn = classify_staged_paths(
            [inst_upg_vpx], staging_root=sync_root / "inst_sync_stage2"
        )
        assert not inst_upg_warn and len(inst_upg_items) == 1
        inst_upg_plan = plan_table_install(
            inst_sync_dest,
            inst_upg_items,
            existing_folder="Medieval Madness (Williams 1997)",
            vps_meta={
                "title": "Changed Title",
                "manufacturer": "Changed Mfg",
                "year": 2025,
                "version": "1.1",
                "authors": ["Changed Author"],
                "type": "EM",
                "features": ["NewTag"],
            },
            sync_fields=["title", "manufacturer", "type"],
            fill_blank_only=True,
        )
        execute_table_install(inst_upg_plan, run_scoreview_setup=False)
        inst_upg_info = json.loads(
            (inst_sync_dest / "Medieval Madness (Williams 1997)" / "Medieval Madness (Williams 1997).info").read_text(encoding="utf-8")
        )
        assert inst_upg_info["Info"]["Title"] == "Medieval Madness", inst_upg_info
        assert inst_upg_info["Info"]["Manufacturer"] == "Williams", inst_upg_info
        assert inst_upg_info["Info"]["Type"] == "SS", inst_upg_info
        assert inst_upg_info["User"]["Tags"] == ["Hybrid", "Mod"], inst_upg_info

        # 26. Dedicated hardlink_media option + dedup_identical_hardlinks
        # 26a. render_config_ini + load_config_ini + apply_config_to_args round-trip & --hardlink-media flag
        hlm_root = sync_root / "hlm_test"
        hlm_root.mkdir(parents=True, exist_ok=True)
        hlm_ini = hlm_root / "hlm_config.ini"
        hlm_ini.write_text(
            render_config_ini({}, dest_tables=str(hlm_root / "dest109"), hardlink_media=True),
            encoding="utf-8",
        )
        hlm_cfg = load_config_ini(hlm_ini)
        assert hlm_cfg.options.get("hardlink_media") is True, hlm_cfg.options
        hlm_parser = build_parser()
        hlm_args = hlm_parser.parse_args(["--no-config"])
        assert hlm_args.hardlink_media is False
        apply_config_to_args(hlm_args, hlm_cfg, set())
        assert hlm_args.hardlink_media is True
        hlm_cli_args = hlm_parser.parse_args(["--no-config", "--hardlink-media"])
        assert hlm_cli_args.hardlink_media is True

        # 26b. _plan_media + apply_share_policy + execute_transfer (LINK + UPDATE_LINK + non-Windows fallback)
        hlm_src_tables = hlm_root / "src108" / "Tables"
        hlm_pop_media = hlm_root / "Popper" / "POPMedia" / "Visual Pinball X"
        hlm_dest_tables = hlm_root / "dest109" / "Tables"
        hlm_src_tables.mkdir(parents=True, exist_ok=True)
        (hlm_pop_media / "BackGlass").mkdir(parents=True, exist_ok=True)
        (hlm_pop_media / "PlayField").mkdir(parents=True, exist_ok=True)
        hlm_vpx = hlm_src_tables / "LinkTest.vpx"
        hlm_vpx.write_bytes(sync_vpx_bytes)
        hlm_bg_src = hlm_pop_media / "BackGlass" / "LinkTest.mp4"
        hlm_bg_src.write_bytes(b"popper-bg-v1")

        hlm_cab_args = hlm_parser.parse_args([
            "--no-config",
            "--source-tables", str(hlm_src_tables),
            "--source-popper-media", str(hlm_pop_media),
            "--dest-tables", str(hlm_dest_tables),
            "--hardlink-media",
        ])
        hlm_cab = Cabinet.open(hlm_cab_args)
        assert hlm_cab.hardlink_media is True
        hlm_plan = analyze_table(hlm_vpx, hlm_cab, {})
        apply_share_policy([hlm_plan], move=False, hardlink=False, hardlink_media=True)
        vpx_tr = next(tr for tr in hlm_plan.transfers if tr.kind == "vpx")
        bg_tr = next(tr for tr in hlm_plan.transfers if tr.kind == "media" and "Backglass" in tr.dest.name)
        assert vpx_tr.action == "COPY", vpx_tr
        assert bg_tr.action == "LINK", bg_tr

        # Without _allow_posix_hardlink_for_tests on POSIX, LINK falls back to copy (no accidental POSIX hardlinks)
        if sys.platform != "win32":
            assert execute_transfer(bg_tr, dry_run=False) == "copied"
            assert not os.path.samefile(hlm_bg_src, bg_tr.dest)
            bg_tr.dest.unlink()

        # With _allow_posix_hardlink_for_tests=True, LINK hardlinks media while VPX remains independent copy
        assert execute_transfer(vpx_tr, dry_run=False, _allow_posix_hardlink_for_tests=True) == "copied"
        assert execute_transfer(bg_tr, dry_run=False, _allow_posix_hardlink_for_tests=True) == "hardlinked"
        assert not os.path.samefile(hlm_vpx, vpx_tr.dest)
        assert os.path.samefile(hlm_bg_src, bg_tr.dest)

        # UPDATE_LINK when Popper media is replaced with a new file (different inode/size)
        hlm_bg_upd = hlm_pop_media / "BackGlass" / "LinkTest.mp4"
        hlm_bg_upd.unlink()
        hlm_bg_upd.write_bytes(b"popper-bg-v2-updated-length")
        hlm_mo_plan = plan_media_only(hlm_dest_tables / "LinkTest", vpx_tr.dest, hlm_cab, {}, update_media=True)
        upd_bg_tr = next(tr for tr in hlm_mo_plan.transfers if tr.kind == "media" and "Backglass" in tr.dest.name)
        assert upd_bg_tr.action == "UPDATE_LINK", upd_bg_tr
        assert execute_transfer(upd_bg_tr, dry_run=False, _allow_posix_hardlink_for_tests=True) == "hardlinked"
        assert os.path.samefile(hlm_bg_upd, upd_bg_tr.dest)
        assert upd_bg_tr.dest.read_bytes() == b"popper-bg-v2-updated-length"

        # 26c. Two-way media sync with hardlink_media=True, dedup_identical_hardlinks=True, _allow_posix_hardlink=True
        ms_hl_dest = hlm_root / "ms_hl_109" / "Tables"
        ms_hl_tdir = ms_hl_dest / "PinTable"
        ms_hl_medias = ms_hl_tdir / "medias"
        ms_hl_medias.mkdir(parents=True, exist_ok=True)
        (ms_hl_tdir / "PinTable.vpx").write_bytes(b"vpx-data")
        ms_hl_pop = hlm_root / "ms_hl_pop"
        (ms_hl_pop / "BackGlass").mkdir(parents=True, exist_ok=True)
        (ms_hl_pop / "PlayField").mkdir(parents=True, exist_ok=True)
        (ms_hl_pop / "Wheel").mkdir(parents=True, exist_ok=True)

        pop_bg_file = ms_hl_pop / "BackGlass" / "PinTable.mp4"
        pop_bg_file.write_bytes(b"new-popper-bg-video")
        # Two identical independent copies for Wheel -> should be planned as hardlink_dedup
        pop_wheel_file = ms_hl_pop / "Wheel" / "PinTable.png"
        vpx_wheel_file = ms_hl_medias / "(Wheel) PinTable.png"
        pop_wheel_file.write_bytes(b"identical-wheel-bytes-123456")
        vpx_wheel_file.write_bytes(b"identical-wheel-bytes-123456")
        assert not os.path.samefile(pop_wheel_file, vpx_wheel_file)

        ms_hl_entries = [{"folder_name": "PinTable", "stem": "PinTable", "table_dir": ms_hl_tdir}]
        if sys.platform != "win32":
            ms_hl_fallback = plan_two_way_media_sync(
                ms_hl_dest,
                ms_hl_pop,
                table_entries=ms_hl_entries,
                hardlink_media=True,
                dedup_identical_hardlinks=True,
            )
            assert ms_hl_fallback.hardlink_active is False and ms_hl_fallback.hardlink_fallback_reason

        ms_hl_plan = plan_two_way_media_sync(
            ms_hl_dest,
            ms_hl_pop,
            table_entries=ms_hl_entries,
            hardlink_media=True,
            dedup_identical_hardlinks=True,
            _allow_posix_hardlink=True,
        )
        assert ms_hl_plan.hardlink_active is True
        by_slot_hl = {it.slot: it for it in ms_hl_plan.items}
        assert by_slot_hl["backglass"].action == "copy_to_109", by_slot_hl["backglass"]
        assert by_slot_hl["wheel"].action == "hardlink_dedup", by_slot_hl["wheel"]
        assert by_slot_hl["wheel"].direction == "dedup", by_slot_hl["wheel"]
        assert ms_hl_plan.hardlink_dedup_count == 1
        assert ms_hl_plan.reclaimable_bytes == len(b"identical-wheel-bytes-123456")

        ms_hl_exec = execute_two_way_media_sync(ms_hl_plan, dry_run=False)
        assert ms_hl_exec.failed_count == 0, ms_hl_exec
        assert ms_hl_exec.hardlinked >= 1 and ms_hl_exec.copied_to_109 == 1, ms_hl_exec
        assert ms_hl_exec.dedup_hardlinked == 1 and ms_hl_exec.bytes_reclaimed == len(b"identical-wheel-bytes-123456"), ms_hl_exec
        vpx_bg_file = ms_hl_medias / "(Backglass) PinTable.mp4"
        assert os.path.samefile(vpx_bg_file, pop_bg_file)
        assert os.path.samefile(vpx_wheel_file, pop_wheel_file)
        assert pop_wheel_file.read_bytes() == b"identical-wheel-bytes-123456"

        # Second plan sees samefile and emits in_sync with reason "already hardlinked"
        ms_hl_replan = plan_two_way_media_sync(
            ms_hl_dest,
            ms_hl_pop,
            table_entries=ms_hl_entries,
            hardlink_media=True,
            dedup_identical_hardlinks=True,
            _allow_posix_hardlink=True,
        )
        for slot_k in ("backglass", "wheel"):
            re_it = next(it for it in ms_hl_replan.items if it.slot == slot_k)
            assert re_it.action == "in_sync" and re_it.reason == "already hardlinked", re_it

        # 26d. Installer with hardlink_media=True, _allow_posix_hardlink=True
        inst_hl_stage = hlm_root / "inst_hl_stage"
        inst_hl_stage.mkdir(parents=True, exist_ok=True)
        inst_hl_vpx_src = inst_hl_stage / "HLTable.vpx"
        inst_hl_vpx_src.write_bytes(sync_vpx_bytes)
        inst_hl_pf_src = inst_hl_stage / "(Playfield) HLTable.mp4"
        inst_hl_pf_src.write_bytes(b"staged-playfield-mp4")
        inst_hl_dest = hlm_root / "inst_hl_109" / "Tables"
        inst_hl_pop = hlm_root / "inst_hl_pop"
        inst_hl_pop.mkdir(parents=True, exist_ok=True)
        inst_hl_items, inst_hl_warn = classify_staged_paths(
            [inst_hl_vpx_src, inst_hl_pf_src],
            staging_root=hlm_root / "inst_hl_classified",
        )
        assert not inst_hl_warn, inst_hl_warn
        inst_hl_plan = plan_table_install(
            inst_hl_dest,
            inst_hl_items,
            folder_name="HLTable",
            popper_media=inst_hl_pop,
            sync_media_to_popper=True,
            update_popper=False,
            hardlink_media=True,
            _allow_posix_hardlink=True,
        )
        assert any(a.get("action") == "LINK_MEDIA" for a in inst_hl_plan["actions"]), inst_hl_plan["actions"]
        inst_hl_res = execute_table_install(inst_hl_plan, run_scoreview_setup=False)
        assert inst_hl_res["ok"] is True, inst_hl_res
        installed_vpx = inst_hl_dest / "HLTable" / "HLTable.vpx"
        installed_media = inst_hl_dest / "HLTable" / "medias" / "(Playfield) HLTable.mp4"
        popper_pf = inst_hl_pop / "PlayField" / "HLTable.mp4"
        assert installed_vpx.is_file() and installed_media.is_file() and popper_pf.is_file()
        assert not os.path.samefile(inst_hl_vpx_src, installed_vpx)
        assert os.path.samefile(installed_media, popper_pf)

        # 27. Multi-variant table folder naming, variant tag inference & New-Install collision protection
        assert suggest_variant_tag(comment="B&W Mod", authors=["Skitso"]) == "B&W Mod"
        assert suggest_variant_tag(comment="Black and White edition") == "B&W Mod"
        assert suggest_variant_tag(vpx_stem="Addams Family Night Mod v1.0") == "Night Mod"
        assert suggest_variant_tag(vpx_stem="Gold Wings", base_title="Gold Wings", authors=["VPW"]) == "VPW"
        assert suggest_variant_tag(features=["VR"], vpx_stem="Addams Family VR") == "VR"
        assert suggest_variant_tag(features=["Hybrid", "VR"], authors=["VPW"]) == "VPW"
        assert suggest_variant_tag() == "Variant"
        assert extract_folder_variant_suffix("Addams Family (Bally 1992) [B&W Mod]") == "[B&W Mod]"
        assert extract_folder_variant_suffix("Addams Family (Bally 1992)") == ""

        mv_root = hlm_root / "multi_variant_test"
        mv_dest = mv_root / "Tables"
        orig_folder = "Addams Family (Bally 1992)"
        orig_dir = mv_dest / orig_folder
        orig_dir.mkdir(parents=True, exist_ok=True)
        orig_vpx_bytes = b"orig-taf-vpx-content"
        (orig_dir / f"{orig_folder}.vpx").write_bytes(orig_vpx_bytes)
        (orig_dir / f"{orig_folder}.info").write_text(
            json.dumps({"Info": {"Title": "Addams Family, The"}}), encoding="utf-8"
        )

        assert suggest_unique_folder_name(mv_dest, orig_folder, variant_tag="B&W Mod") == "Addams Family (Bally 1992) [B&W Mod]"
        (mv_dest / "Addams Family (Bally 1992) [B&W Mod]").mkdir(parents=True, exist_ok=True)
        assert suggest_unique_folder_name(mv_dest, "Addams Family (Bally 1992) [Old]", variant_tag="B&W Mod") == "Addams Family (Bally 1992) [B&W Mod 2]"
        (mv_dest / "Addams Family (Bally 1992) [B&W Mod]").rmdir()

        bw_vpx_bytes = build_compound_file(
            {
                "TableInfo": {"TableName": "The Addams Family".encode("utf-16-le")},
                "GameStg": {"GameData": b'Const cGameName = "taf_l7"\n'},
            }
        )
        bw_vpx_src = mv_root / "Addams Family B&W Mod v1.0.vpx"
        bw_vpx_src.write_bytes(bw_vpx_bytes)
        bw_items, bw_warn = classify_staged_paths([bw_vpx_src], staging_root=mv_root / "stage")
        assert not bw_warn and len(bw_items) == 1, bw_warn

        taf_meta = {
            "title": "The Addams Family",
            "manufacturer": "Bally",
            "year": 1992,
            "comment": "B&W Mod",
            "authors": ["Skitso"],
        }
        blocked_plan = plan_table_install(
            mv_dest,
            bw_items,
            folder_name=orig_folder,
            vps_meta=taf_meta,
            update_popper=False,
            allow_upgrade_existing=False,
        )
        assert blocked_plan["is_upgrade"] is False, blocked_plan
        assert blocked_plan["blocked_by_collision"] is True, blocked_plan
        assert blocked_plan["folder_collision"] is not None, blocked_plan
        assert blocked_plan["folder_collision"]["existing_folder"] == orig_folder, blocked_plan["folder_collision"]
        assert blocked_plan["folder_collision"]["suggested_variant_tag"] == "B&W Mod", blocked_plan["folder_collision"]
        assert blocked_plan["folder_collision"]["suggested_variant_folder"] == "Addams Family (Bally 1992) [B&W Mod]", blocked_plan["folder_collision"]
        try:
            execute_table_install(blocked_plan, run_scoreview_setup=False)
            raise AssertionError("Expected ValueError for blocked collision plan")
        except ValueError:
            pass

        side_folder = blocked_plan["folder_collision"]["suggested_variant_folder"]
        side_plan = plan_table_install(
            mv_dest,
            bw_items,
            folder_name=side_folder,
            vps_meta=taf_meta,
            title_sort_style="library",
            update_popper=False,
            allow_upgrade_existing=False,
        )
        assert side_plan["blocked_by_collision"] is False, side_plan
        assert side_plan["folder_collision"] is None, side_plan
        assert side_plan["is_upgrade"] is False, side_plan
        side_res = execute_table_install(side_plan, run_scoreview_setup=False)
        assert side_res["ok"] is True, side_res
        side_info = json.loads((mv_dest / side_folder / f"{side_folder}.info").read_text(encoding="utf-8"))
        assert side_info["Info"]["Title"] == "Addams Family, The [B&W Mod]", side_info
        # Original folder remains completely untouched
        assert (orig_dir / f"{orig_folder}.vpx").read_bytes() == orig_vpx_bytes
        assert json.loads((orig_dir / f"{orig_folder}.info").read_text(encoding="utf-8"))["Info"]["Title"] == "Addams Family, The"

        # 28. 10.9-aware Migrate protection for upgraded & customized 10.9 tables
        up_root = hlm_root / "upgrade_protect_test"
        up_vpx_root = up_root / "Visual Pinball"
        up_tables = up_vpx_root / "Tables"
        up_vpm = up_vpx_root / "VPinMAME"
        up_roms = up_vpm / "roms"
        up_pop_media = up_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        up_dest = up_root / "VisualPinball109" / "Tables"
        for d in (up_tables, up_roms, up_pop_media / "FullDMD", up_dest):
            d.mkdir(parents=True, exist_ok=True)
        (up_vpm / "VPMAlias.txt").write_text("acd_168,acd_168h\n", encoding="utf-8")
        (up_vpm / "DmdDevice.ini").write_text(
            "[virtualdmd]\nleft = 6472\ntop = 588\nwidth = 1776\nheight = 444\n"
            "[acd_168]\nvirtualdmd left = 6500\nvirtualdmd top = 600\nvirtualdmd width = 1600\nvirtualdmd height = 400\n",
            encoding="utf-8",
        )
        (up_roms / "acd_168h.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        acdc_src_vpx = up_tables / "ACDC.vpx"
        acdc_src_vpx.write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "acd_168"\nLoadVPM "01560000", "WPC.VBS", 3.26\n'}})
        )
        (up_tables / "ACDC.directb2s").write_text("<DirectB2SData><Images><DMDImage Value=\"AAAA\"/></Images></DirectB2SData>", encoding="utf-8")
        (up_tables / "ACDC.ini").write_text("[ScoreView]\nPriority.PUP = 40\n", encoding="utf-8")
        (up_tables / "ACDC.info").write_text('{"Info": {"Title": "Old 10.8 ACDC"}}', encoding="utf-8")
        (up_pop_media / "FullDMD" / "ACDC.mp4").write_bytes(b"acdc-fulldmd-mp4")

        # Populate migrated & upgraded 10.9 table folder (ACDC_v2.vpx + customized .ini/.nix/.info/alias.txt)
        acdc_109_dir = up_dest / "ACDC"
        (acdc_109_dir / "pinmame" / "roms").mkdir(parents=True, exist_ok=True)
        (acdc_109_dir / "user").mkdir(parents=True, exist_ok=True)
        (acdc_109_dir / "medias").mkdir(parents=True, exist_ok=True)
        (acdc_109_dir / "ACDC_v2.vpx").write_bytes(b"upgraded-10.9-vpx")
        (acdc_109_dir / "ACDC_v2.ini").write_text("[ScoreView]\nScoreViewWndX = 120\n", encoding="utf-8")
        (acdc_109_dir / "ACDC.nix").write_text("# custom 10.9 nix\n", encoding="utf-8")
        (acdc_109_dir / "ACDC_v2.info").write_text('{"Info": {"Title": "AC/DC LUCI (Upgraded)"}}', encoding="utf-8")
        (acdc_109_dir / "ACDC_v2.directb2s").write_text("<DirectB2SData/>", encoding="utf-8")
        (acdc_109_dir / "pinmame" / "alias.txt").write_text("acd_168,acd_170\r\n", encoding="utf-8")
        (acdc_109_dir / "pinmame" / "roms" / "acd_168h.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (acdc_109_dir / "user" / "VPReg.stg").write_bytes(empty_compound_file())
        (acdc_109_dir / "medias" / "(ScoreView) ACDC.mp4").write_bytes(b"acdc-fulldmd-mp4")

        up_args = build_parser().parse_args(
            [
                "--no-config",
                "--fulldmd-mode", "pup-video",
                "--migrate-dmd-positions",
                "--dmd-origin", "6400,0",
                "--source-vpx", str(up_vpx_root),
                "--source-tables", str(up_tables),
                "--source-vpinmame", str(up_vpm),
                "--source-roms", str(up_roms),
                "--source-popper-media", str(up_pop_media),
                "--dest-tables", str(up_dest),
            ]
        )
        up_cab = Cabinet.open(up_args)
        p_acdc = analyze_table(acdc_src_vpx, up_cab, {})
        assert not any(tr.kind == "vpx" or tr.dest.name.casefold() == "acdc.vpx" for tr in p_acdc.transfers), p_acdc.transfers
        assert (
            "Already migrated and upgraded in 10.9 (ACDC_v2.vpx); keeping 10.9 .vpx and customizations"
            in p_acdc.warnings
        ), p_acdc.warnings
        assert classify_warning(
            "Already migrated and upgraded in 10.9 (ACDC_v2.vpx); keeping 10.9 .vpx and customizations"
        ) == "info"
        protected_kinds = {"ini", "nix", "nix_bg", "pup_fulldmd", "pup_fulldmd_cfg", "info", "alias", "directb2s_overlay", "directb2s_strip_overlay"}
        assert not any(
            tr.kind in protected_kinds and tr.action in {"CREATE", "UPDATE", "COPY", "EXTRACT", "REMOVE"}
            for tr in p_acdc.transfers
        ), [tr for tr in p_acdc.transfers if tr.kind in protected_kinds]
        up_mig, up_part = detect_existing_migrations([p_acdc])
        assert "ACDC" in up_mig and "ACDC" not in up_part, (up_mig, up_part)
        # Empty transfers with any .vpx in dest_dir also counts as already_migrated
        empty_up_plan = TablePlan(stem="ACDC", vpx=acdc_src_vpx, dest_dir=acdc_109_dir, transfers=[])
        empty_mig, empty_part = detect_existing_migrations([empty_up_plan])
        assert "ACDC" in empty_mig and "ACDC" not in empty_part, (empty_mig, empty_part)

        # 29. Fast Two-Way Media Sync (>512 KB edge sampling, progress_cb, cancel_check, hardlink_dedup full SHA-256)
        fast_root = hlm_root / "ms_fast_test"
        fast_dest = fast_root / "VPX109" / "Tables"
        fast_dir = fast_dest / "BigTbl"
        fast_medias = fast_dir / "medias"
        fast_pop = fast_root / "POPMedia"
        for d in (fast_medias, fast_pop / "BackGlass", fast_pop / "PlayField", fast_pop / "Wheel"):
            d.mkdir(parents=True, exist_ok=True)
        (fast_dir / "BigTbl.vpx").write_bytes(b"vpx")

        big_size = 700_000
        big_base = bytearray(b"\x01" * big_size)
        # 1) Identical >512 KB file -> hardlink_dedup & executes safely
        pop_big_same = fast_pop / "BackGlass" / "BigTbl.mp4"
        vpx_big_same = fast_medias / "(Backglass) BigTbl.mp4"
        pop_big_same.write_bytes(big_base)
        vpx_big_same.write_bytes(big_base)

        # 2) Same-size >512 KB file differing ONLY in the middle 64 KB window -> detected as conflict/update, NOT in_sync
        pop_big_mid = fast_pop / "PlayField" / "BigTbl.mp4"
        vpx_big_mid = fast_medias / "(Playfield) BigTbl.mp4"
        vpx_big_mid.write_bytes(big_base)
        mid_diff = bytearray(big_base)
        mid_diff[big_size // 2] = 0x99
        pop_big_mid.write_bytes(mid_diff)
        os.utime(vpx_big_mid, (now_ts - 60.0, now_ts - 60.0))
        os.utime(pop_big_mid, (now_ts, now_ts))

        # 3) Same-size >512 KB file with identical head/middle/tail 64 KB samples, differing ONLY at byte 100_000:
        # fast scan proposes hardlink_dedup, and execute_two_way_media_sync catches mismatch via full SHA-256!
        pop_big_sneaky = fast_pop / "Wheel" / "BigTbl.mp4"
        vpx_big_sneaky = fast_medias / "(Wheel) BigTbl.mp4"
        pop_big_sneaky.write_bytes(big_base)
        sneaky_diff = bytearray(big_base)
        sneaky_diff[100_000] = 0x77
        vpx_big_sneaky.write_bytes(sneaky_diff)

        fast_entries = [{"folder_name": "BigTbl", "stem": "BigTbl", "table_dir": fast_dir}]
        seen_cb: list[tuple[int, int, str]] = []
        fast_plan = plan_two_way_media_sync(
            fast_dest,
            fast_pop,
            table_entries=fast_entries,
            hardlink_media=True,
            dedup_identical_hardlinks=True,
            _allow_posix_hardlink=True,
            progress_cb=lambda idx, tot, lbl: seen_cb.append((idx, tot, lbl)),
        )
        assert fast_plan.cancelled is False
        assert seen_cb == [
            (0, 1, "Indexing Popper media folders..."),
            (1, 1, "BigTbl"),
        ], seen_cb
        fast_by_slot = {it.slot: it for it in fast_plan.items}
        assert fast_by_slot["backglass"].action == "hardlink_dedup", fast_by_slot["backglass"]
        assert fast_by_slot["playfield"].action == "copy_to_109", fast_by_slot["playfield"]
        assert "(same size, content differs)" in fast_by_slot["playfield"].reason, fast_by_slot["playfield"].reason
        assert fast_by_slot["wheel"].action == "hardlink_dedup", fast_by_slot["wheel"]

        # Same-size different-mtime files with identical bytes (including .jpg vs .jpeg alias) are in_sync in both modes,
        # while verify_same_size_crc=True catches the sneaky byte at 100_000 (outside head/mid/tail 64 KiB samples)!
        (fast_pop / "Topper").mkdir(parents=True, exist_ok=True)
        pop_topper_jpg = fast_pop / "Topper" / "BigTbl.jpg"
        vpx_topper_jpeg = fast_medias / "(Topper) BigTbl.jpeg"
        pop_topper_jpg.write_bytes(b"identical-jpeg-bytes-xyz")
        vpx_topper_jpeg.write_bytes(b"identical-jpeg-bytes-xyz")
        os.utime(vpx_topper_jpeg, (now_ts - 300.0, now_ts - 300.0))
        os.utime(pop_topper_jpg, (now_ts, now_ts))
        os.utime(vpx_big_sneaky, (now_ts - 120.0, now_ts - 120.0))
        os.utime(pop_big_sneaky, (now_ts, now_ts))

        alias_fast_plan = plan_two_way_media_sync(
            fast_dest,
            fast_pop,
            table_entries=fast_entries,
            verify_same_size_crc=False,
        )
        assert alias_fast_plan.verify_same_size_crc is False
        alias_fast_slots = {it.slot: it for it in alias_fast_plan.items}
        assert alias_fast_slots["topper"].action == "in_sync", alias_fast_slots["topper"]
        assert alias_fast_slots["topper"].reason == "identical size & sampled content", alias_fast_slots["topper"]
        assert alias_fast_slots["wheel"].action == "in_sync", alias_fast_slots["wheel"]

        crc_plan = plan_two_way_media_sync(
            fast_dest,
            fast_pop,
            table_entries=fast_entries,
            verify_same_size_crc=True,
        )
        assert crc_plan.verify_same_size_crc is True
        assert crc_plan.to_dict()["verify_same_size_crc"] is True
        crc_slots = {it.slot: it for it in crc_plan.items}
        assert crc_slots["topper"].action == "in_sync", crc_slots["topper"]
        assert crc_slots["topper"].reason == "identical content (CRC32 match)", crc_slots["topper"]
        assert crc_slots["wheel"].action == "copy_to_109", crc_slots["wheel"]
        assert "same size, CRC32 differs:" in crc_slots["wheel"].reason, crc_slots["wheel"].reason

        fast_exec = execute_two_way_media_sync(fast_plan, dry_run=False)
        assert fast_exec.failed_count == 0, fast_exec
        assert fast_exec.dedup_hardlinked == 1, fast_exec
        assert fast_exec.skipped_count == 1, fast_exec
        assert os.path.samefile(pop_big_same, vpx_big_same)
        assert not os.path.samefile(pop_big_sneaky, vpx_big_sneaky)
        assert vpx_big_sneaky.read_bytes()[100_000] == 0x77
        assert "SHA-256" in fast_by_slot["wheel"].reason

        # Cancellation stops scan cleanly and sets plan.cancelled = True
        cancelled_plan = plan_two_way_media_sync(
            fast_dest,
            fast_pop,
            table_entries=fast_entries,
            cancel_check=lambda: True,
        )
        assert cancelled_plan.cancelled is True and cancelled_plan.tables_scanned == 0, cancelled_plan

        # 30. Protect 10.9 colorization/ROM-alias/pupvideos on already-migrated tables (AC-DC LUCI regression)
        color_prot_root = hlm_root / "color_prot_test"
        cp_108 = color_prot_root / "VP108"
        cp_108_tables = cp_108 / "Tables"
        cp_108_roms = cp_108 / "VPinMAME" / "roms"
        cp_108_altc = cp_108 / "VPinMAME" / "altcolor" / "acd_170hc"
        cp_108_pup = color_prot_root / "PUPVideos" / "acd_170hc"
        cp_109_tables = color_prot_root / "VP109" / "Tables"
        cp_109_acdc = cp_109_tables / "ACDC_LUCI"
        for d in (
            cp_108_tables,
            cp_108_roms,
            cp_108_altc,
            cp_108_pup,
            cp_109_acdc / "pinmame" / "roms",
            cp_109_acdc / "vni" / "acd_170h",
            cp_109_acdc / "pupvideos" / "acd_170hc",
        ):
            d.mkdir(parents=True, exist_ok=True)
        cp_src_vpx = cp_108_tables / "ACDC_LUCI.vpx"
        cp_src_vpx.write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'Const cGameName = "acd_170hc"\nLoadVPM "01560000", "SAM.VBS", 3.26\n'}}
            )
        )
        (cp_108_roms / "acd_170hc.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (cp_108_altc / "pin2dmd.pal").write_bytes(b"PAL800")
        (cp_108_pup / "screens.pup").write_text("ScreenNum\n5,1\n", encoding="utf-8")
        # 10.9 folder already migrated with aliased ROM + mirrored vni/acd_170h/acd_170h.pal + custom pupvideos
        (cp_109_acdc / "ACDC_LUCI.vpx").write_bytes(cp_src_vpx.read_bytes())
        (cp_109_acdc / "pinmame" / "roms" / "acd_170hc.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (cp_109_acdc / "pinmame" / "alias.txt").write_text("acd_170h,acd_170hc\r\n", encoding="utf-8")
        (cp_109_acdc / "vni" / "acd_170h" / "acd_170h.pal").write_bytes(b"PAL800")
        (cp_109_acdc / "pupvideos" / "acd_170hc" / "screens.pup").write_text("CUSTOM109\n", encoding="utf-8")
        cp_args = build_parser().parse_args(
            [
                "--source-vpx", str(cp_108),
                "--source-tables", str(cp_108_tables),
                "--source-roms", str(cp_108_roms),
                "--source-altcolor", str(cp_108 / "VPinMAME" / "altcolor"),
                "--source-pupvideos", str(color_prot_root / "PUPVideos"),
                "--dest-tables", str(cp_109_tables),
                "--no-media",
                "--no-html",
            ]
        )
        cp_cab = Cabinet.open(cp_args)
        cp_plan = analyze_table(cp_src_vpx, cp_cab, {})
        assert not any(tr.kind in {"vni", "serum", "pac_convert"} for tr in cp_plan.transfers), cp_plan.transfers
        assert not any(tr.kind == "pup" for tr in cp_plan.transfers), cp_plan.transfers
        assert not any(tr.kind == "rom" for tr in cp_plan.transfers), cp_plan.transfers

        # 31. Popper 10.9 played_in_109 uses LastPlayed > DateAdded (ignores carried-over 10.8 stats)
        lp_db = color_prot_root / "PUPDatabase_lastplayed.db"
        lp_conn = sqlite3.connect(str(lp_db))
        try:
            lp_conn.executescript(
                """
                CREATE TABLE Emulators (EMUID INTEGER PRIMARY KEY, EmuName TEXT, DirGames TEXT);
                CREATE TABLE Games (GameID INTEGER PRIMARY KEY, EMUID INTEGER, GameName TEXT, GameFileName TEXT, DateAdded TEXT);
                CREATE TABLE GamesStats (UniqueID INTEGER PRIMARY KEY, GameID INTEGER, LastPlayed TEXT, NumberPlays INTEGER, TimePlayedSecs INTEGER);
                INSERT INTO Emulators VALUES (1, 'Visual Pinball X', 'C:\\Visual Pinball\\Tables');
                INSERT INTO Emulators VALUES (2, 'Visual Pinball X 10.9', 'C:\\VP109\\Tables');
                -- Carried-over 10.8 play (LastPlayed BEFORE DateAdded) -> NOT played_in_109
                INSERT INTO Games VALUES (10, 2, 'OldPlay', 'OldPlay\\OldPlay.vpx', '2026-12-27 12:00:00');
                INSERT INTO GamesStats VALUES (1, 10, '2025-11-01 20:00:00', 15, 3600);
                -- Real 10.9 play (LastPlayed AFTER DateAdded) -> played_in_109 = True
                INSERT INTO Games VALUES (11, 2, 'NewPlay', 'NewPlay\\NewPlay.vpx', '2026-12-27 12:00:00');
                INSERT INTO GamesStats VALUES (2, 11, '2026-12-28 18:30:00', 16, 4000);
                -- Never played -> played_in_109 = False
                INSERT INTO Games VALUES (12, 2, 'ZeroPlay', 'ZeroPlay\\ZeroPlay.vpx', '2026-12-27 12:00:00');
                -- Blank DateAdded + blank LastPlayed -> NOT played_in_109
                INSERT INTO Games VALUES (13, 2, 'BlankTs', 'BlankTs\\BlankTs.vpx', '');
                INSERT INTO GamesStats VALUES (3, 13, '', 5, 100);
                -- Blank DateAdded + LastPlayed identical to 10.8 counterpart -> NOT played_in_109
                INSERT INTO Games VALUES (101, 1, 'SameAs108', 'SameAs108.vpx', '');
                INSERT INTO GamesStats VALUES (4, 101, '2026-06-15 10:00:00', 9, 500);
                INSERT INTO Games VALUES (14, 2, 'SameAs108', 'SameAs108\\SameAs108.vpx', '');
                INSERT INTO GamesStats VALUES (5, 14, '2026-06-15 10:00:00', 9, 500);
                """
            )
            lp_conn.commit()
        finally:
            lp_conn.close()
        from ..popper import load_popper_109_status
        lp_snap = load_popper_109_status(lp_db, emu109_name="Visual Pinball X 10.9")
        assert lp_snap.games_109["oldplay"].plays == 15
        assert lp_snap.games_109["oldplay"].played_in_109 is False, lp_snap.games_109["oldplay"]
        assert lp_snap.games_109["newplay"].plays == 16
        assert lp_snap.games_109["newplay"].played_in_109 is True, lp_snap.games_109["newplay"]
        assert lp_snap.games_109["zeroplay"].played_in_109 is False, lp_snap.games_109["zeroplay"]
        assert lp_snap.games_109["blankts"].played_in_109 is False, lp_snap.games_109["blankts"]
        assert lp_snap.games_109["sameas108"].played_in_109 is False, lp_snap.games_109["sameas108"]

        # 32. VPX 10.9 executable auto-detection (find_vpx109_exe) & vpx109_exe config INI round-trip
        exe_root = hlm_root / "exe_detect"
        exe_dest = exe_root / "VP109" / "Tables"
        exe_dest.mkdir(parents=True, exist_ok=True)
        exe_pop_dir = exe_root / "PopperLaunch"
        exe_pop_dir.mkdir(parents=True, exist_ok=True)
        exe_explicit_dir = exe_root / "ExplicitDir"
        exe_explicit_dir.mkdir(parents=True, exist_ok=True)
        exe_explicit_file = exe_root / "Custom" / "VPinballX_GL64.exe"
        exe_explicit_file.parent.mkdir(parents=True, exist_ok=True)
        exe_explicit_file.write_bytes(b"MZ-explicit-file")

        # 32a. No executable in dest_tables.parent or popper_db -> (None, "") on non-win32
        if sys.platform != "win32":
            assert find_vpx109_exe(exe_dest) == (None, "")

        # 32b. Priority 3: dest_tables.parent (prefers higher-priority candidate case-insensitively)
        sib_low = exe_dest.parent / "vpinballx.exe"
        sib_low.write_bytes(b"MZ-low")
        found_exe, found_src = find_vpx109_exe(exe_dest)
        assert found_exe == sib_low and found_src == "VPX 10.9 folder", (found_exe, found_src)
        sib_high = exe_dest.parent / "VPinballX_BGFX64.exe"
        sib_high.write_bytes(b"MZ-high")
        found_exe, found_src = find_vpx109_exe(exe_dest)
        assert found_exe == sib_high and found_src == "VPX 10.9 folder", (found_exe, found_src)

        # 32c. Priority 2: Popper 10.9 emulator EmuLaunchDir overrides dest_tables.parent
        pop_exe = exe_pop_dir / "VPinballX64.exe"
        pop_exe.write_bytes(b"MZ-popper")
        exe_db = exe_root / "PUPDatabase_exe.db"
        exe_conn = sqlite3.connect(str(exe_db))
        try:
            exe_conn.executescript(
                """
                CREATE TABLE Emulators (EMUID INTEGER PRIMARY KEY, EmuName TEXT, DirGames TEXT, EmuLaunchDir TEXT);
                """
            )
            exe_conn.execute(
                "INSERT INTO Emulators VALUES (1, 'Visual Pinball X', ?, ?)",
                (str(exe_root / "VP108" / "Tables"), str(exe_root / "VP108")),
            )
            exe_conn.execute(
                "INSERT INTO Emulators VALUES (2, 'Visual Pinball X 10.9', ?, ?)",
                (str(exe_dest), str(exe_pop_dir)),
            )
            exe_conn.commit()
        finally:
            exe_conn.close()
        found_exe, found_src = find_vpx109_exe(exe_dest, popper_db=exe_db)
        assert found_exe == pop_exe and found_src == "Popper 10.9 emulator", (found_exe, found_src)

        # 32d. Priority 1: explicit_exe (directory and file) overrides Popper & folder
        dir_exe = exe_explicit_dir / "VPinballX_BGFX64.exe"
        dir_exe.write_bytes(b"MZ-explicit-dir")
        found_exe, found_src = find_vpx109_exe(exe_dest, explicit_exe=exe_explicit_dir, popper_db=exe_db)
        assert found_exe == dir_exe and found_src == "settings", (found_exe, found_src)
        found_exe, found_src = find_vpx109_exe(exe_dest, explicit_exe=str(exe_explicit_file), popper_db=exe_db)
        assert found_exe == exe_explicit_file and found_src == "settings", (found_exe, found_src)
        assert VPX109_EXE_CANDIDATES[0] == "VPinballX_BGFX64.exe"

        # 32e. render_config_ini / load_config_ini round-trip for vpx109_exe
        exe_ini = exe_root / "exe_config.ini"
        exe_ini.write_text(
            render_config_ini({}, dest_tables=str(exe_dest), vpx109_exe=str(exe_explicit_file)),
            encoding="utf-8",
        )
        exe_cfg = load_config_ini(exe_ini)
        assert exe_cfg.paths.get("vpx109_exe") == str(exe_explicit_file), exe_cfg.paths

        # 33. Popper 10.9 [ALTMODE] LaunchScript + update_popper_109_launch_script
        assert "-TableIni" in VPX109_POPPER_LAUNCH_SCRIPT
        assert "Plugin.PUP=0" in VPX109_POPPER_LAUNCH_SCRIPT
        ls_db = exe_root / "PUPDatabase_launchscript.db"
        ls_conn = sqlite3.connect(str(ls_db))
        try:
            ls_conn.executescript(
                """
                CREATE TABLE Emulators (EMUID INTEGER PRIMARY KEY, EmuName TEXT, DirGames TEXT, LaunchScript TEXT);
                """
            )
            ls_conn.execute(
                "INSERT INTO Emulators VALUES (1, 'Visual Pinball X', ?, 'START old.exe')",
                (str(exe_root / "VP108" / "Tables"),),
            )
            ls_conn.execute(
                "INSERT INTO Emulators VALUES (2, 'Visual Pinball X 10.9', ?, 'START /min \"\" VPinballX_BGFX64.exe -play \"[GAMEFULLNAME]\"')",
                (str(exe_dest),),
            )
            ls_conn.commit()
        finally:
            ls_conn.close()

        ls_dry = update_popper_109_launch_script(ls_db, dest_tables=exe_dest, dry_run=True)
        assert ls_dry["updated"] is False and ls_dry["already_up_to_date"] is False, ls_dry
        assert ls_dry["emu_id"] == 2 and ls_dry["script"] == VPX109_POPPER_LAUNCH_SCRIPT, ls_dry

        ls_apply = update_popper_109_launch_script(ls_db, dest_tables=exe_dest, dry_run=False)
        assert ls_apply["updated"] is True and ls_apply["already_up_to_date"] is False, ls_apply
        assert ls_apply["backup_path"] and Path(ls_apply["backup_path"]).is_file(), ls_apply

        ls_chk_conn = sqlite3.connect(str(ls_db))
        try:
            cur_ls = ls_chk_conn.execute("SELECT LaunchScript FROM Emulators WHERE EMUID = 2").fetchone()[0]
            assert cur_ls == VPX109_POPPER_LAUNCH_SCRIPT
        finally:
            ls_chk_conn.close()

        ls_idem = update_popper_109_launch_script(ls_db, dest_tables=exe_dest, dry_run=False)
        assert ls_idem["updated"] is False and ls_idem["already_up_to_date"] is True, ls_idem

        # 34. .B2SPro end-to-end in manage109, _read_b2s_dmd_rect 3-step lookup, sync_b2spro_table_inis, & VPinballX.ini fixes
        bpro_root = exe_root / "b2spro_root"
        bpro_vpx_dir = bpro_root / "VP109"
        bpro_tables = bpro_vpx_dir / "Tables"
        bpro_tbl_dir = bpro_tables / "ProTestTable"
        (bpro_vpx_dir / "plugins" / "b2spro").mkdir(parents=True, exist_ok=True)
        bpro_cfg_path = bpro_vpx_dir / "plugins" / "b2spro" / "plugin.cfg"
        bpro_cfg_path.write_text('[configuration]\nid = "B2SPro"\nversion = "1.9.0"\n', encoding="utf-8")
        bpro_tbl_dir.mkdir(parents=True, exist_ok=True)

        bpro_ini_path = bpro_vpx_dir / "VPinballX.ini"
        bpro_ini_path.write_text(
            "[Plugin.B2S]\n"
            "Enable = 1\n"
            "UpgradedSegmentRendering = 1\n"
            "ShowGrill = 0\n"
            "UsedLEDType = 2\n",
            encoding="utf-8",
        )
        assert detect_b2spro_plugin_installed(bpro_tables) is True
        assert is_b2spro_enabled_in_ini(bpro_ini_path) is False

        bpro_chk = inspect_vpx109_ini(bpro_ini_path, dest_tables=bpro_tables, has_b2spro_tables=True)
        assert bpro_chk.b2spro_installed is True and bpro_chk.b2spro_active is False, bpro_chk
        assert bpro_chk.b2spro_version == "1.9.0" and "1.9.2+" in bpro_chk.b2spro_version_warning, bpro_chk
        bpro_cfg_path.write_text('[configuration]\nid = "B2SPro"\nversion = "1.9.2"\n', encoding="utf-8")
        bpro_chk_ok = inspect_vpx109_ini(bpro_ini_path, dest_tables=bpro_tables, has_b2spro_tables=True)
        assert bpro_chk_ok.b2spro_version == "1.9.2" and bpro_chk_ok.b2spro_version_warning == "", bpro_chk_ok
        bpro_fix_map = {fx.id: fx for fx in bpro_chk.fixes}
        assert "b2spro_enable" in bpro_fix_map and bpro_fix_map["b2spro_enable"].needs_fix is True
        assert bpro_fix_map["b2spro_enable"].updates["Enable"] == "1"
        assert bpro_fix_map["b2spro_enable"].updates["UpgradedSegmentRendering"] == "1"
        assert bpro_fix_map["b2spro_enable"].updates["ShowGrill"] == "0"
        assert bpro_fix_map["b2spro_enable"].updates["UsedLEDType"] == "2"
        assert "b2s_disable_for_b2spro" in bpro_fix_map and bpro_fix_map["b2s_disable_for_b2spro"].needs_fix is True

        _bak_bpro, _cnt_bpro = apply_vpx109_ini_fixes(
            bpro_ini_path,
            [bpro_fix_map["b2spro_enable"], bpro_fix_map["b2s_disable_for_b2spro"]],
        )
        assert is_b2spro_enabled_in_ini(bpro_ini_path) is True
        bpro_ini_vals = read_ini_values(bpro_ini_path)
        assert bpro_ini_vals["plugin.b2spro"]["enable"] == "1"
        assert bpro_ini_vals["plugin.b2spro"]["upgradedsegmentrendering"] == "1"
        assert bpro_ini_vals["plugin.b2spro"]["showgrill"] == "0"
        assert bpro_ini_vals["plugin.b2s"]["enable"] == "0"

        bpro_vpx = bpro_tbl_dir / "ProTestTable.vpx"
        bpro_vpx.write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'Const cGameName = "pro_100"\nLoadVPM "01560000", "WPC.VBS", 3.26\n'}}
            )
        )
        bpro_png = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">IIBBBBB", 800, 300, 8, 2, 0, 0, 0)
            + b"\x00\x00\x00\x00"
        )
        bpro_bytes = (
            f'<DirectB2SData><Images><DMDImage Value="{base64.b64encode(bpro_png).decode("ascii")}"/></Images></DirectB2SData>\n'
        ).encode("utf-8")
        bpro_file = bpro_tbl_dir / "ProTestTable.B2SPro"
        bpro_file.write_bytes(bpro_bytes)
        bpro_tbl_ini = bpro_tbl_dir / "ProTestTable.ini"
        bpro_tbl_ini.write_text(
            "[Plugin.B2S]\n"
            "ShowGrill = 0\n"
            "DualMode = 1\n",
            encoding="utf-8",
        )

        # Verify _read_b2s_dmd_rect 3-step lookup order (.B2SPro.displays.xml > .B2SPro tail > .directb2s tail)
        bpro_legacy_b2s = bpro_tbl_dir / "ProTestTable.directb2s"
        bpro_legacy_b2s.write_text(
            '<DirectB2SData><Displays><DMD Target="ScoreView" X="10" Y="20" W="300" H="100"/></Displays></DirectB2SData>',
            encoding="utf-8",
        )
        assert _read_b2s_dmd_rect(bpro_file) == (10, 20, 300, 100)
        bpro_file_with_tail = bpro_tbl_dir / "TailOnly.B2SPro"
        bpro_file_with_tail.write_text(
            '<DirectB2SData><Displays><DMD Target="ScoreView" X="30" Y="40" W="320" H="110"/></Displays></DirectB2SData>',
            encoding="utf-8",
        )
        (bpro_tbl_dir / "TailOnly.directb2s").write_text(
            '<DirectB2SData><Displays><DMD Target="ScoreView" X="1" Y="2" W="50" H="20"/></Displays></DirectB2SData>',
            encoding="utf-8",
        )
        assert _read_b2s_dmd_rect(bpro_file_with_tail) == (30, 40, 320, 110)
        bpro_tail_sidecar = b2spro_displays_xml_path(bpro_file_with_tail)
        bpro_tail_sidecar.write_bytes(
            render_b2spro_displays_xml(b'<Displays><DMD Target="ScoreView" X="50" Y="60" W="400" H="120"/></Displays>')
        )
        assert _read_b2s_dmd_rect(bpro_file_with_tail) == (50, 60, 400, 120)
        bpro_legacy_b2s.unlink()
        bpro_file_with_tail.unlink()
        (bpro_tbl_dir / "TailOnly.directb2s").unlink()
        bpro_tail_sidecar.unlink()

        bpro_ctx = build_manage109_context(bpro_tables, dmd_origin=(6400, 0))
        bpro_scanned = scan_109_tables(bpro_tables, bpro_ctx)
        assert len(bpro_scanned) == 1
        bpro_tbl = bpro_scanned[0]
        assert is_b2spro_path(bpro_tbl.b2s_path) is True
        assert bpro_tbl.b2s_is_pro is True
        assert bpro_tbl.b2s_needs_pro_ini_sync is True
        assert "b2s" in bpro_tbl.dmd_targets

        # Preview extraction reads <DMDImage> from .B2SPro
        bpro_prev = resolve_109_dmd_preview_media(bpro_tbl, "b2s")
        assert bpro_prev is not None and bpro_prev["kind"] == "b2s_image"
        bpro_extracted = extract_directb2s_dmd_image(bpro_prev["path"])
        assert bpro_extracted is not None and bpro_extracted[0] == bpro_png

        # Updating DMD position writes .B2SPro.displays.xml without altering .B2SPro bytes
        bpro_pos_res = manage_109_update_dmd_position_action(
            bpro_tables, bpro_ctx, "ProTestTable", "b2s", (120, 75, 560, 150), dry_run=False
        )
        assert bpro_pos_res["counts"]["failed"] == 0, bpro_pos_res
        assert bpro_file.read_bytes() == bpro_bytes, ".B2SPro bytes must remain untouched"
        disp_sidecar = b2spro_displays_xml_path(bpro_file)
        assert disp_sidecar.is_file()
        assert _read_b2s_dmd_rect(bpro_file) == (120, 75, 560, 150)

        # Rescanning picks up the new .B2SPro.displays.xml overlay immediately (cache invalidation + live tail check)
        bpro_rescanned = scan_109_tables(bpro_tables, bpro_ctx)[0]
        assert bpro_rescanned.b2s_overlay_state == "active", bpro_rescanned.b2s_overlay_state
        assert bpro_rescanned.dmd_targets["b2s"]["rect"] == [120, 75, 560, 150]

        # sync_b2spro_table_inis dry_run + apply mirrors [Plugin.B2S] -> [Plugin.B2SPro] keeping [Plugin.B2S] intact
        sync_dry = sync_b2spro_table_inis(bpro_tables, dry_run=True)
        assert sync_dry["counts"]["applied"] == 1 and sync_dry["counts"]["errors"] == 0, sync_dry
        assert "[Plugin.B2SPro]" not in bpro_tbl_ini.read_text(encoding="utf-8")

        sync_run = sync_b2spro_table_inis(bpro_tables, dry_run=False)
        assert sync_run["counts"]["applied"] == 1 and sync_run["counts"]["errors"] == 0, sync_run
        synced_vals = read_ini_values(bpro_tbl_ini)
        assert synced_vals["plugin.b2spro"]["showgrill"] == "0"
        assert synced_vals["plugin.b2spro"]["dualmode"] == "1"
        assert synced_vals["plugin.b2s"]["showgrill"] == "0"
        assert synced_vals["plugin.b2s"]["dualmode"] == "1"
        assert all(k.casefold() in {x.casefold() for x in B2SPRO_SETTINGS_KEYS} for k in synced_vals["plugin.b2spro"])

        bpro_after_sync = scan_109_tables(bpro_tables, bpro_ctx)[0]
        assert bpro_after_sync.b2s_needs_pro_ini_sync is False

        # 35. Library Sort Tables & Atomic Table Directory Renames (single + bulk)
        assert suggest_library_sort_folder("The Addams Family (Bally 1992)", "library") == "Addams Family, The (Bally 1992)"
        assert suggest_library_sort_folder("The Addams Family (Bally 1992) [VPW]", "library") == "Addams Family, The (Bally 1992) [VPW]"
        assert suggest_library_sort_folder("An American Tail (1991)", "library") == "American Tail, An (1991)"
        assert suggest_library_sort_folder("A Space Odyssey (1970)", "library") == "Space Odyssey, A (1970)"
        assert suggest_library_sort_folder("Addams Family, The (Bally 1992)", "strict") == "The Addams Family (Bally 1992)"
        assert suggest_library_sort_folder("Addams Family, The (Bally 1992) [Gold]", "strict") == "The Addams Family (Bally 1992) [Gold]"

        assert suggest_folder_name(title="The Addams Family", manufacturer="Bally", year=1992, library_sort=True) == "Addams Family, The (Bally 1992)"
        assert suggest_folder_name(title="The Addams Family", manufacturer="Bally", year=1992, library_sort=False) == "The Addams Family (Bally 1992)"

        lib_ini_path = exe_root / "library_sort_roundtrip.ini"
        lib_ini_txt = render_config_ini({}, dest_tables=str(bpro_tables), library_sort_tables=True)
        assert "library_sort_tables = true" in lib_ini_txt
        lib_ini_path.write_text(lib_ini_txt, encoding="utf-8")
        assert load_config_ini(lib_ini_path).options.get("library_sort_tables") is True
        lib_ini_path.write_text(render_config_ini({}, dest_tables=str(bpro_tables), library_sort_tables=False), encoding="utf-8")
        assert load_config_ini(lib_ini_path).options.get("library_sort_tables") is False

        ren_root = exe_root / "rename_e2e"
        ren_dest = ren_root / "VP109" / "Tables"
        ren_108_tables = ren_root / "VP108" / "Tables"
        ren_pop_dir = ren_root / "PinUPSystem"
        ren_pmedia = ren_pop_dir / "POPMedia" / "Visual Pinball X"
        ren_pmedia_bg = ren_pmedia / "BackGlass"
        ren_pmedia_bg.mkdir(parents=True, exist_ok=True)
        ren_108_tables.mkdir(parents=True, exist_ok=True)

        taf_old_name = "The Addams Family (Bally 1992)"
        taf_new_name = "Addams Family, The (Bally 1992)"
        taf_dir = ren_dest / taf_old_name
        taf_medias = taf_dir / "medias"
        taf_medias.mkdir(parents=True, exist_ok=True)
        taf_vpx = taf_dir / "TAF_VPW_v2.vpx"
        taf_vpx.write_bytes(build_compound_file({"GameStg": {"GameData": b'Const cGameName = "taf_l7"\n'}}))

        taf_pop_bg = ren_pmedia_bg / f"{taf_old_name}.png"
        taf_pop_bg.write_bytes(b"fake-bg-png-data")
        taf_tbl_bg = taf_medias / f"(Backglass) {taf_old_name}.png"
        os.link(taf_pop_bg, taf_tbl_bg)
        orig_bg_ino = taf_pop_bg.stat().st_ino
        assert taf_pop_bg.stat().st_nlink == 2

        taf_nix = taf_dir / f"{taf_old_name}.nix"
        taf_nix.write_text(f"Image: ./medias/(Backglass) {taf_old_name}.png\n", encoding="utf-8")
        taf_info = taf_dir / f"{taf_old_name}.info"
        taf_info.write_text(json.dumps({"Info": {"Title": "The Addams Family"}}, indent=2), encoding="utf-8")

        # Collision pair: "The Shadow (Bally 1994)" cannot bulk-rename because "Shadow, The (Bally 1994)" already exists
        for sh_name, sh_vpx in (("The Shadow (Bally 1994)", "Shadow_A.vpx"), ("Shadow, The (Bally 1994)", "Shadow_B.vpx")):
            sh_dir = ren_dest / sh_name
            sh_dir.mkdir(parents=True, exist_ok=True)
            (sh_dir / sh_vpx).write_bytes(build_compound_file({"GameStg": {"GameData": b'Const cGameName = "ts_lx6"\n'}}))

        ren_db = ren_pop_dir / "PUPDatabase.db"
        rconn = sqlite3.connect(str(ren_db))
        try:
            rconn.executescript(
                """
                CREATE TABLE Emulators (EMUID INTEGER PRIMARY KEY, EmuName TEXT, DirGames TEXT, DirMedia TEXT);
                CREATE TABLE Games (
                    GameID INTEGER PRIMARY KEY, EMUID INTEGER, GameName TEXT,
                    GameFileName TEXT, GameDisplay TEXT, DateUpdated TEXT
                );
                """
            )
            rconn.execute("INSERT INTO Emulators VALUES (1, 'Visual Pinball X', ?, ?)", (str(ren_108_tables), str(ren_pmedia)))
            rconn.execute("INSERT INTO Emulators VALUES (2, 'Visual Pinball X 10.9', ?, ?)", (str(ren_dest), str(ren_pmedia)))
            rconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay) VALUES (10, 1, ?, ?, ?)",
                (taf_old_name, f"{taf_old_name}.vpx", "The Addams Family"),
            )
            rconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay) VALUES (20, 2, ?, ?, ?)",
                (taf_old_name, f"{taf_old_name}\\TAF_VPW_v2.vpx", "The Addams Family"),
            )
            rconn.commit()
        finally:
            rconn.close()

        save_migration_state(
            ren_dest,
            {taf_old_name.casefold(): {"stem": taf_old_name, "status": "verified", "note": "ok"}},
        )

        bulk_plan = plan_bulk_sort_renames(
            ren_dest,
            style="library",
            popper_db=ren_db,
            popper_media=ren_pmedia,
        )
        assert bulk_plan["summary"]["conflicts"] == 1, bulk_plan
        assert bulk_plan["summary"]["actionable"] == 1, bulk_plan
        taf_item = next(it for it in bulk_plan["items"] if it["old_folder"] == taf_old_name)
        assert taf_item["status"] == "ready" and taf_item["new_folder"] == taf_new_name, taf_item
        sh_item = next(it for it in bulk_plan["items"] if it["old_folder"] == "The Shadow (Bally 1994)")
        assert sh_item["status"] == "conflict", sh_item

        ren_exec = execute_table_renames(bulk_plan, dest_tables=ren_dest, popper_db=ren_db, dry_run=False)
        assert ren_exec["failed_count"] == 0, ren_exec
        assert ren_exec["renamed_dirs"] == 1, ren_exec
        assert ren_exec["renamed_table_media"] == 1, ren_exec
        assert ren_exec["renamed_popper_media"] == 1, ren_exec
        assert ren_exec["updated_infos"] == 1, ren_exec
        assert ren_exec["updated_popper_rows"] == 2, ren_exec

        taf_new_dir = ren_dest / taf_new_name
        assert taf_new_dir.is_dir() and not taf_dir.exists()
        assert (taf_new_dir / "TAF_VPW_v2.vpx").is_file(), "Original .vpx filename must stay unchanged"
        assert (taf_new_dir / "medias" / f"(Backglass) {taf_new_name}.png").is_file()
        assert f"./medias/(Backglass) {taf_new_name}.png" in (taf_new_dir / f"{taf_old_name}.nix").read_text(encoding="utf-8")
        new_info_doc = json.loads((taf_new_dir / f"{taf_new_name}.info").read_text(encoding="utf-8"))
        assert new_info_doc["Info"]["Title"] == "Addams Family, The", new_info_doc
        new_pop_bg = ren_pmedia_bg / f"{taf_new_name}.png"
        assert new_pop_bg.is_file() and not taf_pop_bg.exists()
        assert new_pop_bg.stat().st_ino == orig_bg_ino, "Hardlink inode must be preserved"
        assert (ren_dest / "The Shadow (Bally 1994)" / "Shadow_A.vpx").is_file(), "Conflicting folder must stay untouched"

        chk_rconn = sqlite3.connect(str(ren_db))
        try:
            row_108 = chk_rconn.execute("SELECT GameName, GameFileName FROM Games WHERE GameID = 10").fetchone()
            row_109 = chk_rconn.execute("SELECT GameName, GameFileName, GameDisplay FROM Games WHERE GameID = 20").fetchone()
            assert row_108 == (taf_new_name, f"{taf_old_name}.vpx"), row_108
            assert row_109 == (taf_new_name, f"{taf_new_name}\\TAF_VPW_v2.vpx", "Addams Family, The"), row_109
        finally:
            chk_rconn.close()

        new_ms = load_migration_state(ren_dest)
        assert taf_old_name.casefold() not in new_ms
        assert new_ms[taf_new_name.casefold()]["stem"] == taf_new_name
        assert new_ms[taf_new_name.casefold()]["status"] == "verified"

        # Single manual rename + title_sort_style="strict"
        single_plan = plan_table_renames(
            ren_dest,
            [(taf_new_name, "The Addams Family (Bally 1992)")],
            popper_db=ren_db,
            popper_media=ren_pmedia,
            title_sort_style="strict",
        )
        assert single_plan["summary"]["actionable"] == 1
        single_exec = execute_table_renames(single_plan, dest_tables=ren_dest, popper_db=ren_db, dry_run=False)
        assert single_exec["failed_count"] == 0 and single_exec["renamed_dirs"] == 1
        assert (ren_dest / taf_old_name / "TAF_VPW_v2.vpx").is_file()
        assert json.loads((ren_dest / taf_old_name / f"{taf_old_name}.info").read_text(encoding="utf-8"))["Info"]["Title"] == "The Addams Family"

        # Bulk canonical Title (Manufacturer Year) normalization (VPS -> .info -> Popper cascade + duplicate disambiguation)
        norm_root = exe_root / "normalize_e2e"
        norm_dest = norm_root / "VP109" / "Tables"
        norm_dest.mkdir(parents=True, exist_ok=True)
        norm_vps_catalog = VpsCatalog(
            [
                {
                    "id": "tommy1994",
                    "name": "The Who's Tommy Pinball Wizard",
                    "manufacturer": "Data East",
                    "year": 1994,
                    "tableFiles": [
                        {
                            "id": "tf_tommy_vpw",
                            "authors": ["VPW"],
                            "version": "1.2.1",
                            "tableFormat": "VPX",
                            "comment": "VPW Mod",
                        }
                    ],
                },
                {
                    "id": "cc1998",
                    "name": "Cactus Canyon",
                    "manufacturer": "Bally",
                    "year": 1998,
                    "tableFiles": [
                        {
                            "id": "tf_cc_vpw",
                            "authors": ["VPW"],
                            "version": "1.0",
                            "tableFormat": "VPX",
                            "comment": "VPW release",
                        },
                        {
                            "id": "tf_cc_vr",
                            "authors": ["Sixtoe"],
                            "version": "1.1",
                            "tableFormat": "VPX",
                            "features": ["VR"],
                            "comment": "VR Room",
                        },
                    ],
                },
            ]
        )

        # 1. VPS-linked messy folder -> library-sorted canonical name
        t_tommy = norm_dest / "The Who's Tommy Pinball Wizard (Data East 1994) VPWMod 1.2.1"
        t_tommy.mkdir(parents=True, exist_ok=True)
        (t_tommy / "Tommy_VPW.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b""}}))
        (t_tommy / f"{t_tommy.name}.info").write_text(
            json.dumps(
                {
                    "Info": {
                        "Title": "The Who's Tommy Pinball Wizard",
                        "VPSId": "tommy1994",
                        "VPSFileId": "tf_tommy_vpw",
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # 1b. VPS-linked messy folder preserving existing [B&W Mod] variant suffix
        t_tommy_bw = norm_dest / "Tommy_BW_1994 [B&W Mod]"
        t_tommy_bw.mkdir(parents=True, exist_ok=True)
        (t_tommy_bw / "Tommy_BW.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b""}}))
        (t_tommy_bw / f"{t_tommy_bw.name}.info").write_text(
            json.dumps(
                {
                    "Info": {
                        "Title": "The Who's Tommy Pinball Wizard",
                        "VPSId": "tommy1994",
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # 2. Unlinked table with complete .info (with duplicated trailing Mfg Year in Title)
        t_info = norm_dest / "Funhouse_Messy_v3"
        t_info.mkdir(parents=True, exist_ok=True)
        (t_info / "Funhouse.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b""}}))
        (t_info / f"{t_info.name}.info").write_text(
            json.dumps(
                {
                    "Info": {
                        "Title": "Funhouse (Williams 1990) [VPW]",
                        "Manufacturer": "Williams",
                        "Year": 1990,
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # 3. Unlinked table with incomplete .info (missing year & manufacturer) -> must be skipped
        t_incomplete = norm_dest / "Raw_Messy_Filename_v1"
        t_incomplete.mkdir(parents=True, exist_ok=True)
        (t_incomplete / "Raw_Messy_Filename_v1.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b""}}))
        (t_incomplete / f"{t_incomplete.name}.info").write_text(
            json.dumps({"Info": {"Title": "Raw Messy Filename"}}, indent=2),
            encoding="utf-8",
        )

        # 4. Unlinked table with no .info, resolved from Popper DB
        t_pop = norm_dest / "Popper_Only_Messy"
        t_pop.mkdir(parents=True, exist_ok=True)
        (t_pop / "Popper_Only_Table.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b""}}))
        norm_pop_db = norm_root / "PUPDatabase.db"
        np_conn = sqlite3.connect(str(norm_pop_db))
        try:
            np_conn.executescript(
                """
                CREATE TABLE Emulators (EMUID INTEGER PRIMARY KEY, EmuName TEXT, DirGames TEXT, DirMedia TEXT);
                CREATE TABLE Games (
                    GameID INTEGER PRIMARY KEY, EMUID INTEGER, GameName TEXT,
                    GameFileName TEXT, GameDisplay TEXT, Manufact TEXT, GameYear INTEGER,
                    ROM TEXT, Author TEXT, IPDBNum TEXT, TAGS TEXT, DesignedBy TEXT, CUSTOM2 TEXT,
                    NumPlayers INTEGER, GameType TEXT, GameTheme TEXT, GAMEVER TEXT, DateUpdated TEXT
                );
                CREATE TABLE GamesStats (GameID INTEGER, LastPlayed TEXT, NumberPlays INTEGER, TimePlayedSecs INTEGER);
                """
            )
            np_conn.execute("INSERT INTO Emulators VALUES (1, 'Visual Pinball X 10.9', ?, '')", (str(norm_dest),))
            np_conn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, Manufact, GameYear) VALUES (1, 1, ?, ?, ?, ?, ?)",
                (t_pop.name, f"{t_pop.name}\\Popper_Only_Table.vpx", "The Flintstones (Williams 1994)", "Williams", 1994),
            )
            np_conn.commit()
        finally:
            np_conn.close()

        # 5. Duplicate VPS game: two tables linked to cc1998 -> auto-disambiguated [Variant]
        t_cc_1 = norm_dest / "Cactus Canyon Old 1"
        t_cc_1.mkdir(parents=True, exist_ok=True)
        (t_cc_1 / "CC_VPW.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b""}}))
        (t_cc_1 / f"{t_cc_1.name}.info").write_text(
            json.dumps({"Info": {"Title": "Cactus Canyon", "VPSId": "cc1998", "VPSFileId": "tf_cc_vpw"}}, indent=2),
            encoding="utf-8",
        )
        t_cc_2 = norm_dest / "Cactus Canyon Old 2"
        t_cc_2.mkdir(parents=True, exist_ok=True)
        (t_cc_2 / "CC_VR.vpx").write_bytes(build_compound_file({"GameStg": {"GameData": b""}}))
        (t_cc_2 / f"{t_cc_2.name}.info").write_text(
            json.dumps({"Info": {"Title": "Cactus Canyon", "VPSId": "cc1998", "VPSFileId": "tf_cc_vr"}}, indent=2),
            encoding="utf-8",
        )

        # vps_only=True skips .info-only, Popper-only, and incomplete tables
        norm_vps_only_plan = plan_bulk_normalize_renames(
            norm_dest,
            library_sort=True,
            vps_only=True,
            vps_catalog=norm_vps_catalog,
            popper_db=norm_pop_db,
        )
        vps_only_by_old = {it["old_folder"]: it for it in norm_vps_only_plan["items"]}
        assert t_info.name not in vps_only_by_old
        assert t_pop.name not in vps_only_by_old
        assert t_incomplete.name not in vps_only_by_old
        assert vps_only_by_old[t_tommy.name]["new_folder"] == "Who's Tommy Pinball Wizard, The (Data East 1994)"
        assert vps_only_by_old[t_tommy.name]["source"] == "vps"
        assert vps_only_by_old[t_tommy_bw.name]["new_folder"] == "Who's Tommy Pinball Wizard, The (Data East 1994) [B&W Mod]"
        assert vps_only_by_old[t_tommy_bw.name]["source"] == "vps"

        # vps_only=False includes VPS + complete .info + Popper, skips incomplete, disambiguates duplicates
        norm_full_plan = plan_bulk_normalize_renames(
            norm_dest,
            library_sort=True,
            vps_only=False,
            vps_catalog=norm_vps_catalog,
            popper_db=norm_pop_db,
        )
        assert norm_full_plan["summary"]["conflicts"] == 0, norm_full_plan
        full_by_old = {it["old_folder"]: it for it in norm_full_plan["items"]}
        assert t_incomplete.name not in full_by_old
        assert full_by_old[t_tommy.name]["new_folder"] == "Who's Tommy Pinball Wizard, The (Data East 1994)"
        assert full_by_old[t_tommy.name]["source"] == "vps"
        assert full_by_old[t_tommy.name]["auto_variant"] is False
        assert full_by_old[t_tommy_bw.name]["new_folder"] == "Who's Tommy Pinball Wizard, The (Data East 1994) [B&W Mod]"
        assert full_by_old[t_info.name]["new_folder"] == "Funhouse (Williams 1990)"
        assert full_by_old[t_info.name]["source"] == "info"
        assert full_by_old[t_pop.name]["new_folder"] == "Flintstones, The (Williams 1994)"
        assert full_by_old[t_pop.name]["source"] == "popper"

        cc1_target = full_by_old[t_cc_1.name]["new_folder"]
        cc2_target = full_by_old[t_cc_2.name]["new_folder"]
        assert cc1_target != cc2_target, (cc1_target, cc2_target)
        assert cc1_target.startswith("Cactus Canyon (Bally 1998) [")
        assert cc2_target == "Cactus Canyon (Bally 1998) [VR]"
        assert full_by_old[t_cc_1.name]["auto_variant"] is True
        assert full_by_old[t_cc_2.name]["auto_variant"] is True

        norm_exec = execute_table_renames(norm_full_plan, dest_tables=norm_dest, popper_db=norm_pop_db, dry_run=False)
        assert norm_exec["failed_count"] == 0, norm_exec
        assert (norm_dest / "Who's Tommy Pinball Wizard, The (Data East 1994)" / "Tommy_VPW.vpx").is_file()
        assert (norm_dest / "Who's Tommy Pinball Wizard, The (Data East 1994) [B&W Mod]" / "Tommy_BW.vpx").is_file()
        assert (norm_dest / "Funhouse (Williams 1990)" / "Funhouse.vpx").is_file()
        assert (norm_dest / "Flintstones, The (Williams 1994)" / "Popper_Only_Table.vpx").is_file()
        assert (norm_dest / t_incomplete.name / "Raw_Messy_Filename_v1.vpx").is_file()
        assert (norm_dest / cc1_target / "CC_VPW.vpx").is_file()
        assert (norm_dest / cc2_target / "CC_VR.vpx").is_file()

        # 36. Post-install cleanup of imported files (origin_path, archive + collision, delete, safety guard, INI round-trip)
        assert normalize_imported_files_action("archive") == "archive"
        assert normalize_imported_files_action(" DELETE ") == "delete"
        assert normalize_imported_files_action("bogus") == "keep"
        assert normalize_imported_files_action(None) == "keep"

        with tempfile.TemporaryDirectory() as cl_tmp_dir:
            cleanup_root = Path(cl_tmp_dir) / "import_cleanup_test"
            cleanup_dl = cleanup_root / "downloads"
            cleanup_arch = cleanup_root / "import_archive"
            cleanup_dest = cleanup_root / "Tables109"
            cleanup_roms = cleanup_root / "CentralRoms"
            cleanup_dl.mkdir(parents=True, exist_ok=True)
            cleanup_arch.mkdir(parents=True, exist_ok=True)
            cleanup_dest.mkdir(parents=True, exist_ok=True)
            cleanup_roms.mkdir(parents=True, exist_ok=True)

            # INI round-trip for import_archive_dir and imported_files_action
            cleanup_ini = cleanup_root / "cleanup_cfg.ini"
            cleanup_ini.write_text(
                render_config_ini(
                    {},
                    dest_tables=str(cleanup_dest),
                    downloads_dir=str(cleanup_dl),
                    import_archive_dir=str(cleanup_arch),
                    imported_files_action="archive",
                ),
                encoding="utf-8",
            )
            loaded_cleanup_cfg = load_config_ini(cleanup_ini)
            assert loaded_cleanup_cfg.paths.get("import_archive_dir") == str(cleanup_arch), loaded_cleanup_cfg.paths
            assert loaded_cleanup_cfg.options.get("imported_files_action") == "archive", loaded_cleanup_cfg.options

            # origin_path tracking + archive cleanup with filename collision preservation
            cl_vpx_bytes = build_compound_file(
                {
                    "TableInfo": {"TableName": "Cleanup Test".encode("utf-16-le")},
                    "GameStg": {"GameData": b'Const cGameName = "cl_rom"\n'},
                }
            )
            cl_zip = cleanup_dl / "Cleanup_Table.zip"
            with zipfile.ZipFile(cl_zip, "w") as zf:
                zf.writestr("Cleanup_Table.vpx", cl_vpx_bytes)
                zf.writestr("Cleanup_Table.directb2s", "<DirectB2SData></DirectB2SData>")

            # Pre-populate collision file in archive dir
            existing_arch_file = cleanup_arch / cl_zip.name
            existing_arch_file.write_bytes(b"PRIOR_ARCHIVE_CONTENT")

            cl_items, cl_warn = classify_staged_paths([cl_zip], staging_root=cleanup_root / "stage_arch")
            assert not cl_warn, cl_warn
            assert len(cl_items) == 2
            assert all(it.origin_path == str(cl_zip.resolve()) for it in cl_items), [it.to_dict() for it in cl_items]
            assert cl_items[0].to_dict()["origin_path"] == str(cl_zip.resolve())

            cl_arch_plan = plan_table_install(
                cleanup_dest,
                cl_items,
                folder_name="Cleanup Test (Test 2026)",
                update_popper=False,
                imported_files_action="archive",
                import_archive_dir=cleanup_arch,
                downloads_dir=cleanup_dl,
            )
            assert cl_arch_plan["imported_files_action"] == "archive"
            assert len(cl_arch_plan["import_cleanup_actions"]) == 1
            assert cl_arch_plan["import_cleanup_actions"][0]["action"] == "ARCHIVE_IMPORT"

            cl_arch_res = execute_table_install(cl_arch_plan, run_scoreview_setup=False)
            assert cl_arch_res["ok"] is True
            assert cl_arch_res["imported_files_action"] == "archive"
            assert not cl_zip.exists(), "Original zip should be moved to archive"
            assert existing_arch_file.read_bytes() == b"PRIOR_ARCHIVE_CONTENT", "Existing archive file must not be overwritten"
            assert len(cl_arch_res["cleaned_imports"]) == 1
            moved_entry = cl_arch_res["cleaned_imports"][0]
            assert moved_entry["ok"] is True and moved_entry["action"] == "ARCHIVE_IMPORT", moved_entry
            moved_dest = Path(moved_entry["dest"])
            assert moved_dest.is_file() and moved_dest != existing_arch_file
            assert moved_dest.parent.resolve() == cleanup_arch.resolve()

            # Loose file delete cleanup
            loose_vpx = cleanup_dl / "Loose_Delete_Table.vpx"
            loose_vpx.write_bytes(cl_vpx_bytes)
            loose_items, loose_warn = classify_staged_paths([loose_vpx], staging_root=cleanup_root / "stage_del")
            assert not loose_warn, loose_warn
            assert len(loose_items) == 1
            assert loose_items[0].origin_path == str(loose_vpx.resolve())

            del_plan = plan_table_install(
                cleanup_dest,
                loose_items,
                folder_name="Loose Delete Table (Test 2026)",
                update_popper=False,
                imported_files_action="delete",
                downloads_dir=cleanup_dl,
            )
            assert len(del_plan["import_cleanup_actions"]) == 1
            assert del_plan["import_cleanup_actions"][0]["action"] == "DELETE_IMPORT"
            del_res = execute_table_install(del_plan, run_scoreview_setup=False)
            assert del_res["ok"] is True
            assert not loose_vpx.exists(), "Loose source file should be deleted after install"
            assert (cleanup_dest / "Loose Delete Table (Test 2026)" / "Loose_Delete_Table.vpx").is_file()
            assert len(del_res["cleaned_imports"]) == 1 and del_res["cleaned_imports"][0]["ok"] is True

            # Safety guard: never delete or move files inside central_rom_dirs or dest_tables
            prot_rom = cleanup_roms / "cl_rom.zip"
            with zipfile.ZipFile(prot_rom, "w") as zf:
                zf.writestr("rom.bin", b"ROMDATA")
            existing_tbl_dir = cleanup_dest / "Protected Table (Test 2026)"
            existing_tbl_dir.mkdir(parents=True, exist_ok=True)
            prot_vpx = existing_tbl_dir / "Protected_Source.vpx"
            prot_vpx.write_bytes(cl_vpx_bytes)

            prot_items, prot_warn = classify_staged_paths(
                [prot_rom, prot_vpx],
                staging_root=cleanup_root / "stage_prot",
            )
            assert not prot_warn, prot_warn
            prot_plan = plan_table_install(
                cleanup_dest,
                prot_items,
                folder_name="Protected Target (Test 2026)",
                central_rom_dirs=[cleanup_roms],
                update_popper=False,
                imported_files_action="delete",
            )
            assert prot_plan["import_cleanup_actions"] == [], prot_plan["import_cleanup_actions"]
            assert any("Skipped imported file cleanup for protected path: cl_rom.zip" in w for w in prot_plan["warnings"]), prot_plan["warnings"]
            assert any("Skipped imported file cleanup for protected path: Protected_Source.vpx" in w for w in prot_plan["warnings"]), prot_plan["warnings"]
            prot_res = execute_table_install(prot_plan, run_scoreview_setup=False)
            assert prot_res["ok"] is True and prot_res["cleaned_imports"] == []
            assert prot_rom.is_file(), "ROM inside central_rom_dirs must never be deleted"
            assert prot_vpx.is_file(), "File inside dest_tables must never be deleted"

            # 37. Manage 10.9 FullDMD background detection: POPMedia\Menu works, POPMedia\DMD
            #     (and stale medias/(ScoreView) copied from POPMedia\DMD) are NEVER treated as FullDMD.
            dmd_bg_root = cleanup_root.parent / "dmd_never_fulldmd"
            dmd_bg_dest = dmd_bg_root / "VP109" / "Tables"
            dmd_bg_pop = dmd_bg_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
            (dmd_bg_pop / "Menu").mkdir(parents=True)
            (dmd_bg_pop / "DMD").mkdir(parents=True)
            t_hs = dmd_bg_dest / "HighScoreOnly"
            (t_hs / "medias").mkdir(parents=True)
            (t_hs / "HighScoreOnly.vpx").write_bytes(cl_vpx_bytes)
            hs_vid = b"highscore_attract_mp4_bytes_12345"
            (dmd_bg_pop / "DMD" / "HighScoreOnly.mp4").write_bytes(hs_vid)
            # Simulate a stale (ScoreView) file copied from POPMedia\DMD by an older version
            (t_hs / "medias" / "(ScoreView) HighScoreOnly.mp4").write_bytes(hs_vid)

            t_menu = dmd_bg_dest / "RealMenuTable"
            t_menu.mkdir(parents=True)
            (t_menu / "RealMenuTable.vpx").write_bytes(cl_vpx_bytes)
            (dmd_bg_pop / "Menu" / "RealMenuTable.mp4").write_bytes(b"real_menu_fulldmd_video")

            m109_bg_ctx = build_manage109_context(dmd_bg_dest, popper_media=dmd_bg_pop)
            assert m109_bg_ctx.media_index, "Manage 10.9 context should index POPMedia folders"
            m109_bg_tbls = {t.stem: t for t in scan_109_tables(dmd_bg_dest, m109_bg_ctx)}
            assert m109_bg_tbls["HighScoreOnly"].bg_media is None, m109_bg_tbls["HighScoreOnly"]
            assert m109_bg_tbls["RealMenuTable"].bg_media is not None, m109_bg_tbls["RealMenuTable"]
            assert m109_bg_tbls["RealMenuTable"].bg_media.parent.name == "Menu"
            assert m109_bg_tbls["RealMenuTable"].bg_media_source == "popmedia"

            # 38. VPMU custom ScoreView .nix alongside 3-screen .directb2s (e.g. Godzilla Pro Stern 2021):
            #     must NOT be flagged as "3-screen B2S ScoreView missing Priority.B2S = 40"
            gz_dir = dmd_bg_dest / "Godzilla Pro (Stern 2021)"
            gz_dir.mkdir(parents=True)
            (gz_dir / "Godzilla Pro (Stern 2021) VR v1.2.vpx").write_bytes(
                build_compound_file({"GameStg": {"GameData": b'Const cGameName = "gz_pro"\n'}})
            )
            (gz_dir / "Godzilla Pro (Stern 2021) VR v1.2.directb2s").write_text(
                space_b2s.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (gz_dir / "Godzilla Pro (Stern 2021) VR v1.2.nix").write_text(
                "- ScoreView\n"
                "    Width: 1360\n"
                "    Height: 768\n"
                "    Fit: Contain\n"
                "    Visuals:\n"
                "        - Screen:\n"
                "            Rect: [0,0,1360,768]\n"
                "            Style: LCD\n"
                "            Size: [1360, 768]\n"
                "            Src: ctrl://VPMU/display?id=0\n",
                encoding="utf-8",
            )
            gz_st = scan_109_tables(dmd_bg_dest, m109_bg_ctx, only=["Godzilla Pro (Stern 2021)"])[0]
            assert gz_st.scoreview_mode == "nix", gz_st
            assert gz_st.needs_attention is False, (gz_st.attention_reason, gz_st.fix_details)
            assert any("VPMU" in n for n in gz_st.notes), gz_st.notes

            # 39. Automatic VPMU detection & universal multi-resolution .nix generation:
            # 39a. Script parser detection (VPMU.Controller, spike2.vbs, cgc.vbs, merge_included_scripts, table_has_dmd)
            vpmu_s1 = parse_script('Set Controller = CreateObject("VPMU.Controller")\n')
            assert vpmu_s1.uses_vpmu is True, vpmu_s1
            assert table_has_dmd(vpmu_s1, 'Set Controller = CreateObject("VPMU.Controller")') is True
            assert table_has_dmd(vpmu_s1, 'Set Controller = CreateObject("VPMU.Controller")', dmd_disabled=True) is False
            vpmu_s2 = parse_script('ExecuteGlobal GetTextFile("spike2.vbs")\n')
            assert vpmu_s2.uses_vpmu is True, vpmu_s2
            vpmu_s3 = parse_script('LoadVPM "01560000", "cgc.vbs", 3.26\n')
            assert vpmu_s3.uses_vpmu is True, vpmu_s3
            vpmu_inc_dir = dmd_bg_root / "vpmu_inc_scripts"
            vpmu_inc_dir.mkdir(parents=True, exist_ok=True)
            (vpmu_inc_dir / "helper.vbs").write_text('Set Controller = CreateObject("VPMU.Controller")\n', encoding="utf-8")
            base_inc_info = parse_script('ExecuteGlobal GetTextFile("helper.vbs")\n')
            assert base_inc_info.uses_vpmu is False
            merge_included_scripts('ExecuteGlobal GetTextFile("helper.vbs")\n', base_inc_info, {"helper.vbs": vpmu_inc_dir / "helper.vbs"})
            assert base_inc_info.uses_vpmu is True

            # 39b. VPS metadata detection
            assert is_vps_vpmu_entry({"comment": "Stern SPIKE 2 VPMU release"}) is True
            assert is_vps_vpmu_entry({"features": ["Hybrid", "VPMU"]}) is True
            assert is_vps_vpmu_entry({"matched_file": {"comment": "Runs with vpmu plugin"}}) is True
            assert is_vps_vpmu_entry({"matched_release": {"features": ["VPMU"]}}) is True
            assert is_vps_vpmu_entry({"comment": "Standard PinMAME release"}) is False
            assert is_vps_vpmu_entry(None) is False

            # 39c. Universal multi-resolution VPMU .nix rendering & recognition
            vpmu_nix_txt = render_vpmu_nix_layout(table_stem="FooVPMU")
            for res_tok in ("1360x768", "1280x720", "1366x768", "1280x390", "1920x445"):
                assert res_tok in vpmu_nix_txt, res_tok
            assert "Src: ctrl://VPMU/display?id=0" in vpmu_nix_txt
            assert "\tWidth: 1360\n" in vpmu_nix_txt
            assert "\t\t- Screen:\n" in vpmu_nix_txt
            assert "\t\t\tSrc: ctrl://VPMU/display?id=0\n" in vpmu_nix_txt
            vpmu_probe_nix = dmd_bg_root / "probe_vpmu.nix"
            vpmu_probe_nix.write_text(vpmu_nix_txt, encoding="utf-8")
            assert is_custom_scoreview_nix(vpmu_probe_nix) == (True, "VPMU")

            # 39d. Manage 10.9: VPMU table missing .nix (even with 3-screen .directb2s)
            vpmu_m109_dir = dmd_bg_dest / "James Bond 007 (Stern 2022)"
            vpmu_m109_dir.mkdir(parents=True)
            vpmu_vpx_bytes = build_compound_file(
                {"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("spike2.vbs")\nSet Controller = CreateObject("VPMU.Controller")\n'}}
            )
            (vpmu_m109_dir / "James Bond 007 (Stern 2022).vpx").write_bytes(vpmu_vpx_bytes)
            (vpmu_m109_dir / "James Bond 007 (Stern 2022).directb2s").write_text(
                space_b2s.read_text(encoding="utf-8"), encoding="utf-8"
            )
            jb_st = scan_109_tables(dmd_bg_dest, m109_bg_ctx, only=["James Bond 007 (Stern 2022)"])[0]
            assert jb_st.uses_vpmu is True, jb_st
            assert jb_st.needs_attention is True, jb_st
            assert jb_st.attention_reason == "VPMU table missing ScoreView .nix layout", jb_st.attention_reason
            assert "Priority.B2S = 40" not in jb_st.attention_reason
            assert not any("Priority.B2S = 40" in d for d in jb_st.fix_details), jb_st.fix_details

            jb_plans = plan_109_display_actions([jb_st], m109_bg_ctx, stems=[jb_st.stem])
            assert jb_plans and any(tr.kind == "nix" and tr.action == "CREATE" for tr in jb_plans[0].transfers), jb_plans
            execute_109_plans(jb_plans, dry_run=False)
            jb_nix = vpmu_m109_dir / "James Bond 007 (Stern 2022).nix"
            assert jb_nix.is_file()
            assert is_custom_scoreview_nix(jb_nix) == (True, "VPMU")

            jb_st_after = scan_109_tables(dmd_bg_dest, m109_bg_ctx, only=["James Bond 007 (Stern 2022)"])[0]
            assert jb_st_after.needs_attention is False, (jb_st_after.attention_reason, jb_st_after.fix_details)
            assert jb_st_after.uses_vpmu is True
            assert jb_st_after.scoreview_mode == "nix", jb_st_after.scoreview_mode

            # Existing hand-crafted VPMU .nix must never be overwritten by plan_109_display_actions
            gz_nix_path = gz_dir / "Godzilla Pro (Stern 2021) VR v1.2.nix"
            gz_orig_bytes = gz_nix_path.read_bytes()
            gz_plans = plan_109_display_actions([gz_st], m109_bg_ctx, stems=[gz_st.stem])
            if gz_plans:
                execute_109_plans(gz_plans, dry_run=False)
            assert gz_nix_path.read_bytes() == gz_orig_bytes, "Hand-crafted VPMU .nix must not be overwritten"

            # 39e. Migrate planner: VPMU table auto-generates universal .nix without B2S overlay
            vpmu_108_root = dmd_bg_root / "vpmu_108"
            vpmu_108_tables = vpmu_108_root / "Tables"
            vpmu_108_dest = dmd_bg_root / "vpmu_109" / "Tables"
            vpmu_108_tables.mkdir(parents=True)
            (vpmu_108_tables / "JawsVPMU.vpx").write_bytes(vpmu_vpx_bytes)
            (vpmu_108_tables / "JawsVPMU.directb2s").write_text(
                space_b2s.read_text(encoding="utf-8"), encoding="utf-8"
            )
            vpmu_mig_args = build_parser().parse_args(
                [
                    "--no-config",
                    "--source-vpx", str(vpmu_108_root),
                    "--source-tables", str(vpmu_108_tables),
                    "--dest-tables", str(vpmu_108_dest),
                    "--fulldmd-mode", "pup-video",
                ]
            )
            vpmu_cab = Cabinet.open(vpmu_mig_args)
            jaws_plan = analyze_table(vpmu_108_tables / "JawsVPMU.vpx", vpmu_cab, {})
            assert any(tr.kind == "nix" and tr.action == "CREATE" for tr in jaws_plan.transfers), jaws_plan.transfers
            assert not any(tr.kind == "directb2s_overlay" for tr in jaws_plan.transfers), jaws_plan.transfers

            # 39f. Installer: plan_table_install + execute_table_install auto-creates <vpx_stem>.nix (WRITE_VPMU_NIX)
            inst_vpmu_stage = dmd_bg_root / "vpmu_inst_stage"
            inst_vpmu_stage.mkdir(parents=True)
            inst_vpmu_vpx = inst_vpmu_stage / "Pulp Fiction (CGC 2023).vpx"
            inst_vpmu_vpx.write_bytes(
                build_compound_file({"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("cgc.vbs")\n'}})
            )
            inst_vpmu_dest = dmd_bg_root / "vpmu_inst_dest" / "Tables"
            inst_vpmu_dest.mkdir(parents=True)
            staged_no_nix = [
                StagedItem(id="vpx_1", source_path=inst_vpmu_vpx, display_name=inst_vpmu_vpx.name, kind="vpx")
            ]
            inst_plan1 = plan_table_install(inst_vpmu_dest, staged_no_nix, folder_name="Pulp Fiction (CGC 2023)")
            write_vpmu_acts = [a for a in inst_plan1["actions"] if a.get("action") == "WRITE_VPMU_NIX"]
            assert len(write_vpmu_acts) == 1, inst_plan1["actions"]
            inst_res1 = execute_table_install(inst_plan1, run_scoreview_setup=False)
            created_vpmu_nix = inst_vpmu_dest / "Pulp Fiction (CGC 2023)" / "Pulp Fiction (CGC 2023).nix"
            assert created_vpmu_nix.is_file(), inst_res1
            assert str(created_vpmu_nix) in inst_res1["copied_files"], inst_res1["copied_files"]
            assert is_custom_scoreview_nix(created_vpmu_nix) == (True, "VPMU")

            # Skips WRITE_VPMU_NIX when a .nix is already staged
            staged_nix_file = inst_vpmu_stage / "custom.nix"
            staged_nix_file.write_text("- ScoreView\n\tWidth: 1280\n\tHeight: 720\n", encoding="utf-8")
            staged_with_nix = [
                StagedItem(id="vpx_1", source_path=inst_vpmu_vpx, display_name=inst_vpmu_vpx.name, kind="vpx"),
                StagedItem(id="nix_1", source_path=staged_nix_file, display_name=staged_nix_file.name, kind="nix"),
            ]
            inst_plan2 = plan_table_install(
                inst_vpmu_dest,
                staged_with_nix,
                folder_name="Pulp Fiction Custom (CGC 2023)",
            )
            assert not any(a.get("action") == "WRITE_VPMU_NIX" for a in inst_plan2["actions"]), inst_plan2["actions"]

            # 40. .nix-referenced assets (e.g. Pulp Fiction SE ./backglass/backglass.webp & ./backglass/dmd.webp):
            #     auto-classified as nix_asset to preserve relative paths, with fallback .nix Image: rewriting
            #     if the user explicitly switches an asset to kind="media", plus VPMU custom non-LCD .nix safety.
            pf_root = cleanup_root.parent / "pulp_fiction_nix_assets"
            pf_dest = pf_root / "VP109" / "Tables"
            pf_pop = pf_root / "POPMedia" / "Visual Pinball X"
            pf_zip = pf_root / "Pulp_Fiction_SE.zip"
            pf_dest.mkdir(parents=True)
            pf_pop.mkdir(parents=True)
            pf_vpx_bytes = build_compound_file(
                {"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("controller.vbs")\nSet Controller = CreateObject("VPMU.Controller")\nController.GameName = "pf_100"\n'}}
            )
            pf_nix_txt = (
                "# Backglass de Pulp Fiction\n"
                "- Backglass\n"
                "\tWidth: 1920\n"
                "\tHeight: 1080\n"
                "\tVisuals:\n"
                "\t\t- Picture:\n"
                "\t\t\tRect: [0,0,1920,1080]\n"
                "\t\t\tImage: ./backglass/backglass.webp\n"
                "\n"
                "- ScoreView\n"
                "\tWidth: 1360\n"
                "\tHeight: 768\n"
                "\tVisuals:\n"
                "\t\t- Picture:\n"
                "\t\t\tRect: [0,0,1360,768]\n"
                "\t\t\tImage: ./backglass/dmd.webp\n"
            )
            with zipfile.ZipFile(pf_zip, "w") as zf:
                zf.writestr("Pulp_Fiction_SE_(Chicago_Gaming_2023).vpx", pf_vpx_bytes)
                zf.writestr("Pulp_Fiction_SE_(Chicago_Gaming_2023).nix", pf_nix_txt)
                zf.writestr("backglass/backglass.webp", b"RIFF_BG_WEBP")
                zf.writestr("backglass/dmd.webp", b"RIFF_DMD_WEBP")
            pf_items, pf_warns = classify_staged_paths([pf_zip], staging_root=pf_root / "stage1")
            assert not pf_warns, pf_warns
            pf_by_name = {it.display_name: it for it in pf_items}
            assert pf_by_name["backglass.webp"].kind == "nix_asset", pf_by_name["backglass.webp"]
            assert pf_by_name["backglass.webp"].rel_dest == "backglass/backglass.webp"
            assert pf_by_name["dmd.webp"].kind == "nix_asset", pf_by_name["dmd.webp"]
            assert pf_by_name["dmd.webp"].rel_dest == "backglass/dmd.webp"
            pf_plan = plan_table_install(
                pf_dest,
                pf_items,
                folder_name="Pulp Fiction SE (Chicago Gaming 2023)",
                popper_media=pf_pop,
                update_popper=False,
            )
            assert not any(a.get("action") == "WRITE_VPMU_NIX" for a in pf_plan["actions"]), pf_plan["actions"]
            assert not any(a.get("kind") == "popper_media" for a in pf_plan["actions"]), pf_plan["actions"]
            pf_exec = execute_table_install(pf_plan, run_scoreview_setup=False)
            assert pf_exec["ok"] is True, pf_exec
            pf_tdir = pf_dest / "Pulp Fiction SE (Chicago Gaming 2023)"
            assert (pf_tdir / "backglass" / "backglass.webp").read_bytes() == b"RIFF_BG_WEBP"
            assert (pf_tdir / "backglass" / "dmd.webp").read_bytes() == b"RIFF_DMD_WEBP"
            assert "Image: ./backglass/backglass.webp" in (pf_tdir / "Pulp Fiction SE (Chicago Gaming 2023).nix").read_text(encoding="utf-8")
            assert "Image: ./backglass/dmd.webp" in (pf_tdir / "Pulp Fiction SE (Chicago Gaming 2023).nix").read_text(encoding="utf-8")

            # Manage 10.9 must NOT flag Pulp Fiction's custom non-LCD .nix as missing VPMU .nix
            pf_ctx = build_manage109_context(pf_dest)
            pf_st = scan_109_tables(pf_dest, pf_ctx, only=["Pulp Fiction SE (Chicago Gaming 2023)"])[0]
            assert pf_st.uses_vpmu is True and pf_st.scoreview_mode == "nix", pf_st
            assert pf_st.needs_attention is False, (pf_st.attention_reason, pf_st.fix_details)

            # Fallback rewrite: if user switches dmd.webp to kind="media" (scoreview), rewrite its Image: line in .nix
            pf_items2, _ = classify_staged_paths([pf_zip], staging_root=pf_root / "stage2")
            for it in pf_items2:
                if it.display_name == "dmd.webp":
                    it.kind = "media"
                    it.slot = "scoreview"
            pf_plan2 = plan_table_install(
                pf_dest,
                pf_items2,
                folder_name="Pulp Fiction Rewrite (Chicago Gaming 2023)",
                update_popper=False,
            )
            pf_exec2 = execute_table_install(pf_plan2, run_scoreview_setup=False)
            assert pf_exec2["ok"] is True, pf_exec2
            pf_tdir2 = pf_dest / "Pulp Fiction Rewrite (Chicago Gaming 2023)"
            nix2_txt = (pf_tdir2 / "Pulp Fiction Rewrite (Chicago Gaming 2023).nix").read_text(encoding="utf-8")
            assert "Image: ./backglass/backglass.webp" in nix2_txt, nix2_txt
            assert "Image: ./medias/(ScoreView) Pulp Fiction Rewrite (Chicago Gaming 2023).webp" in nix2_txt, nix2_txt
            assert (pf_tdir2 / "medias" / "(ScoreView) Pulp Fiction Rewrite (Chicago Gaming 2023).webp").is_file()

            # 41. Multi-variant archive selection, archive_subpath, and duplicate target guard
            mv_var_root = pf_root.parent / "multi_variant_backglass"
            mv_var_dest = mv_var_root / "VP109" / "Tables"
            mv_var_dest.mkdir(parents=True)

            gtf_vpmu_vpx = build_compound_file(
                {"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("cgc.vbs")\nSet Controller = CreateObject("VPMU.Controller")\n'}}
            )
            gtf_std_vpx = build_compound_file(
                {"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("controller.vbs")\nController.GameName = "gtf_100"\n'}}
            )

            # 41a. VPMU table: auto-selects 2-screen (not 2-screen wide, not 3-screen)
            gtf_vpmu_zip = mv_var_root / "Galactic_Tank_Force_VPMU.zip"
            with zipfile.ZipFile(gtf_vpmu_zip, "w") as zf:
                zf.writestr("Galactic Tank Force.vpx", gtf_vpmu_vpx)
                zf.writestr("Gal Tank force (2-screen wide).directb2s", b"BG_2S_WIDE")
                zf.writestr("Gal Tank force (2-screen).directb2s", b"BG_2S")
                zf.writestr("Gal Tank force (3-screen).directb2s", b"BG_3S")
            gtf_vpmu_items, gtf_vpmu_warns = classify_staged_paths(
                [gtf_vpmu_zip], staging_root=mv_var_root / "stage_vpmu"
            )
            assert not gtf_vpmu_warns, gtf_vpmu_warns
            gtf_vpmu_bgs = {it.display_name: it for it in gtf_vpmu_items if it.kind == "directb2s"}
            assert len(gtf_vpmu_bgs) == 3, gtf_vpmu_bgs
            assert gtf_vpmu_bgs["Gal Tank force (2-screen).directb2s"].enabled is True
            assert gtf_vpmu_bgs["Gal Tank force (2-screen wide).directb2s"].enabled is False
            assert gtf_vpmu_bgs["Gal Tank force (3-screen).directb2s"].enabled is False
            assert "Alternate backglass variant" in gtf_vpmu_bgs["Gal Tank force (3-screen).directb2s"].note

            gtf_vpmu_plan = plan_table_install(
                mv_var_dest,
                gtf_vpmu_items,
                folder_name="Galactic Tank Force VPMU",
                update_popper=False,
            )
            assert gtf_vpmu_plan["blocked_by_duplicate_targets"] is False, gtf_vpmu_plan
            assert gtf_vpmu_plan["duplicate_targets"] == [], gtf_vpmu_plan["duplicate_targets"]
            gtf_vpmu_exec = execute_table_install(gtf_vpmu_plan, run_scoreview_setup=False)
            assert gtf_vpmu_exec["ok"] is True, gtf_vpmu_exec
            assert (mv_var_dest / "Galactic Tank Force VPMU" / "Galactic Tank Force VPMU.directb2s").read_bytes() == b"BG_2S"

            # 41b. Standard non-VPMU table: auto-selects 3-screen
            gtf_std_zip = mv_var_root / "Galactic_Tank_Force_Std.zip"
            with zipfile.ZipFile(gtf_std_zip, "w") as zf:
                zf.writestr("Galactic Tank Force.vpx", gtf_std_vpx)
                zf.writestr("Gal Tank force (2-screen wide).directb2s", b"BG_2S_WIDE")
                zf.writestr("Gal Tank force (2-screen).directb2s", b"BG_2S")
                zf.writestr("Gal Tank force (3-screen).directb2s", b"BG_3S")
            gtf_std_items, _ = classify_staged_paths(
                [gtf_std_zip], staging_root=mv_var_root / "stage_std"
            )
            gtf_std_bgs = {it.display_name: it for it in gtf_std_items if it.kind == "directb2s"}
            assert gtf_std_bgs["Gal Tank force (3-screen).directb2s"].enabled is True
            assert gtf_std_bgs["Gal Tank force (2-screen).directb2s"].enabled is False
            assert gtf_std_bgs["Gal Tank force (2-screen wide).directb2s"].enabled is False

            gtf_std_plan = plan_table_install(
                mv_var_dest,
                gtf_std_items,
                folder_name="Galactic Tank Force Std",
                update_popper=False,
            )
            assert gtf_std_plan["blocked_by_duplicate_targets"] is False
            gtf_std_exec = execute_table_install(gtf_std_plan, run_scoreview_setup=False)
            assert gtf_std_exec["ok"] is True
            assert (mv_var_dest / "Galactic Tank Force Std" / "Galactic Tank Force Std.directb2s").read_bytes() == b"BG_3S"

            # 41c. Manually enabling 2 backglasses (including kind="b2s") triggers duplicate target block
            gtf_std_bgs["Gal Tank force (2-screen).directb2s"].enabled = True
            gtf_std_bgs["Gal Tank force (2-screen).directb2s"].kind = "b2s"
            gtf_dup_plan = plan_table_install(
                mv_var_dest,
                gtf_std_items,
                folder_name="Galactic Tank Force Dup",
                update_popper=False,
            )
            assert gtf_dup_plan["blocked_by_duplicate_targets"] is True, gtf_dup_plan
            assert len(gtf_dup_plan["duplicate_targets"]) == 1, gtf_dup_plan["duplicate_targets"]
            dup0 = gtf_dup_plan["duplicate_targets"][0]
            assert dup0["dest"] == "Galactic Tank Force Dup.directb2s", dup0
            assert "Gal Tank force (2-screen).directb2s" in dup0["sources"], dup0
            assert "Gal Tank force (3-screen).directb2s" in dup0["sources"], dup0
            assert any("Multiple files are checked for Galactic Tank Force Dup.directb2s" in w for w in gtf_dup_plan["warnings"]), gtf_dup_plan["warnings"]
            try:
                execute_table_install(gtf_dup_plan, run_scoreview_setup=False)
                raise AssertionError("execute_table_install should reject blocked_by_duplicate_targets")
            except ValueError:
                pass

            # 41d. Subfolder variants populate archive_subpath and non-VR VPX is preferred
            sub_zip = mv_var_root / "Subfolder_Variants.zip"
            with zipfile.ZipFile(sub_zip, "w") as zf:
                zf.writestr("vr only/Galactic Tank Force VR.vpx", gtf_std_vpx)
                zf.writestr("standard/Galactic Tank Force.vpx", gtf_std_vpx)
                zf.writestr("2-screen/gtf.directb2s", b"SUB_2S")
                zf.writestr("3-screen/gtf.directb2s", b"SUB_3S")
            sub_items, _ = classify_staged_paths(
                [sub_zip], staging_root=mv_var_root / "stage_sub"
            )
            sub_by_key = {(it.archive_subpath, it.display_name): it for it in sub_items}
            assert sub_by_key[("2-screen", "gtf.directb2s")].enabled is False
            assert sub_by_key[("3-screen", "gtf.directb2s")].enabled is True
            assert sub_by_key[("standard", "Galactic Tank Force.vpx")].enabled is True
            assert sub_by_key[("vr only", "Galactic Tank Force VR.vpx")].enabled is False
            # Enabling both VPX items triggers duplicate target block
            sub_by_key[("vr only", "Galactic Tank Force VR.vpx")].enabled = True
            sub_dup_plan = plan_table_install(
                mv_var_dest,
                sub_items,
                folder_name="Galactic Tank Force Sub",
                update_popper=False,
            )
            assert sub_dup_plan["blocked_by_duplicate_targets"] is True, sub_dup_plan

            # 41e. Script-selected multi-backglass tables (e.g. Galactic Tank Force) keep all
            # backglasses enabled with their original filenames and zero collision block.
            gtf_dyn_vpx = build_compound_file(
                {
                    "GameStg": {
                        "GameData": (
                            b'Option Explicit\r\n'
                            b'ExecuteGlobal GetTextFile("core.vbs")\r\n'
                            b'Const cGameName = "gtf_dyn"\r\n'
                            b'Sub SelectBackglass(mode)\r\n'
                            b'  If mode = 0 Then B2SName = "Gal Tank force (2-screen wide)"\r\n'
                            b'  If mode = 1 Then B2SName = "Gal Tank force (2-screen)"\r\n'
                            b'  If mode = 2 Then B2SName = "Gal Tank force (3-screen)"\r\n'
                            b'End Sub\r\n'
                        )
                    }
                }
            )
            gtf_dyn_zip = mv_var_root / "Galactic_Tank_Force_Dynamic.zip"
            with zipfile.ZipFile(gtf_dyn_zip, "w") as zf:
                zf.writestr("Galactic Tank Force.vpx", gtf_dyn_vpx)
                zf.writestr("Gal Tank force (2-screen wide).directb2s", b"DYN_2S_WIDE")
                zf.writestr("Gal Tank force (2-screen).directb2s", b"DYN_2S")
                zf.writestr("Gal Tank force (3-screen).directb2s", b"DYN_3S")
            gtf_dyn_items, _ = classify_staged_paths(
                [gtf_dyn_zip], staging_root=mv_var_root / "stage_dyn"
            )
            gtf_dyn_bgs = {it.display_name: it for it in gtf_dyn_items if it.kind == "directb2s"}
            assert len(gtf_dyn_bgs) == 3, gtf_dyn_bgs
            for bg_name, bg_it in gtf_dyn_bgs.items():
                assert bg_it.enabled is True, (bg_name, bg_it)
                assert bg_it.keep_original_name is True, (bg_name, bg_it)

            gtf_dyn_plan = plan_table_install(
                mv_var_dest,
                gtf_dyn_items,
                folder_name="Galactic Tank Force (American Pinball 2023)",
                update_popper=False,
            )
            assert gtf_dyn_plan["blocked_by_duplicate_targets"] is False, gtf_dyn_plan
            gtf_dyn_exec = execute_table_install(gtf_dyn_plan, run_scoreview_setup=False)
            assert gtf_dyn_exec["ok"] is True, gtf_dyn_exec
            gtf_dyn_dir = mv_var_dest / "Galactic Tank Force (American Pinball 2023)"
            assert (gtf_dyn_dir / "Gal Tank force (2-screen wide).directb2s").read_bytes() == b"DYN_2S_WIDE"
            assert (gtf_dyn_dir / "Gal Tank force (2-screen).directb2s").read_bytes() == b"DYN_2S"
            assert (gtf_dyn_dir / "Gal Tank force (3-screen).directb2s").read_bytes() == b"DYN_3S"
            assert not (gtf_dyn_dir / "Galactic Tank Force (American Pinball 2023).directb2s").exists()

            # Manual "Keep all (original names)" toggle on a standard multi-B2S archive clears collision block
            for it in gtf_std_items:
                if it.kind in ("directb2s", "b2s"):
                    it.kind = "directb2s"
                    it.enabled = True
                    it.keep_original_name = True
            gtf_keepall_plan = plan_table_install(
                mv_var_dest,
                gtf_std_items,
                folder_name="Galactic Tank Force KeepAll",
                update_popper=False,
            )
            assert gtf_keepall_plan["blocked_by_duplicate_targets"] is False, gtf_keepall_plan
            gtf_keepall_exec = execute_table_install(gtf_keepall_plan, run_scoreview_setup=False)
            assert gtf_keepall_exec["ok"] is True
            ka_dir = mv_var_dest / "Galactic Tank Force KeepAll"
            assert (ka_dir / "Gal Tank force (2-screen wide).directb2s").read_bytes() == b"BG_2S_WIDE"
            assert (ka_dir / "Gal Tank force (2-screen).directb2s").read_bytes() == b"BG_2S"
            assert (ka_dir / "Gal Tank force (3-screen).directb2s").read_bytes() == b"BG_3S"

    # 42. delete109 (Trash, Shared 10.8 POPMedia Protection, Restore, Purge, Permanent) & info_editor
    with tempfile.TemporaryDirectory() as d42_tmp:
        d42_root = Path(d42_tmp)
        d42_108_tables = d42_root / "VP108" / "Tables"
        d42_dest = d42_root / "VP109" / "Tables"
        d42_media = d42_root / "PinUPSystem" / "POPMedia" / "Visual Pinball X"
        d42_db = d42_root / "PinUPSystem" / "PUPDatabase.db"
        d42_108_tables.mkdir(parents=True)
        d42_dest.mkdir(parents=True)
        (d42_media / "PlayField").mkdir(parents=True)
        (d42_media / "Wheel").mkdir(parents=True)

        # 42a. Delete 10.9 to Trash + Shared 10.8 POPMedia Protection + Restore + Purge
        shared_dir = d42_dest / "Shared Table"
        (shared_dir / "medias").mkdir(parents=True)
        (shared_dir / "Shared Table.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "shared_rom"\n'}})
        )
        (shared_dir / "medias" / "(Wheel) Shared Table.png").write_bytes(b"SHARED_WHEEL_LOCAL")

        solo_dir = d42_dest / "Solo Table"
        (solo_dir / "medias").mkdir(parents=True)
        (solo_dir / "Solo Table.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "solo_rom"\n'}})
        )
        (solo_dir / "medias" / "(Wheel) Solo Table.png").write_bytes(b"SOLO_WHEEL_LOCAL")

        save_migration_state(
            d42_dest,
            {
                "shared table": {
                    "stem": "Shared Table",
                    "status": "verified",
                    "note": "Tested",
                    "updated_at": "2026-01-01T00:00:00Z",
                },
                "solo table": {
                    "stem": "Solo Table",
                    "status": "migrated",
                    "note": "",
                    "updated_at": "2026-01-01T00:00:00Z",
                },
            },
        )

        d42_conn = sqlite3.connect(str(d42_db))
        try:
            d42_conn.executescript(
                """
                CREATE TABLE Emulators (
                    EMUID INTEGER PRIMARY KEY,
                    EmuName TEXT,
                    DirGames TEXT,
                    DirMedia TEXT
                );
                CREATE TABLE Games (
                    GameID INTEGER PRIMARY KEY,
                    EMUID INTEGER,
                    GameName TEXT,
                    GameFileName TEXT,
                    GameDisplay TEXT,
                    Manufact TEXT,
                    GameYear INTEGER,
                    GameType TEXT,
                    GameTheme TEXT,
                    Author TEXT,
                    DesignedBy TEXT,
                    NumPlayers INTEGER,
                    GAMEVER TEXT,
                    ROM TEXT,
                    IPDBNum TEXT,
                    WEBGameID TEXT,
                    TAGS TEXT,
                    Notes TEXT,
                    VISIBLE INTEGER
                );
                CREATE TABLE GamesStats (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT,
                    GameID INTEGER,
                    LastPlayed TEXT,
                    NumberPlays INTEGER,
                    TimePlayedSecs INTEGER
                );
                CREATE TABLE PlayListDetails (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT,
                    PlayListID INTEGER,
                    GameID INTEGER,
                    Visible INTEGER,
                    DisplayOrder INTEGER
                );
                CREATE TABLE GamesExtra (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT,
                    GameID INTEGER,
                    GameNotes TEXT
                );
                """
            )
            d42_conn.execute(
                "INSERT INTO Emulators (EMUID, EmuName, DirGames, DirMedia) VALUES (1, 'Visual Pinball X', ?, ?)",
                (str(d42_108_tables), str(d42_media)),
            )
            d42_conn.execute(
                "INSERT INTO Emulators (EMUID, EmuName, DirGames, DirMedia) VALUES (2, 'Visual Pinball X 10.9', ?, ?)",
                (str(d42_dest), str(d42_media)),
            )
            # Shared Table in BOTH 10.8 (GameID=10) and 10.9 (GameID=20)
            d42_conn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, ROM, VISIBLE) "
                "VALUES (10, 1, 'Shared Table', 'Shared Table.vpx', 'Shared Table', 'shared_rom', 1)"
            )
            d42_conn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, ROM, VISIBLE) "
                "VALUES (20, 2, 'Shared Table', 'Shared Table\\Shared Table.vpx', 'Shared Table', 'shared_rom', 1)"
            )
            # Solo Table ONLY in 10.9 (GameID=21)
            d42_conn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, ROM, VISIBLE) "
                "VALUES (21, 2, 'Solo Table', 'Solo Table\\Solo Table.vpx', 'Solo Table', 'solo_rom', 1)"
            )
            for gid in (10, 20, 21):
                d42_conn.execute(
                    "INSERT INTO GamesStats (GameID, LastPlayed, NumberPlays, TimePlayedSecs) VALUES (?, '2026-01-05', 3, 120)",
                    (gid,),
                )
                d42_conn.execute(
                    "INSERT INTO PlayListDetails (PlayListID, GameID, Visible, DisplayOrder) VALUES (1, ?, 1, ?)",
                    (gid, gid),
                )
                d42_conn.execute(
                    "INSERT INTO GamesExtra (GameID, GameNotes) VALUES (?, ?)",
                    (gid, f"extra-{gid}"),
                )
            d42_conn.commit()
        finally:
            d42_conn.close()

        (d42_media / "PlayField" / "Shared Table.mp4").write_bytes(b"SHARED_PF")
        (d42_media / "Wheel" / "Shared Table.png").write_bytes(b"SHARED_WH")
        (d42_media / "PlayField" / "Solo Table.mp4").write_bytes(b"SOLO_PF")
        (d42_media / "PlayField" / "Solo Table01.mp4").write_bytes(b"SOLO_PF01")
        (d42_media / "Wheel" / "Solo Table.png").write_bytes(b"SOLO_WH")
        (d42_media / "PlayField" / "Solo Table 2.mp4").write_bytes(b"UNRELATED_SOLO2")

        del_plan = plan_delete_109_tables(
            d42_dest,
            ["Shared Table", "Solo Table", "../evil", DEFAULT_DELETE_109_TRASH_DIRNAME],
            popper_db=d42_db,
            popper_media=d42_media,
            mode="trash",
        )
        skipped_stems = {s["stem"] for s in del_plan["skipped"]}
        assert skipped_stems == {"../evil", DEFAULT_DELETE_109_TRASH_DIRNAME}, del_plan["skipped"]
        plan_by_stem = {it["stem"]: it for it in del_plan["items"]}
        assert set(plan_by_stem) == {"Shared Table", "Solo Table"}, plan_by_stem
        assert "Visual Pinball X" in plan_by_stem["Shared Table"]["popmedia_shared_with"], plan_by_stem["Shared Table"]
        assert plan_by_stem["Shared Table"]["popmedia_files"] == [], plan_by_stem["Shared Table"]
        solo_pm_names = {pm["name"] for pm in plan_by_stem["Solo Table"]["popmedia_files"]}
        assert solo_pm_names == {"Solo Table.mp4", "Solo Table01.mp4", "Solo Table.png"}, solo_pm_names
        assert "Solo Table 2.mp4" not in solo_pm_names

        del_exec = execute_delete_109_tables(del_plan)
        assert del_exec["ok"] is True, del_exec
        assert set(del_exec["deleted_tables"]) == {"Shared Table", "Solo Table"}, del_exec
        assert del_exec["popper_db_backup"] and Path(del_exec["popper_db_backup"]).is_file(), del_exec

        trash_root = default_delete109_trash_root(d42_dest)
        batch_id = del_exec["batch_id"]
        assert (trash_root / batch_id / "tables" / "Shared Table" / "Shared Table.vpx").is_file()
        assert (trash_root / batch_id / "tables" / "Solo Table" / "Solo Table.vpx").is_file()
        assert not shared_dir.exists() and not solo_dir.exists()

        assert not (d42_media / "PlayField" / "Solo Table.mp4").exists()
        assert not (d42_media / "PlayField" / "Solo Table01.mp4").exists()
        assert not (d42_media / "Wheel" / "Solo Table.png").exists()
        assert (trash_root / batch_id / "popmedia" / "PlayField" / "Solo Table.mp4").read_bytes() == b"SOLO_PF"
        assert (trash_root / batch_id / "popmedia" / "PlayField" / "Solo Table01.mp4").read_bytes() == b"SOLO_PF01"
        assert (trash_root / batch_id / "popmedia" / "Wheel" / "Solo Table.png").read_bytes() == b"SOLO_WH"
        assert (d42_media / "PlayField" / "Solo Table 2.mp4").read_bytes() == b"UNRELATED_SOLO2"
        assert (d42_media / "PlayField" / "Shared Table.mp4").read_bytes() == b"SHARED_PF"
        assert (d42_media / "Wheel" / "Shared Table.png").read_bytes() == b"SHARED_WH"

        d42_chk = sqlite3.connect(str(d42_db))
        try:
            gids = {r[0] for r in d42_chk.execute("SELECT GameID FROM Games").fetchall()}
            assert gids == {10}, gids
            for tbl in ("GamesStats", "PlayListDetails", "GamesExtra"):
                cgids = {r[0] for r in d42_chk.execute(f"SELECT GameID FROM {tbl}").fetchall()}
                assert cgids == {10}, (tbl, cgids)
        finally:
            d42_chk.close()
        assert load_migration_state(d42_dest) == {}

        batches = list_deleted_109_batches(trash_root)
        assert len(batches) == 1 and batches[0]["batch_id"] == batch_id, batches
        bt_by_stem = {t["stem"]: t for t in batches[0]["tables"]}
        assert bt_by_stem["Shared Table"]["can_restore"] is True
        assert bt_by_stem["Solo Table"]["can_restore"] is True

        rest_res = restore_deleted_109_table(trash_root, batch_id, "Solo Table")
        assert rest_res["ok"] is True and rest_res["popmedia_restored"] == 3, rest_res
        assert (solo_dir / "Solo Table.vpx").is_file()
        assert (solo_dir / "medias" / "(Wheel) Solo Table.png").read_bytes() == b"SOLO_WHEEL_LOCAL"
        assert (d42_media / "PlayField" / "Solo Table.mp4").read_bytes() == b"SOLO_PF"
        assert (d42_media / "PlayField" / "Solo Table01.mp4").read_bytes() == b"SOLO_PF01"
        assert (d42_media / "Wheel" / "Solo Table.png").read_bytes() == b"SOLO_WH"

        d42_chk2 = sqlite3.connect(str(d42_db))
        try:
            gids2 = {r[0] for r in d42_chk2.execute("SELECT GameID FROM Games").fetchall()}
            assert gids2 == {10, 21}, gids2
            for tbl in ("GamesStats", "PlayListDetails", "GamesExtra"):
                cgids2 = {r[0] for r in d42_chk2.execute(f"SELECT GameID FROM {tbl}").fetchall()}
                assert cgids2 == {10, 21}, (tbl, cgids2)
        finally:
            d42_chk2.close()

        mf_data = json.loads((trash_root / batch_id / "manifest.json").read_text(encoding="utf-8"))
        mf_by_stem = {t["stem"]: t for t in mf_data["tables"]}
        assert mf_by_stem["Solo Table"]["restored"] is True
        assert mf_by_stem["Shared Table"]["restored"] is False

        purge_res = purge_deleted_109_batch(trash_root, batch_id)
        assert purge_res["ok"] is True and purge_res["batch_id"] == batch_id, purge_res
        assert not (trash_root / batch_id).exists()

        # 42b. Permanent Delete mode
        perm_dir = d42_dest / "Perm Table"
        perm_dir.mkdir(parents=True)
        (perm_dir / "Perm Table.vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "perm_rom"\n'}})
        )
        (d42_media / "PlayField" / "Perm Table.mp4").write_bytes(b"PERM_PF")
        d42_pconn = sqlite3.connect(str(d42_db))
        try:
            d42_pconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, ROM, VISIBLE) "
                "VALUES (22, 2, 'Perm Table', 'Perm Table\\Perm Table.vpx', 'Perm Table', 'perm_rom', 1)"
            )
            d42_pconn.commit()
        finally:
            d42_pconn.close()

        perm_plan = plan_delete_109_tables(
            d42_dest,
            ["Perm Table"],
            popper_db=d42_db,
            popper_media=d42_media,
            mode="permanent",
        )
        try:
            execute_delete_109_tables(perm_plan, confirm_permanent=False)
            raise AssertionError("Expected ValueError when confirm_permanent=False")
        except ValueError:
            pass

        perm_exec = execute_delete_109_tables(perm_plan, confirm_permanent=True)
        assert perm_exec["ok"] is True and perm_exec["mode"] == "permanent" and perm_exec["batch_id"] == "", perm_exec
        assert not perm_dir.exists()
        assert not (d42_media / "PlayField" / "Perm Table.mp4").exists()
        assert list_deleted_109_batches(trash_root) == []
        d42_pchk = sqlite3.connect(str(d42_db))
        try:
            assert d42_pchk.execute("SELECT GameID FROM Games WHERE GameID = 22").fetchone() is None
        finally:
            d42_pchk.close()

        # 42c. Basic .info & Popper DB Editor (info_editor.py)
        edit_dir = d42_dest / "Edit Table (Test 2026)"
        edit_dir.mkdir(parents=True)
        (edit_dir / "Edit Table (Test 2026).vpx").write_bytes(
            build_compound_file({"GameStg": {"GameData": b'Const cGameName = "edit_rom"\n'}})
        )
        edit_info_path = edit_dir / "Edit Table (Test 2026).info"
        edit_info_path.write_text(
            json.dumps(
                {
                    "Info": {"Title": "The Edit Table"},
                    "VPX": {"Version": "10.9"},
                    "VPS": {"VpsId": "abc", "VpsFileId": "f1", "InstalledAt": 12345},
                    "User": {"StartCount": 7, "LastRun": "2026-01-01T00:00:00"},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        d42_econn = sqlite3.connect(str(d42_db))
        try:
            d42_econn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, ROM, VISIBLE) "
                "VALUES (30, 2, 'Edit Table (Test 2026)', 'Edit Table (Test 2026)\\Edit Table (Test 2026).vpx', 'The Edit Table', 'edit_rom', 1)"
            )
            d42_econn.commit()
        finally:
            d42_econn.close()

        ed_read = read_editable_table_info(d42_dest, "Edit Table (Test 2026)", popper_db=d42_db)
        assert ed_read["in_popper_109"] is True, ed_read
        assert ed_read["fields"]["title"] == "The Edit Table", ed_read["fields"]
        assert ed_read["fields"]["rom"] == "edit_rom", ed_read["fields"]
        assert ed_read["title_suggestions"]["library"] == "Edit Table, The", ed_read["title_suggestions"]
        assert ed_read["title_suggestions"]["strict"] == "The Edit Table", ed_read["title_suggestions"]

        ed_save = save_editable_table_info(
            d42_dest,
            "Edit Table (Test 2026)",
            {
                "title": "Edit Table, The",
                "manufacturer": "Williams",
                "year": 1999,
                "version": "v2.5",
                "authors": "Alice, Bob",
                "tags": "Classic, Fav",
                "players": 4,
                "rom": "edit_10",
                "ipdb_id": "9999",
                "vps_id": "vps_new_1",
                "description": "Updated desc",
            },
            popper_db=d42_db,
            update_popper=True,
        )
        assert ed_save["ok"] is True and ed_save["popper_updated"] is True, ed_save
        assert ed_save["popper_db_backup"] and Path(ed_save["popper_db_backup"]).is_file(), ed_save

        saved_doc = json.loads(edit_info_path.read_text(encoding="utf-8"))
        assert saved_doc["Info"]["Title"] == "Edit Table, The", saved_doc
        assert saved_doc["Info"]["Manufacturer"] == "Williams", saved_doc
        assert saved_doc["Info"]["Year"] == 1999, saved_doc
        assert saved_doc["Info"]["Version"] == "2.5", saved_doc
        assert saved_doc["Info"]["Authors"] == ["Alice", "Bob"], saved_doc
        assert saved_doc["Info"]["Players"] == 4, saved_doc
        assert saved_doc["Info"]["ROM"] == "edit_10", saved_doc
        assert saved_doc["Info"]["IPDBId"] == "9999", saved_doc
        assert saved_doc["Info"]["VPSId"] == "vps_new_1", saved_doc
        assert saved_doc["Info"]["Description"] == "Updated desc", saved_doc
        assert saved_doc["VPX"] == {"Version": "10.9"}, saved_doc
        assert saved_doc["VPS"] == {"VpsId": "abc", "VpsFileId": "f1", "InstalledAt": 12345}, saved_doc
        assert saved_doc["User"]["Tags"] == ["Classic", "Fav"], saved_doc
        assert saved_doc["User"]["StartCount"] == 7, saved_doc
        assert saved_doc["User"]["LastRun"] == "2026-01-01T00:00:00", saved_doc

        d42_echk = sqlite3.connect(str(d42_db))
        try:
            row30 = d42_echk.execute(
                "SELECT GameDisplay, Manufact, GameYear, GAMEVER, Author, TAGS, NumPlayers, ROM, IPDBNum, WEBGameID, Notes "
                "FROM Games WHERE GameID = 30"
            ).fetchone()
            assert row30 == (
                "Edit Table, The",
                "Williams",
                1999,
                "2.5",
                "Alice, Bob",
                "Classic,Fav",
                4,
                "edit_10",
                "9999",
                "vps_new_1",
                "Updated desc",
            ), row30
        finally:
            d42_echk.close()

        ed_save_no_pop = save_editable_table_info(
            d42_dest,
            "Edit Table (Test 2026)",
            {"title": "Local Only Title", "description": "Local Only Desc"},
            popper_db=d42_db,
            update_popper=False,
        )
        assert ed_save_no_pop["info_updated"] is True and ed_save_no_pop["popper_updated"] is False, ed_save_no_pop
        saved_doc2 = json.loads(edit_info_path.read_text(encoding="utf-8"))
        assert saved_doc2["Info"]["Title"] == "Local Only Title", saved_doc2
        assert saved_doc2["Info"]["Description"] == "Local Only Desc", saved_doc2
        assert saved_doc2["VPX"] == {"Version": "10.9"}, saved_doc2
        assert saved_doc2["VPS"] == {"VpsId": "abc", "VpsFileId": "f1", "InstalledAt": 12345}, saved_doc2
        assert saved_doc2["User"]["StartCount"] == 7, saved_doc2
        assert saved_doc2["User"]["LastRun"] == "2026-01-01T00:00:00", saved_doc2
        d42_echk2 = sqlite3.connect(str(d42_db))
        try:
            row30_after = d42_echk2.execute(
                "SELECT GameDisplay, Notes FROM Games WHERE GameID = 30"
            ).fetchone()
            assert row30_after == ("Edit Table, The", "Updated desc"), row30_after
        finally:
            d42_echk2.close()

    # 43. rank_vps_game_files & author-prioritized suggest_vps_matches
    # 43a. .vpx AuthorName beats conflicting Popper/.info author and coincidental version match
    game_43a = {
        "id": "afm_43a",
        "name": "Attack from Mars",
        "manufacturer": "Bally",
        "year": 1995,
        "tableFiles": [
            {
                "id": "tf_vpw",
                "authors": ["VPW"],
                "version": "1.5",
                "tableFormat": "VPX",
            },
            {
                "id": "tf_jp",
                "authors": ["JPSalas"],
                "version": "1.2",
                "tableFormat": "VPX",
            },
        ],
    }
    rank_43a = rank_vps_game_files(
        game_43a,
        folder_name="Attack from Mars (Bally 1995)",
        vpx_stem="Attack from Mars",
        table_info={"AuthorName": "VPin Workshop", "TableVersion": "1.2"},
        known_authors=["JPSalas"],
    )
    assert rank_43a["best_file_id"] == "tf_vpw", rank_43a
    assert rank_43a["by_file_id"]["tf_vpw"]["is_best_match"] is True, rank_43a
    assert "vpx-author" in rank_43a["by_file_id"]["tf_vpw"]["match_reasons"], rank_43a
    assert "VPW" in rank_43a["by_file_id"]["tf_vpw"]["matched_authors"], rank_43a
    assert rank_43a["by_file_id"]["tf_jp"]["is_best_match"] is False, rank_43a

    cat_43a = VpsCatalog([game_43a])
    sugg_43a = suggest_vps_matches(
        cat_43a,
        folder_name="Attack from Mars (Bally 1995)",
        vpx_stem="Attack from Mars",
        table_info={"AuthorName": "VPin Workshop", "TableVersion": "1.2"},
        known_authors=["JPSalas"],
    )
    assert sugg_43a and sugg_43a[0]["best_file_id"] == "tf_vpw", sugg_43a
    assert "vpx-author" in sugg_43a[0]["best_file_reasons"], sugg_43a
    assert "VPW" in sugg_43a[0]["best_file_matched_authors"], sugg_43a

    # 43b. Version >= installed preference on same author
    game_43b = {
        "id": "bttf_43b",
        "name": "Back To The Future",
        "manufacturer": "Data East",
        "year": 1990,
        "tableFiles": [
            {
                "id": "tf_old",
                "authors": ["Bigus1"],
                "version": "1.0",
                "tableFormat": "VPX",
            },
            {
                "id": "tf_new",
                "authors": ["Bigus1"],
                "version": "2.5",
                "tableFormat": "VPX",
            },
        ],
    }
    rank_43b = rank_vps_game_files(
        game_43b,
        folder_name="Back To The Future (Data East 1990)",
        vpx_stem="Back To The Future_Bigus(MOD)2.3",
        table_info={"TableVersion": "2.3"},
    )
    assert rank_43b["best_file_id"] == "tf_new", rank_43b
    assert "version-older" in rank_43b["by_file_id"]["tf_old"]["match_reasons"], rank_43b
    assert (
        rank_43b["by_file_id"]["tf_new"]["match_score"]
        > rank_43b["by_file_id"]["tf_old"]["match_score"]
    ), rank_43b

    # 43c. Fallback .info/Popper author when .vpx AuthorName is blank
    game_43c = {
        "id": "fb_43c",
        "name": "Fallback Table",
        "manufacturer": "Williams",
        "year": 1994,
        "tableFiles": [
            {
                "id": "tf_jp",
                "authors": ["JPSalas"],
                "version": "1.4",
                "tableFormat": "VPX",
            },
            {
                "id": "tf_other",
                "authors": ["OtherGuy"],
                "version": "1.2",
                "tableFormat": "VPX",
            },
        ],
    }
    rank_43c = rank_vps_game_files(
        game_43c,
        folder_name="Fallback Table (Williams 1994)",
        vpx_stem="Fallback Table",
        table_info={"TableVersion": "1.2"},
        known_authors=["JP Salas"],
    )
    assert rank_43c["best_file_id"] == "tf_jp", rank_43c

    # 44. Built-in Auto-Updater (updater.py) + INI persistence
    # 44a. Semver & channel selection (opt-in include_prereleases=True vs default False / stable-only)
    assert default_update_include_prereleases() is False
    assert default_update_stable_only("1.3.0") is True
    assert default_update_stable_only("1.3.0-rc14") is True
    assert is_newer_version("1.3.0", "1.3.0-rc14") is True
    assert is_newer_version("1.3.0-rc15", "1.3.0-rc14") is True
    assert is_newer_version("1.3.0-rc2", "1.3.0-rc14") is False
    assert is_newer_version("1.3.0-rc14", "1.3.0") is False

    with tempfile.TemporaryDirectory() as u_tmp:
        u_root = Path(u_tmp)
        non_git_root = u_root / "non_git_root"
        non_git_root.mkdir(parents=True, exist_ok=True)

        sha_rc15 = "a" * 64
        sha_130 = "b" * 64
        sha_131_rc1 = "c" * 64
        releases_base = [
            {
                "tag_name": "v2.0.0",
                "name": "v2.0.0 Draft",
                "draft": True,
                "prerelease": False,
                "assets": [
                    {
                        "name": "vpx109-migrator-v2.0.0.zip",
                        "browser_download_url": "https://example.invalid/v2.0.0.zip",
                        "size": 1234,
                        "digest": f"sha256:{'d' * 64}",
                    }
                ],
            },
            {
                "tag_name": "v1.3.0-rc15",
                "name": "v1.3.0-rc15",
                "draft": False,
                "prerelease": True,
                "assets": [
                    {
                        "name": "vpx109-migrator-v1.3.0-rc15-win64-portable-ffmpeg.zip",
                        "browser_download_url": "https://example.invalid/rc15-win64.zip",
                        "size": 999999,
                    },
                    {
                        "name": "vpx109-migrator-v1.3.0-rc15.zip",
                        "browser_download_url": "https://example.invalid/rc15-scripts.zip",
                        "size": 4567,
                        "digest": f"sha256:{sha_rc15}",
                    },
                ],
            },
            {
                "tag_name": "v1.3.0",
                "name": "v1.3.0",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {
                        "name": "vpx109-migrator-v1.3.0-win64-portable-ffmpeg.zip",
                        "browser_download_url": "https://example.invalid/130-win64.zip",
                        "size": 999999,
                    },
                    {
                        "name": "vpx109-migrator-v1.3.0.zip",
                        "browser_download_url": "https://example.invalid/130-scripts.zip",
                        "size": 4321,
                        "digest": f"sha256:{sha_130}",
                    },
                ],
            },
            {
                "tag_name": "v1.2.9",
                "name": "v1.2.9",
                "draft": False,
                "prerelease": False,
                "assets": [],
                "zipball_url": "https://example.invalid/v1.2.9.zip",
            },
        ]
        sel_pre_stable = select_latest_release(
            releases_base,
            current_version="1.3.0-rc14",
            stable_only=False,
            app_root=non_git_root,
        )
        assert sel_pre_stable["latest_version"] == "1.3.0", sel_pre_stable
        assert sel_pre_stable["is_prerelease"] is False, sel_pre_stable
        assert sel_pre_stable["update_available"] is True, sel_pre_stable
        assert sel_pre_stable["can_self_update"] is True, sel_pre_stable
        assert sel_pre_stable["asset"]["name"] == "vpx109-migrator-v1.3.0.zip", sel_pre_stable["asset"]
        assert sel_pre_stable["asset"]["sha256"] == sha_130, sel_pre_stable["asset"]

        # Verify prerelease v1.3.0-rc15 alone picks scripts-only asset over win64-portable-ffmpeg.zip
        sel_rc15_only = select_latest_release(
            [releases_base[1]],
            current_version="1.3.0-rc14",
            stable_only=False,
            app_root=non_git_root,
        )
        assert sel_rc15_only["latest_version"] == "1.3.0-rc15", sel_rc15_only
        assert sel_rc15_only["asset"]["name"] == "vpx109-migrator-v1.3.0-rc15.zip", sel_rc15_only["asset"]
        assert sel_rc15_only["asset"]["sha256"] == sha_rc15, sel_rc15_only["asset"]

        releases_with_next_rc = releases_base + [
            {
                "tag_name": "v1.3.1-rc1",
                "name": "v1.3.1-rc1",
                "draft": False,
                "prerelease": True,
                "assets": [
                    {
                        "name": "vpx109-migrator-v1.3.1-rc1-win64-portable-ffmpeg.zip",
                        "browser_download_url": "https://example.invalid/131rc1-win64.zip",
                        "size": 999999,
                    },
                    {
                        "name": "vpx109-migrator-v1.3.1-rc1.zip",
                        "browser_download_url": "https://example.invalid/131rc1-scripts.zip",
                        "size": 4800,
                        "digest": f"sha256:{sha_131_rc1}",
                    },
                ],
            }
        ]
        sel_default_stable = select_latest_release(
            releases_with_next_rc,
            current_version="1.3.0-rc14",
            app_root=non_git_root,
        )
        assert sel_default_stable["include_prereleases"] is False, sel_default_stable
        assert sel_default_stable["stable_only"] is True, sel_default_stable
        assert sel_default_stable["latest_version"] == "1.3.0", sel_default_stable
        assert sel_default_stable["is_prerelease"] is False, sel_default_stable

        sel_stable_only = select_latest_release(
            releases_with_next_rc,
            current_version="1.3.0-rc14",
            stable_only=True,
            app_root=non_git_root,
        )
        assert sel_stable_only["include_prereleases"] is False, sel_stable_only
        assert sel_stable_only["stable_only"] is True, sel_stable_only
        assert sel_stable_only["latest_version"] == "1.3.0", sel_stable_only
        assert sel_stable_only["is_prerelease"] is False, sel_stable_only
        assert sel_stable_only["update_available"] is True, sel_stable_only
        assert sel_stable_only["asset"]["name"] == "vpx109-migrator-v1.3.0.zip", sel_stable_only["asset"]

        sel_allow_rc = select_latest_release(
            releases_with_next_rc,
            current_version="1.3.0-rc14",
            include_prereleases=True,
            app_root=non_git_root,
        )
        assert sel_allow_rc["include_prereleases"] is True, sel_allow_rc
        assert sel_allow_rc["stable_only"] is False, sel_allow_rc
        assert sel_allow_rc["latest_version"] == "1.3.1-rc1", sel_allow_rc
        assert sel_allow_rc["is_prerelease"] is True, sel_allow_rc
        assert sel_allow_rc["update_available"] is True, sel_allow_rc
        assert sel_allow_rc["asset"]["name"] == "vpx109-migrator-v1.3.1-rc1.zip", sel_allow_rc["asset"]

        # 44b. Offline file:// download, SHA-256 verification, Zip-Slip rejection, safe apply & runtime preservation
        mock_app = u_root / "portable_app"
        (mock_app / "vpx109_migrator").mkdir(parents=True, exist_ok=True)
        (mock_app / "scripts").mkdir(parents=True, exist_ok=True)
        (mock_app / "python").mkdir(parents=True, exist_ok=True)
        (mock_app / "tools").mkdir(parents=True, exist_ok=True)

        (mock_app / "vpx109_migrator" / "models.py").write_text('__version__ = "1.3.0-rc14"\n', encoding="utf-8")
        (mock_app / "vpx109_migrator" / "stale_old.py").write_text("# stale\n", encoding="utf-8")
        (mock_app / "migrate_vpx109.py").write_text('print("old")\n', encoding="utf-8")
        (mock_app / "scripts" / "vpx109_altmode_launch.bat").write_text("@echo off\nrem old\n", encoding="utf-8")

        sentinel_python = b"PYTHON-RUNTIME-SENTINEL"
        sentinel_ffmpeg = b"FFMPEG-SENTINEL"
        sentinel_7z = b"7Z-SENTINEL"
        sentinel_ini = "[paths]\ndest_tables = C:\\VisualPinball109\\Tables\n"
        sentinel_state = '{"afm":{"status":"verified"}}\n'
        sentinel_vni = b"PAC-KEY-SENTINEL"
        (mock_app / "python" / "python.exe").write_bytes(sentinel_python)
        (mock_app / "tools" / "ffmpeg.exe").write_bytes(sentinel_ffmpeg)
        (mock_app / "tools" / "7z.exe").write_bytes(sentinel_7z)
        (mock_app / "migrate_vpx109.ini").write_text(sentinel_ini, encoding="utf-8")
        (mock_app / "migration_state.json").write_text(sentinel_state, encoding="utf-8")
        (mock_app / "vni.key").write_bytes(sentinel_vni)

        upd_zip = u_root / "vpx109-migrator-v1.3.0.zip"
        with zipfile.ZipFile(upd_zip, "w") as zf:
            zf.writestr("vpx109-migrator-v1.3.0/vpx109_migrator/models.py", '__version__ = "1.3.0"\n')
            zf.writestr("vpx109-migrator-v1.3.0/migrate_vpx109.py", 'print("updated-1.3.0")\n')
            zf.writestr("vpx109-migrator-v1.3.0/run_future_launcher.bat", "@echo off\nrem new-launcher\n")
            zf.writestr("vpx109-migrator-v1.3.0/migrate_vpx109.ini", "[paths]\noverwritten = bad\n")
            zf.writestr(
                "vpx109-migrator-v1.3.0/scripts/vpx109_altmode_launch.bat",
                "@echo off\nrem updated-1.3.0\n",
            )
        upd_sha256 = hashlib.sha256(upd_zip.read_bytes()).hexdigest()

        # Wrong SHA-256 must raise ValueError and clean up staging
        try:
            download_and_stage_update(
                upd_zip.as_uri(),
                expected_version="1.3.0",
                expected_sha256="f" * 64,
                app_root=mock_app,
            )
            raise AssertionError("Expected ValueError for SHA-256 mismatch")
        except ValueError:
            pass
        assert not (mock_app / "_update_staging").exists()

        # Zip-Slip archive must raise ValueError and never write outside staging
        zip_slip_path = u_root / "zip_slip.zip"
        with zipfile.ZipFile(zip_slip_path, "w") as zf:
            zf.writestr("../escaped.txt", "escaped-content")
            zf.writestr("vpx109_migrator/models.py", '__version__ = "1.3.0"\n')
            zf.writestr("migrate_vpx109.py", 'print("x")\n')
        try:
            download_and_stage_update(zip_slip_path.as_uri(), app_root=mock_app)
            raise AssertionError("Expected ValueError for Zip-Slip archive")
        except ValueError:
            pass
        assert not (mock_app / "escaped.txt").exists()
        assert not (mock_app.parent / "escaped.txt").exists()
        assert not (mock_app / "_update_staging").exists()

        # Valid file:// download & stage
        staged = download_and_stage_update(
            upd_zip.as_uri(),
            expected_version="1.3.0",
            expected_sha256=upd_sha256,
            app_root=mock_app,
        )
        assert staged["staged_version"] == "1.3.0", staged
        assert staged["sha256"] == upd_sha256, staged

        # .git guard must block apply_staged_update unless removed
        (mock_app / ".git").mkdir()
        try:
            apply_staged_update(
                Path(staged["payload_root"]),
                mock_app,
                current_version="1.3.0-rc14",
            )
            raise AssertionError("Expected RuntimeError when .git directory is present")
        except RuntimeError:
            pass
        (mock_app / ".git").rmdir()

        applied = apply_staged_update(
            Path(staged["payload_root"]),
            mock_app,
            current_version="1.3.0-rc14",
        )
        assert applied["ok"] is True and applied["new_version"] == "1.3.0", applied
        assert '"1.3.0"' in (mock_app / "vpx109_migrator" / "models.py").read_text(encoding="utf-8")
        assert "updated-1.3.0" in (mock_app / "migrate_vpx109.py").read_text(encoding="utf-8")
        assert "updated-1.3.0" in (mock_app / "scripts" / "vpx109_altmode_launch.bat").read_text(encoding="utf-8")
        assert (mock_app / "run_future_launcher.bat").is_file()
        assert "new-launcher" in (mock_app / "run_future_launcher.bat").read_text(encoding="utf-8")
        assert (mock_app / "migrate_vpx109.ini").read_text(encoding="utf-8") == sentinel_ini
        assert not (mock_app / "vpx109_migrator" / "stale_old.py").exists()
        backup_models = Path(applied["backup_dir"]) / "vpx109_migrator" / "models.py"
        assert backup_models.is_file() and '"1.3.0-rc14"' in backup_models.read_text(encoding="utf-8")
        assert not (mock_app / "_update_staging").exists()

        # Portable runtime tools and user config/state files must remain untouched
        assert (mock_app / "python" / "python.exe").read_bytes() == sentinel_python
        assert (mock_app / "tools" / "ffmpeg.exe").read_bytes() == sentinel_ffmpeg
        assert (mock_app / "tools" / "7z.exe").read_bytes() == sentinel_7z
        assert (mock_app / "migrate_vpx109.ini").read_text(encoding="utf-8") == sentinel_ini
        assert (mock_app / "migration_state.json").read_text(encoding="utf-8") == sentinel_state
        assert (mock_app / "vni.key").read_bytes() == sentinel_vni

        # 44c. INI round-trip for update_include_prereleases and check_updates_on_startup
        ini_44_default = u_root / "upd_ini_default.ini"
        ini_44_default.write_text(
            render_config_ini(
                {},
                str(mock_app / "Tables"),
            ),
            encoding="utf-8",
        )
        cfg_44_default = load_config_ini(ini_44_default)
        assert cfg_44_default.options["update_include_prereleases"] is False, cfg_44_default.options
        assert cfg_44_default.options["check_updates_on_startup"] is True, cfg_44_default.options

        ini_44_a = u_root / "upd_ini_a.ini"
        ini_44_a.write_text(
            render_config_ini(
                {},
                str(mock_app / "Tables"),
                update_include_prereleases=True,
                check_updates_on_startup=False,
            ),
            encoding="utf-8",
        )
        cfg_44_a = load_config_ini(ini_44_a)
        assert cfg_44_a.options["update_include_prereleases"] is True, cfg_44_a.options
        assert cfg_44_a.options["check_updates_on_startup"] is False, cfg_44_a.options

        ini_44_b = u_root / "upd_ini_b.ini"
        ini_44_b.write_text(
            render_config_ini(
                {},
                str(mock_app / "Tables"),
                update_include_prereleases=False,
                check_updates_on_startup=True,
            ),
            encoding="utf-8",
        )
        cfg_44_b = load_config_ini(ini_44_b)
        assert cfg_44_b.options["update_include_prereleases"] is False, cfg_44_b.options
        assert cfg_44_b.options["check_updates_on_startup"] is True, cfg_44_b.options

        # Legacy INI containing update_stable_only loads cleanly as inverted update_include_prereleases
        ini_44_legacy = u_root / "upd_ini_legacy.ini"
        ini_44_legacy.write_text(
            "[options]\nupdate_stable_only = false\ncheck_updates_on_startup = false\n",
            encoding="utf-8",
        )
        cfg_44_legacy = load_config_ini(ini_44_legacy)
        assert cfg_44_legacy.options["update_include_prereleases"] is True, cfg_44_legacy.options
        assert cfg_44_legacy.options["check_updates_on_startup"] is False, cfg_44_legacy.options

        ini_44_legacy_both = u_root / "upd_ini_legacy_both.ini"
        ini_44_legacy_both.write_text(
            "[options]\nupdate_include_prereleases = false\nupdate_stable_only = false\n",
            encoding="utf-8",
        )
        cfg_44_legacy_both = load_config_ini(ini_44_legacy_both)
        assert cfg_44_legacy_both.options["update_include_prereleases"] is False, cfg_44_legacy_both.options

        # 44d. Bulk library-sort & normalize must match tables whose .vpx filename differs from folder name
        beatles_root = u_root / "beatles_tables"
        beatles_dir = beatles_root / "The Beatles (Stern 2018)"
        beatles_dir.mkdir(parents=True)
        (beatles_dir / "The Beatles_007 (VPMU).vpx").write_bytes(b"VPX_BEATLES")
        (beatles_dir / "The Beatles (Stern 2018).info").write_text(
            json.dumps(
                {
                    "Info": {
                        "Title": "The Beatles",
                        "Manufacturer": "Stern",
                        "Year": 2018,
                    }
                }
            ),
            encoding="utf-8",
        )
        # Filter passed as .vpx stem (not folder name) must still find and rename the folder
        b_sort_plan = plan_bulk_sort_renames(
            beatles_root,
            style="library",
            stems=["The Beatles_007 (VPMU)"],
        )
        b_sort_items = b_sort_plan.get("items") or []
        assert len(b_sort_items) == 1, b_sort_plan
        assert b_sort_items[0]["old_folder"] == "The Beatles (Stern 2018)"
        assert b_sort_items[0]["new_folder"] == "Beatles, The (Stern 2018)"

        b_norm_plan = plan_bulk_normalize_renames(
            beatles_root,
            library_sort=True,
            vps_only=False,
            stems=["The Beatles_007 (VPMU)"],
        )
        b_norm_items = b_norm_plan.get("items") or []
        assert len(b_norm_items) == 1, b_norm_plan
        assert b_norm_items[0]["old_folder"] == "The Beatles (Stern 2018)"
        assert b_norm_items[0]["new_folder"] == "Beatles, The (Stern 2018)"

        # 44e. Aliased PuP-Pack folder (e.g. AC/DC LUCI pupvideos/acd_170hc -> pupvideos/acd_170h):
        #      Manage 10.9 detects mismatch & 1-click fixes it, and sync_rom_alias_assets renames it.
        acdc_tables = u_root / "acdc_pup_alias_tables"
        acdc_dir = acdc_tables / "AC-DC LUCI (Stern 2013)"
        (acdc_dir / "pinmame" / "roms").mkdir(parents=True)
        (acdc_dir / "pupvideos" / "acd_170hc").mkdir(parents=True)
        (acdc_dir / "pupvideos" / "acd_170hc" / "screens.pup").write_text(
            "ScreenNum,ScreenDes,PlayList,PlayFile,Loopit,Active,Priority,CustomPos\r\n"
            "2,Backglass,Music,song.mp4,1,ForceOn,,\r\n",
            encoding="utf-8",
        )
        (acdc_dir / "pupvideos" / "acd_170hc" / "triggers.pup").write_text(
            "ID,Active,Descript,Trigger,ScreenNum,PlayList,PlayFile,Volume,Priority,Length,Counter,RestSeconds,Loop,Defaults\r\n"
            "1,1,Song 1,S1,2,Music,song.mp4,80,1,,,,0,0\r\n",
            encoding="utf-8",
        )
        # Also place a synthetic FullDMD folder at pupvideos/acd_170h to ensure it gets replaced cleanly
        (acdc_dir / "pupvideos" / "acd_170h").mkdir(parents=True)
        (acdc_dir / "pupvideos" / "acd_170h" / ".vpx109-fulldmd-pup").write_text("synthetic\n", encoding="utf-8")
        (acdc_dir / "pinmame" / "roms" / "acd_170hc.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (acdc_dir / "pinmame" / "alias.txt").write_text("acd_170h,acd_170hc\r\n", encoding="utf-8")
        (acdc_dir / "AC-DC LUCI (Stern 2013).vpx").write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("sam.vbs")\r\nConst cGameName = "acd_170h"\r\n'}}
            )
        )
        acdc_ctx = build_manage109_context(acdc_tables)
        acdc_scanned = scan_109_tables(acdc_tables, acdc_ctx)
        assert len(acdc_scanned) == 1
        acdc_tbl = acdc_scanned[0]
        assert acdc_tbl.needs_attention is True, acdc_tbl
        assert "pupvideos/acd_170hc/" in acdc_tbl.attention_reason or any(
            "pupvideos/acd_170hc/" in d for d in acdc_tbl.fix_details
        ), (acdc_tbl.attention_reason, acdc_tbl.fix_details)
        acdc_plans = plan_109_display_actions(acdc_scanned, acdc_ctx, fulldmd_mode="keep")
        acdc_exec = execute_109_plans(acdc_plans, dry_run=False)
        assert acdc_exec["counts"]["failed"] == 0, acdc_exec
        assert (acdc_dir / "pupvideos" / "acd_170h" / "triggers.pup").is_file()
        assert not (acdc_dir / "pupvideos" / "acd_170hc").exists()
        assert not (acdc_dir / "pupvideos" / "acd_170h" / ".vpx109-fulldmd-pup").exists()

        # Verify sync_rom_alias_assets directly renames pupvideos/<rhs> -> pupvideos/<lhs>
        from ..installer import sync_rom_alias_assets

        acdc_dir2 = u_root / "acdc_sync_direct"
        (acdc_dir2 / "pupvideos" / "acd_170hc").mkdir(parents=True)
        (acdc_dir2 / "pupvideos" / "acd_170hc" / "screens.pup").write_text("S\r\n", encoding="utf-8")
        synced_pup = sync_rom_alias_assets(acdc_dir2, "acd_170h", "acd_170hc")
        assert any("pupvideos/acd_170h/" in s for s in synced_pup), synced_pup
        assert (acdc_dir2 / "pupvideos" / "acd_170h" / "screens.pup").is_file()
        assert not (acdc_dir2 / "pupvideos" / "acd_170hc").exists()

        # 44f. Matching an older installed version to a newer VPS release must NOT stamp
        #      the latest VPS release date onto the table's .info file.
        old_ver_tables = u_root / "old_ver_vps_tables"
        old_ver_dir = old_ver_tables / "Older Test (Bally 1995)"
        old_ver_dir.mkdir(parents=True)
        (old_ver_dir / "Older Test (Bally 1995).vpx").write_bytes(b"VPX_OLD_VER")
        latest_ts = 1778716800000  # 2026-05-14T00:00:00Z
        old_ver_cat = VpsCatalog(
            [
                {
                    "id": "older_g1",
                    "name": "Older Test",
                    "manufacturer": "Bally",
                    "year": 1995,
                    "tableFiles": [
                        {
                            "id": "older_tf1",
                            "tableFormat": "VPX",
                            "authors": ["VPW"],
                            "version": "1.5",
                            "createdAt": latest_ts,
                            "updatedAt": latest_ts,
                        }
                    ],
                }
            ]
        )
        old_ver_ctx = build_manage109_context(old_ver_tables)
        old_ver_ctx.vps_catalog = old_ver_cat
        res_older = manage_109_save_vps_link_action(
            old_ver_tables,
            old_ver_ctx,
            "Older Test (Bally 1995)",
            vps_id="older_g1",
            vps_file_id="older_tf1",
            version="1.2",
            release_date=latest_ts,
            manual_version=False,
        )
        assert res_older["vps_status"]["installed_version"] == "1.2", res_older["vps_status"]
        assert res_older["vps_status"]["release_date"] is None, res_older["vps_status"]
        assert res_older["vps_status"]["matched_update_available"] is True, res_older["vps_status"]

        # Same version (1.5 == 1.5) SHOULD stamp the latest VPS release date
        res_same = manage_109_save_vps_link_action(
            old_ver_tables,
            old_ver_ctx,
            "Older Test (Bally 1995)",
            vps_id="older_g1",
            vps_file_id="older_tf1",
            version="1.5",
            release_date=None,
            manual_version=False,
        )
        assert res_same["vps_status"]["release_date"] == latest_ts, res_same["vps_status"]
        assert res_same["vps_status"]["matched_update_available"] is False, res_same["vps_status"]

        # 44g. Stray trailing punctuation in VPS/script ROM names (e.g. "acd_170c.") must be sanitized
        #      so staged "acd_170c.zip" never triggers a spurious "Missing ROM zip(s): acd_170c..zip" warning.
        from ..models import clean_rom_name

        assert clean_rom_name("acd_170c.") == "acd_170c"
        assert clean_rom_name("acd_170c..zip") == "acd_170c"
        pwr_root = u_root / "acdc_pwrup_dot_rom"
        pwr_dest = pwr_root / "VP109" / "Tables"
        pwr_dl = pwr_root / "Downloads"
        pwr_dest.mkdir(parents=True)
        pwr_dl.mkdir(parents=True)
        pwr_vpx = pwr_dl / "431901290_AC-DC(Stern2012)PwrUpDjulesMOD.vpx"
        pwr_vpx.write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("sam.vbs")\r\nConst cGameName = "acd_170c."\r\n'}}
            )
        )
        pwr_rom = pwr_dl / "acd_170c.zip"
        with zipfile.ZipFile(pwr_rom, "w") as zf:
            zf.writestr("acd_170c.bin", b"ROM_BYTES")
        pwr_items, _ = classify_staged_paths([pwr_vpx, pwr_rom], staging_root=pwr_root / "stage")
        pwr_plan = plan_table_install(
            pwr_dest,
            pwr_items,
            folder_name="AC-DC Pwr Up (Stern 2012)",
            vps_meta={"rom": "acd_170c.", "title": "AC-DC Pwr Up", "manufacturer": "Stern", "year": 2012},
            update_popper=False,
        )
        assert pwr_plan["rom"] == "acd_170c", pwr_plan
        assert pwr_plan["script_rom"] == "acd_170c", pwr_plan
        assert not any("Missing ROM zip" in w for w in pwr_plan["warnings"]), pwr_plan["warnings"]

        # 44h. Upgrading a table with ROM already in existing table's pinmame/roms (including
        #      case-insensitive PinMAME/ROMs, local pinmame/alias.txt, and sibling 10.9 table fallback)
        upg_rom_root = u_root / "upgrade_local_rom"
        upg_tables = upg_rom_root / "VP109" / "Tables"
        upg_dl = upg_rom_root / "Downloads"
        upg_existing = upg_tables / "Phantom of the Opera (Data East 1990)"
        (upg_existing / "PinMAME" / "ROMs").mkdir(parents=True)
        upg_dl.mkdir(parents=True)
        (upg_existing / "Phantom of the Opera (Data East 1990).vpx").write_bytes(b"OLD_VPX")
        (upg_existing / "PinMAME" / "alias.txt").write_text("poto,poto_a32\n", encoding="utf-8")
        with zipfile.ZipFile(upg_existing / "PinMAME" / "ROMs" / "poto_a32.zip", "w") as zf:
            zf.writestr("poto.bin", b"POTO_ROM")
        upg_new_vpx = upg_dl / "Phantom_v2.vpx"
        upg_new_vpx.write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("de.vbs")\r\nConst cGameName = "poto"\r\n'}}
            )
        )
        upg_items, _ = classify_staged_paths([upg_new_vpx], staging_root=upg_rom_root / "stage")
        upg_plan = plan_table_install(
            upg_tables,
            upg_items,
            existing_folder="Phantom of the Opera (Data East 1990)",
            vps_meta={"rom": "poto_old", "title": "Phantom of the Opera", "manufacturer": "Data East", "year": 1990},
            central_rom_dirs=(),
            preserve_existing_rom=False,
            update_popper=False,
        )
        assert not upg_plan["rom_plan"]["missing"], upg_plan["rom_plan"]
        assert "poto_a32.zip" in upg_plan["rom_plan"]["found_local"], upg_plan["rom_plan"]
        assert not any("Missing ROM zip" in w for w in upg_plan["warnings"]), upg_plan["warnings"]

        # Sibling 10.9 table folder fallback when central_rom_dirs is empty
        sib_vpx = upg_dl / "Phantom_AltMod.vpx"
        sib_vpx.write_bytes(
            build_compound_file(
                {"GameStg": {"GameData": b'ExecuteGlobal GetTextFile("de.vbs")\r\nConst cGameName = "poto_a32"\r\n'}}
            )
        )
        sib_items, _ = classify_staged_paths([sib_vpx], staging_root=upg_rom_root / "stage2")
        sib_plan = plan_table_install(
            upg_tables,
            sib_items,
            folder_name="Phantom of the Opera (Data East 1990) [Mod]",
            central_rom_dirs=(),
            update_popper=False,
        )
        assert not sib_plan["rom_plan"]["missing"], sib_plan["rom_plan"]
        assert any(c["name"] == "poto_a32.zip" for c in sib_plan["rom_plan"]["found_central"]), sib_plan["rom_plan"]
        assert not any("Missing ROM zip" in w for w in sib_plan["warnings"]), sib_plan["warnings"]

        # 45. DirectOutput (DOF) Config Tool Sync & INI Persistence
        # 45a. API key validation (validate_dof_api_key)
        assert validate_dof_api_key("  valid_Key-123  ") == "valid_Key-123"
        for bad_key, secret_frag in [
            ("", ""),
            ("   \t  ", ""),
            ("secret key with space", "secret key with space"),
            ("secret\nnewline", "secret"),
            ("secret\rcarriage", "secret"),
            ("S" * 257, "SSSS"),
        ]:
            try:
                validate_dof_api_key(bad_key)
                raise AssertionError(f"Expected ValueError for invalid DOF API key: {bad_key!r}")
            except ValueError as exc:
                if secret_frag:
                    assert secret_frag not in str(exc), f"Error leaked key fragment: {exc}"

        # 45b. Folder detection (detect_dof_config_dirs)
        dof_det_root = u_root / "dof_detect_root"
        dof_det_prim = dof_det_root / "directoutputconfig"
        dof_det_sec = dof_det_root / "Config"
        dof_det_prim.mkdir(parents=True)
        dof_det_sec.mkdir(parents=True)
        (dof_det_prim / "directoutputconfig.ini").write_text("[Config]\n", encoding="utf-8")
        det_explicit = detect_dof_config_dirs(explicit_dir=dof_det_prim)
        assert det_explicit["found"] is True, det_explicit
        assert det_explicit["same_target"] is False, det_explicit
        assert Path(det_explicit["primary_dir"]) == dof_det_prim, det_explicit
        assert Path(det_explicit["secondary_dir"]) == dof_det_sec, det_explicit
        assert det_explicit["source"] == "explicit", det_explicit
        assert det_explicit["existing_count"] == 1, det_explicit

        dof_ini_root = u_root / "dof_from_vpx_ini"
        (dof_ini_root / "directoutputconfig").mkdir(parents=True)
        (dof_ini_root / "directoutputconfig" / "directoutputconfig.ini").write_text("[Config]\n", encoding="utf-8")
        dof_vpx_ini = u_root / "VPinballX_dof.ini"
        dof_vpx_ini.write_text(f"[Plugin.DOF]\nDOFPath = {dof_ini_root}\n", encoding="utf-8")
        det_ini = detect_dof_config_dirs(vpx109_ini=dof_vpx_ini)
        assert det_ini["found"] is True, det_ini
        assert Path(det_ini["dof_root"]) == dof_ini_root, det_ini
        assert Path(det_ini["primary_dir"]) == dof_ini_root / "directoutputconfig", det_ini
        assert det_ini["source"] == "VPinballX.ini DOFPath", det_ini

        dof_sym_root = u_root / "dof_symlink_root"
        dof_sym_cfg = dof_sym_root / "Config"
        dof_sym_link = dof_sym_root / "directoutputconfig"
        dof_sym_cfg.mkdir(parents=True)
        try:
            os.symlink(dof_sym_cfg, dof_sym_link, target_is_directory=True)
        except (OSError, NotImplementedError):
            pass
        if dof_sym_link.is_symlink():
            det_sym = detect_dof_config_dirs(explicit_dir=dof_sym_link)
            assert det_sym["found"] is True, det_sym
            assert det_sym["same_target"] is True, det_sym
            assert det_sym["secondary_dir"] == "", det_sym

        # 45c. Offline file:// sync_dof_config + backup + secondary sync + Zip-Slip / bad ZIP rejection
        dof_sync_root = u_root / "dof_sync_root"
        dof_sync_prim = dof_sync_root / "directoutputconfig"
        dof_sync_sec = dof_sync_root / "Config"
        dof_sync_prim.mkdir(parents=True)
        dof_sync_sec.mkdir(parents=True)
        (dof_sync_prim / "directoutputconfig.ini").write_text("; old primary ini\n", encoding="utf-8")
        (dof_sync_sec / "directoutputconfig.ini").write_text("; old secondary ini\n", encoding="utf-8")

        dof_valid_zip = u_root / "dof_valid.zip"
        with zipfile.ZipFile(dof_valid_zip, "w") as zf:
            zf.writestr("directoutputconfig.ini", b"; new ini\n")
            zf.writestr("directoutputconfig30.ini", b"; new ini 30\n")
            zf.writestr("directoutputshapes.xml", b"<Shapes></Shapes>\n")
            zf.writestr("tablemappings.xml", b"<Mappings></Mappings>\n")

        sync_res = sync_dof_config(
            "TEST_DOF_KEY_45C",
            dof_sync_prim,
            secondary_dir=dof_sync_sec,
            sync_secondary=True,
            api_url=dof_valid_zip.as_uri(),
        )
        assert sync_res["ok"] is True, sync_res
        assert sync_res["file_count"] == 4, sync_res
        assert sync_res["synced_secondary"] is True, sync_res
        assert Path(sync_res["secondary_dir"]) == dof_sync_sec, sync_res
        assert sync_res["backup_dir"], sync_res
        backup_dir_45c = Path(sync_res["backup_dir"])
        assert backup_dir_45c.is_dir() and backup_dir_45c.parent == dof_sync_root / "_dof_backup"
        assert (backup_dir_45c / "directoutputconfig.ini").read_text(encoding="utf-8") == "; old primary ini\n"
        assert (backup_dir_45c / "secondary" / "directoutputconfig.ini").read_text(encoding="utf-8") == "; old secondary ini\n"
        for target_dir in (dof_sync_prim, dof_sync_sec):
            assert (target_dir / "directoutputconfig.ini").read_text(encoding="utf-8") == "; new ini\n"
            assert (target_dir / "directoutputconfig30.ini").read_text(encoding="utf-8") == "; new ini 30\n"
            assert (target_dir / "directoutputshapes.xml").read_text(encoding="utf-8") == "<Shapes></Shapes>\n"
            assert (target_dir / "tablemappings.xml").read_text(encoding="utf-8") == "<Mappings></Mappings>\n"

        dof_slip_zip = u_root / "dof_zip_slip.zip"
        with zipfile.ZipFile(dof_slip_zip, "w") as zf:
            zf.writestr("../escaped.ini", b"; escaped\n")
        dof_slip_bytes = dof_slip_zip.read_bytes()
        try:
            apply_dof_config_zip(dof_slip_bytes, dof_sync_prim)
            raise AssertionError("Expected ValueError for Zip-Slip member in apply_dof_config_zip")
        except ValueError:
            pass
        try:
            sync_dof_config("TEST_DOF_KEY_45C", dof_sync_prim, api_url=dof_slip_zip.as_uri())
            raise AssertionError("Expected ValueError for Zip-Slip member in sync_dof_config")
        except ValueError:
            pass
        assert not (dof_sync_root / "escaped.ini").exists()

        dof_bad_zip = u_root / "dof_invalid_response.txt"
        dof_bad_zip.write_text("Invalid API Key", encoding="utf-8")
        secret_bad_key = "SECRET_DOF_KEY_NO_ECHO_45C"
        for fn in (
            lambda: download_dof_config_zip(secret_bad_key, api_url=dof_bad_zip.as_uri()),
            lambda: sync_dof_config(secret_bad_key, dof_sync_prim, api_url=dof_bad_zip.as_uri()),
        ):
            try:
                fn()
                raise AssertionError("Expected ValueError or RuntimeError for non-ZIP DOF response")
            except (ValueError, RuntimeError) as exc:
                assert secret_bad_key not in str(exc), f"Exception echoed API key: {exc}"

        # 45d. Daily auto-check throttle & sync state
        dof_now = 1767080000.0
        dof_state_path = u_root / "dof_sync_state.json"
        fresh_dof_state = load_dof_sync_state(dof_state_path)
        assert is_dof_auto_check_due(fresh_dof_state, now=dof_now) is True
        fresh_dof_state["last_checked_at"] = dof_now - 3600.0
        assert is_dof_auto_check_due(fresh_dof_state, now=dof_now) is False
        fresh_dof_state["last_checked_at"] = dof_now - 90000.0
        assert is_dof_auto_check_due(fresh_dof_state, now=dof_now) is True

        assert evaluate_dof_update_available("2026-12-30 09:00:00", {"last_synced_version": "2026-12-29 09:00:00"}) is True
        assert evaluate_dof_update_available("2026-12-30 09:00:00", {"last_synced_version": "2026-12-30 09:00:00"}) is False
        assert evaluate_dof_update_available("", {"last_synced_version": "2026-12-30 09:00:00"}) is False

        save_dof_sync_state(
            dof_state_path,
            {
                "last_checked_at": dof_now,
                "last_remote_version": "2026-12-30 09:00:00",
                "last_synced_at": dof_now - 120.0,
                "last_synced_version": "2026-12-30 09:00:00",
                "last_file_count": 4,
                "dof_api_key": "DO_NOT_PERSIST_SECRET_KEY",
            },
        )
        raw_dof_state_txt = dof_state_path.read_text(encoding="utf-8")
        assert "DO_NOT_PERSIST_SECRET_KEY" not in raw_dof_state_txt
        assert "dof_api_key" not in raw_dof_state_txt
        loaded_dof_state = load_dof_sync_state(dof_state_path)
        assert loaded_dof_state["last_checked_at"] == dof_now
        assert loaded_dof_state["last_remote_version"] == "2026-12-30 09:00:00"
        assert loaded_dof_state["last_synced_at"] == dof_now - 120.0
        assert loaded_dof_state["last_synced_version"] == "2026-12-30 09:00:00"
        assert loaded_dof_state["last_file_count"] == 4

        # 45e. INI persistence (render_config_ini / load_config_ini)
        ini_45_save = u_root / "dof_save_key.ini"
        ini_45_save_txt = render_config_ini(
            {},
            str(u_root / "VP109" / "Tables"),
            dof_config_dir=str(dof_sync_prim),
            dof_sync_secondary=True,
            check_dof_updates_on_startup=False,
            save_dof_api_key=True,
            dof_api_key="test_secret_key_12345",
        )
        assert "dof_api_key = test_secret_key_12345" in ini_45_save_txt
        assert "save_dof_api_key = true" in ini_45_save_txt
        assert "check_dof_updates_on_startup = false" in ini_45_save_txt
        assert "dof_sync_secondary = true" in ini_45_save_txt
        assert f"dof_config_dir = {dof_sync_prim}" in ini_45_save_txt
        ini_45_save.write_text(ini_45_save_txt, encoding="utf-8")
        cfg_45_save = load_config_ini(ini_45_save)
        assert cfg_45_save.paths.get("dof_config_dir") == str(dof_sync_prim), cfg_45_save.paths
        assert cfg_45_save.options.get("save_dof_api_key") is True, cfg_45_save.options
        assert cfg_45_save.options.get("dof_api_key") == "test_secret_key_12345", cfg_45_save.options
        assert cfg_45_save.options.get("check_dof_updates_on_startup") is False, cfg_45_save.options
        assert cfg_45_save.options.get("dof_sync_secondary") is True, cfg_45_save.options

        ini_45_nosave = u_root / "dof_nosave_key.ini"
        ini_45_nosave_txt = render_config_ini(
            {},
            str(u_root / "VP109" / "Tables"),
            dof_config_dir=str(dof_sync_prim),
            save_dof_api_key=False,
            dof_api_key="test_secret_key_12345",
        )
        assert "test_secret_key_12345" not in ini_45_nosave_txt
        assert "save_dof_api_key = false" in ini_45_nosave_txt
        assert not any(
            ln.strip().startswith("dof_api_key") for ln in ini_45_nosave_txt.splitlines()
        ), ini_45_nosave_txt
        ini_45_nosave.write_text(ini_45_nosave_txt, encoding="utf-8")
        cfg_45_nosave = load_config_ini(ini_45_nosave)
        assert cfg_45_nosave.options.get("save_dof_api_key") is False, cfg_45_nosave.options
        assert "dof_api_key" not in cfg_45_nosave.options, cfg_45_nosave.options

        # 45f. Local [version] parsing, numeric revision delta, keyless version check, and [Config DOF] diff
        dof_v_dir = u_root / "dof_ver_diff" / "directoutputconfig"
        dof_v_dir.mkdir(parents=True)
        (dof_v_dir / "directoutputconfig.ini").write_text(
            "[version]\nversion = 5631 ; local rev\nmindofversion=0.8\n\n"
            "[Config DOF]\n# header\nafm_113b,S1,S2\nmm_109c,S3,S4\nold_rom,S9\n",
            encoding="utf-8",
        )
        assert read_local_dof_version(dof_v_dir) == "5631"
        det_v = detect_dof_config_dirs(explicit_dir=dof_v_dir)
        assert det_v["local_version"] == "5631", det_v

        dof_ver_file = u_root / "dof_online_ver.txt"
        dof_ver_file.write_text("5638\n", encoding="utf-8")
        assert check_dof_remote_version(api_url=dof_ver_file.as_uri()) == "5638"

        delta_behind = compute_dof_version_delta("5638", local_version="5631")
        assert delta_behind["revisions_behind"] == 7, delta_behind
        assert evaluate_dof_update_available("5638", {}, local_version="5631") is True
        assert evaluate_dof_update_available("5638", {}, local_version="5638") is False
        assert evaluate_dof_update_available("5631", {}, local_version="5638") is False

        dof_v_zip = u_root / "dof_v5638.zip"
        with zipfile.ZipFile(dof_v_zip, "w") as zf:
            zf.writestr(
                "directoutputconfig.ini",
                "[version]\nversion=5638\n\n[Config DOF]\nafm_113b,S1,S2,S5\nmm_109c,S3,S4\nnew_rom,S8\n",
            )
        diff_res = sync_dof_config("TEST_DOF_KEY_45F", dof_v_dir, api_url=dof_v_zip.as_uri())
        assert diff_res["local_version"] == "5638", diff_res
        assert diff_res["tables_added"] == ["new_rom"], diff_res
        assert diff_res["tables_updated"] == ["afm_113b"], diff_res
        assert diff_res["tables_removed"] == ["old_rom"], diff_res
        assert diff_res["tables_changed_count"] == 2, diff_res

        # verify_dof_api_key: accepts valid ZIP response, rejects non-ZIP without echoing key
        v_ok = verify_dof_api_key("TEST_DOF_KEY_45F", api_url=dof_v_zip.as_uri())
        assert v_ok["ok"] is True and v_ok["verified"] is True, v_ok
        try:
            verify_dof_api_key(secret_bad_key, api_url=dof_bad_zip.as_uri())
            raise AssertionError("Expected ValueError for invalid DOF response in verify_dof_api_key")
        except ValueError as exc:
            assert secret_bad_key not in str(exc), f"verify_dof_api_key echoed key: {exc}"

        # 46. PinUP Popper GameName alignment, defaults, POPMedia migration, and 1-click repair
        pg_root = u_root / "popper_gamename_fix"
        pg_dest = pg_root / "VP109" / "Tables"
        pg_dest.mkdir(parents=True)
        pg_media = pg_root / "POPMedia" / "Visual Pinball X"
        for sub in ("Wheel", "PlayField", "BackGlass", "pthumbs"):
            (pg_media / sub).mkdir(parents=True, exist_ok=True)
        pg_db = pg_root / "PUPDatabase.db"
        pg_conn = sqlite3.connect(str(pg_db))
        try:
            pg_conn.executescript(
                """
                CREATE TABLE Emulators (
                    EMUID INTEGER PRIMARY KEY AUTOINCREMENT, EmuName TEXT, DirGames TEXT,
                    DirMedia TEXT, EmuLaunchDir TEXT, DirRoms TEXT, GamesExt TEXT,
                    ImageExt TEXT, VideoExt TEXT, VISIBLE INTEGER, LaunchScript TEXT,
                    PostScript TEXT, KeepDisplays TEXT
                );
                CREATE TABLE Games (
                    GameID INTEGER PRIMARY KEY AUTOINCREMENT, EMUID INTEGER, GameName TEXT,
                    GameFileName TEXT, GameDisplay TEXT, MediaSearch TEXT, LaunchCustomVar TEXT,
                    DateAdded TEXT, DateUpdated TEXT, DateFileUpdated TEXT, IPDBNum TEXT,
                    GameYear INTEGER, NumPlayers INTEGER, ROM TEXT, GAMEVER TEXT, VISIBLE INTEGER
                );
                CREATE TABLE GamesStats (
                    UniqueID INTEGER PRIMARY KEY AUTOINCREMENT, GameID INTEGER,
                    LastPlayed TEXT, NumberPlays INTEGER, TimePlayedSecs INTEGER
                );
                """
            )
            pg_conn.execute(
                "INSERT INTO Emulators (EMUID, EmuName, DirGames, DirMedia, VISIBLE) VALUES (1, 'Visual Pinball X', ?, ?, 1)",
                (str(pg_root / "VP108" / "Tables"), str(pg_media)),
            )
            pg_conn.execute(
                "INSERT INTO Emulators (EMUID, EmuName, DirGames, DirMedia, VISIBLE) VALUES (2, 'Visual Pinball X 10.9', ?, ?, 1)",
                (str(pg_dest), str(pg_media)),
            )
            # Case A: Shared with 10.8 — upgraded in 10.9 from v0.93 to v0.97, and user already downloaded v0.97 wheel in Popper
            sw_old = "Star Wars LE (Stern 2017) v0.93 VR"
            sw_new = "Star Wars LE (Stern 2017) v0.97 VR TFC MOD PinMAME nFozzy"
            pg_conn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, MediaSearch, VISIBLE) VALUES (10, 1, ?, ?, 'Star Wars LE (Stern 2017)', '', 1)",
                (sw_old, f"{sw_old}.vpx"),
            )
            pg_conn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, MediaSearch, VISIBLE) VALUES (20, 2, ?, ?, 'Star Wars LE (Stern 2017)', NULL, 1)",
                (sw_old, f"Star Wars LE (Stern 2017)\\{sw_new}.vpx"),
            )
            # Case B: Unshared 10.9-only row with folder_name in GameName instead of .vpx stem
            pg_conn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, MediaSearch, VISIBLE) VALUES (21, 2, 'Pulp Fiction SE (Chicago Gaming 2023)', 'Pulp Fiction SE (Chicago Gaming 2023)\\Pulp Fiction SE v1.2.vpx', 'Pulp Fiction SE', NULL, 1)"
            )
            pg_conn.commit()
        finally:
            pg_conn.close()

        (pg_media / "Wheel" / f"{sw_old}.png").write_bytes(b"old-sw-wheel")
        (pg_media / "Wheel" / f"{sw_new}.png").write_bytes(b"new-sw-wheel-downloaded")
        (pg_media / "PlayField" / f"{sw_old}.mp4").write_bytes(b"sw-pf-video")
        (pg_media / "pthumbs" / f"{sw_old}.png").write_bytes(b"thumb-skip")
        (pg_media / "BackGlass" / "Pulp Fiction SE (Chicago Gaming 2023).mp4").write_bytes(b"pf-bg-video")

        # 46a. New INSERT via upsert_popper_109_game sets GameName == .vpx stem + defaults + GamesStats row
        ins_res = upsert_popper_109_game(
            pg_db,
            pg_dest,
            folder_name="Galactic Tank Force (American Pinball 2023)",
            vpx_filename="Galactic Tank Force v1.5 VPW.vpx",
            title="Galactic Tank Force",
            rom="gtf_100",
            popper_media=pg_media,
            dry_run=False,
        )
        assert ins_res["action"] == "insert" and ins_res["game_name"] == "Galactic Tank Force v1.5 VPW", ins_res
        chk_pg = sqlite3.connect(str(pg_db))
        try:
            g_row = chk_pg.execute(
                "SELECT GameName, GameFileName, MediaSearch, LaunchCustomVar, DateFileUpdated, IPDBNum, GameYear, NumPlayers FROM Games WHERE GameID = ?",
                (ins_res["game_id"],),
            ).fetchone()
            assert g_row[0] == "Galactic Tank Force v1.5 VPW", g_row
            assert g_row[1] == "Galactic Tank Force (American Pinball 2023)\\Galactic Tank Force v1.5 VPW.vpx", g_row
            assert g_row[2] == "" and g_row[3] == "", g_row
            assert g_row[4], f"DateFileUpdated must be populated: {g_row}"
            assert g_row[5] == "" and g_row[6] == 0 and g_row[7] == 0, g_row
            st_row = chk_pg.execute(
                "SELECT NumberPlays, TimePlayedSecs FROM GamesStats WHERE GameID = ?",
                (ins_res["game_id"],),
            ).fetchone()
            assert st_row == (0, 0), st_row
        finally:
            chk_pg.close()

        # 46b. Repair plan detects both mismatched 10.9 rows (not the newly inserted aligned one!)
        rep_plan = plan_repair_popper_109_gamenames(pg_db, pg_dest, popper_media=pg_media)
        assert rep_plan["mismatch_count"] == 2 and rep_plan["total_actionable"] == 2, rep_plan
        by_gid = {it["game_id"]: it for it in rep_plan["items"]}
        assert by_gid[20]["shared_with_other_game"] is True
        assert by_gid[20]["media_hardlink_count"] == 1 and by_gid[20]["media_keep_existing_count"] == 1, by_gid[20]
        assert by_gid[21]["shared_with_other_game"] is False and by_gid[21]["media_rename_count"] == 1, by_gid[21]

        rep_exec = execute_repair_popper_109_gamenames(pg_db, pg_dest, popper_media=pg_media, dry_run=False)
        assert rep_exec["repaired_gamenames"] == 2, rep_exec
        assert rep_exec["created_stats"] == 2 and rep_exec["fixed_mediasearch"] == 2, rep_exec
        assert rep_exec["media_hardlinked"] == 1 and rep_exec["media_renamed"] == 1 and rep_exec["media_kept_existing"] == 1, rep_exec
        # Existing downloaded v0.97 wheel preserved, 10.8 PlayField kept AND hardlinked to v0.97, unshared PF BG renamed
        assert (pg_media / "Wheel" / f"{sw_new}.png").read_bytes() == b"new-sw-wheel-downloaded"
        assert (pg_media / "Wheel" / f"{sw_old}.png").read_bytes() == b"old-sw-wheel"
        assert (pg_media / "PlayField" / f"{sw_old}.mp4").is_file()
        assert (pg_media / "PlayField" / f"{sw_new}.mp4").read_bytes() == b"sw-pf-video"
        assert (pg_media / "PlayField" / f"{sw_new}.mp4").stat().st_ino == (pg_media / "PlayField" / f"{sw_old}.mp4").stat().st_ino
        assert not (pg_media / "BackGlass" / "Pulp Fiction SE (Chicago Gaming 2023).mp4").exists()
        assert (pg_media / "BackGlass" / "Pulp Fiction SE v1.2.mp4").read_bytes() == b"pf-bg-video"
        assert (pg_media / "pthumbs" / f"{sw_old}.png").is_file() and not (pg_media / "pthumbs" / f"{sw_new}.png").exists()

        # Idempotent re-plan returns 0 actionable items
        rep_after = plan_repair_popper_109_gamenames(pg_db, pg_dest, popper_media=pg_media)
        assert rep_after["total_actionable"] == 0, rep_after

        # 47. VPinPlay Media (media.vpinplay.com) client, cache, safe install, convert-once & bulk fill
        # 47a. Key validation & INI secrets hygiene
        assert validate_vpxmedia_api_key("  vxm_Key-123_abc  ") == "vxm_Key-123_abc"
        for bad_vxm_key, bad_frag in [
            ("", ""),
            ("   \t  ", ""),
            ("vxm key space", "vxm key space"),
            ("vxm_secret\nnewline", "vxm_secret"),
            ("vxm_secret\rcarriage", "vxm_secret"),
            ("vxm_secret\x00nul", "vxm_secret"),
            ("vxm_secret\x7fdel", "vxm_secret"),
            ("K" * (MAX_VPXMEDIA_API_KEY_LEN + 1), "KKKK"),
        ]:
            try:
                validate_vpxmedia_api_key(bad_vxm_key)
                raise AssertionError(f"Expected ValueError for invalid vpxmedia key: {bad_vxm_key!r}")
            except ValueError as exc:
                if bad_frag:
                    assert bad_frag not in str(exc), f"Error leaked vpxmedia key fragment: {exc}"

        vxm_ini_save = u_root / "vxm_save_key.ini"
        vxm_ini_save_txt = render_config_ini(
            {},
            str(u_root / "VP109" / "Tables"),
            save_vpxmedia_api_key=True,
            vpxmedia_api_key="vxm_secret_roundtrip_key",
            vpxmedia_mirror_popper=False,
            vpxmedia_convert_for_popper=True,
        )
        assert "save_vpxmedia_api_key = true" in vxm_ini_save_txt
        assert "vpxmedia_api_key = vxm_secret_roundtrip_key" in vxm_ini_save_txt
        assert "vpxmedia_mirror_popper = false" in vxm_ini_save_txt
        assert "vpxmedia_convert_for_popper = true" in vxm_ini_save_txt
        vxm_ini_save.write_text(vxm_ini_save_txt, encoding="utf-8")
        vxm_cfg_save = load_config_ini(vxm_ini_save)
        assert vxm_cfg_save.options.get("save_vpxmedia_api_key") is True, vxm_cfg_save.options
        assert vxm_cfg_save.options.get("vpxmedia_api_key") == "vxm_secret_roundtrip_key", vxm_cfg_save.options
        assert vxm_cfg_save.options.get("vpxmedia_mirror_popper") is False, vxm_cfg_save.options
        assert vxm_cfg_save.options.get("vpxmedia_convert_for_popper") is True, vxm_cfg_save.options

        vxm_ini_nosave = u_root / "vxm_nosave_key.ini"
        vxm_ini_nosave_txt = render_config_ini(
            {},
            str(u_root / "VP109" / "Tables"),
            save_vpxmedia_api_key=False,
            vpxmedia_api_key="vxm_secret_roundtrip_key",
            vpxmedia_mirror_popper=True,
            vpxmedia_convert_for_popper=False,
        )
        assert "vxm_secret_roundtrip_key" not in vxm_ini_nosave_txt
        assert "save_vpxmedia_api_key = false" in vxm_ini_nosave_txt
        assert "vpxmedia_mirror_popper = true" in vxm_ini_nosave_txt
        assert "vpxmedia_convert_for_popper = false" in vxm_ini_nosave_txt
        assert not any(
            ln.strip().startswith("vpxmedia_api_key") for ln in vxm_ini_nosave_txt.splitlines()
        ), vxm_ini_nosave_txt
        vxm_ini_nosave.write_text(vxm_ini_nosave_txt, encoding="utf-8")
        vxm_cfg_nosave = load_config_ini(vxm_ini_nosave)
        assert vxm_cfg_nosave.options.get("save_vpxmedia_api_key") is False, vxm_cfg_nosave.options
        assert "vpxmedia_api_key" not in vxm_cfg_nosave.options, vxm_cfg_nosave.options
        assert vxm_cfg_nosave.options.get("vpxmedia_mirror_popper") is True, vxm_cfg_nosave.options
        assert vxm_cfg_nosave.options.get("vpxmedia_convert_for_popper") is False, vxm_cfg_nosave.options

        # 47b. Mocked API calls (zero sockets via mocked urllib.request.build_opener)
        class _FakeHeaders:
            def __init__(self, data: dict[str, str] | None = None) -> None:
                self._map = {k.casefold(): v for k, v in (data or {}).items()}
                self._raw = dict(data or {})

            def get(self, key: str, default: str | None = None) -> str | None:
                return self._map.get(key.casefold(), default)

            def items(self) -> list[tuple[str, str]]:
                return list(self._raw.items())

        class _FakeResp:
            def __init__(self, body: bytes, status: int = 200, headers: dict[str, str] | None = None) -> None:
                self.status = status
                self.headers = _FakeHeaders(headers)
                self._buf = io.BytesIO(body)

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

        class _FakeOpener:
            def __init__(self, handler: Any) -> None:
                self._handler = handler
                self.calls: list[dict[str, Any]] = []

            def open(self, req: urllib.request.Request, timeout: float = 0.0) -> _FakeResp:
                hdrs = {k.casefold(): v for k, v in req.header_items()}
                self.calls.append({"url": req.full_url, "headers": hdrs, "timeout": timeout})
                return self._handler(req.full_url, hdrs)

        vxm_cache_root = u_root / "vxm_47b_cache" / "Tables"
        vxm_cache_root.mkdir(parents=True)
        vxm_valid_key = "vxm_live_token_47b"
        vxm_bad_key = "vxm_secret_bad_key_47b"
        lib_sync_stage = {"step": 0}

        def _fake_api_47b(url: str, hdrs: dict[str, str]) -> _FakeResp:
            parsed = urllib.parse.urlsplit(url)
            qs = urllib.parse.parse_qs(parsed.query)
            auth = hdrs.get("authorization", "")
            if parsed.path == "/api/v1/me":
                if auth != f"Bearer {vxm_valid_key}":
                    raise urllib.error.HTTPError(
                        url, 401, "Unauthorized", _FakeHeaders({}), io.BytesIO(b'{"error":"bad key"}')
                    )
                payload = json.dumps(
                    {
                        "user": "cab_owner",
                        "role": "pro",
                        "server_version": "2.4.1",
                        "spec_version": "2.4",
                        "standard_types": ["Wheel", "Logo", "Topper"],
                        "subtags": [{"id": "vpw", "name": "VPW"}],
                    }
                ).encode("utf-8")
                return _FakeResp(gzip.compress(payload), 200, {"Content-Encoding": "gzip"})

            if parsed.path == "/api/v1/media":
                assert auth == f"Bearer {vxm_valid_key}"
                assert "gzip" in hdrs.get("accept-encoding", "")
                if qs.get("vps_id") == ["S8s42gK5"]:
                    assert qs.get("type") == ["Wheel,Logo"]
                    body = {
                        "tables": [
                            {
                                "folder": "Attack from Mars (Bally 1995)",
                                "vps_id": "S8s42gK5",
                                "also": ["afm_alias_1"],
                                "media": {"Wheel": [{"name": "afm.webp", "url": f"{VPXMEDIA_BASE_URL}/media/afm.webp", "sha1": "a" * 40, "size": 123, "main": True, "tags": []}]},
                            }
                        ],
                        "more": False,
                    }
                elif qs.get("q") == ["medieval"]:
                    body = {
                        "tables": [{"folder": "Medieval Madness (Williams 1997)", "vps_id": "mm1997", "media": {}}],
                        "more": True,
                    }
                else:
                    raise AssertionError(f"Unexpected /api/v1/media query: {qs}")
                return _FakeResp(
                    gzip.compress(json.dumps(body).encode("utf-8")),
                    200,
                    {"Content-Encoding": "gzip"},
                )

            if parsed.path == "/api/v1/library":
                step = lib_sync_stage["step"]
                if step == 1:
                    body = {
                        "full": True,
                        "cursor": "cur-100",
                        "tables": [
                            {"folder": "Attack from Mars (Bally 1995)", "vps_id": "S8s42gK5", "also": ["afm_alt_99"], "media": {}},
                            {"folder": "Old Removed Table (1990)", "vps_id": "old90", "media": {}},
                        ],
                    }
                    return _FakeResp(
                        gzip.compress(json.dumps(body).encode("utf-8")),
                        200,
                        {"Content-Encoding": "gzip", "ETag": '"cur-100"'},
                    )
                if step == 2:
                    assert qs.get("since") == ["cur-100"], qs
                    assert hdrs.get("if-none-match") == '"cur-100"', hdrs
                    raise urllib.error.HTTPError(url, 304, "Not Modified", _FakeHeaders({"ETag": '"cur-100"'}), None)
                if step == 3:
                    assert qs.get("since") == ["cur-100"], qs
                    assert hdrs.get("if-none-match") == '"cur-100"', hdrs
                    body = {
                        "full": False,
                        "cursor": "cur-101",
                        "tables": [
                            {"folder": "Medieval Madness (Williams 1997)", "vps_id": "mm1997", "also": ["mm_alias_2"], "media": {}},
                        ],
                        "removed": ["Old Removed Table (1990)"],
                    }
                    return _FakeResp(
                        gzip.compress(json.dumps(body).encode("utf-8")),
                        200,
                        {"Content-Encoding": "gzip", "ETag": '"cur-101"'},
                    )
            raise AssertionError(f"Unexpected URL in 47b mock: {url}")

        opener_47b = _FakeOpener(_fake_api_47b)
        with mock.patch("urllib.request.build_opener", return_value=opener_47b):
            me_ok = verify_vpxmedia_api_key(vxm_valid_key)
            assert me_ok["ok"] is True and me_ok["verified"] is True, me_ok
            assert me_ok["user"] == "cab_owner" and me_ok["spec_version"] == "2.4", me_ok
            assert me_ok["standard_types"] == ["Wheel", "Logo", "Topper"], me_ok
            assert me_ok["subtags"] == [{"id": "vpw", "name": "VPW"}], me_ok
            assert opener_47b.calls[0]["headers"].get("authorization") == f"Bearer {vxm_valid_key}"
            assert "gzip" in opener_47b.calls[0]["headers"].get("accept-encoding", "")

            try:
                verify_vpxmedia_api_key(vxm_bad_key)
                raise AssertionError("Expected ValueError on HTTP 401 from /me")
            except ValueError as exc:
                assert vxm_bad_key not in str(exc), f"401 error leaked key: {exc}"

            srch_vps = search_vpxmedia(vxm_valid_key, vps_id="S8s42gK5", media_types=["Wheel", "Logo", "Wheel"])
            assert len(srch_vps["tables"]) == 1 and srch_vps["more"] is False, srch_vps
            srch_q = search_vpxmedia(vxm_valid_key, query="medieval")
            assert srch_q["tables"][0]["vps_id"] == "mm1997" and srch_q["more"] is True, srch_q

            lib_sync_stage["step"] = 1
            sync1 = sync_vpxmedia_library_cache(vxm_valid_key, vxm_cache_root)
            assert sync1["ok"] is True and sync1["not_modified"] is False and sync1["full"] is True, sync1
            assert sync1["table_count"] == 2 and sync1["cursor"] == "cur-100", sync1
            cache_file_47b = vpxmedia_library_cache_path(vxm_cache_root)
            assert cache_file_47b.is_file()
            cache_txt_47b = cache_file_47b.read_text(encoding="utf-8")
            assert vxm_valid_key not in cache_txt_47b, "API key must never be stored in library cache"

            lib_sync_stage["step"] = 2
            sync2 = sync_vpxmedia_library_cache(vxm_valid_key, vxm_cache_root)
            assert sync2["ok"] is True and sync2["not_modified"] is True and sync2["table_count"] == 2, sync2

            lib_sync_stage["step"] = 3
            sync3 = sync_vpxmedia_library_cache(vxm_valid_key, vxm_cache_root)
            assert sync3["ok"] is True and sync3["not_modified"] is False and sync3["full"] is False, sync3
            assert sync3["updated_count"] == 1 and sync3["removed_count"] == 1, sync3
            assert sync3["table_count"] == 2, sync3
            assert "Old Removed Table (1990)" not in sync3["cache"]["tables_by_folder"]
            assert "Medieval Madness (Williams 1997)" in sync3["cache"]["tables_by_folder"]

            idx_47b = index_library_by_vps_id(load_vpxmedia_library_cache(vxm_cache_root))
            assert idx_47b["s8s42gk5"]["folder"] == "Attack from Mars (Bally 1995)"
            assert idx_47b["afm_alt_99"]["folder"] == "Attack from Mars (Bally 1995)"
            assert idx_47b["mm_alias_2"]["folder"] == "Medieval Madness (Williams 1997)"

        # 47c. Safe install, SHA-1/size verification, host/path safety, convert-once + Popper hardlink + Media Sync in_sync
        vxm_47c_root = u_root / "vxm_47c"
        vxm_47c_dest = vxm_47c_root / "VP109" / "Tables"
        vxm_47c_pop_media = vxm_47c_root / "POPMedia" / "Visual Pinball X"
        for sub in ("Wheel", "Topper", "Logo"):
            (vxm_47c_pop_media / sub).mkdir(parents=True, exist_ok=True)
        afm_folder_47c = "Attack from Mars (Bally 1995)"
        afm_vpx_stem_47c = "Attack from Mars v1.2"
        afm_tbl_47c = vxm_47c_dest / afm_folder_47c
        (afm_tbl_47c / "medias").mkdir(parents=True, exist_ok=True)
        (afm_tbl_47c / f"{afm_vpx_stem_47c}.vpx").write_bytes(b"VPX-47C")
        (afm_tbl_47c / "medias" / f"(Wheel) {afm_folder_47c}.png").write_bytes(b"old-wheel-medias")
        (vxm_47c_pop_media / "Wheel" / f"{afm_vpx_stem_47c}.png").write_bytes(b"old-wheel-popper")

        webp_wheel_bytes = b"RIFF0000WEBPVP8 wheel-bytes-47c"
        webp_wheel_sha1 = hashlib.sha1(webp_wheel_bytes).hexdigest()
        png_conv_bytes = b"\x89PNG\r\n\x1a\nconverted-wheel-47c"
        png_conv_sha1 = hashlib.sha1(png_conv_bytes).hexdigest()

        webm_wheel_bytes = b"\x1aE\xdf\xa3webm-wheel-bytes-47c"
        webm_wheel_sha1 = hashlib.sha1(webm_wheel_bytes).hexdigest()
        apng_conv_bytes = b"\x89PNG\r\n\x1a\nconverted-apng-47c"

        webm_topper_bytes = b"\x1aE\xdf\xa3webm-topper-bytes-47c"
        webm_topper_sha1 = hashlib.sha1(webm_topper_bytes).hexdigest()
        mp4_conv_bytes = b"\x00\x00\x00\x18ftypmp42converted-topper-47c"

        fake_ffmpeg_47c = vxm_47c_root / "ffmpeg"
        fake_ffmpeg_47c.write_text("#!/bin/sh\n", encoding="utf-8")

        media_blobs_47c = {
            "/media/afm_wheel.webp": webp_wheel_bytes,
            "/media/afm_wheel_anim.webm": webm_wheel_bytes,
            "/media/afm_topper.webm": webm_topper_bytes,
            "/media/tampered.webp": b"tampered-payload",
        }

        def _fake_47c_http(url: str, hdrs: dict[str, str]) -> _FakeResp:
            parsed = urllib.parse.urlsplit(url)
            if parsed.path in media_blobs_47c:
                assert "authorization" not in hdrs, f"Public media download must NOT send Authorization: {hdrs}"
                return _FakeResp(media_blobs_47c[parsed.path], 200, {})
            if parsed.path == "/api/v1/media":
                body = {
                    "tables": [
                        {
                            "folder": afm_folder_47c,
                            "vps_id": "S8s42gK5",
                            "media": {
                                "Wheel": [
                                    {
                                        "name": "afm_wheel.webp",
                                        "url": f"{VPXMEDIA_BASE_URL}/media/afm_wheel.webp",
                                        "sha1": webp_wheel_sha1,
                                        "size": len(webp_wheel_bytes),
                                        "main": True,
                                        "tags": [],
                                    }
                                ]
                            },
                        }
                    ],
                    "more": False,
                }
                return _FakeResp(json.dumps(body).encode("utf-8"), 200, {})
            raise AssertionError(f"Unexpected URL in 47c: {url}")

        ffmpeg_cmds_47c: list[list[str]] = []

        def _fake_ffmpeg_run_47c(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
            ffmpeg_cmds_47c.append(list(cmd))
            out_path = Path(cmd[-1])
            out_suffix = out_path.suffix.casefold()
            if out_suffix == ".png":
                out_path.write_bytes(png_conv_bytes)
            elif out_suffix == ".apng":
                out_path.write_bytes(apng_conv_bytes)
            elif out_suffix == ".mp4":
                out_path.write_bytes(mp4_conv_bytes)
            else:
                raise AssertionError(f"Unexpected ffmpeg target suffix: {out_path}")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        opener_47c = _FakeOpener(_fake_47c_http)
        with mock.patch("urllib.request.build_opener", return_value=opener_47c), mock.patch(
            "vpx109_migrator.vpxmedia.subprocess.run", side_effect=_fake_ffmpeg_run_47c
        ):
            # Tampered SHA-1 fails cleanly and deletes temporary .part file
            try:
                install_vpxmedia_item(
                    vxm_47c_dest,
                    afm_folder_47c,
                    "Wheel",
                    f"{VPXMEDIA_BASE_URL}/media/tampered.webp",
                    size=len(b"tampered-payload"),
                    sha1="0" * 40,
                    source_name="tampered.webp",
                )
                raise AssertionError("Expected ValueError on tampered SHA-1")
            except ValueError as exc:
                assert "SHA-1" in str(exc), exc
            assert not list((afm_tbl_47c / "medias").glob(".vpxmedia-*.part"))
            assert (afm_tbl_47c / "medias" / f"(Wheel) {afm_folder_47c}.png").read_bytes() == b"old-wheel-medias"

            # Mismatched host URL rejected before writing anything
            try:
                install_vpxmedia_item(
                    vxm_47c_dest,
                    afm_folder_47c,
                    "Wheel",
                    "https://evil.example.com/media/afm_wheel.webp",
                    source_name="afm_wheel.webp",
                )
                raise AssertionError("Expected ValueError on mismatched host URL")
            except ValueError as exc:
                assert "origin" in str(exc).casefold(), exc

            # Path traversal rejected before writing anything
            for bad_folder in ("../evil", "sub/folder", ".hidden"):
                try:
                    install_vpxmedia_item(
                        vxm_47c_dest,
                        bad_folder,
                        "Wheel",
                        f"{VPXMEDIA_BASE_URL}/media/afm_wheel.webp",
                        source_name="afm_wheel.webp",
                    )
                    raise AssertionError(f"Expected ValueError for unsafe folder_name: {bad_folder!r}")
                except ValueError:
                    pass

            # Install .webp Wheel -> converted to .png, backed up old files, hardlinked to Popper, manifest recorded
            res_webp = install_vpxmedia_item(
                vxm_47c_dest,
                afm_folder_47c,
                "Wheel",
                f"{VPXMEDIA_BASE_URL}/media/afm_wheel.webp",
                size=len(webp_wheel_bytes),
                sha1=webp_wheel_sha1,
                source_name="afm_wheel.webp",
                convert_for_popper=True,
                mirror_to_popper=True,
                hardlink_media=True,
                popper_media=vxm_47c_pop_media,
                ffmpeg_path=fake_ffmpeg_47c,
            )
            assert res_webp["ok"] is True and res_webp["converted"] is True, res_webp
            assert res_webp["converted_from"] == ".webp", res_webp
            assert res_webp["mirrored_popper"] is True and res_webp["hardlinked"] is True, res_webp
            assert res_webp["filename"] == f"(Wheel) {afm_folder_47c}.png", res_webp
            assert res_webp["vpinplay_sha1"] == webp_wheel_sha1
            assert res_webp["local_sha1"] == png_conv_sha1
            assert len(res_webp["backed_up"]) == 2, res_webp

            installed_vpx_wheel = afm_tbl_47c / "medias" / f"(Wheel) {afm_folder_47c}.png"
            installed_pop_wheel = vxm_47c_pop_media / "Wheel" / f"{afm_vpx_stem_47c}.png"
            assert installed_vpx_wheel.read_bytes() == png_conv_bytes
            assert installed_pop_wheel.read_bytes() == png_conv_bytes
            assert installed_vpx_wheel.stat().st_ino == installed_pop_wheel.stat().st_ino
            assert not list((afm_tbl_47c / "medias").glob(".vpxmedia-*"))

            manifest_47c = load_vpxmedia_installed_manifest(vxm_47c_dest)
            wheel_rec = manifest_47c["tables"][afm_folder_47c.casefold()]["wheel"]
            assert wheel_rec["vpinplay_sha1"] == webp_wheel_sha1
            assert wheel_rec["local_sha1"] == png_conv_sha1
            assert wheel_rec["converted_from"] == ".webp"

            # Remote .webp choice is annotated installed=True via manifest even though local file is .png
            choices_47c = get_table_vpxmedia_choices(
                "vxm_key_47c", vxm_47c_dest, afm_folder_47c, vps_id="S8s42gK5"
            )
            remote_wheel_item = choices_47c["tables"][0]["media"]["Wheel"][0]
            assert remote_wheel_item["installed"] is True, remote_wheel_item

            # Media Sync sees the hardlinked medias/(Wheel) and POPMedia/Wheel/<vpx_stem>.png as in_sync
            ms_plan_47c = plan_two_way_media_sync(
                vxm_47c_dest,
                vxm_47c_pop_media,
                table_entries=[
                    {
                        "folder_name": afm_folder_47c,
                        "stem": afm_vpx_stem_47c,
                        "table_dir": afm_tbl_47c,
                        "popper_game_name": afm_vpx_stem_47c,
                    }
                ],
                hardlink_media=True,
                _allow_posix_hardlink=True,
            )
            wheel_sync_items = [it for it in ms_plan_47c.items if it.slot == "wheel"]
            assert len(wheel_sync_items) == 1, wheel_sync_items
            assert wheel_sync_items[0].action == "in_sync", wheel_sync_items[0]
            assert ms_plan_47c.conflict_count == 0, ms_plan_47c.items

            # .webm Wheel -> .apng and .webm Topper -> .mp4 conversion target extensions
            res_apng = install_vpxmedia_item(
                vxm_47c_dest,
                afm_folder_47c,
                "Wheel",
                f"{VPXMEDIA_BASE_URL}/media/afm_wheel_anim.webm",
                size=len(webm_wheel_bytes),
                sha1=webm_wheel_sha1,
                source_name="afm_wheel_anim.webm",
                convert_for_popper=True,
                mirror_to_popper=True,
                hardlink_media=True,
                popper_media=vxm_47c_pop_media,
                ffmpeg_path=fake_ffmpeg_47c,
            )
            assert res_apng["converted"] is True and res_apng["converted_from"] == ".webm", res_apng
            assert res_apng["filename"].endswith(".apng"), res_apng
            assert Path(res_apng["popper_path"]).name == f"{afm_vpx_stem_47c}.apng", res_apng
            assert "-f" in ffmpeg_cmds_47c[-1] and "apng" in ffmpeg_cmds_47c[-1], ffmpeg_cmds_47c[-1]

            res_mp4 = install_vpxmedia_item(
                vxm_47c_dest,
                afm_folder_47c,
                "Topper",
                f"{VPXMEDIA_BASE_URL}/media/afm_topper.webm",
                size=len(webm_topper_bytes),
                sha1=webm_topper_sha1,
                source_name="afm_topper.webm",
                convert_for_popper=True,
                mirror_to_popper=True,
                hardlink_media=True,
                popper_media=vxm_47c_pop_media,
                ffmpeg_path=fake_ffmpeg_47c,
            )
            assert res_mp4["converted"] is True and res_mp4["converted_from"] == ".webm", res_mp4
            assert res_mp4["filename"].endswith(".mp4"), res_mp4
            assert Path(res_mp4["popper_path"]).name == f"{afm_vpx_stem_47c}.mp4", res_mp4
            assert "libx264" in ffmpeg_cmds_47c[-1], ffmpeg_cmds_47c[-1]

        # 47d. pick_vpxmedia_file_for_policy & plan_vpxmedia_bulk_fill / execute_vpxmedia_bulk_fill
        f_static_main = {"name": "static.png", "main": True, "tags": []}
        f_anim_alt = {"name": "anim.webm", "main": False, "tags": ["animated"]}
        assert pick_vpxmedia_file_for_policy([f_static_main, f_anim_alt], "any") == f_static_main
        assert pick_vpxmedia_file_for_policy([f_anim_alt, f_static_main], "prefer_static") == f_static_main
        assert pick_vpxmedia_file_for_policy([f_static_main, f_anim_alt], "prefer_animated") == f_anim_alt
        assert pick_vpxmedia_file_for_policy([f_static_main, f_anim_alt], "only_static") == f_static_main
        assert pick_vpxmedia_file_for_policy([f_static_main, f_anim_alt], "only_animated") == f_anim_alt
        assert pick_vpxmedia_file_for_policy([f_anim_alt], "only_static") is None
        assert pick_vpxmedia_file_for_policy([f_static_main], "only_animated") is None
        assert pick_vpxmedia_file_for_policy([f_anim_alt], "prefer_static") == f_anim_alt
        assert pick_vpxmedia_file_for_policy([f_static_main], "prefer_animated") == f_static_main

        vxm_47d_root = u_root / "vxm_47d"
        vxm_47d_dest = vxm_47d_root / "VP109" / "Tables"
        vxm_47d_pop_media = vxm_47d_root / "POPMedia" / "Visual Pinball X"
        (vxm_47d_pop_media / "Wheel").mkdir(parents=True, exist_ok=True)

        # Table A: missing Wheel (matched via `also` alias) + custom user Logo (must be untouched)
        tbl_a = "Table Alpha (Bally 1995)"
        (vxm_47d_dest / tbl_a / "medias").mkdir(parents=True, exist_ok=True)
        (vxm_47d_dest / tbl_a / "Table Alpha v1.vpx").write_bytes(b"VPX-A")
        (vxm_47d_dest / tbl_a / "medias" / f"(Logo) {tbl_a}.png").write_bytes(b"user-custom-logo")

        # Table B: previously VPinPlay-synced Wheel whose upstream SHA-1 changed
        tbl_b = "Table Beta (Williams 1996)"
        (vxm_47d_dest / tbl_b / "medias").mkdir(parents=True, exist_ok=True)
        (vxm_47d_dest / tbl_b / "Table Beta v1.vpx").write_bytes(b"VPX-B")
        old_b_bytes = b"old-beta-wheel-installed"
        old_b_sha1 = hashlib.sha1(old_b_bytes).hexdigest()
        (vxm_47d_dest / tbl_b / "medias" / f"(Wheel) {tbl_b}.png").write_bytes(old_b_bytes)

        # Table C: already installed matching Wheel -> skipped_existing
        tbl_c = "Table Gamma (Stern 2020)"
        (vxm_47d_dest / tbl_c / "medias").mkdir(parents=True, exist_ok=True)
        (vxm_47d_dest / tbl_c / "Table Gamma v1.vpx").write_bytes(b"VPX-C")
        gamma_bytes = b"\x89PNG\r\n\x1a\ngamma-wheel"
        gamma_sha1 = hashlib.sha1(gamma_bytes).hexdigest()
        (vxm_47d_dest / tbl_c / "medias" / f"(Wheel) {tbl_c}.png").write_bytes(gamma_bytes)

        save_vpxmedia_installed_manifest(
            vxm_47d_dest,
            {
                "version": 1,
                "tables": {
                    tbl_b.casefold(): {
                        "wheel": {
                            "vpinplay_sha1": "1" * 40,
                            "local_sha1": old_b_sha1,
                            "filename": f"(Wheel) {tbl_b}.png",
                            "popper_path": "",
                            "source_name": "beta_v1.png",
                            "converted_from": "",
                            "installed_at": "2026-12-01T00:00:00Z",
                        }
                    }
                },
            },
        )

        alpha_wheel_bytes = b"\x89PNG\r\n\x1a\nalpha-wheel-47d"
        alpha_wheel_sha1 = hashlib.sha1(alpha_wheel_bytes).hexdigest()
        alpha_logo_bytes = b"\x89PNG\r\n\x1a\nalpha-logo-remote"
        alpha_logo_sha1 = hashlib.sha1(alpha_logo_bytes).hexdigest()
        beta_new_bytes = b"\x89PNG\r\n\x1a\nbeta-wheel-v2-47d"
        beta_new_sha1 = hashlib.sha1(beta_new_bytes).hexdigest()

        lib_cache_47d = {
            "version": 1,
            "cursor": "cur-47d",
            "etag": '"cur-47d"',
            "updated_at": "2026-12-30T00:00:00Z",
            "tables_by_folder": {
                "Table Alpha": {
                    "folder": "Table Alpha",
                    "vps_id": "alpha_primary",
                    "also": ["alpha_alias"],
                    "media": {
                        "Wheel": [
                            {
                                "name": "alpha_wheel.png",
                                "url": f"{VPXMEDIA_BASE_URL}/media/alpha_wheel.png",
                                "sha1": alpha_wheel_sha1,
                                "size": len(alpha_wheel_bytes),
                                "main": True,
                                "tags": [],
                            }
                        ],
                        "Logo": [
                            {
                                "name": "alpha_logo.png",
                                "url": f"{VPXMEDIA_BASE_URL}/media/alpha_logo.png",
                                "sha1": alpha_logo_sha1,
                                "size": len(alpha_logo_bytes),
                                "main": True,
                                "tags": [],
                            }
                        ],
                    },
                },
                "Table Beta": {
                    "folder": "Table Beta",
                    "vps_id": "beta_vps",
                    "also": [],
                    "media": {
                        "Wheel": [
                            {
                                "name": "beta_wheel_v2.png",
                                "url": f"{VPXMEDIA_BASE_URL}/media/beta_wheel_v2.png",
                                "sha1": beta_new_sha1,
                                "size": len(beta_new_bytes),
                                "main": True,
                                "tags": [],
                            }
                        ]
                    },
                },
                "Table Gamma": {
                    "folder": "Table Gamma",
                    "vps_id": "gamma_vps",
                    "also": [],
                    "media": {
                        "Wheel": [
                            {
                                "name": "gamma_wheel.png",
                                "url": f"{VPXMEDIA_BASE_URL}/media/gamma_wheel.png",
                                "sha1": gamma_sha1,
                                "size": len(gamma_bytes),
                                "main": True,
                                "tags": [],
                            }
                        ]
                    },
                },
            },
        }
        tables_47d = [
            {"folder_name": tbl_a, "vps_id": "alpha_alias", "vpx_name": "Table Alpha v1.vpx", "title": "Table Alpha"},
            {"folder_name": tbl_b, "vps_id": "beta_vps", "vpx_name": "Table Beta v1.vpx", "title": "Table Beta"},
            {"folder_name": tbl_c, "vps_id": "gamma_vps", "vpx_name": "Table Gamma v1.vpx", "title": "Table Gamma"},
            {"folder_name": "Unlinked Table", "vps_id": "", "vpx_name": "", "title": "Unlinked"},
        ]

        plan_no_upd = plan_vpxmedia_bulk_fill(
            vxm_47d_dest,
            lib_cache_47d,
            tables_47d,
            media_types=["Wheel", "Logo"],
            animated_policy="any",
            update_previously_synced=False,
            popper_media=vxm_47d_pop_media,
        )
        assert plan_no_upd["summary"]["tables_matched"] == 3, plan_no_upd["summary"]
        assert plan_no_upd["summary"]["tables_unlinked"] == 1, plan_no_upd["summary"]
        assert plan_no_upd["summary"]["add_count"] == 1, plan_no_upd["summary"]
        assert plan_no_upd["summary"]["update_count"] == 0, plan_no_upd["summary"]
        assert plan_no_upd["summary"]["skipped_existing"] == 1, plan_no_upd["summary"]
        assert plan_no_upd["summary"]["skipped_custom"] == 2, plan_no_upd["summary"]

        plan_with_upd = plan_vpxmedia_bulk_fill(
            vxm_47d_dest,
            lib_cache_47d,
            tables_47d,
            media_types=["Wheel", "Logo"],
            animated_policy="any",
            update_previously_synced=True,
            popper_media=vxm_47d_pop_media,
        )
        assert plan_with_upd["summary"]["add_count"] == 1, plan_with_upd["summary"]
        assert plan_with_upd["summary"]["update_count"] == 1, plan_with_upd["summary"]
        assert plan_with_upd["summary"]["skipped_existing"] == 1, plan_with_upd["summary"]
        assert plan_with_upd["summary"]["skipped_custom"] == 1, plan_with_upd["summary"]

        blobs_47d = {
            "/media/alpha_wheel.png": alpha_wheel_bytes,
            "/media/beta_wheel_v2.png": beta_new_bytes,
        }
        opener_47d = _FakeOpener(
            lambda url, _hdrs: _FakeResp(blobs_47d[urllib.parse.urlsplit(url).path], 200, {})
        )
        with mock.patch("urllib.request.build_opener", return_value=opener_47d):
            exec_47d = execute_vpxmedia_bulk_fill(
                vxm_47d_dest,
                plan_with_upd["items"],
                mirror_to_popper=True,
                convert_for_popper=False,
                hardlink_media=True,
                popper_media=vxm_47d_pop_media,
            )
        assert exec_47d["installed"] == 2 and exec_47d["failed"] == 0, exec_47d
        assert exec_47d["mirrored_popper"] == 2, exec_47d
        assert (vxm_47d_dest / tbl_a / "medias" / f"(Wheel) {tbl_a}.png").read_bytes() == alpha_wheel_bytes
        assert (vxm_47d_pop_media / "Wheel" / "Table Alpha v1.png").read_bytes() == alpha_wheel_bytes
        assert (vxm_47d_dest / tbl_b / "medias" / f"(Wheel) {tbl_b}.png").read_bytes() == beta_new_bytes
        assert (vxm_47d_pop_media / "Wheel" / "Table Beta v1.png").read_bytes() == beta_new_bytes
        assert (vxm_47d_dest / tbl_a / "medias" / f"(Logo) {tbl_a}.png").read_bytes() == b"user-custom-logo"

        # 48. VPMU / large ROM zip detection (never extract multi-GB VPMU ROMs)
        vpmu_rom_root = u_root / "vpmu_rom_stage"
        vpmu_rom_root.mkdir(parents=True)
        # 48a. Long ROM stem (>16 chars, with dots/hyphens)
        long_rom_zip = vpmu_rom_root / "godzilla_pro_1_13_0.zip"
        with zipfile.ZipFile(long_rom_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("u1.bin", b"rom-payload")
        # 48b. VPMU disk-image ROM zip (even with spaces in filename & embedded .ini/.png)
        vpmu_img_zip = vpmu_rom_root / "Godzilla Pro Spike2 ROM.zip"
        with zipfile.ZipFile(vpmu_img_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("sdcard.img", b"fake-spike2-sdcard")
            zf.writestr("config.ini", b"[vpmu]\n")
            zf.writestr("splash.png", b"\x89PNG\r\n\x1a\n")
        # 48c. Single-stream compressed disk image (.img.gz)
        vpmu_img_gz = vpmu_rom_root / "spike2_game.img.gz"
        vpmu_img_gz.write_bytes(b"\x1f\x8b\x08\x00fake-gz")
        # 48d. Real table archive (contains .vpx alongside .bin) must STILL extract
        real_tbl_zip = vpmu_rom_root / "table_pack_v1.zip"
        with zipfile.ZipFile(real_tbl_zip, "w") as zf:
            zf.writestr("SampleTable.vpx", b"VPX-DATA")
            zf.writestr("extra.bin", b"helper")

        vpmu_stage_dir = vpmu_rom_root / "staging"
        vpmu_items, vpmu_warns = classify_staged_paths(
            [long_rom_zip, vpmu_img_zip, vpmu_img_gz, real_tbl_zip],
            staging_root=vpmu_stage_dir,
        )
        assert not vpmu_warns, vpmu_warns
        by_name_48 = {it.display_name: it for it in vpmu_items}
        assert by_name_48["godzilla_pro_1_13_0.zip"].kind == "rom", by_name_48
        assert by_name_48["godzilla_pro_1_13_0.zip"].source_path == long_rom_zip
        assert by_name_48["Godzilla Pro Spike2 ROM.zip"].kind == "rom", by_name_48
        assert by_name_48["Godzilla Pro Spike2 ROM.zip"].source_path == vpmu_img_zip
        assert by_name_48["spike2_game.img.gz"].kind == "rom", by_name_48
        assert by_name_48["SampleTable.vpx"].kind == "vpx", by_name_48
        # Verify the VPMU ROM zips were never extracted into staging_dir
        extracted_names_48 = {p.name for p in vpmu_stage_dir.rglob("*") if p.is_file()}
        assert "sdcard.img" not in extracted_names_48 and "u1.bin" not in extracted_names_48, extracted_names_48
        assert "SampleTable.vpx" in extracted_names_48, extracted_names_48

        # 49. Smart Popper DB backups: dedicated subfolder, legacy root sweep, cooldown/dedup, and GFS-lite retention
        bak_root = u_root / "popper_smart_backups"
        bak_root.mkdir(parents=True)
        bak_db = bak_root / "PUPDatabase.db"
        bconn = sqlite3.connect(str(bak_db))
        try:
            bconn.execute("CREATE TABLE T (id INTEGER PRIMARY KEY, val TEXT)")
            bconn.execute("INSERT INTO T (val) VALUES ('v1')")
            bconn.commit()
        finally:
            bconn.close()

        # Plant legacy root .bak-* clutter + unrelated manual backup that must never be touched
        from datetime import date as _date, timedelta as _td

        today_49 = _date.today()
        old_day_1 = (today_49 - _td(days=2)).strftime("%Y%m%d")
        old_day_2 = (today_49 - _td(days=5)).strftime("%Y%m%d")
        ancient_day = (today_49 - _td(days=20)).strftime("%Y%m%d")
        legacy_a = bak_root / f"PUPDatabase.db.bak-{old_day_1}-100000"
        legacy_b = bak_root / f"PUPDatabase.db.bak-{old_day_1}-120000"
        legacy_c = bak_root / f"PUPDatabase.db.bak-{old_day_2}-090000"
        legacy_ancient = bak_root / f"PUPDatabase.db.bak-{ancient_day}-080000"
        manual_keep = bak_root / "PUPDatabase.db.manual"
        for idx_l, lp in enumerate((legacy_a, legacy_b, legacy_c, legacy_ancient)):
            lp.write_bytes(f"legacy-{idx_l}".encode("utf-8"))
            os.utime(lp, (time.time() - 86400 * 2, time.time() - 86400 * 2))
        manual_keep.write_bytes(b"manual-keep")

        # 49a. First backup sweeps legacy root files into _vpx109_db_backups/ and creates fresh backup
        b1 = backup_popper_db(bak_db)
        bdir = bak_root / POPPER_BACKUP_DIRNAME
        assert b1.parent == bdir and b1.is_file(), b1
        assert manual_keep.is_file(), "Unrelated manual backup must stay untouched"
        assert not any(p.name.startswith("PUPDatabase.db.bak-") for p in bak_root.iterdir())
        # Legacy ancient (20 days old) fits in keep_recent=5 while only 5 total exist
        assert len(list(bdir.glob("PUPDatabase.db.bak-*"))) == 5

        # 49b. Content dedup: even with force=True, identical DB bytes reuse b1
        b1_dup = backup_popper_db(bak_db, force=True)
        assert b1_dup == b1, (b1_dup, b1)

        # Modify DB -> routine write (force=False) within 15-min cooldown reuses b1
        bconn = sqlite3.connect(str(bak_db))
        try:
            bconn.execute("INSERT INTO T (val) VALUES ('v2')")
            bconn.commit()
        finally:
            bconn.close()
        b_coalesced = backup_popper_db(bak_db, force=False, cooldown_seconds=900)
        assert b_coalesced == b1, (b_coalesced, b1)

        # 49c. Destructive op (force=True) creates a new snapshot when DB changed, and triggers pruning
        b2 = backup_popper_db(bak_db, force=True)
        assert b2 != b1 and b2.parent == bdir and b2.is_file(), (b2, b1)
        # Create 4 more distinct forced backups so recent=5 pushes old_day_1 (2 copies), old_day_2, and ancient_day past top-5
        for n_ver in range(3, 7):
            bconn = sqlite3.connect(str(bak_db))
            try:
                bconn.execute("INSERT INTO T (val) VALUES (?)", (f"v{n_ver}",))
                bconn.commit()
            finally:
                bconn.close()
            backup_popper_db(bak_db, force=True)

        kept_names = {p.name for p in bdir.glob("PUPDatabase.db.bak-*")}
        # Ancient 20-day-old backup pruned; older duplicate on old_day_1 pruned; newest daily on old_day_1 & old_day_2 kept!
        assert legacy_ancient.name not in kept_names, kept_names
        assert legacy_a.name not in kept_names, kept_names
        assert legacy_b.name in kept_names, kept_names
        assert legacy_c.name in kept_names, kept_names
        # 5 recent (today) + 2 distinct prior days within 7 days = 7 total
        assert len(kept_names) == 7, kept_names

    print("self-test passed")
    return 0
