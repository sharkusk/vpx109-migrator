#!/usr/bin/env python3
"""Local & Remote LAN Web UI for the VPX 10.8 -> 10.9 Cabinet Migrator.

Thin backwards-compatible entrypoint & facade over ``vpx109_migrator.ui``.
No third-party packages are required (Python 3.9+ standard library only).
"""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import vpx109_migrator as core  # noqa: F401,E402
import vpx109_migrator.ui as _ui_pkg  # noqa: E402
from vpx109_migrator.tests.test_ui import run_ui_self_test  # noqa: F401,E402
from vpx109_migrator.ui import *  # noqa: F401,F403,E402
from vpx109_migrator.ui.server import main  # noqa: E402

for _name in dir(_ui_pkg):
    if _name.startswith("_") and not _name.startswith("__"):
        globals().setdefault(_name, getattr(_ui_pkg, _name))


if __name__ == "__main__":
    sys.exit(main())
