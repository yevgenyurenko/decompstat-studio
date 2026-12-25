"""Spawn-isolated ComputeJobManager wrapping unmodified decompstat==1.0.1 with Guardrail #2 & #3."""
from __future__ import annotations

import math
import multiprocessing as mp
import pathlib
import queue
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
import psutil


@dataclass
class AnalysisRequest:
    data_path: str
    meta_path: str
    system_id: str
    state_id: str
    replica_id: str
    component: str
    primary_method: str
    target_method: str = ""  # Optional second method for paired comparison & rank agreement
    top_k: int = 10
    n_boot: int = 1000
    seed: int = 42


def _backend_naive_sem(values: Any) -> float:
    """Delegate naive SEM to unmodified ``decompstat.uncertainty.naive_sem`` (audit F-5).

    The backend returns NaN for n < 2; the Phase 2B Studio re-implementation returned 0.0 instead.
    """
    from decompstat.uncertainty import naive_sem as backend_naive_sem

    return float(backend_naive_sem(np.asarray(values, dtype=np.float64)))


def _coverage_warning_for_rank_agreement(df_slice: pd.DataFrame, sel_a: dict[str, str], sel_b: dict[str, str]) -> list[str]:
    """Mirror unmodified decompstat==1.0.1 CLI rank-agreement coverage warning exactly.

    Phase 2C (audit F-5): the CLI (``decompstat/cli.py::cmd_rank_agreement``) counts incomplete
    coverage only over **common** residue-pair entities.  The earlier Studio re-implementation
    counted all entities of each group and therefore warned in cases where the CLI did not.
    """
    from decompstat.compare import OBJECT_KEYS, filter_by_selector

    out_warnings: list[str] = []
    a = filter_by_selector(df_slice, sel_a)
    b = filter_by_selector(df_slice, sel_b)
    common_keys = a[OBJECT_KEYS].drop_duplicates().merge(
        b[OBJECT_KEYS].drop_duplicates(), on=OBJECT_KEYS, how="inner", validate="one_to_one"
    )
    for label, selected in (("group_a", a), ("group_b", b)):
        n_samples = int(selected["sample_id"].nunique())
        counts = (
            selected.groupby(OBJECT_KEYS)["sample_id"].nunique().rename("_samples_present").reset_index()
        )
        common_counts = common_keys.merge(counts, on=OBJECT_KEYS, how="left", validate="one_to_one")
        n_incomplete = int((common_counts["_samples_present"] < n_samples).sum())
        if n_incomplete:
            out_warnings.append(
                "WARNING: rank-agreement incomplete common-entity coverage "
                f"in {label}; {n_incomplete} of {len(common_keys)} common "
                f"entities have fewer than {n_samples} contributing samples. "
                "Rankings may be affected by unequal observation coverage."
            )
    return out_warnings


def _missing_temporal_mask(series: pd.Series) -> np.ndarray:
    """Return boolean mask of missing/blank entries in a temporal column (DSS-006)."""
    if pd.api.types.is_numeric_dtype(series):
        return series.isna().to_numpy(dtype=bool)
    return (series.isna() | (series.astype(str).str.strip() == "")).to_numpy(dtype=bool)


def _detect_constant_placeholder_time_ps(
    gdf: pd.DataFrame,
    sample_order: dict[str, int],
) -> float | None:
    """Return the constant placeholder value if ``time_ps`` is a complete, finite single constant
    across the group AND ``frame_id`` is complete, finite, and strictly monotonic along the
    analysed sample order for every entity.

    Phase 3A (audit M2) + DSS-006: constant placeholder ``time_ps`` (e.g. ``0.0``) is ignored
    only when every row carries that same finite constant AND ``frame_id`` provides a complete,
    strictly monotonic chronology. Partial missing/non-numeric values, partial duplicates,
    non-monotonic ``time_ps``, or missing/invalid ``frame_id`` remain strictly rejected.
    """
    if "time_ps" not in gdf.columns or "frame_id" not in gdf.columns:
        return None
    t_miss = _missing_temporal_mask(gdf["time_ps"])
    if t_miss.any():
        return None
    t_vals = pd.to_numeric(gdf["time_ps"], errors="coerce").to_numpy(dtype="float64")
    if t_vals.size < 2 or not np.isfinite(t_vals).all():
        return None
    uniq_t = np.unique(t_vals)
    if uniq_t.size != 1:
        return None

    f_miss = _missing_temporal_mask(gdf["frame_id"])
    if f_miss.any():
        return None
    f_vals = pd.to_numeric(gdf["frame_id"], errors="coerce").to_numpy(dtype="float64")
    if not np.isfinite(f_vals).all():
        return None

    work = gdf[["res_1", "res_2", "sample_id"]].copy()
    work["_order"] = work["sample_id"].astype(str).map(sample_order)
    work["_f"] = f_vals
    has_any_series = False
    for _key, idx in work.groupby(["res_1", "res_2"], sort=True, observed=True).groups.items():
        arr = work.loc[idx].sort_values("_order", kind="mergesort")["_f"].to_numpy(dtype="float64")
        if arr.size < 2:
            return None
        has_any_series = True
        if np.any(np.diff(arr) <= 0):
            return None
    return float(uniq_t[0]) if has_any_series else None


def analysed_temporal_order_violations(
    gdf: pd.DataFrame,
    sample_order: dict[str, int],
) -> tuple[list[str], int, dict[str, list[str]]]:
    """Validate temporal completeness and monotonicity along the *analysed* canonical sample order
    (audit R1 + Phase 3A M2 + DSS-006).

    ``decompstat==1.0.1`` orders every per-entity series by the first appearance of
    ``sample_id`` in the selected group.  In a frame-major file a single scrambled entity
    changes that canonical order for **every** entity, which silently invalidates the
    moving-block bootstrap CIs.  The loader's file-row check cannot see this, so this
    function inspects the exact series the analysis is about to use.

    Temporal-order policy (Phase 3A M2 + DSS-006):
    * Optional temporal columns (``frame_id``, ``time_ps``) that are omitted or entirely blank
      across the analysed group (e.g., native imports omitting ``time_ps``) are permitted.
    * Whenever ``frame_id`` is populated in the analysed group, every row must be a finite
      number and each entity series must be strictly monotonically increasing with no duplicates
      (non-consecutive increasing indices, such as gmx_MMPBSA stride frames, are valid).
    * Whenever ``time_ps`` is populated in the analysed group, every row must be a finite number
      and each entity series must be strictly monotonically increasing with no duplicates,
      **except** when ``time_ps`` is a complete single finite constant placeholder across the
      entire analysed group AND ``frame_id`` is complete and strictly monotonic for every entity.
    * Missing, blank, non-numeric, non-finite, duplicate, or non-monotonic entries in any
      populated temporal column are never silently discarded and cause the run to fail closed.

    Returns ``(affected_labels, total_entities, problems_by_label)``.
    """
    if gdf.empty or "sample_id" not in gdf.columns:
        return [], 0, {}
    ignore_placeholder_time = _detect_constant_placeholder_time_ps(gdf, sample_order) is not None
    temporal_cols: dict[str, tuple[pd.Series, pd.Series]] = {}
    for tcol in ("frame_id", "time_ps"):
        if tcol == "time_ps" and ignore_placeholder_time:
            continue
        if tcol in gdf.columns:
            raw_col = gdf[tcol]
            if not _missing_temporal_mask(raw_col).all():
                temporal_cols[tcol] = (raw_col, pd.to_numeric(raw_col, errors="coerce"))
    work = gdf[["res_1", "res_2", "sample_id"]].copy()
    work["_order"] = work["sample_id"].astype(str).map(sample_order)
    affected: list[str] = []
    problems_by_label: dict[str, list[str]] = {}
    total = 0
    for (r1, r2), idx in work.groupby(["res_1", "res_2"], sort=True, observed=True).groups.items():
        total += 1
        order = work.loc[idx].sort_values("_order", kind="mergesort").index
        problems: list[str] = []
        for tcol, (raw_col, num_col) in temporal_cols.items():
            s_raw = raw_col.loc[order]
            s_num = num_col.loc[order].to_numpy(dtype="float64")
            miss_mask = _missing_temporal_mask(s_raw)
            n_missing = int(miss_mask.sum())
            n_non_numeric = int(((~miss_mask) & (~np.isfinite(s_num))).sum())
            if n_missing:
                problems.append(f"{tcol}: {n_missing} missing value(s)")
            if n_non_numeric:
                problems.append(f"{tcol}: {n_non_numeric} non-numeric/non-finite value(s)")
            arr = s_num[np.isfinite(s_num)]
            if arr.size >= 2:
                diffs = np.diff(arr)
                n_non_mono = int((diffs < 0).sum())
                n_dup = int((diffs == 0).sum())
                if n_non_mono:
                    problems.append(f"{tcol}: {n_non_mono} non-monotonic step(s)")
                if n_dup:
                    problems.append(f"{tcol}: {n_dup} duplicate value(s)")
        if problems:
            label = f"{r1} :: {r2}"
            affected.append(label)
            problems_by_label[label] = problems
    return affected, total, problems_by_label


def run_analysis_sync(req: AnalysisRequest, emit_progress=None) -> dict[str, Any]:
    """Execute complete DecompStat statistical workflow using strictly unmodified decompstat==1.0.1."""
    t0 = time.perf_counter()
    pid = psutil.Process().pid

    def emit(stage: str, pct: int, message: str) -> None:
        if emit_progress is not None:
            emit_progress(stage, pct, message, pid, round(time.perf_counter() - t0, 3))

    emit("init", 5, f"Worker PID {pid} initializing decompstat==1.0.1...")

    import decompstat
    from decompstat.compare import block_bootstrap_mean, filter_by_selector, paired_comparison
    from decompstat.ranking import rank_agreement, rank_stability
    from decompstat.validate import validate_dataset

    from decompstat_studio.core.dataset_cache import DatasetCache, materialize_filtered_slice

    emit("load", 10, f"Loading & validating dataset with decompstat=={decompstat.__version__}")
    cache = DatasetCache(max_memory_mb=512.0)
    handle, _ = cache.load(req.data_path, req.meta_path)

    sel_primary: dict[str, str] = {
        "system_id": req.system_id,
        "state_id": req.state_id,
        "method_id": req.primary_method,
        "component": req.component,
    }
    if req.replica_id:
        sel_primary["replica_id"] = req.replica_id

    selectors = [sel_primary]
    sel_target: dict[str, str] | None = None
    if req.target_method and req.target_method != req.primary_method:
        sel_target = dict(sel_primary)
        sel_target["method_id"] = req.target_method
        selectors.append(sel_target)

    # Guardrail #2: Materialize ONLY the filtered group(s) to string/object before calling decompstat==1.0.1
    df_mat = materialize_filtered_slice(handle.df, selectors)
    meta = handle.metadata
    validate_dataset(df_mat, meta, require_snapshot_assertion=False)

    analysis_warnings: list[str] = list(handle.warnings)
    if req.n_boot < 1000:
        analysis_warnings.append(
            f"Low bootstrap replicate count (n_boot={req.n_boot} < 1000): 95% moving-block bootstrap CIs may have elevated Monte Carlo noise."
        )

    # 1. Single-group residue energy decomposition & autocorrelation-aware uncertainty (unmodified block_bootstrap_mean)
    emit("uncertainty", 28, f"Computing moving-block bootstrap uncertainty ({req.primary_method}, n_boot={req.n_boot})")
    gdf_primary = filter_by_selector(df_mat, sel_primary)
    if gdf_primary.empty:
        raise ValueError(f"No rows match primary selector: {sel_primary}")

    # Enforce single-replica safeguard cleanly
    if "replica_id" in gdf_primary.columns:
        reps = gdf_primary["replica_id"].dropna().astype(str).unique().tolist()
        if len(reps) > 1:
            raise ValueError(
                f"Multiple replica_id values ({reps}) in selection; select a single replica to prevent silent replica pooling."
            )

    from decompstat_studio.core.entity_keys import entity_key, entity_label

    # Canonical sample order (audit F-4): decompstat orders per-entity series by the
    # first-appearance order of sample_id in the selected group (compare.paired_comparison
    # uses ``a["sample_id"].drop_duplicates()``; ranking.rank_stability groups by sample_id
    # with sort=False).  The Studio applies the same order so each per-entity bootstrap CI
    # is computed on exactly the series the backend uses.
    sample_order = {
        str(sid): i for i, sid in enumerate(gdf_primary["sample_id"].drop_duplicates().tolist())
    }

    # Audit R1 (Phase 2E) + M2 (Phase 3A): validate the temporal order of the series actually analysed,
    # not only the file row order.  Constant placeholder time_ps is allowed with an explicit warning ONLY
    # when frame_id is complete and strictly monotonic; genuinely inconsistent ordering fails closed.
    placeholder_t = _detect_constant_placeholder_time_ps(gdf_primary, sample_order)
    if placeholder_t is not None:
        note = (
            f"Constant placeholder time_ps={placeholder_t:g} detected in analysed group while frame_id is "
            "strictly monotonic; temporal order was validated using frame_id and non-informative time_ps was ignored."
        )
        if not any("Constant placeholder time_ps" in w for w in analysis_warnings):
            analysis_warnings.append(note)
    order_affected, order_total, order_problems = analysed_temporal_order_violations(gdf_primary, sample_order)
    if order_affected:
        shown = order_affected[:25]
        extra = len(order_affected) - len(shown)
        examples = "; ".join(f"{lbl} ({', '.join(order_problems[lbl])})" for lbl in order_affected[:8])
        raise ValueError(
            "Temporal ordering is inconsistent along the analysed series: "
            f"{len(order_affected)} of {order_total} entities have non-monotonic or duplicate "
            "frame_id/time_ps in the backend's canonical sample order (first appearance of sample_id). "
            "Affected entities: "
            + ", ".join(shown)
            + (f" ... (+{extra} more)" if extra > 0 else "")
            + f". Examples: {examples}. A scrambled or interleaved input (for example one entity out "
            "of frame order in a frame-major file) shifts the canonical sample order for every entity "
            "and would make moving-block bootstrap uncertainties misleading. The run was refused; "
            "fix the temporal ordering of the dataset and re-run."
        )

    unc_rows: list[dict[str, Any]] = []
    trace_map: dict[str, dict[str, list[float]]] = {}
    per_entity_warning_counts: dict[str, int] = {}
    grouped = list(gdf_primary.groupby(["res_1", "res_2"], sort=True))
    for idx_ent, ((r1, r2), part) in enumerate(grouped):
        part = part.assign(
            _sample_order=part["sample_id"].astype(str).map(sample_order)
        ).sort_values("_sample_order", kind="mergesort")
        arr = part["energy_total"].to_numpy(dtype=np.float64)
        bres = block_bootstrap_mean(arr, n_boot=int(req.n_boot), ci=0.95, seed=int(req.seed))
        # Backend naive_sem (NaN for n < 2) - never re-implemented (audit F-5).
        naive_sem = _backend_naive_sem(arr)
        warning_code = str(getattr(bres, "warning", "") or "")
        g_backend = str(getattr(bres, "g_backend", "") or "")
        if warning_code:
            per_entity_warning_counts[warning_code] = per_entity_warning_counts.get(warning_code, 0) + 1
        ekey = entity_key(r1, r2)
        unc_rows.append(
            {
                "entity_key": ekey,
                "entity_label": entity_label(r1, r2),
                "res_1": str(r1),
                "res_2": str(r2),
                "n_samples": int(len(arr)),
                "mean_energy": float(bres.mean),
                "ci_low": float(bres.ci_low),
                "ci_high": float(bres.ci_high),
                "ci_width": float(bres.ci_high - bres.ci_low),
                "g": float(bres.g),
                "g_backend": g_backend,
                "n_eff": float(bres.n_eff),
                "block_length": int(bres.block_length),
                "naive_sem_comparison_only": naive_sem,
                "warning": warning_code,
            }
        )
        # Compact trajectory trace for Workspace 2 convergence plot (cap at 500 evenly spaced points for UI smoothness)
        if len(arr) <= 500:
            x_idx = list(range(1, len(arr) + 1))
            y_vals = [round(float(v), 5) for v in arr]
            cum = [round(float(v), 5) for v in np.cumsum(arr) / np.arange(1, len(arr) + 1)]
        else:
            take = np.linspace(0, len(arr) - 1, 500, dtype=int)
            full_cum = np.cumsum(arr) / np.arange(1, len(arr) + 1)
            x_idx = [int(i + 1) for i in take]
            y_vals = [round(float(arr[i]), 5) for i in take]
            cum = [round(float(full_cum[i]), 5) for i in take]
        trace_map[ekey] = {"step": x_idx, "energy": y_vals, "cum_mean": cum}

        if idx_ent % max(1, len(grouped) // 4) == 0 and idx_ent > 0:
            pct = 28 + int(22 * idx_ent / max(1, len(grouped)))
            emit("uncertainty", min(48, pct), f"Autocorrelation bootstrap {idx_ent}/{len(grouped)} entities...")

    if per_entity_warning_counts:
        analysis_warnings.append(
            "Per-entity block_bootstrap_mean diagnostics: "
            + "; ".join(
                f"`{code}` for {count} of {len(grouped)} entities"
                for code, count in sorted(per_entity_warning_counts.items())
            )
            + ". The same codes are stored in the `warning` column of residue_uncertainty.csv."
        )

    unc_df = pd.DataFrame(unc_rows).sort_values("mean_energy", ascending=True).reset_index(drop=True)

    # 2. Rank stability (unmodified decompstat.ranking.rank_stability)
    emit("rank_stability", 55, f"Running decompstat.ranking.rank_stability ({req.primary_method}, top_k={req.top_k})")
    rs_df = rank_stability(
        df_mat,
        meta,
        group=sel_primary,
        top_k=int(req.top_k),
        n_boot=int(req.n_boot),
        seed=int(req.seed),
    )
    rs_df = rs_df.assign(
        entity_key=[entity_key(a, b) for a, b in zip(rs_df["res_1"], rs_df["res_2"])],
        entity_label=[entity_label(a, b) for a, b in zip(rs_df["res_1"], rs_df["res_2"])],
    )

    # PRA-07 diagnostic (v0.3.1): the backend takes one block length from the per-snapshot mean
    # energy over all residues. If a top-k residue's own statistical inefficiency g is at least
    # twice the aggregate g used for rank resampling, its nominal rank interval can be too narrow.
    rank_g_diagnostic: dict[str, Any] = {
        "aggregate_g": None,
        "threshold_multiplier": 2.0,
        "top_k": int(req.top_k),
        "flagged": [],
        "warning": "",
    }
    if not rs_df.empty and "g" in rs_df.columns:
        aggregate_g = float(rs_df["g"].iloc[0])
        rank_g_diagnostic["aggregate_g"] = aggregate_g
        per_entity_g = {
            (str(r["res_1"]), str(r["res_2"])): float(r["g"]) for r in unc_rows
        }
        flagged: list[dict[str, Any]] = []
        if aggregate_g > 0:
            top_rs = rs_df[rs_df["point_rank"] <= int(req.top_k)]
            for _, r in top_rs.iterrows():
                key_pair = (str(r["res_1"]), str(r["res_2"]))
                ent_g = per_entity_g.get(key_pair)
                if ent_g is not None and math.isfinite(ent_g) and ent_g >= 2.0 * aggregate_g:
                    flagged.append(
                        {
                            "res_1": key_pair[0],
                            "res_2": key_pair[1],
                            "entity_g": ent_g,
                            "point_rank": int(r["point_rank"]),
                            "ratio_to_aggregate_g": ent_g / aggregate_g,
                        }
                    )
        if flagged:
            flagged.sort(key=lambda d: d["ratio_to_aggregate_g"], reverse=True)
            examples = ", ".join(
                f"{d['res_1']} (g={d['entity_g']:.2f}, rank g={aggregate_g:.2f})" for d in flagged[:5]
            )
            warn_txt = (
                f"Rank-stability diagnostic: {len(flagged)} top-{req.top_k} residue(s) have a per-residue "
                f"statistical inefficiency g at least twice the aggregate g={aggregate_g:.2f} used for rank "
                f"resampling (>= {2.0 * aggregate_g:.2f}); examples: {examples}. Nominal 95% rank intervals for "
                "these residues may be substantially too narrow because the shared block length underestimates "
                "their autocorrelation; the intervals are nominal bootstrap quantiles, not calibrated coverage."
            )
            rank_g_diagnostic["flagged"] = flagged
            rank_g_diagnostic["warning"] = warn_txt
            analysis_warnings.append(warn_txt)

    # 3. Optional Paired Protocol Comparison & Rank Agreement when target_method is selected
    paired_records: list[dict[str, Any]] = []
    paired_overlap: dict[str, int] = {}
    paired_error: str | None = None
    rank_agreement_res: dict[str, Any] | None = None
    scatter_records: list[dict[str, Any]] = []

    if sel_target is not None:
        emit("paired", 75, f"Running decompstat.compare.paired_comparison ({req.target_method} - {req.primary_method})")
        if not meta.snapshots_shared_across_methods:
            paired_error = (
                "Paired comparison blocked by DecompStat safeguard: metadata declares snapshots_shared_across_methods=false."
            )
            analysis_warnings.append(paired_error)
        else:
            try:
                comp_df, overlap = paired_comparison(
                    df_mat,
                    meta,
                    ref=sel_primary,
                    target=sel_target,
                    n_boot=int(req.n_boot),
                    seed=int(req.seed),
                )
                paired_records = comp_df.to_dict(orient="records")
                paired_overlap = {str(k): int(v) for k, v in overlap.items()}
                for _rec in paired_records:
                    _rec["entity_key"] = entity_key(_rec["res_1"], _rec["res_2"])
                    _rec["entity_label"] = entity_label(_rec["res_1"], _rec["res_2"])
                analysis_warnings.append(
                    "Paired comparison reports nominal 95% moving-block bootstrap CIs without multiple-testing correction."
                )
            except Exception as exc:
                paired_error = f"{type(exc).__name__}: {exc}"
                analysis_warnings.append(f"Paired comparison unavailable: {paired_error}")

        emit("rank_agreement", 90, f"Running decompstat.ranking.rank_agreement ({req.primary_method} vs {req.target_method})")
        try:
            ra = rank_agreement(df_mat, meta, group_a=sel_primary, group_b=sel_target, top_k=int(req.top_k))
            rank_agreement_res = {str(k): (float(v) if isinstance(v, (np.floating, float)) else (int(v) if isinstance(v, (np.integer, int)) else v)) for k, v in ra.items()}
            analysis_warnings.extend(_coverage_warning_for_rank_agreement(df_mat, sel_primary, sel_target))
            analysis_warnings.append(
                "Rank-agreement Spearman p-value assumes independent entity pairs (treat descriptively when residue-pair energies share snapshots)."
            )
            # Build scatter comparison table (Method A vs Method B means on common entities)
            gdf_b = filter_by_selector(df_mat, sel_target)
            ma = gdf_primary.groupby(["res_1", "res_2"], sort=True)["energy_total"].mean().rename("mean_a")
            mb = gdf_b.groupby(["res_1", "res_2"], sort=True)["energy_total"].mean().rename("mean_b")
            joined = pd.concat([ma, mb], axis=1, join="inner").reset_index()
            scatter_records = [
                {
                    "entity_key": entity_key(r["res_1"], r["res_2"]),
                    "entity_label": entity_label(r["res_1"], r["res_2"]),
                    "res_1": str(r["res_1"]),
                    "res_2": str(r["res_2"]),
                    "mean_a": round(float(r["mean_a"]), 5),
                    "mean_b": round(float(r["mean_b"]), 5),
                    "diff_b_minus_a": round(float(r["mean_b"] - r["mean_a"]), 5),
                }
                for _, r in joined.iterrows()
            ]
        except Exception as exc:
            analysis_warnings.append(f"Rank agreement unavailable: {type(exc).__name__}: {exc}")

    elapsed = round(time.perf_counter() - t0, 3)
    emit("done", 100, f"Completed cleanly in {elapsed:.2f}s (decompstat=={decompstat.__version__})")

    return {
        "decompstat_version": decompstat.__version__,
        "elapsed_s": elapsed,
        "pid": pid,
        "request": {
            "data_basename": pathlib.Path(req.data_path).name,
            "meta_basename": pathlib.Path(req.meta_path).name,
            "data_path": str(req.data_path),
            "meta_path": str(req.meta_path),
            "data_sha256": handle.data_sha256,
            "meta_sha256": handle.meta_sha256,
            "system_id": req.system_id,
            "state_id": req.state_id,
            "replica_id": req.replica_id,
            "component": req.component,
            "primary_method": req.primary_method,
            "target_method": req.target_method,
            "top_k": int(req.top_k),
            "n_boot": int(req.n_boot),
            "seed": int(req.seed),
            "energy_unit": meta.energy_unit,
            "sign_convention": meta.sign_convention,
        },
        "warnings": analysis_warnings,
        "native_import_provenance": handle.native_import_provenance,
        "uncertainty_records": unc_df.to_dict(orient="records"),
        "rank_stability_records": rs_df.to_dict(orient="records"),
        "paired_records": paired_records,
        "paired_overlap": paired_overlap,
        "paired_error": paired_error,
        "rank_agreement": rank_agreement_res,
        "scatter_records": scatter_records,
        "trace_map": trace_map,
        "rank_g_diagnostic": rank_g_diagnostic,
    }


def _spawn_entry(req_dict: dict[str, Any], out_q: mp.Queue, run_id: int = 0) -> None:
    req = AnalysisRequest(**req_dict)

    def emit(stage: str, pct: int, message: str, pid: int, elapsed_s: float) -> None:
        rss_mb = round(psutil.Process(pid).memory_info().rss / (1024 * 1024), 1)
        out_q.put(
            {
                "type": "progress",
                "stage": stage,
                "pct": pct,
                "message": message,
                "pid": pid,
                "elapsed_s": elapsed_s,
                "rss_mb": rss_mb,
            }
        )

    try:
        res = run_analysis_sync(req, emit_progress=emit)
        # Phase 2E (audit B1): explicit run identity travels with the result payload.
        res["run_id"] = int(run_id)
        out_q.put({"type": "result", "run_id": int(run_id), "payload": res})
    except Exception as exc:
        out_q.put(
            {
                "type": "error",
                "run_id": int(run_id),
                "error": f"{type(exc).__name__}: {exc}",
                "pid": psutil.Process().pid,
            }
        )


@dataclass
class JobState:
    status: str = "idle"  # idle | running | completed | cancelled | error
    pct: int = 0
    message: str = "Ready"
    worker_pid: int | None = None
    elapsed_s: float = 0.0
    worker_rss_mb: float = 0.0
    cancel_latency_ms: float | None = None
    surviving_children: int = 0
    worker_exit_code: int | None = None


class ComputeJobManager:
    """Spawn-isolated background worker manager implementing Guardrail #3 (3.0s Windows join + session reaper)."""

    def __init__(self) -> None:
        self._ctx = mp.get_context("spawn")
        self._proc: mp.Process | None = None
        self._queue: mp.Queue | None = None
        self._start_t: float = 0.0
        self.state = JobState()
        self.last_result: dict[str, Any] | None = None
        # Phase 2E (audit B1): monotonically increasing identity of the latest started run.
        self.run_id: int = 0
        self.last_result_run_id: int | None = None

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    def start(self, req: AnalysisRequest) -> int:
        if self.is_running:
            self.cancel()
        self.last_result = None
        self.last_result_run_id = None
        self.run_id += 1
        run_id = self.run_id
        self._queue = self._ctx.Queue()
        self._start_t = time.perf_counter()
        self._proc = self._ctx.Process(
            target=_spawn_entry,
            args=(req.__dict__, self._queue, run_id),
            daemon=False,
        )
        self._proc.start()
        self.state = JobState(
            status="running",
            pct=3,
            message=f"Spawned worker PID {self._proc.pid}",
            worker_pid=int(self._proc.pid),
            elapsed_s=0.0,
            worker_rss_mb=0.0,
        )
        return int(self._proc.pid)

    def _handle_message(self, msg: dict[str, Any]) -> bool:
        """Apply one worker message.  Returns True when the job reached a terminal state."""
        mtype = msg.get("type")
        if mtype == "progress":
            # Never let a late progress message downgrade a terminal state.
            if self.state.status != "running":
                return False
            self.state = JobState(
                status="running",
                pct=int(msg.get("pct", self.state.pct)),
                message=str(msg.get("message", "")),
                worker_pid=msg.get("pid", self.state.worker_pid),
                elapsed_s=float(msg.get("elapsed_s", 0.0)),
                worker_rss_mb=float(msg.get("rss_mb", 0.0)),
            )
            return False
        if mtype == "result":
            self.last_result = msg["payload"]
            if isinstance(self.last_result, dict) and "run_id" not in self.last_result:
                self.last_result["run_id"] = int(msg.get("run_id", self.run_id))
            self.last_result_run_id = int(msg.get("run_id", self.run_id))
            self.state = JobState(
                status="completed",
                pct=100,
                message=f"Completed in {self.last_result['elapsed_s']:.2f}s (decompstat=={self.last_result['decompstat_version']})",
                worker_pid=self.last_result.get("pid"),
                elapsed_s=float(self.last_result["elapsed_s"]),
                worker_rss_mb=0.0,
            )
            return True
        if mtype == "error":
            self.state = JobState(
                status="error",
                pct=self.state.pct,
                message=f"Error: {msg.get('error')}",
                worker_pid=msg.get("pid"),
                elapsed_s=round(time.perf_counter() - self._start_t, 3),
                worker_rss_mb=0.0,
            )
            return True
        return False

    def _drain_queue(self, *, grace_s: float = 0.0) -> bool:
        """Drain queued worker messages (never discarding them silently).

        Phase 2C (audit F-6): the Phase 2B ``_cleanup_finished`` drained and discarded the
        queue, so a result/error that arrived between the drain loop and the liveness check
        could be lost.  Messages are now always applied through :meth:`_handle_message`.
        """
        if self._queue is None:
            return False
        terminal = False
        if grace_s > 0.0:
            try:
                terminal = self._handle_message(self._queue.get(timeout=grace_s))
            except queue.Empty:
                return False
        while not terminal:
            try:
                msg = self._queue.get_nowait()
            except queue.Empty:
                break
            except Exception:
                break
            terminal = self._handle_message(msg)
        return terminal

    def poll(self) -> JobState:
        terminal = self._drain_queue()
        if terminal:
            # A result/error arrived: join the worker immediately (Guardrail #3).
            self._cleanup_finished(join_timeout_s=3.0)
            return self.state
        if self._proc is not None and not self._proc.is_alive() and self.state.status == "running":
            # The worker exited.  Give the queue a short grace period to flush its final
            # message (result or error) before declaring an abnormal termination.
            terminal = self._drain_queue(grace_s=0.25)
            if not terminal and self.state.status == "running":
                exit_code = self._proc.exitcode
                self.state = JobState(
                    status="error",
                    pct=self.state.pct,
                    message=(
                        "Worker process terminated unexpectedly "
                        f"(exit code {exit_code}) before reporting a result. "
                        "The analysis is incomplete; re-run after checking available memory."
                    ),
                    worker_pid=self.state.worker_pid or (int(self._proc.pid) if self._proc.pid else None),
                    elapsed_s=round(time.perf_counter() - self._start_t, 3) if self._start_t else 0.0,
                    worker_rss_mb=0.0,
                    worker_exit_code=exit_code,
                )
                terminal = True
        if self._proc is not None and not self._proc.is_alive():
            self._cleanup_finished(join_timeout_s=3.0)
        return self.state

    def cancel(self) -> JobState:
        t0 = time.perf_counter()
        pid = self._proc.pid if self._proc is not None else None
        proc_create_time: float | None = None
        tracked: list[psutil.Process] = []
        if self._proc is not None and self._proc.is_alive():
            try:
                p = psutil.Process(self._proc.pid)
                proc_create_time = p.create_time()
                children = p.children(recursive=True)
                tracked = [*children, p]
                for c in children:
                    try:
                        c.terminate()
                    except psutil.NoSuchProcess:
                        pass
                self._proc.terminate()
                self._proc.join(timeout=1.5)
                if self._proc.is_alive():
                    self._proc.kill()
                    self._proc.join(timeout=1.0)
                _gone, alive = psutil.wait_procs(tracked, timeout=0.5)
                for proc_obj in alive:
                    try:
                        proc_obj.kill()
                    except psutil.NoSuchProcess:
                        pass
                if alive:
                    psutil.wait_procs(alive, timeout=1.0)
            except psutil.NoSuchProcess:
                pass
        self._cleanup_finished(join_timeout_s=1.0)

        # Verify zero surviving worker/child processes, tolerating brief Windows NT kernel
        # process-table teardown (bounded 0.5 s) while guarding against PID reuse via create_time.
        surviving_pids: set[int] = set()
        deadline = time.perf_counter() + 0.5
        while True:
            surviving_pids.clear()
            for proc_obj in tracked:
                try:
                    if proc_obj.is_running() and proc_obj.status() != psutil.STATUS_ZOMBIE:
                        surviving_pids.add(proc_obj.pid)
                except psutil.NoSuchProcess:
                    pass
            if pid is not None and pid not in surviving_pids and psutil.pid_exists(pid):
                try:
                    p_chk = psutil.Process(pid)
                    same_proc = proc_create_time is None or abs(p_chk.create_time() - proc_create_time) < 1.0
                    if same_proc and p_chk.status() != psutil.STATUS_ZOMBIE:
                        surviving_pids.add(pid)
                except psutil.NoSuchProcess:
                    pass
            if not surviving_pids or time.perf_counter() >= deadline:
                break
            time.sleep(0.05)
        surviving = len(surviving_pids)

        cancel_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self.state = JobState(
            status="cancelled",
            pct=0,
            message=f"Cancelled worker PID {pid} in {cancel_ms:.1f} ms (surviving_children={surviving})",
            worker_pid=pid,
            elapsed_s=round(time.perf_counter() - self._start_t, 3) if self._start_t else 0.0,
            worker_rss_mb=0.0,
            cancel_latency_ms=cancel_ms,
            surviving_children=surviving,
        )
        return self.state

    def shutdown(self) -> None:
        """Session-destroy hook (Guardrail #3): reap any live worker when user closes browser tab."""
        if self.is_running:
            self.cancel()
        else:
            self._cleanup_finished(join_timeout_s=1.0)

    def _cleanup_finished(self, *, join_timeout_s: float = 3.0) -> None:
        if self._proc is not None:
            try:
                self._proc.join(timeout=join_timeout_s)
                if self._proc.is_alive():
                    self._proc.terminate()
                    self._proc.join(timeout=1.0)
                if self._proc.is_alive():
                    self._proc.kill()
                    self._proc.join(timeout=0.5)
                self._proc.close()
            except Exception:
                pass
            self._proc = None
        if self._queue is not None:
            # Apply (never silently discard) any message that is still queued, then close.
            try:
                self._drain_queue()
            except Exception:
                pass
            try:
                self._queue.close()
                self._queue.join_thread()
            except Exception:
                pass
            self._queue = None
