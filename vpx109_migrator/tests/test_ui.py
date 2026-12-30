"""End-to-end API and static asset self-tests for the vpx109_migrator Web UI."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import vpx109_migrator as core
from ..ui.helpers import _default_options
from ..ui.server import make_handler
from ..ui.state import MigratorAppState

def run_ui_self_test() -> int:
    """End-to-end API test for the Local Web UI using a temporary synthetic cabinet."""

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vpx_dir = root / "Visual Pinball"
        tables_dir = vpx_dir / "Tables"
        roms_dir = vpx_dir / "VPinMAME" / "roms"
        dest_dir = root / "VisualPinball109" / "Tables"
        tables_dir.mkdir(parents=True)
        roms_dir.mkdir(parents=True)

        script = 'Const cGameName = "afm_113b"\nExecuteGlobal GetTextFile("wpc.vbs")\n'
        vpx_bytes = core.build_compound_file({"GameStg": {"GameData": script.encode("cp1252")}})
        (tables_dir / "Attack from Mars (Bally 1995).vpx").write_bytes(vpx_bytes)
        (tables_dir / "Attack from Mars (Bally 1995).directb2s").write_text(
            "<DirectB2SData></DirectB2SData>", encoding="utf-8"
        )
        (roms_dir / "afm_113b.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)

        script2 = 'Const cGameName = "mm_109c"\nExecuteGlobal GetTextFile("wpc.vbs")\n'
        vpx2 = core.build_compound_file({"GameStg": {"GameData": script2.encode("cp1252")}})
        (tables_dir / "Medieval Madness (Williams 1997).vpx").write_bytes(vpx2)
        (tables_dir / "Medieval Madness (Williams 1997).directb2s").write_text(
            "<DirectB2SData></DirectB2SData>", encoding="utf-8"
        )
        (roms_dir / "mm_109c.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)

        # Synthetic PinUP Popper DB for testing Popper 10.9 import + retire + restore endpoints
        popper_dir = root / "PinUPSystem"
        pop_media = popper_dir / "POPMedia" / "Visual Pinball X"
        pop_media.mkdir(parents=True)
        popper_db = popper_dir / "PUPDatabase.db"
        pconn = sqlite3.connect(str(popper_db))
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
                    DesignedBy TEXT, CUSTOM2 TEXT, TAGS TEXT,
                    ROM TEXT, VISIBLE INTEGER, ALTEXE TEXT, DateAdded TEXT, DateUpdated TEXT,
                    DateFileUpdated TEXT, WEBGameID TEXT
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
                """
            )
            pconn.execute(
                "INSERT INTO Emulators (EMUID, EmuName, DirGames, DirMedia, EmuLaunchDir, GamesExt, Visible, KeepDisplays) "
                "VALUES (1, 'Visual Pinball X', ?, ?, ?, 'vpx', 1, '0,1,5')",
                (str(tables_dir), str(pop_media), str(vpx_dir)),
            )
            pconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, ROM, VISIBLE) "
                "VALUES (100, 1, 'AFM', 'Attack from Mars (Bally 1995).vpx', 'Attack from Mars', 'afm_113b', 1)"
            )
            pconn.execute(
                "INSERT INTO Games (GameID, EMUID, GameName, GameFileName, GameDisplay, ROM, VISIBLE) "
                "VALUES (101, 1, 'MM', 'Medieval Madness (Williams 1997).vpx', 'Medieval Madness', 'mm_109c', 1)"
            )
            pconn.execute(
                "INSERT INTO GamesStats (GameID, LastPlayed, NumberPlays, TimePlayedSecs) "
                "VALUES (100, '2026-01-12 20:00:00', 4, 900)"
            )
            pconn.commit()
        finally:
            pconn.close()

        # Seed a pre-existing report from a prior session to verify timestamp archiving (never clobbered)
        dest_dir.parent.mkdir(parents=True, exist_ok=True)
        (dest_dir.parent / "migration_report.html").write_text("prior-session-html", encoding="utf-8")

        state = MigratorAppState(scan_root=root, no_config=True)
        server_holder: list[ThreadingHTTPServer] = []
        httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(state, lambda: server_holder[0].shutdown()),
        )
        server_holder.append(httpd)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            # 1. HTML loads and embeds CSRF token
            with urllib.request.urlopen(base + "/") as resp:
                page = resp.read().decode("utf-8")
                assert "VPX 10.9 Cabinet Migrator" in page
                assert state.csrf_token in page
                assert "/static/app.css" in page and "/static/app.js" in page
            with urllib.request.urlopen(base + "/static/app.css") as resp:
                assert resp.headers.get("Content-Type", "").startswith("text/css")
                assert "--bg:" in resp.read().decode("utf-8")
            with urllib.request.urlopen(base + "/static/app.js") as resp:
                assert "javascript" in resp.headers.get("Content-Type", "")
                assert "window.__VPX109_CSRF__" in resp.read().decode("utf-8")
            try:
                urllib.request.urlopen(base + "/static/../state.py")
                raise AssertionError("Expected 404 for static path traversal")
            except urllib.error.HTTPError as err:
                assert err.code == 404, err.code

            # 2. POST without CSRF must return 403
            bad_req = urllib.request.Request(
                base + "/api/discover", data=b"{}", method="POST",
                headers={"Content-Type": "application/json"},
            )
            try:
                urllib.request.urlopen(bad_req)
                raise AssertionError("Expected 403 without CSRF token")
            except urllib.error.HTTPError as err:
                assert err.code == 403, err.code

            def post_json(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
                req = urllib.request.Request(
                    base + endpoint,
                    data=json.dumps(payload).encode("utf-8"),
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "X-CSRF-Token": state.csrf_token,
                    },
                )
                with urllib.request.urlopen(req) as r:
                    return json.loads(r.read().decode("utf-8"))

            # 2b. Verify GET /api/state exposes media_hardlink_issue and options["hardlink_media"]
            with urllib.request.urlopen(base + "/api/state") as r:
                init_st = json.loads(r.read().decode("utf-8"))
            assert "media_hardlink_issue" in init_st, init_st
            assert init_st["options"].get("hardlink_media") is False, init_st["options"]

            # 3. Discover cabinet under temp root (and auto-suggest sibling destination)
            disc = post_json("/api/discover", {"scan_root": str(root)})
            assert Path(disc["paths"]["source_tables"]) == tables_dir
            assert Path(disc["paths"]["source_roms"]) == roms_dir
            assert Path(disc["paths"]["dest_tables"]) == root.resolve().parent / "VisualPinball109" / "Tables"

            # 4. Save & reload config (including new fulldmd_mode & migrate_dmd_positions defaults + legacy generate_nix fallback)
            cfg_file = root / "ui_test.ini"
            paths = dict(disc["paths"])
            paths["dest_tables"] = str(dest_dir)
            opts = _default_options()
            assert opts["fulldmd_mode"] == "pup-video", opts
            assert opts["migrate_dmd_positions"] is True, opts
            opts["mode"] = "copy"
            saved = post_json(
                "/api/save-config",
                {"config_path": str(cfg_file), "paths": paths, "options": opts},
            )
            assert Path(saved["saved"]).is_file()
            # Reload saved config via API and via fresh MigratorAppState startup (regression check for lock deadlock)
            reloaded = post_json("/api/load-config", {"config_path": str(cfg_file)})
            assert Path(reloaded["paths"]["dest_tables"]) == dest_dir
            assert reloaded["options"]["fulldmd_mode"] == "pup-video"
            assert reloaded["options"]["migrate_dmd_positions"] is True
            fresh_state = MigratorAppState(config_path=cfg_file, no_config=False)
            assert Path(fresh_state.paths["dest_tables"]) == dest_dir
            assert fresh_state.options["fulldmd_mode"] == "pup-video"
            legacy_cfg = root / "legacy_nix.ini"
            legacy_cfg.write_text("[options]\nmode = copy\ngenerate_nix = true\n", encoding="utf-8")
            legacy_state = MigratorAppState(config_path=legacy_cfg, no_config=False)
            assert legacy_state.options["fulldmd_mode"] == "nix", legacy_state.options

            # 5. Scan cabinet and poll until complete
            post_json("/api/scan", {"paths": paths, "options": opts, "media_only": False})
            job_data: dict[str, Any] = {}
            for _ in range(50):
                with urllib.request.urlopen(base + "/api/job") as r:
                    job_data = json.loads(r.read().decode("utf-8"))
                if job_data["job"]["status"] != "running":
                    break
                time.sleep(0.05)
            assert job_data["job"]["status"] == "done", job_data
            assert len(job_data["tables"]) == 2
            assert job_data["tables"][0]["rom"] == "afm_113b"

            # 5b. Instant post-scan mode switching (hardlink -> copy) without rescanning
            hl = post_json("/api/set-mode", {"mode": "hardlink"})
            assert hl["scan_summary"]["mode_label"] == "hardlink"
            assert hl["tables"][0]["new_disk_bytes"] < hl["tables"][0]["size_bytes"]
            if sys.platform != "win32":
                assert hl["scan_summary"]["hardlink_issue"]
                try:
                    post_json("/api/execute", {"stems": ["Attack from Mars (Bally 1995)"]})
                    raise AssertionError("Expected 400 executing hardlink on non-Windows")
                except urllib.error.HTTPError as err:
                    assert err.code == 400, err.code
            cp = post_json("/api/set-mode", {"mode": "copy"})
            assert cp["scan_summary"]["mode_label"] == "copy"
            assert cp["tables"][0]["new_disk_bytes"] == cp["tables"][0]["size_bytes"]

            # 6. Built-in Cabinet Folder Browser API
            fs_res = post_json("/api/fs-list", {"path": str(tables_dir), "kind": "file"})
            assert Path(fs_res["current"]) == tables_dir.resolve()
            assert any(e["name"] == "Attack from Mars (Bally 1995).vpx" for e in fs_res["entries"])

            # 7. Export reports & download over HTTP (remote-friendly)
            exp = post_json("/api/export", {"stems": ["Attack from Mars (Bally 1995)"]})
            assert Path(exp["csv_path"]).is_file()
            assert Path(exp["html_path"]).is_file()
            with urllib.request.urlopen(base + "/api/report/html") as r:
                assert "VPX 10.9 Migration Report" in r.read().decode("utf-8")
            with urllib.request.urlopen(base + "/api/report/csv") as r:
                assert "Attack from Mars (Bally 1995)" in r.read().decode("utf-8")

            # 8. Execute Batch 1 (Attack from Mars) -> marks migrated, blocks re-execution, archives prior HTML
            post_json("/api/execute", {"stems": ["Attack from Mars (Bally 1995)"]})
            for _ in range(50):
                with urllib.request.urlopen(base + "/api/job") as r:
                    job_data = json.loads(r.read().decode("utf-8"))
                if job_data["job"]["status"] != "running":
                    break
                time.sleep(0.05)
            assert job_data["job"]["status"] == "done", job_data
            assert job_data["job"]["result"]["failed"] == 0
            assert (dest_dir / "Attack from Mars (Bally 1995)" / "pinmame" / "roms" / "afm_113b.zip").is_file()
            afm_row = next(t for t in job_data["tables"] if t["stem"] == "Attack from Mars (Bally 1995)")
            assert afm_row["migrated"] is True and afm_row["selected"] is False
            archived_htmls = list(dest_dir.parent.glob("migration_report_*.html"))
            assert len(archived_htmls) >= 1, "Prior report should be archived with timestamp"

            # Re-executing an already-migrated table must be rejected with 400
            try:
                post_json("/api/execute", {"stems": ["Attack from Mars (Bally 1995)"]})
                raise AssertionError("Expected 400 when re-executing already-migrated table")
            except urllib.error.HTTPError as err:
                assert err.code == 400, err.code

            # 8b. Execute Batch 2 (Medieval Madness) -> cumulative HTML report contains BOTH tables
            post_json("/api/execute", {"stems": ["Medieval Madness (Williams 1997)"]})
            for _ in range(50):
                with urllib.request.urlopen(base + "/api/job") as r:
                    job_data = json.loads(r.read().decode("utf-8"))
                if job_data["job"]["status"] != "running":
                    break
                time.sleep(0.05)
            assert job_data["job"]["status"] == "done", job_data
            with urllib.request.urlopen(base + "/api/report/html") as r:
                cum_html = r.read().decode("utf-8")
                assert "Attack from Mars (Bally 1995)" in cum_html
                assert "Medieval Madness (Williams 1997)" in cum_html

            # 8c. Fresh rescan with custom Step 2 options detects BOTH tables as migrated & persists last_options
            custom_opts = dict(opts, skip_menu_media=True, recursive=True)
            assert core.load_last_scan_options(dest_dir).get("mode") == "copy"
            post_json("/api/scan", {"paths": paths, "options": custom_opts, "media_only": False})
            for _ in range(50):
                with urllib.request.urlopen(base + "/api/job") as r:
                    job_data = json.loads(r.read().decode("utf-8"))
                if job_data["job"]["status"] != "running":
                    break
                time.sleep(0.05)
            assert job_data["job"]["status"] == "done", job_data
            assert all(t["migrated"] is True and t["selected"] is False for t in job_data["tables"]), job_data["tables"]
            saved_last = core.load_last_scan_options(dest_dir)
            assert saved_last.get("skip_menu_media") is True and saved_last.get("recursive") is True, saved_last
            resumed_state = MigratorAppState(scan_root=vpx_dir, no_config=True)
            assert Path(resumed_state.paths["dest_tables"]).resolve() == dest_dir.resolve()
            assert resumed_state.options["skip_menu_media"] is True and resumed_state.options["recursive"] is True
            resumed_hint = resumed_state._resume_hint()
            assert resumed_hint is not None and resumed_hint["last_options"]["skip_menu_media"] is True, resumed_hint

            # 8d. VPX 10.9 VPinballX.ini Health Check & Optional Fixer API
            test_vpx_ini = root / "VPinballX_test_ui.ini"
            test_vpx_ini.write_text(
                "[ScoreView]\nScoreViewOutput = 1\nScoreViewFullScreen = 1\nPriority.B2S = 30\n",
                encoding="utf-8",
            )
            chk_res = post_json("/api/check-vpx109-ini", {"ini_path": str(test_vpx_ini)})
            assert chk_res["vpx109_ini_check"]["exists"] is True
            assert chk_res["vpx109_ini_check"]["pending_tier1"] >= 2, chk_res
            fix_res = post_json(
                "/api/fix-vpx109-ini",
                {
                    "ini_path": str(test_vpx_ini),
                    "fix_ids": ["scoreview_priorities", "scoreview_windowed"],
                },
            )
            assert Path(fix_res["backup_path"]).is_file(), fix_res
            fixed_txt = test_vpx_ini.read_text(encoding="utf-8")
            assert "Priority.Nixie = 30" in fixed_txt and "ScoreViewFullScreen = 0" in fixed_txt

            # 8e. Staged transition API: Popper 10.9 import -> Verified status -> Retire -> Restore
            pop_prev = post_json(
                "/api/popper-add-109",
                {"dry_run": True, "copy_playlists": True, "clear_keep_displays": True},
            )
            assert pop_prev["will_create_emulator"] is True and pop_prev["to_add_count"] == 2, pop_prev
            assert pop_prev["clear_keep_displays"] is True, pop_prev
            pop_exec = post_json(
                "/api/popper-add-109",
                {"dry_run": False, "copy_playlists": True, "clear_keep_displays": True},
            )
            assert pop_exec["added_count"] == 2 and Path(pop_exec["backup_path"]).is_file(), pop_exec
            assert pop_exec["clear_keep_displays"] is True, pop_exec
            assert all(t["in_popper_109"] is True for t in pop_exec["tables"]), pop_exec["tables"]
            vconn = sqlite3.connect(str(popper_db))
            try:
                kd_108 = vconn.execute("SELECT KeepDisplays FROM Emulators WHERE EMUID = 1").fetchone()
                kd_109 = vconn.execute(
                    "SELECT KeepDisplays FROM Emulators WHERE EMUID = ?",
                    (pop_exec["emu109_id"],),
                ).fetchone()
                assert kd_108 is not None and kd_108[0] == "0,1,5", kd_108
                assert kd_109 is not None and (kd_109[0] or "") == "", kd_109
            finally:
                vconn.close()

            st_res = post_json(
                "/api/table-status",
                {
                    "stem": "Attack from Mars (Bally 1995)",
                    "status": "verified",
                    "note": "Tested on cab",
                },
            )
            assert st_res["scan_summary"]["transition"]["verified_count"] == 1, st_res

            ret_prev = post_json("/api/retire-plan", {"retire_popper_db": True, "merge_stats": True})
            assert len(ret_prev["eligible"]) == 1 and ret_prev["eligible"][0]["stem"] == "Attack from Mars (Bally 1995)", ret_prev
            ret_items = ret_prev["eligible"][0].get("items") or []
            assert len(ret_items) >= 2 and all(
                {"name", "rel", "kind", "size", "size_bytes", "is_dir"} <= set(it.keys())
                for it in ret_items
            ), ret_items
            assert any(it["rel"].endswith("Attack from Mars (Bally 1995).vpx") for it in ret_items), ret_items

            ret_exec = post_json("/api/retire-execute", {"retire_popper_db": True, "merge_stats": True})
            assert ret_exec["retired_count"] == 1 and ret_exec["popper_removed_count"] == 1, ret_exec
            assert not (tables_dir / "Attack from Mars (Bally 1995).vpx").exists()
            assert len(ret_exec["tables"]) == 1  # only Medieval Madness left in 10.8

            with urllib.request.urlopen(base + "/api/retired") as r:
                retired_list = json.loads(r.read().decode("utf-8"))
            assert len(retired_list["batches"]) == 1, retired_list
            batch_name = retired_list["batches"][0]["batch"]

            rest_res = post_json(
                "/api/retire-restore",
                {"batch": batch_name, "stem": "Attack from Mars (Bally 1995)"},
            )
            assert rest_res["restored"]["restored_files"] >= 2, rest_res
            assert (tables_dir / "Attack from Mars (Bally 1995).vpx").is_file()
            assert rest_res["batches"] == []

            # 8f. Manage 10.9 tab API: scan 10.9 directly, preview & apply FullDMD mode switch, sync media
            (dest_dir / "Attack from Mars (Bally 1995)" / "medias").mkdir(parents=True, exist_ok=True)
            (dest_dir / "Attack from Mars (Bally 1995)" / "medias" / "(ScoreView) Attack from Mars (Bally 1995).mp4").write_bytes(b"MP4")
            m_scan = post_json("/api/manage109/scan", {"dest_tables": str(dest_dir)})
            assert m_scan["counts"]["total"] == 2, m_scan
            assert all("uses_vpmu" in t and isinstance(t["uses_vpmu"], bool) for t in m_scan["tables"]), m_scan["tables"]
            assert m_scan["vpx109_ini_check"] is not None, m_scan
            # Async Manage 10.9 scan reports live progress via /api/job and returns summary in job.result
            m_async = post_json("/api/manage109/scan", {"dest_tables": str(dest_dir), "async": True})
            assert m_async["job"]["kind"] == "manage109_scan", m_async
            m_job: dict[str, Any] = {}
            for _ in range(50):
                with urllib.request.urlopen(base + "/api/job") as r:
                    m_job = json.loads(r.read().decode("utf-8"))
                if m_job["job"]["status"] != "running":
                    break
                time.sleep(0.05)
            assert m_job["job"]["status"] == "done" and m_job["job"]["kind"] == "manage109_scan", m_job
            assert m_job["job"]["total"] == 2 and m_job["job"]["current"] == 2, m_job
            assert m_job["job"]["result"]["counts"]["total"] == 2, m_job
            m_prev = post_json(
                "/api/manage109/display",
                {"fulldmd_mode": "pup-video", "stems": ["Attack from Mars (Bally 1995)"], "pup_off_fallback": False, "dry_run": True},
            )
            assert len(m_prev["result"]["tables"]) == 1, m_prev
            m_apply = post_json(
                "/api/manage109/display",
                {"fulldmd_mode": "pup-video", "stems": ["Attack from Mars (Bally 1995)"], "pup_off_fallback": False, "dry_run": False},
            )
            assert m_apply["result"]["counts"]["failed"] == 0, m_apply
            assert m_apply["scan"]["counts"]["pup_video"] == 1, m_apply["scan"]
            m_off = post_json(
                "/api/manage109/display",
                {"fulldmd_mode": "none", "stems": ["Attack from Mars (Bally 1995)"], "pup_off_fallback": False, "dry_run": False},
            )
            assert m_off["scan"]["counts"]["pup_video"] == 0, m_off["scan"]
            # Per-table mixed overrides: AFM -> pup-video, MM -> none in a single request
            m_ov = post_json(
                "/api/manage109/display",
                {
                    "fulldmd_mode": "none",
                    "overrides": {
                        "Attack from Mars (Bally 1995)": "pup-video",
                        "Medieval Madness (Williams 1997)": "none",
                    },
                    "pup_off_fallback": False,
                    "dry_run": False,
                },
            )
            assert m_ov["result"]["counts"]["failed"] == 0, m_ov
            assert m_ov["scan"]["counts"]["pup_video"] == 1, m_ov["scan"]

            # 8g. Manage 10.9 .pac conversion via HTTP API (synthetic dummy key only)
            pac_conv = core.find_pac_converter()
            assert pac_conv is not None
            dummy_pac_key = "00112233445566778899aabbccddeeff"
            afm_vni = dest_dir / "Attack from Mars (Bally 1995)" / "vni" / "afm_113b"
            afm_vni.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [sys.executable, str(pac_conv), "--encode-synthetic-test", str(afm_vni / "afm_113b.pac")],
                env=dict(os.environ, VNI_KEY=dummy_pac_key),
                check=True,
                capture_output=True,
            )
            m_scan_pac = post_json("/api/manage109/scan", {"dest_tables": str(dest_dir)})
            assert m_scan_pac["counts"]["pac_only"] == 1, m_scan_pac
            m_pac_exec = post_json(
                "/api/manage109/convert-pac",
                {
                    "pac_key": dummy_pac_key,
                    "stems": ["Attack from Mars (Bally 1995)"],
                    "remove_pac": True,
                    "dry_run": False,
                },
            )
            assert m_pac_exec["result"]["counts"]["created"] == 1 and m_pac_exec["result"]["counts"]["removed"] == 1, m_pac_exec
            assert m_pac_exec["scan"]["counts"]["pac_only"] == 0, m_pac_exec["scan"]
            assert (afm_vni / "afm_113b.pal").is_file() and (afm_vni / "afm_113b.vni").is_file()
            m_med = post_json(
                "/api/manage109/sync-media",
                {"stems": ["Attack from Mars (Bally 1995)"], "update_media": False, "dry_run": True},
            )
            assert "result" in m_med, m_med

            # 8g2. Manage 10.9 DMD position presets & per-table update via HTTP API
            assert "dmd_presets" in m_scan_pac and m_scan_pac["dmd_presets"]["builtin_scoreview"], m_scan_pac
            afm_row = next(r for r in m_scan_pac["tables"] if r["stem"] == "Attack from Mars (Bally 1995)")
            assert "pup" in afm_row["dmd_targets"], afm_row
            m_dmd_pos = post_json(
                "/api/manage109/dmd-position",
                {
                    "stem": "Attack from Mars (Bally 1995)",
                    "target": "pup",
                    "x": 100,
                    "y": 500,
                    "w": 1720,
                    "h": 430,
                    "dry_run": False,
                },
            )
            assert m_dmd_pos["result"]["counts"]["failed"] == 0, m_dmd_pos
            afm_row2 = next(r for r in m_dmd_pos["scan"]["tables"] if r["stem"] == "Attack from Mars (Bally 1995)")
            assert afm_row2["dmd_targets"]["pup"]["rect"] == [100, 500, 1720, 430], afm_row2["dmd_targets"]

            # 8g3. v1.2.0 Live DMD preview media endpoint (HTTP 200 + HTTP 206 Range + 404 safety)
            import urllib.parse as _uparse
            prev_q = _uparse.urlencode({"stem": "Attack from Mars (Bally 1995)", "target": "pup"})
            with urllib.request.urlopen(f"{base}/api/manage109/dmd-preview?{prev_q}") as pr:
                assert pr.status == 200
                assert "video/mp4" in (pr.headers.get("Content-Type") or "")
                assert len(pr.read()) > 0
            rng_req = urllib.request.Request(
                f"{base}/api/manage109/dmd-preview?{prev_q}",
                headers={"Range": "bytes=0-1"},
            )
            with urllib.request.urlopen(rng_req) as pr2:
                assert pr2.status == 206, pr2.status
                assert "bytes 0-1/" in (pr2.headers.get("Content-Range") or "")
                assert len(pr2.read()) == 2
            try:
                urllib.request.urlopen(f"{base}/api/manage109/dmd-preview?stem=../../etc/passwd&target=nix")
                assert False, "Expected 404 for unknown stem"
            except urllib.error.HTTPError as he:
                assert he.code == 404, he.code

            # 8g4. Save & delete user-defined custom DMD presets via HTTP API
            pr_save = post_json(
                "/api/manage109/dmd-presets",
                {
                    "action": "save",
                    "label": "My Custom Bottom",
                    "scope": "scoreview",
                    "canvas": [1920, 1080],
                    "rect": [80, 600, 1760, 440],
                },
            )
            custom_items = pr_save["dmd_presets"]["custom"]
            assert len(custom_items) == 1 and custom_items[0]["label"] == "My Custom Bottom", custom_items
            pr_del = post_json(
                "/api/manage109/dmd-presets",
                {"action": "delete", "id": custom_items[0]["id"]},
            )
            assert pr_del["dmd_presets"]["custom"] == [], pr_del["dmd_presets"]

            # 8g5. 1-Screen Desktop profile via Manage 10.9 scan HTTP API
            m_dt = post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "cabinet_profile": "desktop"},
            )
            assert m_dt["cabinet_profile"] == "desktop", m_dt
            # Restore 3-screen profile for subsequent checks
            post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "cabinet_profile": "3-screen"},
            )

            # 8g6. Centralized Global Default backgrounds (/api/manage109/global-defaults & /api/manage109/preview-default)
            #      and Dual-State PuP-Off fallback_overrides via /api/manage109/display
            import struct as _st, zlib as _zl
            def _mini_png(w: int, h: int) -> bytes:
                def _ch(t: bytes, d: bytes) -> bytes:
                    return _st.pack(">I", len(d)) + t + d + _st.pack(">I", _zl.crc32(t + d) & 0xFFFFFFFF)
                ihdr = _st.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
                raw = b"".join(b"\x00" + b"\x10\x20\x30" * w for _ in range(h))
                return b"\x89PNG\r\n\x1a\n" + _ch(b"IHDR", ihdr) + _ch(b"IDAT", _zl.compress(raw)) + _ch(b"IEND", b"")

            def_dmd_p = root / "global_dmd.png"
            def_nodmd_p = root / "global_nodmd.png"
            def_dmd_p.write_bytes(_mini_png(32, 18))
            def_nodmd_p.write_bytes(_mini_png(32, 18))
            gd_res = post_json(
                "/api/manage109/global-defaults",
                {
                    "default_dmd_bg": str(def_dmd_p),
                    "default_nodmd_bg": str(def_nodmd_p),
                    "dmd_rect": [110, 520, 1700, 425],
                    "pup_off_fallback": True,
                    "dry_run": False,
                },
            )
            assert gd_res["ok"] and gd_res["nixie_defaults"]["has_dmd_default"] and gd_res["nixie_defaults"]["has_nodmd_default"], gd_res
            assert gd_res["nixie_defaults"]["dmd_rect"] == [110, 520, 1700, 425], gd_res["nixie_defaults"]
            with urllib.request.urlopen(f"{base}/api/manage109/preview-default?kind=dmd") as gp:
                assert gp.status == 200 and gp.read().startswith(b"\x89PNG\r\n\x1a\n")
            with urllib.request.urlopen(f"{base}/api/manage109/preview-default?kind=nodmd") as gp2:
                assert gp2.status == 200 and gp2.read().startswith(b"\x89PNG\r\n\x1a\n")
            fb_res = post_json(
                "/api/manage109/display",
                {
                    "fulldmd_mode": "pup-video",
                    "stems": ["Attack from Mars (Bally 1995)"],
                    "pup_off_fallback": True,
                    "fallback_overrides": {"Attack from Mars (Bally 1995)": "global-default"},
                    "dry_run": False,
                },
            )
            assert fb_res["result"]["counts"]["failed"] == 0, fb_res

            # 8g2. Show / Hide DMD toggle via /api/manage109/display (dmd_overrides)
            hide_dmd_res = post_json(
                "/api/manage109/display",
                {
                    "fulldmd_mode": "global-default",
                    "stems": ["Attack from Mars (Bally 1995)"],
                    "overrides": {"Attack from Mars (Bally 1995)": "global-default"},
                    "dmd_overrides": {"Attack from Mars (Bally 1995)": "hide"},
                    "dry_run": False,
                },
            )
            assert hide_dmd_res["result"]["counts"]["failed"] == 0, hide_dmd_res
            afm_after_hide = next(
                t for t in hide_dmd_res["scan"]["tables"] if t["stem"] == "Attack from Mars (Bally 1995)"
            )
            assert afm_after_hide["dmd_visible"] is False, afm_after_hide
            assert afm_after_hide.get("scoreview_preview") is not None, afm_after_hide
            show_dmd_res = post_json(
                "/api/manage109/display",
                {
                    "fulldmd_mode": "global-default",
                    "stems": ["Attack from Mars (Bally 1995)"],
                    "overrides": {"Attack from Mars (Bally 1995)": "global-default"},
                    "dmd_overrides": {"Attack from Mars (Bally 1995)": "show"},
                    "dry_run": False,
                },
            )
            assert show_dmd_res["result"]["counts"]["failed"] == 0, show_dmd_res
            afm_after_show = next(
                t for t in show_dmd_res["scan"]["tables"] if t["stem"] == "Attack from Mars (Bally 1995)"
            )
            assert afm_after_show["dmd_visible"] is True, afm_after_show
            assert (afm_after_show.get("scoreview_preview") or {}).get("kind") in {"global-dmd", "plain"}, afm_after_show
            assert (afm_after_show.get("scoreview_preview") or {}).get("rect") is not None, afm_after_show

            # 8h. Issue #2 Bug 1 & Bug 4: Web UI honors [exclude] from INI even when include_tests=True
            excl_ini = root / "exclude_test.ini"
            excl_ini.write_text(
                f"[paths]\nsource_vpx = {tables_dir.parent}\nsource_tables = {tables_dir}\ndest_tables = {dest_dir}\n\n"
                "[options]\nmode = copy\ninclude_tests = true\n\n"
                "[exclude]\nMedieval Madness (Williams 1997) = true\n",
                encoding="utf-8",
            )
            post_json("/api/load-config", {"config_path": str(excl_ini)})
            post_json(
                "/api/scan",
                {
                    "paths": dict(state.paths),
                    "options": dict(state.options, include_tests=True, copy_media=False),
                    "media_only": False,
                },
            )
            excl_job: dict[str, Any] = {}
            for _ in range(50):
                with urllib.request.urlopen(base + "/api/job") as r:
                    excl_job = json.loads(r.read().decode("utf-8"))
                if excl_job["job"]["status"] != "running":
                    break
                time.sleep(0.05)
            assert excl_job["job"]["status"] == "done", excl_job
            excl_stems = [row["stem"] for row in excl_job["tables"]]
            assert "Attack from Mars (Bally 1995)" in excl_stems, excl_stems
            assert "Medieval Madness (Williams 1997)" not in excl_stems, excl_stems
            # Saving config from Web UI preserves original [exclude] entry cleanly
            post_json(
                "/api/save-config",
                {"config_path": str(excl_ini), "paths": dict(state.paths), "options": dict(state.options)},
            )
            reloaded_ui_cfg = core.load_config_ini(excl_ini)
            assert reloaded_ui_cfg.exclude_entries == ["Medieval Madness (Williams 1997)"], reloaded_ui_cfg.exclude_entries

            # 9. v1.3.0 VPS, Installer, and Two-Way Media Sync endpoints
            vps_cache_dir = dest_dir.parent / "_cache"
            vps_cache_dir.mkdir(parents=True, exist_ok=True)
            ui_vps_games = [
                {
                    "id": "afm1995",
                    "name": "Attack from Mars",
                    "manufacturer": "Bally",
                    "year": 1995,
                    "ipdbUrl": "https://www.ipdb.org/machine.cgi?id=3781",
                    "romFiles": [{"id": "r_afm", "version": "afm_113b"}],
                    "tableFiles": [
                        {
                            "id": "tf_afm_1",
                            "authors": ["G5k"],
                            "version": "1.0",
                            "updatedAt": 1000,
                            "tableFormat": "VPX",
                            "urls": [{"url": "https://example.com/afm-1"}],
                        },
                        {
                            "id": "tf_afm_2",
                            "authors": ["VPW"],
                            "version": "1.2",
                            "createdAt": 1500,
                            "updatedAt": 3000,
                            "tableFormat": "VPX",
                            "urls": [{"url": "https://example.com/afm-2"}],
                        },
                    ],
                },
                {
                    "id": "mm1997",
                    "name": "Medieval Madness",
                    "manufacturer": "Williams",
                    "year": 1997,
                    "romFiles": [{"id": "r_mm", "version": "mm_109c"}],
                    "tableFiles": [
                        {
                            "id": "tf_mm_1",
                            "authors": ["VPW"],
                            "version": "1.0",
                            "createdAt": 2000,
                            "updatedAt": 2000,
                            "tableFormat": "VPX",
                        }
                    ],
                },
                {
                    "id": "mb1998",
                    "name": "Monster Bash",
                    "manufacturer": "Williams",
                    "year": 1998,
                    "ipdbUrl": "https://www.ipdb.org/machine.cgi?id=4441",
                    "romFiles": [{"id": "r_mb", "version": "mb_10"}],
                    "tableFiles": [
                        {
                            "id": "tf_mb_1",
                            "authors": ["VPW"],
                            "version": "1.0",
                            "createdAt": 2500,
                            "updatedAt": 2500,
                            "tableFormat": "VPX",
                        }
                    ],
                },
            ]
            (vps_cache_dir / "vpsdb.json").write_text(json.dumps(ui_vps_games), encoding="utf-8")
            (vps_cache_dir / "vps_meta.json").write_text(json.dumps({"last_updated": 5000}), encoding="utf-8")

            with urllib.request.urlopen(base + "/api/vps/status") as r:
                vps_st = json.loads(r.read().decode("utf-8"))
            assert vps_st["loaded"] is True and vps_st["games_count"] == 3, vps_st
            assert vps_st["last_updated"] == 5000, vps_st

            with urllib.request.urlopen(base + "/api/vps/search?q=" + urllib.parse.quote("Medieval")) as r:
                vps_srch = json.loads(r.read().decode("utf-8"))
            assert vps_srch["loaded"] is True and any(g["id"] == "mm1997" for g in vps_srch["results"]), vps_srch

            with urllib.request.urlopen(base + "/api/vps/search?format=VPX&sort=name") as r:
                vps_sort_name = json.loads(r.read().decode("utf-8"))
            assert [g["id"] for g in vps_sort_name["results"]] == ["afm1995", "mm1997", "mb1998"], vps_sort_name

            with urllib.request.urlopen(base + "/api/vps/search?format=VPX&sort=release_date") as r:
                vps_sort_rel = json.loads(r.read().decode("utf-8"))
            assert [g["id"] for g in vps_sort_rel["results"]] == ["mb1998", "mm1997", "afm1995"], vps_sort_rel

            with urllib.request.urlopen(base + "/api/vps/game?id=mm1997") as r:
                vps_g = json.loads(r.read().decode("utf-8"))
            assert vps_g["game"]["name"] == "Medieval Madness", vps_g

            sugg_res = post_json("/api/manage109/vps-suggest", {"stem": "Attack from Mars (Bally 1995)"})
            assert isinstance(sugg_res.get("vpx_info"), dict), sugg_res
            assert isinstance(sugg_res.get("popper_info"), dict), sugg_res
            assert isinstance(sugg_res.get("script_versions"), list), sugg_res
            assert sugg_res["suggestions"] and sugg_res["suggestions"][0]["vps_id"] == "afm1995", sugg_res

            link_res = post_json(
                "/api/manage109/vps-link",
                {
                    "stem": "Attack from Mars (Bally 1995)",
                    "vps_id": "afm1995",
                    "vps_file_id": "tf_afm_1",
                },
            )
            assert link_res["vps_status"]["linked"] is True, link_res
            assert link_res["vps_status"]["vps_id"] == "afm1995", link_res
            assert link_res["vps_status"]["status"] == "alt-newer", link_res

            # Installer session endpoints
            (roms_dir / "mb_10.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            mb_vpx_bytes = core.build_compound_file(
                {
                    "TableInfo": {"TableName": "Monster Bash".encode("utf-16-le")},
                    "GameStg": {"GameData": b'Const cGameName = "mb_10"\nConst TableVersion = "1.0"\n'},
                }
            )
            mb_zip = root / "mb_install.zip"
            with zipfile.ZipFile(mb_zip, "w") as zf:
                zf.writestr("Monster Bash VPW v1.0.vpx", mb_vpx_bytes)
                zf.writestr("mb.directb2s", "<DirectB2SData></DirectB2SData>")
                zf.writestr("wheel.png", _mini_png(8, 8))

            inst_start = post_json(
                "/api/install/session/start",
                {
                    "vps_id": "mb1998",
                    "vps_file_id": "tf_mb_1",
                    "dest_tables": str(dest_dir),
                    "central_rom_dir": str(roms_dir),
                    "popper_db": str(popper_db),
                    "popper_media": str(pop_media),
                },
            )
            assert inst_start["active"] is True, inst_start

            inst_add = post_json("/api/install/session/add-files", {"paths": [str(mb_zip)]})
            assert len(inst_add["staged_items"]) == 3, inst_add

            with urllib.request.urlopen(base + "/api/install/session/status") as r:
                inst_status = json.loads(r.read().decode("utf-8"))
            assert inst_status["active"] is True, inst_status
            assert inst_status["suggested_folder_name"] == "Monster Bash (Williams 1998)", inst_status
            assert inst_status["rom_plan"] is not None and any(
                c["name"] == "mb_10.zip" for c in inst_status["rom_plan"]["found_central"]
            ), inst_status["rom_plan"]

            inst_prev = post_json("/api/install/session/preview", {})
            assert inst_prev["plan"]["folder_name"] == "Monster Bash (Williams 1998)", inst_prev
            assert inst_prev["plan"]["is_upgrade"] is False, inst_prev

            inst_exec = post_json("/api/install/session/execute", {"run_scoreview_setup": False})
            assert inst_exec["result"]["ok"] is True, inst_exec
            mb_dest_dir = dest_dir / "Monster Bash (Williams 1998)"
            assert (mb_dest_dir / "Monster Bash VPW v1.0.vpx").is_file()
            assert (mb_dest_dir / "Monster Bash (Williams 1998).directb2s").is_file()
            assert (mb_dest_dir / "pinmame" / "roms" / "mb_10.zip").is_file()

            with urllib.request.urlopen(base + "/api/install/session/status") as r:
                inst_done_status = json.loads(r.read().decode("utf-8"))
            assert inst_done_status["completed"] is True, inst_done_status
            assert inst_done_status["staged_items"] == [], inst_done_status
            assert isinstance(inst_done_status.get("last_completed"), dict), inst_done_status
            assert inst_done_status["last_completed"]["ok"] is True, inst_done_status["last_completed"]
            assert inst_done_status["last_completed"]["folder_name"] == "Monster Bash (Williams 1998)", inst_done_status["last_completed"]

            inst_stop = post_json("/api/install/session/stop", {})
            assert inst_stop["active"] is False, inst_stop

            # Rescan Manage 10.9 and confirm TableInfo is lazy-loaded on-demand via vps-suggest
            mb_scan = post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "popper_db": str(popper_db), "popper_media": str(pop_media)},
            )
            mb_rows = [r for r in mb_scan.get("tables", []) if r.get("folder_name") == "Monster Bash (Williams 1998)"]
            assert len(mb_rows) == 1 and mb_rows[0].get("vpx_info") == {}, mb_rows
            mb_sugg = post_json("/api/manage109/vps-suggest", {"stem": "Monster Bash (Williams 1998)"})
            assert mb_sugg.get("vpx_info", {}).get("TableName") == "Monster Bash", mb_sugg
            assert mb_sugg.get("info_exists") is True and isinstance(mb_sugg.get("info_doc"), dict), mb_sugg
            mb_pi = mb_sugg.get("popper_info") or {}
            assert mb_pi.get("found") is True, mb_sugg
            assert mb_pi.get("version") == "1.0" and mb_pi.get("game_ver") == "1.0", mb_pi
            assert mb_pi.get("author") == "VPW" and mb_pi.get("authors") == ["VPW"], mb_pi
            assert mb_pi.get("vps_id") == "mb1998" and mb_pi.get("web_game_id") == "mb1998", mb_pi
            for expected_popper_key in (
                "game_type",
                "theme",
                "designer",
                "players",
                "tags",
                "last_run",
                "run_time",
                "alt_run_mode",
                "alt_exe",
                "keep_displays",
            ):
                assert expected_popper_key in mb_pi, (expected_popper_key, mb_pi)
            assert "1.0 (Const TableVersion)" in (mb_sugg.get("script_versions") or []), mb_sugg

            # Verify /api/manage109/vps-link accepts separated release_date, installed_at, and title_sort_style="library"
            mb_link_res = post_json(
                "/api/manage109/vps-link",
                {
                    "stem": "Monster Bash (Williams 1998)",
                    "vps_id": "mb1998",
                    "vps_file_id": "tf_mb_1",
                    "version": "1.0",
                    "release_date": 2500,
                    "installed_at": 999999,
                    "title": "The Monster Bash",
                    "title_sort_style": "library",
                },
            )
            assert mb_link_res["vps_status"]["status"] == "up-to-date", mb_link_res
            mb_info_doc = json.loads((mb_dest_dir / "Monster Bash (Williams 1998).info").read_text(encoding="utf-8"))
            assert mb_info_doc["Info"]["VPSReleaseDate"] == 2500, mb_info_doc
            assert mb_info_doc["Info"]["VPSInstalledAt"] == 999999, mb_info_doc
            assert mb_info_doc["Info"]["Title"] == "Monster Bash, The", mb_info_doc

            # Verify /api/manage109/vps-link respects explicit sync_fields and fill_blank_only
            mb_sync_res = post_json(
                "/api/manage109/vps-link",
                {
                    "stem": "Monster Bash (Williams 1998)",
                    "vps_id": "mb1998",
                    "vps_file_id": "tf_mb_1",
                    "version": "1.0",
                    "title": "Should Not Overwrite Title",
                    "manufacturer": "Should Not Overwrite Mfg",
                    "game_type": "SS",
                    "theme": ["Monsters", "Classic"],
                    "designer": ["George Gomez"],
                    "players": 4,
                    "features": ["VPW", "B2S"],
                    "sync_fields": ["manufacturer", "type", "theme", "designer", "players", "features"],
                    "fill_blank_only": True,
                },
            )
            assert mb_sync_res["vps_status"]["linked"] is True, mb_sync_res
            mb_sync_doc = json.loads((mb_dest_dir / "Monster Bash (Williams 1998).info").read_text(encoding="utf-8"))
            assert mb_sync_doc["Info"]["Title"] == "Monster Bash, The", mb_sync_doc
            assert mb_sync_doc["Info"]["Manufacturer"] == "Williams", mb_sync_doc
            assert mb_sync_doc["Info"]["Type"] == "SS", mb_sync_doc
            assert mb_sync_doc["Info"]["Theme"] == "Monsters, Classic", mb_sync_doc
            assert mb_sync_doc["Info"]["Designer"] == "George Gomez", mb_sync_doc
            assert mb_sync_doc["Info"]["Players"] == 4, mb_sync_doc
            assert mb_sync_doc["User"]["Tags"] == ["VPW", "B2S"], mb_sync_doc

            # Verify /api/manage109/table-metadata returns all-sources metadata and 400 on missing stem
            mb_meta = post_json("/api/manage109/table-metadata", {"stem": "Monster Bash (Williams 1998)"})
            assert mb_meta.get("folder_name") == "Monster Bash (Williams 1998)", mb_meta
            assert mb_meta.get("table_dir") == str(mb_dest_dir), mb_meta
            assert mb_meta.get("vpx_info", {}).get("TableName") == "Monster Bash", mb_meta
            assert mb_meta.get("info_exists") is True and mb_meta.get("info_filename") == "Monster Bash (Williams 1998).info", mb_meta
            assert mb_meta.get("info_doc", {}).get("Info", {}).get("Title") == "Monster Bash, The", mb_meta
            assert mb_meta.get("info_doc", {}).get("User", {}).get("Tags") == ["VPW", "B2S"], mb_meta
            assert mb_meta.get("info_meta", {}).get("vps_id") == "mb1998", mb_meta
            assert mb_meta.get("info_meta", {}).get("vps_file_id") == "tf_mb_1", mb_meta
            assert mb_meta.get("popper_info", {}).get("found") is True, mb_meta
            assert mb_meta.get("popper_info", {}).get("vps_id") == "mb1998", mb_meta
            assert mb_meta.get("vps_status", {}).get("status") == "up-to-date", mb_meta
            mb_vps_game = mb_meta.get("vps_game") or {}
            assert mb_vps_game.get("id") == "mb1998" and mb_vps_game.get("name") == "Monster Bash", mb_vps_game
            assert (mb_vps_game.get("matched_file") or {}).get("file_id") == "tf_mb_1", mb_vps_game
            assert "1.0 (Const TableVersion)" in (mb_meta.get("script_versions") or []), mb_meta
            assert mb_meta.get("has_b2s") is True and mb_meta.get("b2s_filename") == "Monster Bash (Williams 1998).directb2s", mb_meta
            assert "uses_vpmu" in mb_meta and isinstance(mb_meta["uses_vpmu"], bool), mb_meta
            for bad_payload in ({}, {"stem": ""}, {"stem": "Nonexistent Table (2099)"}):
                try:
                    post_json("/api/manage109/table-metadata", bad_payload)
                    raise AssertionError(f"Expected 400 for bad table-metadata payload {bad_payload!r}")
                except urllib.error.HTTPError as err:
                    assert err.code == 400, err.code

            # Verify instant cached_only load, incremental rescan hit, and force_full bypass
            mb_cached_only = post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "popper_db": str(popper_db), "popper_media": str(pop_media), "cached_only": True},
            )
            assert mb_cached_only.get("loaded") is True, mb_cached_only
            assert mb_cached_only["scan_stats"]["from_cache_only"] is True, mb_cached_only["scan_stats"]
            mb_inc = post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "popper_db": str(popper_db), "popper_media": str(pop_media)},
            )
            assert mb_inc["scan_stats"]["cached"] == mb_inc["scan_stats"]["total"] and mb_inc["scan_stats"]["scanned"] == 0, mb_inc["scan_stats"]
            mb_full = post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "popper_db": str(popper_db), "popper_media": str(pop_media), "force_full": True},
            )
            assert mb_full["scan_stats"]["force_full"] is True and mb_full["scan_stats"]["cached"] == 0, mb_full["scan_stats"]

            # Two-Way Media Sync endpoints (Popper GameName is 'AFM' in fixture DB)
            (pop_media / "BackGlass").mkdir(parents=True, exist_ok=True)
            (pop_media / "BackGlass" / "AFM.mp4").write_bytes(b"bg-mp4-ui")
            afm_medias_dir = dest_dir / "Attack from Mars (Bally 1995)" / "medias"
            afm_medias_dir.mkdir(parents=True, exist_ok=True)
            (afm_medias_dir / "(Topper) Attack from Mars (Bally 1995).png").write_bytes(b"topper-png-ui")

            ms_prev = post_json(
                "/api/manage109/media-sync/preview",
                {
                    "stems": ["Attack from Mars (Bally 1995)"],
                    "popper_media": str(pop_media),
                    "popper_db": str(popper_db),
                    "dest_tables": str(dest_dir),
                    "hardlink_media": True,
                    "dedup_identical_hardlinks": True,
                    "verify_same_size_crc": True,
                },
            )
            assert ms_prev["summary"]["to_109"] >= 1 and ms_prev["summary"]["to_popper"] >= 1, ms_prev
            assert ms_prev["hardlink_media"] is True and ms_prev["dedup_identical_hardlinks"] is True, ms_prev
            assert ms_prev["verify_same_size_crc"] is True, ms_prev
            assert "hardlink_dedup" in ms_prev["summary"] and "reclaimable_bytes" in ms_prev["summary"], ms_prev

            # Async Two-Way Media Sync preview via /api/manage109/media-sync/preview (async=True) + /api/job
            ms_async = post_json(
                "/api/manage109/media-sync/preview",
                {
                    "async": True,
                    "stems": ["Attack from Mars (Bally 1995)"],
                    "popper_media": str(pop_media),
                    "popper_db": str(popper_db),
                    "dest_tables": str(dest_dir),
                    "verify_same_size_crc": True,
                },
            )
            assert ms_async["job"]["kind"] == "media_sync_scan", ms_async
            ms_job: dict[str, Any] = ms_async["job"]
            for _ in range(80):
                with urllib.request.urlopen(base + "/api/job") as jr:
                    ms_job = json.loads(jr.read().decode("utf-8"))["job"]
                if ms_job["status"] != "running":
                    break
                time.sleep(0.025)
            assert ms_job["kind"] == "media_sync_scan" and ms_job["status"] == "done", ms_job
            assert ms_job["result"] and ms_job["result"]["plan"]["tables_scanned"] >= 1, ms_job
            assert ms_job["result"]["plan"]["verify_same_size_crc"] is True, ms_job["result"]["plan"]
            assert ms_job["result"]["plan"]["summary"]["to_109"] >= 1, ms_job["result"]["plan"]

            ms_exec = post_json(
                "/api/manage109/media-sync/execute",
                {
                    "stems": ["Attack from Mars (Bally 1995)"],
                    "popper_media": str(pop_media),
                    "popper_db": str(popper_db),
                    "dest_tables": str(dest_dir),
                },
            )
            assert ms_exec["failed_count"] == 0, ms_exec
            assert ms_exec["copied_to_109"] >= 1 and ms_exec["copied_to_popper"] >= 1, ms_exec
            assert (afm_medias_dir / "(Backglass) Attack from Mars (Bally 1995).mp4").read_bytes() == b"bg-mp4-ui"
            assert (pop_media / "Topper" / "AFM.png").read_bytes() == b"topper-png-ui"

            # Manage 10.9 ROM Alias endpoint (/api/manage109/rom-alias)
            (mb_dest_dir / "serum" / "mb_106").mkdir(parents=True, exist_ok=True)
            (mb_dest_dir / "serum" / "mb_106" / "mb_106.cRZ").write_bytes(b"serum-mb")
            (roms_dir / "mb_106.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            state.paths["source_roms"] = str(roms_dir)
            alias_set_res = post_json(
                "/api/manage109/rom-alias",
                {
                    "stem": "Monster Bash (Williams 1998)",
                    "target_rom": "mb_106",
                    "script_rom": "",
                },
            )
            assert alias_set_res["ok"] is True and alias_set_res["target_rom"] == "mb_106", alias_set_res
            assert alias_set_res["table"]["rom_alias_lhs"] == "mb_10", alias_set_res["table"]
            assert alias_set_res["table"]["rom_alias_target"] == "mb_106", alias_set_res["table"]
            assert "mb_106" in alias_set_res["table"]["rom_variant_candidates"], alias_set_res["table"]
            assert (mb_dest_dir / "pinmame" / "roms" / "mb_106.zip").is_file()
            assert "mb_10,mb_106" in (mb_dest_dir / "pinmame" / "alias.txt").read_text(encoding="utf-8")

            alias_clear_res = post_json(
                "/api/manage109/rom-alias",
                {
                    "stem": "Monster Bash (Williams 1998)",
                    "target_rom": "",
                    "script_rom": "",
                },
            )
            assert alias_clear_res["ok"] is True and alias_clear_res["target_rom"] == "", alias_clear_res
            assert alias_clear_res["table"]["rom_alias_target"] == "", alias_clear_res["table"]
            assert not (mb_dest_dir / "pinmame" / "alias.txt").exists()

            # Install session ROM alias target via /api/install/session/update + preview + execute
            post_json(
                "/api/install/session/start",
                {
                    "existing_folder": "Monster Bash (Williams 1998)",
                    "dest_tables": str(dest_dir),
                    "central_rom_dir": str(roms_dir),
                },
            )
            post_json("/api/install/session/add-files", {"paths": [str(mb_zip)]})
            upd_alias = post_json("/api/install/session/update", {"rom_alias_target": "mb_106"})
            assert upd_alias["script_rom"] == "mb_10", upd_alias
            assert upd_alias["rom_alias_target"] == "mb_106", upd_alias
            assert "mb_106" in upd_alias["rom_variant_candidates"], upd_alias
            assert upd_alias["rom_plan"]["rom"] == "mb_106", upd_alias["rom_plan"]
            prev_alias = post_json("/api/install/session/preview", {"update_popper": False})
            assert prev_alias["plan"]["rom"] == "mb_106", prev_alias["plan"]
            exec_alias = post_json("/api/install/session/execute", {"run_scoreview_setup": False, "update_popper": False})
            assert exec_alias["result"]["ok"] is True, exec_alias
            assert "mb_10,mb_106" in (mb_dest_dir / "pinmame" / "alias.txt").read_text(encoding="utf-8")
            post_json("/api/install/session/stop", {})

            # New-Install folder collision detection + side-by-side variant selection via API
            coll_start = post_json(
                "/api/install/session/start",
                {
                    "vps_id": "mb1998",
                    "vps_file_id": "tf_mb_1",
                    "mode": "new",
                    "dest_tables": str(dest_dir),
                    "central_rom_dir": str(roms_dir),
                },
            )
            assert coll_start["mode"] == "new", coll_start
            assert coll_start["folder_collision"] is not None, coll_start
            assert coll_start["folder_collision"]["existing_folder"] == "Monster Bash (Williams 1998)", coll_start["folder_collision"]
            sugg_variant_folder = coll_start["folder_collision"]["suggested_variant_folder"]
            assert sugg_variant_folder == "Monster Bash (Williams 1998) [VPW]", coll_start["folder_collision"]

            post_json("/api/install/session/add-files", {"paths": [str(mb_zip)]})
            coll_prev = post_json("/api/install/session/preview", {"update_popper": False})
            assert coll_prev["plan"]["blocked_by_collision"] is True, coll_prev["plan"]
            assert coll_prev["plan"]["folder_collision"]["suggested_variant_folder"] == sugg_variant_folder, coll_prev["plan"]

            coll_upd = post_json("/api/install/session/update", {"folder_name": sugg_variant_folder})
            assert coll_upd["folder_name"] == sugg_variant_folder, coll_upd
            assert coll_upd["folder_collision"] is None, coll_upd

            side_prev = post_json("/api/install/session/preview", {"update_popper": False})
            assert side_prev["plan"]["blocked_by_collision"] is False, side_prev["plan"]
            assert side_prev["plan"]["is_upgrade"] is False, side_prev["plan"]
            assert side_prev["plan"]["folder_name"] == sugg_variant_folder, side_prev["plan"]
            side_exec = post_json("/api/install/session/execute", {"run_scoreview_setup": False, "update_popper": False})
            assert side_exec["result"]["ok"] is True, side_exec
            assert (dest_dir / sugg_variant_folder / "Monster Bash VPW v1.0.vpx").is_file()
            assert (mb_dest_dir / "Monster Bash VPW v1.0.vpx").is_file()
            post_json("/api/install/session/stop", {})

            # 9b. Unified Settings update + save-config round-trip + state metadata
            custom_dl_dir = root / "custom_downloads"
            custom_dl_dir.mkdir(parents=True, exist_ok=True)
            custom_archive_dir = root / "custom_import_archive"
            custom_archive_dir.mkdir(parents=True, exist_ok=True)
            custom_rom_dir = root / "custom_central_roms"
            custom_rom_dir.mkdir(parents=True, exist_ok=True)
            settings_ini = root / "settings_roundtrip.ini"
            upd_res = post_json(
                "/api/settings/update",
                {
                    "paths": {
                        "downloads_dir": str(custom_dl_dir),
                        "import_archive_dir": str(custom_archive_dir),
                        "central_rom_dir": str(custom_rom_dir),
                    },
                    "options": {
                        "title_sort_style": "library",
                        "library_sort_tables": True,
                        "save_vni_key": True,
                        "remove_pac": False,
                        "vps_sync_fields": ["title", "year", "features"],
                        "vps_fill_blank_only": True,
                        "imported_files_action": "archive",
                    },
                    "pac_key": dummy_pac_key,
                },
            )
            assert not settings_ini.exists()
            assert upd_res["paths"]["downloads_dir"] == str(custom_dl_dir), upd_res["paths"]
            assert upd_res["paths"]["import_archive_dir"] == str(custom_archive_dir), upd_res["paths"]
            assert upd_res["paths"]["central_rom_dir"] == str(custom_rom_dir), upd_res["paths"]
            assert upd_res["options"]["imported_files_action"] == "archive", upd_res["options"]
            assert upd_res["options"]["title_sort_style"] == "library", upd_res["options"]
            assert upd_res["options"]["library_sort_tables"] is True, upd_res["options"]
            assert upd_res["options"]["save_vni_key"] is True, upd_res["options"]

            # Unified Sort Order: changing title_sort_style drives library_sort_tables,
            # and legacy library_sort_tables=True upgrades preserve -> library.
            strict_res = post_json("/api/settings/update", {"options": {"title_sort_style": "strict"}})
            assert strict_res["options"]["title_sort_style"] == "strict", strict_res["options"]
            assert strict_res["options"]["library_sort_tables"] is False, strict_res["options"]
            legacy_res = post_json(
                "/api/settings/update",
                {"options": {"title_sort_style": "preserve", "library_sort_tables": True}},
            )
            assert legacy_res["options"]["title_sort_style"] == "library", legacy_res["options"]
            assert legacy_res["options"]["library_sort_tables"] is True, legacy_res["options"]
            upd_res = post_json("/api/settings/update", {"options": {"title_sort_style": "library"}})
            assert upd_res["options"]["library_sort_tables"] is True, upd_res["options"]
            assert upd_res["options"]["remove_pac"] is False, upd_res["options"]
            assert upd_res["options"]["vps_sync_fields"] == ["title", "year", "features"], upd_res["options"]
            assert upd_res["options"]["vps_fill_blank_only"] is True, upd_res["options"]
            assert upd_res["has_pac_key"] is True, upd_res

            # install_session_start without explicit dirs uses updated settings paths & options
            inst_pref = post_json("/api/install/session/start", {"dest_tables": str(dest_dir)})
            assert Path(inst_pref["downloads_dir"]) == custom_dl_dir, inst_pref
            assert Path(inst_pref["central_rom_dir"]) == custom_rom_dir, inst_pref
            assert inst_pref["imported_files_action"] == "archive", inst_pref
            assert Path(inst_pref["import_archive_dir"]) == custom_archive_dir, inst_pref

            # Install session with imported_files_action="archive" moves source zip to configured archive folder
            arch_src_zip = custom_dl_dir / "Archive_Session_Table.zip"
            with zipfile.ZipFile(arch_src_zip, "w") as zf:
                zf.writestr("Archive_Session_Table.vpx", mb_vpx_bytes)
            post_json("/api/install/session/add-files", {"paths": [str(arch_src_zip)]})
            arch_upd = post_json(
                "/api/install/session/update",
                {
                    "folder_name": "Archive Session Table (Williams 1998)",
                    "imported_files_action": "archive",
                    "import_archive_dir": str(custom_archive_dir),
                },
            )
            assert arch_upd["imported_files_action"] == "archive", arch_upd
            arch_prev = post_json("/api/install/session/preview", {"update_popper": False})
            assert len(arch_prev["plan"]["import_cleanup_actions"]) == 1, arch_prev["plan"]
            arch_exec = post_json(
                "/api/install/session/execute",
                {"run_scoreview_setup": False, "update_popper": False},
            )
            assert arch_exec["result"]["ok"] is True, arch_exec
            assert arch_exec["result"]["imported_files_action"] == "archive", arch_exec["result"]
            cleaned = arch_exec["result"]["cleaned_imports"]
            assert len(cleaned) == 1 and cleaned[0]["ok"] is True, cleaned
            assert cleaned[0]["action"] == "ARCHIVE_IMPORT", cleaned
            assert not arch_src_zip.exists(), "Imported source zip should have been moved to archive"
            assert (custom_archive_dir / "Archive_Session_Table.zip").is_file(), cleaned
            post_json("/api/install/session/stop", {})

            saved_settings = post_json(
                "/api/save-config",
                {
                    "config_path": str(settings_ini),
                    "paths": dict(upd_res["paths"]),
                    "options": dict(upd_res["options"]),
                },
            )
            assert Path(saved_settings["saved"]).is_file(), saved_settings
            assert "state" in saved_settings and saved_settings["state"]["config_exists"] is True, saved_settings
            ini_raw_txt = settings_ini.read_text(encoding="utf-8")
            assert dummy_pac_key not in ini_raw_txt, "pac_key must never be written to migrate_vpx109.ini"
            reloaded_settings = core.load_config_ini(settings_ini)
            assert reloaded_settings.paths.get("downloads_dir") == str(custom_dl_dir), reloaded_settings.paths
            assert reloaded_settings.paths.get("import_archive_dir") == str(custom_archive_dir), reloaded_settings.paths
            assert reloaded_settings.paths.get("central_rom_dir") == str(custom_rom_dir), reloaded_settings.paths
            assert reloaded_settings.options.get("imported_files_action") == "archive", reloaded_settings.options
            assert reloaded_settings.options.get("title_sort_style") == "library", reloaded_settings.options
            assert reloaded_settings.options.get("library_sort_tables") is True, reloaded_settings.options
            assert reloaded_settings.options.get("save_vni_key") is True, reloaded_settings.options
            assert reloaded_settings.options.get("remove_pac") is False, reloaded_settings.options
            assert reloaded_settings.options.get("vps_sync_fields") == ["title", "year", "features"], reloaded_settings.options
            assert reloaded_settings.options.get("vps_fill_blank_only") is True, reloaded_settings.options

            # Empty vps_sync_fields=[] persists as empty selection rather than resetting to defaults
            empty_sync_ini = root / "settings_empty_sync.ini"
            post_json(
                "/api/save-config",
                {
                    "config_path": str(empty_sync_ini),
                    "paths": dict(upd_res["paths"]),
                    "options": {
                        **upd_res["options"],
                        "vps_sync_fields": [],
                        "vps_fill_blank_only": False,
                    },
                },
            )
            reloaded_empty_sync = core.load_config_ini(empty_sync_ini)
            assert reloaded_empty_sync.options.get("vps_sync_fields") == [], reloaded_empty_sync.options
            assert reloaded_empty_sync.options.get("vps_fill_blank_only") is False, reloaded_empty_sync.options

            with urllib.request.urlopen(base + "/api/state") as r:
                st_after = json.loads(r.read().decode("utf-8"))
            assert st_after["config_exists"] is True, st_after
            assert st_after["has_109_tables"] is True, st_after
            assert st_after["default_tab"] == "manage", st_after
            assert st_after["default_downloads_dir"], st_after
            assert isinstance(st_after.get("nixie_defaults"), dict), st_after
            assert st_after["nixie_defaults"]["has_dmd_default"] is True, st_after["nixie_defaults"]

            # 9b2. Install/VPS session with library_sort_tables=True + Manage 10.9 single/bulk rename APIs
            tz_vpx_bytes = core.build_compound_file(
                {"GameStg": {"GameData": b'Const cGameName = "tz_94h"\n'}}
            )
            tz_vpx_file = root / "The Twilight Zone.vpx"
            tz_vpx_file.write_bytes(tz_vpx_bytes)
            tz_start = post_json(
                "/api/install/session/start",
                {
                    "dest_tables": str(dest_dir),
                    "library_sort_tables": True,
                    "paths": [str(tz_vpx_file)],
                },
            )
            assert tz_start["library_sort_tables"] is True, tz_start
            assert tz_start["suggested_folder_name"] == "Twilight Zone, The", tz_start
            tz_upd_ls = post_json(
                "/api/install/session/update",
                {"library_sort_tables": False},
            )
            assert tz_upd_ls["library_sort_tables"] is False, tz_upd_ls
            assert tz_upd_ls["suggested_folder_name"] == "The Twilight Zone", tz_upd_ls
            tz_upd_ls2 = post_json(
                "/api/install/session/update",
                {"library_sort_tables": True},
            )
            assert tz_upd_ls2["suggested_folder_name"] == "Twilight Zone, The", tz_upd_ls2
            # Also verify VPS catalog lookup / manual vps_meta preview + execute with library_sort_tables=True
            tz_prev = post_json(
                "/api/install/session/preview",
                {
                    "library_sort_tables": True,
                    "update_popper": False,
                    "vps_meta": {
                        "title": "The Twilight Zone",
                        "manufacturer": "Bally",
                        "year": 1993,
                    },
                },
            )
            assert tz_prev["plan"]["folder_name"] == "Twilight Zone, The (Bally 1993)", tz_prev["plan"]
            assert tz_prev["plan"]["vps_meta"]["title_sort_style"] == "library", tz_prev["plan"]
            tz_exec = post_json(
                "/api/install/session/execute",
                {
                    "library_sort_tables": True,
                    "update_popper": False,
                    "run_scoreview_setup": False,
                },
            )
            assert tz_exec["result"]["ok"] is True, tz_exec
            assert (dest_dir / "Twilight Zone, The (Bally 1993)" / "The Twilight Zone.vpx").is_file()
            # Previewing right after completion (0 staged items) must produce no actions (no spurious WRITE_INFO)
            tz_empty_prev = post_json("/api/install/session/preview", {"update_popper": False})
            assert tz_empty_prev["plan"]["actions"] == [], tz_empty_prev["plan"]
            assert any("No files staged" in w for w in (tz_empty_prev["plan"].get("warnings") or [])), tz_empty_prev["plan"]
            post_json("/api/install/session/stop", {})

            # Manage 10.9 Rename API (bulk library sort + manual single rename + 400 validation)
            gw_old = "The Getaway High Speed II (Williams 1992)"
            gw_lib = "Getaway High Speed II, The (Williams 1992)"
            gw_custom = "Getaway Custom (Williams 1992)"
            gw_dir = dest_dir / gw_old
            (gw_dir / "medias").mkdir(parents=True, exist_ok=True)
            (gw_dir / "Getaway_VPW.vpx").write_bytes(
                core.build_compound_file({"GameStg": {"GameData": b'Const cGameName = "gw_l5"\n'}})
            )
            (gw_dir / "medias" / f"(Backglass) {gw_old}.png").write_bytes(_mini_png(8, 8))
            (gw_dir / f"{gw_old}.info").write_text(
                json.dumps({"Info": {"Title": "The Getaway High Speed II"}}, indent=2),
                encoding="utf-8",
            )
            post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "popper_db": str(popper_db), "popper_media": str(pop_media)},
            )

            ren_bulk_prev = post_json(
                "/api/manage109/rename/preview",
                {"mode": "bulk", "style": "library", "stems": [gw_old]},
            )
            assert ren_bulk_prev["plan"]["summary"]["dir_renames"] == 1, ren_bulk_prev
            assert ren_bulk_prev["plan"]["items"][0]["new_folder"] == gw_lib, ren_bulk_prev

            ren_bulk_exec = post_json(
                "/api/manage109/rename/execute",
                {"mode": "bulk", "style": "library", "stems": [gw_old]},
            )
            assert ren_bulk_exec["result"]["failed_count"] == 0, ren_bulk_exec
            assert ren_bulk_exec["result"]["renamed_dirs"] == 1, ren_bulk_exec
            assert (dest_dir / gw_lib / "Getaway_VPW.vpx").is_file()
            assert (dest_dir / gw_lib / "medias" / f"(Backglass) {gw_lib}.png").is_file()
            assert "scan" in ren_bulk_exec
            assert any(t["folder_name"] == gw_lib for t in ren_bulk_exec["scan"]["tables"]), ren_bulk_exec["scan"]

            ren_single_prev = post_json(
                "/api/manage109/rename/preview",
                {
                    "mode": "single",
                    "old_folder": gw_lib,
                    "new_folder": gw_custom,
                    "title_sort_style": "strict",
                },
            )
            assert ren_single_prev["plan"]["items"][0]["status"] == "ready", ren_single_prev
            ren_single_exec = post_json(
                "/api/manage109/rename/execute",
                {
                    "mode": "single",
                    "old_folder": gw_lib,
                    "new_folder": gw_custom,
                    "title_sort_style": "strict",
                },
            )
            assert ren_single_exec["result"]["failed_count"] == 0, ren_single_exec
            assert ren_single_exec["result"]["renamed_dirs"] == 1, ren_single_exec
            assert (dest_dir / gw_custom / "Getaway_VPW.vpx").is_file()
            assert (dest_dir / gw_custom / "medias" / f"(Backglass) {gw_custom}.png").is_file()
            assert any(t["folder_name"] == gw_custom for t in ren_single_exec["scan"]["tables"])

            try:
                post_json("/api/manage109/rename/preview", {"mode": "single", "old_folder": gw_custom, "new_folder": ""})
                raise AssertionError("Expected 400 when new_folder is empty")
            except urllib.error.HTTPError as err:
                assert err.code == 400, err.code

            # Manage 10.9 Normalize Rename Preview (vps_only=True/False) + Custom per-row execute override
            norm_vps_old = "MM_Messy_VPW_1.0"
            norm_vps_dir = dest_dir / norm_vps_old
            norm_vps_dir.mkdir(parents=True, exist_ok=True)
            (norm_vps_dir / "MM_VPW.vpx").write_bytes(
                core.build_compound_file({"GameStg": {"GameData": b'Const cGameName = "mm_109c"\n'}})
            )
            (norm_vps_dir / f"{norm_vps_old}.info").write_text(
                json.dumps({"Info": {"Title": "Medieval Madness", "VPSId": "mm1997", "VPSFileId": "tf_mm_1"}}, indent=2),
                encoding="utf-8",
            )

            norm_info_old = "The Shadow Unlinked Messy"
            norm_info_dir = dest_dir / norm_info_old
            norm_info_dir.mkdir(parents=True, exist_ok=True)
            (norm_info_dir / "Shadow.vpx").write_bytes(
                core.build_compound_file({"GameStg": {"GameData": b'Const cGameName = "ts_lx6"\n'}})
            )
            (norm_info_dir / f"{norm_info_old}.info").write_text(
                json.dumps({"Info": {"Title": "The Shadow", "Manufacturer": "Bally", "Year": 1994}}, indent=2),
                encoding="utf-8",
            )

            norm_prev_vps_only = post_json(
                "/api/manage109/rename/preview",
                {
                    "mode": "normalize",
                    "library_sort": True,
                    "vps_only": True,
                    "stems": [norm_vps_old, norm_info_old],
                },
            )
            vps_only_items = {it["old_folder"]: it for it in norm_prev_vps_only["plan"]["items"]}
            assert norm_vps_old in vps_only_items
            assert norm_info_old not in vps_only_items
            # Medieval Madness (Williams 1997) already exists in dest_dir, so normalize auto-disambiguates with [VPW]
            assert vps_only_items[norm_vps_old]["new_folder"] == "Medieval Madness (Williams 1997) [VPW]"
            assert vps_only_items[norm_vps_old]["source"] == "vps"
            assert vps_only_items[norm_vps_old]["auto_variant"] is True

            norm_prev_all = post_json(
                "/api/manage109/rename/preview",
                {
                    "mode": "normalize",
                    "library_sort": True,
                    "vps_only": False,
                    "stems": [norm_vps_old, norm_info_old],
                },
            )
            all_items = {it["old_folder"]: it for it in norm_prev_all["plan"]["items"]}
            assert norm_vps_old in all_items and norm_info_old in all_items
            assert all_items[norm_info_old]["new_folder"] == "Shadow, The (Bally 1994)"
            assert all_items[norm_info_old]["source"] == "info"

            # Execute with explicit per-row renames override (honors inline edit & selective row list)
            custom_mm_target = "Medieval Madness (Williams 1997) [My Custom Edit]"
            norm_exec = post_json(
                "/api/manage109/rename/execute",
                {
                    "mode": "normalize",
                    "library_sort": True,
                    "renames": [{"old_folder": norm_vps_old, "new_folder": custom_mm_target}],
                },
            )
            assert norm_exec["result"]["failed_count"] == 0, norm_exec
            assert norm_exec["result"]["renamed_dirs"] == 1, norm_exec
            assert (dest_dir / custom_mm_target / "MM_VPW.vpx").is_file()
            assert (dest_dir / norm_info_old / "Shadow.vpx").is_file(), "Unchecked row must remain untouched"

            # 9d. Direct table launch via POST /api/manage109/play (normal, PuP-Off, missing exe, path traversal)
            play_stem = "Attack from Mars (Bally 1995)"
            play_vpx = dest_dir / play_stem / f"{play_stem}.vpx"
            assert play_vpx.is_file(), play_vpx

            # Missing exe returns 400 with helpful Settings message (guard against real C:\VisualPinball109 on win32)
            orig_vpx109_exe_setting = state.paths.get("vpx109_exe", "")
            state.paths["vpx109_exe"] = ""
            with mock.patch("vpx109_migrator.discovery.sys.platform", "linux"):
                try:
                    post_json("/api/manage109/play", {"stem": play_stem})
                    raise AssertionError("Expected 400 when VPX 10.9 executable is missing")
                except urllib.error.HTTPError as err:
                    assert err.code == 400, err.code
                    err_body = json.loads(err.read().decode("utf-8"))
                    assert "Settings -> Shared Cabinet Paths" in err_body["error"], err_body

            # Configure fake exe in dest_dir.parent and verify vpx109_exe round-trip in settings/state/save-config
            fake_exe = dest_dir.parent / "VPinballX_BGFX64.exe"
            fake_exe.write_bytes(b"MZ-fake-vpx109")
            upd_exe_res = post_json(
                "/api/settings/update",
                {"paths": {"vpx109_exe": str(fake_exe)}, "options": {}},
            )
            assert upd_exe_res["paths"]["vpx109_exe"] == str(fake_exe), upd_exe_res
            assert upd_exe_res["vpx109_exe"] == str(fake_exe), upd_exe_res
            assert upd_exe_res["vpx109_exe_source"] == "settings", upd_exe_res
            exe_roundtrip_ini = root / "settings_exe_roundtrip.ini"
            saved_exe_cfg = post_json(
                "/api/save-config",
                {
                    "config_path": str(exe_roundtrip_ini),
                    "paths": dict(upd_exe_res["paths"]),
                    "options": dict(upd_exe_res["options"]),
                },
            )
            assert saved_exe_cfg["state"]["vpx109_exe"] == str(fake_exe), saved_exe_cfg
            assert core.load_config_ini(exe_roundtrip_ini).paths.get("vpx109_exe") == str(fake_exe)

            popen_calls: list[tuple[list[str], dict[str, Any]]] = []

            class _FakeProc:
                def __init__(self, pid: int = 43210) -> None:
                    self.pid = pid

            def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
                popen_calls.append((list(cmd), dict(kwargs)))
                return _FakeProc(43210)

            temp_pupoff_ini = Path(tempfile.gettempdir()) / "VPinballX_migrator_pupoff.ini"
            with mock.patch("vpx109_migrator.ui.state.subprocess.Popen", side_effect=_fake_popen):
                # Normal play -> [exe, "-play", vpx_path] with cwd=exe.parent
                play_res = post_json("/api/manage109/play", {"stem": play_stem, "pup_off": False})
                assert play_res["ok"] is True, play_res
                assert play_res["pid"] == 43210, play_res
                assert play_res["pup_off"] is False, play_res
                assert play_res["command"] == [str(fake_exe), "-play", str(play_vpx)], play_res
                assert len(popen_calls) == 1
                assert popen_calls[0][0] == [str(fake_exe), "-play", str(play_vpx)]
                assert popen_calls[0][1]["cwd"] == str(fake_exe.parent)

                # PuP-Off play preserves existing table .ini keys and merges [Plugin.PUP] Enable = 0
                table_ini = play_vpx.with_suffix(".ini")
                orig_table_ini = table_ini.read_text(encoding="utf-8") if table_ini.is_file() else None
                try:
                    table_ini.write_text("[ScoreView]\nPriority.B2S = 40\n", encoding="utf-8")
                    pupoff_res = post_json("/api/manage109/play", {"stem": play_stem, "pup_off": True})
                    assert pupoff_res["ok"] is True, pupoff_res
                    assert pupoff_res["pup_off"] is True, pupoff_res
                    assert pupoff_res["command"] == [
                        str(fake_exe),
                        "-TableIni",
                        str(temp_pupoff_ini),
                        "-play",
                        str(play_vpx),
                    ], pupoff_res
                    assert temp_pupoff_ini.is_file()
                    temp_ini_text = temp_pupoff_ini.read_text(encoding="utf-8")
                    assert "[ScoreView]" in temp_ini_text and "Priority.B2S = 40" in temp_ini_text, temp_ini_text
                    assert "[Plugin.PUP]" in temp_ini_text and "Enable = 0" in temp_ini_text, temp_ini_text
                    assert len(popen_calls) == 2
                    assert popen_calls[1][0] == pupoff_res["command"]
                    assert popen_calls[1][1]["cwd"] == str(fake_exe.parent)
                finally:
                    if orig_table_ini is None:
                        table_ini.unlink(missing_ok=True)
                    else:
                        table_ini.write_text(orig_table_ini, encoding="utf-8")
                    temp_pupoff_ini.unlink(missing_ok=True)

                # Path traversal stem="../evil" returns 400 and never launches
                evil_dir = dest_dir.parent / "evil"
                evil_dir.mkdir(parents=True, exist_ok=True)
                (evil_dir / "evil.vpx").write_bytes(b"evil-vpx")
                try:
                    post_json("/api/manage109/play", {"stem": "../evil"})
                    raise AssertionError("Expected 400 for path traversal stem")
                except urllib.error.HTTPError as err:
                    assert err.code == 400, err.code
                assert len(popen_calls) == 2, f"Path traversal must never launch: {popen_calls}"

            state.paths["vpx109_exe"] = orig_vpx109_exe_setting

            # 9e. POST /api/popper/launch-script (dry_run=True + dry_run=False)
            ls_conn = sqlite3.connect(str(popper_db))
            try:
                ls_conn.execute(
                    "UPDATE Emulators SET LaunchScript = ? WHERE EmuName = ?",
                    ('START /min "" VPinballX_BGFX64.exe -play "[GAMEFULLNAME]"', core.DEFAULT_POPPER_109_EMU_NAME),
                )
                ls_conn.commit()
            finally:
                ls_conn.close()
            ls_dry = post_json("/api/popper/launch-script", {"dry_run": True})
            assert ls_dry["has_db"] is True, ls_dry
            assert ls_dry["updated"] is False and ls_dry["already_up_to_date"] is False, ls_dry
            assert "-TableIni" in ls_dry["script"] and "Plugin.PUP=0" in ls_dry["script"]
            ls_apply = post_json("/api/popper/launch-script", {"dry_run": False})
            assert ls_apply["has_db"] is True and ls_apply["updated"] is True, ls_apply
            assert ls_apply["backup_path"] and Path(ls_apply["backup_path"]).is_file(), ls_apply
            ls_again = post_json("/api/popper/launch-script", {"dry_run": True})
            assert ls_again["already_up_to_date"] is True, ls_again

            # 9e2. POST /api/popper/repair-gamenames (dry_run=True + dry_run=False + Manage 10.9 count)
            rep_conn = sqlite3.connect(str(popper_db))
            try:
                emu109_row = rep_conn.execute(
                    "SELECT EMUID FROM Emulators WHERE EmuName = ?",
                    (core.DEFAULT_POPPER_109_EMU_NAME,),
                ).fetchone()
                assert emu109_row is not None
                emu109_id_ui = int(emu109_row[0])
                rep_conn.execute(
                    "INSERT INTO Games (EMUID, GameName, GameFileName, GameDisplay, VISIBLE) VALUES (?, ?, ?, ?, 1)",
                    (emu109_id_ui, "OldStemName", "OldFolder\\NewStemName v2.vpx", "Repair Test Table"),
                )
                rep_conn.commit()
            finally:
                rep_conn.close()
            (pop_media / "Wheel" / "OldStemName.png").write_bytes(b"ui-old-wheel")
            rep_scan = post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "popper_db": str(popper_db), "popper_media": str(pop_media)},
            )
            assert int(rep_scan.get("popper_gamename_repair_count") or 0) >= 1, rep_scan
            rep_dry = post_json("/api/popper/repair-gamenames", {"dry_run": True})
            assert rep_dry["has_db"] is True and rep_dry["mismatch_count"] >= 1, rep_dry
            rep_apply = post_json("/api/popper/repair-gamenames", {"dry_run": False})
            assert rep_apply["repaired_gamenames"] >= 1 and rep_apply["backup_path"], rep_apply
            assert (pop_media / "Wheel" / "NewStemName v2.png").read_bytes() == b"ui-old-wheel"
            rep_done = post_json("/api/popper/repair-gamenames", {"dry_run": True})
            assert rep_done["mismatch_count"] == 0, rep_done

            # 9f. POST /api/manage109/sync-b2spro-inis (dry_run=True + dry_run=False) + .B2SPro scan flags
            pro_tbl_dir = dest_dir / play_stem
            pro_b2s = pro_tbl_dir / f"{play_stem}.B2SPro"
            pro_ini = pro_tbl_dir / f"{play_stem}.ini"
            orig_pro_ini = pro_ini.read_text(encoding="utf-8") if pro_ini.is_file() else None
            pro_b2s.write_text("<DirectB2SData></DirectB2SData>", encoding="utf-8")
            pro_ini.write_text(
                "[Plugin.B2S]\nUpgradedSegmentRendering = 1\nShowGrill = 0\n",
                encoding="utf-8",
            )
            try:
                scan_pro = post_json("/api/manage109/scan", {"dest_tables": str(dest_dir), "force_full": True})
                pro_row = next(t for t in scan_pro["tables"] if t["stem"] == play_stem)
                assert pro_row["b2s_is_pro"] is True, pro_row
                assert pro_row["b2s_needs_pro_ini_sync"] is True, pro_row

                sync_dry = post_json(
                    "/api/manage109/sync-b2spro-inis",
                    {"stems": [play_stem], "dry_run": True},
                )
                assert sync_dry["dry_run"] is True, sync_dry
                assert sync_dry["result"]["counts"]["applied"] == 1, sync_dry
                assert "[Plugin.B2SPro]" not in pro_ini.read_text(encoding="utf-8")

                sync_exec = post_json(
                    "/api/manage109/sync-b2spro-inis",
                    {"stems": [play_stem], "dry_run": False},
                )
                assert sync_exec["dry_run"] is False, sync_exec
                assert sync_exec["result"]["counts"]["applied"] == 1, sync_exec
                pro_ini_vals = core.read_ini_values(pro_ini)
                assert pro_ini_vals["plugin.b2spro"]["upgradedsegmentrendering"] == "1"
                assert pro_ini_vals["plugin.b2spro"]["showgrill"] == "0"
                assert pro_ini_vals["plugin.b2s"]["showgrill"] == "0"
                assert "scan" in sync_exec
                pro_row_after = next(t for t in sync_exec["scan"]["tables"] if t["stem"] == play_stem)
                assert pro_row_after["b2s_needs_pro_ini_sync"] is False, pro_row_after
            finally:
                pro_b2s.unlink(missing_ok=True)
                if orig_pro_ini is None:
                    pro_ini.unlink(missing_ok=True)
                else:
                    pro_ini.write_text(orig_pro_ini, encoding="utf-8")

            # 9g. Manage 10.9 .info + Popper DB Editor and Delete / Trash / Restore / Purge endpoints
            ui_del_stem = "UI Editor Delete Test (Test 2026)"
            ui_del_dir = dest_dir / ui_del_stem
            ui_del_dir.mkdir(parents=True, exist_ok=True)
            (ui_del_dir / f"{ui_del_stem}.vpx").write_bytes(
                core.build_compound_file({"GameStg": {"GameData": b'Const cGameName = "ui_del"\n'}})
            )
            ui_del_info = ui_del_dir / f"{ui_del_stem}.info"
            ui_del_info.write_text(
                json.dumps(
                    {
                        "Info": {"Title": "The UI Editor Test"},
                        "VPX": {"Version": "10.9"},
                        "User": {"StartCount": 3},
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            (pop_media / "Wheel").mkdir(parents=True, exist_ok=True)
            ui_del_wheel = pop_media / "Wheel" / f"{ui_del_stem}.png"
            ui_del_wheel.write_bytes(_mini_png(8, 8))
            ui_db_conn = sqlite3.connect(str(popper_db))
            try:
                emu109_row = ui_db_conn.execute(
                    "SELECT EMUID FROM Emulators WHERE EmuName = ?",
                    (core.DEFAULT_POPPER_109_EMU_NAME,),
                ).fetchone()
                assert emu109_row is not None
                ui_db_conn.execute(
                    "INSERT INTO Games (EMUID, GameName, GameFileName, GameDisplay, ROM, VISIBLE) "
                    "VALUES (?, ?, ?, 'The UI Editor Test', 'ui_del', 1)",
                    (int(emu109_row[0]), ui_del_stem, f"{ui_del_stem}\\{ui_del_stem}.vpx"),
                )
                ui_db_conn.commit()
            finally:
                ui_db_conn.close()

            post_json(
                "/api/manage109/scan",
                {"dest_tables": str(dest_dir), "popper_db": str(popper_db), "popper_media": str(pop_media)},
            )

            info_get_res = post_json("/api/manage109/info/get", {"stem": ui_del_stem})
            assert info_get_res["ok"] is True, info_get_res
            assert info_get_res["in_popper_109"] is True, info_get_res
            assert info_get_res["fields"]["title"] == "The UI Editor Test", info_get_res["fields"]
            assert info_get_res["title_suggestions"]["library"] == "UI Editor Test, The", info_get_res["title_suggestions"]

            info_save_res = post_json(
                "/api/manage109/info/save",
                {
                    "stem": ui_del_stem,
                    "fields": {
                        "title": "UI Editor Test, The",
                        "manufacturer": "Stern",
                        "year": 2026,
                        "version": "v1.4",
                        "authors": "Dev1, Dev2",
                        "tags": "Modern, Top",
                    },
                    "update_popper": True,
                },
            )
            assert info_save_res["ok"] is True and info_save_res["popper_updated"] is True, info_save_res
            assert info_save_res["fields"]["version"] == "1.4", info_save_res["fields"]
            saved_ui_doc = json.loads(ui_del_info.read_text(encoding="utf-8"))
            assert saved_ui_doc["Info"]["Title"] == "UI Editor Test, The", saved_ui_doc
            assert saved_ui_doc["VPX"] == {"Version": "10.9"}, saved_ui_doc
            assert saved_ui_doc["User"]["StartCount"] == 3, saved_ui_doc

            del_prev_res = post_json(
                "/api/manage109/delete/preview",
                {
                    "stems": [ui_del_stem],
                    "mode": "trash",
                    "remove_popper_db": True,
                    "remove_popper_media": True,
                },
            )
            assert del_prev_res["ok"] is True, del_prev_res
            assert del_prev_res["summary"]["table_count"] == 1, del_prev_res["summary"]
            assert del_prev_res["summary"]["popper_row_count"] == 1, del_prev_res["summary"]
            assert del_prev_res["summary"]["popmedia_file_count"] == 1, del_prev_res["summary"]

            del_exec_res = post_json(
                "/api/manage109/delete/execute",
                {
                    "stems": [ui_del_stem],
                    "mode": "trash",
                    "remove_popper_db": True,
                    "remove_popper_media": True,
                },
            )
            assert del_exec_res["ok"] is True, del_exec_res
            assert del_exec_res["deleted_tables"] == [ui_del_stem], del_exec_res
            assert del_exec_res["popper_rows_removed"] == 1, del_exec_res
            assert del_exec_res["popmedia_removed"] == 1, del_exec_res
            ui_batch_id = del_exec_res["batch_id"]
            assert ui_batch_id and not ui_del_dir.exists() and not ui_del_wheel.exists()

            with urllib.request.urlopen(base + "/api/manage109/deleted") as r:
                deleted_batches_res = json.loads(r.read().decode("utf-8"))
            assert deleted_batches_res["ok"] is True, deleted_batches_res
            assert len(deleted_batches_res["batches"]) == 1, deleted_batches_res
            assert deleted_batches_res["batches"][0]["batch_id"] == ui_batch_id, deleted_batches_res
            assert deleted_batches_res["batches"][0]["tables"][0]["can_restore"] is True, deleted_batches_res

            del_rest_res = post_json(
                "/api/manage109/deleted/restore",
                {"batch_id": ui_batch_id, "stem": ui_del_stem},
            )
            assert del_rest_res["ok"] is True, del_rest_res
            assert del_rest_res["popmedia_restored"] == 1, del_rest_res
            assert del_rest_res["popper_rows_restored"] >= 1, del_rest_res
            assert (ui_del_dir / f"{ui_del_stem}.vpx").is_file()
            assert ui_del_wheel.is_file()

            del_purge_res = post_json(
                "/api/manage109/deleted/purge",
                {"batch_id": ui_batch_id},
            )
            assert del_purge_res["ok"] is True and del_purge_res["batch_id"] == ui_batch_id, del_purge_res
            with urllib.request.urlopen(base + "/api/manage109/deleted") as r:
                deleted_after_purge = json.loads(r.read().decode("utf-8"))
            assert deleted_after_purge["batches"] == [], deleted_after_purge

            # 9h. GET /api/vps/game?id=<vps_id>&stem=<stem> file-match enrichment
            vps_game_q = urllib.parse.urlencode(
                {"id": "mb1998", "stem": "Monster Bash (Williams 1998)"}
            )
            with urllib.request.urlopen(base + "/api/vps/game?" + vps_game_q) as r:
                vps_game_res = json.loads(r.read().decode("utf-8"))
            assert vps_game_res.get("best_file_id") == "tf_mb_1", vps_game_res
            mb_tfs = vps_game_res.get("game", {}).get("table_files") or []
            assert len(mb_tfs) == 1, vps_game_res
            assert mb_tfs[0]["file_id"] == "tf_mb_1", mb_tfs[0]
            assert mb_tfs[0]["is_best_match"] is True, mb_tfs[0]
            assert "VPW" in (mb_tfs[0].get("matched_authors") or []), mb_tfs[0]
            assert mb_tfs[0]["match_score"] > 0, mb_tfs[0]
            assert mb_tfs[0]["match_confidence"] == "exact", mb_tfs[0]

            # 9i. Built-in Auto-Updater endpoints (/api/updates/status, /check, /apply) + settings persistence
            orig_app_root = state.app_root
            orig_update_api_url = state._update_api_url
            orig_update_cache = state._update_cache
            orig_update_cache_ts = state._update_cache_ts
            try:
                upd_app_root = root / "mock_app_ui"
                (upd_app_root / "vpx109_migrator").mkdir(parents=True, exist_ok=True)
                (upd_app_root / "scripts").mkdir(parents=True, exist_ok=True)
                (upd_app_root / "vpx109_migrator" / "models.py").write_text(
                    f'__version__ = "{core.__version__}"\n',
                    encoding="utf-8",
                )
                (upd_app_root / "migrate_vpx109.py").write_text('print("old ui app")\n', encoding="utf-8")
                (upd_app_root / "scripts" / "vpx109_altmode_launch.bat").write_text(
                    "@echo off\nrem old\n",
                    encoding="utf-8",
                )
                ui_sentinel_ini = "[paths]\ndest_tables = C:\\VP109\\Tables\n"
                (upd_app_root / "migrate_vpx109.ini").write_text(ui_sentinel_ini, encoding="utf-8")

                ui_upd_zip = root / "vpx109-migrator-v9.9.9.zip"
                with zipfile.ZipFile(ui_upd_zip, "w") as zf:
                    zf.writestr("vpx109-migrator-v9.9.9/vpx109_migrator/models.py", '__version__ = "9.9.9"\n')
                    zf.writestr("vpx109-migrator-v9.9.9/migrate_vpx109.py", 'print("updated 9.9.9")\n')
                    zf.writestr(
                        "vpx109-migrator-v9.9.9/scripts/vpx109_altmode_launch.bat",
                        "@echo off\nrem updated 9.9.9\n",
                    )
                ui_upd_sha = hashlib.sha256(ui_upd_zip.read_bytes()).hexdigest()

                ui_releases_json = root / "github_releases.json"
                ui_releases_json.write_text(
                    json.dumps(
                        [
                            {
                                "tag_name": "v9.9.9",
                                "name": "v9.9.9",
                                "draft": False,
                                "prerelease": False,
                                "html_url": "https://example.invalid/releases/v9.9.9",
                                "published_at": "2026-12-30T00:00:00Z",
                                "body": "Test release 9.9.9",
                                "assets": [
                                    {
                                        "name": "vpx109-migrator-v9.9.9-win64-portable-ffmpeg.zip",
                                        "browser_download_url": "https://example.invalid/win64-9.9.9.zip",
                                        "size": 1234567,
                                    },
                                    {
                                        "name": "vpx109-migrator-v9.9.9.zip",
                                        "browser_download_url": ui_upd_zip.as_uri(),
                                        "size": ui_upd_zip.stat().st_size,
                                        "digest": f"sha256:{ui_upd_sha}",
                                    },
                                ],
                            }
                        ]
                    ),
                    encoding="utf-8",
                )

                state.app_root = upd_app_root
                state._update_api_url = ui_releases_json.as_uri()
                state._update_cache = None
                state._update_cache_ts = 0.0

                with urllib.request.urlopen(base + "/api/updates/status") as r:
                    upd_st0 = json.loads(r.read().decode("utf-8"))
                assert upd_st0["ok"] is True and upd_st0["checked"] is False, upd_st0
                assert upd_st0["include_prereleases"] is False and upd_st0["stable_only"] is True, upd_st0
                assert upd_st0["update_available"] is False, upd_st0
                assert upd_st0["is_git_checkout"] is False, upd_st0

                upd_chk = post_json("/api/updates/check", {"force": True})
                assert upd_chk["ok"] is True and upd_chk["checked"] is True, upd_chk
                assert upd_chk["update_available"] is True, upd_chk
                assert upd_chk["latest_version"] == "9.9.9", upd_chk
                assert upd_chk["can_self_update"] is True, upd_chk
                assert upd_chk["asset"]["name"] == "vpx109-migrator-v9.9.9.zip", upd_chk["asset"]

                upd_apply = post_json("/api/updates/apply", {"restart": False})
                assert upd_apply["ok"] is True, upd_apply
                assert upd_apply["new_version"] == "9.9.9", upd_apply
                assert upd_apply["restarting"] is False, upd_apply
                assert '"9.9.9"' in (upd_app_root / "vpx109_migrator" / "models.py").read_text(encoding="utf-8")
                assert "updated 9.9.9" in (upd_app_root / "migrate_vpx109.py").read_text(encoding="utf-8")
                assert (upd_app_root / "migrate_vpx109.ini").read_text(encoding="utf-8") == ui_sentinel_ini
                assert not (upd_app_root / "_update_staging").exists()

                upd_prefs1 = post_json(
                    "/api/settings/update",
                    {"options": {"update_include_prereleases": True, "check_updates_on_startup": False}},
                )
                assert upd_prefs1["options"]["update_include_prereleases"] is True, upd_prefs1["options"]
                assert upd_prefs1["options"]["check_updates_on_startup"] is False, upd_prefs1["options"]
                with urllib.request.urlopen(base + "/api/updates/status") as r:
                    upd_st1 = json.loads(r.read().decode("utf-8"))
                assert (
                    upd_st1["include_prereleases"] is True
                    and upd_st1["stable_only"] is False
                    and upd_st1["check_updates_on_startup"] is False
                ), upd_st1

                upd_prefs2 = post_json(
                    "/api/settings/update",
                    {"options": {"update_include_prereleases": False, "check_updates_on_startup": True}},
                )
                assert upd_prefs2["options"]["update_include_prereleases"] is False, upd_prefs2["options"]
                assert upd_prefs2["options"]["check_updates_on_startup"] is True, upd_prefs2["options"]
                with urllib.request.urlopen(base + "/api/updates/status") as r:
                    upd_st2 = json.loads(r.read().decode("utf-8"))
                assert (
                    upd_st2["include_prereleases"] is False
                    and upd_st2["stable_only"] is True
                    and upd_st2["check_updates_on_startup"] is True
                ), upd_st2

                # Legacy update_stable_only in /api/settings/update and stable_only in /api/updates/check
                upd_prefs_legacy = post_json(
                    "/api/settings/update",
                    {"options": {"update_stable_only": False}},
                )
                assert upd_prefs_legacy["options"]["update_include_prereleases"] is True, upd_prefs_legacy["options"]
                upd_chk_legacy = post_json("/api/updates/check", {"stable_only": True, "force": True})
                assert upd_chk_legacy["include_prereleases"] is False and upd_chk_legacy["stable_only"] is True, upd_chk_legacy
                # Restore default opt-out state
                post_json("/api/settings/update", {"options": {"update_include_prereleases": False}})
            finally:
                state.app_root = orig_app_root
                state._update_api_url = orig_update_api_url
                state._update_cache = orig_update_cache
                state._update_cache_ts = orig_update_cache_ts

            # 9j. DOF Config Tool HTTP API (/api/dof/status, /key, /check, /sync)
            orig_dof_config_path = state.config_path
            orig_dof_api_url = state._dof_api_url
            orig_dof_version_url = state._dof_version_url
            orig_dof_sync_state_override = state._dof_sync_state_path_override
            orig_dof_config_dir = state.paths.get("dof_config_dir", "")
            orig_dof_api_key = state._dof_api_key
            orig_dof_api_key_src = state._dof_api_key_source
            orig_dof_save_opt = state.options.get("save_dof_api_key", False)
            orig_dof_sync_sec_opt = state.options.get("dof_sync_secondary", True)
            orig_dof_chk_startup_opt = state.options.get("check_dof_updates_on_startup", True)
            try:
                dof_root = root / "dof_ui_test"
                dof_primary = dof_root / "directoutputconfig"
                dof_secondary = dof_root / "Config"
                dof_primary.mkdir(parents=True, exist_ok=True)
                dof_secondary.mkdir(parents=True, exist_ok=True)
                (dof_primary / "directoutputconfig.ini").write_text(
                    "[version]\nversion=5635\n\n[Config DOF]\nafm_113b,S1\nmm_109c,S2\n",
                    encoding="utf-8",
                )
                (dof_secondary / "directoutputconfig.ini").write_text("; old ui secondary\n", encoding="utf-8")

                dof_zip_path = root / "directoutputconfig.zip"
                with zipfile.ZipFile(dof_zip_path, "w") as zf:
                    zf.writestr(
                        "directoutputconfig.ini",
                        b"[version]\nversion=5638\n\n[Config DOF]\nafm_113b,S1,S9\nmm_109c,S2\ntaf_l7,S4\n",
                    )
                    zf.writestr("directoutputconfig30.ini", b"; new ui 30\n")
                    zf.writestr("tablemappings.xml", b"<Mappings></Mappings>\n")

                dof_ver_path = root / "dof_version.txt"
                dof_ver_path.write_text("5638", encoding="utf-8")
                dof_ini_path = dof_root / "migrate_vpx109.ini"
                dof_sync_state_path = dof_root / "dof_sync_state.json"

                state.config_path = str(dof_ini_path)
                state._dof_api_url = dof_zip_path.as_uri()
                state._dof_version_url = dof_ver_path.as_uri()
                state._dof_sync_state_path_override = dof_sync_state_path
                state.paths["dof_config_dir"] = str(dof_primary)
                state._dof_api_key = ""
                state._dof_api_key_source = ""
                state.options["save_dof_api_key"] = False
                state.options["dof_sync_secondary"] = True
                state.options["check_dof_updates_on_startup"] = True

                with mock.patch.dict(os.environ, {"DOF_API_KEY": ""}):
                    with urllib.request.urlopen(base + "/api/dof/status") as r:
                        dof_st0 = json.loads(r.read().decode("utf-8"))
                    assert dof_st0["ok"] is True, dof_st0
                    assert dof_st0["has_dof_api_key"] is False, dof_st0
                    assert Path(dof_st0["primary_dir"]) == dof_primary, dof_st0
                    assert Path(dof_st0["secondary_dir"]) == dof_secondary, dof_st0
                    assert dof_st0["same_target"] is False, dof_st0
                    assert dof_st0["local_version"] == "5635", dof_st0

                    # Keyless public version check works before setting an API key
                    dof_chk_nokey = post_json("/api/dof/check", {"auto": False})
                    assert dof_chk_nokey["ok"] is True, dof_chk_nokey
                    assert dof_chk_nokey["checked_now"] is True, dof_chk_nokey
                    assert dof_chk_nokey["last_remote_version"] == "5638", dof_chk_nokey
                    assert dof_chk_nokey["revisions_behind"] == 3, dof_chk_nokey
                    assert dof_chk_nokey["update_available"] is True, dof_chk_nokey
                    # Reset sync state so the daily auto-check test below starts fresh
                    if dof_sync_state_path.is_file():
                        dof_sync_state_path.unlink()

                    dof_secret = "SUPER_SECRET_DOF_KEY_XYZ"
                    # Invalid key response must be rejected BEFORE saving to memory or INI
                    bad_dof_resp = root / "dof_bad_key.txt"
                    bad_dof_resp.write_text("API Error: Invalid API key passed", encoding="utf-8")
                    state._dof_api_url = bad_dof_resp.as_uri()
                    try:
                        post_json(
                            "/api/dof/key",
                            {"api_key": "BAD_KEY_SHOULD_NOT_SAVE", "save_to_config": True},
                        )
                        raise AssertionError("Expected HTTP 400 when DOF API key verification fails")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 400, exc.code
                        err_body = exc.read().decode("utf-8", errors="replace")
                        assert "BAD_KEY_SHOULD_NOT_SAVE" not in err_body
                    with urllib.request.urlopen(base + "/api/dof/status") as r:
                        dof_st_bad = json.loads(r.read().decode("utf-8"))
                    assert dof_st_bad["has_dof_api_key"] is False, dof_st_bad
                    assert dof_st_bad["dof_key_error"], dof_st_bad
                    assert not dof_ini_path.exists()

                    state._dof_api_url = dof_zip_path.as_uri()
                    dof_key_res = post_json(
                        "/api/dof/key",
                        {"api_key": dof_secret, "save_to_config": True},
                    )
                    assert dof_key_res["ok"] is True, dof_key_res
                    assert dof_key_res["has_dof_api_key"] is True, dof_key_res
                    assert dof_key_res["dof_key_verified"] is True, dof_key_res
                    assert dof_key_res["dof_key_error"] == "", dof_key_res
                    assert dof_key_res["dof_api_key_source"] == "config", dof_key_res

                    with urllib.request.urlopen(base + "/api/state") as r:
                        state_raw = r.read().decode("utf-8")
                    assert dof_secret not in state_raw
                    with urllib.request.urlopen(base + "/api/dof/status") as r:
                        dof_st_raw = r.read().decode("utf-8")
                    assert dof_secret not in dof_st_raw
                    dof_ini_txt = dof_ini_path.read_text(encoding="utf-8")
                    assert "save_dof_api_key = true" in dof_ini_txt
                    assert f"dof_api_key = {dof_secret}" in dof_ini_txt

                    dof_chk1 = post_json("/api/dof/check", {"auto": True})
                    assert dof_chk1["ok"] is True, dof_chk1
                    assert dof_chk1["checked_now"] is True, dof_chk1
                    assert dof_chk1["throttled"] is False, dof_chk1
                    assert dof_chk1["last_remote_version"] == "5638", dof_chk1
                    assert dof_chk1["local_version"] == "5635", dof_chk1
                    assert dof_chk1["revisions_behind"] == 3, dof_chk1
                    assert dof_chk1["update_available"] is True, dof_chk1
                    assert dof_sync_state_path.is_file()
                    assert dof_secret not in dof_sync_state_path.read_text(encoding="utf-8")

                    dof_chk2 = post_json("/api/dof/check", {"auto": True})
                    assert dof_chk2["ok"] is True, dof_chk2
                    assert dof_chk2["checked_now"] is False, dof_chk2
                    assert dof_chk2["throttled"] is True, dof_chk2
                    assert dof_chk2["update_available"] is True, dof_chk2

                    dof_chk3 = post_json("/api/dof/check", {"auto": False, "force": True})
                    assert dof_chk3["ok"] is True, dof_chk3
                    assert dof_chk3["checked_now"] is True, dof_chk3
                    assert dof_chk3["throttled"] is False, dof_chk3

                    dof_sync1 = post_json("/api/dof/sync", {"sync_secondary": True})
                    assert dof_sync1["ok"] is True, dof_sync1
                    assert dof_sync1["file_count"] >= 2, dof_sync1
                    assert dof_sync1["backup_dir"] and Path(dof_sync1["backup_dir"]).is_dir(), dof_sync1
                    assert dof_sync1["synced_secondary"] is True, dof_sync1
                    assert dof_sync1["status"]["update_available"] is False, dof_sync1
                    assert dof_sync1["status"]["revisions_behind"] == 0, dof_sync1
                    assert dof_sync1["local_version"] == "5638", dof_sync1
                    assert dof_sync1["tables_added"] == ["taf_l7"], dof_sync1
                    assert dof_sync1["tables_updated"] == ["afm_113b"], dof_sync1
                    assert dof_sync1["tables_changed_count"] == 2, dof_sync1
                    assert "version=5638" in (dof_primary / "directoutputconfig.ini").read_text(encoding="utf-8")
                    assert "version=5638" in (dof_secondary / "directoutputconfig.ini").read_text(encoding="utf-8")
                    assert (dof_primary / "directoutputconfig30.ini").is_file()
                    assert (dof_secondary / "directoutputconfig30.ini").is_file()
                    assert (dof_root / "_dof_backup").is_dir()
                    assert "version=5635" in (
                        Path(dof_sync1["backup_dir"]) / "directoutputconfig.ini"
                    ).read_text(encoding="utf-8")
                    assert dof_secret not in dof_sync_state_path.read_text(encoding="utf-8")

                    dof_chk4 = post_json("/api/dof/check", {"auto": False, "force": True})
                    assert dof_chk4["ok"] is True, dof_chk4
                    assert dof_chk4["checked_now"] is True, dof_chk4
                    assert dof_chk4["update_available"] is False, dof_chk4

                    # If an on-disk key subsequently fails during sync, dof_key_error is surfaced in Settings status
                    state._dof_api_url = bad_dof_resp.as_uri()
                    try:
                        post_json("/api/dof/sync", {"sync_secondary": True})
                        raise AssertionError("Expected HTTP 400 when saved DOF key fails during sync")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 400, exc.code
                    with urllib.request.urlopen(base + "/api/dof/status") as r:
                        dof_st_fail = json.loads(r.read().decode("utf-8"))
                    assert dof_st_fail["dof_key_verified"] is False, dof_st_fail
                    assert dof_st_fail["dof_key_error"], dof_st_fail
                    state._dof_api_url = dof_zip_path.as_uri()

                    dof_clr = post_json("/api/dof/key", {"clear": True})
                    assert dof_clr["ok"] is True, dof_clr
                    assert dof_clr["has_dof_api_key"] is False, dof_clr
                    assert dof_clr["dof_api_key_source"] == "", dof_clr
                    assert dof_secret not in dof_ini_path.read_text(encoding="utf-8")
            finally:
                state.config_path = orig_dof_config_path
                state._dof_api_url = orig_dof_api_url
                state._dof_version_url = orig_dof_version_url
                state._dof_sync_state_path_override = orig_dof_sync_state_override
                state.paths["dof_config_dir"] = orig_dof_config_dir
                state._dof_api_key = orig_dof_api_key
                state._dof_api_key_source = orig_dof_api_key_src
                state.options["save_dof_api_key"] = orig_dof_save_opt
                state.options["dof_sync_secondary"] = orig_dof_sync_sec_opt
                state.options["check_dof_updates_on_startup"] = orig_dof_chk_startup_opt

            # 9k. VPinPlay Media (media.vpinplay.com) HTTP API (/api/vpxmedia/*)
            orig_vxm_config_path = state.config_path
            orig_vxm_last_popper_db = state.last_popper_db
            orig_vxm_paths = dict(state.paths)
            orig_vxm_options = dict(state.options)
            orig_vxm_m109_ctx = state.manage109_ctx
            orig_vxm_m109_tables = list(state.manage109_tables)
            orig_vxm_base_url = state._vpxmedia_base_url
            orig_vxm_api_key = state._vpxmedia_api_key
            orig_vxm_api_key_src = state._vpxmedia_api_key_source
            orig_vxm_user = state._vpxmedia_user
            orig_vxm_key_err = state._vpxmedia_key_error
            orig_vxm_types = list(state._vpxmedia_standard_types)
            orig_vxm_subtags = list(state._vpxmedia_subtags)

            vxm_ui_root = root / "vpxmedia_ui_test"
            vxm_dest = vxm_ui_root / "VP109" / "Tables"
            vxm_pop_media = vxm_ui_root / "POPMedia" / "Visual Pinball X"
            (vxm_pop_media / "Wheel").mkdir(parents=True, exist_ok=True)
            vxm_ini_path = vxm_ui_root / "migrate_vpx109.ini"

            afm_folder_9k = "Attack from Mars (Bally 1995)"
            afm_vpx_stem_9k = "Attack from Mars (Bally 1995)"
            (vxm_dest / afm_folder_9k / "medias").mkdir(parents=True, exist_ok=True)
            (vxm_dest / afm_folder_9k / f"{afm_vpx_stem_9k}.vpx").write_bytes(b"VPX-AFM-9K")
            (vxm_dest / afm_folder_9k / f"{afm_vpx_stem_9k}.info").write_text(
                json.dumps({"Info": {"Title": "Attack from Mars", "VPSId": "S8s42gK5"}}),
                encoding="utf-8",
            )

            mm_folder_9k = "Medieval Madness (Williams 1997)"
            mm_vpx_stem_9k = "Medieval Madness v2"
            (vxm_dest / mm_folder_9k / "medias").mkdir(parents=True, exist_ok=True)
            (vxm_dest / mm_folder_9k / f"{mm_vpx_stem_9k}.vpx").write_bytes(b"VPX-MM-9K")
            (vxm_dest / mm_folder_9k / f"{mm_vpx_stem_9k}.info").write_text(
                json.dumps({"Info": {"Title": "Medieval Madness", "VPSId": "mm1997"}}),
                encoding="utf-8",
            )

            afm_png_bytes = b"\x89PNG\r\n\x1a\nafm-wheel-9k"
            afm_png_sha1 = hashlib.sha1(afm_png_bytes).hexdigest()
            mm_png_bytes = b"\x89PNG\r\n\x1a\nmm-wheel-9k"
            mm_png_sha1 = hashlib.sha1(mm_png_bytes).hexdigest()
            vxm_valid_key_9k = "VXM_UI_SECRET_KEY_9K"
            vxm_bad_key_9k = "BAD_VXM_KEY_SHOULD_NOT_ECHO"
            mock_vxm_holder: list[ThreadingHTTPServer] = []
            mock_media_auth_headers: list[str | None] = []
            mock_lib_if_none_match: list[str | None] = []

            class _MockVpxMediaHandler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: object) -> None:
                    return

                def do_GET(self) -> None:
                    parsed = urllib.parse.urlsplit(self.path)
                    qs = urllib.parse.parse_qs(parsed.query)
                    auth = self.headers.get("Authorization")
                    base_here = f"http://127.0.0.1:{mock_vxm_holder[0].server_address[1]}"

                    if parsed.path == "/api/v1/me":
                        if auth != f"Bearer {vxm_valid_key_9k}":
                            body = json.dumps({"error": "Invalid API key"}).encode("utf-8")
                            self.send_response(401)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                            return
                        body = gzip.compress(
                            json.dumps(
                                {
                                    "user": "cabuser",
                                    "role": "member",
                                    "server_version": "2.4.0",
                                    "spec_version": "2.4",
                                    "standard_types": ["Wheel", "Logo", "GameInfo", "Topper"],
                                    "subtags": [{"id": "vpw", "name": "VPW"}],
                                }
                            ).encode("utf-8")
                        )
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Encoding", "gzip")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if parsed.path == "/api/v1/media":
                        if auth != f"Bearer {vxm_valid_key_9k}":
                            self.send_response(401)
                            self.end_headers()
                            return
                        assert qs.get("vps_id") == ["S8s42gK5"], qs
                        body = gzip.compress(
                            json.dumps(
                                {
                                    "tables": [
                                        {
                                            "folder": afm_folder_9k,
                                            "vps_id": "S8s42gK5",
                                            "media": {
                                                "Wheel": [
                                                    {
                                                        "name": "afm_wheel.png",
                                                        "url": f"{base_here}/media/afm_wheel.png",
                                                        "sha1": afm_png_sha1,
                                                        "size": len(afm_png_bytes),
                                                        "main": True,
                                                        "tags": [],
                                                    }
                                                ]
                                            },
                                        }
                                    ],
                                    "more": False,
                                }
                            ).encode("utf-8")
                        )
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Encoding", "gzip")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if parsed.path == "/api/v1/library":
                        if auth != f"Bearer {vxm_valid_key_9k}":
                            self.send_response(401)
                            self.end_headers()
                            return
                        inm = self.headers.get("If-None-Match")
                        mock_lib_if_none_match.append(inm)
                        if inm == '"c-ui-1"':
                            self.send_response(304)
                            self.send_header("ETag", '"c-ui-1"')
                            self.end_headers()
                            return
                        body = gzip.compress(
                            json.dumps(
                                {
                                    "full": True,
                                    "cursor": "c-ui-1",
                                    "tables": [
                                        {
                                            "folder": afm_folder_9k,
                                            "vps_id": "S8s42gK5",
                                            "media": {
                                                "Wheel": [
                                                    {
                                                        "name": "afm_wheel.png",
                                                        "url": f"{base_here}/media/afm_wheel.png",
                                                        "sha1": afm_png_sha1,
                                                        "size": len(afm_png_bytes),
                                                        "main": True,
                                                        "tags": [],
                                                    }
                                                ]
                                            },
                                        },
                                        {
                                            "folder": mm_folder_9k,
                                            "vps_id": "mm1997",
                                            "media": {
                                                "Wheel": [
                                                    {
                                                        "name": "mm_wheel.png",
                                                        "url": f"{base_here}/media/mm_wheel.png",
                                                        "sha1": mm_png_sha1,
                                                        "size": len(mm_png_bytes),
                                                        "main": True,
                                                        "tags": [],
                                                    }
                                                ]
                                            },
                                        },
                                    ],
                                }
                            ).encode("utf-8")
                        )
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Encoding", "gzip")
                        self.send_header("ETag", '"c-ui-1"')
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if parsed.path in {"/media/afm_wheel.png", "/media/mm_wheel.png"}:
                        mock_media_auth_headers.append(auth)
                        blob = afm_png_bytes if parsed.path.endswith("afm_wheel.png") else mm_png_bytes
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(blob)))
                        self.end_headers()
                        self.wfile.write(blob)
                        return

                    self.send_response(404)
                    self.end_headers()

            mock_vxm_httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockVpxMediaHandler)
            mock_vxm_holder.append(mock_vxm_httpd)
            mock_vxm_base = f"http://127.0.0.1:{mock_vxm_httpd.server_address[1]}"
            mock_vxm_thread = threading.Thread(target=mock_vxm_httpd.serve_forever, daemon=True)
            mock_vxm_thread.start()

            try:
                state.config_path = str(vxm_ini_path)
                state.last_popper_db = None
                state.paths["dest_tables"] = str(vxm_dest)
                state.paths["popper_media"] = str(vxm_pop_media)
                state.paths["source_popper_media"] = str(vxm_pop_media)
                state.paths["popper_db"] = ""
                state.paths["source_popper_db"] = ""
                state.manage109_ctx = None
                state.manage109_tables = []
                state._vpxmedia_base_url = mock_vxm_base
                state._vpxmedia_api_key = ""
                state._vpxmedia_api_key_source = ""
                state._vpxmedia_user = ""
                state._vpxmedia_key_error = ""
                state.options["save_vpxmedia_api_key"] = False
                state.options["vpxmedia_mirror_popper"] = True
                state.options["vpxmedia_convert_for_popper"] = True

                with urllib.request.urlopen(base + "/api/vpxmedia/status") as r:
                    vxm_st0 = json.loads(r.read().decode("utf-8"))
                assert vxm_st0["has_vpxmedia_api_key"] is False, vxm_st0
                assert vxm_st0["vpxmedia_user"] == "", vxm_st0
                assert vxm_st0["has_popper_media"] is True, vxm_st0

                # Bad key -> HTTP 400, not echoed, not saved
                try:
                    post_json(
                        "/api/vpxmedia/api-key",
                        {"api_key": vxm_bad_key_9k, "save_to_config": True},
                    )
                    raise AssertionError("Expected HTTP 400 for invalid vpxmedia API key")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 400, exc.code
                    err_body = exc.read().decode("utf-8", errors="replace")
                    assert vxm_bad_key_9k not in err_body
                with urllib.request.urlopen(base + "/api/vpxmedia/status") as r:
                    vxm_st_bad = json.loads(r.read().decode("utf-8"))
                assert vxm_st_bad["has_vpxmedia_api_key"] is False, vxm_st_bad
                assert not vxm_ini_path.exists()

                # Valid key + save_to_config=True -> 200, persisted in INI, never leaked in /status or /state
                vxm_key_res = post_json(
                    "/api/vpxmedia/api-key",
                    {"api_key": vxm_valid_key_9k, "save_to_config": True},
                )
                assert vxm_key_res["has_vpxmedia_api_key"] is True, vxm_key_res
                assert vxm_key_res["vpxmedia_user"] == "cabuser", vxm_key_res
                assert vxm_key_res["vpxmedia_api_key_source"] == "config", vxm_key_res

                with urllib.request.urlopen(base + "/api/vpxmedia/status") as r:
                    vxm_st_raw = r.read().decode("utf-8")
                assert vxm_valid_key_9k not in vxm_st_raw
                with urllib.request.urlopen(base + "/api/state") as r:
                    vxm_state_raw = r.read().decode("utf-8")
                assert vxm_valid_key_9k not in vxm_state_raw
                vxm_ini_txt = vxm_ini_path.read_text(encoding="utf-8")
                assert "save_vpxmedia_api_key = true" in vxm_ini_txt
                assert f"vpxmedia_api_key = {vxm_valid_key_9k}" in vxm_ini_txt

                # Table search -> annotated media list (installed=False)
                vxm_srch = post_json(
                    "/api/vpxmedia/table-search",
                    {"folder_name": afm_folder_9k, "vps_id": "S8s42gK5"},
                )
                assert vxm_srch["tables"][0]["media"]["Wheel"][0]["installed"] is False, vxm_srch

                # Install item -> downloads (no Authorization!), verifies SHA-1, writes medias/ + POPMedia/Wheel/
                vxm_inst = post_json(
                    "/api/vpxmedia/install-item",
                    {
                        "folder_name": afm_folder_9k,
                        "media_type": "Wheel",
                        "url": f"{mock_vxm_base}/media/afm_wheel.png",
                        "size": len(afm_png_bytes),
                        "sha1": afm_png_sha1,
                        "source_name": "afm_wheel.png",
                    },
                )
                assert vxm_inst["ok"] is True and vxm_inst["item"]["mirrored_popper"] is True, vxm_inst
                assert (vxm_dest / afm_folder_9k / "medias" / f"(Wheel) {afm_folder_9k}.png").read_bytes() == afm_png_bytes
                assert (vxm_pop_media / "Wheel" / f"{afm_vpx_stem_9k}.png").read_bytes() == afm_png_bytes
                assert mock_media_auth_headers == [None], mock_media_auth_headers

                vxm_srch2 = post_json(
                    "/api/vpxmedia/table-search",
                    {"folder_name": afm_folder_9k, "vps_id": "S8s42gK5"},
                )
                assert vxm_srch2["tables"][0]["media"]["Wheel"][0]["installed"] is True, vxm_srch2

                # Bulk plan + execute -> plans missing Medieval Madness Wheel (skips AFM), installs to medias/ + POPMedia
                vxm_plan = post_json(
                    "/api/vpxmedia/bulk-plan",
                    {"media_types": ["Wheel"], "refresh_library": True},
                )
                assert vxm_plan["ok"] is True, vxm_plan
                assert vxm_plan["library_sync"]["not_modified"] is False, vxm_plan["library_sync"]
                assert vxm_plan["summary"]["add_count"] == 1, vxm_plan["summary"]
                assert vxm_plan["summary"]["skipped_existing"] == 1, vxm_plan["summary"]
                assert vxm_plan["items"][0]["folder_name"] == mm_folder_9k, vxm_plan["items"]

                vxm_exec = post_json(
                    "/api/vpxmedia/bulk-execute",
                    {"items": vxm_plan["items"]},
                )
                assert vxm_exec["ok"] is True and vxm_exec["installed"] == 1 and vxm_exec["failed"] == 0, vxm_exec
                assert (vxm_dest / mm_folder_9k / "medias" / f"(Wheel) {mm_folder_9k}.png").read_bytes() == mm_png_bytes
                assert (vxm_pop_media / "Wheel" / f"{mm_vpx_stem_9k}.png").read_bytes() == mm_png_bytes
                assert mock_media_auth_headers == [None, None], mock_media_auth_headers

                # Second bulk-plan sends If-None-Match and receives 304 Not Modified
                vxm_plan2 = post_json(
                    "/api/vpxmedia/bulk-plan",
                    {"media_types": ["Wheel"], "refresh_library": True},
                )
                assert vxm_plan2["library_sync"]["not_modified"] is True, vxm_plan2["library_sync"]
                assert vxm_plan2["summary"]["add_count"] == 0, vxm_plan2["summary"]
                assert mock_lib_if_none_match == [None, '"c-ui-1"'], mock_lib_if_none_match

                # Clear key -> removes from memory & INI
                vxm_clr = post_json("/api/vpxmedia/api-key", {"clear": True})
                assert vxm_clr["has_vpxmedia_api_key"] is False, vxm_clr
                assert vxm_clr["vpxmedia_user"] == "", vxm_clr
                assert vxm_valid_key_9k not in vxm_ini_path.read_text(encoding="utf-8")
            finally:
                mock_vxm_httpd.shutdown()
                mock_vxm_httpd.server_close()
                mock_vxm_thread.join(timeout=2)
                state.config_path = orig_vxm_config_path
                state.last_popper_db = orig_vxm_last_popper_db
                state.paths.clear()
                state.paths.update(orig_vxm_paths)
                state.options.clear()
                state.options.update(orig_vxm_options)
                state.manage109_ctx = orig_vxm_m109_ctx
                state.manage109_tables = orig_vxm_m109_tables
                state._vpxmedia_base_url = orig_vxm_base_url
                state._vpxmedia_api_key = orig_vxm_api_key
                state._vpxmedia_api_key_source = orig_vxm_api_key_src
                state._vpxmedia_user = orig_vxm_user
                state._vpxmedia_key_error = orig_vxm_key_err
                state._vpxmedia_standard_types = orig_vxm_types
                state._vpxmedia_subtags = orig_vxm_subtags
        finally:
            httpd.shutdown()
            httpd.server_close()
            t.join(timeout=2)

        # 9c. First-launch vs returning-launch default_tab via /api/state
        first_cfg = root / "first_launch.ini"
        first_state = MigratorAppState(config_path=first_cfg, scan_root=root, no_config=True)
        first_holder: list[ThreadingHTTPServer] = []
        first_httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(first_state, lambda: first_holder[0].shutdown()),
        )
        first_holder.append(first_httpd)
        first_base = f"http://127.0.0.1:{first_httpd.server_address[1]}"
        ft = threading.Thread(target=first_httpd.serve_forever, daemon=True)
        ft.start()
        try:
            with urllib.request.urlopen(first_base + "/api/state") as r:
                fl_st = json.loads(r.read().decode("utf-8"))
            assert fl_st["config_exists"] is False, fl_st
            assert fl_st["config_loaded"] is False, fl_st
            assert fl_st["default_tab"] == "settings", fl_st

            save_req = urllib.request.Request(
                first_base + "/api/save-config",
                data=json.dumps(
                    {
                        "config_path": str(first_cfg),
                        "paths": {**fl_st["paths"], "dest_tables": str(dest_dir)},
                        "options": fl_st["options"],
                    }
                ).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-CSRF-Token": first_state.csrf_token,
                },
            )
            with urllib.request.urlopen(save_req) as r:
                fl_saved = json.loads(r.read().decode("utf-8"))
            assert fl_saved["state"]["default_tab"] == "manage", fl_saved["state"]

            with urllib.request.urlopen(first_base + "/api/state") as r:
                fl_after = json.loads(r.read().decode("utf-8"))
            assert fl_after["config_exists"] is True, fl_after
            assert fl_after["has_109_tables"] is True, fl_after
            assert fl_after["default_tab"] == "manage", fl_after

            # Verify force_dmd_ini=true in a saved INI is never auto-enabled on Web UI load
            first_cfg.write_text(
                first_cfg.read_text(encoding="utf-8").replace("force_dmd_ini = false", "force_dmd_ini = true"),
                encoding="utf-8",
            )
            reloaded = first_state.load_config(first_cfg)
            assert reloaded["options"]["force_dmd_ini"] is False, reloaded["options"]
        finally:
            first_httpd.shutdown()
            first_httpd.server_close()
            ft.join(timeout=2)

        # 10. Verify LAN PIN gate & cookie unlock
        lan_state = MigratorAppState(
            scan_root=root, no_config=True, lan_mode=True, access_pin="246810", require_pin_always=True
        )
        lan_holder: list[ThreadingHTTPServer] = []
        lan_httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(lan_state, lambda: lan_holder[0].shutdown()),
        )
        lan_holder.append(lan_httpd)
        lan_base = f"http://127.0.0.1:{lan_httpd.server_address[1]}"
        lt = threading.Thread(target=lan_httpd.serve_forever, daemon=True)
        lt.start()
        try:
            with urllib.request.urlopen(lan_base + "/") as resp:
                assert "Unlock Remote Session" in resp.read().decode("utf-8")
            try:
                urllib.request.urlopen(lan_base + "/api/state")
                raise AssertionError("Expected 401 when unauthenticated in LAN mode")
            except urllib.error.HTTPError as err:
                assert err.code == 401, err.code

            auth_req = urllib.request.Request(
                lan_base + "/auth",
                data=json.dumps({"pin": "246810"}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(auth_req) as resp:
                set_cookie = resp.headers.get("Set-Cookie", "")
                assert "vpx109_auth=" in set_cookie, set_cookie
                cookie_pair = set_cookie.split(";", 1)[0]

            authed_req = urllib.request.Request(
                lan_base + "/api/state", headers={"Cookie": cookie_pair}
            )
            with urllib.request.urlopen(authed_req) as resp:
                st = json.loads(resp.read().decode("utf-8"))
                assert st["has_browse"] is True
        finally:
            lan_httpd.shutdown()
            lan_httpd.server_close()
            lt.join(timeout=2)

        # 10b. Verify LAN session cookie is preserved across auto-update restart and popped from env
        inherited_val = lan_state.session_cookie_value
        with mock.patch.dict(os.environ, {"VPX109_RESTART_SESSION_COOKIE": inherited_val}):
            lan_state2 = MigratorAppState(
                scan_root=root, no_config=True, lan_mode=True, access_pin="246810", require_pin_always=True
            )
            assert lan_state2.session_cookie_value == inherited_val
            assert "VPX109_RESTART_SESSION_COOKIE" not in os.environ
    print("web-ui self-test passed")
    return 0
