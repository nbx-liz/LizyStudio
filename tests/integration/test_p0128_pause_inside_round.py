"""A pause inside a round stops at the next trial that ends (P-0128, #719).

Real lizyml, a real Optuna SQLite study and the real workers, in thread and
subprocess mode. The pause is asked for while a chosen trial runs, that is
after the trial before it was stored and passed its callback. How far the
Tune got is read from the study and its lineage, never from a frame.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import optuna
import pytest
from lizyml.tuning import read_study_lineage

from lizystudio.services._job_lifecycle_types import Outcome
from lizystudio.services._job_sinks import ParentCommitSink
from lizystudio.services._job_warnings import install_job_warning_hooks
from lizystudio.services.jobs import Job, JobStore
from lizystudio.services.training import _build_optuna_study_name
from tests import p0118_spy as spy
from tests.p0118_support import (
    MODES,
    Broadcaster,
    Mode,
    binary_frame,
    fit_bytes,
    new_job,
    record_statuses,
    reloaded,
    run_job,
    study_of,
    study_url,
    summaries,
    tune_config,
    write_frame,
)

pytestmark = pytest.mark.integration

_COMPLETE = optuna.trial.TrialState.COMPLETE
_FAIL = optuna.trial.TrialState.FAIL
_LIGHT = {"max_depth": {"type": "int", "low": 3, "high": 4}}
_SWALLOWED = "progress_callback raised an exception"


class Tune:
    """One Tune job, run, paused inside a trial and unpaused."""

    def __init__(self, tmp_path: Path, patch: pytest.MonkeyPatch) -> None:
        self.patch = patch
        self.store = JobStore(tmp_path / "jobs")
        self.data = write_frame(tmp_path / "train.parquet", binary_frame())
        self.job: Job | None = None

    def start(self, config: dict[str, Any]) -> Tune:
        self.job = new_job(self.store, config, self.data)
        return self

    def run(
        self,
        mode: Mode,
        *,
        pause_in: int | None = None,
        budget: int | None = None,
        broadcaster: Broadcaster | None = None,
    ) -> Job:
        """Run or unpause the job; *pause_in* is the trial (from 0) that is
        running when the pause is asked for."""
        assert self.job is not None
        job = reloaded(self.store, self.job)
        unpause = job.status == "paused"
        self.store.clear_pause(job.job_id)  # what POST /unpause does
        if pause_in is None:
            self.patch.delenv(spy.PAUSE_IN_TRIAL, raising=False)
            self.patch.delenv(spy.PAUSE_FLAG, raising=False)
        else:
            flag = self.store.path_for(job.job_id, "pause_flag")
            self.patch.setenv(spy.PAUSE_FLAG, str(flag))
            self.patch.setenv(spy.PAUSE_IN_TRIAL, str(pause_in))
        run_job(
            self.store,
            job,
            self.data,
            mode=mode,
            budget=budget,
            broadcaster=broadcaster,
            unpause=unpause,
        )
        return reloaded(self.store, job)

    @property
    def trials(self) -> list[optuna.trial.FrozenTrial]:
        assert self.job is not None
        found = study_of(self.store, self.job).trials
        # Nothing is ever left behind in RUNNING.
        assert {t.state for t in found} <= {_COMPLETE, _FAIL}
        assert [t.number for t in found] == list(range(len(found)))
        return found

    @property
    def rounds(self) -> list[tuple[int, int, str]]:
        """Per round: its budget, its finished trials, its status."""
        assert self.job is not None
        lineage = read_study_lineage(
            study_url(self.store, self.job), _build_optuna_study_name(self.job.job_id)
        )
        return [(r.n_trials, r.n_finished, r.status) for r in lineage.rounds]


@pytest.fixture()
def tune(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tune:
    monkeypatch.setenv(spy.SPY_FILE, str(tmp_path / "trained.txt"))
    monkeypatch.setenv("PYTHONPATH", spy.child_environment(tmp_path))
    spy.install(monkeypatch.setattr)
    install_job_warning_hooks()
    return Tune(tmp_path, monkeypatch)


def _kept(trials: list[optuna.trial.FrozenTrial]) -> list[tuple[Any, ...]]:
    return [(t.number, t.state, t.params, t.values) for t in trials]


def _numbers(broadcaster: Broadcaster) -> list[int]:
    """The trial numbers of the last live trial table."""
    tables = [
        f["trial_results"]
        for f in broadcaster.of("progress")
        if f.get("trial_results") is not None
    ]
    return [t["number"] for t in tables[-1]]


# --- 1, 9. It stops at the next trial, and goes on from there ------------------


@pytest.mark.parametrize("mode", MODES)
def test_a_pause_stops_at_the_next_trial_and_an_unpause_runs_the_rest(
    mode: Mode, tune: Tune, recwarn: pytest.WarningsRecorder
) -> None:
    tune.start(tune_config(n_trials=8, space=_LIGHT))
    first, second = Broadcaster(), Broadcaster()

    paused = tune.run(mode, pause_in=1, broadcaster=first)

    assert paused.status == "paused", paused.error
    # A child warns in its own process, into the job's log.
    assert [str(w.message) for w in recwarn if _SWALLOWED in str(w.message)] == []
    assert _SWALLOWED not in tune.store.get_log(paused.job_id)
    before = _kept(tune.trials)
    assert len(before) == 2
    assert tune.rounds == [(8, 2, "open")]
    assert len(first.of("paused")) == 1
    # The frame of the trial that saw the pause is not sent.
    assert _numbers(first) == [0]

    done = tune.run(mode, broadcaster=second)

    assert done.status == "completed", done.error
    assert _kept(tune.trials)[:2] == before
    assert tune.rounds == [(8, 8, "completed")]
    assert _numbers(second) == [2, 3, 4, 5, 6, 7]


@pytest.mark.parametrize("mode", MODES)
def test_the_live_numbers_of_a_retune_go_on_from_the_parent(
    mode: Mode, tune: Tune
) -> None:
    config = tune_config(n_trials=2, space=_LIGHT)
    parent = tune.start(config).run("thread")
    assert parent.status == "completed", parent.error
    child = new_job(tune.store, config, tune.data)
    frames = Broadcaster()

    done = run_job(
        tune.store,
        child,
        tune.data,
        mode=mode,
        budget=None,
        broadcaster=frames,
        parent=parent,
        n_trials=2,
    )

    assert done.status == "completed", done.error
    assert _numbers(frames) == [0, 1, 2, 3]


# --- 2. Several rounds, paused twice ------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_a_later_round_is_paused_twice_and_every_round_keeps_its_budget(
    mode: Mode, tune: Tune
) -> None:
    re_tune = {"n_rounds": 3, "n_trials": 5, "expand_boundary": False}
    tune.start(tune_config(n_trials=3, space=_LIGHT, re_tune=re_tune))

    # Round 1 is trials 0 to 2, round 2 is 3 to 7, round 3 is 8 to 12.
    assert tune.run(mode, pause_in=4).status == "paused"
    first = _kept(tune.trials)
    assert tune.rounds == [(3, 3, "completed"), (5, 2, "open")]

    assert tune.run(mode, pause_in=9).status == "paused"
    second = _kept(tune.trials)
    assert second[:5] == first
    assert tune.rounds == [(3, 3, "completed"), (5, 5, "completed"), (5, 2, "open")]

    done = tune.run(mode)

    assert done.status == "completed", done.error
    assert _kept(tune.trials)[:10] == second
    assert tune.rounds == [(3, 3, "completed"), *[(5, 5, "completed")] * 2]
    assert done.tune_result is not None
    assert len(done.tune_result.trials) == 13


# --- 3. The timeout is not started again --------------------------------------


def _seconds(trials: list[optuna.trial.FrozenTrial]) -> float:
    return sum((t.duration.total_seconds() for t in trials if t.duration), 0.0)


def _with_timeout(seconds: float) -> dict[str, Any]:
    config = tune_config(n_trials=50, space=_LIGHT)
    config["tuning"]["optuna"]["params"]["timeout"] = seconds
    return config


def test_an_unpause_has_only_the_time_that_is_left(tune: Tune) -> None:
    tune.patch.setenv(spy.TRAIN_SECONDS, "0.2")  # a trial of 4 folds: 0.8 s
    tune.start(_with_timeout(6.0))
    assert tune.run("thread", pause_in=1).status == "paused"
    before = tune.trials
    assert len(before) == 2
    left = 6.0 - _seconds(before)

    given: list[float | None] = []
    real_optimize = optuna.Study.optimize

    def optimize(self: Any, *args: Any, **kwargs: Any) -> None:
        given.append(kwargs["timeout"])
        real_optimize(self, *args, **kwargs)

    tune.patch.setattr(optuna.Study, "optimize", optimize)

    done = tune.run("thread")

    assert done.status == "completed", done.error
    assert 0 < left < 5
    assert given == [pytest.approx(left, abs=0.01)]
    assert 2 < len(tune.trials) < 50


def test_a_round_out_of_time_is_closed_without_a_trial(tune: Tune) -> None:
    tune.patch.setenv(spy.TRAIN_SECONDS, "0.2")
    tune.start(_with_timeout(1.2))  # over during the second trial
    assert tune.run("thread", pause_in=1).status == "paused"
    assert tune.rounds == [(50, 2, "open")]

    done = tune.run("thread")

    assert done.status == "completed", done.error
    assert tune.rounds == [(50, 2, "completed")]


# --- 4. The last trial --------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_a_pause_seen_at_the_last_trial_leaves_nothing_to_run(
    mode: Mode, tune: Tune
) -> None:
    tune.start(tune_config(n_trials=3, space=_LIGHT))
    assert tune.run(mode, pause_in=2).status == "paused"
    before = _kept(tune.trials)
    assert tune.rounds == [(3, 3, "open")]

    done = tune.run(mode)

    assert done.status == "completed", done.error
    assert _kept(tune.trials) == before
    assert tune.rounds == [(3, 3, "completed")]


# --- 5. Failed trials ---------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_a_paused_round_of_failures_still_fails_the_tune(
    mode: Mode, tune: Tune
) -> None:
    tune.patch.setenv(spy.FAIL_FROM_CALL, "1")
    tune.start(tune_config(n_trials=4, space=_LIGHT))
    assert tune.run(mode, pause_in=1).status == "paused"
    assert tune.rounds == [(4, 2, "open")]
    frames = Broadcaster()

    done = tune.run(mode, broadcaster=frames)

    assert done.status == "failed"
    assert [t.state for t in tune.trials] == [_FAIL] * 4
    assert tune.rounds == [(4, 4, "failed")]
    assert [f["code"] for f in frames.of("error")] == ["TUNING_FAILED"]


@pytest.mark.parametrize("mode", MODES)
def test_a_spent_round_of_failures_does_not_end_as_the_round_before_it(
    mode: Mode, tune: Tune
) -> None:
    tune.patch.setenv(spy.FAIL_FROM_CALL, "9")  # round 1 is 2 trials x 4 folds
    re_tune = {"n_rounds": 2, "n_trials": 2, "expand_boundary": False}
    tune.start(tune_config(n_trials=2, space=_LIGHT, re_tune=re_tune))
    assert tune.run(mode, pause_in=3).status == "paused"
    before = _kept(tune.trials)
    assert [state for _, state, _, _ in before] == [_COMPLETE] * 2 + [_FAIL] * 2
    assert tune.rounds == [(2, 2, "completed"), (2, 2, "open")]
    frames = Broadcaster()

    done = tune.run(mode, broadcaster=frames)

    assert done.status == "failed"
    assert _kept(tune.trials) == before
    assert tune.rounds == [(2, 2, "completed"), (2, 2, "failed")]
    assert [f["code"] for f in frames.of("error")] == ["TUNING_FAILED"]


# --- 6. Cancel, in thread mode (subprocess: test_p0128_pause_cancel_app.py) ----


def _during_trial(
    patch: pytest.MonkeyPatch, number: int, act: Callable[[], None]
) -> None:
    real_ask = optuna.Study.ask

    def ask(self: Any, *args: Any, **kwargs: Any) -> Any:
        trial = real_ask(self, *args, **kwargs)
        if trial.number == number:
            act()
        return trial

    patch.setattr(optuna.Study, "ask", ask)


@pytest.mark.parametrize("also_pause", [False, True])
def test_a_cancel_wins_over_a_pause(also_pause: bool, tune: Tune) -> None:
    tune.start(tune_config(n_trials=8, space=_LIGHT))
    assert tune.job is not None
    job_id = tune.job.job_id

    def click() -> None:
        # In this order: a pause after a cancel is refused.
        if also_pause:
            assert tune.store.pause(job_id)
        assert tune.store.cancel(job_id).accepted

    _during_trial(tune.patch, 1, click)
    frames = Broadcaster()
    written = record_statuses(tune.patch)

    done = tune.run("thread", broadcaster=frames)

    assert done.status == "cancelled"
    assert written == ["running", "cancelled"]
    assert len(tune.trials) == 2
    assert frames.of("paused") == []


def test_a_cancel_after_the_worker_stopped_for_a_pause_wins(tune: Tune) -> None:
    tune.start(tune_config(n_trials=8, space=_LIGHT))
    real_commit = ParentCommitSink.commit
    seen: list[str] = []

    def commit(
        self: ParentCommitSink, job: Job, outcome: Outcome, duration: float
    ) -> None:
        seen.append(outcome.status)
        assert tune.store.cancel(job.job_id).accepted
        real_commit(self, job, outcome, duration)

    tune.patch.setattr(ParentCommitSink, "commit", commit)
    frames = Broadcaster()
    written = record_statuses(tune.patch)

    done = tune.run("thread", pause_in=1, broadcaster=frames)

    assert seen == ["paused"]
    assert done.status == "cancelled"
    assert written == ["running", "cancelled"]
    assert len(tune.trials) == 2
    assert frames.of("paused") == []


# --- 7. The trials stopped for memory -----------------------------------------


_HEAVY_AND_LIGHT = {"max_depth": {"type": "int", "low": 3, "high": 9}}
_BUDGET = fit_bytes(6)


def _assert_stopped(warning: str, ran: list[optuna.trial.TrialState]) -> None:
    """*warning* counts the stopped trials of *ran*, all over the budget."""
    stopped = Counter(ran)[_FAIL]
    assert f"{stopped} of the {len(ran)} Tune trials" in warning
    assert f"(over the budget: {stopped})" in warning


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("last", [_FAIL, _COMPLETE], ids=["stopped", "complete"])
def test_a_pause_reports_every_stopped_trial_up_to_it(
    last: optuna.trial.TrialState, mode: Mode, tune: Tune
) -> None:
    config = tune_config(n_trials=8, space=_HEAVY_AND_LIGHT)
    # The seed fixes the trials: an uninterrupted run shows where each kind is.
    tune.start(config).run("thread", budget=_BUDGET)
    states = [t.state for t in tune.trials]
    pause_in = next(i for i in range(1, 7) if states[i] == last and _FAIL in states[:i])
    tune.start(config)

    paused = tune.run(mode, pause_in=pause_in, budget=_BUDGET)

    assert paused.status == "paused", paused.error
    ran = [t.state for t in tune.trials]
    assert ran == states[: pause_in + 1]
    first = summaries(paused)
    assert len(first) == 1, paused.warnings
    _assert_stopped(first[0], ran)

    done = tune.run(mode, budget=_BUDGET)

    assert done.status == "completed", done.error
    rest = [t.state for t in tune.trials][len(ran) :]
    assert len(rest) == 8 - len(ran)
    assert _FAIL in rest
    second = summaries(done)
    assert len(second) == 2, done.warnings
    assert second[0] == first[0]
    _assert_stopped(second[1], rest)
