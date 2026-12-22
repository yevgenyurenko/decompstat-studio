"""DecompStat Studio: Interactive local scientific GUI for DecompStat statistical auditing."""
from __future__ import annotations

import pathlib
import re
import subprocess

from decompstat_studio._build_info import valid_build_commit

__version__ = "0.3.0rc10"
__build_commit__ = ""  # Optional runtime/testing override; prefer _build_info.BUILD_COMMIT

_HEX_COMMIT_RE = re.compile(r"^[0-9a-f]{40}(\+dirty)?$")


def get_source_commit() -> str:
    """Return the verifiable 40-char git commit SHA from build metadata or active git checkout."""
    if __build_commit__ and _HEX_COMMIT_RE.match(__build_commit__.strip()):
        return __build_commit__.strip()
    stamped = valid_build_commit()
    if stamped:
        return stamped
    try:
        repo_root = pathlib.Path(__file__).resolve().parents[2]
        if (repo_root / ".git").exists():
            res = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            sha = res.stdout.strip()
            if len(sha) == 40:
                return sha
    except Exception:
        pass
    return "unknown (untracked source)"
