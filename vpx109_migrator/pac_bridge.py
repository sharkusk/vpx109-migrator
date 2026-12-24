"""MIT-licensed subprocess bridge to the standalone GPL-3.0 ``tools/pac_convert.py`` CLI.

``vpx109_migrator`` never imports GPL-3.0 code into its process space; instead it invokes
``tools/pac_convert.py`` as an isolated external CLI subprocess (passing the user-supplied
``vni.key`` via the child process's ``VNI_KEY`` environment variable so it never appears
in command-line arguments, logs, reports, or saved state).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .models import read_text

_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_VNI_KEY_LINE_RE = re.compile(
    r"^\s*(?:vni\.key|key)\s*=\s*([^\r\n;#]+)", re.IGNORECASE
)


def validate_pac_key(raw: str | None) -> str:
    """Validate and normalize a 32-hex-char (16-byte) PAC key without echoing it."""

    cleaned = (raw or "").strip()
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    cleaned = re.sub(r"[\s:-]+", "", cleaned)
    if not cleaned:
        raise ValueError("PAC decryption key is empty")
    if len(cleaned) != 32:
        raise ValueError(
            f"PAC decryption key must be 32 hex characters (16 bytes), got {len(cleaned)}"
        )
    if not _HEX32_RE.match(cleaned):
        raise ValueError("PAC decryption key contains non-hexadecimal characters")
    return cleaned.lower()


def load_vni_key_from_dmddevice(dmd_ini: Path | None) -> str:
    """Read a valid 32-char hex ``vni.key`` from the user's ``DmdDevice.ini`` if present."""

    if dmd_ini is None or not dmd_ini.is_file():
        return ""
    try:
        text = read_text(dmd_ini)
    except OSError:
        return ""
    section = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith((";", "#")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().casefold()
            continue
        m = _VNI_KEY_LINE_RE.match(line)
        if not m:
            continue
        key_name = line.split("=", 1)[0].strip().casefold()
        if key_name == "key" and section not in {"vni", "pin2dmd"}:
            continue
        candidate = m.group(1).strip().strip('"').strip("'")
        try:
            return validate_pac_key(candidate)
        except ValueError:
            continue
    return ""


def resolve_pac_key(
    explicit: str | None = None,
    *,
    config_key: str | None = None,
    dmd_ini: Path | None = None,
) -> tuple[str, str]:
    """Resolve user-supplied PAC key and return ``(normalized_hex, source_label)``.

    Priority: explicit CLI/UI input -> ``VNI_KEY`` env var -> config file -> ``DmdDevice.ini``.
    Never hardcodes or persists a key. Raises ``ValueError`` only when ``explicit`` is malformed.
    """

    if explicit and explicit.strip():
        return validate_pac_key(explicit), "explicit"
    env_val = (os.environ.get("VNI_KEY") or "").strip()
    if env_val:
        try:
            return validate_pac_key(env_val), "VNI_KEY"
        except ValueError:
            pass
    if config_key and config_key.strip():
        try:
            return validate_pac_key(config_key), "config"
        except ValueError:
            pass
    dmd_val = load_vni_key_from_dmddevice(dmd_ini)
    if dmd_val:
        return dmd_val, "DmdDevice.ini"
    return "", ""


def find_pac_converter() -> Path | None:
    """Locate the standalone ``tools/pac_convert.py`` helper next to the package root."""

    pkg_parent = Path(__file__).resolve().parent.parent
    candidates = [
        pkg_parent / "tools" / "pac_convert.py",
        Path.cwd() / "tools" / "pac_convert.py",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def convert_pac_via_subprocess(
    pac_path: Path,
    out_dir: Path,
    base_name: str,
    key_hex: str,
    *,
    overwrite: bool = False,
    converter: Path | None = None,
) -> dict[str, Any]:
    """Convert ``pac_path`` into ``<out_dir>/<base_name>.pal`` + ``.vni``/``.fsq`` via subprocess.

    The key is delivered strictly through the child process's ``VNI_KEY`` environment variable.
    """

    norm_key = validate_pac_key(key_hex)
    script = converter or find_pac_converter()
    if script is None or not script.is_file():
        raise RuntimeError(
            "PAC converter helper tools/pac_convert.py was not found"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        str(script),
        str(pac_path),
        "--out-dir",
        str(out_dir),
        "--name",
        base_name,
        "--json",
    ]
    if overwrite:
        cmd.append("--overwrite")
    child_env = dict(os.environ)
    child_env["VNI_KEY"] = norm_key
    proc = subprocess.run(
        cmd,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    payload: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
        except ValueError:
            payload = {}
    if proc.returncode != 0 or not payload.get("ok"):
        err = (
            str(payload.get("error") or "").strip()
            or proc.stderr.strip()
            or f"pac_convert exited with code {proc.returncode}"
        )
        raise RuntimeError(err)
    return payload
