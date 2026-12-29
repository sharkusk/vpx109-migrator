"""DirectOutput (DOF) inspection, VPX 10.9 VPinballX.ini Health Check & fixer, and VPM registry helpers."""

from __future__ import annotations

import html
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .displays import (
    B2SPRO_SETTINGS_KEYS,
    DisplayMonitor,
    detect_b2spro_plugin_installed,
    detect_b2spro_plugin_version,
    is_b2spro_version_outdated,
    merge_ini_section,
    read_ini_values,
)
from .models import (
    _atomic_write_bytes,
    _find_child_ci,
    _norm_win_path_key,
    normalize_cabinet_profile,
    read_text,
)

@dataclass
class DofCheckResult:
    """Read-only diagnostic summary of a cabinet's DirectOutput (DOF) setup for VPX 10.9."""

    dof_root: Path
    display_root: str
    config_dir: Path | None
    has_directoutputconfig: bool
    global_config_path: Path | None
    ini_files_path: str | None
    cabinet_config_pattern: str | None
    ini_file_count: int
    issues: list[str] = field(default_factory=list)
    files_to_update: list[str] = field(default_factory=list)
    junction_cmd: str | None = None
    recommended_ini_path: str | None = None


def _looks_like_dof_root(path: Path) -> bool:
    """Return True if ``path`` looks like a DirectOutput installation folder."""

    if not path.is_dir():
        return False
    for marker, want_dir in (
        ("directoutputconfig", True),
        ("config", True),
        ("GlobalConfig_B2SServer.xml", False),
        ("DirectOutput.dll", False),
        ("GlobalConfigEditor.exe", False),
    ):
        if _find_child_ci(path, marker, want_dir=want_dir) is not None:
            return True
    return False


def _find_dof_root(vpx_root: Path, scan_root: Path | None = None) -> Path | None:
    """Locate a cabinet's ``DirectOutput`` folder near VPX or ``scan_root``."""

    parent_candidates: list[Path] = []
    for cand in (vpx_root.parent, vpx_root.parent.parent):
        if cand and cand not in parent_candidates:
            parent_candidates.append(cand)
    if scan_root is not None:
        for cand in (scan_root, scan_root / "vPinball"):
            if cand not in parent_candidates:
                parent_candidates.append(cand)
    if sys.platform == "win32":
        if vpx_root.drive:
            drv_root = Path(f"{vpx_root.drive}\\")
            if drv_root not in parent_candidates:
                parent_candidates.append(drv_root)
        for win_parent in (Path("C:\\"), Path("C:\\vPinball")):
            if win_parent not in parent_candidates:
                parent_candidates.append(win_parent)

    seen: set[str] = set()
    for parent in parent_candidates:
        try:
            if not parent.is_dir():
                continue
        except OSError:
            continue
        dof_dir = _find_child_ci(parent, "DirectOutput", want_dir=True)
        if dof_dir is None:
            continue
        key = str(dof_dir).casefold()
        if key in seen:
            continue
        seen.add(key)
        if _looks_like_dof_root(dof_dir):
            return dof_dir
    return None


def _dof_path_exists(
    raw_value: str,
    dof_root: Path,
    global_config_dir: Path | None,
    *,
    want_dir: bool,
) -> bool:
    """Check whether a Windows/DOF path or pattern resolves on disk or relative to ``dof_root``."""

    expanded = raw_value.strip()
    if not expanded:
        return False
    if global_config_dir is not None:
        expanded = re.sub(
            r"\{GlobalConfigDir(?:ectory)?\}",
            lambda _m: str(global_config_dir),
            expanded,
            flags=re.IGNORECASE,
        )
    expanded = re.sub(
        r"\{(?:DllDir(?:ectory)?|AssemblyDir(?:ectory)?|InstallDir|BinDir)\}",
        lambda _m: str(dof_root),
        expanded,
        flags=re.IGNORECASE,
    )
    if "{" in expanded and "}" in expanded:
        return True  # Dynamic placeholder (e.g. {TableName}/{RomName}) — cannot verify statically.

    direct = Path(expanded)
    if (direct.is_dir() if want_dir else direct.is_file()):
        return True
    if global_config_dir is not None and not direct.is_absolute():
        rel_gc = global_config_dir / expanded.replace("\\", os.sep)
        if (rel_gc.is_dir() if want_dir else rel_gc.is_file()):
            return True

    # Support dry-runs on macOS/Linux against a Windows backup drive by remapping
    # paths containing "DirectOutput\" under ``dof_root`` case-insensitively.
    norm = expanded.replace("\\", "/")
    m = re.search(r"(?:^|/)directoutput(?:/(.*))?$", norm, flags=re.IGNORECASE)
    if m:
        tail = (m.group(1) or "").strip("/")
        cur = dof_root
        if not tail:
            return cur.is_dir() if want_dir else False
        parts = [p for p in tail.split("/") if p and p != "."]
        for idx, part in enumerate(parts):
            is_last = idx == len(parts) - 1
            child = _find_child_ci(cur, part, want_dir=(want_dir if is_last else True))
            if child is None:
                return False
            cur = child
        return cur.is_dir() if want_dir else cur.is_file()
    return False


def _infer_dof_display_root(
    dof_root: Path,
    cabinet_pattern: str | None,
    doflinx_path: Path | None,
) -> str:
    """Return Windows cabinet path (e.g. ``C:\\DirectOutput``) when inspecting a backup on non-Windows."""

    if sys.platform == "win32":
        return str(dof_root)
    samples: list[str] = []
    if cabinet_pattern:
        samples.append(cabinet_pattern)
    if doflinx_path is not None and doflinx_path.is_file():
        try:
            for line in read_text(doflinx_path).splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    samples.append(stripped.split("=", 1)[1].strip())
        except OSError:
            pass
    for sample in samples:
        m = re.match(r"^([A-Za-z]:\\(?:[^\\]+\\)*DirectOutput)(?:\\|$)", sample, flags=re.IGNORECASE)
        if m:
            # Normalize drive letter uppercase for readability.
            prefix = m.group(1)
            return prefix[0].upper() + prefix[1:]
    return str(dof_root)


def inspect_dof_config(vpx_root: Path, scan_root: Path | None = None) -> DofCheckResult | None:
    """Inspect a cabinet's ``DirectOutput`` folder for VPX 10.9 ``libdof`` compatibility issues."""

    dof_root = _find_dof_root(vpx_root, scan_root=scan_root)
    if dof_root is None:
        return None

    directoutputconfig_dir = _find_child_ci(dof_root, "directoutputconfig", want_dir=True)
    legacy_config_dir = _find_child_ci(dof_root, "config", want_dir=True)
    has_directoutputconfig = directoutputconfig_dir is not None

    # Locate GlobalConfig_B2SServer.xml (case-insensitive) across expected and custom subfolders.
    global_config_path: Path | None = None
    search_dirs: list[Path] = []
    for cand in (directoutputconfig_dir, legacy_config_dir, dof_root):
        if cand is not None and cand not in search_dirs:
            search_dirs.append(cand)
    try:
        for entry in sorted(dof_root.iterdir(), key=lambda p: p.name.casefold()):
            if entry.is_dir() and entry not in search_dirs:
                search_dirs.append(entry)
    except OSError:
        pass
    for folder in search_dirs:
        found_xml = _find_child_ci(folder, "GlobalConfig_B2SServer.xml", want_dir=False)
        if found_xml is not None:
            global_config_path = found_xml
            break

    # Choose the active config directory.
    config_dir: Path | None = None
    if directoutputconfig_dir is not None:
        config_dir = directoutputconfig_dir
    elif global_config_path is not None and global_config_path.parent != dof_root:
        config_dir = global_config_path.parent
    elif legacy_config_dir is not None:
        config_dir = legacy_config_dir
    else:
        for folder in search_dirs:
            if folder == dof_root:
                continue
            try:
                if any(
                    f.is_file()
                    and f.suffix.casefold() == ".ini"
                    and (
                        f.name.casefold().startswith("directoutputconfig")
                        or f.name.casefold().startswith("ledcontrol")
                    )
                    for f in folder.iterdir()
                ):
                    config_dir = folder
                    break
            except OSError:
                continue

    ini_dir = config_dir or dof_root
    ini_file_count = 0
    try:
        ini_file_count = sum(
            1
            for f in ini_dir.iterdir()
            if f.is_file()
            and f.suffix.casefold() == ".ini"
            and (
                f.name.casefold().startswith("directoutputconfig")
                or f.name.casefold().startswith("ledcontrol")
            )
        )
    except OSError:
        ini_file_count = 0

    ini_files_path: str | None = None
    cabinet_pattern: str | None = None
    xml_parse_error: str | None = None
    if global_config_path is not None:
        try:
            tree = ET.parse(global_config_path)
            root = tree.getroot()
            for child in root:
                tag = child.tag.split("}", 1)[-1].casefold()
                text = (child.text or "").strip()
                if tag == "inifilespath":
                    ini_files_path = text
                elif tag == "cabinetconfigfilepattern":
                    cabinet_pattern = text
        except (ET.ParseError, OSError) as exc:
            xml_parse_error = str(exc)

    doflinx_path = _find_child_ci(dof_root, "DOFLinx.ini", want_dir=False)
    display_root = _infer_dof_display_root(dof_root, cabinet_pattern, doflinx_path)
    sep = "\\" if (sys.platform == "win32" or "\\" in display_root) else os.sep
    display_config_dir = (
        f"{display_root}{sep}{config_dir.name}" if config_dir is not None else f"{display_root}{sep}directoutputconfig"
    )
    display_target_dir = f"{display_root}{sep}directoutputconfig"

    issues: list[str] = []
    files_to_update: list[str] = []
    junction_cmd: str | None = None
    recommended_ini_path: str | None = None

    if not has_directoutputconfig:
        if config_dir is not None:
            old_name = config_dir.name
            junction_cmd = f'mklink /J "{display_target_dir}" "{display_config_dir}"'
            # Identify every local file referencing the old folder name if the user renames it.
            if global_config_path is not None:
                xml_tags = ["<IniFilesPath>"]
                if cabinet_pattern and re.search(
                    rf"[\\/]{re.escape(old_name)}(?:[\\/]|$)", cabinet_pattern, flags=re.IGNORECASE
                ):
                    xml_tags.append("<CabinetConfigFilePattern>")
                files_to_update.append(f"{global_config_path.name} ({' & '.join(xml_tags)})")
            else:
                files_to_update.append("GlobalConfig_B2SServer.xml (<IniFilesPath> & <CabinetConfigFilePattern>)")

            # Check other GlobalConfig_*.xml files in config_dir.
            try:
                for other_xml in sorted(config_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if not other_xml.is_file() or other_xml == global_config_path:
                        continue
                    low_name = other_xml.name.casefold()
                    if low_name.startswith("globalconfig_") and low_name.endswith(".xml"):
                        try:
                            body = read_text(other_xml)
                        except OSError:
                            continue
                        if re.search(rf"[\\/]{re.escape(old_name)}(?:[\\/]|<)", body, flags=re.IGNORECASE):
                            files_to_update.append(other_xml.name)
            except OSError:
                pass

            # Check DOFLinx.ini for DIRECTOUTPUTCONFIG / DIRECTOUTPUTGLOBAL pointing at old folder.
            if doflinx_path is not None:
                doflinx_keys: list[str] = []
                try:
                    for raw_line in read_text(doflinx_path).splitlines():
                        line = raw_line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        key, val = line.split("=", 1)
                        if re.search(rf"[\\/]{re.escape(old_name)}(?:[\\/]|$)", val.strip(), flags=re.IGNORECASE):
                            doflinx_keys.append(key.strip())
                except OSError:
                    pass
                if doflinx_keys:
                    files_to_update.append(f"DOFLinx.ini ({', '.join(doflinx_keys[:4])})")

            # Check DirectOutputTesterSettings.xml if it references the old folder.
            tester_xml = _find_child_ci(config_dir, "DirectOutputTesterSettings.xml", want_dir=False)
            if tester_xml is not None:
                try:
                    body = read_text(tester_xml)
                    if re.search(rf"[\\/]{re.escape(old_name)}(?:[\\/]|<)", body, flags=re.IGNORECASE):
                        files_to_update.append(tester_xml.name)
                except OSError:
                    pass

            issues.append(
                f"Config folder is named '{old_name}' instead of 'directoutputconfig' "
                f"(VPX 10.9.0 RC4 builds look for '{display_target_dir}{sep}GlobalConfig_B2SServer.xml' "
                "under DOF Folder / DOFPath; newer libdof PR #113 adds a 'Config' fallback)."
            )
        else:
            issues.append(
                f"No 'directoutputconfig' folder found under '{display_root}'."
            )

    if global_config_path is None:
        issues.append(
            f"GlobalConfig_B2SServer.xml was not found under '{display_root}' "
            "(create or save it with GlobalConfigEditor.exe inside 'directoutputconfig')."
        )
    elif xml_parse_error is not None:
        issues.append(
            f"Could not parse {global_config_path.name} as XML ({xml_parse_error})."
        )
    else:
        recommended_ini_path = display_config_dir
        if not ini_files_path:
            issues.append(
                f"{global_config_path.name} has an empty/unset <IniFilesPath /> — set "
                f"<IniFilesPath>{display_config_dir}</IniFilesPath> (via GlobalConfigEditor.exe -> Ini Files "
                "or editing the XML) so VPX 10.9's DOF plugin reliably loads your directoutputconfig*.ini files."
            )
        elif not _dof_path_exists(ini_files_path, dof_root, global_config_path.parent, want_dir=True):
            issues.append(
                f"{global_config_path.name} <IniFilesPath> points to '{ini_files_path}', which was not found "
                f"— update it to '{display_config_dir}'."
            )

        if cabinet_pattern and not _dof_path_exists(
            cabinet_pattern, dof_root, global_config_path.parent, want_dir=False
        ):
            issues.append(
                f"{global_config_path.name} <CabinetConfigFilePattern> points to '{cabinet_pattern}', "
                "which was not found — update it to match your Cabinet.xml path."
            )

    return DofCheckResult(
        dof_root=dof_root,
        display_root=display_root,
        config_dir=config_dir,
        has_directoutputconfig=has_directoutputconfig,
        global_config_path=global_config_path,
        ini_files_path=ini_files_path,
        cabinet_config_pattern=cabinet_pattern,
        ini_file_count=ini_file_count,
        issues=issues,
        files_to_update=files_to_update,
        junction_cmd=junction_cmd,
        recommended_ini_path=recommended_ini_path,
    )


def format_dof_checklist_html(dof_check: DofCheckResult | None) -> str:
    """Format the Post-Migration Checklist DOF step as HTML (shared by HTML report and Web UI)."""

    esc = html.escape
    if dof_check is None:
        return (
            "Keep DirectOutput (DOF), <code>Cabinet.xml</code>, and <code>directoutputconfig*.ini</code> "
            "global (usually <code>C:\\DirectOutput</code>), set VPX 10.9's <strong>DOF Folder (DOFPath)</strong> "
            "to that root, and ensure it has a <code>directoutputconfig</code> folder (or a junction to "
            "<code>Config</code>) plus an explicit <code>&lt;IniFilesPath&gt;</code> in "
            "<code>GlobalConfig_B2SServer.xml</code>."
        )

    if not dof_check.issues:
        xml_name = dof_check.global_config_path.name if dof_check.global_config_path else "GlobalConfig_B2SServer.xml"
        return (
            f"Keep DirectOutput (DOF) global and set VPX 10.9's <strong>DOF Folder (DOFPath)</strong> to "
            f"<code>{esc(dof_check.display_root)}</code>. "
            f"<em>(Detected <code>directoutputconfig</code>, <code>{esc(xml_name)}</code>, and "
            f"{dof_check.ini_file_count} DOF .ini file(s) &mdash; looks ready.)</em>"
        )

    bullets = "".join(f"<li>{esc(issue)}</li>" for issue in dof_check.issues)
    fix_bits: list[str] = []
    if dof_check.junction_cmd:
        files_str = (
            ", ".join(f"<code>{esc(f)}</code>" for f in dof_check.files_to_update)
            if dof_check.files_to_update
            else "<code>GlobalConfig_B2SServer.xml</code>"
        )
        old_name = dof_check.config_dir.name if dof_check.config_dir else "Config"
        fix_bits.append(
            f"<strong>Option A (non-breaking &mdash; keeps 10.8 &amp; DOFLinx working):</strong> "
            f"create a Windows junction: <code>{esc(dof_check.junction_cmd)}</code>"
        )
        fix_bits.append(
            f"<strong>Option B (if you rename <code>{esc(old_name)}</code> &rarr; "
            f"<code>directoutputconfig</code>):</strong> update paths in {files_str} "
            "(plus your DOF Config Tool download folder and any 10.8 B2S/DOF shortcuts)."
        )
    fix_html = "".join(f"<li>{bit}</li>" for bit in fix_bits)
    return (
        f"<strong>DirectOutput (DOF) pre-flight check</strong> "
        f"<span class='badge b-shared'>DOF action needed</span> &mdash; set VPX 10.9's "
        f"<strong>DOF Folder (DOFPath)</strong> to <code>{esc(dof_check.display_root)}</code> and fix:"
        f"<ul style='margin:6px 0 4px 18px;padding:0'>{bullets}{fix_html}</ul>"
    )


def format_dof_checklist_cli(dof_check: DofCheckResult | None) -> str:
    """Format the Post-Migration Checklist DOF step for CLI output."""

    if dof_check is None:
        return (
            "DirectOutput (DOF), Cabinet.xml, and directoutputconfig*.ini stay global.\n"
            "     Set VPX 10.9's DOF Folder (DOFPath) to your DirectOutput root (e.g.\n"
            "     C:\\DirectOutput), ensure a 'directoutputconfig' folder (or junction to\n"
            "     'Config') exists, and set <IniFilesPath> in GlobalConfig_B2SServer.xml."
        )
    if not dof_check.issues:
        xml_name = dof_check.global_config_path.name if dof_check.global_config_path else "GlobalConfig_B2SServer.xml"
        return (
            f"DirectOutput (DOF) stays global — set VPX 10.9 DOF Folder (DOFPath) to\n"
            f"     {dof_check.display_root} (detected directoutputconfig + {xml_name} +\n"
            f"     {dof_check.ini_file_count} .ini file(s))."
        )
    lines = [
        f"DirectOutput (DOF) stays global — set VPX 10.9 DOF Folder (DOFPath) to {dof_check.display_root}.",
        "     [DOF ACTION NEEDED]",
    ]
    for issue in dof_check.issues:
        lines.append(f"     - {issue}")
    if dof_check.junction_cmd:
        lines.append(f"     - Non-breaking fix (keeps 10.8 & DOFLinx working): {dof_check.junction_cmd}")
        if dof_check.files_to_update:
            old_name = dof_check.config_dir.name if dof_check.config_dir else "Config"
            lines.append(
                f"     - Or if renaming '{old_name}' -> 'directoutputconfig', update: "
                + ", ".join(dof_check.files_to_update)
            )
    return "\n".join(lines)


@dataclass
class Vpx109IniFix:
    """One checkable / auto-fixable setting group in VPX 10.9's global ``VPinballX.ini``."""

    id: str
    title: str
    tier: int  # 1 = recommended (checked by default), 2 = optional (unchecked by default)
    section: str
    updates: dict[str, str]
    current: dict[str, str]
    reason: str
    needs_fix: bool = True


@dataclass
class Vpx109IniCheckResult:
    """Inspection result for VPX 10.9's global ``VPinballX.ini``."""

    ini_path: Path | None
    exists: bool
    fixes: list[Vpx109IniFix] = field(default_factory=list)
    error: str = ""
    off_cabinet: bool = False
    cabinet_profile: str = "3-screen"
    b2spro_installed: bool = False
    b2spro_active: bool = False
    b2spro_version: str = ""
    b2spro_version_warning: str = ""

    @property
    def pending_tier1_count(self) -> int:
        return sum(1 for fx in self.fixes if fx.tier == 1 and fx.needs_fix)

    @property
    def pending_total_count(self) -> int:
        return sum(1 for fx in self.fixes if fx.needs_fix)


def _is_backup_source(vpx_root: Path | None = None, scan_root: Path | None = None) -> bool:
    """Return True when scanning off-cabinet (non-Windows, explicit scan_root, or removable/backup drive)."""

    if sys.platform != "win32":
        return True
    if scan_root is not None:
        return True
    if vpx_root is not None:
        if any("backup" in part.casefold() for part in vpx_root.parts):
            return True
        drive = vpx_root.drive
        if drive:
            try:
                import ctypes

                drive_type = ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\")  # type: ignore[attr-defined]
                if drive_type == 2:  # DRIVE_REMOVABLE
                    return True
            except Exception:
                pass
    return False


def find_vpx109_ini(
    explicit: Path | None = None,
    dest_tables: Path | None = None,
) -> Path | None:
    """Locate VPX 10.9's global ``VPinballX.ini`` (explicit path, ``%APPDATA%\\VPinballX\\10.9``, or dest parent)."""

    if explicit is not None:
        return explicit
    appdata = os.environ.get("APPDATA")
    if appdata:
        cand = Path(appdata) / "VPinballX" / "10.9" / "VPinballX.ini"
        if cand.is_file():
            return cand
    if dest_tables is not None:
        cand = dest_tables.parent / "VPinballX.ini"
        if cand.is_file():
            return cand
    return None


def inspect_vpx109_ini(
    ini_path: Path | None,
    *,
    dest_tables: Path | None = None,
    dof_check: DofCheckResult | None = None,
    default_dmd_monitor: DisplayMonitor | None = None,
    display_ids_by_origin: dict[tuple[int, int], str] | None = None,
    off_cabinet: bool = False,
    cabinet_profile: str = "3-screen",
    nixie_layout_folder: Path | None = None,
    vpx109_exe: Path | None = None,
    has_b2spro_tables: bool = False,
) -> Vpx109IniCheckResult:
    """Inspect VPX 10.9's global ``VPinballX.ini`` for common cabinet or desktop misconfigurations."""

    profile = normalize_cabinet_profile(cabinet_profile)
    is_desktop = profile == "desktop"
    b2spro_plugin_or_tables = detect_b2spro_plugin_installed(
        dest_tables, vpx109_exe=vpx109_exe
    ) or bool(has_b2spro_tables)
    b2spro_version = detect_b2spro_plugin_version(dest_tables, vpx109_exe=vpx109_exe)
    b2spro_version_warning = (
        f"B2S Pro Plugin v{b2spro_version} detected in plugins/b2spro/plugin.cfg. "
        "VPX 10.9 RC2-RC4 requires B2S Pro Plugin 1.9.2+ for colorized/upscaled DMDs "
        "on backglass/FullDMD (fixes missing DMD, DOF on originals, and VPMU scores)."
        if is_b2spro_version_outdated(b2spro_version)
        else ""
    )
    if ini_path is None:
        return Vpx109IniCheckResult(
            ini_path=None,
            exists=False,
            off_cabinet=off_cabinet,
            cabinet_profile=profile,
            b2spro_installed=b2spro_plugin_or_tables,
            b2spro_version=b2spro_version,
            b2spro_version_warning=b2spro_version_warning,
        )
    if not ini_path.is_file():
        return Vpx109IniCheckResult(
            ini_path=ini_path,
            exists=False,
            off_cabinet=off_cabinet,
            cabinet_profile=profile,
            b2spro_installed=b2spro_plugin_or_tables,
            b2spro_version=b2spro_version,
            b2spro_version_warning=b2spro_version_warning,
        )
    try:
        ini = read_ini_values(ini_path)
    except OSError as exc:
        return Vpx109IniCheckResult(
            ini_path=ini_path,
            exists=True,
            error=str(exc),
            off_cabinet=off_cabinet,
            cabinet_profile=profile,
            b2spro_installed=b2spro_plugin_or_tables,
            b2spro_version=b2spro_version,
            b2spro_version_warning=b2spro_version_warning,
        )

    def _get(sec: str, key: str) -> str:
        return ini.get(sec.casefold(), {}).get(key.casefold(), "")

    b2spro_installed = b2spro_plugin_or_tables or ("plugin.b2spro" in ini)
    b2spro_active = _get("Plugin.B2SPro", "Enable") == "1"

    def _make_fix(
        fix_id: str,
        title: str,
        tier: int,
        section: str,
        updates: dict[str, str],
        reason: str,
        *,
        needs_fix_override: bool | None = None,
    ) -> Vpx109IniFix:
        current = {k: (_get(section, k) or "(unset)") for k in updates}
        if needs_fix_override is not None:
            needs = needs_fix_override
        else:
            needs = any(_get(section, k).casefold() != v.casefold() for k, v in updates.items())
        return Vpx109IniFix(
            id=fix_id,
            title=title,
            tier=tier,
            section=section,
            updates=updates,
            current=current,
            reason=reason,
            needs_fix=needs,
        )

    fixes: list[Vpx109IniFix] = []

    def _append_b2spro_fixes() -> None:
        if not b2spro_installed:
            return
        b2spro_updates: dict[str, str] = {"Enable": "1"}
        for key in B2SPRO_SETTINGS_KEYS:
            if not _get("Plugin.B2SPro", key):
                legacy_val = _get("Plugin.B2S", key)
                if legacy_val:
                    b2spro_updates[key] = legacy_val
        fixes.append(
            _make_fix(
                "b2spro_enable",
                "Enable B2S Pro Plugin ([Plugin.B2SPro] Enable = 1)",
                1,
                "Plugin.B2SPro",
                b2spro_updates,
                "Enables VPX 10.9's B2S Pro plugin (required for .B2SPro backglasses) and migrates any "
                "existing [Plugin.B2S] settings.",
            )
        )
        if _get("Plugin.B2S", "Enable") != "0":
            fixes.append(
                _make_fix(
                    "b2s_disable_for_b2spro",
                    "Disable legacy B2S Plugin ([Plugin.B2S] Enable = 0) when B2S Pro is active",
                    1,
                    "Plugin.B2S",
                    {"Enable": "0"},
                    "Prevents the legacy built-in B2S plugin from competing with B2S Pro on the same "
                    "backglass/DMD.",
                )
            )

    if is_desktop:
        # 1-screen Desktop profile: only check Mini Frontend TableFolders (Tier 1) and
        # optional Embedded ScoreView (Tier 2). Do not force 3-screen priorities, floating
        # multi-monitor ScoreView, or DOF settings.
        if dest_tables is not None:
            dest_str = str(dest_tables)
            cur_folders = _get("Frontend", "TableFolders")
            existing_parts = [p.strip() for p in cur_folders.split(";") if p.strip()]
            dest_norm = _norm_win_path_key(dest_str)
            already_listed = any(_norm_win_path_key(p) == dest_norm for p in existing_parts)
            new_folders = cur_folders if already_listed else (
                f"{cur_folders};{dest_str}" if existing_parts else dest_str
            )
            fixes.append(
                _make_fix(
                    "frontend_tables",
                    "VPX 10.9 Frontend Table Folder ([Frontend] TableFolders)",
                    1,
                    "Frontend",
                    {"TableFolders": new_folders},
                    "Lets VPX 10.9's built-in Mini Frontend discover your migrated 10.9 tables.",
                    needs_fix_override=not already_listed,
                )
            )
        _append_b2spro_fixes()
        cur_sv_out = _get("ScoreView", "ScoreViewOutput")
        if cur_sv_out in {"", "0"}:
            fixes.append(
                _make_fix(
                    "desktop_scoreview_embedded",
                    "Embedded ScoreView on Playfield ([ScoreView] ScoreViewOutput = 2)",
                    2,
                    "ScoreView",
                    {"ScoreViewOutput": "2"},
                    "Optional: embeds the DMD/ScoreView inside the Playfield window on 1-screen Desktop "
                    "setups (leave unchecked if you prefer the table's Desktop backdrop or a floating window).",
                )
            )
        return Vpx109IniCheckResult(
            ini_path=ini_path,
            exists=True,
            fixes=fixes,
            off_cabinet=off_cabinet,
            cabinet_profile=profile,
            b2spro_installed=b2spro_installed,
            b2spro_active=b2spro_active,
            b2spro_version=b2spro_version,
            b2spro_version_warning=b2spro_version_warning,
        )

    # Tier 1: [ScoreView] Renderer priorities
    fixes.append(
        _make_fix(
            "scoreview_priorities",
            "ScoreView Renderer Priorities (Nixie=30, B2S=20, PUP=10, Frontend=0)",
            1,
            "ScoreView",
            {
                "Priority.Nixie": "30",
                "Priority.B2S": "20",
                "Priority.PUP": "10",
                "Priority.VPX.Frontend": "0",
            },
            "Keeps PinMAME/FlexDMD DMDs visible on 2-screen and frame-only 3-screen B2S tables; "
            "self-contained 3-screen B2S tables (like Taxi/Diner) override with per-table Priority.B2S = 40.",
        )
    )

    # Tier 1: [Backglass] Renderer priorities
    fixes.append(
        _make_fix(
            "backglass_priorities",
            "Backglass Renderer Priorities (PUP=30, B2S=20, Nixie=10, Frontend=0)",
            1,
            "Backglass",
            {
                "Priority.PUP": "30",
                "Priority.B2S": "20",
                "Priority.Nixie": "10",
                "Priority.VPX.Frontend": "0",
            },
            "Prevents the Mini Frontend's static (Backglass) image from covering live animated "
            ".directb2s or PUP backglasses after an in-place table launch (when PUP has no "
            "backglass screen it falls through to B2S).",
        )
    )

    # Tier 1: [Topper] Renderer priorities
    fixes.append(
        _make_fix(
            "topper_priorities",
            "Topper Renderer Priorities (PUP=20, Nixie=10, Frontend=0)",
            1,
            "Topper",
            {
                "Priority.PUP": "20",
                "Priority.Nixie": "10",
                "Priority.VPX.Frontend": "0",
            },
            "Prevents the Mini Frontend's static (Topper) image from covering live PUP or Nixie "
            "toppers during gameplay (B2S does not register a Topper renderer).",
        )
    )

    # Tier 1: [ScoreView] Windowed Floating mode
    fixes.append(
        _make_fix(
            "scoreview_windowed",
            "ScoreView Windowed Floating Mode (ScoreViewOutput=1, ScoreViewFullScreen=0)",
            1,
            "ScoreView",
            {
                "ScoreViewOutput": "1",
                "ScoreViewFullScreen": "0",
            },
            "Windowed floating mode lets ScoreView size cleanly for per-table DMD cutouts and "
            "FullDMD layouts (Borderless Fullscreen blocks overlays and steals focus).",
        )
    )

    # Tier 1: [Plugin.AlphaDMD] Enable = 1 (Freezy-equivalent alphanumeric -> DMD conversion)
    fixes.append(
        _make_fix(
            "alphadmd_enable",
            "Enable AlphaDMD Plugin ([Plugin.AlphaDMD] Enable = 1)",
            1,
            "Plugin.AlphaDMD",
            {"Enable": "1"},
            "Converts alphanumeric segment displays into virtual DMDs (like Freezy in 10.8) so "
            "displays.pup, .nix, and B2S overlays render them. Idle on standard DMD tables; "
            "self-contained 3-screen B2S tables remain on Priority.B2S=40.",
        )
    )

    # Tier 1: [Plugin.B2SPro] Enable = 1 (when B2S Pro plugin or .B2SPro backglasses detected)
    _append_b2spro_fixes()

    # Tier 1: [Plugin.DOF] DOFPath (when DirectOutput was detected)
    if dof_check is not None and dof_check.display_root:
        cur_dof = _get("Plugin.DOF", "DOFPath")
        cur_dof_ok = bool(cur_dof) and (
            _norm_win_path_key(cur_dof) == _norm_win_path_key(dof_check.display_root)
            or Path(cur_dof).is_dir()
        )
        fixes.append(
            _make_fix(
                "dof_path",
                f"DirectOutput Folder ([Plugin.DOF] DOFPath = {dof_check.display_root})",
                1,
                "Plugin.DOF",
                {"DOFPath": dof_check.display_root},
                "Points VPX 10.9's built-in DOF plugin at your global DirectOutput folder.",
                needs_fix_override=not cur_dof_ok,
            )
        )

    # Tier 1: [Plugin.Nixie] LayoutFolder (when centralized default ScoreView backgrounds are configured)
    if nixie_layout_folder is not None and str(nixie_layout_folder).strip():
        nlf_str = str(nixie_layout_folder)
        cur_nlf = _get("Plugin.Nixie", "LayoutFolder")
        cur_nlf_ok = bool(cur_nlf) and _norm_win_path_key(cur_nlf) == _norm_win_path_key(nlf_str)
        fixes.append(
            _make_fix(
                "nixie_layout_folder",
                f"Centralized Nixie Default Backgrounds ([Plugin.Nixie] LayoutFolder = {nlf_str})",
                1,
                "Plugin.Nixie",
                {"LayoutFolder": nlf_str},
                "Points VPX 10.9's Nixie plugin at your centralized Default ScoreView backgrounds "
                "folder (automatically selects With-DMD vs Without-DMD per table with zero per-table copies).",
                needs_fix_override=not cur_nlf_ok,
            )
        )

    # Tier 1: [Frontend] TableFolders (ensure migrated 10.9 Tables folder is included)
    if dest_tables is not None:
        dest_str = str(dest_tables)
        cur_folders = _get("Frontend", "TableFolders")
        existing_parts = [p.strip() for p in cur_folders.split(";") if p.strip()]
        dest_norm = _norm_win_path_key(dest_str)
        already_listed = any(_norm_win_path_key(p) == dest_norm for p in existing_parts)
        new_folders = cur_folders if already_listed else (
            f"{cur_folders};{dest_str}" if existing_parts else dest_str
        )
        fixes.append(
            _make_fix(
                "frontend_tables",
                "VPX 10.9 Frontend Table Folder ([Frontend] TableFolders)",
                1,
                "Frontend",
                {"TableFolders": new_folders},
                "Lets VPX 10.9's built-in Mini Frontend discover your migrated 10.9 tables.",
                needs_fix_override=not already_listed,
            )
        )

    # Tier 2: [ScoreView] initial FullDMD monitor & full-monitor Windowed geometry (ONLY if unset/disabled)
    cur_sv_disp = _get("ScoreView", "ScoreViewDisplay")
    cur_sv_out = _get("ScoreView", "ScoreViewOutput")
    if default_dmd_monitor is not None and (not cur_sv_disp or cur_sv_out in {"", "0"}):
        geom_updates: dict[str, str] = {
            "ScoreViewWndX": "0",
            "ScoreViewWndY": "0",
            "ScoreViewWidth": str(default_dmd_monitor.width),
            "ScoreViewHeight": str(default_dmd_monitor.height),
        }
        disp_id = (display_ids_by_origin or {}).get(
            (default_dmd_monitor.left, default_dmd_monitor.top)
        )
        if disp_id:
            geom_updates["ScoreViewDisplay"] = disp_id
        fixes.append(
            _make_fix(
                "scoreview_geometry",
                f"Initial FullDMD Windowed Geometry (0,0 {default_dmd_monitor.width}x{default_dmd_monitor.height})",
                2,
                "ScoreView",
                geom_updates,
                "Optional: initializes ScoreView to fill your DMD display in Windowed mode "
                "(fixes oversized top-left DMD on fresh 10.9 installs).",
            )
        )

    # Tier 2: [Input] RawKeyboard = 0 (optional for older PinUpMenu.exe builds)
    fixes.append(
        _make_fix(
            "raw_keyboard",
            "Disable Raw Keyboard Input ([Input] RawKeyboard = 0)",
            2,
            "Input",
            {"RawKeyboard": "0"},
            "Optional: only enable if an older PinUpMenu.exe fails to send exit/pause keys to VPX 10.9.",
        )
    )

    return Vpx109IniCheckResult(
        ini_path=ini_path,
        exists=True,
        fixes=fixes,
        off_cabinet=off_cabinet,
        cabinet_profile=profile,
        b2spro_installed=b2spro_installed,
        b2spro_active=b2spro_active,
        b2spro_version=b2spro_version,
        b2spro_version_warning=b2spro_version_warning,
    )


def apply_vpx109_ini_fixes(
    ini_path: Path,
    selected_fixes: Sequence[Vpx109IniFix],
) -> tuple[Path, int]:
    """Back up ``VPinballX.ini`` with a timestamp and merge selected fixes in place.

    Returns ``(backup_path, keys_updated)``.
    """

    if not ini_path.is_file():
        raise FileNotFoundError(f"VPinballX.ini not found: {ini_path}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = ini_path.with_name(f"{ini_path.name}.bak-{stamp}")
    counter = 1
    while backup_path.exists():
        backup_path = ini_path.with_name(f"{ini_path.name}.bak-{stamp}-{counter}")
        counter += 1
    shutil.copy2(ini_path, backup_path)

    text: str | None = read_text(ini_path)
    by_section: dict[str, dict[str, str]] = {}
    keys_updated = 0
    for fx in selected_fixes:
        sec_map = by_section.setdefault(fx.section, {})
        for k, v in fx.updates.items():
            sec_map[k] = v
            keys_updated += 1
    for sec, updates in by_section.items():
        text = merge_ini_section(text, sec, updates)
    _atomic_write_bytes(ini_path, (text or "").encode("utf-8"))
    return backup_path, keys_updated


def vpx109_ini_check_to_dict(check: Vpx109IniCheckResult | None) -> dict[str, Any] | None:
    """Serialize ``Vpx109IniCheckResult`` for the Web UI JSON payload."""

    if check is None:
        return None
    return {
        "ini_path": str(check.ini_path) if check.ini_path is not None else "",
        "exists": check.exists,
        "error": check.error,
        "off_cabinet": bool(check.off_cabinet),
        "cabinet_profile": check.cabinet_profile,
        "b2spro_installed": bool(check.b2spro_installed),
        "b2spro_active": bool(check.b2spro_active),
        "b2spro_version": check.b2spro_version,
        "b2spro_version_warning": check.b2spro_version_warning,
        "pending_tier1": check.pending_tier1_count,
        "pending_total": check.pending_total_count,
        "fixes": [
            {
                "id": fx.id,
                "title": fx.title,
                "tier": fx.tier,
                "section": fx.section,
                "updates": dict(fx.updates),
                "current": dict(fx.current),
                "reason": fx.reason,
                "needs_fix": fx.needs_fix,
            }
            for fx in check.fixes
        ],
    }


def format_vpx109_ini_checklist_html(check: Vpx109IniCheckResult | None) -> str | None:
    """Format a read-only ``VPinballX.ini`` health summary item for the HTML report."""

    if check is None:
        return None
    esc = html.escape
    if not check.exists or check.ini_path is None:
        if check.off_cabinet:
            return (
                "<strong>VPX 10.9 <code>VPinballX.ini</code> health check</strong> "
                "<span class='badge b-shared'>Not verified (backup / off-cabinet)</span> &mdash; "
                "cannot inspect your cabinet's <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code> "
                "from a backup drive or non-Windows machine. <strong>Recommended:</strong> install and "
                "launch VPX 10.9 once on your cabinet, then run the migrator there (or pass "
                "<code>--vpx109-ini</code> pointing to a copy of your cabinet's <code>VPinballX.ini</code>) "
                "so ScoreView/Backglass/Topper priorities, Windowed ScoreView, DOFPath, and display IDs can be verified."
            )
        return (
            "<strong>VPX 10.9 <code>VPinballX.ini</code> health check</strong> "
            "<span class='badge b-shared'>Not found</span> &mdash; "
            "<code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code> does not exist yet. "
            "<strong>Recommended:</strong> install and launch VPX 10.9 once before migrating so it "
            "creates <code>VPinballX.ini</code> with your cabinet displays, then re-run (or click "
            "<strong>Re-check</strong> in the Web UI) to review and auto-fix rendering priorities, "
            "Windowed ScoreView, DOFPath, and Frontend folder."
        )
    pending = [fx for fx in check.fixes if fx.tier == 1 and fx.needs_fix]
    backup_note = (
        " <em>(Scanning a backup source &mdash; confirm this INI belongs to your cabinet.)</em>"
        if check.off_cabinet
        else ""
    )
    if not pending:
        return (
            f"<strong>VPX 10.9 <code>VPinballX.ini</code> health check</strong> "
            f"<span class='badge b-split'>OK</span> &mdash; "
            f"<code>{esc(str(check.ini_path))}</code> already has the recommended "
            f"ScoreView/Backglass/Topper priorities, Windowed mode, DOF path, and Frontend folder.{backup_note}"
        )
    items_html: list[str] = []
    for fx in pending:
        diffs = ", ".join(
            f"<code>{esc(k)}: {esc(fx.current.get(k, '(unset)'))} &rarr; {esc(v)}</code>"
            for k, v in fx.updates.items()
            if fx.current.get(k, "(unset)").casefold() != v.casefold()
        )
        items_html.append(f"<li><strong>{esc(fx.title)}:</strong> {diffs}</li>")
    return (
        f"<strong>VPX 10.9 <code>VPinballX.ini</code> health check</strong> "
        f"<span class='badge b-shared'>{len(pending)} recommended fix(es)</span> &mdash; "
        f"inspected <code>{esc(str(check.ini_path))}</code>{backup_note} (re-run with <code>--fix-vpx109-ini</code> "
        f"or click <strong>Apply Selected Fixes</strong> in the Web UI to update with an automatic backup):"
        f"<ul style='margin:6px 0 4px 18px;padding:0'>{''.join(items_html)}</ul>"
    )


def format_vpx109_ini_checklist_cli(check: Vpx109IniCheckResult | None) -> str | None:
    """Format a read-only ``VPinballX.ini`` health summary block for CLI output."""

    if check is None:
        return None
    if not check.exists or check.ini_path is None:
        if check.off_cabinet:
            return (
                "VPX 10.9 VPinballX.ini health check [WARNING: NOT VERIFIED - BACKUP / OFF-CABINET]:\n"
                "     Running against a backup drive or non-Windows system; %APPDATA%\\VPinballX\\10.9\\VPinballX.ini\n"
                "     could not be inspected. Install and launch VPX 10.9 once on your cabinet, then run on the\n"
                "     cabinet (or pass --vpx109-ini PATH) to verify rendering priorities, DOFPath, and display IDs."
            )
        return (
            "VPX 10.9 VPinballX.ini health check [WARNING: NOT FOUND]:\n"
            "     %APPDATA%\\VPinballX\\10.9\\VPinballX.ini does not exist yet. Recommended: install and launch\n"
            "     VPX 10.9 once before migrating so it creates VPinballX.ini with your monitors, then re-run\n"
            "     to verify ScoreView/Backglass/Topper priorities, Windowed ScoreView, and DOFPath."
        )
    pending = [fx for fx in check.fixes if fx.tier == 1 and fx.needs_fix]
    if not pending:
        return (
            f"VPX 10.9 VPinballX.ini health check ({check.ini_path}): "
            "all recommended ScoreView / Backglass / Topper / DOF / Frontend settings look good."
        )
    lines = [
        f"VPX 10.9 VPinballX.ini health check ({check.ini_path}) [RECOMMENDED FIXES: {len(pending)}]:"
    ]
    for fx in pending:
        diffs = ", ".join(
            f"{k}: {fx.current.get(k, '(unset)')} -> {v}"
            for k, v in fx.updates.items()
            if fx.current.get(k, "(unset)").casefold() != v.casefold()
        )
        lines.append(f"     - [{fx.section}] {diffs}")
    lines.append("     Pass --fix-vpx109-ini (with --execute) to apply with an automatic timestamped backup.")
    return "\n".join(lines)


@dataclass
class VpmRegistryOverride:
    """Actionable per-ROM settings from Windows ``HKCU\\Software\\Freeware\\Visual PinMame\\<rom>``.

    Note: ``rol``, ``ror``, and ``ignore_rom_crc`` are deprecated/unused in VPX 10.9's PinMAME
    plugin (``libpinmame``), and ``sound_mode=1`` (AltSound) activates automatically whenever an
    ``altsound/<rom>`` folder exists beside the table. Only ``cheat=1`` (migratable to
    ``[Plugin.PinMAME] Cheat = 1``) and ``sound_mode >= 2`` (PinSound Studio/hardware) matter.
    """

    rom: str
    cheat: bool = False
    pinsound_mode: int = 0


def load_vpinmame_rom_registry() -> dict[str, VpmRegistryOverride]:
    """On Windows, inspect ``HKCU\\Software\\Freeware\\Visual PinMame\\<rom>`` for 10.9-relevant overrides."""

    if sys.platform != "win32":
        return {}
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return {}
    found: dict[str, VpmRegistryOverride] = {}
    base_path = r"Software\Freeware\Visual PinMame"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base_path) as root_key:
            idx = 0
            while True:
                try:
                    sub = winreg.EnumKey(root_key, idx)
                except OSError:
                    break
                idx += 1
                sub_cf = sub.casefold()
                if sub_cf in {"globals", "default"}:
                    continue
                cheat = False
                pinsound_mode = 0
                try:
                    with winreg.OpenKey(root_key, sub) as rom_key:
                        try:
                            val, _ = winreg.QueryValueEx(rom_key, "cheat")
                            if val:
                                cheat = True
                        except OSError:
                            pass
                        try:
                            sm, _ = winreg.QueryValueEx(rom_key, "sound_mode")
                            if isinstance(sm, int) and sm >= 2:
                                pinsound_mode = sm
                        except OSError:
                            pass
                except OSError:
                    continue
                if cheat or pinsound_mode >= 2:
                    found[sub_cf] = VpmRegistryOverride(
                        rom=sub,
                        cheat=cheat,
                        pinsound_mode=pinsound_mode,
                    )
    except OSError:
        return {}
    return found


def discover_windows_registry() -> dict[str, str]:
    """On Windows without a Popper DB, read legacy VPX/VPinMAME paths from the registry."""

    if sys.platform != "win32":
        return {}
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return {}
    found: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Visual Pinball\VP10\RecentDir") as key:
            for reg_name, out_key in (("LoadDir", "tables"), ("POVDir", "pov")):
                try:
                    val, _ = winreg.QueryValueEx(key, reg_name)
                    if isinstance(val, str) and val.strip():
                        found[out_key] = val.strip()
                except OSError:
                    pass
    except OSError:
        pass
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Freeware\Visual PinMame\globals"
        ) as key:
            for reg_name, out_key in (
                ("rompath", "roms"),
                ("nvram_directory", "nvram"),
                ("cfg_directory", "cfg"),
                ("samplepath", "samples"),
            ):
                try:
                    val, _ = winreg.QueryValueEx(key, reg_name)
                    if isinstance(val, str) and val.strip():
                        # VPinMAME allows semicolon-separated paths; use the first existing one.
                        first = val.split(";", 1)[0].strip()
                        if first:
                            found[out_key] = first
                except OSError:
                    pass
    except OSError:
        pass
    return found
