#!/usr/bin/env python3
"""Zero-dependency Local Web UI for the VPX 10.8 -> 10.9 Cabinet Migrator.

Launches a localhost-only HTTP server (``127.0.0.1``) and opens a dark-mode
single-page interface matching ``migration_report.html``. Requires only the
Python 3.9+ standard library (with optional built-in ``tkinter`` for native
Browse folder/file dialogs).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html
import importlib.util
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import migrate_vpx109 as core


PRIMARY_PATH_KEYS: tuple[str, ...] = (
    "source_vpx",
    "source_tables",
    "source_vpinmame",
    "source_popper_db",
    "source_popper_media",
    "source_pupvideos",
)

CONFIG_OVERRIDE_MARKERS: tuple[str, ...] = (
    "DmdDevice.ini has",
    "DmdDevice.ini override needs",
    "B2STableSettings.xml; review",
    "Popper AltRunMode",
    "Popper custom launch",
    "VPinMAME registry has",
    "legacy B2S .res",
)


def _has_tkinter() -> bool:
    try:
        return importlib.util.find_spec("tkinter") is not None
    except Exception:
        return False


def browse_native_path(kind: str = "dir", initial: str = "", title: str = "Select folder") -> str | None:
    """Open a native OS folder/file picker in a short subprocess (safe on macOS & Windows)."""

    if not _has_tkinter():
        return None
    helper = (
        "import sys, os\n"
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "kind, initial, title = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "try:\n"
        "    root.attributes('-topmost', True)\n"
        "except Exception:\n"
        "    pass\n"
        "init_dir = initial if initial and os.path.isdir(initial) else (os.path.dirname(initial) if initial and os.path.isfile(initial) else '')\n"
        "if kind == 'file':\n"
        "    picked = filedialog.askopenfilename(title=title, initialdir=init_dir or None)\n"
        "else:\n"
        "    picked = filedialog.askdirectory(title=title, initialdir=init_dir or None)\n"
        "root.destroy()\n"
        "if picked:\n"
        "    print(picked)\n"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", helper, kind, initial, title],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout.strip()
    return out or None


def _open_local_path(target: Path) -> bool:
    """Open a file or folder in the user's default browser / file manager."""

    try:
        if target.suffix.casefold() in {".html", ".htm"}:
            return bool(webbrowser.open(target.resolve().as_uri()))
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
            return True
        subprocess.Popen(["xdg-open", str(target)])
        return True
    except Exception:
        return False


def detect_lan_ips() -> list[str]:
    """Return non-loopback IPv4 addresses for displaying LAN URLs in ``--lan`` mode."""

    ips: list[str] = []
    # Primary outbound interface via UDP routing-table lookup (sends zero packets)
    for probe in (("10.255.255.255", 1), ("192.168.1.1", 80), ("8.8.8.8", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.2)
            sock.connect(probe)
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
        except OSError:
            pass
        finally:
            sock.close()
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def _fs_quick_roots() -> list[dict[str, str]]:
    """Quick-jump drive/root shortcuts for the built-in Cabinet Folder Browser."""

    roots: list[dict[str, str]] = []
    if sys.platform == "win32":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = f"{letter}:\\"
            try:
                if Path(drive).is_dir():
                    roots.append({"label": drive, "path": drive})
            except OSError:
                continue
    else:
        roots.append({"label": "/", "path": "/"})
        if sys.platform == "darwin" and Path("/Volumes").is_dir():
            roots.append({"label": "/Volumes", "path": "/Volumes"})
        home = Path.home()
        if home.is_dir():
            roots.append({"label": "Home", "path": str(home)})
    return roots


def list_cabinet_fs(raw_path: str = "", kind: str = "dir") -> dict[str, Any]:
    """Browse drives, folders, and files on the cabinet host for the web folder modal."""

    roots = _fs_quick_roots()
    cleaned = (raw_path or "").strip()
    note = ""

    if not cleaned:
        if sys.platform == "win32":
            return {
                "current": "",
                "parent": "",
                "roots": roots,
                "entries": [
                    {"name": r["label"], "path": r["path"], "is_dir": True, "size": ""}
                    for r in roots
                ],
                "note": "Select a drive on the cabinet.",
            }
        target = Path("/Volumes") if (sys.platform == "darwin" and Path("/Volumes").is_dir()) else Path.home()
    else:
        target = Path(cleaned)
        try:
            if target.is_file():
                target = target.parent
            elif not target.exists():
                orig = str(target)
                probe = target
                while probe != probe.parent and not probe.exists():
                    probe = probe.parent
                if probe.is_dir():
                    target = probe
                    note = f"Showing nearest existing folder for '{orig}'."
                else:
                    return {
                        "current": "",
                        "parent": "",
                        "roots": roots,
                        "entries": [
                            {"name": r["label"], "path": r["path"], "is_dir": True, "size": ""}
                            for r in roots
                        ],
                        "note": f"Path not found: {orig}",
                    }
        except OSError as exc:
            return {
                "current": "",
                "parent": "",
                "roots": roots,
                "entries": [
                    {"name": r["label"], "path": r["path"], "is_dir": True, "size": ""}
                    for r in roots
                ],
                "note": str(exc),
            }

    try:
        resolved = target.resolve()
    except OSError:
        resolved = target

    parent_str = "" if resolved == resolved.parent else str(resolved.parent)
    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    try:
        for child in resolved.iterdir():
            if child.name == ".DS_Store":
                continue
            try:
                is_dir = child.is_dir()
            except OSError:
                continue
            if is_dir:
                dirs.append({"name": child.name, "path": str(child), "is_dir": True, "size": ""})
            elif kind == "file":
                try:
                    sz = core.format_bytes(child.stat().st_size)
                except OSError:
                    sz = ""
                files.append({"name": child.name, "path": str(child), "is_dir": False, "size": sz})
    except OSError as exc:
        note = f"Could not list folder: {exc}"

    dirs.sort(key=lambda e: e["name"].casefold())
    files.sort(key=lambda e: e["name"].casefold())
    return {
        "current": str(resolved),
        "parent": parent_str,
        "roots": roots,
        "entries": dirs + files,
        "note": note,
    }


def render_pin_login_html(error_msg: str = "") -> str:
    """Dark-mode 6-digit PIN gate shown to remote LAN browsers before unlocking the UI."""

    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VPX 10.9 Migrator &mdash; Remote PIN</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center; padding:20px; background:#0f131a; color:#e6edf3; font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }}
  .box {{ background:#171d27; border:1px solid #283244; border-radius:12px; padding:24px; max-width:380px; width:100%; }}
  h1 {{ margin:0 0 6px; font-size:19px; }}
  .sub {{ color:#8b97a8; font-size:13px; margin-bottom:16px; }}
  input {{ width:100%; box-sizing:border-box; background:#121720; color:#e6edf3; border:1px solid #283244; border-radius:8px; padding:11px 12px; font-size:20px; letter-spacing:.25em; text-align:center; margin-bottom:12px; }}
  input:focus {{ outline:none; border-color:#58a6ff; }}
  button {{ width:100%; background:#58a6ff; color:#0b1117; border:none; border-radius:8px; padding:10px 14px; font-size:14px; font-weight:600; cursor:pointer; }}
  button:hover {{ background:#79b8ff; }}
  .err {{ background:rgba(248,81,73,.14); border:1px solid rgba(248,81,73,.4); color:#ffa198; padding:8px 10px; border-radius:6px; font-size:13px; margin-bottom:12px; }}
</style>
</head>
<body>
<form class="box" method="post" action="/auth">
  <h1>VPX 10.9 Cabinet Migrator</h1>
  <div class="sub">Enter the 6-digit session PIN shown in the cabinet terminal to connect remotely.</div>
  {err_html}
  <input name="pin" type="text" inputmode="numeric" autocomplete="one-time-code" placeholder="000000" maxlength="16" autofocus required>
  <button type="submit">Unlock Remote Session</button>
</form>
</body>
</html>
"""


def _default_options() -> dict[str, Any]:
    return {
        "mode": "copy",
        "recursive": False,
        "include_tests": False,
        "copy_media": True,
        "update_media": False,
        "skip_menu_media": False,
        "empty_vpreg": False,
        "split_parents": True,
        "parked_b2s": "auto",
        "fulldmd_mode": "pup-video",
        "migrate_dmd_positions": True,
        "force_dmd_ini": False,
        "generate_nix": False,
        "dmd_origin": "",
        "html_report": True,
    }


def _merge_options(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    opts = dict(base)
    for opt_key in _default_options():
        if opt_key in incoming:
            opts[opt_key] = incoming[opt_key]
    if "fulldmd_mode" in incoming:
        opts["fulldmd_mode"] = core.normalize_fulldmd_mode(
            str(incoming.get("fulldmd_mode") or ""),
            generate_nix=bool(incoming.get("generate_nix", opts.get("generate_nix", False))),
        )
    elif bool(incoming.get("generate_nix", False)):
        opts["fulldmd_mode"] = "nix"
    opts["generate_nix"] = opts.get("fulldmd_mode") == "nix"
    return opts


def _describe_paths(paths: dict[str, str], provenance: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    prov = provenance or {}
    for key, label, kind in core.PATH_CONFIG_KEYS:
        raw = (paths.get(key) or "").strip()
        p = Path(raw) if raw else None
        exists = False
        summary = ""
        if p is not None:
            try:
                exists = p.is_file() if kind == "file" else p.is_dir()
                if exists:
                    summary = core._summarize_path(key, p)
            except OSError:
                exists = False
        meta[key] = {
            "key": key,
            "label": label,
            "kind": kind,
            "primary": key in PRIMARY_PATH_KEYS,
            "exists": exists,
            "source": prov.get(key, "configured" if raw else "not set"),
            "summary": summary,
        }
    return meta


def _serialize_plan(
    plan: core.TablePlan,
    mode_label: str,
    *,
    migrated: bool = False,
    partial_new: int = 0,
    popper_status: core.PopperTransitionSnapshot | None = None,
    verify_entry: dict[str, str] | None = None,
    local_activity: tuple[int, str] = (0, ""),
) -> dict[str, Any]:
    actions, infos = core.split_warnings(plan.warnings)
    tags: list[str] = []
    tags.append("migrated" if migrated else "pending")
    if actions or plan.error:
        tags.append("action-needed")
    if infos:
        tags.append("info-notes")
    if any(m.startswith("ROM ") for m in plan.missing):
        tags.append("missing-rom")
    if "directb2s" in plan.missing:
        tags.append("missing-b2s")
    if any(".pac" in w for w in plan.warnings):
        tags.append("pac")
    if any("VPinSPA" in w for w in plan.warnings):
        tags.append("vpinspa")
    if any("PlayMusic" in w for w in plan.warnings):
        tags.append("dyn-music")
    if any(any(m in w for m in CONFIG_OVERRIDE_MARKERS) for w in plan.warnings):
        tags.append("config-override")
    vpreg_tr = next((t for t in plan.transfers if t.kind == "vpreg"), None)
    vpreg_badge = "empty"
    if vpreg_tr is not None:
        if "split from" in vpreg_tr.note:
            tags.append("split-vpreg")
            vpreg_badge = "split"
        elif "shared" in vpreg_tr.note:
            vpreg_badge = "shared"
    if plan.error or any(t.status == "error" for t in plan.transfers):
        tags.append("errors")

    snap = popper_status or core.PopperTransitionSnapshot()
    base_cf = plan.vpx.name.casefold()
    stem_cf = plan.stem.casefold()
    g108 = snap.games_108.get(base_cf) or snap.games_108.get(stem_cf)
    g109 = snap.games_109.get(base_cf) or snap.games_109.get(stem_cf)
    in_popper_108 = g108 is not None
    in_popper_109 = g109 is not None
    plays_109 = g109.plays if g109 is not None else 0
    last_played_109 = g109.last_played if (g109 is not None and g109.plays > 0) else ""
    loc_plays, loc_last = local_activity
    if plays_109 == 0 and (migrated or partial_new > 0) and loc_plays > 0:
        prev_plays = g108.plays if g108 is not None else 0
        prev_last = g108.last_played if g108 is not None else ""
        if loc_plays > prev_plays or (loc_last and prev_last and loc_last > prev_last):
            plays_109 = loc_plays - prev_plays if loc_plays > prev_plays else 1
            last_played_109 = loc_last
    verify_status = str((verify_entry or {}).get("status") or "")
    verify_note = str((verify_entry or {}).get("note") or "")
    if in_popper_109:
        tags.append("in-popper-109")
    elif migrated or partial_new > 0:
        tags.append("not-in-popper-109")
    if plays_109 > 0:
        tags.append("played-109")
    if verify_status == "verified":
        tags.append("verified")
    elif verify_status == "needs_fix":
        tags.append("needs-fix")

    ordered_transfers = (
        sorted(plan.transfers, key=lambda t: (1 if t.already_exists else 0))
        if partial_new > 0
        else plan.transfers
    )
    transfers_out: list[dict[str, Any]] = []
    for tr in ordered_transfers:
        rel = tr.dest.relative_to(plan.dest_dir).as_posix()
        note = ""
        if tr.kind == "info":
            note = tr.note or ("from Popper" if plan.used_popper else "generated")
        elif tr.note and tr.kind != "alias":
            note = tr.note
        transfers_out.append(
            {
                "action": tr.action,
                "rel": rel,
                "kind": tr.kind,
                "note": note,
                "size_bytes": tr.size_bytes,
                "size": core.format_bytes(tr.size_bytes) if tr.size_bytes else "",
                "exists": bool(tr.already_exists),
                "status": tr.status,
            }
        )

    exec_counts = {
        "copied": sum(1 for t in plan.transfers if t.status == "copied"),
        "moved": sum(1 for t in plan.transfers if t.status == "moved"),
        "hardlinked": sum(1 for t in plan.transfers if t.status == "hardlinked"),
        "created": sum(1 for t in plan.transfers if t.status in {"created", "updated"}),
        "removed": sum(1 for t in plan.transfers if t.status == "removed"),
        "skipped": sum(1 for t in plan.transfers if t.status.startswith("skipped")),
        "failed": sum(1 for t in plan.transfers if t.status == "error"),
    }

    return {
        "stem": plan.stem,
        "selected": False if migrated else plan.selected,
        "migrated": bool(migrated),
        "partial_new": int(partial_new),
        "size_bytes": plan.size_bytes,
        "size": core.format_bytes(plan.size_bytes),
        "new_disk_bytes": plan.new_disk_bytes,
        "new_disk": core.format_bytes(plan.new_disk_bytes),
        "mode_label": mode_label,
        "rom": plan.rom or "",
        "rom_source": plan.rom_source or "",
        "base_rom": plan.base_rom or "",
        "parent_roms": list(plan.parent_roms),
        "alternate_roms": list(plan.alternate_roms),
        "pup_pack": plan.pup_pack or "",
        "vpreg": vpreg_badge,
        "actions": actions,
        "infos": infos,
        "missing": list(plan.missing),
        "error": plan.error or "",
        "tags": tags,
        "transfers": transfers_out,
        "transfer_count": len(transfers_out),
        "exec_counts": exec_counts,
        "in_popper_108": in_popper_108,
        "in_popper_109": in_popper_109,
        "plays_109": int(plays_109),
        "last_played_109": last_played_109,
        "verify_status": verify_status,
        "verify_note": verify_note,
    }


def _build_checklist(
    plans: list[core.TablePlan],
    dest_tables: Path | None,
    *,
    dmd_global: str | None = None,
    screenres: str | None = None,
    dof_check: core.DofCheckResult | None = None,
    orphans: list[str] | None = None,
) -> list[dict[str, Any]]:
    dest_label = str(dest_tables) if dest_tables else core.DEFAULT_DEST_TABLES
    root_label = str(dest_tables.parent) if dest_tables else r"C:\VisualPinball109"

    missing_rom_tables = sum(1 for p in plans if any(m.startswith("ROM ") for m in p.missing))
    pac_tables = sum(1 for p in plans if any(".pac" in w for w in p.warnings))
    vpinspa_tables = sum(1 for p in plans if any("VPinSPA" in w for w in p.warnings))
    config_override_tables = sum(
        1 for p in plans if any(any(m in w for m in CONFIG_OVERRIDE_MARKERS) for w in p.warnings)
    )
    dyn_music_tables = sum(1 for p in plans if any("PlayMusic" in w for w in p.warnings))

    esc = html.escape
    screenres_note = (
        f" <em>(Legacy <code>ScreenRes.txt</code>: <code>{esc(screenres)}</code>)</em>"
        if screenres
        else ""
    )
    dmd_note = (
        f" <em>(Legacy <code>DmdDevice.ini [virtualdmd]</code>: <code>{esc(dmd_global)}</code>)</em>"
        if dmd_global
        else ""
    )
    items: list[dict[str, Any]] = [
        {
            "id": "install-109",
            "html": (
                f"Verify VPX 10.9 x64 (BGFX) is installed in <code>{esc(root_label)}</code> alongside your "
                "existing 10.8 install (if not already installed, install and launch it once so it creates "
                "<code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code>). Settings stay isolated from 10.8; "
                "for a custom local folder pass <code>-PrefPath \"&lt;folder&gt;\"</code> instead of "
                "placing an empty <code>VPinballX.ini</code> next to the exe."
            ),
            "jump": None,
        },
        {
            "id": "configure-109",
            "html": (
                f"Launch <code>VPinballX_BGFX64.exe</code> once, point Tables to <code>{esc(dest_label)}</code>, "
                "and configure <strong>Displays (F12)</strong>, <strong>SDL Input</strong>, "
                "<strong>Audio/SSF</strong>, and built-in <strong>Plugins</strong> "
                f"(PinMAME, B2S, ScoreView, Serum, VNI, AltSound, FlexDMD, PUP, DOF).{screenres_note}"
            ),
            "jump": None,
        },
        {
            "id": "configure-scoreview",
            "html": (
                "<strong>Set Display &amp; Renderer Priorities once globally (Windowed ScoreView):</strong> VPX 10.9 "
                "renders PinMAME, FlexDMD, and 3-screen B2S DMDs through its built-in <strong>ScoreView</strong> "
                "window (not Freezy's <code>DmdDevice.ini</code>). Launch a B2S table, press <strong>F12</strong> "
                "(so <strong>B2S Backglass &amp; FullDMD</strong> appears), keep ScoreView in "
                "<strong>Windowed</strong> mode, and set global <strong>Renderer priorities</strong>: "
                "<strong>ScoreView</strong> (<code>Nixie = 30</code>, <code>B2S = 20</code>, "
                "<code>PUP = 10</code>, <code>Frontend = 0</code>; self-contained 3-screen B2S tables like "
                "Taxi/Diner get per-table <code>Priority.B2S = 40</code>), <strong>Backglass</strong> "
                "(<code>PUP = 30</code>, <code>B2S = 20</code>, <code>Nixie = 10</code>, "
                "<code>Frontend = 0</code> so Frontend images never cover live B2S/PUP backglasses), and "
                "<strong>Topper</strong> (<code>PUP = 20</code>, <code>Nixie = 10</code>, "
                "<code>Frontend = 0</code>). <strong>Save globally</strong> "
                f"to <code>VPinballX.ini</code>.{dmd_note}"
            ),
            "jump": None,
        },
        {
            "id": "dof-global",
            "html": core.format_dof_checklist_html(dof_check),
            "jump": None,
        },
        {
            "id": "popper-emu",
            "html": (
                "<strong>Add VPX 10.9 to PinUP Popper:</strong> With Popper closed, use opt-in "
                "<strong>Add Migrated to Popper 10.9</strong> in the Web UI (or <code>--popper-add-109 --execute</code>) "
                "to automatically create <code>Visual Pinball X 10.9</code> sharing your existing "
                "<code>POPMedia</code> folder, clear <code>KeepDisplays</code> on 10.9 (pass "
                "<code>--popper-keep-displays</code> to keep 10.8's overlays), clone playlists + "
                "<code>GamesExtra</code>, and add a 10.9 SQL playlist (with an automatic <code>PUPDatabase.db</code> backup) "
                "&mdash; <em>or</em> add the emulator manually launching "
                "<code>VPinballX_BGFX64.exe -play \"[GAMEFULLNAME]\"</code> with <strong>subfolder scanning</strong> enabled."
            ),
            "jump": None,
        },
        {
            "id": "popper-sql",
            "html": (
                "<strong>Verify &amp; Retire from 10.8 gradually:</strong> Test migrated tables in VPX 10.9 across sessions "
                "and mark them <strong>Verified</strong> (saved in <code>migration_state.json</code>), then use "
                "<strong>Retire Verified from 10.8</strong> in the Web UI (or <code>--retire-from-108 --execute</code>) "
                "to stage verified 10.8 files into <code>_retired_to_109/</code> (with <strong>1-click Restore</strong> / "
                "<code>--restore-retired</code>) and merge play stats &amp; <code>HighScores</code> into 10.9 "
                "&mdash; or optionally widen your 10.8 Popper playlist SQL manually to include both emulator IDs while testing."
            ),
            "jump": None,
        },
    ]
    pup_fulldmd_tables = sum(1 for p in plans if any(t.kind == "pup_fulldmd_cfg" for t in p.transfers))
    nix_tables = sum(1 for p in plans if any(t.kind == "nix" for t in p.transfers))
    orphan_html = core.format_orphan_sidecars_html(orphans or [])
    if orphan_html:
        items.append({"id": "orphan-sidecars", "html": orphan_html, "jump": None})
    if pup_fulldmd_tables:
        items.append(
            {
                "id": "fulldmd-pup-video",
                "html": (
                    f"<strong>Animated Video FullDMD PuP-Packs for {pup_fulldmd_tables} table(s):</strong> "
                    "These tables use native VPX 10.9 looping Screen 5 PuP-Packs (<code>pupvideos/&lt;rom&gt;/</code>, "
                    "per-table <code>Priority.PUP = 40</code>, and <code>displays.pup</code>) &mdash; "
                    "<strong>no <code>VPinballX_Popper.ini</code> dual-profile needed</strong>. Just leave "
                    "<code>KeepDisplays</code> cleared on your 10.9 Popper emulator (the default in "
                    "<strong>Add Migrated to Popper 10.9</strong> / <code>--popper-add-109</code>) so Popper doesn't "
                    "decode videos underneath VPX."
                ),
                "jump": None,
            }
        )
    if nix_tables:
        items.append(
            {
                "id": "nix-dual-mode",
                "html": (
                    f"<strong>Static PNG FullDMD (<code>.nix</code>) for {nix_tables} table(s):</strong> "
                    "With ScoreView in <strong>Windowed</strong> mode sized to your full 3rd screen (e.g. "
                    "<code>1920x1080</code> at <code>X=0, Y=0</code>), VPX 10.9 displays the 16:9 static "
                    "<code>(Nixie)</code> PNG background from <code>&lt;TableName&gt;.nix</code> out of the box with "
                    "<strong>no extra INI needed</strong>. A separate <code>VPinballX_Popper.ini</code> "
                    "(<code>[Global] ProfileName = _Popper</code> + 4:1 Windowed ScoreView cutout, launched with "
                    "<code>-Ini \"%APPDATA%\\VPinballX\\10.9\\VPinballX_Popper.ini\" -play \"[GAMEFULLNAME]\"</code>) "
                    "is <strong>only needed if</strong> you keep Popper's <code>KeepDisplays</code> animated video "
                    "playing behind the DMD instead of the static 16:9 PNG."
                ),
                "jump": None,
            }
        )
    if missing_rom_tables:
        items.append(
            {
                "id": "review-roms",
                "html": (
                    f"Resolve <strong>{missing_rom_tables}</strong> table(s) with missing PinMAME ROMs "
                    "(add missing ROM zips or <code>VPMAlias.txt</code> entries)."
                ),
                "jump": "missing-rom",
            }
        )
    if pac_tables:
        items.append(
            {
                "id": "review-pac",
                "html": (
                    f"Replace or decrypt <strong>{pac_tables}</strong> encrypted <code>.pac</code> "
                    "colorization(s) with <code>.pal</code>+<code>.vni</code> or Serum <code>.cRZ</code> "
                    "(VPX 10.9's native VNI plugin does not load <code>.pac</code>)."
                ),
                "jump": "pac",
            }
        )
    if vpinspa_tables:
        items.append(
            {
                "id": "review-vpinspa",
                "html": (
                    f"Check <strong>{vpinspa_tables}</strong> legacy <code>VPinSPA.Controller</code> "
                    "table(s) (not supported by VPX 10.9's built-in PinMAME plugin)."
                ),
                "jump": "vpinspa",
            }
        )
    if config_override_tables:
        items.append(
            {
                "id": "review-overrides",
                "html": (
                    f"Review <strong>{config_override_tables}</strong> table(s) with legacy config overrides "
                    "(<code>DmdDevice.ini</code>, <code>B2STableSettings.xml</code>, Popper "
                    "<code>AltRunMode</code>/<code>ALTEXE</code>, or <code>.res</code>). Setting ScoreView "
                    "globally above covers most <code>DmdDevice.ini</code> entries &mdash; only add per-table "
                    "F12 overrides for special layouts (e.g., hiding the DMD for a PuP-Pack)."
                ),
                "jump": "config-override",
            }
        )
    if dyn_music_tables:
        items.append(
            {
                "id": "review-music",
                "html": (
                    f"Verify audio playback on <strong>{dyn_music_tables}</strong> table(s) with dynamic "
                    "<code>PlayMusic</code> calls."
                ),
                "jump": "dyn-music",
            }
        )
    return items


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
        self.session_cookie_value = secrets.token_urlsafe(32)
        self.require_pin_always = bool(require_pin_always)
        self.lan_urls: list[str] = []
        self.has_browse = True
        self.config_path = str(config_path or Path(core.DEFAULT_CONFIG_NAME))
        self.scan_root = str(scan_root) if scan_root else ""
        self.paths: dict[str, str] = {k: "" for k, _lbl, _kind in core.PATH_CONFIG_KEYS}
        self.paths["dest_tables"] = ""
        self.paths["report"] = ""
        self._last_suggested_dest: str = ""
        self.provenance: dict[str, str] = {}
        self.options: dict[str, Any] = _default_options()
        self.exclude: set[str] = set()
        self.rom_overrides: dict[str, str] = {}
        self.pup_overrides: dict[str, str] = {}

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
        args.media_only = bool(media_only)
        args.update_media = bool(options.get("update_media", False))
        if args.media_only:
            args.no_media = False
        args.skip_menu_media = bool(options.get("skip_menu_media", False))
        args.empty_vpreg = bool(options.get("empty_vpreg", False))
        args.no_split_parents = not bool(options.get("split_parents", True))
        args.parked_b2s = str(options.get("parked_b2s", "auto")).strip() or "auto"
        fulldmd_mode = core.normalize_fulldmd_mode(
            str(options.get("fulldmd_mode") or ""),
            generate_nix=bool(options.get("generate_nix", False)),
        )
        args.fulldmd_mode = fulldmd_mode
        args.generate_nix = fulldmd_mode == "nix"
        args.migrate_dmd_positions = bool(options.get("migrate_dmd_positions", True))
        args.force_dmd_ini = bool(options.get("force_dmd_ini", False))
        args.dmd_origin = str(options.get("dmd_origin", "") or "").strip() or None
        args.no_html = not bool(options.get("html_report", True))
        args.execute = bool(execute)
        args.dry_run = not execute

        args._config_exclude = set(self.exclude)
        args._config_rom_overrides = dict(self.rom_overrides)
        args._config_pup_overrides = dict(self.pup_overrides)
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
                    self.options = _merge_options(self.options, saved_opts)
                    restored_options = True
            return {
                "paths": dict(self.paths),
                "path_meta": _describe_paths(self.paths, self.provenance),
                "scan_root": self.scan_root,
                "options": dict(self.options),
                "restored_options": restored_options,
                "resume_hint": self._resume_hint(),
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
            self.options = _merge_options(_default_options(), loaded.options)
            self.exclude = set(loaded.exclude)
            self.rom_overrides = dict(loaded.rom_overrides)
            self.pup_overrides = dict(loaded.pup_overrides)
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
            self.options = _merge_options(self.options, options)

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
                skip_menu_media=bool(self.options.get("skip_menu_media", False)),
                empty_vpreg=bool(self.options.get("empty_vpreg", False)),
                split_parents=bool(self.options.get("split_parents", True)),
                parked_b2s=str(self.options.get("parked_b2s", "auto")),
                migrate_dmd_positions=bool(self.options.get("migrate_dmd_positions", True)),
                force_dmd_ini=bool(self.options.get("force_dmd_ini", False)),
                generate_nix=bool(self.options.get("generate_nix", False)),
                dmd_origin=str(self.options.get("dmd_origin", "") or ""),
                html_report=bool(self.options.get("html_report", True)),
                fulldmd_mode=str(self.options.get("fulldmd_mode", "pup-video")),
            )
            if self.paths["report"]:
                content = content.replace("report =\n", f"report = {self.paths['report']}\n", 1)
            # Preserve any user-defined [exclude], [rom_overrides], [pup_overrides]
            if self.exclude:
                block = "\n".join(f"{name} = true" for name in sorted(self.exclude))
                content = content.replace(
                    "# Example Test Table = true",
                    f"# Example Test Table = true\n{block}",
                    1,
                )
            if self.rom_overrides:
                block = "\n".join(f"{k} = {v}" for k, v in sorted(self.rom_overrides.items()))
                content = content.replace(
                    "# My Modded Table = afm_113b",
                    f"# My Modded Table = afm_113b\n{block}",
                    1,
                )
            if self.pup_overrides:
                block = "\n".join(f"{k} = {v}" for k, v in sorted(self.pup_overrides.items()))
                content = content.replace(
                    "# My Modded Table = my_pup_folder",
                    f"# My Modded Table = my_pup_folder\n{block}",
                    1,
                )

            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            core._atomic_write_bytes(cfg_path, content.encode("utf-8"))
            return {"saved": str(cfg_path.resolve())}

    def _hardlink_issue(self) -> str | None:
        src_key = "source_popper_media" if self.last_media_only else "source_tables"
        src_raw = (self.paths.get(src_key) or "").strip()
        dst_raw = str(self.last_dest) if self.last_dest else (self.paths.get("dest_tables") or "").strip()
        if not src_raw or not dst_raw:
            return None if sys.platform == "win32" else core.hardlink_execution_issue(Path("."), Path("."))
        return core.hardlink_execution_issue(Path(src_raw), Path(dst_raw))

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
        raw = (self.paths.get("source_popper_db") or "").strip()
        if raw and Path(raw).is_file():
            return Path(raw)
        return None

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
                if g109.plays > 0:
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
        played = len({g.game_id for g in snap.games_109.values() if g.plays > 0})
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

    def get_state_payload(self, include_tables: bool = True) -> dict[str, Any]:
        with self.lock:
            if include_tables and self.last_plans and self.job["status"] != "running":
                self._refresh_transition_meta()
            est = self.last_size_estimate
            mode_label = est.mode_label if est is not None else str(self.options.get("mode", "copy"))
            payload: dict[str, Any] = {
                "config_path": self.config_path,
                "scan_root": self.scan_root,
                "paths": dict(self.paths),
                "path_meta": _describe_paths(self.paths, self.provenance),
                "options": dict(self.options),
                "has_browse": self.has_browse,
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
            self.options = _merge_options(self.options, options)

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
                plans, bool(args.move), hardlink=bool(args.hardlink)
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

    def check_vpx109_ini(self, ini_path_str: str = "") -> dict[str, Any]:
        """Inspect VPX 10.9 global ``VPinballX.ini`` (auto-detected or explicit path)."""

        with self.lock:
            dest_tables = self.last_dest or (
                Path(self.paths["dest_tables"]) if self.paths.get("dest_tables") else None
            )
            explicit = Path(ini_path_str.strip()) if ini_path_str.strip() else None
            ini_path = core.find_vpx109_ini(explicit, dest_tables)
            vpx_root = Path(self.paths["source_vpx"]) if self.paths.get("source_vpx") else None
            is_backup = core._is_backup_source(vpx_root, self.scan_root) if explicit is None else False
            check = core.inspect_vpx109_ini(
                ini_path,
                dest_tables=dest_tables,
                dof_check=self.last_dof_check,
                default_dmd_monitor=self.last_dmd_monitor,
                display_ids_by_origin=self.last_vpx109_display_ids,
                off_cabinet=is_backup,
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
            current_check = core.inspect_vpx109_ini(
                ini_path,
                dest_tables=dest_tables,
                dof_check=self.last_dof_check,
                default_dmd_monitor=self.last_dmd_monitor,
                display_ids_by_origin=self.last_vpx109_display_ids,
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
            if not self.last_plans or self.last_dest is None:
                raise ValueError("Run a scan first before importing tables into PinUP Popper.")
            db = self._resolved_popper_db()
            if db is None or not db.is_file():
                raise ValueError("Popper PUPDatabase.db was not found. Configure its path in Step 1.")
            if stems:
                wanted = {s.casefold() for s in stems}
                target_plans = [p for p in self.last_plans if p.stem.casefold() in wanted]
            else:
                target_plans = list(self.last_plans)
            try:
                res = core.execute_popper_add_109(
                    db,
                    target_plans,
                    self.last_dest,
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
                self._refresh_transition_meta()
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

    def plan_retire(
        self,
        *,
        stems: list[str] | None = None,
        retire_popper_db: bool = True,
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
                for transfer in plan.transfers:
                    try:
                        status = core.execute_transfer(transfer, dry_run=False)
                    except OSError as exc:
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


def render_spa_html(
    csrf_token: str, *, lan_mode: bool = False, lan_urls: list[str] | None = None
) -> str:
    """Return the self-contained dark-mode single-page web application HTML."""

    token_json = json.dumps(csrf_token)
    mode_badge = (
        '<span class="badge b-shared">LAN Remote Mode</span>'
        if lan_mode
        else '<span class="badge b-split">Local Web UI</span>'
    )
    lan_hint = ""
    if lan_mode and lan_urls:
        escaped_urls = ", ".join(f"<code>{html.escape(u)}</code>" for u in lan_urls)
        lan_hint = f" &middot; Remote URL: {escaped_urls}"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VPX 10.9 Cabinet Migrator</title>
<style>
  :root {{
    --bg:#0f131a; --card:#171d27; --card2:#121720; --border:#283244;
    --text:#e6edf3; --muted:#8b97a8; --accent:#58a6ff; --warn:#e3b341;
    --err:#f85149; --ok:#3fb950; --miss:#ff9b71;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:20px 20px 140px; background:var(--bg); color:var(--text); font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }}
  h1 {{ margin:0; font-size:21px; display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
  h2 {{ margin:0 0 10px; font-size:15px; font-weight:600; }}
  .topbar {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap; margin-bottom:16px; }}
  .subtitle {{ color:var(--muted); margin-top:4px; font-size:13px; }}
  .top-actions {{ display:flex; gap:8px; flex-wrap:wrap; }}
  .panel {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px; margin-bottom:16px; }}
  .panel.is-locked {{ border-color:#202938; }}
  .panel.is-locked .lockable {{ opacity:.62; }}
  .panel-header {{ display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:12px; }}
  .toggle.disabled {{ opacity:.5; cursor:not-allowed; }}
  .row {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
  .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(340px,1fr)); gap:12px; }}
  .field {{ display:flex; flex-direction:column; gap:4px; }}
  .field label {{ font-size:12px; color:var(--muted); display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .field .status-dot {{ display:inline-flex; align-items:center; gap:5px; font-size:11px; }}
  .dot {{ width:7px; height:7px; border-radius:50%; display:inline-block; background:var(--muted); }}
  .dot-ok {{ background:var(--ok); }}
  .dot-miss {{ background:var(--warn); }}
  .input-row {{ display:flex; gap:6px; }}
  input[type=text], input[type=search], select {{
    background:var(--card2); color:var(--text); border:1px solid var(--border);
    border-radius:6px; padding:7px 10px; font-size:13px; width:100%;
  }}
  input[type=text]:focus, input[type=search]:focus, select:focus {{ outline:none; border-color:var(--accent); }}
  button {{
    background:var(--card2); color:var(--text); border:1px solid var(--border);
    border-radius:6px; padding:7px 12px; font-size:13px; cursor:pointer; font-weight:500;
  }}
  button:hover:not(:disabled) {{ border-color:#44546e; background:#1c2432; }}
  button:disabled {{ opacity:.45; cursor:not-allowed; }}
  .btn-primary {{ background:var(--accent); color:#0b1117; border-color:var(--accent); font-weight:600; }}
  .btn-primary:hover:not(:disabled) {{ background:#79b8ff; border-color:#79b8ff; }}
  .btn-ok {{ background:var(--ok); color:#0b1117; border-color:var(--ok); font-weight:600; }}
  .btn-ok:hover:not(:disabled) {{ background:#56d364; border-color:#56d364; }}
  .btn-danger {{ background:rgba(248,81,73,.16); color:#ff8078; border-color:rgba(248,81,73,.4); }}
  .btn-danger:hover:not(:disabled) {{ background:rgba(248,81,73,.28); }}
  .btn-sm {{ padding:5px 9px; font-size:12px; white-space:nowrap; }}
  .mode-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:10px; margin-bottom:12px; }}
  .mode-card {{
    display:flex; gap:10px; align-items:flex-start; padding:10px 12px; border-radius:8px;
    background:var(--card2); border:1px solid var(--border); cursor:pointer;
  }}
  .mode-card.active {{ border-color:var(--accent); background:rgba(88,166,255,.08); }}
  .mode-card input {{ margin-top:3px; accent-color:var(--accent); }}
  .mode-title {{ font-weight:600; font-size:13px; }}
  .mode-desc {{ font-size:12px; color:var(--muted); margin-top:2px; }}
  .toggle-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:8px; margin-bottom:12px; }}
  .toggle {{ display:flex; align-items:center; gap:8px; font-size:13px; padding:6px 9px; border-radius:6px; background:var(--card2); border:1px solid #202938; cursor:pointer; }}
  .toggle input {{ accent-color:var(--accent); }}
  .opt-group {{ background:rgba(15,19,26,.45); border:1px solid #222c3c; border-radius:8px; padding:11px 12px; margin-bottom:10px; }}
  .opt-group-title {{ font-size:12px; font-weight:700; color:#b8c7dc; text-transform:uppercase; letter-spacing:.04em; margin:0 0 8px; }}
  .opt-card {{ display:flex; align-items:flex-start; gap:9px; padding:8px 10px; border-radius:7px; background:var(--card2); border:1px solid #202938; cursor:pointer; }}
  .opt-card input {{ margin-top:3px; accent-color:var(--accent); flex:0 0 auto; }}
  .opt-card.disabled {{ opacity:.5; cursor:not-allowed; }}
  .opt-title {{ font-weight:600; font-size:13px; color:var(--text); }}
  .opt-desc {{ font-size:11.5px; color:var(--muted); margin-top:2px; line-height:1.35; }}
  details.adv {{ margin-top:12px; }}
  details.adv > summary {{ cursor:pointer; color:var(--accent); font-size:13px; font-weight:500; user-select:none; }}
  .progress-wrap {{ display:none; padding:10px 20px 8px; border-bottom:1px solid var(--border); }}
  .progress-wrap.visible {{ display:block; }}
  .progress-bar-bg {{ height:8px; background:var(--card2); border:1px solid var(--border); border-radius:999px; overflow:hidden; margin:5px 0 3px; }}
  .progress-bar-fill {{ height:100%; background:var(--accent); width:0%; transition:width .15s ease; }}
  .progress-meta {{ display:flex; justify-content:space-between; font-size:12px; color:var(--muted); gap:10px; }}
  .footer-dock {{
    position:fixed; left:0; right:0; bottom:0; z-index:20;
    background:rgba(18,23,32,.97); border-top:1px solid var(--border);
    backdrop-filter:blur(8px); display:none; flex-direction:column;
  }}
  .footer-dock.visible {{ display:flex; }}
  .banner {{ padding:10px 12px; border-radius:8px; font-size:13px; margin-bottom:14px; display:none; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; }}
  .banner.visible {{ display:flex; }}
  .banner-ok {{ background:rgba(63,185,80,.13); border:1px solid rgba(63,185,80,.35); color:#7ee787; }}
  .banner-err {{ background:rgba(248,81,73,.14); border:1px solid rgba(248,81,73,.4); color:#ffa198; }}
  .banner-info {{ background:rgba(88,166,255,.12); border:1px solid rgba(88,166,255,.3); color:#9ecbff; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:10px; margin-bottom:14px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:11px 12px; }}
  .card .num {{ font-size:21px; font-weight:700; }}
  .card .lbl {{ color:var(--muted); font-size:12px; margin-top:2px; }}
  .card-act .num {{ color:var(--warn); }}
  .card-ok .num {{ color:var(--ok); }}
  .checklist-box {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:12px 14px; margin-bottom:14px; }}
  .checklist-box > summary {{ cursor:pointer; font-weight:600; font-size:14px; display:flex; align-items:center; gap:8px; }}
  .chk-progress {{ font-size:12px; color:var(--muted); font-weight:400; }}
  .chk-list {{ display:flex; flex-direction:column; gap:7px; margin-top:10px; }}
  .chk-row {{ display:flex; align-items:flex-start; gap:10px; font-size:13px; cursor:pointer; padding:6px 8px; border-radius:6px; background:var(--card2); border:1px solid #202938; }}
  .chk-row input {{ margin-top:3px; accent-color:var(--ok); }}
  .chk-row.done span {{ text-decoration:line-through; color:var(--muted); }}
  .jump-btn {{ margin-left:6px; background:#1f3a5f; color:#9ecbff; border:1px solid #2d5180; border-radius:4px; padding:1px 7px; font-size:11px; }}
  .toolbar {{ display:flex; flex-wrap:wrap; gap:7px; align-items:center; margin-bottom:12px; }}
  .toolbar input[type=search] {{ max-width:270px; }}
  .pill {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:999px; padding:5px 11px; font-size:12px; }}
  .pill.active {{ background:var(--accent); color:#0b1117; border-color:var(--accent); font-weight:600; }}
  .table-wrap {{ overflow-x:auto; background:var(--card); border:1px solid var(--border); border-radius:8px; }}
  table {{ width:100%; border-collapse:collapse; }}
  th, td {{ text-align:left; vertical-align:top; padding:9px 10px; border-bottom:1px solid var(--border); }}
  th {{ background:#121822; font-size:11px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); position:sticky; top:0; z-index:2; }}
  th.sortable {{ cursor:pointer; user-select:none; }}
  th.sortable:hover {{ color:var(--text); }}
  tr.hidden {{ display:none; }}
  tr.row-unchecked {{ opacity:.62; }}
  tr.row-migrated {{ background:rgba(63,185,80,.05); }}
  .chk-col {{ width:34px; text-align:center; }}
  .size-col {{ white-space:nowrap; }}
  .msg-col {{ min-width:190px; }}
  code {{ background:#0c1016; padding:1px 5px; border-radius:4px; font-size:12px; }}
  .muted {{ color:var(--muted); }}
  .sub {{ font-size:12px; color:var(--muted); margin-top:3px; }}
  .msg {{ display:flex; align-items:flex-start; gap:6px; font-size:12px; line-height:1.4; padding:5px 7px; border-radius:5px; margin-bottom:6px; }}
  .msg:last-child {{ margin-bottom:0; }}
  .msg-act {{ background:rgba(227,179,65,.10); border:1px solid rgba(227,179,65,.28); color:#f2cc60; }}
  .msg-info {{ background:rgba(88,166,255,.08); border:1px solid rgba(88,166,255,.22); color:#b6c7dc; }}
  .msg-miss {{ background:rgba(255,155,113,.10); border:1px solid rgba(255,155,113,.25); color:#ffb190; }}
  .msg-err {{ background:rgba(248,81,73,.14); border:1px solid rgba(248,81,73,.38); color:#ff8078; font-weight:600; }}
  .tag {{ flex:0 0 auto; font-size:9px; font-weight:700; letter-spacing:.04em; padding:1px 5px; border-radius:3px; margin-top:1px; }}
  .tag-act {{ background:rgba(227,179,65,.25); color:#ffd66b; }}
  .tag-info {{ background:rgba(88,166,255,.22); color:#8cc4ff; }}
  .tag-miss {{ background:rgba(255,155,113,.22); color:#ffb190; }}
  .tag-err {{ background:rgba(248,81,73,.3); color:#ffa198; }}
  .badge {{ display:inline-block; padding:2px 7px; border-radius:999px; font-size:11px; font-weight:600; }}
  .b-split {{ background:rgba(63,185,80,.18); color:var(--ok); }}
  .b-shared {{ background:rgba(227,179,65,.18); color:var(--warn); }}
  .b-empty {{ background:rgba(139,151,168,.15); color:var(--muted); }}
  .b-popper {{ background:rgba(88,166,255,.18); color:#79c0ff; }}
  .verify-bar {{
    display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-top:7px;
    padding:5px 8px; border-radius:6px; background:rgba(15,19,26,.85); border:1px solid #2b384d;
  }}
  .verify-lbl {{ font-size:11px; font-weight:600; color:#9eb0c7; text-transform:uppercase; letter-spacing:.03em; margin-right:2px; }}
  .verify-btn {{
    padding:4px 10px; font-size:12px; font-weight:600; border-radius:5px;
    background:#1f2a3c; color:#e6edf3; border:1px solid #415575; cursor:pointer;
  }}
  .verify-btn:hover {{ background:#293850; border-color:var(--accent); }}
  .verify-btn.is-verified {{ background:#238636; color:#ffffff; border-color:#3fb950; }}
  .verify-btn.is-verified:hover {{ background:#2ea043; border-color:#56d364; }}
  .verify-btn.is-needs-fix {{ background:#9e6a03; color:#ffffff; border-color:#e3b341; }}
  .verify-btn.is-needs-fix:hover {{ background:#bb8009; border-color:#f2cc60; }}
  .verify-note {{ width:180px !important; padding:4px 7px !important; font-size:12px !important; }}
  .retired-row {{ display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; padding:6px 8px; border-radius:6px; background:var(--card2); border:1px solid #202938; font-size:12px; }}
  .xfer-list {{ margin:6px 0 0; padding-left:16px; font-size:12px; }}
  .xfer-list li {{ margin:2px 0; }}
  .act {{ display:inline-block; min-width:46px; font-size:10px; font-weight:700; text-align:center; border-radius:3px; padding:1px 4px; }}
  .act-copy {{ background:#1f3a5f; color:#8cc4ff; }}
  .act-link {{ background:#22432f; color:#7ee787; }}
  .act-move {{ background:#4a2b17; color:#ffa657; }}
  .act-create {{ background:#352550; color:#d2a8ff; }}
  .act-update {{ background:#3d2f14; color:#ffd66b; }}
  .act-extract {{ background:#1d3a4a; color:#79c0ff; }}
  .act-remove {{ background:#4a1d24; color:#ff8078; }}
  .exec-bar {{
    padding:10px 20px; display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;
  }}
  .modal-backdrop {{
    position:fixed; inset:0; background:rgba(0,0,0,.68); z-index:50;
    display:none; align-items:center; justify-content:center; padding:20px;
  }}
  .modal-backdrop.open {{ display:flex; }}
  .modal {{
    background:var(--card); border:1px solid var(--border); border-radius:10px;
    max-width:520px; width:100%; padding:18px; max-height:90vh; overflow-y:auto;
  }}
  .modal-wide {{ max-width:720px; }}
  .modal h3 {{ margin:0 0 8px; font-size:16px; }}
  .modal-meta {{ background:var(--card2); border:1px solid var(--border); border-radius:8px; padding:10px 12px; font-size:13px; margin:12px 0; }}
  .modal-meta div {{ margin:4px 0; }}
  .modal-asset-group {{ margin-top:10px; }}
  .modal-asset-group > summary {{ cursor:pointer; color:var(--accent); font-size:12.5px; font-weight:600; user-select:none; }}
  .modal-asset-bar {{ display:flex; justify-content:space-between; align-items:center; gap:8px; margin:8px 0 4px; }}
  .modal-asset-list {{ max-height:38vh; overflow-y:auto; margin-top:6px; padding-right:4px; display:flex; flex-direction:column; gap:5px; }}
  .modal-asset-item {{ background:rgba(15,19,26,.55); border:1px solid #222c3c; border-radius:6px; padding:5px 8px; }}
  .modal-asset-item > summary {{ cursor:pointer; font-size:12.5px; user-select:none; }}
  .modal-asset-item .xfer-list {{ margin:5px 0 2px; padding-left:16px; font-size:11.5px; }}
  .modal-actions {{ display:flex; justify-content:flex-end; gap:8px; margin-top:14px; }}
  .fs-roots {{ display:flex; flex-wrap:wrap; gap:6px; margin-bottom:8px; }}
  .fs-list {{
    background:var(--card2); border:1px solid var(--border); border-radius:8px;
    max-height:310px; overflow-y:auto; margin-top:8px;
  }}
  .fs-item {{
    display:flex; justify-content:space-between; align-items:center; gap:10px;
    padding:7px 10px; border-bottom:1px solid #1d2533; cursor:pointer; font-size:13px;
  }}
  .fs-item:last-child {{ border-bottom:none; }}
  .fs-item:hover {{ background:#1b2331; }}
  .fs-item.selected {{ background:rgba(88,166,255,.16); color:#9ecbff; }}
</style>
</head>
<body>
<div class="topbar">
  <div>
    <h1>VPX 10.9 Cabinet Migrator {mode_badge} <span class="badge b-empty">v{html.escape(core.__version__)}</span></h1>
    <div class="subtitle">Zero-dependency web interface &middot; Legacy VPX &lt;10.8 &rarr; VPX 10.9 per-table folders{lan_hint}</div>
  </div>
  <div class="top-actions">
    <button id="btn-load-cfg" type="button">Load Config</button>
    <button id="btn-save-cfg" type="button">Save Config</button>
    <button id="btn-quit" type="button" class="btn-danger">Stop Server</button>
  </div>
</div>

<div id="banner" class="banner"></div>
<div id="resume-banner" class="banner banner-info" style="display:none;">
  <span id="resume-banner-text"></span>
  <button id="btn-resume-transition" type="button" class="btn-primary btn-sm">Scan &amp; Resume Verify / Retire</button>
</div>

<section class="panel" id="paths-panel">
  <div class="panel-header">
    <div class="row">
      <h2 style="margin:0;">1. Cabinet Paths &amp; Auto-Discovery</h2>
      <span id="paths-locked-badge" class="badge b-empty" style="display:none;">Locked to current scan</span>
    </div>
    <div class="row">
      <div class="row lockable">
        <input id="scan-root" type="text" placeholder="Optional backup drive / root folder (e.g. D:\Backup)" style="width:290px">
        <button id="btn-browse-scan-root" type="button" class="btn-sm browse-btn">Browse&hellip;</button>
        <button id="btn-discover" type="button" class="btn-primary btn-sm">Auto-Discover</button>
      </div>
      <button id="btn-unlock-paths" type="button" class="btn-sm" style="display:none;">Edit Paths / Rescan</button>
    </div>
  </div>

  <div class="muted" style="font-size:12px; margin-bottom:10px;">
    <strong>Tip:</strong> Install and launch <strong>VPX 10.9</strong> once on your cabinet before scanning so it creates <code>%APPDATA%\VPinballX\10.9\VPinballX.ini</code> with your cabinet displays &mdash; the migrator can then automatically review &amp; fix your rendering priorities, Windowed ScoreView, and DOF settings.
  </div>

  <div class="lockable">
    <div class="grid-2" style="margin-bottom:12px;">
      <div class="field">
        <label><span>Destination VPX 10.9 Tables Folder</span><span class="status-dot">target directory</span></label>
        <div class="input-row">
          <input id="path-dest_tables" type="text" placeholder="C:\VisualPinball109\Tables">
          <button type="button" class="btn-sm browse-btn" data-browse="dest_tables" data-kind="dir">Browse&hellip;</button>
        </div>
      </div>
      <div class="field">
        <label><span>Config File (migrate_vpx109.ini)</span><span class="status-dot">optional</span></label>
        <div class="input-row">
          <input id="config-path" type="text" placeholder="migrate_vpx109.ini">
          <button type="button" class="btn-sm browse-btn" data-browse="config_path" data-kind="file">Browse&hellip;</button>
        </div>
      </div>
    </div>

    <div id="primary-paths" class="grid-2"></div>

    <details class="adv">
      <summary>Advanced Source Paths (Music, User, Scripts, POV, ROMs, NVRAM, AltSound, AltColor, VPMAlias&hellip;)</summary>
      <div id="advanced-paths" class="grid-2" style="margin-top:10px;"></div>
    </details>
  </div>
</section>

<section class="panel" id="scan-panel">
  <div class="panel-header">
    <div class="row">
      <h2 style="margin:0;">2. Scan Options</h2>
      <span id="scan-locked-badge" class="badge b-empty" style="display:none;">Locked to current scan</span>
    </div>
    <button id="btn-unlock-scan" type="button" class="btn-sm" style="display:none;">Change Scan Options / Rescan</button>
  </div>

  <div class="lockable">
    <div class="opt-group">
      <div class="opt-group-title">Display &amp; FullDMD (3rd Screen)</div>
      <div class="muted" style="font-size:12px; margin-bottom:6px;">FullDMD background mode (from Popper <code>KeepDisplays</code> media):</div>
      <div class="mode-grid" id="fulldmd-mode-grid" style="margin-bottom:10px;">
        <label class="mode-card active" data-fulldmd="pup-video">
          <input type="radio" name="fulldmd_mode" value="pup-video" checked>
          <div>
            <div class="mode-title">Animated Video (FullDMD PuP-Pack)</div>
            <div class="mode-desc">Loops Popper FullDMD .mp4 videos natively inside VPX 10.9 (falls back to static .nix for non-ROM, static PNG, or existing Backglass PuP-Packs).</div>
          </div>
        </label>
        <label class="mode-card" data-fulldmd="nix">
          <input type="radio" name="fulldmd_mode" value="nix">
          <div>
            <div class="mode-title">Static PNG (<code>.nix</code>)</div>
            <div class="mode-desc">Lightweight static FullDMD image behind your DMD via Nixie (zero video decode cost; works on ROM &amp; non-ROM tables).</div>
          </div>
        </label>
        <label class="mode-card" data-fulldmd="none">
          <input type="radio" name="fulldmd_mode" value="none">
          <div>
            <div class="mode-title">Off (Plain DMD)</div>
            <div class="mode-desc">No generated FullDMD background (lowest GPU/disk usage; Popper can still play behind a 4:1 cutout).</div>
          </div>
        </label>
      </div>

      <div class="toggle-grid" style="grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); margin-bottom:8px;">
        <label class="opt-card" id="lbl-migrate_dmd_positions">
          <input id="opt-migrate_dmd_positions" type="checkbox" checked>
          <div>
            <div class="opt-title">Migrate <code>DmdDevice.ini</code> overrides &rarr; <code>[ScoreView]</code></div>
            <div class="opt-desc">Converts legacy per-ROM DMD positions, disabled DMDs, and 3-screen B2S priorities into per-table <code>.ini</code> files.</div>
          </div>
        </label>
        <label class="opt-card" id="lbl-force_dmd_ini">
          <input id="opt-force_dmd_ini" type="checkbox">
          <div>
            <div class="opt-title">Update existing 10.9 <code>.ini</code> / FullDMD files</div>
            <div class="opt-desc">Re-applies display changes to already-migrated tables and removes generated FullDMD PuP-Packs if switched to Static/Off.</div>
          </div>
        </label>
      </div>

      <div class="row" id="row-dmd_origin" style="gap:8px; margin-top:2px;">
        <label for="opt-dmd_origin" class="muted" style="font-size:12px;">DMD monitor origin (<code>X,Y</code>):</label>
        <input id="opt-dmd_origin" type="text" placeholder="Auto on Windows / VPinballX.ini (e.g. 6400,0)" style="width:290px; max-width:100%;">
      </div>
    </div>

    <div class="opt-group">
      <div class="opt-group-title">Popper Media &amp; .info</div>
      <div class="toggle-grid" style="margin-bottom:0;">
        <label class="opt-card" id="lbl-copy_media">
          <input id="opt-copy_media" type="checkbox" checked>
          <div>
            <div class="opt-title">Include Popper media (<code>medias/</code>)</div>
            <div class="opt-desc">Copies wheel, playfield, backglass, topper, and ScoreView artwork for VPX 10.9&#39;s built-in frontend.</div>
          </div>
        </label>
        <label class="opt-card" id="lbl-update_media">
          <input id="opt-update_media" type="checkbox">
          <div>
            <div class="opt-title">Replace updated <code>medias/</code> files</div>
            <div class="opt-desc">Overwrites existing <code>medias/</code> files when Popper&#39;s copy is newer or differs in size.</div>
          </div>
        </label>
        <label class="opt-card" id="lbl-skip_menu_media">
          <input id="opt-skip_menu_media" type="checkbox">
          <div>
            <div class="opt-title">Skip Popper <code>Menu</code> media folder</div>
            <div class="opt-desc">Skips copying Popper&#39;s Menu videos into <code>medias/</code> to save space.</div>
          </div>
        </label>
      </div>
    </div>

    <details class="adv" id="adv-scan-opts" style="margin-top:4px; margin-bottom:10px;">
      <summary>Advanced Table &amp; Asset Options</summary>
      <div class="opt-group" style="margin-top:8px; margin-bottom:0;">
        <div class="toggle-grid" style="margin-bottom:8px;">
          <label class="opt-card" id="lbl-recursive">
            <input id="opt-recursive" type="checkbox">
            <div>
              <div class="opt-title">Scan subfolders (<code>--recursive</code>)</div>
              <div class="opt-desc">Also find <code>.vpx</code> files nested inside subdirectories of your 10.8 Tables folder.</div>
            </div>
          </label>
          <label class="opt-card" id="lbl-include_tests">
            <input id="opt-include_tests" type="checkbox">
            <div>
              <div class="opt-title">Include <code>IgnoreFileScan</code> tables</div>
              <div class="opt-desc">Also include tables listed in Popper&#39;s IgnoreFileScan exclusion list (e.g. test tables).</div>
            </div>
          </label>
          <label class="opt-card" id="lbl-split_parents">
            <input id="opt-split_parents" type="checkbox" checked>
            <div>
              <div class="opt-title">Include split-set parent ROM zips</div>
              <div class="opt-desc">Automatically copies required parent ROM zips alongside clone ROMs.</div>
            </div>
          </label>
          <label class="opt-card" id="lbl-empty_vpreg">
            <input id="opt-empty_vpreg" type="checkbox">
            <div>
              <div class="opt-title">Create empty <code>VPReg.stg</code> (skip split)</div>
              <div class="opt-desc">Start tables with a blank registry instead of splitting high scores from 10.8&#39;s shared <code>VPReg.stg</code>.</div>
            </div>
          </label>
        </div>
        <div style="padding:8px 10px; border-radius:7px; background:var(--card2); border:1px solid #202938;">
          <div class="row" style="gap:8px;">
            <label for="opt-parked_b2s" class="opt-title">Parked backglasses:</label>
            <select id="opt-parked_b2s" style="width:auto; min-width:190px;">
              <option value="auto">Auto-detect XML (default)</option>
              <option value="none">Disabled (none)</option>
              <option value=".BG,.directb2s.bak">Custom suffixes...</option>
            </select>
            <input id="opt-parked_b2s_custom" type="text" placeholder=".BG,.directb2s.bak" style="width:170px; display:none;">
          </div>
          <div class="opt-desc">Restores renamed backglasses (e.g. <code>.BG</code>, <code>.directb2s.bak</code>) as <code>.directb2s</code> inside each 10.9 table folder.</div>
        </div>
      </div>
    </details>

    <div class="row" style="justify-content:flex-end; margin-top:4px;">
      <span class="muted" style="font-size:12px;">Read-only &mdash; no files are modified until Step 3</span>
      <button id="btn-scan" type="button" class="btn-primary">Scan Cabinet</button>
      <button id="btn-scan-media" type="button" title="Refresh .info metadata/play stats from Popper and sync missing (or updated) media into already-migrated 10.9 folders.">Sync Media &amp; .info</button>
    </div>
  </div>
</section>

<section id="results-section" style="display:none;">
  <div class="panel" id="migration-opts-panel">
    <div class="panel-header" style="margin-bottom:8px;">
      <h2 style="margin:0;">3. Migration Options &amp; Table Selection</h2>
      <span class="muted" style="font-size:12px;">Switching transfer mode updates actions and disk space instantly without rescanning</span>
    </div>
    <div class="mode-grid" id="mode-grid" style="margin-bottom:0;">
      <label class="mode-card" data-mode="copy">
        <input type="radio" name="mode" value="copy" checked>
        <div><div class="mode-title">Copy (Safest)</div><div class="mode-desc">Leaves your 10.8 install completely untouched.</div></div>
      </label>
      <label class="mode-card" data-mode="hardlink" id="card-mode-hardlink">
        <input type="radio" name="mode" value="hardlink">
        <div>
          <div class="mode-title">Hardlink (Save Space) <span id="hl-preview-badge" class="badge b-shared" style="display:none; margin-left:4px;">Preview only</span></div>
          <div class="mode-desc" id="hl-mode-desc">Near-zero extra space on same NTFS drive; mutable saves still copied.</div>
        </div>
      </label>
      <label class="mode-card" data-mode="move">
        <input type="radio" name="mode" value="move">
        <div><div class="mode-title">Move Tables</div><div class="mode-desc">Moves files used by a single table out of 10.8. Files shared by 2+ tables (e.g., ROMs/PuP-Packs used by variants) are copied into each destination and left in 10.8 for safety.</div></div>
      </label>
    </div>
  </div>

  <div id="summary-cards" class="cards"></div>

  <details id="vpx109-ini-box" class="checklist-box" style="display:none; margin-bottom:12px;">
    <summary>VPX 10.9 <code>VPinballX.ini</code> Health Check <span id="vpx109-ini-badge" class="badge b-empty" style="margin-left:6px;"></span></summary>
    <div style="padding:10px 14px 12px 14px;">
      <div class="row" style="justify-content:space-between; flex-wrap:wrap; gap:8px; margin-bottom:10px;">
        <div class="row" style="gap:6px; flex:1; min-width:260px;">
          <span class="muted" style="font-size:12px;">File:</span>
          <input id="vpx109-ini-path" type="text" placeholder="%APPDATA%\VPinballX\10.9\VPinballX.ini" style="flex:1; min-width:220px; font-size:12px;">
          <button id="btn-recheck-vpx109-ini" type="button" class="btn-sm">Re-check</button>
        </div>
        <button id="btn-apply-vpx109-ini" type="button" class="btn-primary btn-sm">Apply Selected Fixes (creates backup)</button>
      </div>
      <div id="vpx109-ini-status" class="muted" style="font-size:12px; margin-bottom:8px;"></div>
      <div id="vpx109-ini-fixes" class="chk-list" style="padding:0;"></div>
    </div>
  </details>

  <details id="transition-box" class="checklist-box" style="display:none; margin-bottom:12px;">
    <summary>Popper 10.9 &amp; Multi-Day Retirement <span id="transition-badge" class="badge b-popper" style="margin-left:6px;"></span></summary>
    <div style="padding:10px 4px 4px 4px;">
      <div class="row" style="justify-content:space-between; flex-wrap:wrap; gap:10px; margin-bottom:10px;">
        <div id="transition-summary" class="muted" style="font-size:12px;"></div>
        <div class="row">
          <button id="btn-transition-refresh" type="button" class="btn-sm" title="Re-read Popper 10.9 play counts and verification state without rescanning">Refresh Status</button>
          <button id="btn-popper-add" type="button" class="btn-primary btn-sm">Add Migrated to Popper 10.9&hellip;</button>
          <button id="btn-verify-played" type="button" class="btn-sm" style="display:none;" title="Mark all migrated tables that have been played in VPX 10.9 as Verified">Mark Played as Verified</button>
          <button id="btn-retire-verified" type="button" class="btn-sm">Retire Verified from 10.8 (0)&hellip;</button>
        </div>
      </div>
      <div id="retire-hint" class="muted" style="font-size:12px; margin-bottom:8px;">
        Test migrated tables in VPX 10.9 over as many sessions as you like. Click <strong>&#x2610; Mark Verified</strong> in the <strong>10.9 Review</strong> bar under any tested table below (saved to <code>migration_state.json</code> even while Popper is open), then close Popper and click <strong>Retire Verified from 10.8</strong> to safely stage 10.8 files into <code>_retired_to_109/</code> and remove old 10.8 Popper rows (<code>POPMedia</code> and shared 10.8 assets are never deleted).
      </div>
      <div id="retired-wrap" style="display:none; margin-top:10px;">
        <div style="font-size:12px; font-weight:600; margin-bottom:6px;">Staged / Retired from 10.8 (<code id="retired-staging-path"></code>)</div>
        <div id="retired-list" class="chk-list" style="margin-top:0;"></div>
      </div>
    </div>
  </details>

  <details id="checklist-box" class="checklist-box">
    <summary>Post-Migration Checklist <span class="chk-progress" id="chk-progress">(0/0 completed)</span></summary>
    <div id="chk-list" class="chk-list"></div>
  </details>

  <div class="toolbar" id="table-toolbar">
    <input id="q" type="search" placeholder="Filter by table name, ROM, or PuP pack...">
    <div id="filter-pills" class="row"></div>
    <div style="flex:1;"></div>
    <button id="btn-sel-visible" type="button" class="btn-sm">Select Visible</button>
    <button id="btn-desel-visible" type="button" class="btn-sm">Deselect Visible</button>
    <button id="btn-sel-clean" type="button" class="btn-sm">Select Clean Only</button>
  </div>

  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th class="chk-col"><input id="chk-master" type="checkbox" title="Toggle all visible"></th>
          <th class="sortable" data-sort="name">Table &#x21D5;</th>
          <th class="sortable" data-sort="size">Size &#x21D5;</th>
          <th>ROMs</th>
          <th>PuP-Pack</th>
          <th>VPReg</th>
          <th>Action Needed</th>
          <th>Info Notes</th>
          <th>Missing</th>
        </tr>
      </thead>
      <tbody id="rows"></tbody>
    </table>
  </div>
</section>

<div id="footer-dock" class="footer-dock">
  <div id="progress-wrap" class="progress-wrap">
    <div class="progress-meta">
      <span id="progress-msg">Ready</span>
      <span class="row" style="gap:8px;">
        <span id="progress-count"></span>
        <button id="btn-cancel" type="button" class="btn-danger btn-sm" style="display:none;">Cancel</button>
      </span>
    </div>
    <div class="progress-bar-bg"><div id="progress-fill" class="progress-bar-fill"></div></div>
    <div id="progress-item" class="sub"></div>
  </div>
  <div id="exec-bar" class="exec-bar" style="display:none;">
    <div id="exec-summary" style="font-size:13px;"></div>
    <div class="row">
      <button id="btn-export" type="button">Export HTML &amp; CSV Reports</button>
      <button id="btn-open-html" type="button" style="display:none;">Open HTML Report</button>
      <button id="btn-dl-csv" type="button" style="display:none;">Download CSV</button>
      <button id="btn-execute" type="button" class="btn-ok">Migrate Selected Tables</button>
    </div>
  </div>
</div>

<div id="confirm-modal" class="modal-backdrop">
  <div class="modal modal-wide">
    <h3>Confirm VPX 10.9 Migration</h3>
    <div class="muted" style="font-size:13px;">Review the plan below before writing files into your VPX 10.9 Tables folder.</div>
    <div id="confirm-details" class="modal-meta"></div>
    <div class="modal-actions">
      <button id="btn-confirm-cancel" type="button">Cancel</button>
      <button id="btn-confirm-go" type="button" class="btn-ok">Start Migration</button>
    </div>
  </div>
</div>

<div id="popper-modal" class="modal-backdrop">
  <div class="modal modal-wide">
    <h3>Add Migrated Tables to PinUP Popper (VPX 10.9)</h3>
    <div class="muted" style="font-size:13px;">Creates/updates a VPX 10.9 emulator sharing your existing <code>POPMedia</code> folder, clones table metadata &amp; manual playlists, and backs up <code>PUPDatabase.db</code> first.</div>
    <div class="field" style="margin-top:10px;">
      <label><span>Popper 10.9 Emulator Name</span></label>
      <input id="popper-emu-name" type="text" value="Visual Pinball X 10.9">
    </div>
    <div style="display:flex; flex-direction:column; gap:8px; margin-top:10px;">
      <label class="opt-card">
        <input id="popper-copy-playlists" type="checkbox" checked>
        <div>
          <div class="opt-title">Include in existing custom playlists (e.g. Favorites) &amp; create a &ldquo;VPX 10.9&rdquo; playlist</div>
          <div class="opt-desc">Clones manual playlist memberships from 10.8 and creates an auto-updating &ldquo;Visual Pinball X 10.9&rdquo; playlist for testing.</div>
        </div>
      </label>
      <label class="opt-card">
        <input id="popper-clear-keep-displays" type="checkbox" checked>
        <div>
          <div class="opt-title">Let VPX 10.9 drive its own displays (clear Popper <code>KeepDisplays</code> on 10.9)</div>
          <div class="opt-desc">Clears KeepDisplays on the 10.9 emulator only (leaves 10.8 untouched) so Popper stops decoding FullDMD videos underneath VPX 10.9.</div>
        </div>
      </label>
    </div>
    <div id="popper-preview-details" class="modal-meta">Loading preview&hellip;</div>
    <div class="modal-actions">
      <button id="btn-popper-refresh" type="button">Refresh Preview</button>
      <button id="btn-popper-cancel" type="button">Cancel</button>
      <button id="btn-popper-go" type="button" class="btn-ok">Update PUPDatabase.db</button>
    </div>
  </div>
</div>

<div id="retire-modal" class="modal-backdrop">
  <div class="modal modal-wide">
    <h3>Retire Verified Tables from VPX 10.8</h3>
    <div class="muted" style="font-size:13px;">Moves verified 10.8 table files &amp; unshared resources to a reversible staging folder (<code>_retired_to_109/</code>). Existing <code>POPMedia</code> and assets shared by remaining 10.8 tables are never moved.</div>
    <div class="row" style="margin-top:10px; gap:12px;">
      <label class="toggle"><input id="retire-popper-db" type="checkbox" checked><span>Remove 10.8 entries from <code>PUPDatabase.db</code> (backs up DB first)</span></label>
      <label class="toggle"><input id="retire-merge-stats" type="checkbox" checked><span>Merge 10.8 play count &amp; time into 10.9</span></label>
    </div>
    <div id="retire-preview-details" class="modal-meta">Loading preview&hellip;</div>
    <div class="modal-actions">
      <button id="btn-retire-refresh" type="button">Refresh Preview</button>
      <button id="btn-retire-cancel" type="button">Cancel</button>
      <button id="btn-retire-go" type="button" class="btn-danger">Move to Staging &amp; Retire</button>
    </div>
  </div>
</div>

<div id="fs-modal" class="modal-backdrop">
  <div class="modal modal-wide">
    <h3 id="fs-title">Browse Cabinet Folders</h3>
    <div id="fs-roots" class="fs-roots"></div>
    <div class="input-row">
      <button id="btn-fs-up" type="button" class="btn-sm">&uarr; Up</button>
      <input id="fs-path-input" type="text" placeholder="Type or select a path on the cabinet...">
      <button id="btn-fs-go" type="button" class="btn-sm">Go</button>
    </div>
    <div id="fs-note" class="sub"></div>
    <div id="fs-list" class="fs-list"></div>
    <div class="modal-actions">
      <button id="btn-fs-cancel" type="button">Cancel</button>
      <button id="btn-fs-select" type="button" class="btn-primary">Select This Folder</button>
    </div>
  </div>
</div>

<script>
(() => {{
  const CSRF = {token_json};
  let appState = null;
  let tables = [];
  let selectedSet = new Set();
  let activeFilter = 'all';
  let sortKey = 'name';
  let sortAsc = true;
  let pollTimer = null;
  let lastHtmlPath = '';

  function esc(s) {{
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }}

  function fmtBytes(n) {{
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let v = Number(n || 0);
    for (const u of units) {{
      if (v < 1024 || u === 'TB') return u === 'B' ? `${{Math.round(v)}} B` : `${{v.toFixed(1)}} ${{u}}`;
      v /= 1024;
    }}
    return `${{n}} B`;
  }}

  async function api(url, opts = {{}}) {{
    const headers = Object.assign({{}}, opts.headers || {{}});
    if (opts.method && opts.method !== 'GET') {{
      headers['Content-Type'] = 'application/json';
      headers['X-CSRF-Token'] = CSRF;
    }}
    const res = await fetch(url, Object.assign({{}}, opts, {{ headers }}));
    const data = await res.json().catch(() => ({{}}));
    if (!res.ok) throw new Error(data.error || `Request failed (${{res.status}})`);
    return data;
  }}

  function showBanner(text, kind = 'info', extraHtml = '') {{
    const el = document.getElementById('banner');
    el.className = `banner visible banner-${{kind}}`;
    el.innerHTML = `<span>${{esc(text)}}</span><span>${{extraHtml}}</span>`;
  }}

  function hideBanner() {{
    document.getElementById('banner').className = 'banner';
  }}

  function renderPathFields(meta, paths, hasBrowse) {{
    const primaryEl = document.getElementById('primary-paths');
    const advEl = document.getElementById('advanced-paths');
    primaryEl.innerHTML = '';
    advEl.innerHTML = '';
    for (const key of Object.keys(meta)) {{
      const m = meta[key];
      const dotCls = m.exists ? 'dot-ok' : (paths[key] ? 'dot-miss' : '');
      const statusText = m.exists ? (m.summary || 'found') : (paths[key] ? 'not found' : 'not set');
      const browseBtn = hasBrowse
        ? `<button type="button" class="btn-sm browse-btn" data-browse="${{esc(key)}}" data-kind="${{esc(m.kind)}}">Browse&hellip;</button>`
        : '';
      const htmlField = `
        <div class="field">
          <label>
            <span>${{esc(m.label)}}</span>
            <span class="status-dot" id="status-${{esc(key)}}"><span class="dot ${{dotCls}}"></span>${{esc(statusText)}}</span>
          </label>
          <div class="input-row">
            <input id="path-${{esc(key)}}" type="text" value="${{esc(paths[key] || '')}}" data-path-key="${{esc(key)}}">
            <button type="button" class="btn-sm browse-btn" data-browse="${{esc(key)}}" data-kind="${{esc(m.kind)}}">Browse&hellip;</button>
          </div>
        </div>`;
      (m.primary ? primaryEl : advEl).insertAdjacentHTML('beforeend', htmlField);
    }}
    document.querySelectorAll('.browse-btn').forEach(btn => {{
      btn.style.display = 'inline-block';
      btn.onclick = () => openFsBrowser(btn.dataset.browse || 'scan_root', btn.dataset.kind || 'dir');
    }});
    document.querySelectorAll('input[data-path-key]').forEach(inp => {{
      inp.onchange = () => refreshPathStatuses();
    }});
  }}

  async function refreshPathStatuses() {{
    try {{
      const paths = collectPaths();
      const checked = await api('/api/check-paths', {{
        method: 'POST',
        body: JSON.stringify({{ paths }}),
      }});
      for (const key of Object.keys(checked.path_meta || {{}})) {{
        const m = checked.path_meta[key];
        const el = document.getElementById('status-' + key);
        if (!el) continue;
        const dotCls = m.exists ? 'dot-ok' : (paths[key] ? 'dot-miss' : '');
        const statusText = m.exists ? (m.summary || 'found') : (paths[key] ? 'not found' : 'not set');
        el.innerHTML = `<span class="dot ${{dotCls}}"></span>${{esc(statusText)}}`;
      }}
    }} catch (_e) {{}}
  }}

  function collectPaths() {{
    const out = {{
      dest_tables: document.getElementById('path-dest_tables').value.trim(),
      report: (appState && appState.paths && appState.paths.report) || '',
    }};
    document.querySelectorAll('input[data-path-key]').forEach(inp => {{
      out[inp.dataset.pathKey] = inp.value.trim();
    }});
    return out;
  }}

  function normalizeFulldmdModeJS(raw, genNix) {{
    const v = String(raw == null ? '' : raw).trim().toLowerCase();
    if (!v) return genNix ? 'nix' : 'pup-video';
    if (v === 'none' || v === 'off' || v === 'false' || v === '0') return 'none';
    if (v === 'nix' || v === 'static' || v === 'png') return 'nix';
    if (v === 'pup-video' || v === 'pup_video' || v === 'pup' || v === 'video' || v === 'animated') return 'pup-video';
    return genNix ? 'nix' : 'pup-video';
  }}

  function collectOptions() {{
    const modeRadio = document.querySelector('input[name="mode"]:checked');
    const fulldmdRadio = document.querySelector('input[name="fulldmd_mode"]:checked');
    const fulldmdMode = fulldmdRadio ? fulldmdRadio.value : 'pup-video';
    const selParked = document.getElementById('opt-parked_b2s').value;
    const parked = (selParked === 'auto' || selParked === 'none')
      ? selParked
      : (document.getElementById('opt-parked_b2s_custom').value.trim() || '.BG,.directb2s.bak');
    return {{
      mode: modeRadio ? modeRadio.value : 'copy',
      fulldmd_mode: fulldmdMode,
      copy_media: document.getElementById('opt-copy_media').checked,
      update_media: document.getElementById('opt-update_media').checked,
      skip_menu_media: document.getElementById('opt-skip_menu_media').checked,
      recursive: document.getElementById('opt-recursive').checked,
      include_tests: document.getElementById('opt-include_tests').checked,
      split_parents: document.getElementById('opt-split_parents').checked,
      empty_vpreg: document.getElementById('opt-empty_vpreg').checked,
      migrate_dmd_positions: document.getElementById('opt-migrate_dmd_positions').checked,
      force_dmd_ini: document.getElementById('opt-force_dmd_ini').checked,
      generate_nix: fulldmdMode === 'nix',
      dmd_origin: (document.getElementById('opt-dmd_origin').value || '').trim(),
      parked_b2s: parked,
      html_report: true,
    }};
  }}

  function applyOptionsToUI(opts) {{
    const mode = opts.mode || 'copy';
    document.querySelectorAll('input[name="mode"]').forEach(r => {{
      r.checked = r.value === mode;
      r.closest('.mode-card').classList.toggle('active', r.checked);
    }});
    const fulldmdMode = normalizeFulldmdModeJS(opts.fulldmd_mode, Boolean(opts.generate_nix));
    document.querySelectorAll('input[name="fulldmd_mode"]').forEach(r => {{
      r.checked = r.value === fulldmdMode;
      const card = r.closest('.mode-card');
      if (card) card.classList.toggle('active', r.checked);
    }});
    for (const k of ['copy_media', 'update_media', 'skip_menu_media', 'recursive', 'include_tests', 'split_parents', 'empty_vpreg', 'migrate_dmd_positions', 'force_dmd_ini']) {{
      const el = document.getElementById('opt-' + k);
      if (el) el.checked = (k in opts) ? Boolean(opts[k]) : el.defaultChecked;
    }}
    const dmdOrigEl = document.getElementById('opt-dmd_origin');
    if (dmdOrigEl) dmdOrigEl.value = String(opts.dmd_origin || '');
    const parked = String(opts.parked_b2s || 'auto');
    const sel = document.getElementById('opt-parked_b2s');
    const custom = document.getElementById('opt-parked_b2s_custom');
    if (parked === 'auto' || parked === 'none') {{
      sel.value = parked;
      custom.style.display = 'none';
    }} else {{
      sel.value = '.BG,.directb2s.bak';
      custom.value = parked;
      custom.style.display = 'inline-block';
    }}
    const advEl = document.getElementById('adv-scan-opts');
    if (advEl && (opts.recursive || opts.include_tests || opts.split_parents === false || opts.empty_vpreg || parked !== 'auto')) {{
      advEl.open = true;
    }}
    syncDependentScanOptions();
  }}

  let fsCtx = {{ targetKey: '', kind: 'dir', current: '', parent: '', selectedPath: '' }};

  function getTargetInput(targetKey) {{
    if (targetKey === 'scan_root') return document.getElementById('scan-root');
    if (targetKey === 'config_path') return document.getElementById('config-path');
    return document.getElementById('path-' + targetKey);
  }}

  async function loadFsDir(pathStr) {{
    try {{
      const data = await api('/api/fs-list', {{
        method: 'POST',
        body: JSON.stringify({{ path: pathStr, kind: fsCtx.kind }}),
      }});
      fsCtx.current = data.current || '';
      fsCtx.parent = data.parent || '';
      if (fsCtx.kind === 'dir') fsCtx.selectedPath = fsCtx.current;
      document.getElementById('fs-path-input').value = fsCtx.current;
      document.getElementById('fs-note').textContent = data.note || '';
      document.getElementById('btn-fs-up').disabled = !fsCtx.parent && !fsCtx.current;

      const rootsEl = document.getElementById('fs-roots');
      const extraRoots = [];
      const addQuick = (lbl, val) => {{
        const v = (val || '').trim();
        if (v && !extraRoots.some(x => x.path === v) && !(data.roots || []).some(x => x.path === v)) {{
          extraRoots.push({{ label: lbl, path: v }});
        }}
      }};
      addQuick('Scan Root', (document.getElementById('scan-root') || {{}}).value);
      addQuick('VPX Root', (document.getElementById('path-source_vpx') || {{}}).value);
      addQuick('VPinMAME', (document.getElementById('path-source_vpinmame') || {{}}).value);
      const allRoots = [...extraRoots, ...(data.roots || [])];
      rootsEl.innerHTML = allRoots.map(r =>
        `<button type="button" class="btn-sm" data-root="${{esc(r.path)}}">${{esc(r.label)}}</button>`
      ).join('');
      rootsEl.querySelectorAll('button').forEach(b => b.onclick = () => loadFsDir(b.dataset.root));

      const listEl = document.getElementById('fs-list');
      const entries = data.entries || [];
      if (!entries.length) {{
        listEl.innerHTML = '<div class="fs-item muted">(empty folder)</div>';
      }} else {{
        listEl.innerHTML = entries.map(e => {{
          const icon = e.is_dir ? '&#x1F4C1;' : '&#x1F4C4;';
          const sz = e.size ? `<span class="muted" style="font-size:11px;">${{esc(e.size)}}</span>` : '';
          return `<div class="fs-item" data-path="${{esc(e.path)}}" data-dir="${{e.is_dir ? '1' : '0'}}"><span>${{icon}} ${{esc(e.name)}}</span>${{sz}}</div>`;
        }}).join('');
        listEl.querySelectorAll('.fs-item').forEach(row => {{
          row.onclick = () => {{
            const isDir = row.dataset.dir === '1';
            if (isDir) {{
              loadFsDir(row.dataset.path);
            }} else {{
              listEl.querySelectorAll('.fs-item').forEach(x => x.classList.remove('selected'));
              row.classList.add('selected');
              fsCtx.selectedPath = row.dataset.path;
              document.getElementById('fs-path-input').value = row.dataset.path;
            }}
          }};
          row.ondblclick = () => {{
            if (row.dataset.dir !== '1') {{
              fsCtx.selectedPath = row.dataset.path;
              commitFsSelection();
            }}
          }};
        }});
      }}
    }} catch (err) {{
      document.getElementById('fs-note').textContent = err.message;
    }}
  }}

  function resolveInitialBrowsePath(targetKey) {{
    const readVal = (k) => {{
      const el = getTargetInput(k);
      return el ? el.value.trim() : '';
    }};
    const direct = readVal(targetKey);
    if (direct) return direct;
    const vpmKeys = ['source_roms', 'source_nvram', 'source_cfg', 'source_altsound', 'source_altcolor', 'source_samples', 'source_vpmalias'];
    const vpxKeys = ['source_tables', 'source_music', 'source_user', 'source_scripts', 'source_pov', 'source_vpinmame'];
    const popperKeys = ['source_popper_db', 'source_popper_media', 'source_pupvideos'];
    let fallbacks = ['scan_root', 'source_vpx'];
    if (vpmKeys.includes(targetKey)) {{
      fallbacks = ['source_vpinmame', 'source_vpx', 'scan_root'];
    }} else if (vpxKeys.includes(targetKey)) {{
      fallbacks = ['source_vpx', 'scan_root'];
    }} else if (popperKeys.includes(targetKey)) {{
      fallbacks = ['source_popper_db', 'source_pupvideos', 'source_popper_media', 'scan_root', 'source_vpx'];
    }}
    for (const k of fallbacks) {{
      const v = readVal(k);
      if (v) return v;
    }}
    return '';
  }}

  function openFsBrowser(targetKey, kind) {{
    const initial = resolveInitialBrowsePath(targetKey);
    fsCtx = {{ targetKey, kind, current: initial, parent: '', selectedPath: initial }};
    document.getElementById('fs-title').textContent =
      kind === 'file' ? 'Select File on Cabinet' : 'Select Folder on Cabinet';
    document.getElementById('btn-fs-select').textContent =
      kind === 'file' ? 'Select File' : 'Select This Folder';
    document.getElementById('fs-modal').classList.add('open');
    loadFsDir(initial);
  }}

  function commitFsSelection() {{
    const typed = document.getElementById('fs-path-input').value.trim();
    const chosen = typed || fsCtx.selectedPath || fsCtx.current;
    const inputEl = getTargetInput(fsCtx.targetKey);
    if (chosen && inputEl) {{
      inputEl.value = chosen;
      if (fsCtx.targetKey !== 'scan_root' && fsCtx.targetKey !== 'config_path' && fsCtx.targetKey !== 'dest_tables') {{
        refreshPathStatuses();
      }}
    }}
    document.getElementById('fs-modal').classList.remove('open');
  }}

  let scanLocked = false;

  function syncDependentScanOptions() {{
    const copyMedia = document.getElementById('opt-copy_media').checked;
    const skipMenu = document.getElementById('opt-skip_menu_media');
    const lblSkip = document.getElementById('lbl-skip_menu_media');
    skipMenu.disabled = scanLocked || !copyMedia;
    if (lblSkip) lblSkip.classList.toggle('disabled', scanLocked || !copyMedia);
    const updMedia = document.getElementById('opt-update_media');
    const lblUpd = document.getElementById('lbl-update_media');
    if (updMedia) updMedia.disabled = scanLocked;
    if (lblUpd) lblUpd.classList.toggle('disabled', scanLocked);

    const fulldmdRadio = document.querySelector('input[name="fulldmd_mode"]:checked');
    const fulldmdMode = fulldmdRadio ? fulldmdRadio.value : 'pup-video';
    document.querySelectorAll('input[name="fulldmd_mode"]').forEach(r => {{
      r.disabled = scanLocked;
      const card = r.closest('.mode-card');
      if (card) card.classList.toggle('active', r.checked);
    }});

    const migDmd = document.getElementById('opt-migrate_dmd_positions').checked;
    const anyDmd = migDmd || fulldmdMode !== 'none';
    const rowOrigin = document.getElementById('row-dmd_origin');
    const inpOrigin = document.getElementById('opt-dmd_origin');
    const chkForce = document.getElementById('opt-force_dmd_ini');
    const lblForce = document.getElementById('lbl-force_dmd_ini');
    if (rowOrigin) rowOrigin.style.display = anyDmd ? 'flex' : 'none';
    if (inpOrigin) inpOrigin.disabled = scanLocked || !anyDmd;
    if (chkForce) chkForce.disabled = scanLocked;
    if (lblForce) lblForce.classList.toggle('disabled', scanLocked);

    document.querySelectorAll('#scan-panel .opt-card').forEach(card => {{
      const inp = card.querySelector('input');
      if (inp) card.classList.toggle('disabled', inp.disabled);
    }});
  }}

  function setScanLocked(locked) {{
    scanLocked = Boolean(locked);
    const pathsPanel = document.getElementById('paths-panel');
    const scanPanel = document.getElementById('scan-panel');
    pathsPanel.classList.toggle('is-locked', scanLocked);
    scanPanel.classList.toggle('is-locked', scanLocked);
    document.getElementById('paths-locked-badge').style.display = scanLocked ? 'inline-block' : 'none';
    document.getElementById('scan-locked-badge').style.display = scanLocked ? 'inline-block' : 'none';
    document.getElementById('btn-unlock-paths').style.display = scanLocked ? 'inline-block' : 'none';
    document.getElementById('btn-unlock-scan').style.display = scanLocked ? 'inline-block' : 'none';

    for (const panel of [pathsPanel, scanPanel]) {{
      panel.querySelectorAll('.lockable input, .lockable select, .lockable button').forEach(el => {{
        el.disabled = scanLocked;
      }});
    }}
    const loadBtn = document.getElementById('btn-load-cfg');
    if (loadBtn) loadBtn.disabled = scanLocked;
    syncDependentScanOptions();
  }}

  function setBusy(busy) {{
    if (busy) {{
      document.querySelectorAll('#paths-panel input, #paths-panel select, #paths-panel button, #scan-panel input, #scan-panel select, #scan-panel button').forEach(el => {{
        if (el.id !== 'btn-cancel') el.disabled = true;
      }});
      for (const id of ['btn-load-cfg', 'btn-execute', 'btn-export']) {{
        const el = document.getElementById(id);
        if (el) el.disabled = true;
      }}
      document.querySelectorAll('input[name="mode"], input[name="fulldmd_mode"]').forEach(r => r.disabled = true);
    }} else {{
      document.querySelectorAll('#paths-panel button, #scan-panel button').forEach(el => el.disabled = false);
      setScanLocked(tables.length > 0);
      const modeRaw = (appState && appState.scan_summary && appState.scan_summary.mode_label || 'copy').toLowerCase();
      const hlBlocked = modeRaw === 'hardlink' && Boolean(appState && appState.scan_summary && appState.scan_summary.hardlink_issue);
      for (const id of ['btn-execute', 'btn-export']) {{
        const el = document.getElementById(id);
        if (el) el.disabled = (id === 'btn-execute' && (selectedSet.size === 0 || hlBlocked));
      }}
      document.querySelectorAll('input[name="mode"]').forEach(r => r.disabled = false);
    }}
    document.getElementById('btn-cancel').style.display = busy ? 'inline-block' : 'none';
  }}

  function syncFooterDock() {{
    const dock = document.getElementById('footer-dock');
    const prog = document.getElementById('progress-wrap');
    const bar = document.getElementById('exec-bar');
    if (!dock) return;
    const show = prog.classList.contains('visible') || (bar && bar.style.display !== 'none');
    dock.classList.toggle('visible', show);
  }}

  function updateProgressUI(job) {{
    const wrap = document.getElementById('progress-wrap');
    if (!job || job.status === 'idle') {{
      wrap.classList.remove('visible');
      setBusy(false);
      syncFooterDock();
      return;
    }}
    wrap.classList.add('visible');
    const running = job.status === 'running';
    setBusy(running);
    const total = Number(job.total || 0);
    const cur = Number(job.current || 0);
    const pct = total > 0 ? Math.min(100, Math.round((cur / total) * 100)) : (running ? 15 : 100);
    document.getElementById('progress-fill').style.width = pct + '%';
    document.getElementById('progress-msg').textContent = job.message || '';
    document.getElementById('progress-count').textContent = total > 0 ? `${{cur}} / ${{total}} (${{pct}}%)` : '';
    document.getElementById('progress-item').textContent = job.current_item || '';
    syncFooterDock();
  }}

  function renderVpx109IniCheck(chk) {{
    const box = document.getElementById('vpx109-ini-box');
    const badge = document.getElementById('vpx109-ini-badge');
    const pathEl = document.getElementById('vpx109-ini-path');
    const statusEl = document.getElementById('vpx109-ini-status');
    const listEl = document.getElementById('vpx109-ini-fixes');
    const btnApply = document.getElementById('btn-apply-vpx109-ini');
    if (!box) return;
    if (!chk) {{
      box.style.display = 'none';
      return;
    }}
    box.style.display = 'block';
    pathEl.value = chk.ini_path || '';
    if (!chk.exists) {{
      badge.className = 'badge b-shared';
      badge.textContent = chk.off_cabinet ? 'Not verified (backup / off-cabinet)' : 'Not found';
      box.open = true;
      if (chk.off_cabinet) {{
        statusEl.innerHTML = '<strong>Warning:</strong> Scanning a backup drive or running off-cabinet &mdash; cannot verify your cabinet&#39;s <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code>. Install and launch VPX 10.9 once on your cabinet and run the migrator there (or enter a copied <code>VPinballX.ini</code> path above and click <strong>Re-check</strong>).';
      }} else {{
        statusEl.innerHTML = '<strong>Recommended:</strong> <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code> was not found. Install and launch VPX 10.9 once before migrating so it creates <code>VPinballX.ini</code> with your cabinet monitors, then click <strong>Re-check</strong> (or enter a custom <code>-PrefPath</code> path above).';
      }}
      listEl.innerHTML = '';
      btnApply.disabled = true;
      return;
    }}
    if (chk.error) {{
      badge.className = 'badge b-err';
      badge.textContent = 'Read error';
      statusEl.textContent = chk.error;
      listEl.innerHTML = '';
      btnApply.disabled = true;
      return;
    }}
    const pendingT1 = Number(chk.pending_tier1 || 0);
    if (pendingT1 > 0) {{
      badge.className = 'badge b-shared';
      badge.textContent = `${{pendingT1}} recommended fix(es)`;
      box.open = true;
    }} else {{
      badge.className = 'badge b-split';
      badge.textContent = 'Recommended settings OK';
    }}
    const backupWarn = chk.off_cabinet
      ? ' <span style="color:var(--warn);"><strong>Note:</strong> Scanning a backup drive &mdash; confirm this <code>VPinballX.ini</code> belongs to your cabinet before applying fixes.</span>'
      : '';
    statusEl.innerHTML = 'Applying fixes always saves a timestamped backup (<code>VPinballX.ini.bak-YYYYMMDD-HHMMSS</code>) next to the file first and leaves all other settings untouched.' + backupWarn;
    const fixes = chk.fixes || [];
    listEl.innerHTML = fixes.map(fx => {{
      const isOk = !fx.needs_fix;
      const checked = fx.needs_fix && fx.tier === 1 ? 'checked' : '';
      const disabled = isOk ? 'disabled' : '';
      const tierBadge = isOk
        ? `<span class="badge b-split" style="margin-left:6px;">OK</span>`
        : (fx.tier === 1
          ? `<span class="badge b-shared" style="margin-left:6px;">Recommended</span>`
          : `<span class="badge b-empty" style="margin-left:6px;">Optional</span>`);
      const diffs = Object.entries(fx.updates || {{}}).map(([k, v]) => {{
        const cur = (fx.current && fx.current[k]) || '(unset)';
        if (cur.toLowerCase() === String(v).toLowerCase()) {{
          return `<code>${{esc(k)}} = ${{esc(v)}}</code>`;
        }}
        return `<code>${{esc(k)}}: ${{esc(cur)}} &rarr; ${{esc(v)}}</code>`;
      }}).join(' &middot; ');
      return `
        <label class="chk-row ${{isOk ? 'done' : ''}}" style="align-items:flex-start;">
          <input type="checkbox" class="vpx109-fix-chk" data-fix-id="${{esc(fx.id)}}" ${{checked}} ${{disabled}}>
          <span>
            <strong>${{esc(fx.title)}}</strong>${{tierBadge}}
            <div class="muted" style="font-size:12px; margin-top:2px;">[${{esc(fx.section)}}] ${{diffs}}</div>
            <div class="muted" style="font-size:11px; margin-top:2px;">${{esc(fx.reason)}}</div>
          </span>
        </label>
      `;
    }}).join('');
    function syncApplyBtn() {{
      const anyChecked = Array.from(listEl.querySelectorAll('.vpx109-fix-chk:checked:not(:disabled)')).length > 0;
      btnApply.disabled = !anyChecked;
    }}
    listEl.querySelectorAll('.vpx109-fix-chk').forEach(el => el.addEventListener('change', syncApplyBtn));
    syncApplyBtn();
  }}

  function renderChecklist(items) {{
    const box = document.getElementById('checklist-box');
    const list = document.getElementById('chk-list');
    if (!items || !items.length) {{ box.style.display = 'none'; return; }}
    box.style.display = 'block';
    list.innerHTML = items.map(it => {{
      const jump = it.jump
        ? ` <button type="button" class="jump-btn" data-jump="${{esc(it.jump)}}">Show tables &rarr;</button>`
        : '';
      return `<label class="chk-row"><input type="checkbox" data-chk="${{esc(it.id)}}"><span>${{it.html}}${{jump}}</span></label>`;
    }}).join('');
    const storeKey = 'vpx109_ui_checklist';
    let saved = {{}};
    try {{ saved = JSON.parse(localStorage.getItem(storeKey) || '{{}}'); }} catch (_e) {{}}
    const boxes = Array.from(list.querySelectorAll('input[data-chk]'));
    const prog = document.getElementById('chk-progress');
    function syncChk() {{
      let done = 0;
      for (const b of boxes) {{
        b.closest('.chk-row').classList.toggle('done', b.checked);
        saved[b.dataset.chk] = b.checked;
        if (b.checked) done++;
      }}
      prog.textContent = `(${{done}}/${{boxes.length}} completed)`;
      try {{ localStorage.setItem(storeKey, JSON.stringify(saved)); }} catch (_e) {{}}
    }}
    for (const b of boxes) {{
      if (saved[b.dataset.chk]) b.checked = true;
      b.addEventListener('change', syncChk);
    }}
    syncChk();
    list.querySelectorAll('.jump-btn').forEach(btn => btn.addEventListener('click', ev => {{
      ev.preventDefault();
      ev.stopPropagation();
      setFilter(btn.dataset.jump);
      document.getElementById('table-toolbar').scrollIntoView({{ behavior: 'smooth' }});
    }}));
  }}

  function renderResults(summary, tbls, checklist, preserveSelection = false) {{
    tables = tbls || [];
    const sec = document.getElementById('results-section');
    const bar = document.getElementById('exec-bar');
    if (!tables.length && !summary) {{
      sec.style.display = 'none';
      bar.style.display = 'none';
      syncFooterDock();
      setScanLocked(false);
      return;
    }}
    sec.style.display = 'block';
    bar.style.display = 'flex';
    syncFooterDock();
    setScanLocked(true);

    if (!preserveSelection) {{
      const anyMigrated = tables.some(t => t.migrated);
      selectedSet = new Set(tables.filter(t => t.selected && !t.migrated).map(t => t.stem));
      if (!anyMigrated && selectedSet.size === 0 && tables.length > 0) {{
        tables.filter(t => !t.migrated).forEach(t => selectedSet.add(t.stem));
      }}
    }} else {{
      for (const t of tables) {{
        if (t.migrated) selectedSet.delete(t.stem);
      }}
    }}

    if (summary && summary.mode_label) {{
      document.querySelectorAll('input[name="mode"]').forEach(r => {{
        r.checked = r.value === summary.mode_label;
        r.closest('.mode-card').classList.toggle('active', r.checked);
      }});
    }}
    const hlIssue = summary && summary.hardlink_issue;
    const hlBadge = document.getElementById('hl-preview-badge');
    const hlDesc = document.getElementById('hl-mode-desc');
    if (hlBadge) hlBadge.style.display = hlIssue ? 'inline-block' : 'none';
    if (hlDesc) {{
      hlDesc.textContent = hlIssue
        ? hlIssue
        : 'Near-zero extra space on same NTFS drive; mutable saves still copied.';
    }}

    if (summary && summary.report_paths && summary.report_paths.html_path) {{
      lastHtmlPath = summary.report_paths.html_path;
      document.getElementById('btn-open-html').style.display = 'inline-block';
    }}
    if (summary && summary.report_paths && summary.report_paths.csv_path) {{
      document.getElementById('btn-dl-csv').style.display = 'inline-block';
    }}

    if (checklist !== null) renderChecklist(checklist || []);
    renderVpx109IniCheck(summary && summary.vpx109_ini_check ? summary.vpx109_ini_check : null);
    renderResumeBanner(null);
    renderTransitionPanel(summary);
    renderSummaryAndPills(summary);
    renderTableRows();
    updateSelectionSummary();
  }}

  let transitionAutoOpened = false;
  let lastResumeHint = null;

  function renderResumeBanner(hint) {{
    lastResumeHint = hint || null;
    const el = document.getElementById('resume-banner');
    const txt = document.getElementById('resume-banner-text');
    const btn = document.getElementById('btn-resume-transition');
    if (!el || !txt) return;
    if (!hint || tables.length > 0) {{
      el.style.display = 'none';
      return;
    }}
    const hasLastOpts = Boolean(hint.last_options && Object.keys(hint.last_options).length > 0);
    const bits = [];
    if (hint.in_popper_109_count > 0) bits.push(`${{hint.in_popper_109_count}} table(s) in ${{esc(hint.emu109_name)}}`);
    if (hint.played_109_count > 0) bits.push(`${{hint.played_109_count}} played in 10.9`);
    if (hint.verified_count > 0) bits.push(`${{hint.verified_count}} verified`);
    if (hint.retired_count > 0) bits.push(`${{hint.retired_count}} staged in _retired_to_109`);
    if (!bits.length && hasLastOpts) bits.push('previous VPX 10.9 scan/migration found');
    const optsNote = hasLastOpts ? ' <span class="muted">(restores your last scan options)</span>' : '';
    txt.innerHTML = `<strong>10.8 &rarr; 10.9 transition in progress:</strong> ${{bits.join(' &middot; ')}}${{optsNote}}`;
    if (btn) {{
      btn.title = hasLastOpts ? 'Restores your last-used Step 2 scan options and scans the cabinet' : '';
    }}
    el.style.display = 'flex';
  }}

  function renderTransitionPanel(summary) {{
    const box = document.getElementById('transition-box');
    const badge = document.getElementById('transition-badge');
    const sumEl = document.getElementById('transition-summary');
    const btnPop = document.getElementById('btn-popper-add');
    const btnVerPlayed = document.getElementById('btn-verify-played');
    const btnRet = document.getElementById('btn-retire-verified');
    const retWrap = document.getElementById('retired-wrap');
    const retPathEl = document.getElementById('retired-staging-path');
    const retListEl = document.getElementById('retired-list');
    if (!box) return;
    const tr = summary && summary.transition ? summary.transition : null;
    const anyMigrated = tables.some(t => t.migrated || t.partial_new > 0);
    const notInPop109 = tables.filter(t => (t.migrated || t.partial_new > 0) && !t.in_popper_109).length;
    const playedUnverified = tables.filter(t => t.plays_109 > 0 && t.verify_status !== 'verified');
    const retiredCnt = tr ? Number(tr.retired_count || 0) : 0;
    if (!tr || (!anyMigrated && !tr.has_popper_db && retiredCnt === 0)) {{
      box.style.display = 'none';
      return;
    }}
    box.style.display = 'block';
    if (!transitionAutoOpened && (anyMigrated || retiredCnt > 0)) {{
      box.open = true;
      transitionAutoOpened = true;
    }}
    const parts = [];
    if (tr.emu109_id != null) {{
      parts.push(`Popper 10.9: <strong>${{esc(tr.emu109_name)}}</strong> (ID ${{tr.emu109_id}}, ${{tr.in_popper_109_count}} table(s))`);
    }} else if (tr.has_popper_db) {{
      parts.push(`Popper 10.9 emulator not created yet`);
    }} else {{
      parts.push(`No Popper DB configured (file-only retirement available)`);
    }}
    parts.push(`<strong>${{tr.verified_count}}</strong> verified`);
    if (tr.needs_fix_count > 0) parts.push(`<strong>${{tr.needs_fix_count}}</strong> needs fix`);
    if (tr.played_109_count > 0) parts.push(`<strong>${{tr.played_109_count}}</strong> played in 10.9`);
    if (retiredCnt > 0) parts.push(`<strong>${{retiredCnt}}</strong> staged in <code>_retired_to_109</code>`);
    sumEl.innerHTML = parts.join(' &middot; ');

    if (tr.verified_count > 0) {{
      badge.className = 'badge b-split';
      badge.textContent = `${{tr.verified_count}} verified ready to retire`;
    }} else if (tr.in_popper_109_count > 0) {{
      badge.className = 'badge b-popper';
      badge.textContent = `${{tr.in_popper_109_count}} in Popper 10.9`;
    }} else if (retiredCnt > 0) {{
      badge.className = 'badge b-shared';
      badge.textContent = `${{retiredCnt}} staged`;
    }} else {{
      badge.className = 'badge b-empty';
      badge.textContent = anyMigrated ? 'Ready to add to Popper 10.9' : 'Optional workflow';
    }}

    if (btnPop) {{
      btnPop.disabled = !tr.has_popper_db || !anyMigrated;
      if (tr.has_popper_db && anyMigrated && notInPop109 === 0 && tr.emu109_id != null) {{
        btnPop.className = 'btn-sm';
        btnPop.textContent = 'Popper 10.9 Up to Date \u2713';
      }} else {{
        btnPop.className = 'btn-primary btn-sm';
        btnPop.textContent = notInPop109 > 0
          ? `Add Migrated to Popper 10.9 (${{notInPop109}})\u2026`
          : 'Add Migrated to Popper 10.9\u2026';
      }}
      btnPop.title = !tr.has_popper_db
        ? 'Configure PUPDatabase.db in Step 1 first'
        : (!anyMigrated ? 'Migrate at least one table first' : '');
    }}
    if (btnVerPlayed) {{
      if (playedUnverified.length > 0) {{
        btnVerPlayed.style.display = 'inline-block';
        btnVerPlayed.textContent = `Mark Played as Verified (${{playedUnverified.length}})`;
      }} else {{
        btnVerPlayed.style.display = 'none';
      }}
    }}
    if (btnRet) {{
      const vCnt = Number(tr.verified_count || 0);
      btnRet.disabled = Boolean(summary && summary.media_only) || vCnt === 0;
      btnRet.textContent = `Retire Verified from 10.8 (${{vCnt}})\u2026`;
      btnRet.className = (!btnRet.disabled && vCnt > 0) ? 'btn-ok btn-sm' : 'btn-sm';
      btnRet.title = (summary && summary.media_only)
        ? 'Run a full cabinet scan (not Sync Media Only) to retire 10.8 tables'
        : (vCnt === 0 ? 'Click Mark Verified on at least one migrated table below first' : '');
    }}
    const emuInp = document.getElementById('popper-emu-name');
    if (emuInp && tr.emu109_name && !emuInp.dataset.touched) {{
      emuInp.value = tr.emu109_name;
    }}

    const batches = tr.retired_batches || [];
    if (batches.length > 0) {{
      retWrap.style.display = 'block';
      retPathEl.textContent = tr.staging_root || '_retired_to_109';
      const rowsHtml = [];
      for (const b of batches) {{
        for (const t of (b.tables || [])) {{
          const dbTag = t.has_popper_row ? ' &middot; includes 10.8 Popper row' : '';
          rowsHtml.push(`
            <div class="retired-row">
              <span><strong>${{esc(t.stem)}}</strong> <span class="muted">(batch <code>${{esc(b.batch)}}</code> &middot; ${{t.file_count}} item(s), ${{esc(t.size)}}${{dbTag}})</span></span>
              <button type="button" class="btn-sm btn-restore-retired" data-batch="${{esc(b.batch)}}" data-stem="${{esc(t.stem)}}">Restore to 10.8</button>
            </div>
          `);
        }}
      }}
      retListEl.innerHTML = rowsHtml.join('');
      retListEl.querySelectorAll('.btn-restore-retired').forEach(btn => {{
        btn.addEventListener('click', () => restoreRetiredTable(btn.dataset.batch, btn.dataset.stem));
      }});
    }} else {{
      retWrap.style.display = 'none';
      retListEl.innerHTML = '';
    }}
  }}

  function renderSummaryAndPills(summary) {{
    const countTag = (tag) => tables.filter(t => t.tags.includes(tag)).length;
    const migratedCnt = countTag('migrated');
    const pendingCnt = countTag('pending');
    const notPop109Cnt = countTag('not-in-popper-109');
    const played109Cnt = countTag('played-109');
    const verifiedCnt = countTag('verified');
    const needsFixCnt = countTag('needs-fix');
    const actionCnt = countTag('action-needed');
    const infoCnt = countTag('info-notes');
    const cfgCnt = countTag('config-override');
    const missRomCnt = countTag('missing-rom');
    const missB2sCnt = countTag('missing-b2s');
    const pacCnt = countTag('pac');
    const spaCnt = countTag('vpinspa');
    const dynCnt = countTag('dyn-music');
    const splitCnt = countTag('split-vpreg');
    const errCnt = countTag('errors');
    const modeLbl = (summary && summary.mode_label || 'copy').toUpperCase();

    const migratedCard = migratedCnt > 0
      ? `<div class="card card-ok" title="Already up to date in VPX 10.9 — no files need to be copied or updated"><div class="num">${{migratedCnt}}</div><div class="lbl">Already Migrated</div></div>`
      : '';
    document.getElementById('summary-cards').innerHTML = `
      <div class="card"><div class="num">${{tables.length}}</div><div class="lbl">Tables Scanned</div></div>
      ${{migratedCard}}
      <div class="card card-ok"><div class="num" id="card-selected">${{selectedSet.size}}</div><div class="lbl">Selected</div></div>
      <div class="card"><div class="num" id="card-footprint">0 B</div><div class="lbl">Selected Footprint</div></div>
      <div class="card"><div class="num" id="card-est-new">0 B</div><div class="lbl">Est. New Space (${{esc(modeLbl)}})</div></div>
      <div class="card card-act"><div class="num">${{actionCnt}}</div><div class="lbl">Action Needed</div></div>
      <div class="card"><div class="num">${{infoCnt}}</div><div class="lbl">Info Notes</div></div>
      <div class="card"><div class="num">${{cfgCnt}}</div><div class="lbl">Config Overrides</div></div>
      <div class="card"><div class="num">${{missRomCnt}}</div><div class="lbl">Missing ROM</div></div>
      <div class="card"><div class="num">${{errCnt}}</div><div class="lbl">Errors</div></div>
    `;

    const pills = [
      ['all', `All (${{tables.length}})`],
    ];
    if (migratedCnt > 0) {{
      pills.push(['pending', `Pending (${{pendingCnt}})`]);
      pills.push(['migrated', `Already Migrated (${{migratedCnt}})`]);
    }}
    if (notPop109Cnt > 0) pills.push(['not-in-popper-109', `Not in Popper 10.9 (${{notPop109Cnt}})`]);
    if (played109Cnt > 0) pills.push(['played-109', `Played in 10.9 (${{played109Cnt}})`]);
    if (verifiedCnt > 0) pills.push(['verified', `Verified (${{verifiedCnt}})`]);
    if (needsFixCnt > 0) pills.push(['needs-fix', `Needs Fix (${{needsFixCnt}})`]);
    pills.push(
      ['selected', `Selected`],
      ['action-needed', `Action Needed (${{actionCnt}})`],
      ['info-notes', `Info Notes (${{infoCnt}})`],
      ['config-override', `Config Overrides (${{cfgCnt}})`],
      ['missing-rom', `Missing ROM (${{missRomCnt}})`],
      ['missing-b2s', `Missing Backglass (${{missB2sCnt}})`],
      ['pac', `.pac (${{pacCnt}})`],
    );
    if (spaCnt > 0) pills.push(['vpinspa', `VPinSPA (${{spaCnt}})`]);
    pills.push(
      ['dyn-music', `Dynamic Music (${{dynCnt}})`],
      ['split-vpreg', `Split VPReg (${{splitCnt}})`],
      ['errors', `Errors (${{errCnt}})`],
    );
    const pillsEl = document.getElementById('filter-pills');
    pillsEl.innerHTML = pills.map(([k, lbl]) =>
      `<button type="button" class="pill ${{activeFilter === k ? 'active' : ''}}" data-filter="${{esc(k)}}">${{esc(lbl)}}</button>`
    ).join('');
    pillsEl.querySelectorAll('.pill').forEach(p => p.addEventListener('click', () => setFilter(p.dataset.filter)));
  }}

  function setFilter(f) {{
    activeFilter = f;
    document.querySelectorAll('#filter-pills .pill').forEach(p => {{
      p.classList.toggle('active', p.dataset.filter === f);
    }});
    applyTableFilter();
  }}

  function renderTableRows() {{
    const sorted = [...tables].sort((a, b) => {{
      if (sortKey === 'size') {{
        const diff = (a.size_bytes || 0) - (b.size_bytes || 0);
        return sortAsc ? diff : -diff;
      }}
      const cmp = a.stem.toLowerCase().localeCompare(b.stem.toLowerCase());
      return sortAsc ? cmp : -cmp;
    }});
    const tbody = document.getElementById('rows');
    tbody.innerHTML = sorted.map(t => {{
      let romHtml = t.rom ? `<code>${{esc(t.rom)}}</code>` : `<span class="muted">(none)</span>`;
      if (t.rom_source === 'non-ROM (Original/EM)') {{
        romHtml += `<div class="sub">non-ROM (Original/EM)</div>`;
      }} else if (t.base_rom && t.base_rom.toLowerCase() !== t.rom.toLowerCase()) {{
        romHtml += ` &rarr; <code>${{esc(t.base_rom)}}</code>`;
      }}
      if (t.parent_roms.length) {{
        romHtml += `<div class="sub">parents: ${{t.parent_roms.map(p => `<code>${{esc(p)}}</code>`).join(', ')}}</div>`;
      }}
      if (t.alternate_roms.length) {{
        romHtml += `<div class="sub">alternates: ${{t.alternate_roms.map(a => `<code>${{esc(a)}}</code>`).join(', ')}}</div>`;
      }}

      const actCards = [];
      if (t.error) actCards.push(`<div class="msg msg-err"><span class="tag tag-err">ERROR</span><span>${{esc(t.error)}}</span></div>`);
      t.actions.forEach(m => actCards.push(`<div class="msg msg-act"><span class="tag tag-act">ACTION</span><span>${{esc(m)}}</span></div>`));
      const infoCards = t.infos.map(m => `<div class="msg msg-info"><span class="tag tag-info">INFO</span><span>${{esc(m)}}</span></div>`);
      const missCards = t.missing.map(m => `<div class="msg msg-miss"><span class="tag tag-miss">MISSING</span><span>${{esc(m)}}</span></div>`);

      const ec = t.exec_counts || {{}};
      const doneTotal = (ec.copied || 0) + (ec.moved || 0) + (ec.hardlinked || 0) + (ec.created || 0) + (ec.removed || 0);
      let execBadge = '';
      if (ec.failed) execBadge = ` <span class="badge b-shared" style="color:#ff8078;">failed ${{ec.failed}}</span>`;
      else if (doneTotal > 0) execBadge = ` <span class="badge b-split">migrated (${{doneTotal}})</span>`;
      else if (t.migrated) execBadge = ` <span class="badge b-split">already migrated</span>`;
      else if (t.partial_new > 0) execBadge = ` <span class="badge b-shared">in 10.9 (+${{t.partial_new}} new)</span>`;

      if (t.in_popper_109) {{
        execBadge += ` <span class="badge b-popper" title="Present in PinUP Popper VPX 10.9 emulator">Popper 10.9</span>`;
      }}
      if (t.plays_109 > 0) {{
        const lpTitle = t.last_played_109 ? `Last played in 10.9: ${{t.last_played_109}}` : 'Played in VPX 10.9';
        execBadge += ` <span class="badge b-split" title="${{esc(lpTitle)}}">Played 10.9 (${{t.plays_109}}&times;)</span>`;
      }}

      const showVerify = Boolean(t.migrated || t.partial_new > 0 || t.verify_status);
      const verLabel = t.verify_status === 'verified' ? '&check; Verified' : '&#x2610; Mark Verified';
      const fixLabel = t.verify_status === 'needs_fix' ? '&#x26A0; Needs Fix' : 'Flag Needs Fix';
      const verifyHtml = showVerify ? `
        <div class="verify-bar">
          <span class="verify-lbl">10.9 Review:</span>
          <button type="button" class="verify-btn ${{t.verify_status === 'verified' ? 'is-verified' : ''}}" data-vstem="${{esc(t.stem)}}" data-vstatus="verified" title="Mark verified in VPX 10.9 so it can be retired from 10.8 (saved in migration_state.json)">${{verLabel}}</button>
          <button type="button" class="verify-btn ${{t.verify_status === 'needs_fix' ? 'is-needs-fix' : ''}}" data-vstem="${{esc(t.stem)}}" data-vstatus="needs_fix" title="Flag this table as needing adjustments in VPX 10.9">${{fixLabel}}</button>
          <input type="text" class="verify-note" data-nstem="${{esc(t.stem)}}" value="${{esc(t.verify_note || '')}}" placeholder="Review note...">
        </div>` : '';

      const xferItems = t.transfers.map(tr => {{
        const note = tr.note ? ` (${{esc(tr.note)}})` : '';
        const sz = tr.size ? ` <span class="muted">(${{esc(tr.size)}})</span>` : '';
        const st = tr.status ? ` [${{esc(tr.status)}}]` : '';
        const isPartial = t.partial_new > 0;
        const newTag = (isPartial && !tr.exists)
          ? (tr.action === 'REMOVE'
              ? '<span class="badge b-shared" style="font-size:10px;padding:1px 5px;margin-right:4px;color:#ff8078;">CLEANUP</span>'
              : '<span class="badge b-split" style="font-size:10px;padding:1px 5px;margin-right:4px;">NEW</span>')
          : '';
        const existsTag = (isPartial && tr.exists)
          ? ' <span class="muted">[already in 10.9]</span>'
          : '';
        const liStyle = (isPartial && tr.exists) ? ' style="opacity:.55;"' : '';
        return `<li${{liStyle}}>${{newTag}}<span class="act act-${{esc(tr.action.toLowerCase())}}">${{esc(tr.action)}}</span> <code>${{esc(tr.rel)}}</code>${{note}}${{sz}}${{st}}${{existsTag}}</li>`;
      }}).join('');

      const xferSummary = t.partial_new > 0
        ? `${{t.partial_new}} new / ${{t.transfer_count}} items`
        : `${{t.transfer_count}} items`;
      const sizeExtra = (t.mode_label !== 'copy' || Number(t.new_disk_bytes || 0) < Number(t.size_bytes || 0))
        ? `<div class="sub">new: ${{esc(t.new_disk)}}</div>`
        : '';
      const searchBlob = [t.stem, t.rom, t.base_rom, ...t.parent_roms, ...t.alternate_roms, t.pup_pack].join(' ').toLowerCase();

      const isMig = Boolean(t.migrated);
      const isSel = !isMig && selectedSet.has(t.stem);
      const rowCls = isMig ? 'row-migrated' : (isSel ? '' : 'row-unchecked');
      const chkTitle = isMig ? 'Already migrated (click Edit / Rescan to re-run)' : '';

      return `
        <tr class="${{rowCls}}" data-stem="${{esc(t.stem)}}" data-migrated="${{isMig ? '1' : '0'}}" data-tags="${{esc(t.tags.join(' '))}}" data-search="${{esc(searchBlob)}}">
          <td class="chk-col"><input type="checkbox" class="row-chk" data-stem="${{esc(t.stem)}}" ${{isSel ? 'checked' : ''}} ${{isMig ? 'disabled' : ''}} title="${{esc(chkTitle)}}"></td>
          <td>
            <strong>${{esc(t.stem)}}</strong>${{execBadge}}
            ${{verifyHtml}}
            <details><summary>${{xferSummary}}</summary><ul class="xfer-list">${{xferItems}}</ul></details>
          </td>
          <td class="size-col"><strong>${{esc(t.size)}}</strong>${{sizeExtra}}</td>
          <td>${{romHtml}}</td>
          <td>${{t.pup_pack ? `<code>${{esc(t.pup_pack)}}</code>` : '<span class="muted">-</span>'}}</td>
          <td><span class="badge b-${{esc(t.vpreg)}}">${{esc(t.vpreg)}}</span></td>
          <td class="msg-col">${{actCards.join('') || '<span class="muted">-</span>'}}</td>
          <td class="msg-col">${{infoCards.join('') || '<span class="muted">-</span>'}}</td>
          <td class="msg-col">${{missCards.join('') || '<span class="muted">-</span>'}}</td>
        </tr>`;
    }}).join('');

    tbody.querySelectorAll('.row-chk').forEach(chk => {{
      chk.addEventListener('change', () => {{
        if (chk.checked) selectedSet.add(chk.dataset.stem);
        else selectedSet.delete(chk.dataset.stem);
        chk.closest('tr').classList.toggle('row-unchecked', !chk.checked);
        updateSelectionSummary();
        if (activeFilter === 'selected') applyTableFilter();
      }});
    }});
    tbody.querySelectorAll('.verify-btn').forEach(btn => {{
      btn.addEventListener('click', async () => {{
        const stem = btn.dataset.vstem;
        const target = btn.dataset.vstatus;
        const cur = tables.find(x => x.stem === stem);
        const nextStatus = (cur && cur.verify_status === target) ? '' : target;
        const noteEl = tbody.querySelector(`.verify-note[data-nstem="${{CSS.escape(stem)}}"]`);
        await saveTableStatus(stem, nextStatus, noteEl ? noteEl.value : (cur ? cur.verify_note : ''));
      }});
    }});
    tbody.querySelectorAll('.verify-note').forEach(inp => {{
      const commit = async () => {{
        const stem = inp.dataset.nstem;
        const cur = tables.find(x => x.stem === stem);
        if (!cur || inp.value.trim() === (cur.verify_note || '')) return;
        await saveTableStatus(stem, cur.verify_status || '', inp.value);
      }};
      inp.addEventListener('blur', commit);
      inp.addEventListener('keydown', (ev) => {{
        if (ev.key === 'Enter') {{ ev.preventDefault(); inp.blur(); }}
      }});
    }});
    applyTableFilter();
  }}

  async function saveTableStatus(stem, status, note) {{
    try {{
      const res = await api('/api/table-status', {{
        method: 'POST',
        body: JSON.stringify({{ stem, status, note }}),
      }});
      appState.scan_summary = res.scan_summary;
      renderResults(res.scan_summary, res.tables, null, true);
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }}

  async function loadPopperPreview() {{
    const det = document.getElementById('popper-preview-details');
    const btnGo = document.getElementById('btn-popper-go');
    det.innerHTML = 'Loading preview&hellip;';
    btnGo.disabled = true;
    try {{
      const emuName = document.getElementById('popper-emu-name').value.trim() || 'Visual Pinball X 10.9';
      const copyPl = document.getElementById('popper-copy-playlists').checked;
      const clearKd = document.getElementById('popper-clear-keep-displays').checked;
      const res = await api('/api/popper-add-109', {{
        method: 'POST',
        body: JSON.stringify({{ dry_run: true, emu_name: emuName, copy_playlists: copyPl, clear_keep_displays: clearKd }}),
      }});
      const runningWarn = (res.popper_running && res.popper_running.length)
        ? `<div style="color:var(--err); font-weight:600;">PinUP Popper is currently running (${{esc(res.popper_running.join(', '))}}). Close Popper before updating the database.</div>`
        : '';
      const emuLine = res.will_create_emulator
        ? `Will create new emulator <strong>${{esc(res.emu_name)}}</strong> (sharing existing 10.8 <code>POPMedia</code>)`
        : `Will reuse existing emulator <strong>${{esc(res.emu_name)}}</strong> (ID ${{res.emu109_id}})`;
      const plLine = res.will_create_playlist ? ' + create VPX 10.9 SQL playlist' : '';
      const dispLine = clearKd
        ? 'VPX 10.9 drives its own displays (KeepDisplays cleared on 10.9 only)'
        : 'Popper keeps driving KeepDisplays overlays';
      const sample = (res.sample_add && res.sample_add.length)
        ? `<div class="muted" style="font-size:12px; margin-top:6px;">Tables to add: ${{res.sample_add.map(s => `<code>${{esc(s)}}</code>`).join(', ')}}${{res.to_add_count > res.sample_add.length ? ` &hellip; (+${{res.to_add_count - res.sample_add.length}} more)` : ''}}</div>`
        : '';
      const warnsHtml = (res.warnings && res.warnings.length)
        ? res.warnings.map(w => `<div class="msg msg-info" style="margin-top:8px;"><span class="tag tag-info">NOTE</span><span>${{esc(w)}}</span></div>`).join('')
        : '';
      det.innerHTML = `
        ${{runningWarn}}
        <div><strong>Emulator:</strong> ${{emuLine}}</div>
        <div><strong>Migrated tables to add:</strong> <strong>${{res.to_add_count}}</strong> (${{res.already_count}} already in Popper 10.9, ${{res.not_migrated_count}} not yet migrated)</div>
        <div><strong>Playlists:</strong> ${{copyPl ? `${{res.playlists_to_copy}} manual playlist membership(s) to clone${{plLine}}` : 'Skipped'}}</div>
        <div><strong>Displays:</strong> ${{dispLine}}</div>
        <div class="muted" style="font-size:12px;">A timestamped SQLite backup (<code>PUPDatabase.db.bak-...</code>) is written before any changes.</div>
        ${{warnsHtml}}
        ${{sample}}
      `;
      btnGo.disabled = (res.to_add_count === 0 && !res.will_create_emulator && !res.needs_keep_displays_clear) || (res.popper_running && res.popper_running.length > 0);
    }} catch (err) {{
      det.innerHTML = `<div style="color:var(--err);">${{esc(err.message)}}</div>`;
    }}
  }}

  async function loadRetirePreview() {{
    const det = document.getElementById('retire-preview-details');
    const btnGo = document.getElementById('btn-retire-go');
    det.innerHTML = 'Loading preview&hellip;';
    btnGo.disabled = true;
    try {{
      const retPop = document.getElementById('retire-popper-db').checked;
      const mergeSt = document.getElementById('retire-merge-stats').checked;
      const res = await api('/api/retire-plan', {{
        method: 'POST',
        body: JSON.stringify({{ retire_popper_db: retPop, merge_stats: mergeSt }}),
      }});
      const runningWarn = (retPop && res.popper_running && res.popper_running.length)
        ? `<div style="color:var(--err); font-weight:600;">PinUP Popper is currently running (${{esc(res.popper_running.join(', '))}}). Close Popper before retiring DB rows.</div>`
        : '';
      const elig = res.eligible || [];
      const inelig = res.ineligible || [];
      const eligHtml = elig.length
        ? `
          <div class="modal-asset-bar">
            <span class="muted" style="font-size:12px;">Click a table to expand every asset that will be moved to staging:</span>
            <button id="btn-retire-toggle-all" type="button" class="btn-sm">Expand All</button>
          </div>
          <div class="modal-asset-list">
            ${{elig.map(it => {{
              const db = (retPop && it.has_popper_108) ? ' <span class="badge b-popper">remove 10.8 Popper row</span>' : '';
              const items = (it.items && it.items.length)
                ? it.items
                : (it.files || []).map(fn => ({{ name: fn, rel: fn, kind: 'file', size: '' }}));
              const filesLi = items.map(f => {{
                const meta = [f.kind, f.size].filter(Boolean).join(', ');
                const metaHtml = meta ? ` <span class="muted">(${{esc(meta)}})</span>` : '';
                return `<li><span class="act act-move">MOVE</span> <code>${{esc(f.rel || f.name)}}</code>${{metaHtml}}</li>`;
              }}).join('');
              const sh = (it.kept_shared && it.kept_shared.length)
                ? `<div class="muted" style="font-size:11.5px; margin-top:4px;">Kept shared in 10.8: ${{it.kept_shared.map(x => `<code>${{esc(x)}}</code>`).join(', ')}}</div>`
                : '';
              return `<details class="modal-asset-item"><summary><strong>${{esc(it.stem)}}</strong> &mdash; ${{it.file_count}} item(s), ${{esc(it.size)}}${{db}}</summary><ul class="xfer-list">${{filesLi}}</ul>${{sh}}</details>`;
            }}).join('')}}
          </div>
        `
        : '<div class="muted">No eligible tables ready to retire.</div>';
      const ineligHtml = inelig.length
        ? `<div style="margin-top:8px; color:var(--warn);"><strong>Skipped (${{inelig.length}}):</strong><ul class="xfer-list">${{inelig.map(it => `<li><strong>${{esc(it.stem)}}</strong>: ${{esc(it.reason)}}</li>`).join('')}}</ul></div>`
        : '';
      det.innerHTML = `
        ${{runningWarn}}
        <div><strong>Staging folder:</strong> <code>${{esc(res.staging_root)}}</code></div>
        <div><strong>Eligible to retire:</strong> <strong>${{elig.length}}</strong> table(s) (${{esc(res.total_fmt)}} moved out of 10.8)</div>
        ${{eligHtml}}
        ${{ineligHtml}}
      `;
      const btnRetToggle = document.getElementById('btn-retire-toggle-all');
      if (btnRetToggle) {{
        btnRetToggle.addEventListener('click', () => {{
          const items = Array.from(det.querySelectorAll('.modal-asset-item'));
          const allOpen = items.length > 0 && items.every(d => d.open);
          items.forEach(d => {{ d.open = !allOpen; }});
          btnRetToggle.textContent = allOpen ? 'Expand All' : 'Collapse All';
        }});
      }}
      btnGo.disabled = elig.length === 0 || (retPop && res.popper_running && res.popper_running.length > 0);
    }} catch (err) {{
      det.innerHTML = `<div style="color:var(--err);">${{esc(err.message)}}</div>`;
    }}
  }}

  async function restoreRetiredTable(batch, stem) {{
    hideBanner();
    try {{
      const res = await api('/api/retire-restore', {{
        method: 'POST',
        body: JSON.stringify({{ batch, stem }}),
      }});
      if (res.scan_summary) appState.scan_summary = res.scan_summary;
      renderTransitionPanel(appState.scan_summary);
      const r = res.restored || {{}};
      showBanner(`Restored ${{r.stem || stem}} to 10.8 (${{r.restored_files || 0}} file(s)/folder(s), ${{r.restored_db_rows || 0}} Popper DB row(s)). Click Edit / Rescan to refresh the 10.8 table list.`, 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }}

  function applyTableFilter() {{
    const needle = (document.getElementById('q').value || '').trim().toLowerCase();
    const rows = Array.from(document.querySelectorAll('#rows tr'));
    let visibleEligible = 0;
    let visibleChecked = 0;
    for (const row of rows) {{
      const tags = (row.dataset.tags || '').split(' ').filter(Boolean);
      const isMig = row.dataset.migrated === '1';
      const isSel = !isMig && selectedSet.has(row.dataset.stem);
      let matchTag = true;
      if (activeFilter === 'selected') matchTag = isSel;
      else if (activeFilter !== 'all') matchTag = tags.includes(activeFilter);
      const matchText = !needle || (row.dataset.search || '').includes(needle);
      const ok = matchTag && matchText;
      row.classList.toggle('hidden', !ok);
      if (ok && !isMig) {{
        visibleEligible++;
        if (isSel) visibleChecked++;
      }}
    }}
    const master = document.getElementById('chk-master');
    master.disabled = visibleEligible === 0;
    master.checked = visibleEligible > 0 && visibleChecked === visibleEligible;
    master.indeterminate = visibleChecked > 0 && visibleChecked < visibleEligible;
  }}

  function updateSelectionSummary() {{
    let foot = 0;
    let newEst = 0;
    for (const t of tables) {{
      if (selectedSet.has(t.stem)) {{
        foot += Number(t.size_bytes || 0);
        newEst += Number(t.new_disk_bytes || 0);
      }}
    }}
    const selEl = document.getElementById('card-selected');
    const footEl = document.getElementById('card-footprint');
    const newEl = document.getElementById('card-est-new');
    if (selEl) selEl.textContent = selectedSet.size;
    if (footEl) footEl.textContent = fmtBytes(foot);
    if (newEl) newEl.textContent = fmtBytes(newEst);
    const modeRaw = (appState && appState.scan_summary && appState.scan_summary.mode_label || 'copy').toLowerCase();
    const modeLbl = modeRaw.toUpperCase();
    const hlBlocked = modeRaw === 'hardlink' && Boolean(appState && appState.scan_summary && appState.scan_summary.hardlink_issue);
    const hlWarnHtml = hlBlocked
      ? ` &middot; <span style="color:var(--warn);">Preview only (Windows same-drive NTFS required to execute)</span>`
      : '';
    document.getElementById('exec-summary').innerHTML =
      `<strong>${{selectedSet.size}}</strong> of ${{tables.length}} tables selected &middot; ` +
      `Footprint: <strong>${{fmtBytes(foot)}}</strong> &middot; ` +
      `Est. new space (${{esc(modeLbl)}}): <strong>${{fmtBytes(newEst)}}</strong>${{hlWarnHtml}}`;
    const btnExec = document.getElementById('btn-execute');
    if (btnExec && (!appState || !appState.job || appState.job.status !== 'running')) {{
      btnExec.disabled = selectedSet.size === 0 || hlBlocked;
    }}
  }}

  async function pollJob() {{
    try {{
      const data = await api('/api/job');
      appState.job = data.job;
      updateProgressUI(data.job);
      if (data.job.status === 'running') {{
        pollTimer = setTimeout(pollJob, 400);
        return;
      }}
      pollTimer = null;
      if (data.job.status === 'done') {{
        appState.scan_summary = data.scan_summary;
        renderResults(data.scan_summary, data.tables, data.checklist);
        if (data.job.kind === 'execute' && data.job.result) {{
          const r = data.job.result;
          const kind = r.failed ? 'err' : 'ok';
          showBanner(data.job.message, kind);
        }} else {{
          showBanner(data.job.message, 'ok');
        }}
      }} else if (data.job.status === 'error') {{
        showBanner(data.job.error || data.job.message, 'err');
      }} else if (data.job.status === 'cancelled') {{
        showBanner(data.job.message, 'info');
      }}
    }} catch (err) {{
      pollTimer = null;
      setBusy(false);
      showBanner('Lost connection to local server: ' + err.message, 'err');
    }}
  }}

  async function triggerScan(mediaOnly) {{
    hideBanner();
    try {{
      await api('/api/scan', {{
        method: 'POST',
        body: JSON.stringify({{ paths: collectPaths(), options: collectOptions(), media_only: mediaOnly }}),
      }});
      if (pollTimer) clearTimeout(pollTimer);
      pollJob();
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }}

  function openConfirmModal() {{
    const stems = Array.from(selectedSet);
    if (!stems.length) return;
    let foot = 0, newEst = 0, totalItems = 0;
    const selTables = [];
    for (const t of tables) {{
      if (selectedSet.has(t.stem)) {{
        foot += Number(t.size_bytes || 0);
        newEst += Number(t.new_disk_bytes || 0);
        const activeXfers = (t.partial_new > 0)
          ? (t.transfers || []).filter(tr => !tr.exists)
          : (t.transfers || []);
        totalItems += activeXfers.length;
        selTables.push({{ table: t, xfers: activeXfers }});
      }}
    }}
    const opts = collectOptions();
    const dest = collectPaths().dest_tables;
    const toggleBar = selTables.length > 1
      ? `<div class="modal-asset-bar"><span class="muted" style="font-size:12px;">Click a table to inspect planned files:</span><button id="btn-confirm-toggle-all" type="button" class="btn-sm">Expand All</button></div>`
      : '';
    const perTableHtml = selTables.map(({{ table: t, xfers }}) => {{
      const openAttr = selTables.length === 1 ? ' open' : '';
      const liHtml = xfers.map(tr => {{
        const act = String(tr.action || '').toUpperCase();
        const note = tr.note ? ` (${{esc(tr.note)}})` : '';
        const sz = tr.size ? ` <span class="muted">(${{esc(tr.size)}})</span>` : '';
        return `<li><span class="act act-${{esc(act.toLowerCase())}}">${{esc(act)}}</span> <code>${{esc(tr.rel)}}</code>${{note}}${{sz}}</li>`;
      }}).join('');
      return `<details class="modal-asset-item"${{openAttr}}><summary><strong>${{esc(t.stem)}}</strong> &mdash; ${{xfers.length}} item(s), ${{esc(t.size)}}</summary><ul class="xfer-list">${{liHtml}}</ul></details>`;
    }}).join('');
    const det = document.getElementById('confirm-details');
    det.innerHTML = `
      <div><strong>Tables to migrate:</strong> ${{stems.length}} of ${{tables.length}}</div>
      <div><strong>Transfer mode:</strong> <code>${{esc(opts.mode.toUpperCase())}}</code></div>
      <div><strong>Destination folder:</strong> <code>${{esc(dest)}}</code></div>
      <div><strong>Total footprint:</strong> ${{fmtBytes(foot)}} (est. new space on same drive: ${{fmtBytes(newEst)}})</div>
      <details class="modal-asset-group" id="confirm-assets-wrap">
        <summary>Show planned assets (${{totalItems}} item(s) across ${{selTables.length}} table(s))</summary>
        ${{toggleBar}}
        <div class="modal-asset-list">${{perTableHtml}}</div>
      </details>
    `;
    const btnCfgToggle = document.getElementById('btn-confirm-toggle-all');
    if (btnCfgToggle) {{
      btnCfgToggle.addEventListener('click', () => {{
        const items = Array.from(det.querySelectorAll('.modal-asset-item'));
        const allOpen = items.length > 0 && items.every(d => d.open);
        items.forEach(d => {{ d.open = !allOpen; }});
        btnCfgToggle.textContent = allOpen ? 'Expand All' : 'Collapse All';
      }});
    }}
    document.getElementById('confirm-modal').classList.add('open');
  }}

  async function init() {{
    appState = await api('/api/state');
    document.getElementById('config-path').value = appState.config_path || 'migrate_vpx109.ini';
    document.getElementById('scan-root').value = appState.scan_root || '';
    document.getElementById('path-dest_tables').value = (appState.paths && appState.paths.dest_tables) || '';
    renderPathFields(appState.path_meta, appState.paths, appState.has_browse);
    applyOptionsToUI(appState.options);
    updateProgressUI(appState.job);
    if (appState.tables && appState.tables.length) {{
      renderResults(appState.scan_summary, appState.tables, appState.checklist);
    }}
    renderResumeBanner(appState.resume_hint || null);
    if (appState.job && appState.job.status === 'running') {{
      pollJob();
    }}
  }}

  async function unlockForRescan() {{
    hideBanner();
    try {{
      await api('/api/reset-scan', {{ method: 'POST', body: '{{}}' }});
      tables = [];
      selectedSet.clear();
      appState.scan_summary = null;
      document.getElementById('results-section').style.display = 'none';
      document.getElementById('exec-bar').style.display = 'none';
      document.getElementById('progress-wrap').classList.remove('visible');
      syncFooterDock();
      document.getElementById('btn-open-html').style.display = 'none';
      document.getElementById('btn-dl-csv').style.display = 'none';
      setScanLocked(false);
      showBanner('Scan options unlocked. Adjust paths or scan options, then click Scan Cabinet.', 'info');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }}

  // Wire UI events
  document.getElementById('opt-copy_media').addEventListener('change', syncDependentScanOptions);
  document.getElementById('opt-migrate_dmd_positions').addEventListener('change', syncDependentScanOptions);
  document.querySelectorAll('input[name="fulldmd_mode"]').forEach(r => r.addEventListener('change', syncDependentScanOptions));
  document.getElementById('btn-unlock-paths').addEventListener('click', unlockForRescan);
  document.getElementById('btn-unlock-scan').addEventListener('click', unlockForRescan);
  document.getElementById('btn-recheck-vpx109-ini').addEventListener('click', async () => {{
    hideBanner();
    try {{
      const iniPath = document.getElementById('vpx109-ini-path').value.trim();
      const res = await api('/api/check-vpx109-ini', {{
        method: 'POST',
        body: JSON.stringify({{ ini_path: iniPath }}),
      }});
      if (appState.scan_summary) appState.scan_summary.vpx109_ini_check = res.vpx109_ini_check;
      renderVpx109IniCheck(res.vpx109_ini_check);
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.getElementById('btn-apply-vpx109-ini').addEventListener('click', async () => {{
    hideBanner();
    const checkedIds = Array.from(
      document.querySelectorAll('#vpx109-ini-fixes .vpx109-fix-chk:checked:not(:disabled)')
    ).map(el => el.dataset.fixId);
    if (!checkedIds.length) return;
    try {{
      const iniPath = document.getElementById('vpx109-ini-path').value.trim();
      const res = await api('/api/fix-vpx109-ini', {{
        method: 'POST',
        body: JSON.stringify({{ ini_path: iniPath, fix_ids: checkedIds }}),
      }});
      if (appState.scan_summary) appState.scan_summary.vpx109_ini_check = res.vpx109_ini_check;
      renderVpx109IniCheck(res.vpx109_ini_check);
      showBanner(res.message || 'Updated VPinballX.ini.', 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.querySelectorAll('input[name="mode"]').forEach(r => r.addEventListener('change', async () => {{
    document.querySelectorAll('#mode-grid .mode-card').forEach(c => c.classList.toggle('active', c.querySelector('input').checked));
    if (!tables.length) return;
    try {{
      const res = await api('/api/set-mode', {{
        method: 'POST',
        body: JSON.stringify({{ mode: r.value }}),
      }});
      appState.scan_summary = res.scan_summary;
      appState.options.mode = res.mode;
      renderResults(res.scan_summary, res.tables, null, true);
      if (res.downgraded) {{
        showBanner('One or more tables failed to scan, so Move was downgraded to Copy for safety.', 'info');
      }} else {{
        hideBanner();
      }}
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }}));
  document.getElementById('opt-parked_b2s').addEventListener('change', (ev) => {{
    const custom = document.getElementById('opt-parked_b2s_custom');
    custom.style.display = (ev.target.value === 'auto' || ev.target.value === 'none') ? 'none' : 'inline-block';
  }});
  document.getElementById('btn-discover').addEventListener('click', async () => {{
    hideBanner();
    try {{
      const scanRoot = document.getElementById('scan-root').value.trim();
      const res = await api('/api/discover', {{
        method: 'POST',
        body: JSON.stringify({{ scan_root: scanRoot, current_dest: document.getElementById('path-dest_tables').value.trim() }}),
      }});
      appState.paths = Object.assign(appState.paths, res.paths);
      if (res.paths && res.paths.dest_tables) {{
        document.getElementById('path-dest_tables').value = res.paths.dest_tables;
      }}
      if (res.restored_options && res.options) {{
        appState.options = Object.assign(appState.options || {{}}, res.options);
        applyOptionsToUI(appState.options);
      }}
      if ('resume_hint' in res) {{
        renderResumeBanner(res.resume_hint || null);
      }}
      renderPathFields(res.path_meta, appState.paths, appState.has_browse);
      showBanner('Auto-discovery complete. Review detected paths below and click Scan Cabinet.', 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.getElementById('btn-load-cfg').addEventListener('click', async () => {{
    hideBanner();
    try {{
      const cfgPath = document.getElementById('config-path').value.trim();
      const res = await api('/api/load-config', {{
        method: 'POST',
        body: JSON.stringify({{ config_path: cfgPath }}),
      }});
      appState = Object.assign(appState, res);
      document.getElementById('path-dest_tables').value = res.paths.dest_tables || '';
      renderPathFields(res.path_meta, res.paths, res.has_browse);
      applyOptionsToUI(res.options);
      showBanner('Loaded configuration from ' + res.config_path, 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.getElementById('btn-save-cfg').addEventListener('click', async () => {{
    hideBanner();
    try {{
      const cfgPath = document.getElementById('config-path').value.trim() || 'migrate_vpx109.ini';
      const res = await api('/api/save-config', {{
        method: 'POST',
        body: JSON.stringify({{ config_path: cfgPath, paths: collectPaths(), options: collectOptions() }}),
      }});
      showBanner('Saved configuration to ' + res.saved, 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.getElementById('btn-scan').addEventListener('click', () => triggerScan(false));
  document.getElementById('btn-scan-media').addEventListener('click', () => triggerScan(true));
  document.getElementById('btn-cancel').addEventListener('click', async () => {{
    await api('/api/cancel', {{ method: 'POST', body: '{{}}' }}).catch(() => {{}});
  }});
  document.getElementById('q').addEventListener('input', applyTableFilter);
  document.querySelectorAll('th.sortable').forEach(th => th.addEventListener('click', () => {{
    const k = th.dataset.sort;
    if (sortKey === k) sortAsc = !sortAsc;
    else {{ sortKey = k; sortAsc = k === 'name'; }}
    renderTableRows();
  }}));
  document.getElementById('chk-master').addEventListener('change', (ev) => {{
    const checked = ev.target.checked;
    document.querySelectorAll('#rows tr:not(.hidden)').forEach(r => {{
      if (r.dataset.migrated === '1') return;
      const stem = r.dataset.stem;
      if (checked) selectedSet.add(stem); else selectedSet.delete(stem);
      r.classList.toggle('row-unchecked', !checked);
      r.querySelector('.row-chk').checked = checked;
    }});
    updateSelectionSummary();
  }});
  document.getElementById('btn-sel-visible').addEventListener('click', () => {{
    document.querySelectorAll('#rows tr:not(.hidden)').forEach(r => {{
      if (r.dataset.migrated === '1') return;
      selectedSet.add(r.dataset.stem);
      r.classList.remove('row-unchecked');
      r.querySelector('.row-chk').checked = true;
    }});
    updateSelectionSummary();
    applyTableFilter();
  }});
  document.getElementById('btn-desel-visible').addEventListener('click', () => {{
    document.querySelectorAll('#rows tr:not(.hidden)').forEach(r => {{
      if (r.dataset.migrated === '1') return;
      selectedSet.delete(r.dataset.stem);
      r.classList.add('row-unchecked');
      r.querySelector('.row-chk').checked = false;
    }});
    updateSelectionSummary();
    applyTableFilter();
  }});
  document.getElementById('btn-sel-clean').addEventListener('click', () => {{
    selectedSet.clear();
    for (const t of tables) {{
      if (!t.migrated && !t.tags.includes('action-needed') && !t.tags.includes('missing-rom') && !t.tags.includes('errors')) {{
        selectedSet.add(t.stem);
      }}
    }}
    renderTableRows();
    updateSelectionSummary();
  }});
  document.getElementById('btn-export').addEventListener('click', async () => {{
    hideBanner();
    try {{
      const stemsArg = selectedSet.size > 0 ? Array.from(selectedSet) : null;
      const res = await api('/api/export', {{
        method: 'POST',
        body: JSON.stringify({{ stems: stemsArg }}),
      }});
      if (res.html_path) {{
        lastHtmlPath = res.html_path;
        document.getElementById('btn-open-html').style.display = 'inline-block';
      }}
      if (res.csv_path) {{
        document.getElementById('btn-dl-csv').style.display = 'inline-block';
      }}
      showBanner(`Exported CSV (${{res.csv_path}}) and HTML (${{res.html_path || 'disabled'}}).`, 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.getElementById('btn-open-html').addEventListener('click', () => {{
    window.open('/api/report/html', '_blank', 'noopener');
  }});
  document.getElementById('btn-dl-csv').addEventListener('click', () => {{
    window.location.href = '/api/report/csv';
  }});
  document.getElementById('btn-fs-up').addEventListener('click', () => loadFsDir(fsCtx.parent || ''));
  document.getElementById('btn-fs-go').addEventListener('click', () => loadFsDir(document.getElementById('fs-path-input').value.trim()));
  document.getElementById('fs-path-input').addEventListener('keydown', (ev) => {{
    if (ev.key === 'Enter') {{ ev.preventDefault(); loadFsDir(ev.target.value.trim()); }}
  }});
  document.getElementById('btn-fs-cancel').addEventListener('click', () => {{
    document.getElementById('fs-modal').classList.remove('open');
  }});
  document.getElementById('btn-fs-select').addEventListener('click', commitFsSelection);
  document.getElementById('btn-execute').addEventListener('click', openConfirmModal);
  document.getElementById('btn-resume-transition').addEventListener('click', () => {{
    if (lastResumeHint && lastResumeHint.last_options && Object.keys(lastResumeHint.last_options).length > 0) {{
      applyOptionsToUI(Object.assign({{}}, collectOptions(), lastResumeHint.last_options));
    }}
    triggerScan(false);
  }});
  document.getElementById('btn-transition-refresh').addEventListener('click', async () => {{
    hideBanner();
    try {{
      const res = await api('/api/refresh-transition', {{ method: 'POST', body: '{{}}' }});
      if (res.scan_summary) appState.scan_summary = res.scan_summary;
      if (res.tables) renderResults(res.scan_summary, res.tables, null, true);
      showBanner('Refreshed Popper 10.9 play counts and verification state.', 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.getElementById('btn-verify-played').addEventListener('click', async () => {{
    hideBanner();
    const targets = tables.filter(t => t.plays_109 > 0 && t.verify_status !== 'verified');
    if (!targets.length) return;
    try {{
      let lastRes = null;
      for (const t of targets) {{
        lastRes = await api('/api/table-status', {{
          method: 'POST',
          body: JSON.stringify({{ stem: t.stem, status: 'verified', note: t.verify_note || '' }}),
        }});
      }}
      if (lastRes) {{
        appState.scan_summary = lastRes.scan_summary;
        renderResults(lastRes.scan_summary, lastRes.tables, null, true);
      }}
      showBanner(`Marked ${{targets.length}} played 10.9 table(s) as Verified.`, 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.getElementById('popper-emu-name').addEventListener('input', (ev) => {{ ev.target.dataset.touched = '1'; }});
  document.getElementById('btn-popper-add').addEventListener('click', () => {{
    document.getElementById('popper-modal').classList.add('open');
    loadPopperPreview();
  }});
  document.getElementById('btn-popper-refresh').addEventListener('click', loadPopperPreview);
  document.getElementById('popper-copy-playlists').addEventListener('change', loadPopperPreview);
  document.getElementById('popper-clear-keep-displays').addEventListener('change', loadPopperPreview);
  document.getElementById('btn-popper-cancel').addEventListener('click', () => {{
    document.getElementById('popper-modal').classList.remove('open');
  }});
  document.getElementById('btn-popper-go').addEventListener('click', async () => {{
    hideBanner();
    const btnGo = document.getElementById('btn-popper-go');
    btnGo.disabled = true;
    try {{
      const emuName = document.getElementById('popper-emu-name').value.trim() || 'Visual Pinball X 10.9';
      const copyPl = document.getElementById('popper-copy-playlists').checked;
      const clearKd = document.getElementById('popper-clear-keep-displays').checked;
      const res = await api('/api/popper-add-109', {{
        method: 'POST',
        body: JSON.stringify({{ dry_run: false, emu_name: emuName, copy_playlists: copyPl, clear_keep_displays: clearKd }}),
      }});
      document.getElementById('popper-modal').classList.remove('open');
      if (res.scan_summary) appState.scan_summary = res.scan_summary;
      if (res.tables) renderResults(res.scan_summary, res.tables, null, true);
      showBanner(`Popper 10.9 (${{res.emu_name}}, ID ${{res.emu109_id}}): added ${{res.added_count}} table(s), copied ${{res.playlists_copied}} playlist membership(s). Backup: ${{res.backup_path || 'saved'}}`, 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
      btnGo.disabled = false;
    }}
  }});
  document.getElementById('btn-retire-verified').addEventListener('click', () => {{
    document.getElementById('retire-modal').classList.add('open');
    loadRetirePreview();
  }});
  document.getElementById('btn-retire-refresh').addEventListener('click', loadRetirePreview);
  document.getElementById('retire-popper-db').addEventListener('change', loadRetirePreview);
  document.getElementById('retire-merge-stats').addEventListener('change', loadRetirePreview);
  document.getElementById('btn-retire-cancel').addEventListener('click', () => {{
    document.getElementById('retire-modal').classList.remove('open');
  }});
  document.getElementById('btn-retire-go').addEventListener('click', async () => {{
    hideBanner();
    const btnGo = document.getElementById('btn-retire-go');
    btnGo.disabled = true;
    try {{
      const retPop = document.getElementById('retire-popper-db').checked;
      const mergeSt = document.getElementById('retire-merge-stats').checked;
      const res = await api('/api/retire-execute', {{
        method: 'POST',
        body: JSON.stringify({{ retire_popper_db: retPop, merge_stats: mergeSt }}),
      }});
      document.getElementById('retire-modal').classList.remove('open');
      if (res.scan_summary) appState.scan_summary = res.scan_summary;
      if (res.tables) renderResults(res.scan_summary, res.tables, res.checklist || null, true);
      showBanner(`Retired ${{res.retired_count}} table(s) (${{res.moved_paths_count}} item(s) staged to ${{res.batch_dir}}, ${{res.popper_removed_count}} 10.8 Popper row(s) removed).`, 'ok');
    }} catch (err) {{
      showBanner(err.message, 'err');
      btnGo.disabled = false;
    }}
  }});
  document.getElementById('btn-confirm-cancel').addEventListener('click', () => {{
    document.getElementById('confirm-modal').classList.remove('open');
  }});
  document.getElementById('btn-confirm-go').addEventListener('click', async () => {{
    document.getElementById('confirm-modal').classList.remove('open');
    hideBanner();
    try {{
      await api('/api/execute', {{
        method: 'POST',
        body: JSON.stringify({{ stems: Array.from(selectedSet) }}),
      }});
      if (pollTimer) clearTimeout(pollTimer);
      pollJob();
    }} catch (err) {{
      showBanner(err.message, 'err');
    }}
  }});
  document.getElementById('btn-quit').addEventListener('click', async () => {{
    try {{
      await api('/api/shutdown', {{ method: 'POST', body: '{{}}' }});
      showBanner('Local server stopped. You can close this browser tab.', 'info');
      setBusy(true);
    }} catch (_e) {{
      showBanner('Server stopped.', 'info');
    }}
  }});

  init().catch(err => showBanner('Failed to initialize UI: ' + err.message, 'err'));
}})();
</script>
</body>
</html>
"""


def make_handler(state: MigratorAppState, shutdown_fn: Any) -> type[BaseHTTPRequestHandler]:
    class MigratorHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Keep terminal output quiet unless debugging
            return

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(
            self, body: str, status: int = HTTPStatus.OK, extra_headers: list[tuple[str, str]] | None = None
        ) -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            for k, v in extra_headers or []:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _send_redirect(self, location: str, extra_headers: list[tuple[str, str]] | None = None) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            for k, v in extra_headers or []:
                self.send_header(k, v)
            self.end_headers()

        def _send_bytes(
            self, raw: bytes, content_type: str, filename: str | None = None
        ) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(raw)

        def _is_loopback_client(self) -> bool:
            ip = (self.client_address[0] if self.client_address else "") or ""
            return ip in {"127.0.0.1", "::1"} or ip.startswith("::ffff:127.0.0.1")

        def _is_authorized(self) -> bool:
            if not state.lan_mode or not state.access_pin:
                return True
            if self._is_loopback_client() and not state.require_pin_always:
                return True
            cookie_hdr = self.headers.get("Cookie", "")
            if not cookie_hdr:
                return False
            jar = SimpleCookie()
            try:
                jar.load(cookie_hdr)
            except Exception:
                return False
            morsel = jar.get("vpx109_auth")
            if morsel is None:
                return False
            return secrets.compare_digest(morsel.value, state.session_cookie_value)

        def _auth_cookie_header(self) -> tuple[str, str]:
            return ("Set-Cookie", f"vpx109_auth={state.session_cookie_value}; HttpOnly; SameSite=Strict; Path=/")

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > 5_000_000:
                raise ValueError("Request body too large.")
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Invalid JSON payload: {exc}") from exc
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object.")
            return data

        def _check_csrf(self) -> bool:
            token = self.headers.get("X-CSRF-Token", "")
            return bool(token) and secrets.compare_digest(token, state.csrf_token)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path in {"/", "/index.html"}:
                if not self._is_authorized():
                    qs = parse_qs(parsed.query)
                    pin_q = (qs.get("pin", [""])[0] or "").strip()
                    if pin_q and secrets.compare_digest(pin_q, state.access_pin):
                        self._send_redirect("/", [self._auth_cookie_header()])
                        return
                    self._send_html(render_pin_login_html())
                    return
                self._send_html(
                    render_spa_html(
                        state.csrf_token,
                        lan_mode=state.lan_mode,
                        lan_urls=state.lan_urls if self._is_loopback_client() else None,
                    )
                )
                return

            if not self._is_authorized():
                self._send_json({"error": "PIN authentication required."}, HTTPStatus.UNAUTHORIZED)
                return

            if path == "/api/state":
                self._send_json(state.get_state_payload(include_tables=True))
                return
            if path == "/api/job":
                with state.lock:
                    job_copy = dict(state.job)
                if job_copy["status"] == "running":
                    self._send_json({"job": job_copy})
                else:
                    full = state.get_state_payload(include_tables=True)
                    self._send_json(
                        {
                            "job": full["job"],
                            "scan_summary": full["scan_summary"],
                            "tables": full["tables"],
                            "checklist": full["checklist"],
                        }
                    )
                return
            if path == "/api/retired":
                self._send_json(state.list_retired())
                return
            if path == "/api/report/html":
                with state.lock:
                    hp = state.last_report_paths.get("html_path", "")
                if not hp or not Path(hp).is_file():
                    self._send_json({"error": "No HTML report exported yet."}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(Path(hp).read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/api/report/csv":
                with state.lock:
                    cp = state.last_report_paths.get("csv_path", "")
                if not cp or not Path(cp).is_file():
                    self._send_json({"error": "No CSV report exported yet."}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(
                    Path(cp).read_bytes(), "text/csv; charset=utf-8", filename=Path(cp).name
                )
                return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/auth":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(length, 4096)) if length > 0 else b""
                ctype = (self.headers.get("Content-Type") or "").casefold()
                pin_val = ""
                is_json = "application/json" in ctype
                if is_json:
                    try:
                        pin_val = str(json.loads(raw.decode("utf-8")).get("pin") or "").strip()
                    except Exception:
                        pin_val = ""
                else:
                    form = parse_qs(raw.decode("utf-8", errors="ignore"))
                    pin_val = (form.get("pin", [""])[0] or "").strip()
                if state.access_pin and secrets.compare_digest(pin_val, state.access_pin):
                    if is_json:
                        raw_ok = json.dumps({"ok": True}).encode("utf-8")
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(raw_ok)))
                        k, v = self._auth_cookie_header()
                        self.send_header(k, v)
                        self.end_headers()
                        self.wfile.write(raw_ok)
                    else:
                        self._send_redirect("/", [self._auth_cookie_header()])
                    return
                time.sleep(0.35)
                if is_json:
                    self._send_json({"error": "Incorrect PIN."}, HTTPStatus.UNAUTHORIZED)
                else:
                    self._send_html(render_pin_login_html("Incorrect PIN. Check the cabinet console and try again."), HTTPStatus.UNAUTHORIZED)
                return

            if not self._is_authorized():
                self._send_json({"error": "PIN authentication required."}, HTTPStatus.UNAUTHORIZED)
                return
            if not self._check_csrf():
                self._send_json({"error": "Invalid or missing CSRF token."}, HTTPStatus.FORBIDDEN)
                return
            try:
                body = self._read_json_body()
                if path == "/api/fs-list":
                    res = list_cabinet_fs(
                        raw_path=str(body.get("path") or ""),
                        kind=str(body.get("kind") or "dir"),
                    )
                    self._send_json(res)
                    return
                if path == "/api/discover":
                    sr = (body.get("scan_root") or "").strip()
                    db = (body.get("source_popper_db") or "").strip()
                    cur_dest = body.get("current_dest")
                    if isinstance(cur_dest, str):
                        with state.lock:
                            state.paths["dest_tables"] = cur_dest.strip()
                    res = state.discover(
                        scan_root=Path(sr) if sr else None,
                        explicit_popper_db=Path(db) if db else None,
                    )
                    self._send_json(res)
                    return
                if path == "/api/check-paths":
                    paths = body.get("paths") or {}
                    with state.lock:
                        meta = _describe_paths(paths, state.provenance)
                    self._send_json({"path_meta": meta})
                    return
                if path == "/api/browse":
                    picked = browse_native_path(
                        kind=str(body.get("kind") or "dir"),
                        initial=str(body.get("initial") or ""),
                        title=str(body.get("title") or "Select folder"),
                    )
                    self._send_json({"path": picked or ""})
                    return
                if path == "/api/load-config":
                    cfg_raw = (body.get("config_path") or "").strip()
                    if not cfg_raw:
                        raise ValueError("Config path is empty.")
                    cfg = Path(cfg_raw)
                    if not cfg.is_file():
                        raise ValueError(f"Config file not found: {cfg}")
                    self._send_json(state.load_config(cfg))
                    return
                if path == "/api/save-config":
                    cfg_raw = (body.get("config_path") or core.DEFAULT_CONFIG_NAME).strip()
                    res = state.save_config(
                        Path(cfg_raw),
                        body.get("paths") or {},
                        body.get("options") or {},
                    )
                    self._send_json(res)
                    return
                if path == "/api/scan":
                    res = state.start_scan(
                        body.get("paths") or {},
                        body.get("options") or {},
                        media_only=bool(body.get("media_only", False)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/set-mode":
                    res = state.set_transfer_mode(str(body.get("mode") or "copy"))
                    self._send_json(res)
                    return
                if path == "/api/reset-scan":
                    res = state.clear_scan()
                    self._send_json(res)
                    return
                if path == "/api/cancel":
                    state.cancel_job()
                    self._send_json({"ok": True})
                    return
                if path == "/api/check-vpx109-ini":
                    res = state.check_vpx109_ini(str(body.get("ini_path") or ""))
                    self._send_json(res)
                    return
                if path == "/api/fix-vpx109-ini":
                    fix_ids = body.get("fix_ids") or []
                    if not isinstance(fix_ids, list):
                        raise ValueError("fix_ids must be a list.")
                    res = state.apply_vpx109_ini_fixes(
                        [str(x) for x in fix_ids],
                        ini_path_str=str(body.get("ini_path") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/table-status":
                    res = state.set_table_status(
                        str(body.get("stem") or ""),
                        str(body.get("status") or ""),
                        note=str(body.get("note") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/refresh-transition":
                    self._send_json(state.refresh_transition())
                    return
                if path == "/api/popper-add-109":
                    stems_arg = body.get("stems")
                    res = state.popper_add_109(
                        dry_run=bool(body.get("dry_run", True)),
                        emu_name=str(body.get("emu_name") or core.DEFAULT_POPPER_109_EMU_NAME),
                        copy_playlists=bool(body.get("copy_playlists", True)),
                        clear_keep_displays=bool(body.get("clear_keep_displays", True)),
                        stems=[str(s) for s in stems_arg] if isinstance(stems_arg, list) else None,
                    )
                    self._send_json(res)
                    return
                if path == "/api/retire-plan":
                    stems_arg = body.get("stems")
                    res = state.plan_retire(
                        stems=[str(s) for s in stems_arg] if isinstance(stems_arg, list) else None,
                        retire_popper_db=bool(body.get("retire_popper_db", True)),
                        merge_stats=bool(body.get("merge_stats", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/retire-execute":
                    stems_arg = body.get("stems")
                    res = state.execute_retire(
                        stems=[str(s) for s in stems_arg] if isinstance(stems_arg, list) else None,
                        retire_popper_db=bool(body.get("retire_popper_db", True)),
                        merge_stats=bool(body.get("merge_stats", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/retire-restore":
                    res = state.restore_retired(
                        str(body.get("batch") or ""),
                        str(body.get("stem") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/export":
                    stems = body.get("stems")
                    res = state.export_reports(stems=stems if isinstance(stems, list) else None)
                    self._send_json(res)
                    return
                if path == "/api/execute":
                    stems = body.get("stems") or []
                    if not isinstance(stems, list):
                        raise ValueError("stems must be a list.")
                    res = state.start_execute([str(s) for s in stems])
                    self._send_json(res)
                    return
                if path == "/api/open-file":
                    target_raw = (body.get("path") or "").strip()
                    if not target_raw:
                        raise ValueError("No path specified.")
                    resolved = str(Path(target_raw).resolve())
                    with state.lock:
                        allowed = resolved in state.allowed_open_paths
                    if not allowed:
                        raise ValueError("Refusing to open a path not generated by this session.")
                    ok = _open_local_path(Path(resolved))
                    self._send_json({"opened": ok})
                    return
                if path == "/api/shutdown":
                    self._send_json({"ok": True})
                    threading.Thread(target=shutdown_fn, daemon=True).start()
                    return
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                traceback.print_exc()
                self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return MigratorHandler


def serve_web_ui(
    *,
    config_path: Path | None = None,
    scan_root: Path | None = None,
    no_config: bool = False,
    port: int = 0,
    host: str | None = None,
    lan: bool = False,
    pin: str | None = None,
    open_browser: bool = True,
) -> int:
    """Start the local (or LAN remote) Web UI HTTP server and block until stopped."""

    bind_host = host or ("0.0.0.0" if lan else "127.0.0.1")
    lan_mode = bool(lan or bind_host not in {"127.0.0.1", "localhost", "::1"})
    state = MigratorAppState(
        config_path=config_path,
        scan_root=scan_root,
        no_config=no_config,
        lan_mode=lan_mode,
        access_pin=pin,
    )
    server_holder: list[ThreadingHTTPServer] = []

    def stop_server() -> None:
        if server_holder:
            server_holder[0].shutdown()

    handler_cls = make_handler(state, stop_server)
    bind_port = port
    if lan_mode and bind_port == 0:
        # Prefer a memorable port (8090) in LAN mode; fall back to an ephemeral port if busy.
        try:
            httpd = ThreadingHTTPServer((bind_host, 8090), handler_cls)
        except OSError:
            httpd = ThreadingHTTPServer((bind_host, 0), handler_cls)
    else:
        httpd = ThreadingHTTPServer((bind_host, bind_port), handler_cls)

    server_holder.append(httpd)
    actual_port = httpd.server_address[1]
    local_url = f"http://127.0.0.1:{actual_port}/"

    if lan_mode:
        ips = detect_lan_ips()
        state.lan_urls = [f"http://{ip}:{actual_port}/" for ip in ips]
        print("VPX 10.9 Migrator Web UI (LAN Remote Mode)")
        print(f"  Local:  {local_url}")
        if state.lan_urls:
            for u in state.lan_urls:
                print(f"  LAN:    {u}")
        else:
            print(f"  LAN:    http://<this-pc-ip>:{actual_port}/")
        print(f"  PIN:    {state.access_pin}   (required on remote devices; localhost needs no PIN)")
        print("  Note:   If Windows Firewall prompts, allow access on Private networks.")
    else:
        print(f"VPX 10.9 Migrator Web UI running at {local_url}")
    print("Press Ctrl+C (or click 'Stop Server' in the browser) to exit.")
    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(local_url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Web UI server...")
    finally:
        httpd.server_close()
    return 0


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
                    ROM TEXT, VISIBLE INTEGER, ALTEXE TEXT, DateAdded TEXT, DateUpdated TEXT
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

            # 8e. Multi-day transition API: Popper 10.9 import -> Verified status -> Retire -> Restore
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
        finally:
            httpd.shutdown()
            httpd.server_close()
            t.join(timeout=2)

        # 9. Verify LAN PIN gate & cookie unlock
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
    print("web-ui self-test passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local / LAN Web UI for VPX 10.8 -> 10.9 Migrator.")
    parser.add_argument("--version", action="version", version=f"vpx109-migrator {core.__version__}")
    parser.add_argument("--config", default=None, help=f"INI config file (default: ./{core.DEFAULT_CONFIG_NAME})")
    parser.add_argument("--no-config", action="store_true", help="Ignore ./migrate_vpx109.ini")
    parser.add_argument("--scan-root", default=None, help="Optional backup drive/folder root to auto-discover")
    parser.add_argument("--port", type=int, default=0, help="Server port (default: auto-pick, or 8090 in --lan mode)")
    parser.add_argument("--lan", action="store_true", help="Allow remote control over your local network (protected by a 6-digit PIN)")
    parser.add_argument("--host", default=None, help="Bind address (default: 127.0.0.1, or 0.0.0.0 with --lan)")
    parser.add_argument("--pin", default=None, help="Custom session PIN for --lan mode (default: random 6-digit PIN)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the web browser")
    parser.add_argument("--self-test", action="store_true", help="Run Web UI API self-test and exit")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_ui_self_test()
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


if __name__ == "__main__":
    sys.exit(main())
