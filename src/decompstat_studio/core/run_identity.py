"""Explicit run identity and input-configuration identity for result ownership (Phase 2E, audit B1).

The Phase 2C guard invalidated ``state["result"]`` but the 180 ms poll tick re-populated
``ComputeJobManager.last_result`` because the manager still held the completed result of the
invalidated run.  Result display is now gated by two independent identities:

* **run identity** — every ``ComputeJobManager.start()`` receives a monotonically increasing
  ``run_id`` that the worker embeds in its result payload.  The UI accepts a result only for
  the run it explicitly started (``accepted_run_id``) and only once (``displayed_run_id``).
* **input configuration identity** — the result's request (dataset SHA-256 plus analysis
  parameters) must still match the currently loaded dataset and widget values; the same
  binding check as the server-side export guard (``check_export_binding``) is reused.

Every decision fails closed: a missing or mismatched identity refuses display.
"""
from __future__ import annotations

from typing import Any

from decompstat_studio.core.exporters import check_export_binding

RUN_ID_KEY = "run_id"


def result_run_id(result: dict[str, Any] | None) -> int | None:
    """Return the integer run identity embedded in a result payload, or ``None``."""
    if not isinstance(result, dict):
        return None
    raw = result.get(RUN_ID_KEY)
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def result_matches_current_inputs(
    result: dict[str, Any] | None,
    *,
    current_data_sha256: str,
    current_meta_sha256: str,
    current_params: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Input-configuration identity: same dataset hashes and parameters as the current selection."""
    return check_export_binding(
        result,
        current_data_sha256=current_data_sha256,
        current_meta_sha256=current_meta_sha256,
        current_params=current_params,
    )


def should_populate_result(
    *,
    status: str,
    manager_run_id: int | None,
    accepted_run_id: int | None,
    displayed_run_id: int | None,
    result: dict[str, Any] | None,
    result_currently_displayed: bool,
) -> tuple[bool, str]:
    """Decide whether the poll tick may populate the UI with ``result``.

    Returns ``(allowed, reason)``.  Invalidated results (``accepted_run_id is None``) and
    results belonging to any run other than the accepted one are permanently refused.
    """
    if status != "completed":
        return False, "job is not completed"
    if result is None:
        return False, "no result payload"
    if result_currently_displayed:
        return False, "a result is already displayed"
    if accepted_run_id is None:
        return False, "no accepted run (results were invalidated)"
    if manager_run_id != accepted_run_id:
        return False, f"manager run identity {manager_run_id!r} != accepted {accepted_run_id!r}"
    rid = result_run_id(result)
    if rid != accepted_run_id:
        return False, f"result belongs to obsolete run {rid!r} (accepted {accepted_run_id!r})"
    if displayed_run_id == accepted_run_id:
        return False, "run result already displayed"
    return True, "ok"


def current_input_config(
    *,
    data_sha256: str,
    meta_sha256: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Canonical input-configuration identity (dataset hashes + analysis parameters)."""
    return {
        "data_sha256": str(data_sha256),
        "meta_sha256": str(meta_sha256),
        "params": {str(k): (int(v) if isinstance(v, int) and not isinstance(v, bool) else str(v)) for k, v in params.items()},
    }


def result_input_config(result: dict[str, Any] | None) -> dict[str, Any]:
    """Input-configuration identity recorded inside a result payload."""
    if not isinstance(result, dict):
        return {"data_sha256": "", "meta_sha256": "", "params": {}}
    req = result.get("request", {}) or {}
    keys = (
        "system_id",
        "state_id",
        "replica_id",
        "component",
        "primary_method",
        "target_method",
        "top_k",
        "n_boot",
        "seed",
    )
    params = {k: req.get(k, "") for k in keys}
    return current_input_config(
        data_sha256=str(req.get("data_sha256", "")),
        meta_sha256=str(req.get("meta_sha256", "")),
        params=params,
    )
