"""Core constants, regex patterns, dataclasses, and shared filesystem helpers."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

__version__ = "1.3.0-rc16"

# Built-in Windows paths. A Popper emulator path that exists on disk is
# preferred, and an explicit flag wins over both. Child folders follow
# --source-vpx or --source-vpinmame when that parent flag is set and the
# child flag is left unset.
DEFAULT_SOURCE_VPX = r"C:\Visual Pinball"

DEFAULT_SOURCE_TABLES = r"C:\Visual Pinball\Tables"

DEFAULT_SOURCE_MUSIC = r"C:\Visual Pinball\Music"

DEFAULT_SOURCE_USER = r"C:\Visual Pinball\User"

DEFAULT_SOURCE_SCRIPTS = r"C:\Visual Pinball\Scripts"

DEFAULT_SOURCE_POV = r"C:\Visual Pinball\POV"

DEFAULT_SOURCE_VPINMAME = r"C:\Visual Pinball\VPinMAME"

DEFAULT_SOURCE_ROMS = r"C:\Visual Pinball\VPinMAME\roms"

DEFAULT_SOURCE_NVRAM = r"C:\Visual Pinball\VPinMAME\nvram"

DEFAULT_SOURCE_CFG = r"C:\Visual Pinball\VPinMAME\cfg"

DEFAULT_SOURCE_ALTSOUND = r"C:\Visual Pinball\VPinMAME\altsound"

DEFAULT_SOURCE_ALTCOLOR = r"C:\Visual Pinball\VPinMAME\altcolor"

DEFAULT_SOURCE_SAMPLES = r"C:\Visual Pinball\VPinMAME\samples"

DEFAULT_SOURCE_VPMALIAS = r"C:\Visual Pinball\VPinMAME\VPMAlias.txt"

DEFAULT_POPPER_MEDIA = r"C:\PinUPSystem\POPMedia\Visual Pinball X"

DEFAULT_PUPVIDEOS = r"C:\PinUPSystem\PUPVideos"

DEFAULT_POPPER_DB = r"C:\PinUPSystem\PUPDatabase.db"

DEFAULT_DEST_TABLES = r"C:\VisualPinball109\Tables"

DEFAULT_CONFIG_NAME = "migrate_vpx109.ini"

CABINET_PROFILES: tuple[str, ...] = ("3-screen", "desktop")


def normalize_cabinet_profile(value: str | None) -> str:
    """Normalize a setup profile name to ``'3-screen'`` or ``'desktop'``."""

    low = (value or "").strip().casefold()
    if low in {"desktop", "1-screen", "1screen", "dt", "single", "single-screen"}:
        return "desktop"
    return "3-screen"


def parse_rect_4(value: Any) -> tuple[int, int, int, int] | None:
    """Parse ``'X,Y,W,H'`` or a 4-item sequence into ``(x, y, w, h)`` with positive width/height."""

    if value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 4:
        try:
            x, y, w, h = (int(round(float(v))) for v in value)
            return (x, y, w, h) if w > 0 and h > 0 else None
        except (TypeError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    parts = [p.strip() for p in re.split(r"[,;\s]+", text) if p.strip()]
    if len(parts) != 4:
        return None
    try:
        x, y, w, h = (int(round(float(p))) for p in parts)
        return (x, y, w, h) if w > 0 and h > 0 else None
    except ValueError:
        return None


def format_rect_4(rect: tuple[int, int, int, int] | None) -> str:
    """Format ``(x, y, w, h)`` as ``'X,Y,W,H'`` (or empty string when None)."""

    if rect is None:
        return ""
    return f"{int(rect[0])},{int(rect[1])},{int(rect[2])},{int(rect[3])}"

# Shipped with VPX. Referenced by GetTextFile, but they belong to the 10.9
# install rather than to one table. Names are compared case-insensitively.
CORE_VBS = {
    "core.vbs",
    "controller.vbs",
    "vpmkeys.vbs",
    "b2s.vbs",
    "wpc.vbs",
    "wpc_ph.vbs",
    "s11.vbs",
    "s4.vbs",
    "s6.vbs",
    "s7.vbs",
    "s8.vbs",
    "de.vbs",
    "de2.vbs",
    "sam.vbs",
    "sega.vbs",
    "sega2.vbs",
    "stern.vbs",
    "sys80.vbs",
    "sys80a.vbs",
    "bally.vbs",
    "ballyg.vbs",
    "gts1.vbs",
    "gts3.vbs",
    "atari.vbs",
    "capcom.vbs",
    "hankin.vbs",
    "inder.vbs",
    "jvh.vbs",
    "ltd.vbs",
    "nuova.vbs",
    "peyper.vbs",
    "sleic.vbs",
    "taito.vbs",
    "zac.vbs",
    "zac1.vbs",
    "zac2.vbs",
    "play1.vbs",
    "play2.vbs",
    "play4.vbs",
    "mac.vbs",
    "mrgame.vbs",
    "spinball.vbs",
    "gameplan.vbs",
    "6803.vbs",
}

# Popper folder name -> the type prefix VPX 10.9 FileLayout.md expects.
# Any other media folder is copied under its on-disk name. Menu and System
# are launcher assets, not per-table media.
MEDIA_TYPES = {
    "backglass": "Backglass",
    "playfield": "Playfield",
    "wheel": "Wheel",
    "scoreview": "ScoreView",
    "dmd": "DMD",
    "fulldmd": "FullDMD",
    "audio": "Audio",
    "audiolaunch": "AudioLaunch",
    "gamehelp": "GameHelp",
    "gameinfo": "GameInfo",
    "loading": "Loading",
    "menu": "Menu",
    "topper": "Topper",
}

# Priority order of Popper media folders mapped to VPX 10.9 Frontend's `(ScoreView)` browsing slot.
# Only 16:9 full-screen ScoreView / FullDMD / Menu media belong here; POPMedia\DMD holds browsing-only
# 4:1 high-score/attract clips and must NEVER be promoted to `(ScoreView)` or treated as FullDMD.
SCOREVIEW_BROWSING_FOLDERS = ("scoreview", "fulldmd", "menu")

SIDECAR_SUFFIXES = {".directb2s", ".b2spro", ".ini", ".res", ".info", ".vbs", ".pdf", ".png", ".txt", ".jpg"}

B2S_BACKGLASS_SUFFIXES: tuple[str, ...] = (".b2spro", ".directb2s")

B2SPRO_DISPLAYS_SUFFIX = ".b2spro.displays.xml"

AUDIO_EXT = {".mp3", ".ogg", ".wav", ".wma", ".flac"}

SERUM_EXT = {".crz", ".crom", ".cromc"}

VNI_EXT = {".vni", ".pal", ".pac"}

SKIP_COLOR_EXT = {".bak", ".ds_store"}

USER_DENY = {"log.txt", "user.txt", "vpreg.stg", "vpsaveedit.exe"}

VPM_HW_VBS = CORE_VBS - {"core.vbs", "controller.vbs", "vpmkeys.vbs", "b2s.vbs"}

PATH_IDENTS = {
    "curdir",
    "userdirectory",
    "tablesdirectory",
    "tablesdir",
    "tablename",
    "directory",
    "gamedirectory",
    "getmusicfolder",
    "musicdirectory",
    "musicdir",
}

GENERIC_DMD_NAMES = {"flexdmd", "ultradmd", "dmd"}

PUP_PLACEHOLDERS = {"pup-pack_name", "yourgame", "puppackname", "puppack_name"}

NIX_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}

NIX_VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm"}

MUTABLE_KINDS = {
    "nvram",
    "cfg",
    "vpreg",
    "ini",
    "info",
    "alias",
    "user",
    "nix",
    "nix_bg",
    "pup_fulldmd_cfg",
    "directb2s_mutable",
    "directb2s_overlay",
    "b2s_overlay_meta",
    "pac_convert",
}

SCRIPT_START = re.compile(
    r"(?i)(?:option\s+explicit|executeglobal\s+gettextfile|(?<![\w])cgamename\s*=|sub\s+table\d*_init)"
)

ASSIGN_RE = re.compile(
    r'(?i)^\s*(?:(?:Public|Private|Dim)\s+)?(?:Const\s+)?([A-Za-z_][\w]*)\s*=\s*(.+)$'
)

CGAME_ASSIGN_RE = re.compile(
    r'(?i)(?:^|\b(?:Public|Private|Dim|Const|Then)\s+)cGameName\s*=\s*(.+)$'
)

CGAME_COMPARE_RE = re.compile(r'(?i)\b(?:If|ElseIf)\b[^:]*\bcGameName\s*=\s*"([^"]+)"')

GAMENAME_ASSIGN_RE = re.compile(r'(?i)\.GameName\s*=\s*(.+)$')

PUP_RE = re.compile(r'(?i)(?:^|\b(?:Public|Private|Dim|Const|Then)\s+)cPuPPack\s*=\s*(.+)$')

PUP_B2SINIT_RE = re.compile(r'(?i)PuPlayer\.B2SInit\s*(?:\(\s*)?""\s*,\s*([^,)\r\n]+)')

PUP_INIT_RE = re.compile(r'(?i)PuPlayer\.Init\s*(?:\(\s*)?([^,)\r\n]+)')

PLAYMUSIC_CALL_RE = re.compile(r"(?i)(?<![\w])PlayMusic\b(?:\s*\(\s*|\s+)(.+)$")

PLAYMUSIC_LITERAL_RE = re.compile(r'(?i)(?<![\w])PlayMusic\s*(?:\(\s*)?"[^"]+"\s*(?:,|\)|$)')

PUP_AUDIO_CALL_RE = re.compile(r"(?i)(?<![\w])(?:playmedia|pup_audio\w*|puplayer\.|playsound\w*)\b")

AUDIO_QUOTE_RE = re.compile(r'(?i)"([^"]+\.(?:mp3|ogg|wav|wma|flac))"')

GETTEXT_RE = re.compile(r'(?i)GetTextFile\s*\(\s*"([^"]+)"')

PROJECT_RE = re.compile(r"(?i)(?:SetProjectFolder\s+|\.ProjectFolder\s*=\s*)(.+)$")

QUOTE_RE = re.compile(r'"([^"]*)"')

SAVEVALUE_CALL_RE = re.compile(r"(?i)(?<![\w])(?:SaveValue|LoadValue)\s*(?:\(\s*|\s+)([^,\r\n]+)")

SAVEVALUE_RE = re.compile(r"(?i)(?<![\w])(?:SaveValue|LoadValue)\b")

VPINSPA_RE = re.compile(r'(?i)CreateObject\s*\(\s*"VPinSPA\.Controller"\s*\)')

VPMU_RE = re.compile(r'(?i)(?:CreateObject\s*\(\s*"VPMU\.Controller"\s*\)|"\s*(?:spike2|cgc)\.vbs\s*")')

VPMU_DISPLAY_RESOLUTIONS: tuple[tuple[int, int, str], ...] = (
    (1360, 768, "Stern SPIKE 2 (85:48)"),
    (1280, 720, "16:9 HD / Spooky / FullHD"),
    (1366, 768, "1366x768 LCD (683:384)"),
    (1280, 390, "Pedretti FunHouse 2.0 / Whirlwind Total Chaos"),
    (1920, 445, "Pedretti TOTAN 2.0"),
    (1280, 800, "16:10 LCD"),
    (1024, 600, "1024x600 LCD"),
    (640, 480, "4:3 LCD / CRT"),
)

FLEXDMD_RE = re.compile(r'(?i)(?:CreateObject\s*\(\s*"FlexDMD\.FlexDMD"\s*\)|\bFlexDMD\s*\.\s*(?:Run|Init|GameName)\b)')

ULTRADMD_RE = re.compile(r'(?i)(?:CreateObject\s*\(\s*"UltraDMD\.DMDObject"\s*\)|\bLoadUltraDMD\b|\bUltraDMD\s*\.\s*(?:Init|SetProjectFolder)\b)')

LOADVPM_CALL_RE = re.compile(r"(?i)^(?:Call\s+)?LoadVPM\b")

SELECT_CASE_RE = re.compile(r"(?i)^Select\s+Case\s+([A-Za-z_][\w]*)\b")

CASE_RE = re.compile(r"(?i)^Case\s+(.+)$")

IF_EQ_RE = re.compile(r"(?i)^(?:If|ElseIf)\s+([A-Za-z_][\w]*)\s*=\s*([^\s]+)\s+Then(?:\s+(.*))?$")

ELSE_RE = re.compile(r"(?i)^Else(?:\s+(.*))?$")

END_IF_RE = re.compile(r"(?i)^End\s+If\b")

END_SELECT_RE = re.compile(r"(?i)^End\s+Select\b")

MUSIC_DIR_VAR_RE = re.compile(r"(?i)^(?:MusicSubDirectory|MusicDirectory|MusicFolder|MusicDir)$")

ROM_TOKEN_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*[A-Za-z0-9_-]$")


def clean_rom_name(value: object) -> str:
    """Normalize a PinMAME ROM identifier (strip whitespace, ``.zip``, and stray punctuation)."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    raw = raw.strip(".,;:")
    if raw.casefold().endswith(".zip"):
        raw = raw[:-4].strip()
    return raw.strip(".,;:")

CONTROL_RE = re.compile(
    r"(?i)^(if|elseif|else|for|while|select|case|call|with|sub|function|end|loop|next|wend|exit|dim|redim|set)\b"
)


@dataclass
class ScriptInfo:
    """What one VBScript (a table, or a script it includes) asked for."""

    roms: list[str] = field(default_factory=list)
    conditional_roms: list[str] = field(default_factory=list)
    alternate_roms: list[str] = field(default_factory=list)
    game_name_literals: list[str] = field(default_factory=list)
    pup_packs: list[str] = field(default_factory=list)
    music: list[str] = field(default_factory=list)
    music_folders: list[str] = field(default_factory=list)
    music_prefixes: list[str] = field(default_factory=list)
    dynamic_music: int = 0
    includes: list[str] = field(default_factory=list)
    project_folders: list[str] = field(default_factory=list)
    quoted: list[str] = field(default_factory=list)
    vpreg_keys: list[str] = field(default_factory=list)
    uses_vpreg: bool = False
    uses_vpinmame: bool = False
    uses_vpinspa: bool = False
    uses_vpmu: bool = False
    uses_flex_or_ultradmd: bool = False


@dataclass
class Transfer:
    action: str  # COPY, MOVE, LINK, CREATE, UPDATE, EXTRACT, or REMOVE
    source: Path | None
    dest: Path
    kind: str
    note: str = ""
    shared: bool = False
    payload: bytes | None = None
    merge_sections: list[tuple[str, dict[str, str], str]] = field(default_factory=list)
    already_exists: bool = False
    status: str = ""
    size_bytes: int = 0


@dataclass
class TablePlan:
    stem: str
    vpx: Path
    dest_dir: Path
    rom: str | None = None
    rom_source: str = ""
    base_rom: str | None = None
    parent_roms: list[str] = field(default_factory=list)
    alternate_roms: list[str] = field(default_factory=list)
    pup_pack: str | None = None
    pup_explicit: bool = False
    pup_dir: Path | None = None
    transfers: list[Transfer] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    shared_overrides: list[str] = field(default_factory=list)
    source_keys: set[str] = field(default_factory=set)
    selected: bool = True
    error: str = ""
    used_popper: bool = False
    size_bytes: int = 0
    new_disk_bytes: int = 0


@dataclass
class SizeEstimate:
    """Mode-aware migration disk space estimates across all selected tables."""

    total_bytes: int = 0
    copy_bytes: int = 0
    move_bytes: int = 0
    link_bytes: int = 0
    create_bytes: int = 0
    mode_label: str = "copy"

    @property
    def estimated_new_same_drive(self) -> int:
        """Extra disk space required when destination is on the same drive as source."""

        return self.copy_bytes + self.create_bytes

    @property
    def estimated_new_cross_drive(self) -> int:
        """Destination disk space required when migrating to a different drive/volume."""

        return self.total_bytes


def eprint(message: str) -> None:
    print(message, file=sys.stderr)


def source_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def resolve_under(
    explicit: str | None,
    default_path: str,
    parent: Path,
    parent_default: str,
    child: str,
) -> Path:
    """Pick an explicit path, the cabinet default, or ``parent/child``.

    An omitted flag keeps ``default_path`` while ``parent`` is still the
    cabinet default. Moving the parent (``--source-vpx`` or
    ``--source-vpinmame``) carries the unset child along.
    """

    if explicit:
        return Path(explicit)
    if source_key(parent) == source_key(Path(parent_default)):
        return Path(default_path)
    return parent / child


def choose_child(
    explicit: str | None,
    default_path: str,
    parent: Path,
    parent_default: str,
    child: str,
    parent_explicit: bool,
    db_dir: Path | None,
) -> Path:
    """Explicit flag, then an explicit parent, then a Popper directory, then the default."""

    if explicit:
        return Path(explicit)
    followed = resolve_under(None, default_path, parent, parent_default, child)
    if parent_explicit:
        return followed
    if db_dir is not None:
        return db_dir
    return followed


def existing_dir(value: str) -> Path | None:
    if not value:
        return None
    path = Path(value)
    try:
        if path.is_dir():
            return path
    except OSError:
        return None
    return None


def ignore_keys(text: str) -> set[str]:
    """Case-folded filenames and stems from a Popper IgnoreFileScan list."""

    keys: set[str] = set()
    for line in text.splitlines():
        name = line.strip().strip('"')
        if not name or name.startswith("#"):
            continue
        keys.add(name.casefold())
        keys.add(Path(name).name.casefold())
        keys.add(Path(name).stem.casefold())
    return keys


def ignored_table(path: Path, keys: set[str]) -> bool:
    return path.name.casefold() in keys or path.stem.casefold() in keys


def parse_parked_b2s(value: str | None) -> tuple[str, tuple[str, ...]]:
    """Parse ``--parked-b2s`` into ``(mode, suffixes)``.

    ``auto`` (default) content-sniffs candidate sidecars for ``<DirectB2SData``
    XML headers. ``none`` disables parked-backglass restoration. Otherwise a
    comma-separated list of suffixes (e.g. ``.BG,.directb2s.bak``) is matched.
    """

    if value is None:
        return ("auto", ())
    cleaned = value.strip()
    low = cleaned.casefold()
    if not cleaned or low == "auto":
        return ("auto", ())
    if low in {"none", "off", "false", "disabled"}:
        return ("none", ())
    suffixes: list[str] = []
    for raw in cleaned.split(","):
        part = raw.strip()
        if not part:
            continue
        if not part.startswith("."):
            part = "." + part
        suffixes.append(part.casefold())
    return ("explicit", tuple(dict.fromkeys(suffixes))) if suffixes else ("auto", ())


def is_directb2s_file(path: Path) -> bool:
    """Return True when ``path`` begins with a DirectB2S XML header."""

    try:
        with path.open("rb") as handle:
            head = handle.read(512)
    except OSError:
        return False
    return b"directb2sdata" in head.lower()


def media_folder_label(
    folder_name: str, display_name: str, skip_menu: bool = False
) -> str | None:
    """Popper media type for one folder. System is not table media; Menu is optional."""

    key = folder_name.casefold()
    if key == "system" or (skip_menu and key == "menu"):
        return None
    return MEDIA_TYPES.get(key, display_name)


def is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except (ValueError, OSError):
        return False
    return True


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


class DirCache:
    """Thread-safe case-insensitive directory listings. Listing a folder on a USB disk is slow."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, Path]] = {}
        self._lock = threading.Lock()

    def list(self, directory: Path) -> dict[str, Path]:
        key = source_key(directory)
        with self._lock:
            cached = self._entries.get(key)
        if cached is None:
            fresh: dict[str, Path] = {}
            try:
                if directory.is_dir():
                    for child in directory.iterdir():
                        fresh.setdefault(child.name.casefold(), child)
            except OSError:
                pass
            with self._lock:
                cached = self._entries.setdefault(key, fresh)
        return cached

    def resolve(self, root: Path, parts: Sequence[str]) -> Path | None:
        current = root
        for part in parts:
            current_match = self.list(current).get(part.casefold())
            if current_match is None:
                return None
            current = current_match
        return current

    def child(self, directory: Path, name: str) -> Path | None:
        return self.list(directory).get(name.casefold())


def safe_parts(relative: str) -> list[str]:
    return [part for part in re.split(r"[\\/]", relative) if part not in ("", ".", "..")]


def index_files(directory: Path, cache: DirCache) -> dict[str, Path]:
    """Map a case-folded file name to the file. The first name wins."""

    return dict(cache.list(directory)) if directory.is_dir() else {}


def zip_index(roms_dir: Path, cache: DirCache) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for name, path in index_files(roms_dir, cache).items():
        if name.endswith(".zip") and path.is_file():
            found[Path(name).stem.casefold()] = path
    return found


def stem_index(directory: Path, suffix: str, cache: DirCache) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for name, path in index_files(directory, cache).items():
        if name.endswith(suffix) and path.is_file():
            found.setdefault(Path(name).stem.casefold(), path)
    return found


def _find_child_ci(parent: Path, name: str, want_dir: bool | None = None) -> Path | None:
    """Find a direct child of ``parent`` matching ``name`` case-insensitively."""

    target = name.casefold()
    try:
        for entry in parent.iterdir():
            if entry.name.casefold() != target:
                continue
            if want_dir is True and not entry.is_dir():
                continue
            if want_dir is False and not entry.is_file():
                continue
            return entry
    except OSError:
        return None
    return None


def _norm_win_path_key(raw: str) -> str:
    return raw.strip().strip('"').rstrip("\\/").replace("/", "\\").casefold()


@dataclass
class ConfigOverrides:
    """Settings and per-table overrides loaded from ``migrate_vpx109.ini``."""

    paths: dict[str, str] = field(default_factory=dict)
    options: dict[str, object] = field(default_factory=dict)
    exclude: set[str] = field(default_factory=set)
    exclude_entries: list[str] = field(default_factory=list)
    rom_overrides: dict[str, str] = field(default_factory=dict)
    pup_overrides: dict[str, str] = field(default_factory=dict)


def _temp_sibling_path(dest: Path, suffix: str = "") -> Path:
    """Short deterministic sibling temp filename (``._vpx_<8hex><suffix>``) to avoid inflating path length."""

    digest = hashlib.sha1(dest.name.encode("utf-8", errors="replace")).hexdigest()[:8]
    return dest.with_name(f"._vpx_{digest}{suffix}")


WINDOWS_MAX_PATH = 260
WINDOWS_MAX_DIR_PATH = 248


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_sibling_path(dest)
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _display_rel_path(dest_path: Path, base_dir: Path) -> str:
    try:
        return str(dest_path.relative_to(base_dir))
    except ValueError:
        return str(dest_path)


def check_plan_path_lengths(
    plan: TablePlan,
    *,
    max_path: int = WINDOWS_MAX_PATH,
    max_dir_path: int = WINDOWS_MAX_DIR_PATH,
    dir_walk_cache: dict[str, list[str]] | None = None,
    dir_walk_lock: threading.Lock | None = None,
) -> tuple[int, int, str]:
    """Check every planned destination file (including temp sibling names) against Windows path limits.

    Returns ``(offending_file_count, longest_length, longest_relative_path)``.
    """

    offending = 0
    max_len = 0
    longest_rel = ""

    def _inspect_file(dest_path: Path, *, tmp_suffix: str = "") -> None:
        nonlocal offending, max_len, longest_rel
        dest_len = len(str(dest_path))
        tmp_len = len(str(_temp_sibling_path(dest_path, tmp_suffix)))
        parent_len = len(str(dest_path.parent))
        eff_len = max(dest_len, tmp_len)
        if eff_len >= max_path or parent_len >= max_dir_path:
            offending += 1
            reported_len = max(eff_len, parent_len)
            if reported_len > max_len:
                max_len = reported_len
                longest_rel = _display_rel_path(dest_path, plan.dest_dir)

    for tr in plan.transfers:
        if tr.action == "REMOVE":
            continue
        if tr.source is not None and tr.source.is_dir():
            skey = source_key(tr.source)
            rel_files: list[str] | None = None
            if dir_walk_cache is not None:
                if dir_walk_lock is not None:
                    with dir_walk_lock:
                        rel_files = dir_walk_cache.get(skey)
                else:
                    rel_files = dir_walk_cache.get(skey)
            if rel_files is None:
                collected: list[str] = []
                try:
                    for root_str, _dirs, files in os.walk(tr.source):
                        rel_root = os.path.relpath(root_str, tr.source)
                        for fn in files:
                            collected.append(fn if rel_root == "." else os.path.join(rel_root, fn))
                except OSError:
                    collected = []
                rel_files = collected
                if dir_walk_cache is not None:
                    if dir_walk_lock is not None:
                        with dir_walk_lock:
                            dir_walk_cache[skey] = rel_files
                    else:
                        dir_walk_cache[skey] = rel_files
            if not rel_files:
                # Still check empty directory path itself
                if len(str(tr.dest)) >= max_dir_path:
                    offending += 1
                    dlen = len(str(tr.dest))
                    if dlen > max_len:
                        max_len = dlen
                        longest_rel = _display_rel_path(tr.dest, plan.dest_dir)
            else:
                for rel in rel_files:
                    _inspect_file(tr.dest / rel)
        else:
            tmp_suf = ".png" if (tr.action == "EXTRACT" and tr.kind != "pac_convert") else ""
            _inspect_file(tr.dest, tmp_suffix=tmp_suf)
            if tr.kind == "pac_convert":
                _inspect_file(tr.dest.with_suffix(".pal"))

    return offending, max_len, longest_rel


def check_tree_path_lengths(
    table_dir: Path,
    *,
    max_path: int = WINDOWS_MAX_PATH,
    max_dir_path: int = WINDOWS_MAX_DIR_PATH,
) -> tuple[int, int, str]:
    """Scan an existing 10.9 table folder for files at or over Windows' 260-char path limit."""

    offending = 0
    max_len = 0
    longest_rel = ""
    if not table_dir.is_dir():
        return 0, 0, ""
    try:
        for root_str, _dirs, files in os.walk(table_dir):
            root_p = Path(root_str)
            parent_len = len(root_str)
            for fn in files:
                fp = root_p / fn
                eff_len = max(len(str(fp)), len(str(_temp_sibling_path(fp))))
                if eff_len >= max_path or parent_len >= max_dir_path:
                    offending += 1
                    reported_len = max(eff_len, parent_len)
                    if reported_len > max_len:
                        max_len = reported_len
                        longest_rel = _display_rel_path(fp, table_dir)
    except OSError:
        return offending, max_len, longest_rel
    return offending, max_len, longest_rel


def format_path_length_warning(count: int, max_len: int, longest_rel: str) -> str:
    """Format a consistent Action Needed warning for Windows MAX_PATH violations."""

    return (
        f"destination path exceeds Windows {WINDOWS_MAX_PATH}-char limit "
        f"({count} file(s), max {max_len} chars: {longest_rel}); "
        "use a shorter Destination Tables root (e.g. C:\\VP109\\Tables) or shorten the table name"
    )


def path_size(path: Path, cancel_check: Any = None) -> int:
    """Measure file or recursive directory size using fast ``os.scandir`` traversal."""

    try:
        st = path.stat()
    except OSError:
        return 0
    if not os.path.isdir(path):
        return st.st_size
    total = 0
    stack: list[str] = [str(path)]
    while stack:
        if cancel_check is not None and cancel_check():
            return total
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{size} B"


def transfer_mode(plan: TablePlan) -> str:
    actions = {item.action for item in plan.transfers if item.action in {"COPY", "MOVE", "LINK"}}
    if len(actions) == 1:
        return next(iter(actions))
    if len(actions) > 1:
        return "MIXED"
    return "COPY"


ACTION_WARNING_MARKERS = (
    "VPinSPA",
    ".pac",
    "requires a .cROMc",
    "screens.pup",
    "DmdDevice.ini has",
    "DmdDevice.ini override needs",
    "B2STableSettings.xml; review",
    "Popper AltRunMode",
    "Popper custom launch",
    "VPinMAME registry has",
    "legacy B2S .res",
    "no music file was copied",
    "no .cROMc/.cRZ/.vni/.pal/.pac files",
    "no .cRZ/.vni/.pal/.pac files",
    "cfb reader failed",
    "no script found",
    "scan failed",
    "transfer failed",
    "created empty",
    "exceeds Windows 260-char limit",
)


def classify_warning(message: str) -> str:
    """Classify a warning string as ``'action'`` (needs user review/fix) or ``'info'`` (FYI)."""

    if message.startswith(("will decrypt ", "decrypted ")):
        return "info"
    if any(marker in message for marker in ACTION_WARNING_MARKERS):
        return "action"
    return "info"


def split_warnings(warnings: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split a table's warnings into ``(action_items, info_notes)``."""

    actions: list[str] = []
    infos: list[str] = []
    for msg in warnings:
        if classify_warning(msg) == "action":
            actions.append(msg)
        else:
            infos.append(msg)
    return actions, infos
