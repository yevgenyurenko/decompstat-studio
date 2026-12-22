"""PDB parser, strict residue-identity StructureMapper (insertion codes, alias table), and colorblind-safe palettes.

Scientific safety rule (Phase 2C, audit F-1/F-17):

* an energy value is **only** associated with a PDB residue when the residue type is
  identity-consistent (exact name, or a documented force-field alias such as
  ``HIE``/``HIS``, ``CYX``/``CYS``, ``ASH``/``ASP``, ``GLH``/``GLU``, ``LYN``/``LYS``,
  ``MSE``/``MET``);
* a residue-type conflict is reported as ``mismatch`` and is never mapped;
* ambiguous candidates and many-to-one assignments are rejected;
* identifiers without a residue name are ``unverified`` (never treated as exact);
* no numbering offset is ever guessed -- ``resseq_offset`` is an explicit user input.
"""
from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass
from typing import Any

import pandas as pd

# Force-field / preparation-tool residue variants -> canonical amino-acid name.
# Only residue-type-compatible aliases are accepted; anything else is a MISMATCH.
RESIDUE_ALIASES: dict[str, str] = {
    "HID": "HIS",
    "HIE": "HIS",
    "HIP": "HIS",
    "HSD": "HIS",
    "HSE": "HIS",
    "HSP": "HIS",
    "CYX": "CYS",
    "CYM": "CYS",
    "ASH": "ASP",
    "GLH": "GLU",
    "LYN": "LYS",
    "MSE": "MET",
}

# Classification vocabulary (single source of truth for UI counts and tests).
CLASS_EXACT = "exact"
CLASS_ALIAS = "alias"
CLASS_UNVERIFIED = "unverified"
CLASS_MISMATCH = "mismatch"
CLASS_AMBIGUOUS = "ambiguous"
CLASS_UNMATCHED = "unmatched"
CLASS_ORDER = (CLASS_EXACT, CLASS_ALIAS, CLASS_UNVERIFIED, CLASS_MISMATCH, CLASS_AMBIGUOUS, CLASS_UNMATCHED)


def canonical_resname(name: str | None) -> str:
    """Return the canonical amino-acid name for a residue name (alias-aware)."""
    n = str(name or "").strip().upper()
    return RESIDUE_ALIASES.get(n, n)


def resname_relation(entity_resname: str | None, pdb_resname: str) -> str:
    """Classify the relation between an entity residue name and a PDB residue name.

    Returns ``"exact"``, ``"alias"``, ``"unverified"`` (no name in identifier) or ``"mismatch"``.
    """
    if entity_resname is None:
        return CLASS_UNVERIFIED
    ent = str(entity_resname).strip().upper()
    pdb = str(pdb_resname).strip().upper()
    if not ent:
        return CLASS_UNVERIFIED
    if ent == pdb:
        return CLASS_EXACT
    if canonical_resname(ent) == canonical_resname(pdb):
        return CLASS_ALIAS
    return CLASS_MISMATCH


@dataclass(frozen=True)
class PDBResidue:
    chain: str
    resseq: int
    icode: str
    resname: str
    ca_xyz: tuple[float, float, float]

    @property
    def key(self) -> str:
        return f"{self.chain}:{self.resseq}{self.icode}"

    @property
    def label(self) -> str:
        return f"{self.chain}:{self.resname}{self.resseq}{self.icode}"


@dataclass
class MappingSummary:
    """Result of a strict entity -> PDB residue mapping.

    ``entity_to_pdb_key`` and ``pdb_key_to_entity`` only contain identity-verified
    (``exact``/``alias``) assignments.  Everything else is listed in the mapping table
    with an explicit classification and is never used to colour a structure.
    """

    total_entities: int
    matched_count: int
    unmatched_count: int
    entity_to_pdb_key: dict[str, str]
    pdb_key_to_entity: dict[str, str]
    unmatched_entities: list[str]
    mapping_table: pd.DataFrame
    exact_count: int = 0
    alias_count: int = 0
    unverified_count: int = 0
    mismatch_count: int = 0
    ambiguous_count: int = 0
    entity_to_pdb_key_unverified: dict[str, str] | None = None
    rejected_examples: list[str] | None = None
    unmatched_class_count: int = 0
    max_consecutive_mismatches: int = 0
    mismatches_by_chain: dict[str, int] | None = None

    @property
    def name_consistent_count(self) -> int:
        """Count of exact + alias residue-name-consistent matches (not proof of structural identity alone)."""
        return int(self.exact_count + self.alias_count)

    @property
    def identity_verified_count(self) -> int:
        """Backward-compatible alias for ``name_consistent_count``."""
        return self.name_consistent_count

    @property
    def rejected_count(self) -> int:
        return int(self.mismatch_count + self.ambiguous_count)

    def has_systematic_numbering_conflict(self) -> tuple[bool, str]:
        """Detect numbering/correspondence conflicts where remaining name matches may be coincidental (Phase 3A M1).

        Fail-closed triggers:
        * conflicts outnumber name-consistent assignments (e.g., wrong global numbering scheme);
        * >= 2 consecutive residue-type mismatches along a chain in PDB order (contiguous shifted segment);
        * >= 3 mismatches in a single chain comprising >= 10% of resolved entities (clustered numbering conflict).
        """
        consistent = self.name_consistent_count
        if self.rejected_count > consistent:
            return (
                True,
                f"{self.rejected_count} conflicting identifier(s) outnumber the {consistent} "
                f"name-consistent assignment(s) (mismatch={self.mismatch_count}, ambiguous={self.ambiguous_count})",
            )
        if self.max_consecutive_mismatches >= 2:
            return (
                True,
                f"contiguous numbering conflict detected ({self.max_consecutive_mismatches} consecutive "
                f"residue-type mismatches in PDB order; total mismatch={self.mismatch_count})",
            )
        denom = consistent + self.mismatch_count
        max_chain_mm = max((self.mismatches_by_chain or {}).values(), default=0)
        if max_chain_mm >= 3 and denom > 0 and (self.mismatch_count / denom) >= 0.10:
            return (
                True,
                f"clustered residue-type conflicts ({self.mismatch_count} mismatches across {denom} "
                f"positional hits, {100.0 * self.mismatch_count / denom:.1f}% conflict rate)",
            )
        return False, ""

    def colouring_gate(self, *, allow_partial: bool = False) -> tuple[bool, str]:
        """Decide whether residue colouring is scientifically permissible.

        Strict by default: any residue-type mismatch or ambiguous assignment disables
        colouring.

        Phase 3A (audit M1), fail-closed rules:

        * ``unverified`` identifiers (no residue name) are **never** colourable, with or
          without the explicit override;
        * coincidental name matches are never presented as verified structural correspondence;
          eligible override assignments are labelled **name-consistent** (never "identity-verified");
        * when systematic numbering conflicts exist (dominant conflicts, contiguous shifted
          mismatch segments, or clustered conflicts), unsafe partial colouring stays disabled
          even with the explicit override.
        """
        consistent = self.name_consistent_count
        if self.total_entities == 0:
            return False, "no entities to map"
        if not allow_partial:
            if self.rejected_count > 0:
                return (
                    False,
                    f"{self.rejected_count} identifier(s) conflict with the loaded structure "
                    f"(mismatch={self.mismatch_count}, ambiguous={self.ambiguous_count}); "
                    "colouring disabled. Verify numbering/offset or, only for isolated non-systematic "
                    "point differences, enable the explicit override to colour name-consistent residues "
                    "(the override is refused when systematic numbering conflicts are detected).",
                )
            if consistent == 0:
                if self.unverified_count > 0:
                    return (
                        False,
                        f"{self.unverified_count} identifier(s) carry no residue name and cannot be "
                        "checked for residue-type consistency; colouring disabled.",
                    )
                return False, "no name-consistent residues in this selection"
            if self.unverified_count:
                return (
                    True,
                    f"colouring {consistent} name-consistent residue(s) with zero conflicts; "
                    f"{self.unverified_count} unverified identifier(s) are never coloured",
                )
            return True, f"colouring {consistent} name-consistent residue(s) (zero conflicts)"

        # Explicit override requested: fail closed whenever systematic numbering conflicts exist.
        sys_conflict, conflict_detail = self.has_systematic_numbering_conflict()
        if sys_conflict:
            return (
                False,
                f"override refused: {conflict_detail}; the residue numbering scheme appears inconsistent "
                "and remaining name-consistent matches may be coincidental. Colouring stays disabled.",
            )
        if consistent == 0:
            return (
                False,
                "no name-consistent residues in this selection; the override cannot colour "
                "unverified identifiers",
            )
        return True, (
            f"override: colouring {consistent} name-consistent residue(s) only (not structurally verified "
            f"across conflicting positions); mismatch={self.mismatch_count}, ambiguous={self.ambiguous_count}, "
            f"unverified={self.unverified_count} are never coloured"
        )

    def colouring_eligible(self, *, allow_partial: bool = False) -> dict[str, str]:
        """Entities that may be coloured and their PDB keys (name-consistent exact/alias only).

        Unverified, mismatched and ambiguous identifiers are never eligible; the explicit
        override only relaxes the gate for isolated non-systematic conflicts, and never widens
        the eligible set beyond ``exact``/``alias`` assignments.
        """
        allowed, _reason = self.colouring_gate(allow_partial=allow_partial)
        if not allowed:
            return {}
        return dict(self.entity_to_pdb_key)

    def counts(self) -> dict[str, int]:
        return {
            CLASS_EXACT: int(self.exact_count),
            CLASS_ALIAS: int(self.alias_count),
            CLASS_UNVERIFIED: int(self.unverified_count),
            CLASS_MISMATCH: int(self.mismatch_count),
            CLASS_AMBIGUOUS: int(self.ambiguous_count),
            CLASS_UNMATCHED: int(self.unmatched_class_count),
        }

    def counts_text(self) -> str:
        return ", ".join(f"{k}={v}" for k, v in self.counts().items())



def parse_pdb_ca_residues(pdb_text: str) -> list[PDBResidue]:
    """Parse unique protein CA residues preserving chain, resseq, and insertion code."""
    seen: set[tuple[str, int, str]] = set()
    out: list[PDBResidue] = []
    for line in pdb_text.splitlines():
        if not line.startswith("ATOM  "):
            continue
        if len(line) < 54:
            continue
        if line[12:16].strip() != "CA":
            continue
        altloc = line[16].strip()
        if altloc not in ("", "A"):
            continue
        chain = line[21].strip() or "_"
        try:
            resseq = int(line[22:26].strip())
            x = float(line[30:38])
            y = float(line[38:46])
            z = float(line[46:54])
        except ValueError:
            continue
        icode = line[26].strip()
        resname = line[17:20].strip()
        ident = (chain, resseq, icode)
        if ident in seen:
            continue
        seen.add(ident)
        out.append(PDBResidue(chain=chain, resseq=resseq, icode=icode, resname=resname, ca_xyz=(x, y, z)))
    return out


def parse_entity_token(entity_id: str) -> tuple[str | None, str | None, int | None, str]:
    """Parse common DecompStat/MMPBSA entity formats into (chain, resname, resseq, icode).

    Supported examples:
    - 'R:B:GLY:2:A' -> ('B', 'GLY', 2, 'A') (role + chain + resname + resseq + icode)
    - 'R::SER:3' -> ('_', 'SER', 3, '') (role + explicit blank chain)
    - 'R:A:ARG:44' -> ('A', 'ARG', 44, '') (role + chain form used by public RC data)
    - 'A:ARG:120' / 'B:GLY:11' / '_:ARG:44' -> ('A'/'B'/'_', 'ARG'/'GLY', 120/11/44, '')
    - 'H:TYR60A' -> ('H', 'TYR', 60, 'A')
    - 'H:60A' -> ('H', None, 60, 'A')
    - 'TYR60A' / 'TYR_385' / 'ARG 120' -> (None, 'TYR', 60, 'A') (chainless)
    - '385' -> (None, None, 385, '') (chainless)
    """
    s = str(entity_id).strip()
    if not s:
        return None, None, None, ""

    # Format: ROLE:CHAIN:RESNAME:RESSEQ:ICODE (e.g. R:B:GLY:2:A, R::SER:3:A in gmx_MMPBSA)
    m = re.match(r"^[A-Za-z0-9_]+:([A-Za-z0-9_]*):([A-Za-z][A-Za-z0-9]{1,3}):(-?\d+):([A-Za-z]?)$", s)
    if m:
        return (m.group(1) or "_"), m.group(2).upper(), int(m.group(3)), m.group(4)

    # Format: ROLE:CHAIN:RESNAME:RESSEQ[ICODE] (e.g. R:A:ARG:44, R::SER:3, L:B:LIG:584)
    m = re.match(r"^[A-Za-z0-9_]+:([A-Za-z0-9_]*):([A-Za-z][A-Za-z0-9]{1,3}):(-?\d+)([A-Za-z]?)$", s)
    if m:
        return (m.group(1) or "_"), m.group(2).upper(), int(m.group(3)), m.group(4)

    # Format: CHAIN:RESNAME:RESSEQ[ICODE] (e.g. A:ARG:120A, B:GLY:11, _:ARG:44)
    m = re.match(r"^([A-Za-z0-9_]+):([A-Za-z][A-Za-z0-9]{1,3}):(-?\d+)([A-Za-z]?)$", s)
    if m:
        return m.group(1), m.group(2).upper(), int(m.group(3)), m.group(4)

    # Format: CHAIN:RESNAME+RESSEQ[ICODE] (e.g. H:TYR60A, L:ASP1A, _:ASP189)
    m = re.match(r"^([A-Za-z0-9_]+):([A-Za-z]{2,4})[\s_-]?(-?\d+)([A-Za-z]?)$", s)
    if m:
        return m.group(1), m.group(2).upper(), int(m.group(3)), m.group(4)

    # Format: CHAIN:RESSEQ[ICODE] (e.g. H:60A, _:44)
    m = re.match(r"^([A-Za-z0-9_]+):(-?\d+)([A-Za-z]?)$", s)
    if m:
        return m.group(1), None, int(m.group(2)), m.group(3)

    # Format: RESNAME+RESSEQ[ICODE] (chainless: e.g. TYR385, TYR_385, TYR 60A)
    m = re.match(r"^([A-Za-z]{2,4})[\s_-]?(-?\d+)([A-Za-z]?)$", s)
    if m:
        return None, m.group(1).upper(), int(m.group(2)), m.group(3)

    # Bare integer with optional insertion code (chainless: e.g. 385, 60A)
    m = re.match(r"^(-?\d+)([A-Za-z]?)$", s)
    if m:
        return None, None, int(m.group(1)), m.group(2)

    return None, None, None, ""


def _candidate_rows(
    ch: str | None,
    resn: str | None,
    target_num: int,
    ic: str,
    *,
    by_exact: dict[tuple[str, int, str], PDBResidue],
    by_num: dict[tuple[int, str], list[PDBResidue]],
    pref: str,
) -> tuple[PDBResidue | None, str, str]:
    """Resolve one parsed identifier to at most one PDB residue.

    Returns ``(residue | None, classification, detail_status)``.  Ambiguity,
    residue-type conflicts, and missing explicit chains are returned explicitly
    (never silently mapped across chains).
    """
    # 1. Explicit chain specified (including explicit blank chain '_'):
    #    match strictly within that chain and NEVER fall back to another chain (DSS-001).
    if ch is not None:
        cand = by_exact.get((ch, target_num, ic))
        if cand is None:
            return None, CLASS_UNMATCHED, f"UNMATCHED_chain_position_absent({ch}:{target_num}{ic})"
        rel = resname_relation(resn, cand.resname)
        if rel == CLASS_MISMATCH:
            return None, CLASS_MISMATCH, f"MISMATCH_resname_conflict({resn}!={cand.resname})"
        if rel == CLASS_EXACT:
            return cand, rel, "exact_chain_resseq_icode"
        if rel == CLASS_ALIAS:
            return cand, rel, f"alias_chain_resseq_icode({resn}->{cand.resname})"
        return cand, rel, "unverified_chain_resseq_icode"

    cands = by_num.get((target_num, ic), [])
    if not cands:
        return None, CLASS_UNMATCHED, "UNMATCHED_no_pdb_residue_with_this_number"

    # 2. Explicit preferred chain (user-selected) narrows the candidate set.
    if pref:
        pref_cands = [c for c in cands if c.chain == pref]
        if len(pref_cands) == 1:
            cand = pref_cands[0]
            rel = resname_relation(resn, cand.resname)
            if rel == CLASS_MISMATCH:
                return None, CLASS_MISMATCH, f"MISMATCH_resname_conflict({resn}!={cand.resname})"
            if rel == CLASS_EXACT:
                return cand, rel, "preferred_chain_resseq_icode"
            if rel == CLASS_ALIAS:
                return cand, rel, f"preferred_chain_alias({resn}->{cand.resname})"
            return cand, rel, "preferred_chain_unverified"
        if len(pref_cands) > 1:
            return None, CLASS_AMBIGUOUS, f"AMBIGUOUS_preferred_chain_candidates(n={len(pref_cands)})"

    # 3. Chainless fallback: only a *single* candidate in the whole structure is acceptable.
    if len(cands) == 1:
        cand = cands[0]
        rel = resname_relation(resn, cand.resname)
        if rel == CLASS_MISMATCH:
            return None, CLASS_MISMATCH, f"MISMATCH_resname_conflict({resn}!={cand.resname})"
        if rel == CLASS_EXACT:
            return cand, rel, "unique_resseq_icode_resname_match"
        if rel == CLASS_ALIAS:
            return cand, rel, f"unique_resseq_icode_alias({resn}->{cand.resname})"
        return cand, rel, "unique_resseq_icode_unverified"

    # 4. Several candidates with the same number: a residue name may disambiguate only if
    #    it selects exactly one candidate *and* is identity-consistent.
    if resn:
        named = [c for c in cands if resname_relation(resn, c.resname) in (CLASS_EXACT, CLASS_ALIAS)]
        if len(named) == 1:
            cand = named[0]
            rel = resname_relation(resn, cand.resname)
            if rel == CLASS_EXACT:
                return cand, rel, "unique_resname_resseq_icode"
            return cand, rel, f"unique_resname_resseq_icode_alias({resn}->{cand.resname})"
        if len(named) > 1:
            return None, CLASS_AMBIGUOUS, f"AMBIGUOUS_resname_candidates(n={len(named)})"
        return None, CLASS_MISMATCH, f"MISMATCH_no_residue_named_{resn}_at_this_number"
    return None, CLASS_AMBIGUOUS, f"AMBIGUOUS_chainless_candidates(n={len(cands)})"


def map_entities_to_pdb(
    entities: list[str],
    pdb_residues: list[PDBResidue],
    *,
    resseq_offset: int = 0,
    preferred_chain: str = "",
) -> MappingSummary:
    """Strict, non-silent mapping from DecompStat entity ids to PDB (chain, resseq, icode).

    ``resseq_offset`` is applied only because the caller asked for it explicitly; the mapper
    never guesses an offset.  Assignments that conflict in residue type, or that are
    ambiguous/many-to-one, are rejected rather than mapped.
    """
    by_exact: dict[tuple[str, int, str], PDBResidue] = {(r.chain, r.resseq, r.icode): r for r in pdb_residues}
    by_num: dict[tuple[int, str], list[PDBResidue]] = {}
    for r in pdb_residues:
        by_num.setdefault((r.resseq, r.icode), []).append(r)

    pref = preferred_chain.strip()
    offset = int(resseq_offset)
    parsed: list[tuple[str, PDBResidue | None, str, str]] = []
    for ent in entities:
        ch, resn, num, ic = parse_entity_token(ent)
        if num is None:
            parsed.append((ent, None, CLASS_UNMATCHED, "UNMATCHED_unparsed_identifier"))
            continue
        cand, cls, status = _candidate_rows(
            ch, resn, num + offset, ic, by_exact=by_exact, by_num=by_num, pref=pref
        )
        parsed.append((ent, cand, cls, status))

    # Many-to-one detection across every entity that resolved to a candidate
    # (including unverified ones: two identifiers claiming one residue is ambiguous).
    claims: dict[str, list[int]] = {}
    for i, (_ent, cand, cls, _status) in enumerate(parsed):
        if cand is not None and cls in (CLASS_EXACT, CLASS_ALIAS, CLASS_UNVERIFIED):
            claims.setdefault(cand.key, []).append(i)
    for key, idxs in claims.items():
        if len(idxs) > 1:
            for i in idxs:
                ent, _cand, _cls, _status = parsed[i]
                parsed[i] = (ent, None, CLASS_AMBIGUOUS, f"AMBIGUOUS_many_to_one({key})")

    entity_to_pdb: dict[str, str] = {}
    entity_to_pdb_unverified: dict[str, str] = {}
    pdb_to_entity: dict[str, str] = {}
    unmatched: list[str] = []
    rejected_examples: list[str] = []
    counts: dict[str, int] = {k: 0 for k in CLASS_ORDER}
    rows: list[dict[str, Any]] = []

    for ent, cand, cls, status in parsed:
        ch, resn, num, ic = parse_entity_token(ent)
        counts[cls] = counts.get(cls, 0) + 1
        row: dict[str, Any] = {
            "entity_id": ent,
            "entity_chain": ch or "",
            "entity_resname": resn or "",
            "entity_resseq": (num + offset) if num is not None else None,
            "entity_icode": ic,
            "pdb_key": "",
            "pdb_chain": "",
            "pdb_resseq": None,
            "pdb_icode": "",
            "pdb_resname": "",
            "classification": cls,
            "status": status,
        }
        if cand is not None and cls in (CLASS_EXACT, CLASS_ALIAS):
            entity_to_pdb[ent] = cand.key
            pdb_to_entity[cand.key] = ent
            row.update(
                {
                    "pdb_key": cand.key,
                    "pdb_chain": cand.chain,
                    "pdb_resseq": cand.resseq,
                    "pdb_icode": cand.icode,
                    "pdb_resname": cand.resname,
                }
            )
        elif cand is not None and cls == CLASS_UNVERIFIED:
            entity_to_pdb_unverified[ent] = cand.key
            row.update(
                {
                    "pdb_key": cand.key,
                    "pdb_chain": cand.chain,
                    "pdb_resseq": cand.resseq,
                    "pdb_icode": cand.icode,
                    "pdb_resname": cand.resname,
                }
            )
        else:
            unmatched.append(ent)
            if cls in (CLASS_MISMATCH, CLASS_AMBIGUOUS) and len(rejected_examples) < 12:
                rejected_examples.append(f"{ent}: {status}")
        rows.append(row)

    # Compute contiguous PDB-order mismatch runs per chain (Phase 3A M1: detects partially shifted segments).
    pdb_index_by_chain: dict[str, list[tuple[int, str]]] = {}
    for r in pdb_residues:
        pdb_index_by_chain.setdefault(r.chain, []).append((r.resseq, r.icode))
    pdb_pos: dict[tuple[str, int, str], int] = {}
    for ch_key, seq in pdb_index_by_chain.items():
        for pos_idx, (rnum, ric) in enumerate(seq):
            pdb_pos[(ch_key, rnum, ric)] = pos_idx

    mismatch_positions_by_chain: dict[str, list[int]] = {}
    mismatches_by_chain: dict[str, int] = {}
    for ent, _cand, cls, _status in parsed:
        if cls != CLASS_MISMATCH:
            continue
        ch, _resn, num, ic = parse_entity_token(ent)
        if num is None:
            continue
        target_num = num + offset
        resolved_ch = ""
        if ch is not None:
            if (ch, target_num, ic) in by_exact:
                resolved_ch = ch
        else:
            cands_here = by_num.get((target_num, ic), [])
            if pref:
                pc = [c for c in cands_here if c.chain == pref]
                if len(pc) == 1:
                    resolved_ch = pc[0].chain
            if not resolved_ch and len(cands_here) == 1:
                resolved_ch = cands_here[0].chain
        if resolved_ch:
            mismatches_by_chain[resolved_ch] = mismatches_by_chain.get(resolved_ch, 0) + 1
            pidx = pdb_pos.get((resolved_ch, target_num, ic))
            if pidx is not None:
                mismatch_positions_by_chain.setdefault(resolved_ch, []).append(pidx)

    max_consecutive_mismatches = 0
    for _ch_key, positions in mismatch_positions_by_chain.items():
        uniq_pos = sorted(set(positions))
        run = 1
        best = 1 if uniq_pos else 0
        for i in range(1, len(uniq_pos)):
            if uniq_pos[i] == uniq_pos[i - 1] + 1:
                run += 1
                if run > best:
                    best = run
            else:
                run = 1
        if best > max_consecutive_mismatches:
            max_consecutive_mismatches = best

    return MappingSummary(
        total_entities=len(entities),
        matched_count=len(entity_to_pdb),
        unmatched_count=len(unmatched),
        entity_to_pdb_key=entity_to_pdb,
        pdb_key_to_entity=pdb_to_entity,
        unmatched_entities=unmatched,
        mapping_table=pd.DataFrame(rows),
        exact_count=counts[CLASS_EXACT],
        alias_count=counts[CLASS_ALIAS],
        unverified_count=counts[CLASS_UNVERIFIED],
        mismatch_count=counts[CLASS_MISMATCH],
        ambiguous_count=counts[CLASS_AMBIGUOUS],
        entity_to_pdb_key_unverified=entity_to_pdb_unverified,
        rejected_examples=rejected_examples,
        unmatched_class_count=counts[CLASS_UNMATCHED],
        max_consecutive_mismatches=max_consecutive_mismatches,
        mismatches_by_chain=mismatches_by_chain,
    )


def energy_to_hex(val: float, vmax: float = 5.5) -> str:
    """Colorblind-safe Okabe-Ito diverging palette: Blue (stabilizing <0) <-> Off-white (0) <-> Vermilion (>0)."""
    x = max(-1.0, min(1.0, float(val) / max(float(vmax), 1e-6)))
    if x < 0:
        t = -x
        r = int(round(245 + (0 - 245) * t))
        g = int(round(245 + (114 - 245) * t))
        b = int(round(245 + (178 - 245) * t))
    else:
        t = x
        r = int(round(245 + (213 - 245) * t))
        g = int(round(245 + (94 - 245) * t))
        b = int(round(245 + (0 - 245) * t))
    return f"#{r:02x}{g:02x}{b:02x}"


def uncertainty_to_hex(ci_width: float, max_w: float = 2.5) -> str:
    """Colorblind-safe sequential Viridis scale: low CI width (deep teal) -> high CI width (bright yellow)."""
    t = max(0.0, min(1.0, float(ci_width) / max(float(max_w), 1e-6)))
    r = int(round(49 + (253 - 49) * t))
    g = int(round(104 + (231 - 104) * t))
    b = int(round(142 + (37 - 142) * t))
    return f"#{r:02x}{g:02x}{b:02x}"


def load_pdb_text(pdb_path: pathlib.Path | str, max_mb: float = 32.0) -> str:
    p = pathlib.Path(pdb_path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"PDB file not found: {p.name}")
    size = p.stat().st_size
    if size > int(max_mb * 1024 * 1024):
        raise ValueError(f"PDB file exceeds {max_mb:.0f} MiB safety limit.")
    return p.read_text(encoding="utf-8", errors="replace")
