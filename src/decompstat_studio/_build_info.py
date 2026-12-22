"""Build-time source commit provenance for DecompStat Studio (DSS-004).

During ``git archive``, ``.gitattributes`` (``export-subst``) substitutes
``$Format:%H$`` with the exact 40-character hexadecimal commit SHA.
During wheel and sdist builds via ``setup.py``, the build hook stamps the
resolved commit SHA (or ``<sha>+dirty`` for uncommitted working trees) into
the built distribution copy without mutating the tracked source tree.
"""
from __future__ import annotations

import re

BUILD_COMMIT: str = "$Format:%H$"

_VALID_COMMIT_RE = re.compile(r"^[0-9a-f]{40}(\+dirty)?$")


def valid_build_commit() -> str:
    """Return the validated build-time commit SHA, or empty string if unset/placeholder."""
    val = (BUILD_COMMIT or "").strip()
    return val if _VALID_COMMIT_RE.match(val) else ""
