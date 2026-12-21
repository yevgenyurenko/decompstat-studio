"""DecompStat Studio: Interactive local scientific GUI for DecompStat statistical auditing."""
from __future__ import annotations

import pathlib
import subprocess

__version__ = "0.3.0rc4"
__build_commit__ = ""  # Populated when available or resolved dynamically from git checkout


def get_source_commit() -> str:
    """Return the 40-char git commit SHA when running in a git checkout, or build metadata if frozen."""
    if __build_commit__:
        return __build_commit__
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
    return "unknown (installed package)"
