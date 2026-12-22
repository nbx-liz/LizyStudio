"""lizyml's side of the training memory budget (P-0118).

:class:`MemoryGuardMixin` holds the budget the server or the subprocess child
gave the adapter, and applies it where training starts:

- ``fit``: the estimate of the very model and params about to train must be
  within the budget (:meth:`MemoryGuardMixin._require_fit_within_budget`);
- ``tune``: each ``Model.tune`` call gets a limit per trial, and lizyml stops
  the trials over it before they train (:class:`RoundBudget`).

Every number comes from lizyml's public ``Model.estimate_memory``; no input of
the estimate is rebuilt here. Whatever cannot be estimated is refused: no path
goes on without the budget after a failure.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pandas as pd

from lizystudio.backends import memory_budget as mb
from lizystudio.backends.exceptions import (
    BackendRefusalError,
    TrainingMemoryRefusedError,
)
from lizystudio.backends.types import FitMemoryEstimate

from .error_mapping import translated

logger = logging.getLogger(__name__)

# lizyml's ``MemoryEstimate.cause`` (where the number of leaves came from):
# the setting to change first, and how to say so.
_LEVERS: dict[str, tuple[str, str]] = {
    "derived": (
        "model.params.max_depth",
        "Lower Max Depth (Auto Num Leaves derives the number of leaves from it)",
    ),
    "explicit": ("model.params.num_leaves", "Lower Num Leaves"),
    "default": ("model.params.n_estimators", "Lower n_estimators"),
}
_ANY_LEVER = ("model.params", "Lower Max Depth, Num Leaves or n_estimators")

_DEVICE_REASON = "memory_budget_device_not_cpu"
#: The ``CONFIG_INVALID`` reasons ``Model.tune`` refuses a budgeted round with
#: (lizyml 0.24.0), matched exactly.
_ROUND_REASONS = frozenset(
    {_DEVICE_REASON, "memory_estimate_unsupported", "invalid_memory_budget"}
)


def _code_of(exc: Any) -> str:
    return str(getattr(getattr(exc, "code", None), "value", type(exc).__name__))


def _context_of(exc: Any) -> Mapping[str, Any]:
    context = getattr(exc, "context", None)
    return context if isinstance(context, Mapping) else {}


def _not_estimable(exc: Exception) -> BackendRefusalError:
    """The refusal for *exc*, raised while a training was being estimated.

    An error of the user's data keeps its own class and code. lizyml's message
    is passed on unless its context locates a file; of any other exception
    only the type is named, and the log keeps the rest.
    """
    from lizyml.core.exceptions import LizyMLError

    if isinstance(exc, LizyMLError):
        known = translated(exc)
        if isinstance(known, BackendRefusalError):
            return known
        cause = _code_of(exc) if "path" in _context_of(exc) else exc.user_message
    else:
        cause = type(exc).__name__
    logger.warning("The memory of a training could not be estimated", exc_info=exc)
    return TrainingMemoryRefusedError(
        f"The memory of this training could not be estimated: {cause.rstrip('.')}.",
        backend_code=_code_of(exc),
        reason="estimate_failed",
        remedy=mb.OFF_HINT,
    )


def _exact_int(value: Any, minimum: int, name: str) -> int:
    if type(value) is not int or value < minimum:
        msg = f"the memory estimate has no usable {name}"
        raise ValueError(msg)
    return value


def _estimate(model: Any, params: dict[str, Any] | None) -> FitMemoryEstimate:
    found = model.estimate_memory(params=params)
    path, remedy = _LEVERS.get(found.cause, _ANY_LEVER)
    return FitMemoryEstimate(
        estimate_bytes=_exact_int(found.estimate_bytes, 0, "size"),
        path=path,
        remedy=remedy,
    )


@dataclass(frozen=True)
class RoundBudget:
    """The budget of one ``tune()``'s rounds: the whole, and a trial's part."""

    budget: int
    per_trial: int

    def refusal(self, exc: Any) -> TrainingMemoryRefusedError | None:
        """The refusal of a round lizyml would not run under a budget."""
        reason = _context_of(exc).get("reason")
        if _code_of(exc) != "CONFIG_INVALID" or reason not in _ROUND_REASONS:
            return None
        message = f"The memory of this Tune cannot be checked: {exc.user_message}"
        if reason == _DEVICE_REASON:
            message = (
                "This Tune can train on a GPU, and the memory budget can only be "
                "checked for CPU training. Set device_type to cpu, or turn every "
                f"memory check off with {mb.BUDGET_ENV}=off."
            )
        return TrainingMemoryRefusedError(
            message,
            backend_code="CONFIG_INVALID",
            reason="device_not_cpu" if reason == _DEVICE_REASON else str(reason),
            remedy=mb.OFF_HINT,
        )

    def no_trial_message(self, exc: Any) -> str | None:
        """Why no trial of a round completed, when the budget had a part in it.

        ``None`` when lizyml counted no trial stopped for memory in this call.
        """
        context = _context_of(exc)
        stopped = context.get("memory_refused_this_call")
        if type(stopped) is not int or stopped < 1:
            return None
        states = context.get("trial_states")
        counted = states.get("trials") if isinstance(states, Mapping) else None
        total = counted if type(counted) is int else context.get("n_trials")
        total = max(total, stopped) if type(total) is int else stopped
        limit, budget = mb.gib_texts(self.per_trial, self.budget)
        message = (
            f"No trial completed: {stopped} of the {total} trials were stopped "
            f"before training for the memory budget (a trial may need {limit} at "
            f"most, of the budget of {budget})."
        )
        rest = total - stopped
        if rest:
            message += (
                f" The other {rest} did not complete for a different reason, or "
                "ran before a pause."
            )
            if context.get("first_error"):
                message += f" First trial error: {context['first_error']}"
        return (
            f"{message} Lower Max Depth, Num Leaves or n_estimators, or their "
            f"ranges in the search space, or {mb.RAISE_HINT}."
        )


class MemoryGuardMixin:
    """The ``BackendMemoryGuard`` capability, and the checks ``fit`` / ``tune``
    make with it. An adapter nobody gave a budget checks nothing."""

    _memory_budget_bytes: int | None = None

    def create_model(self, config: dict[str, Any], dataframe: pd.DataFrame) -> Any:
        raise NotImplementedError

    @property
    def memory_budget_bytes(self) -> int | None:
        return self._memory_budget_bytes

    def set_memory_budget(self, budget_bytes: int | None) -> None:
        if budget_bytes is not None and (
            type(budget_bytes) is not int or budget_bytes < 1
        ):
            msg = f"the memory budget must be bytes >= 1 or None, got {budget_bytes!r}"
            raise ValueError(msg)
        self._memory_budget_bytes = budget_bytes

    def estimate_fit_memory(
        self, config: dict[str, Any], dataframe: pd.DataFrame
    ) -> FitMemoryEstimate:
        try:
            return _estimate(self.create_model(config, dataframe), None)
        except Exception as exc:
            raise _not_estimable(exc) from exc

    def _require_fit_within_budget(
        self, model: Any, params: dict[str, Any] | None
    ) -> None:
        """Refuse a Fit over the budget, or not estimable, before it trains."""
        budget = self._memory_budget_bytes
        if budget is None:
            return
        try:
            estimate = _estimate(model, params)
        except Exception as exc:
            mb.log_decision(mb.POINT_WORKER_FIT, outcome=mb.UNASSESSABLE, budget=budget)
            raise _not_estimable(exc) from exc
        needed = estimate.estimate_bytes
        over = needed > budget
        mb.log_decision(
            mb.POINT_WORKER_FIT,
            outcome=mb.OVER_BUDGET if over else mb.PASS,
            estimate=needed,
            budget=budget,
        )
        if over:
            raise TrainingMemoryRefusedError(
                mb.over_budget_message(estimate, budget),
                backend_code="MEMORY_BUDGET",
                reason=mb.OVER_BUDGET,
                remedy=mb.over_budget_remedy(estimate),
                context={"estimate_bytes": needed, "budget_bytes": budget},
            )

    def _round_budget(self, model: Any) -> RoundBudget | None:
        """The limit for the trials of *model*'s rounds; ``None`` when off.

        A Fit keeps one booster more than a trial (n folds and the refit), so
        a trial gets n/(n+1) of the budget: the Fit of its params on the same
        data and config then stays within the whole. n comes from lizyml.
        """
        budget = self._memory_budget_bytes
        if budget is None:
            return None
        try:
            boosters = _exact_int(model.estimate_memory().n_boosters, 2, "folds")
        except Exception as exc:
            mb.log_decision(mb.POINT_TUNE_ROUND, outcome=mb.UNASSESSABLE, budget=budget)
            raise _not_estimable(exc) from exc
        return RoundBudget(budget, budget * (boosters - 1) // boosters)


__all__ = ["MemoryGuardMixin", "RoundBudget"]
