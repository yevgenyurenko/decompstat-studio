# Phase 3B native-import fixtures

All files in this directory are small, legally redistributable fixtures for the
DecompStat Studio native AMBER `MMPBSA.py` / `gmx_MMPBSA` importer design
(Phase 3B-0, 20 Dec 2026). They are **design/test fixtures only** and are not
production implementation.

## Real, redistributable fixture

| File | Origin | License | Provenance |
|---|---|---|---|
| `real_zenodo20695206_FINAL_DECOMP_MMPBSA.dat` | Zenodo record 20695206, file `FINAL_DECOMP_MMPBSA.dat` (358,183 bytes; MD5 `309a7634dba0438dc112d49a8fb75531`, identical to the Zenodo file checksum) | CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/) | Wang, Xiuru (2026). *molecular dynamics simulations*. Zenodo. DOI 10.5281/zenodo.20695206 |

Attribution for the real fixture: data deposited by Xiuru Wang, DOI
10.5281/zenodo.20695206, licensed CC-BY-4.0. The file is copied byte-for-byte,
unmodified. It is an AMBER 24 `MMPBSA.py` `FINAL_DECOMP_MMPBSA.dat`
(idecomp=3, pairwise, CSV-format averaged summary, no per-frame `-deo` CSV).
It is used as a **negative** fixture: averaged-only output must be rejected by
the per-frame native importer with a clear, actionable message.

## Synthetic fixtures (no real scientific data)

These files were written from the verified upstream writer code formats
(AMBER `MMPBSA.py` 14.0/16.0; `gmx_MMPBSA` 1.5.0.3 and 1.7.x master) with
hand-made round numbers. They are released under CC0-1.0 (public domain
dedication) as part of this research artifact. They contain no third-party
data and no real molecular results.

| File | Simulated format | Purpose |
|---|---|---|
| `synthetic_amber_idecomp1_perframe.csv` | AMBER `MMPBSA.py` `-deo` per-frame CSV, idecomp=1, includes Complex + DELTAS sections, `Location` column in DELTAS | Supported happy-path parse (per-residue, TDC, TOTAL) |
| `synthetic_amber_idecomp3_pairwise_perframe.csv` | AMBER `MMPBSA.py` `-deo` per-frame CSV, idecomp=3, Complex + DELTAS sections, `Resid 1/Resid 2` labels | Pairwise parsing (deferred scope / parser readiness) |
| `synthetic_amber_idecomp1_averaged_only.dat` | AMBER `MMPBSA.py` `-do` averaged summary, CSV-format, with `Location` column | Must be detected and rejected as averaged-only |
| `synthetic_amber_verbose_SDC_BDC.csv` | AMBER `MMPBSA.py` `dec_verbose=1` per-frame CSV with TDC + SDC blocks | Must be rejected unless explicit TDC-only selection is supported |
| `synthetic_gmx_1.5_perframe.csv` | `gmx_MMPBSA` 1.5.0.3 `-deo` per-frame CSV, quoted title with embedded newline, TDC, 2-decimal values, residue labels `R:A:ALA:1` | Supported gmx happy-path parse; CSV quoted-newline handling |
| `synthetic_gmx_1.7_perframe_icode.csv` | `gmx_MMPBSA` 1.7.x `-deo` per-frame CSV with insertion-code label `R:B:GLY:2:A` and blank-chain label `R::SER:3`; frames 5, 7 | gmx residue identity with chain/insertion code; non-consecutive frame numbers |
| `synthetic_gmx_1.7_csv_format_summary.dat` | `gmx_MMPBSA` 1.7.x `-do` CSV-format averaged summary with 7 statistics per term (`Avg., SD(Prop.), SD, SEM(Prop.), SEM, Block SD, Block SEM`) | Must be detected as averaged-only and rejected; version-shape detection |
| `example_expected_canonical.csv` | Expected canonical DecompStat Schema v0.1 output for `synthetic_amber_idecomp1_perframe.csv` | Regression reference for exact field mapping |
| `example_expected_metadata.yaml` | Example canonical metadata sidecar with conservative flags | Shows required metadata fields and non-fabricated frame semantics |

## Checksums

See `SHA256SUMS.txt` and `manifest.json` in this directory. Hashes are
recomputed after final file edits.
