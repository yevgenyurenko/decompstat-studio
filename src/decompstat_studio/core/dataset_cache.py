"""Layer-3 bounded LRU DatasetCache with categorical RAM compression & per-slice materialization (Guardrail #2)."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import pathlib
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
import yaml
from decompstat.io import normalize_dataframe
from decompstat.schema import Metadata, load_metadata
from decompstat.validate import summarize_inventory, validate_dataset

ALLOWED_DATA_SUFFIXES = (".csv", ".csv.gz")
ALLOWED_META_SUFFIXES = (".yaml", ".yml", ".json")
MAX_META_BYTES = 1 * 1024 * 1024  # 1 MiB
CATEGORICAL_COLS = (
    "sample_id",
    "system_id",
    "state_id",
    "replica_id",
    "method_id",
    "res_1",
    "res_2",
    "component",
    "energy_unit",
)


class _StrictSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader rejecting duplicate keys, anchors/aliases, and explicit non-standard tags."""


def _reject_duplicate_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate metadata key detected: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_StrictSafeLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _reject_duplicate_mapping)


def _scan_yaml_safety(raw_bytes: bytes) -> None:
    """Reject YAML anchors, aliases, and explicit tags prior to loading."""
    text = raw_bytes.decode("utf-8")
    for tok in yaml.scan(text, Loader=yaml.SafeLoader):
        if isinstance(tok, (yaml.AnchorToken, yaml.AliasToken)):
            raise ValueError("YAML anchors and aliases are disallowed for security.")
        if isinstance(tok, yaml.TagToken):
            raise ValueError("Explicit YAML tags are disallowed for security.")


def _load_json_no_dups(raw_bytes: bytes) -> dict[str, Any]:
    def hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"Duplicate JSON metadata key detected: {k!r}")
            out[k] = v
        return out

    data = json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=hook)
    if not isinstance(data, dict):
        raise ValueError("Metadata file must contain a top-level mapping/object.")
    return data


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_bounded_csv_bytes(data_path: pathlib.Path, max_uncompressed_bytes: int) -> bytes:
    """Read strictly .csv or .csv.gz with hard compressed and decompressed byte caps."""
    low = data_path.name.lower()
    if not any(low.endswith(s) for s in ALLOWED_DATA_SUFFIXES):
        raise ValueError("Only .csv and .csv.gz datasets are supported.")

    raw_size = data_path.stat().st_size
    if raw_size > max_uncompressed_bytes:
        raise ValueError(
            f"Input file exceeds size limit ({raw_size / (1024**2):.1f} MiB > {max_uncompressed_bytes / (1024**2):.1f} MiB)."
        )

    if low.endswith(".csv.gz"):
        with data_path.open("rb") as fh:
            magic = fh.read(2)
        if magic != b"\x1f\x8b":
            raise ValueError("File ends with .csv.gz but does not have valid gzip magic bytes.")
        chunks: list[bytes] = []
        total = 0
        with gzip.open(data_path, "rb") as gz:
            while True:
                buf = gz.read(1024 * 1024)
                if not buf:
                    break
                total += len(buf)
                if total > max_uncompressed_bytes:
                    raise ValueError(
                        f"Decompressed .csv.gz exceeds limit ({max_uncompressed_bytes / (1024**2):.1f} MiB)."
                    )
                chunks.append(buf)
        return b"".join(chunks)

    # Plain .csv: reject disguised compressed archives (gzip/bz2/xz/zip)
    raw = data_path.read_bytes()
    if raw[:2] == b"\x1f\x8b" or raw[:3] == b"BZh" or raw[:6] == b"\xfd7zXZ\x00" or raw[:4] == b"PK\x03\x04":
        raise ValueError("File has .csv extension but contains compressed archive magic bytes.")
    return raw


def _validate_and_load_metadata(meta_path: pathlib.Path) -> Metadata:
    low = meta_path.name.lower()
    if not any(low.endswith(s) for s in ALLOWED_META_SUFFIXES):
        raise ValueError("Metadata file must have .yaml, .yml, or .json extension.")
    raw = meta_path.read_bytes()
    if len(raw) > MAX_META_BYTES:
        raise ValueError(f"Metadata file exceeds 1 MiB limit ({len(raw)} bytes).")
    if low.endswith(".json"):
        _load_json_no_dups(raw)
    else:
        _scan_yaml_safety(raw)
        parsed = yaml.load(raw.decode("utf-8"), Loader=_StrictSafeLoader)
        if not isinstance(parsed, dict):
            raise ValueError("Metadata YAML must contain a top-level mapping.")
    # Delegate canonical Schema v0.1 validation directly to unmodified decompstat==1.0.1
    return load_metadata(meta_path)


def _check_temporal_and_replica_warnings(df: pd.DataFrame) -> list[str]:
    """Check non-monotonic/duplicate frame_id or time_ps **for every (group x entity) series**.

    Phase 2C (audit F-4): the Phase 2B implementation inspected only the first entity of each
    group, so a scrambled non-first entity passed silently.  Every entity series is now checked.
    """
    warnings_out: list[str] = []
    grp_cols = [c for c in ("system_id", "state_id", "replica_id", "method_id", "component") if c in df.columns]
    ent_cols = [c for c in ("res_1", "res_2") if c in df.columns]
    key_cols = grp_cols + ent_cols
    if not key_cols:
        return warnings_out

    non_mono_cols: list[str] = []
    dup_cols: list[str] = []
    invalid_cols: list[str] = []
    placeholder_time_notes: list[str] = []
    n_series: int | None = None
    n_non_mono = 0
    n_dup = 0

    def _is_blank_or_na(s: pd.Series) -> pd.Series:
        if pd.api.types.is_numeric_dtype(s):
            return s.isna()
        return s.isna() | (s.astype(str).str.strip() == "")

    # First evaluate frame_id so we know whether a constant placeholder time_ps can be safely ignored (Phase 3A M2).
    frame_id_strictly_monotonic = False
    if "frame_id" in df.columns:
        f_vals = pd.to_numeric(df["frame_id"], errors="coerce")
        f_valid = f_vals.notna() & np.isfinite(f_vals.to_numpy(dtype="float64"))
        if int(f_valid.sum()) >= 2:
            ftmp = df.loc[f_valid, key_cols].copy()
            ftmp["_v"] = f_vals[f_valid].to_numpy(dtype="float64")
            fgrp = ftmp.groupby(key_cols, sort=False, observed=True)["_v"]
            fdiffs = fgrp.diff()
            f_neg = (fdiffs < 0).groupby([ftmp[c] for c in key_cols], sort=False, observed=True).any()
            f_zer = (fdiffs == 0).groupby([ftmp[c] for c in key_cols], sort=False, observed=True).any()
            # Strictly monotonic across all series when every series has >=2 valid frame_id values and zero violations
            all_have_frames = int(f_valid.sum()) == int(len(df))
            frame_id_strictly_monotonic = bool(all_have_frames and int(f_neg.sum()) == 0 and int(f_zer.sum()) == 0)

    for tcol in ("frame_id", "time_ps"):
        if tcol not in df.columns:
            continue
        raw_s = df[tcol]
        blank_mask = _is_blank_or_na(raw_s)
        if bool(blank_mask.all()):
            continue
        vals = pd.to_numeric(raw_s, errors="coerce")
        valid = vals.notna() & np.isfinite(vals.to_numpy(dtype="float64"))
        n_invalid_rows = int((~valid).sum())
        if n_invalid_rows > 0:
            invalid_cols.append(f"{tcol}: {n_invalid_rows} missing/non-numeric row(s)")
        if int(valid.sum()) < 2:
            continue
        if tcol == "time_ps" and frame_id_strictly_monotonic and n_invalid_rows == 0:
            uniq_t = np.unique(vals[valid].to_numpy(dtype="float64"))
            if uniq_t.size == 1:
                placeholder_time_notes.append(
                    f"Constant placeholder time_ps={uniq_t[0]:g} detected while frame_id is strictly monotonic; "
                    "ignoring non-informative time_ps and validating temporal order from frame_id."
                )
                continue
        tmp = df.loc[valid, key_cols].copy()
        tmp["_v"] = vals[valid].to_numpy(dtype="float64")
        grouped = tmp.groupby(key_cols, sort=False, observed=True)["_v"]
        diffs = grouped.diff()
        neg = (diffs < 0).groupby([tmp[c] for c in key_cols], sort=False, observed=True).any()
        zer = (diffs == 0).groupby([tmp[c] for c in key_cols], sort=False, observed=True).any()
        n_series = int(grouped.ngroups) if n_series is None else n_series
        c_non_mono = int(neg.sum())
        c_dup = int(zer.sum())
        if c_non_mono > 0:
            non_mono_cols.append(f"{tcol}: {c_non_mono}")
            n_non_mono = max(n_non_mono, c_non_mono)
        if c_dup > 0:
            dup_cols.append(f"{tcol}: {c_dup}")
            n_dup = max(n_dup, c_dup)

    warnings_out.extend(placeholder_time_notes)

    if invalid_cols:
        warnings_out.append(
            f"Missing or non-numeric temporal identifier(s) detected ({'; '.join(invalid_cols)}). "
            "Populated frame_id/time_ps columns must be complete and finite for every analysed entity; "
            "analyses affecting incomplete series will fail closed."
        )

    if non_mono_cols:
        warnings_out.append(
            "Non-monotonic frame_id/time_ps order detected in file row order within "
            f"{n_non_mono} of {n_series} (group x residue-pair) time series ({'; '.join(non_mono_cols)}). "
            "Moving-block bootstrap uses the canonical sample order (first appearance of sample_id); "
            "the analysed order is validated again when an analysis runs."
        )
    if dup_cols:
        warnings_out.append(
            f"Duplicate frame_id/time_ps values detected in file row order within {n_dup} of {n_series} "
            f"(group x residue-pair) time series ({'; '.join(dup_cols)}). Verify temporal ordering."
        )
    if "replica_id" in df.columns:
        non_null_reps = df["replica_id"].dropna().astype(str).unique().tolist()
        if len(non_null_reps) > 1:
            warnings_out.append(
                f"Multiple replica_id values detected ({', '.join(sorted(non_null_reps))}). "
                "Select a single replica_id for time-series and paired analyses; replicas are never silently pooled."
            )
    return warnings_out


@dataclass
class ValidatedDatasetHandle:
    cache_key: str
    data_path: pathlib.Path
    meta_path: pathlib.Path
    data_sha256: str
    meta_sha256: str
    df: pd.DataFrame  # Stored with categorical ID cols + float64 energy_total
    metadata: Metadata
    inventory: pd.DataFrame
    warnings: list[str] = field(default_factory=list)
    load_seconds: float = 0.0
    df_memory_mb: float = 0.0
    n_rows: int = 0
    systems: list[str] = field(default_factory=list)
    states: list[str] = field(default_factory=list)
    replicas: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)

    @property
    def is_native_import(self) -> bool:
        prov = getattr(self.metadata, "provenance", None)
        return isinstance(prov, dict) and bool(prov.get("native_import"))

    @property
    def native_import_provenance(self) -> dict[str, Any] | None:
        prov = getattr(self.metadata, "provenance", None)
        if isinstance(prov, dict) and prov.get("native_import"):
            return dict(prov)
        return None


class DatasetCache:
    """Bounded LRU dataset cache enforcing Guardrail #2 (categorical storage + per-slice string materialization)."""

    def __init__(self, max_memory_mb: float = 512.0, max_uncompressed_mb: float = 512.0) -> None:
        self.max_memory_mb = float(max_memory_mb)
        self.max_uncompressed_bytes = int(max_uncompressed_mb * 1024 * 1024)
        self._entries: OrderedDict[str, ValidatedDatasetHandle] = OrderedDict()

    @property
    def current_memory_mb(self) -> float:
        return round(sum(h.df_memory_mb for h in self._entries.values()), 2)

    @property
    def entry_count(self) -> int:
        return len(self._entries)

    def clear(self) -> None:
        self._entries.clear()

    def load(self, data_path: pathlib.Path | str, meta_path: pathlib.Path | str) -> tuple[ValidatedDatasetHandle, bool]:
        """Load, validate with decompstat==1.0.1, compress ID cols to category, and cache. Returns (handle, cache_hit)."""
        dp = pathlib.Path(data_path).resolve()
        mp = pathlib.Path(meta_path).resolve()
        if not dp.is_file():
            raise FileNotFoundError(f"Dataset file not found: {dp.name}")
        if not mp.is_file():
            raise FileNotFoundError(f"Metadata file not found: {mp.name}")

        d_hash = sha256_file(dp)
        m_hash = sha256_file(mp)
        key = f"{d_hash}:{m_hash}"
        if key in self._entries:
            self._entries.move_to_end(key)
            return self._entries[key], True

        t0 = time.perf_counter()
        metadata = _validate_and_load_metadata(mp)
        raw_csv = _read_bounded_csv_bytes(dp, self.max_uncompressed_bytes)

        # Phase 2C loader fidelity (audit F-4): read exactly like decompstat.io.read_dataset
        # (dtype=str, keep_default_na=False) and apply the backend's own normalize_dataframe(),
        # so blank optional components, NA-like tokens and numeric parsing match the CLI.
        df = pd.read_csv(io.BytesIO(raw_csv), dtype=str, keep_default_na=False)
        del raw_csv
        df = normalize_dataframe(df)

        # Diagnostics-only numeric view of frame_id (never used by any estimator).
        if "frame_id" in df.columns:
            numeric_frame = pd.to_numeric(df["frame_id"], errors="coerce")
            if int(numeric_frame.notna().sum()) == int(df["frame_id"].ne("").sum()):
                df["frame_id"] = numeric_frame

        import warnings as _w

        with _w.catch_warnings():
            _w.simplefilter("ignore", FutureWarning)
            # Backend-exact schema validation (identical to `decompstat validate`).
            validate_dataset(df, metadata, require_snapshot_assertion=False)
            # Compress identifiers to categorical *after* validation (Guardrail #2).
            for col in CATEGORICAL_COLS:
                if col in df.columns and not isinstance(df[col].dtype, pd.CategoricalDtype):
                    df[col] = df[col].astype("category")
            inv = summarize_inventory(df)

        df_mb = float(df.memory_usage(deep=True).sum()) / (1024 * 1024)
        elapsed = time.perf_counter() - t0
        extra_warnings = _check_temporal_and_replica_warnings(df)
        if not metadata.snapshots_shared_across_methods:
            extra_warnings.append(
                "Metadata sets snapshots_shared_across_methods=false: paired cross-method comparisons are blocked until shared-snapshot provenance is verified."
            )
        if isinstance(metadata.provenance, dict) and metadata.provenance.get("native_import"):
            for nw in metadata.provenance.get("warnings") or []:
                if str(nw) not in extra_warnings:
                    extra_warnings.append(str(nw))

        def _uniq(col: str) -> list[str]:
            if col not in df.columns:
                return []
            vals = df[col].dropna().astype(str).unique().tolist()
            return sorted(v for v in vals if v and v.lower() != "nan")

        handle = ValidatedDatasetHandle(
            cache_key=key,
            data_path=dp,
            meta_path=mp,
            data_sha256=d_hash,
            meta_sha256=m_hash,
            df=df,
            metadata=metadata,
            inventory=inv,
            warnings=extra_warnings,
            load_seconds=round(elapsed, 3),
            df_memory_mb=round(df_mb, 2),
            n_rows=int(len(df)),
            systems=_uniq("system_id"),
            states=_uniq("state_id"),
            replicas=_uniq("replica_id"),
            methods=_uniq("method_id"),
            components=_uniq("component"),
        )

        # Enforce bounded LRU memory budget (always keep newest handle even if single dataset > budget)
        while self._entries and (self.current_memory_mb + handle.df_memory_mb > self.max_memory_mb):
            self._entries.popitem(last=False)
        self._entries[key] = handle
        return handle, False


def materialize_filtered_slice(df: pd.DataFrame, selectors: list[dict[str, str]]) -> pd.DataFrame:
    """Guardrail #2: Filter compact categorical DataFrame first, then materialize string cols to object/str before decompstat==1.0.1."""
    mask = pd.Series(False, index=df.index)
    for sel in selectors:
        sub_mask = pd.Series(True, index=df.index)
        for col, val in sel.items():
            if col in df.columns and val is not None and str(val) != "":
                sub_mask &= df[col].astype(str) == str(val)
        mask |= sub_mask

    sliced = df.loc[mask].copy()
    for col in CATEGORICAL_COLS:
        if col in sliced.columns and isinstance(sliced[col].dtype, pd.CategoricalDtype):
            sliced[col] = sliced[col].astype(str)
    # Restore canonical decompstat==1.0.1 normalization on the materialized slice
    return normalize_dataframe(sliced)


def build_conservative_metadata_template(system_hint: str = "SYSTEM") -> str:
    """Generate a conservative DecompStat Schema v0.1 metadata YAML template."""
    tpl = {
        "schema_version": "0.1",
        "energy_unit": "kcal/mol",
        "sign_convention": "negative_is_stabilizing",
        "snapshots_shared_across_methods": False,
        "snapshot_definition": "Describe trajectory stride and snapshot pairing rules here before setting snapshots_shared_across_methods to true.",
        "provenance": {
            "system": system_hint,
            "generated_by": "decompstat-studio",
        },
    }
    return yaml.safe_dump(tpl, sort_keys=False)
