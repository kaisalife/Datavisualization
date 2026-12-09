"""Portable backend entry point for the packaged Windows app.

The installer copies a standalone Python runtime, the local site-packages and
the project source into `backend/`.  This file wires those three pieces together
before running the regular Flask entry point, so the target machine does not
need Python installed.
"""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path


BASE = Path(__file__).resolve().parent
APP_DIR = BASE / "app"
SITE_DIR = BASE / "site-packages"

if not APP_DIR.is_dir():
    raise SystemExit(f"backend/app not found: {APP_DIR}")
if not SITE_DIR.is_dir():
    raise SystemExit(f"backend/site-packages not found: {SITE_DIR}")

# Subprocesses (sandbox / MCP) inherit this, so they use the same packages.
python_path = [str(APP_DIR), str(SITE_DIR)]
if os.environ.get("PYTHONPATH"):
    python_path.append(os.environ["PYTHONPATH"])
os.environ["PYTHONPATH"] = os.pathsep.join(python_path)
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

sys.path.insert(0, str(SITE_DIR))
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

runpy.run_path(str(APP_DIR / "app.py"), run_name="__main__")
