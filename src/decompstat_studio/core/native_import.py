"""Shared native importer for AMBER MMPBSA.py and gmx_MMPBSA per-frame per-residue DELTAS CSV outputs.

Design invariants (Phase 3B):
- Content-based detection over full logical CSV records (never trusts filename extensions or prefix-only probes).
- Supported scope (v0.3.0): total per-residue binding DELTAS per-frame outputs (idecomp=1/2, TDC only):
  * AMBER MMPBSA.py per-frame DELTAS CSV with the `Location` column.
  * gmx_MMPBSA per-frame DELTAS TDC CSV (supports quoted multiline titles, chain IDs, blank chains,
    insertion codes, and non-consecutive trajectory frame indices).
- Explicitly detected and refused fail-closed (zero output written):
  * Averaged-only decomposition summaries (AMBER `.dat`, gmx 1.5/1.7 `.dat`, missing `Frame #`).
  * Pairwise decompositions (`Resid 1`, `Resid 2` / idecomp=3/4).
  * Sidechain/backbone blocks (`SDC`/`BDC`, `Sidechain Energy Decomposition`, `Backbone Energy Decomposition`).
  * Multiple DELTAS blocks, multiple title blocks (e.g. GB+PB), or Mutant/Alanine-scan blocks.
  * Non-binding / stability runs without a `DELTAS:` section.
  * Unsupported ASCII, pipe-delimited, or tab-delimited tabular layouts.
  * Unknown, sentinel, or ambiguous residue identity tokens (including AMBER DELTAS lacking `Location`).
- Preserves printed TOTAL energies verbatim (never rounds, re-signs, interpolates, imputes, reorders,
  or replaces printed TOTAL with the sum of components).
- Never fabricates physical time (`time_ps`), protocol parameters, replica identity, or shared-snapshot pairing.
- Validates every converted/assembled output through unmodified `decompstat==1.0.1` before atomic commit.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import math
import os
import pathlib
import re
import tempfile
from dataclasses import dataclass, field
from typing import Any

import yaml
from decompstat.io import read_dataset
from decompstat.validate import validate_dataset

from decompstat_studio import __version__ as STUDIO_VERSION
from decompstat_studio.core.security import validate_safe_local_path

DECOMP_PARTNER_ALL = "DECOMP_PARTNER_ALL"
IMPORTER_ID = f"decompstat-studio-native-import/{STUDIO_VERSION}"
DEFAULT_MAX_NATIVE_BYTES = 512 * 1024 * 1024  # 512 MiB consistent with DatasetCache local limit

# Producer-specific component-sum vs printed TOTAL validation tolerances (kcal/mol)
# Used purely for diagnostic/validation checks — printed TOTAL is NEVER overwritten.
AMBER_COMPONENT_SUM_TOLERANCE = 1e-4
GMX_COMPONENT_SUM_TOLERANCE = 0.05  # gmx_MMPBSA rounds each term independently to 0.01 kcal/mol

_MISSING_SENTINELS = frozenset({"", "nan", "none", "null", "na", "<na>", "n/a", "inf", "-inf"})

# Strict syntactic validators (for detection & refusal of ambiguous/unknown residue identity — NEVER for rewriting)
_AMBER_LOCATION_RE = re.compile(r"^[RL]\s+\S{1,6}\s+-?\d+$")
_GMX_RESIDUE_RE = re.compile(r"^[RL]:[^:\r\n]*:[^:\s\r\n]+:-?\d+(?::[^:\s\r\n]+)?$")

_EXPECTED_AMBER_DELTAS_HEADER = (
    "frame #",
    "residue",
    "location",
    "internal",
    "van der waals",
    "electrostatic",
    "polar solvation",
    "non-polar solv.",
    "total",
)
_EXPECTED_GMX_DELTAS_HEADER = (
    "frame #",
    "residue",
    "internal",
    "van der waals",
    "electrostatic",
    "polar solvation",
    "non-polar solv.",
    "total",
)
_EXPECTED_PAIRWISE_PREFIXES = (
    ("frame #", "resid 1", "resid 2"),
    ("resid 1", "resid 2"),
)

_TITLE_RE = re.compile(
    r"^(generalized born(?:\s*\(r6\))?|poisson boltzmann|3d-rism|rism)\s+decomposition\s+energies\b.*$",
    re.IGNORECASE,
)
_MUTANT_RE = re.compile(r"\b(mutant|alanine\s+scanning|delta\s+delta)\b", re.IGNORECASE)
_SDC_BDC_RE = re.compile(
    r"(sidechain\s+(energy\s+decomposition|decomposition\s+contribution)|"
    r"backbone\s+(energy\s+decomposition|decomposition\s+contribution)|"
    r"\(sdc\)|\(bdc\))",
    re.IGNORECASE,
)
_TDC_RE = re.compile(
    r"^(total\s+energy\s+decomposition:?|total\s+decomposition\s+contribution\s*\(tdc\))$",
    re.IGNORECASE,
)
_AVERAGED_HEADER_TOKENS = frozenset(
    {"avg.", "std. dev.", "std. err. of mean", "sd(prop.)", "sem(prop.)", "block sd", "block sem"}
)
_NON_KCAL_UNIT_RE = re.compile(r"all\s+units\s+(?!kcal/mol\b)([a-zA-Z0-9/_-]+)", re.IGNORECASE)


class NativeImportError(ValueError):
    """Structured fail-closed error raised whenever native import detection, parsing, or assembly refuses input."""

    def __init__(self, code: str, message: str, *, remediation: str = "") -> None:
        self.code = str(code)
        self.message = str(message)
        self.remediation = str(remediation)
        full = f"[{self.code}] {self.message}"
        if self.remediation:
            full = f"{full} Remediation: {self.remediation}"
        super().__init__(full)


@dataclass(frozen=True)
class NativeSourceSpec:
    """Explicit user-confirmed metadata for a single native decomposition input file."""

    path: pathlib.Path | str
    system_id: str
    state_id: str
    method_id: str
    replica_id: str


@dataclass
class DetectedNativeFormat:
    """Result of full-file content inspection of a candidate native decomposition file."""

    source_basename: str
    source_sha256: str
    source_bytes: int
    producer: str  # "amber_mmpbsa" | "gmx_mmpbsa" | "unknown"
    supported: bool
    kind: str  # "per_frame_deltas" | "averaged_summary" | "pairwise" | "sdc_bdc" | "multi_block" | "no_deltas" | "ascii_tabular" | "invalid"
    format_shape: str
    energy_family: str
    frame_semantics: str
    has_location_column: bool = False
    n_frames: int = 0
    n_entities: int = 0
    n_rows: int = 0
    frame_min: int | None = None
    frame_max: int | None = None
    has_frame_gaps: bool = False
    sample_residues: list[str] = field(default_factory=list)
    max_component_sum_diff: float = 0.0
    component_sum_tolerance: float = 0.0
    precision_note: str = ""
    skipped_sections: list[str] = field(default_factory=list)
    blocks_found: list[str] = field(default_factory=list)
    block_used: str = ""
    blocks_unused: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error_code: str = ""
    error_message: str = ""
    remediation: str = ""

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "source_basename": self.source_basename,
            "source_sha256": self.source_sha256,
            "source_bytes": int(self.source_bytes),
            "producer": self.producer,
            "supported": bool(self.supported),
            "kind": self.kind,
            "format_shape": self.format_shape,
            "energy_family": self.energy_family,
            "frame_semantics": self.frame_semantics,
            "has_location_column": bool(self.has_location_column),
            "n_frames": int(self.n_frames),
            "n_entities": int(self.n_entities),
            "n_rows": int(self.n_rows),
            "frame_min": self.frame_min,
            "frame_max": self.frame_max,
            "has_frame_gaps": bool(self.has_frame_gaps),
            "sample_residues": list(self.sample_residues),
            "max_component_sum_diff": float(self.max_component_sum_diff),
            "component_sum_tolerance": float(self.component_sum_tolerance),
            "precision_note": self.precision_note,
            "skipped_sections": list(self.skipped_sections),
            "blocks_found": list(self.blocks_found),
            "block_used": self.block_used,
            "blocks_unused": list(self.blocks_unused),
            "warnings": list(self.warnings),
            "error_code": self.error_code,
            "error_message": self.error_message,
            "remediation": self.remediation,
        }


@dataclass
class ConversionResult:
    """Result of converting one or more validated native decomposition files to canonical Schema v0.1."""

    canonical_csv_path: pathlib.Path
    metadata_path: pathlib.Path
    canonical_csv_sha256: str
    metadata_sha256: str
    n_rows: int
    n_frames: int
    n_entities: int
    snapshots_shared_across_methods: bool
    sources: list[dict[str, Any]]
    warnings: list[str]
    provenance: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_csv_path": str(self.canonical_csv_path),
            "metadata_path": str(self.metadata_path),
            "canonical_csv_sha256": self.canonical_csv_sha256,
            "metadata_sha256": self.metadata_sha256,
            "n_rows": int(self.n_rows),
            "n_frames": int(self.n_frames),
            "n_entities": int(self.n_entities),
            "snapshots_shared_across_methods": bool(self.snapshots_shared_across_methods),
            "sources": list(self.sources),
            "warnings": list(self.warnings),
            "provenance": dict(self.provenance),
        }


def _validate_user_identifier(field_name: str, value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned or cleaned.lower() in _MISSING_SENTINELS:
        raise NativeImportError(
            "MISSING_REQUIRED_METADATA",
            f"User-confirmed '{field_name}' is required and must not be empty or a missing-value sentinel.",
            remediation=f"Provide an explicit non-empty '{field_name}' identifier.",
        )
    if any(ord(ch) < 32 for ch in cleaned):
        raise NativeImportError(
            "INVALID_METADATA_IDENTIFIER",
            f"'{field_name}' contains forbidden control characters.",
            remediation=f"Use printable characters only for '{field_name}'.",
        )
    if "," in cleaned:
        raise NativeImportError(
            "INVALID_METADATA_IDENTIFIER",
            f"'{field_name}' must not contain commas (used as DecompStat CLI selector delimiters).",
            remediation=f"Remove commas from '{field_name}'.",
        )
    return cleaned


def _format_sample_id(frame_id: int) -> str:
    if frame_id < 0:
        raise NativeImportError(
            "INVALID_FRAME_INDEX",
            f"Negative frame index {frame_id} is unsupported.",
            remediation="Verify that the native per-frame file contains positive integer Frame # values.",
        )
    return f"F{frame_id:05d}"


def _read_bounded_text_and_hash(
    path: pathlib.Path,
    *,
    max_bytes: int = DEFAULT_MAX_NATIVE_BYTES,
) -> tuple[str, str, int]:
    """Read raw file (or bounded gzip) with size/magic checks; return (utf8_text, raw_sha256, raw_size)."""
    if not path.is_file():
        raise NativeImportError(
            "FILE_NOT_FOUND",
            f"Input file does not exist: {path.name}",
            remediation="Check the selected file path and try again.",
        )
    raw_size = int(path.stat().st_size)
    if raw_size == 0:
        raise NativeImportError(
            "EMPTY_DATA",
            f"Input file '{path.name}' is empty (0 bytes).",
            remediation="Provide a non-empty MMPBSA.py or gmx_MMPBSA -deo per-frame CSV file.",
        )
    if raw_size > max_bytes:
        raise NativeImportError(
            "FILE_TOO_LARGE",
            f"Input file '{path.name}' ({raw_size / (1024 * 1024):.1f} MiB) exceeds the "
            f"{max_bytes / (1024 * 1024):.1f} MiB safety limit.",
            remediation="Split or subsample the trajectory before importing, or increase the configured size limit.",
        )

    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        magic = fh.read(6)
        hasher.update(magic)
        # Reject unsupported binary/archive compression formats by magic bytes before decoding
        if magic.startswith(b"BZh") or magic.startswith(b"\xfd7zXZ\x00") or magic.startswith(b"PK\x03\x04"):
            raise NativeImportError(
                "UNSUPPORTED_COMPRESSION",
                f"Input file '{path.name}' uses an unsupported archive/compression format.",
                remediation="Provide an uncompressed or gzip-compressed (.csv / .csv.gz) native per-frame CSV file.",
            )
        is_gzip = magic.startswith(b"\x1f\x8b")
        chunks = [magic]
        while True:
            buf = fh.read(1 << 20)
            if not buf:
                break
            hasher.update(buf)
            chunks.append(buf)
    raw_bytes = b"".join(chunks)
    raw_sha256 = hasher.hexdigest()

    if is_gzip:
        out_chunks: list[bytes] = []
        total = 0
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes), mode="rb") as gz:
                while True:
                    piece = gz.read(1 << 20)
                    if not piece:
                        break
                    total += len(piece)
                    if total > max_bytes:
                        raise NativeImportError(
                            "FILE_TOO_LARGE",
                            f"Decompressed input '{path.name}' exceeds the {max_bytes / (1024 * 1024):.1f} MiB safety limit.",
                            remediation="Reduce input size or subsample frames before importing.",
                        )
                    out_chunks.append(piece)
        except NativeImportError:
            raise
        except Exception as exc:
            raise NativeImportError(
                "MALFORMED_GZIP",
                f"Failed to decompress gzip input '{path.name}': {type(exc).__name__}",
                remediation="Verify the gzip file is not truncated or corrupted.",
            ) from exc
        payload = b"".join(out_chunks)
    else:
        payload = raw_bytes

    if b"\x00" in payload:
        raise NativeImportError(
            "UNSUPPORTED_BINARY",
            f"Input file '{path.name}' contains NUL bytes and does not appear to be a text CSV decomposition file.",
            remediation="Export per-frame CSV text using MMPBSA.py or gmx_MMPBSA with -deo FINAL_DECOMP_MMPBSA.csv.",
        )

    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise NativeImportError(
            "INVALID_ENCODING",
            f"Input file '{path.name}' is not valid UTF-8 text.",
            remediation="Provide a UTF-8 text per-frame CSV exported by MMPBSA.py or gmx_MMPBSA (-deo).",
        ) from exc
    return text, raw_sha256, raw_size


def _norm_cell(cell: str) -> str:
    return " ".join(str(cell).strip().lower().split())


def _is_blank_record(row: list[str]) -> bool:
    return not row or all(not c.strip() for c in row)


def _looks_ascii_or_tab(text: str) -> tuple[bool, str]:
    """Check if content is a pipe-aligned ASCII or tab-delimited summary table rather than comma-separated CSV."""
    sample_lines = [ln for ln in text.splitlines()[:80] if ln.strip()]
    if not sample_lines:
        return False, ""
    tab_lines = sum(1 for ln in sample_lines if "\t" in ln and "," not in ln)
    if tab_lines >= 3:
        return True, "tab-delimited table"
    pipe_table_lines = sum(1 for ln in sample_lines if ln.count("|") >= 3)
    if pipe_table_lines >= 3:
        return True, "pipe-delimited ASCII table"
    # Fixed-width ASCII `.dat` summary (no commas in data rows, pipe-bordered banner, dashed separator lines)
    dash_lines = sum(1 for ln in sample_lines if re.match(r"^\s*[-=]{10,}\s*$", ln))
    comma_lines = sum(1 for ln in sample_lines if ln.count(",") >= 4)
    if dash_lines >= 2 and comma_lines == 0:
        return True, "fixed-width ASCII decomposition table"
    return False, ""


_BLOCK_MARKER_TOKENS = ("TDC", "SDC", "BDC")
_BLOCK_SEQ_SEP = "\x1f"


@dataclass
class _BlockState:
    """Per-block structural state collected during the section-aware parse (v0.3.1 / PRA-04)."""

    kind: str  # TDC | SDC | BDC
    section: str  # complex | receptor | ligand | deltas | preamble
    producer: str = "unknown"
    header: tuple[str, ...] | None = None
    has_location_col: bool = False
    awaiting_header: bool = True
    active: bool = False
    aborted: bool = False
    n_rows: int = 0
    frames_order: list[int] = field(default_factory=list)
    frames_set: set[int] = field(default_factory=set)
    current_frame: int | None = None
    current_frame_entities: list[str] = field(default_factory=list)
    current_frame_entities_set: set[str] = field(default_factory=set)
    expected_entities: list[str] | None = None
    expected_entities_set: set[str] | None = None
    max_comp_diff: float = 0.0
    two_decimal_all: bool = True
    sample_residues: list[str] = field(default_factory=list)
    totals: list[float] = field(default_factory=list)
    seq_hash: Any = None

    def __post_init__(self) -> None:
        self.seq_hash = hashlib.sha256()


class _ParseRefusal(Exception):
    """Internal control-flow exception carrying a fail-closed refusal produced during parsing."""

    def __init__(
        self,
        code: str,
        message: str,
        remediation: str,
        *,
        producer: str = "unknown",
        format_shape: str = "",
        kind: str = "invalid",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.remediation = remediation
        self.producer = producer
        self.format_shape = format_shape
        self.kind = kind


def _block_frame_error(block: _BlockState) -> None:
    """Validate rectangular residue coverage of the frame that just ended inside ``block``."""
    if block.current_frame is None:
        return
    if block.expected_entities is None:
        block.expected_entities = list(block.current_frame_entities)
        block.expected_entities_set = set(block.current_frame_entities)
        return
    if block.current_frame_entities_set != block.expected_entities_set:
        expected_set = block.expected_entities_set or set()
        missing = sorted(expected_set - block.current_frame_entities_set)[:5]
        extra = sorted(block.current_frame_entities_set - expected_set)[:5]
        raise _ParseRefusal(
            "INCOMPLETE_RECTANGULAR_COVERAGE",
            (
                f"Frame {block.current_frame} of the {block.section}: {block.kind} block does not match the residue set "
                f"of its first frame (expected {len(block.expected_entities)} entities, got "
                f"{len(block.current_frame_entities)}; missing={missing}, extra={extra})."
            ),
            "Re-export a complete, non-truncated -deo per-frame CSV file.",
            producer=block.producer,
            format_shape="incomplete_frame_coverage",
        )


def _parse_and_validate_text(
    text: str,
    *,
    basename: str,
    raw_sha256: str,
    raw_size: int,
    collect_rows: bool,
) -> tuple[DetectedNativeFormat, list[tuple[int, str, float, str]]]:
    """Core single-pass section-aware streaming logical-CSV parser and full-file validator.

    v0.3.1 (PRA-04): every decomposition block (TDC / SDC / BDC) in every section (Complex, Receptor,
    Ligand, DELTAS) is parsed and structurally validated. Only the binding ``DELTAS`` TDC block is
    imported. SDC/BDC blocks are never used to reconstruct TDC (printed TDC values are preserved
    verbatim), and frame coverage is compared across all native sections using the actual frame
    identifiers (never assuming consecutive frame numbers).
    """
    base_kwargs = {
        "source_basename": basename,
        "source_sha256": raw_sha256,
        "source_bytes": raw_size,
    }

    def _refuse(
        *,
        code: str,
        kind: str,
        producer: str,
        format_shape: str,
        message: str,
        remediation: str,
        energy_family: str = "unknown",
        frame_semantics: str = "unknown",
        skipped_sections: list[str] | None = None,
    ) -> DetectedNativeFormat:
        return DetectedNativeFormat(
            **base_kwargs,
            producer=producer,
            supported=False,
            kind=kind,
            format_shape=format_shape,
            energy_family=energy_family,
            frame_semantics=frame_semantics,
            skipped_sections=list(skipped_sections or []),
            error_code=code,
            error_message=message,
            remediation=remediation,
        )

    # Reject non-kcal/mol unit declarations if explicitly present
    m_unit = _NON_KCAL_UNIT_RE.search(text[:4096])
    if m_unit:
        return (
            _refuse(
                code="UNSUPPORTED_ENERGY_UNIT",
                kind="invalid",
                producer="unknown",
                format_shape="non_kcal_mol_unit",
                message=f"Unsupported energy unit declared in header: {m_unit.group(1)!r} (expected kcal/mol).",
                remediation="Only native MMPBSA.py / gmx_MMPBSA kcal/mol outputs are supported.",
            ),
            [],
        )

    # Check ASCII/tab layouts early before CSV classification (only if no Frame # CSV header exists)
    is_ascii, ascii_desc = _looks_ascii_or_tab(text)
    if is_ascii:
        return (
            _refuse(
                code="UNSUPPORTED_ASCII_TABULAR",
                kind="ascii_tabular",
                producer="unknown",
                format_shape=ascii_desc,
                message=f"Unsupported layout detected ({ascii_desc}); only comma-separated per-frame -deo CSV is supported.",
                remediation=(
                    "Re-run MMPBSA.py with `-deo FINAL_DECOMP_MMPBSA.csv` and `dec_verbose=0`. For gmx_MMPBSA 1.7.x, "
                    "set `dec_verbose = 0` in `_GMXMMPBSA_info` and run `gmx_MMPBSA --rewrite-output` (see User Guide)."
                ),
            ),
            [],
        )

    # Full-file logical CSV record scan (handles quoted embedded newlines, e.g. gmx_MMPBSA titles!)
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)

    title_blocks: list[str] = []
    mutant_detected = False
    averaged_markers: list[str] = []
    pairwise_detected = False
    non_deltas_sections: list[str] = []
    deltas_count = 0
    tdc_in_deltas_count = 0
    duplicate_block_markers: list[str] = []
    unknown_block_markers: list[str] = []

    current_section: str = "preamble"  # preamble | complex | receptor | ligand | deltas
    sections_order: list[str] = []
    blocks_by_section: dict[str, list[_BlockState]] = {}
    current_block: _BlockState | None = None
    deltas_tdc_block: _BlockState | None = None

    collected_rows: list[tuple[int, str, float, str]] = []
    total_rows = 0
    warnings_list: list[str] = []

    def _close_current_block(*, check_frames: bool = True) -> None:
        nonlocal current_block
        if current_block is not None and current_block.active and check_frames:
            _block_frame_error(current_block)
        if current_block is not None:
            current_block.active = False
        current_block = None

    def _register_block(kind: str, section: str, rec_idx: int) -> _BlockState:
        nonlocal current_block, tdc_in_deltas_count, deltas_tdc_block
        _close_current_block()
        blk = _BlockState(kind=kind, section=section)
        existing = blocks_by_section.setdefault(section, [])
        if any(b.kind == kind for b in existing):
            duplicate_block_markers.append(f"{section}: duplicate {kind} block at record {rec_idx}")
        existing.append(blk)
        current_block = blk
        if section == "deltas" and kind == "TDC":
            tdc_in_deltas_count += 1
            if deltas_tdc_block is None:
                deltas_tdc_block = blk
        return blk

    try:
        for rec_idx, raw_row in enumerate(reader, start=1):
            if _is_blank_record(raw_row):
                continue

            norm_row = [_norm_cell(c) for c in raw_row]
            joined = " ".join(c for c in norm_row if c)
            first_norm = norm_row[0]

            # 1. Detect mutant / alanine-scanning markers anywhere in the file
            if _MUTANT_RE.search(joined) and not first_norm.lstrip("-").isdigit():
                mutant_detected = True

            # 2. Detect title blocks anywhere (multiple title blocks or mixed GB+PB => refuse)
            if len(raw_row) == 1 and _TITLE_RE.match(norm_row[0]):
                title_blocks.append(raw_row[0].strip())
                _close_current_block()
                current_section = "preamble"
                continue

            # 3. Detect averaged-summary subheaders (Avg., Std. Dev., Block SEM, etc.) anywhere
            if any(tok in _AVERAGED_HEADER_TOKENS for tok in norm_row):
                averaged_markers.append(",".join(c.strip() for c in raw_row[:6]))
                if current_block is not None and current_block.awaiting_header:
                    current_block.aborted = True
                    current_block.awaiting_header = False
                    current_block = None
                continue

            # 4. Detect major section headers (Complex:, Receptor:, Ligand:, DELTAS:)
            if len(raw_row) == 1 and first_norm in ("complex:", "receptor:", "ligand:"):
                _close_current_block()
                current_section = first_norm.rstrip(":")
                non_deltas_sections.append(raw_row[0].strip())
                if current_section not in sections_order:
                    sections_order.append(current_section)
                blocks_by_section.setdefault(current_section, [])
                continue

            if len(raw_row) == 1 and first_norm == "deltas:":
                _close_current_block()
                deltas_count += 1
                current_section = "deltas"
                if "deltas" not in sections_order:
                    sections_order.append("deltas")
                blocks_by_section.setdefault("deltas", [])
                continue

            # 5. Detect TDC / SDC / BDC block markers (section-scoped; block kind tracked per section)
            is_delta_tdc = (
                len(raw_row) == 2 and first_norm == "delta" and bool(_TDC_RE.match(norm_row[1]))
            ) or (len(raw_row) == 1 and bool(_TDC_RE.match(first_norm)))
            if is_delta_tdc:
                _register_block("TDC", current_section, rec_idx)
                continue
            if _SDC_BDC_RE.search(joined) and not first_norm.lstrip("-").isdigit():
                marker_kind = "SDC" if re.search(r"sidechain|\(sdc\)", joined) else "BDC"
                _register_block(marker_kind, current_section, rec_idx)
                continue

            # 6. Detect table column headers (`Frame #, ...` or pairwise / averaged headers)
            if first_norm == "frame #":
                hdr_tuple = tuple(norm_row)
                if len(hdr_tuple) >= 3 and hdr_tuple[:3] == _EXPECTED_PAIRWISE_PREFIXES[0]:
                    pairwise_detected = True
                    _close_current_block()
                    continue

                if current_block is None or not current_block.awaiting_header:
                    continue

                blk = current_block
                expected_amber = hdr_tuple == _EXPECTED_AMBER_DELTAS_HEADER
                expected_gmx = hdr_tuple == _EXPECTED_GMX_DELTAS_HEADER
                if blk.section == "deltas" and blk.kind == "TDC":
                    if expected_amber:
                        blk.producer = "amber_mmpbsa"
                        blk.has_location_col = True
                    elif expected_gmx:
                        blk.producer = "gmx_mmpbsa"
                        blk.has_location_col = False
                    else:
                        raise _ParseRefusal(
                            "INVALID_HEADER",
                            (
                                f"Unsupported DELTAS per-frame header at record {rec_idx}: {raw_row!r}. "
                                "Expected AMBER (Frame #,Residue,Location,...,TOTAL) or gmx_MMPBSA "
                                "(Frame #,Residue,...,TOTAL)."
                            ),
                            "Verify the file is a per-residue (idecomp=1/2) MMPBSA.py or gmx_MMPBSA -deo CSV.",
                            producer="unknown",
                            format_shape="unexpected_deltas_header",
                        )

                else:
                    if expected_amber:
                        blk.has_location_col = True
                        if blk.producer == "unknown" and blk.section == "deltas":
                            blk.producer = "amber_mmpbsa"
                    elif expected_gmx:
                        blk.has_location_col = False
                    else:
                        raise _ParseRefusal(
                            "INVALID_HEADER",
                            (
                                f"Unsupported {blk.section}: {blk.kind} per-frame header at record {rec_idx}: "
                                f"{raw_row!r}."
                            ),
                            "Verify the file is an unmodified per-residue MMPBSA.py or gmx_MMPBSA per-frame CSV.",
                            producer=blk.producer,
                            format_shape="unexpected_block_header",
                        )
                blk.header = hdr_tuple
                blk.awaiting_header = False
                blk.active = True
                continue

            if len(norm_row) >= 2 and tuple(norm_row[:2]) == _EXPECTED_PAIRWISE_PREFIXES[1]:
                pairwise_detected = True
                _close_current_block()
                continue

            # Averaged-only summary table header inside an awaited block (e.g. `Residue,Internal,...`)
            if current_block is not None and current_block.awaiting_header and first_norm == "residue":
                current_block.aborted = True
                current_block.awaiting_header = False
                current_block = None
                continue

            # 7. Unexpected row immediately after a block marker (missing column header)
            if current_block is not None and current_block.awaiting_header:
                raise _ParseRefusal(
                    "INVALID_HEADER",
                    (
                        f"Expected 'Frame #' header after the {current_block.kind} marker in section "
                        f"{current_block.section!r}, found {raw_row!r} at record {rec_idx}."
                    ),
                    "If this is an averaged-only summary file, re-run MMPBSA.py or gmx_MMPBSA with `-deo FINAL_DECOMP_MMPBSA.csv`.",
                    producer=current_block.producer,
                    format_shape="missing_frame_header_after_block_marker",
                )

            # 8. Data rows inside an active block
            if current_block is not None and current_block.active:
                blk = current_block
                expected_len = len(blk.header or ())
                if len(raw_row) != expected_len:
                    raise _ParseRefusal(
                        "MALFORMED_ROW",
                        (
                            f"Malformed {blk.section}: {blk.kind} row at record {rec_idx}: expected {expected_len} "
                            f"columns, got {len(raw_row)}."
                        ),
                        "Check whether the native per-frame CSV was truncated or corrupted.",
                        producer=blk.producer,
                        format_shape="truncated_or_extra_columns",
                    )

                raw_frame = raw_row[0].strip()
                if not re.match(r"^-?\d+$", raw_frame):
                    raise _ParseRefusal(
                        "INVALID_FRAME_INDEX",
                        f"Non-integer Frame # value {raw_frame!r} at record {rec_idx} ({blk.section}: {blk.kind}).",
                        "Verify that the block contains only valid per-frame integer rows.",
                        producer=blk.producer,
                        format_shape="non_integer_frame",
                    )
                frame_id = int(raw_frame)
                if frame_id < 0:
                    raise _ParseRefusal(
                        "INVALID_FRAME_INDEX",
                        f"Negative Frame # value {frame_id} at record {rec_idx} ({blk.section}: {blk.kind}).",
                        "Native Frame # values must be non-negative integers.",
                        producer=blk.producer,
                        format_shape="negative_frame",
                    )

                # Extract verbatim residue token (trim outer whitespace only; NEVER alter internal spacing/colons)
                if blk.has_location_col:
                    res_token = raw_row[2].strip()
                    comp_strs = raw_row[3:8]
                    raw_total_str = raw_row[8].strip()
                else:
                    res_token = raw_row[1].strip()
                    comp_strs = raw_row[2:7]
                    raw_total_str = raw_row[7].strip()

                if not res_token or res_token.lower() in _MISSING_SENTINELS or "\n" in res_token or "\r" in res_token:
                    raise _ParseRefusal(
                        "AMBIGUOUS_RESIDUE_IDENTITY",
                        f"Empty, sentinel, or malformed residue identifier {res_token!r} at record {rec_idx}.",
                        "Verify that every row carries a valid AMBER Location or gmx_MMPBSA residue token.",
                        producer=blk.producer,
                        format_shape="missing_or_sentinel_residue",
                    )

                is_strict_deltas_tdc = blk.section == "deltas" and blk.kind == "TDC"
                if is_strict_deltas_tdc:
                    if blk.has_location_col:
                        if not _AMBER_LOCATION_RE.match(res_token):
                            raise _ParseRefusal(
                                "AMBIGUOUS_RESIDUE_IDENTITY",
                                (
                                    f"Unrecognized AMBER Location token {res_token!r} at record {rec_idx}. "
                                    "Expected '<R|L> <RESNAME> <RESNUM>' (e.g., 'R ALA   1')."
                                ),
                                "Provide a standard AMBER MMPBSA.py per-residue DELTAS CSV with valid Location tokens.",
                                producer="amber_mmpbsa",
                                format_shape="unknown_amber_location_token",
                            )
                    elif not _GMX_RESIDUE_RE.match(res_token):
                        raise _ParseRefusal(
                            "AMBIGUOUS_RESIDUE_IDENTITY",
                            (
                                f"DELTAS header has no 'Location' column, and residue token {res_token!r} at record "
                                f"{rec_idx} does not match gmx_MMPBSA syntax "
                                "'<R|L>:<chain>:<resname>:<resnum>[:<icode>]'."
                            ),
                            (
                                "AMBER MMPBSA.py per-residue DELTAS files require the 'Location' column; "
                                "gmx_MMPBSA files require standard R|L:chain:resname:resnum[:icode] residue tokens."
                            ),
                            producer="unknown",
                            format_shape="missing_location_or_unknown_residue_token",
                        )
                else:
                    # Non-DELTAS blocks and SDC/BDC blocks are validated structurally. AMBER per-molecule
                    # tables use numeric residue indices, so accept Location, gmx tokens, or integer tokens.
                    if blk.has_location_col:
                        if not _AMBER_LOCATION_RE.match(res_token):
                            raise _ParseRefusal(
                                "AMBIGUOUS_RESIDUE_IDENTITY",
                                f"Unrecognized residue Location token {res_token!r} at record {rec_idx}.",
                                "Verify that the native file is unmodified producer output.",
                                producer=blk.producer,
                                format_shape="unknown_location_token",
                            )
                        if blk.producer == "unknown":
                            blk.producer = "amber_mmpbsa"
                    else:
                        if _GMX_RESIDUE_RE.match(res_token):
                            if blk.producer == "unknown":
                                blk.producer = "gmx_mmpbsa"
                        elif re.match(r"^\d+$", res_token):
                            if blk.producer == "unknown" and blk.section != "deltas":
                                blk.producer = "amber_mmpbsa"
                        else:
                            raise _ParseRefusal(
                                "AMBIGUOUS_RESIDUE_IDENTITY",
                                (
                                    f"Unrecognized residue token {res_token!r} at record {rec_idx} in "
                                    f"{blk.section}: {blk.kind} block."
                                ),
                                "Verify that the file is an unmodified per-residue MMPBSA.py or gmx_MMPBSA CSV.",
                                producer=blk.producer,
                                format_shape="unknown_residue_token",
                            )

                # Parse all 5 energy components + printed TOTAL and enforce finiteness
                try:
                    comp_vals = [float(s.strip()) for s in comp_strs]
                    total_val = float(raw_total_str)
                except ValueError:
                    raise _ParseRefusal(
                        "NON_FINITE_VALUE",
                        f"Non-numeric energy value in {blk.section}: {blk.kind} row at record {rec_idx}.",
                        "Verify that all energy columns contain finite floating-point numbers.",
                        producer=blk.producer,
                        format_shape="non_numeric_energy",
                    ) from None

                if not math.isfinite(total_val) or any(not math.isfinite(v) for v in comp_vals):
                    raise _ParseRefusal(
                        "NON_FINITE_VALUE",
                        f"Non-finite (NaN/Inf) energy value in {blk.section}: {blk.kind} row at record {rec_idx}.",
                        "Remove or re-compute frames containing NaN/Inf values before importing.",
                        producer=blk.producer,
                        format_shape="nan_or_inf_energy",
                    )

                comp_diff = abs(total_val - sum(comp_vals))
                if comp_diff > blk.max_comp_diff:
                    blk.max_comp_diff = comp_diff
                tol = AMBER_COMPONENT_SUM_TOLERANCE if blk.producer == "amber_mmpbsa" else GMX_COMPONENT_SUM_TOLERANCE
                if comp_diff > tol:
                    raise _ParseRefusal(
                        "COMPONENT_TOTAL_MISMATCH",
                        (
                            f"Printed TOTAL ({total_val}) disagrees with sum of energy components "
                            f"({sum(comp_vals):.6f}) by {comp_diff:.6f} kcal/mol at record {rec_idx} "
                            f"({blk.section}: {blk.kind}, tolerance <= {tol} kcal/mol)."
                        ),
                        "Inspect the native decomposition file for truncation, column shifts, or corruption.",
                        producer=blk.producer,
                        format_shape="component_sum_inconsistency",
                    )

                if "." in raw_total_str and len(raw_total_str.split(".", 1)[1]) > 2:
                    blk.two_decimal_all = False

                # Enforce strictly monotonic frame transitions and unique entities within each frame
                if blk.current_frame is None:
                    blk.current_frame = frame_id
                    blk.frames_order.append(frame_id)
                    blk.frames_set.add(frame_id)
                elif frame_id != blk.current_frame:
                    _block_frame_error(blk)
                    if frame_id in blk.frames_set or frame_id <= blk.frames_order[-1]:
                        raise _ParseRefusal(
                            "NON_MONOTONIC_OR_DUPLICATE_FRAME",
                            (
                                f"Frame # sequence is not strictly increasing at record {rec_idx} "
                                f"({blk.section}: {blk.kind}): encountered frame {frame_id} after frame "
                                f"{blk.frames_order[-1]}."
                            ),
                            "Export frames in strict chronological order without duplicate frame blocks.",
                            producer=blk.producer,
                            format_shape="non_monotonic_frames",
                        )
                    blk.current_frame = frame_id
                    blk.current_frame_entities = []
                    blk.current_frame_entities_set = set()
                    blk.frames_order.append(frame_id)
                    blk.frames_set.add(frame_id)

                if res_token in blk.current_frame_entities_set:
                    raise _ParseRefusal(
                        "DUPLICATE_ENTITY_IN_FRAME",
                        (
                            f"Duplicate residue token {res_token!r} in frame {frame_id} "
                            f"({blk.section}: {blk.kind}, record {rec_idx})."
                        ),
                        "Ensure each residue appears at most once per frame in each decomposition block.",
                        producer=blk.producer,
                        format_shape="duplicate_residue_token",
                    )

                blk.current_frame_entities.append(res_token)
                blk.current_frame_entities_set.add(res_token)
                if len(blk.sample_residues) < 8 and res_token not in blk.sample_residues:
                    blk.sample_residues.append(res_token)
                blk.n_rows += 1
                blk.totals.append(total_val)
                blk.seq_hash.update(f"{frame_id}{_BLOCK_SEQ_SEP}{res_token}\n".encode("utf-8"))
                if is_strict_deltas_tdc:
                    total_rows += 1
                    if collect_rows:
                        collected_rows.append((frame_id, res_token, total_val, raw_total_str))
                continue

            # 9. Non-block rows: detect unrecognized block headings inside a section (fail closed)
            if len(raw_row) == 1 and current_section != "preamble" and not first_norm.lstrip("-").isdigit():
                looks_like_heading = (
                    "decomposition" in joined
                    or "contribution" in joined
                    or bool(re.search(r"\([a-z0-9]{2,4}\)$", joined))
                    or first_norm.endswith(":")
                )
                if looks_like_heading:
                    unknown_block_markers.append(raw_row[0].strip())
                    _close_current_block()

    except csv.Error as exc:
        return (
            _refuse(
                code="MALFORMED_CSV",
                kind="invalid",
                producer="unknown",
                format_shape="csv_syntax_error",
                message=f"Malformed CSV quoting or structure: {exc}",
                remediation="Verify the file is a valid comma-separated CSV without unclosed quotes.",
            ),
            [],
        )
    except _ParseRefusal as exc:
        return (
            _refuse(
                code=exc.code,
                kind=exc.kind,
                producer=exc.producer,
                format_shape=exc.format_shape,
                message=exc.message,
                remediation=exc.remediation,
                energy_family=title_blocks[0] if title_blocks else "unknown",
                skipped_sections=non_deltas_sections,
            ),
            [],
        )

    # Finalize last open block
    if current_block is not None and current_block.active:
        try:
            _block_frame_error(current_block)
        except _ParseRefusal as exc:
            return (
                _refuse(
                    code=exc.code,
                    kind=exc.kind,
                    producer=exc.producer,
                    format_shape=exc.format_shape,
                    message=exc.message,
                    remediation=exc.remediation,
                    energy_family=title_blocks[0] if title_blocks else "unknown",
                    skipped_sections=non_deltas_sections,
                ),
                [],
            )

    # ------------------------------------------------------------------ post-EOF fail-closed classification
    energy_family = title_blocks[0] if title_blocks else "unknown"
    all_blocks: list[_BlockState] = [b for sec in sections_order for b in blocks_by_section.get(sec, [])]
    if blocks_by_section.get("preamble"):
        all_blocks = list(blocks_by_section["preamble"]) + all_blocks
    sdc_bdc_blocks = [b for b in all_blocks if b.kind in ("SDC", "BDC")]

    def _block_label(blk: _BlockState) -> str:
        return f"{blk.section}: {blk.kind}"

    if mutant_detected or len(title_blocks) > 1 or deltas_count > 1 or tdc_in_deltas_count > 1 or duplicate_block_markers:
        reasons = []
        if len(title_blocks) > 1:
            reasons.append(f"{len(title_blocks)} decomposition title blocks ({title_blocks})")
        if deltas_count > 1:
            reasons.append(f"{deltas_count} DELTAS blocks")
        if tdc_in_deltas_count > 1:
            reasons.append(f"{tdc_in_deltas_count} TDC sub-blocks inside DELTAS")
        if mutant_detected:
            reasons.append("mutant/alanine-scanning block detected")
        if duplicate_block_markers:
            reasons.append("; ".join(duplicate_block_markers[:4]))
        return (
            _refuse(
                code="UNSUPPORTED_MULTI_BLOCK",
                kind="multi_block",
                producer=(
                    deltas_tdc_block.producer
                    if deltas_tdc_block and deltas_tdc_block.producer != "unknown"
                    else "unknown"
                ),
                format_shape="multi_block_or_mutant",
                message=f"Ambiguous multi-block or mutant decomposition file rejected ({'; '.join(reasons)}).",
                remediation=(
                    "Export one single-protocol, single-run wild-type/state -deo CSV per file (do not combine GB+PB or "
                    "mutant blocks). Each section must contain at most one TDC, one SDC and one BDC block."
                ),
                energy_family=energy_family,
                skipped_sections=non_deltas_sections,
            ),
            [],
        )

    if averaged_markers and total_rows == 0:
        inferred_prod = (
            "gmx_mmpbsa"
            if any("block sem" in m.lower() or "sd(prop.)" in m.lower() for m in averaged_markers)
            else "amber_or_gmx_mmpbsa"
        )
        shape = "gmx_1.7_averaged_summary_7stats" if inferred_prod == "gmx_mmpbsa" else "averaged_summary_only"
        pw_note = " (pairwise summary)" if pairwise_detected else ""
        return (
            _refuse(
                code="AVERAGED_ONLY",
                kind="averaged_summary",
                producer=inferred_prod,
                format_shape=shape,
                message=(
                    f"This file contains averaged decomposition summary statistics only{pw_note} (no per-frame `Frame #` rows). "
                    "DecompStat never fabricates per-frame time series from averages or standard deviations."
                ),
                remediation=(
                    "Import the per-frame `-deo FINAL_DECOMP_MMPBSA.csv` output instead: re-run MMPBSA.py with "
                    "`-deo FINAL_DECOMP_MMPBSA.csv` and `dec_verbose=0`. For gmx_MMPBSA 1.7.x this per-frame file is "
                    "written automatically when `dec_verbose` is 0-3; averaged-only files cannot be converted back."
                ),
                energy_family=energy_family,
                skipped_sections=non_deltas_sections,
            ),
            [],
        )

    if pairwise_detected:
        return (
            _refuse(
                code="UNSUPPORTED_PAIRWISE",
                kind="pairwise",
                producer=(
                    deltas_tdc_block.producer
                    if deltas_tdc_block and deltas_tdc_block.producer != "unknown"
                    else "amber_or_gmx_mmpbsa"
                ),
                format_shape="pairwise_idecomp_3_or_4",
                message=(
                    "Pairwise per-residue decomposition (idecomp=3/4; 'Resid 1, Resid 2') is not supported in "
                    "DecompStat Studio v0.3.x."
                ),
                remediation=(
                    "Re-run MMPBSA.py or gmx_MMPBSA with per-residue total decomposition (idecomp=1 or 2) and "
                    "`-deo FINAL_DECOMP_MMPBSA.csv`."
                ),
                energy_family=energy_family,
                skipped_sections=non_deltas_sections,
            ),
            [],
        )

    # Sidechain/backbone blocks: accepted only for structurally consistent gmx_MMPBSA files
    # (PRA-04). AMBER SDC/BDC, mixed-producer files and files without a binding DELTAS TDC block
    # keep the documented fail-closed refusal.
    if sdc_bdc_blocks:
        deltas_prod = deltas_tdc_block.producer if deltas_tdc_block is not None else "unknown"
        blocks_are_gmx = deltas_prod == "gmx_mmpbsa" and all(b.producer == "gmx_mmpbsa" for b in all_blocks)
        if deltas_tdc_block is None or not blocks_are_gmx:
            detected = ", ".join(dict.fromkeys(_block_label(b) for b in sdc_bdc_blocks))
            return (
                _refuse(
                    code="UNSUPPORTED_SDC_BDC",
                    kind="sdc_bdc",
                    producer=deltas_prod if deltas_prod != "unknown" else "unknown",
                    format_shape="tdc_with_sdc_bdc_blocks",
                    message=(
                        f"Sidechain/backbone decomposition blocks detected ({detected[:180]}). DecompStat Studio imports "
                        "only the binding DELTAS total decomposition (TDC) block of gmx_MMPBSA 1.7.x files whose "
                        "TDC/SDC/BDC blocks are structurally consistent; this file is not supported."
                    ),
                    remediation=(
                        "For AMBER MMPBSA.py re-run with `dec_verbose=0` and `-deo FINAL_DECOMP_MMPBSA.csv`. "
                        "For gmx_MMPBSA, set `dec_verbose = 0` in `_GMXMMPBSA_info` and run `gmx_MMPBSA --rewrite-output` "
                        "to regenerate TDC-only per-frame files without repeating the calculation (back up FINAL_* "
                        "outputs first; see the User Guide)."
                    ),
                    energy_family=energy_family,
                    skipped_sections=non_deltas_sections,
                ),
                [],
            )

    if deltas_count == 0:
        if non_deltas_sections:
            first_prod = all_blocks[0].producer if all_blocks and all_blocks[0].producer != "unknown" else "unknown"
            return (
                _refuse(
                    code="NO_DELTAS_SECTION",
                    kind="no_deltas",
                    producer=first_prod,
                    format_shape="stability_or_per_molecule_only",
                    message=(
                        f"No binding `DELTAS:` section found (only per-molecule sections: {', '.join(non_deltas_sections)}). "
                        "Stability / non-binding decompositions are not supported."
                    ),
                    remediation="Run a binding-energy decomposition with receptor and ligand masks and `-deo FINAL_DECOMP_MMPBSA.csv`.",
                    energy_family=energy_family,
                    skipped_sections=non_deltas_sections,
                ),
                [],
            )
        return (
            _refuse(
                code="UNRECOGNIZED_FORMAT",
                kind="invalid",
                producer="unknown",
                format_shape="unrecognized_csv",
                message="File does not contain a recognized AMBER MMPBSA.py or gmx_MMPBSA per-frame `DELTAS:` decomposition section.",
                remediation="Verify that you selected the per-frame `-deo FINAL_DECOMP_MMPBSA.csv` output from MMPBSA.py or gmx_MMPBSA.",
                energy_family=energy_family,
                skipped_sections=non_deltas_sections,
            ),
            [],
        )

    # ------------------------------------------------------------------ integrity validation (v0.3.1 B, PRA-04)
    def _fail(
        code: str,
        message: str,
        remediation: str,
        *,
        producer: str,
        shape: str,
        kind: str = "invalid",
    ) -> tuple[DetectedNativeFormat, list[tuple[int, str, float, str]]]:
        return (
            _refuse(
                code=code,
                kind=kind,
                producer=producer,
                format_shape=shape,
                message=message,
                remediation=remediation,
                energy_family=energy_family,
                skipped_sections=non_deltas_sections,
            ),
            [],
        )

    if unknown_block_markers:
        return _fail(
            "UNSUPPORTED_MULTI_BLOCK",
            "Unrecognized decomposition block heading(s) rejected: " + "; ".join(unknown_block_markers[:4]) + ".",
            "Use an unmodified per-residue MMPBSA.py or gmx_MMPBSA per-frame CSV containing only TDC, SDC and BDC blocks.",
            producer=deltas_tdc_block.producer if deltas_tdc_block else "unknown",
            shape="unknown_block_heading",
            kind="multi_block",
        )

    has_sdc_bdc = bool(sdc_bdc_blocks)
    expected_kinds = ["TDC", "SDC", "BDC"] if has_sdc_bdc else ["TDC"]
    validating_sections = [sec for sec in sections_order if blocks_by_section.get(sec)]
    section_tdc_frames: list[tuple[str, list[int]]] = []

    if (
        deltas_count > 0
        and deltas_tdc_block is not None
        and deltas_tdc_block.header is not None
        and not deltas_tdc_block.aborted
        and deltas_tdc_block.n_rows == 0
    ):
        return _fail(
            "EMPTY_DATA",
            "DELTAS Total Decomposition section contains zero valid per-frame data rows.",
            "Check that the MMPBSA.py / gmx_MMPBSA run completed and wrote per-frame DELTAS rows.",
            producer=deltas_tdc_block.producer if deltas_tdc_block.producer != "unknown" else "unknown",
            shape="empty_deltas_table",
        )

    for sec in validating_sections:
        sec_blocks = blocks_by_section[sec]
        kinds = [b.kind for b in sec_blocks]
        if kinds != expected_kinds:
            return _fail(
                "INCOMPLETE_BLOCK_COVERAGE",
                (
                    f"Section {sec!r} contains decomposition blocks {kinds}, but this file's observed block layout "
                    f"requires {expected_kinds} in every section (missing, duplicated, reordered or extra blocks "
                    "indicate a modified or truncated native file)."
                ),
                "Re-export a complete, unmodified per-frame CSV from MMPBSA.py or gmx_MMPBSA.",
                producer=deltas_tdc_block.producer if deltas_tdc_block else "unknown",
                shape="incomplete_block_layout",
            )
        for blk in sec_blocks:
            if (
                blk.aborted
                or blk.header is None
                or blk.n_rows == 0
                or not blk.frames_order
                or blk.expected_entities is None
            ):
                return _fail(
                    "INCOMPLETE_BLOCK_COVERAGE",
                    f"Block {_block_label(blk)} contains no valid per-frame data rows.",
                    "Re-export a complete, unmodified per-frame CSV from MMPBSA.py or gmx_MMPBSA.",
                    producer=blk.producer,
                    shape="empty_block",
                )
        if len(sec_blocks) == 3:
            tdc, sdc, bdc = sec_blocks
            if not (tdc.frames_order == sdc.frames_order == bdc.frames_order):
                return _fail(
                    "INCOMPLETE_BLOCK_COVERAGE",
                    (
                        f"Section {sec!r} blocks disagree on frame coverage (TDC: {len(tdc.frames_order)} frames, "
                        f"SDC: {len(sdc.frames_order)}, BDC: {len(bdc.frames_order)}); a complete gmx_MMPBSA file "
                        "covers the same frames in every block."
                    ),
                    "Re-export a complete, unmodified per-frame CSV from gmx_MMPBSA.",
                    producer=tdc.producer,
                    shape="inconsistent_block_frames",
                )
            if (
                tdc.n_rows != sdc.n_rows
                or tdc.n_rows != bdc.n_rows
                or tdc.expected_entities_set != sdc.expected_entities_set
                or tdc.expected_entities_set != bdc.expected_entities_set
                or tdc.seq_hash.hexdigest() != sdc.seq_hash.hexdigest()
                or tdc.seq_hash.hexdigest() != bdc.seq_hash.hexdigest()
            ):
                return _fail(
                    "INCOMPLETE_BLOCK_COVERAGE",
                    (
                        f"Section {sec!r} blocks disagree on residue coverage or row order (TDC: {tdc.n_rows} rows, "
                        f"SDC: {sdc.n_rows}, BDC: {bdc.n_rows})."
                    ),
                    "Re-export a complete, unmodified per-frame CSV from gmx_MMPBSA.",
                    producer=tdc.producer,
                    shape="inconsistent_block_residues",
                )
            worst = 0.0
            for i in range(tdc.n_rows):
                dev = abs(tdc.totals[i] - sdc.totals[i] - bdc.totals[i])
                if dev > worst:
                    worst = dev
            if worst > GMX_COMPONENT_SUM_TOLERANCE:
                return _fail(
                    "INCONSISTENT_BLOCK_TOTALS",
                    (
                        f"Section {sec!r}: printed TDC TOTAL disagrees with printed SDC + BDC TOTAL by {worst:.4f} "
                        f"kcal/mol (tolerance <= {GMX_COMPONENT_SUM_TOLERANCE} kcal/mol); the blocks do not belong "
                        "together or the file is corrupted."
                    ),
                    "Re-export the file from gmx_MMPBSA; never substitute SDC + BDC for the printed TDC values.",
                    producer=tdc.producer,
                    shape="inconsistent_block_totals",
                )
        tdc_block = next(b for b in sec_blocks if b.kind == "TDC")
        section_tdc_frames.append((sec, tdc_block.frames_order))

    # Cross-section frame coverage: compare actual frame identifiers (no assumption of constant step)
    if len(section_tdc_frames) > 1:
        ref_sec, ref_frames = section_tdc_frames[0]
        for sec, frames in section_tdc_frames[1:]:
            if frames != ref_frames:
                ref_set, sec_set = set(ref_frames), set(frames)
                only_ref = [f for f in ref_frames if f not in sec_set][:5]
                only_sec = [f for f in frames if f not in ref_set][:5]
                return _fail(
                    "INCOMPLETE_SECTION_COVERAGE",
                    (
                        f"Native sections disagree on frame coverage: {ref_sec!r} lists {len(ref_frames)} frame(s) "
                        f"({ref_frames[0]}..{ref_frames[-1]}) while {sec!r} lists {len(frames)} frame(s) "
                        f"({frames[0]}..{frames[-1]}); frames only in {ref_sec!r}: {only_ref}; only in {sec!r}: "
                        f"{only_sec}. This indicates a truncated or incomplete native file."
                    ),
                    "Re-export a complete, non-truncated per-frame CSV from MMPBSA.py or gmx_MMPBSA.",
                    producer=deltas_tdc_block.producer if deltas_tdc_block else "unknown",
                    shape="incomplete_section_frame_coverage",
                )

    if (
        total_rows == 0
        or deltas_tdc_block is None
        or not deltas_tdc_block.frames_order
        or not deltas_tdc_block.expected_entities
    ):
        return _fail(
            "EMPTY_DATA",
            "DELTAS Total Decomposition section contains zero valid per-frame data rows.",
            "Check that the MMPBSA.py / gmx_MMPBSA run completed and wrote per-frame DELTAS rows.",
            producer=deltas_tdc_block.producer if deltas_tdc_block else "unknown",
            shape="empty_deltas_table",
        )

    # ------------------------------------------------------------------ success metadata
    tdc_ok = deltas_tdc_block
    active_producer = tdc_ok.producer
    has_location_col = tdc_ok.has_location_col
    seen_frames_order = tdc_ok.frames_order
    expected_entities = tdc_ok.expected_entities or []
    frame_min = seen_frames_order[0]
    frame_max = seen_frames_order[-1]
    has_gaps = any(b - a != 1 for a, b in zip(seen_frames_order, seen_frames_order[1:]))
    max_comp_diff = tdc_ok.max_comp_diff
    sample_residues = tdc_ok.sample_residues
    two_decimal_all = tdc_ok.two_decimal_all

    blocks_found: list[str] = []
    for blk in all_blocks:
        if blk.kind not in blocks_found:
            blocks_found.append(blk.kind)
    blocks_found = [k for k in _BLOCK_MARKER_TOKENS if k in blocks_found]
    block_used = "TDC"
    blocks_unused = [k for k in blocks_found if k != block_used]

    if active_producer == "amber_mmpbsa":
        frame_semantics = "amber_analysed_frame_ordinal"
        format_shape = "amber_mmpbsa_per_frame_deltas_tdc_with_location"
        tol_used = AMBER_COMPONENT_SUM_TOLERANCE
        precision_note = (
            "AMBER MMPBSA.py prints sander per-frame terms (typically 3+ decimals) and exact floating-point sums for TOTAL; "
            "Frame # represents analysed-frame ordinals (1..N), not necessarily trajectory frame indices or physical time."
        )
        warnings_list.append(
            "AMBER Location tokens (e.g., 'R ALA   1') do not encode PDB chain IDs or insertion codes; "
            "3D structural colouring is disabled by default until unambiguous correspondence is verified."
        )
        if has_gaps:
            warnings_list.append(
                f"Non-consecutive AMBER Frame # values observed ({frame_min}..{frame_max}, {len(seen_frames_order)} frames)."
            )
    else:
        frame_semantics = "gmx_trajectory_frame_index"
        format_shape = "gmx_mmpbsa_per_frame_deltas_tdc"
        tol_used = GMX_COMPONENT_SUM_TOLERANCE
        precision_note = (
            "gmx_MMPBSA rounds each printed per-frame energy term and TOTAL independently to 0.01 kcal/mol "
            "(2 decimal places); printed TOTAL values are preserved verbatim without re-summation or re-rounding."
        )
        warnings_list.append(
            "gmx_MMPBSA per-frame precision is 0.01 kcal/mol (rounded by producer); printed TOTAL values are preserved verbatim."
        )
        warnings_list.append(
            "gmx_MMPBSA residue tokens reflect topology-preparation numbering; 3D structural colouring is disabled by default "
            "because name and residue-number agreement alone does not establish unambiguous biological correspondence."
        )

        if has_gaps:
            warnings_list.append(
                f"Non-consecutive gmx_MMPBSA trajectory frame indices preserved ({frame_min}..{frame_max}, "
                f"{len(seen_frames_order)} frames; physical time_ps is not inferred)."
            )
        if not two_decimal_all:
            warnings_list.append(
                "More than 2 decimal places observed in printed gmx_MMPBSA TOTAL values; values preserved verbatim."
            )
        if blocks_unused:
            warnings_list.append(
                "The file also contains sidechain (SDC) and backbone (BDC) decomposition blocks in its native sections. "
                "Only the binding DELTAS total decomposition (TDC) block was imported; the SDC/BDC blocks were "
                "structurally validated and not imported (TDC is never reconstructed from SDC + BDC). TDC-only and "
                "TDC+SDC+BDC files are the indistinguishable output formats of gmx_MMPBSA dec_verbose 0/2 and 1/3, "
                "so the exact setting is not recorded."
            )

    warnings_list.append(
        "Physical time (time_ps), protocol parameters (igb/PB, radii, salt, masks), replica identity, and cross-method "
        "snapshot sharing are not encoded in native decomposition files and are never inferred."
    )

    info = DetectedNativeFormat(
        **base_kwargs,
        producer=active_producer,
        supported=True,
        kind="per_frame_deltas",
        format_shape=format_shape,
        energy_family=energy_family,
        frame_semantics=frame_semantics,
        has_location_column=has_location_col,
        n_frames=len(seen_frames_order),
        n_entities=len(expected_entities),
        n_rows=total_rows,
        frame_min=frame_min,
        frame_max=frame_max,
        has_frame_gaps=has_gaps,
        sample_residues=sample_residues,
        max_component_sum_diff=max_comp_diff,
        component_sum_tolerance=tol_used,
        precision_note=precision_note,
        skipped_sections=non_deltas_sections,
        warnings=warnings_list,
        blocks_found=blocks_found,
        block_used=block_used,
        blocks_unused=blocks_unused,
    )
    return info, collected_rows




def inspect_native_decomposition(
    path: pathlib.Path | str,
    *,
    allowed_roots: list[pathlib.Path] | None = None,
    max_bytes: int = DEFAULT_MAX_NATIVE_BYTES,
) -> DetectedNativeFormat:
    """Inspect and validate a candidate native AMBER/gmx_MMPBSA file completely without writing output."""
    safe_path = validate_safe_local_path(path, allowed_roots=allowed_roots)
    text, raw_sha256, raw_size = _read_bounded_text_and_hash(safe_path, max_bytes=max_bytes)
    info, _ = _parse_and_validate_text(
        text,
        basename=safe_path.name,
        raw_sha256=raw_sha256,
        raw_size=raw_size,
        collect_rows=False,
    )
    return info


def parse_native_decomposition(
    path: pathlib.Path | str,
    *,
    allowed_roots: list[pathlib.Path] | None = None,
    max_bytes: int = DEFAULT_MAX_NATIVE_BYTES,
) -> tuple[DetectedNativeFormat, list[tuple[int, str, float, str]]]:
    """Parse and validate a supported native per-frame DELTAS TDC CSV; raises NativeImportError on any refusal."""
    safe_path = validate_safe_local_path(path, allowed_roots=allowed_roots)
    text, raw_sha256, raw_size = _read_bounded_text_and_hash(safe_path, max_bytes=max_bytes)
    info, rows = _parse_and_validate_text(
        text,
        basename=safe_path.name,
        raw_sha256=raw_sha256,
        raw_size=raw_size,
        collect_rows=True,
    )
    if not info.supported:
        raise NativeImportError(info.error_code or "UNSUPPORTED_FORMAT", info.error_message, remediation=info.remediation)
    return info, rows


def _paths_alias(path_a: pathlib.Path | str, path_b: pathlib.Path | str) -> bool:
    """Return True when two paths identify the same file (resolved path, symlink or hardlink alias).

    Uses ``os.path.samefile`` when both paths exist (covers POSIX/Windows hardlinks and symlinks) and
    compares ``os.path.normcase`` of resolved absolute paths otherwise (covers Windows case-insensitive
    path identity and symlinked parent directories).
    """
    pa = pathlib.Path(path_a).expanduser()
    pb = pathlib.Path(path_b).expanduser()
    try:
        if pa.exists() and pb.exists() and os.path.samefile(pa, pb):
            return True
    except OSError:
        pass
    try:
        ra = os.path.normcase(str(pa.resolve(strict=False)))
        rb = os.path.normcase(str(pb.resolve(strict=False)))
        if ra == rb:
            return True
    except OSError:
        pass
    return False


def _atomic_write_pair(
    out_dir: pathlib.Path,
    *,
    csv_name: str,
    meta_name: str,
    csv_bytes: bytes,
    meta_bytes: bytes,
    overwrite: bool,
) -> tuple[pathlib.Path, pathlib.Path]:
    """Write canonical CSV + metadata transactionally, validate with unmodified decompstat==1.0.1, then commit."""
    out_dir.mkdir(parents=True, exist_ok=True)
    final_csv = (out_dir / csv_name).resolve()
    final_meta = (out_dir / meta_name).resolve()
    final_csv.relative_to(out_dir.resolve())
    final_meta.relative_to(out_dir.resolve())

    if not overwrite:
        for target in (final_csv, final_meta):
            if target.exists():
                raise NativeImportError(
                    "OUTPUT_EXISTS",
                    f"Output file already exists and overwrite is disabled: {target.name}",
                    remediation="Choose a new output stem/directory or pass --overwrite explicitly.",
                )

    stage_dir = pathlib.Path(tempfile.mkdtemp(prefix=".decompstat_import_stage_", dir=str(out_dir)))
    staged_csv = stage_dir / csv_name
    staged_meta = stage_dir / meta_name
    try:
        staged_csv.write_bytes(csv_bytes)
        staged_meta.write_bytes(meta_bytes)

        # Mandatory validation gate: unmodified decompstat==1.0.1 MUST accept the output before commit!
        df_check, meta_check = read_dataset(str(staged_csv), str(staged_meta))
        validate_dataset(df_check, meta_check)

        if overwrite:
            os.replace(staged_csv, final_csv)
            os.replace(staged_meta, final_meta)
        else:
            # Exclusive non-overwriting creation
            for src, dst in ((staged_csv, final_csv), (staged_meta, final_meta)):
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_BINARY"):
                    flags |= os.O_BINARY
                fd = os.open(str(dst), flags, 0o644)
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(src.read_bytes())
                except Exception:
                    dst.unlink(missing_ok=True)
                    raise
        return final_csv, final_meta
    except NativeImportError:
        raise
    except Exception as exc:
        raise NativeImportError(
            "CANONICAL_VALIDATION_FAILED",
            f"Converted canonical dataset failed decompstat==1.0.1 validation or atomic commit: {type(exc).__name__}: {exc}",
            remediation="Inspect the native input and user metadata identifiers for conflicts.",
        ) from exc
    finally:
        for p in (staged_csv, staged_meta):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            stage_dir.rmdir()
        except OSError:
            pass


def assemble_native_comparison(
    specs: list[NativeSourceSpec],
    out_dir: pathlib.Path | str,
    *,
    snapshots_shared_across_methods: bool = False,
    output_stem: str = "",
    overwrite: bool = False,
    allowed_roots: list[pathlib.Path] | None = None,
    max_bytes: int = DEFAULT_MAX_NATIVE_BYTES,
) -> ConversionResult:
    """Convert one or more native per-frame outputs into a validated canonical Schema v0.1 CSV + YAML metadata pair.

    Enforces:
    - Explicit user-confirmed (system_id, state_id, method_id, replica_id) per source.
    - No duplicate (system_id, state_id, replica_id, method_id) groups.
    - Never silently equates AMBER and gmx residue tokens or frame semantics.
    - snapshots_shared_across_methods defaults to False; setting True requires explicit matching rules.
    - Atomic validation through unmodified decompstat==1.0.1 before committing any output file.
    """
    if not specs:
        raise NativeImportError(
            "NO_SOURCES",
            "At least one native decomposition source must be provided.",
            remediation="Supply one or more native AMBER MMPBSA.py or gmx_MMPBSA -deo CSV files.",
        )

    safe_out_dir = validate_safe_local_path(out_dir, allowed_roots=allowed_roots, allow_nonexistent=True)

    seen_groups: set[tuple[str, str, str, str]] = set()
    parsed_entries: list[tuple[NativeSourceSpec, DetectedNativeFormat, list[tuple[int, str, float, str]]]] = []

    for spec in specs:
        sys_id = _validate_user_identifier("system_id", spec.system_id)
        st_id = _validate_user_identifier("state_id", spec.state_id)
        meth_id = _validate_user_identifier("method_id", spec.method_id)
        rep_id = _validate_user_identifier("replica_id", spec.replica_id)
        grp_key = (sys_id, st_id, rep_id, meth_id)
        if grp_key in seen_groups:
            raise NativeImportError(
                "DUPLICATE_SOURCE_GROUP",
                f"Duplicate source group identifier detected: system={sys_id!r}, state={st_id!r}, replica={rep_id!r}, method={meth_id!r}.",
                remediation="Assign a distinct method_id or replica_id to each imported native file.",
            )
        seen_groups.add(grp_key)
        clean_spec = NativeSourceSpec(
            path=spec.path,
            system_id=sys_id,
            state_id=st_id,
            method_id=meth_id,
            replica_id=rep_id,
        )
        info, rows = parse_native_decomposition(clean_spec.path, allowed_roots=allowed_roots, max_bytes=max_bytes)
        parsed_entries.append((clean_spec, info, rows))

    assembly_warnings: list[str] = []
    producers = {info.producer for _, info, _ in parsed_entries}
    frame_semantics_set = {info.frame_semantics for _, info, _ in parsed_entries}

    # Cross-source compatibility & shared-snapshot rules for multi-file assembly
    if len(parsed_entries) > 1:
        entity_sets = [{r[1] for r in rows} for _, _, rows in parsed_entries]
        common_entities = set.intersection(*entity_sets)
        if len(producers) > 1:
            assembly_warnings.append(
                f"Mixed producers assembled ({', '.join(sorted(producers))}): AMBER Location tokens and gmx_MMPBSA "
                "residue tokens are preserved verbatim and NEVER silently equated."
            )
        if not common_entities:
            assembly_warnings.append(
                "Imported sources share zero exact residue tokens (`res_1`); cross-protocol rank agreement and paired "
                "comparison require matching entity identifiers."
            )
        elif any(es != common_entities for es in entity_sets):
            assembly_warnings.append(
                f"Imported sources have partially overlapping residue sets ({len(common_entities)} common entities across "
                f"{len(parsed_entries)} sources); downstream comparisons operate on exact shared entities only."
            )

        if snapshots_shared_across_methods:
            # Strict scientific pairing gate (Prompt §§4-5): refuse unjustified pairing!
            if len(frame_semantics_set) > 1:
                raise NativeImportError(
                    "INCOMPATIBLE_FRAME_SEMANTICS_FOR_PAIRING",
                    (
                        "Cannot enable snapshots_shared_across_methods=true across incompatible frame semantics "
                        f"({', '.join(sorted(frame_semantics_set))}). AMBER analysed-frame ordinals cannot be equated "
                        "with gmx_MMPBSA trajectory frame indices."
                    ),
                    remediation="Leave snapshots_shared_across_methods=false or pair protocols produced with compatible frame indexing.",
                )
            if len(producers) > 1 or not common_entities:
                raise NativeImportError(
                    "INCOMPATIBLE_ENTITIES_FOR_PAIRING",
                    (
                        "Cannot enable snapshots_shared_across_methods=true: imported sources have zero common exact residue "
                        "tokens (AMBER and gmx_MMPBSA tokens are never silently equated)."
                    ),
                    remediation="Verify that both protocols share exact residue identifiers, or leave snapshots_shared_across_methods=false.",
                )
            # Check that at least two distinct methods share the same (system_id, state_id, replica_id) and share frames
            by_ssr: dict[tuple[str, str, str], list[set[int]]] = {}
            for clean_spec, _info, rows in parsed_entries:
                ssr = (clean_spec.system_id, clean_spec.state_id, clean_spec.replica_id)
                by_ssr.setdefault(ssr, []).append({r[0] for r in rows})
            if not any(len(fsets) >= 2 and bool(set.intersection(*fsets)) for fsets in by_ssr.values()):
                raise NativeImportError(
                    "NO_SHARED_SNAPSHOTS_FOR_PAIRING",
                    (
                        "Cannot enable snapshots_shared_across_methods=true: no two methods share the same "
                        "(system_id, state_id, replica_id) with overlapping native Frame # indices."
                    ),
                    remediation=(
                        "Ensure paired protocols share the same system_id, state_id, replica_id, and Frame # indices, "
                        "or leave snapshots_shared_across_methods=false."
                    ),
                )
            assembly_warnings.append(
                "User explicitly confirmed snapshots_shared_across_methods=true across matching (system, state, replica) "
                "and Frame # indices; paired comparison will enforce strict snapshot intersection inside decompstat==1.0.1."
            )
        else:
            assembly_warnings.append(
                "snapshots_shared_across_methods=false (conservative default): paired protocol comparison remains disabled "
                "unless you explicitly confirm that integer Frame # values represent identical trajectory snapshots."
            )
    elif snapshots_shared_across_methods:
        raise NativeImportError(
            "PAIRING_REQUIRES_MULTIPLE_PROTOCOLS",
            "snapshots_shared_across_methods=true requires at least two imported protocol datasets.",
            remediation="Leave snapshots_shared_across_methods=false for a single-protocol import.",
        )

    # Emit deterministic canonical CSV bytes (LF newlines, exact printed TOTAL strings preserved!)
    csv_buf = io.StringIO(newline="")
    writer = csv.writer(csv_buf, lineterminator="\n")
    writer.writerow(
        [
            "sample_id",
            "system_id",
            "state_id",
            "replica_id",
            "method_id",
            "frame_id",
            "res_1",
            "res_2",
            "component",
            "energy_unit",
            "energy_total",
        ]
    )
    total_rows = 0
    all_frames: set[int] = set()
    all_entities: set[str] = set()
    source_records: list[dict[str, Any]] = []

    for clean_spec, info, rows in parsed_entries:
        for frame_id, res_token, _total_val, raw_total_str in rows:
            writer.writerow(
                [
                    _format_sample_id(frame_id),
                    clean_spec.system_id,
                    clean_spec.state_id,
                    clean_spec.replica_id,
                    clean_spec.method_id,
                    str(frame_id),
                    res_token,
                    DECOMP_PARTNER_ALL,
                    "total",
                    "kcal/mol",
                    raw_total_str,
                ]
            )
            total_rows += 1
            all_frames.add(frame_id)
            all_entities.add(res_token)
        source_records.append(
            {
                "system_id": clean_spec.system_id,
                "state_id": clean_spec.state_id,
                "replica_id": clean_spec.replica_id,
                "method_id": clean_spec.method_id,
                **info.to_summary_dict(),
            }
        )

    csv_bytes = csv_buf.getvalue().encode("utf-8")
    csv_sha256 = hashlib.sha256(csv_bytes).hexdigest()

    # Collect unique warnings preserving order
    combined_warnings: list[str] = []
    for _spec, info, _rows in parsed_entries:
        for w in info.warnings:
            if w not in combined_warnings:
                combined_warnings.append(w)
    for w in assembly_warnings:
        if w not in combined_warnings:
            combined_warnings.append(w)

    snap_desc_parts = [
        f"{rec['method_id']}({rec['producer']}:{rec['frame_semantics']},frames={rec['frame_min']}..{rec['frame_max']},n={rec['n_frames']},sha256={rec['source_sha256'][:12]})"
        for rec in source_records
    ]
    snapshot_definition = (
        "Native per-frame DELTAS TDC import via "
        + IMPORTER_ID
        + "; sample_id=F{frame_id:05d}; res_2="
        + DECOMP_PARTNER_ALL
        + "; time_ps omitted (not inferred); sources: "
        + "; ".join(snap_desc_parts)
    )

    provenance_block: dict[str, Any] = {
        "native_import": True,
        "structure_correspondence_verified": False,
        "importer": IMPORTER_ID,
        "conversion_rules": {
            "sample_id_template": "F{frame_id:05d}",
            "res_2_sentinel": DECOMP_PARTNER_ALL,
            "component": "total",
            "energy_unit": "kcal/mol",
            "time_ps_policy": "omitted_never_inferred",
            "total_preservation": "printed_TOTAL_verbatim_never_replaced_by_component_sum",
            "amber_component_sum_tolerance_kcal_mol": AMBER_COMPONENT_SUM_TOLERANCE,
            "gmx_component_sum_tolerance_kcal_mol": GMX_COMPONENT_SUM_TOLERANCE,
        },
        "canonical_csv_sha256": csv_sha256,
        "sources": source_records,
        "warnings": combined_warnings,
    }

    metadata_dict = {
        "schema_version": "0.1",
        "energy_unit": "kcal/mol",
        "sign_convention": "negative_is_stabilizing",
        "snapshots_shared_across_methods": bool(snapshots_shared_across_methods),
        "snapshot_definition": snapshot_definition,
        "provenance": provenance_block,
    }
    meta_bytes = yaml.safe_dump(metadata_dict, sort_keys=False, allow_unicode=True).encode("utf-8")
    meta_sha256 = hashlib.sha256(meta_bytes).hexdigest()

    # Safe deterministic output stem
    raw_stem = output_stem.strip()
    if raw_stem:
        if "/" in raw_stem or "\\" in raw_stem or ".." in raw_stem:
            raise NativeImportError(
                "INVALID_OUTPUT_STEM",
                "output_stem must be a single filename stem without path separators or '..'.",
                remediation="Provide a simple stem such as 'braf_gb2_vs_gb5'.",
            )
        safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in raw_stem).strip("_")
    else:
        first_spec = parsed_entries[0][0]
        methods_tag = "_vs_".join(spec.method_id for spec, _, _ in parsed_entries[:3])
        safe_stem = "".join(
            c if c.isalnum() or c in "-_" else "_"
            for c in f"{first_spec.system_id}_{methods_tag}_canonical"
        ).strip("_")
    if not safe_stem:
        safe_stem = "native_import_canonical"

    # Input integrity (v0.3.1): output paths must never alias or overwrite any original input file,
    # including with --overwrite, through resolved paths, symlinks/hardlinks or Windows path identity.
    # This check runs before any output directory or file is created.
    candidate_csv = safe_out_dir / f"{safe_stem}.csv"
    candidate_meta = safe_out_dir / f"{safe_stem}_metadata.yaml"
    input_paths = [pathlib.Path(spec.path).expanduser() for spec in specs]
    for target in (candidate_csv, candidate_meta):
        for src_path in input_paths:
            if _paths_alias(target, src_path):
                raise NativeImportError(
                    "OUTPUT_ALIASES_INPUT",
                    (
                        f"Refusing to write output '{target.name}': the output path resolves to the original native "
                        f"input file '{pathlib.Path(src_path).name}'. Original input files are never overwritten or "
                        "modified, even with --overwrite."
                    ),
                    remediation=(
                        "Choose a different --out-dir or --output-stem so that no output file aliases a native input file."
                    ),
                )

    final_csv, final_meta = _atomic_write_pair(
        safe_out_dir,
        csv_name=f"{safe_stem}.csv",
        meta_name=f"{safe_stem}_metadata.yaml",
        csv_bytes=csv_bytes,
        meta_bytes=meta_bytes,
        overwrite=overwrite,
    )

    return ConversionResult(
        canonical_csv_path=final_csv,
        metadata_path=final_meta,
        canonical_csv_sha256=csv_sha256,
        metadata_sha256=meta_sha256,
        n_rows=total_rows,
        n_frames=len(all_frames),
        n_entities=len(all_entities),
        snapshots_shared_across_methods=bool(snapshots_shared_across_methods),
        sources=source_records,
        warnings=combined_warnings,
        provenance=provenance_block,
    )


def convert_native_to_canonical(
    spec: NativeSourceSpec,
    out_dir: pathlib.Path | str,
    *,
    output_stem: str = "",
    overwrite: bool = False,
    allowed_roots: list[pathlib.Path] | None = None,
    max_bytes: int = DEFAULT_MAX_NATIVE_BYTES,
) -> ConversionResult:
    """Convert a single native AMBER/gmx_MMPBSA per-frame DELTAS CSV into canonical Schema v0.1 CSV + YAML."""
    return assemble_native_comparison(
        [spec],
        out_dir,
        snapshots_shared_across_methods=False,
        output_stem=output_stem,
        overwrite=overwrite,
        allowed_roots=allowed_roots,
        max_bytes=max_bytes,
    )
