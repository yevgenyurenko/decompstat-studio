"""Phase 2C regression tests derived from Claude's independently executed Phase 2B audit probes.

Mapping to DECOMPSTAT_STUDIO_PHASE2B_INDEPENDENT_CLAUDE_AUDIT.md:

* F-1 / F-17 (P0-1)  strict residue identity, alias table, many-to-one rejection
* F-16 (P0-2)        blank chain keys (Python side; JS side exercised by the Playwright E2E)
* F-2 (P0-3)         entity identity is (res_1, res_2) everywhere
* F-6 (P0-4)         worker death becomes an error state; queued result is never discarded
* F-8 (P0-5)         export binding to the displayed dataset/parameters
* F-7 (P0-6)         replay scripts quote hostile identifiers and never execute injected commands
* F-3 (P0-7)         backend per-entity warning / g_backend preserved in records and CSV
* F-4               backend-faithful loader, float64 time_ps, canonical sample order, per-entity order check
* F-5               rank-agreement coverage warning mirrors the CLI; naive SEM delegates to the backend
"""
from __future__ import annotations

import math
import os
import pathlib
import stat
import subprocess
import time

import numpy as np
import pandas as pd
import psutil
import pytest

from decompstat_studio.core.compute_manager import (
    AnalysisRequest,
    ComputeJobManager,
    _backend_naive_sem,
    _coverage_warning_for_rank_agreement,
    run_analysis_sync,
)
from decompstat_studio.core.dataset_cache import DatasetCache
from decompstat_studio.core.entity_keys import entity_key, has_unique_res_1
from decompstat_studio.core.exporters import (
    check_export_binding,
    export_reproducible_bundle,
    resolve_decompstat_cli_cmd,
)
from decompstat_studio.core.structure_mapper import (
    PDBResidue,
    load_pdb_text,
    map_entities_to_pdb,
    parse_pdb_ca_residues,
)
from decompstat_studio.ui import plots

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEMO_DIR = REPO_ROOT / "examples" / "thrombin_1ppb"

META_YAML = """schema_version: '0.1'
energy_unit: kcal/mol
sign_convention: negative_is_stabilizing
snapshots_shared_across_methods: true
snapshot_definition: synthetic Phase 2C regression fixture
"""


def synth(
    path: pathlib.Path,
    *,
    n: int = 60,
    res1: tuple[str, ...] = ("A:ARG:10", "A:TYR:11", "A:LEU:12", "A:GLU:13"),
    res2: tuple[str, ...] = ("LIG",),
    methods: tuple[str, ...] = ("M1", "M2"),
    seed: int = 0,
) -> tuple[pathlib.Path, pathlib.Path]:
    rng = np.random.default_rng(seed)
    rows = []
    for m_i, m in enumerate(methods):
        for t in range(1, n + 1):
            for i, r1 in enumerate(res1):
                for j, r2 in enumerate(res2):
                    e = -1.0 * (i + 1) + 0.3 * j + 0.2 * m_i + rng.normal(0, 0.5)
                    rows.append(
                        dict(
                            sample_id=f"S{t:04d}",
                            system_id="SYS",
                            state_id="WT",
                            replica_id="R1",
                            method_id=m,
                            frame_id=t,
                            time_ps=t * 10.0,
                            res_1=r1,
                            res_2=r2,
                            component="total",
                            energy_total=e,
                        )
                    )
    pd.DataFrame(rows).to_csv(path, index=False)
    meta = path.with_suffix(".yaml")
    meta.write_text(META_YAML, encoding="utf-8")
    return path, meta


def req_for(data: pathlib.Path, meta: pathlib.Path, **kw) -> AnalysisRequest:
    base = dict(
        data_path=str(data),
        meta_path=str(meta),
        system_id="SYS",
        state_id="WT",
        replica_id="R1",
        component="total",
        primary_method="M1",
        target_method="M2",
        top_k=2,
        n_boot=200,
        seed=7,
    )
    base.update(kw)
    return AnalysisRequest(**base)


def _cli_cmd() -> list[str]:
    return resolve_decompstat_cli_cmd()


# ---------------------------------------------------------------------------------------
# P0-1: identity-strict structure mapping (audit F-1 / F-17, probe P3 a,b,e)
# ---------------------------------------------------------------------------------------
def test_p0_1_mapper_is_identity_strict() -> None:
    pdb_res = parse_pdb_ca_residues(load_pdb_text(DEMO_DIR / "1PPB.pdb"))
    # (a) residue-type mismatch must NOT be reported as a match
    ms = map_entities_to_pdb(["H:GLY57", "H:ALA195", "H:TRP215"], pdb_res)
    assert ms.counts() == {
        "exact": 1,
        "alias": 0,
        "unverified": 0,
        "mismatch": 2,
        "ambiguous": 0,
        "unmatched": 0,
    }
    assert ms.matched_count == 1
    assert ms.entity_to_pdb_key == {"H:TRP215": "H:215"}
    statuses = dict(zip(ms.mapping_table["entity_id"], ms.mapping_table["status"], strict=True))
    assert statuses["H:GLY57"].startswith("MISMATCH_resname_conflict(GLY!=HIS)")
    assert statuses["H:ALA195"].startswith("MISMATCH_resname_conflict(ALA!=SER)")
    strict_ok, strict_reason = ms.colouring_gate()
    assert strict_ok is False and "conflict" in strict_reason

    # (b) chainless fallback must check residue type (audit probe: GLY149 -> H:149 THR)
    ms_chainless = map_entities_to_pdb(["GLY149"], pdb_res)
    assert ms_chainless.matched_count == 0
    assert ms_chainless.mismatch_count == 1
    assert ms_chainless.entity_to_pdb_key == {}

    # (e) many-to-one assignments are rejected, not silently collapsed
    ms_many = map_entities_to_pdb(["H:57", "H:HIS57", "57"], pdb_res, preferred_chain="H")
    assert ms_many.matched_count == 0
    assert ms_many.ambiguous_count == 3
    assert ms_many.entity_to_pdb_key == {}
    assert ms_many.pdb_key_to_entity == {}

    # unverified identifiers (no residue name) are never treated as exact/colour-able.
    # Phase 2E (audit B2): they are never colourable, with or without the explicit override.
    ms_unv = map_entities_to_pdb(["H:57"], pdb_res)
    assert ms_unv.unverified_count == 1
    assert ms_unv.entity_to_pdb_key == {}
    assert (ms_unv.entity_to_pdb_key_unverified or {}) == {"H:57": "H:57"}
    assert ms_unv.colouring_gate()[0] is False
    gate_unv_override, unv_reason = ms_unv.colouring_gate(allow_partial=True)
    assert gate_unv_override is False and "unverified" in unv_reason
    assert ms_unv.colouring_eligible(allow_partial=True) == {}

    # alias table accepts force-field variants of the same amino acid only
    alias_pdb = [PDBResidue("A", 5, "", "HIS", (0.0, 0.0, 0.0)), PDBResidue("A", 6, "", "CYS", (0.0, 0.0, 0.0))]
    ms_alias = map_entities_to_pdb(["A:HIE5", "A:CYX6"], alias_pdb)
    assert ms_alias.alias_count == 2
    assert ms_alias.entity_to_pdb_key == {"A:HIE5": "A:5", "A:CYX6": "A:6"}
    assert list(ms_alias.mapping_table["classification"]) == ["alias", "alias"]
    ms_not_alias = map_entities_to_pdb(["A:HID5"], [PDBResidue("A", 5, "", "SER", (0.0, 0.0, 0.0))])
    assert ms_not_alias.mismatch_count == 1


@pytest.mark.skipif(
    not (os.environ.get("STUDIO_REF_DICLO_CSV") and os.environ.get("STUDIO_REF_DICLO_META")),
    reason="Set STUDIO_REF_DICLO_CSV and STUDIO_REF_DICLO_META for the public-reference identity test.",
)
def test_p0_1_public_reference_diclofenac_identity_is_not_silently_mapped() -> None:
    """Claude's probe P3 c/d: the public Diclofenac-COX2 reference has 23/27 residue-type mismatches."""
    csv_p = pathlib.Path(os.environ["STUDIO_REF_DICLO_CSV"])
    pdb_env = os.environ.get("STUDIO_REF_DICLO_PDB", "").strip()
    pdb_p = pathlib.Path(pdb_env) if pdb_env else csv_p.parent / "diclo_cox2_context_frame0_protein_ligand.pdb"
    if not pdb_p.is_file():
        pytest.skip(f"Public reference PDB not found: {pdb_p}")
    entities = sorted(pd.read_csv(csv_p, usecols=["res_1"])["res_1"].astype(str).unique().tolist())
    pdb_res = parse_pdb_ca_residues(load_pdb_text(pdb_p))

    ms0 = map_entities_to_pdb(entities, pdb_res, resseq_offset=0)
    assert ms0.total_entities == len(entities) == 28
    assert ms0.exact_count == 4
    assert ms0.mismatch_count == 23
    assert ms0.identity_verified_count == 4
    assert ms0.colouring_gate()[0] is False, "strict gate must refuse to colour a structure with 23 mismatches"
    for ent, key in ms0.entity_to_pdb_key.items():
        token_resname = ent.split(":")[2] if ent.count(":") == 3 else None
        if token_resname:
            pdb_resname = next(r.resname for r in pdb_res if r.key == key)
            assert token_resname.upper() == pdb_resname.upper(), f"colour-able mapping {ent} -> {key} is not identity-consistent"

    # No single numbering offset repairs the mapping (audit Appendix A: best -32 gives 15/27).
    verified_by_offset = {
        off: map_entities_to_pdb(entities, pdb_res, resseq_offset=off).identity_verified_count
        for off in (0, 1, -1, -32)
    }
    assert verified_by_offset == {0: 4, 1: 1, -1: 5, -32: 15}
    assert max(verified_by_offset.values()) < 0.6 * len(entities)


# ---------------------------------------------------------------------------------------
# P0-2: blank chain IDs (audit F-16)
# ---------------------------------------------------------------------------------------
def _pdb_atom_line(serial: int, name: str, resname: str, chain: str, resseq: int, icode: str = "") -> str:
    """Fixed-column PDB ATOM record (chain column 22 may be blank)."""
    name4 = f" {name.strip():<3}"
    return (
        f"ATOM  {serial:>5}{'':1}{name4[:4]:<4}{'':1}{resname:>3}{'':1}{chain:1}{resseq:>4}{icode:1}   "
        f"{11.0:>8.3f}{12.0:>8.3f}{13.0:>8.3f}{1.0:>6.2f}{20.0:>6.2f}{'':10}{(name.strip()[0] if name.strip() else 'C'):>2}"
    )


def test_p0_2_blank_chain_uses_underscore_key() -> None:
    pdb_lines = [
        _pdb_atom_line(1, "N", "ARG", " ", 44),
        _pdb_atom_line(2, "CA", "ARG", " ", 44),
        _pdb_atom_line(3, "CA", "GLY", " ", 45),
    ]
    pdb_res = parse_pdb_ca_residues("\n".join(pdb_lines))
    assert [r.chain for r in pdb_res] == ["_", "_"]
    assert [r.key for r in pdb_res] == ["_:44", "_:45"]
    ms = map_entities_to_pdb(["_:ARG:44", "GLY45", "A:ARG:44"], pdb_res)
    # Explicit blank-chain '_:ARG:44' and chainless 'GLY45' map to blank-chain PDB keys;
    # explicit chain 'A:ARG:44' must NOT cross-map to blank-chain '_:44' (DSS-001).
    assert ms.entity_to_pdb_key == {"_:ARG:44": "_:44", "GLY45": "_:45"}
    assert ms.unmatched_entities == ["A:ARG:44"]
    assert all(k.startswith("_:") for k in ms.entity_to_pdb_key.values())


# ---------------------------------------------------------------------------------------
# P0-3: entity identity is (res_1, res_2) everywhere (audit F-2, probe P1)
# ---------------------------------------------------------------------------------------
def test_p0_3_pairwise_entities_never_collapse(tmp_path: pathlib.Path) -> None:
    data, meta = synth(tmp_path / "pairwise.csv", res2=("LIG", "WAT1"))
    res = run_analysis_sync(req_for(data, meta))
    unc = res["uncertainty_records"]
    rs = pd.DataFrame(res["rank_stability_records"])
    assert len(unc) == 8
    assert len({r["res_1"] for r in unc}) == 4
    assert len(res["trace_map"]) == 8
    expected_keys = {entity_key(r["res_1"], r["res_2"]) for r in unc}
    assert set(res["trace_map"]) == expected_keys
    assert all("entity_label" in r and "|" in r["entity_key"] for r in unc)
    assert has_unique_res_1(unc) is False
    assert rs["entity_key"].is_unique

    # Bokeh FactorRange uniqueness (audit probe reported E-1019 DUPLICATE_FACTORS)
    from bokeh.embed import json_item

    unc_df = pd.DataFrame(unc)
    for obj in (
        plots.make_uncertainty_bar_plot(unc_df),
        plots.make_rank_stability_plot(rs),
        plots.make_paired_forest_plot(pd.DataFrame(res["paired_records"]), "M1", "M2"),
        plots.make_rank_agreement_scatter(pd.DataFrame(res["scatter_records"]), "M1", "M2", res["rank_agreement"]),
    ):
        json_item(obj)  # raises on duplicate factors

    # 3D mapping lookup must not raise (Phase 2B: ValueError: DataFrame index must be unique)
    rs_map = rs.set_index("entity_key").to_dict(orient="index")
    assert len(rs_map) == 8

    # A single-partner dataset still allows residue-level mapping
    data2, meta2 = synth(tmp_path / "single_partner.csv")
    res2 = run_analysis_sync(req_for(data2, meta2))
    assert has_unique_res_1(res2["uncertainty_records"]) is True


# ---------------------------------------------------------------------------------------
# P0-4: worker death is an error state and queued results are never discarded (audit F-6)
# ---------------------------------------------------------------------------------------
def test_p0_4_worker_killed_reports_error_with_exit_code() -> None:
    mgr = ComputeJobManager()
    heavy = AnalysisRequest(
        data_path=str(DEMO_DIR / "thrombin_1ppb_decomp.csv"),
        meta_path=str(DEMO_DIR / "thrombin_1ppb_meta.yaml"),
        system_id="THROMBIN_1PPB_POC",
        state_id="WT",
        replica_id="R1",
        component="total",
        primary_method="GB2",
        target_method="GB5",
        top_k=10,
        n_boot=20000,
        seed=42,
    )
    pid = mgr.start(heavy)
    t0 = time.time()
    while time.time() - t0 < 60 and mgr.poll().pct < 28:
        time.sleep(0.1)
    assert mgr.state.status == "running"
    psutil.Process(pid).kill()
    seen: set[str] = set()
    for _ in range(25):
        seen.add(mgr.poll().status)
        if mgr.state.status != "running":
            break
        time.sleep(0.2)
    assert "error" in seen, f"worker death was not surfaced: {seen}"
    st = mgr.state
    assert st.status == "error"
    assert "terminated unexpectedly" in st.message
    assert st.worker_exit_code is not None and st.worker_exit_code != 0
    assert mgr.last_result is None
    assert mgr.is_running is False


def test_p0_4_result_is_not_discarded_when_worker_exits_before_poll(tmp_path: pathlib.Path) -> None:
    """The Phase 2B cleanup drained and discarded the queue (audit F-6 race)."""
    # Small payload so the queued result fits in the OS pipe buffer while the parent is idle.
    data, meta = synth(tmp_path / "tiny.csv", n=10, methods=("M1",))
    mgr = ComputeJobManager()
    fast = req_for(data, meta, target_method="", n_boot=100)
    mgr.start(fast)
    t0 = time.time()
    while mgr.is_running and time.time() - t0 < 120:
        time.sleep(0.1)
    assert mgr.is_running is False, "worker did not finish within the time budget"
    st = mgr.poll()  # first poll happens AFTER the worker already exited
    assert st.status == "completed", f"queued result lost: {st.status} / {st.message}"
    assert mgr.last_result is not None
    assert len(mgr.last_result["uncertainty_records"]) == 4


# ---------------------------------------------------------------------------------------
# P0-5: export is bound to the displayed dataset and parameters (audit F-8)
# ---------------------------------------------------------------------------------------
def test_p0_5_export_binding_refuses_stale_or_mismatched_results(tmp_path: pathlib.Path) -> None:
    data, meta = synth(tmp_path / "binding.csv", n=20, methods=("M1",))
    res = run_analysis_sync(req_for(data, meta, target_method=""))
    sha_d = res["request"]["data_sha256"]
    sha_m = res["request"]["meta_sha256"]
    params = {
        "system_id": "SYS",
        "state_id": "WT",
        "replica_id": "R1",
        "component": "total",
        "primary_method": "M1",
        "target_method": "",
        "top_k": 2,
        "n_boot": 200,
        "seed": 7,
    }
    assert check_export_binding(res, current_data_sha256=sha_d, current_meta_sha256=sha_m, current_params=params)[0]
    ok, reason = check_export_binding(res, current_data_sha256="0" * 64, current_meta_sha256=sha_m, current_params=params)
    assert ok is False and "different dataset" in reason
    ok, reason = check_export_binding(res, current_data_sha256=sha_d, current_meta_sha256="1" * 64, current_params=params)
    assert ok is False and "different dataset" in reason
    ok, reason = check_export_binding(
        res, current_data_sha256=sha_d, current_meta_sha256=sha_m, current_params={**params, "n_boot": 400}
    )
    assert ok is False and "n_boot" in reason
    ok, reason = check_export_binding(
        res, current_data_sha256=sha_d, current_meta_sha256=sha_m, current_params={**params, "target_method": "M2"}
    )
    assert ok is False and "target_method" in reason
    assert check_export_binding(None, current_data_sha256=sha_d, current_meta_sha256=sha_m)[0] is False


# ---------------------------------------------------------------------------------------
# P0-6: replay scripts never interpolate unquoted values (audit F-7, probe P4)
# ---------------------------------------------------------------------------------------
def _write_stub_decompstat(bin_dir: pathlib.Path, out_file: pathlib.Path) -> None:
    stub = bin_dir / ("decompstat.bat" if os.name == "nt" else "decompstat")
    if os.name == "nt":
        raise pytest.skip("POSIX stub used for the bash replay injection test")
    stub.write_text(
        "#!/usr/bin/env bash\n{\n  printf '%s\\0' \"$@\"\n  printf '\\n'\n} >> \"$STUB_OUT\"\nexit 0\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    out_file.write_text("", encoding="utf-8")


def test_p0_6_replay_scripts_are_injection_safe(tmp_path: pathlib.Path) -> None:
    if os.name == "nt":
        pytest.skip("bash replay script execution is verified on POSIX")
    data, meta = synth(tmp_path / "base.csv", n=20)
    res = run_analysis_sync(req_for(data, meta))
    hostile = dict(res)
    hostile["request"] = dict(
        res["request"],
        system_id='SYS",$(touch PWNED),"',
        data_basename="my data $HOME.csv",
        meta_basename="o'brien.yaml",
    )
    bundle = pathlib.Path(export_reproducible_bundle(hostile, tmp_path / "exports", bundle_name="hostile")["bundle_dir"])
    ps_text = (bundle / "replay_cli.ps1").read_text(encoding="utf-8")

    # (1) the generated bash script must parse
    syntax = subprocess.run(["bash", "-n", str(bundle / "replay_cli.sh")], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    # (2) PowerShell quoting: apostrophes are doubled inside single-quoted literals
    assert "param([string]$Data = 'my data $HOME.csv', [string]$Meta = 'o''brien.yaml')" in ps_text
    assert '--group \'system_id=SYS",$(touch PWNED),",state_id=WT' in ps_text
    assert '--group "system_id=SYS"' not in ps_text

    # (3) executing the script must not run the injected command and must pass exact arguments
    bin_dir = tmp_path / "stub_bin"
    bin_dir.mkdir()
    out_file = tmp_path / "stub_argv.bin"
    _write_stub_decompstat(bin_dir, out_file)
    work = tmp_path / "work"
    work.mkdir()
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]
    env["STUB_OUT"] = str(out_file)
    run = subprocess.run(["bash", str(bundle / "replay_cli.sh")], cwd=work, capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr
    assert not (work / "PWNED").exists(), "command substitution executed from a hostile dataset identifier"
    assert not (tmp_path / "PWNED").exists()
    invocations = [chunk for chunk in out_file.read_text(encoding="utf-8").split("\n") if chunk]
    assert len(invocations) == 3, invocations
    first = invocations[0].split("\0")[:-1]
    assert first[0] == "rank-stability" and first[1] == "my data $HOME.csv" and first[2] == "o'brien.yaml"
    group_arg = first[first.index("--group") + 1]
    assert group_arg == 'system_id=SYS",$(touch PWNED),",state_id=WT,replica_id=R1,method_id=M1,component=total'


def test_p0_6_control_characters_rejected_at_export(tmp_path: pathlib.Path) -> None:
    data, meta = synth(tmp_path / "ctrl.csv", n=20, methods=("M1",))
    res = run_analysis_sync(req_for(data, meta, target_method=""))
    bad = dict(res)
    bad["request"] = dict(res["request"], system_id="SYS\nstate_id=EVIL")
    with pytest.raises(ValueError, match="control characters"):
        export_reproducible_bundle(bad, tmp_path / "exports", bundle_name="ctrl")


# ---------------------------------------------------------------------------------------
# P0-7: backend warning / g_backend are carried through (audit F-3, probe P6)
# ---------------------------------------------------------------------------------------
def test_p0_7_backend_diagnostics_preserved_in_records_and_csv(tmp_path: pathlib.Path) -> None:
    data, meta = synth(tmp_path / "short.csv", n=12, methods=("M1",))
    res = run_analysis_sync(req_for(data, meta, target_method=""))
    from decompstat.compare import filter_by_selector
    from decompstat.io import read_dataset
    from decompstat.uncertainty import block_bootstrap_mean

    rec = res["uncertainty_records"][0]
    assert "warning" in rec and "g_backend" in rec
    assert rec["warning"] == "short_series_uncertainty_exploratory"
    assert rec["g_backend"]
    assert any("short_series_uncertainty_exploratory" in w for w in res["warnings"])

    api_df, _meta = read_dataset(str(data), str(meta))
    primary = filter_by_selector(api_df, {"system_id": "SYS", "state_id": "WT", "replica_id": "R1", "method_id": "M1", "component": "total"})
    for r in res["uncertainty_records"]:
        part = primary[(primary["res_1"] == r["res_1"]) & (primary["res_2"] == r["res_2"])]
        expected = block_bootstrap_mean(part["energy_total"].to_numpy(dtype=np.float64), n_boot=200, ci=0.95, seed=7)
        assert r["warning"] == expected.warning
        assert r["g_backend"] == expected.g_backend
        assert r["g"] == expected.g and r["n_eff"] == expected.n_eff and r["ci_low"] == expected.ci_low

    bundle = pathlib.Path(export_reproducible_bundle(res, tmp_path / "exports", bundle_name="diag")["bundle_dir"])
    unc_csv = pd.read_csv(bundle / "residue_uncertainty.csv")
    assert {"warning", "g_backend"}.issubset(set(unc_csv.columns))
    assert (unc_csv["warning"].astype(str) == "short_series_uncertainty_exploratory").all()
    report = (bundle / "report.html").read_text(encoding="utf-8")
    assert "short_series_uncertainty_exploratory" in report
    assert "g_backend" in report


# ---------------------------------------------------------------------------------------
# F-5: naive SEM delegates to the backend (NaN for n < 2)
# ---------------------------------------------------------------------------------------
def test_f5_naive_sem_delegates_to_backend() -> None:
    assert math.isnan(_backend_naive_sem([1.0]))
    arr = np.array([1.0, 3.0, 2.0])
    assert _backend_naive_sem(arr) == float(np.std(arr, ddof=1) / np.sqrt(len(arr)))


# ---------------------------------------------------------------------------------------
# F-4: backend-faithful loader, float64 time_ps and canonical per-entity order (probe P5)
# ---------------------------------------------------------------------------------------
def test_f4_blank_component_matches_cli(tmp_path: pathlib.Path) -> None:
    from decompstat.io import read_dataset
    from decompstat.ranking import rank_stability

    data, meta = synth(tmp_path / "blank_component.csv", methods=("M1",))
    df = pd.read_csv(data)
    df["component"] = ""
    df.to_csv(data, index=False)

    api_df, api_meta = read_dataset(data, meta)
    sel = {"system_id": "SYS", "state_id": "WT", "replica_id": "R1", "method_id": "M1", "component": "total"}
    rs = rank_stability(api_df, api_meta, group=sel, top_k=2, n_boot=50, seed=1)
    assert len(rs) == 4

    handle, _hit = DatasetCache().load(data, meta)
    assert handle.components == ["total"]  # Phase 2B: [] -> SchemaError: Input table is empty.
    res = run_analysis_sync(req_for(data, meta, target_method="", component=handle.components[0]))
    assert len(res["uncertainty_records"]) == 4


def test_f4_time_ps_precision_is_preserved(tmp_path: pathlib.Path) -> None:
    data, meta = synth(tmp_path / "long_time.csv", n=5, methods=("M1",))
    df = pd.read_csv(data)
    df["time_ps"] = 16_777_216.0 + df["frame_id"]
    df.to_csv(data, index=False)
    handle, _ = DatasetCache().load(data, meta)
    assert str(handle.df["time_ps"].dtype) == "float64"
    assert int(df["time_ps"].nunique()) == 5
    assert int(handle.df["time_ps"].nunique()) == 5  # Phase 2B float32 collapsed 5 -> 3
    assert handle.warnings == []


def test_f4_canonical_sample_order_and_per_entity_order_check(tmp_path: pathlib.Path) -> None:
    from decompstat.compare import filter_by_selector
    from decompstat.io import read_dataset
    from decompstat.uncertainty import block_bootstrap_mean

    from decompstat_studio.core.compute_manager import analysed_temporal_order_violations

    data, meta = synth(tmp_path / "order.csv", methods=("M1",))
    clean = run_analysis_sync(req_for(data, meta, target_method=""))

    sel = {"system_id": "SYS", "state_id": "WT", "replica_id": "R1", "method_id": "M1", "component": "total"}

    # Clean frame-major data: the analysed canonical sample order is chronological for every entity.
    api_df_clean, _ = read_dataset(str(data), str(meta))
    grp_clean = filter_by_selector(api_df_clean, sel)
    sample_order_clean = {str(s): i for i, s in enumerate(grp_clean["sample_id"].drop_duplicates().tolist())}
    affected_clean, total_clean, _problems_clean = analysed_temporal_order_violations(grp_clean, sample_order_clean)
    assert (affected_clean, total_clean) == ([], 4)

    # Phase 2C: the per-entity series follows the backend's canonical sample order
    # (first appearance of sample_id in the selected group), NOT the file row order.
    target = "A:LEU:12"
    rec = next(r for r in clean["uncertainty_records"] if r["res_1"] == target)
    clean_part = (
        grp_clean[grp_clean["res_1"] == target]
        .assign(_order=lambda d: d["sample_id"].astype(str).map(sample_order_clean))
        .sort_values("_order", kind="mergesort")
    )
    clean_expected = block_bootstrap_mean(
        clean_part["energy_total"].to_numpy(dtype=np.float64), n_boot=200, ci=0.95, seed=7
    )
    assert rec["ci_low"] == clean_expected.ci_low

    # (c) Scramble a NON-first entity: Phase 2B inspected only the first entity and stayed silent.
    # Phase 2E (audit R1): in this frame-major file the scrambled entity shifts the backend's
    # canonical sample order (first appearance of sample_id) for ALL entities, so the analysed
    # series of every entity becomes non-monotonic and the run must be refused with full scope.
    df = pd.read_csv(data)
    mask = df["res_1"] == target
    df.loc[mask] = df.loc[mask].sample(frac=1.0, random_state=1).to_numpy()
    shuffled = tmp_path / "order_shuffled.csv"
    df.to_csv(shuffled, index=False)
    handle, _ = DatasetCache().load(shuffled, meta)
    assert any("Non-monotonic" in w for w in handle.warnings), handle.warnings

    api_df, _api_meta = read_dataset(str(shuffled), str(meta))
    grp = filter_by_selector(api_df, sel)
    sample_order = {str(s): i for i, s in enumerate(grp["sample_id"].drop_duplicates().tolist())}
    affected, total, problems = analysed_temporal_order_violations(grp, sample_order)
    assert total == 4
    assert len(affected) == 4, f"audit R1: expected the full affected scope, got {affected}"
    assert set(affected) == {f"{r} :: LIG" for r in ("A:ARG:10", "A:TYR:11", "A:LEU:12", "A:GLU:13")}
    assert all("non-monotonic" in " ".join(problems[lbl]) for lbl in affected)

    with pytest.raises(ValueError) as excinfo:
        run_analysis_sync(req_for(shuffled, meta, target_method=""))
    msg = str(excinfo.value)
    assert "Temporal ordering is inconsistent" in msg
    assert "4 of 4 entities" in msg
    assert target in msg
    assert "run was refused" in msg


# ---------------------------------------------------------------------------------------
# F-5: rank-agreement coverage warning mirrors the CLI (probe P7)
# ---------------------------------------------------------------------------------------
def _run_cli_rank_agreement(data: pathlib.Path, meta: pathlib.Path, sel_a: str, sel_b: str, out: pathlib.Path):
    return subprocess.run(
        [*_cli_cmd(), "rank-agreement", str(data), str(meta), "--group-a", sel_a, "--group-b", sel_b, "--top-k", "2", "--out", str(out)],
        capture_output=True,
        text=True,
    )


def test_f5_rank_agreement_coverage_warning_matches_cli(tmp_path: pathlib.Path) -> None:
    sel_a = {"system_id": "SYS", "state_id": "WT", "replica_id": "R1", "method_id": "M1", "component": "total"}
    sel_b = dict(sel_a, method_id="M2")
    sel_a_s = ",".join(f"{k}={v}" for k, v in sel_a.items())
    sel_b_s = ",".join(f"{k}={v}" for k, v in sel_b.items())

    # (1) Entity present ONLY in M2 with half the snapshots -> the CLI does not warn (it counts
    #     only common entities) and neither must the Studio.
    data, meta = synth(tmp_path / "coverage_one_sided.csv")
    df = pd.read_csv(data)
    extra = df[(df["method_id"] == "M2") & (df["res_1"] == "A:ARG:10")].copy()
    extra["res_1"] = "A:SER:99"
    extra = extra[extra["frame_id"] <= 30]
    pd.concat([df, extra]).to_csv(data, index=False)
    cli = _run_cli_rank_agreement(data, meta, sel_a_s, sel_b_s, tmp_path / "ra1.json")
    assert cli.returncode == 0, cli.stderr
    assert "WARNING" not in cli.stderr
    from decompstat.io import read_dataset

    api_df, _ = read_dataset(data, meta)
    assert _coverage_warning_for_rank_agreement(api_df, sel_a, sel_b) == []

    # (2) A COMMON entity with incomplete coverage in one group -> both warn identically.
    data2, meta2 = synth(tmp_path / "coverage_common.csv")
    df2 = pd.read_csv(data2)
    half_m2 = df2[(df2["method_id"] == "M2") & (df2["res_1"] == "A:ARG:10") & (df2["frame_id"] <= 30)].copy()
    half_m2["res_1"] = "A:SER:99"
    half_m1 = df2[(df2["method_id"] == "M1") & (df2["res_1"] == "A:ARG:10") & (df2["frame_id"] <= 30)].copy()
    half_m1["res_1"] = "A:SER:99"
    pd.concat([df2, half_m1, half_m2]).to_csv(data2, index=False)
    cli2 = _run_cli_rank_agreement(data2, meta2, sel_a_s, sel_b_s, tmp_path / "ra2.json")
    assert cli2.returncode == 0, cli2.stderr
    cli_warnings = [ln for ln in cli2.stderr.splitlines() if "WARNING" in ln]
    assert len(cli_warnings) == 2 and all("incomplete common-entity coverage" in ln for ln in cli_warnings)
    api_df2, _ = read_dataset(data2, meta2)
    studio_warnings = _coverage_warning_for_rank_agreement(api_df2, sel_a, sel_b)
    assert len(studio_warnings) == 2
    assert all("incomplete common-entity coverage" in w for w in studio_warnings)
    assert all("common" in w for w in studio_warnings)
