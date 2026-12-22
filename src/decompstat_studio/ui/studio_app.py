"""DecompStat Studio v0.3.0rc10 — Polished Panel FastListTemplate Scientific Workbench."""
from __future__ import annotations

import pathlib
from typing import Any

import numpy as np
import pandas as pd
import panel as pn
import psutil
from panel.io.resources import CDN_DIST as _PANEL_CDN_DIST
from panel.theme.fast import Fast as _FastDesign

from decompstat_studio import __version__ as STUDIO_VERSION
from decompstat_studio.core.compute_manager import AnalysisRequest, ComputeJobManager
from decompstat_studio.core.dataset_cache import (
    DatasetCache,
    ValidatedDatasetHandle,
    build_conservative_metadata_template,
    sha256_file,
)
from decompstat_studio.core.entity_keys import entity_key, entity_label, has_unique_res_1
from decompstat_studio.core.exporters import export_reproducible_bundle
from decompstat_studio.core.native_import import (
    NativeImportError,
    NativeSourceSpec,
    assemble_native_comparison,
    inspect_native_decomposition,
)
from decompstat_studio.core.resources import default_exports_dir, resolve_demo_files
from decompstat_studio.core.run_identity import result_matches_current_inputs, should_populate_result
from decompstat_studio.core.security import (
    MAX_BROWSER_UPLOAD_BYTES,
    SessionTempManager,
    validate_safe_local_path,
)
from decompstat_studio.core.structure_mapper import (
    PDBResidue,
    energy_to_hex,
    load_pdb_text,
    map_entities_to_pdb,
    parse_pdb_ca_residues,
    uncertainty_to_hex,
)
from decompstat_studio.ui.mol3d_viewer import Mol3DViewer
from decompstat_studio.ui.plots import (
    make_empty_plot,
    make_paired_forest_plot,
    make_rank_agreement_scatter,
    make_rank_stability_plot,
    make_trace_convergence_plot,
    make_uncertainty_bar_plot,
)

# Strictly local assets only — zero external CDN
pn.extension("tabulator", sizing_mode="stretch_width")


class _OfflineFastDesign(_FastDesign):
    """Fast design with all bundled resources except the remote Open Sans stylesheet."""

    _resources = {
        **_FastDesign._resources,
        "font": {},
        "js_modules": {
            **_FastDesign._resources["js_modules"],
            "fast-design": f"{_PANEL_CDN_DIST}bundled/fast/js/fast_design.js",
        },
    }


DEFAULT_EXPORTS_DIR = default_exports_dir()

# Ensure all 6 workspace tabs remain visible/discoverable without horizontal clipping at 1280x720..1920x1080
_TABS_STYLESHEET = """
.bk-header {
  flex-wrap: wrap !important;
  row-gap: 4px;
  column-gap: 2px;
  overflow: visible !important;
}
.bk-headers-wrapper {
  overflow: visible !important;
}
.bk-headers {
  flex-wrap: wrap !important;
  row-gap: 4px;
  white-space: normal !important;
}
.bk-tab {
  padding: 6px 10px !important;
  font-size: 13px !important;
  white-space: nowrap !important;
}
"""

# Shared bounded LRU dataset cache across sessions (Guardrail #2: <= 512 MB default for 16 GB workstations)
_GLOBAL_CACHE = DatasetCache(max_memory_mb=512.0, max_uncompressed_mb=512.0)


def create_studio_app(
    *,
    cache_mb: float = 512.0,
    auto_load_demo: bool = True,
    allowed_roots: list[pathlib.Path] | None = None,
) -> pn.template.FastListTemplate:
    _GLOBAL_CACHE.max_memory_mb = float(cache_mb)
    mgr = ComputeJobManager()
    temp_mgr = SessionTempManager(max_upload_bytes=MAX_BROWSER_UPLOAD_BYTES)

    def _on_session_cleanup(_ctx) -> None:
        mgr.shutdown()
        temp_mgr.cleanup()

    # Guardrail #3 + Checklist #5: Reap active child workers and delete temp uploads on session end
    pn.state.on_session_destroyed(_on_session_cleanup)

    demo_csv, demo_meta, demo_pdb = resolve_demo_files()
    effective_read_roots: list[pathlib.Path] | None = None
    if allowed_roots:
        effective_read_roots = list(allowed_roots) + [demo_csv.parent]

    state: dict[str, Any] = {
        "handle": None,
        "pdb_text": "",
        "pdb_residues": [],
        "pdb_name": "",
        "pdb_sha256": "",
        "result": None,
        "result_dataset_sha256": "",
        "result_meta_sha256": "",
        # Phase 2E (audit B1): explicit run ownership of the displayed result.
        "accepted_run_id": None,
        "displayed_run_id": None,
        "summary_df": pd.DataFrame(),
        "key_to_row": {},
        "sync_busy": False,
        "heartbeat": 0,
        "temp_mgr": temp_mgr,
        "mapping_summary": None,
        "mapping_gate_allowed": False,
        "mapping_gate_reason": "",
        "scale_info": {},
        "trace_labels": {},
        "last_error_message": "",
        "native_preview_seq": 0,
    }

    # --- SIDEBAR: Step 1 (Data & Structure) ---
    demo_btn = pn.widgets.Button(name="Load Demo (Thrombin 1PPB + PDB)", button_type="primary", sizing_mode="stretch_width")
    data_path_input = pn.widgets.TextInput(
        name="Dataset (.csv / .csv.gz; supports >20 MiB local files)",
        placeholder="Path to canonical DecompStat CSV or CSV.GZ",
        value=str(demo_csv) if demo_csv.exists() else "",
    )
    meta_path_input = pn.widgets.TextInput(
        name="Metadata Sidecar (.yaml / .json)",
        placeholder="Path to DecompStat metadata YAML/JSON",
        value=str(demo_meta) if demo_meta.exists() else "",
    )
    pdb_path_input = pn.widgets.TextInput(
        name="Structure (.pdb, optional)",
        placeholder="Path to local PDB file for 3D viewer",
        value=str(demo_pdb) if demo_pdb.exists() else "",
    )
    load_paths_btn = pn.widgets.Button(name="Load Local Files", button_type="success", sizing_mode="stretch_width")
    upload_csv = pn.widgets.FileInput(accept=".csv,.gz", name="Or Upload CSV/GZ (<= 20 MiB)", sizing_mode="stretch_width")
    upload_meta = pn.widgets.FileInput(accept=".yaml,.yml,.json", name="Or Upload Metadata (<= 1 MiB)", sizing_mode="stretch_width")
    upload_pdb = pn.widgets.FileInput(accept=".pdb", name="Or Upload PDB (<= 20 MiB)", sizing_mode="stretch_width")
    tpl_btn = pn.widgets.Button(name="Show Metadata Template", button_type="light", sizing_mode="stretch_width")

    # --- SIDEBAR: Step 2 (Analysis Parameters) ---
    sys_sel = pn.widgets.Select(name="System", options=[])
    state_sel = pn.widgets.Select(name="State", options=[])
    rep_sel = pn.widgets.Select(name="Replica (Single-Replica Safeguard)", options=[])
    comp_sel = pn.widgets.Select(name="Component", options=[])
    meth_a_sel = pn.widgets.Select(name="Primary Protocol (method_id, Ref)", options=[])
    meth_b_sel = pn.widgets.Select(name="Compare Protocol (Target, Optional)", options=["(None)"])
    top_k_input = pn.widgets.IntInput(name="Top-k Hotspots", value=10, start=2, end=100)
    n_boot_input = pn.widgets.IntInput(name="Bootstrap Replicates (n_boot)", value=1000, start=200, end=25000, step=200)
    seed_input = pn.widgets.IntInput(name="Random Seed", value=42, start=0, end=9999999)

    run_btn = pn.widgets.Button(name="Run DecompStat Analysis", button_type="primary", sizing_mode="stretch_width")
    cancel_btn = pn.widgets.Button(name="Cancel Analysis", button_type="danger", disabled=True, sizing_mode="stretch_width")
    progress_bar = pn.indicators.Progress(name="Analysis Progress", value=0, max=100, bar_color="primary", sizing_mode="stretch_width")
    job_status_md = pn.pane.Markdown(
        "**Status:** `idle` | **UI Heartbeat:** `0`",
        styles={"background": "#f1f5f9", "padding": "8px 10px", "border-radius": "6px", "font-size": "12px"},
    )
    mem_badge_md = pn.pane.Markdown(
        "**Memory:** Initializing...",
        styles={"background": "#ecfeff", "border": "1px solid #a5f3fc", "padding": "6px 10px", "border-radius": "6px", "font-size": "11.5px"},
    )

    # --- MAIN WORKSPACE PANES ---
    # Tab 1: Data & Inventory
    data_banner = pn.pane.Alert("Load a dataset from the sidebar (or click **Load Demo**) to begin.", alert_type="info")
    warnings_panel = pn.pane.Markdown("#### Scientific Safeguards & Warnings\n*No warnings yet.*")
    inv_table = pn.widgets.Tabulator(pd.DataFrame(), disabled=True, show_index=False, height=200, layout="fit_data_stretch")
    raw_table = pn.widgets.Tabulator(
        pd.DataFrame(),
        pagination="remote",
        page_size=50,
        disabled=True,
        show_index=False,
        height=360,
        layout="fit_data_stretch",
    )
    template_box = pn.pane.Markdown("", visible=False)

    # Native AMBER MMPBSA.py / gmx_MMPBSA Per-Frame Import panel (Phase 3B/3D, inside existing Tab 1)
    native_path_1_input = pn.widgets.TextInput(
        name="Protocol 1 Native File (-deo CSV; >20 MiB local path)",
        placeholder="Path to AMBER MMPBSA.py or gmx_MMPBSA FINAL_DECOMP_MMPBSA.csv",
        sizing_mode="stretch_width",
        min_width=240,
    )
    native_upload_1 = pn.widgets.FileInput(
        accept=".csv,.dat,.txt,.gz", name="Upload Protocol 1 (<= 20 MiB)", width=240
    )
    native_path_2_input = pn.widgets.TextInput(
        name="Protocol 2 Native File (Optional; 2-protocol comparison)",
        placeholder="Optional second -deo per-frame CSV for cross-protocol comparison",
        sizing_mode="stretch_width",
        min_width=240,
    )
    native_upload_2 = pn.widgets.FileInput(
        accept=".csv,.dat,.txt,.gz", name="Upload Protocol 2 (<= 20 MiB)", width=240
    )
    native_preview_btn = pn.widgets.Button(name="Detect & Preview Native File(s)", button_type="primary", width=250)
    native_preview_badge = pn.pane.Markdown(
        "",
        visible=False,
        styles={
            "padding": "6px 10px",
            "border-radius": "6px",
            "font-size": "12.5px",
            "font-weight": "600",
            "margin": "0px",
        },
    )
    native_preview_alert = pn.pane.Alert("", alert_type="info", visible=False)
    native_preview_md = pn.pane.Markdown("", visible=False)
    native_preview_box = pn.Column(
        native_preview_alert,
        native_preview_md,
        visible=False,
        css_classes=["decompstat-native-preview-box"],
        sizing_mode="stretch_width",
        styles={
            "background": "#f8fafc",
            "border-left": "4px solid #0072B2",
            "border-radius": "6px",
            "padding": "8px 12px",
            "margin-top": "6px",
        },
    )
    native_preview_scroll = pn.pane.HTML("", height=0, width=0, margin=0)

    native_sys_input = pn.widgets.TextInput(
        name="System ID *",
        placeholder="e.g. COX2_DICLO (never inferred from filename)",
        sizing_mode="stretch_width",
        min_width=210,
    )
    native_state_input = pn.widgets.TextInput(
        name="State ID *",
        placeholder="e.g. bound_complex",
        sizing_mode="stretch_width",
        min_width=210,
    )
    native_meth1_input = pn.widgets.TextInput(
        name="Protocol 1 ID (method_id) *",
        placeholder="e.g. GB2",
        sizing_mode="stretch_width",
        min_width=210,
    )
    native_rep1_input = pn.widgets.TextInput(
        name="Protocol 1 Replica ID *",
        placeholder="e.g. R1 (1 file = 1 replica)",
        sizing_mode="stretch_width",
        min_width=210,
    )
    native_meth2_input = pn.widgets.TextInput(
        name="Protocol 2 ID (method_id)",
        placeholder="e.g. GB5 (required if Protocol 2 provided)",
        sizing_mode="stretch_width",
        min_width=210,
    )
    native_rep2_input = pn.widgets.TextInput(
        name="Protocol 2 Replica ID",
        placeholder="Blank = same as Protocol 1 Replica",
        sizing_mode="stretch_width",
        min_width=210,
    )
    native_shared_snaps_chk = pn.widgets.Checkbox(
        name=(
            "Explicitly confirm identical shared trajectory snapshots across Protocol 1 & Protocol 2 "
            "(sets snapshots_shared_across_methods=true; leave unchecked unless snapshots truly correspond)"
        ),
        value=False,
        sizing_mode="stretch_width",
    )
    native_save_dir_input = pn.widgets.TextInput(
        name="Persistent Output Directory (Optional; blank = session temp)",
        placeholder="Leave blank for temporary session storage, or enter a local folder to keep canonical files",
        sizing_mode="stretch_width",
    )
    native_convert_btn = pn.widgets.Button(name="Convert & Load Native Dataset(s)", button_type="success", width=260)
    native_status_alert = pn.pane.Alert("", alert_type="info", visible=False)

    native_import_card = pn.Card(
        pn.pane.Markdown(
            "Direct import of per-frame total per-residue binding `DELTAS` (`idecomp=1/2`, `dec_verbose=0`, `-deo FINAL_DECOMP_MMPBSA.csv`) "
            "from **AMBER `MMPBSA.py`** (with `Location`) or **`gmx_MMPBSA`** (total decomposition contribution, `TDC`).  \n"
            "*Refused fail-closed:* averaged-only `.dat` summaries, pairwise (`idecomp=3/4`), sidechain/backbone (`SDC`/`BDC`) blocks, "
            "multi-block/mutant files, and non-binding runs. Native imports keep 3D colouring disabled by default (tables, statistics, and exports remain active)."
        ),
        pn.Row(native_path_1_input, native_upload_1, styles={"gap": "12px"}),
        pn.Row(native_path_2_input, native_upload_2, styles={"gap": "12px"}),
        pn.Row(native_preview_btn, native_preview_badge, align="center", styles={"gap": "12px", "flex-wrap": "wrap"}),
        native_preview_box,
        native_preview_scroll,
        pn.layout.Divider(),
        pn.pane.Markdown(
            "#### Confirm Explicit Scientific Metadata (Never Inferred from Filenames)\n"
            "*Required (`*`): **System ID** (complex), **State ID** (condition), **Protocol ID** (stored in canonical `method_id`, e.g. `GB2`, `GB5`, `PB`), "
            "and **Replica ID** (independent MD run; 1 file = 1 replica).*"
        ),
        pn.Row(native_sys_input, native_state_input, css_classes=["decompstat-native-meta-row"], styles={"gap": "14px"}),
        pn.Row(native_meth1_input, native_rep1_input, css_classes=["decompstat-native-meta-row"], styles={"gap": "14px"}),
        pn.Row(native_meth2_input, native_rep2_input, css_classes=["decompstat-native-meta-row"], styles={"gap": "14px"}),
        native_shared_snaps_chk,
        native_save_dir_input,
        native_convert_btn,
        native_status_alert,
        title="Import Native AMBER MMPBSA.py / gmx_MMPBSA Per-Frame Output (-deo CSV)",
        collapsed=True,
        sizing_mode="stretch_width",
    )

    tab1 = pn.Column(
        data_banner,
        warnings_panel,
        native_import_card,
        template_box,
        pn.pane.Markdown("### Dataset Inventory (`decompstat.validate.summarize_inventory`)"),
        inv_table,
        pn.pane.Markdown("### Raw Data Explorer (Server-Side Remote Pagination — 50 rows/page)"),
        raw_table,
        sizing_mode="stretch_width",
    )

    # Tab 2: Decomposition & Autocorrelation-Aware Uncertainty
    unc_plot_pane = pn.pane.Bokeh(make_empty_plot("Residue Energy Decomposition & 95% Block-Bootstrap CI"), sizing_mode="stretch_width")
    trace_entity_sel = pn.widgets.Select(name="Inspect Trajectory Convergence for Entity", options=[], width=260)
    trace_plot_pane = pn.pane.Bokeh(make_empty_plot("Trajectory Convergence", height=280), sizing_mode="stretch_width")
    unc_table = pn.widgets.Tabulator(
        pd.DataFrame(),
        selectable=1,
        disabled=True,
        show_index=False,
        hidden_columns=["entity_key"],
        pagination="local",
        page_size=15,
        height=380,
        layout="fit_data_stretch",
    )
    unc_stale_alert = pn.pane.Alert("", alert_type="warning", visible=False)
    tab2 = pn.Column(
        unc_stale_alert,
        pn.pane.Markdown(
            "### Residue Energy Decomposition & Autocorrelation-Aware Uncertainty (`decompstat==1.0.1`)\n"
            "*Moving-block bootstrap 95% CIs partially account for temporal autocorrelation "
            "(per-entity statistical inefficiency g and effective sample size N<sub>eff</sub>); "
            "intervals are nominal and unadjusted for multiplicity. "
            "`naive_sem_comparison_only` is shown solely for methodological comparison. The backend `g_backend` "
            "estimator and any backend `warning` code (`short_series_uncertainty_exploratory`, "
            "`large_g_relative_to_n_interpret_ci_with_caution`) are carried into the table, the plot hover and "
            "`residue_uncertainty.csv`.*"
        ),
        unc_plot_pane,
        pn.Row(trace_entity_sel),
        trace_plot_pane,
        pn.pane.Markdown("### Residue Uncertainty Table (one row per `res_1 :: res_2` entity pair)"),
        unc_table,
        sizing_mode="stretch_width",
    )

    # Tab 3: Paired Protocol Comparison
    paired_banner = pn.pane.Alert("Select a **Compare Protocol (Target)** in the sidebar and click **Run DecompStat Analysis**.", alert_type="info")
    paired_plot_pane = pn.pane.Bokeh(make_empty_plot("Paired Protocol Comparison Forest Plot"), sizing_mode="stretch_width")
    paired_table = pn.widgets.Tabulator(
        pd.DataFrame(),
        disabled=True,
        show_index=False,
        hidden_columns=["entity_key"],
        pagination="local",
        page_size=15,
        height=380,
        layout="fit_data_stretch",
    )
    paired_stale_alert = pn.pane.Alert("", alert_type="warning", visible=False)
    tab3 = pn.Column(
        paired_stale_alert,
        pn.pane.Markdown("### Strictly Paired Protocol Comparison (`decompstat.compare.paired_comparison`)"),
        paired_banner,
        paired_plot_pane,
        paired_table,
        sizing_mode="stretch_width",
    )

    # Tab 4: Rank Stability & Rank Agreement
    ra_kpi_md = pn.pane.Markdown(
        "**Cross-Protocol Rank Agreement:** *Run with a **Compare Protocol (Target)** to compute Spearman ρ and Top-k Jaccard.*",
        styles={"background": "#f8fafc", "border": "1px solid #cbd5e1", "padding": "10px 14px", "border-radius": "6px"},
    )
    rs_plot_pane = pn.pane.Bokeh(make_empty_plot("Rank Stability Plot"), sizing_mode="stretch_width")
    ra_scatter_pane = pn.pane.Bokeh(make_empty_plot("Cross-Protocol Energy Scatter", height=360), sizing_mode="stretch_width")
    rs_table = pn.widgets.Tabulator(
        pd.DataFrame(),
        disabled=True,
        show_index=False,
        hidden_columns=["entity_key"],
        pagination="local",
        page_size=15,
        height=340,
        layout="fit_data_stretch",
    )
    rank_stale_alert = pn.pane.Alert("", alert_type="warning", visible=False)
    tab4 = pn.Column(
        rank_stale_alert,
        pn.pane.Markdown("### Hotspot Rank Stability & Cross-Protocol Rank Agreement"),
        ra_kpi_md,
        rs_plot_pane,
        ra_scatter_pane,
        pn.pane.Markdown("### Rank Stability Table (`decompstat.ranking.rank_stability`)"),
        rs_table,
        sizing_mode="stretch_width",
    )

    # Tab 5: Synchronized 3D Molecular Visualization (Dual-Channel Energy + Uncertainty)
    viewer = Mol3DViewer(height=550)
    color_mode_sel = pn.widgets.Select(
        name="3D Visual Encoding",
        options={
            "Dual-Channel (Energy Color + 95% CI Thickness)": "energy_plus_radius_uncertainty",
            "Mean Energy Only (Blue / Vermilion)": "energy_only",
            "Statistical Uncertainty Only (95% CI Width)": "uncertainty_ci_width",
            "Hotspot Stability (Top-k Probability)": "top_k_probability",
            "Paired ΔΔE (Target − Ref + CI Thickness)": "paired_delta_energy",
        },
        value="energy_plus_radius_uncertainty",
        width=330,
    )
    color_mode_sel.link(viewer, value="color_mode")

    color_range_mode_sel = pn.widgets.Select(
        name="Energy Colour Scale",
        options={"Auto (mapped residues)": "auto", "Manual symmetric cap": "manual"},
        value="auto",
        width=190,
    )
    manual_vmax_input = pn.widgets.FloatInput(
        name="Manual ±Cap", value=5.0, start=0.1, end=200.0, step=0.5, width=115, disabled=True
    )

    selection_badge = pn.pane.Markdown(
        "**Active Selection:** *(none)* | **Source:** `init`",
        styles={"background": "#f1f5f9", "padding": "8px 12px", "border-radius": "6px", "font-size": "13px"},
    )
    res_3d_table = pn.widgets.Tabulator(
        pd.DataFrame(),
        selectable=1,
        disabled=True,
        show_index=False,
        hidden_columns=["entity_key"],
        pagination="local",
        page_size=15,
        height=515,
        layout="fit_data_stretch",
    )
    offset_input = pn.widgets.IntInput(
        name="PDB Residue Number Offset (explicit; never auto-guessed)", value=0, start=-5000, end=5000, width=320
    )
    pref_chain_sel = pn.widgets.Select(name="Preferred PDB Chain", options=[""], value="", width=140)
    strict_override_chk = pn.widgets.Checkbox(
        name=(
            "Explicit override: colour name-consistent residues only for isolated conflicts "
            "(mismatch/ambiguous/unverified excluded; refused on systematic/contiguous numbering conflicts)"
        ),
        value=False,
        width=560,
    )
    remap_btn = pn.widgets.Button(name="Apply Structure Mapping", button_type="light", width=180)
    mapping_status_md = pn.pane.Markdown("**Structure Mapping:** *Load a PDB file and run analysis.*")
    viewer_status_alert = pn.pane.Alert("", alert_type="warning", visible=False)
    viewer_unresolved_alert = pn.pane.Alert("", alert_type="danger", visible=False)
    viewer_init_alert = pn.pane.Alert("", alert_type="danger", visible=False)
    mapping_preview_table = pn.widgets.Tabulator(pd.DataFrame(), disabled=True, show_index=False, pagination="local", page_size=10, height=230, layout="fit_data_stretch")

    mapper_card = pn.Card(
        pn.Row(offset_input, pref_chain_sel, remap_btn),
        strict_override_chk,
        mapping_status_md,
        mapping_preview_table,
        title="StructureMapper — Strict Residue-Identity Alignment & Rejection Audit",
        collapsed=True,
        sizing_mode="stretch_width",
    )

    viewer_stale_alert = pn.pane.Alert("", alert_type="warning", visible=False)
    tab5 = pn.Column(
        viewer_stale_alert,
        pn.Row(color_mode_sel, color_range_mode_sel, manual_vmax_input),
        selection_badge,
        viewer_status_alert,
        viewer_unresolved_alert,
        viewer_init_alert,
        pn.Row(
            pn.Column("### Offline 3Dmol.js Structure (Click CA Bead / Ribbon ↔ Table)", viewer, sizing_mode="stretch_width"),
            pn.Column("### Synchronized Residue Table (Energy & Uncertainty)", res_3d_table, sizing_mode="stretch_width"),
        ),
        mapper_card,
        sizing_mode="stretch_width",
    )

    # Tab 6: Reproducible Exports & Provenance
    export_dir_input = pn.widgets.TextInput(name="Export Output Directory", value=str(DEFAULT_EXPORTS_DIR))
    export_name_input = pn.widgets.TextInput(name="Bundle Name (optional, non-overwriting)", placeholder="Auto-timestamped if blank")
    export_btn = pn.widgets.Button(
        name="Export Reproducible Provenance Bundle", button_type="success", width=290, disabled=True
    )
    export_status_alert = pn.pane.Alert("Run an analysis first, then export CSVs + provenance.json + CLI replay scripts + offline HTML report.", alert_type="info")
    provenance_md = pn.pane.Markdown("*Provenance metadata will appear here after analysis.*")
    tab6 = pn.Column(
        pn.pane.Markdown("### Reproducible Results Export & Provenance (`O_CREAT | O_EXCL` Non-Overwriting)"),
        pn.Row(export_dir_input, export_name_input),
        export_btn,
        export_status_alert,
        provenance_md,
        sizing_mode="stretch_width",
    )

    # --- HELPER FUNCTIONS ---
    def _update_mem_badge() -> None:
        rss_mb = psutil.Process().memory_info().rss / (1024 * 1024)
        mem_badge_md.object = (
            f"**Cache:** `{_GLOBAL_CACHE.current_memory_mb:.1f} / {_GLOBAL_CACHE.max_memory_mb:.0f} MB` "
            f"(`{_GLOBAL_CACHE.entry_count}` ds) | **App RSS:** `{rss_mb:.1f} MB`"
        )

    def _set_stale_alerts(message: str, *, visible: bool) -> None:
        for alert in (unc_stale_alert, paired_stale_alert, rank_stale_alert, viewer_stale_alert):
            alert.object = message if visible else ""
            alert.visible = visible

    def _clear_result_views() -> None:
        """Clear every result surface so a stale/mismatched dataset is never displayed or exported."""
        state["result"] = None
        # Phase 2E (audit B1): invalidation permanently dismisses the run's result ownership.
        state["accepted_run_id"] = None
        state["displayed_run_id"] = None
        state["result_dataset_sha256"] = ""
        state["result_meta_sha256"] = ""
        state["summary_df"] = pd.DataFrame()
        state["key_to_row"] = {}
        state["mapping_summary"] = None
        unc_table.value = pd.DataFrame()
        unc_plot_pane.object = make_empty_plot("Residue Energy Decomposition & 95% Block-Bootstrap CI")
        trace_entity_sel.options = []
        trace_entity_sel.value = None
        trace_plot_pane.object = make_empty_plot("Trajectory Convergence", height=280)
        paired_table.value = pd.DataFrame()
        paired_plot_pane.object = make_empty_plot("Paired Protocol Comparison Forest Plot")
        paired_banner.alert_type = "info"
        paired_banner.object = "Select a **Compare Protocol (Target)** in the sidebar and click **Run DecompStat Analysis**."
        rs_table.value = pd.DataFrame()
        rs_plot_pane.object = make_empty_plot("Rank Stability Plot")
        ra_scatter_pane.object = make_empty_plot("Cross-Protocol Energy Scatter", height=360)
        ra_kpi_md.object = "**Cross-Protocol Rank Agreement:** *Run with a **Compare Protocol (Target)** to compute Spearman ρ and Top-k Jaccard.*"
        res_3d_table.value = pd.DataFrame()
        mapping_preview_table.value = pd.DataFrame()
        viewer.residue_data = {}
        viewer.selected_key = ""
        viewer.selection_source = ""
        viewer.unresolved_keys = []
        viewer_status_alert.object = ""
        viewer_status_alert.visible = False
        viewer_unresolved_alert.object = ""
        viewer_unresolved_alert.visible = False
        selection_badge.object = "**Active Selection:** *(none)* | **Source:** `invalidated`"
        provenance_md.object = "*No current results: re-run the analysis to refresh the provenance panel.*"
        export_btn.disabled = True
        mapper_card.collapsed = True
        mapping_status_md.object = "**Structure Mapping:** *No current results — re-run the analysis.*"

    def _invalidate_results(reason: str, *, next_run_id: int | None = None) -> None:
        """Audit F-8 / P0-5 + Phase 2E B1: invalidate displayed results on dataset load, run start or parameter change.

        Invalidation permanently dismisses every completed result: ``accepted_run_id`` and
        ``displayed_run_id`` are cleared so the poll tick can never restore the previous result.
        Only a new explicit run may grant acceptance, via ``next_run_id``.
        """
        _clear_result_views()
        _set_stale_alerts(
            f"**Results invalidated:** {reason}. Re-run **Run DecompStat Analysis** to refresh the results "
            "and re-enable export.",
            visible=True,
        )
        if next_run_id is not None:
            state["accepted_run_id"] = int(next_run_id)

    def _current_params() -> dict[str, Any]:
        """Current analysis parameters (shared by export binding and result-identity checks)."""
        return {
            "system_id": str(sys_sel.value or ""),
            "state_id": str(state_sel.value or ""),
            "replica_id": str(rep_sel.value or ""),
            "component": str(comp_sel.value or ""),
            "primary_method": str(meth_a_sel.value or ""),
            "target_method": "" if (not meth_b_sel.value or meth_b_sel.value == "(None)") else str(meth_b_sel.value),
            "top_k": int(top_k_input.value),
            "n_boot": int(n_boot_input.value),
            "seed": int(seed_input.value),
        }

    def _result_matches_current_inputs(res: dict[str, Any] | None) -> tuple[bool, str]:
        handle: ValidatedDatasetHandle | None = state["handle"]
        return result_matches_current_inputs(
            res,
            current_data_sha256=handle.data_sha256 if handle is not None else "",
            current_meta_sha256=handle.meta_sha256 if handle is not None else "",
            current_params=_current_params(),
        )

    def _on_viewer_init_error(event) -> None:
        """Phase 2E (audit R3): surface 3D viewer initialisation failures (e.g. WebGL unavailable)."""
        msg = str(event.new or "")
        if not msg:
            viewer_init_alert.object = ""
            viewer_init_alert.visible = False
            return
        viewer_init_alert.object = f"**3D viewer unavailable:** {msg}"
        viewer_init_alert.visible = True

    def _on_viewer_unresolved(event) -> None:
        keys = [str(k) for k in (event.new or [])]
        if not keys:
            viewer_unresolved_alert.object = ""
            viewer_unresolved_alert.visible = False
            return
        shown = ", ".join(keys[:6]) + (" ..." if len(keys) > 6 else "")
        viewer_unresolved_alert.object = (
            f"**Unresolved 3D keys:** {len(keys)} mapped key(s) resolve to **zero** 3Dmol atoms "
            f"(`{shown}`). Colouring is incomplete — check blank chain IDs / residue numbering."
        )
        viewer_unresolved_alert.visible = True


    def _refresh_3d_mapping() -> None:
        res = state["result"]
        pdb_res: list[PDBResidue] = state["pdb_residues"]
        if not res:
            return
        unc_df = pd.DataFrame(res.get("uncertainty_records", []))
        rs_df = pd.DataFrame(res.get("rank_stability_records", []))
        paired_df = pd.DataFrame(res.get("paired_records", []))
        if unc_df.empty:
            return
        if "entity_key" not in unc_df.columns:
            unc_df["entity_key"] = [entity_key(a, b) for a, b in zip(unc_df["res_1"], unc_df["res_2"])]
        if "entity_label" not in unc_df.columns:
            unc_df["entity_label"] = [entity_label(a, b) for a, b in zip(unc_df["res_1"], unc_df["res_2"])]
        for _col in ("g_backend", "warning"):
            if _col not in unc_df.columns:
                unc_df[_col] = ""

        rs_map = (
            rs_df.set_index("entity_key").to_dict(orient="index")
            if (not rs_df.empty and "entity_key" in rs_df.columns)
            else {}
        )
        diff_col = "mean_diff_target_minus_ref" if ("mean_diff_target_minus_ref" in paired_df.columns) else "mean_diff"
        paired_map = (
            paired_df.set_index("entity_key").to_dict(orient="index")
            if (not paired_df.empty and "entity_key" in paired_df.columns)
            else {}
        )

        def _flat_records() -> list[dict[str, Any]]:
            rows_out: list[dict[str, Any]] = []
            for _, row in unc_df.iterrows():
                ekey = str(row["entity_key"])
                rows_out.append(
                    {
                        "entity_key": ekey,
                        "entity_label": str(row["entity_label"]),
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
                        "top_k_prob": round(float(rs_map.get(ekey, {}).get("top_k_probability", 0.0)), 3),
                        "delta_e": (
                            round(float(paired_map.get(ekey, {}).get(diff_col, 0.0)), 4)
                            if ekey in paired_map
                            else 0.0
                        ),
                        "n_eff": round(float(row["n_eff"]), 1),
                        "g_backend": str(row.get("g_backend", "") or ""),
                        "warning": str(row.get("warning", "") or ""),
                    }
                )
            return rows_out

        # Phase 3B scientific invariant: for native MMPBSA.py / gmx_MMPBSA imports, disable 3D colouring
        # fail-closed unless biological correspondence to the supplied PDB is independently established.
        cur_handle: ValidatedDatasetHandle | None = state.get("handle")
        if cur_handle is not None and cur_handle.is_native_import:
            state["mapping_summary"] = None
            state["mapping_gate_allowed"] = False
            state["mapping_gate_reason"] = "disabled_native_import_unverified_structural_correspondence"
            state["key_to_row"] = {}
            summary_df = pd.DataFrame(_flat_records())
            state["summary_df"] = summary_df
            res_3d_table.value = summary_df
            mapping_preview_table.value = pd.DataFrame()
            viewer.residue_data = {}
            msg = (
                "**3D colouring disabled for native MMPBSA.py / gmx_MMPBSA import:** residue name and residue-number "
                "matches alone are insufficient evidence of biological correspondence between native decomposition tokens "
                "and a supplied PDB structure. All statistical tables, uncertainty intervals, paired comparisons, rank "
                "stability, and reproducible exports remain fully available."
            )
            mapping_status_md.object = msg
            viewer_status_alert.object = msg
            viewer_status_alert.alert_type = "warning"
            viewer_status_alert.visible = True
            mapper_card.collapsed = False
            return

        # Audit F-2: residue-level 3D colouring requires exactly one res_2 partner per res_1.
        if not has_unique_res_1(unc_df.to_dict(orient="records")):
            state["mapping_summary"] = None
            state["key_to_row"] = {}
            summary_df = pd.DataFrame(_flat_records())
            state["summary_df"] = summary_df
            res_3d_table.value = summary_df
            mapping_preview_table.value = pd.DataFrame()
            viewer.residue_data = {}
            msg = (
                "**3D residue colouring disabled:** this selection contains more than one `res_2` partner per "
                "`res_1` (pairwise decomposition). A residue-level colour would silently merge distinct entity "
                "pairs; the tables keep every `res_1 :: res_2` entity separately."
            )
            mapping_status_md.object = msg
            viewer_status_alert.object = msg
            viewer_status_alert.alert_type = "warning"
            viewer_status_alert.visible = True
            mapper_card.collapsed = False
            return

        if not pdb_res:
            state["mapping_summary"] = None
            state["key_to_row"] = {}
            mapping_status_md.object = "**Structure Mapping:** *No PDB structure loaded — 3D viewer disabled until a local `.pdb` file is loaded.*"
            viewer_status_alert.object = ""
            viewer_status_alert.visible = False
            summary_df = pd.DataFrame(_flat_records())
            state["summary_df"] = summary_df
            res_3d_table.value = summary_df
            viewer.residue_data = {}
            return

        entities = list(dict.fromkeys(unc_df["res_1"].astype(str).tolist()))
        msum = map_entities_to_pdb(
            entities,
            pdb_res,
            resseq_offset=int(offset_input.value),
            preferred_chain=str(pref_chain_sel.value or ""),
        )
        state["mapping_summary"] = msum
        allow_override = bool(strict_override_chk.value)
        allowed, gate_reason = msum.colouring_gate(allow_partial=allow_override)
        state["mapping_gate_allowed"] = bool(allowed)
        state["mapping_gate_reason"] = str(gate_reason)
        # Phase 3A (M1): only name-consistent (exact/alias) residues are ever eligible.
        # The explicit override relaxes the gate for isolated conflicts only; it refuses systematic
        # numbering conflicts and never colours mismatched, ambiguous, or unverified keys.
        eligible = msum.colouring_eligible(allow_partial=allow_override)
        pdb_by_key = {r.key: r for r in pdb_res}
        unit = str(res.get("request", {}).get("energy_unit", "kcal/mol") or "kcal/mol")

        eligible_ents = set(eligible.keys())
        mapped_unc = unc_df[unc_df["res_1"].astype(str).isin(eligible_ents)] if eligible_ents else unc_df
        if mapped_unc.empty:
            mapped_unc = unc_df
        if color_range_mode_sel.value == "manual":
            max_abs_e = max(0.1, float(manual_vmax_input.value or 5.0))
            max_abs_d = max_abs_e
        else:
            max_abs_e = max(0.5, float(mapped_unc["mean_energy"].abs().max()))
            if not paired_df.empty and "res_1" in paired_df.columns:
                mapped_paired = paired_df[paired_df["res_1"].astype(str).isin(eligible_ents)] if eligible_ents else paired_df
                if mapped_paired.empty:
                    mapped_paired = paired_df
                max_abs_d = max(0.5, float(mapped_paired[diff_col].abs().max()))
            elif not paired_df.empty:
                max_abs_d = max(0.5, float(paired_df[diff_col].abs().max()))
            else:
                max_abs_d = 1.0
        max_ci_w = max(0.25, float(mapped_unc["ci_width"].max()))
        scale_info = {
            "energy_vmax": round(float(max_abs_e), 3),
            "delta_vmax": round(float(max_abs_d), 3),
            "ci_max": round(float(max_ci_w), 3),
            "energy_unit": unit,
            "range_mode": str(color_range_mode_sel.value or "auto"),
        }
        state["scale_info"] = scale_info
        viewer.scale_info = scale_info

        mt_df = msum.mapping_table
        mt_by_entity: dict[str, dict[str, Any]] = {}
        if not mt_df.empty:
            for _rec in mt_df.to_dict(orient="records"):
                mt_by_entity[str(_rec["entity_id"])] = _rec

        residue_data: dict[str, Any] = {}
        summary_rows: list[dict[str, Any]] = []
        for _, row in unc_df.iterrows():
            ent = str(row["res_1"])
            ekey = str(row.get("entity_key", entity_key(row["res_1"], row["res_2"])))
            elabel = str(row.get("entity_label", entity_label(row["res_1"], row["res_2"])))
            mean_e = float(row["mean_energy"])
            ci_w = float(row["ci_width"])
            n_eff = float(row["n_eff"])
            top_k_p = float(rs_map.get(ekey, {}).get("top_k_probability", 0.0))
            delta_e = float(paired_map.get(ekey, {}).get(diff_col, 0.0)) if ekey in paired_map else 0.0
            warn_code = str(row.get("warning", "") or "")
            g_backend = str(row.get("g_backend", "") or "")
            mrec = mt_by_entity.get(ent, {})
            classification = str(mrec.get("classification", "unmatched"))

            pdb_key = eligible.get(ent, "")
            base_row = {
                "entity_label": elabel,
                "pdb_key": "",
                "classification": classification if pdb_key else f"{classification} (not coloured)",
                "mean_energy": round(mean_e, 4),
                "ci_width": round(ci_w, 4),
                "top_k_prob": round(top_k_p, 3),
                "delta_e": round(delta_e, 4),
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
                radius = round(0.32 + 0.82 * min(1.0, ci_w / max_ci_w), 3)
                residue_data[pdb_key] = {
                    "chain": pr.chain,
                    "resseq": pr.resseq,
                    "icode": pr.icode,
                    "resname": pr.resname,
                    "entity_id": ent,
                    "entity_label": elabel,
                    "mean_energy": round(mean_e, 4),
                    "delta_energy": round(delta_e, 4),
                    "ci_width": round(ci_w, 4),
                    "top_k_prob": round(top_k_p, 4),
                    "n_eff": round(n_eff, 2),
                    "warning": warn_code,
                    "g_backend": g_backend,
                    "color_hex": energy_to_hex(mean_e, vmax=max_abs_e),
                    "delta_hex": energy_to_hex(delta_e, vmax=max_abs_d),
                    "uncertainty_hex": uncertainty_to_hex(ci_w, max_w=max_ci_w),
                    "radius": radius,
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

        summary_df = pd.DataFrame(summary_rows)
        state["summary_df"] = summary_df
        state["key_to_row"] = {str(k): i for i, k in enumerate(summary_df["pdb_key"].tolist()) if k}
        res_3d_table.value = summary_df
        viewer.residue_data = residue_data
        mapping_preview_table.value = msum.mapping_table
        rejected_note = (
            " Rejected: `" + "; ".join((msum.rejected_examples or [])[:5]) + "`."
            if msum.rejected_count
            else ""
        )
        mapping_status_md.object = (
            f"**Structure Mapping (`{state['pdb_name']}`):** total=`{msum.total_entities}`, "
            f"{msum.counts_text()} — **{'colouring enabled' if allowed else 'colouring disabled'}** "
            f"({gate_reason}). offset=`{offset_input.value}` (explicit), "
            f"preferred_chain=`{pref_chain_sel.value or 'auto'}`.{rejected_note}"
        )
        viewer_status_alert.alert_type = "success" if allowed else "warning"
        viewer_status_alert.object = (
            f"**Structure mapping:** {msum.counts_text()}. {gate_reason}"
            + (
                " Colour shows only name-consistent residues; mismatched, ambiguous, unmapped, and unverified "
                "residues are shown as neutral translucent slate."
                if allowed
                else ""
            )
        )
        viewer_status_alert.visible = True
        # Audit F-1: expand the audit card whenever anything is not exact.
        mapper_card.collapsed = not (msum.mismatch_count or msum.ambiguous_count or msum.unverified_count)

    def _populate_results(res: dict[str, Any]) -> None:
        state["result"] = res
        # Phase 2E (audit B1): the displayed result belongs to the accepted run identity.
        state["displayed_run_id"] = state["accepted_run_id"]
        req = res["request"]
        state["result_dataset_sha256"] = str(req.get("data_sha256", ""))
        state["result_meta_sha256"] = str(req.get("meta_sha256", ""))
        unit = req.get("energy_unit", "kcal/mol")
        _set_stale_alerts("", visible=False)

        # Update warnings panel
        warns = res.get("warnings", [])
        warnings_panel.object = (
            "#### Scientific Safeguards & Warnings\n"
            + ("\n".join(f"- {w}" for w in warns) if warns else "*All validation checks passed without warnings.*")
        )

        # Tab 2: Uncertainty (keyed by res_1 :: res_2, audit F-2)
        unc_df = pd.DataFrame(res.get("uncertainty_records", []))
        if not unc_df.empty and "entity_label" not in unc_df.columns:
            unc_df["entity_label"] = [entity_label(a, b) for a, b in zip(unc_df["res_1"], unc_df["res_2"])]
        if not unc_df.empty and "entity_key" not in unc_df.columns:
            unc_df["entity_key"] = [entity_key(a, b) for a, b in zip(unc_df["res_1"], unc_df["res_2"])]
        unc_table.value = unc_df.round(5) if not unc_df.empty else unc_df
        unc_plot_pane.object = make_uncertainty_bar_plot(unc_df, energy_unit=unit)
        trace_options: dict[str, str] = {}
        if not unc_df.empty:
            for _lbl, _key in zip(unc_df["entity_label"].astype(str), unc_df["entity_key"].astype(str)):
                trace_options[_lbl] = _key
        trace_entity_sel.options = trace_options
        state["trace_labels"] = {v: k for k, v in trace_options.items()}
        if trace_options:
            first_label = next(iter(trace_options))
            first_key = trace_options[first_label]
            trace_entity_sel.value = first_key
            trace_plot_pane.object = make_trace_convergence_plot(
                res.get("trace_map", {}).get(first_key), first_label, unit
            )

        # Tab 3: Paired Comparison
        paired_df = pd.DataFrame(res.get("paired_records", []))
        if not paired_df.empty:
            ov = res.get("paired_overlap", {})
            paired_banner.alert_type = "success"
            paired_banner.object = (
                f"Paired comparison **`{req['target_method']} − {req['primary_method']}`** completed "
                f"({len(paired_df)} entities; common snapshots: `{ov}`; nominal 95% moving-block bootstrap CI, no multiple-testing correction)."
            )
            paired_plot_pane.object = make_paired_forest_plot(paired_df, req["primary_method"], req["target_method"], energy_unit=unit)
            paired_table.value = paired_df.round(5)
        elif res.get("paired_error"):
            paired_banner.alert_type = "warning"
            paired_banner.object = f"**Paired comparison safeguard:** {res['paired_error']}"
            paired_plot_pane.object = make_empty_plot("Paired comparison unavailable")
            paired_table.value = pd.DataFrame()
        else:
            paired_banner.alert_type = "info"
            paired_banner.object = "Single-protocol run: choose a **Compare Protocol (Target)** in the sidebar for paired protocol comparison."
            paired_plot_pane.object = make_empty_plot("Paired comparison not requested")
            paired_table.value = pd.DataFrame()

        # Tab 4: Rank Stability & Rank Agreement
        rs_df = pd.DataFrame(res.get("rank_stability_records", []))
        rs_table.value = rs_df.round(5) if not rs_df.empty else rs_df
        rs_plot_pane.object = make_rank_stability_plot(rs_df, top_k=int(req["top_k"]))

        ra = res.get("rank_agreement")
        scatter_df = pd.DataFrame(res.get("scatter_records", []))
        if ra is not None:
            rho = ra.get("spearman_rho")
            pval = ra.get("spearman_pvalue")
            jac = ra.get("top_k_jaccard")
            n_com = ra.get("n_common_entities", len(scatter_df))
            rho_valid = rho is not None and np.isfinite(float(rho))
            pval_valid = pval is not None and np.isfinite(float(pval))
            jac_valid = jac is not None and np.isfinite(float(jac))
            if rho_valid:
                pval_txt = f"p = {float(pval):.3e}, descriptive" if pval_valid else "p = N/A"
                spearman_txt = f"Spearman ρ = **`{float(rho):.4f}`** *({pval_txt})*"
            else:
                spearman_txt = "Spearman ρ = **`N/A`** *(undefined — constant input ranking; p = N/A)*"
            jac_txt = f"**`{float(jac):.4f}`**" if jac_valid else "**`N/A`**"
            ra_kpi_md.object = (
                f"**Cross-Protocol Rank Agreement (`{req['primary_method']}` vs `{req['target_method']}`):** "
                f"{spearman_txt} | "
                f"Top-{req['top_k']} Jaccard = {jac_txt} | Common Entities = **`{n_com}`**"
            )
            ra_scatter_pane.object = make_rank_agreement_scatter(scatter_df, req["primary_method"], req["target_method"], ra, energy_unit=unit)
        else:
            ra_kpi_md.object = "**Cross-Protocol Rank Agreement:** *Select a **Compare Protocol (Target)** in the sidebar to compute Spearman ρ and Top-k Jaccard.*"
            ra_scatter_pane.object = make_empty_plot("Cross-Protocol Rank Agreement Scatter", height=320)

        # Tab 5: Synchronized 3D Viewer
        _refresh_3d_mapping()

        # Tab 6: Provenance Preview
        nat_prov = res.get("native_import_provenance")
        nat_lines = ""
        if isinstance(nat_prov, dict) and nat_prov.get("native_import"):
            src_bits = [
                f"`{s.get('source_basename')}` (`{s.get('producer')}`, SHA-256 `{str(s.get('source_sha256', ''))[:12]}…`)"
                for s in (nat_prov.get("sources") or [])
            ]
            nat_lines = f"\n- **Native Import Sources:** {', '.join(src_bits)}"
        provenance_md.object = (
            "#### Current Run Provenance\n"
            f"- **Backend:** `decompstat=={res['decompstat_version']}` | **Studio:** `v{STUDIO_VERSION}` | **Runtime:** `{res['elapsed_s']:.2f}s`\n"
            f"- **Dataset SHA-256 (`{req['data_basename']}`):** `{req['data_sha256']}`\n"
            f"- **Metadata SHA-256 (`{req['meta_basename']}`):** `{req['meta_sha256']}`\n"
            f"- **Selector:** `system={req['system_id']}, state={req['state_id']}, replica={req.get('replica_id') or 'single'}, component={req['component']}, primary={req['primary_method']}, target={req.get('target_method') or 'none'}`\n"
            f"- **Bootstrap:** `n_boot={req['n_boot']}`, `top_k={req['top_k']}`, `seed={req['seed']}`"
            + nat_lines
        )
        export_btn.disabled = False
        _update_mem_badge()

    def _load_files(data_p: str, meta_p: str, pdb_p: str = "") -> None:
        try:
            read_roots = list(effective_read_roots) if effective_read_roots is not None else None
            if read_roots is not None and temp_mgr.root_dir is not None:
                read_roots.append(temp_mgr.root_dir)
            safe_data = validate_safe_local_path(data_p, allowed_roots=read_roots)
            safe_meta = validate_safe_local_path(meta_p, allowed_roots=read_roots)
            safe_pdb = validate_safe_local_path(pdb_p, allowed_roots=read_roots) if pdb_p else None
            handle, hit = _GLOBAL_CACHE.load(safe_data, safe_meta)
            state["handle"] = handle
            data_banner.alert_type = "success"
            hit_txt = "CACHE HIT" if hit else f"loaded in {handle.load_seconds:.2f}s"
            data_banner.object = (
                f"**Validated with `decompstat==1.0.1`:** `{handle.data_path.name}` ({handle.n_rows:,} rows, "
                f"`{handle.df_memory_mb:.2f} MB` categorical RAM, {hit_txt}) | "
                f"`snapshots_shared_across_methods={handle.metadata.snapshots_shared_across_methods}`"
            )
            inv_table.value = handle.inventory
            raw_table.value = handle.df
            raw_table.page = 1

            warnings_panel.object = (
                "#### Scientific Safeguards & Warnings\n"
                + ("\n".join(f"- {w}" for w in handle.warnings) if handle.warnings else "*No dataset validation warnings.*")
            )

            sys_sel.options = handle.systems
            sys_sel.value = handle.systems[0] if handle.systems else None
            state_sel.options = handle.states
            state_sel.value = handle.states[0] if handle.states else None
            rep_opts = handle.replicas if handle.replicas else [""]
            rep_sel.options = rep_opts
            rep_sel.value = rep_opts[0]
            comp_sel.options = handle.components
            comp_sel.value = handle.components[0] if handle.components else None
            meth_a_sel.options = handle.methods
            meth_a_sel.value = handle.methods[0] if handle.methods else None
            meth_b_sel.options = ["(None)"] + handle.methods
            meth_b_sel.value = handle.methods[1] if len(handle.methods) > 1 else "(None)"

            # A new dataset must never retain the prior dataset's structure, results or selection.
            # Audit F-8 / P0-5 + Phase 2E B1: results are invalidated (banner + disabled export) on
            # dataset load, any running/pending analysis of the previous dataset is cancelled, and
            # the result ownership of the previous run is permanently dismissed.
            if mgr.is_running:
                mgr.cancel()
            had_result = (
                state["result"] is not None
                or bool(state.get("result_dataset_sha256"))
                or state["accepted_run_id"] is not None
                or state["displayed_run_id"] is not None
            )
            _clear_result_views()
            if had_result:
                _set_stale_alerts(
                    "**Results invalidated:** a new dataset was loaded. Re-run **Run DecompStat Analysis** "
                    "to refresh the results and re-enable export.",
                    visible=True,
                )
            state["pdb_text"] = ""
            state["pdb_residues"] = []
            state["pdb_name"] = ""
            state["pdb_sha256"] = ""
            viewer.selected_key = ""
            viewer.selection_source = ""
            viewer.pdb_text = ""
            viewer.residue_data = {}
            res_3d_table.value = pd.DataFrame()
            mapping_preview_table.value = pd.DataFrame()
            selection_badge.object = "**Active Selection:** *(none)* | **Source:** `reset`"
            mapping_status_md.object = "**Structure Mapping:** *No PDB structure loaded.*"

            if safe_pdb is not None and safe_pdb.is_file():
                pdb_txt = load_pdb_text(safe_pdb)
                pdb_res = parse_pdb_ca_residues(pdb_txt)
                state["pdb_text"] = pdb_txt
                state["pdb_residues"] = pdb_res
                state["pdb_name"] = safe_pdb.name
                state["pdb_sha256"] = sha256_file(safe_pdb)
                chains = sorted({r.chain for r in pdb_res})
                pref_chain_sel.options = [""] + chains
                pref_chain_sel.value = ""
                viewer.pdb_text = pdb_txt
                mapping_status_md.object = f"**Loaded PDB:** `{state['pdb_name']}` ({len(pdb_res)} protein CA residues across chains `{', '.join(chains)}`). Click **Run DecompStat Analysis** to map energies & uncertainties."
            _update_mem_badge()
        except Exception as exc:
            data_banner.alert_type = "danger"
            data_banner.object = f"**Dataset / Metadata Load Error:** `{type(exc).__name__}: {exc}`"

    # --- CALLBACK WIRING ---
    def _on_load_demo(_e) -> None:
        d = str(demo_csv)
        m = str(demo_meta)
        p = str(demo_pdb)
        data_path_input.value = d
        meta_path_input.value = m
        pdb_path_input.value = p
        _load_files(d, m, p)

    def _on_load_paths(_e) -> None:
        _load_files(data_path_input.value.strip(), meta_path_input.value.strip(), pdb_path_input.value.strip())

    def _save_upload(
        widget: pn.widgets.FileInput,
        target_input: pn.widgets.TextInput,
        *,
        allowed_suffixes: tuple[str, ...],
        max_bytes: int = MAX_BROWSER_UPLOAD_BYTES,
    ) -> None:
        if not widget.value or not widget.filename:
            return
        try:
            if len(widget.value) > max_bytes:
                limit_mb = max_bytes / (1024 * 1024)
                raise ValueError(
                    f"Browser upload exceeds the {limit_mb:.1f} MiB safety limit. "
                    "For datasets larger than 20 MiB, enter the local file path in the 'Local Files' field "
                    "instead of uploading through the browser."
                )
            out_p = temp_mgr.save_upload(
                widget.filename,
                widget.value,
                allowed_suffixes=allowed_suffixes,
            )
            target_input.value = str(out_p)
        except Exception as exc:
            data_banner.alert_type = "warning"
            data_banner.object = f"**Upload rejected:** {exc}"

    upload_csv.param.watch(
        lambda _e: _save_upload(upload_csv, data_path_input, allowed_suffixes=(".csv", ".csv.gz", ".gz")),
        "value",
    )
    upload_meta.param.watch(
        lambda _e: _save_upload(
            upload_meta,
            meta_path_input,
            allowed_suffixes=(".yaml", ".yml", ".json"),
            max_bytes=1 * 1024 * 1024,
        ),
        "value",
    )
    upload_pdb.param.watch(
        lambda _e: _save_upload(upload_pdb, pdb_path_input, allowed_suffixes=(".pdb",)),
        "value",
    )
    native_upload_1.param.watch(
        lambda _e: _save_upload(
            native_upload_1, native_path_1_input, allowed_suffixes=(".csv", ".dat", ".txt", ".csv.gz", ".gz")
        ),
        "value",
    )
    native_upload_2.param.watch(
        lambda _e: _save_upload(
            native_upload_2, native_path_2_input, allowed_suffixes=(".csv", ".dat", ".txt", ".csv.gz", ".gz")
        ),
        "value",
    )

    def _effective_native_read_roots() -> list[pathlib.Path] | None:
        if effective_read_roots is None:
            return None
        roots = list(effective_read_roots)
        if temp_mgr.root_dir is not None:
            roots.append(temp_mgr.root_dir)
        return roots

    def _trigger_preview_scroll() -> None:
        state["native_preview_seq"] = int(state.get("native_preview_seq", 0)) + 1
        seq = state["native_preview_seq"]
        native_preview_scroll.object = (
            f'<script data-preview-seq="{seq}">'
            "(function(){try{"
            "const findEl=(r)=>{const h=r.querySelector('.decompstat-native-preview-box');"
            "if(h)return h;for(const e of r.querySelectorAll('*')){"
            "if(e.shadowRoot){const n=findEl(e.shadowRoot);if(n)return n;}}return null;};"
            "setTimeout(()=>{const b=findEl(document);"
            "if(b&&typeof b.scrollIntoView==='function'){b.scrollIntoView({behavior:'auto',block:'nearest'});}},60);"
            "}catch(_e){}})();</script>"
        )

    def _on_native_preview(_e) -> None:
        p1 = native_path_1_input.value.strip()
        p2 = native_path_2_input.value.strip()
        if not p1:
            native_preview_badge.object = "⚠ Select Protocol 1 file first"
            native_preview_badge.styles = {
                **native_preview_badge.styles,
                "background": "#fef3c7",
                "color": "#92400e",
                "border": "1px solid #f59e0b",
            }
            native_preview_badge.visible = True
            native_preview_alert.alert_type = "warning"
            native_preview_alert.object = "Select or enter at least **Protocol 1 Native File** (`-deo` per-frame CSV) first."
            native_preview_alert.visible = True
            native_preview_md.visible = False
            native_preview_box.styles = {**native_preview_box.styles, "border-left": "4px solid #d97706"}
            native_preview_box.visible = True
            _trigger_preview_scroll()
            return
        paths = [("Protocol 1", p1)] + ([("Protocol 2", p2)] if p2 else [])
        md_blocks: list[str] = []
        any_unsupported = False
        first_error_code = ""
        read_roots = _effective_native_read_roots()
        for label, raw_p in paths:
            try:
                info = inspect_native_decomposition(raw_p, allowed_roots=read_roots)
                if info.supported:
                    samples = ", ".join(f"`{r}`" for r in info.sample_residues[:5])
                    md_blocks.append(
                        f"**{label} — `{info.source_basename}` (`SUPPORTED`)**\n"
                        f"- **Producer / Format:** `{info.producer}` | `{info.format_shape}` (`{info.energy_family}`)\n"
                        f"- **Frames:** `{info.n_frames}` (`{info.frame_min}..{info.frame_max}`, semantics: `{info.frame_semantics}`, gaps: `{info.has_frame_gaps}`)\n"
                        f"- **Residues / Rows:** `{info.n_entities}` entities, `{info.n_rows:,}` rows | Sample tokens: {samples}\n"
                        f"- **Consistency & Precision:** max `|TOTAL − sum|` = `{info.max_component_sum_diff:.3e}` kcal/mol (tol `<= {info.component_sum_tolerance}`); {info.precision_note}\n"
                        f"- **SHA-256:** `{info.source_sha256}`\n"
                        f"- **Required user metadata:** `System ID`, `State ID`, `Protocol ID (method_id)`, `Replica ID` (never inferred from native filenames)."
                    )
                else:
                    any_unsupported = True
                    if not first_error_code:
                        first_error_code = str(info.error_code or "REFUSED")
                    md_blocks.append(
                        f"**{label} — `{info.source_basename}` (`REFUSED [{info.error_code}]`)**\n"
                        f"- **Detected:** producer=`{info.producer}`, kind=`{info.kind}`, shape=`{info.format_shape}`\n"
                        f"- **Reason:** {info.error_message}\n"
                        f"- **Remediation:** {info.remediation}"
                    )
            except Exception as exc:
                any_unsupported = True
                if not first_error_code:
                    first_error_code = type(exc).__name__
                md_blocks.append(f"**{label} — Error:** `{type(exc).__name__}: {exc}`")

        if any_unsupported:
            native_preview_badge.object = f"✕ Preview Refused [{first_error_code}] — details below"
            native_preview_badge.styles = {
                **native_preview_badge.styles,
                "background": "#fee2e2",
                "color": "#991b1b",
                "border": "1px solid #ef4444",
            }
            native_preview_box.styles = {**native_preview_box.styles, "border-left": "4px solid #dc2626"}
        else:
            native_preview_badge.object = f"✓ {len(paths)} native file(s) validated — ready to convert"
            native_preview_badge.styles = {
                **native_preview_badge.styles,
                "background": "#dcfce7",
                "color": "#166534",
                "border": "1px solid #22c55e",
            }
            native_preview_box.styles = {**native_preview_box.styles, "border-left": "4px solid #16a34a"}
        native_preview_badge.visible = True
        native_preview_alert.alert_type = "danger" if any_unsupported else "success"
        native_preview_alert.object = (
            "**Native file refused:** inspect the reason and remediation below. No dataset was modified."
            if any_unsupported
            else "**Native file(s) validated and ready to convert:** confirm explicit metadata below and click **Convert & Load Native Dataset(s)**."
        )
        native_preview_alert.visible = True
        native_preview_md.object = "\n\n".join(md_blocks)
        native_preview_md.visible = True
        native_preview_box.visible = True
        _trigger_preview_scroll()

    def _on_native_convert(_e) -> None:
        p1 = native_path_1_input.value.strip()
        p2 = native_path_2_input.value.strip()
        if not p1:
            native_status_alert.alert_type = "warning"
            native_status_alert.object = "Provide **Native Protocol 1** before converting."
            native_status_alert.visible = True
            return
        try:
            sys_id = native_sys_input.value.strip()
            st_id = native_state_input.value.strip()
            rep1 = native_rep1_input.value.strip()
            meth1 = native_meth1_input.value.strip()
            specs = [NativeSourceSpec(path=p1, system_id=sys_id, state_id=st_id, method_id=meth1, replica_id=rep1)]
            if p2:
                meth2 = native_meth2_input.value.strip()
                rep2 = native_rep2_input.value.strip() or rep1
                specs.append(NativeSourceSpec(path=p2, system_id=sys_id, state_id=st_id, method_id=meth2, replica_id=rep2))

            save_dir_str = native_save_dir_input.value.strip()
            if save_dir_str:
                out_dir = validate_safe_local_path(save_dir_str, allowed_roots=allowed_roots, allow_nonexistent=True)
                out_roots = allowed_roots
            else:
                out_dir = temp_mgr.make_subdir(prefix="native_canonical_")
                out_roots = _effective_native_read_roots()
                if out_roots is not None and out_dir not in out_roots:
                    out_roots.append(out_dir)

            conv = assemble_native_comparison(
                specs,
                out_dir,
                snapshots_shared_across_methods=bool(native_shared_snaps_chk.value),
                overwrite=False,
                allowed_roots=out_roots,
            )
            data_path_input.value = str(conv.canonical_csv_path)
            meta_path_input.value = str(conv.metadata_path)
            pdb_path_input.value = ""
            _load_files(str(conv.canonical_csv_path), str(conv.metadata_path), "")
            native_status_alert.alert_type = "success"
            native_status_alert.object = (
                f"**Native dataset converted & loaded (`decompstat==1.0.1` validated):** "
                f"`{conv.canonical_csv_path.name}` ({conv.n_rows:,} rows, {conv.n_frames} frames, "
                f"{conv.n_entities} entities, `snapshots_shared_across_methods={conv.snapshots_shared_across_methods}`)  \n"
                f"**Canonical CSV SHA-256:** `{conv.canonical_csv_sha256}` | "
                f"**Metadata:** `{conv.metadata_path.name}`"
            )
            native_status_alert.visible = True
        except (NativeImportError, Exception) as exc:
            native_status_alert.alert_type = "danger"
            native_status_alert.object = f"**Native Import Refused:** {exc}"
            native_status_alert.visible = True

    native_preview_btn.on_click(_on_native_preview)
    native_convert_btn.on_click(_on_native_convert)

    def _on_toggle_template(_e) -> None:
        template_box.visible = not template_box.visible
        if template_box.visible:
            template_box.object = "#### Conservative Schema v0.1 Metadata Template (`metadata.yaml`)\n```yaml\n" + build_conservative_metadata_template() + "```"

    def _on_run(_e) -> None:
        handle: ValidatedDatasetHandle | None = state["handle"]
        if handle is None:
            data_banner.alert_type = "warning"
            data_banner.object = "Please load and validate a dataset first."
            return
        target_m = "" if (not meth_b_sel.value or meth_b_sel.value == "(None)") else str(meth_b_sel.value)
        req = AnalysisRequest(
            data_path=str(handle.data_path),
            meta_path=str(handle.meta_path),
            system_id=str(sys_sel.value),
            state_id=str(state_sel.value),
            replica_id=str(rep_sel.value or ""),
            component=str(comp_sel.value),
            primary_method=str(meth_a_sel.value),
            target_method=target_m,
            top_k=int(top_k_input.value),
            n_boot=int(n_boot_input.value),
            seed=int(seed_input.value),
        )
        mgr.start(req)
        run_id = int(mgr.run_id)
        _invalidate_results(
            f"a new analysis is running ({req.primary_method}"
            + (f" vs {req.target_method}" if req.target_method else ", single method")
            + ")",
            next_run_id=run_id,
        )
        state["last_error_message"] = ""
        export_status_alert.alert_type = "info"
        export_status_alert.object = "Analysis running — the export bundle refreshes when the run completes."
        run_btn.disabled = True
        cancel_btn.disabled = False

    def _on_cancel(_e) -> None:
        st = mgr.cancel()
        progress_bar.value = 0
        run_btn.disabled = False
        cancel_btn.disabled = True
        job_status_md.object = (
            f"**Status:** `{st.status}` | **Cancel:** `{st.cancel_latency_ms} ms` | "
            f"**Surviving Children:** `{st.surviving_children}` | **UI Heartbeat:** `{state['heartbeat']}`"
        )
        _update_mem_badge()

    def _poll_tick() -> None:
        state["heartbeat"] += 1
        st = mgr.poll()
        progress_bar.value = st.pct
        cancel_btn.disabled = not mgr.is_running
        run_btn.disabled = mgr.is_running
        job_status_md.object = (
            f"**Status:** `{st.status}` | **Progress:** `{st.pct}%` | "
            f"**PID:** `{st.worker_pid}` | **Elapsed:** `{st.elapsed_s:.2f}s` | "
            f"**UI Heartbeat:** `{state['heartbeat']}`  \n{st.message}"
        )
        # Audit B1 (Phase 2E): a result may populate the UI only if it belongs to the explicitly
        # accepted run identity and its input configuration still matches the current inputs.
        last_result = mgr.last_result
        can_display, _identity_reason = should_populate_result(
            status=st.status,
            manager_run_id=mgr.run_id,
            accepted_run_id=state["accepted_run_id"],
            displayed_run_id=state["displayed_run_id"],
            result=last_result,
            result_currently_displayed=state["result"] is not None,
        )
        if can_display and last_result is not None:
            config_ok, config_reason = _result_matches_current_inputs(last_result)
            if config_ok:
                try:
                    _populate_results(last_result)
                except Exception as exc:  # pragma: no cover - defensive UI path
                    import traceback

                    traceback.print_exc()
                    export_btn.disabled = True
                    data_banner.alert_type = "danger"
                    data_banner.object = f"**Result display error:** `{type(exc).__name__}: {exc}`"
            else:
                # Input configuration identity changed: obsolete results are withheld permanently.
                state["accepted_run_id"] = None
                state["displayed_run_id"] = None
                _set_stale_alerts(
                    f"**Results withheld (stale):** {config_reason}",
                    visible=True,
                )
        elif (
            st.status == "error"
            and st.message != state.get("last_error_message")
            and state["accepted_run_id"] is not None
            and mgr.run_id == state["accepted_run_id"]
        ):
            # Audit F-6 / P0-4: worker death or worker error becomes a visible error state
            # (only for the currently accepted run; obsolete run errors are ignored).
            state["last_error_message"] = st.message
            data_banner.alert_type = "danger"
            data_banner.object = f"**Analysis error:** {st.message}"
            _set_stale_alerts(
                f"**Analysis failed:** {st.message} No results are displayed or exportable until a successful re-run.",
                visible=True,
            )

    def _on_trace_entity(event) -> None:
        res = state["result"]
        if not res or not event.new:
            return
        unit = res["request"].get("energy_unit", "kcal/mol")
        key = str(event.new)
        label = state.get("trace_labels", {}).get(key, key)
        trace_plot_pane.object = make_trace_convergence_plot(res.get("trace_map", {}).get(key), label, unit)

    def _on_unc_table_select(event) -> None:
        sel = event.new or []
        res = state["result"]
        if not sel or not res:
            return
        df_u = unc_table.value
        if isinstance(df_u, pd.DataFrame) and 0 <= sel[0] < len(df_u):
            key = str(df_u.iloc[sel[0]]["entity_key"]) if "entity_key" in df_u.columns else str(df_u.iloc[sel[0]]["res_1"])
            if key in (trace_entity_sel.options or {}):
                trace_entity_sel.value = key

    def _on_3d_table_select(event) -> None:
        if state["sync_busy"]:
            return
        sel = event.new or []
        sdf = state["summary_df"]
        if not sel or sdf.empty or not (0 <= sel[0] < len(sdf)):
            return
        key = str(sdf.iloc[sel[0]]["pdb_key"])
        ent = str(sdf.iloc[sel[0]].get("entity_label", sdf.iloc[sel[0]].get("res_1", "")))
        if not key:
            selection_badge.object = f"**Active Selection:** `{ent}` *(not coloured: unmapped or rejected)* | **Source:** `table`"
            return
        state["sync_busy"] = True
        try:
            viewer.selection_source = "table"
            viewer.selected_key = key
            selection_badge.object = f"**Active Selection:** `{key}` (`{ent}`) | **Source:** `table` | **Row:** `{sel[0]}`"
        finally:
            state["sync_busy"] = False

    def _on_viewer_select(event) -> None:
        if state["sync_busy"]:
            return
        key = str(event.new or "")
        if not key:
            return
        state["sync_busy"] = True
        try:
            row_idx = state["key_to_row"].get(key)
            if row_idx is not None:
                target_page = (row_idx // res_3d_table.page_size) + 1
                if res_3d_table.page != target_page:
                    res_3d_table.page = target_page
                res_3d_table.selection = [row_idx]
                _row = state["summary_df"].iloc[row_idx]
                ent = str(_row.get("entity_label", _row.get("res_1", "")))
                selection_badge.object = f"**Active Selection:** `{key}` (`{ent}`) | **Source:** `{viewer.selection_source or 'viewer'}` | **Row:** `{row_idx}` | **Page:** `{target_page}`"
            else:
                res_3d_table.selection = []
                selection_badge.object = f"**Active Selection:** `{key}` *(unmapped in analysis table)* | **Source:** `{viewer.selection_source or 'viewer'}`"
        finally:
            state["sync_busy"] = False

    def _on_export(_e) -> None:
        # Audit F-8 / P0-5 + Phase 2E B1: bind the export to the dataset/parameters currently displayed.
        ok, reason = _result_matches_current_inputs(state["result"])
        if not ok:
            export_status_alert.alert_type = "warning"
            export_status_alert.object = f"**Export blocked:** {reason}"
            export_btn.disabled = True
            return
        try:
            structure_info: dict[str, Any] | None = None
            if state["pdb_name"]:
                structure_info = {
                    "filename": state["pdb_name"],
                    "sha256": state.get("pdb_sha256", ""),
                    "ca_residue_count": len(state.get("pdb_residues", [])),
                }
            mapping_info: dict[str, Any] | None = None
            msum = state.get("mapping_summary")
            if msum is not None:
                mapping_info = {
                    "resseq_offset": int(offset_input.value),
                    "preferred_chain": str(pref_chain_sel.value or ""),
                    "allow_partial_override": bool(strict_override_chk.value),
                    "colouring_allowed": bool(state.get("mapping_gate_allowed", False)),
                    "colouring_gate_reason": str(state.get("mapping_gate_reason", "")),
                    "total_entities": int(msum.total_entities),
                    "exact_count": int(msum.exact_count),
                    "alias_count": int(msum.alias_count),
                    "name_consistent_count": int(msum.name_consistent_count),
                    "unverified_count": int(msum.unverified_count),
                    "mismatch_count": int(msum.mismatch_count),
                    "ambiguous_count": int(msum.ambiguous_count),
                    "unmatched_count": int(msum.unmatched_count),
                    "max_consecutive_mismatches": int(msum.max_consecutive_mismatches),
                }
            scientific_config: dict[str, Any] = {
                "ci_level": 0.95,
                "ci_interpretation": "nominal_moving_block_bootstrap_unadjusted_for_multiplicity",
                "color_mode": str(color_mode_sel.value or ""),
                "scale_info": dict(state.get("scale_info") or {}),
            }
            info = export_reproducible_bundle(
                state["result"],
                export_dir_input.value.strip() or str(DEFAULT_EXPORTS_DIR),
                bundle_name=export_name_input.value.strip(),
                structure_info=structure_info,
                mapping_info=mapping_info,
                scientific_config=scientific_config,
                allowed_roots=allowed_roots,
            )
            export_status_alert.alert_type = "success"
            export_status_alert.object = (
                f"**Exported reproducible bundle:** `{info['bundle_dir']}`  \n"
                f"**Files:** `{', '.join(info['files_written'])}`  \n"
                f"**`provenance.json` SHA-256:** `{info['provenance_sha256']}`  \n"
                f"**Verify CLI:** `decompstat-studio verify \"{info['bundle_dir']}\"`"
            )
        except Exception as exc:
            export_status_alert.alert_type = "danger"
            export_status_alert.object = f"**Export Error:** `{type(exc).__name__}: {exc}`"

    def _on_parameter_change(event) -> None:
        """Audit F-8 / P0-5 + Phase 2E B1: any parameter change permanently invalidates results.

        This covers displayed results, an in-flight accepted run (which is cancelled and whose
        late result must never populate the UI) and a completed result whose run identity is
        still pending display.
        """
        active = (
            state["result"] is not None
            or state["displayed_run_id"] is not None
            or state["accepted_run_id"] is not None
            or mgr.is_running
        )
        if not active:
            return
        if mgr.is_running:
            mgr.cancel()
        name = getattr(event, "name", "parameter")
        _invalidate_results(f"parameter '{name}' changed")

    demo_btn.on_click(_on_load_demo)
    load_paths_btn.on_click(_on_load_paths)
    tpl_btn.on_click(_on_toggle_template)
    run_btn.on_click(_on_run)
    cancel_btn.on_click(_on_cancel)
    remap_btn.on_click(lambda _e: _refresh_3d_mapping())
    export_btn.on_click(_on_export)
    trace_entity_sel.param.watch(_on_trace_entity, "value")
    unc_table.param.watch(_on_unc_table_select, "selection")
    res_3d_table.param.watch(_on_3d_table_select, "selection")
    viewer.param.watch(_on_viewer_select, "selected_key")
    viewer.param.watch(_on_viewer_unresolved, "unresolved_keys")
    viewer.param.watch(_on_viewer_init_error, "init_error")
    for _w in (sys_sel, state_sel, rep_sel, comp_sel, meth_a_sel, meth_b_sel, top_k_input, n_boot_input, seed_input):
        _w.param.watch(_on_parameter_change, "value")
    def _on_color_range_mode(event) -> None:
        manual_vmax_input.disabled = str(event.new) != "manual"
        _refresh_3d_mapping()

    for _w in (offset_input, pref_chain_sel, strict_override_chk, manual_vmax_input):
        _w.param.watch(lambda _e: _refresh_3d_mapping(), "value")
    color_range_mode_sel.param.watch(_on_color_range_mode, "value")
    pn.state.add_periodic_callback(_poll_tick, period=180)

    tabs = pn.Tabs(
        ("1. Data & Inventory", tab1),
        ("2. Uncertainty", tab2),
        ("3. Paired Diff", tab3),
        ("4. Rank Stability", tab4),
        ("5. 3D Viewer", tab5),
        ("6. Provenance & Export", tab6),
        dynamic=False,
        sizing_mode="stretch_width",
        stylesheets=[_TABS_STYLESHEET],
    )

    sidebar_items = [
        pn.pane.Markdown("### 1. Data & Structure"),
        demo_btn,
        pn.Card(
            data_path_input,
            meta_path_input,
            pdb_path_input,
            load_paths_btn,
            pn.pane.Markdown("*Or drag & drop local files:*"),
            upload_csv,
            upload_meta,
            upload_pdb,
            tpl_btn,
            title="Local Files & Upload",
            collapsed=True,
        ),
        pn.layout.Divider(),
        pn.pane.Markdown(
            "### 2. Analysis Controls\n"
            "<span style='font-size:11.5px;color:#475569'>Protocols map to canonical <code>method_id</code>; "
            "each run audits one replica at a time (no silent replica pooling).</span>"
        ),
        sys_sel,
        state_sel,
        rep_sel,
        comp_sel,
        meth_a_sel,
        meth_b_sel,
        pn.Row(top_k_input, seed_input),
        n_boot_input,
        run_btn,
        cancel_btn,
        progress_bar,
        job_status_md,
        mem_badge_md,
    ]

    if auto_load_demo and demo_csv.exists():
        _on_load_demo(None)

    template = pn.template.FastListTemplate(
        title=f"DecompStat Studio v{STUDIO_VERSION}",
        sidebar=sidebar_items,
        main=[tabs],
        accent_base_color="#0072B2",
        header_background="#0F172A",
        font="system-ui, -apple-system, Segoe UI, sans-serif",
        font_url="",
        theme_toggle=False,
        sidebar_width=305,
        design=_OfflineFastDesign,
    )
    return template
