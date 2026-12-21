"""Packaged resource resolution via importlib.resources and user-writable default paths (Checklist #3)."""
from __future__ import annotations

import os
import pathlib
import shutil
from importlib import resources as importlib_resources

DEMO_FILENAMES = (
    "thrombin_1ppb_decomp.csv",
    "thrombin_1ppb_meta.yaml",
    "1PPB.pdb",
)


def default_exports_dir() -> pathlib.Path:
    """Return a user-writable default export directory (never inside site-packages)."""
    env_dir = os.environ.get("DECOMPSTAT_STUDIO_EXPORT_DIR", "").strip()
    if env_dir:
        return pathlib.Path(env_dir).expanduser().resolve()
    return (pathlib.Path.home() / "DecompStat_Studio_Exports").resolve()


def package_assets_dir() -> pathlib.Path:
    """Return a real filesystem directory containing locally bundled 3Dmol-min.js."""
    pkg_dir = pathlib.Path(__file__).resolve().parent.parent / "assets"
    if (pkg_dir / "3Dmol-min.js").is_file():
        return pkg_dir
    # Fallback via importlib.resources for zipped/non-standard installs
    cache_dir = pathlib.Path.home() / ".decompstat-studio" / "assets_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tr = importlib_resources.files("decompstat_studio.assets").joinpath("3Dmol-min.js")
    dst = cache_dir / "3Dmol-min.js"
    if not dst.is_file():
        dst.write_bytes(tr.read_bytes())
    return cache_dir


def resolve_demo_files() -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """Resolve bundled demonstration dataset & PDB via importlib.resources (works in wheel/sdist installs)."""
    pkg_demo = pathlib.Path(__file__).resolve().parent.parent / "demo_data"
    if all((pkg_demo / name).is_file() for name in DEMO_FILENAMES):
        return (
            pkg_demo / "thrombin_1ppb_decomp.csv",
            pkg_demo / "thrombin_1ppb_meta.yaml",
            pkg_demo / "1PPB.pdb",
        )

    # Materialize via importlib.resources into user-private cache if package is zip-imported
    cache_dir = pathlib.Path.home() / ".decompstat-studio" / "demo_data"
    cache_dir.mkdir(parents=True, exist_ok=True)
    res_root = importlib_resources.files("decompstat_studio.demo_data")
    out_paths: list[pathlib.Path] = []
    for name in DEMO_FILENAMES:
        dst = cache_dir / name
        if not dst.is_file():
            with importlib_resources.as_file(res_root.joinpath(name)) as src_path:
                shutil.copy2(src_path, dst)
        out_paths.append(dst)
    return out_paths[0], out_paths[1], out_paths[2]
