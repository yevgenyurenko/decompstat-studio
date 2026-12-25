# DecompStat Studio User Guide (`v0.3.1`)

This guide documents scientific conventions, input schemas, structural mapping rules, provenance verification, local security, and troubleshooting for **DecompStat Studio**.

---

## 1. Scientific Purpose & Component Boundaries

DecompStat Studio provides an interactive, offline-capable graphical interface around the published **`decompstat==1.0.1`** statistical engine (`10.5281/zenodo.23954247`) for auditing MM/PBSA and MM/GBSA per-residue energy decomposition trajectories.

| Component | Role | Status |
|---|---|---|
| `decompstat==1.0.1` | Published statistical backend & CLI | Published (`10.5281/zenodo.23954247`) |
| `decompstat-mcp` `v0.1.1` | Read-only MCP server for AI assistants | Published (`10.5281/zenodo.25427271`) |
| `decompstat-studio` `v0.3.1` | Local graphical workbench (this package) | Corrective maintenance release |
| DecompStat-2 `polar` / AmberTools GB8 | Polar-response analysis & GPL-3.0 GB8 | **Excluded** from this release |

All statistical estimators are called directly from `decompstat==1.0.1` without modification.

---

## 2. Installation, Launching & Stopping

### Installation (Python 3.11–3.13)

```bash
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install decompstat_studio-0.3.1-py3-none-any.whl
```

### Windows standalone installer (recommended for Windows users)

1. Download `DecompStat_Studio_Setup.exe` for v0.3.1 from the release assets page and save it locally.
2. Double-click the installer. The installer is **unsigned**, so Windows SmartScreen may show
   *"Windows protected your PC"*: click **More info → Run anyway** only after checking that the file
   matches the published SHA-256 checksum.
3. Choose the installation folder (per-user installation, no administrator rights required). Setup
   bundles a private Python runtime and all dependencies, and creates Start-menu and desktop shortcuts.
4. Launch **DecompStat Studio** from the Start menu or desktop shortcut. The local browser opens on the
   authenticated loopback URL (`http://127.0.0.1:5071/login?token=...`); the demo dataset is pre-loaded.
5. To stop Studio, close the console window or run **Stop DecompStat Studio** from the Start menu.
6. To uninstall, open **Settings → Apps → Installed apps → DecompStat Studio → Uninstall** (or
   *Add or remove programs*); the installer removes the application folder and runtime-generated
   `__pycache__` files. Exported bundles and your own input files are never touched by the uninstaller.

The standalone installer is rebuilt for every release candidate; verify the SHA-256 of the downloaded
`.exe` against the manifest published with the release before installing.

### Launching

```bash
decompstat-studio --show
# Equivalent explicit form using the browser-safe default port 5071:
decompstat-studio --port 5071 --cache-mb 512 --show
```

Key CLI options:
- `--host 127.0.0.1` — Loopback-only (`127.0.0.1`, `localhost`, `::1`); non-loopback addresses are rejected.
- `--port 5071` — Browser-safe default TCP port (avoids SIP port `5060`, which Chromium and Firefox block with `ERR_UNSAFE_PORT`). If another non-Studio service occupies the port, launch exits with code `3` instead of colliding or terminating foreign processes.
- `--cache-mb 512` — Bounded categorical DataFrame LRU cache budget (suitable for 16 GB workstations).
- `--workspace DIR` (repeatable) — Optional allowlist confining local file reads and exports to explicit directories (plus the bundled demo folder and session upload temp directory).
- `--no-demo` — Start without pre-loading the bundled synthetic 1PPB Thrombin demo.
- `--show` — Automatically open the authenticated `/login?token=...` URL in your default browser.

### Stopping safely

```bash
decompstat-studio stop
# Or specify a custom port:
decompstat-studio stop --port 5071
```

`stop` checks the user-private instance record in `~/.decompstat-studio/instances/port_<port>.json`, verifies the process PID, command line, and `/health` instance ID, and refuses to terminate unrelated processes. See `SECURITY.md` for full local security details.

---

## 3. Input Schema, Metadata & Large Files (>20 MiB)

### Canonical Schema v0.1

DecompStat Studio accepts canonical Schema v0.1 `.csv` and gzip-compressed `.csv.gz` tables (other compression formats such as `.bz2`, `.xz`, `.zip` are rejected before `pandas` ingestion), paired with a `.yaml`, `.yml`, or `.json` metadata sidecar.

Backend-required data columns (enforced verbatim by `decompstat.schema.REQUIRED_COLUMNS` / `decompstat.validate.validate_dataset`):
- `sample_id`, `system_id`, `state_id`, `method_id`, `res_1`, `res_2`, `energy_total`.

Optional canonical data columns (`decompstat.schema.OPTIONAL_COLUMNS`):
- `frame_id`, `replica_id`, `time_ps`, `energy_unit`, `component` (defaults to `"total"` when omitted).
- Native AMBER `MMPBSA.py` / `gmx_MMPBSA` imports emit `frame_id` and `replica_id` explicitly and omit `time_ps` so physical time is never fabricated.

Allowed metadata sidecar fields (unknown keys are rejected by `decompstat.schema.load_metadata`):
- **Required:** `schema_version: "0.1"`, `energy_unit` (`"kcal/mol"` or `"kJ/mol"`), `sign_convention` (`"negative_is_stabilizing"`), `snapshots_shared_across_methods` (`true` or `false` — never assume pairing unless snapshots are truly shared).
- **Optional:** `snapshot_definition` (free-text description of trajectory stride and pairing), `provenance` (nested mapping for dataset/system metadata; custom identifiers belong inside `provenance`, not as unsupported top-level keys). Click **Show Metadata Template** in the sidebar to copy a conservative starter template.

### Loading datasets exceeding 20 MiB

- **Browser drag-and-drop upload** is intentionally capped at **20 MiB** (1 MiB for metadata sidecars) to prevent unbounded browser/WebSocket memory growth. Uploaded files are stored in a per-session private temporary directory and deleted automatically when the browser session closes.
- **For datasets larger than 20 MiB** (for example, 412,500-row or multi-million-row trajectories), expand **Local Files & Upload** in the sidebar, enter the local filesystem path to your `.csv` or `.csv.gz` file directly, and click **Load Local Files**. DecompStat Studio validates the path, enforces bounded uncompressed streaming limits (`max_uncompressed_mb=512.0`), categorical-encodes repeated string columns to keep RAM compact (e.g. <25 MB for 412,500 rows), and displays the raw table via server-side remote pagination (50 rows/page).

---

## 3B. Native AMBER `MMPBSA.py` & `gmx_MMPBSA` Per-Frame Import & Supported-Format Matrix

DecompStat Studio shares a single native importer (`decompstat_studio.core.native_import`) between the **Tab 1 GUI** and the **`decompstat-studio import-native` CLI**. Detection is strictly content-based over full logical CSV records (supporting quoted embedded newlines); filename extensions are never trusted.

### Supported-Format Matrix (`v0.3.1`)

| Format / Writer Shape | Support Status | Notes & Refusal Policy |
|---|---|---|
| Canonical DecompStat Schema v0.1 (`.csv`, `.csv.gz` + `.yaml`/`.json`) | **Supported** | Unchanged primary format; verified against `decompstat==1.0.1` |
| AMBER `MMPBSA.py` per-frame binding `DELTAS:` total per-residue CSV (`idecomp=1/2`, `dec_verbose=0`, `-deo`) **with `Location` column** | **Supported** | Preserves `Location` token verbatim as `res_1`, `res_2=DECOMP_PARTNER_ALL`, printed `TOTAL` verbatim; `Frame #` recorded as `amber_analysed_frame_ordinal`; component-sum validation tolerance `<= 1e-4 kcal/mol` (diagnostic only, never modifies printed `TOTAL`) |
| `gmx_MMPBSA` 1.5/1.7 per-frame binding `DELTAS:` TDC per-residue CSV (`idecomp=1/2`, `-deo`) with `dec_verbose=0/2` (TDC only) | **Supported** | Handles quoted multiline titles, chain IDs (`R:A:ALA:1`), blank chains (`R::SER:3`), insertion codes (`R:B:GLY:2:A`), and non-consecutive trajectory frame indices (`gmx_trajectory_frame_index`); component-sum validation tolerance `<= 0.05 kcal/mol` (producer rounds terms independently to `0.01 kcal/mol`; printed `TOTAL` preserved verbatim) |
| `gmx_MMPBSA` 1.7.x per-frame file with `dec_verbose=1/3` (all sections contain `TDC`, `SDC` and `BDC` blocks), including the default `dec_verbose=1` output written automatically since 1.7.0 | **Supported (v0.3.1 / PRA-04)** | Section-aware parser imports **only the printed binding `DELTAS` TDC block**; `SDC`/`BDC` blocks are structurally validated (frame/residue coverage and `SDC+BDC≈TDC` totals within 0.05 kcal/mol) and never used to reconstruct TDC. Preview and provenance report `blocks_found`, `block_used=TDC`, `blocks_unused=[SDC, BDC]`. `dec_verbose` 0/2 and 1/3 are byte-identical producer outputs, so the exact setting is never inferred |
| Gzip-compressed supported native CSV (`.csv.gz`) | **Supported** | Bounded decompression up to 512 MiB; `.bz2`/`.xz`/`.zip` refused |
| Averaged-only summaries (`FINAL_DECOMP_MMPBSA.dat` from AMBER or `gmx_MMPBSA` 1.5/1.7) | **Refused (`AVERAGED_ONLY`)** | Requires per-frame `-deo` output; never fabricates time series from averages/SDs |
| Pairwise decomposition (`idecomp=3/4`, `Resid 1, Resid 2`) | **Refused (`UNSUPPORTED_PAIRWISE`)** | Out of v0.3.x scope |
| AMBER `MMPBSA.py` sidechain/backbone blocks (`dec_verbose=1/3`) | **Refused (`UNSUPPORTED_SDC_BDC`)** | Re-run with `dec_verbose=0` and `-deo FINAL_DECOMP_MMPBSA.csv` to export TDC-only per-frame data; SDC/BDC are never silently discarded |
| Truncated or section-inconsistent native files (frame coverage differs between Complex/Receptor/Ligand/DELTAS, incomplete/duplicated/reordered blocks, missing rows, headers or columns) | **Refused (`INCOMPLETE_SECTION_COVERAGE`, `INCOMPLETE_BLOCK_COVERAGE`, `INCOMPLETE_RECTANGULAR_COVERAGE`, `MALFORMED_ROW`, …)** | Compared across actual frame identifiers (never assuming consecutive frame numbers); genuinely short but internally consistent files are accepted |
| Output path aliasing an original native input (same path, resolved path, symlink/hardlink or Windows case-insensitive identity) | **Refused (`OUTPUT_ALIASES_INPUT`)** | Applies with and without `--overwrite`; checks run before any output is written |
| Multiple `DELTAS:` blocks, mixed GB+PB titles, Mutant/Alanine-scan blocks, or unrecognized block headings | **Refused (`UNSUPPORTED_MULTI_BLOCK`)** | Supply one single-protocol, single-run file per input |
| Stability / non-binding runs (`Complex:`/`Receptor:`/`Ligand:` without `DELTAS:`) | **Refused (`NO_DELTAS_SECTION`)** | Binding decomposition required |
| ASCII pipe-aligned or tab-delimited tables | **Refused (`UNSUPPORTED_ASCII_TABULAR`)** | Export comma-separated `-deo` CSV |
| AMBER DELTAS lacking `Location` column or unknown/sentinel residue tokens | **Refused (`AMBIGUOUS_RESIDUE_IDENTITY`)** | Fail-closed against unverified residue identity |

### Native-import quick-start: from `gmx_MMPBSA` output to your first figure

1. **Locate the per-frame file.** Since `gmx_MMPBSA` 1.7.0 the per-frame decomposition CSV is written
   automatically next to `FINAL_RESULTS_MMPBSA.dat` (default `dec_verbose=1`, which now contains
   `TDC` + `SDC` + `BDC` blocks in every section). Both default and `dec_verbose=0/2/3` files are
   accepted by Studio v0.3.1.
2. **Preview from the command line (optional but recommended):**
   `decompstat-studio import-native --input FINAL_DECOMP_MMPBSA.csv --inspect-only`
   This prints the detected format, frames, residues, `blocks_found / block_used / blocks_unused`, and
   refuses damaged files without writing anything.
3. **Convert with explicit metadata** (never inferred from filenames):
   ```bash
   decompstat-studio import-native \
     --input FINAL_DECOMP_MMPBSA.csv \
     --system-id MY_SYSTEM --state-id bound_complex --replica-id R1 --method-id GB2 \
     --out-dir ./studio_inputs --output-stem my_system_gb2
   ```
   Or use **Tab 1 → Import Native AMBER MMPBSA.py / gmx_MMPBSA Per-Frame Output** in the GUI: paste
   the path, click **Preview Native File(s)**, confirm the metadata fields, then **Convert & Load**.
   Choose a persistent output directory if you want the canonical files kept outside the session.
4. **Run the analysis** (sidebar): choose protocol(s), `top_k`, bootstrap replicates and seed, then
   click **Run DecompStat Analysis**. Open Tab 2 (uncertainty), Tab 3 (paired protocol difference) and
   Tab 4 (rank stability) to inspect results.
5. **Export and replay:** in Tab 6 click **Export Reproducible Provenance Bundle**. Native-import
   bundles retain the converted canonical CSV (gzip) and metadata inside the bundle, so
   `decompstat-studio verify <bundle> --replay` succeeds later even after the original session ended
   and temporary inputs were removed.
6. **If a file is refused, read the code and remedy.** An averaged `.dat` summary cannot be repaired;
   use the `--rewrite-output` workaround below when a `gmx_MMPBSA` per-frame file must be regenerated
   instead of repeating the whole calculation.

#### `gmx_MMPBSA --rewrite-output` workaround and its limitations

For `gmx_MMPBSA` 1.7.x runs whose per-frame output must be regenerated (for example to obtain a clean
TDC-only file), `gmx_MMPBSA` can rewrite its `FINAL_*` output files from the existing temporary files
**without repeating the MD or the calculation**:

1. **Back up** your existing `FINAL_*` outputs first (the rewrite replaces them).
2. Edit `_GMXMMPBSA_info`: set `dec_verbose = 0` (or `2`) in the input parameters stored there.
3. Run `gmx_MMPBSA --rewrite-output` (with the same working directory/temporary files still present).
4. Re-import the regenerated per-frame CSV into Studio.

Limitations: the command **overwrites existing `FINAL_*` files**; it requires the original temporary
files of the run to still exist; it never changes any printed TDC values; and Studio never rewrites
your `gmx_MMPBSA` files automatically. With v0.3.1 the default 1.7.x file with `dec_verbose=1` is
already accepted, so this workaround is needed only for remaining refusal cases. Studio always
refuses to write an output file that would alias or overwrite one of your original native input files,
even with `--overwrite`.

### Scientific Invariants for Native Imports
- **Explicit user metadata required:** `System ID` (`system_id`), `State ID` (`state_id`), `Protocol ID` (stored in canonical `method_id`, e.g. `GB2`, `GB5`, `PB`), and `Replica ID` (`replica_id`, 1 file = 1 replica) must always be confirmed explicitly; never inferred from filenames.
- **No fabricated physical time:** `time_ps` is omitted unless explicitly supplied by the user.
- **Two-protocol comparison assembly:** Supply two native `-deo` CSV files in Tab 1 or via repeated `--input` / `--method-id` on `decompstat-studio import-native`. Duplicate `(system, state, replica, method)` groups are rejected; AMBER and `gmx_MMPBSA` residue tokens and frame semantics are never silently equated; `snapshots_shared_across_methods` defaults to **`false`** and requires explicit user confirmation + matching `(system, state, replica)`, compatible frame semantics, and overlapping snapshots before paired comparisons are allowed.
- **3D colouring safeguard:** For native imports, 3D residue colouring in Tab 5 is disabled fail-closed because residue name and number matches alone do not establish unambiguous biological correspondence to a PDB structure.
- **Provenance & replay:** Converted metadata stores every original file's basename, SHA-256, detected producer/format, `blocks_found` / `block_used` / `blocks_unused`, conversion rules, warnings, and canonical CSV SHA-256; exported bundles propagate this provenance into `provenance.json`, retain the converted canonical CSV (gzip) and metadata for native imports, and remain fully verifiable via `decompstat-studio verify --replay` after the original session has ended.

---

## 4. Temporal-Order Policy (M2 & DSS-006)

Moving-block bootstrap uncertainty depends on the chronological order of snapshots along each trajectory:

1. **Standard monotonic series:** Every populated temporal column (`frame_id` and/or `time_ps`) must contain complete, finite numeric values that are strictly monotonically increasing along the backend's canonical sample order for every analysed entity. Non-consecutive strictly increasing integer `frame_id` values (for example, `gmx_MMPBSA` stride frames `5, 7, 11`) are valid.
2. **Omitted optional temporal columns:** Datasets that omit optional `time_ps` (such as native AMBER/`gmx_MMPBSA` imports) or leave an optional temporal column completely blank across the analysed group are validated on any populated temporal column without fabricating timestamps.
3. **Constant placeholder `time_ps` (allowed with explicit warning):** Some trajectory converters emit a complete, finite constant placeholder `time_ps` (for example `0.0` on every row) while preserving a complete, strictly monotonically increasing `frame_id` for every entity. DecompStat Studio detects this specific case, emits a clear diagnostic warning in the UI and `provenance.json`, and allows analysis based on the valid `frame_id` order.
4. **Fail-closed refusal:** Missing/blank or non-numeric/non-finite entries inside any populated `frame_id` or `time_ps` column are **never** silently discarded; along with duplicate values, partial duplicates, non-monotonic steps, or scrambled ordering along any entity in the analysed slice, they cause the run to **fail closed** with an error listing the affected entities.

---

## 5. Molecular Mapping Rules & Fail-Closed Safeguards (M1 & DSS-001)

When a local `.pdb` file is loaded, `StructureMapper` parses protein `CA` atoms (`ATOM` records) and classifies every analysed `res_1` entity into one of six explicit categories. **Explicitly chain-qualified identifiers** (such as `A:ARG:120`, `B:GLY:11`, `R:B:GLY:11`, `R:B:GLY:2:A`, `H:TYR60A`, or explicit blank-chain `_:ARG:44` / `R::SER:3`) **never fall back to another chain** when their declared chain/position is absent from the PDB; only genuinely chainless identifiers (such as `TYR60A` or `GLY45`) may resolve against a preferred chain or a unique PDB candidate.

| Classification | Meaning | Colourable? |
|---|---|---|
| `exact` | Chain (if present), residue number (+ explicit offset), insertion code, and 3-letter residue name match the PDB exactly | Yes (when gate passes) |
| `alias` | Matches an explicit force-field protonation/variant alias (`HIS/HID/HIE/HIP/HSD/HSE/HSP`, `CYS/CYX/CYM`, `ASP/ASH`, `GLU/GLH`, `LYS/LYN`, `MET/MSE`) | Yes (when gate passes) |
| `unverified` | Entity identifier lacks a residue name (e.g., `H:57` or `385`); chemical identity cannot be confirmed | **Never** |
| `mismatch` | Position exists in PDB, but the 3-letter residue name disagrees | **Never** |
| `ambiguous` | Multiple PDB candidates match or multiple entities collapse to one PDB residue | **Never** |
| `unmatched` | No PDB protein CA residue exists at that position (e.g., ligands or out-of-range residues) | **Never** |

### Fail-closed colouring gate

- **Default:** Any `mismatch` or `ambiguous` entity disables 3D colouring across the structure and expands the `StructureMapper` audit card.
- **Explicit numbering offset:** You may supply a known integer offset (for example, `+10`), which is recorded in `provenance.json`. Offsets are **never** auto-guessed.
- **Explicit partial override (isolated conflicts only):** Ticking the override checkbox enables colouring **only for `name-consistent` (`exact`/`alias`) residues** when conflicts are isolated (for example, a single point mutation between simulation and crystal PDB). It **refuses** to enable colouring whenever systematic numbering conflicts are detected:
  - conflicts outnumber `name-consistent` residues, OR
  - two or more consecutive PDB-order residues within a chain are mismatched, OR
  - three or more mismatches occur within a chain at a conflict rate $\ge 10\%$.

This prevents coincidental residue-name collisions in renumbered or shifted structures (such as `GLY` hitting another `GLY`) from being presented as verified structural correspondence.

### 3D Visual Encoding & Legends

- **Energy Colour Scale:** Auto-scaled symmetrically (`±max|E|` over mapped residues) or fixed via **Manual symmetric cap**. Diverging colourblind-safe palette: blue (`#0072B2`, stabilizing) → light neutral (`#F5F5F5`, `0`) → vermilion (`#D55E00`, destabilizing).
- **Uncertainty Encoding:** 95% CI width maps to ribbon/CA thickness (dual-channel mode) or viridis-derived sequential colour (`#31688E` → `#FDE725`). In **Protocol difference in residue energy** mode the thickness is driven by the **paired** 95% interval width (`ci_high − ci_low` from `paired_comparison.csv`), scaled separately from the primary interval; the legend, selected-residue label and hover text report the paired values.
- **No-data / unmapped / excluded residues:** Rendered distinctly as thin, translucent neutral slate (`#94A3B8`, opacity `0.48`) with no CA hotspot bead, never confused with `0.0 kcal/mol`. Missing paired results (residue not compared) and missing top-k probabilities stay missing (table cells are empty, not `0`), are drawn in this no-data style, and the paired 3D mode is disabled with an explanation when a run has no paired comparison results.

---

## 6. Interpreting Nominal Uncertainty Intervals & Warnings

- **Moving-block bootstrap 95% CIs:** Computed by `decompstat.uncertainty.block_bootstrap_mean`. They account partially for lag autocorrelation via statistical inefficiency `g` and effective sample size `N_eff = N / g`, with block length derived from `g`.
- **Nominal & unadjusted:** Intervals are **nominal** and **not** corrected for multiple comparisons across residues. Do not treat `CI excludes 0` in Tab 3 as a multiplicity-adjusted hypothesis test.
- **Backend warnings:** Always inspect `g_backend` and `warning` (`short_series_uncertainty_exploratory`, `large_g_relative_to_n_interpret_ci_with_caution`) displayed in Tab 2, plot hover tooltips, 3D tooltips, `residue_uncertainty.csv`, and `report.html`.
- **Nominal rank intervals:** Rank intervals (`rank_ci_low`, `rank_ci_high`) and top-k inclusion probabilities are **nominal** bootstrap quantiles computed with one block length derived from the per-snapshot mean energy over all residues. They are **not** calibrated coverage probabilities: when a few slowly fluctuating hotspots move against a fast background, the shared block length can be much smaller than the hotspots' own statistical inefficiency and the nominal 95% rank intervals can be substantially too narrow. Use them as a stability description for this trajectory, not as a probability that a residue is a true hotspot.
- **Rank-dependence warning (PRA-07):** When at least one top-`k` residue has a per-residue statistical inefficiency `g` at least **twice** the aggregate `g` used for rank resampling, Studio prints an explicit warning in the warnings panel, exports and report (with the flagged residues and both `g` values). The designed estimator is unchanged; the warning is a diagnostic, not a correction.
- **Running-mean trace:** The trajectory plot in Tab 2 shows the per-snapshot energy and its running mean only. A flat running mean does **not** prove convergence.
- **`naive_sem_comparison_only`:** Shown strictly to illustrate how naive i.i.d. standard errors underestimate uncertainty under autocorrelation.

---

## 7. Provenance Bundles & Automated Verification

Each export writes a new, non-overwriting directory containing:
- `residue_uncertainty.csv`, `rank_stability.csv`, `paired_comparison.csv` (when paired), `rank_agreement.json` (when paired)
- `provenance.json` (`schema: "decompstat-studio-provenance-v0.3"`): Studio version & Git commit, `decompstat` and dependency versions, input dataset/metadata SHA-256 digests, optional PDB filename/SHA-256/CA count, `StructureMapper` parameters and class counts, scientific configuration, and output file SHA-256 digests
- `replay_cli.sh`, `replay_cli.ps1`, `replay_uncertainty.py`
- `report.html` (offline standalone HTML summary)
- **For native imports (PRA-03, v0.3.1):** the converted canonical CSV (gzip-compressed) and its metadata are retained inside the bundle (for example `my_system_gb2_canonical.csv.gz` and `my_system_gb2_canonical_metadata.yaml`) and listed in `provenance.json` under `bundled_inputs` / `input_bundling`. They are checksum-verified and used automatically by `verify --replay`.

Verify any exported bundle from the terminal:

```bash
# Integrity check of all exported artifacts against provenance.json:
decompstat-studio verify /path/to/bundle

# Native-import bundle: uses the bundled converted CSV/metadata retained in the bundle
# (no --data/--meta needed; works after the session ended and temporary inputs were removed):
decompstat-studio verify /path/to/bundle --replay

# Canonical (non-native) dataset: keep the original input files; verify hashes and replay:
decompstat-studio verify /path/to/bundle \
  --data /path/to/data.csv \
  --meta /path/to/meta.yaml \
  --pdb /path/to/structure.pdb \
  --replay
```

`decompstat-studio verify` exits `0` only if every check passes, and exits non-zero (`1`) with an explicit diagnostic report on any missing file, checksum mismatch, or numerical replay discrepancy. Canonical (non-native) datasets are **not** copied into bundles; their `provenance.json` states plainly which original files must be kept to verify and replay.

---

## 8. WebGL Troubleshooting

Tab 5 uses locally bundled `3Dmol.js` (WebGL). If the viewer displays a **3D molecular viewer failed to initialize** alert:

1. **Enable browser hardware acceleration** (Chrome/Edge: `Settings → System → Use graphics acceleration when available`; Firefox: `Settings → Performance`).
2. **Remote / headless / VM environments:** Launch Chromium/Chrome with software WebGL (`--use-gl=angle --use-angle=swiftshader --enable-webgl --ignore-gpu-blocklist`).
3. **GPU driver blocklist:** Update graphics drivers or check `chrome://gpu` / `about:support` for WebGL status.
4. **All statistical tabs (Tabs 1–4 and Tab 6)** operate independently of WebGL and remain fully usable even when WebGL is unavailable.

---

## 9. Supported & Unsupported Scenarios

| Scenario | Support Status |
|---|---|
| Schema v0.1 per-residue decomposition (`.csv`, `.csv.gz`), including >20 MiB local files | Supported |
| Multi-chain PDBs, blank-chain Amber/cpptraj PDBs, PDB insertion codes | Supported (when residue names match) |
| Constant placeholder `time_ps` with complete strictly monotonic `frame_id` | Supported (with explicit warning) |
| Pairwise decompositions (multiple `res_2` per `res_1`) | Full tables, plots & exports; 3D residue colouring disabled with explanation |
| Renumbered/mismatched PDB structures without known explicit offset | Fail-closed (3D colouring disabled) |
| Nameless residue identifiers (`H:57`, `385`) in 3D | Unverified (never coloured) |
| mmCIF, multi-model PDBs, HETATM/ligand 3D colouring | Out of scope in `v0.3.1` |
| DecompStat-2 polar-response (`polar`) or AmberTools GPL-3.0 GB8 | Excluded from `v0.3.1` |
