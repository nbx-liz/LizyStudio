"""The memory budget on the routes that continue a Tune (P-0118).

Each case makes its parent job with no budget, starts the app under one, as a
restarted server does, and goes through the REST route. Nothing here uses a
name P-0118 added to ``src``: without the budget the same requests run, and
the counts below differ.
"""

from __future__ import annotations

import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lizystudio.server import create_app
from lizystudio.services._job_warnings import install_job_warning_hooks
from lizystudio.services.jobs import Job, JobStore
from tests import p0118_spy as spy
from tests.p0118_support import (
    BUDGET_ENV,
    GIB,
    MODES,
    Mode,
    binary_frame,
    new_job,
    pause_after_round_one,
    per_trial,
    run_job,
    study_url,
    tune_config,
    wait_done,
    wait_parent_free,
    wait_slot_free,
    write_frame,
)

pytestmark = pytest.mark.integration

_LIGHT = {"max_depth": {"type": "int", "low": 3, "high": 4}}
_TWO_ROUNDS = {"n_rounds": 2, "n_trials": 2, "expand_boundary": False}


class Env:
    """The jobs directory, the data and the recorded calls of one test."""

    def __init__(self, tmp_path: Path, patch: pytest.MonkeyPatch) -> None:
        self.patch = patch
        self.jobs_dir = tmp_path / "jobs"
        self.data = write_frame(tmp_path / "train.parquet", binary_frame())
        self.trained = tmp_path / "trained.txt"
        self.tuned = tmp_path / "tuned.txt"

    def parent(self, config: dict[str, Any], *, ending: str) -> Job:
        """A Tune that ran without a budget and ended as *ending*."""
        store = JobStore(self.jobs_dir)
        if ending == "paused":
            return pause_after_round_one(
                store, self.data, config, self.patch, mode="thread", budget=None
            )
        if ending == "failed":
            # Two trials of 4 folds train; the auto-fit's first call fails.
            self.patch.setenv(spy.FAIL_FROM_CALL, "9")
        job = new_job(store, config, self.data)
        done = run_job(store, job, self.data, mode="thread", budget=None)
        self.patch.delenv(spy.FAIL_FROM_CALL, raising=False)
        assert done.status == ending, done.error
        assert (store.job_dir(job.job_id) / "model.pkl").is_file()
        return done

    @contextmanager
    def app(self, mode: Mode, budget: str) -> Iterator[TestClient]:
        """The app under *budget*; only what it runs is recorded."""
        self.patch.setattr(
            "lizystudio.services.openmp_detect.should_use_subprocess",
            lambda: mode == "subprocess",
        )
        self.patch.setenv(BUDGET_ENV, budget)
        self.patch.setenv(spy.TUNE_FILE, str(self.tuned))
        self.trained.unlink(missing_ok=True)
        with TestClient(create_app()) as client:
            loaded = client.post(
                "/api/workspace/data/path", json={"path": str(self.data)}
            )
            assert loaded.status_code == 200, loaded.text
            yield client

    def run(self, client: TestClient, route: str, body: Any) -> dict[str, Any]:
        started = client.post(route, json=body)
        assert started.status_code == 200, started.text
        done = wait_done(client, started.json()["job_id"])
        wait_slot_free(client.app.state.job_store)  # type: ignore[attr-defined]
        return done


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    made = Env(tmp_path, monkeypatch)
    monkeypatch.setenv(spy.SPY_FILE, str(made.trained))
    monkeypatch.setenv("PYTHONPATH", spy.child_environment(tmp_path))
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(made.jobs_dir))
    monkeypatch.setattr(
        "lizystudio.security.ALLOWED_FILES_ROOT", Path(tempfile.gettempdir()).resolve()
    )
    spy.install(monkeypatch.setattr)
    install_job_warning_hooks()
    return made


# --- 7. The trial limit -------------------------------------------------------


def _as_it_is(env: Env, job: Job) -> None:
    """The study as the pause left it: round 1 closed."""


def _without_study(env: Env, job: Job) -> None:
    (JobStore(env.jobs_dir).job_dir(job.job_id) / "optuna.db").unlink()


def _with_round_one_open(env: Env, job: Job) -> None:
    """What a worker that died before it closed round 1 leaves."""
    url = study_url(JobStore(env.jobs_dir), job)
    with sqlite3.connect(url.removeprefix("sqlite:///")) as db:
        removed = db.execute(
            "DELETE FROM study_user_attributes WHERE key = 'lizyml:round:1:end'"
        ).rowcount
    db.close()
    assert removed == 1


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("route", "ending", "prepare", "calls"),
    [
        ("retune", "completed", _as_it_is, 1),
        ("resume", "failed", _with_round_one_open, 1),
        ("unpause", "paused", _as_it_is, 1),
        ("unpause", "paused", _without_study, 2),
        ("unpause", "paused", _with_round_one_open, 2),
    ],
)
def test_every_tune_call_of_the_route_gets_the_limit(
    route: str,
    ending: str,
    prepare: Callable[[Env, Job], None],
    calls: int,
    mode: Mode,
    env: Env,
) -> None:
    re_tune = _TWO_ROUNDS if ending == "paused" else None
    parent = env.parent(
        tune_config(n_trials=2, space=_LIGHT, re_tune=re_tune), ending=ending
    )
    prepare(env, parent)
    body = None if route == "unpause" else {} if route == "resume" else {"n_trials": 1}

    with env.app(mode, "0.5") as client:
        done = env.run(client, f"/api/jobs/{parent.job_id}/{route}", body)

    assert done["status"] == "completed", done["error"]
    limit = str(per_trial(GIB // 2))
    assert env.tuned.read_text().split() == [limit] * calls


# --- 9. The auto-fit over the budget ------------------------------------------


def _light_trials_heavy_fit(re_tune: dict[str, Any] | None = None) -> dict[str, Any]:
    """The trials train 20 rounds; the auto-fit's config asks for 20000, which
    is estimated at 0.12 GiB. A job from ``POST /tune`` has no such split: the
    route fills the space with its defaults, ``n_estimators`` included, and
    drops ``model_params``, so the auto-fit trains what a trial trained."""
    config = tune_config(
        n_trials=2,
        space={"max_depth": {"type": "categorical", "choices": [4]}},
        re_tune=re_tune,
    )
    config["model"]["params"]["n_estimators"] = 20000
    config["tuning"]["model_params"] = {"n_estimators": 20}
    return config


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("route", "ending", "re_tune", "trials"),
    [
        ("retune", "completed", None, 2),
        ("resume", "failed", None, 0),
        ("unpause", "paused", _TWO_ROUNDS, 2),
        ("unpause", "paused", None, 0),  # every round closed: a restore
    ],
)
def test_the_auto_fit_after_the_route_is_refused_before_training(
    route: str,
    ending: str,
    re_tune: dict[str, Any] | None,
    trials: int,
    mode: Mode,
    env: Env,
) -> None:
    parent = env.parent(_light_trials_heavy_fit(re_tune), ending=ending)
    body = None if route == "unpause" else {} if route == "resume" else {"n_trials": 2}

    with env.app(mode, "0.1") as client:
        done = env.run(client, f"/api/jobs/{parent.job_id}/{route}", body)
        store: JobStore = client.app.state.job_store  # type: ignore[attr-defined]
        wait_parent_free(store, parent.job_id)

    # 4 calls a trial. The auto-fit would add 5, and the job would complete.
    assert (done["status"], len(spy.trained_leaves(env.trained))) == (
        "failed",
        4 * trials,
    )
    assert done["error"].startswith("TRAINING_MEMORY_REFUSED"), done["error"]
    assert not store.path_for(done["job_id"], "model").exists()
