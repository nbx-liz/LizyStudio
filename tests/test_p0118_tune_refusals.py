"""The one warning about the trials a Tune run stopped for memory (P-0118)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from lizystudio.backends.exceptions import PausedError
from lizystudio.backends.types import DataRef
from lizystudio.services._job_warnings import MAX_JOB_WARNINGS, JobWarningCollector
from lizystudio.services._tune_refusals import (
    REFUSAL_LOGGER,
    REFUSAL_TEMPLATE,
    SUMMARY_PREFIX,
    is_refusal,
    tune_section,
)
from lizystudio.services.jobs import Job, JobStore

pytestmark = pytest.mark.unit

_FAILED = "event='trial.failed' trial=%d state=%s reason=%s"


def _record(name: str, level: int, msg: str, args: Any) -> logging.LogRecord:
    return logging.LogRecord(name, level, __file__, 1, msg, args, None)


def _refusal(reason: Any = "over_budget") -> logging.LogRecord:
    return _record(
        REFUSAL_LOGGER,
        logging.INFO,
        REFUSAL_TEMPLATE,
        (reason, 10, "estimate_bytes=11"),
    )


def _failed(trial: int, reason: str) -> logging.LogRecord:
    return _record("lizyml.tuner", logging.WARNING, _FAILED, (trial, "FAIL", reason))


@pytest.fixture()
def store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs")


@pytest.fixture()
def job(store: JobStore) -> Job:
    ref = DataRef("path", "/d.csv", "d.csv", "f", (1, 1))
    return store.create(backend_name="b", config={}, data_ref=ref, job_type="tune")


def _collector(store: JobStore, job: Job) -> JobWarningCollector:
    return JobWarningCollector(
        job=job,
        job_store=store,
        broadcaster=None,
        job_logger=logging.getLogger("p0118.test"),
    )


def _progress(**_kwargs: Any) -> None:
    return None


def _run(collector: JobWarningCollector, stopped: int, trained: int = 1) -> None:
    with tune_section(collector, _progress, budget=10) as cb:
        cb(current=0, total=0, message="Starting")
        for i in range(stopped):
            collector.record_log(_refusal())
            cb(current=i, total=9, message="t", trial_results=[])
            collector.record_log(_failed(i, "stopped"))
        for i in range(trained):
            cb(current=i, total=9, message="t", trial_results=[])


def test_two_runs_with_equal_counts_store_two_summaries(
    store: JobStore, job: Job
) -> None:
    """An unpause starts a new collector on the stored warnings."""
    _run(_collector(store, job), stopped=2)
    resumed = store.get(job.job_id)
    assert resumed is not None
    _run(_collector(store, resumed), stopped=2)

    found = store.get(job.job_id)
    assert found is not None
    assert len(found.warnings) == 2
    first, second = found.warnings
    assert first.replace("report 1", "report 2") == second
    assert "2 of the 3 Tune trials that ended" in first


def test_the_summary_is_stored_past_the_cap(store: JobStore, job: Job) -> None:
    collector = _collector(store, job)
    for i in range(MAX_JOB_WARNINGS + 1):
        collector.record_warning(f"w{i}", "UserWarning")
    _run(collector, stopped=60)

    assert len(job.warnings) == MAX_JOB_WARNINGS + 1
    assert job.warnings[-1].startswith(SUMMARY_PREFIX)
    assert "60 of the 61 Tune trials" in job.warnings[-1]


@pytest.mark.parametrize(
    ("ending", "found"),
    [
        (PausedError, "1 of the 1 Tune trials"),
        (KeyboardInterrupt, "before the run was interrupted: 1 (over the budget: 1)"),
        (ValueError, "1 of the 1 Tune trials"),
    ],
)
def test_a_run_that_ends_early_still_reports_and_keeps_its_error(
    ending: type[BaseException], found: str, store: JobStore, job: Job
) -> None:
    collector = _collector(store, job)
    with pytest.raises(ending), tune_section(collector, _progress, budget=10):
        collector.record_log(_refusal())
        raise ending
    # The trial was stopped, though its progress frame never came.
    assert found in job.warnings[0]


@pytest.mark.parametrize("refusal_first", [False, True])
def test_an_interrupted_run_counts_every_trial_that_ended(
    refusal_first: bool,
    store: JobStore,
    job: Job,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A trained trial, then a stopped one cut off before its callback. A trial
    can also end with no signal at all, so the warning gives no total."""
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    collector = _collector(store, job)
    trained: Any = {"trial_results": [{"state": "complete"}]}
    with (
        pytest.raises(KeyboardInterrupt),
        tune_section(collector, _progress, budget=10) as cb,
    ):
        if refusal_first:
            collector.record_log(_refusal())
            cb(current=1, total=9, message="t", trial_results=[{"state": "fail"}])
            collector.record_log(_failed(0, "stopped"))
        cb(current=1, total=9, message="t", **trained)
        collector.record_log(_refusal())
        raise KeyboardInterrupt
    stopped, ended = (2, 3) if refusal_first else (1, 2)
    assert (
        f"before the run was interrupted: {stopped} (over the budget"
        in (job.warnings[0])
    )
    assert " of the " not in job.warnings[0]
    assert f"ended={ended} passed=1 " in caplog.text
    assert "interrupted=yes" in caplog.text


def test_a_trial_that_ended_without_a_callback_is_counted(
    store: JobStore, job: Job
) -> None:
    """lizyml logs the FAIL of an error it does not catch, and stops there."""
    collector = _collector(store, job)
    with pytest.raises(ValueError), tune_section(collector, _progress, budget=1) as cb:
        collector.record_log(_refusal())
        cb(current=1, total=9, message="t", trial_results=[{"state": "fail"}])
        collector.record_log(_failed(0, "stopped"))
        cb(current=2, total=9, message="t", trial_results=[{"state": "fail"}])
        collector.record_log(_failed(1, "ordinary"))
        cb(current=3, total=9, message="t", trial_results=[{"state": "complete"}])
        collector.record_log(_failed(3, "uncaught"))
        raise ValueError
    assert "1 of the 4 Tune trials that ended" in job.warnings[-1]


def test_only_the_stopped_trials_own_fail_record_is_not_stored(
    store: JobStore, job: Job
) -> None:
    collector = _collector(store, job)
    with tune_section(collector, _progress, budget=10):
        collector.record_log(_refusal())
        collector.record_log(_failed(0, "stopped"))
        collector.record_log(_failed(1, "ordinary"))
    assert len(job.warnings) == 2
    assert "ordinary" in job.warnings[0]


@pytest.mark.parametrize("reason", ["a_new_reason", None, 7])
def test_an_unknown_reason_is_counted(reason: Any, store: JobStore, job: Job) -> None:
    collector = _collector(store, job)
    with tune_section(collector, _progress, budget=10):
        collector.record_log(_refusal(reason))
    assert "does not know: 1" in job.warnings[0]


def test_no_stopped_trial_means_no_summary(store: JobStore, job: Job) -> None:
    _run(_collector(store, job), stopped=0)
    assert job.warnings == []


@pytest.mark.parametrize(
    ("name", "level", "msg"),
    [
        (REFUSAL_LOGGER + "x", logging.INFO, REFUSAL_TEMPLATE),
        (REFUSAL_LOGGER, logging.DEBUG, REFUSAL_TEMPLATE),
        (REFUSAL_LOGGER, logging.INFO, REFUSAL_TEMPLATE + " "),
    ],
)
def test_the_event_is_matched_exactly(name: str, level: int, msg: str) -> None:
    assert not is_refusal(_record(name, level, msg, ("over_budget", 1, "x")))


def test_the_trials_are_logged_passes_included(
    store: JobStore, job: Job, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    collector = _collector(store, job)
    with tune_section(collector, _progress, budget=10) as cb:
        for reason in ("over_budget", "assessment_failed", "device_not_cpu", "x"):
            collector.record_log(_refusal(reason))
            cb(current=1, total=3, message="t", trial_results=[])
        cb(current=1, total=3, message="t", trial_results=[])
    lines = [r.getMessage() for r in caplog.records if r.name == "uvicorn.error"]
    assert lines == [
        "event='training_memory.decision' point=trial ended=5 passed=1 "
        "over_budget=1 assessment_failed=1 device_not_cpu=1 unknown=1 "
        "interrupted=no"
    ]
