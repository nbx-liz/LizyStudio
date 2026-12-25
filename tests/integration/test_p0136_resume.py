"""O1 and O2: continue a failed Tune's own study in either worker mode."""

from pathlib import Path

import pytest
from lizyml.tuning import read_study_lineage
from optuna.trial import TrialState

from lizystudio.services.jobs import JobStore
from tests.p0118_support import (
    MODES,
    Mode,
    new_job,
    run_job,
    study_of,
    study_url,
    tune_config,
)
from tests.p0125_support import LIGHT_SPACE, RelaunchEnv, finish, load, store_of
from tests.p0136_support import (
    KILL,
    STOP_BETWEEN,
    STOP_FIT,
    STOP_TRIAL,
    STOP_TRIAL_START,
    enable_trial_spy,
    records,
)
from tests.regression.p0119_harness import join_worker

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("second", "stop", "missing"),
    [
        (None, 2, [3]),
        (3, 2, [3, 4, 5, 6]),
        (3, 5, [6]),
        (8, 5, [6, 7, 8, 9, 10, 11]),
        (3, "between", [4, 5, 6]),
        (None, "fit", []),
        (3, "fit", []),
    ],
)
def test_resume_owns_and_finishes_the_planned_study(
    mode: Mode,
    second: int | None,
    stop: int | str,
    missing: list[int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    record = enable_trial_spy(env)
    config = tune_config(
        n_trials=4,
        space=LIGHT_SPACE,
        re_tune=(
            {"n_rounds": 2, "n_trials": second, "expand_boundary": False}
            if second
            else None
        ),
    )
    store = JobStore(env.jobs_dir)
    with monkeypatch.context() as patch:
        if isinstance(stop, int):
            patch.setenv(STOP_TRIAL, str(stop))
            patch.setenv(KILL, "1")
        else:
            patch.setenv(STOP_BETWEEN if stop == "between" else STOP_FIT, "1")
        parent = run_job(
            store,
            new_job(store, config, env.data),
            env.data,
            mode="subprocess",
            budget=None,
        )
    assert parent.status == "failed", parent.error
    prior = study_of(store, parent)
    prior_trials = prior.trials
    assert len(prior_trials) == (
        stop + 1
        if isinstance(stop, int)
        else 4
        if stop == "between"
        else 4 + (second or 0)
    )
    if isinstance(stop, int):
        assert prior_trials[-1].state == TrialState.RUNNING
        assert prior_trials[-1].params
        assert records(record)[-2:] == [f"trial {stop}", f"trial {stop} iteration"]
    path = store.job_dir(parent.job_id) / "optuna.db"
    before = path.read_bytes()
    record.unlink()
    with env.app(mode) as client:
        load(client, env.data)
        done = finish(client, client.post(f"/api/jobs/{parent.job_id}/resume", json={}))
        join_worker(client)
        assert done["status"] == "completed", done["error"]
        child_store = store_of(client)
        child = child_store.get(done["job_id"])
        assert child is not None
        budgets = [4] + ([second] if second else [])
        assert child.tune_result is not None
        assert len(child.tune_result.trials) == sum(budgets)
        assert (child_store.job_dir(child.job_id) / "optuna.db").is_file()
        copied = study_of(child_store, child)
        lineage = read_study_lineage(study_url(child_store, child), copied.study_name)
        assert lineage.state == "completed"
        assert [(r.round, r.n_trials, r.n_finished) for r in lineage.rounds] == [
            (i, n, n) for i, n in enumerate(budgets, 1)
        ]
        assert len(copied.trials) == sum(budgets)
        if isinstance(stop, int):
            interrupted = copied.trials[stop]
            assert interrupted.number == prior_trials[-1].number
            assert interrupted.params == prior_trials[-1].params
            assert interrupted.state == TrialState.FAIL
        assert records(record) == [*(f"trial {i}" for i in missing), "fit"]
        for earlier, later in zip(prior_trials, copied.trials, strict=False):
            assert (earlier.number, earlier.params, earlier.values) == (
                later.number,
                later.params,
                later.values,
            )
            assert later.state == (
                TrialState.FAIL
                if earlier.state == TrialState.RUNNING
                else earlier.state
            )
        if not missing:
            assert child.tune_result is not None
            assert child.tune_result.best_score == prior.best_value
            assert child.tune_result.best_params == prior.best_params
    assert path.read_bytes() == before


@pytest.mark.parametrize("mode", MODES)
def test_failed_resume_child_can_resume_itself(
    mode: Mode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    record = enable_trial_spy(env)
    store = JobStore(env.jobs_dir)
    config = tune_config(n_trials=6, space=LIGHT_SPACE)
    with monkeypatch.context() as patch:
        patch.setenv(STOP_TRIAL, "2")
        patch.setenv(KILL, "1")
        parent = run_job(
            store,
            new_job(store, config, env.data),
            env.data,
            mode="subprocess",
            budget=None,
        )
    assert parent.status == "failed", parent.error
    record.unlink()
    with env.app(mode) as client:
        load(client, env.data)
        with monkeypatch.context() as patch:
            patch.setenv(STOP_TRIAL_START if mode == "thread" else STOP_TRIAL, "4")
            if mode == "subprocess":
                patch.setenv(KILL, "1")
            failed = finish(
                client, client.post(f"/api/jobs/{parent.job_id}/resume", json={})
            )
            join_worker(client)
        assert failed["status"] == "failed"
        assert records(record) == (
            ["trial 3"]
            if mode == "thread"
            else ["trial 3", "trial 4", "trial 4 iteration"]
        )
        child = store_of(client).get(failed["job_id"])
        assert child is not None
        lineage = read_study_lineage(
            study_url(store_of(client), child), f"studio-tune-{child.job_id}"
        )
        assert lineage.state == "open"
        record.unlink()
        done = finish(client, client.post(f"/api/jobs/{child.job_id}/resume", json={}))
        join_worker(client)
        assert done["status"] == "completed", done["error"]
        assert records(record) == ["trial 5", "fit"]
