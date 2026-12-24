#!/usr/bin/env python3
"""Automatically keep PinUP Popper high-score configuration and DMD videos up to date.

Works with both VPX 10.9 per-table folders and legacy VPX <= 10.8 flat layouts.
Zero third-party dependencies (Python 3.9+ stdlib + ``vpx109_migrator`` package).

What this script automates:
  1. Scans every Visual Pinball X game in ``PUPDatabase.db`` (10.9 and/or 10.8),
     inspecting the ``.vpx`` script, per-table ``pinmame/alias.txt`` (or legacy
     ``VPMAlias.txt``), ``user/VPReg.stg``, and ``user/*.txt`` PostIt files.
  2. Syncs ``Games.ROM`` and ``Games.GameType`` in ``PUPDatabase.db`` (dry-run by
     default; pass ``--execute`` to write with a timestamped SQLite backup after
     verifying PinUP Popper is closed):
       - PinMAME ROM tables -> ``ROM = <active_rom>``
       - VPReg.stg UltraDMD / Original score tables -> ``ROM = <vpreg_key>``, ``GameType = UltraDMD``
       - PostIt ``.txt`` score tables -> ``ROM = <score_file>.txt``
  3. Optionally batch-generates missing or updated high-score ``.mp4`` videos in
     ``POPMedia\\Visual Pinball X\\DMD`` (``--generate``):
       - Reads PinMAME NVRAM via ``PINemHi.exe`` (handling aliased ``.nv`` files like
         ``afm_113bw.nv`` -> ``afm_113b.nv`` automatically without touching 10.8's ``pinemhi.ini``).
       - Reads ``VPReg.stg`` natively in pure Python (no ``7z.exe`` required; handles
         storage keys with spaces like ``Great HOUDINI``).
       - Reads PostIt ``.txt`` files natively and formats scores identically to ``reformat_scores.py``.
       - Skips unchanged scores via ``PINemHi\\Text\\<key>-done.txt`` unless ``--force-generate``
         or the output ``.mp4`` is missing.

Examples:
  # 1. Preview what PUPDatabase.db ROM / GameType updates would be made (safe read-only)
  python scripts/sync_hiscores.py --popper-db "C:\\PinUPSystem\\PUPDatabase.db"

  # 2. Apply PUPDatabase.db updates (Popper must be closed; writes timestamped backup)
  python scripts/sync_hiscores.py --popper-db "C:\\PinUPSystem\\PUPDatabase.db" --sync-db --execute

  # 3. Sync DB AND batch-generate any missing/changed high-score DMD videos
  python scripts/sync_hiscores.py --popper-db "C:\\PinUPSystem\\PUPDatabase.db" --sync-db --generate --execute

  # 4. Run for a single table from Popper's VPX 10.9 Close Script (auto-detects source!)
  python scripts/sync_hiscores.py --single-table "[GAMEFULLNAME]" --game-name "[GAMENAME]" --generate --execute
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Allow running from scripts/ inside the repo or from C:\PinUPSystem\Scripts with --migrator-dir
_HERE = Path(__file__).resolve().parent
for _cand in (_HERE.parent, _HERE):
    if (_cand / "vpx109_migrator").is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

import vpx109_migrator as core  # noqa: E402


# Default cabinet paths (override via CLI flags)
DEFAULT_POPPER_ROOT = r"C:\PinUPSystem"
DEFAULT_PINEMHI_DIR = r"C:\PinUPSystem\Utils\PINemHi"
DEFAULT_POPPER_SCRIPTS = r"C:\PinUPSystem\Scripts"
DEFAULT_POPMEDIA_DMD = r"C:\PinUPSystem\POPMedia\Visual Pinball X\DMD"
DEFAULT_VIDEO_FONT = r"C:\PinUPSystem\Utils\Fonts\HIGHSPEED.TTF"

# Filenames under User/*.txt that are NEVER PostIt high-score files
_NON_POSTIT_TXT_RE = re.compile(
    r"(?i)(?:lut\.txt$|^lmemtables\.txt$|^log\.txt$|^debug\.txt$|^readme\.txt$|^credits\.txt$|^changelog\.txt$)"
)


@dataclass
class DetectedScoreSource:
    """Auto-detected high-score source for one VPX table."""

    kind: str  # "nvram" | "vpreg" | "postit" | "unsupported" | "missing_vpx"
    rom_field: str  # Recommended Games.ROM value (e.g. "afm_113bw", "STLE", "CupheadVPX.txt")
    game_type: str | None  # Recommended Games.GameType ("UltraDMD" for VPReg, None = leave as-is)
    resolved_rom: str = ""  # Base ROM after alias resolution (for PINemHi supported.txt)
    supported: bool = False  # True if PINemHi supports it or VPReg/PostIt has recognizable scores
    score_file: Path | None = None  # Path to .nv, VPReg.stg, or PostIt .txt if currently on disk
    reason: str = ""


def _decode_vpreg_str(raw: bytes) -> str:
    """Decode a VPReg.stg stream value (UTF-16LE or ASCII/CP1252, stripping NULs)."""
    if not raw:
        return ""
    if b"\x00" in raw and len(raw) >= 2:
        try:
            text = raw.decode("utf-16le", errors="ignore").replace("\x00", "").strip()
            if text:
                return text
        except Exception:
            pass
    return raw.decode("cp1252", errors="ignore").replace("\x00", "").strip()


def _parse_int_score(raw: str) -> int | None:
    cleaned = re.sub(r"[,\s_]+", "", raw.strip())
    if not cleaned:
        return None
    try:
        val = int(cleaned)
        return val if val >= 0 else None
    except ValueError:
        return None


def _extract_vpreg_scores_from_streams(
    streams: dict[str, bytes],
) -> tuple[str, list[tuple[str, int]]] | None:
    """Extract ``(style, ranked_entries)`` from one parsed ``VPReg.stg`` storage.

    ``style`` is ``"ultradmd"`` (``HighScore1..N`` — compatible with both ``hiscore_vpx109.bat``
    and ``sync_hiscores.py``) or ``"vpreg_em"`` (``HiScore`` + ``Initial1..3`` / ``HSA1..3`` —
    supported natively by ``sync_hiscores.py --generate``).
    """
    ci = {k.casefold(): (k, v) for k, v in streams.items()}

    # Pattern 1: Standard UltraDMD / VPX Original HighScore1..HighScoreN + HighScoreNName
    ranked: list[tuple[str, int]] = []
    for idx in range(1, 11):
        sc_pair = ci.get(f"highscore{idx}")
        if not sc_pair:
            if idx <= 4:
                continue
            break
        score = _parse_int_score(_decode_vpreg_str(sc_pair[1]))
        if score is None:
            continue
        nm_pair = ci.get(f"highscore{idx}name") or ci.get(f"highscorename{idx}")
        name = _decode_vpreg_str(nm_pair[1]) if nm_pair else "---"
        ranked.append((name or "---", score))
    if ranked:
        return ("ultradmd", ranked)

    # Pattern 2: EM / JP style HiScore + Initial1..3 or HighScore + HSA1..3
    hi_pair = ci.get("hiscore") or ci.get("highscore")
    if hi_pair:
        score = _parse_int_score(_decode_vpreg_str(hi_pair[1]))
        if score is not None and score > 0:
            chars: list[str] = []
            for pfx in ("initial", "hsa"):
                if all(f"{pfx}{i}" in ci for i in (1, 2, 3)):
                    for i in (1, 2, 3):
                        ch = _decode_vpreg_str(ci[f"{pfx}{i}"][1])
                        if ch.isdigit() and 1 <= int(ch) <= 26:
                            chars.append(chr(ord("A") + int(ch) - 1))
                        elif ch:
                            chars.append(ch[0])
                    break
            name = "".join(chars).strip() or "GC"
            return ("vpreg_em", [(name, score)])

    return None


def extract_vpreg_scores(vpreg_path: Path, storage_key: str) -> list[tuple[str, int]] | None:
    """Extract ranked ``(name, score)`` entries for ``storage_key`` from ``VPReg.stg``."""
    if not vpreg_path.is_file() or not storage_key:
        return None
    try:
        storages = core.read_vpreg_storages(vpreg_path)
    except Exception:
        return None
    entry = storages.get(storage_key.casefold())
    if not entry:
        return None
    _orig_name, streams = entry
    res = _extract_vpreg_scores_from_streams(streams)
    return res[1] if res else None


def extract_postit_scores(txt_path: Path) -> list[tuple[str, int]] | None:
    """Parse standard VPX PostIt high-score ``.txt`` files (last 5 names, prior 5 scores)."""
    if not txt_path.is_file() or _NON_POSTIT_TXT_RE.search(txt_path.name):
        return None
    try:
        lines = [ln.strip() for ln in txt_path.read_text(encoding="cp1252", errors="ignore").splitlines()]
    except OSError:
        return None
    # Strip trailing blank lines (some tables leave a trailing empty line)
    while lines and not lines[-1]:
        lines.pop()
    if len(lines) < 10:
        return None
    names = lines[-5:]
    scores_raw = lines[-10:-5]
    scores = [_parse_int_score(s) for s in scores_raw]
    if any(s is None for s in scores):
        return None
    # Verify names look like initials/names (not pure numbers)
    if all(n.isdigit() for n in names):
        return None
    ranked = [((n or "---"), int(s)) for n, s in zip(names, scores) if s is not None]
    # Sanity check: scores should be non-increasing and at least one > 0
    if not ranked or max(s for _, s in ranked) <= 0:
        return None
    return ranked


def format_high_scores_text(entries: list[tuple[str, int]], header: str = "HIGHEST SCORES") -> str:
    """Format ``(name, score)`` entries to match ``reformat_scores.py`` / PINemHi style."""
    out = [header]
    for rank, (name, score) in enumerate(entries, start=1):
        out.append(f"{rank}) {name[:15]:15} {score:,d}")
    return "\n".join(out) + "\n"


def load_pinemhi_supported(pinemhi_dir: Path | None) -> set[str]:
    """Load lowercase ROM names from ``PINemHi/supported.txt``."""
    if pinemhi_dir is None:
        return set()
    sup = pinemhi_dir / "supported.txt"
    if not sup.is_file():
        return set()
    return {
        ln.strip().lower()
        for ln in sup.read_text(encoding="utf-8", errors="ignore").splitlines()
        if ln.strip()
    }


def refresh_pinemhi_supported(pinemhi_dir: Path) -> set[str]:
    """Run ``pinemhi.exe -lr > supported.txt`` to refresh PINemHi's supported ROM list."""
    exe = pinemhi_dir / "PINemHi.exe"
    if not exe.is_file():
        exe = pinemhi_dir / "pinemhi.exe"
    if not exe.is_file():
        raise FileNotFoundError(f"PINemHi.exe not found in {pinemhi_dir}")
    res = subprocess.run(
        [str(exe), "-lr"],
        cwd=str(pinemhi_dir),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    (pinemhi_dir / "supported.txt").write_text(res.stdout, encoding="utf-8")
    return load_pinemhi_supported(pinemhi_dir)


def _load_alias_map(alias_files: list[Path]) -> dict[str, str]:
    """Read VPMAlias / per-table alias.txt files into ``{alias_lower: real_rom}``."""
    mapping: dict[str, str] = {}
    for af in alias_files:
        if not af.is_file():
            continue
        for raw in af.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("'"):
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2 and parts[0] and parts[1]:
                mapping[parts[0].casefold()] = parts[1]
    return mapping


def _resolve_table_paths(
    vpx_path: Path,
    *,
    is_109: bool,
    legacy_vpx_root: Path | None,
) -> tuple[Path, Path, list[Path]]:
    """Return ``(nvram_dir, user_dir, alias_files)`` for a 10.9 per-table or 10.8 flat table."""
    if is_109:
        tdir = vpx_path.parent
        nvram_dir = tdir / "pinmame" / "nvram"
        user_dir = tdir / "user"
        alias_files = [tdir / "pinmame" / "alias.txt"]
        return nvram_dir, user_dir, alias_files
    root = legacy_vpx_root or vpx_path.parent.parent
    nvram_dir = root / "VPinMAME" / "nvram"
    user_dir = root / "User"
    alias_files = core.discover_alias_files(root / "VPinMAME") if (root / "VPinMAME").is_dir() else []
    return nvram_dir, user_dir, alias_files


def _find_case_insensitive_file(directory: Path, filename: str) -> Path | None:
    if not directory.is_dir():
        return None
    direct = directory / filename
    if direct.is_file():
        return direct
    target = filename.casefold()
    try:
        for child in directory.iterdir():
            if child.is_file() and child.name.casefold() == target:
                return child
    except OSError:
        return None
    return None


def detect_table_score_source(
    vpx_path: Path,
    *,
    is_109: bool,
    legacy_vpx_root: Path | None,
    supported_roms: set[str],
    shared_vpreg_storages: dict[str, tuple[str, dict[str, bytes]]] | None = None,
    legacy_aliases: dict[str, str] | None = None,
) -> DetectedScoreSource:
    """Analyze one ``.vpx`` table and its sidecars to determine its high-score source."""
    if not vpx_path.is_file():
        return DetectedScoreSource(
            kind="missing_vpx",
            rom_field="",
            game_type=None,
            reason=f"VPX file not found: {vpx_path}",
        )

    nvram_dir, user_dir, alias_files = _resolve_table_paths(
        vpx_path, is_109=is_109, legacy_vpx_root=legacy_vpx_root
    )
    aliases = _load_alias_map(alias_files) if is_109 else (legacy_aliases or _load_alias_map(alias_files))

    try:
        script, _warns = core.extract_script(vpx_path, None)
        info = core.parse_script(script)
    except Exception as exc:
        return DetectedScoreSource(
            kind="unsupported",
            rom_field="",
            game_type=None,
            reason=f"Failed to parse script: {exc}",
        )

    vpreg_path = user_dir / "VPReg.stg"
    storages: dict[str, tuple[str, dict[str, bytes]]] = {}
    if is_109:
        if vpreg_path.is_file():
            try:
                storages = core.read_vpreg_storages(vpreg_path)
            except Exception:
                storages = {}
    elif shared_vpreg_storages is not None:
        storages = shared_vpreg_storages
    elif vpreg_path.is_file():
        try:
            storages = core.read_vpreg_storages(vpreg_path)
        except Exception:
            storages = {}

    # 1. Check PinMAME ROM (active ROM from script)
    active_rom = info.roms[0] if info.roms else ""
    if active_rom and info.uses_vpinmame and not info.uses_vpinspa:
        resolved = aliases.get(active_rom.casefold(), active_rom)
        nv_file = (
            _find_case_insensitive_file(nvram_dir, f"{active_rom}.nv")
            or _find_case_insensitive_file(nvram_dir, f"{resolved}.nv")
        )
        is_sup = (not supported_roms) or (resolved.casefold() in supported_roms) or (active_rom.casefold() in supported_roms)
        if is_sup:
            reason = "PinMAME NVRAM"
            if resolved.casefold() != active_rom.casefold():
                reason += f" (alias -> {resolved})"
            if nv_file is None:
                reason += " [no .nv yet]"
            return DetectedScoreSource(
                kind="nvram",
                rom_field=active_rom,
                game_type=None,
                resolved_rom=resolved,
                supported=True,
                score_file=nv_file,
                reason=reason,
            )
        return DetectedScoreSource(
            kind="unsupported",
            rom_field=active_rom,
            game_type=None,
            resolved_rom=resolved,
            supported=False,
            score_file=nv_file,
            reason=f"PinMAME ROM '{resolved}' not in PINemHi supported.txt",
        )

    # 2. Check VPReg.stg (UltraDMD / FlexDMD / Original tables calling SaveValue/LoadValue)
    # Candidate keys: script vpreg_keys first, then active_rom / game_name_literals
    vpreg_candidates: list[str] = []
    for k in list(info.vpreg_keys) + ([active_rom] if active_rom else []) + list(info.game_name_literals):
        k_clean = k.strip()
        if k_clean and k_clean.casefold() not in {x.casefold() for x in vpreg_candidates}:
            vpreg_candidates.append(k_clean)

    # First pass: prefer a key that actually exists in VPReg.stg with extractable high scores
    for cand in vpreg_candidates:
        if cand.casefold() in storages:
            orig_key, streams = storages[cand.casefold()]
            vp_res = _extract_vpreg_scores_from_streams(streams)
            if vp_res:
                style, _entries = vp_res
                return DetectedScoreSource(
                    kind="vpreg",
                    rom_field=orig_key,
                    game_type="UltraDMD" if style == "ultradmd" else None,
                    resolved_rom=orig_key,
                    supported=True,
                    score_file=vpreg_path,
                    reason=f"VPReg.stg key '{orig_key}' ({'UltraDMD' if style == 'ultradmd' else 'EM'} scores present)",
                )

    # Second pass: check PostIt .txt files in User/ before falling back to unplayed VPReg keys
    txt_candidates: list[str] = []
    for q in info.quoted:
        q_clean = q.strip().replace("\\", "/")
        base = q_clean.rsplit("/", 1)[-1]
        if base.lower().endswith(".txt") and not _NON_POSTIT_TXT_RE.search(base):
            if base.casefold() not in {x.casefold() for x in txt_candidates}:
                txt_candidates.append(base)
    for fname in txt_candidates:
        p = _find_case_insensitive_file(user_dir, fname)
        if p is not None and extract_postit_scores(p):
            return DetectedScoreSource(
                kind="postit",
                rom_field=p.name,
                game_type=None,
                resolved_rom=p.name,
                supported=True,
                score_file=p,
                reason=f"PostIt score file '{p.name}'",
            )

    # Third pass: unplayed original with SaveValue/LoadValue referencing HighScore keys in script
    if vpreg_candidates and re.search(r"(?i)HighScore1|HiScore", script):
        chosen = vpreg_candidates[0]
        # Prefer canonical casing if already present in VPReg.stg (even if scores haven't been written yet)
        if chosen.casefold() in storages:
            chosen = storages[chosen.casefold()][0]
        return DetectedScoreSource(
            kind="vpreg",
            rom_field=chosen,
            game_type="UltraDMD",
            resolved_rom=chosen,
            supported=True,
            score_file=vpreg_path if vpreg_path.is_file() else None,
            reason=f"VPReg.stg key '{chosen}' (from script; awaiting first score)",
        )

    # Fourth pass: PostIt .txt referenced in script with Loadhs/Savehs even if not yet created on disk
    if txt_candidates and re.search(r"(?i)\b(?:Loadhs|Savehs|HighScore|HISCORE)\b", script):
        chosen_txt = txt_candidates[0]
        return DetectedScoreSource(
            kind="postit",
            rom_field=chosen_txt,
            game_type=None,
            resolved_rom=chosen_txt,
            supported=True,
            score_file=_find_case_insensitive_file(user_dir, chosen_txt),
            reason=f"PostIt file '{chosen_txt}' (from script; awaiting first score)",
        )

    if info.uses_vpinspa:
        return DetectedScoreSource(
            kind="unsupported",
            rom_field=active_rom,
            game_type=None,
            reason="VPinSPA / Stern Spike table (not supported by PINemHi)",
        )

    return DetectedScoreSource(
        kind="unsupported",
        rom_field=active_rom,
        game_type=None,
        reason="No PinMAME/VPReg/PostIt high-score storage detected",
    )


def extract_nvram_scores_text(
    nv_file: Path,
    resolved_rom: str,
    pinemhi_dir: Path,
) -> str | None:
    """Run ``PINemHi.exe`` against a temporary ``pinemhi.ini`` (handling aliased ``.nv`` names)."""
    exe = pinemhi_dir / "PINemHi.exe"
    if not exe.is_file():
        exe = pinemhi_dir / "pinemhi.exe"
    if not exe.is_file() or not nv_file.is_file():
        return None
    with tempfile.TemporaryDirectory(prefix="vpx109_pinemhi_") as tmp:
        tmp_dir = Path(tmp)
        target_nv_name = f"{resolved_rom}.nv"
        if nv_file.name.casefold() == target_nv_name.casefold():
            vp_dir = nv_file.parent
            run_nv = nv_file.name
        else:
            # Aliased NVRAM (e.g. afm_113bw.nv -> afm_113b.nv) staged cleanly in scratch dir
            shutil.copy2(nv_file, tmp_dir / target_nv_name)
            vp_dir = tmp_dir
            run_nv = target_nv_name

        ini_text = (
            "[paths]\n"
            f"VP={vp_dir}{os.sep}\n"
            "FP=C:\\Future Pinball\\fpRAM\\\n"
            "[options]\n"
            "replays=1\n"
            "hiscores=1\n"
            "buyins=0\n"
        )
        (tmp_dir / "pinemhi.ini").write_text(ini_text, encoding="utf-8")
        res = subprocess.run(
            [str(exe), run_nv],
            cwd=str(tmp_dir),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        out = (res.stdout or "").strip()
        if not out or "not supported" in out.lower() or "error" in out.lower()[:40]:
            return None
        return out + "\n"


def generate_score_video(
    *,
    score_text: str,
    cache_key: str,
    game_name: str,
    pinemhi_text_dir: Path,
    popmedia_dmd_dir: Path,
    scripts_dir: Path,
    video_font: str,
    video_python: str,
    text_color: str,
    text_speed: int,
    force: bool,
    dry_run: bool,
) -> str:
    """Compare ``score_text`` against ``<cache_key>-done.txt`` and run ``text_to_video.py`` if changed."""
    safe_key = re.sub(r'[<>:"/\\|?*]+', "_", cache_key.strip())
    done_path = pinemhi_text_dir / f"{safe_key}-done.txt"
    tmp_txt = pinemhi_text_dir / f"{safe_key}.txt"
    out_mp4 = popmedia_dmd_dir / f"{game_name}.mp4"
    new_mp4 = popmedia_dmd_dir / f"{game_name}-new.mp4"

    if not force and out_mp4.is_file() and done_path.is_file():
        prev = done_path.read_text(encoding="utf-8", errors="ignore").replace("\r\n", "\n")
        if prev == score_text.replace("\r\n", "\n"):
            return "unchanged"

    if dry_run:
        return "would-generate" if not out_mp4.is_file() else "would-update"

    pinemhi_text_dir.mkdir(parents=True, exist_ok=True)
    popmedia_dmd_dir.mkdir(parents=True, exist_ok=True)
    tmp_txt.write_text(score_text, encoding="utf-8")

    video_script = scripts_dir / "text_to_video.py"
    if not video_script.is_file():
        raise FileNotFoundError(f"text_to_video.py not found at {video_script}")

    # MoviePy expects escaped backslashes in Windows font paths
    font_arg = video_font.replace("\\", "\\\\") if "\\" in video_font and "\\\\" not in video_font else video_font
    cmd = [
        video_python,
        str(video_script),
        "--text_color",
        text_color,
        "--text_speed",
        str(text_speed),
        str(tmp_txt),
        str(new_mp4),
        font_arg,
    ]
    subprocess.run(cmd, check=True, timeout=180)
    if new_mp4.is_file():
        os.replace(new_mp4, out_mp4)
    os.replace(tmp_txt, done_path)
    return "generated"


def _remap_win_path(raw: str, scan_root: Path | None) -> Path:
    """Resolve a Popper DB path (supporting offline backup drives via ``--scan-root``)."""
    p = Path(raw)
    if p.exists() or scan_root is None:
        return p
    cleaned = raw.replace("\\", "/")
    if len(cleaned) >= 3 and cleaned[1] == ":":
        rel = cleaned[2:].lstrip("/")
        cand = scan_root / rel
        if cand.exists():
            return cand
    return p


def _select_vpx_emulators(conn: sqlite3.Connection, emu_filter: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT EMUID, EmuName, DirGames, DirMedia, EmuLaunchDir, GamesExt FROM Emulators ORDER BY EMUID"
    ).fetchall()
    selected: list[dict[str, Any]] = []
    filt = (emu_filter or "all").strip().lower()
    for emuid, name, dir_games, dir_media, launch_dir, ext in rows:
        name_s = (name or "").strip()
        ext_s = (ext or "").strip().lower()
        is_vpx = ("visual pinball" in name_s.lower() or "vpx" in name_s.lower() or "vpx" in ext_s)
        if not is_vpx:
            continue
        is_109 = "10.9" in name_s or "109" in (dir_games or "").lower()
        if filt == "10.9" and not is_109:
            continue
        if filt == "10.8" and is_109:
            continue
        if filt.isdigit() and int(filt) != int(emuid):
            continue
        selected.append(
            {
                "emuid": int(emuid),
                "name": name_s,
                "dir_games": (dir_games or "").strip(),
                "dir_media": (dir_media or "").strip(),
                "launch_dir": (launch_dir or "").strip(),
                "is_109": is_109,
            }
        )
    return selected


def run_single_table(args: argparse.Namespace) -> int:
    """Fast 1-table mode for PinUP Popper's Close Script (auto-detects NVRAM / VPReg / PostIt)."""
    vpx_path = Path(args.single_table)
    game_name = args.game_name or vpx_path.stem
    is_109 = (vpx_path.parent / "pinmame").is_dir() or (vpx_path.parent / "user").is_dir()
    legacy_root = Path(args.legacy_vpx_root) if args.legacy_vpx_root else (None if is_109 else vpx_path.parent.parent)
    pinemhi_dir = Path(args.pinemhi_dir)
    supported = load_pinemhi_supported(pinemhi_dir)

    det = detect_table_score_source(
        vpx_path,
        is_109=is_109,
        legacy_vpx_root=legacy_root,
        supported_roms=supported,
    )
    if not det.supported or det.score_file is None:
        print(f"[skip] {game_name}: {det.reason}")
        return 0

    score_text: str | None = None
    if det.kind == "nvram":
        score_text = extract_nvram_scores_text(det.score_file, det.resolved_rom or det.rom_field, pinemhi_dir)
    elif det.kind == "vpreg":
        entries = extract_vpreg_scores(det.score_file, det.rom_field)
        if entries:
            score_text = format_high_scores_text(entries)
    elif det.kind == "postit":
        entries = extract_postit_scores(det.score_file)
        if entries:
            score_text = format_high_scores_text(entries)

    if not score_text:
        print(f"[skip] {game_name}: no high scores readable yet ({det.reason})")
        return 0

    status = generate_score_video(
        score_text=score_text,
        cache_key=f"{game_name}__{det.rom_field}",
        game_name=game_name,
        pinemhi_text_dir=pinemhi_dir / "Text",
        popmedia_dmd_dir=Path(args.popmedia_dmd),
        scripts_dir=Path(args.scripts_dir),
        video_font=args.video_font,
        video_python=args.video_python,
        text_color=args.text_color,
        text_speed=args.text_speed,
        force=bool(args.force_generate),
        dry_run=not bool(args.execute),
    )
    print(f"[{status}] {game_name} ({det.kind}: {det.rom_field})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Automatically sync PinUP Popper ROM/GameType high-score metadata and batch-generate DMD high-score videos."
    )
    p.add_argument(
        "--popper-db",
        default=os.path.join(DEFAULT_POPPER_ROOT, "PUPDatabase.db"),
        help=f"Path to PUPDatabase.db (default: {DEFAULT_POPPER_ROOT}\\PUPDatabase.db)",
    )
    p.add_argument(
        "--emulator",
        default="all",
        help="Which VPX emulator(s) to sync: 'all' (default), '10.9', '10.8', or a numeric EMUID",
    )
    p.add_argument(
        "--scan-root",
        default=None,
        help="Optional backup drive/folder root to remap Windows paths in PUPDatabase.db when testing offline",
    )
    p.add_argument(
        "--sync-db",
        action="store_true",
        help="Update Games.ROM and Games.GameType in PUPDatabase.db (preview only unless --execute is also passed)",
    )
    p.add_argument(
        "--overwrite",
        action="store_true",
        help="With --sync-db, also overwrite existing non-empty Games.ROM values when script detection disagrees",
    )
    p.add_argument(
        "--generate",
        action="store_true",
        help="Generate missing or updated high-score .mp4 videos in POPMedia\\...\\DMD",
    )
    p.add_argument(
        "--force-generate",
        action="store_true",
        help="Regenerate high-score .mp4 videos even if scores match *-done.txt",
    )
    p.add_argument(
        "--refresh-supported",
        action="store_true",
        help="Run PINemHi.exe -lr > supported.txt before scanning",
    )
    p.add_argument(
        "--execute",
        action="store_true",
        help="Apply DB updates and/or generate videos (default is read-only dry-run preview)",
    )
    p.add_argument("--pinemhi-dir", default=DEFAULT_PINEMHI_DIR, help="Path to PINemHi folder")
    p.add_argument("--scripts-dir", default=DEFAULT_POPPER_SCRIPTS, help="Path to folder containing text_to_video.py")
    p.add_argument("--popmedia-dmd", default=DEFAULT_POPMEDIA_DMD, help="Output folder for DMD high-score .mp4 files")
    p.add_argument("--video-font", default=DEFAULT_VIDEO_FONT, help="TrueType font path for text_to_video.py")
    p.add_argument("--video-python", default="python", help="Python executable with moviepy installed (default: python)")
    p.add_argument("--text-color", default="#ff5820", help="Scrolling text color (default: #ff5820)")
    p.add_argument("--text-speed", type=int, default=120, help="Scrolling speed in px/s (default: 120)")
    p.add_argument("--only", action="append", default=[], help="Limit to specific GameName(s) (repeatable)")
    p.add_argument("--single-table", default=None, help="Run fast single-table close-script mode for one .vpx path")
    p.add_argument("--game-name", default=None, help="Popper [GAMENAME] for --single-table mode")
    p.add_argument("--legacy-vpx-root", default=None, help="Optional legacy Visual Pinball root for 10.8 --single-table")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.single_table:
        return run_single_table(args)

    # Default action when neither --sync-db nor --generate is specified: dry-run DB sync audit
    do_sync_db = bool(args.sync_db) or not bool(args.generate)
    do_generate = bool(args.generate)
    dry_run = not bool(args.execute)
    scan_root = Path(args.scan_root) if args.scan_root else None

    db_path = Path(args.popper_db)
    if not db_path.is_file():
        print(f"Error: PUPDatabase.db not found at {db_path}", file=sys.stderr)
        return 1

    pinemhi_dir = Path(args.pinemhi_dir)
    if args.refresh_supported and not dry_run:
        supported = refresh_pinemhi_supported(pinemhi_dir)
        print(f"Refreshed {pinemhi_dir / 'supported.txt'} ({len(supported)} ROMs)")
    else:
        supported = load_pinemhi_supported(pinemhi_dir)

    if do_sync_db and not dry_run:
        running = core.is_popper_running()
        if running:
            print(
                f"Error: PinUP Popper is currently running ({', '.join(running)}). "
                "Close Popper before updating PUPDatabase.db.",
                file=sys.stderr,
            )
            return 2

    uri = f"file:{db_path}?mode=ro" if dry_run or not do_sync_db else None
    conn = sqlite3.connect(uri, uri=True) if uri else sqlite3.connect(str(db_path))
    try:
        emulators = _select_vpx_emulators(conn, args.emulator)
        if not emulators:
            print(f"No matching Visual Pinball X emulators found in {db_path} for --emulator {args.emulator!r}")
            return 1

        only_set = {s.casefold() for s in args.only}
        db_updates: list[tuple[int, str, str, str | None, str, str | None, str]] = []
        gen_stats = {"generated": 0, "would-generate": 0, "would-update": 0, "unchanged": 0, "skipped": 0, "errors": 0}
        summary = {"nvram": 0, "vpreg": 0, "postit": 0, "unsupported": 0, "missing_vpx": 0, "already_ok": 0}

        for emu in emulators:
            dir_games = _remap_win_path(emu["dir_games"], scan_root)
            legacy_root = _remap_win_path(emu["launch_dir"], scan_root) if emu["launch_dir"] else dir_games.parent
            is_109 = bool(emu["is_109"])
            print(f"\n=== Emulator {emu['emuid']}: {emu['name']} ({'VPX 10.9' if is_109 else 'VPX 10.8'}) ===")
            print(f"    DirGames: {dir_games}")

            # Cache shared 10.8 VPReg.stg and aliases once per emulator
            shared_vpreg = None
            legacy_aliases = None
            if not is_109:
                vpreg_108 = legacy_root / "User" / "VPReg.stg"
                if vpreg_108.is_file():
                    try:
                        shared_vpreg = core.read_vpreg_storages(vpreg_108)
                    except Exception:
                        shared_vpreg = {}
                vpm_dir = legacy_root / "VPinMAME"
                if vpm_dir.is_dir():
                    legacy_aliases = _load_alias_map(core.discover_alias_files(vpm_dir))

            rows = conn.execute(
                "SELECT GameID, GameName, GameFileName, ROM, GameType FROM Games WHERE EMUID = ? ORDER BY GameName",
                (emu["emuid"],),
            ).fetchall()

            total_rows = len(rows)
            for row_idx, (game_id, game_name, game_file, cur_rom, cur_gtype) in enumerate(rows, start=1):
                if not only_set and total_rows >= 50 and (row_idx % 25 == 0 or row_idx == total_rows):
                    print(f"    Scanning tables... {row_idx}/{total_rows}", flush=True)
                gname = (game_name or "").strip()
                gfile = (game_file or "").strip()
                if only_set and gname.casefold() not in only_set and Path(gfile).stem.casefold() not in only_set:
                    continue

                vpx_path = dir_games / gfile.replace("\\", os.sep)
                det = detect_table_score_source(
                    vpx_path,
                    is_109=is_109,
                    legacy_vpx_root=legacy_root,
                    supported_roms=supported,
                    shared_vpreg_storages=shared_vpreg,
                    legacy_aliases=legacy_aliases,
                )
                summary[det.kind] = summary.get(det.kind, 0) + 1

                cur_rom_s = (cur_rom or "").strip()
                cur_gt_s = (cur_gtype or "").strip()

                # Decide DB update
                if do_sync_db and det.supported and det.rom_field:
                    new_rom = cur_rom_s
                    new_gt = cur_gt_s
                    if not cur_rom_s or (args.overwrite and cur_rom_s.casefold() != det.rom_field.casefold()):
                        new_rom = det.rom_field
                    # Only align GameType='UltraDMD' when the ROM actually matches the detected VPReg key
                    # (never break an existing PostIt .txt or mismatched manual ROM entry).
                    if (
                        det.game_type == "UltraDMD"
                        and new_rom.casefold() == det.rom_field.casefold()
                        and cur_gt_s.casefold() != "ultradmd"
                    ):
                        new_gt = "UltraDMD"

                    if new_rom != cur_rom_s or new_gt != cur_gt_s:
                        db_updates.append((int(game_id), gname, cur_rom_s, cur_gt_s, new_rom, new_gt, det.reason))
                    else:
                        summary["already_ok"] += 1

                # Optionally generate/refresh DMD high-score video
                if do_generate:
                    if not det.supported or det.score_file is None:
                        gen_stats["skipped"] += 1
                        continue
                    try:
                        score_text: str | None = None
                        if det.kind == "nvram":
                            score_text = extract_nvram_scores_text(
                                det.score_file, det.resolved_rom or det.rom_field, pinemhi_dir
                            )
                        elif det.kind == "vpreg":
                            entries = extract_vpreg_scores(det.score_file, det.rom_field)
                            if entries:
                                score_text = format_high_scores_text(entries)
                        elif det.kind == "postit":
                            entries = extract_postit_scores(det.score_file)
                            if entries:
                                score_text = format_high_scores_text(entries)

                        if not score_text:
                            gen_stats["skipped"] += 1
                            continue

                        dmd_dir = Path(args.popmedia_dmd)
                        if emu["dir_media"] and args.popmedia_dmd == DEFAULT_POPMEDIA_DMD:
                            remapped_media = _remap_win_path(emu["dir_media"], scan_root)
                            if (remapped_media / "DMD").is_dir():
                                dmd_dir = remapped_media / "DMD"

                        st = generate_score_video(
                            score_text=score_text,
                            cache_key=f"{gname}__{det.rom_field}",
                            game_name=gname,
                            pinemhi_text_dir=pinemhi_dir / "Text",
                            popmedia_dmd_dir=dmd_dir,
                            scripts_dir=Path(args.scripts_dir),
                            video_font=args.video_font,
                            video_python=args.video_python,
                            text_color=args.text_color,
                            text_speed=args.text_speed,
                            force=bool(args.force_generate),
                            dry_run=dry_run,
                        )
                        gen_stats[st] = gen_stats.get(st, 0) + 1
                        if st != "unchanged":
                            print(f"  [{st:14s}] {gname} ({det.kind}: {det.rom_field})")
                    except Exception as exc:
                        gen_stats["errors"] += 1
                        print(f"  [error         ] {gname}: {exc}", file=sys.stderr)

        # Print DB sync report and optionally apply
        if do_sync_db:
            print(f"\n--- PUPDatabase.db High-Score Sync ({'DRY-RUN' if dry_run else 'EXECUTING'}) ---")
            if not db_updates:
                print("  All supported tables already have up-to-date ROM / GameType fields!")
            else:
                for gid, gname, old_r, old_gt, new_r, new_gt, reason in db_updates:
                    changes = []
                    if old_r != new_r:
                        changes.append(f"ROM: {old_r or '(empty)'!r} -> {new_r!r}")
                    if old_gt != new_gt:
                        changes.append(f"GameType: {old_gt or '(empty)'!r} -> {new_gt!r}")
                    print(f"  GameID {gid:4d} | {gname[:42]:42s} | {', '.join(changes)}  [{reason}]")

                if not dry_run:
                    bak = core.backup_popper_db(db_path)
                    print(f"\nCreated SQLite backup: {bak}")
                    for gid, _gname, _old_r, _old_gt, new_r, new_gt, _reason in db_updates:
                        conn.execute(
                            "UPDATE Games SET ROM = ?, GameType = ? WHERE GameID = ?",
                            (new_r, new_gt, gid),
                        )
                    conn.commit()
                    print(f"Updated {len(db_updates)} row(s) in {db_path}.")
                else:
                    print(f"\n{len(db_updates)} row(s) ready to update. Re-run with --sync-db --execute to apply.")

        print(
            "\nSummary: "
            f"nvram={summary['nvram']}, vpreg={summary['vpreg']}, postit={summary['postit']}, "
            f"unsupported={summary['unsupported']}, missing_vpx={summary['missing_vpx']}, "
            f"already_ok={summary['already_ok']}, db_updates={len(db_updates)}"
        )
        if do_generate:
            print(
                "Videos:  "
                f"generated={gen_stats['generated']}, would_generate={gen_stats['would-generate']}, "
                f"would_update={gen_stats['would-update']}, unchanged={gen_stats['unchanged']}, "
                f"skipped={gen_stats['skipped']}, errors={gen_stats['errors']}"
            )
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
