"""Phase 2E regression tests (decompstat-studio v0.2.2).

Mapping to ``DECOMPSTAT_STUDIO_PHASE2C_INDEPENDENT_CLAUDE_REVERIFICATION.md`` (Phase 2D audit):

* **B1** stale-result ownership: explicit run identity + input-configuration identity
* **B2** explicit-override semantics: unverified residues never coloured; override refused when
  conflicts outnumber identity-verified assignments; Diclofenac ``pb_location`` ground truth
* **R1** analysed temporal order validated across all affected entities; inconsistent runs refused
* **R2** collision-free entity keys when identifiers contain the entity-key separator
* **R3** viewer exposes an initialisation error channel (browser WebGL fault injection is
  exercised by the Playwright E2E)
"""
from __future__ import annotations

import os
import pathlib
import time

import numpy as np
import pandas as pd
import pytest

from decompstat_studio.core.compute_manager import (
    AnalysisRequest,
    ComputeJobManager,
    analysed_temporal_order_violations,
    run_analysis_sync,
)
from decompstat_studio.core.dataset_cache import DatasetCache
from decompstat_studio.core.entity_keys import entity_key, split_entity_key
from decompstat_studio.core.run_identity import (
    current_input_config,
    result_input_config,
    result_matches_current_inputs,
    result_run_id,
    should_populate_result,
)
from decompstat_studio.core.structure_mapper import (
    PDBResidue,
    load_pdb_text,
    map_entities_to_pdb,
    parse_pdb_ca_residues,
)
from decompstat_studio.ui.mol3d_viewer import Mol3DViewer

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEMO_DIR = REPO_ROOT / "examples" / "thrombin_1ppb"

META_YAML = """schema_version: '0.1'
energy_unit: kcal/mol
sign_convention: negative_is_stabilizing
snapshots_shared_across_methods: true
snapshot_definition: synthetic Phase 2E regression fixture
"""


def synth(
    path: pathlib.Path,
    *,
    n: int = 40,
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


def synth_ar1(
    path: pathlib.Path,
    *,
    n: int = 200,
    rho: float = 0.9,
    res1: tuple[str, ...] = ("A:ARG:10", "A:TYR:11", "A:LEU:12", "A:GLU:13"),
    seed: int = 11,
) -> tuple[pathlib.Path, pathlib.Path]:
    """Frame-major AR(1) fixture (audit R1 scenario: a single scrambled entity shifts sample order)."""
    rng = np.random.default_rng(seed)
    series: dict[str, np.ndarray] = {}
    for r1 in res1:
        x = np.empty(n, dtype=np.float64)
        x[0] = rng.normal(0.0, 1.0)
        for t in range(1, n):
            x[t] = rho * x[t - 1] + rng.normal(0.0, 1.0)
        series[r1] = x
    rows = []
    for t in range(1, n + 1):
        for r1 in res1:
            rows.append(
                dict(
                    sample_id=f"S{t:04d}",
                    system_id="SYS",
                    state_id="WT",
                    replica_id="R1",
                    method_id="M1",
                    frame_id=t,
                    time_ps=t * 10.0,
                    res_1=r1,
                    res_2="LIG",
                    component="total",
                    energy_total=float(series[r1][t - 1]),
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


def _poll_to_terminal(mgr: ComputeJobManager, timeout_s: float = 120.0):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        st = mgr.poll()
        if st.status in ("completed", "error", "cancelled"):
            return st
        time.sleep(0.05)
    raise TimeoutError(f"job did not finish within {timeout_s}s (status={mgr.state.status})")


# ---------------------------------------------------------------------------------------
# B1: explicit run identity + input-configuration identity
# ---------------------------------------------------------------------------------------
def test_b1_completed_result_is_dismissed_permanently_by_invalidation(tmp_path: pathlib.Path) -> None:
    """The exact Phase 2C mechanism: completed manager result re-populated after invalidation."""
    data, meta = synth(tmp_path / "b1.csv", n=8, methods=("M1",))
    mgr = ComputeJobManager()
    mgr.start(req_for(data, meta, target_method="", n_boot=100))
    st = _poll_to_terminal(mgr)
    assert st.status == "completed", st.message
    res = mgr.last_result
    assert res is not None and result_run_id(res) == 1 == mgr.run_id
    assert mgr.last_result_run_id == 1

    # Accepted run: display permitted exactly once.
    ok, why = should_populate_result(
        status="completed",
        manager_run_id=mgr.run_id,
        accepted_run_id=1,
        displayed_run_id=None,
        result=res,
        result_currently_displayed=False,
    )
    assert ok is True and why == "ok"
    ok, _ = should_populate_result(
        status="completed",
        manager_run_id=mgr.run_id,
        accepted_run_id=1,
        displayed_run_id=1,
        result=res,
        result_currently_displayed=True,
    )
    assert ok is False

    # Invalidation clears accepted/displayed identities but the manager STILL holds the completed
    # result and status == "completed" -- the poll tick must never re-populate it.
    ok, why = should_populate_result(
        status="completed",
        manager_run_id=mgr.run_id,
        accepted_run_id=None,
        displayed_run_id=None,
        result=mgr.last_result,
        result_currently_displayed=False,
    )
    assert ok is False
    assert "invalidated" in why

    # Input-configuration identity of the completed run still matches its own request.
    params = {
        "system_id": "SYS",
        "state_id": "WT",
        "replica_id": "R1",
        "component": "total",
        "primary_method": "M1",
        "target_method": "",
        "top_k": 2,
        "n_boot": 100,
        "seed": 7,
    }
    ok, why = result_matches_current_inputs(
        res,
        current_data_sha256=res["request"]["data_sha256"],
        current_meta_sha256=res["request"]["meta_sha256"],
        current_params=params,
    )
    assert ok is True, why


def _b1_params(n_boot: int = 100) -> dict[str, object]:
    return {
        "system_id": "SYS",
        "state_id": "WT",
        "replica_id": "R1",
        "component": "total",
        "primary_method": "M1",
        "target_method": "",
        "top_k": 2,
        "n_boot": n_boot,
        "seed": 7,
    }


def test_b1_dataset_and_parameter_changes_break_input_configuration_identity(tmp_path: pathlib.Path) -> None:
    data, meta = synth(tmp_path / "b1cfg.csv", n=12, methods=("M1",))
    res = run_analysis_sync(req_for(data, meta, target_method="", n_boot=100))
    params = _b1_params()
    sha_d = res["request"]["data_sha256"]
    sha_m = res["request"]["meta_sha256"]
    assert result_input_config(res) == current_input_config(data_sha256=sha_d, meta_sha256=sha_m, params=params)
    ok, _why = result_matches_current_inputs(
        res, current_data_sha256=sha_d, current_meta_sha256=sha_m, current_params=params
    )
    assert ok is True

    # Dataset identity changes (completed-run dataset change).
    for bad_d, bad_m in (("0" * 64, sha_m), (sha_d, "1" * 64)):
        ok, why = result_matches_current_inputs(
            res, current_data_sha256=bad_d, current_meta_sha256=bad_m, current_params=params
        )
        assert ok is False and "different dataset" in why

    # Parameter identity changes (completed-run parameter change).
    for key, value in (
        ("seed", 99),
        ("n_boot", 400),
        ("top_k", 5),
        ("primary_method", "M2"),
        ("target_method", "M2"),
        ("state_id", "MUT"),
    ):
        ok, why = result_matches_current_inputs(
            res,
            current_data_sha256=sha_d,
            current_meta_sha256=sha_m,
            current_params={**params, key: value},
        )
        assert ok is False, f"parameter change {key} was not detected"
        assert key in why, why


def test_b1_late_result_from_obsolete_run_cannot_populate_current_interface(tmp_path: pathlib.Path) -> None:
    data, meta = synth(tmp_path / "b1late.csv", n=6, methods=("M1",))
    mgr = ComputeJobManager()

    # Run 1 completes.
    mgr.start(req_for(data, meta, target_method="", n_boot=100))
    st1 = _poll_to_terminal(mgr)
    assert st1.status == "completed", st1.message
    res_run1 = mgr.last_result
    assert res_run1 is not None and result_run_id(res_run1) == 1
    stale_payload = dict(res_run1, run_id=1)

    # Run 2 starts: manager run identity advances and last_result is cleared.
    mgr.start(req_for(data, meta, target_method="", n_boot=100, seed=8))
    assert mgr.run_id == 2 and mgr.last_result is None

    # A *late* delivery of run 1's result (obsolete run identity) must be refused.
    ok, why = should_populate_result(
        status="completed",
        manager_run_id=2,
        accepted_run_id=2,
        displayed_run_id=None,
        result=stale_payload,
        result_currently_displayed=False,
    )
    assert ok is False and "obsolete run 1" in why

    # While invalidated (accepted identity cleared) nothing may populate, even the current run.
    st2 = _poll_to_terminal(mgr)
    assert st2.status == "completed", st2.message
    res_run2 = mgr.last_result
    assert res_run2 is not None and result_run_id(res_run2) == 2 == mgr.run_id
    assert mgr.last_result_run_id == 2

    ok, why = should_populate_result(
        status="completed",
        manager_run_id=2,
        accepted_run_id=None,
        displayed_run_id=None,
        result=res_run2,
        result_currently_displayed=False,
    )
    assert ok is False and "invalidated" in why

    # The current accepted run-2 result is the only payload that can populate the interface.
    ok, why = should_populate_result(
        status="completed",
        manager_run_id=2,
        accepted_run_id=2,
        displayed_run_id=None,
        result=res_run2,
        result_currently_displayed=False,
    )
    assert ok is True and why == "ok"


# ---------------------------------------------------------------------------------------
# B2: truthful explicit-override semantics
# ---------------------------------------------------------------------------------------
def _b2_pdb() -> list[PDBResidue]:
    return [
        PDBResidue("A", 5, "", "HIS", (0.0, 0.0, 0.0)),
        PDBResidue("A", 6, "", "CYS", (0.0, 0.0, 0.0)),
        PDBResidue("A", 7, "", "GLY", (0.0, 0.0, 0.0)),
        PDBResidue("A", 8, "", "SER", (0.0, 0.0, 0.0)),
    ]


def test_b2_override_never_colours_unverified_and_refuses_dominant_conflicts() -> None:
    pdb_res = _b2_pdb()

    # Minority conflict: override relaxes the gate but colours only exact/alias assignments.
    # "A:6" is an unverified identifier (chain + number, no residue name) claiming residue A:6;
    # "A:ALA6" is a residue-type mismatch at the same position (not a claimant).
    ms = map_entities_to_pdb(["A:HIS5", "A:6", "A:ALA6", "A:SER8"], pdb_res)
    assert ms.counts() == {
        "exact": 2,
        "alias": 0,
        "unverified": 1,
        "mismatch": 1,
        "ambiguous": 0,
        "unmatched": 0,
    }
    assert ms.colouring_gate()[0] is False
    allowed, reason = ms.colouring_gate(allow_partial=True)
    assert allowed is True and "name-consistent" in reason and "identity-verified" not in reason and "never coloured" in reason
    assert ms.entity_to_pdb_key == {"A:HIS5": "A:5", "A:SER8": "A:8"}
    assert (ms.entity_to_pdb_key_unverified or {}) == {"A:6": "A:6"}
    eligible = ms.colouring_eligible(allow_partial=True)
    assert eligible == {"A:HIS5": "A:5", "A:SER8": "A:8"}
    assert "A:6" not in eligible, "audit B2: unverified identifiers must never be coloured"

    # Conflicts outnumber verified matches -> the override itself is refused (Diclofenac pattern).
    ms_bad = map_entities_to_pdb(["A:HIS5", "A:ALA6", "A:ALA7", "A:ALA8"], pdb_res)
    assert ms_bad.identity_verified_count == 1 and ms_bad.mismatch_count == 3
    strict_ok, strict_reason = ms_bad.colouring_gate()
    assert strict_ok is False and "conflict" in strict_reason
    override_ok, override_reason = ms_bad.colouring_gate(allow_partial=True)
    assert override_ok is False
    assert "override refused" in override_reason and "coincidental" in override_reason
    assert ms_bad.colouring_eligible(allow_partial=True) == {}

    # Many-to-one claims are ambiguous and never colourable (Phase 2C behaviour preserved).
    ms_many = map_entities_to_pdb(["A:HIS5", "A:5"], pdb_res)
    assert ms_many.ambiguous_count == 2
    assert ms_many.colouring_eligible(allow_partial=True) == {}
    assert ms_many.colouring_gate(allow_partial=True)[0] is False


@pytest.mark.skipif(
    not (os.environ.get("STUDIO_REF_DICLO_CSV") and os.environ.get("STUDIO_REF_DICLO_META")),
    reason="Set STUDIO_REF_DICLO_CSV and STUDIO_REF_DICLO_META for the public-reference B2 ground-truth test.",
)
def test_b2_public_reference_diclofenac_pb_location_ground_truth() -> None:
    """The 4 nominal exact matches are coincidental under a wrong numbering scheme (audit B2)."""
    csv_p = pathlib.Path(os.environ["STUDIO_REF_DICLO_CSV"])
    pdb_env = os.environ.get("STUDIO_REF_DICLO_PDB", "").strip()
    pdb_p = pathlib.Path(pdb_env) if pdb_env else csv_p.parent / "diclo_cox2_context_frame0_protein_ligand.pdb"
    if not pdb_p.is_file():
        pytest.skip(f"Public reference PDB not found: {pdb_p}")

    df = pd.read_csv(csv_p, usecols=["res_1", "pb_location"])
    entities = sorted(df["res_1"].astype(str).unique().tolist())
    pb_by_entity = df.drop_duplicates("res_1").set_index("res_1")["pb_location"].astype(str).to_dict()
    pdb_res = parse_pdb_ca_residues(load_pdb_text(pdb_p))

    ms0 = map_entities_to_pdb(entities, pdb_res, resseq_offset=0)
    assert ms0.total_entities == len(entities) == 28
    assert ms0.counts() == {
        "exact": 4,
        "alias": 0,
        "unverified": 0,
        "mismatch": 23,
        "ambiguous": 0,
        "unmatched": 1,
    }
    # Default gate: disabled. Explicit override: refused because conflicts dominate (23 > 4).
    assert ms0.colouring_gate()[0] is False
    override_ok, override_reason = ms0.colouring_gate(allow_partial=True)
    assert override_ok is False
    assert "override refused" in override_reason and "coincidental" in override_reason
    assert ms0.colouring_eligible() == {}
    assert ms0.colouring_eligible(allow_partial=True) == {}

    # pb_location ground truth: every one of the 4 nominal matches is the WRONG residue.
    assert len(ms0.entity_to_pdb_key) == 4
    n_wrong = 0
    for ent, pdb_key in ms0.entity_to_pdb_key.items():
        mapped_resseq = int(pdb_key.rsplit(":", 1)[1].rstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
        tokens = pb_by_entity[ent].split()
        true_resseq = int(tokens[-1])
        assert mapped_resseq != true_resseq, f"{ent} -> {pdb_key} coincidentally matches true residue {true_resseq}"
        n_wrong += 1
    assert n_wrong == 4


def test_b2_valid_reference_mappings_are_preserved() -> None:
    # Demo 1PPB: every entity maps exactly and colouring stays enabled (valid reference dataset).
    entities = sorted(pd.read_csv(DEMO_DIR / "thrombin_1ppb_decomp.csv", usecols=["res_1"])["res_1"].astype(str).unique())
    pdb_res = parse_pdb_ca_residues(load_pdb_text(DEMO_DIR / "1PPB.pdb"))
    msum = map_entities_to_pdb(entities, pdb_res)
    assert len(entities) == 48
    assert msum.counts() == {"exact": 48, "alias": 0, "unverified": 0, "mismatch": 0, "ambiguous": 0, "unmatched": 0}
    assert msum.colouring_gate()[0] is True
    assert len(msum.colouring_eligible()) == 48

    # Blank-chain structures keep their "_" keys for blank-chain / chainless identifiers,
    # while explicit foreign chains (e.g. A:ARG:44) are refused (DSS-001).
    blank_pdb = [PDBResidue("_", 44, "", "ARG", (0.0, 0.0, 0.0)), PDBResidue("_", 45, "", "GLY", (0.0, 0.0, 0.0))]
    ms_blank = map_entities_to_pdb(["_:ARG:44", "GLY45", "A:ARG:44"], blank_pdb)
    assert ms_blank.entity_to_pdb_key == {"_:ARG:44": "_:44", "GLY45": "_:45"}
    assert ms_blank.colouring_eligible() == {"_:ARG:44": "_:44", "GLY45": "_:45"}
    assert ms_blank.unmatched_entities == ["A:ARG:44"]


# ---------------------------------------------------------------------------------------
# R1: analysed temporal order, full affected scope, fail-closed
# ---------------------------------------------------------------------------------------
def test_r1_scrambled_entity_reports_full_scope_and_refuses_misleading_ci(tmp_path: pathlib.Path) -> None:
    from decompstat.compare import block_bootstrap_mean, filter_by_selector
    from decompstat.io import read_dataset

    data, meta = synth_ar1(tmp_path / "ar1.csv")

    # Clean AR(1) fixture: no violations, analysis completes.
    clean = run_analysis_sync(req_for(data, meta, target_method="", n_boot=200))
    sel = {"system_id": "SYS", "state_id": "WT", "replica_id": "R1", "method_id": "M1", "component": "total"}
    api_df_clean, _ = read_dataset(str(data), str(meta))
    grp_clean = filter_by_selector(api_df_clean, sel)
    order_clean = {str(s): i for i, s in enumerate(grp_clean["sample_id"].drop_duplicates().tolist())}
    assert analysed_temporal_order_violations(grp_clean, order_clean)[0] == []

    # Scramble ONE entity's rows in the frame-major file.
    df = pd.read_csv(data)
    target = "A:LEU:12"
    mask = df["res_1"] == target
    df.loc[mask] = df.loc[mask].sample(frac=1.0, random_state=3).to_numpy()
    scrambled = tmp_path / "ar1_scrambled.csv"
    df.to_csv(scrambled, index=False)

    # The loader's file-row warning only sees the one scrambled series ...
    handle, _ = DatasetCache().load(scrambled, meta)
    file_order_warning = next(w for w in handle.warnings if "Non-monotonic" in w)
    assert "file row order" in file_order_warning and "1 of 4" in file_order_warning

    # ... but the ANALYSED canonical order is inconsistent for ALL FOUR entities.
    api_df, _ = read_dataset(str(scrambled), str(meta))
    grp = filter_by_selector(api_df, sel)
    sample_order = {str(s): i for i, s in enumerate(grp["sample_id"].drop_duplicates().tolist())}
    affected, total, problems = analysed_temporal_order_violations(grp, sample_order)
    assert total == 4
    assert len(affected) == 4, f"audit R1: full affected scope must be reported, got {affected}"
    assert set(affected) == {f"{r} :: LIG" for r in ("A:ARG:10", "A:TYR:11", "A:LEU:12", "A:GLU:13")}
    assert all("frame_id" in " ".join(problems[lbl]) for lbl in affected)

    # The run is refused with the full scope in the message.
    with pytest.raises(ValueError) as excinfo:
        run_analysis_sync(req_for(scrambled, meta, target_method="", n_boot=200))
    msg = str(excinfo.value)
    assert "Temporal ordering is inconsistent along the analysed series" in msg
    assert "4 of 4 entities" in msg
    for label in affected:
        assert label in msg
    assert "run was refused" in msg

    # Scientific justification: the series the backend would have analysed (canonical sample order
    # over the scrambled file) yields severely deflated CI widths for every entity (audit R1).
    ratios: dict[str, float] = {}
    for (r1, r2), part in grp.groupby(["res_1", "res_2"], sort=True):
        ordered = part.assign(_order=part["sample_id"].astype(str).map(sample_order)).sort_values(
            "_order", kind="mergesort"
        )
        bres = block_bootstrap_mean(ordered["energy_total"].to_numpy(dtype=np.float64), n_boot=200, ci=0.95, seed=7)
        clean_rec = next(r for r in clean["uncertainty_records"] if r["res_1"] == r1 and r["res_2"] == r2)
        ratios[f"{r1} :: {r2}"] = float((bres.ci_high - bres.ci_low) / clean_rec["ci_width"])
    assert len(ratios) == 4
    assert all(v < 0.85 for v in ratios.values()), ratios


# ---------------------------------------------------------------------------------------
# R2: collision-free entity keys
# ---------------------------------------------------------------------------------------
def test_r2_entity_key_collision_free_for_separator_identifiers() -> None:
    # The Phase 2C collision: ("A|B", "C") and ("A", "B|C") both produced "A|B|C".
    k1 = entity_key("A|B", "C")
    k2 = entity_key("A", "B|C")
    assert k1 != k2
    assert k1 == "A\\|B|C" and k2 == "A|B\\|C"
    assert split_entity_key(k1) == ("A|B", "C")
    assert split_entity_key(k2) == ("A", "B|C")

    # Backslashes are escaped too, and the encoding round-trips.
    for r1, r2 in (("A\\", "B"), ("A\\|B", "C"), ("A", "\\|"), ("A:ARG:10", "LIG")):
        key = entity_key(r1, r2)
        assert split_entity_key(key) == (r1, r2)
        assert entity_key(r1, r2) == key

    # Normal identifiers keep the exact pre-2E key form (valid reference results unchanged).
    assert entity_key("H:ASP189", "LIG") == "H:ASP189|LIG"
    assert split_entity_key("H:ASP189|LIG") == ("H:ASP189", "LIG")


def test_r2_colliding_identifiers_stay_distinct_in_analysis_outputs(tmp_path: pathlib.Path) -> None:
    data, meta = synth(tmp_path / "r2.csv", n=10, res1=("A|B", "A"), res2=("C", "B|C"), methods=("M1",))
    res = run_analysis_sync(req_for(data, meta, target_method="", n_boot=100))
    unc = res["uncertainty_records"]
    assert len(unc) == 4
    keys = [r["entity_key"] for r in unc]
    assert len(set(keys)) == 4
    assert set(keys) == {entity_key(r["res_1"], r["res_2"]) for r in unc}
    # The two formerly colliding pairs are both present with different machine keys.
    k_pair1 = entity_key("A|B", "C")
    k_pair2 = entity_key("A", "B|C")
    assert k_pair1 in keys and k_pair2 in keys and k_pair1 != k_pair2
    assert len(res["trace_map"]) == 4 and k_pair1 in res["trace_map"] and k_pair2 in res["trace_map"]
    rs = pd.DataFrame(res["rank_stability_records"])
    assert rs["entity_key"].is_unique


# ---------------------------------------------------------------------------------------
# R3: viewer initialisation error channel (browser side covered by the Playwright E2E)
# ---------------------------------------------------------------------------------------
def test_r3_viewer_exposes_init_error_channel() -> None:
    viewer = Mol3DViewer()
    assert "init_error" in viewer.param
    assert viewer.init_error == ""
    viewer.init_error = "WebGL unavailable"
    assert viewer.init_error == "WebGL unavailable"
    # The JS bundle reports failures through the error hook and the visible alert box.
    esm = Mol3DViewer._esm
    assert "__decompstat_mol3d_error" in esm
    assert "reportInitError" in esm
    assert "init_error" in esm






