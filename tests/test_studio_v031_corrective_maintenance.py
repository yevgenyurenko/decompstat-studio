"""v0.3.1 corrective-maintenance regression tests (PRA-01/02/03/04/05/06/07/14/16/18, input integrity).

All synthetic files are generated here; no producer code (GPL) is copied and no real
gmx_MMPBSA output is redistributed.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
import yaml

from decompstat_studio import __version__
from decompstat_studio.core.compute_manager import AnalysisRequest, run_analysis_sync
from decompstat_studio.core.entity_keys import entity_label
from decompstat_studio.core.exporters import export_reproducible_bundle, verify_exported_bundle
from decompstat_studio.core.native_import import (
    DECOMP_PARTNER_ALL,
    NativeImportError,
    NativeSourceSpec,
    convert_native_to_canonical,
    inspect_native_decomposition,
    parse_native_decomposition,
)
from decompstat_studio.core.structure_mapper import load_pdb_text, map_entities_to_pdb, parse_pdb_ca_residues
from decompstat_studio.core.view_payload import (
    build_flat_records,
    build_residue_3d_payload,
    paired_interval_width,
    paired_overlap_summary,
    radius_from_ci_width,
)
from decompstat_studio.ui import plots

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEMO_CSV = REPO_ROOT / "src" / "decompstat_studio" / "demo_data" / "thrombin_1ppb_decomp.csv"
DEMO_META = REPO_ROOT / "src" / "decompstat_studio" / "demo_data" / "thrombin_1ppb_meta.yaml"
DEMO_PDB = REPO_ROOT / "src" / "decompstat_studio" / "demo_data" / "1PPB.pdb"

RESIDUES = ["R:A:ALA:1", "R:A:GLY:2", "R:H:ASP:60:A", "L:L:LIG:501"]


def _fmt(v: float) -> str:
    return repr(round(float(v), 2))


def _write_gmx_native(
    path: pathlib.Path,
    *,
    frames: list[int] | None = None,
    residues: list[str] | None = None,
    with_sdc_bdc: bool = True,
    tdc_shift: float = 0.0,
    sdc_shift: float = 0.0,
    title: str = "Generalized Born Decomposition Energies",
    deltas_kinds_override: list[str] | None = None,
) -> pathlib.Path:
    """Write a synthetic section-aware gmx_MMPBSA-style per-frame file (TDC, optionally SDC/BDC)."""
    frames = list(frames if frames is not None else [5, 7, 9, 11])
    residues = list(residues or RESIDUES)
    lines = [f'"{title}\n"', '"\n"']
    kinds = ("TDC", "SDC", "BDC") if with_sdc_bdc else ("TDC",)

    def rows(block_kind: str, section: str) -> list[str]:
        out = ["Frame #,Residue,Internal,van der Waals,Electrostatic,Polar Solvation,Non-Polar Solv.,TOTAL"]
        for f in frames:
            for i, r in enumerate(residues):
                if section == "receptor" and r.startswith("L"):
                    continue
                if section == "ligand" and r.startswith("R"):
                    continue
                base = {"TDC": 1.0, "SDC": 0.4, "BDC": 0.6}[block_kind]
                vdw = round(-1.2 * base - 0.2 * i * base, 2)
                ele = round(-2.0 * base + 0.1 * ((f + i) % 3) * base, 2)
                if block_kind == "SDC":
                    ele = round(ele + sdc_shift, 2)
                pol = round(1.1 * base, 2)
                npv = round(-0.1 * base, 2)
                total = round(vdw + ele + pol + npv + (tdc_shift if block_kind == "TDC" else 0.0), 2)
                out.append(f"{f},{r},{_fmt(0.0)},{_fmt(vdw)},{_fmt(ele)},{_fmt(pol)},{_fmt(npv)},{_fmt(total)}")
        return out

    for section in ("Complex:", "Receptor:", "Ligand:", "DELTAS:"):
        lines.append(section)
        sec_kinds = list(deltas_kinds_override) if (section == "DELTAS:" and deltas_kinds_override is not None) else list(kinds)
        for k in sec_kinds:
            marker = {
                "TDC": "Total Decomposition Contribution (TDC)",
                "SDC": "Sidechain Decomposition Contribution (SDC)",
                "BDC": "Backbone Decomposition Contribution (BDC)",
            }[k]
            lines.append(marker)
            lines.extend(rows(k, section.rstrip(":").lower()))
    lines.append('"\n"')
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    return path


def _convert_synth(tmp_path: pathlib.Path, name: str, **kw):
    fp = kw.pop("file", None) or _write_gmx_native(tmp_path / f"{name}.csv", **kw)
    conv = convert_native_to_canonical(
        NativeSourceSpec(fp, "SYS", "bound", "GB", "R1"),
        tmp_path / f"out_{name}",
        output_stem=name,
    )
    return fp, conv


def _demo_run(n_boot: int = 60, target: str | None = "auto") -> dict:
    df = pd.read_csv(DEMO_CSV)
    sys_id, state, rep = str(df["system_id"].iloc[0]), str(df["state_id"].iloc[0]), str(df["replica_id"].iloc[0])
    methods = [str(m) for m in df["method_id"].unique()]
    tgt = methods[1] if target == "auto" else (target or "")
    return run_analysis_sync(
        AnalysisRequest(
            data_path=str(DEMO_CSV),
            meta_path=str(DEMO_META),
            system_id=sys_id,
            state_id=state,
            replica_id=rep,
            component="total",
            primary_method=methods[0],
            target_method=tgt,
            top_k=10,
            n_boot=n_boot,
            seed=42,
        )
    )


# ------------------------------------------------------------------ A. PRA-04 native import
def test_pra04_section_aware_tdc_only_preserves_printed_values_and_reports_blocks(tmp_path: pathlib.Path) -> None:
    fp = _write_gmx_native(tmp_path / "dv1.csv", frames=[5, 7, 9, 11], with_sdc_bdc=True)
    info, rows = parse_native_decomposition(fp)
    assert info.supported is True
    assert info.producer == "gmx_mmpbsa"
    assert info.blocks_found == ["TDC", "SDC", "BDC"]
    assert info.block_used == "TDC"
    assert info.blocks_unused == ["SDC", "BDC"]
    assert info.n_frames == 4 and info.n_entities == 4 and info.n_rows == 16
    assert [r[0] for r in rows[:4]] == [5, 5, 5, 5]
    assert [r[1] for r in rows[:4]] == RESIDUES
    conv = convert_native_to_canonical(NativeSourceSpec(fp, "SYS", "bound", "GB", "R1"), tmp_path / "out")
    df = pd.read_csv(conv.canonical_csv_path, dtype=str)
    assert list(df["energy_total"]) == [r[3] for r in rows]
    assert list(df["res_1"][:4]) == RESIDUES
    assert list(df["frame_id"][:4]) == ["5", "5", "5", "5"]
    meta = yaml.safe_load(conv.metadata_path.read_text(encoding="utf-8"))
    src = meta["provenance"]["sources"][0]
    assert src["blocks_found"] == ["TDC", "SDC", "BDC"]
    assert src["block_used"] == "TDC"
    assert src["blocks_unused"] == ["SDC", "BDC"]
    # The exact dec_verbose setting is never recorded as a value (formats 0/2 and 1/3 are identical).
    assert "dec_verbose_value" not in json.dumps(meta)
    summary = inspect_native_decomposition(fp).to_summary_dict()
    assert summary["blocks_found"] == ["TDC", "SDC", "BDC"] and summary["block_used"] == "TDC"
    assert summary["blocks_unused"] == ["SDC", "BDC"]


def test_pra04_tdc_only_and_sdc_bdc_files_give_identical_canonical_bytes(tmp_path: pathlib.Path) -> None:
    _, conv_a = _convert_synth(tmp_path, "a", with_sdc_bdc=False)
    _, conv_b = _convert_synth(tmp_path, "b", with_sdc_bdc=True)
    assert conv_a.canonical_csv_path.read_bytes() == conv_b.canonical_csv_path.read_bytes()
    # Rounding-like TDC offset: printed TDC is preserved; it is never rebuilt as SDC + BDC.
    fp_c, conv_c = _convert_synth(tmp_path, "c", with_sdc_bdc=True, tdc_shift=0.01)
    _, raw_rows = parse_native_decomposition(fp_c)
    df_c = pd.read_csv(conv_c.canonical_csv_path, dtype=str)
    assert list(df_c["energy_total"]) == [r[3] for r in raw_rows]
    assert df_c["energy_total"].iloc[0] != pd.read_csv(conv_a.canonical_csv_path, dtype=str)["energy_total"].iloc[0]


def test_pra04_cli_preview_json_reports_blocks(tmp_path: pathlib.Path) -> None:
    fp = _write_gmx_native(tmp_path / "dv1.csv", with_sdc_bdc=True)
    res = subprocess.run(
        [sys.executable, "-m", "decompstat_studio.cli", "import-native", "--input", str(fp), "--inspect-only", "--json"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr
    src = json.loads(res.stdout)["sources"][0]
    assert src["blocks_found"] == ["TDC", "SDC", "BDC"]
    assert src["block_used"] == "TDC"
    assert src["blocks_unused"] == ["SDC", "BDC"]


def test_pra04_existing_refusals_are_preserved() -> None:
    fdir = REPO_ROOT / "tests" / "fixtures" / "native_import"
    expected = {
        "real_zenodo20695206_FINAL_DECOMP_MMPBSA.dat": "AVERAGED_ONLY",
        "synthetic_amber_idecomp1_averaged_only.dat": "AVERAGED_ONLY",
        "synthetic_gmx_1.7_csv_format_summary.dat": "AVERAGED_ONLY",
        "synthetic_amber_idecomp3_pairwise_perframe.csv": "UNSUPPORTED_PAIRWISE",
        "synthetic_amber_verbose_SDC_BDC.csv": "UNSUPPORTED_SDC_BDC",
    }
    for name, code in expected.items():
        assert inspect_native_decomposition(fdir / name).error_code == code
    # AMBER TDC-only and gmx TDC-only remain accepted unchanged.
    assert inspect_native_decomposition(fdir / "synthetic_amber_idecomp1_perframe.csv").supported is True
    assert inspect_native_decomposition(fdir / "synthetic_gmx_1.7_perframe_icode.csv").supported is True



# ------------------------------------------------------------------ B. Input integrity
def _cut_after_lines(text: str, start_marker: str, keep_data_rows: int) -> str:
    idx = text.index(start_marker)
    head = text[:idx]
    rest = text[idx:].split("\r\n")
    kept = rest[: 2 + keep_data_rows]
    return head + "\r\n".join(kept) + "\r\n"


def test_integrity_truncated_at_frame_boundary_is_refused(tmp_path: pathlib.Path) -> None:
    full = _write_gmx_native(tmp_path / "full.csv", frames=[5, 7, 19, 23], with_sdc_bdc=False)
    text = full.read_bytes().decode("utf-8")
    idx = text.index("DELTAS:")
    rest = text[idx:].split("\r\n")
    # DELTAS + TDC marker + header + only two complete frames (earlier sections list all four)
    kept = rest[: 2 + 1 + 2 * len(RESIDUES)]
    cut = tmp_path / "cut.csv"
    cut.write_text(text[:idx] + "\r\n".join(kept) + "\r\n", encoding="utf-8")
    info = inspect_native_decomposition(cut)
    assert info.supported is False
    assert info.error_code == "INCOMPLETE_SECTION_COVERAGE"


def test_integrity_cut_after_complete_tdc_but_missing_sdc_bdc_is_refused(tmp_path: pathlib.Path) -> None:
    full = _write_gmx_native(tmp_path / "full.csv", frames=[5, 7], with_sdc_bdc=True)
    text = full.read_bytes().decode("utf-8")
    idx = text.index("DELTAS:")
    head = text[:idx]
    rest = text[idx:].split("\r\n")
    kept = rest[: 2 + 1 + 2 * len(RESIDUES)]
    cut = tmp_path / "cut_tdc_only_deltas.csv"
    cut.write_text(head + "\r\n".join(kept) + "\r\n", encoding="utf-8")
    info = inspect_native_decomposition(cut)
    assert info.supported is False
    assert info.error_code == "INCOMPLETE_BLOCK_COVERAGE"


def test_integrity_genuinely_short_internally_consistent_dataset_is_accepted(tmp_path: pathlib.Path) -> None:
    fp = _write_gmx_native(tmp_path / "short.csv", frames=[20, 44], with_sdc_bdc=True)
    info = inspect_native_decomposition(fp)
    assert info.supported is True
    assert info.n_frames == 2 and info.n_rows == 8 and info.has_frame_gaps is True


def test_integrity_inconsistent_sdc_bdc_blocks_are_refused(tmp_path: pathlib.Path) -> None:
    missing = _write_gmx_native(tmp_path / "missing_bdc.csv", with_sdc_bdc=True, deltas_kinds_override=["TDC", "SDC"])
    assert inspect_native_decomposition(missing).error_code == "INCOMPLETE_BLOCK_COVERAGE"
    shifted = _write_gmx_native(tmp_path / "shifted_sdc.csv", with_sdc_bdc=True, sdc_shift=1.5)
    assert inspect_native_decomposition(shifted).error_code == "INCONSISTENT_BLOCK_TOTALS"
    reordered = _write_gmx_native(
        tmp_path / "reordered.csv", with_sdc_bdc=True, deltas_kinds_override=["SDC", "TDC", "BDC"]
    )
    assert inspect_native_decomposition(reordered).supported is False


@pytest.mark.parametrize("overwrite", [False, True], ids=["default", "with_overwrite"])
def test_integrity_output_aliasing_input_is_refused_and_nothing_written(
    tmp_path: pathlib.Path, overwrite: bool
) -> None:
    src = tmp_path / "run1.csv"
    shutil.copy(_write_gmx_native(tmp_path / "orig.csv", with_sdc_bdc=True), src)
    before_bytes = src.read_bytes()
    before_mtime = src.stat().st_mtime_ns
    with pytest.raises(NativeImportError) as exc:
        convert_native_to_canonical(
            NativeSourceSpec(src, "SYS", "bound", "GB", "R1"),
            tmp_path,
            output_stem="run1",
            overwrite=overwrite,
        )
    assert exc.value.code == "OUTPUT_ALIASES_INPUT"
    assert src.read_bytes() == before_bytes and src.stat().st_mtime_ns == before_mtime
    assert not (tmp_path / "run1_metadata.yaml").exists()


def test_integrity_cli_overwrite_aliasing_input_is_refused(tmp_path: pathlib.Path) -> None:
    src = tmp_path / "run1.csv"
    shutil.copy(_write_gmx_native(tmp_path / "orig.csv", with_sdc_bdc=True), src)
    before = src.read_bytes()
    res = subprocess.run(
        [
            sys.executable, "-m", "decompstat_studio.cli", "import-native", "--input", str(src),
            "--system-id", "SYS", "--state-id", "bound", "--replica-id", "R1", "--method-id", "GB",
            "--out-dir", str(tmp_path), "--output-stem", "run1", "--overwrite", "--json",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 1
    assert json.loads(res.stdout)["error_code"] == "OUTPUT_ALIASES_INPUT"
    assert src.read_bytes() == before


def test_integrity_hardlink_and_symlink_aliases_are_refused(tmp_path: pathlib.Path) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    out_dir.mkdir()
    src = in_dir / "run1.csv"
    shutil.copy(_write_gmx_native(tmp_path / "orig.csv", with_sdc_bdc=True), src)
    before = src.read_bytes()
    hard = out_dir / "hard.csv"
    os.link(src, hard)
    with pytest.raises(NativeImportError) as exc_h:
        convert_native_to_canonical(
            NativeSourceSpec(src, "SYS", "bound", "GB", "R1"), out_dir, output_stem="hard", overwrite=True
        )
    assert exc_h.value.code == "OUTPUT_ALIASES_INPUT"
    assert src.read_bytes() == before
    link = out_dir / "link.csv"
    link.symlink_to(src)
    with pytest.raises(NativeImportError) as exc_s:
        convert_native_to_canonical(
            NativeSourceSpec(src, "SYS", "bound", "GB", "R1"), out_dir, output_stem="link", overwrite=True
        )
    assert exc_s.value.code == "OUTPUT_ALIASES_INPUT"
    assert src.read_bytes() == before
    sym_out = tmp_path / "sym_out"
    sym_out.symlink_to(in_dir, target_is_directory=True)
    with pytest.raises(NativeImportError) as exc_d:
        convert_native_to_canonical(
            NativeSourceSpec(src, "SYS", "bound", "GB", "R1"), sym_out, output_stem="run1", overwrite=True
        )
    assert exc_d.value.code == "OUTPUT_ALIASES_INPUT"
    assert src.read_bytes() == before



# ------------------------------------------------------------------ C. PRA-01 / PRA-02 paired 3D
def _demo_payload(res: dict):
    unc_df = pd.DataFrame(res["uncertainty_records"])
    rs_df = pd.DataFrame(res["rank_stability_records"])
    paired_df = pd.DataFrame(res["paired_records"])
    pdb_res = parse_pdb_ca_residues(load_pdb_text(str(DEMO_PDB)))
    entities = list(dict.fromkeys(unc_df["res_1"].astype(str)))
    ms = map_entities_to_pdb(entities, pdb_res)
    eligible = ms.colouring_eligible()
    pdb_by_key = {r.key: r for r in pdb_res}
    mapping_records = {}
    if not ms.mapping_table.empty:
        for rec in ms.mapping_table.to_dict(orient="records"):
            mapping_records[str(rec["entity_id"])] = rec
    widths = []
    if not paired_df.empty:
        sub = paired_df[paired_df["res_1"].astype(str).isin(set(eligible))]
        sub = sub if not sub.empty else paired_df
        widths = [float(hi) - float(lo) for lo, hi in zip(sub["ci_low"], sub["ci_high"])]
    max_ci = max(0.25, float(unc_df["ci_width"].max()))
    max_paired = max([0.25, *widths])
    rows, rdata = build_residue_3d_payload(
        unc_df,
        rs_df,
        paired_df,
        eligible=eligible,
        pdb_by_key=pdb_by_key,
        mapping_records=mapping_records,
        max_abs_e=max(0.5, float(unc_df["mean_energy"].abs().max())),
        max_abs_d=1.0,
        max_ci_w=max_ci,
        max_paired_ci_w=max_paired,
    )
    return rows, rdata, paired_df, eligible, max_paired


def test_pra01_paired_3d_uses_paired_interval_for_all_demo_residues() -> None:
    res = _demo_run(n_boot=60)
    rows, rdata, paired_df, eligible, max_paired = _demo_payload(res)
    assert len(paired_df) == 48 and len(rdata) == 48
    pmap = paired_df.set_index("entity_key")
    checked = 0
    wider = 0
    ratios = []
    for row in rows:
        if not row["pdb_key"]:
            continue
        rec = rdata[row["pdb_key"]]
        pair_row = pmap.loc[row["entity_key"]]
        expected_w = float(pair_row["ci_high"]) - float(pair_row["ci_low"])
        assert rec["paired_available"] is True
        assert rec["paired_ci_width"] == expected_w
        assert rec["paired_delta_energy"] == float(pair_row["mean_diff_target_minus_ref"])
        assert rec["paired_radius"] == radius_from_ci_width(expected_w, max_paired)
        # The paired thickness is NOT the primary interval scaled the primary way.
        assert rec["paired_ci_width"] != rec["ci_width"]
        if rec["paired_ci_width"] > rec["ci_width"]:
            wider += 1
        ratios.append(expected_w / float(row["ci_width"]))
        checked += 1
    assert checked == 48
    assert wider >= 24, "paired interval should be wider than the primary interval for many residues"
    assert float(np.median(ratios)) > 1.15


def test_pra02_missing_paired_and_topk_values_stay_missing() -> None:
    res = _demo_run(n_boot=40, target=None)
    assert res["paired_records"] == []
    unc_df = pd.DataFrame(res["uncertainty_records"])
    rs_df = pd.DataFrame(res["rank_stability_records"])
    empty_paired = pd.DataFrame()
    flat = build_flat_records(unc_df, rs_df, empty_paired)
    assert all(r["delta_e"] is None for r in flat)
    assert all(r["paired_ci_width"] is None for r in flat)
    # Missing top-k values (empty rank stability frame) stay None and are not drawn as 0.
    flat_nors = build_flat_records(unc_df, pd.DataFrame(), empty_paired)
    assert all(r["top_k_prob"] is None for r in flat_nors)
    rows, rdata, _, _, _ = _demo_payload(res)
    assert rdata and all(v["paired_available"] is False for v in rdata.values())
    assert all(v["paired_ci_width"] is None and v["delta_hex"] is None and v["paired_radius"] is None for v in rdata.values())
    assert all(r["delta_e"] is None for r in rows)
    # With no rank-stability records, top-k colouring is also marked unavailable.
    pdb_res = parse_pdb_ca_residues(load_pdb_text(str(DEMO_PDB)))
    entities = list(dict.fromkeys(unc_df["res_1"].astype(str)))
    ms = map_entities_to_pdb(entities, pdb_res)
    rows2, rdata2 = build_residue_3d_payload(
        unc_df,
        pd.DataFrame(),
        empty_paired,
        eligible=ms.colouring_eligible(),
        pdb_by_key={r.key: r for r in pdb_res},
        mapping_records={},
        max_abs_e=5.0,
        max_abs_d=1.0,
        max_ci_w=float(unc_df["ci_width"].max()),
        max_paired_ci_w=0.25,
    )
    assert rdata2 and all(v["top_k_prob"] is None and v["top_k_available"] is False for v in rdata2.values())
    assert all(r["top_k_prob"] is None for r in rows2)
    assert paired_interval_width(None) is None
    assert paired_interval_width({"ci_low": 1.0, "ci_high": 3.5}) == 2.5


def test_pra02_viewer_and_ui_handle_missing_paired_values_and_disable_mode() -> None:
    viewer_src = (REPO_ROOT / "src" / "decompstat_studio" / "ui" / "mol3d_viewer.py").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "src" / "decompstat_studio" / "ui" / "studio_app.py").read_text(encoding="utf-8")
    assert "!info.paired_available) continue" in viewer_src
    assert "info.top_k_prob === null || info.top_k_prob === undefined" in viewer_src
    assert "Paired comparison unavailable" in viewer_src
    assert "Paired ΔΔE" not in viewer_src and "Paired ΔΔE" not in app_src
    assert "Protocol difference in residue energy" in viewer_src
    assert "color_mode_note" in app_src
    assert "Paired 3D mode is unavailable for this run" in app_src
    assert 'if v != "paired_delta_energy"' in app_src



# ------------------------------------------------------------------ D. PRA-03 self-contained bundles
def test_pra03_native_bundle_replays_after_session_and_inputs_are_removed(tmp_path: pathlib.Path) -> None:
    native = _write_gmx_native(tmp_path / "native_input.csv", frames=[1, 3, 5, 7, 9, 11, 13, 15], with_sdc_bdc=True)
    session_dir = tmp_path / "session_tmp"
    conv = convert_native_to_canonical(
        NativeSourceSpec(native, "SYS", "bound", "GB", "R1"), session_dir, output_stem="canon"
    )
    res = run_analysis_sync(
        AnalysisRequest(
            data_path=str(conv.canonical_csv_path),
            meta_path=str(conv.metadata_path),
            system_id="SYS",
            state_id="bound",
            replica_id="R1",
            component="total",
            primary_method="GB",
            target_method="",
            top_k=3,
            n_boot=40,
            seed=42,
        )
    )
    info = export_reproducible_bundle(res, tmp_path / "exports", bundle_name="native_selfcontained")
    bdir = pathlib.Path(info["bundle_dir"])
    prov = json.loads((bdir / "provenance.json").read_text(encoding="utf-8"))
    assert prov["input_bundling"]["native_import"] is True and prov["input_bundling"]["bundled"] is True
    bundled = prov["bundled_inputs"]
    assert bundled["data"]["sha256"] == res["request"]["data_sha256"]
    assert bundled["metadata"]["sha256"] == res["request"]["meta_sha256"]
    assert (bdir / bundled["data"]["bundled_filename"]).is_file()
    assert (bdir / bundled["metadata"]["bundled_filename"]).is_file()
    assert prov["source_commit"] == res.get("source_commit", prov["source_commit"])  # commit provenance retained
    # Simulate session end and removal of all original/temporary inputs.
    shutil.rmtree(session_dir)
    native.unlink()
    assert not conv.canonical_csv_path.exists()
    ok, rep = verify_exported_bundle(bdir, replay=True)
    assert ok is True, rep
    assert rep["bundled_inputs_used"] is True
    assert rep["replay_executed"] is True
    assert rep["output_files_matched"] == rep["output_files_checked"]
    assert rep["replay_max_abs_diff"] and all(d == 0.0 for d in rep["replay_max_abs_diff"].values())


def test_pra03_bundled_input_tampering_is_detected(tmp_path: pathlib.Path) -> None:
    native = _write_gmx_native(tmp_path / "native_input.csv", frames=[1, 3, 5, 7, 9, 11], with_sdc_bdc=True)
    conv = convert_native_to_canonical(
        NativeSourceSpec(native, "SYS", "bound", "GB", "R1"), tmp_path / "canon", output_stem="canon"
    )
    res = run_analysis_sync(
        AnalysisRequest(
            data_path=str(conv.canonical_csv_path),
            meta_path=str(conv.metadata_path),
            system_id="SYS",
            state_id="bound",
            replica_id="R1",
            component="total",
            primary_method="GB",
            target_method="",
            top_k=3,
            n_boot=30,
            seed=42,
        )
    )
    info = export_reproducible_bundle(res, tmp_path / "exports", bundle_name="tamper")
    bdir = pathlib.Path(info["bundle_dir"])
    prov = json.loads((bdir / "provenance.json").read_text(encoding="utf-8"))
    data_file = bdir / prov["bundled_inputs"]["data"]["bundled_filename"]
    data_file.write_bytes(b"not a gzip stream")
    ok, rep = verify_exported_bundle(bdir)
    assert ok is False
    assert any("mismatch" in e.lower() or "gzip" in e.lower() for e in rep["errors"])


def test_pra03_canonical_bundle_plainly_requires_original_files(tmp_path: pathlib.Path) -> None:
    res = _demo_run(n_boot=25, target=None)
    info = export_reproducible_bundle(res, tmp_path / "exports", bundle_name="canonical_demo")
    bdir = pathlib.Path(info["bundle_dir"])
    prov = json.loads((bdir / "provenance.json").read_text(encoding="utf-8"))
    assert prov["input_bundling"]["native_import"] is False
    assert prov["input_bundling"]["bundled"] is False
    assert "keep the original input files" in prov["input_bundling"]["note"]
    ok, rep = verify_exported_bundle(bdir, replay=True)
    assert ok is False and "requires both --data and --meta" in " ".join(rep["errors"])
    ok2, rep2 = verify_exported_bundle(
        bdir, data_path=DEMO_CSV, meta_path=DEMO_META, replay=True
    )
    assert ok2 is True, rep2
    assert all(d == 0.0 for d in rep2["replay_max_abs_diff"].values())



# ------------------------------------------------------------------ E. PRA-07 rank-g warning
def _ar1(phi: float, n: int, mean: float, noise: float, rng: np.random.Generator) -> np.ndarray:
    out = np.empty(n)
    x = 0.0
    scale = noise * np.sqrt(max(1e-12, 1.0 - phi * phi))
    for i in range(n):
        x = phi * x + rng.normal(0.0, scale)
        out[i] = mean + x
    return out


def _rank_g_case(tmp_path: pathlib.Path, name: str, *, slow_hotspot: bool) -> dict:
    n_frames = 250
    rng = np.random.default_rng(20261225 if slow_hotspot else 20261226)
    series: dict[str, np.ndarray] = {}
    if slow_hotspot:
        series["R:A:HOT:1"] = _ar1(0.97, n_frames, -8.0, 0.6, rng)
        for i in range(2, 22):
            series[f"R:A:BG{i}:{i}"] = _ar1(0.0, n_frames, 0.0, 1.0, rng)
    else:
        for i in range(1, 21):
            series[f"R:A:RES{i}:{i}"] = _ar1(0.6, n_frames, -0.1 * i, 0.5, rng)
    rows = []
    for f in range(1, n_frames + 1):
        for r1, vals in series.items():
            rows.append(
                {
                    "sample_id": f"F{f:05d}",
                    "system_id": "RSYS",
                    "state_id": "bound",
                    "replica_id": "R1",
                    "method_id": "GB",
                    "frame_id": f,
                    "res_1": r1,
                    "res_2": DECOMP_PARTNER_ALL,
                    "component": "total",
                    "energy_unit": "kcal/mol",
                    "energy_total": float(vals[f - 1]),
                }
            )
    csv_p = tmp_path / f"{name}.csv"
    meta_p = tmp_path / f"{name}.yaml"
    pd.DataFrame(rows).to_csv(csv_p, index=False)
    meta_p.write_text(
        "schema_version: '0.1'\n"
        "energy_unit: kcal/mol\n"
        "sign_convention: negative_is_stabilizing\n"
        "snapshots_shared_across_methods: false\n"
        "snapshot_definition: synthetic AR(1) regression fixture for PRA-07\n",
        encoding="utf-8",
    )
    return run_analysis_sync(
        AnalysisRequest(
            data_path=str(csv_p),
            meta_path=str(meta_p),
            system_id="RSYS",
            state_id="bound",
            replica_id="R1",
            component="total",
            primary_method="GB",
            target_method="",
            top_k=3,
            n_boot=80,
            seed=42,
        )
    )


def test_pra07_slow_hotspot_warning_triggers_and_equal_case_does_not(tmp_path: pathlib.Path) -> None:
    slow = _rank_g_case(tmp_path, "slow_hotspot", slow_hotspot=True)
    diag = slow["rank_g_diagnostic"]
    assert diag["aggregate_g"] is not None and diag["aggregate_g"] > 0
    assert diag["flagged"], "constructed slow-hotspot case must flag the hotspot"
    assert any(f["res_1"] == "R:A:HOT:1" for f in diag["flagged"])
    assert any(f["entity_g"] >= 2.0 * diag["aggregate_g"] for f in diag["flagged"])
    assert "Rank-stability diagnostic" in diag["warning"]
    assert any("Rank-stability diagnostic" in w for w in slow["warnings"])
    assert "nominal" in diag["warning"].lower()
    equal = _rank_g_case(tmp_path, "equal_case", slow_hotspot=False)
    assert equal["rank_g_diagnostic"]["flagged"] == []
    assert equal["rank_g_diagnostic"]["warning"] == ""
    assert not any("Rank-stability diagnostic" in w for w in equal["warnings"])



# ------------------------------------------------------------------ PRA-05 / 06 / 14 / 18 / docs
def test_pra05_overlap_message_reports_true_snapshot_count() -> None:
    res = _demo_run(n_boot=40)
    paired_df = pd.DataFrame(res["paired_records"])
    msg = paired_overlap_summary(paired_df, res["paired_overlap"])
    assert msg == "80 shared snapshots, 48 residues (none dropped)"
    assert "3840" not in msg
    app_src = (REPO_ROOT / "src" / "decompstat_studio" / "ui" / "studio_app.py").read_text(encoding="utf-8")
    assert "common snapshots: `{ov}`" not in app_src
    assert "paired_overlap_summary(paired_df, ov)" in app_src


def test_pra06_rank_agreement_uses_common_pairs_field() -> None:
    res = _demo_run(n_boot=40)
    assert res["rank_agreement"] is not None and "n_common_pairs" in res["rank_agreement"]
    app_src = (REPO_ROOT / "src" / "decompstat_studio" / "ui" / "studio_app.py").read_text(encoding="utf-8")
    assert 'ra.get("n_common_pairs"' in app_src
    assert "Common residue pairs" in app_src


def test_pra14_and_pra18_wording_corrected() -> None:
    assert entity_label("R:A:ALA:1", DECOMP_PARTNER_ALL) == "R:A:ALA:1"
    assert entity_label("H:ASP189", "I:PPACK1") == "H:ASP189 :: I:PPACK1"
    paired_fig = plots.make_paired_forest_plot(
        pd.DataFrame(
            [
                {
                    "res_1": "A",
                    "res_2": "B",
                    "mean_diff_target_minus_ref": 0.5,
                    "ci_low": 0.1,
                    "ci_high": 0.9,
                    "ci_excludes_zero": True,
                    "g_backend": "x",
                    "n_eff": 10.0,
                    "block_length": 2,
                    "warning": "",
                }
            ]
        ),
        "GB2",
        "GB5",
    )
    assert "Protocol Difference in Residue Energy" in paired_fig.title.text
    assert "ΔΔE" not in paired_fig.title.text
    assert "Protocol difference" in paired_fig.xaxis[0].axis_label
    trace_fig = plots.make_trace_convergence_plot(
        {"step": [1, 2], "energy": [0.0, 1.0], "cum_mean": [0.0, 0.5]}, "A"
    )
    assert "Running Mean" in trace_fig.title.text and "Convergence" not in trace_fig.title.text
    empty_trace = plots.make_trace_convergence_plot(None, "A")
    assert "Convergence" not in empty_trace.title.text
    app_src = (REPO_ROOT / "src" / "decompstat_studio" / "ui" / "studio_app.py").read_text(encoding="utf-8")
    assert "ΔΔE" not in app_src
    assert "Trajectory Convergence" not in app_src
    assert "decompstat.ranking.rank_stability`)" not in app_src
    assert "StructureMapper —" not in app_src


def test_documentation_updates_for_v031() -> None:
    guide = (REPO_ROOT / "docs" / "USER_GUIDE.md").read_text(encoding="utf-8")
    for needle in (
        "Native-import quick-start",
        "--rewrite-output",
        "overwrites existing `FINAL_*` files",
        "Windows standalone installer",
        "Nominal rank intervals",
        "blocks_found",
        "verify /path/to/bundle --replay",
    ):
        assert needle in guide, f"missing doc text: {needle}"
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "0.3.1" in changelog
    assert __version__ == "0.3.1"
