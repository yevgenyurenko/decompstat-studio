"""Canonical DecompStat entity identity helpers.

``decompstat==1.0.1`` defines an entity as the tuple (``res_1``, ``res_2``, ``component``).
Every Studio view, trace, plot and 3D row is keyed by (``res_1``, ``res_2``) so that
pairwise decompositions (one ``res_1`` against several ``res_2`` partners) can never
collapse into a single trace or overwrite each other.

Phase 2E (audit R2): the machine key is collision-free even when an identifier itself contains
the ``|`` separator.  Backslashes and separators are backslash-escaped before joining with
``|``.  Identifiers without those characters keep the exact pre-2E key form (``res_1|res_2``),
so all valid reference results, labels and exports are unchanged.
"""
from __future__ import annotations

KEY_SEPARATOR = "|"
ESCAPE_CHAR = "\\"
LABEL_SEPARATOR = " :: "


def _escape_part(value: object) -> str:
    return str(value).replace(ESCAPE_CHAR, ESCAPE_CHAR * 2).replace(KEY_SEPARATOR, ESCAPE_CHAR + KEY_SEPARATOR)


def _unescape_part(value: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == ESCAPE_CHAR and i + 1 < len(value) and value[i + 1] in (ESCAPE_CHAR, KEY_SEPARATOR):
            out.append(value[i + 1])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def entity_key(res_1: object, res_2: object) -> str:
    """Collision-free machine key for an entity pair (stable, JSON-serialisable)."""
    return f"{_escape_part(res_1)}{KEY_SEPARATOR}{_escape_part(res_2)}"


PARTNER_SENTINEL = "DECOMP_PARTNER_ALL"


def entity_label(res_1: object, res_2: object) -> str:
    """Human-readable axis/legend label for an entity pair.

    The ``DECOMP_PARTNER_ALL`` sentinel used by native imports is hidden so that labels do not
    repeat it on every row (v0.3.1 PRA-14 wording correction); pairwise labels are unchanged.
    """
    if str(res_2) == PARTNER_SENTINEL:
        return f"{res_1}"
    return f"{res_1}{LABEL_SEPARATOR}{res_2}"


def split_entity_key(key: str) -> tuple[str, str]:
    """Inverse of :func:`entity_key` (respects backslash-escaped separators)."""
    s = str(key)
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == ESCAPE_CHAR and i + 1 < len(s) and s[i + 1] in (ESCAPE_CHAR, KEY_SEPARATOR):
            i += 2
            continue
        if ch == KEY_SEPARATOR:
            return _unescape_part(s[:i]), _unescape_part(s[i + 1 :])
        i += 1
    return _unescape_part(s), ""


def has_unique_res_1(records: list[dict[str, object]]) -> bool:
    """True when every ``res_1`` in *records* carries exactly one ``res_2`` partner."""
    seen: dict[str, str] = {}
    for rec in records:
        r1 = str(rec.get("res_1", ""))
        r2 = str(rec.get("res_2", ""))
        prev = seen.setdefault(r1, r2)
        if prev != r2:
            return False
    return True
