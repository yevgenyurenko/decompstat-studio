"""100% offline interactive Bokeh scientific plots with colorblind-safe Okabe-Ito palettes."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from bokeh.layouts import row
from bokeh.models import ColumnDataSource, HoverTool, Span, Title
from bokeh.plotting import figure

OKABE_BLUE = "#0072B2"
OKABE_VERMILION = "#D55E00"
OKABE_GREEN = "#009E73"
SLATE_MUTED = "#94A3B8"
SLATE_DARK = "#0F172A"

NOMINAL_CI_NOTE = (
    "Nominal 95% moving-block bootstrap intervals, no multiple-testing correction; "
    "block-bootstrap intervals only partially account for temporal autocorrelation."
)


def _entity_axis(df: pd.DataFrame) -> list[str]:
    """Unique per-(res_1, res_2) axis labels (audit F-2: never collapse to res_1 alone)."""
    if "entity_label" in df.columns:
        return df["entity_label"].astype(str).tolist()
    if "res_2" in df.columns:
        return [f"{r1} :: {r2}" for r1, r2 in zip(df["res_1"], df["res_2"])]
    return df["res_1"].astype(str).tolist()


def _with_axis(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["_axis"] = _entity_axis(out)
    return out


def make_empty_plot(title: str, height: int = 360) -> figure:
    p = figure(title=title, height=height, sizing_mode="stretch_width", toolbar_location=None)
    p.xaxis.visible = False
    p.yaxis.visible = False
    p.grid.visible = False
    return p


def make_uncertainty_bar_plot(unc_df: pd.DataFrame, energy_unit: str = "kcal/mol", top_n: int = 24) -> figure:
    """Mean residue energy + nominal 95% moving-block bootstrap CI whiskers (autocorrelation-aware)."""
    if unc_df.empty:
        return make_empty_plot("Residue Energy Decomposition & 95% Moving-Block Bootstrap CI")

    df = _with_axis(unc_df)
    df["abs_e"] = df["mean_energy"].abs()
    df = df.sort_values("abs_e", ascending=False).head(top_n).sort_values("mean_energy", ascending=False).reset_index(drop=True)
    df["color"] = np.where(df["mean_energy"] < 0, OKABE_BLUE, OKABE_VERMILION)
    if "naive_sem_comparison_only" in df.columns:
        df["naive_low"] = df["mean_energy"] - 1.96 * df["naive_sem_comparison_only"]
        df["naive_high"] = df["mean_energy"] + 1.96 * df["naive_sem_comparison_only"]
    else:
        df["naive_low"] = df["mean_energy"]
        df["naive_high"] = df["mean_energy"]
    if "warning" not in df.columns:
        df["warning"] = ""
    df["warning"] = df["warning"].fillna("").astype(str)

    entities = df["_axis"].tolist()
    src = ColumnDataSource(df)

    p = figure(
        y_range=entities,
        title=f"Top-{len(df)} Entities: Mean Energy & Nominal 95% Moving-Block Bootstrap CI ({energy_unit})",
        x_axis_label=f"Mean Energy ({energy_unit}; negative = stabilizing)",
        height=max(380, 22 * len(df) + 100),
        sizing_mode="stretch_width",
        tools="pan,wheel_zoom,box_zoom,reset,save",
    )
    p.add_layout(Span(location=0.0, dimension="height", line_color="#64748B", line_dash="dashed", line_width=1.2))
    # Subtle bar for mean energy
    p.hbar(y="_axis", right="mean_energy", height=0.55, color="color", alpha=0.22, source=src)
    # Thick autocorrelation-aware 95% moving-block bootstrap CI whisker
    p.segment(x0="ci_low", y0="_axis", x1="ci_high", y1="_axis", line_color="color", line_width=2.8, source=src, legend_label="95% Block-Bootstrap CI")
    # Thin dark inner tick showing naive ±1.96*SEM for comparison only
    p.segment(x0="naive_low", y0="_axis", x1="naive_high", y1="_axis", line_color=SLATE_DARK, line_width=1.2, line_dash="dotted", source=src, legend_label="±1.96 Naive SEM (comparison only)")
    pts = p.scatter(x="mean_energy", y="_axis", size=7, color="color", line_color="#ffffff", line_width=1, source=src)
    flagged = df[df["warning"].str.len() > 0]
    if not flagged.empty:
        p.scatter(
            x="ci_high",
            y="_axis",
            size=11,
            marker="diamond",
            color=OKABE_VERMILION,
            source=ColumnDataSource(flagged),
            legend_label="Backend warning (see tooltip / CSV `warning`)",
        )

    p.add_tools(
        HoverTool(
            renderers=[pts],
            tooltips=[
                ("Entity (res_1 :: res_2)", "@_axis"),
                ("res_1", "@res_1"),
                ("res_2", "@res_2"),
                ("Mean", "@mean_energy{0.000}"),
                ("95% Block CI", "[@ci_low{0.000}, @ci_high{0.000}]"),
                ("CI Width", "@ci_width{0.000}"),
                ("g (ineff., per-entity)", "@g{0.00}"),
                ("g_backend", "@g_backend"),
                ("N_eff (per-entity)", "@n_eff{0.0}"),
                ("Block len", "@block_length"),
                ("Naive SEM (comp. only)", "@naive_sem_comparison_only{0.000}"),
                ("Backend warning", "@warning"),
            ],
        )
    )
    p.add_layout(Title(text=NOMINAL_CI_NOTE, text_font_style="italic", text_font_size="9pt"), "below")
    p.legend.location = "bottom_right"
    p.legend.click_policy = "hide"
    p.grid.grid_line_alpha = 0.35
    return p


def make_trace_convergence_plot(trace_data: dict[str, list[float]] | None, entity_id: str, energy_unit: str = "kcal/mol") -> figure:
    """Interactive trajectory energy trace + cumulative running mean (no convergence verdict)."""
    if not trace_data or not trace_data.get("step"):
        return make_empty_plot("Select a residue to view its energy trace", height=280)

    src = ColumnDataSource(trace_data)
    p = figure(
        title=f"Trajectory Energy & Running Mean — {entity_id}",
        x_axis_label="Snapshot Index (chronological order)",
        y_axis_label=f"Energy ({energy_unit})",
        height=290,
        sizing_mode="stretch_width",
        tools="pan,wheel_zoom,box_zoom,reset,save",
    )
    p.line("step", "energy", source=src, color=SLATE_MUTED, line_width=1.1, alpha=0.65, legend_label="Snapshot E(t)")
    cum = p.line("step", "cum_mean", source=src, color=OKABE_BLUE, line_width=2.6, legend_label="Running Mean")
    p.add_tools(
        HoverTool(
            renderers=[cum],
            tooltips=[("Step", "@step"), ("Snapshot E", "@energy{0.000}"), ("Running Mean", "@cum_mean{0.000}")],
        )
    )
    p.legend.location = "top_right"
    p.grid.grid_line_alpha = 0.35
    return p


def make_paired_forest_plot(
    paired_df: pd.DataFrame,
    ref_method: str,
    target_method: str,
    energy_unit: str = "kcal/mol",
    top_n: int = 24,
) -> figure:
    """Forest plot of the paired protocol difference in residue energy (target - ref) with nominal 95% CIs."""
    if paired_df.empty:
        return make_empty_plot("Protocol difference in residue energy: select a second protocol to compare")

    df = _with_axis(paired_df)
    diff_col = "mean_diff_target_minus_ref" if "mean_diff_target_minus_ref" in df.columns else "mean_diff"
    df["abs_d"] = df[diff_col].abs()
    df = df.sort_values("abs_d", ascending=False).head(top_n).sort_values(diff_col, ascending=False).reset_index(drop=True)

    excl = df["ci_excludes_zero"].astype(bool) if "ci_excludes_zero" in df.columns else ((df["ci_low"] > 0) | (df["ci_high"] < 0))
    colors = []
    for is_sig, val in zip(excl, df[diff_col]):
        if not is_sig:
            colors.append(SLATE_MUTED)
        elif val < 0:
            colors.append(OKABE_BLUE)
        else:
            colors.append(OKABE_VERMILION)
    df["color"] = colors
    df["diff_val"] = df[diff_col]
    src = ColumnDataSource(df)

    p = figure(
        y_range=df["_axis"].tolist(),
        title=f"Protocol Difference in Residue Energy ({target_method} − {ref_method}): Top-{len(df)} Shifts with Nominal 95% Block-Bootstrap CI",
        x_axis_label=f"Protocol difference = {target_method} − {ref_method} ({energy_unit})",
        height=max(380, 22 * len(df) + 100),
        sizing_mode="stretch_width",
        tools="pan,wheel_zoom,box_zoom,reset,save",
    )
    p.add_layout(Span(location=0.0, dimension="height", line_color=SLATE_DARK, line_dash="dashed", line_width=1.4))
    p.segment(x0="ci_low", y0="_axis", x1="ci_high", y1="_axis", line_color="color", line_width=2.6, source=src)
    pts = p.scatter(x="diff_val", y="_axis", size=8, color="color", line_color="#ffffff", line_width=1, source=src)

    p.add_tools(
        HoverTool(
            renderers=[pts],
            tooltips=[
                ("Entity (res_1 :: res_2)", "@_axis"),
                ("Protocol difference (Target−Ref)", "@diff_val{0.000}"),
                ("95% CI", "[@ci_low{0.000}, @ci_high{0.000}]"),
                ("CI Excludes 0 (nominal, unadjusted)", "@ci_excludes_zero"),
                ("g_backend", "@g_backend"),
                ("N_eff (per-entity, paired series)", "@n_eff{0.0}"),
                ("Block Len", "@block_length"),
                ("Backend warning", "@warning"),
            ],
        )
    )
    p.add_layout(
        Title(
            text="Colour = nominal CI excludes 0 (unadjusted for multiplicity); not a significance claim.",
            text_font_style="italic",
            text_font_size="9pt",
        ),
        "below",
    )
    p.grid.grid_line_alpha = 0.35
    return p


def make_rank_stability_plot(rs_df: pd.DataFrame, top_k: int = 10, top_n: int = 22):
    """Side-by-side Hotspot Rank CI whiskers and Top-k inclusion probability bars."""
    if rs_df.empty:
        return make_empty_plot("Rank Stability Plot")

    df = _with_axis(rs_df).sort_values(["point_rank", "mean_energy"], ascending=[True, True]).head(top_n).iloc[::-1].reset_index(drop=True)
    entities = df["_axis"].tolist()
    df["bar_color"] = np.where(df["top_k_probability"] >= 0.8, OKABE_GREEN, np.where(df["top_k_probability"] >= 0.4, OKABE_BLUE, SLATE_MUTED))
    src = ColumnDataSource(df)
    h = max(380, 22 * len(df) + 100)

    p1 = figure(
        y_range=entities,
        title="Hotspot Rank Uncertainty (Nominal 95% Rank CI)",
        x_axis_label="Rank (1 = most stabilizing)",
        height=h,
        sizing_mode="stretch_width",
        tools="pan,wheel_zoom,reset,save",
    )
    p1.add_layout(Span(location=float(top_k) + 0.5, dimension="height", line_color=OKABE_VERMILION, line_dash="dashed", line_width=1.4))
    p1.segment(x0="rank_ci_low", y0="_axis", x1="rank_ci_high", y1="_axis", line_color=OKABE_BLUE, line_width=2.6, source=src, legend_label="95% Rank CI")
    pts = p1.scatter(x="point_rank", y="_axis", size=7, color=SLATE_DARK, source=src, legend_label="Point Rank")
    p1.scatter(x="median_rank", y="_axis", size=7, marker="diamond", color=OKABE_VERMILION, source=src, legend_label="Median Rank")
    p1.add_tools(
        HoverTool(
            renderers=[pts],
            tooltips=[
                ("Entity (res_1 :: res_2)", "@_axis"),
                ("Mean Energy", "@mean_energy{0.000}"),
                ("Point Rank", "@point_rank{0.0}"),
                ("Median Rank", "@median_rank{0.0}"),
                ("95% Rank CI", "[@rank_ci_low{0.0}, @rank_ci_high{0.0}]"),
                (f"Top-{top_k} Prob", "@top_k_probability{0.000}"),
                ("N_eff (per-snapshot-mean, rank stability)", "@n_eff{0.0}"),
                ("g_backend", "@g_backend"),
            ],
        )
    )
    p1.add_layout(
        Title(text="Rank CIs are nominal bootstrap quantiles, not calibrated coverage probabilities; g / N_eff here refer to the per-snapshot-mean series used for rank resampling.",
              text_font_style="italic", text_font_size="9pt"),
        "below",
    )
    p1.legend.location = "bottom_right"
    p1.grid.grid_line_alpha = 0.35

    p2 = figure(
        y_range=entities,
        x_range=(0, 1.05),
        title=f"Top-{top_k} Inclusion Probability",
        x_axis_label="Bootstrap Probability",
        height=h,
        sizing_mode="stretch_width",
        tools="reset,save",
    )
    bars = p2.hbar(y="_axis", right="top_k_probability", height=0.6, color="bar_color", alpha=0.88, source=src)
    p2.yaxis.visible = False
    p2.add_tools(HoverTool(renderers=[bars], tooltips=[("Entity (res_1 :: res_2)", "@_axis"), (f"Top-{top_k} Prob", "@top_k_probability{0.000}")]))
    p2.grid.grid_line_alpha = 0.35
    return row(p1, p2, sizing_mode="stretch_width")


def make_rank_agreement_scatter(
    scatter_df: pd.DataFrame,
    method_a: str,
    method_b: str,
    ra_dict: dict[str, Any] | None,
    energy_unit: str = "kcal/mol",
) -> figure:
    """Cross-protocol scatter of mean residue energies with y=x reference line."""
    if scatter_df.empty:
        return make_empty_plot("Cross-Protocol Rank Agreement Scatter (Select a second method)", height=360)

    scatter_plot_df = _with_axis(scatter_df)
    src = ColumnDataSource(scatter_plot_df)
    vmin = float(min(scatter_plot_df["mean_a"].min(), scatter_plot_df["mean_b"].min())) - 0.5
    vmax = float(max(scatter_plot_df["mean_a"].max(), scatter_plot_df["mean_b"].max())) + 0.5

    rho = ra_dict.get("spearman_rho") if ra_dict else None
    jac = ra_dict.get("top_k_jaccard") if ra_dict else None
    rho_valid = rho is not None and np.isfinite(float(rho))
    jac_valid = jac is not None and np.isfinite(float(jac))
    subtitle = ""
    if rho_valid and jac_valid:
        subtitle = f" | Spearman ρ = {float(rho):.3f}, Top-k Jaccard = {float(jac):.3f}"
    elif jac_valid:
        subtitle = f" | Spearman ρ = N/A (constant ranking), Top-k Jaccard = {float(jac):.3f}"
    elif rho_valid:
        subtitle = f" | Spearman ρ = {float(rho):.3f}"

    p = figure(
        title=f"Cross-Protocol Energy Agreement: {method_a} vs {method_b}{subtitle}",
        x_axis_label=f"{method_a} Mean Energy ({energy_unit})",
        y_axis_label=f"{method_b} Mean Energy ({energy_unit})",
        height=390,
        sizing_mode="stretch_width",
        tools="pan,wheel_zoom,box_zoom,reset,save",
    )
    p.line([vmin, vmax], [vmin, vmax], line_color="#64748B", line_dash="dashed", line_width=1.3, legend_label="y = x")
    pts = p.scatter("mean_a", "mean_b", source=src, size=8, color=OKABE_BLUE, alpha=0.85, line_color="#ffffff")
    p.add_tools(
        HoverTool(
            renderers=[pts],
            tooltips=[
                ("Entity (res_1 :: res_2)", "@_axis"),
                (f"{method_a}", "@mean_a{0.000}"),
                (f"{method_b}", "@mean_b{0.000}"),
                ("Diff (B - A)", "@diff_b_minus_a{0.000}"),
            ],
        )
    )
    p.legend.location = "top_left"
    p.grid.grid_line_alpha = 0.35
    return p
