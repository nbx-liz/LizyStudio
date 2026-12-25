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

#: lizyml v0.27.0 ``core/_tune_budget.py``: a trial stopped for its memory,
#: logged at INFO with the arguments ``(reason, budget, fields)``.
REFUSAL_LOGGER = "lizyml.core.tune_budget"
REFUSAL_TEMPLATE = "event='tune.trial.memory_refused' reason=%s budget=%s %s"
#: lizyml v0.27.0 ``tuning/tuner.py``: any failed trial, logged at WARNING.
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
    """Counts one job's stopped trials by reason, and the trials that ended.

    A trial ends with up to three signals, in this order: lizyml's event when
    it was stopped, the progress callback, and the FAIL record. An interruption
    can cut the row short, and a trial whose error lizyml does not catch has no
    callback, so each trial is counted at the first signal it gives.
    """

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._restart()

    def _restart(self) -> None:
        self._counts.clear()
        self._ended = 0
        # Counted at its refusal, and the callback has not come yet.
        self._await_callback = False
        # The next FAIL record belongs to: a stopped trial, a counted trial.
        self._await_refused_fail = False
        self._await_fail = False

    def observe(self, record: logging.LogRecord) -> bool:
        """Count *record* if it is a refusal. True when it, or the FAIL record
        of the trial just refused, is for the job log only."""
        if is_refusal(record):
            args = record.args
            reason = args[0] if isinstance(args, tuple) and args else None
            # An unknown reason is still a stopped trial: counted, not dropped.
            self._counts[reason if isinstance(reason, str) else "unknown"] += 1
            self._ended += 1
            self._await_callback = self._await_refused_fail = True
            self._await_fail = False
            return True
        if record.name != _FAILED_LOGGER or record.msg != _FAILED_TEMPLATE:
            return False
        refused = self._await_refused_fail
        if not refused and not self._await_fail:
            self._ended += 1
        self._await_callback = self._await_refused_fail = self._await_fail = False
        return refused

    def trial_reported(self, trial_results: Any) -> None:
        """The progress callback of one ended trial, the last of the list."""
        if not self._await_callback:
            self._ended += 1
        self._await_callback = False
        last = trial_results[-1] if trial_results else {}
        self._await_fail = last.get("state") != "complete"

    def take(self) -> tuple[dict[str, int], int]:
        """The counts by reason and the trials that ended since the last call,
        then start again from zero."""
        found = dict(self._counts), self._ended
        self._restart()
        return found


def summary_text(counts: dict[str, int], trials: int | None, report: int) -> str:
    """The one warning of a section. *report* numbers the job's summaries, so
    that two sections with equal counts do not read as one repeated text.
    *trials* is ``None`` when the number that ended is not known."""
    known = [r for r in _REASON_TEXTS if counts.get(r)]
    parts = [f"{_REASON_TEXTS[r]}: {counts[r]}" for r in known]
    unknown = sum(n for r, n in counts.items() if r not in _REASON_TEXTS)
    if unknown:
        parts.append(f"for a reason this version does not know: {unknown}")
    stopped, reasons = sum(counts.values()), "; ".join(parts)
    if trials is None:
        found = (
            "Tune trials stopped before training, before the run was "
            f"interrupted: {stopped} ({reasons})"
        )
    else:
        found = (
            f"{stopped} of the {trials} Tune trials that ended were stopped "
            f"before training ({reasons})"
        )
    return (
        f"{SUMMARY_PREFIX}{report}: {found}. To let heavier trials train, "
        f"{mb.RAISE_HINT}."
    )


def _close(
    collector: JobWarningCollector | None,
    tally: RefusalTally,
    budget: int | None,
    *,
    interrupted: bool,
) -> None:
    counts, trials = tally.take()
    stopped = sum(counts.values())
    if budget is not None:
        known = {reason: counts.get(reason, 0) for reason in _REASON_TEXTS}
        mb.log_decision(
            mb.POINT_TRIAL,
            ended=trials,
            passed=trials - stopped,
            **known,
            unknown=stopped - sum(known.values()),
            # An interruption can hide a trial's signals: ``ended`` and
            # ``passed`` are then lower bounds.
            interrupted="yes" if interrupted else "no",
        )
    if collector is None or not stopped:
        return
    report = 1 + sum(w.startswith(SUMMARY_PREFIX) for w in collector.warnings)
    known_trials = None if interrupted else trials
    collector.record_summary(summary_text(counts, known_trials, report))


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
    tally = RefusalTally() if collector is None else collector.refusals
    interrupted = False

    def counting(*, current: int, total: int, message: str, **extra: Any) -> None:
        if extra.get("trial_results") is not None:
            tally.trial_reported(extra["trial_results"])
        on_progress(current=current, total=total, message=message, **extra)

    tally.take()
    try:
        yield counting
    except KeyboardInterrupt:
        interrupted = True
        raise
    finally:
        try:
            _close(collector, tally, budget, interrupted=interrupted)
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
