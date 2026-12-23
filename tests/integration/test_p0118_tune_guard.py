"""A budgeted Tune stops its heavy trials only, and reports them (P-0118).

Real lizyml, real Optuna storage, real worker code in both modes.
``lightgbm.train`` is the recording, shrinking stand-in of
:mod:`tests.p0118_spy`. Expected counts come from the stored study's own
trials and the measured estimates, never from the sampler's assumed draws;
each case asserts that its study holds the mix it needs.
"""

from __future__ import annotations

from pathlib import Path

import optuna
import pytest

from lizystudio.services._job_warnings import install_job_warning_hooks
from lizystudio.services.jobs import JobStore
from tests import p0118_spy as spy
from tests.p0118_support import (
    BUDGET_ENV,
    MODES,
    SUMMARY_PREFIX,
    Broadcaster,
    Mode,
    binary_frame,
    depths_of,
    fit_bytes,
    new_job,
    pause_after_round_one,
    reloaded,
    run_job,
    split_by_limit,
    study_of,
    summaries,
    trial_leaves,
    tune_config,
    write_frame,
)

pytestmark = pytest.mark.integration

#: Depth 6 as a Fit: a trial may then hold depth 5 at most.
BUDGET = fit_bytes(6)
_STATE = optuna.trial.TrialState


@pytest.fixture(autouse=True)
def _hooks() -> None:
    install_job_warning_hooks()


@pytest.fixture()
def spy_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "trained.txt"
    monkeypatch.setenv(spy.SPY_FILE, str(path))
    monkeypatch.setenv("PYTHONPATH", spy.child_environment(tmp_path))
    spy.install(monkeypatch.setattr)
    return path


@pytest.fixture()
def data(tmp_path: Path) -> Path:
    return write_frame(tmp_path / "train.parquet", binary_frame())


@pytest.fixture()
def store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs")


# --- 5. Heavy trials are stopped, light ones train ----------------------------


@pytest.mark.parametrize("mode", MODES)
def test_only_the_heavy_trials_are_stopped(
    mode: Mode, store: JobStore, data: Path, spy_file: Path
) -> None:
    broadcaster = Broadcaster()
    job = new_job(store, tune_config(n_trials=6), data)

    done = run_job(store, job, data, mode=mode, budget=BUDGET, broadcaster=broadcaster)

    assert done.status == "completed", done.error
    study = study_of(store, job)
    light, heavy = split_by_limit(study, BUDGET)
    assert light and heavy, depths_of(study.trials)
    assert trial_leaves(spy_file) == [2**d for d in light for _ in range(4)]
    failed = [t for t in study.trials if t.state == _STATE.FAIL]
    assert len(failed) == len(heavy)

    warnings = reloaded(store, job).warnings
    assert len(summaries(reloaded(store, job))) == 1, warnings
    text = summaries(reloaded(store, job))[0]
    assert f"{len(heavy)} of the 6 Tune trials" in text
    assert f"over the budget: {len(heavy)}" in text
    assert "could not be assessed" not in text
    assert BUDGET_ENV in text
    # One warning for the run, not one more per stopped trial.
    assert warnings == [text]
    assert [w["message"] for w in broadcaster.of("warning")] == [text]
    # The log keeps every event.
    assert store.get_log(job.job_id).count("tune.trial.memory_refused") == len(heavy)


@pytest.mark.parametrize("mode", MODES)
def test_two_reasons_are_counted_apart_and_an_ordinary_fail_is_not(
    mode: Mode,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(spy.ASSESS_FAIL_LEAVES, "16")  # depth 4
    monkeypatch.setenv(spy.FAIL_LEAVES, "8")  # depth 3
    config = tune_config(n_trials=14)
    job = new_job(store, config, data)

    done = run_job(store, job, data, mode=mode, budget=BUDGET)

    assert done.status == "completed", done.error
    depths = depths_of(study_of(store, job).trials)
    over = sum(1 for d in depths if d >= 6)
    unassessed = depths.count(4)
    ordinary = depths.count(3)
    assert over and unassessed and ordinary and depths.count(5), depths
    found = reloaded(store, job)
    assert len(summaries(found)) == 1, found.warnings
    text = summaries(found)[0]
    assert f"{over + unassessed} of the 14 Tune trials" in text
    assert f"over the budget: {over}" in text
    assert f"could not be assessed: {unassessed}" in text
    # An ordinary failure keeps its own warning (P-0117 D4), as before.
    others = [w for w in found.warnings if "trial.failed" in w]
    assert len(others) == ordinary
    assert all("p0118 ordinary training failure" in w for w in others)


@pytest.mark.parametrize("mode", MODES)
def test_two_rounds_of_one_run_are_one_summary(
    mode: Mode, store: JobStore, data: Path, spy_file: Path
) -> None:
    config = tune_config(
        n_trials=6, re_tune={"n_rounds": 2, "n_trials": 6, "expand_boundary": False}
    )
    job = new_job(store, config, data)

    done = run_job(store, job, data, mode=mode, budget=BUDGET)

    assert done.status == "completed", done.error
    study = study_of(store, job)
    assert len(study.trials) == 12
    for start in (0, 6):
        assert split_by_limit(study, BUDGET, start)[1], (
            "each round needs a stopped trial"
        )
    _, heavy = split_by_limit(study, BUDGET)
    found = reloaded(store, job)
    assert len(summaries(found)) == 1, found.warnings
    assert f"{len(heavy)} of the 12 Tune trials" in summaries(found)[0]


@pytest.mark.parametrize("mode", MODES)
def test_an_unpaused_run_counts_its_own_trials_and_both_summaries_stay(
    mode: Mode,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every trial of both runs is depth 8 or 3, chosen by the seed.
    config = tune_config(
        n_trials=6, re_tune={"n_rounds": 2, "n_trials": 6, "expand_boundary": False}
    )
    paused = pause_after_round_one(
        store, data, config, monkeypatch, mode=mode, budget=BUDGET
    )
    assert len(study_of(store, paused).trials) == 6
    first = split_by_limit(study_of(store, paused), BUDGET)[1]
    assert first
    # Stored before the paused commit.
    assert len(summaries(paused)) == 1, paused.warnings
    assert f"{len(first)} of the 6 Tune trials" in summaries(paused)[0]

    broadcaster = Broadcaster()
    done = run_job(
        store,
        paused,
        data,
        mode=mode,
        budget=BUDGET,
        unpause=True,
        broadcaster=broadcaster,
    )

    assert done.status == "completed", done.error
    second = split_by_limit(study_of(store, paused), BUDGET, 6)[1]
    assert second
    found = summaries(reloaded(store, paused))
    assert len(found) == 2, found
    assert found[0] == summaries(paused)[0]
    assert f"{len(second)} of the 6 Tune trials" in found[1]
    assert found[1].startswith(f"{SUMMARY_PREFIX}2")
    assert [w["message"] for w in broadcaster.of("warning")] == [found[1]]


@pytest.mark.parametrize("mode", MODES)
def test_a_summary_survives_a_failed_run(
    mode: Mode, store: JobStore, data: Path, spy_file: Path
) -> None:
    config = tune_config(n_trials=3)
    job = new_job(store, config, data)

    done = run_job(store, job, data, mode=mode, budget=fit_bytes(3) // 2)

    assert done.status == "failed"
    found = summaries(reloaded(store, job))
    assert len(found) == 1
    assert "3 of the 3 Tune trials" in found[0]


# --- 6. No completed trial ----------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_every_trial_stopped_fails_the_job_with_the_count(
    mode: Mode, store: JobStore, data: Path, spy_file: Path
) -> None:
    broadcaster = Broadcaster()
    job = new_job(store, tune_config(n_trials=5), data)

    done = run_job(
        store,
        job,
        data,
        mode=mode,
        budget=fit_bytes(3) // 2,
        broadcaster=broadcaster,
    )

    assert done.status == "failed"
    assert spy.trained_leaves(spy_file) == []
    assert store.active_job_id is None
    failed = [t for t in study_of(store, job).trials if t.state == _STATE.FAIL]
    assert len(failed) == 5
    frames = broadcaster.of("error")
    assert [f["code"] for f in frames] == ["TUNING_FAILED"]
    message = frames[0]["message"]
    assert "5 of the 5 trials" in message
    for name in ("Max Depth", "Num Leaves", "n_estimators", BUDGET_ENV):
        assert name in message
    assert "other" not in message.split("First trial error")[0]


@pytest.mark.parametrize("mode", MODES)
def test_stopped_and_ordinary_failures_are_told_apart(
    mode: Mode,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(spy.FAIL_LEAVES, "8")
    space = {"max_depth": {"type": "categorical", "choices": [3, 8]}}
    broadcaster = Broadcaster()
    job = new_job(store, tune_config(n_trials=8, space=space), data)

    done = run_job(store, job, data, mode=mode, budget=BUDGET, broadcaster=broadcaster)

    assert done.status == "failed"
    depths = depths_of(study_of(store, job).trials)
    stopped, ordinary = depths.count(8), depths.count(3)
    assert stopped and ordinary, depths
    message = broadcaster.of("error")[0]["message"]
    assert f"{stopped} of the 8 trials" in message
    others = "1 other trial" if ordinary == 1 else f"{ordinary} other trials"
    assert f"{others} failed for a different reason." in message
    first = "p0118 ordinary training failure" if depths[0] == 3 else "Trial refused"
    assert first in message.split("First trial error: ")[1]
