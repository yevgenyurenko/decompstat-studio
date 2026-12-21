"""Acquire and verify public CC-BY-4.0 Zenodo reference datasets for DecompStat Studio parity tests.

This script downloads the published reproducibility archives without redistributing them inside the
DecompStat Studio repository:

1. Diclofenac-COX2 reproducibility archive: https://doi.org/10.5281/zenodo.22045660
2. RC5 BRAF_LY_RUN1 archive (412,500 rows): https://doi.org/10.5281/zenodo.24034056

Usage:
    python scripts/fetch_public_references.py --cache-dir .cache/public_refs --write-github-env
"""
from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import sys
import urllib.request
import zipfile

RECORDS = {
    "diclo": {
        "url": "https://zenodo.org/records/22045660/files/decompstat_repro_paper_v1_0_2_FINAL.zip?download=1",
        "zip_name": "decompstat_repro_paper_v1_0_2_FINAL.zip",
        "zip_md5": "6fca415e3cbddfb0c1623c7427b4f8b4",
        "members": {
            "STUDIO_REF_DICLO_CSV": (
                "diclo_mapped_gb5_gb2_pb_canonical.csv",
                "4c267a8641287e538fd5b33ccc6dd37972faa283378389fb4e4dae22ef9c4f3e",
            ),
            "STUDIO_REF_DICLO_META": (
                "diclo_decompstat_metadata.yaml",
                "f34cb41d0a923505886e67f540f08fecc4a1c9a17b06c28b0ce76d11e3b3ae3e",
            ),
            "STUDIO_REF_DICLO_PDB": (
                "diclo_cox2_context_frame0_protein_ligand.pdb",
                "002ef0f0f0e7e6c9190214d24c15bd21f974c6cdfbd9fc44d8ca984cc78395e4",
            ),
        },
    },
    "braf": {
        "url": "https://zenodo.org/records/24034056/files/DecompStat_RC5_ZENODO_FINAL_DOC_CORRECTION_20261107.zip?download=1",
        "zip_name": "DecompStat_RC5_ZENODO_FINAL_DOC_CORRECTION_20261107.zip",
        "zip_md5": "40ec0ace15e6ec154b506bb73965ecb4",
        "members": {
            "STUDIO_REF_BRAF_CSV": (
                "BRAF_LY_RUN1_DELTA_TOTAL.csv.gz",
                "843b0e42893d719cf0c6460e390882530340559d3e075d78f7afeb15e091b1ec",
            ),
            "STUDIO_REF_BRAF_META": (
                "BRAF_LY_RUN1_metadata.json",
                "8efbcfc2460f761a3946ca88eadf1dfddf98ace17f48b3d321acb607ffc7fd75",
            ),
        },
    },
}


def _hash_file(path: pathlib.Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_and_extract(cache_dir: pathlib.Path, key: str) -> dict[str, pathlib.Path]:
    spec = RECORDS[key]
    out_dir = cache_dir / key
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved: dict[str, pathlib.Path] = {}

    # Fast path: all extracted files already present and verified
    all_ok = True
    for env_var, (filename, expected_sha) in spec["members"].items():
        candidate = out_dir / filename
        if candidate.is_file() and _hash_file(candidate, "sha256") == expected_sha:
            resolved[env_var] = candidate.resolve()
        else:
            all_ok = False
    if all_ok:
        return resolved

    zip_path = cache_dir / spec["zip_name"]
    if not (zip_path.is_file() and _hash_file(zip_path, "md5") == spec["zip_md5"]):
        tmp_zip = zip_path.with_suffix(".zip.part")
        print(f"Downloading {spec['url']} -> {zip_path}", file=sys.stderr)
        urllib.request.urlretrieve(spec["url"], tmp_zip)
        actual_md5 = _hash_file(tmp_zip, "md5")
        if actual_md5 != spec["zip_md5"]:
            tmp_zip.unlink(missing_ok=True)
            raise RuntimeError(f"MD5 mismatch for {zip_path.name}: expected {spec['zip_md5']}, got {actual_md5}")
        tmp_zip.replace(zip_path)

    wanted = {filename: (env_var, expected_sha) for env_var, (filename, expected_sha) in spec["members"].items()}
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            base = pathlib.PurePosixPath(member.filename).name
            if base not in wanted:
                continue
            env_var, expected_sha = wanted[base]
            dest = out_dir / base
            with zf.open(member, "r") as src, dest.open("wb") as dst:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    dst.write(chunk)
            actual_sha = _hash_file(dest, "sha256")
            if actual_sha != expected_sha:
                dest.unlink(missing_ok=True)
                raise RuntimeError(f"SHA-256 mismatch for {base}: expected {expected_sha}, got {actual_sha}")
            resolved[env_var] = dest.resolve()

    missing = [env_var for env_var in spec["members"] if env_var not in resolved]
    if missing:
        raise RuntimeError(f"Missing expected files in {zip_path.name}: {missing}")
    return resolved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch and SHA-256 verify public Zenodo reference datasets.")
    parser.add_argument("--cache-dir", default=".cache/public_refs", help="Cache directory for downloaded archives.")
    parser.add_argument("--datasets", nargs="+", choices=["diclo", "braf"], default=["diclo", "braf"])
    parser.add_argument("--write-github-env", action="store_true", help="Append paths to $GITHUB_ENV when set.")
    args = parser.parse_args(argv)

    cache_dir = pathlib.Path(args.cache_dir).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)

    env_map: dict[str, str] = {}
    for key in args.datasets:
        for env_var, path in _download_and_extract(cache_dir, key).items():
            env_map[env_var] = str(path)
    if "STUDIO_REF_DICLO_CSV" in env_map:
        env_map["STUDIO_E2E_REF_DATA"] = env_map["STUDIO_REF_DICLO_CSV"]
        env_map["STUDIO_E2E_REF_META"] = env_map["STUDIO_REF_DICLO_META"]
        env_map["STUDIO_E2E_REF_PDB"] = env_map["STUDIO_REF_DICLO_PDB"]

    gh_env = os.environ.get("GITHUB_ENV", "").strip()
    if args.write_github_env and gh_env:
        with open(gh_env, "a", encoding="utf-8") as fh:
            fh.writelines(f"{k}={v}\n" for k, v in sorted(env_map.items()))

    for k, v in sorted(env_map.items()):
        print(f"{k}={v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
