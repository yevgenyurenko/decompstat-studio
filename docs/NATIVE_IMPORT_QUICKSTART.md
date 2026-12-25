# Native-Import Quick Start (v0.3.1)

*A one-page guide from `gmx_MMPBSA` or AMBER `MMPBSA.py` output to your first figure.*

## 1. Which file do I need?

- **`gmx_MMPBSA` 1.7.x:** the per-frame decomposition CSV written automatically next to
  `FINAL_RESULTS_MMPBSA.dat` (default `dec_verbose=1`, containing `TDC`, `SDC` and `BDC` blocks), or
  a `dec_verbose=0/2/3` file. All of these are accepted.
- **AMBER `MMPBSA.py`:** the per-frame `DELTAS` file written with `dec_verbose=0` and the `Location`
  column.
- Averaged-only summaries (`.dat` with `Avg./Std. Dev./Block SEM`) are refused: they cannot be
  converted into a time series.

## 2. Preview (writes nothing)

```bash
decompstat-studio import-native --input FINAL_DECOMP_MMPBSA.csv --inspect-only
```

Check the output: frames, residues, `blocks_found / block_used / blocks_unused`, and any refusal
code with its remediation. For `gmx_MMPBSA` 1.7.x files with sidechain/backbone blocks you should see
`Block used: TDC | Blocks not imported: SDC, BDC`.

## 3. Convert with explicit metadata

Metadata is **never** inferred from filenames:

```bash
decompstat-studio import-native \
  --input FINAL_DECOMP_MMPBSA.csv \
  --system-id MY_SYSTEM --state-id bound_complex --replica-id R1 --method-id GB2 \
  --out-dir ./studio_inputs --output-stem my_system_gb2
```

For two protocols (paired comparison), repeat `--input` and `--method-id`. Add
`--snapshots-shared-across-methods` only when you are certain both files share the same integer
frame snapshots.

The same workflow is available in the GUI: **Tab 1 → Import Native AMBER MMPBSA.py / gmx_MMPBSA
Per-Frame Output** → paste path → **Detect & Preview Native File(s)** → confirm metadata →
**Convert & Load Native Dataset(s)**.

## 4. Analyse

Choose protocols, `top_k`, bootstrap replicates and seed in the sidebar, then click **Run DecompStat
Analysis**. Tabs 2–4 show uncertainty, paired protocol differences and rank stability. Native
imports keep 3D colouring disabled by default.

## 5. Export and verify later

Tab 6 → **Export Reproducible Provenance Bundle**. Native-import bundles retain the converted
canonical CSV (gzip) and metadata inside the bundle, so this succeeds after the session ended:

```bash
decompstat-studio verify <bundle_dir> --replay
```

## 6. If a `gmx_MMPBSA` file must be regenerated instead

`gmx_MMPBSA --rewrite-output` can rewrite `FINAL_*` outputs from the existing temporary files
without repeating the calculation:

1. Back up your existing `FINAL_*` files (the rewrite **overwrites** them).
2. Set `dec_verbose = 0` (or `2`) in `_GMXMMPBSA_info`.
3. Run `gmx_MMPBSA --rewrite-output` in the original working directory (temporary files must still
   exist).
4. Re-import the regenerated per-frame CSV.

The workaround is manual: Studio never modifies your `gmx_MMPBSA` files, and Studio itself never
writes an output file that would overwrite one of your original native inputs (even with
`--overwrite`).

## Common refusal codes

| Code | Meaning | Remedy |
|---|---|---|
| `AVERAGED_ONLY` | Only averaged summary statistics present | Use the per-frame `-deo` CSV |
| `UNSUPPORTED_PAIRWISE` | Pairwise `idecomp=3/4` decomposition | Use `idecomp=1/2` |
| `UNSUPPORTED_SDC_BDC` | AMBER `dec_verbose=1/3` blocks or inconsistent gmx blocks | Re-export `dec_verbose=0` |
| `INCOMPLETE_SECTION_COVERAGE` | Sections disagree on frame coverage (truncation) | Re-export a complete file |
| `INCOMPLETE_BLOCK_COVERAGE` / `INCONSISTENT_BLOCK_TOTALS` | Missing/extra `SDC`/`BDC` block or `SDC+BDC ≠ TDC` | Re-export an unmodified file |
| `OUTPUT_ALIASES_INPUT` | Output path would overwrite the native input | Change `--out-dir` or `--output-stem` |

See `docs/USER_GUIDE.md` for the full format matrix, provenance details and scientific caveats.
