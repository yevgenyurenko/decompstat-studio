"""Acquire and SHA-256 verify public CC-BY-4.0 Zenodo reference datasets for DecompStat Studio parity tests.

This script downloads the published reproducibility archives without redistributing them inside the
DecompStat Studio repository:

1. Diclofenac-COX2 reproducibility archive: https://doi.org/10.5281/zenodo.22045660
2. RC5 BRAF_RUN1 archive (412,500 rows): https://doi.org/10.5281/zenodo.24034056

Features:
- Exact published archive member path matching with zip-slip / symlink rejection.
- Bounded HTTP download retries with exponential backoff on transient errors (408/429/5xx/timeouts).
- Strict MD5 (archive) and SHA-256 (extracted file) verification, failing closed on any mismatch.
- Offline verification mode (`--offline-only`) for CI matrix jobs consuming prefetched artifacts.

Usage:
    python scripts/fetch_public_references.py --cache-dir .cache/public_refs --write-github-env
    python scripts/fetch_public_references.py --cache-dir .cache/public_refs --offline-only --write-github-env
"""
from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import stat
import sys
import time
import urllib.error
import urllib.request
import zipfile

USER_AGENT = "decompstat-studio-ci/0.3.0rc10 (+https://github.com/yevgenyurenko/decompstat-studio)"
TRANSIENT_HTTP_CODES = {408, 429, 500, 502, 503, 504}

RECORDS = {
    "diclo": {
        "url": "https://zenodo.org/records/22045660/files/decompstat_repro_paper_v1_0_2_FINAL.zip?download=1",
        "zip_name": "decompstat_repro_paper_v1_0_2_FINAL.zip",
        "zip_md5": "6fca415e3cbddfb0c1623c7427b4f8b4",
        # env_var -> (exact_normalized_zip_member_path, safe_local_filename, expected_sha256)
        "members": {
            "STUDIO_REF_DICLO_CSV": (
                "decompstat_repro_paper_v1_0_2/canonical_inputs/diclofenac_cox2/diclo_mapped_gb5_gb2_pb_canonical.csv",
                "diclo_mapped_gb5_gb2_pb_canonical.csv",
                "4c267a8641287e538fd5b33ccc6dd37972faa283378389fb4e4dae22ef9c4f3e",
            ),
            "STUDIO_REF_DICLO_META": (
                "decompstat_repro_paper_v1_0_2/metadata/diclofenac_cox2/diclo_decompstat_metadata.yaml",
                "diclo_decompstat_metadata.yaml",
                "f34cb41d0a923505886e67f540f08fecc4a1c9a17b06c28b0ce76d11e3b3ae3e",
            ),
            "STUDIO_REF_DICLO_PDB": (
                "decompstat_repro_paper_v1_0_2/structural_context/diclo_cox2_context_frame0_protein_ligand.pdb",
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
                "canonical/BRAF_RUN1.csv.gz",
                "BRAF_RUN1.csv.gz",
                "843b0e42893d719cf0c6460e390882530340559d3e075d78f7afeb15e091b1ec",
            ),
            "STUDIO_REF_BRAF_META": (
                "canonical/BRAF_RUN1_metadata.json",
                "BRAF_RUN1_metadata.json",
                "b1cf2d12ef5884a3c270ca603d45b09b7fc13b17186c913131d5ddc79e8f98bf",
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


def _validate_safe_zip_member(info: zipfile.ZipInfo) -> str:
    """Reject zip-slip traversal, absolute paths, drive prefixes, and symbolic links."""
    raw = info.filename.replace("\\", "/")
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        raise RuntimeError(f"Unsafe absolute archive member path rejected: {info.filename!r}")
    parts = pathlib.PurePosixPath(raw).parts
    if any(p in ("..", "") for p in parts):
        raise RuntimeError(f"Unsafe archive traversal path rejected: {info.filename!r}")
    mode = (info.external_attr >> 16) & 0o170000
    if mode == stat.S_IFLNK:
        raise RuntimeError(f"Unsafe symlink archive member rejected: {info.filename!r}")
    return "/".join(parts)


def _download_with_retries(
    url: str,
    dest: pathlib.Path,
    *,
    expected_md5: str,
    max_retries: int = 5,
    timeout_s: float = 90.0,
) -> None:
    """Download URL atomically with bounded exponential-backoff retries and MD5 verification."""
    tmp_path = dest.with_suffix(dest.suffix + ".part")
    last_exc: Exception | None = None
    for attempt in range(1, max(1, int(max_retries)) + 1):
        try:
            print(f"[attempt {attempt}/{max_retries}] Downloading {url} -> {dest}", file=sys.stderr, flush=True)
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp, tmp_path.open("wb") as fh:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
            actual_md5 = _hash_file(tmp_path, "md5")
            if actual_md5 != expected_md5:
                tmp_path.unlink(missing_ok=True)
                raise RuntimeError(
                    f"MD5 mismatch for {dest.name}: expected {expected_md5}, got {actual_md5}"
                )
            tmp_path.replace(dest)
            return
        except urllib.error.HTTPError as exc:
            tmp_path.unlink(missing_ok=True)
            last_exc = exc
            if exc.code not in TRANSIENT_HTTP_CODES or attempt >= max_retries:
                raise
            delay = min(30.0, float(2**attempt))
            print(
                f"[attempt {attempt}/{max_retries}] Transient HTTP {exc.code}; retrying in {delay:.0f}s...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(delay)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            tmp_path.unlink(missing_ok=True)
            last_exc = exc
            if attempt >= max_retries:
                raise
            delay = min(30.0, float(2**attempt))
            print(
                f"[attempt {attempt}/{max_retries}] Transient network error ({exc}); retrying in {delay:.0f}s...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(delay)
    if last_exc is not None:  # pragma: no cover - defensive
        raise last_exc


def _verify_extracted_members(cache_dir: pathlib.Path, key: str) -> tuple[bool, dict[str, pathlib.Path], list[str]]:
    """Verify all extracted files for a dataset exist and match pinned SHA-256 digests."""
    spec = RECORDS[key]
    out_dir = cache_dir / key
    resolved: dict[str, pathlib.Path] = {}
    problems: list[str] = []
    for env_var, (_member_path, local_name, expected_sha) in spec["members"].items():
        candidate = out_dir / local_name
        if not candidate.is_file():
            problems.append(f"{env_var}: missing {candidate}")
            continue
        actual_sha = _hash_file(candidate, "sha256")
        if actual_sha != expected_sha:
            problems.append(f"{env_var}: SHA-256 mismatch for {local_name} (expected {expected_sha}, got {actual_sha})")
            continue
        resolved[env_var] = candidate.resolve()
    return (len(problems) == 0), resolved, problems


def _extract_verified_members(zip_path: pathlib.Path, out_dir: pathlib.Path, key: str) -> dict[str, pathlib.Path]:
    """Safely extract only the exact expected member paths and verify every SHA-256 atomically."""
    spec = RECORDS[key]
    out_dir.mkdir(parents=True, exist_ok=True)
    wanted = {
        member_path: (env_var, local_name, expected_sha)
        for env_var, (member_path, local_name, expected_sha) in spec["members"].items()
    }
    resolved: dict[str, pathlib.Path] = {}
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            norm_path = _validate_safe_zip_member(member)
            if norm_path not in wanted:
                continue
            env_var, local_name, expected_sha = wanted[norm_path]
            dest = (out_dir / local_name).resolve()
            if dest.parent != out_dir.resolve():
                raise RuntimeError(f"Refusing extraction outside target directory: {dest}")
            tmp_dest = dest.with_suffix(dest.suffix + ".part")
            try:
                with zf.open(member, "r") as src, tmp_dest.open("wb") as dst:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        dst.write(chunk)
                actual_sha = _hash_file(tmp_dest, "sha256")
                if actual_sha != expected_sha:
                    raise RuntimeError(
                        f"SHA-256 mismatch for {norm_path}: expected {expected_sha}, got {actual_sha}"
                    )
                tmp_dest.replace(dest)
                resolved[env_var] = dest
            finally:
                tmp_dest.unlink(missing_ok=True)

    missing = [env_var for env_var in spec["members"] if env_var not in resolved]
    if missing:
        raise RuntimeError(f"Missing expected files in {zip_path.name}: {missing}")
    return resolved


def _download_and_extract(
    cache_dir: pathlib.Path,
    key: str,
    *,
    offline_only: bool = False,
    max_retries: int = 5,
    timeout_s: float = 90.0,
) -> dict[str, pathlib.Path]:
    ok, resolved, problems = _verify_extracted_members(cache_dir, key)
    if ok:
        return resolved
    if offline_only:
        raise RuntimeError(
            f"Offline verification failed for dataset '{key}' in {cache_dir}: " + "; ".join(problems)
        )

    spec = RECORDS[key]
    out_dir = cache_dir / key
    zip_path = cache_dir / spec["zip_name"]
    if not (zip_path.is_file() and _hash_file(zip_path, "md5") == spec["zip_md5"]):
        _download_with_retries(
            spec["url"],
            zip_path,
            expected_md5=spec["zip_md5"],
            max_retries=max_retries,
            timeout_s=timeout_s,
        )
    return _extract_verified_members(zip_path, out_dir, key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch and SHA-256 verify public Zenodo reference datasets.")
    parser.add_argument("--cache-dir", default=".cache/public_refs", help="Cache directory for downloaded archives.")
    parser.add_argument("--datasets", nargs="+", choices=["diclo", "braf"], default=["diclo", "braf"])
    parser.add_argument("--write-github-env", action="store_true", help="Append paths to $GITHUB_ENV when set.")
    parser.add_argument(
        "--offline-only",
        action="store_true",
        help="Verify pre-fetched files strictly offline (fail closed if missing or corrupted; zero downloads).",
    )
    parser.add_argument("--max-retries", type=int, default=5, help="Maximum bounded download attempts (default: 5).")
    parser.add_argument("--timeout", type=float, default=90.0, help="Per-attempt HTTP timeout in seconds (default: 90).")
    args = parser.parse_args(argv)

    cache_dir = pathlib.Path(args.cache_dir).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)

    env_map: dict[str, str] = {}
    for key in args.datasets:
        for env_var, path in _download_and_extract(
            cache_dir,
            key,
            offline_only=bool(args.offline_only),
            max_retries=int(args.max_retries),
            timeout_s=float(args.timeout),
        ).items():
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
