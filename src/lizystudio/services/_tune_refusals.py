"""The trials a Tune run stopped for the memory budget, as one warning (P-0118).

lizyml reports a trial it stops with an INFO event, then logs the trial's FAIL
as it logs every failed trial. ``_job_warnings`` routes both records here:

- the event is counted by its reason (:class:`RefusalTally`), and stays in the
  job log like any captured record;
- the FAIL record that follows it stays in the job log only. Stored as well,
  each stopped trial would add a warning of its own, and fifty of them would
  use up the job's warnings.

:func:`tune_section` wraps one ``backend.tune`` call. When the call ends, by
any way out, it stores one summary with the counts of that call: a run after
an unpause is a new section and counts from zero.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from lizystudio.backends import memory_budget as mb
from lizystudio.backends.base import ProgressCallback

if TYPE_CHECKING:
    from lizystudio.services._job_warnings import JobWarningCollector

_logger = logging.getLogger(__name__)

#: lizyml v0.24.0 ``core/_tune_budget.py``: a trial stopped for its memory,
#: logged at INFO with the arguments ``(reason, budget, fields)``.
REFUSAL_LOGGER = "lizyml.core.tune_budget"
REFUSAL_TEMPLATE = "event='tune.trial.memory_refused' reason=%s budget=%s %s"
#: lizyml v0.24.0 ``tuning/tuner.py``: any failed trial, logged at WARNING.
_FAILED_LOGGER = "lizyml.tuner"
_FAILED_TEMPLATE = "event='trial.failed' trial=%d state=%s reason=%s"

SUMMARY_PREFIX = "Memory budget, report "

_REASON_TEXTS = {
    "over_budget": "over the budget",
    "assessment_failed": "could not be assessed",
    "device_not_cpu": "not on the CPU",
}


def is_refusal(record: logging.LogRecord) -> bool:
    """Exactly lizyml's stopped-trial event."""
    return (
        record.levelno == logging.INFO
        and record.name == REFUSAL_LOGGER
        and record.msg == REFUSAL_TEMPLATE
    )


class RefusalTally:
    """Counts one job's stopped trials by reason, on its worker thread."""

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._fail_expected = False

    def observe(self, record: logging.LogRecord) -> bool:
        """Count *record* if it is a refusal. True when it, or the FAIL record
        of the trial just refused, is for the job log only."""
        if is_refusal(record):
            args = record.args
            reason = args[0] if isinstance(args, tuple) and args else None
            # An unknown reason is still a stopped trial: counted, not dropped.
            self._counts[reason if isinstance(reason, str) else "unknown"] += 1
            self._fail_expected = True
            return True
        if (
            self._fail_expected
            and record.name == _FAILED_LOGGER
            and record.msg == _FAILED_TEMPLATE
        ):
            self._fail_expected = False
            return True
        return False

    def take(self) -> dict[str, int]:
        """The counts since the last call, then start again from zero."""
        counts = dict(self._counts)
        self._counts.clear()
        self._fail_expected = False
        return counts


def summary_text(counts: dict[str, int], trials: int, report: int) -> str:
    """The one warning of a section. *report* numbers the job's summaries, so
    that two sections with equal counts do not read as one repeated text."""
    known = [r for r in _REASON_TEXTS if counts.get(r)]
    parts = [f"{_REASON_TEXTS[r]}: {counts[r]}" for r in known]
    unknown = sum(n for r, n in counts.items() if r not in _REASON_TEXTS)
    if unknown:
        parts.append(f"for a reason this version does not know: {unknown}")
    return (
        f"{SUMMARY_PREFIX}{report}: {sum(counts.values())} of the {trials} Tune "
        f"trials were stopped before training ({'; '.join(parts)}). To let "
        f"heavier trials train, {mb.RAISE_HINT}."
    )


def _close(
    collector: JobWarningCollector | None, budget: int | None, trials: int
) -> None:
    counts = {} if collector is None else collector.refusals.take()
    stopped = sum(counts.values())
    trials = max(trials, stopped)
    if budget is not None:
        over = counts.get("over_budget", 0)
        mb.log_decision(
            mb.POINT_TRIAL,
            evaluated=trials,
            passed=trials - stopped,
            over_budget=over,
            unassessable=stopped - over,
        )
    if collector is None or not stopped:
        return
    report = 1 + sum(w.startswith(SUMMARY_PREFIX) for w in collector.warnings)
    collector.record_summary(summary_text(counts, trials, report))


@contextmanager
def tune_section(
    collector: JobWarningCollector | None,
    on_progress: ProgressCallback,
    *,
    budget: int | None,
) -> Iterator[ProgressCallback]:
    """Wrap one ``backend.tune``; pass it the callback this yields.

    Every way out reports: a result, an error, a pause, a cancel. It ends
    before the auto-fit and before the job's outcome is committed, so the
    warning is stored under the run's own token.
    """
    trials = 0

    def counting(*, current: int, total: int, message: str, **extra: Any) -> None:
        nonlocal trials
        if extra.get("trial_results") is not None:
            trials += 1
        on_progress(current=current, total=total, message=message, **extra)

    if collector is not None:
        collector.refusals.take()
    try:
        yield counting
    finally:
        try:
            _close(collector, budget, trials)
        except Exception:  # noqa: BLE001 - a report must not replace the outcome
            _logger.exception("Failed to report the trials stopped for memory")


__all__ = [
    "REFUSAL_LOGGER",
    "REFUSAL_TEMPLATE",
    "SUMMARY_PREFIX",
    "RefusalTally",
    "is_refusal",
    "summary_text",
    "tune_section",
]
