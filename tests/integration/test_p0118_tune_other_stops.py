"""What a budgeted Tune may not do besides its trials (P-0118): its auto-fit

over the budget, a fold count that cannot be read, and a GPU.

Real lizyml in both worker modes; see ``test_p0118_tune_guard.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import optuna
import pytest

from lizystudio.services._job_warnings import install_job_warning_hooks
from lizystudio.services.jobs import Job, JobStore
from tests import p0118_spy as spy
from tests.p0118_support import (
    BUDGET_ENV,
    CAUSES,
    MODES,
    Mode,
    assert_names_the_cause,
    binary_frame,
    fail_after_trials,
    fit_bytes,
    new_job,
    pause_after_round_one,
    per_trial,
    reloaded,
    run_job,
    split_by_limit,
    study_of,
    study_url,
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


# --- 9. The Fit after the trials ----------------------------------------------


def _light_trials_heavy_fit(**kwargs: Any) -> dict[str, Any]:
    """The trials train 20 rounds; the auto-fit's own config asks for 5000."""
    config = tune_config(
        n_trials=2,
        space={"max_depth": {"type": "int", "low": 3, "high": 4}},
        **kwargs,
    )
    config["model"]["params"]["n_estimators"] = 5000
    config["tuning"]["model_params"] = {"n_estimators": 20}
    return config


def _assert_auto_fit_refused(store: JobStore, done: Job, trained: list[int]) -> None:
    assert done.status == "failed"
    assert done.error is not None
    assert done.error.startswith("TRAINING_MEMORY_REFUSED"), done.error
    assert store.active_job_id is None
    # Trials keep 4 boosters each; one more call would be the auto-fit's.
    assert len(trained) % 4 == 0
    assert (store.job_dir(done.job_id) / "model.pkl").is_file()
    assert not store.path_for(done.job_id, "model").exists()


@pytest.mark.parametrize("mode", MODES)
def test_the_auto_fit_of_a_tune_is_refused_before_training(
    mode: Mode, store: JobStore, data: Path, spy_file: Path
) -> None:
    job = new_job(store, _light_trials_heavy_fit(), data)

    done = run_job(store, job, data, mode=mode, budget=BUDGET)

    trained = spy.trained_leaves(spy_file)
    assert len(trained) == 8
    _assert_auto_fit_refused(store, done, trained)


@pytest.mark.parametrize("mode", MODES)
def test_the_auto_fit_of_a_child_of_a_failed_tune_is_refused(
    mode: Mode,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The child of ``/resume``: the parent's trials ran, its own auto-fit was
    refused. ``/retune``, whose parent completed, is in ``test_p0118_relaunch``.
    """
    config = _light_trials_heavy_fit()
    config["tuning"]["optuna"]["params"]["n_trials"] = 4
    parent = new_job(store, config, data)
    with monkeypatch.context() as patch:
        fail_after_trials(patch, 2)
        failed = run_job(store, parent, data, mode="thread", budget=BUDGET)
    assert failed.status == "failed"
    before = len(spy.trained_leaves(spy_file))
    child = new_job(store, config, data)

    done = run_job(
        store, child, data, mode=mode, budget=BUDGET, parent=parent, resume=True
    )

    trained = spy.trained_leaves(spy_file)[before:]
    assert len(trained) == 8
    _assert_auto_fit_refused(store, done, trained)


@pytest.mark.parametrize("mode", MODES)
def test_the_auto_fit_of_an_unpause_that_runs_trials_is_refused(
    mode: Mode,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _light_trials_heavy_fit(
        re_tune={"n_rounds": 2, "n_trials": 2, "expand_boundary": False}
    )
    paused = pause_after_round_one(
        store, data, config, monkeypatch, mode="thread", budget=BUDGET
    )
    before = len(spy.trained_leaves(spy_file))

    done = run_job(store, paused, data, mode=mode, budget=BUDGET, unpause=True)

    trained = spy.trained_leaves(spy_file)[before:]
    assert len(trained) == 8
    _assert_auto_fit_refused(store, done, trained)


@pytest.mark.parametrize("mode", MODES)
def test_a_restored_study_of_another_budget_is_refused_at_its_fit(
    mode: Mode,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tune_config(n_trials=3)
    paused = pause_after_round_one(
        store, data, config, monkeypatch, mode="thread", budget=None
    )
    before = len(spy.trained_leaves(spy_file))

    done = run_job(
        store, paused, data, mode=mode, budget=fit_bytes(3) - 1, unpause=True
    )

    assert len(study_of(store, paused).trials) == 3
    assert spy.trained_leaves(spy_file)[before:] == []
    _assert_auto_fit_refused(store, done, [])


# --- 3. The estimate that gives the fold count --------------------------------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("text", "cause"), CAUSES)
def test_a_tune_whose_fold_estimate_fails_runs_no_trial(
    text: str | None,
    cause: str,
    mode: Mode,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(spy.ASSESS_FAIL_LEAVES, "32")  # the config's own depth 5
    if text is not None:
        monkeypatch.setenv(spy.ASSESS_FAIL_TEXT, text)
    job = new_job(store, tune_config(n_trials=2), data)

    done = run_job(store, job, data, mode=mode, budget=BUDGET)

    assert done.status == "failed"
    assert done.error is not None
    assert_names_the_cause(done.error.splitlines()[0], cause)
    assert spy.trained_leaves(spy_file) == []
    assert not (store.job_dir(job.job_id) / "optuna.db").exists()
    assert store.active_job_id is None


# --- 12. The device -----------------------------------------------------------

_GPU_SPACES = {
    "mixed": {
        "max_depth": {"type": "int", "low": 3, "high": 9},
        "device_type": {"type": "categorical", "choices": ["cpu", "gpu"]},
    },
    "fixed": {"max_depth": {"type": "int", "low": 3, "high": 9}},
}


def _record_tune_budgets(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    from lizyml import Model

    budgets: list[Any] = []
    real = Model.tune

    def tune(self: Any, *args: Any, **kwargs: Any) -> Any:
        budgets.append(kwargs.get("memory_budget_bytes", "absent"))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Model, "tune", tune)
    return budgets


def _device_config(kind: str, device: str = "gpu") -> dict[str, Any]:
    config = tune_config(n_trials=6, space=_GPU_SPACES[kind])
    if kind == "fixed":
        config["model"]["params"]["device_type"] = device
    return config


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["fixed", "mixed"])
def test_a_tune_that_can_reach_a_gpu_fails_before_its_first_trial(
    kind: str,
    mode: Mode,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    budgets = _record_tune_budgets(monkeypatch)
    job = new_job(store, _device_config(kind), data)

    done = run_job(store, job, data, mode=mode, budget=BUDGET)

    assert done.status == "failed"
    assert done.error is not None
    assert done.error.startswith("TRAINING_MEMORY_REFUSED")
    assert "GPU" in done.error
    assert f"{BUDGET_ENV}=off" in done.error
    assert spy.trained_leaves(spy_file) == []
    # lizyml opens the storage, and refuses before it creates a study.
    assert optuna.get_all_study_names(study_url(store, job)) == []
    if mode == "thread":
        assert budgets == [per_trial(BUDGET)]


def test_an_explicit_cpu_stops_only_the_heavy_trials(
    store: JobStore, data: Path, spy_file: Path
) -> None:
    job = new_job(store, _device_config("fixed", "cpu"), data)

    done = run_job(store, job, data, mode="thread", budget=BUDGET)

    assert done.status == "completed", done.error
    light, heavy = split_by_limit(study_of(store, job), BUDGET)
    assert light and heavy
    assert trial_leaves(spy_file) == [2**d for d in light for _ in range(4)]


@pytest.mark.parametrize("kind", ["fixed", "mixed"])
def test_off_passes_no_budget(
    kind: str,
    store: JobStore,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    budgets = _record_tune_budgets(monkeypatch)
    job = new_job(store, _device_config(kind), data)

    done = run_job(store, job, data, mode="thread", budget=None)

    assert budgets == ["absent"]
    assert done.status == "completed", done.error
    assert summaries(reloaded(store, job)) == []
