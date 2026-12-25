"""Phase 3B regression, fail-closed, CLI, two-protocol assembly, and real local native-import tests."""
from __future__ import annotations

import csv
import gzip
import json
import os
import pathlib
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from decompstat_studio.core.compute_manager import AnalysisRequest, run_analysis_sync
from decompstat_studio.core.dataset_cache import DatasetCache, sha256_file
from decompstat_studio.core.exporters import export_reproducible_bundle, verify_exported_bundle
from decompstat_studio.core.native_import import (
    DECOMP_PARTNER_ALL,
    NativeImportError,
    NativeSourceSpec,
    assemble_native_comparison,
    convert_native_to_canonical,
    inspect_native_decomposition,
    parse_native_decomposition,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "native_import"


def _make_amber_multiframe(
    path: pathlib.Path,
    *,
    n_frames: int = 24,
    offset: float = 0.0,
    residues: tuple[tuple[str, str], ...] = (
        ("ALA   1", "R ALA   1"),
        ("ASP   2", "R ASP   2"),
        ("TRP   3", "R TRP   3"),
        ("SER   4", "R SER   4"),
        ("GLY   5", "R GLY   5"),
        ("LIG   6", "L LIG   1"),
    ),
) -> pathlib.Path:
    lines = [
        "Generalized Born Decomposition Energies",
        "",
        "Complex:",
        "",
        "Total Energy Decomposition:",
        "Frame #,Residue,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL",
    ]
    # Per-frame Complex TDC block covering the same frames/residues as DELTAS (v0.3.1 cross-section
    # frame-coverage integrity check; AMBER per-molecule tables use numeric residue indices).
    for f in range(1, n_frames + 1):
        for idx in range(len(residues)):
            c_vdw = round(-1.5 - 0.4 * idx - 0.03 * ((f + idx) % 5), 4)
            c_ele = round(-2.2 + 0.5 * idx + 0.02 * ((f * 2 + idx) % 7), 4)
            c_pol = round(1.1 - 0.1 * idx + 0.01 * (f % 4), 4)
            c_npv = round(-0.2 - 0.05 * idx, 4)
            c_tot = round(c_vdw + c_ele + c_pol + c_npv, 4)
            lines.append(f"{f},{idx + 1},0.0000,{c_vdw:.4f},{c_ele:.4f},{c_pol:.4f},{c_npv:.4f},{c_tot:.4f}")
    lines += [
        "",
        "DELTAS:",
        "",
        "DELTA,Total Energy Decomposition:",
        "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL",
    ]
    for f in range(1, n_frames + 1):
        for idx, (res, loc) in enumerate(residues):
            vdw = round(-1.5 - 0.4 * idx - 0.03 * ((f + idx) % 5) + offset, 4)
            ele = round(-2.2 + 0.5 * idx + 0.02 * ((f * 2 + idx) % 7) - 0.5 * offset, 4)
            pol = round(1.1 - 0.1 * idx + 0.01 * (f % 4), 4)
            npv = round(-0.2 - 0.05 * idx, 4)
            tot = round(vdw + ele + pol + npv, 4)
            lines.append(f"{f},{res},{loc},0.0000,{vdw:.4f},{ele:.4f},{pol:.4f},{npv:.4f},{tot:.4f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_gmx_multiframe(
    path: pathlib.Path,
    *,
    frames: tuple[int, ...] = (5, 7, 9, 11, 13, 15, 17, 19, 21, 23, 25, 27),
    offset: float = 0.0,
) -> pathlib.Path:
    residues = ("R:A:ALA:1", "R:B:GLY:2:A", "R::SER:3", "L:C:LIG:501")
    lines = [
        '"Generalized Born Decomposition Energies\n"',
        '"\n"',
        "DELTAS:",
        "Total Decomposition Contribution (TDC)",
        "Frame #,Residue,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL",
    ]
    for f in frames:
        for idx, tok in enumerate(residues):
            vdw = round(-1.4 - 0.3 * idx + offset, 2)
            ele = round(-1.8 + 0.25 * idx - 0.02 * (f % 5), 2)
            pol = round(0.95 + 0.05 * idx, 2)
            npv = round(-0.15, 2)
            tot = round(vdw + ele + pol + npv, 2)
            lines.append(f"{f},{tok},0.00,{vdw:.2f},{ele:.2f},{pol:.2f},{npv:.2f},{tot:.2f}")
    lines.append('"\n"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. Bundled permissible fixture checksums (CC0 + CC-BY-4.0)
# ---------------------------------------------------------------------------
def test_phase3b_bundled_fixture_checksums() -> None:
    sums_path = FIXTURES_DIR / "SHA256SUMS.txt"
    assert sums_path.is_file()
    entries = [ln.strip().split(None, 1) for ln in sums_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(entries) == 11
    for expected_sha, rel_name in entries:
        fp = FIXTURES_DIR / rel_name.strip()
        assert fp.is_file(), f"Missing fixture: {rel_name}"
        assert sha256_file(fp) == expected_sha.lower()


# ---------------------------------------------------------------------------
# 2. Positive synthetic fixtures (AMBER + gmx 1.5 + gmx 1.7 + gzip) & determinism
# ---------------------------------------------------------------------------
def test_positive_amber_and_gmx_fixtures_and_determinism(tmp_path: pathlib.Path) -> None:
    # AMBER per-frame with Location
    amber_fp = FIXTURES_DIR / "synthetic_amber_idecomp1_perframe.csv"
    info_a = inspect_native_decomposition(amber_fp)
    assert info_a.supported is True
    assert info_a.producer == "amber_mmpbsa"
    assert info_a.frame_semantics == "amber_analysed_frame_ordinal"
    assert info_a.n_frames == 2 and info_a.n_entities == 2 and info_a.n_rows == 4
    assert info_a.has_location_column is True
    assert info_a.max_component_sum_diff <= 1e-12

    spec_a = NativeSourceSpec(amber_fp, "SYNTH_DEMO", "bound_complex", "GB2_synthetic", "R1")
    conv1 = convert_native_to_canonical(spec_a, tmp_path / "run1", output_stem="amber_out")
    conv2 = convert_native_to_canonical(spec_a, tmp_path / "run2", output_stem="amber_out")
    # Byte-identical deterministic conversion (zero timestamps inside canonical CSV/YAML!)
    assert conv1.canonical_csv_sha256 == conv2.canonical_csv_sha256
    assert conv1.metadata_sha256 == conv2.metadata_sha256

    df_a = pd.read_csv(conv1.canonical_csv_path, dtype={"res_1": str, "res_2": str, "sample_id": str})
    assert list(df_a["res_1"]) == ["R ALA   1", "R GLY   2", "R ALA   1", "R GLY   2"]
    assert set(df_a["res_2"]) == {DECOMP_PARTNER_ALL}
    assert list(df_a["sample_id"]) == ["F00001", "F00001", "F00002", "F00002"]
    assert "time_ps" not in df_a.columns
    assert np.allclose(df_a["energy_total"].to_numpy(float), [-2.65, -1.10, -2.45, -1.00], atol=0.0, rtol=0.0)

    # Loads cleanly through DatasetCache and flags is_native_import=True
    cache = DatasetCache()
    h_a, _ = cache.load(conv1.canonical_csv_path, conv1.metadata_path)
    assert h_a.is_native_import is True
    assert h_a.metadata.snapshots_shared_across_methods is False

    # gmx 1.5 quoted multiline title
    gmx15_fp = FIXTURES_DIR / "synthetic_gmx_1.5_perframe.csv"
    info_g15 = inspect_native_decomposition(gmx15_fp)
    assert info_g15.supported is True
    assert info_g15.producer == "gmx_mmpbsa"
    assert info_g15.frame_semantics == "gmx_trajectory_frame_index"
    assert info_g15.n_frames == 2 and info_g15.n_entities == 2
    assert any("0.01 kcal/mol" in w for w in info_g15.warnings)

    # gmx 1.7 insertion code + blank chain + non-consecutive frames (5, 7)
    gmx17_fp = FIXTURES_DIR / "synthetic_gmx_1.7_perframe_icode.csv"
    conv_g17 = convert_native_to_canonical(
        NativeSourceSpec(gmx17_fp, "SYN_GMX", "bound", "GB_GMX", "R1"),
        tmp_path / "gmx17",
        output_stem="gmx17_out",
    )
    df_g17 = pd.read_csv(conv_g17.canonical_csv_path, dtype=str)
    assert list(df_g17["res_1"])[:3] == ["R:A:ALA:1", "R:B:GLY:2:A", "R::SER:3"]
    assert list(df_g17["frame_id"]) == ["5", "5", "5", "7", "7", "7"]
    assert list(df_g17["sample_id"]) == ["F00005", "F00005", "F00005", "F00007", "F00007", "F00007"]
    h_g17, _ = cache.load(conv_g17.canonical_csv_path, conv_g17.metadata_path)
    assert h_g17.n_rows == 6 and h_g17.is_native_import is True

    # Gzipped native .csv.gz works seamlessly (content-detected, not extension-trusted)
    gz_fp = tmp_path / "amber_native.csv.gz"
    gz_fp.write_bytes(gzip.compress(amber_fp.read_bytes()))
    info_gz = inspect_native_decomposition(gz_fp)
    assert info_gz.supported is True and info_gz.producer == "amber_mmpbsa" and info_gz.n_rows == 4


# ---------------------------------------------------------------------------
# 3. Complete negative / fail-closed matrix (zero output files left behind!)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "fixture_name,expected_code",
    [
        ("real_zenodo20695206_FINAL_DECOMP_MMPBSA.dat", "AVERAGED_ONLY"),
        ("synthetic_amber_idecomp1_averaged_only.dat", "AVERAGED_ONLY"),
        ("synthetic_gmx_1.7_csv_format_summary.dat", "AVERAGED_ONLY"),
        ("synthetic_amber_idecomp3_pairwise_perframe.csv", "UNSUPPORTED_PAIRWISE"),
        ("synthetic_amber_verbose_SDC_BDC.csv", "UNSUPPORTED_SDC_BDC"),
    ],
)
def test_negative_bundled_fixtures_fail_closed(
    tmp_path: pathlib.Path, fixture_name: str, expected_code: str
) -> None:
    fp = FIXTURES_DIR / fixture_name
    info = inspect_native_decomposition(fp)
    assert info.supported is False
    assert info.error_code == expected_code
    assert "-deo" in info.remediation or "dec_verbose=0" in info.remediation

    out_dir = tmp_path / f"out_{expected_code}"
    out_dir.mkdir()
    with pytest.raises(NativeImportError) as exc_info:
        convert_native_to_canonical(NativeSourceSpec(fp, "SYS", "WT", "GB2", "R1"), out_dir)
    assert exc_info.value.code == expected_code
    assert list(out_dir.iterdir()) == []  # Zero partial files left behind!


def test_negative_edge_cases_and_trailing_block_detection(tmp_path: pathlib.Path) -> None:
    cases: list[tuple[str, str, str]] = [
        (
            "stability_no_deltas.csv",
            "Generalized Born Decomposition Energies\n\nComplex:\nTotal Energy Decomposition:\n"
            "Frame #,Residue,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n",
            "NO_DELTAS_SECTION",
        ),
        (
            "multi_deltas.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n"
            "DELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n",
            "UNSUPPORTED_MULTI_BLOCK",
        ),
        (
            "mixed_gb_pb.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n"
            "Poisson Boltzmann Decomposition Energies\n",
            "UNSUPPORTED_MULTI_BLOCK",
        ),
        (
            "mutant_block.csv",
            "Generalized Born Decomposition Energies\nMutant Alanine Scanning:\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n",
            "UNSUPPORTED_MULTI_BLOCK",
        ),
        (
            "tab_ascii.dat",
            "Residue\tInternal\tvdW\tElec\tPolar\tNonPolar\tTOTAL\n"
            "R:A:ALA:1\t0.0\t-1.0\t-2.0\t0.5\t0.0\t-2.5\n"
            "R:A:GLY:2\t0.0\t-0.5\t-1.0\t0.4\t0.0\t-1.1\n"
            "R:A:SER:3\t0.0\t-0.4\t-0.8\t0.3\t0.0\t-0.9\n",
            "UNSUPPORTED_ASCII_TABULAR",
        ),
        (
            "amber_missing_location.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n",
            "AMBIGUOUS_RESIDUE_IDENTITY",
        ),
        (
            "duplicate_entity.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n",
            "DUPLICATE_ENTITY_IN_FRAME",
        ),
        (
            "descending_frame.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "2,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n",
            "NON_MONOTONIC_OR_DUPLICATE_FRAME",
        ),
        (
            "incomplete_final_frame.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n"
            "1,GLY   2,R GLY   2,0.0,-0.5,-1.0,0.4,0.0,-1.1\n"
            "2,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5\n",
            "INCOMPLETE_RECTANGULAR_COVERAGE",
        ),
        (
            "nan_value.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,NaN,0.5,0.0,-2.5\n",
            "NON_FINITE_VALUE",
        ),
        (
            "amber_total_mismatch.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-9.999\n",
            "COMPONENT_TOTAL_MISMATCH",
        ),
        (
            "malformed_quotes.csv",
            '"Generalized Born Decomposition Energies\nDELTAS:\n1,R:A:ALA:1,0,0,0,0,0,0\n',
            "MALFORMED_CSV",
        ),
        (
            "extra_header_col.csv",
            "Generalized Born Decomposition Energies\nDELTAS:\nDELTA,Total Energy Decomposition:\n"
            "Frame #,Residue,Location,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL,EXTRA\n"
            "1,ALA   1,R ALA   1,0.0,-1.0,-2.0,0.5,0.0,-2.5,0.0\n",
            "INVALID_HEADER",
        ),
    ]
    for fname, content, exp_code in cases:
        fp = tmp_path / fname
        fp.write_text(content, encoding="utf-8")
        info = inspect_native_decomposition(fp)
        assert info.supported is False, f"{fname} should have been refused"
        assert info.error_code == exp_code, f"{fname}: expected {exp_code}, got {info.error_code} ({info.error_message})"

    # gmx rounding tolerance: deviation 0.03 <= 0.05 passes AND preserves printed TOTAL verbatim; 0.08 > 0.05 fails!
    gmx_tol_ok = tmp_path / "gmx_tol_ok.csv"
    gmx_tol_ok.write_text(
        '"Generalized Born Decomposition Energies\n"\nDELTAS:\nTotal Decomposition Contribution (TDC)\n'
        "Frame #,Residue,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
        "1,R:A:ALA:1,0.00,-1.25,-2.50,1.10,0.00,-2.62\n",  # sum = -2.65, printed = -2.62 (diff = 0.03)
        encoding="utf-8",
    )
    info_ok, rows_ok = parse_native_decomposition(gmx_tol_ok)
    assert info_ok.supported is True
    assert abs(info_ok.max_component_sum_diff - 0.03) < 1e-9
    # Printed TOTAL (-2.62) MUST NEVER be replaced by sum (-2.65)!
    assert rows_ok[0][2] == -2.62 and rows_ok[0][3] == "-2.62"

    gmx_tol_bad = tmp_path / "gmx_tol_bad.csv"
    gmx_tol_bad.write_text(
        '"Generalized Born Decomposition Energies\n"\nDELTAS:\nTotal Decomposition Contribution (TDC)\n'
        "Frame #,Residue,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL\n"
        "1,R:A:ALA:1,0.00,-1.25,-2.50,1.10,0.00,-2.57\n",  # diff = 0.08 > 0.05
        encoding="utf-8",
    )
    assert inspect_native_decomposition(gmx_tol_bad).error_code == "COMPONENT_TOTAL_MISMATCH"


# ---------------------------------------------------------------------------
# 4. Two-protocol comparison assembly, unjustified pairing refusal, CLI parity & verify --replay
# ---------------------------------------------------------------------------
def test_two_protocol_assembly_pairing_safeguards_and_replay_parity(tmp_path: pathlib.Path) -> None:
    gb2_fp = _make_amber_multiframe(tmp_path / "gb2_native.csv", n_frames=24, offset=0.0)
    gb5_fp = _make_amber_multiframe(tmp_path / "gb5_native.csv", n_frames=24, offset=-0.35)
    gmx_fp = _make_gmx_multiframe(tmp_path / "gmx_native.csv")

    # (a) Duplicate (system, state, replica, method) MUST be refused
    with pytest.raises(NativeImportError) as exc_dup:
        assemble_native_comparison(
            [
                NativeSourceSpec(gb2_fp, "SYS1", "WT", "GB2", "R1"),
                NativeSourceSpec(gb5_fp, "SYS1", "WT", "GB2", "R1"),
            ],
            tmp_path / "dup_out",
        )
    assert exc_dup.value.code == "DUPLICATE_SOURCE_GROUP"

    # (b) Mixed AMBER + gmx with snapshots_shared_across_methods=True MUST be refused (never equate tokens/frames!)
    with pytest.raises(NativeImportError) as exc_mix:
        assemble_native_comparison(
            [
                NativeSourceSpec(gb2_fp, "SYS1", "WT", "GB2", "R1"),
                NativeSourceSpec(gmx_fp, "SYS1", "WT", "GMX_GB", "R1"),
            ],
            tmp_path / "mix_out",
            snapshots_shared_across_methods=True,
        )
    assert exc_mix.value.code == "INCOMPATIBLE_FRAME_SEMANTICS_FOR_PAIRING"

    # (c) Different replicas with snapshots_shared_across_methods=True MUST be refused
    with pytest.raises(NativeImportError) as exc_rep:
        assemble_native_comparison(
            [
                NativeSourceSpec(gb2_fp, "SYS1", "WT", "GB2", "R1"),
                NativeSourceSpec(gb5_fp, "SYS1", "WT", "GB5", "R2"),
            ],
            tmp_path / "rep_out",
            snapshots_shared_across_methods=True,
        )
    assert exc_rep.value.code == "NO_SHARED_SNAPSHOTS_FOR_PAIRING"

    # (d) Default two-protocol assembly (snapshots_shared_across_methods=False): paired comparison blocked!
    unpaired = assemble_native_comparison(
        [
            NativeSourceSpec(gb2_fp, "SYS1", "WT", "GB2", "R1"),
            NativeSourceSpec(gb5_fp, "SYS1", "WT", "GB5", "R1"),
        ],
        tmp_path / "unpaired_out",
        snapshots_shared_across_methods=False,
        output_stem="sys1_unpaired",
    )
    res_unpaired = run_analysis_sync(
        AnalysisRequest(
            data_path=str(unpaired.canonical_csv_path),
            meta_path=str(unpaired.metadata_path),
            system_id="SYS1",
            state_id="WT",
            replica_id="R1",
            component="total",
            primary_method="GB2",
            target_method="GB5",
            top_k=4,
            n_boot=200,
            seed=42,
        )
    )
    assert res_unpaired["paired_records"] == []
    assert res_unpaired["paired_error"] is not None
    assert "snapshots_shared_across_methods" in res_unpaired["paired_error"]
    assert res_unpaired["rank_agreement"] is not None

    # (e) Explicitly confirmed shared-snapshot two-protocol assembly: paired comparison + export + verify --replay!
    paired = assemble_native_comparison(
        [
            NativeSourceSpec(gb2_fp, "SYS1", "WT", "GB2", "R1"),
            NativeSourceSpec(gb5_fp, "SYS1", "WT", "GB5", "R1"),
        ],
        tmp_path / "paired_out",
        snapshots_shared_across_methods=True,
        output_stem="sys1_paired",
    )
    res_paired = run_analysis_sync(
        AnalysisRequest(
            data_path=str(paired.canonical_csv_path),
            meta_path=str(paired.metadata_path),
            system_id="SYS1",
            state_id="WT",
            replica_id="R1",
            component="total",
            primary_method="GB2",
            target_method="GB5",
            top_k=4,
            n_boot=200,
            seed=42,
        )
    )
    assert len(res_paired["paired_records"]) == 6
    assert res_paired["paired_error"] is None
    assert res_paired["native_import_provenance"]["native_import"] is True
    assert len(res_paired["native_import_provenance"]["sources"]) == 2

    bundle_info = export_reproducible_bundle(res_paired, tmp_path / "exports", bundle_name="native_two_proto")
    bdir = pathlib.Path(bundle_info["bundle_dir"])
    prov = json.loads((bdir / "provenance.json").read_text(encoding="utf-8"))
    assert prov["native_import"]["native_import"] is True
    assert prov["native_import"]["canonical_csv_sha256"] == paired.canonical_csv_sha256
    assert len(prov["native_import"]["sources"]) == 2
    assert prov["native_import"]["sources"][0]["source_sha256"] == sha256_file(gb2_fp)
    assert prov["native_import"]["sources"][1]["source_sha256"] == sha256_file(gb5_fp)

    ok_ver, details_ver = verify_exported_bundle(
        bdir,
        data_path=paired.canonical_csv_path,
        meta_path=paired.metadata_path,
        replay=True,
    )
    assert ok_ver is True, details_ver
    assert all(d == 0.0 for d in details_ver["replay_max_abs_diff"].values())


# ---------------------------------------------------------------------------
# 5. CLI `decompstat-studio import-native`
# ---------------------------------------------------------------------------
def test_cli_import_native_inspect_and_two_protocol_convert(tmp_path: pathlib.Path) -> None:
    # Inspect-only positive
    rc_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "decompstat_studio.cli",
            "import-native",
            "--input",
            str(FIXTURES_DIR / "synthetic_gmx_1.7_perframe_icode.csv"),
            "--inspect-only",
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    assert rc_ok.returncode == 0, rc_ok.stderr
    payload_ok = json.loads(rc_ok.stdout)
    assert payload_ok["ok"] is True and payload_ok["sources"][0]["producer"] == "gmx_mmpbsa"

    # Inspect-only negative (real CC-BY Zenodo averaged-only .dat)
    rc_bad = subprocess.run(
        [
            sys.executable,
            "-m",
            "decompstat_studio.cli",
            "import-native",
            "--input",
            str(FIXTURES_DIR / "real_zenodo20695206_FINAL_DECOMP_MMPBSA.dat"),
            "--inspect-only",
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    assert rc_bad.returncode == 1
    payload_bad = json.loads(rc_bad.stdout)
    assert payload_bad["ok"] is False and payload_bad["sources"][0]["error_code"] == "AVERAGED_ONLY"

    # Full two-protocol CLI conversion
    gb2 = _make_amber_multiframe(tmp_path / "cli_gb2.csv", n_frames=10, offset=0.0)
    gb5 = _make_amber_multiframe(tmp_path / "cli_gb5.csv", n_frames=10, offset=-0.2)
    out_dir = tmp_path / "cli_out"
    rc_conv = subprocess.run(
        [
            sys.executable,
            "-m",
            "decompstat_studio.cli",
            "import-native",
            "--input",
            str(gb2),
            "--method-id",
            "GB2",
            "--input",
            str(gb5),
            "--method-id",
            "GB5",
            "--system-id",
            "CLI_SYS",
            "--state-id",
            "bound",
            "--replica-id",
            "R1",
            "--snapshots-shared-across-methods",
            "--out-dir",
            str(out_dir),
            "--output-stem",
            "cli_two_proto",
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    assert rc_conv.returncode == 0, rc_conv.stdout + rc_conv.stderr
    conv_json = json.loads(rc_conv.stdout)
    assert conv_json["ok"] is True
    assert conv_json["n_rows"] == 120
    assert conv_json["snapshots_shared_across_methods"] is True
    assert pathlib.Path(conv_json["canonical_csv_path"]).is_file()
    assert pathlib.Path(conv_json["metadata_path"]).is_file()


# ---------------------------------------------------------------------------
# 6. Real local per-frame AMBER & gmx_MMPBSA outputs (strictly local, opt-in via env vars)
# ---------------------------------------------------------------------------
def _extract_deltas_tdc_only_temp(src_path: pathlib.Path, dst_path: pathlib.Path) -> pathlib.Path:
    """Create a local temp TDC-only extract of a dec_verbose=1 file's DELTAS TDC block (never redistributed)."""
    with src_path.open("r", encoding="utf-8-sig", newline="") as fh_in, dst_path.open(
        "w", encoding="utf-8", newline=""
    ) as fh_out:
        reader = csv.reader(fh_in)
        writer = csv.writer(fh_out, lineterminator="\n")
        in_deltas = False
        in_tdc = False
        wrote_title = False
        for row in reader:
            if not row or all(not c.strip() for c in row):
                continue
            first = row[0].strip().lower()
            joined = " ".join(c.strip().lower() for c in row)
            if not wrote_title and "decomposition energies" in first:
                writer.writerow(row)
                wrote_title = True
                continue
            if len(row) == 1 and first == "deltas:":
                in_deltas = True
                writer.writerow(row)
                continue
            if in_deltas:
                if "sidechain" in joined or "backbone" in joined:
                    break
                if "total energy decomposition" in joined or "total decomposition contribution (tdc)" in joined:
                    in_tdc = True
                    writer.writerow(row)
                    continue
                if in_tdc:
                    writer.writerow(row)
    return dst_path


def test_real_local_amber_dec_verbose_0_positive_and_two_protocol(tmp_path: pathlib.Path) -> None:
    """Real unmodified AMBER MMPBSA.py 14.0 idecomp=1 dec_verbose=0 per-frame files (local only)."""
    gb2_env = os.environ.get("STUDIO_NATIVE_AMBER_GB2", "").strip()
    gb5_env = os.environ.get("STUDIO_NATIVE_AMBER_GB5", "").strip()
    if not gb2_env or not pathlib.Path(gb2_env).is_file():
        pytest.skip("Set STUDIO_NATIVE_AMBER_GB2 (and optionally STUDIO_NATIVE_AMBER_GB5) for local real AMBER test.")

    gb2_p = pathlib.Path(gb2_env)
    info = inspect_native_decomposition(gb2_p)
    assert info.supported is True
    assert info.producer == "amber_mmpbsa"
    assert info.n_entities == 275 and info.n_frames == 1 and info.n_rows == 275
    assert info.max_component_sum_diff < 1e-12

    specs = [NativeSourceSpec(gb2_p, "LOCAL_AMBER_SYS", "bound", "GB2", "R1")]
    if gb5_env and pathlib.Path(gb5_env).is_file():
        specs.append(NativeSourceSpec(pathlib.Path(gb5_env), "LOCAL_AMBER_SYS", "bound", "GB5", "R1"))
    conv = assemble_native_comparison(specs, tmp_path / "real_amber_out", output_stem="real_amber")
    df = pd.read_csv(conv.canonical_csv_path, dtype={"res_1": str, "res_2": str})
    assert len(df) == 275 * len(specs)
    assert "L 4Z5   1" in set(df["res_1"])
    print(
        "REAL_AMBER_DIRECT_POSITIVE="
        + json.dumps({"gb2_sha256": sha256_file(gb2_p), "n_entities": 275, "n_sources": len(specs)})
    )


def test_real_local_gmx_and_250f_amber_sdc_bdc_refusal_and_tdc_parity(tmp_path: pathlib.Path) -> None:
    """Verify real local dec_verbose=1 gmx_MMPBSA 1.5.0.3 & 250-frame AMBER files refuse SDC/BDC fail-closed,
    and verify exact 0.0 numerical parity on their unmodified DELTAS TDC blocks (strictly local)."""
    gmx_env = os.environ.get("STUDIO_NATIVE_GMX_CSV", "").strip()
    a250_gb2_env = os.environ.get("STUDIO_NATIVE_AMBER_250F_GB2", "").strip()
    a250_gb5_env = os.environ.get("STUDIO_NATIVE_AMBER_250F_GB5", "").strip()
    if not gmx_env and not a250_gb2_env:
        pytest.skip("Set STUDIO_NATIVE_GMX_CSV and/or STUDIO_NATIVE_AMBER_250F_GB2 for local real producer checks.")

    if gmx_env and pathlib.Path(gmx_env).is_file():
        gmx_p = pathlib.Path(gmx_env)
        # v0.3.1 (PRA-04): an unmodified gmx_MMPBSA dec_verbose=1 per-frame file (TDC + SDC + BDC)
        # is accepted; only the binding DELTAS TDC block is imported and SDC/BDC are reported as unused.
        info_raw = inspect_native_decomposition(gmx_p)
        assert info_raw.supported is True
        assert info_raw.block_used == "TDC"
        assert "SDC" in info_raw.blocks_unused and "BDC" in info_raw.blocks_unused
        raw_gmx = convert_native_to_canonical(
            NativeSourceSpec(gmx_p, "LOCAL_GMX_SYS", "bound", "GB_GMX", "R1"),
            tmp_path / "real_gmx_raw_out",
            output_stem="real_gmx_raw",
        )
        # TDC-only extract preserving exact quoted multiline title & real gmx_MMPBSA 1.5.0.3 DELTAS TDC rows
        tdc_gmx = _extract_deltas_tdc_only_temp(gmx_p, tmp_path / "real_gmx_tdc_only.csv")
        conv_gmx = convert_native_to_canonical(
            NativeSourceSpec(tdc_gmx, "LOCAL_GMX_SYS", "bound", "GB_GMX", "R1"),
            tmp_path / "real_gmx_out",
            output_stem="real_gmx_tdc",
        )
        # Printed DELTAS TDC rows are identical between the raw multi-block file and the TDC-only extract
        assert raw_gmx.canonical_csv_sha256 == conv_gmx.canonical_csv_sha256
        df_gmx = pd.read_csv(conv_gmx.canonical_csv_path, dtype={"res_1": str})
        assert conv_gmx.n_frames == 2 and conv_gmx.n_entities == 28 and conv_gmx.n_rows == 56
        assert sorted(df_gmx["frame_id"].unique().tolist()) == [1, 11]
        assert "L:B:LIG:584" in set(df_gmx["res_1"])
        print(
            "REAL_GMX_LOCAL_CHECK="
            + json.dumps(
                {
                    "raw_sha256": sha256_file(gmx_p),
                    "raw_refusal": info_raw.error_code,
                    "tdc_frames": [1, 11],
                    "tdc_entities": conv_gmx.n_entities,
                    "tdc_rows": conv_gmx.n_rows,
                }
            )
        )

    if a250_gb2_env and a250_gb5_env and pathlib.Path(a250_gb2_env).is_file() and pathlib.Path(a250_gb5_env).is_file():
        p_gb2 = pathlib.Path(a250_gb2_env)
        p_gb5 = pathlib.Path(a250_gb5_env)
        assert inspect_native_decomposition(p_gb2).error_code == "UNSUPPORTED_SDC_BDC"
        tdc_gb2 = _extract_deltas_tdc_only_temp(p_gb2, tmp_path / "a250_gb2_tdc.csv")
        tdc_gb5 = _extract_deltas_tdc_only_temp(p_gb5, tmp_path / "a250_gb5_tdc.csv")
        conv_250 = assemble_native_comparison(
            [
                NativeSourceSpec(tdc_gb2, "LOCAL_P17", "bound", "GB2", "R1"),
                NativeSourceSpec(tdc_gb5, "LOCAL_P17", "bound", "GB5", "R1"),
            ],
            tmp_path / "real_a250_out",
            snapshots_shared_across_methods=True,
            output_stem="real_a250_gb2_vs_gb5",
        )
        assert conv_250.n_frames == 250 and conv_250.n_entities == 870 and conv_250.n_rows == 435_000
        # Full downstream decompstat==1.0.1 paired comparison + rank stability + rank agreement + verify --replay
        res_250 = run_analysis_sync(
            AnalysisRequest(
                data_path=str(conv_250.canonical_csv_path),
                meta_path=str(conv_250.metadata_path),
                system_id="LOCAL_P17",
                state_id="bound",
                replica_id="R1",
                component="total",
                primary_method="GB2",
                target_method="GB5",
                top_k=10,
                n_boot=200,
                seed=42,
            )
        )
        assert len(res_250["paired_records"]) == 870
        binfo = export_reproducible_bundle(res_250, tmp_path / "real_a250_bundle", bundle_name="a250_parity")
        ok_rep, det_rep = verify_exported_bundle(
            binfo["bundle_dir"],
            data_path=conv_250.canonical_csv_path,
            meta_path=conv_250.metadata_path,
            replay=True,
        )
        assert ok_rep is True, det_rep
        assert all(d == 0.0 for d in det_rep["replay_max_abs_diff"].values())
        print(
            "REAL_AMBER_250F_TWO_PROTO_PARITY="
            + json.dumps(
                {
                    "gb2_sha256": sha256_file(p_gb2),
                    "gb5_sha256": sha256_file(p_gb5),
                    "n_frames": 250,
                    "n_entities": 870,
                    "n_rows": 435_000,
                    "replay_max_abs_diff": det_rep["replay_max_abs_diff"],
                }
            )
        )
