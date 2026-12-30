"""Shared ScoreView, 3-screen B2S overlay, Real PuP-Pack, and FullDMD transfer planning.

Single source of truth called by BOTH ``planner.py`` (10.8 -> 10.9 Migrate) and
``manage109.py`` (direct Manage 10.9) so display, overlay, PuP-Pack, and FullDMD
rules can never drift between workflows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import re
from pathlib import Path
from typing import Sequence

from .diagnostics import read_ini_values
from .displays import (
    B2S_OVERLAY_SIDECAR_SUFFIX,
    INI_DELETE_KEY,
    ScoreViewMigrationPlan,
    _directb2s_tail_has_overlay,
    b2spro_displays_xml_path,
    is_b2spro_path,
    nix_relative_image_path,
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
    unpatch_pup_pack_fulldmd,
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
    "Priority.Nixie": INI_DELETE_KEY,
    **_STALE_WINDOWED_SV_KEYS,
}

PUP_WITH_B2S_FALLBACK_INI_SETTINGS: dict[str, str] = {
    "Priority.PUP": "40",
    "Priority.B2S": "35",
    "Priority.Nixie": INI_DELETE_KEY,
    **_STALE_WINDOWED_SV_KEYS,
}

PUP_WITH_NIXIE_FALLBACK_INI_SETTINGS: dict[str, str] = {
    "Priority.PUP": "40",
    "Priority.Nixie": "35",
    "Priority.B2S": INI_DELETE_KEY,
    **_STALE_WINDOWED_SV_KEYS,
}

B2S_SCOREVIEW_INI_SETTINGS: dict[str, str] = {
    "Priority.B2S": "40",
    "Priority.PUP": INI_DELETE_KEY,
    "Priority.Nixie": INI_DELETE_KEY,
    **_STALE_WINDOWED_SV_KEYS,
}

B2S_BACKGLASS_INI_SETTINGS: dict[str, str] = {
    "Priority.B2S": "40",
    "Priority.PUP": INI_DELETE_KEY,
}

PUP_BACKGLASS_INI_CLEANUP: dict[str, str] = {
    "Priority.B2S": INI_DELETE_KEY,
}

NIXIE_SCOREVIEW_INI_SETTINGS: dict[str, str] = {
    "Priority.Nixie": "40",
    "Priority.PUP": INI_DELETE_KEY,
    "Priority.B2S": INI_DELETE_KEY,
    **_STALE_WINDOWED_SV_KEYS,
}

PLAIN_SCOREVIEW_INI_CLEANUP: dict[str, str] = {
    "Priority.PUP": INI_DELETE_KEY,
    "Priority.Nixie": INI_DELETE_KEY,
}

GLOBAL_DEFAULT_SCOREVIEW_INI_CLEANUP: dict[str, str] = {
    "Priority.PUP": INI_DELETE_KEY,
    "Priority.B2S": INI_DELETE_KEY,
    "Priority.Nixie": INI_DELETE_KEY,
    **_STALE_WINDOWED_SV_KEYS,
}

BLANK_NODMD_SCOREVIEW_INI_SETTINGS: dict[str, str] = {
    "ScoreViewOutput": "0",
    "Priority.PUP": INI_DELETE_KEY,
    "Priority.B2S": INI_DELETE_KEY,
    "Priority.Nixie": INI_DELETE_KEY,
}


def pup_scoreview_ini_settings(pup_off_mode: str = "none") -> dict[str, str]:
    """Return the ``[ScoreView]`` INI priority map for PuP primary + optional PuP-Off fallback."""
    if pup_off_mode == "b2s":
        return dict(PUP_WITH_B2S_FALLBACK_INI_SETTINGS)
    if pup_off_mode == "nix":
        return dict(PUP_WITH_NIXIE_FALLBACK_INI_SETTINGS)
    return dict(PUP_SCOREVIEW_INI_SETTINGS)

_NATIVE_PUPDMD_RE = re.compile(
    r"(?i)\b(?:LabelNew|LabelSet|LabelShowPage|PuPDMDDriverType|pDMD\s*\.\s*Init|PuPDMD)\b"
)
_PUPDMD_DISABLE_RE = re.compile(
    r"(?im)(?:^|:|\b(?:Then|Else)\b)\s*(?:Const\s+|Dim\s+[^:\r\n]*:\s*)?(?:EnablePuPDMD|UsePuPDMD|bUsePuPDMD)\s*=\s*(?:False|0)\b"
)
_PUPDMD_ENABLE_RE = re.compile(
    r"(?im)(?:^|:|\b(?:Then|Else)\b)\s*(?:Const\s+|Dim\s+[^:\r\n]*:\s*)?(?:EnablePuPDMD|UsePuPDMD|bUsePuPDMD)\s*=\s*(?:True|1)\b"
)
_ULTRADMD_ON_RE = re.compile(
    r"(?im)(?:^|:|\b(?:Then|Else)\b)\s*(?:Const\s+|Dim\s+[^:\r\n]*:\s*)?(?:turnonultradmd|UseUltraDMD|EnableUltraDMD)\s*=\s*(?:1|True)\b"
)
_ULTRADMD_OFF_RE = re.compile(
    r"(?im)(?:^|:|\b(?:Then|Else)\b)\s*(?:Const\s+|Dim\s+[^:\r\n]*:\s*)?(?:turnonultradmd|UseUltraDMD|EnableUltraDMD)\s*=\s*(?:0|False)\b"
)
_LABELNEW_TARGET_RE = re.compile(r"(?i)\bLabelNew\s+([A-Za-z0-9_]+)")
_DMD_LABEL_TARGET_RE = re.compile(r"(?i)^(?:p?dmd|p?largedmd|p?dmdfull|p?dmdtext|1|5)$")


def _strip_vbscript_comments(script_text: str) -> str:
    """Strip VBScript single-quote comments outside double-quoted string literals."""
    out_lines: list[str] = []
    for line in script_text.splitlines():
        if "'" not in line:
            out_lines.append(line)
            continue
        in_str = False
        cut = len(line)
        for idx, ch in enumerate(line):
            if ch == '"':
                in_str = not in_str
            elif ch == "'" and not in_str:
                cut = idx
                break
        out_lines.append(line[:cut])
    return "\n".join(out_lines)


def is_native_pupdmd_script(script_text: str, uses_vpinmame: bool) -> bool:
    """Return True when a non-VPinMAME original actively drives its own PuPDMD labels in script."""
    if uses_vpinmame or not script_text:
        return False
    code = _strip_vbscript_comments(script_text)
    if not _NATIVE_PUPDMD_RE.search(code):
        return False
    # Tables with disabled PuPDMD boilerplate (e.g. Thundercats / Goonies: Const EnablePuPDMD = False)
    if _PUPDMD_DISABLE_RE.search(code) and not _PUPDMD_ENABLE_RE.search(code):
        return False
    # OrbitalPin-style tables using UltraDMD on ScoreView + PuP labels only on Backglass (e.g. Stranger Things / Voodoos)
    if _ULTRADMD_ON_RE.search(code) and not _ULTRADMD_OFF_RE.search(code):
        targets = _LABELNEW_TARGET_RE.findall(code)
        if not any(_DMD_LABEL_TARGET_RE.match(t) for t in targets):
            return False
    return True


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


def is_migrator_generated_nix(nix_path: Path) -> bool:
    """Return True if ``nix_path`` carries the vpx109-migrator generated header comment."""
    if not nix_path.is_file():
        return False
    try:
        with nix_path.open("rb") as fh:
            head = fh.read(512).decode("utf-8", errors="ignore").casefold()
        return "generated by vpx109-migrator" in head
    except OSError:
        return False


_CUSTOM_NIX_SV_RE = re.compile(r"(?im)^\s*(?:-\s*ScoreView\b|ScoreView\s*:)")
_CUSTOM_NIX_VISUAL_RE = re.compile(r"(?im)^\s*(?:-\s*(?:Screen|DMD|Picture)\s*:|Src\s*:)")


def is_custom_scoreview_nix(nix_path: Path) -> tuple[bool, str]:
    """Return ``(is_custom_scoreview, kind)`` for a user/plugin-authored or VPMU ``.nix`` layout.

    Detects VPMU full-ScoreView LCD layouts (``Src: ctrl://VPMU/display?id=0``)
    including migrator-generated universal VPMU ``.nix`` files, as well as custom
    non-migrator Nixie layouts, so 3-screen ``.directb2s`` backglasses do not
    falsely override them with ``Priority.B2S = 40``.
    """
    if not nix_path.is_file():
        return False, ""
    try:
        text = read_text(nix_path)
    except OSError:
        return False, ""
    if not _CUSTOM_NIX_SV_RE.search(text):
        return False, ""
    if "ctrl://vpmu" in text.casefold():
        return True, "VPMU"
    if (not is_migrator_generated_nix(nix_path)) and _CUSTOM_NIX_VISUAL_RE.search(text):
        return True, "Custom Nixie"
    return False, ""


def ini_needs_b2s_scoreview_fix(ini_path: Path) -> bool:
    """Return True when ``<TableName>.ini`` is missing or lacks ``Priority.B2S=40`` / has stale PuP/Nixie/windowed keys."""
    if not ini_path.is_file():
        return True
    try:
        cur_sv = read_ini_values(ini_path).get("scoreview", {})
        return (
            cur_sv.get("priority.b2s", "") != "40"
            or bool(cur_sv.get("priority.pup", ""))
            or bool(cur_sv.get("priority.nixie", ""))
            or bool(cur_sv.get("scoreviewdisplay", ""))
            or bool(cur_sv.get("scoreviewwidth", ""))
            or bool(cur_sv.get("scoreviewheight", ""))
            or bool(cur_sv.get("scoreviewwndx", ""))
            or bool(cur_sv.get("scoreviewwndy", ""))
        )
    except OSError:
        return True


def ini_needs_pup_scoreview_fix(ini_path: Path, *, expected_fallback: str = "none") -> bool:
    """Return True when ``<TableName>.ini`` lacks ``Priority.PUP=40``, expected fallback ``35``, or has stale keys."""
    if not ini_path.is_file():
        return True
    try:
        cur_sv = read_ini_values(ini_path).get("scoreview", {})
        if cur_sv.get("priority.pup", "") != "40":
            return True
        if expected_fallback == "b2s":
            if cur_sv.get("priority.b2s", "") != "35" or bool(cur_sv.get("priority.nixie", "")):
                return True
        elif expected_fallback == "nix":
            if cur_sv.get("priority.nixie", "") != "35" or bool(cur_sv.get("priority.b2s", "")):
                return True
        else:
            if bool(cur_sv.get("priority.b2s", "")) or bool(cur_sv.get("priority.nixie", "")):
                return True
        return (
            bool(cur_sv.get("scoreviewdisplay", ""))
            or bool(cur_sv.get("scoreviewwidth", ""))
            or bool(cur_sv.get("scoreviewheight", ""))
            or bool(cur_sv.get("scoreviewwndx", ""))
            or bool(cur_sv.get("scoreviewwndy", ""))
        )
    except OSError:
        return True


def ini_needs_nixie_scoreview_fix(ini_path: Path) -> bool:
    """Return True when ``<TableName>.ini`` is missing or lacks ``Priority.Nixie=40`` / has stale PuP/B2S/windowed keys."""
    if not ini_path.is_file():
        return True
    try:
        cur_sv = read_ini_values(ini_path).get("scoreview", {})
        return (
            cur_sv.get("priority.nixie", "") != "40"
            or bool(cur_sv.get("priority.pup", ""))
            or bool(cur_sv.get("priority.b2s", ""))
            or bool(cur_sv.get("scoreviewdisplay", ""))
            or bool(cur_sv.get("scoreviewwidth", ""))
            or bool(cur_sv.get("scoreviewheight", ""))
            or bool(cur_sv.get("scoreviewwndx", ""))
            or bool(cur_sv.get("scoreviewwndy", ""))
        )
    except OSError:
        return True


def ini_needs_b2s_backglass_fix(ini_path: Path) -> bool:
    """Return True when ``<TableName>.ini`` does not set ``[Backglass] Priority.B2S = 40``."""
    if not ini_path.is_file():
        return True
    try:
        cur_bg = read_ini_values(ini_path).get("backglass", {})
        return cur_bg.get("priority.b2s", "") != "40" or bool(cur_bg.get("priority.pup", ""))
    except OSError:
        return True


def ini_has_stale_b2s_backglass(ini_path: Path | None) -> bool:
    """Return True when an existing ``<TableName>.ini`` sets ``[Backglass] Priority.B2S = 40``."""
    if ini_path is None or not ini_path.is_file():
        return False
    try:
        return read_ini_values(ini_path).get("backglass", {}).get("priority.b2s", "") == "40"
    except OSError:
        return False


@dataclass(frozen=True)
class DisplayPolicy:
    """Single-source-of-truth Backglass & ScoreView ownership policy for Migrate and Manage 10.9."""

    backglass_needs_b2s_priority: bool
    backglass_clear_stale_b2s: bool
    use_pup_scoreview: bool
    use_b2s_scoreview: bool
    b2s_type_b_fullframe: bool
    want_pup_topper: bool
    is_pure_bg_only_pup: bool
    b2s_fallback_capable: bool = False
    b2s_fallback_needs_overlay: bool = False
    pup_off_mode: str = "none"  # "b2s" | "nix" | "global-default" | "none"

    @property
    def scoreview_owner(self) -> str:
        """One of ``'pup'``, ``'b2s'``, or ``'fulldmd'``."""
        if self.use_pup_scoreview:
            return "pup"
        if self.use_b2s_scoreview:
            return "b2s"
        return "fulldmd"


def resolve_display_policy(
    *,
    pup_screens: PupScreensInfo | None,
    is_native_pupdmd: bool,
    has_b2s: bool,
    b2s_has_3rd_dmd: bool = False,
    b2s_self_contained_dmd: bool = False,
    b2s_dmd_img_size: tuple[int, int] | None = None,
    b2s_is_parked: bool = False,
    b2s_scoreview_claimed: bool = False,
    dmd_disabled: bool = False,
    scoreview_disabled: bool = False,
    topper_on_scoreview: bool = False,
    ini_path: Path | None = None,
    pup_off_fallback: bool = False,
    has_dmd: bool = True,
    has_table_media: bool = False,
    has_global_dmd_default: bool = False,
    custom_nix_scoreview: bool = False,
    is_vpmu: bool = False,
) -> DisplayPolicy:
    """Compute Backglass and ScoreView ownership using one shared rule set.

    Called by ``planner.py`` (Migrate), ``manage109.scan_109_tables``, and
    ``manage109.plan_109_display_actions`` so display priority decisions stay
    identical across both workflows.
    """

    backglass_needs_b2s_priority = bool(
        pup_screens is not None and has_b2s and pup_screens.backglass_claims_empty
    )
    backglass_clear_stale_b2s = bool(
        pup_screens is not None
        and not backglass_needs_b2s_priority
        and pup_screens.has_active_backglass
        and ini_has_stale_b2s_backglass(ini_path)
    )
    use_pup_scoreview = bool(
        pup_screens is not None
        and pup_screens.has_active_scoreview
        and not (pup_screens.scoreview_claims_empty and not is_native_pupdmd)
    )
    vpmu_or_custom = bool(custom_nix_scoreview or is_vpmu)
    is_fullframe = is_fullframe_b2s_dmd_image(b2s_dmd_img_size)
    b2s_type_b_fullframe = bool(
        (not use_pup_scoreview)
        and (not vpmu_or_custom)
        and has_b2s
        and b2s_has_3rd_dmd
        and not b2s_self_contained_dmd
        and not (b2s_is_parked and pup_screens is not None)
        and not dmd_disabled
        and not scoreview_disabled
        and is_fullframe
    )
    use_b2s_scoreview = bool(
        (not use_pup_scoreview)
        and has_b2s
        and (
            b2s_scoreview_claimed
            or (
                (not vpmu_or_custom)
                and b2s_has_3rd_dmd
                and not scoreview_disabled
                and (b2s_self_contained_dmd or b2s_type_b_fullframe or dmd_disabled)
            )
        )
    )
    want_pup_topper = bool(
        pup_screens is not None
        and not use_pup_scoreview
        and not use_b2s_scoreview
        and pup_screens.has_active_topper
        and topper_on_scoreview
    )
    is_pure_bg_only_pup = bool(
        pup_screens is not None
        and not use_pup_scoreview
        and not use_b2s_scoreview
        and not want_pup_topper
    )
    b2s_fallback_capable = bool(
        has_b2s
        and b2s_has_3rd_dmd
        and not scoreview_disabled
        and (b2s_self_contained_dmd or is_fullframe or dmd_disabled)
    )
    b2s_fallback_needs_overlay = bool(
        b2s_fallback_capable
        and not b2s_self_contained_dmd
        and not dmd_disabled
        and is_fullframe
    )
    pup_off_mode = "none"
    if pup_off_fallback and (use_pup_scoreview or want_pup_topper):
        if b2s_fallback_capable:
            pup_off_mode = "b2s"
        elif has_table_media:
            pup_off_mode = "nix"
        elif has_global_dmd_default and has_dmd:
            pup_off_mode = "global-default"
    return DisplayPolicy(
        backglass_needs_b2s_priority=backglass_needs_b2s_priority,
        backglass_clear_stale_b2s=backglass_clear_stale_b2s,
        use_pup_scoreview=use_pup_scoreview,
        use_b2s_scoreview=use_b2s_scoreview,
        b2s_type_b_fullframe=b2s_type_b_fullframe,
        want_pup_topper=want_pup_topper,
        is_pure_bg_only_pup=is_pure_bg_only_pup,
        b2s_fallback_capable=b2s_fallback_capable,
        b2s_fallback_needs_overlay=b2s_fallback_needs_overlay,
        pup_off_mode=pup_off_mode,
    )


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
    is_pro = is_b2spro_path(dest_b2s)
    ov_note = (
        f"write ScoreView DMD overlay ({bx},{by} {bw}x{bh} {dots}) to {b2spro_displays_xml_path(dest_b2s).name}"
        if is_pro
        else f"embed ScoreView DMD overlay ({bx},{by} {bw}x{bh} {dots}) in migrated .directb2s"
    )
    transfers: list[Transfer] = []
    if not (skip_unchanged and already_patched):
        transfers.append(
            Transfer(
                "CREATE" if already_patched else "UPDATE",
                None,
                dest_b2s,
                "directb2s_overlay",
                ov_note,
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


def _resolve_pup_bg_media(
    bg_mode: str,
    bg_video: Path | None,
    bg_static_img: Path | None,
    existing_nix_png: Path | None,
    ffmpeg_path: str | None,
) -> tuple[str, Path, str, bytes | None] | None:
    """Choose the media file to inject into ``FullDMD_VPX109/`` for a PuP-Pack.

    Returns ``(op ['COPY'|'EXTRACT'], src_path, dest_filename, extract_payload_or_None)`` or ``None``.
    """
    if bg_mode == "pup-video" and bg_video is not None:
        return ("COPY", bg_video, f"bg{bg_video.suffix.casefold()}", None)
    if bg_mode in {"nix", "pup-video"}:
        if bg_static_img is not None:
            return ("COPY", bg_static_img, f"bg{bg_static_img.suffix.casefold()}", None)
        if existing_nix_png is not None and existing_nix_png.is_file():
            return ("COPY", existing_nix_png, "bg.png", None)
        if bg_video is not None and ffmpeg_path:
            return ("EXTRACT", bg_video, "bg.png", ffmpeg_path.encode("utf-8"))
    return None


def _emit_injected_bg_media_transfers(
    dest_pup_dir: Path,
    media_spec: tuple[str, Path, str, bytes | None],
    *,
    force_update: bool,
    skip_unchanged: bool,
) -> list[Transfer]:
    """Emit COPY/UPDATE/EXTRACT for ``FullDMD_VPX109/<dest_name>`` and clean up opposite stale ``bg.*`` files."""
    op, src_path, dest_name, payload = media_spec
    bg_dir = dest_pup_dir / "FullDMD_VPX109"
    dest_file = bg_dir / dest_name
    out: list[Transfer] = []
    if op == "EXTRACT":
        if not dest_file.is_file():
            out.append(
                Transfer(
                    "EXTRACT",
                    src_path,
                    dest_file,
                    "pup_fulldmd",
                    f"extract static PNG background from {src_path.name} for PuP-Pack ScoreView",
                    payload=payload,
                )
            )
    else:
        same_path = False
        try:
            same_path = dest_file.is_file() and dest_file.resolve() == src_path.resolve()
        except OSError:
            same_path = False
        if not same_path:
            needs_ref = _file_needs_media_refresh(src_path, dest_file)
            if not (skip_unchanged and dest_file.is_file() and not needs_ref):
                act = "UPDATE" if (force_update and dest_file.is_file() and needs_ref) else "COPY"
                kind_lbl = "static PNG" if dest_name.endswith((".png", ".jpg", ".jpeg", ".bmp", ".webp")) else "video"
                out.append(
                    Transfer(
                        act,
                        src_path,
                        dest_file,
                        "pup_fulldmd",
                        f"FullDMD {kind_lbl} background",
                        already_exists=dest_file.is_file(),
                    )
                )
    if bg_dir.is_dir():
        try:
            for child in sorted(bg_dir.iterdir(), key=lambda p: p.name.casefold()):
                if child.is_file() and child.name.casefold() != dest_name.casefold():
                    out.append(
                        Transfer(
                            "REMOVE",
                            None,
                            child,
                            "pup_fulldmd_bg_cleanup",
                            f"remove superseded FullDMD_VPX109/{child.name}",
                            already_exists=True,
                        )
                    )
        except OSError:
            pass
    return out


def _emit_unpatch_bg_transfers(
    source_pup_dir: Path,
    dest_pup_dir: Path,
    *,
    remove_displays_pup: bool,
    skip_unchanged: bool,
) -> list[Transfer]:
    """Emit transfers to remove migrator-injected ``FullDMD_VPX109`` from a real PuP-Pack."""
    out: list[Transfer] = []
    for fname, fbytes in unpatch_pup_pack_fulldmd(source_pup_dir).items():
        fdest = dest_pup_dir / fname
        already_same = _bytes_equal(fdest, fbytes)
        if skip_unchanged and already_same:
            continue
        out.append(
            Transfer(
                "CREATE" if already_same else "UPDATE",
                None,
                fdest,
                "pup_fulldmd_cfg",
                f"remove injected FullDMD_VPX109 from {fname}",
                payload=fbytes,
                already_exists=fdest.is_file(),
            )
        )
    bg_dir = dest_pup_dir / "FullDMD_VPX109"
    if bg_dir.is_dir():
        out.append(
            Transfer(
                "REMOVE",
                None,
                bg_dir,
                "pup_fulldmd_bg_cleanup",
                "remove injected FullDMD_VPX109 background folder",
                already_exists=True,
            )
        )
    if remove_displays_pup:
        disp = dest_pup_dir / "displays.pup"
        if is_migrator_generated_displays_pup(disp):
            out.append(
                Transfer(
                    "REMOVE",
                    None,
                    disp,
                    "pup_displays_cleanup",
                    "remove migrator displays.pup (ScoreView no longer owned by PuP)",
                    already_exists=True,
                )
            )
    return out


def build_real_pup_scoreview_transfers(
    source_pup_dir: Path,
    dest_pup_dir: Path,
    pup_screens: PupScreensInfo,
    *,
    is_native_pupdmd: bool,
    cutout: tuple[int, int, int, int],
    topper_custompos: str | None = None,
    bg_video: Path | None = None,
    bg_static_img: Path | None = None,
    existing_nix_png: Path | None = None,
    ffmpeg_path: str | None = None,
    bg_mode: str | None = None,
    allow_bg_inject: bool = False,
    dmd_disabled: bool = False,
    remove_displays_on_disable: bool = False,
    force_update: bool = False,
    skip_unchanged: bool = False,
) -> tuple[list[Transfer], str, str, bool]:
    """Build ScoreView ``displays.pup`` / virtual Topper / Screen 5 background transfers for a real PuP-Pack.

    Handles active-ScoreView PuP-Packs (including popup-only packs like ``lwar_a83``),
    backglass+virtual-Topper packs, and pure backglass-only packs using one shared policy:
      - Pure backglass-only packs (no ScoreView, no virtual Topper) only inject into PuP in
        ``pup-video`` mode; in ``nix`` or ``none`` mode they unpatch any old ``FullDMD_VPX109``
        and return ``did_scoreview_patch=False`` so Nixie (``.nix``) or plain DMD owns ScoreView.
      - Packs where PUP must own ScoreView (virtual Topper or popup-only ScoreView) inject
        ``bg.mp4`` in ``pup-video`` mode or static ``bg.png`` in ``nix`` mode (or when only a
        static image exists), preserving Topper/popup videos under VPX 10.9's single-renderer rule.
    Returns ``(transfers, displays_note, patch_note, did_scoreview_patch)``.
    """
    transfers: list[Transfer] = []
    displays_note = ""
    patch_note = ""
    cut_x, cut_y, cut_w, cut_h = cutout
    eff_mode = bg_mode if bg_mode is not None else ("pup-video" if allow_bg_inject else "none")

    displays_dest = dest_pup_dir / "displays.pup"
    source_had_own_displays = (source_pup_dir != dest_pup_dir) and pup_screens.has_displays_pup
    eff_active_sv = bool(
        pup_screens.has_active_scoreview
        and not (pup_screens.scoreview_claims_empty and not is_native_pupdmd)
    )
    if eff_active_sv:
        if is_native_pupdmd:
            if not source_had_own_displays and is_migrator_generated_displays_pup(displays_dest):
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
        elif dmd_disabled:
            if displays_dest.is_file() and (remove_displays_on_disable or is_migrator_generated_displays_pup(displays_dest)):
                transfers.append(
                    Transfer(
                        "REMOVE",
                        None,
                        displays_dest,
                        "pup_displays_cleanup",
                        "remove displays.pup (DMD hidden on ScoreView)",
                        already_exists=True,
                    )
                )
                displays_note = f" and removed pupvideos/{dest_pup_dir.name}/displays.pup (DMD hidden)"
        elif (not pup_screens.has_displays_pup) or (not displays_dest.is_file()):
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
        sv_media_spec = (
            _resolve_pup_bg_media(eff_mode, bg_video, bg_static_img, existing_nix_png, ffmpeg_path)
            if (pup_screens.scoreview_is_popup_only and not is_native_pupdmd and not pup_screens.custompos_issue)
            else None
        )
        dest_has_injected = pup_screens.has_injected_bg or (dest_pup_dir / "FullDMD_VPX109").is_dir()
        if sv_media_spec is None and eff_mode == "none" and dest_has_injected and not pup_screens.custompos_issue:
            unpatch_src = dest_pup_dir if (dest_pup_dir / "screens.pup").is_file() else source_pup_dir
            transfers.extend(
                _emit_unpatch_bg_transfers(
                    unpatch_src, dest_pup_dir, remove_displays_pup=False, skip_unchanged=skip_unchanged
                )
            )
            patch_note = "; removed injected FullDMD background"
            return transfers, displays_note, patch_note, True

        want_retarget_s5 = bool(pup_screens.retarget_s5_children_to_s1 and not pup_screens.custompos_issue)
        if want_topper_sv or sv_media_spec is not None or want_retarget_s5:
            media_name = sv_media_spec[2] if sv_media_spec is not None else None
            patched, bg_sn = patch_pup_pack_for_scoreview(
                source_pup_dir,
                topper_custompos=topper_custompos if want_topper_sv else None,
                bg_video_filename=media_name,
                cutout=(0, 0, 0, 0),
                include_displays_pup=False,
                retarget_s5_children_to_s1=want_retarget_s5,
            )
            did_bg = bg_sn is not None and sv_media_spec is not None
            if did_bg and sv_media_spec is not None:
                transfers.extend(
                    _emit_injected_bg_media_transfers(
                        dest_pup_dir, sv_media_spec, force_update=force_update, skip_unchanged=skip_unchanged
                    )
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
            if want_retarget_s5 and patched:
                ch_str = ", ".join(str(s) for s in pup_screens.retarget_s5_children_to_s1)
                bits.append(f"retargeted ScoreView child screen(s) {ch_str} from remapped Screen 5 -> Screen 1")
            if want_topper_sv and topper_custompos and patched:
                bits.append(f"remapped Screen 0 Topper onto ScoreView ({topper_custompos})")
            if did_bg and sv_media_spec is not None:
                lbl = "static PNG" if sv_media_spec[2].endswith((".png", ".jpg", ".jpeg", ".bmp", ".webp")) else "video"
                bits.append(f"added FullDMD {lbl} {sv_media_spec[1].name} on Screen {bg_sn}")
            if bits:
                patch_note = "; " + " & ".join(bits)
        return transfers, displays_note, patch_note, True

    # Backglass-only / Topper-only PuP-Pack: optional virtual Topper remap and/or FullDMD background injection
    if is_native_pupdmd and not source_had_own_displays and is_migrator_generated_displays_pup(displays_dest):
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
        displays_note = f"removed generated pupvideos/{dest_pup_dir.name}/displays.pup (native PuPDMD)"
    elif dmd_disabled and not is_native_pupdmd and displays_dest.is_file() and (
        remove_displays_on_disable or is_migrator_generated_displays_pup(displays_dest)
    ):
        transfers.append(
            Transfer(
                "REMOVE",
                None,
                displays_dest,
                "pup_displays_cleanup",
                "remove displays.pup (DMD hidden on ScoreView)",
                already_exists=True,
            )
        )
        displays_note = f"removed pupvideos/{dest_pup_dir.name}/displays.pup (DMD hidden)"

    if not pup_screens.has_screens_pup or pup_screens.custompos_issue or dmd_disabled:
        return transfers, displays_note, "", bool(transfers)

    want_topper = bool(pup_screens.has_active_topper and topper_custompos)
    dest_has_injected_bg = pup_screens.has_injected_bg or (dest_pup_dir / "FullDMD_VPX109").is_dir()
    if not want_topper:
        # Pure backglass-only PuP-Pack: only patch into PuP for Animated Video; in Static PNG or Off mode,
        # keep the PuP-Pack untouched (unpatching any old FullDMD_VPX109) so Nixie .nix or Plain DMD owns ScoreView.
        if is_native_pupdmd or eff_mode != "pup-video" or bg_video is None:
            if dest_has_injected_bg:
                unpatch_src = dest_pup_dir if (dest_pup_dir / "screens.pup").is_file() else source_pup_dir
                transfers.extend(
                    _emit_unpatch_bg_transfers(
                        unpatch_src, dest_pup_dir, remove_displays_pup=True, skip_unchanged=skip_unchanged
                    )
                )
            return transfers, displays_note, "", bool(is_native_pupdmd and transfers)
        bg_media_spec: tuple[str, Path, str, bytes | None] | None = ("COPY", bg_video, f"bg{bg_video.suffix.casefold()}", None)
    else:
        # 3-screen virtual Topper requires PUP on ScoreView: support Animated Video OR Static PNG inside PuP-Pack
        # (unless the table renders its own native PuPDMD).
        bg_media_spec = (
            None
            if is_native_pupdmd
            else _resolve_pup_bg_media(eff_mode, bg_video, bg_static_img, existing_nix_png, ffmpeg_path)
        )
        if bg_media_spec is None and eff_mode == "none" and dest_has_injected_bg:
            unpatch_src = dest_pup_dir if (dest_pup_dir / "screens.pup").is_file() else source_pup_dir
            transfers.extend(
                _emit_unpatch_bg_transfers(
                    unpatch_src, dest_pup_dir, remove_displays_pup=False, skip_unchanged=skip_unchanged
                )
            )
            return transfers, displays_note, "removed injected FullDMD background (kept virtual Topper)", True

    media_name_p = bg_media_spec[2] if bg_media_spec is not None else None
    patched_files, bg_sn = patch_pup_pack_for_scoreview(
        source_pup_dir,
        topper_custompos=topper_custompos if want_topper else None,
        bg_video_filename=media_name_p,
        cutout=cutout,
        include_displays_pup=(not pup_screens.has_displays_pup) and (not is_native_pupdmd),
    )
    did_bg_inject = bg_sn is not None and bg_media_spec is not None
    if not (patched_files and (want_topper or did_bg_inject)):
        return transfers, displays_note, "", bool(transfers)

    if did_bg_inject and bg_media_spec is not None:
        transfers.extend(
            _emit_injected_bg_media_transfers(
                dest_pup_dir, bg_media_spec, force_update=force_update, skip_unchanged=skip_unchanged
            )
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
    if did_bg_inject and bg_media_spec is not None:
        lbl = "static PNG" if bg_media_spec[2].endswith((".png", ".jpg", ".jpeg", ".bmp", ".webp")) else "video"
        bits_bg.append(f"added FullDMD {lbl} {bg_media_spec[1].name} on Screen {bg_sn}")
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
    only_migrator_nix: bool = False,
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
        if nix_path.is_file() and (not only_migrator_nix or is_migrator_generated_nix(nix_path)):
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
    include_dmd: bool = True,
    include_picture: bool = True,
    bg_source: str = "table",
) -> tuple[list[Transfer], list[str], bool]:
    """Build static PNG background + ``<TableName>.nix`` transfers.

    Supports With-DMD (``include_dmd=True, include_picture=True``), Picture-only No-DMD
    (``include_dmd=False, include_picture=True``), and Plain-DMD opt-out overriding a central
    ``LayoutFolder`` (``include_dmd=True, include_picture=False``).
    Returns ``(transfers, warnings, nix_planned)``.
    """
    transfers: list[Transfer] = []
    warnings: list[str] = []
    nix_bg_rel = existing_bg_rel

    if include_picture:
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
    else:
        nix_bg_rel = ""

    cut_x, cut_y, cut_w, cut_h = cutout
    nix_text = render_nix_layout(
        canvas[0],
        canvas[1],
        nix_bg_rel,
        cutout,
        table_stem=stem,
        include_dmd=include_dmd,
        include_picture=include_picture,
        bg_source=bg_source,
    )
    nix_dest = dest_dir / f"{stem}.nix"
    nix_payload = nix_text.encode("utf-8")
    same_nix = False
    if nix_dest.is_file():
        try:
            same_nix = read_text(nix_dest) == nix_text
        except OSError:
            same_nix = False
    if not (skip_unchanged and same_nix):
        note_lbl = (
            "plain DMD layout (overrides global Nixie LayoutFolder)"
            if not include_picture
            else ("Picture-only layout (No DMD)" if not include_dmd else f"FullDMD layout ({cut_x},{cut_y} {cut_w}x{cut_h})")
        )
        if force_update and nix_dest.is_file() and not same_nix:
            transfers.append(
                Transfer("UPDATE", None, nix_dest, "nix", f"update {note_lbl}", payload=nix_payload, already_exists=True)
            )
        else:
            transfers.append(
                Transfer("CREATE", None, nix_dest, "nix", note_lbl, payload=nix_payload, already_exists=nix_dest.is_file())
            )
    return transfers, warnings, True


@dataclass
class ScoreViewPlanResult:
    """Unified ScoreView + Backglass + PuP-Off fallback transfer plan shared by Migrate & Manage 10.9."""

    transfers: list[Transfer] = field(default_factory=list)
    scoreview_ini: dict[str, str] | None = None
    scoreview_ini_note: str = ""
    backglass_ini: dict[str, str] | None = None
    backglass_ini_note: str = ""
    warnings: list[str] = field(default_factory=list)
    used_b2s_overlay: bool = False
    used_pup_scoreview: bool = False
    used_nix: bool = False
    pup_off_mode_applied: str = "none"  # "b2s" | "nix" | "global-default" | "none"


def plan_scoreview_setup(
    *,
    dest_dir: Path,
    stem: str,
    rom: str | None,
    effective_mode: str,
    policy: DisplayPolicy,
    pup_off_fallback: bool = False,
    fallback_override: str = "auto",  # "auto" | "b2s" | "nix" | "global-default" | "none"
    pup_screens: PupScreensInfo | None = None,
    source_pup_dir: Path | None = None,
    dest_pup_dir: Path | None = None,
    is_native_pupdmd: bool = False,
    has_dmd: bool = True,
    dmd_disabled: bool = False,
    dmd_visibility_override: str | None = None,  # "show" | "hide" | None
    b2s_duplicate_bg_dmd: bool = False,
    prefer_nixie_prio_over_b2s: bool = False,
    strip_b2s_overlay_on_non_b2s: bool = False,
    keep_displays_none: bool = False,
    has_global_dmd_default: bool = False,
    has_global_nodmd_default: bool = False,
    default_nodmd_image_path: Path | None = None,
    dest_b2s: Path | None = None,
    b2s_img_size: tuple[int, int] | None = None,
    canvas: tuple[int, int] = (1920, 1080),
    cutout: tuple[int, int, int, int] = (72, 588, 1776, 444),
    topper_custompos: str | None = None,
    table_static_img: Path | None = None,
    table_video_bg: Path | None = None,
    existing_nix_bg_rel: str | None = None,
    existing_nix_png: Path | None = None,
    preserve_video_src: Path | None = None,
    planned_transfers: Sequence[Transfer] = (),
    ffmpeg_path: str | None = None,
    force_update: bool = False,
    skip_unchanged: bool = False,
) -> ScoreViewPlanResult:
    """Single-source-of-truth ScoreView + PuP-Off fallback + Global Default orchestrator.

    Called by BOTH ``planner.py`` (Migrate 10.8 -> 10.9) and ``manage109.py`` (Manage 10.9)
    so priority rules, PuP-Off fallbacks (40 -> 35 -> 30), B2S overlays, FullDMD packs,
    ``.nix`` generation, and centralized ``LayoutFolder`` opt-outs never drift.
    """

    res = ScoreViewPlanResult()

    dmd_vis = (dmd_visibility_override or "").strip().casefold()
    if dmd_vis == "hide":
        has_dmd = False
        dmd_disabled = True
    elif dmd_vis == "show":
        has_dmd = True
        dmd_disabled = False

    def _emit_b2s_overlay_strip_transfers(reason: str) -> list[Transfer]:
        out: list[Transfer] = []
        if dest_b2s is not None:
            if is_b2spro_path(dest_b2s):
                displays_sidecar = b2spro_displays_xml_path(dest_b2s)
                if displays_sidecar.is_file():
                    out.append(
                        Transfer(
                            "UPDATE",
                            None,
                            dest_b2s,
                            "directb2s_strip_overlay",
                            f"{reason} (remove {displays_sidecar.name})",
                            already_exists=True,
                        )
                    )
            elif _directb2s_tail_has_overlay(dest_b2s):
                out.append(
                    Transfer(
                        "UPDATE",
                        None,
                        dest_b2s,
                        "directb2s_strip_overlay",
                        reason,
                        already_exists=True,
                    )
                )
        sidecar_p = dest_dir / f"{stem}{B2S_OVERLAY_SIDECAR_SUFFIX}"
        if sidecar_p.is_file():
            out.append(
                Transfer(
                    "REMOVE",
                    None,
                    sidecar_p,
                    "b2s_overlay_meta_cleanup",
                    reason,
                    already_exists=True,
                )
            )
        return out

    if b2s_duplicate_bg_dmd:
        res.transfers.extend(
            _emit_b2s_overlay_strip_transfers(
                "remove B2S ScoreView overlay (.directb2s <DMDImage> duplicates <BackglassImage>)"
            )
        )

    # 1. Backglass priority policy
    if policy.backglass_needs_b2s_priority:
        res.backglass_ini = dict(B2S_BACKGLASS_INI_SETTINGS)
        res.backglass_ini_note = "prefer .directb2s on Backglass (PuP Screen 2 has no background media)"
    elif policy.backglass_clear_stale_b2s:
        res.backglass_ini = dict(PUP_BACKGLASS_INI_CLEANUP)
        res.backglass_ini_note = "clear stale [Backglass] Priority.B2S so PuP-Pack Backglass renders"

    def _apply_pup_off_fallback(
        *,
        allow_b2s: bool,
        allow_nix_table_media: bool,
        reason_ctx: str,
    ) -> str:
        """Apply optional PuP-Off fallback alongside a PuP ScoreView primary. Returns applied mode."""
        want_fb = fallback_override if fallback_override != "auto" else (
            policy.pup_off_mode if pup_off_fallback else "none"
        )
        if want_fb == "none" and pup_off_fallback and fallback_override == "auto":
            # For synthetic Animated FullDMD (where policy.use_pup_scoreview is False), compute cascade here.
            if allow_b2s and policy.b2s_fallback_capable:
                want_fb = "b2s"
            elif allow_nix_table_media and (table_static_img or table_video_bg or existing_nix_bg_rel):
                want_fb = "nix"
            elif has_global_dmd_default and has_dmd:
                want_fb = "global-default"

        if want_fb == "b2s" and allow_b2s and policy.b2s_fallback_capable:
            if policy.b2s_fallback_needs_overlay and dest_b2s is not None and b2s_img_size is not None:
                ov_trs, (bx, by, bw, bh), dots = build_b2s_overlay_transfers(
                    dest_b2s,
                    dest_dir / f"{stem}.b2s-overlay.json",
                    canvas,
                    cutout,
                    b2s_img_size,
                    force_update=force_update,
                    skip_unchanged=skip_unchanged,
                )
                res.transfers.extend(ov_trs)
                res.used_b2s_overlay = True
                target_label = (
                    b2spro_displays_xml_path(dest_b2s).name
                    if is_b2spro_path(dest_b2s)
                    else dest_b2s.name
                )
                res.warnings.append(
                    f"PuP-Off fallback: embedded ScoreView <DMD> ({bx},{by} {bw}x{bh} {dots}) in {target_label} with Priority.B2S=35 ({reason_ctx})"
                )
            res.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    dest_dir,
                    stem,
                    remove_pup=False,
                    remove_nix=True,
                    only_migrator_nix=True,
                    reason_suffix=" (3-screen B2S is PuP-Off fallback)",
                )
            )
            return "b2s"

        if want_fb == "nix" and allow_nix_table_media and not keep_displays_none:
            nix_trs, nix_warns, nix_ok = build_nix_layout_transfers(
                dest_dir,
                stem,
                canvas,
                cutout,
                static_img=table_static_img,
                video_bg=table_video_bg,
                existing_bg_rel=existing_nix_bg_rel,
                planned_transfers=planned_transfers,
                ffmpeg_path=ffmpeg_path,
                force_update=force_update,
                skip_unchanged=skip_unchanged,
                include_dmd=has_dmd,
                include_picture=True,
                bg_source="table",
            )
            res.transfers.extend(nix_trs)
            res.warnings.extend(nix_warns)
            if nix_ok:
                res.used_nix = True
                return "nix"
            if has_global_dmd_default and has_dmd:
                return "global-default"
            return "none"

        if want_fb == "global-default":
            res.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    dest_dir,
                    stem,
                    remove_pup=False,
                    remove_nix=True,
                    only_migrator_nix=True,
                    reason_suffix=" (using centralized Nixie LayoutFolder for PuP-Off fallback)",
                )
            )
            return "global-default"

        # want_fb == "none"
        if fallback_override == "none" and has_global_dmd_default and has_dmd:
            # Explicit Plain DMD opt-out when PuP is disabled while global LayoutFolder is active.
            nix_trs, nix_warns, nix_ok = build_nix_layout_transfers(
                dest_dir,
                stem,
                canvas,
                cutout,
                force_update=force_update,
                skip_unchanged=skip_unchanged,
                include_dmd=True,
                include_picture=False,
                bg_source="plain-dmd",
            )
            res.transfers.extend(nix_trs)
            res.warnings.extend(nix_warns)
            if nix_ok:
                res.used_nix = True
        else:
            res.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    dest_dir,
                    stem,
                    remove_pup=False,
                    remove_nix=True,
                    only_migrator_nix=True,
                    reason_suffix=" (PuP owns ScoreView)",
                )
            )
        return "none"

    # 2. Real PuP-Pack owns ScoreView
    if policy.use_pup_scoreview and pup_screens is not None and source_pup_dir is not None and dest_pup_dir is not None:
        pup_bg_mode = effective_mode if effective_mode in {"pup-video", "nix"} else "none"
        sv_trs, disp_note, patch_note, _ = build_real_pup_scoreview_transfers(
            source_pup_dir,
            dest_pup_dir,
            pup_screens,
            is_native_pupdmd=is_native_pupdmd,
            cutout=cutout,
            topper_custompos=topper_custompos,
            bg_video=None if keep_displays_none else table_video_bg,
            bg_static_img=None if keep_displays_none else table_static_img,
            existing_nix_png=existing_nix_png,
            ffmpeg_path=ffmpeg_path,
            bg_mode=pup_bg_mode,
            dmd_disabled=dmd_disabled,
            remove_displays_on_disable=(dmd_vis == "hide"),
            force_update=force_update,
            skip_unchanged=skip_unchanged,
        )
        res.transfers.extend(sv_trs)
        res.used_pup_scoreview = True
        fb_applied = _apply_pup_off_fallback(
            allow_b2s=True,
            allow_nix_table_media=True,
            reason_ctx="real PuP-Pack",
        )
        res.pup_off_mode_applied = fb_applied
        res.scoreview_ini = pup_scoreview_ini_settings(fb_applied)
        fb_label = f" + PuP-Off {fb_applied} fallback" if fb_applied in {"b2s", "nix"} else ""
        res.scoreview_ini_note = f"prefer PuP-Pack on ScoreView{fb_label}{disp_note}{patch_note}"
        return res

    # 3. 3-Screen B2S owns ScoreView
    if policy.use_b2s_scoreview:
        if dmd_vis == "hide":
            res.transfers.extend(
                _emit_b2s_overlay_strip_transfers("remove B2S ScoreView DMD overlay (DMD hidden on ScoreView)")
            )
        elif (policy.b2s_type_b_fullframe or (dmd_vis == "show" and is_fullframe_b2s_dmd_image(b2s_img_size))) and dest_b2s is not None and b2s_img_size is not None:
            ov_trs, (bx, by, bw, bh), dots = build_b2s_overlay_transfers(
                dest_b2s,
                dest_dir / f"{stem}.b2s-overlay.json",
                canvas,
                cutout,
                b2s_img_size,
                force_update=force_update,
                skip_unchanged=skip_unchanged,
            )
            res.transfers.extend(ov_trs)
            res.used_b2s_overlay = True
        res.transfers.extend(
            build_fulldmd_cleanup_transfers(
                dest_dir,
                stem,
                remove_pup=True,
                remove_nix=True,
                only_migrator_nix=True,
                preserve_video_src=preserve_video_src,
                reason_suffix=" (3-screen B2S owns ScoreView)",
            )
        )
        res.scoreview_ini = dict(B2S_SCOREVIEW_INI_SETTINGS)
        res.scoreview_ini_note = "prefer 3-screen .directb2s on ScoreView"
        return res

    # 4. Explicit per-table opt-outs / Global Default resets
    if effective_mode == "blank-nodmd":
        if strip_b2s_overlay_on_non_b2s:
            res.transfers.extend(
                _emit_b2s_overlay_strip_transfers("remove B2S ScoreView overlay (ScoreView disabled)")
            )
        res.transfers.extend(
            build_fulldmd_cleanup_transfers(
                dest_dir,
                stem,
                remove_pup=True,
                remove_nix=True,
                only_migrator_nix=True,
                preserve_video_src=preserve_video_src,
                reason_suffix=" (ScoreView disabled for No-DMD table)",
            )
        )
        res.scoreview_ini = dict(BLANK_NODMD_SCOREVIEW_INI_SETTINGS)
        res.scoreview_ini_note = "disable ScoreView output (opt out of global default)"
        return res

    if effective_mode == "plain-dmd" or (keep_displays_none and has_global_dmd_default and has_dmd):
        if strip_b2s_overlay_on_non_b2s:
            res.transfers.extend(
                _emit_b2s_overlay_strip_transfers("remove B2S ScoreView overlay (switched to Plain DMD)")
            )
        res.transfers.extend(
            build_fulldmd_cleanup_transfers(
                dest_dir,
                stem,
                remove_pup=True,
                remove_nix=not (has_global_dmd_default and has_dmd),
                only_migrator_nix=True,
                preserve_video_src=preserve_video_src,
                reason_suffix=" (plain DMD)",
            )
        )
        if has_global_dmd_default and has_dmd:
            nix_trs, nix_warns, nix_ok = build_nix_layout_transfers(
                dest_dir,
                stem,
                canvas,
                cutout,
                force_update=force_update,
                skip_unchanged=skip_unchanged,
                include_dmd=True,
                include_picture=False,
                bg_source="plain-dmd",
            )
            res.transfers.extend(nix_trs)
            res.warnings.extend(nix_warns)
            res.used_nix = nix_ok
            res.scoreview_ini = dict(NIXIE_SCOREVIEW_INI_SETTINGS)
            res.scoreview_ini_note = "plain DMD .nix overriding global Nixie LayoutFolder"
        elif prefer_nixie_prio_over_b2s:
            res.scoreview_ini = dict(NIXIE_SCOREVIEW_INI_SETTINGS)
            res.scoreview_ini_note = "plain DMD (prefer Nixie over 3-screen B2S)"
        else:
            cleanup_ini = dict(PLAIN_SCOREVIEW_INI_CLEANUP)
            cleanup_ini["ScoreViewOutput"] = INI_DELETE_KEY
            if b2s_duplicate_bg_dmd:
                cleanup_ini["Priority.B2S"] = INI_DELETE_KEY
            res.scoreview_ini = cleanup_ini
            res.scoreview_ini_note = "plain DMD (ScoreView priorities cleared)"
        return res

    if effective_mode == "global-default":
        if strip_b2s_overlay_on_non_b2s:
            res.transfers.extend(
                _emit_b2s_overlay_strip_transfers("remove B2S ScoreView overlay (switched to Global Default)")
            )
        if (not has_dmd) and has_global_nodmd_default and default_nodmd_image_path is not None:
            nix_trs, nix_warns, nix_ok = build_nix_layout_transfers(
                dest_dir,
                stem,
                canvas,
                (0, 0, canvas[0], canvas[1]),
                existing_bg_rel=nix_relative_image_path(dest_dir, default_nodmd_image_path),
                force_update=force_update,
                skip_unchanged=skip_unchanged,
                include_dmd=False,
                include_picture=True,
                bg_source="default-nodmd",
            )
            res.transfers.extend(nix_trs)
            res.warnings.extend(nix_warns)
            res.used_nix = nix_ok
            res.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    dest_dir,
                    stem,
                    remove_pup=True,
                    remove_nix=False,
                    preserve_video_src=preserve_video_src,
                    reason_suffix=" (using shared Default Without-DMD background)",
                )
            )
            res.scoreview_ini = (
                dict(NIXIE_SCOREVIEW_INI_SETTINGS)
                if (b2s_duplicate_bg_dmd or prefer_nixie_prio_over_b2s)
                else dict(GLOBAL_DEFAULT_SCOREVIEW_INI_CLEANUP)
            )
            res.scoreview_ini_note = "use shared Default Without-DMD image via per-table .nix"
            return res
        if (not has_dmd) and (dmd_vis == "hide" or b2s_duplicate_bg_dmd):
            res.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    dest_dir,
                    stem,
                    remove_pup=True,
                    remove_nix=True,
                    only_migrator_nix=True,
                    preserve_video_src=preserve_video_src,
                    reason_suffix=" (DMD hidden — no Default Without-DMD image configured)",
                )
            )
            res.scoreview_ini = dict(BLANK_NODMD_SCOREVIEW_INI_SETTINGS)
            res.scoreview_ini_note = "disable ScoreView output to hide DMD (no Default Without-DMD image configured)"
            return res
        res.transfers.extend(
            build_fulldmd_cleanup_transfers(
                dest_dir,
                stem,
                remove_pup=True,
                remove_nix=True,
                only_migrator_nix=True,
                preserve_video_src=preserve_video_src,
                reason_suffix=" (inheriting centralized Nixie LayoutFolder)",
            )
        )
        res.scoreview_ini = (
            dict(NIXIE_SCOREVIEW_INI_SETTINGS)
            if prefer_nixie_prio_over_b2s
            else dict(GLOBAL_DEFAULT_SCOREVIEW_INI_CLEANUP)
        )
        res.scoreview_ini_note = (
            "prefer centralized [Plugin.Nixie] LayoutFolder default over 3-screen B2S"
            if prefer_nixie_prio_over_b2s
            else "inherit centralized [Plugin.Nixie] LayoutFolder default"
        )
        return res

    # 5. Backglass-only or Virtual-Topper real PuP-Pack
    deferred_unpatch_trs: list[Transfer] = []
    if pup_screens is not None and source_pup_dir is not None and dest_pup_dir is not None:
        pup_bg_mode = effective_mode if effective_mode in {"pup-video", "nix"} else "none"
        sv_trs, disp_note, patch_note, did_sv_patch = build_real_pup_scoreview_transfers(
            source_pup_dir,
            dest_pup_dir,
            pup_screens,
            is_native_pupdmd=is_native_pupdmd,
            cutout=cutout,
            topper_custompos=topper_custompos,
            bg_video=None if keep_displays_none else table_video_bg,
            bg_static_img=None if keep_displays_none else table_static_img,
            existing_nix_png=existing_nix_png,
            ffmpeg_path=ffmpeg_path,
            bg_mode=pup_bg_mode,
            dmd_disabled=dmd_disabled,
            remove_displays_on_disable=(dmd_vis == "hide"),
            force_update=force_update,
            skip_unchanged=skip_unchanged,
        )
        if did_sv_patch:
            res.transfers.extend(sv_trs)
            res.used_pup_scoreview = True
            fb_applied = _apply_pup_off_fallback(
                allow_b2s=True,
                allow_nix_table_media=True,
                reason_ctx="PuP Topper/FullDMD",
            )
            res.pup_off_mode_applied = fb_applied
            res.scoreview_ini = pup_scoreview_ini_settings(fb_applied)
            fb_label = f" + PuP-Off {fb_applied} fallback" if fb_applied in {"b2s", "nix"} else ""
            res.scoreview_ini_note = f"prefer PuP-Pack on ScoreView{fb_label}{disp_note}{patch_note}"
            return res
        # Defer unpatch/REMOVE transfers until after step 7 so EXTRACT/COPY can read FullDMD_VPX109 first.
        deferred_unpatch_trs = sv_trs

    # 6. Standard table FullDMD: Animated Video PuP-Pack (+ optional PuP-Off .nix fallback)
    if (
        effective_mode == "pup-video"
        and has_dmd
        and rom
        and table_video_bg is not None
        and not keep_displays_none
        and not dmd_disabled
        and pup_screens is None
    ):
        pup_gen_dir = dest_dir / "pupvideos" / rom
        res.transfers.extend(
            build_fulldmd_pup_transfers(
                pup_gen_dir,
                table_video_bg,
                cutout,
                force_update=force_update,
                skip_unchanged=skip_unchanged,
            )
        )
        res.used_pup_scoreview = True
        fb_applied = _apply_pup_off_fallback(
            allow_b2s=bool(policy.b2s_fallback_capable and not b2s_duplicate_bg_dmd and dest_b2s is not None),
            allow_nix_table_media=True,
            reason_ctx="Animated FullDMD",
        )
        if strip_b2s_overlay_on_non_b2s and fb_applied != "b2s":
            res.transfers.extend(
                _emit_b2s_overlay_strip_transfers("remove B2S ScoreView overlay (switched to Animated FullDMD)")
            )
        res.pup_off_mode_applied = fb_applied
        res.scoreview_ini = pup_scoreview_ini_settings(fb_applied)
        fb_label = f" + PuP-Off {fb_applied} fallback" if fb_applied in {"b2s", "nix"} else ""
        res.scoreview_ini_note = f"FullDMD animated video PuP-Pack{fb_label}"
        res.transfers.extend(deferred_unpatch_trs)
        return res

    # 7. Standard table FullDMD: Static PNG (.nix) from table media
    # When dmd_disabled=True (e.g. DmdDevice.ini enabled=false or backglass-score B2S), has_dmd is False so a
    # Picture-only .nix hides the DMD while displaying table artwork instead of turning ScoreView black.
    if (
        effective_mode in {"nix", "pup-video"}
        and not keep_displays_none
        and (table_static_img is not None or table_video_bg is not None or existing_nix_bg_rel is not None)
    ):
        nix_trs, nix_warns, nix_ok = build_nix_layout_transfers(
            dest_dir,
            stem,
            canvas,
            cutout,
            static_img=table_static_img,
            video_bg=table_video_bg,
            existing_bg_rel=existing_nix_bg_rel,
            planned_transfers=planned_transfers,
            ffmpeg_path=ffmpeg_path,
            force_update=force_update,
            skip_unchanged=skip_unchanged,
            include_dmd=has_dmd,
            include_picture=True,
            bg_source="table",
        )
        res.transfers.extend(nix_trs)
        res.warnings.extend(nix_warns)
        if nix_ok:
            res.used_nix = True
            if strip_b2s_overlay_on_non_b2s:
                res.transfers.extend(
                    _emit_b2s_overlay_strip_transfers("remove B2S ScoreView overlay (switched to Static PNG .nix)")
                )
            res.transfers.extend(
                build_fulldmd_cleanup_transfers(
                    dest_dir,
                    stem,
                    remove_pup=True,
                    remove_nix=False,
                    preserve_video_src=preserve_video_src,
                    reason_suffix=" (switched to Static PNG .nix)",
                )
            )
            res.transfers.extend(deferred_unpatch_trs)
            res.scoreview_ini = dict(NIXIE_SCOREVIEW_INI_SETTINGS)
            res.scoreview_ini_note = "prefer Static PNG .nix on ScoreView"
            return res

    # 8. Plain DMD, shared Default Without-DMD pointer .nix, or centralized Nixie LayoutFolder
    # Note: even when dmd_disabled=True (DmdDevice.ini enabled=false), a Picture-only .nix hides the DMD
    # while showing the Default Without-DMD image instead of leaving ScoreView completely black.
    if (
        (not has_dmd)
        and has_global_nodmd_default
        and default_nodmd_image_path is not None
        and not keep_displays_none
    ):
        nix_trs, nix_warns, nix_ok = build_nix_layout_transfers(
            dest_dir,
            stem,
            canvas,
            (0, 0, canvas[0], canvas[1]),
            existing_bg_rel=nix_relative_image_path(dest_dir, default_nodmd_image_path),
            force_update=force_update,
            skip_unchanged=skip_unchanged,
            include_dmd=False,
            include_picture=True,
            bg_source="default-nodmd",
        )
        res.transfers.extend(nix_trs)
        res.warnings.extend(nix_warns)
        res.used_nix = nix_ok
        res.transfers.extend(
            build_fulldmd_cleanup_transfers(
                dest_dir,
                stem,
                remove_pup=True,
                remove_nix=False,
                preserve_video_src=preserve_video_src,
                reason_suffix=" (using shared Default Without-DMD background)",
            )
        )
        res.transfers.extend(deferred_unpatch_trs)
        res.scoreview_ini = (
            dict(NIXIE_SCOREVIEW_INI_SETTINGS)
            if b2s_duplicate_bg_dmd
            else dict(GLOBAL_DEFAULT_SCOREVIEW_INI_CLEANUP)
        )
        res.scoreview_ini_note = "use shared Default Without-DMD image via per-table .nix"
        return res

    res.transfers.extend(
        build_fulldmd_cleanup_transfers(
            dest_dir,
            stem,
            remove_pup=True,
            remove_nix=True,
            only_migrator_nix=True,
            preserve_video_src=preserve_video_src,
            reason_suffix=" (ScoreView cleanup)",
        )
    )
    if strip_b2s_overlay_on_non_b2s:
        res.transfers.extend(
            _emit_b2s_overlay_strip_transfers("remove B2S ScoreView overlay (ScoreView switched away from B2S)")
        )
    res.transfers.extend(deferred_unpatch_trs)
    if (not has_dmd) and (dmd_vis == "hide" or b2s_duplicate_bg_dmd):
        res.scoreview_ini = dict(BLANK_NODMD_SCOREVIEW_INI_SETTINGS)
        res.scoreview_ini_note = (
            "disable ScoreView output (duplicate Backglass <DMDImage> with no artwork fallback)"
            if b2s_duplicate_bg_dmd
            else "disable ScoreView output to hide DMD"
        )
    elif prefer_nixie_prio_over_b2s:
        res.scoreview_ini = dict(NIXIE_SCOREVIEW_INI_SETTINGS)
        res.scoreview_ini_note = "prefer Nixie ScoreView over 3-screen B2S"
    elif has_dmd and has_global_dmd_default:
        res.scoreview_ini = dict(GLOBAL_DEFAULT_SCOREVIEW_INI_CLEANUP)
        res.scoreview_ini_note = "clear competing ScoreView priorities to inherit centralized Nixie LayoutFolder"
    else:
        cleanup_ini = dict(PLAIN_SCOREVIEW_INI_CLEANUP)
        if dmd_vis == "show":
            cleanup_ini["ScoreViewOutput"] = INI_DELETE_KEY
        if b2s_duplicate_bg_dmd:
            cleanup_ini["Priority.B2S"] = INI_DELETE_KEY
        res.scoreview_ini = cleanup_ini
        res.scoreview_ini_note = "clear FullDMD ScoreView priorities"
    return res
