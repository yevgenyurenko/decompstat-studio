# Changelog

All notable changes to **DecompStat Studio** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [0.3.1] — 2026-12-25 (corrective maintenance candidate)

### Added
- **PRA-04 — native `gmx_MMPBSA` 1.7.x per-frame import (`dec_verbose` 1/3):** Section-aware parser validates every `TDC`/`SDC`/`BDC` block in `Complex:`, `Receptor:`, `Ligand:` and `DELTAS:` and imports **only the printed binding `DELTAS` `TDC` block**. Printed energies, frame identifiers, residue identifiers and row order are preserved verbatim; `TDC` is never reconstructed from `SDC + BDC`. Preview (CLI `--inspect-only --json` and GUI preview) and provenance/metadata report `blocks_found`, `block_used=TDC` and `blocks_unused=[SDC, BDC]`. The exact `dec_verbose` setting is never inferred (0/2 and 1/3 formats are byte-identical). AMBER `MMPBSA.py` SDC/BDC refusal, averaged-only, pairwise and multi-block/mutant refusals are unchanged.
- **Input integrity:** Native files that are demonstrably truncated or inconsistent across sections are refused (`INCOMPLETE_SECTION_COVERAGE`, `INCOMPLETE_BLOCK_COVERAGE`, `INCONSISTENT_BLOCK_TOTALS`, …). Frame coverage is compared across native sections using actual frame identifiers (no assumption of consecutive frame numbers); genuinely short but internally consistent datasets are accepted. Output paths that alias or overwrite any original input file (resolved path, symlink/hardlink or Windows case-insensitive identity) are refused with `OUTPUT_ALIASES_INPUT` before anything is written, including with `--overwrite`.
- **PRA-03 — self-contained native-import bundles:** Exported bundles for native imports retain the converted canonical CSV (gzip) and metadata; `decompstat-studio verify <bundle> --replay` uses them automatically after the session ends and temporary inputs are removed. Canonical (non-native) bundles state plainly which original files must be kept.
- **PRA-07 — rank-stability diagnostic warning:** When a top-`k` residue has a per-residue statistical inefficiency `g` at least twice the aggregate `g` used for rank resampling, a warning is added to the warnings panel, exports and `report.html` (and `rank_g_diagnostic` in the result). No estimator changed.
- **Documentation:** concise native-import quick-start guide, `gmx_MMPBSA --rewrite-output` workaround and overwrite limitations, improved Windows standalone installer instructions, nominal rank-interval wording.
- **Draft release notes:** `docs/RELEASE_NOTES_v0.3.1.md`.

### Fixed
- **PRA-01 — paired 3D thickness:** The 3D view mode now called *Protocol difference in residue energy* uses the paired 95% interval width (`ci_high − ci_low` from `paired_comparison.csv`) for ribbon/CA thickness, legend, selected-residue label and hover text, with a separate paired scale (`paired_ci_max`). Other modes are unchanged.
- **PRA-02 — missing values:** Missing paired results and missing top-k probabilities remain missing (`None`, empty table cells) and are drawn in the neutral *no data* style; the paired 3D mode is disabled with an explanation when a run has no paired comparison results.
- **PRA-05 / PRA-06:** Paired overlap message now reports the true counts (`80 shared snapshots, 48 residues (none dropped)`) instead of a raw backend dictionary; rank agreement reads the backend's `n_common_pairs` field.
- **PRA-14 / PRA-18:** Wording corrections: "Protocol difference in residue energy" instead of "ΔΔE"; plain headings without backend function names; native labels no longer repeat `DECOMP_PARTNER_ALL`; trajectory trace titled "Trajectory Energy & Running Mean" with an explicit note that a flat running mean does not prove convergence.

### Unchanged scientific invariants
- `decompstat==1.0.1` pin and all estimators; existing valid numerical results; DecompStat MCP; DecompStat-2; previously published GitHub and Zenodo artifacts.

---

## [0.3.0rc10] — 2026-12-22

### Fixed (Consolidated Pre-Release Audit Remediation — DSS-001 through DSS-007 & X8)
- **DSS-001 (No cross-chain fallback in `StructureMapper`):** Explicitly chain-qualified identifiers (`B:GLY:11`, `R:B:GLY:11`, `R:B:GLY:2:A`, `A:ARG:44`, `H:TYR60A`, and explicit blank-chain `_:ARG:44` / `R::SER:3`) now match strictly within their declared chain and never fall back to another chain when absent; added 5-part `ROLE:CHAIN:RESNAME:RESSEQ:ICODE` and blank-chain `ROLE::RESNAME:RESSEQ` parsing; updated obsolete cross-chain test expectations and added unit + browser regression checks.
- **DSS-002 (Undefined Spearman statistics on constant rankings):** Handled backend-returned `None` `spearman_rho` / `spearman_pvalue` cleanly in Tab 4 KPI markdown (`N/A — undefined, constant input ranking`), rank-agreement scatter title, and `verify_exported_bundle(..., replay=True)` without substituting `0.0` or leaving a partially populated UI with an enabled export button; preserved valid Jaccard statistics, plots, and exports.
- **DSS-003 (Pre-initialization WebGL fault-injection E2E test):** Installed the deterministic `$3Dmol.createViewer` failure stub via `context.add_init_script(...)` prior to `page.goto(...)` so Tab 5's `Mol3DViewer` triggers the real initialization error path (`webgl-createViewer`) alongside the normal WebGL positive control.
- **DSS-004 (Verifiable release commit provenance in wheel/sdist/source archive):** Added `src/decompstat_studio/_build_info.py` with `.gitattributes` `export-subst` and `setup.py` `build_py`/`sdist` hooks so installed wheels, sdists, and frozen `git archive` snapshots embed and export the exact 40-character source commit SHA (or `<sha>+dirty` for uncommitted builds) without mutating the source tree or fabricating hashes.
- **DSS-005 (Schema documentation alignment):** Updated `docs/USER_GUIDE.md` to match `decompstat.schema` exactly (`REQUIRED_COLUMNS`, `OPTIONAL_COLUMNS` including optional `time_ps` omitted by native imports, and allowed metadata fields without unsupported top-level `dataset_id`).
- **DSS-006 (Fail-closed temporal completeness validation):** Stopped silently discarding missing/blank or non-numeric entries in populated `frame_id`/`time_ps` columns during `analysed_temporal_order_violations` and load-time diagnostics, while preserving omitted `time_ps`, valid non-consecutive strictly increasing `frame_id`, and complete constant placeholder `time_ps` with strictly monotonic `frame_id`.
- **DSS-007 (Backend SHA-256 integrity across installation routes):** Added `#sha256=3fcc3899e0190398d8140caf89694ef33acabfea99d23410fc4e89cce33842dd` to the `decompstat==1.0.1` Zenodo wheel dependency in `pyproject.toml`, matching `requirements.txt`.
- **X8 (Observable native-preview synchronization in Playwright E2E):** Added explicit `wait_for(timeout=UI_WAIT_MS)` waits for `-deo`, `amber_mmpbsa`, and `SUPPORTED` in `tests/e2e_playwright_studio.py` so preview-body checks never race with alert rendering.

---

## [0.3.0rc9] — 2026-12-22

### Fixed (Viewport E2E Auto-Scroll Settle — X7)
- **X7 (Bounded observable wait for application auto-scroll in viewport E2E):** Wrapped both read-only `_in_viewport_visible(...)` assertions in `tests/e2e_phase3d_viewports_and_default_port.py` with a bounded `_wait_until(..., timeout_s=5.0)` helper (zero Playwright scrolling) so genuine application-triggered smooth `scrollIntoView` settles cleanly on macOS `1280×720` while preserving all viewport geometry requirements verbatim.

---

## [0.3.0rc8] — 2026-12-22

### Fixed (Complete E2E Fixed-Delay Audit & Non-Stale 3D Synchronization — X6)
- **X6 (Non-stale 3D viewer synchronization & full E2E sleep audit):** Replaced the fixed `wait_for_timeout(1500)` at `blank_chain_demo_coloured` (line 730) with an observable `wait_for_function` requiring `getColouredKeys().length > 0 && keys.every(k => k.startsWith('_:'))` (proving the viewer reflects the current blank-chain analysis rather than stale keys), and replaced remaining assertion-gating fixed delays across both `tests/e2e_playwright_studio.py` (demo 3D `H:` check, Tab 2 repopulation, Diclofenac 0-key/StructureMapper check, native import/export invalidation, live-cancel `n_boot` commit) and `tests/e2e_phase3d_viewports_and_default_port.py` (Tab 6/Tab 1/native-card transitions) with bounded condition-based waits. Zero changes to `src/` logic, scientific backend, or functional assertions.

---

## [0.3.0rc7] — 2026-12-22

### Fixed (Playwright E2E Observable Synchronization — X5)
- **X5 (Observable post-run tab & input synchronization across E2E harnesses):** Audited `tests/e2e_playwright_studio.py` and `tests/e2e_phase3d_viewports_and_default_port.py` and replaced remaining raw `.fill()` calls and fixed `wait_for_timeout(500)`/`(600)` post-run tab checks (lines 821–831) with `_fill_and_commit()` and bounded, condition-based `wait_for(timeout=UI_WAIT_MS)` waits on Tab 3 paired comparison (`GB5 − GB2`, `Paired comparison`) and Tab 5 native 3D safeguard (`3D colouring disabled for native MMPBSA.py / gmx_MMPBSA import`), preserving all functional assertions verbatim with zero `src/` logic changes.

---

## [0.3.0rc6] — 2026-12-21

### Fixed (Playwright Desktop E2E Harness Synchronization — X4)
- **X4 (Observable `TextInput` commit & bounded Windows UI wait in Playwright E2E):** Confirmed from Attempt 2 diagnostics (`Native dataset converted & loaded` rendered cleanly in the application UI) that X4 was purely a Playwright/Panel test-harness synchronization & Windows 2-vCPU software-WebGL timeout issue, not an application defect. Added `_fill_and_commit()` (`fill` + `Tab` blur + `expect(locator).to_have_value()` + `expect(locator).not_to_be_focused()`, zero arbitrary sleeps) and bounded `UI_WAIT_MS` (`60s` Windows / `20s` POSIX) in `tests/e2e_playwright_studio.py`, preserving all functional assertions verbatim.

---

## [0.3.0rc5] — 2026-12-21

### Fixed (Cross-Platform Hosted CI Remediation — X1–X3)
- **X1 (Canonical session temp directory path):** Canonicalized `SessionTempManager._ensure_root()` and `make_subdir()` with `.resolve()` in `src/decompstat_studio/core/security.py`, eliminating macOS `/var` vs `/private/var` symlink and Windows 8.3 short-path (`RUNNER~1`) mismatches while preserving `0o700` permissions and containment checks.
- **X2 (Cross-platform binary/line-ending preservation):** Added `.gitattributes` marking `src/decompstat_studio/assets/**` and `tests/fixtures/**` as `binary` (and source/data files LF) so Windows checkouts with `core.autocrlf=true` preserve exact asset and fixture SHA-256 checksums.
- **X3 (Environment-scoped DecompStat CLI resolver):** Added `resolve_decompstat_cli_cmd()` in `src/decompstat_studio/core/exporters.py` (shared with parity/regression tests) to locate `decompstat` strictly within the active Python environment (`sysconfig.get_path("scripts")`, `sys.executable` directory / Windows `Scripts/`, or verified `[sys.executable, "-m", "decompstat.cli"]`), never falling back to an arbitrary `PATH` executable and failing closed if absent.

---

## [0.3.0rc4] — 2026-12-21

### Fixed (CI & Test Infrastructure Remediation — CI-1–CI-4)
- **CI-1 (Published Zenodo `24034056` BRAF archive paths & safe extraction):** Updated `scripts/fetch_public_references.py` to match the exact published member paths inside `DecompStat_RC5_ZENODO_FINAL_DOC_CORRECTION_20261107.zip` (`canonical/BRAF_RUN1.csv.gz` and `canonical/BRAF_RUN1_metadata.json`) with verified SHA-256 digests and zip-slip/symlink extraction guards.
- **CI-2 (Bounded HTTP retries & single prefetch stage):** Added bounded exponential-backoff HTTP retries (`--max-retries`, `--timeout`) and fail-closed `--offline-only` SHA-256 verification to `scripts/fetch_public_references.py`, plus a single `prefetch-references` job in `.github/workflows/ci.yml` and `.github/workflows/e2e-desktop.yml` distributing verified datasets via workflow artifacts without simultaneous Zenodo downloads.
- **CI-3 (macOS 3D mouse-picking camera-settle readiness):** Added observable WebGL camera-stability polling across animation frames before genuine mouse clicks in `tests/e2e_playwright_studio.py`, with bounded diagnostic retry recording every attempt transparently (zero JS selection callbacks, zero assertion weakening).
- **CI-4 (Windows screenshot timeout):** Added bounded screenshot helper (`timeout=90000, animations="disabled"`) across Playwright E2E scripts so 2-vCPU software-WebGL desktop runners complete the full E2E and multi-viewport suites cleanly.

---

## [0.3.0rc3] — 2026-12-21

### Fixed (Phase 3C Acceptance Remediation — U1–U5)
- **U1 (Browser-safe default port):** Replaced browser-restricted SIP port `5060` (`ERR_UNSAFE_PORT` in Chromium/Firefox) with loopback port **`5071`** consistently across `cli.py` (`serve` and `stop` defaults), Windows/Linux/macOS launchers, documentation, and tests.
- **U2 (Multi-viewport tab visibility):** Shortened workspace tab labels and added Shadow-DOM-aware wrapping tab-strip CSS so all 6 tabs—including **6. Provenance & Export**—remain visible and clickable without horizontal clipping across `1280×720`, `1440×900`, and `1920×1080` viewports.
- **U3 (Native-import metadata layout):** Replaced cramped 3-column metadata rows in Tab 1 with clean 2-column rows, concise non-overlapping labels, explicit placeholders, and contextual help so zero label overlap occurs across desktop viewports.
- **U4 (Immediate preview visibility):** Added an inline status badge adjacent to **Detect & Preview Native File(s)**, visually framed the preview summary panel, and added automatic scroll-into-view on preview so detection/refusal feedback is immediately noticeable without manual scrolling.
- **U5 (Terminology & contextual help):** Harmonized **Protocol (`method_id`)** terminology across the sidebar, native import card, Tab 3, Tab 4, and user documentation, and added concise inline explanations of required metadata fields and native-import terms while preserving conservative fail-closed native-import 3D safeguards verbatim.

### Added
- `SECURITY.md` documenting local loopback security controls, threat model, and vulnerability reporting.
- `CHANGELOG.md` included in source distributions (`MANIFEST.in`).
- Automated Playwright regression checks for default-port (`5071`) launch without `--port` overrides and multi-viewport (`1280×720`, `1440×900`, `1920×1080`) layout/overlap/preview invariants.

### Changed
- Aligned hosted GitHub Actions CI matrix to **Windows, Linux, and macOS × Python 3.11–3.13**.
- Updated installation instructions in `README.md` and `docs/USER_GUIDE.md` for computational chemists using the browser-safe default port `5071`.

---

## [0.3.0rc2] — 2026-12-20

### Added
- Direct fail-closed native per-frame importer (`decompstat_studio.core.native_import`) shared between Tab 1 GUI and `decompstat-studio import-native` CLI for:
  - AMBER `MMPBSA.py` per-frame binding `DELTAS` total per-residue CSV (`idecomp=1/2`, `dec_verbose=0`, `-deo`) with `Location` column.
  - `gmx_MMPBSA` per-frame binding `DELTAS` `TDC` per-residue CSV (chain IDs, blank chains, insertion codes, quoted multiline titles, non-consecutive trajectory frames).
- Two-protocol comparison assembly in GUI and CLI without manual CSV concatenation, preserving separate replica identities and defaulting `snapshots_shared_across_methods=false`.
- Explicit fail-closed refusal for averaged-only `.dat` summaries, pairwise (`idecomp=3/4`), sidechain/backbone (`SDC`/`BDC`), multi-block/mutant files, non-binding runs, ASCII/tabular layouts, and ambiguous residue tokens.
- Conservative fail-closed 3D colouring disablement for native imports and extended `provenance.json` recording original source file SHA-256 digests and conversion rules.

---

## [0.3.0rc1] — 2026-12-20

### Added
- Per-launch 256-bit access token authentication (`HttpOnly; SameSite=Strict` session cookie), loopback-only binding, safe port collision detection (exit code `3`), and scoped `decompstat-studio stop`.
- Clean non-editable wheel and source distribution packaging with bundled `3Dmol-min.js` (`v3.0.0`, BSD-3-Clause, verified SHA-256) and synthetic Thrombin `1PPB` demo.
- `provenance.json` (`decompstat-studio-provenance-v0.3`) and automated `decompstat-studio verify [--replay]` CLI verification.
- Fail-closed `StructureMapper` systematic numbering-conflict refusal (M1) and constant placeholder `time_ps` diagnostic policy (M2).
- Documented local-path loading workflow for datasets exceeding `20 MiB` within bounded categorical RAM, plus `README.md`, `docs/USER_GUIDE.md`, `THIRD_PARTY_NOTICES.md`, `CITATION.cff`, and GitHub Actions CI workflows.

---

## [0.2.2] — 2026-12-19

### Added
- Initial verified local MVP integrating unmodified `decompstat==1.0.1` (`10.5281/zenodo.23954247`) with `Panel`, `Bokeh`, and locally bundled `3Dmol.js` across 6 scientific workbench tabs, strict run-identity invalidation, live worker cancellation, and non-overwriting bundle exports.
