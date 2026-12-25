"""Pure builders for the 3D viewer payload and flat residue table (v0.3.1 PRA-01 / PRA-02).

Extracted from ``ui/studio_app.py`` so that the exact numerical contract of the 3D modes is
unit-testable without a browser session:

- paired mode uses the *paired* 95% interval width (``ci_high - ci_low`` from paired_comparison)
  and a separate scale (``paired_radius`` / ``paired_ci_width``), never the primary interval;
- missing paired values or top-k probabilities stay missing (``None``), never 0.0.
"""
from __future__ import annotations

import math
from typing import Any

import pandas as pd

from decompstat_studio.core.entity_keys import entity_key, entity_label
from decompstat_studio.core.structure_mapper import energy_to_hex, uncertainty_to_hex


def _finite(value: Any) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def radius_from_ci_width(width: float | None, max_width: float) -> float | None:
    """Deterministic CI-width -> cartoon thickness mapping shared by Python and the 3D viewer."""
    if not _finite(width) or not _finite(max_width) or float(max_width) <= 0:
        return None
    return round(0.32 + 0.82 * min(1.0, float(width) / float(max_width)), 3)


def _paired_maps(paired_df: pd.DataFrame) -> tuple[dict[str, dict[str, Any]], str]:
    if paired_df is None or paired_df.empty or "entity_key" not in paired_df.columns:
        return {}, "mean_diff"
    diff_col = "mean_diff_target_minus_ref" if "mean_diff_target_minus_ref" in paired_df.columns else "mean_diff"
    return paired_df.set_index("entity_key").to_dict(orient="index"), diff_col


def paired_interval_width(record: dict[str, Any] | None) -> float | None:
    """Return the paired interval width ``ci_high - ci_low`` (exact), or None when the record is missing."""
    if not record:
        return None
    low = record.get("ci_low")
    high = record.get("ci_high")
    if not (_finite(low) and _finite(high)):
        return None
    return float(high) - float(low)


def build_flat_records(unc_df: pd.DataFrame, rs_df: pd.DataFrame, paired_df: pd.DataFrame) -> list[dict[str, Any]]:
    """Flat residue table rows; missing top-k / paired values are returned as None (never 0.0)."""
    rs_map = (
        rs_df.set_index("entity_key").to_dict(orient="index")
        if (rs_df is not None and not rs_df.empty and "entity_key" in rs_df.columns)
        else {}
    )
    paired_map, diff_col = _paired_maps(paired_df)
    rows_out: list[dict[str, Any]] = []
    for _, row in unc_df.iterrows():
        ekey = str(row.get("entity_key") or entity_key(row["res_1"], row["res_2"]))
        rs_rec = rs_map.get(ekey)
        top_k_val = rs_rec.get("top_k_probability") if rs_rec else None
        p_rec = paired_map.get(ekey)
        diff_val = p_rec.get(diff_col) if p_rec else None
        rows_out.append(
            {
                "entity_key": ekey,
                "entity_label": str(row.get("entity_label") or entity_label(row["res_1"], row["res_2"])),
                "res_1": str(row["res_1"]),
                "res_2": str(row["res_2"]),
                "pdb_key": "",
                "pdb_chain": "",
                "pdb_resseq": None,
                "pdb_icode": "",
                "pdb_resname": "",
                "classification": "not_mapped",
                "mean_energy": round(float(row["mean_energy"]), 4),
                "ci_width": round(float(row["ci_width"]), 4),
                "top_k_prob": round(float(top_k_val), 3) if _finite(top_k_val) else None,
                "delta_e": round(float(diff_val), 4) if _finite(diff_val) else None,
                "paired_ci_width": paired_interval_width(p_rec),
                "n_eff": round(float(row["n_eff"]), 1),
                "g_backend": str(row.get("g_backend", "") or ""),
                "warning": str(row.get("warning", "") or ""),
            }
        )
    return rows_out


def paired_overlap_summary(paired_df: pd.DataFrame, overlap: dict[str, Any] | None) -> str:
    """Human-readable paired-overlap summary (v0.3.1 PRA-05).

    The backend ``overlap`` dict counts ``sample_id x residue-pair`` keys (not snapshots), so the
    message reports the true number of shared snapshots explicitly: e.g.
    ``80 shared snapshots, 48 residues, 0 dropped pairs``.
    """
    ov = overlap or {}
    n_entities = int(len(paired_df)) if paired_df is not None else 0
    if paired_df is not None and not paired_df.empty and "n_samples_used" in paired_df.columns:
        n_snapshots = int(paired_df["n_samples_used"].max())
    else:
        n_snapshots = 0
    dropped_a = int(ov.get("n_dropped_from_a", 0) or 0)
    dropped_b = int(ov.get("n_dropped_from_b", 0) or 0)
    dropped = dropped_a + dropped_b
    dropped_txt = "none dropped" if dropped == 0 else f"dropped pairs: ref={dropped_a}, target={dropped_b}"
    return f"{n_snapshots} shared snapshots, {n_entities} residues ({dropped_txt})"


def build_residue_3d_payload(
    unc_df: pd.DataFrame,
    rs_df: pd.DataFrame,
    paired_df: pd.DataFrame,
    *,
    eligible: dict[str, str],
    pdb_by_key: dict[str, Any],
    mapping_records: dict[str, dict[str, Any]],
    max_abs_e: float,
    max_abs_d: float,
    max_ci_w: float,
    max_paired_ci_w: float,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build the summary rows and per-PDB-key 3D payload for the 3D viewer.

    PRA-01: each paired residue's thickness comes from ``paired_radius``, scaled from the paired
    interval width ``ci_high - ci_low`` (``max_paired_ci_w``), and scale metadata report
    ``paired_ci_max``. PRA-02: residues without a paired (or top-k) result carry ``None`` values
    and ``paired_available=False`` so that the viewer leaves them in the "no data" style.
    """
    rs_map = (
        rs_df.set_index("entity_key").to_dict(orient="index")
        if (rs_df is not None and not rs_df.empty and "entity_key" in rs_df.columns)
        else {}
    )
    paired_map, diff_col = _paired_maps(paired_df)
    residue_data: dict[str, Any] = {}
    summary_rows: list[dict[str, Any]] = []
    for _, row in unc_df.iterrows():
        ent = str(row["res_1"])
        ekey = str(row.get("entity_key") or entity_key(row["res_1"], row["res_2"]))
        elabel = str(row.get("entity_label") or entity_label(row["res_1"], row["res_2"]))
        mean_e = float(row["mean_energy"])
        ci_w = float(row["ci_width"])
        n_eff = float(row["n_eff"])
        rs_rec = rs_map.get(ekey)
        top_k_raw = rs_rec.get("top_k_probability") if rs_rec else None
        top_k_available = _finite(top_k_raw)
        top_k_p = float(top_k_raw) if top_k_available else None
        p_rec = paired_map.get(ekey)
        raw_diff = p_rec.get(diff_col) if p_rec else None
        paired_delta = float(raw_diff) if _finite(raw_diff) else None
        paired_w = paired_interval_width(p_rec)
        paired_available = paired_delta is not None and paired_w is not None
        warn_code = str(row.get("warning", "") or "")
        g_backend = str(row.get("g_backend", "") or "")
        pdb_key = eligible.get(ent, "")
        mrec = mapping_records.get(ent, {})
        classification = str(mrec.get("classification", "unmatched"))
        base_row: dict[str, Any] = {
            "entity_label": elabel,
            "pdb_key": "",
            "classification": classification if pdb_key else f"{classification} (not coloured)",
            "mean_energy": round(mean_e, 4),
            "ci_width": round(ci_w, 4),
            "top_k_prob": round(top_k_p, 3) if top_k_p is not None else None,
            "delta_e": round(paired_delta, 4) if paired_delta is not None else None,
            "paired_ci_width": paired_w,
            "n_eff": round(n_eff, 1),
            "g_backend": g_backend,
            "warning": warn_code,
            "res_1": ent,
            "res_2": str(row["res_2"]),
            "pdb_chain": "",
            "pdb_resseq": None,
            "pdb_icode": "",
            "pdb_resname": "",
            "entity_key": ekey,
        }
        if pdb_key and pdb_key in pdb_by_key:
            pr = pdb_by_key[pdb_key]
            radius = radius_from_ci_width(ci_w, max_ci_w)
            paired_radius = radius_from_ci_width(paired_w, max_paired_ci_w) if paired_w is not None else None
            residue_data[pdb_key] = {
                "chain": pr.chain,
                "resseq": pr.resseq,
                "icode": pr.icode,
                "resname": pr.resname,
                "entity_id": ent,
                "entity_label": elabel,
                "mean_energy": round(mean_e, 4),
                "delta_energy": round(paired_delta, 4) if paired_delta is not None else None,
                "paired_delta_energy": paired_delta,
                "paired_available": bool(paired_available),
                "ci_width": round(ci_w, 4),
                "paired_ci_width": paired_w,
                "top_k_prob": round(top_k_p, 4) if top_k_p is not None else None,
                "top_k_available": bool(top_k_available),
                "n_eff": round(n_eff, 2),
                "warning": warn_code,
                "g_backend": g_backend,
                "color_hex": energy_to_hex(mean_e, vmax=max_abs_e),
                "delta_hex": energy_to_hex(paired_delta, vmax=max_abs_d) if paired_delta is not None else None,
                "uncertainty_hex": uncertainty_to_hex(ci_w, max_w=max_ci_w),
                "radius": radius if radius is not None else 0.48,
                "paired_radius": paired_radius,
            }
            base_row.update(
                {
                    "pdb_key": pdb_key,
                    "pdb_chain": pr.chain,
                    "pdb_resseq": pr.resseq,
                    "pdb_icode": pr.icode,
                    "pdb_resname": pr.resname,
                }
            )
        summary_rows.append(base_row)
    return summary_rows, residue_data
