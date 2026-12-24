#!/usr/bin/env python3
"""Migrate legacy Visual Pinball X (<= 10.8) + PinUP Popper assets into VPX 10.9 per-table folders.

Thin backwards-compatible CLI entrypoint & public API facade over the ``vpx109_migrator`` package.
No third-party packages are required (Python 3.9+ standard library only).
"""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import vpx109_migrator as _pkg  # noqa: E402
from vpx109_migrator import *  # noqa: F401,F403,E402
from vpx109_migrator import __version__  # noqa: F401,E402
from vpx109_migrator.cli import main  # noqa: E402

# Also expose private helpers from the package for scripts/tests importing migrate_vpx109 directly
for _name in dir(_pkg):
    if _name.startswith("_") and not _name.startswith("__"):
        globals().setdefault(_name, getattr(_pkg, _name))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        sys.exit(130)
