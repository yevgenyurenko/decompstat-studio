"""Phase 3D regression tests for U1–U5 remediation, release metadata, and CI alignment."""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys

import yaml

from decompstat_studio import __version__
from decompstat_studio.cli import DEFAULT_PORT
from decompstat_studio.ui.studio_app import _TABS_STYLESHEET, create_studio_app

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_u1_default_port_is_5071_across_cli_launchers_and_docs() -> None:
    """U1: Browser-blocked SIP port 5060 must be replaced everywhere by browser-safe 5071."""
    assert DEFAULT_PORT == 5071

    help_serve = subprocess.run(
        [sys.executable, "-m", "decompstat_studio.cli", "--help"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    help_stop = subprocess.run(
        [sys.executable, "-m", "decompstat_studio.cli", "stop", "--help"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "5071" in help_serve and "5060" not in help_serve
    assert "5071" in help_stop and "5060" not in help_stop

    launcher_files = [
        REPO_ROOT / "Launch_DecompStat_Studio.bat",
        REPO_ROOT / "Stop_DecompStat_Studio.bat",
        REPO_ROOT / "launcher" / "Launch_DecompStat_Studio_Silent.vbs",
        REPO_ROOT / "launcher" / "Install_DecompStat_Studio_Shortcut.vbs",
        REPO_ROOT / "launcher" / "launch_decompstat_studio.sh",
        REPO_ROOT / "launcher" / "stop_decompstat_studio.sh",
    ]
    for fp in launcher_files:
        txt = fp.read_text(encoding="utf-8")
        assert "5071" in txt, f"{fp.name} must default to port 5071"
        assert "5060" not in txt, f"{fp.name} still references blocked port 5060"

    # Docs must document 5071 (port 5060 may only appear as a warning about why it is avoided)
    for doc_rel in ("README.md", "docs/USER_GUIDE.md", "SECURITY.md"):
        txt = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
        assert "5071" in txt, f"{doc_rel} must reference port 5071"
        assert "--port 5060" not in txt, f"{doc_rel} still shows --port 5060 command"
        assert "127.0.0.1:5060" not in txt, f"{doc_rel} still shows 127.0.0.1:5060 URL"


def test_u2_u3_u4_u5_studio_ui_structure_and_terminology() -> None:
    """Verify concise wrapping tabs (U2), 2-column short native labels (U3), inline preview feedback (U4),
    and harmonized Protocol terminology (U5) without breaking scientific safeguards."""
    tmpl = create_studio_app(auto_load_demo=False)
    tabs = tmpl.main[0]
    tab_names = list(tabs._names)
    assert tab_names == [
        "1. Data & Inventory",
        "2. Uncertainty",
        "3. Paired Diff",
        "4. Rank Stability",
        "5. 3D Viewer",
        "6. Provenance & Export",
    ]
    assert "flex-wrap: wrap" in _TABS_STYLESHEET
    assert _TABS_STYLESHEET in list(tabs.stylesheets)

    # Sidebar protocol terminology (U5)
    sidebar_names = [getattr(obj, "name", "") for obj in tmpl.sidebar]
    assert "Primary Protocol (method_id, Ref)" in sidebar_names
    assert "Compare Protocol (Target, Optional)" in sidebar_names
    assert "Primary Method (Ref)" not in sidebar_names
    assert "Compare Method (Target, Optional)" not in sidebar_names

    # Native import card layout (U3 & U4)
    tab1 = tabs[0]
    native_card = next(
        obj for obj in tab1 if getattr(obj, "title", "").startswith("Import Native AMBER")
    )
    meta_rows = [
        obj for obj in native_card if "decompstat-native-meta-row" in (getattr(obj, "css_classes", []) or [])
    ]
    assert len(meta_rows) == 3
    for row in meta_rows:
        assert len(row) == 2, "Metadata rows must use 2-column layout to prevent label overlap"
        for widget in row:
            assert len(widget.name) <= 28, f"Metadata label too long ({len(widget.name)} chars): {widget.name}"

    preview_boxes = [
        obj for obj in native_card if "decompstat-native-preview-box" in (getattr(obj, "css_classes", []) or [])
    ]
    assert len(preview_boxes) == 1


def test_release_metadata_consistency_and_ci_matrix() -> None:
    """Verify consistent v0.3.0rc10 version, canonical ORCID, required release docs, backend SHA-256, and CI matrix."""
    assert __version__ == "0.3.0rc10"

    pyproj = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m_ver = re.search(r'^version\s*=\s*"([^"]+)"', pyproj, re.MULTILINE)
    assert m_ver and m_ver.group(1) == __version__
    assert "#sha256=3fcc3899e0190398d8140caf89694ef33acabfea99d23410fc4e89cce33842dd" in pyproj

    cff = yaml.safe_load((REPO_ROOT / "CITATION.cff").read_text(encoding="utf-8"))
    assert cff["version"] == __version__
    assert cff["authors"][0]["orcid"] == "https://orcid.org/0009-0003-9252-4791"

    manifest = (REPO_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    for required_doc in ("LICENSE", "THIRD_PARTY_NOTICES.md", "SECURITY.md", "CHANGELOG.md", "CITATION.cff", "README.md"):
        assert (REPO_ROOT / required_doc).is_file(), f"Missing release file: {required_doc}"
        assert required_doc in manifest, f"{required_doc} missing from MANIFEST.in"

    ci = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert "prefetch-references" in ci["jobs"]
    assert "prefetch-references" in ci["jobs"]["test-matrix"]["needs"]
    matrix = ci["jobs"]["test-matrix"]["strategy"]["matrix"]
    assert set(matrix["os"]) == {"ubuntu-latest", "windows-latest", "macos-latest"}
    assert matrix["python-version"] == ["3.11", "3.12", "3.13"]


def test_ci1_ci2_fetch_public_references_safe_extraction_and_fail_closed_offline(tmp_path: pathlib.Path) -> None:
    """CI-1 / CI-2: verify exact Zenodo 24034056 member paths, zip-slip/symlink rejection,
    and fail-closed offline verification on missing or corrupted files."""
    import importlib.util
    import stat
    import zipfile

    import pytest

    script_path = REPO_ROOT / "scripts" / "fetch_public_references.py"
    spec = importlib.util.spec_from_file_location("fetch_public_references", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Exact published Zenodo 24034056 member paths
    braf_members = mod.RECORDS["braf"]["members"]
    assert braf_members["STUDIO_REF_BRAF_CSV"][0] == "canonical/BRAF_RUN1.csv.gz"
    assert braf_members["STUDIO_REF_BRAF_META"][0] == "canonical/BRAF_RUN1_metadata.json"

    # Safe member path validation rejects traversal, absolute paths, and symlinks
    for bad_name in ("../escape.csv", "/etc/passwd", "a/../../evil.csv", "C:/Windows/win.ini"):
        zi = zipfile.ZipInfo(bad_name)
        with pytest.raises(RuntimeError, match="Unsafe"):
            mod._validate_safe_zip_member(zi)

    zi_link = zipfile.ZipInfo("canonical/link.csv")
    zi_link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(RuntimeError, match="symlink"):
        mod._validate_safe_zip_member(zi_link)

    # --offline-only fails closed on missing files
    empty_cache = tmp_path / "empty_cache"
    empty_cache.mkdir()
    with pytest.raises(RuntimeError, match="Offline verification failed"):
        mod._download_and_extract(empty_cache, "braf", offline_only=True)

    # --offline-only fails closed on corrupted SHA-256
    corrupt_dir = empty_cache / "braf"
    corrupt_dir.mkdir(parents=True)
    (corrupt_dir / "BRAF_RUN1.csv.gz").write_bytes(b"corrupted")
    (corrupt_dir / "BRAF_RUN1_metadata.json").write_bytes(b"{}")
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        mod._download_and_extract(empty_cache, "braf", offline_only=True)


def test_x1_session_temp_manager_canonical_root_dir() -> None:
    """X1: SessionTempManager.root_dir and make_subdir() return canonical resolved paths across OSes."""
    from decompstat_studio.core.security import SessionTempManager

    tm = SessionTempManager()
    try:
        saved = tm.save_upload("sample.csv", b"a,b\n1,2\n", allowed_suffixes=(".csv",))
        assert tm.root_dir is not None
        assert tm.root_dir == tm.root_dir.resolve()
        assert saved.parent == tm.root_dir
        sub = tm.make_subdir(prefix="x1_sub_")
        assert sub == sub.resolve()
        assert sub.parent == tm.root_dir
    finally:
        assert tm.cleanup() is True


def test_x2_gitattributes_preserves_asset_and_fixture_bytes() -> None:
    """X2: .gitattributes marks vendored 3Dmol asset and test fixtures binary so bytes stay exact."""
    import hashlib

    ga = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "src/decompstat_studio/assets/** binary" in ga
    assert "tests/fixtures/** binary" in ga

    js_path = REPO_ROOT / "src" / "decompstat_studio" / "assets" / "3Dmol-min.js"
    sha = hashlib.sha256(js_path.read_bytes()).hexdigest()
    assert sha == "c4fd196937c3a2d3893c5c027c2c7cbf2a8677a74c95d11e16b34867290ad867"


def test_x3_resolve_decompstat_cli_cmd_env_scoped_and_module_fallback(
    monkeypatch, tmp_path: pathlib.Path
) -> None:
    """X3: resolve_decompstat_cli_cmd stays strictly within the active Python env, ignores PATH decoys,
    supports verified decompstat.cli module fallback, and fails closed if missing."""
    import importlib.util
    import os
    import sysconfig

    import pytest

    from decompstat_studio.core.exporters import resolve_decompstat_cli_cmd

    # 1. Active environment resolves cleanly and invokes pinned decompstat==1.0.1
    cmd = resolve_decompstat_cli_cmd()
    rc = subprocess.run([*cmd, "--version"], capture_output=True, text=True, check=False)
    assert rc.returncode == 0, rc.stderr
    assert "1.0.1" in (rc.stdout + rc.stderr)

    # 2. Poisoned PATH decoy is NEVER used when script is absent in active env; falls back to -m decompstat.cli
    decoy_dir = tmp_path / "poisoned_path"
    decoy_dir.mkdir()
    decoy_name = "decompstat.exe" if os.name == "nt" else "decompstat"
    (decoy_dir / decoy_name).write_bytes(b"DECOY")
    empty_env = tmp_path / "empty_env"
    empty_env.mkdir()
    fake_py = empty_env / ("python.exe" if os.name == "nt" else "python")
    fake_py.write_bytes(b"")

    monkeypatch.setenv("PATH", str(decoy_dir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setattr(sys, "executable", str(fake_py))
    monkeypatch.setattr(sysconfig, "get_path", lambda name, *a, **kw: str(empty_env / "Scripts"))

    fallback_cmd = resolve_decompstat_cli_cmd()
    assert fallback_cmd == [str(fake_py), "-m", "decompstat.cli"]
    assert str(decoy_dir) not in " ".join(fallback_cmd)

    # 3. Fails closed when neither env script nor decompstat.cli module spec exists
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(FileNotFoundError, match="active Python environment"):
        resolve_decompstat_cli_cmd()
