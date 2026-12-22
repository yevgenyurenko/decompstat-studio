"""Core unit, guardrail, export, and real published-dataset CLI parity tests for DecompStat Studio."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import subprocess
import time

import numpy as np
import pandas as pd
import psutil
import pytest

from decompstat_studio.core.compute_manager import AnalysisRequest, ComputeJobManager, run_analysis_sync
from decompstat_studio.core.dataset_cache import DatasetCache, build_conservative_metadata_template
from decompstat_studio.core.exporters import export_reproducible_bundle, resolve_decompstat_cli_cmd
from decompstat_studio.core.structure_mapper import (
    PDBResidue,
    load_pdb_text,
    map_entities_to_pdb,
    parse_pdb_ca_residues,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEMO_DIR = REPO_ROOT / "examples" / "thrombin_1ppb"


def _cli_cmd() -> list[str]:
    return resolve_decompstat_cli_cmd()


def test_dataset_cache_lru_and_security(tmp_path: pathlib.Path) -> None:
    cache = DatasetCache(max_memory_mb=0.05)  # Tiny budget forces LRU eviction on second dataset
    csv_p = DEMO_DIR / "thrombin_1ppb_decomp.csv"
    meta_p = DEMO_DIR / "thrombin_1ppb_meta.yaml"

    h1, hit1 = cache.load(csv_p, meta_p)
    assert hit1 is False
    assert h1.n_rows == 7680
    assert h1.df["energy_total"].dtype == np.float64
    assert isinstance(h1.df["res_1"].dtype, pd.CategoricalDtype)

    h1_again, hit2 = cache.load(csv_p, meta_p)
    assert hit2 is True
    assert h1_again.cache_key == h1.cache_key

    # Second distinct copy triggers LRU eviction under tiny budget
    csv2 = tmp_path / "copy.csv"
    csv2.write_bytes(csv_p.read_bytes() + b"\n")
    h2, hit3 = cache.load(csv2, meta_p)
    assert hit3 is False
    assert cache.entry_count == 1
    assert h2.cache_key != h1.cache_key

    # Security: reject unsupported compression & YAML alias & duplicate keys
    bad_bz2 = tmp_path / "bad.csv.bz2"
    bad_bz2.write_bytes(b"BZh91AY")
    with pytest.raises(ValueError, match="Only .csv and .csv.gz"):
        cache.load(bad_bz2, meta_p)

    alias_yaml = tmp_path / "alias.yaml"
    alias_yaml.write_text("a: &x 1\nb: *x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="anchors and aliases"):
        cache.load(csv_p, alias_yaml)

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text("schema_version: '0.1'\nschema_version: '0.1'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate metadata key"):
        cache.load(csv_p, dup_yaml)

    assert "snapshots_shared_across_methods: false" in build_conservative_metadata_template("TEST")


def test_structure_mapper_chains_icodes_and_offsets() -> None:
    pdb_txt = load_pdb_text(DEMO_DIR / "1PPB.pdb")
    pdb_res = parse_pdb_ca_residues(pdb_txt)
    assert len(pdb_res) >= 280

    # Multi-chain + insertion codes + chainless exact match + absent explicit chain (DSS-001) + unmatched token.
    # Phase 2C + DSS-001: explicitly chain-qualified tokens never fall back to another chain.
    entities = ["H:LEU60", "H:TYR60A", "H:TRP60D", "L:ASP1A", "L:LYS14A", "ASP189", "R:ASP:189", "UNKNOWN_LIG"]
    msum = map_entities_to_pdb(entities, pdb_res)
    assert msum.entity_to_pdb_key["H:LEU60"] == "H:60"
    assert msum.entity_to_pdb_key["H:TYR60A"] == "H:60A"
    assert msum.entity_to_pdb_key["H:TRP60D"] == "H:60D"
    assert msum.entity_to_pdb_key["L:ASP1A"] == "L:1A"
    assert msum.entity_to_pdb_key["L:LYS14A"] == "L:14A"
    assert msum.entity_to_pdb_key["ASP189"] == "H:189"
    assert "R:ASP:189" not in msum.entity_to_pdb_key
    assert msum.unmatched_entities == ["R:ASP:189", "UNKNOWN_LIG"]
    assert msum.exact_count == 6 and msum.mismatch_count == 0 and msum.ambiguous_count == 0

    # Offset is applied only when explicitly requested (never guessed).
    msum_off = map_entities_to_pdb(["H:LEU50"], pdb_res, resseq_offset=10)
    assert msum_off.entity_to_pdb_key["H:LEU50"] == "H:60"
    # A residue-type conflict at the offset position is rejected, not mapped.
    msum_bad_off = map_entities_to_pdb(["H:ALA50"], pdb_res, resseq_offset=10)
    assert msum_bad_off.mismatch_count == 1 and msum_bad_off.entity_to_pdb_key == {}

    # Public Diclofenac–COX2 role + chain identifiers; do not assign ligands to protein CA residues.
    public_pdb_res = [PDBResidue("A", 44, "", "ARG", (0.0, 0.0, 0.0))]
    public_map = map_entities_to_pdb(["R:A:ARG:44", "L:B:LIG:584"], public_pdb_res)
    assert public_map.entity_to_pdb_key == {"R:A:ARG:44": "A:44"}
    assert public_map.unmatched_entities == ["L:B:LIG:584"]


def test_spawn_worker_cancel_restart_and_windows_cleanup() -> None:
    mgr = ComputeJobManager()
    req_heavy = AnalysisRequest(
        data_path=str(DEMO_DIR / "thrombin_1ppb_decomp.csv"),
        meta_path=str(DEMO_DIR / "thrombin_1ppb_meta.yaml"),
        system_id="THROMBIN_1PPB_POC",
        state_id="WT",
        replica_id="R1",
        component="total",
        primary_method="GB2",
        target_method="GB5",
        top_k=10,
        n_boot=12000,
        seed=42,
    )
    pid_a = mgr.start(req_heavy)
    t0 = time.perf_counter()
    saw_progress = False
    while time.perf_counter() - t0 < 35.0:
        st = mgr.poll()
        if st.pct >= 5 and st.status == "running":
            saw_progress = True
            break
        time.sleep(0.06)

    cancel_st = mgr.cancel()
    assert saw_progress is True
    assert cancel_st.status == "cancelled"
    assert cancel_st.surviving_children == 0
    assert cancel_st.cancel_latency_ms is not None and cancel_st.cancel_latency_ms < 2500.0
    assert not psutil.pid_exists(pid_a)

    # Immediate restart to completion verifying Guardrail #3 (3.0s join prevents Windows DLL teardown residue)
    req_fast = AnalysisRequest(
        data_path=str(DEMO_DIR / "thrombin_1ppb_decomp.csv"),
        meta_path=str(DEMO_DIR / "thrombin_1ppb_meta.yaml"),
        system_id="THROMBIN_1PPB_POC",
        state_id="WT",
        replica_id="R1",
        component="total",
        primary_method="GB2",
        target_method="GB5",
        top_k=10,
        n_boot=400,
        seed=42,
    )
    pid_b = mgr.start(req_fast)
    t1 = time.perf_counter()
    while time.perf_counter() - t1 < 90.0:
        st_b = mgr.poll()
        if st_b.status in ("completed", "error"):
            break
        time.sleep(0.08)

    assert mgr.state.status == "completed"
    assert mgr.last_result is not None
    assert len(mgr.last_result["paired_records"]) == 48
    assert not psutil.pid_exists(pid_b)


def test_reproducible_non_overwriting_export(tmp_path: pathlib.Path) -> None:
    req = AnalysisRequest(
        data_path=str(DEMO_DIR / "thrombin_1ppb_decomp.csv"),
        meta_path=str(DEMO_DIR / "thrombin_1ppb_meta.yaml"),
        system_id="THROMBIN_1PPB_POC",
        state_id="WT",
        replica_id="R1",
        component="total",
        primary_method="GB2",
        target_method="GB5",
        top_k=10,
        n_boot=400,
        seed=42,
    )
    res = run_analysis_sync(req)
    exp1 = export_reproducible_bundle(res, tmp_path, bundle_name="study_run")
    exp2 = export_reproducible_bundle(res, tmp_path, bundle_name="study_run")

    assert exp1["bundle_name"] == "study_run"
    assert exp2["bundle_name"] == "study_run_2"

    bdir = pathlib.Path(exp1["bundle_dir"])
    prov = json.loads((bdir / "provenance.json").read_text(encoding="utf-8"))
    assert prov["decompstat_backend_version"] == "1.0.1"
    for fname, expected_sha in prov["output_files_sha256"].items():
        actual_sha = hashlib.sha256((bdir / fname).read_bytes()).hexdigest()
        assert actual_sha == expected_sha
    # Ensure no private host path leaked inside provenance.json
    prov_txt = (bdir / "provenance.json").read_text(encoding="utf-8")
    assert "C:\\Users\\" not in prov_txt and "/home/" not in prov_txt


def _verify_real_dataset_cli_parity(
    data_path: pathlib.Path,
    meta_path: pathlib.Path,
    *,
    system_id: str,
    state_id: str,
    replica_id: str,
    component: str,
    method_a: str,
    method_b: str,
    tmp_path: pathlib.Path,
    n_boot: int = 1000,
    top_k: int = 10,
    seed: int = 42,
) -> dict:
    req = AnalysisRequest(
        data_path=str(data_path),
        meta_path=str(meta_path),
        system_id=system_id,
        state_id=state_id,
        replica_id=replica_id,
        component=component,
        primary_method=method_a,
        target_method=method_b,
        top_k=top_k,
        n_boot=n_boot,
        seed=seed,
    )
    studio_res = run_analysis_sync(req)

    def _sel(m: str) -> str:
        parts = [f"system_id={system_id}", f"state_id={state_id}", f"method_id={m}", f"component={component}"]
        if replica_id:
            parts.insert(2, f"replica_id={replica_id}")
        return ",".join(parts)

    sel_a = _sel(method_a)
    sel_b = _sel(method_b)
    cli_cmd = _cli_cmd()

    # Direct API parity for the Studio-specific per-entity uncertainty table.
    from decompstat.compare import block_bootstrap_mean, filter_by_selector
    from decompstat.io import read_dataset
    from decompstat.uncertainty import naive_sem

    api_df, _api_meta = read_dataset(str(data_path), str(meta_path))
    api_primary = filter_by_selector(api_df, sel_a)
    # Phase 2C: entity identity is (res_1, res_2); the per-entity series uses the backend's
    # canonical sample order (first appearance of sample_id in the selected group).
    actual_unc = {str(row["entity_key"]): row for row in studio_res["uncertainty_records"]}
    sample_order = {str(s): i for i, s in enumerate(api_primary["sample_id"].drop_duplicates().tolist())}
    unc_diffs: list[float] = []
    api_groups = list(api_primary.groupby(["res_1", "res_2"], sort=True))
    assert len(actual_unc) == len(api_groups)
    for (r1, r2), part in api_groups:
        part = part.assign(_order=part["sample_id"].astype(str).map(sample_order)).sort_values(
            "_order", kind="mergesort"
        )
        arr = part["energy_total"].to_numpy(dtype=np.float64)
        expected = block_bootstrap_mean(arr, n_boot=n_boot, ci=0.95, seed=seed)
        actual = actual_unc[f"{r1}|{r2}"]
        expected_values = {
            "mean_energy": expected.mean,
            "ci_low": expected.ci_low,
            "ci_high": expected.ci_high,
            "ci_width": expected.ci_high - expected.ci_low,
            "g": expected.g,
            "n_eff": expected.n_eff,
            "block_length": expected.block_length,
            "naive_sem_comparison_only": float(naive_sem(arr)),
        }
        unc_diffs.extend(abs(float(actual[key]) - float(value)) for key, value in expected_values.items())
        assert str(actual["warning"]) == str(expected.warning)
        assert str(actual["g_backend"]) == str(expected.g_backend)
    unc_diff = max(unc_diffs, default=0.0)
    assert unc_diff == 0.0

    cli_comp_p = tmp_path / "cli_comp.csv"
    cli_rs_p = tmp_path / "cli_rs.csv"
    cli_ra_p = tmp_path / "cli_ra.json"

    subprocess.run(
        [*cli_cmd, "compare", str(data_path), str(meta_path), "--ref", sel_a, "--target", sel_b, "--n-boot", str(n_boot), "--seed", str(seed), "--out", str(cli_comp_p)],
        check=True, capture_output=True, text=True,
    )
    subprocess.run(
        [*cli_cmd, "rank-stability", str(data_path), str(meta_path), "--group", sel_a, "--top-k", str(top_k), "--n-boot", str(n_boot), "--seed", str(seed), "--out", str(cli_rs_p)],
        check=True, capture_output=True, text=True,
    )
    subprocess.run(
        [*cli_cmd, "rank-agreement", str(data_path), str(meta_path), "--group-a", sel_a, "--group-b", sel_b, "--top-k", str(top_k), "--out", str(cli_ra_p)],
        check=True, capture_output=True, text=True,
    )

    s_comp = pd.DataFrame(studio_res["paired_records"]).sort_values(["res_1", "res_2"]).reset_index(drop=True)
    c_comp = pd.read_csv(cli_comp_p).sort_values(["res_1", "res_2"]).reset_index(drop=True)
    comp_cols = [c for c in s_comp.columns if pd.api.types.is_numeric_dtype(s_comp[c]) and c in c_comp.columns]
    comp_diff = max(float(np.nanmax(np.abs(s_comp[c].to_numpy(float) - c_comp[c].to_numpy(float)))) for c in comp_cols)

    s_rs = pd.DataFrame(studio_res["rank_stability_records"]).sort_values(["res_1", "res_2"]).reset_index(drop=True)
    c_rs = pd.read_csv(cli_rs_p).sort_values(["res_1", "res_2"]).reset_index(drop=True)
    rs_cols = [c for c in s_rs.columns if pd.api.types.is_numeric_dtype(s_rs[c]) and c in c_rs.columns]
    rs_diff = max(float(np.nanmax(np.abs(s_rs[c].to_numpy(float) - c_rs[c].to_numpy(float)))) for c in rs_cols)

    c_ra_report = json.loads(cli_ra_p.read_text(encoding="utf-8"))
    assert len(c_ra_report["records"]) == 1
    c_ra = c_ra_report["records"][0]
    s_ra = studio_res["rank_agreement"]
    rho_diff = abs(float(s_ra["spearman_rho"]) - float(c_ra["spearman_rho"]))
    jac_diff = abs(float(s_ra["top_k_jaccard"]) - float(c_ra["top_k_jaccard"]))

    assert comp_diff <= 1e-12
    assert rs_diff <= 1e-12
    assert rho_diff <= 1e-12
    assert jac_diff <= 1e-12
    return {
        "n_entities": len(s_comp),
        "uncertainty_api_max_abs_diff": unc_diff,
        "paired_max_abs_diff": comp_diff,
        "rank_stability_max_abs_diff": rs_diff,
        "spearman_rho_diff": rho_diff,
        "jaccard_diff": jac_diff,
        "spearman_rho": float(s_ra["spearman_rho"]),
        "top_k_jaccard": float(s_ra["top_k_jaccard"]),
    }


def _require_public_ref_or_skip(reason: str) -> None:
    if os.environ.get("STUDIO_REQUIRE_PUBLIC_REF", "").strip().lower() in ("1", "true", "yes"):
        pytest.fail(f"Required public reference dataset unavailable (STUDIO_REQUIRE_PUBLIC_REF=1): {reason}")
    pytest.skip(reason)


def test_real_published_diclofenac_cox2_cli_parity(tmp_path: pathlib.Path) -> None:
    """Validate against real published Diclofenac-COX2 dataset (Zenodo 10.5281/zenodo.22045660) when configured."""
    data_env = os.environ.get("STUDIO_REF_DICLO_CSV", "").strip()
    meta_env = os.environ.get("STUDIO_REF_DICLO_META", "").strip()
    if not data_env or not meta_env or not pathlib.Path(data_env).is_file():
        _require_public_ref_or_skip("Set STUDIO_REF_DICLO_CSV and STUDIO_REF_DICLO_META to run real Diclofenac-COX2 parity test.")

    cache = DatasetCache()
    handle, _ = cache.load(data_env, meta_env)
    metrics = _verify_real_dataset_cli_parity(
        pathlib.Path(data_env),
        pathlib.Path(meta_env),
        system_id=handle.systems[0],
        state_id=handle.states[0],
        replica_id=handle.replicas[0] if handle.replicas else "",
        component=handle.components[0],
        method_a=handle.methods[0],
        method_b=handle.methods[1],
        tmp_path=tmp_path,
    )
    assert metrics["n_entities"] >= 20
    print("DICLOFENAC_PUBLIC_PARITY=" + json.dumps(metrics, sort_keys=True))


def test_real_published_rc5_braf_412k_cli_parity(tmp_path: pathlib.Path) -> None:
    """Validate against real published 412,500-row Zenodo RC5 BRAF_RUN1 dataset (10.5281/zenodo.24034056) when configured."""
    data_env = os.environ.get("STUDIO_REF_BRAF_CSV", "").strip()
    meta_env = os.environ.get("STUDIO_REF_BRAF_META", "").strip()
    if not data_env or not meta_env or not pathlib.Path(data_env).is_file():
        _require_public_ref_or_skip("Set STUDIO_REF_BRAF_CSV and STUDIO_REF_BRAF_META to run real 412.5k-row BRAF parity test.")

    cache = DatasetCache(max_memory_mb=512.0)
    handle, _ = cache.load(data_env, meta_env)
    assert handle.n_rows >= 400_000
    assert handle.df_memory_mb < 40.0  # Categorical compression on 412.5k rows

    metrics = _verify_real_dataset_cli_parity(
        pathlib.Path(data_env),
        pathlib.Path(meta_env),
        system_id=handle.systems[0],
        state_id=handle.states[0],
        replica_id=handle.replicas[0] if handle.replicas else "",
        component=handle.components[0],
        method_a=handle.methods[0],
        method_b=handle.methods[1],
        tmp_path=tmp_path,
        n_boot=500,
    )
    assert metrics["n_entities"] >= 100
    print("BRAF_PUBLIC_PARITY=" + json.dumps(metrics, sort_keys=True))
