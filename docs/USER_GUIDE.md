# DecompStat Studio User Guide (`v0.3.0rc10`)

This guide documents scientific conventions, input schemas, structural mapping rules, provenance verification, local security, and troubleshooting for **DecompStat Studio**.

---

## 1. Scientific Purpose & Component Boundaries

DecompStat Studio provides an interactive, offline-capable graphical interface around the published **`decompstat==1.0.1`** statistical engine (`10.5281/zenodo.23954247`) for auditing MM/PBSA and MM/GBSA per-residue energy decomposition trajectories.

| Component | Role | Status |
|---|---|---|
| `decompstat==1.0.1` | Published statistical backend & CLI | Published (`10.5281/zenodo.23954247`) |
| `decompstat-mcp` `v0.1.1` | Read-only MCP server for AI assistants | Published (`10.5281/zenodo.25427271`) |
| `decompstat-studio` `v0.3.0rc10` | Local graphical workbench (this package) | Public beta release candidate |
| DecompStat-2 `polar` / AmberTools GB8 | Polar-response analysis & GPL-3.0 GB8 | **Excluded** from this release |

All statistical estimators are called directly from `decompstat==1.0.1` without modification.

---

## 2. Installation, Launching & Stopping

### Installation (Python 3.11–3.13)

```bash
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install decompstat_studio-0.3.0rc10-py3-none-any.whl
```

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

### Supported-Format Matrix (`v0.3.0rc10`)

| Format / Writer Shape | Support Status | Notes & Refusal Policy |
|---|---|---|
| Canonical DecompStat Schema v0.1 (`.csv`, `.csv.gz` + `.yaml`/`.json`) | **Supported** | Unchanged primary format; verified against `decompstat==1.0.1` |
| AMBER `MMPBSA.py` per-frame binding `DELTAS:` total per-residue CSV (`idecomp=1/2`, `dec_verbose=0`, `-deo`) **with `Location` column** | **Supported** | Preserves `Location` token verbatim as `res_1`, `res_2=DECOMP_PARTNER_ALL`, printed `TOTAL` verbatim; `Frame #` recorded as `amber_analysed_frame_ordinal`; component-sum validation tolerance `<= 1e-4 kcal/mol` (diagnostic only, never modifies printed `TOTAL`) |
| `gmx_MMPBSA` per-frame binding `DELTAS:` TDC per-residue CSV (`idecomp=1/2`, `dec_verbose=0`, `-deo`) | **Supported** | Handles quoted multiline titles, chain IDs (`R:A:ALA:1`), blank chains (`R::SER:3`), insertion codes (`R:B:GLY:2:A`), and non-consecutive trajectory frame indices (`gmx_trajectory_frame_index`); component-sum validation tolerance `<= 0.05 kcal/mol` (producer rounds terms independently to `0.01 kcal/mol`; printed `TOTAL` preserved verbatim) |
| Gzip-compressed supported native CSV (`.csv.gz`) | **Supported** | Bounded decompression up to 512 MiB; `.bz2`/`.xz`/`.zip` refused |
| Averaged-only summaries (`FINAL_DECOMP_MMPBSA.dat` from AMBER or `gmx_MMPBSA` 1.5/1.7) | **Refused (`AVERAGED_ONLY`)** | Requires per-frame `-deo` output; never fabricates time series from averages/SDs |
| Pairwise decomposition (`idecomp=3/4`, `Resid 1, Resid 2`) | **Refused (`UNSUPPORTED_PAIRWISE`)** | Out of v0.3.0 scope |
| Sidechain/backbone blocks (`SDC`/`BDC`, `dec_verbose=1/3`) | **Refused (`UNSUPPORTED_SDC_BDC`)** | Re-run with `dec_verbose=0` to export TDC-only per-frame data; never silently discards SDC/BDC |
| Multiple `DELTAS:` blocks, mixed GB+PB titles, or Mutant/Alanine-scan blocks | **Refused (`UNSUPPORTED_MULTI_BLOCK`)** | Supply one single-protocol, single-run file per input |
| Stability / non-binding runs (`Complex:`/`Receptor:`/`Ligand:` without `DELTAS:`) | **Refused (`NO_DELTAS_SECTION`)** | Binding decomposition required |
| ASCII pipe-aligned or tab-delimited tables | **Refused (`UNSUPPORTED_ASCII_TABULAR`)** | Export comma-separated `-deo` CSV |
| AMBER DELTAS lacking `Location` column or unknown/sentinel residue tokens | **Refused (`AMBIGUOUS_RESIDUE_IDENTITY`)** | Fail-closed against unverified residue identity |

### Scientific Invariants for Native Imports
- **Explicit user metadata required:** `System ID` (`system_id`), `State ID` (`state_id`), `Protocol ID` (stored in canonical `method_id`, e.g. `GB2`, `GB5`, `PB`), and `Replica ID` (`replica_id`, 1 file = 1 replica) must always be confirmed explicitly; never inferred from filenames.
- **No fabricated physical time:** `time_ps` is omitted unless explicitly supplied by the user.
- **Two-protocol comparison assembly:** Supply two native `-deo` CSV files in Tab 1 or via repeated `--input` / `--method-id` on `decompstat-studio import-native`. Duplicate `(system, state, replica, method)` groups are rejected; AMBER and `gmx_MMPBSA` residue tokens and frame semantics are never silently equated; `snapshots_shared_across_methods` defaults to **`false`** and requires explicit user confirmation + matching `(system, state, replica)`, compatible frame semantics, and overlapping snapshots before paired comparisons are allowed.
- **3D colouring safeguard:** For native imports, 3D residue colouring in Tab 5 is disabled fail-closed because residue name and number matches alone do not establish unambiguous biological correspondence to a PDB structure.
- **Provenance & replay:** Converted metadata stores every original file's basename, SHA-256, detected producer/format, conversion rules, warnings, and canonical CSV SHA-256; exported bundles propagate this provenance into `provenance.json` and remain fully verifiable via `decompstat-studio verify --replay`.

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
- **Uncertainty Encoding:** 95% CI width maps to ribbon/CA thickness (dual-channel mode) or viridis-derived sequential colour (`#31688E` → `#FDE725`).
- **No-data / unmapped / excluded residues:** Rendered distinctly as thin, translucent neutral slate (`#94A3B8`, opacity `0.48`) with no CA hotspot bead, never confused with `0.0 kcal/mol`.

---

## 6. Interpreting Nominal Uncertainty Intervals & Warnings

- **Moving-block bootstrap 95% CIs:** Computed by `decompstat.uncertainty.block_bootstrap_mean`. They account partially for lag autocorrelation via statistical inefficiency `g` and effective sample size `N_eff = N / g`, with block length derived from `g`.
- **Nominal & unadjusted:** Intervals are **nominal** and **not** corrected for multiple comparisons across residues. Do not treat `CI excludes 0` in Tab 3 as a multiplicity-adjusted hypothesis test.
- **Backend warnings:** Always inspect `g_backend` and `warning` (`short_series_uncertainty_exploratory`, `large_g_relative_to_n_interpret_ci_with_caution`) displayed in Tab 2, plot hover tooltips, 3D tooltips, `residue_uncertainty.csv`, and `report.html`.
- **`naive_sem_comparison_only`:** Shown strictly to illustrate how naive i.i.d. standard errors underestimate uncertainty under autocorrelation.

---

## 7. Provenance Bundles & Automated Verification

Each export writes a new, non-overwriting directory containing:
- `residue_uncertainty.csv`, `rank_stability.csv`, `paired_comparison.csv` (when paired), `rank_agreement.json` (when paired)
- `provenance.json` (`schema: "decompstat-studio-provenance-v0.3"`): Studio version & Git commit, `decompstat` and dependency versions, input dataset/metadata SHA-256 digests, optional PDB filename/SHA-256/CA count, `StructureMapper` parameters and class counts, scientific configuration, and output file SHA-256 digests
- `replay_cli.sh`, `replay_cli.ps1`, `replay_uncertainty.py`
- `report.html` (offline standalone HTML summary)

Verify any exported bundle from the terminal:

```bash
# Integrity check of all exported artifacts against provenance.json:
decompstat-studio verify /path/to/bundle

# Full input-hash + unmodified decompstat==1.0.1 numerical replay verification:
decompstat-studio verify /path/to/bundle \
  --data /path/to/data.csv \
  --meta /path/to/meta.yaml \
  --pdb /path/to/structure.pdb \
  --replay
```

`decompstat-studio verify` exits `0` only if every check passes, and exits non-zero (`1`) with an explicit diagnostic report on any missing file, checksum mismatch, or numerical replay discrepancy.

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
| mmCIF, multi-model PDBs, HETATM/ligand 3D colouring | Out of scope in `v0.3.0rc10` |
| DecompStat-2 polar-response (`polar`) or AmberTools GPL-3.0 GB8 | Excluded from `v0.3.0rc10` |
