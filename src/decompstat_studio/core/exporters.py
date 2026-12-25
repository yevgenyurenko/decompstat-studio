"""Reproducible, non-overwriting provenance-tracked export bundle generator (CSV, JSON, CLI replay, offline HTML)."""
from __future__ import annotations

import gzip
import hashlib
import html
import importlib.util
import json
import os
import pathlib
import platform
import shlex
import subprocess
import sys
import sysconfig
import tempfile
import time
from importlib import metadata as importlib_metadata
from typing import Any

import numpy as np
import pandas as pd

from decompstat_studio import __version__ as STUDIO_VERSION
from decompstat_studio import get_source_commit
from decompstat_studio.core.security import validate_safe_local_path


def resolve_decompstat_cli_cmd() -> list[str]:
    """Resolve the pinned ``decompstat`` CLI strictly within the active Python environment.

    Never falls back to an arbitrary ``PATH`` lookup so reproducible replay always invokes
    the pinned backend installed in ``sys.executable``'s environment. Checks environment-specific
    script directories first, then falls back to the verified ``decompstat.cli`` module entry
    point of the current interpreter.
    """
    exe_name = "decompstat.exe" if os.name == "nt" else "decompstat"
    py_exe = pathlib.Path(sys.executable)
    candidate_dirs: list[pathlib.Path] = []

    scripts_dir = sysconfig.get_path("scripts")
    if scripts_dir:
        candidate_dirs.append(pathlib.Path(scripts_dir))
    candidate_dirs.append(py_exe.parent)
    if os.name == "nt":
        candidate_dirs.append(py_exe.parent / "Scripts")
    resolved_parent = py_exe.resolve().parent
    candidate_dirs.append(resolved_parent)
    if os.name == "nt":
        candidate_dirs.append(resolved_parent / "Scripts")

    seen: set[str] = set()
    for d in candidate_dirs:
        key = os.path.normcase(str(d))
        if key in seen:
            continue
        seen.add(key)
        cand = d / exe_name
        if cand.is_file():
            return [str(cand)]

    if importlib.util.find_spec("decompstat.cli") is not None:
        return [sys.executable, "-m", "decompstat.cli"]

    raise FileNotFoundError(
        "Could not locate the pinned 'decompstat' CLI or 'decompstat.cli' module in the active Python environment."
    )


def _collect_dependency_versions() -> dict[str, str]:
    pkgs = ("decompstat", "panel", "bokeh", "numpy", "pandas", "scipy", "PyYAML", "psutil")
    out: dict[str, str] = {"python": sys.version.split()[0]}
    for pkg in pkgs:
        try:
            out[pkg] = importlib_metadata.version(pkg)
        except importlib_metadata.PackageNotFoundError:
            out[pkg] = "not-installed"
    return out

BINDING_PARAM_KEYS = (
    "system_id",
    "state_id",
    "replica_id",
    "component",
    "primary_method",
    "target_method",
    "top_k",
    "n_boot",
    "seed",
)
INT_BINDING_KEYS = ("top_k", "n_boot", "seed")


def _reject_control_chars(label: str, value: str) -> None:
    """Reject identifiers containing control characters (newlines, NUL, ...) at export time."""
    text = str(value)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError(
            f"Refusing to write a replay script: {label} contains control characters "
            f"({text!r}). Rename the selector/file or re-run with clean identifiers."
        )


def _sh_quote(value: str) -> str:
    """POSIX-shell single-quote quoting (audit F-7: no unquoted interpolation)."""
    return shlex.quote(str(value))


def _ps_quote(value: str) -> str:
    """PowerShell single-quote quoting with doubled apostrophes (audit F-7)."""
    return "'" + str(value).replace("'", "''") + "'"


def check_export_binding(
    result: dict[str, Any] | None,
    *,
    current_data_sha256: str,
    current_meta_sha256: str,
    current_params: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Bind an export to the dataset/parameters currently displayed (audit F-8, P0-5).

    The GUI calls this before writing a bundle; the check is pure and unit-testable.
    """
    if not result:
        return False, "Run an analysis before exporting."
    req = result.get("request", {}) or {}
    if str(req.get("data_sha256", "")) != str(current_data_sha256) or str(req.get("meta_sha256", "")) != str(
        current_meta_sha256
    ):
        return (
            False,
            "The displayed results were computed for a different dataset than the one currently "
            "loaded; re-run the analysis before exporting.",
        )
    for key in BINDING_PARAM_KEYS:
        if not current_params or key not in current_params:
            continue
        shown = current_params[key]
        used = req.get(key, "")
        if key in INT_BINDING_KEYS:
            try:
                if int(used) != int(shown):
                    return (
                        False,
                        f"Parameter '{key}' changed since the displayed results were computed "
                        f"({used} -> {shown}); re-run before exporting.",
                    )
            except (TypeError, ValueError):
                return False, f"Parameter '{key}' has an invalid value for export binding."
        elif str(used or "") != str(shown or ""):
            return (
                False,
                f"Parameter '{key}' changed since the displayed results were computed "
                f"({used!r} -> {shown!r}); re-run before exporting.",
            )
    return True, "ok"


def _write_exclusive_bytes(path: pathlib.Path, content: bytes) -> str:
    """Create file atomically with O_CREAT | O_EXCL (never silently overwrites existing files)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    return hashlib.sha256(content).hexdigest()


_UNCERTAINTY_REPLAY_TEMPLATE = '''"""Python replay of the Studio-side residue_uncertainty.csv (decompstat==1.0.1 backend).

Generated by DecompStat Studio.  The decompstat CLI has no command for this per-entity table,
so this script recomputes it with the same unmodified backend functions and compares the
result with residue_uncertainty.csv in the current working directory.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

from decompstat.compare import filter_by_selector
from decompstat.io import read_dataset
from decompstat.uncertainty import block_bootstrap_mean, naive_sem

DATA = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__DATA_NAME__)
META = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__META_NAME__)
SELECTOR = __SELECTOR__
N_BOOT = __N_BOOT__
SEED = __SEED__
CI = 0.95


def _entity_key(r1, r2):
    """Mirror decompstat_studio.core.entity_keys.entity_key (Phase 2E R2 escape)."""
    def esc(v):
        return str(v).replace("\\\\", "\\\\\\\\").replace("|", "\\\\|")

    return f"{esc(r1)}|{esc(r2)}"


def main() -> int:
    df, _meta = read_dataset(str(DATA), str(META))
    group = filter_by_selector(df, SELECTOR)
    sample_order = {str(sid): i for i, sid in enumerate(group["sample_id"].drop_duplicates().tolist())}
    rows = []
    for (r1, r2), part in group.groupby(["res_1", "res_2"], sort=True):
        part = part.assign(_order=part["sample_id"].astype(str).map(sample_order)).sort_values(
            "_order", kind="mergesort"
        )
        arr = part["energy_total"].to_numpy(dtype=np.float64)
        res = block_bootstrap_mean(arr, n_boot=N_BOOT, ci=CI, seed=SEED)
        rows.append(
            {
                "entity_key": _entity_key(r1, r2),
                "entity_label": f"{r1} :: {r2}",
                "res_1": str(r1),
                "res_2": str(r2),
                "n_samples": int(len(arr)),
                "mean_energy": float(res.mean),
                "ci_low": float(res.ci_low),
                "ci_high": float(res.ci_high),
                "ci_width": float(res.ci_high - res.ci_low),
                "g": float(res.g),
                "g_backend": str(getattr(res, "g_backend", "")),
                "n_eff": float(res.n_eff),
                "block_length": int(res.block_length),
                "naive_sem_comparison_only": float(naive_sem(arr)),
                "warning": str(getattr(res, "warning", "")),
            }
        )
    out = pd.DataFrame(rows).sort_values("mean_energy", ascending=True).reset_index(drop=True)
    out.to_csv("replay_residue_uncertainty.csv", index=False)
    print(f"wrote replay_residue_uncertainty.csv ({len(out)} entities)")

    ref = Path("residue_uncertainty.csv")
    if ref.exists():
        bundle = pd.read_csv(ref)
        merged = bundle.merge(out, on=["res_1", "res_2"], suffixes=("_bundle", "_replay"))
        numeric = [
            "n_samples",
            "mean_energy",
            "ci_low",
            "ci_high",
            "ci_width",
            "g",
            "n_eff",
            "block_length",
            "naive_sem_comparison_only",
        ]
        worst = 0.0
        for col in numeric:
            a = merged[f"{col}_bundle"].to_numpy(dtype=float)
            b = merged[f"{col}_replay"].to_numpy(dtype=float)
            if np.isnan(a).all() and np.isnan(b).all():
                continue
            worst = max(worst, float(np.nanmax(np.abs(a - b))))
        print(f"max_abs_diff_vs_bundle: {worst:.3e} over {len(merged)} entities")
        if len(merged) != len(bundle) or len(out) != len(bundle):
            print(f"WARNING: entity count differs (bundle={len(bundle)}, replay={len(out)}, merged={len(merged)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _build_uncertainty_replay_script(
    *, data_name: str, meta_name: str, selector: str, n_boot: int, seed: int
) -> str:
    """Render the standalone Python replay for ``residue_uncertainty.csv``."""
    return (
        _UNCERTAINTY_REPLAY_TEMPLATE.replace("__DATA_NAME__", repr(str(data_name)))
        .replace("__META_NAME__", repr(str(meta_name)))
        .replace("__SELECTOR__", repr(str(selector)))
        .replace("__N_BOOT__", str(int(n_boot)))
        .replace("__SEED__", str(int(seed)))
    )


def _selector_str(req: dict[str, Any], method_id: str) -> str:
    parts = [
        f"system_id={req['system_id']}",
        f"state_id={req['state_id']}",
        f"method_id={method_id}",
        f"component={req['component']}",
    ]
    if req.get("replica_id"):
        parts.insert(2, f"replica_id={req['replica_id']}")
    return ",".join(parts)


def export_reproducible_bundle(
    result: dict[str, Any],
    out_root: pathlib.Path | str,
    *,
    bundle_name: str = "",
    structure_info: dict[str, Any] | None = None,
    mapping_info: dict[str, Any] | None = None,
    scientific_config: dict[str, Any] | None = None,
    allowed_roots: list[pathlib.Path] | None = None,
) -> dict[str, Any]:
    """Write a self-contained, non-overwriting provenance bundle with CSVs, JSON, CLI replay scripts, and HTML report."""
    root = validate_safe_local_path(out_root, allowed_roots=allowed_roots, allow_nonexistent=True)
    root.mkdir(parents=True, exist_ok=True)

    req = result["request"]
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    raw_name = bundle_name.strip()
    if raw_name and ("/" in raw_name or "\\" in raw_name or ".." in raw_name):
        raise ValueError("Bundle name must be a single folder name without path separators or '..'.")
    safe_base = "".join(c if c.isalnum() or c in "-_" else "_" for c in (raw_name or f"decompstat_run_{ts}")).strip("_")
    if not safe_base:
        safe_base = f"decompstat_run_{ts}"
    bundle_dir = (root / safe_base).resolve()
    bundle_dir.relative_to(root.resolve())
    if bundle_dir.exists():
        # Never silently overwrite — append monotonic suffix
        idx = 2
        while (root / f"{safe_base}_{idx}").exists():
            idx += 1
        bundle_dir = (root / f"{safe_base}_{idx}").resolve()
        bundle_dir.relative_to(root.resolve())
    bundle_dir.mkdir(parents=True, exist_ok=False)

    output_hashes: dict[str, str] = {}

    def save_csv(filename: str, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        csv_bytes = pd.DataFrame(records).to_csv(index=False).encode("utf-8")
        output_hashes[filename] = _write_exclusive_bytes(bundle_dir / filename, csv_bytes)

    save_csv("residue_uncertainty.csv", result.get("uncertainty_records", []))
    save_csv("rank_stability.csv", result.get("rank_stability_records", []))
    save_csv("paired_comparison.csv", result.get("paired_records", []))

    if result.get("rank_agreement") is not None:
        ra_bytes = json.dumps(result["rank_agreement"], indent=2).encode("utf-8")
        output_hashes["rank_agreement.json"] = _write_exclusive_bytes(bundle_dir / "rank_agreement.json", ra_bytes)

    # Deterministic CLI replay scripts (Bash + PowerShell) -- Phase 2C (audit F-7, P0-6).
    # Every interpolated value is quoted for its target shell; identifiers containing
    # control characters are rejected at export time.
    data_name = req["data_basename"]
    meta_name = req["meta_basename"]
    sel_a = _selector_str(req, req["primary_method"])
    n_boot = int(req["n_boot"])
    top_k = int(req["top_k"])
    seed = int(req["seed"])
    _reject_control_chars("data_basename", data_name)
    _reject_control_chars("meta_basename", meta_name)
    _reject_control_chars("selector", sel_a)
    sel_b = ""
    if req.get("target_method"):
        sel_b = _selector_str(req, req["target_method"])
        _reject_control_chars("selector", sel_b)

    sh_lines = [
        "#!/usr/bin/env bash",
        "# Reproducible DecompStat v1.0.1 CLI replay script generated by DecompStat Studio",
        "set -euo pipefail",
        'DATA="${1:-}"',
        'META="${2:-}"',
        f'if [ -z "$DATA" ]; then DATA={_sh_quote(data_name)}; fi',
        f'if [ -z "$META" ]; then META={_sh_quote(meta_name)}; fi',
        "",
        f'decompstat rank-stability "$DATA" "$META" --group {_sh_quote(sel_a)} --top-k {top_k} --n-boot {n_boot} --seed {seed} --out replay_rank_stability.csv',
    ]
    ps_lines = [
        "# Reproducible DecompStat v1.0.1 CLI replay script generated by DecompStat Studio",
        f"param([string]$Data = {_ps_quote(data_name)}, [string]$Meta = {_ps_quote(meta_name)})",
        "$ErrorActionPreference = 'Stop'",
        f'decompstat rank-stability "$Data" "$Meta" --group {_ps_quote(sel_a)} --top-k {top_k} --n-boot {n_boot} --seed {seed} --out replay_rank_stability.csv',
    ]
    if req.get("target_method"):
        if result.get("paired_records"):
            sh_lines.append(
                f'decompstat compare "$DATA" "$META" --ref {_sh_quote(sel_a)} --target {_sh_quote(sel_b)} --n-boot {n_boot} --seed {seed} --out replay_paired_comparison.csv'
            )
            ps_lines.append(
                f'decompstat compare "$Data" "$Meta" --ref {_ps_quote(sel_a)} --target {_ps_quote(sel_b)} --n-boot {n_boot} --seed {seed} --out replay_paired_comparison.csv'
            )
        if result.get("rank_agreement") is not None:
            sh_lines.append(
                f'decompstat rank-agreement "$DATA" "$META" --group-a {_sh_quote(sel_a)} --group-b {_sh_quote(sel_b)} --top-k {top_k} --out replay_rank_agreement.json'
            )
            ps_lines.append(
                f'decompstat rank-agreement "$Data" "$Meta" --group-a {_ps_quote(sel_a)} --group-b {_ps_quote(sel_b)} --top-k {top_k} --out replay_rank_agreement.json'
            )

    output_hashes["replay_cli.sh"] = _write_exclusive_bytes(
        bundle_dir / "replay_cli.sh", ("\n".join(sh_lines) + "\n").encode("utf-8")
    )
    output_hashes["replay_cli.ps1"] = _write_exclusive_bytes(
        bundle_dir / "replay_cli.ps1", ("\n".join(ps_lines) + "\n").encode("utf-8")
    )
    # Python replay for the Studio-side per-entity uncertainty table (audit F-5/P1-7 gap):
    # the backend CLI has no command for this table, so replay it through the same
    # unmodified decompstat functions and compare against the exported CSV.
    output_hashes["replay_uncertainty.py"] = _write_exclusive_bytes(
        bundle_dir / "replay_uncertainty.py",
        _build_uncertainty_replay_script(
            data_name=data_name,
            meta_name=meta_name,
            selector=sel_a,
            n_boot=n_boot,
            seed=seed,
        ).encode("utf-8"),
    )

    # PRA-03 (v0.3.1): native-import bundles retain the converted canonical CSV (gzip) and metadata,
    # so `verify --replay` works after the original session ends and temporary inputs are removed.
    native_prov = result.get("native_import_provenance")
    is_native_import = isinstance(native_prov, dict) and bool(native_prov.get("native_import"))
    bundled_inputs: dict[str, Any] = {}
    input_bundling: dict[str, Any] = {"native_import": bool(is_native_import), "bundled": False, "note": ""}
    if is_native_import:
        req_data_path = str(req.get("data_path") or "").strip()
        req_meta_path = str(req.get("meta_path") or "").strip()
        if req_data_path and req_meta_path and pathlib.Path(req_data_path).is_file() and pathlib.Path(req_meta_path).is_file():
            dp = pathlib.Path(req_data_path)
            mp = pathlib.Path(req_meta_path)
            if _sha256_path(dp) != str(req["data_sha256"]) or _sha256_path(mp) != str(req["meta_sha256"]):
                raise ValueError(
                    "Native input files changed since the analysis was run (SHA-256 mismatch); refusing to bundle stale inputs."
                )
            reserved = set(output_hashes) | {"provenance.json", "report.html"}
            data_bundle_name = data_name if data_name.endswith(".gz") else f"{data_name}.gz"
            meta_bundle_name = meta_name
            if data_bundle_name in reserved or "/" in data_bundle_name or "\\" in data_bundle_name or ".." in data_bundle_name:
                data_bundle_name = "input_" + data_bundle_name.replace("/", "_").replace("\\", "_")
            if meta_bundle_name in reserved or "/" in meta_bundle_name or "\\" in meta_bundle_name or ".." in meta_bundle_name:
                meta_bundle_name = "input_" + meta_bundle_name.replace("/", "_").replace("\\", "_")
            raw_csv = dp.read_bytes()
            if data_name.endswith(".gz"):
                gz_bytes = raw_csv
                compressed_sha = _sha256_path(dp)
            else:
                gz_bytes = gzip.compress(raw_csv, mtime=0)
                compressed_sha = hashlib.sha256(gz_bytes).hexdigest()
            output_hashes[data_bundle_name] = _write_exclusive_bytes(bundle_dir / data_bundle_name, gz_bytes)
            output_hashes[meta_bundle_name] = _write_exclusive_bytes(bundle_dir / meta_bundle_name, mp.read_bytes())
            bundled_inputs = {
                "data": {
                    "bundled_filename": data_bundle_name,
                    "compression": "gzip",
                    "sha256": str(req["data_sha256"]),
                    "bundled_sha256": compressed_sha,
                    "original_basename": data_name,
                },
                "metadata": {
                    "bundled_filename": meta_bundle_name,
                    "compression": "none",
                    "sha256": str(req["meta_sha256"]),
                    "original_basename": meta_name,
                },
            }
            input_bundling = {
                "native_import": True,
                "bundled": True,
                "note": (
                    "Converted canonical CSV (gzip-compressed) and metadata are retained inside this bundle; "
                    "`verify <bundle> --replay` uses them automatically without the original session files."
                ),
            }
        else:
            input_bundling = {
                "native_import": True,
                "bundled": False,
                "note": (
                    "Converted canonical CSV/metadata could not be read at export time and were not bundled; "
                    f"keep '{data_name}' and '{meta_name}' (with matching SHA-256) to verify and replay."
                ),
            }
    else:
        input_bundling = {
            "native_import": False,
            "bundled": False,
            "note": (
                "Canonical (non-native) datasets are not copied into the bundle; keep the original input files "
                f"'{data_name}' and '{meta_name}' (with the recorded SHA-256) to verify inputs and replay."
            ),
        }

    # Self-contained offline HTML report (zero external CSS/JS/fonts)
    top_rs = result.get("rank_stability_records", [])[:15]
    top_rows_html = "\n".join(
        f"<tr><td>{html.escape(str(r.get('res_1', '')))}</td>"
        f"<td>{float(r.get('mean_energy', 0.0)):.4f}</td>"
        f"<td>{float(r.get('point_rank', 0.0)):.1f}</td>"
        f"<td>{float(r.get('median_rank', 0.0)):.1f}</td>"
        f"<td>[{float(r.get('rank_ci_low', 0.0)):.1f}, {float(r.get('rank_ci_high', 0.0)):.1f}]</td>"
        f"<td>{float(r.get('top_k_probability', 0.0)):.3f}</td></tr>"
        for r in top_rs
    )
    warn_html = (
        "<ul>" + "".join(f"<li>{html.escape(w)}</li>" for w in result.get("warnings", [])) + "</ul>"
        if result.get("warnings")
        else "<p>None</p>"
    )
    ra_html = (
        f"<pre>{html.escape(json.dumps(result['rank_agreement'], indent=2))}</pre>"
        if result.get("rank_agreement") is not None
        else "<p>Not computed (single method).</p>"
    )
    # Per-entity backend diagnostics (audit F-3 / P0-7): never drop warning / g_backend.
    unc_records = result.get("uncertainty_records", []) or []
    per_entity_warning_counts: dict[str, int] = {}
    g_backend_values: set[str] = set()
    for _rec in unc_records:
        _w = str(_rec.get("warning", "") or "")
        if _w:
            per_entity_warning_counts[_w] = per_entity_warning_counts.get(_w, 0) + 1
        _gb = str(_rec.get("g_backend", "") or "")
        if _gb:
            g_backend_values.add(_gb)
    if per_entity_warning_counts:
        diag_html = "<ul>" + "".join(
            f"<li><code>{html.escape(code)}</code>: {count} of {len(unc_records)} entities</li>"
            for code, count in sorted(per_entity_warning_counts.items())
        ) + "</ul>"
    else:
        diag_html = f"<p>None of the {len(unc_records)} entities carried a backend warning code.</p>"
    diag_html += (
        f"<p>g_backend estimator(s) reported by <code>block_bootstrap_mean</code>: "
        f"<code>{html.escape(', '.join(sorted(g_backend_values)) or 'none')}</code></p>"
    )
    report_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>DecompStat Studio Report — {html.escape(req['system_id'])}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; color: #0f172a; max-width: 1080px; margin: 24px auto; padding: 0 16px; }}
  h1, h2 {{ color: #0f172a; border-bottom: 1px solid #cbd5e1; padding-bottom: 6px; }}
  table {{ border-collapse: collapse; width: 100%; margin: 12px 0; font-size: 13px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 6px 8px; text-align: left; }}
  th {{ background: #f1f5f9; }}
  code, pre {{ background: #f8fafc; padding: 2px 6px; border-radius: 4px; font-size: 12px; }}
  .meta {{ background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; padding: 12px; font-size: 13px; }}
</style>
</head>
<body>
<h1>DecompStat Studio v{STUDIO_VERSION} — Scientific Analysis Report</h1>
<div class="meta">
  <b>Backend:</b> <code>decompstat=={html.escape(result['decompstat_version'])}</code> |
  <b>UTC Timestamp:</b> <code>{ts}</code> |
  <b>System:</b> <code>{html.escape(req['system_id'])}</code> |
  <b>State:</b> <code>{html.escape(req['state_id'])}</code> |
  <b>Replica:</b> <code>{html.escape(req.get('replica_id') or 'single')}</code> |
  <b>Primary Method:</b> <code>{html.escape(req['primary_method'])}</code> |
  <b>Target Method:</b> <code>{html.escape(req.get('target_method') or 'none')}</code><br>
  <b>Parameters:</b> <code>n_boot={n_boot}</code>, <code>top_k={top_k}</code>, <code>seed={seed}</code> |
  <b>Unit / Sign:</b> <code>{html.escape(req['energy_unit'])}</code> (<code>{html.escape(req['sign_convention'])}</code>)<br>
  <b>Input SHA-256:</b> <code>{html.escape(data_name)}</code> = <code>{req['data_sha256']}</code>;
  <code>{html.escape(meta_name)}</code> = <code>{req['meta_sha256']}</code>
</div>
<h2>Top-{len(top_rs)} Rank Stability Summary ({html.escape(req['primary_method'])})</h2>
<table>
  <thead><tr><th>Entity (res_1)</th><th>Mean ({html.escape(req['energy_unit'])})</th><th>Point Rank</th><th>Median Rank</th><th>Nominal 95% Rank CI</th><th>Top-{top_k} Prob</th></tr></thead>
  <tbody>{top_rows_html}</tbody>
</table>
<h2>Cross-Protocol Rank Agreement</h2>
{ra_html}
<h2>Per-Entity Uncertainty Diagnostics (backend <code>block_bootstrap_mean</code>)</h2>
{diag_html}
<p><i>All confidence intervals are nominal 95% moving-block bootstrap intervals without
multiple-testing correction; they partially account for temporal autocorrelation.</i></p>
<h2>Scientific Safeguards &amp; Warnings</h2>
{warn_html}
</body>
</html>
"""
    output_hashes["report.html"] = _write_exclusive_bytes(bundle_dir / "report.html", report_html.encode("utf-8"))

    # Complete provenance envelope (workspace-relative filenames only — no private absolute paths or tokens!)
    clean_structure: dict[str, Any] | None = None
    struct_name = (structure_info or {}).get("filename") or (structure_info or {}).get("name")
    if structure_info and struct_name:
        clean_structure = {
            "filename": pathlib.Path(str(struct_name)).name,
            "sha256": str(structure_info.get("sha256", "")),
            "ca_residue_count": int(structure_info.get("ca_residue_count", 0)),
        }

    provenance = {
        "schema": "decompstat-studio-provenance-v0.3",
        "timestamp_utc": ts,
        "decompstat_studio_version": STUDIO_VERSION,
        "source_commit": get_source_commit(),
        "decompstat_backend_version": result["decompstat_version"],
        "python_version": sys.version.split()[0],
        "platform": platform.system(),
        "dependency_versions": _collect_dependency_versions(),
        "input_files": {
            data_name: {"sha256": req["data_sha256"]},
            meta_name: {"sha256": req["meta_sha256"]},
        },
        "input_bundling": input_bundling,
        "bundled_inputs": bundled_inputs or None,
        "structure_file": clean_structure,
        "structure_mapping": mapping_info,
        "native_import": result.get("native_import_provenance"),
        "parameters": {
            "system_id": req["system_id"],
            "state_id": req["state_id"],
            "replica_id": req.get("replica_id") or "",
            "component": req["component"],
            "primary_method": req["primary_method"],
            "target_method": req.get("target_method") or "",
            "top_k": top_k,
            "n_boot": n_boot,
            "seed": seed,
            "energy_unit": req["energy_unit"],
            "sign_convention": req["sign_convention"],
        },
        "scientific_configuration": scientific_config or {
            "ci_level": 0.95,
            "ci_interpretation": "nominal_moving_block_bootstrap_unadjusted",
            "temporal_order_policy": "strict_monotonic_canonical_sample_order_with_constant_placeholder_time_ps_fallback_to_frame_id",
        },
        "warnings": result.get("warnings", []),
        "uncertainty_diagnostics": {
            "per_entity_warning_counts": per_entity_warning_counts,
            "g_backend_values": sorted(g_backend_values),
        },
        "paired_overlap": result.get("paired_overlap", {}),
        "output_files_sha256": output_hashes,
        "replay_scripts": {
            "cli_rank_stability_and_compare": "replay_cli.sh / replay_cli.ps1",
            "residue_uncertainty": "replay_uncertainty.py",
        },
    }
    prov_bytes = json.dumps(provenance, indent=2).encode("utf-8")
    prov_sha = _write_exclusive_bytes(bundle_dir / "provenance.json", prov_bytes)

    return {
        "bundle_dir": str(bundle_dir),
        "bundle_name": bundle_dir.name,
        "files_written": sorted(list(output_hashes.keys()) + ["provenance.json"]),
        "provenance_sha256": prov_sha,
        "input_bundling": input_bundling,
    }


def _sha256_path(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_exported_bundle(
    bundle_dir: pathlib.Path | str,
    *,
    data_path: pathlib.Path | str | None = None,
    meta_path: pathlib.Path | str | None = None,
    pdb_path: pathlib.Path | str | None = None,
    replay: bool = False,
    tolerance: float = 1e-12,
) -> tuple[bool, dict[str, Any]]:
    """Verify checksums, input hashes, and optional numerical replay of an exported bundle (Checklist #7).

    Returns ``(ok, report_dict)``. Any missing file, checksum mismatch, or numerical deviation
    causes ``ok`` to be ``False`` so CLI callers exit non-zero.
    """
    bdir = pathlib.Path(bundle_dir).resolve()
    prov_path = bdir / "provenance.json"
    errors: list[str] = []
    checks: dict[str, Any] = {
        "bundle_dir": str(bdir),
        "output_files_checked": 0,
        "output_files_matched": 0,
        "input_files_checked": 0,
        "bundled_inputs_used": False,
        "replay_executed": False,
        "replay_max_abs_diff": {},
    }

    if not bdir.is_dir():
        return False, {**checks, "ok": False, "errors": [f"Bundle directory does not exist: {bdir}"]}
    if not prov_path.is_file():
        return False, {**checks, "ok": False, "errors": ["Missing provenance.json in bundle directory."]}

    try:
        prov = json.loads(prov_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, {**checks, "ok": False, "errors": [f"Malformed provenance.json: {exc}"]}

    expected_outputs = prov.get("output_files_sha256")
    if not isinstance(expected_outputs, dict) or not expected_outputs:
        errors.append("provenance.json contains no output_files_sha256 entries (refusing vacuous verification).")
    else:
        for rel_name, exp_sha in expected_outputs.items():
            checks["output_files_checked"] += 1
            if "/" in rel_name or "\\" in rel_name or ".." in rel_name:
                errors.append(f"Unsafe output filename in provenance.json: {rel_name!r}")
                continue
            fp = (bdir / rel_name).resolve()
            try:
                fp.relative_to(bdir)
            except ValueError:
                errors.append(f"Output file escapes bundle directory: {rel_name!r}")
                continue
            if not fp.is_file():
                errors.append(f"Missing bundle file: {rel_name}")
                continue
            actual = _sha256_path(fp)
            if actual != str(exp_sha):
                errors.append(f"SHA-256 mismatch for {rel_name}: expected {exp_sha}, got {actual}")
            else:
                checks["output_files_matched"] += 1

    # Verify supplied input files (data, metadata, optional PDB) against provenance hashes
    input_files = prov.get("input_files") or {}
    in_names = list(input_files.keys())
    if data_path is not None:
        dp = pathlib.Path(data_path).resolve()
        if not dp.is_file():
            errors.append(f"Supplied data file not found: {dp}")
        else:
            checks["input_files_checked"] += 1
            exp = (input_files.get(dp.name) or (input_files.get(in_names[0]) if len(in_names) >= 1 else None) or {}).get("sha256")
            actual = _sha256_path(dp)
            if not exp or actual != exp:
                errors.append(f"Input data SHA-256 mismatch ({dp.name}): expected {exp}, got {actual}")

    if meta_path is not None:
        mp = pathlib.Path(meta_path).resolve()
        if not mp.is_file():
            errors.append(f"Supplied metadata file not found: {mp}")
        else:
            checks["input_files_checked"] += 1
            exp = (input_files.get(mp.name) or (input_files.get(in_names[1]) if len(in_names) >= 2 else None) or {}).get("sha256")
            actual = _sha256_path(mp)
            if not exp or actual != exp:
                errors.append(f"Input metadata SHA-256 mismatch ({mp.name}): expected {exp}, got {actual}")

    if pdb_path is not None:
        pp = pathlib.Path(pdb_path).resolve()
        sinfo = prov.get("structure_file") or {}
        if not pp.is_file():
            errors.append(f"Supplied PDB file not found: {pp}")
        elif not sinfo.get("sha256"):
            errors.append("provenance.json has no recorded structure_file SHA-256 to verify against.")
        else:
            checks["input_files_checked"] += 1
            actual = _sha256_path(pp)
            if actual != sinfo["sha256"]:
                errors.append(f"Structure PDB SHA-256 mismatch ({pp.name}): expected {sinfo['sha256']}, got {actual}")

    # PRA-03 (v0.3.1): verify bundled native-import inputs and use them for replay by default.
    bundled = prov.get("bundled_inputs") or {}
    bundled_data_file: pathlib.Path | None = None
    bundled_meta_file: pathlib.Path | None = None
    if isinstance(bundled, dict) and bundled:
        for kind in ("data", "metadata"):
            entry = bundled.get(kind) or {}
            fname = str(entry.get("bundled_filename", ""))
            if not fname or "/" in fname or "\\" in fname or ".." in fname:
                errors.append(f"Unsafe or missing bundled {kind} filename in provenance.json: {fname!r}")
                continue
            fp = (bdir / fname).resolve()
            try:
                fp.relative_to(bdir)
            except ValueError:
                errors.append(f"Bundled {kind} file escapes bundle directory: {fname!r}")
                continue
            if not fp.is_file():
                errors.append(f"Missing bundled {kind} file: {fname}")
                continue
            expected = str(entry.get("sha256") or "")
            if kind == "data" and entry.get("compression") == "gzip":
                h = hashlib.sha256()
                try:
                    with gzip.open(fp, "rb") as gz_in:
                        for chunk in iter(lambda: gz_in.read(1 << 20), b""):
                            h.update(chunk)
                    actual = h.hexdigest()
                except Exception as exc:
                    errors.append(f"Bundled data file is not a valid gzip stream ({fname}): {exc}")
                    continue
            else:
                actual = _sha256_path(fp)
            if not expected or actual != expected:
                errors.append(f"Bundled {kind} SHA-256 mismatch ({fname}): expected {expected}, got {actual}")
                continue
            if kind == "data":
                bundled_data_file = fp
            else:
                bundled_meta_file = fp

    replay_data_source: pathlib.Path | None = pathlib.Path(data_path).resolve() if data_path is not None else None
    replay_meta_source: pathlib.Path | None = pathlib.Path(meta_path).resolve() if meta_path is not None else None
    if replay_data_source is None and bundled_data_file is not None:
        replay_data_source = bundled_data_file
        checks["bundled_inputs_used"] = True
    if replay_meta_source is None and bundled_meta_file is not None:
        replay_meta_source = bundled_meta_file
        checks["bundled_inputs_used"] = True

    # Optional full numerical replay against unmodified decompstat==1.0.1 CLI + replay_uncertainty.py
    if replay:
        if replay_data_source is None or replay_meta_source is None:
            errors.append(
                "Replay verification requires both --data and --meta paths (or a bundle that retains bundled native inputs)."
            )
        elif not errors:
            checks["replay_executed"] = True
            params = prov.get("parameters") or {}
            sel_a = _selector_str(params, params["primary_method"])
            n_boot = int(params["n_boot"])
            top_k = int(params["top_k"])
            seed = int(params["seed"])
            cli_cmd = resolve_decompstat_cli_cmd()

            def _max_csv_diff(ref_csv: pathlib.Path, new_csv: pathlib.Path) -> float:
                a = pd.read_csv(ref_csv).sort_values(["res_1", "res_2"]).reset_index(drop=True)
                b = pd.read_csv(new_csv).sort_values(["res_1", "res_2"]).reset_index(drop=True)
                if len(a) != len(b):
                    raise ValueError(f"Row count mismatch: bundle={len(a)}, replay={len(b)}")
                num_cols = [c for c in a.columns if pd.api.types.is_numeric_dtype(a[c]) and c in b.columns]
                worst = 0.0
                for col in num_cols:
                    va = a[col].to_numpy(dtype=float)
                    vb = b[col].to_numpy(dtype=float)
                    if np.isnan(va).all() and np.isnan(vb).all():
                        continue
                    diff = float(np.nanmax(np.abs(va - vb)))
                    if np.isnan(diff):
                        raise ValueError(f"NaN mismatch in column {col}")
                    worst = max(worst, diff)
                return worst

            with tempfile.TemporaryDirectory(prefix="decompstat_verify_") as td:
                tdp = pathlib.Path(td)
                if (
                    bundled_data_file is not None
                    and replay_data_source == bundled_data_file
                    and (bundled.get("data") or {}).get("compression") == "gzip"
                ):
                    dp_use = tdp / "bundled_input.csv"
                    with gzip.open(bundled_data_file, "rb") as gz_in:
                        dp_use.write_bytes(gz_in.read())
                else:
                    dp_use = replay_data_source
                dp_str = str(dp_use.resolve())
                mp_str = str(replay_meta_source.resolve())
                # 1. Rank stability replay
                if (bdir / "rank_stability.csv").is_file():
                    out_rs = tdp / "rs.csv"
                    subprocess.run(
                        [*cli_cmd, "rank-stability", dp_str, mp_str, "--group", sel_a, "--top-k", str(top_k), "--n-boot", str(n_boot), "--seed", str(seed), "--out", str(out_rs)],
                        check=True, capture_output=True, text=True,
                    )
                    d_rs = _max_csv_diff(bdir / "rank_stability.csv", out_rs)
                    checks["replay_max_abs_diff"]["rank_stability.csv"] = d_rs
                    if d_rs > tolerance:
                        errors.append(f"Replay mismatch for rank_stability.csv: max_abs_diff={d_rs} > {tolerance}")

                # 2. Paired comparison replay
                if (bdir / "paired_comparison.csv").is_file() and params.get("target_method"):
                    sel_b = _selector_str(params, params["target_method"])
                    out_pc = tdp / "pc.csv"
                    subprocess.run(
                        [*cli_cmd, "compare", dp_str, mp_str, "--ref", sel_a, "--target", sel_b, "--n-boot", str(n_boot), "--seed", str(seed), "--out", str(out_pc)],
                        check=True, capture_output=True, text=True,
                    )
                    d_pc = _max_csv_diff(bdir / "paired_comparison.csv", out_pc)
                    checks["replay_max_abs_diff"]["paired_comparison.csv"] = d_pc
                    if d_pc > tolerance:
                        errors.append(f"Replay mismatch for paired_comparison.csv: max_abs_diff={d_pc} > {tolerance}")

                # 3. Rank agreement replay
                if (bdir / "rank_agreement.json").is_file() and params.get("target_method"):
                    sel_b = _selector_str(params, params["target_method"])
                    out_ra = tdp / "ra.json"
                    subprocess.run(
                        [*cli_cmd, "rank-agreement", dp_str, mp_str, "--group-a", sel_a, "--group-b", sel_b, "--top-k", str(top_k), "--out", str(out_ra)],
                        check=True, capture_output=True, text=True,
                    )
                    ref_ra = json.loads((bdir / "rank_agreement.json").read_text(encoding="utf-8"))
                    new_ra_raw = json.loads(out_ra.read_text(encoding="utf-8"))
                    new_ra = new_ra_raw["records"][0] if isinstance(new_ra_raw, dict) and "records" in new_ra_raw else new_ra_raw
                    ref_rho = ref_ra.get("spearman_rho")
                    new_rho = new_ra.get("spearman_rho")
                    if ref_rho is None and new_rho is None:
                        d_rho = 0.0
                    elif ref_rho is None or new_rho is None:
                        d_rho = float("inf")
                        errors.append(f"Replay mismatch for rank_agreement.json: spearman_rho bundle={ref_rho!r} vs replay={new_rho!r}")
                    else:
                        d_rho = abs(float(ref_rho) - float(new_rho))

                    ref_jac = ref_ra.get("top_k_jaccard")
                    new_jac = new_ra.get("top_k_jaccard")
                    if ref_jac is None and new_jac is None:
                        d_jac = 0.0
                    elif ref_jac is None or new_jac is None:
                        d_jac = float("inf")
                        errors.append(f"Replay mismatch for rank_agreement.json: top_k_jaccard bundle={ref_jac!r} vs replay={new_jac!r}")
                    else:
                        d_jac = abs(float(ref_jac) - float(new_jac))

                    if np.isfinite(d_rho) and np.isfinite(d_jac):
                        checks["replay_max_abs_diff"]["rank_agreement.json"] = max(d_rho, d_jac)
                        if max(d_rho, d_jac) > tolerance:
                            errors.append(f"Replay mismatch for rank_agreement.json: rho_diff={d_rho}, jaccard_diff={d_jac}")

                # 4. Residue uncertainty replay via replay_uncertainty.py
                if (bdir / "residue_uncertainty.csv").is_file() and (bdir / "replay_uncertainty.py").is_file():
                    subprocess.run(
                        [sys.executable, str(bdir / "replay_uncertainty.py"), dp_str, mp_str],
                        cwd=str(tdp),
                        check=True, capture_output=True, text=True,
                    )
                    d_unc = _max_csv_diff(bdir / "residue_uncertainty.csv", tdp / "replay_residue_uncertainty.csv")
                    checks["replay_max_abs_diff"]["residue_uncertainty.csv"] = d_unc
                    if d_unc > tolerance:
                        errors.append(f"Replay mismatch for residue_uncertainty.csv: max_abs_diff={d_unc} > {tolerance}")

    ok = len(errors) == 0
    return ok, {**checks, "ok": ok, "errors": errors}
