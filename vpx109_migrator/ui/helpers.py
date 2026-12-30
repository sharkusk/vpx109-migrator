"""Web UI helper functions: native folder dialogs, LAN filesystem browser, plan serialization, and checklists."""

from __future__ import annotations

import html
import importlib.util
import os
import socket
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any

import vpx109_migrator as core
from ..discovery import normalize_imported_files_action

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


def _default_options() -> dict[str, Any]:
    return {
        "mode": "copy",
        "cabinet_profile": "3-screen",
        "recursive": False,
        "include_tests": False,
        "copy_media": True,
        "hardlink_media": False,
        "update_media": False,
        "skip_menu_media": False,
        "empty_vpreg": False,
        "split_parents": True,
        "parked_b2s": "auto",
        "fulldmd_mode": "pup-video",
        "pup_off_fallback": True,
        "default_dmd_bg": "",
        "default_nodmd_bg": "",
        "default_dmd_rect": "",
        "nixie_layout_folder": "",
        "migrate_dmd_positions": True,
        "force_dmd_ini": False,
        "generate_nix": False,
        "dmd_origin": "",
        "save_vni_key": False,
        "remove_pac": True,
        "html_report": True,
        "title_sort_style": "preserve",
        "library_sort_tables": False,
        "vps_sync_fields": list(core.DEFAULT_VPS_SYNC_FIELDS),
        "vps_fill_blank_only": False,
        "imported_files_action": "keep",
        "update_include_prereleases": False,
        "check_updates_on_startup": True,
        "dof_sync_secondary": True,
        "check_dof_updates_on_startup": True,
        "save_dof_api_key": False,
        "save_vpxmedia_api_key": False,
        "vpxmedia_mirror_popper": True,
        "vpxmedia_convert_for_popper": True,
    }


def _merge_options(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    opts = dict(base)
    for opt_key in _default_options():
        if opt_key in incoming:
            opts[opt_key] = incoming[opt_key]
    if "cabinet_profile" in opts:
        opts["cabinet_profile"] = core.normalize_cabinet_profile(str(opts.get("cabinet_profile") or ""))
    if "fulldmd_mode" in incoming:
        opts["fulldmd_mode"] = core.normalize_fulldmd_mode(
            str(incoming.get("fulldmd_mode") or ""),
            generate_nix=bool(incoming.get("generate_nix", opts.get("generate_nix", False))),
        )
    elif bool(incoming.get("generate_nix", False)):
        opts["fulldmd_mode"] = "nix"
    opts["generate_nix"] = opts.get("fulldmd_mode") == "nix"
    opts["save_vni_key"] = bool(opts.get("save_vni_key", False))
    opts["remove_pac"] = bool(opts.get("remove_pac", True))
    opts["hardlink_media"] = bool(opts.get("hardlink_media", False))
    ts = str(opts.get("title_sort_style") or "preserve").strip().casefold()
    ts = ts if ts in {"preserve", "library", "strict"} else "preserve"
    # Backward compatibility: legacy INIs or API callers that set library_sort_tables=True
    # while title_sort_style is preserve/unset upgrade to title_sort_style="library".
    if "library_sort_tables" in incoming and bool(incoming.get("library_sort_tables")) and ts == "preserve":
        ts = "library"
    opts["title_sort_style"] = ts
    opts["library_sort_tables"] = (ts == "library")
    if "vps_sync_fields" in incoming:
        opts["vps_sync_fields"] = core.normalize_vps_sync_fields(incoming.get("vps_sync_fields"))
    else:
        opts["vps_sync_fields"] = core.normalize_vps_sync_fields(opts.get("vps_sync_fields"))
    opts["vps_fill_blank_only"] = bool(opts.get("vps_fill_blank_only", False))
    opts["imported_files_action"] = normalize_imported_files_action(
        str(opts.get("imported_files_action") or "keep")
    )
    if "update_include_prereleases" not in incoming and "update_stable_only" in incoming:
        opts["update_include_prereleases"] = not bool(incoming["update_stable_only"])
    opts["update_include_prereleases"] = bool(opts.get("update_include_prereleases", False))
    opts["check_updates_on_startup"] = bool(opts.get("check_updates_on_startup", True))
    opts["dof_sync_secondary"] = bool(opts.get("dof_sync_secondary", True))
    opts["check_dof_updates_on_startup"] = bool(opts.get("check_dof_updates_on_startup", True))
    opts["save_dof_api_key"] = bool(opts.get("save_dof_api_key", False))
    opts.pop("dof_api_key", None)
    opts["save_vpxmedia_api_key"] = bool(opts.get("save_vpxmedia_api_key", False))
    opts["vpxmedia_mirror_popper"] = bool(opts.get("vpxmedia_mirror_popper", True))
    opts["vpxmedia_convert_for_popper"] = bool(opts.get("vpxmedia_convert_for_popper", True))
    opts.pop("vpxmedia_api_key", None)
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
    if any(".pac" in w and core.classify_warning(w) == "action" for w in plan.warnings) or any(
        tr.kind == "pac_convert" for tr in plan.transfers
    ):
        tags.append("pac")
    if any("exceeds Windows 260-char limit" in w for w in plan.warnings):
        tags.append("long-path")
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
    plays_109 = g109.plays if (g109 is not None and g109.played_in_109) else 0
    last_played_109 = g109.last_played if (g109 is not None and g109.played_in_109) else ""
    date_added_109 = g109.date_added if g109 is not None else ""
    loc_plays, loc_last = local_activity
    if plays_109 == 0 and (migrated or partial_new > 0) and loc_plays > 0:
        prev_plays = g108.plays if g108 is not None else 0
        prev_last = g108.last_played if g108 is not None else ""
        if date_added_109:
            if core._is_played_after_added(loc_plays, loc_last, date_added_109):
                plays_109 = loc_plays - prev_plays if loc_plays > prev_plays else 1
                last_played_109 = loc_last
        elif g108 is not None and (
            loc_plays > prev_plays or (loc_last and prev_last and loc_last > prev_last)
        ):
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
        "date_added_109": date_added_109,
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
    pac_tables = sum(
        1 for p in plans if any(".pac" in w and core.classify_warning(w) == "action" for w in p.warnings)
    )
    long_path_tables = sum(
        1 for p in plans if any("exceeds Windows 260-char limit" in w for w in p.warnings)
    )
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
                    "These tables play looping FullDMD videos natively inside VPX 10.9 "
                    "(<code>pupvideos/&lt;rom&gt;/</code>, <code>Priority.PUP = 40</code>, and <code>displays.pup</code>). "
                    "Leave <code>KeepDisplays</code> cleared on your 10.9 Popper emulator (the default in "
                    "<strong>Add Migrated to Popper 10.9</strong> / <code>--popper-add-109</code>) so Popper doesn't "
                    "decode videos underneath VPX."
                ),
                "jump": None,
            }
        )
    if nix_tables:
        items.append(
            {
                "id": "nix-fulldmd",
                "html": (
                    f"<strong>Static PNG FullDMD (<code>.nix</code>) for {nix_tables} table(s):</strong> "
                    "With ScoreView in <strong>Windowed</strong> mode sized to your full 3rd screen (e.g. "
                    "<code>1920x1080</code> at <code>X=0, Y=0</code>), VPX 10.9 displays the static "
                    "<code>(Nixie)</code> PNG background from <code>&lt;TableName&gt;.nix</code> automatically. "
                    "Leave Popper's <code>KeepDisplays</code> cleared on your 10.9 emulator so VPX drives ScoreView directly."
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
    if long_path_tables:
        items.append(
            {
                "id": "review-long-paths",
                "html": (
                    f"Shorten destination paths for <strong>{long_path_tables}</strong> table(s) exceeding "
                    "Windows' 260-character <code>MAX_PATH</code> limit before copying (use a shorter "
                    "Destination Tables root like <code>C:\\VP109\\Tables</code> or shorten the table name)."
                ),
                "jump": "long-path",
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
                    "<code>PlayMusic</code> calls &mdash; if external music is missing, copy the table's files from "
                    "<code>10.8\\Music\\</code> into <code>&lt;Table&gt;\\music\\</code> (ignore if audio comes from ROM, AltSound, or PuP)."
                ),
                "jump": "dyn-music",
            }
        )
    return items
