# DecompStat Studio v0.3.1 — Draft Release Notes (Candidate, not yet published)

**Status:** frozen candidate for author review; **not published**. The public release remains
`v0.3.0rc10` (GitHub tag `v0.3.0rc10`, Zenodo DOI `10.5281/zenodo.25544837`) until separate explicit
author approval. Nothing in this release changes `decompstat==1.0.1`, the statistical estimators,
existing valid numerical results, DecompStat MCP, DecompStat-2, or previously published artifacts.

## Highlights

- **Default `gmx_MMPBSA` 1.7.x per-frame files now import (PRA-04).** Files written with
  `dec_verbose=1` or `3` (the current default since 1.7.0, containing `TDC` + `SDC` + `BDC` blocks in
  every section) are accepted. Studio validates every block and imports only the printed binding
  `DELTAS` TDC values; preview and provenance report the blocks found, the block used and the blocks
  not imported. `TDC` is never reconstructed from `SDC + BDC`, and the exact `dec_verbose` setting is
  never inferred.
- **Input integrity safeguards.** Truncated or section-inconsistent native files are refused instead
  of silently accepted with fewer frames; genuinely short, internally consistent datasets remain
  accepted. Output files can never alias or overwrite an original native input, even with
  `--overwrite` (resolved paths, symlinks, hardlinks and Windows path identity are all checked before
  writing).
- **Self-contained native-import bundles (PRA-03).** Exported bundles retain the converted canonical
  CSV (gzip) and metadata; `decompstat-studio verify <bundle> --replay` works after the session ended
  and temporary inputs were deleted.
- **Paired 3D mode corrected (PRA-01, PRA-02).** "Protocol difference in residue energy" mode uses
  the paired 95% interval width for thickness, legend, label and hover text, with its own scale.
  Missing paired results and missing top-k values stay missing (empty cell, no-data style), and the
  paired mode is disabled with an explanation when no paired results exist.
- **Rank stability caveat and warning (PRA-07).** A warning appears when a top-k residue has a
  per-residue statistical inefficiency `g` at least twice the aggregate `g` used for rank resampling.
  Rank intervals are described as nominal bootstrap quantiles, not calibrated coverage probabilities.
- **Wording and documentation.** "Protocol difference in residue energy" replaces "ΔΔE"; plain
  headings; native labels no longer repeat `DECOMP_PARTNER_ALL`; the trajectory trace is labelled
  "Trajectory Energy & Running Mean" with an explicit non-convergence note; added native-import
  quick-start guide (`docs/NATIVE_IMPORT_QUICKSTART.md`), `--rewrite-output` workaround and
  limitations, and improved Windows installer/uninstaller instructions.

## Upgrade notes

- No input-schema or output-column changes for existing datasets; previously accepted AMBER and
  `gmx_MMPBSA` files produce identical canonical CSV rows.
- AMBER `MMPBSA.py` files containing SDC/BDC blocks remain refused (`UNSUPPORTED_SDC_BDC`); re-export
  with `dec_verbose=0` and `-deo FINAL_DECOMP_MMPBSA.csv`.
- Optional temporal-order and structural-mapping safeguards are unchanged.
- Requires Python 3.11–3.13 and `decompstat==1.0.1` (unchanged pin).

## Verification (candidate)

- Focused regression tests for every fixed finding, the full repository test suite, the independent
  V031-V1 toolkit in a clean environment with the installed candidate wheel/sdist, exact numerical
  parity with `v0.3.0rc10` on existing reference data, native-import export replay after temporary
  input removal, and a rebuilt Windows standalone installer smoke test.
- Replay/verification evidence and SHA-256 manifest are stored with the candidate deliverables.
