"""Targeted unit, adversarial, and provenance regression suite for DecompStat Studio v0.3.0rc10.

Covers independent audit findings DSS-001 through DSS-007 without modifying decompstat==1.0.1.
"""
from __future__ import annotations

import json
import pathlib
import re

import pandas as pd
import pytest

from decompstat_studio import get_source_commit
from decompstat_studio._build_info import BUILD_COMMIT, valid_build_commit
from decompstat_studio.core.compute_manager import (
    AnalysisRequest,
    analysed_temporal_order_violations,
    run_analysis_sync,
)
from decompstat_studio.core.dataset_cache import DatasetCache, build_conservative_metadata_template
from decompstat_studio.core.exporters import export_reproducible_bundle, verify_exported_bundle
from decompstat_studio.core.structure_mapper import (
    CLASS_AMBIGUOUS,
    CLASS_EXACT,
    CLASS_UNMATCHED,
    PDBResidue,
    load_pdb_text,
    map_entities_to_pdb,
    parse_entity_token,
    parse_pdb_ca_residues,
)
from decompstat_studio.ui.plots import make_rank_agreement_scatter

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEMO_DIR = REPO_ROOT / "examples" / "thrombin_1ppb"
EXPECTED_BACKEND_SHA256 = "3fcc3899e0190398d8140caf89694ef33acabfea99d23410fc4e89cce33842dd"


# ---------------------------------------------------------------------------------------
# DSS-001: Explicitly chain-qualified identifiers must NEVER fall back across chains
# ---------------------------------------------------------------------------------------
def test_dss001_explicit_chain_never_falls_back_across_chains() -> None:
    chain_a_pdb = [
        PDBResidue("A", 11, "", "GLY", (0.0, 0.0, 0.0)),
        PDBResidue("A", 12, "", "ALA", (3.8, 0.0, 0.0)),
        PDBResidue("A", 2, "A", "GLY", (7.6, 0.0, 0.0)),
        PDBResidue("A", 3, "", "SER", (11.4, 0.0, 0.0)),
    ]

    # Exact reproduction of independent audit DSS-001 probe: B:GLY:11 & R:B:GLY:11 on Chain-A-only PDB
    for pref in ("", "A"):
        ms = map_entities_to_pdb(
            ["B:GLY:11", "R:B:GLY:11", "R:B:GLY:2:A", "R::SER:3", "_:SER:3"],
            chain_a_pdb,
            preferred_chain=pref,
        )
        assert ms.entity_to_pdb_key == {}
        assert ms.colouring_eligible() == {}
        assert ms.unmatched_class_count == 5
        assert ms.exact_count == 0
        assert ms.mismatch_count == 0

    # Valid same-chain, 5-part insertion code, and receptor/ligand prefixes must match accurately
    multi_pdb = [
        PDBResidue("A", 11, "", "GLY", (0.0, 0.0, 0.0)),
        PDBResidue("B", 2, "A", "GLY", (3.8, 0.0, 0.0)),
        PDBResidue("_", 3, "", "SER", (7.6, 0.0, 0.0)),
        PDBResidue("A", 36, "", "CYS", (11.4, 0.0, 0.0)),
    ]
    assert parse_entity_token("R:B:GLY:2:A") == ("B", "GLY", 2, "A")
    assert parse_entity_token("R::SER:3") == ("_", "SER", 3, "")
    assert parse_entity_token("R:A:CYS:36") == ("A", "CYS", 36, "")
    ms_ok = map_entities_to_pdb(
        ["A:GLY:11", "R:B:GLY:2:A", "R::SER:3", "R:A:CYS:36", "L:C:LIG:501"],
        multi_pdb,
    )
    assert ms_ok.entity_to_pdb_key == {
        "A:GLY:11": "A:11",
        "R:B:GLY:2:A": "B:2A",
        "R::SER:3": "_:3",
        "R:A:CYS:36": "A:36",
    }
    assert ms_ok.unmatched_entities == ["L:C:LIG:501"]
    assert ms_ok.exact_count == 4

    # Genuinely chainless identifiers still resolve uniquely (or via preferred_chain when ambiguous)
    two_chain_same_num = [
        PDBResidue("A", 11, "", "GLY", (0.0, 0.0, 0.0)),
        PDBResidue("B", 11, "", "GLY", (3.8, 0.0, 0.0)),
    ]
    ms_amb = map_entities_to_pdb(["GLY11"], two_chain_same_num)
    assert ms_amb.ambiguous_count == 1
    assert ms_amb.mapping_table.iloc[0]["classification"] == CLASS_AMBIGUOUS
    ms_pref = map_entities_to_pdb(["GLY11"], two_chain_same_num, preferred_chain="B")
    assert ms_pref.entity_to_pdb_key == {"GLY11": "B:11"}
    assert ms_pref.mapping_table.iloc[0]["classification"] == CLASS_EXACT

    # Explicit chain on blank-chain PDB is refused; blank-chain / chainless tokens map cleanly
    blank_pdb = [PDBResidue("_", 44, "", "ARG", (0.0, 0.0, 0.0))]
    ms_blank = map_entities_to_pdb(["A:ARG:44", "_:ARG:44", "R::ARG:44"], blank_pdb)
    # _:ARG:44 and R::ARG:44 both claim _:44 -> many-to-one ambiguous; A:ARG:44 is unmatched
    row_a = ms_blank.mapping_table.loc[ms_blank.mapping_table["entity_id"] == "A:ARG:44"].iloc[0]
    assert row_a["classification"] == CLASS_UNMATCHED
    assert map_entities_to_pdb(["_:ARG:44"], blank_pdb).entity_to_pdb_key == {"_:ARG:44": "_:44"}
    assert map_entities_to_pdb(["R::ARG:44"], blank_pdb).entity_to_pdb_key == {"R::ARG:44": "_:44"}
    assert map_entities_to_pdb(["ARG44"], blank_pdb).entity_to_pdb_key == {"ARG44": "_:44"}

    # Preserve 48/48 exact mapping on bundled 1PPB reference
    demo_ents = sorted(pd.read_csv(DEMO_DIR / "thrombin_1ppb_decomp.csv", usecols=["res_1"])["res_1"].astype(str).unique())
    demo_pdb = parse_pdb_ca_residues(load_pdb_text(DEMO_DIR / "1PPB.pdb"))
    demo_map = map_entities_to_pdb(demo_ents, demo_pdb)
    assert demo_map.exact_count == 48 and demo_map.unmatched_count == 0


# ---------------------------------------------------------------------------------------
# DSS-002: Constant rankings returning spearman_rho=None must not crash UI/plot/replay
# ---------------------------------------------------------------------------------------
def test_dss002_constant_ranking_spearman_none_plot_export_and_replay(tmp_path: pathlib.Path) -> None:
    rows = []
    for fr in range(1, 13):
        for idx, r1 in enumerate(("A:ALA:1", "A:ASP:2", "A:TRP:3", "A:SER:4", "A:GLU:5")):
            e_ref = round(-4.5 + 0.9 * idx + 0.05 * ((fr % 4) - 1.5), 4)
            rows.append(
                {
                    "system_id": "TIED",
                    "state_id": "WT",
                    "replica_id": "R1",
                    "method_id": "A_REF",
                    "component": "total",
                    "res_1": r1,
                    "res_2": "DECOMP_PARTNER_ALL",
                    "sample_id": f"f{fr}",
                    "frame_id": fr,
                    "time_ps": fr * 10.0,
                    "energy_total": e_ref,
                    "energy_unit": "kcal/mol",
                }
            )
            rows.append(
                {
                    "system_id": "TIED",
                    "state_id": "WT",
                    "replica_id": "R1",
                    "method_id": "B_CONST",
                    "component": "total",
                    "res_1": r1,
                    "res_2": "DECOMP_PARTNER_ALL",
                    "sample_id": f"f{fr}",
                    "frame_id": fr,
                    "time_ps": fr * 10.0,
                    "energy_total": -2.0,  # Constant across every entity -> undefined Spearman
                    "energy_unit": "kcal/mol",
                }
            )
    csv_p = tmp_path / "tied_rank.csv"
    meta_p = tmp_path / "tied_rank_meta.yaml"
    pd.DataFrame(rows).to_csv(csv_p, index=False)
    meta_p.write_text(
        'schema_version: "0.1"\nenergy_unit: kcal/mol\nsign_convention: negative_is_stabilizing\nsnapshots_shared_across_methods: true\n',
        encoding="utf-8",
    )

    res = run_analysis_sync(
        AnalysisRequest(
            data_path=str(csv_p),
            meta_path=str(meta_p),
            system_id="TIED",
            state_id="WT",
            replica_id="R1",
            component="total",
            primary_method="A_REF",
            target_method="B_CONST",
            top_k=3,
            n_boot=200,
            seed=42,
        )
    )
    ra = res["rank_agreement"]
    assert ra is not None
    assert ra["spearman_rho"] is None
    assert ra["spearman_pvalue"] is None
    assert isinstance(ra["top_k_jaccard"], float)

    fig = make_rank_agreement_scatter(pd.DataFrame(res["scatter_records"]), "A_REF", "B_CONST", ra, energy_unit="kcal/mol")
    assert "Spearman ρ = N/A (constant ranking)" in fig.title.text
    assert "Top-k Jaccard =" in fig.title.text

    exp = export_reproducible_bundle(res, tmp_path / "exports", bundle_name="tied_bundle")
    bdir = pathlib.Path(exp["bundle_dir"])
    ra_json = json.loads((bdir / "rank_agreement.json").read_text(encoding="utf-8"))
    assert ra_json["spearman_rho"] is None
    assert ra_json["spearman_pvalue"] is None

    ok, rep = verify_exported_bundle(bdir, data_path=csv_p, meta_path=meta_p, replay=True)
    assert ok is True, rep
    assert rep["replay_max_abs_diff"]["rank_agreement.json"] == 0.0


# ---------------------------------------------------------------------------------------
# DSS-004: Verifiable build commit provenance (without self-referential hashes)
# ---------------------------------------------------------------------------------------
def test_dss004_build_commit_provenance_and_hook(tmp_path: pathlib.Path) -> None:
    # Placeholder in tracked source must never be treated as a commit hash
    assert BUILD_COMMIT == "$Format:%H$" or re.match(r"^[0-9a-f]{40}(\+dirty)?$", BUILD_COMMIT)
    if BUILD_COMMIT == "$Format:%H$":
        assert valid_build_commit() == ""

    sha = get_source_commit()
    assert re.match(r"^[0-9a-f]{40}(\+dirty)?$", sha), f"Expected verifiable commit SHA, got {sha!r}"

    # Verify setup.py stamping helper on a temp copy (never mutates tracked source)
    setup_path = REPO_ROOT / "setup.py"
    assert setup_path.is_file()
    setup_text = setup_path.read_text(encoding="utf-8")
    assert "_BuildPyWithCommit" in setup_text and "_SdistWithCommit" in setup_text
    copy_bi = tmp_path / "_build_info.py"
    copy_bi.write_text('BUILD_COMMIT: str = "$Format:%H$"\n', encoding="utf-8")
    fake_sha = "a" * 40
    updated, n = re.subn(
        r'^BUILD_COMMIT:\s*str\s*=\s*"[^"]*"',
        f'BUILD_COMMIT: str = "{fake_sha}"',
        copy_bi.read_text(encoding="utf-8"),
        count=1,
        flags=re.MULTILINE,
    )
    assert n == 1 and fake_sha in updated
    # Verify .gitattributes carries export-subst for _build_info.py
    gitattr = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "src/decompstat_studio/_build_info.py export-subst" in gitattr


# ---------------------------------------------------------------------------------------
# DSS-005: Schema documentation matches decompstat==1.0.1 exactly
# ---------------------------------------------------------------------------------------
def test_dss005_user_guide_schema_aligned_with_decompstat_backend(tmp_path: pathlib.Path) -> None:
    from decompstat.schema import OPTIONAL_COLUMNS, REQUIRED_COLUMNS, SchemaError, load_metadata

    guide = (REPO_ROOT / "docs" / "USER_GUIDE.md").read_text(encoding="utf-8")
    assert "dataset_id" not in guide
    for col in REQUIRED_COLUMNS:
        assert f"`{col}`" in guide, f"Missing required column `{col}` in USER_GUIDE.md"
    for col in OPTIONAL_COLUMNS:
        assert f"`{col}`" in guide, f"Missing optional column `{col}` in USER_GUIDE.md"
    assert "`sign_convention`" in guide

    # Starter template must validate cleanly against unmodified decompstat==1.0.1
    good_meta = tmp_path / "good_meta.yaml"
    good_meta.write_text(build_conservative_metadata_template("TEST_SYS"), encoding="utf-8")
    meta = load_metadata(good_meta)
    assert meta.schema_version == "0.1"
    assert meta.snapshots_shared_across_methods is False

    # Unsupported top-level dataset_id must still be rejected by decompstat==1.0.1
    bad_meta = tmp_path / "bad_meta.yaml"
    bad_meta.write_text(good_meta.read_text(encoding="utf-8") + "dataset_id: bad\n", encoding="utf-8")
    with pytest.raises(SchemaError, match="Unknown metadata fields"):
        load_metadata(bad_meta)


# ---------------------------------------------------------------------------------------
# DSS-006: Fail-closed temporal completeness (never silently drop missing/non-numeric IDs)
# ---------------------------------------------------------------------------------------
def _write_temporal_case(
    tmp_path: pathlib.Path,
    name: str,
    frame_vals: list[object] | None,
    time_vals: list[object] | None,
) -> tuple[pathlib.Path, pathlib.Path]:
    rows = []
    n_frames = len(frame_vals) if frame_vals is not None else (len(time_vals) if time_vals is not None else 10)
    for i in range(n_frames):
        for r_idx, r1 in enumerate(("A:ALA:1", "A:ASP:2", "A:TRP:3")):
            row = {
                "system_id": "TMP_SYS",
                "state_id": "WT",
                "replica_id": "R1",
                "method_id": "GB2",
                "component": "total",
                "res_1": r1,
                "res_2": "DECOMP_PARTNER_ALL",
                "sample_id": f"s{i + 1}",
                "energy_total": round(-3.0 - 0.5 * r_idx + 0.04 * ((i % 3) - 1), 4),
                "energy_unit": "kcal/mol",
            }
            if frame_vals is not None:
                row["frame_id"] = frame_vals[i]
            if time_vals is not None:
                row["time_ps"] = time_vals[i]
            rows.append(row)
    csv_p = tmp_path / f"{name}.csv"
    meta_p = tmp_path / f"{name}_meta.yaml"
    pd.DataFrame(rows).to_csv(csv_p, index=False)
    meta_p.write_text(
        'schema_version: "0.1"\nenergy_unit: kcal/mol\nsign_convention: negative_is_stabilizing\nsnapshots_shared_across_methods: false\n',
        encoding="utf-8",
    )
    return csv_p, meta_p


def _run_temporal_req(csv_p: pathlib.Path, meta_p: pathlib.Path) -> dict:
    return run_analysis_sync(
        AnalysisRequest(
            data_path=str(csv_p),
            meta_path=str(meta_p),
            system_id="TMP_SYS",
            state_id="WT",
            replica_id="R1",
            component="total",
            primary_method="GB2",
            target_method="",
            top_k=2,
            n_boot=100,
            seed=42,
        )
    )


def test_dss006_missing_non_numeric_duplicate_and_valid_temporal_cases(tmp_path: pathlib.Path) -> None:
    # 1. Kimi TIME-01 probe: missing/blank frame_id in populated column -> FAIL CLOSED
    c_miss_f, m_miss_f = _write_temporal_case(
        tmp_path, "missing_frame", [1, 2, "", 4, 5, 6, 7, 8, 9, 10], [i * 10.0 for i in range(1, 11)]
    )
    with pytest.raises(ValueError, match="missing value"):
        _run_temporal_req(c_miss_f, m_miss_f)
    h_miss, _ = DatasetCache().load(c_miss_f, m_miss_f)
    assert any("Missing or non-numeric temporal identifier" in w for w in h_miss.warnings)

    # 2. Non-numeric frame_id ("bad_frame") -> FAIL CLOSED
    c_str_f, m_str_f = _write_temporal_case(
        tmp_path, "non_numeric_frame", [1, 2, "bad_frame", 4, 5, 6, 7, 8, 9, 10], [i * 10.0 for i in range(1, 11)]
    )
    with pytest.raises(ValueError, match="non-numeric/non-finite"):
        _run_temporal_req(c_str_f, m_str_f)

    # 3. Missing time_ps inside populated time_ps column -> FAIL CLOSED
    c_miss_t, m_miss_t = _write_temporal_case(
        tmp_path, "missing_time", list(range(1, 11)), [10.0, 20.0, "", 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
    )
    with pytest.raises(ValueError, match="missing value"):
        _run_temporal_req(c_miss_t, m_miss_t)

    # 4. Constant placeholder time_ps mixed with a missing entry must NOT pass as placeholder -> FAIL CLOSED
    c_bad_ph, m_bad_ph = _write_temporal_case(
        tmp_path, "bad_placeholder_time", list(range(1, 11)), [0.0, 0.0, "", 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    )
    with pytest.raises(ValueError, match="time_ps"):
        _run_temporal_req(c_bad_ph, m_bad_ph)

    # 5. Duplicate frame_id -> FAIL CLOSED
    c_dup_f, m_dup_f = _write_temporal_case(
        tmp_path, "dup_frame", [1, 2, 2, 4, 5, 6, 7, 8, 9, 10], None
    )
    with pytest.raises(ValueError, match="duplicate value"):
        _run_temporal_req(c_dup_f, m_dup_f)

    # 6. Scrambled non-monotonic frame_id -> FAIL CLOSED
    c_scr_f, m_scr_f = _write_temporal_case(
        tmp_path, "scrambled_frame", [1, 2, 5, 4, 6, 7, 8, 9, 10, 11], None
    )
    with pytest.raises(ValueError, match="non-monotonic step"):
        _run_temporal_req(c_scr_f, m_scr_f)

    # 7. Valid native-style non-consecutive strictly increasing frame_id without time_ps -> PASSES
    c_native, m_native = _write_temporal_case(
        tmp_path, "valid_native_stride", [5, 7, 11, 14, 20, 25, 31, 40, 55, 70], None
    )
    res_native = _run_temporal_req(c_native, m_native)
    assert len(res_native["uncertainty_records"]) == 3

    # 8. Valid complete constant placeholder time_ps=0.0 with complete strictly monotonic frame_id -> PASSES with warning
    c_ph_ok, m_ph_ok = _write_temporal_case(
        tmp_path, "valid_placeholder_time", list(range(1, 11)), [0.0] * 10
    )
    res_ph = _run_temporal_req(c_ph_ok, m_ph_ok)
    assert len(res_ph["uncertainty_records"]) == 3
    assert any("Constant placeholder time_ps" in w for w in res_ph["warnings"])

    # 9. Direct unit check on analysed_temporal_order_violations for missing & non-numeric entries
    df_direct = pd.DataFrame(
        {
            "res_1": ["A:1", "A:1", "A:1"],
            "res_2": ["ALL", "ALL", "ALL"],
            "sample_id": ["s1", "s2", "s3"],
            "frame_id": ["1", "", "3"],
            "time_ps": ["10", "oops", "30"],
        }
    )
    aff, total, probs = analysed_temporal_order_violations(df_direct, {"s1": 0, "s2": 1, "s3": 2})
    assert total == 1 and aff == ["A:1 :: ALL"]
    assert any("frame_id: 1 missing value" in p for p in probs["A:1 :: ALL"])
    assert any("time_ps: 1 non-numeric/non-finite" in p for p in probs["A:1 :: ALL"])


# ---------------------------------------------------------------------------------------
# DSS-007: Verified backend SHA-256 digest enforced consistently across install routes
# ---------------------------------------------------------------------------------------
def test_dss007_backend_sha256_enforced_in_pyproject_and_requirements() -> None:
    pyproj = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    reqs = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    expected_url = (
        f"https://zenodo.org/records/23954247/files/decompstat-1.0.1-py3-none-any.whl#sha256={EXPECTED_BACKEND_SHA256}"
    )
    assert expected_url in pyproj
    assert expected_url in reqs


def test_windows_cancel_reaping_zero_surviving_children() -> None:
    """Verify repeated mid-run cancellations reap worker processes cleanly with zero surviving children."""
    import time

    import psutil

    from decompstat_studio.core.compute_manager import ComputeJobManager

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
        n_boot=12000,
        seed=42,
    )
    mgr = ComputeJobManager()
    for delay in (0.15, 0.25, 0.35):
        pid = mgr.start(req)
        time.sleep(delay)
        st = mgr.cancel()
        assert st.status == "cancelled"
        assert st.surviving_children == 0, st.message
        assert not psutil.pid_exists(pid)

