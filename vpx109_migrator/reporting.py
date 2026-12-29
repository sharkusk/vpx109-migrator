"""Offline CSV/HTML migration reports and terminal summary/checklist formatting."""

from __future__ import annotations

import csv
import html
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .diagnostics import (
    DofCheckResult,
    Vpx109IniCheckResult,
    format_dof_checklist_cli,
    format_dof_checklist_html,
    format_vpx109_ini_checklist_cli,
    format_vpx109_ini_checklist_html,
)
from .executor import compute_size_estimates
from .models import (
    SizeEstimate,
    TablePlan,
    __version__,
    _atomic_write_bytes,
    classify_warning,
    format_bytes,
    split_warnings,
    transfer_mode,
)
from .planner import format_orphan_sidecars_html

def archive_existing_report(path: Path) -> Path | None:
    """If ``path`` already exists, rename it with a timestamp so prior reports are never lost."""

    if not path.is_file():
        return None
    try:
        stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d_%H%M%S")
    except OSError:
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    candidate = path.with_name(f"{path.stem}_{stamp}{path.suffix}")
    counter = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{stamp}_{counter}{path.suffix}")
        counter += 1
    try:
        path.rename(candidate)
        return candidate
    except OSError:
        return None


def write_report(plans: Sequence[TablePlan], report: Path, dry_run: bool) -> None:
    report.parent.mkdir(parents=True, exist_ok=True)
    with report.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "table",
                "mode",
                "transfer_mode",
                "size",
                "size_bytes",
                "estimated_new_disk_bytes",
                "detected_rom",
                "rom_source",
                "resolved_base_rom",
                "parent_roms",
                "alternate_roms",
                "pup_pack",
                "transferred_items",
                "shared_asset_overrides",
                "action_items",
                "info_notes",
                "missing",
            ],
        )
        writer.writeheader()
        for plan in plans:
            items = []
            for transfer in plan.transfers:
                relative = transfer.dest.relative_to(plan.dest_dir).as_posix()
                if transfer.kind == "info":
                    note = " (from Popper)" if plan.used_popper else " (generated)"
                elif transfer.note and transfer.kind != "alias":
                    note = f" ({transfer.note})"
                else:
                    note = ""
                items.append(f"{transfer.action} {relative}{note}")
            actions, infos = split_warnings(plan.warnings)
            writer.writerow(
                {
                    "table": plan.stem,
                    "mode": "DRY-RUN" if dry_run or not plan.selected else "EXECUTE",
                    "transfer_mode": transfer_mode(plan),
                    "size": format_bytes(plan.size_bytes),
                    "size_bytes": plan.size_bytes,
                    "estimated_new_disk_bytes": plan.new_disk_bytes,
                    "detected_rom": plan.rom or "",
                    "rom_source": plan.rom_source,
                    "resolved_base_rom": plan.base_rom or "",
                    "parent_roms": " ".join(plan.parent_roms),
                    "alternate_roms": " ".join(plan.alternate_roms),
                    "pup_pack": plan.pup_pack or "",
                    "transferred_items": "; ".join(items),
                    "shared_asset_overrides": "; ".join(plan.shared_overrides),
                    "action_items": " | ".join(actions),
                    "info_notes": " | ".join(infos),
                    "missing": " | ".join(plan.missing),
                }
            )


def write_html_report(
    plans: Sequence[TablePlan],
    html_path: Path,
    dry_run: bool,
    size_estimate: SizeEstimate | int,
    dest_tables: Path | None = None,
    *,
    dmd_global: str | None = None,
    screenres: str | None = None,
    dof_check: DofCheckResult | None = None,
    vpx109_ini_check: Vpx109IniCheckResult | None = None,
    migrated_stems: set[str] | None = None,
    partial_new_counts: dict[str, int] | None = None,
    orphans: Sequence[str] | None = None,
    disk_space: dict[str, Any] | None = None,
) -> None:
    """Write a self-contained, offline HTML report with Action vs Info separation and checklist."""

    if isinstance(size_estimate, int):
        size_estimate = SizeEstimate(
            total_bytes=size_estimate, copy_bytes=size_estimate, mode_label="copy"
        )
    html_path.parent.mkdir(parents=True, exist_ok=True)
    esc = html.escape
    total_tables = len(plans)
    CONFIG_OVERRIDE_MARKERS = (
        "DmdDevice.ini has",
        "DmdDevice.ini override needs",
        "B2STableSettings.xml; review",
        "Popper AltRunMode",
        "Popper custom launch",
        "VPinMAME registry has",
        "legacy B2S .res",
    )

    action_tables = 0
    info_tables = 0
    missing_rom_tables = 0
    missing_b2s_tables = 0
    pac_tables = 0
    pac_pill_tables = 0
    long_path_tables = 0
    vpinspa_tables = 0
    dyn_music_tables = 0
    config_override_tables = 0
    split_vpreg_tables = 0
    error_tables = 0
    migrated_set = migrated_stems or set()
    partial_map = partial_new_counts or {}
    migrated_tables = 0
    pending_tables = 0

    mode_label = "DRY-RUN" if dry_run else "EXECUTE"
    xfer_mode_label = size_estimate.mode_label.upper()
    same_drive_est = size_estimate.estimated_new_same_drive
    cross_drive_est = size_estimate.estimated_new_cross_drive
    if size_estimate.mode_label == "copy":
        space_sub = f"Mode: {xfer_mode_label} &middot; Estimated disk space: {esc(format_bytes(same_drive_est))}"
        est_card_lbl = f"Est. Disk Space ({xfer_mode_label})"
    else:
        space_sub = (
            f"Mode: {xfer_mode_label} &middot; Total footprint: {esc(format_bytes(cross_drive_est))} "
            f"&middot; Est. new space (same drive): {esc(format_bytes(same_drive_est))}"
        )
        est_card_lbl = f"Est. New Space ({xfer_mode_label}, same drive)"
    if disk_space and disk_space.get("available"):
        free_txt = esc(str(disk_space.get("free_fmt") or ""))
        if disk_space.get("insufficient"):
            space_sub += (
                f" &middot; <strong style='color:var(--err);'>Free on dest: {free_txt} "
                f"(short by {esc(str(disk_space.get('shortfall_fmt') or ''))})</strong>"
            )
        elif disk_space.get("low_headroom"):
            space_sub += f" &middot; <strong style='color:var(--warn);'>Free on dest: {free_txt} (low space)</strong>"
        else:
            space_sub += f" &middot; Free on dest: {free_txt}"

    rows_html: list[str] = []
    for plan in plans:
        actions, infos = split_warnings(plan.warnings)
        tags: list[str] = []
        is_migrated = plan.stem in migrated_set
        partial_cnt = partial_map.get(plan.stem, 0)
        if is_migrated:
            tags.append("migrated")
            migrated_tables += 1
        else:
            tags.append("pending")
            pending_tables += 1
        if actions or plan.error:
            tags.append("action-needed")
            action_tables += 1
        if infos:
            tags.append("info-notes")
            info_tables += 1
        if any(m.startswith("ROM ") for m in plan.missing):
            tags.append("missing-rom")
            missing_rom_tables += 1
        if "directb2s" in plan.missing:
            tags.append("missing-b2s")
            missing_b2s_tables += 1
        has_pac_warn = any(".pac" in w and classify_warning(w) == "action" for w in plan.warnings)
        has_pac_conv = any(tr.kind == "pac_convert" for tr in plan.transfers)
        if has_pac_warn:
            pac_tables += 1
        if has_pac_warn or has_pac_conv:
            tags.append("pac")
            pac_pill_tables += 1
        if any("exceeds Windows 260-char limit" in w for w in plan.warnings):
            tags.append("long-path")
            long_path_tables += 1
        if any("VPinSPA" in w for w in plan.warnings):
            tags.append("vpinspa")
            vpinspa_tables += 1
        if any("PlayMusic" in w for w in plan.warnings):
            tags.append("dyn-music")
            dyn_music_tables += 1
        if any(any(m in w for m in CONFIG_OVERRIDE_MARKERS) for w in plan.warnings):
            tags.append("config-override")
            config_override_tables += 1
        vpreg_tr = next((t for t in plan.transfers if t.kind == "vpreg"), None)
        vpreg_badge = "empty"
        if vpreg_tr is not None:
            if "split from" in vpreg_tr.note:
                tags.append("split-vpreg")
                vpreg_badge = "split"
                split_vpreg_tables += 1
            elif "shared" in vpreg_tr.note:
                vpreg_badge = "shared"
        if plan.error or any(t.status == "error" for t in plan.transfers):
            tags.append("errors")
            error_tables += 1

        rom_bits: list[str] = []
        if plan.rom:
            rom_bits.append(f"<code>{esc(plan.rom)}</code>")
            if plan.rom_source == "non-ROM (Original/EM)":
                rom_bits.append("<div class='sub'>non-ROM (Original/EM)</div>")
            elif plan.base_rom and plan.base_rom.casefold() != plan.rom.casefold():
                rom_bits.append(f"&rarr; <code>{esc(plan.base_rom)}</code>")
        else:
            rom_bits.append("<span class='muted'>(none)</span>")
        if plan.parent_roms:
            rom_bits.append(
                "<div class='sub'>parents: "
                + ", ".join(f"<code>{esc(p)}</code>" for p in plan.parent_roms)
                + "</div>"
            )
        if plan.alternate_roms:
            rom_bits.append(
                "<div class='sub'>alternates: "
                + ", ".join(f"<code>{esc(a)}</code>" for a in plan.alternate_roms)
                + "</div>"
            )

        action_cards: list[str] = []
        if plan.error:
            action_cards.append(
                f"<div class='msg msg-err'><span class='tag tag-err'>ERROR</span>"
                f"<span>{esc(plan.error)}</span></div>"
            )
        for msg in actions:
            action_cards.append(
                f"<div class='msg msg-act'><span class='tag tag-act'>ACTION</span>"
                f"<span>{esc(msg)}</span></div>"
            )
        info_cards = [
            f"<div class='msg msg-info'><span class='tag tag-info'>INFO</span>"
            f"<span>{esc(msg)}</span></div>"
            for msg in infos
        ]
        miss_cards = [
            f"<div class='msg msg-miss'><span class='tag tag-miss'>MISSING</span>"
            f"<span>{esc(m)}</span></div>"
            for m in plan.missing
        ]

        transfer_lines: list[str] = []
        ordered_transfers = (
            sorted(plan.transfers, key=lambda t: (1 if t.already_exists else 0))
            if partial_cnt > 0
            else plan.transfers
        )
        for tr in ordered_transfers:
            rel = tr.dest.relative_to(plan.dest_dir).as_posix()
            note = ""
            if tr.kind == "info":
                if tr.action == "UPDATE" and tr.note:
                    note = f" ({tr.note})"
                else:
                    note = " (from Popper)" if plan.used_popper else " (generated)"
            elif tr.note and tr.kind != "alias":
                note = f" ({tr.note})"
            status_tag = f" [{tr.status}]" if tr.status else ""
            size_tag = f" <span class='muted'>({esc(format_bytes(tr.size_bytes))})</span>" if tr.size_bytes else ""
            if partial_cnt > 0 and not tr.already_exists:
                if tr.action == "REMOVE":
                    prefix = "<span class='badge b-shared' style='font-size:10px;padding:1px 5px;margin-right:4px;color:#ff8078;'>CLEANUP</span>"
                else:
                    prefix = "<span class='badge b-split' style='font-size:10px;padding:1px 5px;margin-right:4px;'>NEW</span>"
                li_style = ""
                exists_tag = ""
            elif partial_cnt > 0 and tr.already_exists:
                prefix = ""
                li_style = " style='opacity:.55'"
                exists_tag = " <span class='muted'>[already in 10.9]</span>"
            else:
                prefix = ""
                li_style = ""
                exists_tag = ""
            transfer_lines.append(
                f"<li{li_style}>{prefix}<span class='act act-{esc(tr.action.lower())}'>{esc(tr.action)}</span> "
                f"<code>{esc(rel)}</code>{esc(note)}{size_tag}{esc(status_tag)}{exists_tag}</li>"
            )
        summary_lbl = (
            f"{partial_cnt} new / {len(plan.transfers)} items"
            if partial_cnt > 0
            else f"{len(plan.transfers)} items"
        )
        details_html = (
            f"<details><summary>{summary_lbl}</summary>"
            f"<ul class='xfer-list'>{''.join(transfer_lines)}</ul></details>"
        )

        size_cell = f"<strong>{esc(format_bytes(plan.size_bytes))}</strong>"
        if size_estimate.mode_label != "copy" or plan.new_disk_bytes < plan.size_bytes:
            size_cell += f"<div class='sub'>new: {esc(format_bytes(plan.new_disk_bytes))}</div>"

        search_blob = " ".join(
            [
                plan.stem,
                plan.rom or "",
                plan.base_rom or "",
                *plan.parent_roms,
                *plan.alternate_roms,
                plan.pup_pack or "",
            ]
        ).casefold()
        pup_cell = (
            f"<code>{esc(plan.pup_pack)}</code>"
            if plan.pup_pack
            else '<span class="muted">-</span>'
        )
        action_cell = "".join(action_cards) or '<span class="muted">-</span>'
        info_cell = "".join(info_cards) or '<span class="muted">-</span>'
        miss_cell = "".join(miss_cards) or '<span class="muted">-</span>'
        status_badge = ""
        if is_migrated:
            status_badge = " <span class='badge b-split'>already migrated</span>"
        elif partial_cnt > 0:
            status_badge = f" <span class='badge b-shared'>in 10.9 (+{partial_cnt} new)</span>"
        rows_html.append(
            f"<tr data-tags='{esc(' '.join(tags))}' data-search='{esc(search_blob)}' "
            f"data-name='{esc(plan.stem.casefold())}' data-size='{plan.size_bytes}'>"
            f"<td><strong>{esc(plan.stem)}</strong>{status_badge}{details_html}</td>"
            f"<td class='size-col'>{size_cell}</td>"
            f"<td>{''.join(rom_bits)}</td>"
            f"<td>{pup_cell}</td>"
            f"<td><span class='badge b-{vpreg_badge}'>{vpreg_badge}</span></td>"
            f"<td class='msg-col'>{action_cell}</td>"
            f"<td class='msg-col'>{info_cell}</td>"
            f"<td class='msg-col'>{miss_cell}</td>"
            f"</tr>"
        )

    dest_label = str(dest_tables) if dest_tables else r"C:\VisualPinball109\Tables"
    root_label = str(dest_tables.parent) if dest_tables else r"C:\VisualPinball109"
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
    checklist_items: list[tuple[str, str, str | None]] = [
        (
            "install-109",
            f"Verify VPX 10.9 x64 (BGFX) is installed in <code>{esc(root_label)}</code> alongside your existing 10.8 install (if not already installed, install and launch it once so it creates <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code>). Settings stay isolated from 10.8; for a custom local folder pass <code>-PrefPath \"&lt;folder&gt;\"</code> instead of placing an empty <code>VPinballX.ini</code> next to the exe.",
            None,
        ),
        (
            "configure-109",
            f"Launch <code>VPinballX_BGFX64.exe</code> once, point Tables to <code>{esc(dest_label)}</code>, and configure <strong>Displays (F12)</strong>, <strong>SDL Input</strong>, <strong>Audio/SSF</strong>, and built-in <strong>Plugins</strong> (PinMAME, B2S, ScoreView, Serum, VNI, AltSound, FlexDMD, PUP, DOF).{screenres_note}",
            None,
        ),
        (
            "configure-scoreview",
            f"<strong>Set Display &amp; Renderer Priorities once globally (Windowed ScoreView):</strong> VPX 10.9 renders PinMAME, FlexDMD, and 3-screen B2S DMDs through its built-in <strong>ScoreView</strong> window (not Freezy's <code>DmdDevice.ini</code>). Launch a B2S table, press <strong>F12</strong> (so <strong>B2S Backglass &amp; FullDMD</strong> appears), keep ScoreView in <strong>Windowed</strong> mode, and set global <strong>Renderer priorities</strong>: <strong>ScoreView</strong> (<code>Nixie = 30</code>, <code>B2S = 20</code>, <code>PUP = 10</code>, <code>Frontend = 0</code>; self-contained 3-screen B2S tables like Taxi/Diner get per-table <code>Priority.B2S = 40</code>), <strong>Backglass</strong> (<code>PUP = 30</code>, <code>B2S = 20</code>, <code>Nixie = 10</code>, <code>Frontend = 0</code> so Frontend images never cover live B2S/PUP backglasses), and <strong>Topper</strong> (<code>PUP = 20</code>, <code>Nixie = 10</code>, <code>Frontend = 0</code>). <strong>Save globally</strong> to <code>VPinballX.ini</code>.{dmd_note}",
            None,
        ),
        (
            "dof-global",
            format_dof_checklist_html(dof_check),
            None,
        ),
    ]
    vpx109_ini_html = format_vpx109_ini_checklist_html(vpx109_ini_check)
    if vpx109_ini_html:
        checklist_items.insert(3, ("vpx109-ini", vpx109_ini_html, None))
    checklist_items.extend([
        (
            "popper-emu",
            "<strong>Add VPX 10.9 to PinUP Popper:</strong> With Popper closed, use opt-in "
            "<strong>Add Migrated to Popper 10.9</strong> in the Web UI (or <code>--popper-add-109 --execute</code>) "
            "to automatically create <code>Visual Pinball X 10.9</code> sharing your existing "
            "<code>POPMedia</code> folder, clear <code>KeepDisplays</code> on 10.9 (pass "
            "<code>--popper-keep-displays</code> to keep 10.8's overlays), clone playlists + "
            "<code>GamesExtra</code>, and add a 10.9 SQL playlist (with an automatic <code>PUPDatabase.db</code> backup) "
            "&mdash; <em>or</em> add the emulator manually launching "
            "<code>VPinballX_BGFX64.exe -play \"[GAMEFULLNAME]\"</code> with <strong>subfolder scanning</strong> enabled.",
            None,
        ),
        (
            "popper-sql",
            "<strong>Verify &amp; Retire from 10.8 gradually:</strong> Test migrated tables in VPX 10.9 across sessions "
            "and mark them <strong>Verified</strong> (saved in <code>migration_state.json</code>), then use "
            "<strong>Retire Verified from 10.8</strong> in the Web UI (or <code>--retire-from-108 --execute</code>) "
            "to stage verified 10.8 files into <code>_retired_to_109/</code> (with <strong>1-click Restore</strong> / "
            "<code>--restore-retired</code>) and merge play stats &amp; <code>HighScores</code> into 10.9 "
            "&mdash; or optionally widen your 10.8 Popper playlist SQL manually to include both emulator IDs while testing.",
            None,
        ),
    ])
    pup_fulldmd_tables = sum(1 for p in plans if any(t.kind == "pup_fulldmd_cfg" for t in p.transfers))
    nix_tables = sum(1 for p in plans if any(t.kind == "nix" for t in p.transfers))
    orphan_html = format_orphan_sidecars_html(orphans or [])
    if orphan_html:
        checklist_items.append(("orphan-sidecars", orphan_html, None))
    if pup_fulldmd_tables:
        checklist_items.append(
            (
                "fulldmd-pup-video",
                f"<strong>Animated Video FullDMD PuP-Packs for {pup_fulldmd_tables} table(s):</strong> "
                "These tables play looping FullDMD videos natively inside VPX 10.9 "
                "(<code>pupvideos/&lt;rom&gt;/</code>, <code>Priority.PUP = 40</code>, and <code>displays.pup</code>). "
                "Leave <code>KeepDisplays</code> cleared on your 10.9 Popper emulator (the default in "
                "<strong>Add Migrated to Popper 10.9</strong> / <code>--popper-add-109</code>) so Popper doesn't "
                "decode videos underneath VPX.",
                None,
            )
        )
    if nix_tables:
        checklist_items.append(
            (
                "nix-fulldmd",
                f"<strong>Static PNG FullDMD (<code>.nix</code>) for {nix_tables} table(s):</strong> "
                "With ScoreView in <strong>Windowed</strong> mode sized to your full 3rd screen (e.g. "
                "<code>1920x1080</code> at <code>X=0, Y=0</code>), VPX 10.9 displays the static "
                "<code>(Nixie)</code> PNG background from <code>&lt;TableName&gt;.nix</code> automatically. "
                "Leave Popper's <code>KeepDisplays</code> cleared on your 10.9 emulator so VPX drives ScoreView directly.",
                None,
            )
        )
    if missing_rom_tables:
        checklist_items.append(
            (
                "review-roms",
                f"Resolve <strong>{missing_rom_tables}</strong> table(s) with missing PinMAME ROMs (add missing ROM zips or <code>VPMAlias.txt</code> entries).",
                "missing-rom",
            )
        )
    if pac_tables:
        checklist_items.append(
            (
                "review-pac",
                f"Replace or decrypt <strong>{pac_tables}</strong> encrypted <code>.pac</code> colorization(s) with <code>.pal</code>+<code>.vni</code> or Serum <code>.cRZ</code> (VPX 10.9's native VNI plugin does not load <code>.pac</code>).",
                "pac",
            )
        )
    if long_path_tables:
        checklist_items.append(
            (
                "review-long-paths",
                f"Shorten destination paths for <strong>{long_path_tables}</strong> table(s) exceeding Windows' 260-character <code>MAX_PATH</code> limit before copying (use a shorter Destination Tables root like <code>C:\\VP109\\Tables</code> or shorten the table name).",
                "long-path",
            )
        )
    if vpinspa_tables:
        checklist_items.append(
            (
                "review-vpinspa",
                f"Check <strong>{vpinspa_tables}</strong> legacy <code>VPinSPA.Controller</code> table(s) (not supported by VPX 10.9's built-in PinMAME plugin).",
                "vpinspa",
            )
        )
    if config_override_tables:
        checklist_items.append(
            (
                "review-overrides",
                f"Review <strong>{config_override_tables}</strong> table(s) with legacy config overrides (<code>DmdDevice.ini</code>, <code>B2STableSettings.xml</code>, Popper <code>AltRunMode</code>/<code>ALTEXE</code>, or <code>.res</code>). Setting ScoreView globally above covers most <code>DmdDevice.ini</code> entries &mdash; only add per-table F12 overrides for special layouts (e.g., hiding the DMD for a PuP-Pack).",
                "config-override",
            )
        )
    if dyn_music_tables:
        checklist_items.append(
            (
                "review-music",
                f"Verify audio playback on <strong>{dyn_music_tables}</strong> table(s) with dynamic <code>PlayMusic</code> calls &mdash; if external music is missing, copy the table's files from <code>10.8\\Music\\</code> into <code>&lt;Table&gt;\\music\\</code> (ignore if audio comes from ROM, AltSound, or PuP).",
                "dyn-music",
            )
        )

    checklist_html_parts: list[str] = []
    for cid, text_html, filter_target in checklist_items:
        jump = (
            f" <button type='button' class='jump-btn' data-jump='{esc(filter_target)}'>Show tables &rarr;</button>"
            if filter_target
            else ""
        )
        checklist_html_parts.append(
            f"<label class='chk-row'><input type='checkbox' data-chk='{esc(cid)}'>"
            f"<span>{text_html}{jump}</span></label>"
        )

    migrated_card_html = (
        f'  <div class="card"><div class="num" style="color:var(--ok);">{migrated_tables}</div><div class="lbl">Already Migrated</div></div>\n'
        if migrated_tables
        else ""
    )
    migrated_pills_html = (
        f'  <button class="pill" data-filter="pending">Pending ({pending_tables})</button>\n'
        f'  <button class="pill" data-filter="migrated">Already Migrated ({migrated_tables})</button>\n'
        if migrated_tables
        else ""
    )
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VPX 10.9 Migration Report ({mode_label})</title>
<style>
  :root {{ --bg:#0f131a; --card:#171d27; --border:#283244; --text:#e6edf3; --muted:#8b97a8; --accent:#58a6ff; --warn:#e3b341; --err:#f85149; --ok:#3fb950; --miss:#ff9b71; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:20px; background:var(--bg); color:var(--text); font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }}
  h1 {{ margin:0 0 4px; font-size:20px; }}
  .subtitle {{ color:var(--muted); margin-bottom:16px; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:10px; margin-bottom:16px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:12px; }}
  .card .num {{ font-size:22px; font-weight:700; }}
  .card .lbl {{ color:var(--muted); font-size:12px; margin-top:2px; }}
  .card-act .num {{ color:var(--warn); }}
  .checklist-box {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:12px 14px; margin-bottom:16px; }}
  .checklist-box > summary {{ cursor:pointer; font-weight:600; font-size:14px; color:var(--text); display:flex; align-items:center; gap:8px; }}
  .chk-progress {{ font-size:12px; color:var(--muted); font-weight:400; }}
  .chk-list {{ display:flex; flex-direction:column; gap:8px; margin-top:12px; }}
  .chk-row {{ display:flex; align-items:flex-start; gap:10px; font-size:13px; cursor:pointer; padding:6px 8px; border-radius:6px; background:#121720; border:1px solid #202938; }}
  .chk-row input {{ margin-top:3px; accent-color:var(--ok); }}
  .chk-row.done span {{ text-decoration:line-through; color:var(--muted); }}
  .jump-btn {{ margin-left:6px; background:#1f3a5f; color:#9ecbff; border:1px solid #2d5180; border-radius:4px; padding:1px 7px; font-size:11px; cursor:pointer; }}
  .jump-btn:hover {{ background:#294c7a; }}
  .toolbar {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:14px; }}
  input[type=search] {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:6px; padding:7px 10px; min-width:240px; font-size:13px; }}
  .pill {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:999px; padding:5px 11px; cursor:pointer; font-size:12px; }}
  .pill.active {{ background:var(--accent); color:#0b1117; border-color:var(--accent); font-weight:600; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:8px; overflow:hidden; }}
  th, td {{ text-align:left; vertical-align:top; padding:10px; border-bottom:1px solid var(--border); }}
  th {{ background:#121822; font-size:12px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); position:sticky; top:0; z-index:2; }}
  th.sortable {{ cursor:pointer; user-select:none; }}
  th.sortable:hover {{ color:var(--text); }}
  .size-col {{ white-space:nowrap; }}
  .msg-col {{ min-width:200px; }}
  tr.hidden {{ display:none; }}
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
  details {{ margin-top:4px; }}
  summary {{ cursor:pointer; color:var(--accent); font-size:12px; }}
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
</style>
</head>
<body>
<h1>VPX 10.9 Migration Report <span class="badge b-split">{esc(mode_label)}</span> <span class="badge b-empty">v{esc(__version__)}</span></h1>
<div class="subtitle">Showing <span id="visible-count">{total_tables}</span> of {total_tables} tables (<span id="visible-size">{esc(format_bytes(cross_drive_est))}</span>) &middot; {space_sub}</div>
<div class="cards">
  <div class="card"><div class="num">{total_tables}</div><div class="lbl">Tables</div></div>
{migrated_card_html}  <div class="card"><div class="num">{esc(format_bytes(cross_drive_est))}</div><div class="lbl">Total Footprint</div></div>
  <div class="card"><div class="num">{esc(format_bytes(same_drive_est))}</div><div class="lbl">{esc(est_card_lbl)}</div></div>
  <div class="card card-act"><div class="num">{action_tables}</div><div class="lbl">Action Needed</div></div>
  <div class="card"><div class="num">{info_tables}</div><div class="lbl">Info Notes</div></div>
  <div class="card"><div class="num">{config_override_tables}</div><div class="lbl">Config Overrides</div></div>
  <div class="card"><div class="num">{split_vpreg_tables}</div><div class="lbl">VPReg.stg Split</div></div>
  <div class="card"><div class="num">{missing_rom_tables}</div><div class="lbl">Missing ROM</div></div>
  <div class="card"><div class="num">{pac_tables}</div><div class="lbl">.pac Warnings</div></div>
  <div class="card"><div class="num">{error_tables}</div><div class="lbl">Errors</div></div>
</div>
<details class="checklist-box" open>
  <summary>Post-Migration Checklist <span class="chk-progress" id="chk-progress">(0/{len(checklist_items)} completed)</span></summary>
  <div class="chk-list">
    {''.join(checklist_html_parts)}
  </div>
</details>
<div class="toolbar" id="table-toolbar">
  <input id="q" type="search" placeholder="Filter by table name, ROM, or PuP pack...">
  <button class="pill active" data-filter="all">All ({total_tables})</button>
{migrated_pills_html}  <button class="pill" data-filter="action-needed">Action Needed ({action_tables})</button>
  <button class="pill" data-filter="info-notes">Info Notes ({info_tables})</button>
  <button class="pill" data-filter="config-override">Config Overrides ({config_override_tables})</button>
  <button class="pill" data-filter="missing-rom">Missing ROM ({missing_rom_tables})</button>
  <button class="pill" data-filter="missing-b2s">Missing Backglass ({missing_b2s_tables})</button>
  <button class="pill" data-filter="pac">.pac Colorization ({pac_pill_tables})</button>
  {f'<button class="pill" data-filter="long-path">Long Path 260+ ({long_path_tables})</button>' if long_path_tables else ''}
  {f'<button class="pill" data-filter="vpinspa">VPinSPA ({vpinspa_tables})</button>' if vpinspa_tables else ''}
  <button class="pill" data-filter="dyn-music">Dynamic Music ({dyn_music_tables})</button>
  <button class="pill" data-filter="split-vpreg">Split VPReg ({split_vpreg_tables})</button>
  <button class="pill" data-filter="errors">Errors ({error_tables})</button>
</div>
<table>
  <thead>
    <tr>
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
  <tbody id="rows">
    {''.join(rows_html)}
  </tbody>
</table>
<script>
(() => {{
  const q = document.getElementById('q');
  const pills = Array.from(document.querySelectorAll('.pill'));
  const tbody = document.getElementById('rows');
  let rows = Array.from(tbody.querySelectorAll('tr'));
  const vis = document.getElementById('visible-count');
  const visSize = document.getElementById('visible-size');
  let active = 'all';
  let sortKey = 'name';
  let sortAsc = true;
  function fmtBytes(n) {{
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let v = n;
    for (const u of units) {{
      if (v < 1024 || u === 'TB') return u === 'B' ? `${{Math.round(v)}} B` : `${{v.toFixed(1)}} ${{u}}`;
      v /= 1024;
    }}
    return `${{n}} B`;
  }}
  function apply() {{
    const needle = q.value.trim().toLowerCase();
    let shown = 0;
    let totalBytes = 0;
    for (const row of rows) {{
      const tags = (row.dataset.tags || '').split(' ');
      const matchTag = active === 'all' || tags.includes(active);
      const matchText = !needle || (row.dataset.search || '').includes(needle);
      const ok = matchTag && matchText;
      row.classList.toggle('hidden', !ok);
      if (ok) {{
        shown++;
        totalBytes += Number(row.dataset.size || 0);
      }}
    }}
    vis.textContent = shown;
    visSize.textContent = fmtBytes(totalBytes);
  }}
  function setFilter(filterName) {{
    active = filterName;
    pills.forEach(x => x.classList.toggle('active', x.dataset.filter === filterName));
    apply();
  }}
  document.querySelectorAll('th.sortable').forEach(th => th.addEventListener('click', () => {{
    const key = th.dataset.sort;
    if (sortKey === key) sortAsc = !sortAsc;
    else {{ sortKey = key; sortAsc = key === 'name'; }}
    rows.sort((a, b) => {{
      if (sortKey === 'size') {{
        const diff = Number(a.dataset.size || 0) - Number(b.dataset.size || 0);
        return sortAsc ? diff : -diff;
      }}
      const cmp = (a.dataset.name || '').localeCompare(b.dataset.name || '');
      return sortAsc ? cmp : -cmp;
    }});
    rows.forEach(r => tbody.appendChild(r));
  }}));
  q.addEventListener('input', apply);
  pills.forEach(p => p.addEventListener('click', () => setFilter(p.dataset.filter)));
  document.querySelectorAll('.jump-btn').forEach(btn => btn.addEventListener('click', (ev) => {{
    ev.preventDefault();
    ev.stopPropagation();
    setFilter(btn.dataset.jump);
    document.getElementById('table-toolbar').scrollIntoView({{ behavior: 'smooth' }});
  }}));

  // Persist post-migration checklist state in localStorage
  const storeKey = 'vpx109_checklist_' + location.pathname;
  let saved = {{}};
  try {{ saved = JSON.parse(localStorage.getItem(storeKey) || '{{}}'); }} catch (_e) {{}}
  const boxes = Array.from(document.querySelectorAll('input[data-chk]'));
  const prog = document.getElementById('chk-progress');
  function updateChecklist() {{
    let done = 0;
    for (const box of boxes) {{
      const isDone = box.checked;
      box.closest('.chk-row').classList.toggle('done', isDone);
      saved[box.dataset.chk] = isDone;
      if (isDone) done++;
    }}
    prog.textContent = `(${{done}}/${{boxes.length}} completed)`;
    try {{ localStorage.setItem(storeKey, JSON.stringify(saved)); }} catch (_e) {{}}
  }}
  for (const box of boxes) {{
    if (saved[box.dataset.chk]) box.checked = true;
    box.addEventListener('change', updateChecklist);
  }}
  updateChecklist();
}})();
</script>
</body>
</html>
"""
    _atomic_write_bytes(html_path, page.encode("utf-8"))


def print_plan(plan: TablePlan, dry_run: bool) -> None:
    prefix = "DRY-RUN " if dry_run else ""
    if plan.size_bytes and plan.new_disk_bytes != plan.size_bytes:
        size_note = f"  [{format_bytes(plan.size_bytes)} total, {format_bytes(plan.new_disk_bytes)} new on same drive]"
    elif plan.size_bytes:
        size_note = f"  [{format_bytes(plan.size_bytes)}]"
    else:
        size_note = ""
    print(f"\n{plan.stem}{size_note}")
    rom = plan.rom or "(none)"
    base = plan.base_rom or "(none)"
    print(f"  ROM {rom} -> {base}  source={plan.rom_source or 'n/a'}")
    if plan.parent_roms:
        print(f"  split-set parents: {', '.join(plan.parent_roms)}")
    if plan.alternate_roms:
        print(f"  alternate ROMs: {', '.join(plan.alternate_roms)}")
    if plan.pup_explicit:
        print(f"  PuP pack: {plan.pup_pack}")
    for transfer in plan.transfers:
        relative = transfer.dest.relative_to(plan.dest_dir).as_posix()
        sz = f" ({format_bytes(transfer.size_bytes)})" if transfer.size_bytes else ""
        if transfer.source is None:
            print(f"  {prefix}{transfer.action:6} {relative}{sz}")
        else:
            print(f"  {prefix}{transfer.action:6} {transfer.source} -> {relative}{sz}")
    actions, infos = split_warnings(plan.warnings)
    for msg in actions:
        print(f"  action:  {msg}")
    for msg in infos:
        print(f"  info:    {msg}")
    for missing in plan.missing:
        print(f"  missing: {missing}")
    if plan.error:
        print(f"  error:   {plan.error}")


def planned_payload_bytes(plans: Sequence[TablePlan]) -> int:
    """Measure total payload bytes across selected plans."""

    return compute_size_estimates(plans).total_bytes


def print_summary(
    plans: Sequence[TablePlan],
    dry_run: bool,
    report: Path,
    size_estimate: SizeEstimate | None = None,
    html_report: Path | None = None,
    disk_space: dict[str, Any] | None = None,
) -> None:
    selected = [plan for plan in plans if plan.selected]
    missing = sum(len(plan.missing) for plan in selected)
    action_count = 0
    info_count = 0
    for plan in selected:
        actions, infos = split_warnings(plan.warnings)
        action_count += len(actions)
        info_count += len(infos)
    shared = sum(len(plan.shared_overrides) for plan in selected)
    if size_estimate is None:
        size_estimate = compute_size_estimates(selected)
    print("\nSummary")
    print(f"  tables selected: {len(selected)} of {len(plans)} scanned")
    if dry_run:
        copy_count = sum(1 for plan in selected for item in plan.transfers if item.action == "COPY")
        move_count = sum(1 for plan in selected for item in plan.transfers if item.action == "MOVE")
        link_count = sum(1 for plan in selected for item in plan.transfers if item.action == "LINK")
        create_count = sum(1 for plan in selected for item in plan.transfers if item.action == "CREATE")
        update_count = sum(1 for plan in selected for item in plan.transfers if item.action == "UPDATE")
        extract_count = sum(1 for plan in selected for item in plan.transfers if item.action == "EXTRACT")
        remove_count = sum(1 for plan in selected for item in plan.transfers if item.action == "REMOVE")
        parts = [f"COPY: {copy_count}", f"MOVE: {move_count}"]
        if link_count:
            parts.append(f"LINK: {link_count}")
        parts.append(f"CREATE: {create_count}")
        if update_count:
            parts.append(f"UPDATE: {update_count}")
        if extract_count:
            parts.append(f"EXTRACT: {extract_count}")
        if remove_count:
            parts.append(f"REMOVE: {remove_count}")
        print("  Planned " + "   ".join(parts))
    else:
        copied = sum(1 for plan in selected for item in plan.transfers if item.status == "copied")
        moved = sum(1 for plan in selected for item in plan.transfers if item.status == "moved")
        linked = sum(1 for plan in selected for item in plan.transfers if item.status == "hardlinked")
        created = sum(1 for plan in selected for item in plan.transfers if item.status == "created")
        updated = sum(1 for plan in selected for item in plan.transfers if item.status == "updated")
        removed = sum(1 for plan in selected for item in plan.transfers if item.status == "removed")
        skipped = sum(
            1 for plan in selected for item in plan.transfers if item.status.startswith("skipped")
        )
        failed = sum(1 for plan in selected for item in plan.transfers if item.status == "error")
        parts = [f"copied: {copied}", f"moved: {moved}"]
        if linked:
            parts.append(f"hardlinked: {linked}")
        parts.append(f"created: {created}")
        if updated:
            parts.append(f"updated: {updated}")
        if removed:
            parts.append(f"removed: {removed}")
        parts.extend([f"skipped: {skipped}", f"failed: {failed}"])
        print("  Completed " + "   ".join(parts))
    print(
        f"  total table footprint: {format_bytes(size_estimate.total_bytes)} "
        "(shared files counted once per selected table)"
    )
    if size_estimate.mode_label == "copy":
        print(
            f"  estimated new disk space (copy): {format_bytes(size_estimate.estimated_new_same_drive)}"
        )
    else:
        breakdown: list[str] = []
        if size_estimate.copy_bytes:
            breakdown.append(f"COPY {format_bytes(size_estimate.copy_bytes)}")
        if size_estimate.move_bytes:
            breakdown.append(f"MOVE {format_bytes(size_estimate.move_bytes)}")
        if size_estimate.link_bytes:
            breakdown.append(f"LINK {format_bytes(size_estimate.link_bytes)}")
        if size_estimate.create_bytes:
            breakdown.append(f"CREATE {format_bytes(size_estimate.create_bytes)}")
        print(
            f"  estimated new disk space ({size_estimate.mode_label}): "
            f"{format_bytes(size_estimate.estimated_new_same_drive)} on same drive / "
            f"{format_bytes(size_estimate.estimated_new_cross_drive)} on different drive"
        )
        if breakdown:
            print("  size breakdown: " + " | ".join(breakdown))
    if disk_space and disk_space.get("available"):
        print(
            f"  destination free space ({disk_space.get('drive_label') or disk_space.get('probe_path')}): "
            f"{disk_space.get('free_fmt')}"
        )
        if disk_space.get("warning"):
            print(f"  WARNING: {disk_space['warning']}")
    print(
        f"  missing items: {missing}   action items: {action_count}   "
        f"info notes: {info_count}   shared-asset overrides: {shared}"
    )
    print(f"  report (CSV):  {report}")
    if html_report is not None:
        print(f"  report (HTML): {html_report}")


def print_checklist(
    dest: Path,
    source_vpx: Path,
    *,
    dmd_global: str | None = None,
    screenres: str | None = None,
    dof_check: DofCheckResult | None = None,
    vpx109_ini_check: Vpx109IniCheckResult | None = None,
) -> None:
    root = dest.parent
    dmd_line = f"\n     Legacy DmdDevice.ini [virtualdmd]: {dmd_global}" if dmd_global else ""
    sr_line = f"\n     Legacy ScreenRes.txt: {screenres}" if screenres else ""
    dof_block = format_dof_checklist_cli(dof_check)
    ini_cli = format_vpx109_ini_checklist_cli(vpx109_ini_check)
    ini_block = f"\n  9. {ini_cli}" if ini_cli else ""
    print(
        f"""
Post-migration & PinUP Popper checklist (PUPDatabase.db is read-only unless you run --popper-add-109 or --retire-from-108)
  1. Verify VPX 10.9 x64 (BGFX) is installed in {root} alongside {source_vpx}
     (if not already installed, install and launch it once so it creates
     %AppData%\\VPinballX\\10.9\\VPinballX.ini isolated from 10.8). To use a
     custom local settings folder instead, pass -PrefPath "<folder>" (do not
     place an empty VPinballX.ini next to the exe).
  2. Run VPinballX_BGFX64.exe once. Set the Tables folder to {dest} and lay out
     the playfield, backglass, and ScoreView (DMD) once globally via F12 /
     Display Settings (keep ScoreView in Windowed mode). While a B2S table is
     running, set global Renderer priorities in F12 -> Display Settings and save
     globally:
       ScoreView: Nixie = 30, B2S = 20, PUP = 10, Frontend = 0 (self-contained
                  3-screen B2S tables like Taxi/Diner use per-table Priority.B2S = 40)
       Backglass: PUP = 30, B2S = 20, Nixie = 10, Frontend = 0 (prevents static
                  Frontend images from covering live B2S/PUP backglasses)
       Topper:    PUP = 20, Nixie = 10, Frontend = 0
     ScreenRes.txt is not copied.{sr_line}{dmd_line}
  3. Popper 10.9 emulator (point at {root}; do not reuse Scripts\\vpx_launch.bat):
     - Automated (opt-in, with Popper closed): run --popper-add-109 --execute (or
       "Add Migrated to Popper 10.9" in the Web UI) to create "Visual Pinball X 10.9"
       sharing POPMedia, clear KeepDisplays on 10.9 (pass --popper-keep-displays to
       keep 10.8's overlays), clone playlists + GamesExtra, and add a 10.9 SQL playlist.
     - Manual alternative: add a new emulator in Popper launching
       VPinballX_BGFX64.exe -play "[GAMEFULLNAME]" with subfolder scanning enabled.
     - FullDMD backgrounds: leave Popper KeepDisplays cleared on your VPX 10.9
       emulator so VPX 10.9 drives ScoreView directly (Animated Video FullDMD
       PuP-Packs via --fulldmd-mode pup-video, or Static PNG via --fulldmd-mode nix).
  4. Staged transition & retiring 10.8 copies: mark tested 10.9 tables Verified
     across sessions (saved in migration_state.json) and retire verified 10.8 copies
     safely into _retired_to_109/ (with 1-click Restore and stats/HighScores merge)
     via --retire-from-108 --execute or the Web UI -- or widen your 10.8 playlist SQL
     manually to include both the 10.8 and 10.9 emulator IDs while testing.
  5. Update PinUpMenu.exe for 10.9 raw keyboard input, or set RawKeyboard=0 in
     the 10.9 VPinballX.ini under %AppData%\\VPinballX\\10.9.
  6. {dof_block}
     Per-table PinMAME cfg files are copied; the binary VPinMAME cfg\\default.cfg
     is not. ROM nvram is copied, so ROM high scores and adjustments come along.
     Tables that call SaveValue or LoadValue get a per-table split of
     User/VPReg.stg when their registry key can be isolated, or a copy of the
     shared registry otherwise. Pass --empty-vpreg for an empty registry.
  7. Launch each table from 10.9 by itself before adding it to Popper.
  8. Tables named in the Popper emulator IgnoreFileScan list are skipped
     unless you pass --include-ignored. With no database, nothing is skipped.{ini_block}
"""
    )
