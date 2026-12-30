"""Cabinet displays, DmdDevice.ini, B2S XML/ScoreView overlays, FFmpeg, Nixie .nix, and INI merging."""

from __future__ import annotations

import base64
import configparser
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from .models import (
    NIX_IMAGE_EXT,
    NIX_VIDEO_EXT,
    SERUM_EXT,
    VNI_EXT,
    VPMU_DISPLAY_RESOLUTIONS,
    _atomic_write_bytes,
    _find_child_ci,
    _norm_win_path_key,
    _temp_sibling_path,
    read_text,
)

B2SPRO_SETTINGS_KEYS: tuple[str, ...] = (
    "UsedLEDType",
    "AllAnimationSlowDown",
    "ShowGrill",
    "DualMode",
    "UpgradedSegmentRendering",
    "AnimationSlowDowns",
)


def is_b2spro_path(path: Path | None) -> bool:
    """Return True when ``path`` points to a ``.B2SPro`` backglass file."""

    return bool(path and path.suffix.casefold() == ".b2spro")


def b2spro_displays_xml_path(b2s_path: Path) -> Path:
    """Return the ``<name>.B2SPro.displays.xml`` sidecar path for ``b2s_path``."""

    target_name = f"{b2s_path.name}.displays.xml"
    if b2s_path.parent.is_dir():
        existing = _find_child_ci(b2s_path.parent, target_name, want_dir=False)
        if existing is not None:
            return existing
    return b2s_path.with_name(target_name)


def render_b2spro_displays_xml(overlay_xml: bytes) -> bytes:
    """Wrap ``<Displays>...</Displays>`` inside ``<DirectB2SData>`` for ``.B2SPro.displays.xml``."""

    body = overlay_xml.strip(b"\r\n")
    if body and not body.startswith((b" ", b"\t")):
        lines = [b"  " + line if line.strip() else line for line in body.splitlines()]
        body = b"\r\n".join(lines)
    else:
        body = re.sub(rb"\r?\n", b"\r\n", body)
    return b"<DirectB2SData>\r\n" + body + b"\r\n</DirectB2SData>\r\n"

def parse_b2s_table_settings_xml(xml_text: str) -> dict[str, dict[str, str]]:
    """Parse ``B2STableSettings.xml`` and return case-folded ROM -> VPX 10.9 ``[Plugin.B2S]`` overrides.

    Boilerplate per-table blocks that B2S Server writes automatically with only default values
    (e.g. ``HideGrill=2``, ``UsedLEDType=0``, empty ``<Animations />``) are omitted so they do not
    trigger false-positive warnings or unnecessary ``.ini`` files.
    """

    global_tags = {
        "arepluginson",
        "defaultstartmode",
        "disablefuzzymatching",
        "logpath",
        "islampsstatelogon",
        "issolenoidsstatelogon",
        "isgistringsstatelogon",
        "isledsstatelogon",
        "ispaintinglogon",
        "isstatisticsbackglasson",
        "showstartuperror",
        "screenshotpath",
        "screenshotfiletype",
        "formtofront",
        "formtoback",
        "formnodisplay",
    }
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    overrides: dict[str, dict[str, str]] = {}
    for child in root:
        tag = child.tag.strip().casefold()
        if not tag or tag in global_tags or len(child) == 0:
            continue
        settings: dict[str, str] = {}
        child_map = {sub.tag.strip().casefold(): sub for sub in child}
        # HideGrill: 0 = Visible (ShowGrill=1), 1 = Hidden (ShowGrill=0), 2 = Default (skip)
        hg = child_map.get("hidegrill")
        if hg is not None and hg.text:
            hg_val = hg.text.strip()
            if hg_val == "0":
                settings["ShowGrill"] = "1"
            elif hg_val == "1":
                settings["ShowGrill"] = "0"
        # DualMode: 0 = NotSet, 1 = Authentic, 2 = Fantasy (same enum in VPX 10.9 [Plugin.B2S])
        dm = child_map.get("dualmode")
        if dm is not None and dm.text:
            dm_val = dm.text.strip()
            if dm_val in {"1", "2"}:
                settings["DualMode"] = dm_val
        # UsedLEDType: 0 = Undefined/Auto, 1 = Rendered, 2 = Dream7 (same enum in VPX 10.9 [Plugin.B2S])
        led = child_map.get("usedledtype")
        if led is not None and led.text:
            led_val = led.text.strip()
            if led_val in {"1", "2"}:
                settings["UsedLEDType"] = led_val
        # <Animations>: <AllAnimations SlowDown="N" /> and <Animation Name="X" SlowDown="N" />
        anims = child_map.get("animations")
        if anims is not None and len(anims) > 0:
            anim_pairs: list[str] = []
            for anim in anims:
                atag = anim.tag.strip().casefold()
                if atag == "allanimations":
                    raw_sd = (anim.attrib.get("SlowDown") or anim.attrib.get("slowdown") or "").strip()
                    try:
                        sd = int(raw_sd)
                    except ValueError:
                        sd = 0
                    if sd > 1:
                        settings["AllAnimationSlowDown"] = str(min(sd, 100))
                elif atag == "animation":
                    aname = (anim.attrib.get("Name") or anim.attrib.get("name") or "").strip()
                    raw_sd = (anim.attrib.get("SlowDown") or anim.attrib.get("slowdown") or "").strip()
                    try:
                        sd = int(raw_sd)
                    except ValueError:
                        sd = 0
                    if aname and sd > 1:
                        anim_pairs.append(f"{aname}={sd}")
            if anim_pairs:
                settings["AnimationSlowDowns"] = ";".join(anim_pairs)
        if settings:
            overrides[tag] = settings
    return overrides


def load_b2s_settings(tables_dir: Path) -> dict[str, dict[str, str]]:
    """Load non-default per-ROM B2S overrides from ``B2STableSettings.xml``."""

    xml_path = tables_dir / "B2STableSettings.xml"
    if not xml_path.is_file():
        return {}
    try:
        return parse_b2s_table_settings_xml(read_text(xml_path))
    except OSError:
        return {}


def load_b2s_hide_dmd_roms(tables_dir: Path) -> set[str]:
    """Return case-folded ROM names that explicitly set ``<HideB2SDMD>1</HideB2SDMD>`` in ``B2STableSettings.xml``."""

    xml_path = _find_child_ci(tables_dir, "B2STableSettings.xml", want_dir=False)
    if xml_path is None:
        return set()
    try:
        root = ET.fromstring(read_text(xml_path))
    except (OSError, ET.ParseError):
        return set()
    hidden: set[str] = set()
    for child in root:
        tag = child.tag.strip().casefold()
        if not tag or len(child) == 0:
            continue
        for sub in child:
            if sub.tag.strip().casefold() == "hideb2sdmd" and (sub.text or "").strip() == "1":
                hidden.add(tag)
                break
    return hidden


DMDDEVICE_GLOBAL_SECTIONS = {
    "global",
    "video",
    "pinup",
    "virtualdmd",
    "pindmd1",
    "pindmd2",
    "pindmd3",
    "pin2dmd",
    "pixelcade",
    "networkstream",
    "browserstream",
    "vpdbstream",
    "alphanumeric",
    "zedmd",
    "zedmdhd",
    "zedmdwifi",
    "zedmdhdwifi",
    "serum",
    "vni",
    "pinballx",
    "settings",
}


@dataclass(frozen=True)
class DmdDeviceOverride:
    """Structured per-ROM or global ``[virtualdmd]`` entry from ``VPinMAME/DmdDevice.ini``."""

    section: str
    summary: str
    enabled: bool | None = None
    left: int | None = None
    top: int | None = None
    width: int | None = None
    height: int | None = None
    has_other_keys: bool = False


@dataclass(frozen=True)
class DisplayMonitor:
    """Physical screen rectangle detected from Windows ``EnumDisplayMonitors`` or ``PinUpPlayer.ini``."""

    name: str
    left: int
    top: int
    width: int
    height: int
    is_primary: bool = False
    role: str = ""  # Playfield, Backglass, FullDMD, DMD, Topper, or ""


@dataclass(frozen=True)
class ScoreViewMigrationPlan:
    """Result of translating a ``DmdDevice.ini`` override into VPX 10.9 ``[ScoreView]`` keys."""

    status: str  # migrated | migrated_diff_display | matches_global | diff_display_unknown | needs_origin | unmigrated
    settings: dict[str, str] = field(default_factory=dict)
    description: str = ""
    note: str = ""


def _parse_ini_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return int(round(float(text)))
    except ValueError:
        return None


def parse_dmd_origin(raw: str | None) -> tuple[int, int] | None:
    """Parse an explicit DMD monitor origin such as ``'6400,0'`` into ``(x, y)``."""

    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    m = re.match(r"^\s*(-?\d+)\s*[,xX]\s*(-?\d+)\s*$", text)
    if not m:
        raise ValueError(f"Invalid DMD monitor origin '{text}' (expected X,Y such as 6400,0)")
    return int(m.group(1)), int(m.group(2))


def detect_windows_monitors() -> list[DisplayMonitor]:
    """On Windows, enumerate physical display monitor rectangles via ``EnumDisplayMonitors``."""

    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        # Opt into per-monitor DPI awareness so monitor rects are physical pixels matching VPX 10.9.
        try:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)  # type: ignore[attr-defined]
            except Exception:
                pass

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        monitors: list[DisplayMonitor] = []
        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )

        def _cb(hmon: Any, _hdc: Any, _lprect: Any, _lparam: Any) -> bool:
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                w = int(r.right - r.left)
                h = int(r.bottom - r.top)
                if w > 0 and h > 0:
                    monitors.append(
                        DisplayMonitor(
                            name=info.szDevice,
                            left=int(r.left),
                            top=int(r.top),
                            width=w,
                            height=h,
                            is_primary=bool(info.dwFlags & 1),
                        )
                    )
            return True

        cb = MONITORENUMPROC(_cb)
        user32.EnumDisplayMonitors(None, None, cb, 0)
        return monitors
    except Exception:
        return []


def _rect_contains_rect(outer: DisplayMonitor, inner_l: int, inner_t: int, inner_w: int, inner_h: int) -> bool:
    return (
        outer.left <= inner_l
        and outer.top <= inner_t
        and (inner_l + inner_w) <= (outer.left + outer.width)
        and (inner_t + inner_h) <= (outer.top + outer.height)
    )


def _find_pinup_player_ini(
    *,
    pup_root: Path | None = None,
    media_root: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
) -> Path | None:
    """Locate ``PinUPSystem/PinUpPlayer.ini`` (ignoring ``PuPDefaultDisplays`` templates)."""

    candidate_dirs: list[Path] = []
    if pup_root is not None:
        candidate_dirs.extend([pup_root.parent, pup_root])
    if media_root is not None:
        candidate_dirs.extend([media_root.parent.parent, media_root.parent])
    if scan_root is not None:
        candidate_dirs.extend([scan_root / "PinUPSystem", scan_root / "vPinball" / "PinUPSystem", scan_root])
    if vpx_root is not None:
        candidate_dirs.extend(
            [vpx_root.parent / "PinUPSystem", vpx_root.parent.parent / "PinUPSystem"]
        )
    if sys.platform == "win32":
        candidate_dirs.extend([Path(r"C:\PinUPSystem"), Path(r"C:\vPinball\PinUPSystem")])

    seen: set[str] = set()
    for folder in candidate_dirs:
        key = str(folder).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            if not folder.is_dir():
                continue
        except OSError:
            continue
        found = _find_child_ci(folder, "PinUpPlayer.ini", want_dir=False)
        if found is not None and found.parent.name.casefold() != "pupdefaultdisplays":
            return found
    return None


def load_pinup_monitors(
    *,
    pup_root: Path | None = None,
    media_root: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
    ini_path: Path | None = None,
) -> tuple[list[DisplayMonitor], tuple[int, int, int, int] | None]:
    """Read physical monitor rects and DMD screen rect from ``PinUPSystem/PinUpPlayer.ini``.

    Returns ``(monitors, dmd_rect)`` where ``dmd_rect`` is ``(left, top, width, height)``
    from ``[INFO1]`` (DMD) or ``[INFO5]`` (FullDMD), used to identify which physical monitor
    acts as the cabinet's DMD display.
    """

    path = ini_path or _find_pinup_player_ini(
        pup_root=pup_root, media_root=media_root, vpx_root=vpx_root, scan_root=scan_root
    )
    if path is None or not path.is_file():
        return [], None
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(read_text(path))
    except (OSError, configparser.Error):
        return [], None

    sec_map = {s.strip().casefold(): s for s in parser.sections()}
    # PinUP Player screen index roles (ordered full-screen monitors first, overlays after)
    role_specs = (
        ("info3", "Playfield"),
        ("info2", "Backglass"),
        ("info5", "FullDMD"),
        ("info4", "FullDMD"),
        ("info", "Topper"),
        ("info1", "DMD"),
    )
    parsed_rects: dict[str, tuple[int, int, int, int]] = {}
    for sec_cf, _role in role_specs:
        sec = sec_map.get(sec_cf)
        if not sec:
            continue
        items = {k.strip().casefold(): v.strip() for k, v in parser.items(sec)}
        x = _parse_ini_int(items.get("screenxpos"))
        y = _parse_ini_int(items.get("screenypos"))
        w = _parse_ini_int(items.get("screenwidth"))
        h = _parse_ini_int(items.get("screenheight"))
        if x is not None and y is not None and w is not None and h is not None and w > 0 and h > 0:
            parsed_rects[sec_cf] = (x, y, w, h)

    dmd_rect = parsed_rects.get("info1") or parsed_rects.get("info5") or parsed_rects.get("info4")

    # Build deduplicated physical monitor list (skip overlays strictly contained inside a larger screen).
    monitors: list[DisplayMonitor] = []
    for sec_cf, role in role_specs:
        rect = parsed_rects.get(sec_cf)
        if rect is None:
            continue
        x, y, w, h = rect
        if any(_rect_contains_rect(existing, x, y, w, h) for existing in monitors):
            continue
        # If this larger screen contains a previously added smaller rect, replace it.
        monitors = [
            m
            for m in monitors
            if not (x <= m.left and y <= m.top and (m.left + m.width) <= (x + w) and (m.top + m.height) <= (y + h))
        ]
        monitors.append(
            DisplayMonitor(
                name=f"PinUP {role}",
                left=x,
                top=y,
                width=w,
                height=h,
                is_primary=(role == "Playfield" or (x == 0 and y == 0)),
                role=role,
            )
        )
    return monitors, dmd_rect


def load_pinup_topper_on_scoreview(
    *,
    pup_root: Path | None = None,
    media_root: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
    ini_path: Path | None = None,
) -> str | None:
    """Return a VPX 10.9 PuP ``CustomPos`` string if ``PinUpPlayer.ini`` places Topper inside FullDMD.

    On 3-screen cabinets without a dedicated 4th topper monitor, ``PinUpPlayer.ini`` often places
    ``[INFO]`` (Screen 0 = Topper) in the upper portion of ``[INFO5]`` / ``[INFO4]`` (the 3rd
    FullDMD/ScoreView display). Returns ``"5,<x%>,<y%>,<w%>,<h%>"`` in that case, or ``None``
    when Topper lives on its own physical monitor or is not configured.
    """

    path = ini_path or _find_pinup_player_ini(
        pup_root=pup_root, media_root=media_root, vpx_root=vpx_root, scan_root=scan_root
    )
    if path is None or not path.is_file():
        return None
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(read_text(path))
    except (OSError, configparser.Error):
        return None

    sec_map = {s.strip().casefold(): s for s in parser.sections()}

    def _read_rect(sec_cf: str) -> tuple[int, int, int, int] | None:
        sec = sec_map.get(sec_cf)
        if not sec:
            return None
        items = {k.strip().casefold(): v.strip() for k, v in parser.items(sec)}
        x = _parse_ini_int(items.get("screenxpos"))
        y = _parse_ini_int(items.get("screenypos"))
        w = _parse_ini_int(items.get("screenwidth"))
        h = _parse_ini_int(items.get("screenheight"))
        if x is not None and y is not None and w is not None and h is not None and w > 0 and h > 0:
            return (x, y, w, h)
        return None

    topper = _read_rect("info")
    fulldmd = _read_rect("info5") or _read_rect("info4")
    if topper is None or fulldmd is None:
        return None
    tx, ty, tw, th = topper
    fx, fy, fw, fh = fulldmd
    if not (fx <= tx and fy <= ty and (tx + tw) <= (fx + fw) and (ty + th) <= (fy + fh)):
        return None
    if tw >= fw and th >= fh:
        return None
    x_pct = round(((tx - fx) / fw) * 100.0, 2)
    y_pct = round(((ty - fy) / fh) * 100.0, 2)
    w_pct = round((tw / fw) * 100.0, 2)
    h_pct = round((th / fh) * 100.0, 2)
    return f"5,{x_pct:g},{y_pct:g},{w_pct:g},{h_pct:g}"


def resolve_cabinet_monitors(
    win_monitors: Sequence[DisplayMonitor],
    pinup_monitors: Sequence[DisplayMonitor],
    pinup_dmd_rect: tuple[int, int, int, int] | None = None,
    global_override: DmdDeviceOverride | None = None,
) -> tuple[list[DisplayMonitor], DisplayMonitor | None]:
    """Cross-check live Windows monitors with ``PinUpPlayer.ini`` roles to find physical bounds + DMD display.

    - When ``win_monitors`` is non-empty (Windows), its OS bounds stay authoritative while
      ``PinUpPlayer.ini`` attaches cabinet roles (``Playfield``, ``Backglass``, ``FullDMD``, ``Topper``)
      and identifies which monitor is the cabinet's DMD screen.
    - When ``win_monitors`` is empty (macOS/Linux or offline backup scan), ``pinup_monitors``
      provides the full multi-monitor layout automatically.
    """

    if win_monitors:
        labeled: list[DisplayMonitor] = []
        for wm in win_monitors:
            matched_role = wm.role
            for pm in pinup_monitors:
                cx = pm.left + pm.width // 2
                cy = pm.top + pm.height // 2
                if wm.left <= cx < wm.left + wm.width and wm.top <= cy < wm.top + wm.height:
                    matched_role = pm.role
                    break
            labeled.append(
                DisplayMonitor(
                    name=wm.name,
                    left=wm.left,
                    top=wm.top,
                    width=wm.width,
                    height=wm.height,
                    is_primary=wm.is_primary,
                    role=matched_role,
                )
            )
        monitors = labeled
    else:
        monitors = list(pinup_monitors)

    default_dmd_mon: DisplayMonitor | None = None
    if monitors and pinup_dmd_rect is not None:
        dx, dy, dw, dh = pinup_dmd_rect
        default_dmd_mon = _find_containing_monitor(monitors, dx, dy, dw, dh)
    if default_dmd_mon is None and monitors:
        default_dmd_mon = next((m for m in monitors if m.role in {"FullDMD", "DMD"}), None)
    if (
        default_dmd_mon is None
        and monitors
        and global_override is not None
        and global_override.left is not None
        and global_override.top is not None
    ):
        default_dmd_mon = _find_containing_monitor(
            monitors, global_override.left, global_override.top, global_override.width, global_override.height
        )
    return monitors, default_dmd_mon


def load_vpx109_display_origins(
    dest_tables: Path | None = None,
) -> tuple[tuple[int, int] | None, dict[tuple[int, int], str]]:
    """Read configured VPX 10.9 display IDs (``Name [X, Y]``) from ``VPinballX.ini`` if present."""

    candidates: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "VPinballX" / "10.9" / "VPinballX.ini")
    if dest_tables is not None:
        candidates.append(dest_tables.parent / "VPinballX.ini")

    scoreview_origin: tuple[int, int] | None = None
    display_ids: dict[tuple[int, int], str] = {}
    origin_re = re.compile(r"\[(-?\d+)\s*,\s*(-?\d+)\]\s*$")

    for ini_path in candidates:
        if not ini_path.is_file():
            continue
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(read_text(ini_path))
        except (OSError, configparser.Error):
            continue
        sec_map = {s.strip().casefold(): s for s in parser.sections()}
        for sec_cf, key_cf, is_sv in (
            ("scoreview", "scoreviewdisplay", True),
            ("backglass", "backglassdisplay", False),
            ("player", "playfielddisplay", False),
            ("topper", "topperdisplay", False),
        ):
            sec = sec_map.get(sec_cf)
            if not sec:
                continue
            items = {k.strip().casefold(): v.strip() for k, v in parser.items(sec)}
            val = items.get(key_cf, "")
            if not val:
                continue
            m = origin_re.search(val)
            if m:
                orig = (int(m.group(1)), int(m.group(2)))
                display_ids.setdefault(orig, val)
                if is_sv and scoreview_origin is None:
                    scoreview_origin = orig
        if scoreview_origin is not None or display_ids:
            break
    return scoreview_origin, display_ids


def load_dmddevice_overrides(
    vpinmame_dir: Path,
) -> tuple[DmdDeviceOverride | None, dict[str, DmdDeviceOverride]]:
    """Parse ``VPinMAME/DmdDevice.ini`` into global ``[virtualdmd]`` + structured per-ROM overrides."""

    ini_path = _find_child_ci(vpinmame_dir, "DmdDevice.ini", want_dir=False)
    if ini_path is None:
        return None, {}
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(read_text(ini_path))
    except (OSError, configparser.Error):
        return None, {}

    sec_map = {s.strip().casefold(): s for s in parser.sections()}
    global_override: DmdDeviceOverride | None = None
    if "virtualdmd" in sec_map:
        g_items = {
            k.strip().casefold(): v.strip()
            for k, v in parser.items(sec_map["virtualdmd"])
            if v.strip()
        }
        g_en_raw = g_items.get("enabled", "").casefold()
        g_en = False if g_en_raw in {"false", "0", "no"} else (True if g_en_raw in {"true", "1", "yes"} else None)
        global_override = DmdDeviceOverride(
            section=sec_map["virtualdmd"],
            summary="global [virtualdmd]",
            enabled=g_en,
            left=_parse_ini_int(g_items.get("left")),
            top=_parse_ini_int(g_items.get("top")),
            width=_parse_ini_int(g_items.get("width")),
            height=_parse_ini_int(g_items.get("height")),
        )
    elif "global" in sec_map:
        g_items = {
            k.strip().casefold(): v.strip()
            for k, v in parser.items(sec_map["global"])
            if v.strip()
        }
        g_en_raw = g_items.get("virtualdmd enabled", "").casefold()
        g_en = False if g_en_raw in {"false", "0", "no"} else (True if g_en_raw in {"true", "1", "yes"} else None)
        global_override = DmdDeviceOverride(
            section=sec_map["global"],
            summary="global [global]",
            enabled=g_en,
            left=_parse_ini_int(g_items.get("virtualdmd left")),
            top=_parse_ini_int(g_items.get("virtualdmd top")),
            width=_parse_ini_int(g_items.get("virtualdmd width")),
            height=_parse_ini_int(g_items.get("virtualdmd height")),
        )

    known_geom_keys = {
        "virtualdmd enabled",
        "virtualdmd left",
        "virtualdmd top",
        "virtualdmd width",
        "virtualdmd height",
    }
    overrides: dict[str, DmdDeviceOverride] = {}
    for section in parser.sections():
        key = section.strip().casefold()
        if not key or key in DMDDEVICE_GLOBAL_SECTIONS:
            continue
        items = {k.strip().casefold(): v.strip() for k, v in parser.items(section) if v.strip()}
        if not items:
            continue
        notes: list[str] = []
        enabled_val = items.get("virtualdmd enabled", "").casefold()
        enabled: bool | None = None
        if enabled_val in {"false", "0", "no"}:
            enabled = False
            notes.append("virtualdmd disabled")
        elif enabled_val in {"true", "1", "yes"}:
            enabled = True
        left = _parse_ini_int(items.get("virtualdmd left"))
        top = _parse_ini_int(items.get("virtualdmd top"))
        width = _parse_ini_int(items.get("virtualdmd width"))
        height = _parse_ini_int(items.get("virtualdmd height"))
        geom_parts: list[str] = []
        if "virtualdmd left" in items or "virtualdmd top" in items:
            geom_parts.append(
                f"pos={items.get('virtualdmd left', '?')},{items.get('virtualdmd top', '?')}"
            )
        if "virtualdmd width" in items or "virtualdmd height" in items:
            geom_parts.append(
                f"size={items.get('virtualdmd width', '?')}x{items.get('virtualdmd height', '?')}"
            )
        if geom_parts:
            notes.append("custom virtualdmd " + " ".join(geom_parts))
        if not notes:
            notes.append(", ".join(sorted(items)[:3]))
        has_other = any(k not in known_geom_keys for k in items)
        overrides[key] = DmdDeviceOverride(
            section=section.strip(),
            summary="; ".join(notes),
            enabled=enabled,
            left=left,
            top=top,
            width=width,
            height=height,
            has_other_keys=has_other,
        )
    return global_override, overrides


def load_dmddevice_settings(vpinmame_dir: Path) -> dict[str, str]:
    """Parse ``VPinMAME/DmdDevice.ini`` for per-ROM ``virtualdmd`` / display overrides.

    Returns ``{casefolded_rom: concise_summary}``.
    """

    _global, overrides = load_dmddevice_overrides(vpinmame_dir)
    return {key: ov.summary for key, ov in overrides.items()}


def load_dmddevice_global_geometry(vpinmame_dir: Path) -> str | None:
    """Read global ``[virtualdmd]`` (or ``[global]``) position/size from ``DmdDevice.ini``."""

    global_ov, _overrides = load_dmddevice_overrides(vpinmame_dir)
    if global_ov is None:
        return None
    parts: list[str] = []
    if global_ov.left is not None or global_ov.top is not None:
        lx = str(global_ov.left) if global_ov.left is not None else "?"
        ty = str(global_ov.top) if global_ov.top is not None else "?"
        parts.append(f"X={lx}, Y={ty}")
    if global_ov.width is not None or global_ov.height is not None:
        w = str(global_ov.width) if global_ov.width is not None else "?"
        h = str(global_ov.height) if global_ov.height is not None else "?"
        parts.append(f"Size={w}x{h}")
    return ", ".join(parts) if parts else None


def _find_containing_monitor(
    monitors: Sequence[DisplayMonitor],
    left: int,
    top: int,
    width: int | None,
    height: int | None,
) -> DisplayMonitor | None:
    cx = left + (width // 2 if width and width > 0 else 0)
    cy = top + (height // 2 if height and height > 0 else 0)
    for mon in monitors:
        if mon.left <= cx < mon.left + mon.width and mon.top <= cy < mon.top + mon.height:
            return mon
    for mon in monitors:
        if mon.left <= left < mon.left + mon.width and mon.top <= top < mon.top + mon.height:
            return mon
    return None


@dataclass(frozen=True)
class B2sInspectResult:
    """Single-pass structural summary of a ``.directb2s`` file for 3-screen ScoreView decisions."""

    has_dmd_image: bool = False
    has_dmd_elements: bool = False
    has_dmd_scores: bool = False
    has_sv_overlay: bool = False
    has_bg_scores: bool = False
    duplicate_bg_dmd_image: bool = False
    dmd_type: int | None = None  # <DMDType Value="0..4" /> (0=NotDefined, 1=NoB2SDMD, 2=2ndMon, 3=3rdMon, 4=DiffMon)

    @property
    def is_duplicate_bg_dmd(self) -> bool:
        """True when ``<DMDImage>`` is non-empty but NOT an active 3rd-screen B2S DMD.

        Matches either:
        - ``<DMDType Value="0" />`` (NotDefined) or ``<DMDType Value="1" />`` (NoB2SDMD) with zero
          ``Parent="DMD"`` elements (e.g., *Aerosmith (Original 2019)*, where an earlier draft of
          the Backglass was left in ``<DMDImage>`` while B2S DMD is disabled), OR
        - ``<DMDImage>`` byte-for-byte identical to ``<BackglassImage>`` with zero ``Parent="DMD"`` elements.
        """
        if not self.has_dmd_image or self.has_dmd_elements:
            return False
        if self.dmd_type in {0, 1}:
            return True
        return bool(self.duplicate_bg_dmd_image)

    @property
    def has_backglass_only_scores(self) -> bool:
        """True when B2S renders ``<Score Parent="Backglass">`` digits and has no ``Parent="DMD"`` scores."""
        return bool(self.has_bg_scores and not self.has_dmd_scores)


def directb2s_inspect(path: Path) -> B2sInspectResult:
    """Stream-inspect a ``.directb2s`` for DMD art, B2S scores, DMDType, overlays, and unused/duplicate ``<DMDImage>``."""

    if not path.is_file():
        return B2sInspectResult()
    dmd_type_re = re.compile(rb'<DMDType\b[^>]*\bValue\s*=\s*["\'](\d+)["\']')
    bg_img_re = re.compile(rb'<BackglassImage\b[^>]*\bValue\s*=\s*"')
    dmd_img_re = re.compile(rb'<DMDImage\b[^>]*\bValue\s*=\s*"')
    dmd_score_re = re.compile(rb'<Score\b[^>]*\bParent\s*=\s*["\']DMD["\']')
    bg_score_re = re.compile(rb'<Score\b[^>]*\bParent\s*=\s*["\']Backglass["\']')
    sv_overlay_re = re.compile(rb'<DMD\b[^>]*\bTarget\s*=\s*["\']ScoreView["\']')
    b64_ws_re = re.compile(rb"&#x[0-9A-Fa-f]+;|\s+")
    chunk_size = 262144
    overlap = 512
    sample_raw_len = 2048
    prefix_cmp_len = 1024
    tail = b""

    dmd_type: int | None = None
    bg_prefix: bytes | None = None
    dmd_prefix: bytes | None = None
    has_dmd_image = False
    has_dmd_elements = False
    has_dmd_scores = False
    has_sv_overlay = False
    has_bg_scores = False

    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                buf = tail + chunk
                if dmd_type is None and b"<DMDType" in buf:
                    m_dt = dmd_type_re.search(buf)
                    if m_dt is not None:
                        try:
                            dmd_type = int(m_dt.group(1))
                        except ValueError:
                            dmd_type = None
                if not has_dmd_elements and (b'Parent="DMD"' in buf or b"Parent='DMD'" in buf):
                    has_dmd_elements = True
                if not has_dmd_scores and b"<Score" in buf and dmd_score_re.search(buf):
                    has_dmd_scores = True
                    has_dmd_elements = True
                if not has_bg_scores and b"<Score" in buf and bg_score_re.search(buf):
                    has_bg_scores = True
                if not has_sv_overlay and b"ScoreView" in buf and sv_overlay_re.search(buf):
                    has_sv_overlay = True
                if bg_prefix is None and b"<BackglassImage" in buf:
                    m_bg = bg_img_re.search(buf)
                    if m_bg is not None:
                        if m_bg.end() + sample_raw_len > len(buf):
                            extra = fh.read(sample_raw_len)
                            if extra:
                                buf += extra
                        sample = buf[m_bg.end() : m_bg.end() + sample_raw_len]
                        end_q = sample.find(b'"')
                        if end_q != -1:
                            sample = sample[:end_q]
                        bg_prefix = b64_ws_re.sub(b"", sample)[:prefix_cmp_len]
                if dmd_prefix is None and b"<DMDImage" in buf:
                    m_dmd = dmd_img_re.search(buf)
                    if m_dmd is not None:
                        if m_dmd.end() + sample_raw_len > len(buf):
                            extra = fh.read(sample_raw_len)
                            if extra:
                                buf += extra
                        sample = buf[m_dmd.end() : m_dmd.end() + sample_raw_len]
                        end_q = sample.find(b'"')
                        if end_q != -1:
                            sample = sample[:end_q]
                        dmd_prefix = b64_ws_re.sub(b"", sample)[:prefix_cmp_len]
                        if dmd_prefix:
                            has_dmd_image = True
                tail = buf[-overlap:] if len(buf) > overlap else buf
    except OSError:
        return B2sInspectResult()

    if not has_sv_overlay and is_b2spro_path(path):
        displays_sidecar = b2spro_displays_xml_path(path)
        if displays_sidecar.is_file():
            try:
                if sv_overlay_re.search(displays_sidecar.read_bytes()):
                    has_sv_overlay = True
            except OSError:
                pass

    dup_bg_dmd = bool(
        bg_prefix
        and dmd_prefix
        and len(dmd_prefix) >= 16
        and bg_prefix == dmd_prefix
    )
    return B2sInspectResult(
        has_dmd_image=has_dmd_image,
        has_dmd_elements=has_dmd_elements,
        has_dmd_scores=has_dmd_scores,
        has_sv_overlay=has_sv_overlay,
        has_bg_scores=has_bg_scores,
        duplicate_bg_dmd_image=dup_bg_dmd,
        dmd_type=dmd_type,
    )


def directb2s_dmd_info(path: Path) -> tuple[bool, bool]:
    """Inspect a ``.directb2s`` file for 3rd-screen DMD art and self-contained B2S scores/overlays.

    Returns ``(has_dmd, self_contained)``:
    - ``has_dmd``: True when ``<DMDImage Value="...">`` is non-empty (and is not a bogus duplicate of
      ``<BackglassImage>`` with zero ``Parent="DMD"`` elements) or ``Parent="DMD"`` bulbs exist.
    - ``self_contained``: True when ``<Score ... Parent="DMD">`` digits (Type A: Taxi/FunHouse/BK2K)
      or a VPX 10.9 ``<DMD ... Target="ScoreView">`` overlay are embedded in the ``.directb2s``.
      Type B ``.directb2s`` files (speaker-panel frames with ``has_dmd=True`` and ``self_contained=False``,
      like Fish Tales or Big Bang Bar) expect PinMAME's DMD on top and receive a ``<DMD Target="ScoreView">``
      overlay when full-frame.
    """

    insp = directb2s_inspect(path)
    if insp.is_duplicate_bg_dmd:
        return False, False
    has_dmd = bool(insp.has_dmd_image or insp.has_dmd_elements or insp.has_dmd_scores or insp.has_sv_overlay)
    self_contained = bool(insp.has_dmd_scores or insp.has_sv_overlay)
    return has_dmd, self_contained


def directb2s_has_dmd(path: Path) -> bool:
    """Return True if a ``.directb2s`` file defines a 3rd-screen DMD image or DMD illuminations."""

    return directb2s_dmd_info(path)[0]


def detect_table_colorization(table_dir: Path) -> str:
    """Return ``'serum'``, ``'vni'``, or ``''`` if ``table_dir`` contains a ROM colorization."""

    if not table_dir.is_dir():
        return ""
    serum_root = _find_child_ci(table_dir, "serum", want_dir=True)
    if serum_root is not None:
        try:
            dirs = [serum_root] + [p for p in serum_root.iterdir() if p.is_dir()]
            for d in dirs:
                for p in d.iterdir():
                    if p.is_file() and p.suffix.casefold() in SERUM_EXT:
                        return "serum"
        except OSError:
            pass
    vni_root = _find_child_ci(table_dir, "vni", want_dir=True)
    if vni_root is not None:
        vni_exts = VNI_EXT | {".fsq"}
        try:
            dirs = [vni_root] + [p for p in vni_root.iterdir() if p.is_dir()]
            for d in dirs:
                for p in d.iterdir():
                    if p.is_file() and p.suffix.casefold() in vni_exts:
                        return "vni"
        except OSError:
            pass
    return ""


def _parse_image_header_size(raw: bytes) -> tuple[int, int] | None:
    """Parse ``(width, height)`` from raw PNG, BMP, or JPEG header bytes."""

    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", raw[16:24])
        return (w, h) if w > 0 and h > 0 else None
    if len(raw) >= 26 and raw[:2] == b"BM":
        w, h = struct.unpack("<ii", raw[18:26])
        h = abs(h)
        return (w, h) if w > 0 and h > 0 else None
    if len(raw) >= 4 and raw[:2] == b"\xff\xd8":
        i = 2
        n = len(raw)
        while i + 4 <= n:
            if raw[i] != 0xFF:
                i += 1
                continue
            while i < n and raw[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = raw[i]
            i += 1
            if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", raw[i : i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                if seg_len >= 7:
                    h, w = struct.unpack(">HH", raw[i + 3 : i + 7])
                    return (w, h) if w > 0 and h > 0 else None
                break
            i += seg_len
    return None


def directb2s_dmd_image_size(path: Path) -> tuple[int, int] | None:
    """Return ``(width, height)`` of a ``.directb2s`` embedded ``<DMDImage>`` without decoding the full image."""

    if not path.is_file():
        return None
    val_re = re.compile(rb'<DMDImage\b[^>]*\bValue\s*=\s*"')
    chunk_size = 262144
    overlap = 512
    tail = b""
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                buf = tail + chunk
                if b"<DMDImage" in buf:
                    m = val_re.search(buf)
                    if m is not None:
                        sample = buf[m.end() : m.end() + 24576]
                        if len(sample) < 24576:
                            sample += fh.read(24576 - len(sample))
                        end_q = sample.find(b'"')
                        if end_q != -1:
                            sample = sample[:end_q]
                        b64 = re.sub(rb"&#x[0-9A-Fa-f]+;|\s+", b"", sample)
                        b64 = b64[: (len(b64) // 4) * 4]
                        if not b64:
                            return None
                        try:
                            raw = base64.b64decode(b64, validate=False)
                        except Exception:
                            return None
                        return _parse_image_header_size(raw)
                tail = buf[-overlap:] if len(buf) > overlap else buf
    except OSError:
        return None
    return None


def _sniff_image_mime(raw: bytes) -> str:
    """Return an HTTP image MIME type from raw file magic bytes."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"BM"):
        return "image/bmp"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def extract_directb2s_dmd_image(
    path: Path, *, max_bytes: int = 25 * 1024 * 1024
) -> tuple[bytes, str] | None:
    """Stream-extract and Base64-decode ``<DMDImage Value="..."/>`` from a ``.directb2s`` file.

    Returns ``(raw_image_bytes, mime_type)`` or ``None`` if absent/invalid.
    """

    if not path.is_file():
        return None
    val_re = re.compile(rb'<DMDImage\b[^>]*\bValue="')
    chunk_size = 262144
    overlap = 512
    tail = b""
    max_b64_bytes = int(max_bytes * 1.45) + 4096
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                buf = tail + chunk
                if b"<DMDImage" in buf:
                    m = val_re.search(buf)
                    if m is not None:
                        parts: list[bytes] = []
                        total_len = 0
                        rest = buf[m.end() :]
                        end_q = rest.find(b'"')
                        if end_q != -1:
                            parts.append(rest[:end_q])
                        else:
                            parts.append(rest)
                            total_len += len(rest)
                            while total_len < max_b64_bytes:
                                more = fh.read(chunk_size)
                                if not more:
                                    break
                                q = more.find(b'"')
                                if q != -1:
                                    parts.append(more[:q])
                                    break
                                parts.append(more)
                                total_len += len(more)
                            else:
                                return None
                        b64_raw = b"".join(parts)
                        b64 = re.sub(rb"&#x[0-9A-Fa-f]+;|\s+", b"", b64_raw)
                        if not b64:
                            return None
                        # Pad base64 length if truncated without '='
                        rem = len(b64) % 4
                        if rem:
                            b64 += b"=" * (4 - rem)
                        try:
                            raw = base64.b64decode(b64, validate=False)
                        except Exception:
                            return None
                        if not raw or len(raw) > max_bytes:
                            return None
                        mime = _sniff_image_mime(raw)
                        if not mime.startswith("image/"):
                            return None
                        return raw, mime
                tail = buf[-overlap:] if len(buf) > overlap else buf
    except OSError:
        return None
    return None


def render_b2s_dmd_overlay_xml(
    canvas_size: tuple[int, int],
    cutout: tuple[int, int, int, int],
    dmd_img_size: tuple[int, int],
) -> tuple[bytes, tuple[int, int, int, int], str]:
    """Build VPX 10.9 ``<Displays><DMD Target="ScoreView" .../></Displays>`` XML in ``<DMDImage>`` pixel space."""

    cw, ch = max(1, int(canvas_size[0])), max(1, int(canvas_size[1]))
    cx, cy, dw, dh = cutout
    iw, ih = max(1, int(dmd_img_size[0])), max(1, int(dmd_img_size[1]))
    sx = iw / cw
    sy = ih / ch
    bx = max(0, int(round(cx * sx)))
    by = max(0, int(round(cy * sy)))
    bw = max(1, min(iw - bx, int(round(dw * sx))))
    bh = max(1, min(ih - by, int(round(dh * sy))))
    aspect = dw / max(1, dh)
    if aspect > 5.5:
        dots = "128,16"
    elif aspect < 3.0:
        dots = "192,64"
    else:
        dots = "128,32"
    snippet = (
        "  <Displays>\r\n"
        f'    <DMD Target="ScoreView" X="{bx}" Y="{by}" W="{bw}" H="{bh}" Style="Neon Plasma" Dots="{dots}"/>\r\n'
        "  </Displays>"
    ).encode("utf-8")
    return snippet, (bx, by, bw, bh), dots


def _tail_bytes_has_overlay(data: bytes, expected_snippet: bytes | None = None) -> bool:
    if expected_snippet is not None:
        norm_data = re.sub(rb"\r\n?", b"\n", data)
        norm_exp = re.sub(rb"\r\n?", b"\n", expected_snippet).strip()
        return norm_exp in norm_data
    return bool(re.search(rb'<DMD\b[^>]*\bTarget\s*=\s*["\']ScoreView["\']', data))


def _directb2s_tail_has_overlay(path: Path, expected_snippet: bytes | None = None) -> bool:
    """Fast check for whether a migrated ``.directb2s`` or ``.B2SPro`` already has a ScoreView ``<DMD>`` overlay."""

    if is_b2spro_path(path):
        displays_sidecar = b2spro_displays_xml_path(path)
        if displays_sidecar.is_file():
            try:
                if _tail_bytes_has_overlay(displays_sidecar.read_bytes(), expected_snippet):
                    return True
            except OSError:
                pass
    if not path.is_file():
        return False
    try:
        sz = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, sz - 8192))
            tail = fh.read()
    except OSError:
        return False
    return _tail_bytes_has_overlay(tail, expected_snippet)


def patch_directb2s_scoreview_overlay(dest: Path, overlay_xml: bytes) -> None:
    """Atomically write ``overlay_xml`` into ``dest`` (or ``<dest>.displays.xml`` for ``.B2SPro``)."""

    if not dest.is_file():
        raise FileNotFoundError(f"missing .directb2s file to patch: {dest}")
    if is_b2spro_path(dest):
        sidecar = b2spro_displays_xml_path(dest)
        _atomic_write_bytes(sidecar, render_b2spro_displays_xml(overlay_xml))
        return
    sz = dest.stat().st_size
    tail_len = min(sz, 16384)
    with dest.open("rb") as fh:
        fh.seek(sz - tail_len)
        tail = fh.read()
    end_match = re.search(rb"</[A-Za-z0-9_]+>\s*$", tail)
    if end_match is None:
        raise ValueError(f"cannot locate closing XML tag in {dest.name}")
    closing_tag = tail[end_match.start() :]
    prefix_tail = tail[: end_match.start()]
    # Replace an existing <Displays>...</Displays> block at the tail if updating coordinates
    disp_match = re.search(rb"\r?\n?[ \t]*<Displays\b[^>]*>.*?</Displays>\s*$", prefix_tail, re.S)
    if disp_match is not None:
        cut_in_tail = disp_match.start()
    else:
        cut_in_tail = end_match.start()
    copy_until = (sz - tail_len) + cut_in_tail

    tmp = _temp_sibling_path(dest)
    try:
        with dest.open("rb") as src_fh, tmp.open("wb") as out_fh:
            remaining = copy_until
            while remaining > 0:
                chunk = src_fh.read(min(262144, remaining))
                if not chunk:
                    break
                out_fh.write(chunk)
                remaining -= len(chunk)
            out_fh.write(b"\r\n")
            out_fh.write(overlay_xml)
            out_fh.write(b"\r\n")
            out_fh.write(closing_tag)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


B2S_OVERLAY_SIDECAR_SUFFIX = ".b2s-overlay.json"


def render_b2s_overlay_sidecar_json(
    canvas_size: tuple[int, int],
    cutout: tuple[int, int, int, int],
    dmd_img_size: tuple[int, int],
    dots: str,
    overlay_xml: bytes,
) -> bytes:
    """Serialize a lightweight sidecar describing a migrator-embedded B2S ScoreView DMD overlay."""

    payload = {
        "canvas": [int(canvas_size[0]), int(canvas_size[1])],
        "cutout": [int(cutout[0]), int(cutout[1]), int(cutout[2]), int(cutout[3])],
        "dmd_img_size": [int(dmd_img_size[0]), int(dmd_img_size[1])],
        "dots": str(dots),
        "overlay_xml": overlay_xml.decode("utf-8"),
    }
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def strip_directb2s_scoreview_overlay(dest: Path, expected_xml: bytes | None = None) -> bool:
    """Remove a migrator-embedded ``<Displays>`` block from ``dest`` (or its ``.B2SPro.displays.xml`` sidecar).

    When ``expected_xml`` is supplied, only strips the block if it matches ``expected_xml``
    (ignoring CRLF/LF differences) so author-supplied or hand-edited overlays are never touched.
    """

    if is_b2spro_path(dest):
        sidecar = b2spro_displays_xml_path(dest)
        if not sidecar.is_file():
            return False
        if expected_xml is not None:
            try:
                raw = sidecar.read_bytes()
            except OSError:
                return False
            disp_m = re.search(rb"<Displays\b[^>]*>.*?</Displays>", raw, re.S)
            if disp_m is None:
                return False
            norm_found = re.sub(rb"\r\n?", b"\n", disp_m.group(0)).strip()
            norm_exp = re.sub(rb"\r\n?", b"\n", expected_xml).strip()
            if norm_found != norm_exp:
                return False
        sidecar.unlink(missing_ok=True)
        return True

    if not dest.is_file():
        return False
    sz = dest.stat().st_size
    tail_len = min(sz, 16384)
    with dest.open("rb") as fh:
        fh.seek(sz - tail_len)
        tail = fh.read()
    end_match = re.search(rb"</[A-Za-z0-9_]+>\s*$", tail)
    if end_match is None:
        return False
    closing_tag = tail[end_match.start() :]
    prefix_tail = tail[: end_match.start()]
    disp_match = re.search(rb"(\r*\n)([ \t]*<Displays\b[^>]*>.*?</Displays>)(\r*\n)[ \t]*$", prefix_tail, re.S)
    if disp_match is None:
        return False
    matched_block = disp_match.group(2)
    if expected_xml is not None:
        norm_found = re.sub(rb"\r\n?", b"\n", matched_block).strip()
        norm_exp = re.sub(rb"\r\n?", b"\n", expected_xml).strip()
        if norm_found != norm_exp:
            return False
    copy_until = (sz - tail_len) + disp_match.start()
    newline_before_close = disp_match.group(3)
    tmp = _temp_sibling_path(dest)
    try:
        with dest.open("rb") as src_fh, tmp.open("wb") as out_fh:
            remaining = copy_until
            while remaining > 0:
                chunk = src_fh.read(min(262144, remaining))
                if not chunk:
                    break
                out_fh.write(chunk)
                remaining -= len(chunk)
            if not (copy_until >= 1 and prefix_tail[: disp_match.start()].endswith((b"\n", b"\r"))):
                out_fh.write(newline_before_close)
            out_fh.write(closing_tag)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return True


def manage_b2s_overlays(
    dest_tables: Path,
    action: str,
    *,
    only: Sequence[str] = (),
    dry_run: bool = False,
) -> dict[str, Any]:
    """Re-apply or cleanly remove migrator-embedded B2S ScoreView overlays using ``*.b2s-overlay.json`` sidecars."""

    if action not in {"reapply", "remove"}:
        raise ValueError(f"Unsupported b2s overlay action: {action!r}")
    wanted = {s.casefold() for s in only if s.strip()}
    counts = {
        "applied": 0,
        "removed": 0,
        "already_present": 0,
        "skipped": 0,
        "errors": 0,
    }
    details: list[str] = []
    if not dest_tables.is_dir():
        return {"counts": counts, "details": details}

    for folder in sorted(dest_tables.iterdir(), key=lambda p: p.name.casefold()):
        if not folder.is_dir():
            continue
        if wanted and folder.name.casefold() not in wanted:
            continue
        sidecars = sorted(
            (p for p in folder.iterdir() if p.is_file() and p.name.casefold().endswith(B2S_OVERLAY_SIDECAR_SUFFIX)),
            key=lambda p: p.name.casefold(),
        )
        for sidecar in sidecars:
            stem = sidecar.name[: -len(B2S_OVERLAY_SIDECAR_SUFFIX)]
            b2s_path = (
                _find_child_ci(folder, f"{stem}.b2spro", want_dir=False)
                or _find_child_ci(folder, f"{stem}.directb2s", want_dir=False)
            )
            if b2s_path is None:
                counts["skipped"] += 1
                details.append(f"[SKIP] {stem}: no {stem}.b2spro or {stem}.directb2s found")
                continue
            target_desc = (
                f"{b2spro_displays_xml_path(b2s_path).name} (for {b2s_path.name})"
                if is_b2spro_path(b2s_path)
                else b2s_path.name
            )
            try:
                meta = json.loads(read_text(sidecar))
            except (OSError, ValueError) as exc:
                counts["errors"] += 1
                details.append(f"[ERR] {stem}: invalid sidecar {sidecar.name} ({exc})")
                continue

            if action == "reapply":
                if _directb2s_tail_has_overlay(b2s_path):
                    counts["already_present"] += 1
                    details.append(f"[OK] {stem}: {target_desc} already has a ScoreView <DMD> overlay")
                    continue
                canvas_raw = meta.get("canvas")
                cutout_raw = meta.get("cutout")
                if not (isinstance(canvas_raw, list) and len(canvas_raw) == 2 and isinstance(cutout_raw, list) and len(cutout_raw) == 4):
                    counts["errors"] += 1
                    details.append(f"[ERR] {stem}: sidecar missing canvas/cutout coordinates")
                    continue
                img_size = directb2s_dmd_image_size(b2s_path)
                if img_size is None or img_size[0] < 400 or img_size[1] < 200 or (img_size[0] / img_size[1]) > 3.0:
                    counts["skipped"] += 1
                    details.append(f"[SKIP] {stem}: {b2s_path.name} does not have a full-frame <DMDImage>")
                    continue
                new_xml, (bx, by, bw, bh), dots = render_b2s_dmd_overlay_xml(
                    (int(canvas_raw[0]), int(canvas_raw[1])),
                    (int(cutout_raw[0]), int(cutout_raw[1]), int(cutout_raw[2]), int(cutout_raw[3])),
                    img_size,
                )
                if not dry_run:
                    try:
                        patch_directb2s_scoreview_overlay(b2s_path, new_xml)
                        new_sidecar = render_b2s_overlay_sidecar_json(
                            (int(canvas_raw[0]), int(canvas_raw[1])),
                            (int(cutout_raw[0]), int(cutout_raw[1]), int(cutout_raw[2]), int(cutout_raw[3])),
                            img_size,
                            dots,
                            new_xml,
                        )
                        _atomic_write_bytes(sidecar, new_sidecar)
                    except (OSError, ValueError) as exc:
                        counts["errors"] += 1
                        details.append(f"[ERR] {stem}: failed to patch {target_desc} ({exc})")
                        continue
                counts["applied"] += 1
                prefix = "would write" if (dry_run and is_b2spro_path(b2s_path)) else ("would embed" if dry_run else ("wrote" if is_b2spro_path(b2s_path) else "embedded"))
                details.append(
                    f"[APPLY] {stem}: {prefix} <DMD Target=\"ScoreView\"> ({bx},{by} {bw}x{bh}) into {target_desc} ({img_size[0]}x{img_size[1]})"
                )
            else:
                ov_xml_str = str(meta.get("overlay_xml") or "")
                if not ov_xml_str:
                    counts["skipped"] += 1
                    details.append(f"[SKIP] {stem}: sidecar missing overlay_xml")
                    continue
                ov_bytes = ov_xml_str.encode("utf-8")
                has_exact = _directb2s_tail_has_overlay(b2s_path, expected_snippet=ov_bytes)
                if not has_exact:
                    counts["skipped"] += 1
                    details.append(
                        f"[SKIP] {stem}: {target_desc} does not contain the recorded migrator overlay (left untouched)"
                    )
                    continue
                if not dry_run:
                    try:
                        stripped = strip_directb2s_scoreview_overlay(b2s_path, expected_xml=ov_bytes)
                        if stripped:
                            sidecar.unlink(missing_ok=True)
                    except OSError as exc:
                        counts["errors"] += 1
                        details.append(f"[ERR] {stem}: failed to strip overlay from {target_desc} ({exc})")
                        continue
                counts["removed"] += 1
                prefix = "would remove" if dry_run else "removed"
                details.append(f"[REMOVE] {stem}: {prefix} embedded overlay from {target_desc} and {sidecar.name}")
    return {"counts": counts, "details": details}


def find_ffmpeg(
    *,
    pup_root: Path | None = None,
    media_root: Path | None = None,
    vpx_root: Path | None = None,
    scan_root: Path | None = None,
    script_dir: Path | None = None,
) -> str | None:
    """Locate ``ffmpeg`` (bundled ``tools/ffmpeg.exe``, PATH, or ``PinUPSystem/Recordings/ffmpeg.exe``)."""

    base_dir = script_dir or Path(__file__).resolve().parent.parent
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    for local_dir in (base_dir / "tools", base_dir):
        try:
            if local_dir.is_dir():
                found = _find_child_ci(local_dir, exe_name, want_dir=False)
                if found is not None:
                    return str(found)
        except OSError:
            pass
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path
    if sys.platform != "win32":
        return None
    candidate_dirs: list[Path] = []
    if pup_root is not None:
        candidate_dirs.extend([pup_root.parent / "Recordings", pup_root.parent])
    if media_root is not None:
        candidate_dirs.extend([media_root.parent.parent / "Recordings", media_root.parent.parent])
    if scan_root is not None:
        candidate_dirs.extend([scan_root / "PinUPSystem" / "Recordings", scan_root / "PinUPSystem"])
    if vpx_root is not None:
        candidate_dirs.extend(
            [vpx_root.parent / "PinUPSystem" / "Recordings", vpx_root.parent.parent / "PinUPSystem" / "Recordings"]
        )
    candidate_dirs.extend([Path(r"C:\PinUPSystem\Recordings"), Path(r"C:\vPinball\PinUPSystem\Recordings")])
    seen: set[str] = set()
    for folder in candidate_dirs:
        key = str(folder).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            if not folder.is_dir():
                continue
        except OSError:
            continue
        found = _find_child_ci(folder, "ffmpeg.exe", want_dir=False)
        if found is not None:
            return str(found)
    return None


def extract_video_frame(ffmpeg_bin: str, video_path: Path, dest_png: Path) -> None:
    """Extract a single PNG frame from ``video_path`` into ``dest_png`` using ``ffmpeg``."""

    dest_png.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_sibling_path(dest_png, ".png")
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
        "timeout": 30,
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    last_err = ""
    try:
        for seek in ("2", "0"):
            tmp.unlink(missing_ok=True)
            cmd = [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                seek,
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                str(tmp),
            ]
            proc = subprocess.run(cmd, **kwargs)
            if proc.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                os.replace(tmp, dest_png)
                return
            last_err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise OSError(f"ffmpeg could not extract frame from {video_path.name}: {last_err or 'no frame produced'}")
    except subprocess.SubprocessError as exc:
        tmp.unlink(missing_ok=True)
        raise OSError(f"ffmpeg failed on {video_path.name}: {exc}") from exc
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def extract_video_frame_bytes(ffmpeg_bin: str, video_path: Path) -> bytes | None:
    """Extract a single PNG frame from ``video_path`` in memory via ``ffmpeg`` (no temp files)."""

    if not ffmpeg_bin or not video_path.is_file():
        return None
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": 20,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        for seek in ("1", "0"):
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                seek,
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ]
            proc = subprocess.run(cmd, **kwargs)
            if proc.returncode == 0 and proc.stdout and proc.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
                return proc.stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def resolve_default_dmd_cutout(
    default_dmd_mon: DisplayMonitor | None,
    global_override: DmdDeviceOverride | None,
    pinup_dmd_rect: tuple[int, int, int, int] | None,
    dmd_origin: tuple[int, int] | None = None,
) -> tuple[int, int, int, int, int, int]:
    """Return ``(canvas_w, canvas_h, dmd_x, dmd_y, dmd_w, dmd_h)`` for FullDMD ``.nix`` layouts."""

    canvas_w = default_dmd_mon.width if (default_dmd_mon and default_dmd_mon.width > 0) else 1920
    canvas_h = default_dmd_mon.height if (default_dmd_mon and default_dmd_mon.height > 0) else 1080
    mon_x = default_dmd_mon.left if default_dmd_mon is not None else (dmd_origin[0] if dmd_origin else 0)
    mon_y = default_dmd_mon.top if default_dmd_mon is not None else (dmd_origin[1] if dmd_origin else 0)

    if (
        global_override is not None
        and global_override.left is not None
        and global_override.top is not None
        and global_override.width is not None
        and global_override.height is not None
        and global_override.width > 0
        and global_override.height > 0
    ):
        gx = global_override.left - mon_x
        gy = global_override.top - mon_y
        if 0 <= gx < canvas_w and 0 <= gy < canvas_h:
            gw = min(global_override.width, canvas_w - gx)
            gh = min(global_override.height, canvas_h - gy)
            if gw > 0 and gh > 0:
                return canvas_w, canvas_h, gx, gy, gw, gh

    if pinup_dmd_rect is not None:
        px, py, pw, ph = pinup_dmd_rect
        rx = px - mon_x
        ry = py - mon_y
        if 0 <= rx < canvas_w and 0 <= ry < canvas_h and (pw < canvas_w or ph < canvas_h):
            rw = min(pw, canvas_w - rx)
            rh = min(ph, canvas_h - ry)
            if rw > 0 and rh > 0:
                return canvas_w, canvas_h, rx, ry, rw, rh

    # Sensible default: centered 4:1 lower-half DMD strip on 16:9 FullDMD
    dw = max(64, int(round(canvas_w * 0.925)))
    dh = max(16, dw // 4)
    dx = max(0, (canvas_w - dw) // 2)
    dy = max(0, min(canvas_h - dh, int(round(canvas_h * 0.544))))
    return canvas_w, canvas_h, dx, dy, dw, dh


def _fit_aspect_rect(x: int, y: int, w: int, h: int, aspect_w: int, aspect_h: int) -> tuple[int, int, int, int]:
    """Fit an ``aspect_w : aspect_h`` rectangle centered inside ``(x, y, w, h)``."""

    if w <= 0 or h <= 0 or aspect_w <= 0 or aspect_h <= 0:
        return x, y, max(1, w), max(1, h)
    if w * aspect_h > h * aspect_w:
        fit_h = h
        fit_w = max(1, int(round(h * aspect_w / aspect_h)))
    else:
        fit_w = w
        fit_h = max(1, int(round(w * aspect_h / aspect_w)))
    fit_x = x + (w - fit_w) // 2
    fit_y = y + (h - fit_h) // 2
    return fit_x, fit_y, fit_w, fit_h


PUP_KEEP_DISPLAY_TO_MEDIA = {
    "5": "menu",      # PinUP Popper Apron / FullDMD screen (KeepDisplays=5)
    "9": "other2",
    "8": "other1",
    "0": "topper",
}


def keep_displays_media_folders(game_keep: str, emu_keep: str) -> list[str] | None:
    """Resolve which Popper ``POPMedia`` folder(s) hold the in-game 3rd-screen background.

    - Returns ``[]`` when Popper explicitly sets ``NONE`` (table hides the background).
    - Returns ordered folder keys (e.g. ``['menu']`` for ``KeepDisplays=5``) when configured.
    - Returns ``None`` when no ``KeepDisplays`` setting was available (fallback to FullDMD/Menu).
    """

    raw = (game_keep or "").strip() or (emu_keep or "").strip()
    if not raw:
        return None
    if raw.upper() == "NONE":
        return []
    folders: list[str] = []
    for token in re.split(r"[\s,;]+", raw):
        t = token.strip().upper()
        if not t or t in {"2", "3", "4", "6", "7", "10"}:
            continue
        if t == "NONE":
            return []
        folder = PUP_KEEP_DISPLAY_TO_MEDIA.get(t)
        if folder and folder not in folders:
            folders.append(folder)
    return folders


def render_nix_layout(
    canvas_w: int,
    canvas_h: int,
    bg_rel_path: str,
    dmd_rect: tuple[int, int, int, int],
    *,
    table_stem: str = "",
    include_dmd: bool = True,
    include_picture: bool = True,
    bg_source: str = "table",
    exact_rect: bool = False,
) -> str:
    """Generate a VPX 10.9 Nixie ``.nix`` layout.

    - ``include_dmd=True, include_picture=True``: emits 128x32 (4:1), 128x16 (8:1), and 192x64 (3:1)
      ScoreView layouts with ``- Picture:`` + ``- DMD:`` so Nixie matches any live DMD resolution.
    - ``include_dmd=False, include_picture=True``: emits a single Picture-only ``- ScoreView`` layout
      (zero ``- DMD:`` element) for EM / No-DMD tables and centralized ``default-nodmd.nix``.
    - ``include_dmd=True, include_picture=False``: emits picture-less ``- DMD:`` layouts so an
      individual table can opt out of a centralized ``[Plugin.Nixie] LayoutFolder`` background.
    - ``exact_rect=True``: writes ``dmd_rect`` verbatim into every ``- DMD:`` block (used when the
      user explicitly positions/sizes a table's DMD, including 8:1 Data East or Free aspect ratios).
    """

    dx, dy, dw, dh = dmd_rect
    bg_posix = bg_rel_path.replace("\\", "/")
    if include_dmd and include_picture:
        kind_label = "Static FullDMD layout"
    elif not include_dmd:
        kind_label = "Picture-only ScoreView layout (No DMD)"
    else:
        kind_label = "Plain DMD layout (overrides global Nixie LayoutFolder)"
    header_title = (
        f"# {kind_label} for {table_stem} (generated by vpx109-migrator)\n"
        if table_stem
        else f"# {kind_label} (generated by vpx109-migrator)\n"
    )
    header = header_title + f"# bg-source: {bg_source or 'table'}\n"
    if include_dmd:
        header += f"# dmd-rect: {dx},{dy},{dw},{dh}\n"
    blocks: list[str] = [header]

    if not include_dmd:
        blocks.append(
            f"- ScoreView\n"
            f"\tWidth: {canvas_w}\n"
            f"\tHeight: {canvas_h}\n"
            f"\tFit: Contain\n"
            f"\n"
            f"\tVisuals:\n"
            f"\t\t- Picture:\n"
            f"\t\t\tRect: [0, 0, {canvas_w}, {canvas_h}]\n"
            f"\t\t\tImage: {bg_posix}\n"
        )
        return "\n".join(blocks)

    for sw, sh in ((128, 32), (128, 16), (192, 64)):
        if exact_rect:
            fx, fy, fw, fh = dx, dy, dw, dh
        else:
            fx, fy, fw, fh = _fit_aspect_rect(dx, dy, dw, dh, sw, sh)
        visuals = ""
        if include_picture and bg_posix:
            visuals += (
                f"\t\t- Picture:\n"
                f"\t\t\tRect: [0, 0, {canvas_w}, {canvas_h}]\n"
                f"\t\t\tImage: {bg_posix}\n"
            )
        visuals += (
            f"\t\t- DMD:\n"
            f"\t\t\tRect: [{fx}, {fy}, {fw}, {fh}]\n"
            f"\t\t\tStyle: Neon Plasma\n"
            f"\t\t\tSize: [{sw}, {sh}]\n"
        )
        blocks.append(
            f"- ScoreView\n"
            f"\tWidth: {canvas_w}\n"
            f"\tHeight: {canvas_h}\n"
            f"\tFit: Contain\n"
            f"\n"
            f"\tVisuals:\n"
            f"{visuals}"
        )
    return "\n".join(blocks)


def render_vpmu_nix_layout(*, table_stem: str = "") -> str:
    """Generate a universal multi-resolution VPX 10.9 Nixie ``.nix`` layout for VPMU tables."""

    header_lines = [
        "# Generated by vpx109-migrator (universal VPMU multi-resolution ScoreView layout)",
        "# bg-source: vpmu",
    ]
    if table_stem:
        header_lines.append(f"# table: {table_stem}")
    blocks: list[str] = ["\n".join(header_lines) + "\n"]
    for w, h, desc in VPMU_DISPLAY_RESOLUTIONS:
        blocks.append(
            f"# {desc} ({w}x{h})\n"
            f"- ScoreView\n"
            f"\tWidth: {w}\n"
            f"\tHeight: {h}\n"
            f"\tFit: Contain\n"
            f"\tVisuals:\n"
            f"\t\t- Screen:\n"
            f"\t\t\tRect: [0,0,{w},{h}]\n"
            f"\t\t\tStyle: LCD\n"
            f"\t\t\tSize: [{w}, {h}]\n"
            f"\t\t\tSrc: ctrl://VPMU/display?id=0\n"
        )
    return "\n".join(blocks)


DEFAULT_DMD_NIX_NAME = "default-dmd.nix"
DEFAULT_NODMD_NIX_NAME = "default-nodmd.nix"
DEFAULT_DMD_IMG_STEM = "default_dmd"
DEFAULT_NODMD_IMG_STEM = "default_nodmd"


@dataclass
class NixieDefaultsStatus:
    """Inspected state of a centralized VPX 10.9 ``[Plugin.Nixie] LayoutFolder``."""

    layout_folder: str = ""
    folder_exists: bool = False
    ini_configured: bool = False
    ini_matches: bool = False
    ini_layout_folder: str = ""
    has_dmd_default: bool = False
    has_nodmd_default: bool = False
    dmd_image_path: str = ""
    nodmd_image_path: str = ""
    dmd_rect: tuple[int, int, int, int] | None = None
    canvas_size: tuple[int, int] = (1920, 1080)
    has_builtin_non_dmd: bool = False
    builtin_source_dir: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "layout_folder": self.layout_folder,
            "folder_exists": self.folder_exists,
            "ini_configured": self.ini_configured,
            "ini_matches": self.ini_matches,
            "ini_layout_folder": self.ini_layout_folder,
            "has_dmd_default": self.has_dmd_default,
            "has_nodmd_default": self.has_nodmd_default,
            "dmd_image_path": self.dmd_image_path,
            "nodmd_image_path": self.nodmd_image_path,
            "dmd_rect": list(self.dmd_rect) if self.dmd_rect is not None else None,
            "canvas_size": list(self.canvas_size),
            "has_builtin_non_dmd": self.has_builtin_non_dmd,
            "builtin_source_dir": self.builtin_source_dir,
            "active_dmd": bool(self.has_dmd_default and self.ini_matches),
            "active_nodmd": bool(self.has_nodmd_default),
        }


@dataclass
class NixieDefaultsSyncResult:
    """Summary of creating or updating a centralized ``[Plugin.Nixie] LayoutFolder``."""

    layout_folder: Path
    written_files: list[Path] = field(default_factory=list)
    removed_files: list[Path] = field(default_factory=list)
    copied_builtins: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dmd_active: bool = False
    nodmd_active: bool = False
    nodmd_image_path: Path | None = None


def nix_relative_image_path(table_dir: Path, image_path: Path) -> str:
    """Return a forward-slash path from ``table_dir`` to a shared image (e.g. ``../../NixieLayouts/default_nodmd.png``)."""

    try:
        rel = os.path.relpath(str(image_path), str(table_dir))
        return rel.replace("\\", "/")
    except ValueError:
        return str(image_path).replace("\\", "/")


def _read_ini_layout_folder(vpx109_ini_path: Path | None) -> str:
    """Read ``[Plugin.Nixie] LayoutFolder`` from ``VPinballX.ini`` without importing diagnostics."""

    if vpx109_ini_path is None or not vpx109_ini_path.is_file():
        return ""
    try:
        in_nixie = False
        for raw in read_text(vpx109_ini_path).splitlines():
            line = raw.strip()
            if not line or line.startswith((";", "#")):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_nixie = line[1:-1].strip().casefold() == "plugin.nixie"
                continue
            if in_nixie and "=" in line:
                k, v = line.split("=", 1)
                if k.strip().casefold() == "layoutfolder":
                    return v.strip()
    except OSError:
        return ""
    return ""


def resolve_nixie_layout_folder(
    dest_tables: Path,
    *,
    explicit_folder: Path | str | None = None,
    vpx109_ini_path: Path | None = None,
) -> Path:
    """Resolve the centralized ``[Plugin.Nixie] LayoutFolder`` path.

    Priority: explicit override > existing ``[Plugin.Nixie] LayoutFolder`` in ``VPinballX.ini``
    > ``<dest_tables parent>/NixieLayouts``.
    """

    if explicit_folder is not None and str(explicit_folder).strip():
        return Path(str(explicit_folder).strip())
    existing_ini_val = _read_ini_layout_folder(vpx109_ini_path)
    if existing_ini_val:
        return Path(existing_ini_val)
    return dest_tables.parent / "NixieLayouts"


def _vpx109_install_roots(
    dest_tables: Path | None = None,
    *,
    vpx109_exe: Path | None = None,
) -> list[Path]:
    """Return deduplicated candidate VPX 10.9 installation root directories."""

    roots: list[Path] = []
    if vpx109_exe is not None:
        roots.append(vpx109_exe.parent if vpx109_exe.is_file() or vpx109_exe.suffix else vpx109_exe)
    if dest_tables is not None:
        roots.append(dest_tables.parent)
        if dest_tables.parent.parent != dest_tables.parent:
            roots.append(dest_tables.parent.parent)
    deduped: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root).casefold()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(root)
    return deduped


MIN_RECOMMENDED_B2SPRO_VERSION = (1, 9, 2)


def _find_b2spro_plugin_dir(
    dest_tables: Path | None = None,
    *,
    vpx109_exe: Path | None = None,
) -> Path | None:
    """Return ``<VPX 10.9 root>/plugins/b2spro`` directory if installed on disk."""

    for root in _vpx109_install_roots(dest_tables, vpx109_exe=vpx109_exe):
        try:
            if not root.is_dir():
                continue
            p_dir = _find_child_ci(root, "plugins", want_dir=True)
            if p_dir is None:
                continue
            b_dir = _find_child_ci(p_dir, "b2spro", want_dir=True)
            if b_dir is not None and b_dir.is_dir():
                return b_dir
        except OSError:
            continue
    return None


def detect_b2spro_plugin_installed(
    dest_tables: Path | None = None,
    *,
    vpx109_exe: Path | None = None,
) -> bool:
    """Return True when ``<VPX 10.9 root>/plugins/b2spro`` exists on disk."""

    return _find_b2spro_plugin_dir(dest_tables, vpx109_exe=vpx109_exe) is not None


def detect_b2spro_plugin_version(
    dest_tables: Path | None = None,
    *,
    vpx109_exe: Path | None = None,
) -> str:
    """Read ``version = "..."`` from ``<VPX 10.9 root>/plugins/b2spro/plugin.cfg`` (empty if missing)."""

    b_dir = _find_b2spro_plugin_dir(dest_tables, vpx109_exe=vpx109_exe)
    if b_dir is None:
        return ""
    cfg = _find_child_ci(b_dir, "plugin.cfg", want_dir=False)
    if cfg is None or not cfg.is_file():
        return ""
    try:
        vals = read_ini_values(cfg)
    except OSError:
        return ""
    for sec_name in ("configuration", ""):
        raw = vals.get(sec_name, {}).get("version", "")
        if raw:
            return raw.strip().strip('"').strip("'").strip()
    for sec_vals in vals.values():
        raw = sec_vals.get("version", "")
        if raw:
            return raw.strip().strip('"').strip("'").strip()
    return ""


def is_b2spro_version_outdated(version_str: str) -> bool:
    """Return True when ``version_str`` parses below ``MIN_RECOMMENDED_B2SPRO_VERSION`` (1.9.2)."""

    raw = (version_str or "").strip()
    if not raw:
        return False
    m = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", raw, re.IGNORECASE)
    if not m:
        return False
    parsed = (
        int(m.group(1)),
        int(m.group(2) or 0),
        int(m.group(3) or 0),
    )
    return parsed < MIN_RECOMMENDED_B2SPRO_VERSION


def read_ini_values(path: Path) -> dict[str, dict[str, str]]:
    """Read an INI file into ``{section_lower: {key_lower: raw_value}}`` without configparser quirks."""

    sections: dict[str, dict[str, str]] = {}
    cur = ""
    for raw in read_text(path).splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1].strip().casefold()
            sections.setdefault(cur, {})
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            sections.setdefault(cur, {})[k.strip().casefold()] = v.strip()
    return sections


def is_b2spro_enabled_in_ini(ini_path: Path | None) -> bool:
    """Return True when ``VPinballX.ini`` has ``[Plugin.B2SPro] Enable = 1``."""

    if ini_path is None or not ini_path.is_file():
        return False
    try:
        return read_ini_values(ini_path).get("plugin.b2spro", {}).get("enable") == "1"
    except OSError:
        return False


def find_vpx109_builtin_nixie_layouts(
    dest_tables: Path | None = None,
    *,
    vpx109_exe: Path | None = None,
) -> Path | None:
    """Locate VPX 10.9's built-in ``plugins/nixie/layouts`` directory when installed nearby."""

    for root in _vpx109_install_roots(dest_tables, vpx109_exe=vpx109_exe):
        try:
            if not root.is_dir():
                continue
            p_dir = _find_child_ci(root, "plugins", want_dir=True)
            if p_dir is None:
                continue
            n_dir = _find_child_ci(p_dir, "nixie", want_dir=True)
            if n_dir is None:
                continue
            l_dir = _find_child_ci(n_dir, "layouts", want_dir=True)
            if l_dir is not None and l_dir.is_dir():
                return l_dir
        except OSError:
            continue
    return None


def _parse_nix_basic(nix_path: Path) -> tuple[tuple[int, int], tuple[int, int, int, int] | None, str]:
    """Parse canvas size, primary DMD rect (if any), and Picture image path from a ``.nix`` file."""

    canvas_w, canvas_h = 1920, 1080
    hdr_rect: tuple[int, int, int, int] | None = None
    best_rect: tuple[int, int, int, int] | None = None
    best_area = -1
    image_rel = ""
    try:
        text = read_text(nix_path)
    except OSError:
        return (canvas_w, canvas_h), None, ""
    in_dmd = False
    in_pic = False
    block_idx = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if hdr_rect is None:
                m_hdr = re.match(
                    r"^#\s*dmd-rect\s*:\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*$",
                    line,
                    re.IGNORECASE,
                )
                if m_hdr and int(m_hdr.group(3)) > 0 and int(m_hdr.group(4)) > 0:
                    hdr_rect = (
                        int(m_hdr.group(1)),
                        int(m_hdr.group(2)),
                        int(m_hdr.group(3)),
                        int(m_hdr.group(4)),
                    )
            continue
        if line.startswith("- ScoreView"):
            block_idx += 1
            in_dmd = False
            in_pic = False
            continue
        if block_idx == 1:
            m_w = re.match(r"^Width:\s*(\d+)", line, re.IGNORECASE)
            if m_w and not in_dmd and not in_pic:
                canvas_w = int(m_w.group(1))
                continue
            m_h = re.match(r"^Height:\s*(\d+)", line, re.IGNORECASE)
            if m_h and not in_dmd and not in_pic:
                canvas_h = int(m_h.group(1))
                continue
        if line.startswith("- Picture:"):
            in_pic = True
            in_dmd = False
            continue
        if line.startswith("- DMD:"):
            in_dmd = True
            in_pic = False
            continue
        if line.startswith("- "):
            in_dmd = False
            in_pic = False
            continue
        if in_pic:
            m_img = re.match(r"^Image:\s*(.+)$", line, re.IGNORECASE)
            if m_img and not image_rel:
                image_rel = m_img.group(1).strip()
        elif in_dmd:
            m_rect = re.match(
                r"^Rect:\s*\[\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]",
                line,
                re.IGNORECASE,
            )
            if m_rect:
                rx, ry, rw, rh = (
                    int(m_rect.group(1)),
                    int(m_rect.group(2)),
                    int(m_rect.group(3)),
                    int(m_rect.group(4)),
                )
                area = rw * rh
                if rw > 0 and rh > 0 and area > best_area:
                    best_area = area
                    best_rect = (rx, ry, rw, rh)
    return (canvas_w, canvas_h), (hdr_rect if hdr_rect is not None else best_rect), image_rel


def inspect_nixie_layout_folder(
    layout_folder: Path | None,
    *,
    vpx109_ini_path: Path | None = None,
    builtin_source_dir: Path | None = None,
) -> NixieDefaultsStatus:
    """Inspect a centralized ``[Plugin.Nixie] LayoutFolder`` and its ``VPinballX.ini`` link."""

    ini_val = _read_ini_layout_folder(vpx109_ini_path)
    folder_str = str(layout_folder) if layout_folder is not None else ""
    ini_matches = bool(
        ini_val and layout_folder is not None and _norm_win_path_key(ini_val) == _norm_win_path_key(folder_str)
    )
    status = NixieDefaultsStatus(
        layout_folder=folder_str,
        folder_exists=bool(layout_folder is not None and layout_folder.is_dir()),
        ini_configured=bool(ini_val),
        ini_matches=ini_matches,
        ini_layout_folder=ini_val,
        builtin_source_dir=str(builtin_source_dir) if builtin_source_dir is not None else "",
    )
    if layout_folder is None or not layout_folder.is_dir():
        return status

    dmd_nix = _find_child_ci(layout_folder, DEFAULT_DMD_NIX_NAME, want_dir=False)
    if dmd_nix is not None and dmd_nix.is_file():
        status.has_dmd_default = True
        canvas, rect, img_rel = _parse_nix_basic(dmd_nix)
        status.canvas_size = canvas
        status.dmd_rect = rect
        if img_rel:
            img_p = layout_folder / img_rel.replace("/", os.sep)
            if img_p.is_file():
                status.dmd_image_path = str(img_p)

    for ext in NIX_IMAGE_EXT:
        nodmd_img = _find_child_ci(layout_folder, f"{DEFAULT_NODMD_IMG_STEM}{ext}", want_dir=False)
        if nodmd_img is not None and nodmd_img.is_file():
            status.has_nodmd_default = True
            status.nodmd_image_path = str(nodmd_img)
            break

    try:
        status.has_builtin_non_dmd = any(
            p.is_file()
            and p.suffix.casefold() == ".nix"
            and (p.name.casefold().startswith("lay16x9-lcd") or p.name.casefold().startswith("lay4x1-alpha"))
            for p in layout_folder.iterdir()
        )
    except OSError:
        status.has_builtin_non_dmd = False

    return status


def _is_migrator_nix_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        head = path.read_bytes()[:512].decode("utf-8", errors="ignore").casefold()
        return "generated by vpx109-migrator" in head
    except OSError:
        return False


def _remove_matching_stem_images(folder: Path, stem: str, *, keep_name: str = "") -> list[Path]:
    removed: list[Path] = []
    if not folder.is_dir():
        return removed
    keep_cf = keep_name.casefold()
    for ext in NIX_IMAGE_EXT:
        cand = _find_child_ci(folder, f"{stem}{ext}", want_dir=False)
        if cand is not None and cand.name.casefold() != keep_cf:
            cand.unlink(missing_ok=True)
            removed.append(cand)
    return removed


def sync_nixie_layout_folder(
    layout_folder: Path,
    *,
    default_dmd_bg: Path | None,
    default_nodmd_bg: Path | None,
    canvas_w: int = 1920,
    canvas_h: int = 1080,
    cut_x: int = 72,
    cut_y: int = 588,
    cut_w: int = 1776,
    cut_h: int = 444,
    builtin_layouts_dir: Path | None = None,
    ffmpeg_path: str | None = None,
    dry_run: bool = False,
    keep_existing_dmd_image: bool = False,
    keep_existing_nodmd_image: bool = False,
) -> NixieDefaultsSyncResult:
    """Create or update a centralized VPX 10.9 ``[Plugin.Nixie] LayoutFolder``.

    - Syncs VPX 10.9's built-in non-DMD layouts (LCD/CRT/alpha + ``Glass-*.webp``) so LCD/CRT/
      segment tables remain unaffected when ``LayoutFolder`` overrides built-in ``plugins/nixie/layouts``.
    - Writes ``default-dmd.nix`` + ``default_dmd.<ext>`` when ``default_dmd_bg`` is set (and removes
      built-in ``lay4x1-dmd*.nix`` from ``layout_folder`` so the custom bezel wins for DMDs).
    - Writes Picture-only ``default-nodmd.nix`` + ``default_nodmd.<ext>`` when ``default_nodmd_bg`` is set.
    - When ``default_dmd_bg`` is cleared while ``default_nodmd_bg`` remains active, restores built-in
      ``lay4x1-dmd*.nix`` so standard DMD tables keep plain built-in Nixie DMD layouts.
    """

    res = NixieDefaultsSyncResult(layout_folder=layout_folder)
    want_dmd = bool(default_dmd_bg is not None or keep_existing_dmd_image)
    want_nodmd = bool(default_nodmd_bg is not None or keep_existing_nodmd_image)

    if not want_dmd and not want_nodmd:
        # Clean up any previously generated default files if the user cleared both defaults.
        if layout_folder.is_dir():
            for fname in (DEFAULT_DMD_NIX_NAME, DEFAULT_NODMD_NIX_NAME):
                p = _find_child_ci(layout_folder, fname, want_dir=False)
                if p is not None and _is_migrator_nix_file(p):
                    if not dry_run:
                        p.unlink(missing_ok=True)
                    res.removed_files.append(p)
            if not dry_run:
                res.removed_files.extend(_remove_matching_stem_images(layout_folder, DEFAULT_DMD_IMG_STEM))
                res.removed_files.extend(_remove_matching_stem_images(layout_folder, DEFAULT_NODMD_IMG_STEM))
        return res

    if not dry_run:
        layout_folder.mkdir(parents=True, exist_ok=True)

    # 1. Sync built-in Nixie layouts so LCD / CRT / segment tables still render cleanly.
    if builtin_layouts_dir is not None and builtin_layouts_dir.is_dir():
        try:
            for entry in sorted(builtin_layouts_dir.iterdir(), key=lambda p: p.name.casefold()):
                if not entry.is_file():
                    continue
                low = entry.name.casefold()
                is_builtin_dmd = low.startswith("lay4x1-dmd") and low.endswith(".nix")
                if is_builtin_dmd and want_dmd:
                    # Remove any stale plain DMD copy so default-dmd.nix wins.
                    existing_plain = _find_child_ci(layout_folder, entry.name, want_dir=False)
                    if existing_plain is not None:
                        if not dry_run:
                            existing_plain.unlink(missing_ok=True)
                        res.removed_files.append(existing_plain)
                    continue
                if entry.suffix.casefold() in {".nix", ".webp", ".png", ".jpg", ".jpeg"}:
                    dest_entry = layout_folder / entry.name
                    if not dest_entry.exists():
                        if not dry_run:
                            shutil.copy2(entry, dest_entry)
                        res.copied_builtins.append(entry.name)
        except OSError as exc:
            res.warnings.append(f"Could not sync built-in Nixie layouts from {builtin_layouts_dir}: {exc}")
    else:
        res.warnings.append(
            "VPX 10.9 plugins/nixie/layouts folder was not found automatically — if you play LCD/CRT "
            "or non-AlphaDMD segment tables, copy non-DMD .nix and Glass-*.webp files from "
            "<VPX 10.9>/plugins/nixie/layouts into NixieLayouts."
        )

    def _stage_bg_image(src: Path | None, stem: str, keep_existing: bool) -> str | None:
        if src is None and keep_existing and layout_folder.is_dir():
            for ext in NIX_IMAGE_EXT:
                found = _find_child_ci(layout_folder, f"{stem}{ext}", want_dir=False)
                if found is not None and found.is_file():
                    return found.name
            return None
        if src is None or not src.is_file():
            if src is not None:
                res.warnings.append(f"Default background file not found: {src}")
            return None
        suf = src.suffix.casefold()
        if suf in NIX_IMAGE_EXT:
            dest_name = f"{stem}{suf}"
            dest_p = layout_folder / dest_name
            same_file = False
            try:
                same_file = dest_p.exists() and os.path.samefile(src, dest_p)
            except OSError:
                same_file = False
            if not dry_run:
                _remove_matching_stem_images(layout_folder, stem, keep_name=dest_name)
                if not same_file:
                    shutil.copy2(src, dest_p)
            if not same_file:
                res.written_files.append(dest_p)
            return dest_name
        if suf in NIX_VIDEO_EXT:
            dest_name = f"{stem}.png"
            dest_p = layout_folder / dest_name
            if not ffmpeg_path:
                res.warnings.append(
                    f"Cannot extract static frame from video {src.name} for centralized LayoutFolder "
                    "(ffmpeg not found — pick a PNG/JPG/WebP image or install ffmpeg)."
                )
                return None
            if not dry_run:
                _remove_matching_stem_images(layout_folder, stem, keep_name=dest_name)
                extract_video_frame(ffmpeg_path, src, dest_p)
            res.written_files.append(dest_p)
            return dest_name
        res.warnings.append(f"Unsupported default background format '{src.suffix}' for {src.name}")
        return None

    # 2. Default With-DMD layout
    dmd_nix_path = layout_folder / DEFAULT_DMD_NIX_NAME
    if want_dmd:
        img_name = _stage_bg_image(default_dmd_bg, DEFAULT_DMD_IMG_STEM, keep_existing_dmd_image)
        if img_name:
            nix_text = render_nix_layout(
                canvas_w,
                canvas_h,
                img_name,
                (cut_x, cut_y, cut_w, cut_h),
                table_stem="Global Default (With DMD)",
                include_dmd=True,
                include_picture=True,
                bg_source="default-dmd",
            )
            if not dry_run:
                _atomic_write_bytes(dmd_nix_path, nix_text.encode("utf-8"))
            res.written_files.append(dmd_nix_path)
            res.dmd_active = True
    else:
        existing_dmd_nix = _find_child_ci(layout_folder, DEFAULT_DMD_NIX_NAME, want_dir=False)
        if existing_dmd_nix is not None and _is_migrator_nix_file(existing_dmd_nix):
            if not dry_run:
                existing_dmd_nix.unlink(missing_ok=True)
            res.removed_files.append(existing_dmd_nix)
        if not dry_run:
            res.removed_files.extend(_remove_matching_stem_images(layout_folder, DEFAULT_DMD_IMG_STEM))

    # 3. Default Without-DMD shared image (staged centrally, referenced by per-table EM/No-DMD .nix files).
    # Never keep a global Picture-only default-nodmd.nix in LayoutFolder: in VPX 10.9.0 RC4 (60138bc76),
    # Nixie runs during the Mini Frontend Table Browser at Priority.Nixie=30 (> VPX.Frontend=0) and a global
    # Picture-only .nix matches when no table is playing, covering every table's ScoreView preview.
    existing_nodmd_nix = _find_child_ci(layout_folder, DEFAULT_NODMD_NIX_NAME, want_dir=False)
    if existing_nodmd_nix is not None and _is_migrator_nix_file(existing_nodmd_nix):
        if not dry_run:
            existing_nodmd_nix.unlink(missing_ok=True)
        res.removed_files.append(existing_nodmd_nix)
    if want_nodmd:
        img_name = _stage_bg_image(default_nodmd_bg, DEFAULT_NODMD_IMG_STEM, keep_existing_nodmd_image)
        if img_name:
            res.nodmd_active = True
            res.nodmd_image_path = layout_folder / img_name
    else:
        if not dry_run:
            res.removed_files.extend(_remove_matching_stem_images(layout_folder, DEFAULT_NODMD_IMG_STEM))

    return res


def build_scoreview_override(
    override: DmdDeviceOverride,
    *,
    global_override: DmdDeviceOverride | None = None,
    monitors: Sequence[DisplayMonitor] = (),
    default_dmd_monitor: DisplayMonitor | None = None,
    dmd_origin: tuple[int, int] | None = None,
    display_ids_by_origin: dict[tuple[int, int], str] | None = None,
    b2s_has_dmd: bool = False,
) -> ScoreViewMigrationPlan:
    """Translate a legacy ``DmdDevice.ini`` entry into VPX 10.9 ``[ScoreView]`` table INI keys."""

    if override.enabled is False:
        if b2s_has_dmd:
            return ScoreViewMigrationPlan(
                status="migrated",
                settings={"Priority.B2S": "40"},
                description="Priority.B2S=40 (3-screen B2S DMD)",
            )
        return ScoreViewMigrationPlan(
            status="migrated",
            settings={"ScoreViewOutput": "0"},
            description="ScoreViewOutput=0 (disabled)",
        )

    has_pos = override.left is not None or override.top is not None
    has_size = override.width is not None or override.height is not None
    if not has_pos and not has_size:
        return ScoreViewMigrationPlan(status="unmigrated")

    eff_left = override.left if override.left is not None else (global_override.left if global_override else None)
    eff_top = override.top if override.top is not None else (global_override.top if global_override else None)
    eff_width = override.width if override.width is not None else (global_override.width if global_override else None)
    eff_height = override.height if override.height is not None else (global_override.height if global_override else None)

    if (
        global_override is not None
        and not override.has_other_keys
        and eff_left == global_override.left
        and eff_top == global_override.top
        and eff_width == global_override.width
        and eff_height == global_override.height
    ):
        return ScoreViewMigrationPlan(
            status="matches_global",
            description="matches global [virtualdmd]",
        )

    # Size-only override (e.g. half-height 128x16 DMD like Hook_500): inherits global position.
    if not has_pos and has_size:
        settings: dict[str, str] = {
            "ScoreViewOutput": "1",
            "ScoreViewFullScreen": "0",
        }
        if eff_width is not None and eff_width > 0:
            settings["ScoreViewWidth"] = str(eff_width)
        if eff_height is not None and eff_height > 0:
            settings["ScoreViewHeight"] = str(eff_height)
        return ScoreViewMigrationPlan(
            status="migrated",
            settings=settings,
            description=f"size {eff_width or '?'}x{eff_height or '?'}",
        )

    # Position override: needs monitor origin to convert virtual-desktop -> monitor-relative coords.
    if eff_left is None or eff_top is None:
        return ScoreViewMigrationPlan(status="unmigrated")

    id_map = display_ids_by_origin or {}
    if monitors:
        mon = _find_containing_monitor(monitors, eff_left, eff_top, eff_width, eff_height)
        if mon is None:
            return ScoreViewMigrationPlan(
                status="diff_display_unknown",
                note=f"pos={eff_left},{eff_top} did not match any connected monitor",
            )
        rel_x = max(0, eff_left - mon.left)
        rel_y = max(0, eff_top - mon.top)
        global_mon: DisplayMonitor | None = default_dmd_monitor
        if (
            global_mon is None
            and global_override is not None
            and global_override.left is not None
            and global_override.top is not None
        ):
            global_mon = _find_containing_monitor(
                monitors, global_override.left, global_override.top, global_override.width, global_override.height
            )
        settings = {
            "ScoreViewOutput": "1",
            "ScoreViewFullScreen": "0",
            "ScoreViewWndX": str(rel_x),
            "ScoreViewWndY": str(rel_y),
        }
        if eff_width is not None and eff_width > 0:
            settings["ScoreViewWidth"] = str(eff_width)
        if eff_height is not None and eff_height > 0:
            settings["ScoreViewHeight"] = str(eff_height)
        desc = f"X={rel_x}, Y={rel_y}, Size={eff_width or '?'}x{eff_height or '?'}"
        if global_mon is not None and (mon.left, mon.top) != (global_mon.left, global_mon.top):
            matched_id = id_map.get((mon.left, mon.top))
            if matched_id:
                settings["ScoreViewDisplay"] = matched_id
                return ScoreViewMigrationPlan(
                    status="migrated",
                    settings=settings,
                    description=f"{desc} on {matched_id}",
                )
            mon_label = f"{mon.role} monitor" if mon.role else "monitor"
            dmd_label = f"{global_mon.role} display" if global_mon.role else "global DMD display"
            return ScoreViewMigrationPlan(
                status="migrated_diff_display",
                settings=settings,
                description=desc,
                note=f"{mon_label} ({mon.left},{mon.top}) differs from {dmd_label} ({global_mon.left},{global_mon.top})",
            )
        return ScoreViewMigrationPlan(status="migrated", settings=settings, description=desc)

    # Non-Windows / offline mode: use explicit --dmd-origin or VPinballX.ini ScoreViewDisplay origin.
    if dmd_origin is not None:
        ox, oy = dmd_origin
        rel_x = eff_left - ox
        rel_y = eff_top - oy
        if rel_x >= 0 and rel_y >= 0:
            settings = {
                "ScoreViewOutput": "1",
                "ScoreViewFullScreen": "0",
                "ScoreViewWndX": str(rel_x),
                "ScoreViewWndY": str(rel_y),
            }
            if eff_width is not None and eff_width > 0:
                settings["ScoreViewWidth"] = str(eff_width)
            if eff_height is not None and eff_height > 0:
                settings["ScoreViewHeight"] = str(eff_height)
            desc = f"X={rel_x}, Y={rel_y}, Size={eff_width or '?'}x{eff_height or '?'}"
            return ScoreViewMigrationPlan(status="migrated", settings=settings, description=desc)
        # Coordinates are outside the primary DMD monitor origin — check other known VPX displays.
        best_alt: tuple[tuple[int, int], str] | None = None
        for orig, disp_id in id_map.items():
            if eff_left >= orig[0] and eff_top >= orig[1]:
                if best_alt is None or (eff_left - orig[0]) + (eff_top - orig[1]) < (
                    eff_left - best_alt[0][0]
                ) + (eff_top - best_alt[0][1]):
                    best_alt = (orig, disp_id)
        if best_alt is not None:
            alt_orig, alt_id = best_alt
            rel_x = eff_left - alt_orig[0]
            rel_y = eff_top - alt_orig[1]
            settings = {
                "ScoreViewOutput": "1",
                "ScoreViewFullScreen": "0",
                "ScoreViewDisplay": alt_id,
                "ScoreViewWndX": str(rel_x),
                "ScoreViewWndY": str(rel_y),
            }
            if eff_width is not None and eff_width > 0:
                settings["ScoreViewWidth"] = str(eff_width)
            if eff_height is not None and eff_height > 0:
                settings["ScoreViewHeight"] = str(eff_height)
            return ScoreViewMigrationPlan(
                status="migrated",
                settings=settings,
                description=f"X={rel_x}, Y={rel_y}, Size={eff_width or '?'}x{eff_height or '?'} on {alt_id}",
            )
        return ScoreViewMigrationPlan(
            status="diff_display_unknown",
            note=f"pos={eff_left},{eff_top} is outside DMD monitor origin ({ox},{oy}) — likely on a different display",
        )

    return ScoreViewMigrationPlan(
        status="needs_origin",
        note="monitor origin unknown on this OS; run on Windows cabinet or pass --dmd-origin X,Y",
    )


INI_DELETE_KEY = "__VPX_INI_DELETE__"


def merge_ini_section(
    existing_text: str | None,
    section: str,
    updates: dict[str, str],
    *,
    header_comment: str | None = None,
) -> str:
    """Merge ``updates`` into ``[section]`` while preserving existing comments, sections, and casing.

    Keys mapped to ``INI_DELETE_KEY`` are removed from ``[section]`` if present (and never added).
    """

    if not existing_text or not existing_text.strip():
        visible = [(k, v) for k, v in updates.items() if v != INI_DELETE_KEY]
        if not visible:
            return ""
        lines: list[str] = []
        if header_comment:
            lines.append(f"; {header_comment}")
        lines.append(f"[{section}]")
        for key, val in visible:
            lines.append(f"{key} = {val}")
        return "\n".join(lines) + "\n"

    eol = "\r\n" if "\r\n" in existing_text else "\n"
    raw_lines = existing_text.splitlines()
    sec_target = section.casefold()
    remaining = {k.casefold(): (k, v) for k, v in updates.items()}

    out: list[str] = []
    in_target = False
    found_section = False
    sec_header_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")

    for line in raw_lines:
        m = sec_header_re.match(line)
        if m:
            if in_target and remaining:
                for orig_k, orig_v in remaining.values():
                    if orig_v != INI_DELETE_KEY:
                        out.append(f"{orig_k} = {orig_v}")
                remaining.clear()
            in_target = m.group(1).strip().casefold() == sec_target
            if in_target:
                found_section = True
            out.append(line)
            continue
        if in_target and "=" in line and not line.lstrip().startswith((";", "#")):
            k_part = line.split("=", 1)[0].strip()
            k_cf = k_part.casefold()
            if k_cf in remaining:
                orig_k, orig_v = remaining.pop(k_cf)
                if orig_v != INI_DELETE_KEY:
                    out.append(f"{orig_k} = {orig_v}")
                continue
        out.append(line)

    if in_target and remaining:
        for orig_k, orig_v in remaining.values():
            if orig_v != INI_DELETE_KEY:
                out.append(f"{orig_k} = {orig_v}")
        remaining.clear()

    if not found_section:
        visible = [(k, v) for k, v in updates.items() if v != INI_DELETE_KEY]
        if visible:
            if out and out[-1].strip():
                out.append("")
            if header_comment:
                out.append(f"; {header_comment}")
            out.append(f"[{section}]")
            for orig_k, orig_v in visible:
                out.append(f"{orig_k} = {orig_v}")

    return eol.join(out) + eol


def ini_section_matches(path: Path, section: str, expected: dict[str, str]) -> bool:
    """Return True if ``path`` exists and ``[section]`` already matches all ``expected`` entries."""

    if not path.is_file() or not expected:
        return False
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(read_text(path))
    except (OSError, configparser.Error):
        return False
    sec_map = {s.strip().casefold(): s for s in parser.sections()}
    sec_name = sec_map.get(section.casefold())
    if sec_name is None:
        return False
    existing = {k.strip().casefold(): v.strip() for k, v in parser.items(sec_name)}
    for key, val in expected.items():
        if val == INI_DELETE_KEY:
            if existing.get(key.casefold(), ""):
                return False
        elif existing.get(key.casefold()) != val.strip():
            return False
    return True


def load_screenres_summary(tables_dir: Path) -> str | None:
    """Summarize playfield, backglass, and optional B2S DMD dimensions from legacy ``ScreenRes.txt``."""

    for candidate in (
        tables_dir / "ScreenRes.txt",
        tables_dir.parent / "B2SServer" / "ScreenRes.txt",
        tables_dir.parent / "ScreenRes.txt",
    ):
        if not candidate.is_file():
            continue
        vals: list[str] = []
        try:
            for raw in read_text(candidate).splitlines():
                stripped = raw.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                vals.append(stripped)
                if len(vals) >= 12:
                    break
        except OSError:
            continue
        if len(vals) >= 4 and all(v.lstrip("-").isdigit() for v in vals[:4]):
            pf = f"Playfield {vals[0]}x{vals[1]}"
            bg = f"Backglass {vals[2]}x{vals[3]}"
            if len(vals) >= 7 and vals[5].lstrip("-").isdigit() and vals[6].lstrip("-").isdigit():
                bg += f" at X={vals[5]}, Y={vals[6]}"
            parts = [pf, bg]
            if (
                len(vals) >= 9
                and vals[7].isdigit()
                and vals[8].isdigit()
                and int(vals[7]) > 0
                and int(vals[8]) > 0
            ):
                parts.append(f"DMD {vals[7]}x{vals[8]}")
            return ", ".join(parts)
    return None
