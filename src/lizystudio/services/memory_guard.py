"""The memory budget at process start and in ``POST /fit`` (P-0118).

The request's check tells the user before a job exists. The guarantee is the
worker's own check just before training, on the data it really loaded, so
nothing here is locked against a config or dataset that changes meanwhile.
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

from lizystudio.backends import memory_budget as mb
from lizystudio.backends.base import memory_guard_of
from lizystudio.backends.exceptions import BackendRefusalError

_logger = logging.getLogger(__name__)


def apply_memory_budget(
    backend: Any, budget_bytes: int | None, *, process: str
) -> None:
    """Give *backend* this process's budget and log both facts, once at start:
    the bytes, and whether the backend can apply them."""
    guard = memory_guard_of(backend)
    if guard is not None:
        guard.set_memory_budget(budget_bytes)
    mb.log_line(
        "budget",
        process=process,
        bytes=budget_bytes,
        guard="absent" if guard is None else "present",
    )


def _entry(path: str, message: str) -> dict[str, Any]:
    return {
        "path": path,
        "message": message,
        "severity": "error",
        "suggested_fix": None,
    }


def fit_memory_errors(
    backend: Any, config: dict[str, Any], dataframe: pd.DataFrame
) -> list[dict[str, Any]]:
    """The validation errors that refuse a Fit of *config*; empty to go on.

    A Fit is refused when its estimate is over the budget (equal is within
    it), and also when it cannot be estimated. Nothing is checked for a
    backend without the capability, or with the budget off.
    """
    guard = memory_guard_of(backend)
    budget = None if guard is None else guard.memory_budget_bytes
    if guard is None or budget is None:
        return []
    try:
        estimate = guard.estimate_fit_memory(config, dataframe)
    except Exception as exc:  # noqa: BLE001 - whatever it is, no estimate, no Fit
        mb.log_decision(mb.POINT_FIT_REQUEST, outcome=mb.UNASSESSABLE, budget=budget)
        if isinstance(exc, BackendRefusalError):
            return [_entry("", f"{exc.message} {exc.remedy}.")]
        _logger.warning("The memory of a Fit could not be estimated", exc_info=True)
        cause = type(exc).__name__
        return [
            _entry(
                "",
                f"The memory of this training could not be estimated: {cause}. "
                f"{mb.OFF_HINT}.",
            )
        ]
    over = estimate.estimate_bytes > budget
    mb.log_decision(
        mb.POINT_FIT_REQUEST,
        outcome=mb.OVER_BUDGET if over else mb.PASS,
        estimate=estimate.estimate_bytes,
        budget=budget,
    )
    if not over:
        return []
    message = mb.over_budget_message(estimate, budget)
    return [_entry(estimate.path, f"{message} {mb.over_budget_remedy(estimate)}.")]


__all__ = ["apply_memory_budget", "fit_memory_errors"]
