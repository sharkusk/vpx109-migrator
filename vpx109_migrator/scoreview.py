"""Shared ScoreView, 3-screen B2S overlay, Real PuP-Pack, and FullDMD transfer planning.

Single source of truth called by BOTH ``planner.py`` (10.8 -> 10.9 Migrate) and
``manage109.py`` (direct Manage 10.9) so display, overlay, PuP-Pack, and FullDMD
rules can never drift between workflows.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Sequence

from .diagnostics import read_ini_values
from .displays import (
    INI_DELETE_KEY,
    ScoreViewMigrationPlan,
    _directb2s_tail_has_overlay,
    render_b2s_dmd_overlay_xml,
    render_b2s_overlay_sidecar_json,
    render_nix_layout,
)
from .models import Transfer, read_text, source_key
from .pup import (
    FULLDMD_PUP_MARKER,
    PupScreensInfo,
    patch_pup_pack_for_scoreview,
    render_fulldmd_pup_files,
    render_pup_displays_json,
)

# Stale windowed ScoreView INI keys stripped when PuP or 3-screen B2S owns ScoreView
_STALE_WINDOWED_SV_KEYS: dict[str, str] = {
    "ScoreViewDisplay": INI_DELETE_KEY,
    "ScoreViewWndX": INI_DELETE_KEY,
    "ScoreViewWndY": INI_DELETE_KEY,
    "ScoreViewWidth": INI_DELETE_KEY,
    "ScoreViewHeight": INI_DELETE_KEY,
    "ScoreViewFullScreen": INI_DELETE_KEY,
    "ScoreViewOutput": INI_DELETE_KEY,
}

PUP_SCOREVIEW_INI_SETTINGS: dict[str, str] = {
    "Priority.PUP": "40",
    "Priority.B2S": INI_DELETE_KEY,
    **_STALE_WINDOWED_SV_KEYS,
}

B2S_SCOREVIEW_INI_SETTINGS: dict[str, str] = {
    "Priority.B2S": "40",
    "Priority.PUP": INI_DELETE_KEY,
    **_STALE_WINDOWED_SV_KEYS,
}

_NATIVE_PUPDMD_RE = re.compile(
    r"(?i)\b(?:LabelNew|LabelSet|LabelShowPage|PuPDMDDriverType|pDMD\s*\.\s*Init|PuPDMD)\b"
)


def is_native_pupdmd_script(script_text: str, uses_vpinmame: bool) -> bool:
    """Return True when a non-VPinMAME original drives its own PuPDMD labels in script."""
    return (not uses_vpinmame) and bool(_NATIVE_PUPDMD_RE.search(script_text))


def is_fullframe_b2s_dmd_image(img_size: tuple[int, int] | None) -> bool:
    """Return True when a ``.directb2s`` ``<DMDImage>`` is a full-frame speaker panel (Type B)."""
    return bool(
        img_size is not None
        and img_size[0] >= 400
        and img_size[1] >= 200
        and (img_size[0] / img_size[1]) <= 3.0
    )


def is_migrator_generated_displays_pup(displays_path: Path) -> bool:
    """Return True if ``displays_path`` matches a single-entry migrator-generated ScoreView ``displays.pup``."""
    if not displays_path.is_file():
        return False
    try:
        existing_disp = json.loads(read_text(displays_path))
        disp_list = existing_disp.get("Displays") if isinstance(existing_disp, dict) else None
        return bool(
            isinstance(disp_list, list)
            and len(disp_list) == 1
            and isinstance(disp_list[0], dict)
            and disp_list[0].get("Target") == "ScoreView"
        )
    except (OSError, ValueError):
        return False


def resolve_cutout_with_override(
    default_cutout: tuple[int, int, int, int, int, int],
    sv_plan: ScoreViewMigrationPlan | None = None,
) -> tuple[int, int, int, int, int, int]:
    """Merge a migrated ``DmdDevice.ini`` ScoreView override onto the cabinet default cutout."""
    cw, ch, cut_x, cut_y, cut_w, cut_h = default_cutout
    if sv_plan is not None and sv_plan.status == "migrated" and sv_plan.settings:
        svs = sv_plan.settings
        if "ScoreViewWndX" in svs and "ScoreViewWndY" in svs and "ScoreViewDisplay" not in svs:
            cut_x = int(svs["ScoreViewWndX"])
            cut_y = int(svs["ScoreViewWndY"])
        if "ScoreViewWidth" in svs:
            cut_w = int(svs["ScoreViewWidth"])
        if "ScoreViewHeight" in svs:
            cut_h = int(svs["ScoreViewHeight"])
    return (cw, ch, cut_x, cut_y, cut_w, cut_h)


def ini_needs_b2s_scoreview_fix(ini_path: Path) -> bool:
    """Return True when an existing ``<TableName>.ini`` lacks ``Priority.B2S=40`` or has stale PuP/windowed keys."""
    if not ini_path.is_file():
        return False
    try:
        cur_sv = read_ini_values(ini_path).get("scoreview", {})
        return (
            cur_sv.get("priority.b2s", "") != "40"
            or bool(cur_sv.get("priority.pup", ""))
            or bool(cur_sv.get("scoreviewwidth", ""))
            or bool(cur_sv.get("scoreviewwndx", ""))
        )
    except OSError:
        return True


def ini_needs_pup_scoreview_fix(ini_path: Path) -> bool:
    """Return True when an existing ``<TableName>.ini`` lacks ``Priority.PUP=40`` or has stale B2S/windowed keys."""
    if not ini_path.is_file():
        return False
    try:
        cur_sv = read_ini_values(ini_path).get("scoreview", {})
        return (
            cur_sv.get("priority.pup", "") != "40"
            or bool(cur_sv.get("priority.b2s", ""))
            or bool(cur_sv.get("scoreviewwidth", ""))
            or bool(cur_sv.get("scoreviewheight", ""))
            or bool(cur_sv.get("scoreviewwndx", ""))
            or bool(cur_sv.get("scoreviewwndy", ""))
        )
    except OSError:
        return True


def _file_needs_media_refresh(src: Path, dest: Path) -> bool:
    if not dest.is_file():
        return True
    try:
        s_st = src.stat()
        d_st = dest.stat()
        return s_st.st_size != d_st.st_size or int(s_st.st_mtime) > int(d_st.st_mtime) + 1
    except OSError:
        return True


def _bytes_equal(path: Path, payload: bytes) -> bool:
    if not path.is_file():
        return False
    try:
        return path.read_bytes() == payload
    except OSError:
        return False


def build_b2s_overlay_transfers(
    dest_b2s: Path,
    sidecar_dest: Path,
    canvas: tuple[int, int],
    cutout: tuple[int, int, int, int],
    img_size: tuple[int, int],
    *,
    force_update: bool = False,
    skip_unchanged: bool = False,
) -> tuple[list[Transfer], tuple[int, int, int, int], str]:
    """Build ``directb2s_overlay`` + ``b2s_overlay_meta`` transfers for a Type B 3-screen B2S table."""
    overlay_xml, scaled_rect, dots = render_b2s_dmd_overlay_xml(canvas, cutout, img_size)
    bx, by, bw, bh = scaled_rect
    sidecar_bytes = render_b2s_overlay_sidecar_json(canvas, cutout, img_size, dots, overlay_xml)
    already_patched = _directb2s_tail_has_overlay(
        dest_b2s, expected_snippet=overlay_xml if force_update else None
    )
    transfers: list[Transfer] = []
    if not (skip_unchanged and already_patched):
        transfers.append(
            Transfer(
                "CREATE" if already_patched else "UPDATE",
                None,
                dest_b2s,
                "directb2s_overlay",
                f"embed ScoreView DMD overlay ({bx},{by} {bw}x{bh} {dots}) in migrated .directb2s",
                payload=overlay_xml,
                already_exists=already_patched,
            )
        )
    if not already_patched or sidecar_dest.is_file():
        sidecar_same = _bytes_equal(sidecar_dest, sidecar_bytes)
        if not (skip_unchanged and sidecar_same):
            transfers.append(
                Transfer(
                    "CREATE" if (sidecar_same or not sidecar_dest.is_file()) else "UPDATE",
                    None,
                    sidecar_dest,
                    "b2s_overlay_meta",
                    "reversible/re-applicable B2S overlay record",
                    payload=sidecar_bytes,
                    already_exists=sidecar_dest.is_file(),
                )
            )
    return transfers, scaled_rect, dots


def build_real_pup_scoreview_transfers(
    source_pup_dir: Path,
    dest_pup_dir: Path,
    pup_screens: PupScreensInfo,
    *,
    is_native_pupdmd: bool,
    cutout: tuple[int, int, int, int],
    topper_custompos: str | None = None,
    bg_video: Path | None = None,
    allow_bg_inject: bool = False,
    dmd_disabled: bool = False,
    force_update: bool = False,
    skip_unchanged: bool = False,
) -> tuple[list[Transfer], str, str, bool]:
    """Build ScoreView ``displays.pup`` / virtual Topper / Screen 5 background transfers for a real PuP-Pack.

    Handles both active-ScoreView PuP-Packs (``pup_screens.has_active_scoreview=True``)
    and backglass-only PuP-Packs (``has_active_scoreview=False``) using the exact same rules.
    Returns ``(transfers, displays_note, patch_note, did_scoreview_patch)``.
    """
    transfers: list[Transfer] = []
    displays_note = ""
    patch_note = ""
    cut_x, cut_y, cut_w, cut_h = cutout

    if pup_screens.has_active_scoreview:
        displays_dest = dest_pup_dir / "displays.pup"
        if is_native_pupdmd:
            if not pup_screens.has_displays_pup and is_migrator_generated_displays_pup(displays_dest):
                transfers.append(
                    Transfer(
                        "REMOVE",
                        None,
                        displays_dest,
                        "pup_displays_cleanup",
                        "remove generated displays.pup (table renders native PuPDMD)",
                        already_exists=True,
                    )
                )
                displays_note = f" and scheduled removal of generated pupvideos/{dest_pup_dir.name}/displays.pup (native PuPDMD)"
            elif not displays_note:
                displays_note = " (skipped displays.pup DMD overlay: table renders native PuPDMD)"
        elif not pup_screens.has_displays_pup and not dmd_disabled:
            displays_payload = render_pup_displays_json(cutout).encode("utf-8")
            same_disp = _bytes_equal(displays_dest, displays_payload)
            if not (skip_unchanged and same_disp):
                act = "UPDATE" if (force_update and displays_dest.is_file() and not same_disp) else "CREATE"
                transfers.append(
                    Transfer(
                        act,
                        None,
                        displays_dest,
                        "pup_displays",
                        f"ScoreView DMD overlay ({cut_x},{cut_y} {cut_w}x{cut_h})",
                        payload=displays_payload,
                        already_exists=displays_dest.is_file(),
                    )
                )
                displays_note = (
                    f" and created pupvideos/{dest_pup_dir.name}/displays.pup "
                    f"(DMD overlay {cut_x},{cut_y} {cut_w}x{cut_h})"
                )

        want_topper_sv = bool(
            pup_screens.has_active_topper
            and pup_screens.scoreview_screen_num != 5
            and topper_custompos
            and not pup_screens.custompos_issue
        )
        sv_bg = (
            bg_video
            if (
                pup_screens.scoreview_is_popup_only
                and not is_native_pupdmd
                and allow_bg_inject
                and not pup_screens.custompos_issue
            )
            else None
        )
        if want_topper_sv or sv_bg is not None:
            vid_name = f"bg{sv_bg.suffix.casefold()}" if sv_bg is not None else None
            patched, bg_sn = patch_pup_pack_for_scoreview(
                source_pup_dir,
                topper_custompos=topper_custompos if want_topper_sv else None,
                bg_video_filename=vid_name,
                cutout=(0, 0, 0, 0),
                include_displays_pup=False,
            )
            did_bg = bg_sn is not None and sv_bg is not None and vid_name is not None
            if did_bg and sv_bg is not None and vid_name is not None:
                vid_dest = dest_pup_dir / "FullDMD_VPX109" / vid_name
                if not (skip_unchanged and vid_dest.is_file() and not _file_needs_media_refresh(sv_bg, vid_dest)):
                    act = "UPDATE" if (force_update and vid_dest.is_file() and _file_needs_media_refresh(sv_bg, vid_dest)) else "COPY"
                    transfers.append(
                        Transfer(act, sv_bg, vid_dest, "pup_fulldmd", "FullDMD video background", already_exists=vid_dest.is_file())
                    )
            for fname, fbytes in patched.items():
                fdest = dest_pup_dir / fname
                already_same = _bytes_equal(fdest, fbytes)
                if skip_unchanged and already_same:
                    continue
                transfers.append(
                    Transfer(
                        "CREATE" if already_same else "UPDATE",
                        None,
                        fdest,
                        "pup_fulldmd_cfg",
                        f"patch {fname} for VPX 10.9 ScoreView",
                        payload=fbytes,
                        already_exists=fdest.is_file(),
                    )
                )
            bits: list[str] = []
            if want_topper_sv and topper_custompos and patched:
                bits.append(f"remapped Screen 0 Topper onto ScoreView ({topper_custompos})")
            if did_bg and sv_bg is not None:
                bits.append(f"added FullDMD video {sv_bg.name} on Screen {bg_sn}")
            if bits:
                patch_note = "; " + " & ".join(bits)
        return transfers, displays_note, patch_note, True

    # Backglass-only PuP-Pack: optional virtual Topper remap and/or FullDMD background injection
    if not pup_screens.has_screens_pup or pup_screens.custompos_issue or dmd_disabled:
        return transfers, "", "", False

    want_topper = bool(pup_screens.has_active_topper and topper_custompos)
    patch_bg = bg_video if allow_bg_inject else None
    if not want_topper and patch_bg is None:
        return transfers, "", "", False

    vid_name_p = f"bg{patch_bg.suffix.casefold()}" if patch_bg is not None else None
    patched_files, bg_sn = patch_pup_pack_for_scoreview(
        source_pup_dir,
        topper_custompos=topper_custompos if want_topper else None,
        bg_video_filename=vid_name_p,
        cutout=cutout,
        include_displays_pup=(not pup_screens.has_displays_pup) and (not is_native_pupdmd),
    )
    did_bg_inject = bg_sn is not None and patch_bg is not None and vid_name_p is not None
    if not (patched_files and (want_topper or did_bg_inject)):
        return transfers, "", "", False

    if did_bg_inject and patch_bg is not None and vid_name_p is not None:
        vid_dest = dest_pup_dir / "FullDMD_VPX109" / vid_name_p
        if not (skip_unchanged and vid_dest.is_file() and not _file_needs_media_refresh(patch_bg, vid_dest)):
            act = "UPDATE" if (force_update and vid_dest.is_file() and _file_needs_media_refresh(patch_bg, vid_dest)) else "COPY"
            transfers.append(
                Transfer(act, patch_bg, vid_dest, "pup_fulldmd", "FullDMD video background", already_exists=vid_dest.is_file())
            )
    for fname, fbytes in patched_files.items():
        fdest = dest_pup_dir / fname
        already_same = _bytes_equal(fdest, fbytes)
        if skip_unchanged and already_same:
            continue
        if fname == "displays.pup":
            act = "UPDATE" if (force_update and fdest.is_file() and not already_same) else "CREATE"
            transfers.append(
                Transfer(
                    act,
                    None,
                    fdest,
                    "pup_displays",
                    f"ScoreView DMD overlay ({cut_x},{cut_y} {cut_w}x{cut_h})",
                    payload=fbytes,
                    already_exists=fdest.is_file(),
                )
            )
        else:
            transfers.append(
                Transfer(
                    "CREATE" if already_same else "UPDATE",
                    None,
                    fdest,
                    "pup_fulldmd_cfg",
                    f"patch {fname} for VPX 10.9 ScoreView",
                    payload=fbytes,
                    already_exists=fdest.is_file(),
                )
            )
    bits_bg: list[str] = []
    if want_topper and topper_custompos:
        bits_bg.append(f"remapped Screen 0 Topper onto ScoreView ({topper_custompos})")
    if did_bg_inject and patch_bg is not None:
        bits_bg.append(f"added FullDMD video {patch_bg.name} on Screen {bg_sn}")
    patch_note = " & ".join(bits_bg)
    return transfers, "", patch_note, True


def build_fulldmd_pup_transfers(
    pup_gen_dir: Path,
    video_bg: Path,
    cutout: tuple[int, int, int, int],
    *,
    force_update: bool = False,
    skip_unchanged: bool = False,
) -> list[Transfer]:
    """Build transfers for a minimal Screen 5 animated FullDMD PuP-Pack."""
    transfers: list[Transfer] = []
    vid_name = f"bg{video_bg.suffix.casefold()}"
    vid_dest = pup_gen_dir / "FullDMD" / vid_name
    same_path = False
    try:
        same_path = vid_dest.is_file() and vid_dest.resolve() == video_bg.resolve()
    except OSError:
        same_path = False
    if not same_path:
        if not (skip_unchanged and vid_dest.is_file() and not _file_needs_media_refresh(video_bg, vid_dest)):
            act = "UPDATE" if (force_update and vid_dest.is_file() and _file_needs_media_refresh(video_bg, vid_dest)) else "COPY"
            transfers.append(
                Transfer(act, video_bg, vid_dest, "pup_fulldmd", "FullDMD video background", already_exists=vid_dest.is_file())
            )
    for fname, fbytes in render_fulldmd_pup_files(vid_name, cutout).items():
        fdest = pup_gen_dir / fname
        same_bytes = _bytes_equal(fdest, fbytes)
        if skip_unchanged and same_bytes:
            continue
        if force_update and fdest.is_file() and not same_bytes:
            transfers.append(
                Transfer("UPDATE", None, fdest, "pup_fulldmd_cfg", "update FullDMD video PuP-Pack config", payload=fbytes, already_exists=True)
            )
        else:
            transfers.append(
                Transfer("CREATE", None, fdest, "pup_fulldmd_cfg", "FullDMD video PuP-Pack", payload=fbytes, already_exists=fdest.is_file())
            )
    return transfers


def build_fulldmd_cleanup_transfers(
    dest_dir: Path,
    stem: str,
    *,
    remove_pup: bool = True,
    remove_nix: bool = False,
    preserve_video_src: Path | None = None,
    reason_suffix: str = "",
) -> list[Transfer]:
    """Build marker-safe cleanup transfers for generated FullDMD PuP-Packs and/or ``.nix`` files."""
    transfers: list[Transfer] = []
    if preserve_video_src is not None and preserve_video_src.is_file():
        sv_keep = dest_dir / "medias" / f"(ScoreView) {stem}{preserve_video_src.suffix.casefold()}"
        if not sv_keep.is_file():
            transfers.append(
                Transfer("COPY", preserve_video_src, sv_keep, "media", "preserve FullDMD video in medias/ so you can switch back later")
            )
    if remove_pup:
        dest_pup_root = dest_dir / "pupvideos"
        if dest_pup_root.is_dir():
            try:
                with os.scandir(dest_pup_root) as entries:
                    pup_children = sorted(
                        (Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)),
                        key=lambda p: p.name.casefold(),
                    )
            except OSError:
                pup_children = []
            for child in pup_children:
                if (child / FULLDMD_PUP_MARKER).is_file():
                    transfers.append(
                        Transfer(
                            "REMOVE",
                            None,
                            child,
                            "pup_fulldmd_cleanup",
                            f"remove generated FullDMD video PuP-Pack{reason_suffix}",
                            already_exists=True,
                        )
                    )
    if remove_nix:
        nix_path = dest_dir / f"{stem}.nix"
        if nix_path.is_file():
            transfers.append(
                Transfer("REMOVE", None, nix_path, "nix_cleanup", f"remove .nix layout{reason_suffix}", already_exists=True)
            )
        popper_ini = dest_dir / f"{stem}_Popper.ini"
        if popper_ini.is_file():
            transfers.append(
                Transfer("REMOVE", None, popper_ini, "nix_cleanup", f"remove legacy _Popper.ini{reason_suffix}", already_exists=True)
            )
    return transfers


def build_nix_layout_transfers(
    dest_dir: Path,
    stem: str,
    canvas: tuple[int, int],
    cutout: tuple[int, int, int, int],
    *,
    static_img: Path | None = None,
    video_bg: Path | None = None,
    existing_bg_rel: str | None = None,
    planned_transfers: Sequence[Transfer] = (),
    ffmpeg_path: str | None = None,
    force_update: bool = False,
    skip_unchanged: bool = False,
) -> tuple[list[Transfer], list[str], bool]:
    """Build static PNG background + ``<TableName>.nix`` transfers.

    Returns ``(transfers, warnings, nix_planned)``.
    """
    transfers: list[Transfer] = []
    warnings: list[str] = []
    nix_bg_rel = existing_bg_rel

    if static_img is not None:
        existing_media_tr = next(
            (tr for tr in planned_transfers if tr.source is not None and source_key(tr.source) == source_key(static_img)),
            None,
        )
        if existing_media_tr is not None:
            nix_bg_rel = f"./medias/{existing_media_tr.dest.name}"
        else:
            img_dest_name = f"(Nixie) {stem}{static_img.suffix}"
            img_dest = dest_dir / "medias" / img_dest_name
            same_file = False
            try:
                same_file = img_dest.is_file() and img_dest.resolve() == static_img.resolve()
            except OSError:
                same_file = False
            if not same_file and not (skip_unchanged and img_dest.is_file()):
                transfers.append(
                    Transfer("COPY", static_img, img_dest, "nix_bg", "static FullDMD background for .nix", already_exists=img_dest.is_file())
                )
            nix_bg_rel = f"./medias/{img_dest_name}"
    elif nix_bg_rel is None and video_bg is not None:
        png_dest = dest_dir / "medias" / f"(Nixie) {stem}.png"
        if png_dest.is_file():
            nix_bg_rel = f"./medias/{png_dest.name}"
        elif ffmpeg_path:
            transfers.append(
                Transfer(
                    "EXTRACT",
                    video_bg,
                    png_dest,
                    "nix_bg",
                    f"extract PNG frame from {video_bg.name} via ffmpeg",
                    payload=ffmpeg_path.encode("utf-8"),
                )
            )
            nix_bg_rel = f"./medias/{png_dest.name}"
        else:
            warnings.append(
                f"Popper DMD media {video_bg.name} is a video; install ffmpeg (or PinUPSystem\\Recordings\\ffmpeg.exe) to extract a static PNG for {stem}.nix"
            )

    if nix_bg_rel is None:
        return transfers, warnings, False

    cut_x, cut_y, cut_w, cut_h = cutout
    nix_text = render_nix_layout(canvas[0], canvas[1], nix_bg_rel, cutout, table_stem=stem)
    nix_dest = dest_dir / f"{stem}.nix"
    nix_payload = nix_text.encode("utf-8")
    same_nix = False
    if nix_dest.is_file():
        try:
            same_nix = read_text(nix_dest) == nix_text
        except OSError:
            same_nix = False
    if not (skip_unchanged and same_nix):
        if force_update and nix_dest.is_file() and not same_nix:
            transfers.append(
                Transfer("UPDATE", None, nix_dest, "nix", f"update FullDMD layout ({cut_x},{cut_y} {cut_w}x{cut_h})", payload=nix_payload, already_exists=True)
            )
        else:
            transfers.append(
                Transfer("CREATE", None, nix_dest, "nix", f"FullDMD layout ({cut_x},{cut_y} {cut_w}x{cut_h})", payload=nix_payload, already_exists=nix_dest.is_file())
            )
    return transfers, warnings, True
