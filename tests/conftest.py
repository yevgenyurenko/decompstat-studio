"""Pytest configuration: always test the repository source tree (``src/``) first.

This makes the suite independent of whatever ``decompstat-studio`` version happens to be
installed in the interpreter, which matters for reproducible verification of a candidate archive.
"""
from __future__ import annotations

import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"

if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
