# DecompStat Studio (`v0.3.1` — Beta Maintenance Release)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25639057.svg)](https://doi.org/10.5281/zenodo.25639057)
[![GitHub Release](https://img.shields.io/badge/Release-v0.3.1%20(Beta)-orange)](https://github.com/yevgenyurenko/decompstat-studio/releases/tag/v0.3.1)

**DecompStat Studio** is a local, offline-capable scientific workbench for statistical auditing, protocol comparison, rank-stability analysis, and uncertainty-aware 3D molecular visualization of MM/PBSA and MM/GBSA per-residue energy decompositions.

All statistical estimators are delegated verbatim to the published, unmodified **`decompstat==1.0.1`** scientific backend ([DOI: 10.5281/zenodo.23954247](https://doi.org/10.5281/zenodo.23954247)).

> ### Download Windows x64 Standalone Installer (No Python, WSL, Admin Rights, or Internet Required)
>
> **[Download `DecompStat_Studio_Setup.exe` (v0.3.1, 80.68 MiB)](https://github.com/yevgenyurenko/decompstat-studio/releases/download/v0.3.1/DecompStat_Studio_Setup.exe)** — or browse all release files on the **[v0.3.1 GitHub Release page](https://github.com/yevgenyurenko/decompstat-studio/releases/tag/v0.3.1)** and **[Zenodo Archive (`10.5281/zenodo.25639057`)](https://doi.org/10.5281/zenodo.25639057)**.
>
> - **SHA-256:** `8bafc3fc3f03a18124fa93ca7d532978ec374887902b8eed83704f16fd157c0c` (84,601,217 bytes)
> - **SmartScreen note:** This beta installer is not code-signed with a commercial Authenticode certificate, so Windows Defender SmartScreen may display an "unknown publisher" prompt. Verify the SHA-256 checksum above before running.
> - **Installed CLI verification:** Run `DecompStat_Studio_CLI.bat verify <bundle_dir> --replay` from the installation folder to verify exported provenance bundles offline.

![DecompStat Studio 3D Uncertainty Viewer](docs/screenshots/decompstat_studio_3d_viewer.png)
*Synchronized residue decomposition table and locally bundled `3Dmol.js` 3D viewer showing simultaneous energy colour and 95% confidence-interval thickness encoding on Thrombin (`1PPB`).*

> ### What's New in `v0.3.1` (25 December 2026)
> - **Default `gmx_MMPBSA` 1.7.x per-frame import (PRA-04):** Accepts `dec_verbose=1/3` files containing `TDC` + `SDC` + `BDC` blocks, importing only the printed binding `DELTAS` TDC values and reporting all blocks found/used in preview and provenance.
> - **Input integrity safeguards:** Rejects truncated or section-inconsistent native files and refuses to overwrite or alias original inputs even with `--overwrite`.
> - **Self-contained native-import bundles (PRA-03):** Exported bundles retain the compressed canonical CSV and metadata so `decompstat-studio verify <bundle> --replay` works after temporary inputs are removed.
> - **Corrected paired 3D mode (PRA-01, PRA-02):** "Protocol difference in residue energy" mode uses paired 95% interval widths with its own scale and preserves missing values as empty/no-data.
> - **Rank stability caveat and warning (PRA-07):** Warns when a top-k residue has per-residue inefficiency `g` ≥ 2× the aggregate `g` used for rank resampling; intervals are labelled as nominal bootstrap quantiles.
> - **Known limitations (non-blocking):**
>   - **R-1:** A native TDC-only file truncated inside its final numeric value can sometimes remain syntactically valid.
>   - **R-2:** Native bundle convenience replay scripts may require explicit input and metadata filenames when the bundled canonical CSV is compressed. The supported recommended method remains: `decompstat-studio verify <bundle> --replay`.
>   - **R-3:** The molecular viewer may occasionally become blank. Click **Reset View** to restore the structure if this occurs. Observed during manual Firefox/Windows acceptance; subsequent residue selection did not reproduce it. Root cause remains unconfirmed.

> **Relationship to the DecompStat ecosystem**
> - **`decompstat` (`v1.0.1`, DOI `10.5281/zenodo.23954247`):** Published deterministic Python library and CLI implementing autocorrelation-aware moving-block bootstrap uncertainty, strictly paired protocol comparison, rank stability, and cross-protocol rank agreement.
> - **`decompstat-mcp` (`v0.1.1`, [GitHub](https://github.com/yevgenyurenko/decompstat-mcp), DOI `10.5281/zenodo.25427271`):** Published Model Context Protocol (MCP) server exposing read-only `decompstat==1.0.1` analysis tools to AI assistants.
> - **`decompstat-studio` (this package, `v0.3.1`, DOI `10.5281/zenodo.25639057`):** Standalone local graphical workbench (`Panel` + `Bokeh` + locally bundled `3Dmol.js`) for direct native AMBER `MMPBSA.py` / `gmx_MMPBSA` per-frame import, interactive exploration, synchronized 3D visualization, and verifiable provenance bundle exports.

---

## Scientific Scope & Explicit Disclosures

- **MIT License** (`LICENSE`, `THIRD_PARTY_NOTICES.md`). Locally bundled `3Dmol.js` (`v3.0.0`, commit `5d569687e18daca0846aba4daf975776a8553e7e`) is redistributed under its BSD-3-Clause license; zero external CDN or internet access is required at runtime.
- **No modified or duplicated estimators:** Moving-block bootstrap means and CIs, statistical inefficiency ($g$), effective sample size ($N_{\text{eff}}$), naive SEM comparison, paired comparisons, rank stability, and rank agreement are computed exclusively by `decompstat==1.0.1`.
- **Nominal uncertainty intervals:** Moving-block bootstrap 95% confidence intervals partially account for temporal autocorrelation along a trajectory, are **nominal**, and are **unadjusted for multiple testing**. Do not interpret them as calibrated frequentist coverage guarantees across arbitrary correlation regimes.
- **Fail-closed structural mapping:** Residue colouring requires verified residue-type consistency between entity identifiers and the loaded PDB file. For native AMBER/`gmx_MMPBSA` imports, 3D colouring is disabled by default because residue names and numbers alone do not establish verified biological correspondence. Universal compatibility across renumbered, multi-model, mmCIF, or ligand/HETATM structures is **not** claimed.
- **Excluded components:** DecompStat-2 polar-response (`polar`) functionality and GPL-3.0 AmberTools22 GB8 routines are **not** included in this release.

---

## Key Capabilities

1. **1. Data & Inventory:** Canonical Schema v0.1 validation via `decompstat==1.0.1`, direct fail-closed native AMBER `MMPBSA.py` / `gmx_MMPBSA` per-frame (`-deo`) import and 2-protocol assembly, dataset inventory, scientific safeguard warnings, bounded categorical LRU cache (`--cache-mb`), and remote-paginated raw data explorer (50 rows/page). Supports local `.csv` / `.csv.gz` datasets exceeding 20 MiB without browser upload overhead.
2. **2. Uncertainty:** Mean residue energy with nominal 95% moving-block bootstrap CIs, per-entity `g`, `N_eff`, `block_length`, backend `g_backend` and `warning` codes, `naive_sem_comparison_only`, and per-entity trajectory convergence plots.
3. **3. Paired Diff:** Strictly paired `target − ref` $\Delta\Delta E$ forest plot and table preserving `snapshots_shared_across_methods` and single-replica safeguards.
4. **4. Rank Stability:** Hotspot rank uncertainty whiskers, `top_k_probability` bars, cross-protocol Spearman $\rho$ and Top-$k$ Jaccard scatter plot, and CLI-mirroring entity-coverage warnings.
5. **5. 3D Viewer:** Simultaneous energy colour and 95% CI-width thickness encoding in locally bundled `3Dmol.js`, numeric colour/thickness legends synchronized to the active colour map, distinct translucent slate rendering for no-data/unmapped residues, bidirectional `Table ↔ 3D` selection (including multi-chain PDBs, blank chain IDs, and insertion codes), and an identity-strict `StructureMapper` audit panel.
6. **6. Provenance & Export:** Non-overwriting (`O_CREAT | O_EXCL`) bundles containing CSV/JSON results, `provenance.json` (`decompstat-studio-provenance-v0.3` with commit, dependency versions, input & PDB SHA-256 digests, native source hashes, mapping parameters/counts, and scientific settings), `replay_cli.sh`, `replay_cli.ps1`, `replay_uncertainty.py`, offline `report.html`, and an automated `decompstat-studio verify` CLI command.

---

## Quick Start for Computational Chemists

Requires **Python 3.11–3.13** (no AMBER, GROMACS, or external database installation required).

### 1. Create an isolated Python environment and install

**Linux / macOS:**

```bash
python3 -m venv decompstat-studio-env
source decompstat-studio-env/bin/activate
python -m pip install --upgrade pip
pip install decompstat_studio-0.3.1-py3-none-any.whl
```

**Windows (PowerShell):**

```powershell
py -3 -m venv decompstat-studio-env
.\decompstat-studio-env\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install decompstat_studio-0.3.1-py3-none-any.whl
```

> `pyproject.toml` pins the exact published scientific backend (`decompstat==1.0.1` via its canonical Zenodo wheel URL with SHA-256 digest verification), so a standard non-editable `pip install` resolves and verifies all scientific dependencies automatically. You may also install from the source archive (`pip install decompstat_studio-0.3.1.tar.gz`).

### 2. Launch the local graphical workbench

```bash
decompstat-studio --show
```

This starts a strictly local loopback server on browser-safe port **`5071`** (`http://127.0.0.1:5071/login?token=...`) and opens it automatically in your default browser with the bundled synthetic Thrombin `1PPB` demonstration ready to explore.

To stop only DecompStat Studio's verified local instance:

```bash
decompstat-studio stop
```

### Editable developer installation

```bash
pip install -e ".[dev]"
python -m playwright install chromium   # Required only for browser E2E tests
```

---

## Local Security Model

See **[SECURITY.md](SECURITY.md)** for full details. In summary:

- **Loopback-only & browser-safe port `5071`:** Binds strictly to `127.0.0.1` (non-loopback hosts are rejected) on port `5071` (avoiding browser-blocked SIP port `5060`).
- **Per-launch access token:** Every launch prints a one-time authenticated URL (`http://127.0.0.1:5071/login?token=...`). Visiting `/login?token=...` sets an `HttpOnly; SameSite=Strict` signed session cookie; unauthenticated HTTP requests, WebSocket connections (`/ws`), and static asset requests (`/assets/*`) are rejected (`302`/`403`).
- **Optional workspace confinement:** Pass `--workspace /path/to/data` (repeatable) to restrict local file loading and exports to explicit directories.
- **Safe port detection & scoped stop:** Launch exits with code `3` if an unrelated local service occupies the target port; `decompstat-studio stop` refuses to terminate foreign processes.
- **Platform launchers:**
  - Windows: `Launch_DecompStat_Studio.bat`, `Stop_DecompStat_Studio.bat`, and `launcher/Launch_DecompStat_Studio_Silent.vbs`.
  - Linux / macOS: `launcher/launch_decompstat_studio.sh` and `launcher/stop_decompstat_studio.sh`.

---

## Native AMBER `MMPBSA.py` & `gmx_MMPBSA` Per-Frame Import

DecompStat Studio directly imports per-frame total per-residue binding `DELTAS` CSVs (`idecomp=1/2`, `dec_verbose=0`, exported with `-deo FINAL_DECOMP_MMPBSA.csv`) from:
- **AMBER `MMPBSA.py`** (per-frame binding `DELTAS` total per-residue CSV with the `Location` column), and
- **`gmx_MMPBSA`** (per-frame binding `DELTAS` `TDC` per-residue CSV, including chain IDs, blank chains, insertion codes, quoted multiline titles, and non-consecutive trajectory frame indices).

### GUI Workflow (Tab 1: Data & Inventory)
Expand **Import Native AMBER MMPBSA.py / gmx_MMPBSA Per-Frame Output (-deo CSV)** in Tab 1 to select one or two native `-deo` CSV files, click **Detect & Preview Native File(s)**, confirm explicit metadata (`System ID`, `State ID`, `Protocol ID (method_id)`, `Replica ID`), and click **Convert & Load Native Dataset(s)** to assemble a validated canonical dataset without manually editing or concatenating CSVs. `snapshots_shared_across_methods` defaults to `false` and must be explicitly confirmed before paired comparisons are enabled.

### CLI (`decompstat-studio import-native`)

```bash
# Inspect a native file before conversion:
decompstat-studio import-native --input FINAL_DECOMP_MMPBSA.csv --inspect-only

# Assemble a two-protocol comparison dataset from two native -deo per-frame CSVs:
decompstat-studio import-native \
  --input gb2_FINAL_DECOMP_MMPBSA.csv --method-id GB2 \
  --input gb5_FINAL_DECOMP_MMPBSA.csv --method-id GB5 \
  --system-id MY_COMPLEX --state-id bound_complex --replica-id R1 \
  --out-dir ./canonical_out \
  --snapshots-shared-across-methods   # Omit unless snapshots truly correspond across protocols
```

**Explicitly refused fail-closed:** averaged-only `.dat` summaries (never fabricates time series from averages/SDs), pairwise decompositions (`idecomp=3/4`), sidechain/backbone blocks (`SDC`/`BDC`), multi-block or mutant files, non-binding runs without `DELTAS:`, ASCII/tab layouts, and ambiguous residue tokens (including AMBER DELTAS without `Location`). For native imports, 3D residue colouring is disabled by default because residue name and number matches alone do not establish unambiguous biological correspondence to a PDB structure.

---

## Demonstration Workflow & Public Reference Data

1. Click **Load Demo (Thrombin 1PPB + PDB)** (pre-loaded by default from bundled package resources; synthetic energies paired with CC0 RCSB `1PPB.pdb`).
2. In the sidebar, review **Primary Protocol (`method_id`, Ref)** and **Compare Protocol (Target, Optional)**, then click **Run DecompStat Analysis** to populate Tabs 2–6.
3. In **Tab 5 (`5. 3D Viewer`)**, click any residue in the table or directly on a CA bead/ribbon in the 3D viewer to test bidirectional selection (including insertion codes such as `H:60A`, `H:60D`, `L:1A`, `L:14A`).
4. In **Tab 6 (`6. Provenance & Export`)**, click **Export Reproducible Provenance Bundle** (defaults to user-writable `~/DecompStat_Studio_Exports`, configurable via `DECOMPSTAT_STUDIO_EXPORT_DIR`), then verify the bundle from the command line:

```bash
decompstat-studio verify ~/DecompStat_Studio_Exports/<bundle_name>
# Optional: also verify input/PDB hashes and execute full decompstat==1.0.1 replay:
decompstat-studio verify ~/DecompStat_Studio_Exports/<bundle_name> \
  --data path/to/data.csv --meta path/to/meta.yaml --pdb path/to/structure.pdb --replay
```

### Real public reference datasets (not redistributed in this repository)

To validate against the published CC-BY-4.0 Diclofenac–COX2 (`10.5281/zenodo.22045660`) and 412,500-row RC5 BRAF (`10.5281/zenodo.24034056`) datasets, acquire and SHA-256 verify them with:

```bash
python scripts/fetch_public_references.py --cache-dir .cache/public_refs
```

---

## Documentation

- **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)** — Full scientific & practical guide (input schemas, native import format matrix, >20 MiB local loading, strict molecular mapping rules, temporal-order policy, nominal CI interpretation, provenance verification, WebGL troubleshooting)
- **[SECURITY.md](SECURITY.md)** — Local loopback security model, trust boundaries, and vulnerability reporting
- **[CHANGELOG.md](CHANGELOG.md)** — Version history
- **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)** — Third-party licenses and `3Dmol.js` BSD-3-Clause provenance

---

## Testing & Verification

```bash
ruff check src tests scripts
cffconvert --validate -i CITATION.cff
pytest -v
python tests/e2e_playwright_studio.py /tmp/studio_e2e_out
```

Set `STUDIO_REQUIRE_PUBLIC_REF=1` together with `STUDIO_REF_DICLO_CSV`, `STUDIO_REF_DICLO_META`, `STUDIO_REF_BRAF_CSV`, and `STUDIO_REF_BRAF_META` (as populated by `scripts/fetch_public_references.py`) to enforce real-dataset CLI parity tests without skipping.

---

## Citation & License

- **License:** MIT (`LICENSE`). Third-party software notices and exact `3Dmol.js` BSD-3-Clause provenance are in `THIRD_PARTY_NOTICES.md`.
- **Citation metadata:** `CITATION.cff` (Author: Yevgen Yurenko, ORCID [`0009-0003-9252-4791`](https://orcid.org/0009-0003-9252-4791)).
- **Zenodo Software Archive (`v0.3.1`):** Version DOI [`10.5281/zenodo.25639057`](https://doi.org/10.5281/zenodo.25639057) | Concept DOI [`10.5281/zenodo.25544836`](https://doi.org/10.5281/zenodo.25544836).
