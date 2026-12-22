"""Build hooks for embedding truthful source commit provenance into wheel/sdist builds (DSS-004)."""
from __future__ import annotations

import pathlib
import re
import subprocess

from setuptools import setup
from setuptools.command.build_py import build_py as _build_py
from setuptools.command.sdist import sdist as _sdist

_VALID_COMMIT_RE = re.compile(r"^[0-9a-f]{40}(\+dirty)?$")
_BUILD_INFO_REL = pathlib.Path("src") / "decompstat_studio" / "_build_info.py"
_COMMIT_ASSIGN_RE = re.compile(r'^BUILD_COMMIT:\s*str\s*=\s*"[^"]*"', re.MULTILINE)


def _read_existing_stamped_commit(repo_root: pathlib.Path) -> str:
    """Read an already-stamped commit SHA (e.g., from git archive export-subst or an sdist)."""
    bi = repo_root / _BUILD_INFO_REL
    if not bi.is_file():
        return ""
    text = bi.read_text(encoding="utf-8")
    m = re.search(r'^BUILD_COMMIT:\s*str\s*=\s*"([^"]*)"', text, re.MULTILINE)
    if m and _VALID_COMMIT_RE.match(m.group(1).strip()):
        return m.group(1).strip()
    return ""


def _resolve_commit_for_build() -> str:
    """Resolve truthful source commit identity without mutating the source tree or fabricating hashes."""
    repo_root = pathlib.Path(__file__).resolve().parent
    stamped = _read_existing_stamped_commit(repo_root)
    if stamped:
        return stamped
    if not (repo_root / ".git").exists():
        return ""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        sha = res.stdout.strip()
        if not re.match(r"^[0-9a-f]{40}$", sha):
            return ""
        dirty_res = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if dirty_res.returncode == 0 and dirty_res.stdout.strip():
            return f"{sha}+dirty"
        return sha
    except Exception:
        return ""


def _stamp_build_info_copy(target_path: pathlib.Path, commit: str) -> None:
    if not commit or not target_path.is_file():
        return
    original = target_path.read_text(encoding="utf-8")
    updated, n = _COMMIT_ASSIGN_RE.subn(f'BUILD_COMMIT: str = "{commit}"', original, count=1)
    if n == 1:
        target_path.write_text(updated, encoding="utf-8")


class _BuildPyWithCommit(_build_py):
    def run(self) -> None:
        super().run()
        commit = _resolve_commit_for_build()
        if commit:
            target = pathlib.Path(self.build_lib) / "decompstat_studio" / "_build_info.py"
            _stamp_build_info_copy(target, commit)


class _SdistWithCommit(_sdist):
    def make_release_tree(self, base_dir: str, files: list[str]) -> None:
        super().make_release_tree(base_dir, files)
        commit = _resolve_commit_for_build()
        if commit:
            target = pathlib.Path(base_dir) / _BUILD_INFO_REL
            _stamp_build_info_copy(target, commit)


setup(
    cmdclass={
        "build_py": _BuildPyWithCommit,
        "sdist": _SdistWithCommit,
    }
)
