"""Issue #625: a relaunch on other data than the job's is refused first (P-0125).

Reproduced on develop ``8a978eb``: an unpause with other data loaded answered
200 and the job then failed for good; a retune answered 200 and completed on
the parent's data (its trials) and the loaded data (its final Fit) at once.

Acceptance criteria 1, 2 and 8: the routes, the launchers and the lifecycle
primitive are real; only the backend is the harness's fake trainer.
``tests/integration/test_p0125_refusals.py`` repeats this on a real study.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from lizystudio.api import jobs as jobs_api
from lizystudio.backends.exceptions import StudyNotResumableError
from lizystudio.services import training
from tests.lifecycle_seed import seed_status
from tests.p0125_support import (
    KINDS,
    ROUTES,
    Kind,
    assert_mismatch,
    body_of,
    different,
    files_of,
)
from tests.regression.p0119_harness import Env, env, join_worker

__all__ = ["env"]

pytestmark = pytest.mark.integration

_LAUNCHER = {
    "unpause": "start_tune_async",
    "retune": "start_retune_async",
    "resume": "start_retune_async",
}


def _parent(env: Env, route: str) -> str:
    """A tune run through ``POST /tune`` that ended as *route* needs."""
    if route == "unpause":
        job_id = env.start_paused_tune()
    else:
        started = env.post("/api/workspace/tune")
        assert started.status_code == 200, started.text
        job_id = started.json()["job_id"]
        join_worker(env.client)
        assert env.status(job_id) == "completed"
        if route == "resume":
            seed_status(env.store, job_id, "failed", error="synthetic")
    # The fake trainer writes none; the integration test has real ones.
    for name in ("model.pkl", "optuna.db", "outcome.json"):
        (env.store.job_dir(job_id) / name).write_bytes(name.encode())
    if route == "resume":
        (env.store.job_dir(job_id) / "model_meta.json").write_text("{}")
    return job_id


def _load(env: Env, path: Path) -> None:
    res = env.post("/api/workspace/data/path", json={"path": str(path)})
    assert res.status_code == 200, res.text


def _load_different(env: Env, kind: Kind) -> None:
    other = env.tmp_path / "other.csv"
    frame = pd.read_csv(env.tmp_path / "train.csv")
    different(frame, kind, "age").to_csv(other, index=False)
    _load(env, other)


def _count(monkeypatch: pytest.MonkeyPatch, env: Env) -> Counter[str]:
    """Count the steps a refusal must not reach; each still runs."""
    counts: Counter[str] = Counter()

    def watch(owner: Any, name: str) -> None:
        original = getattr(owner, name)

        def counted(*args: Any, **kwargs: Any) -> Any:
            counts[name] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, counted)

    for name in ("admit", "acquire_parent_lock", "create_child"):
        watch(env.store, name)
    watch(env.store._slot, "claim")
    watch(jobs_api, "start_tune_async")
    watch(training, "start_retune_async")
    return counts


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("route", ROUTES)
def test_a_relaunch_on_different_data_is_refused_then_completes_on_the_original(
    route: str, kind: Kind, env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = _parent(env, route)
    job_dir = env.store.job_dir(job_id)
    files, holder = files_of(job_dir), env.store.active_job_id
    assert holder == (job_id if route == "unpause" else None)
    jobs = {job.job_id for job in env.store.list()}
    tunes = env.trainer.tune_calls
    _load_different(env, kind)
    counts = _count(monkeypatch, env)

    refused = env.post(f"/api/jobs/{job_id}/{route}", json=body_of(route))

    assert_mismatch(refused, filename="train.csv", rows=60, columns=3)
    assert counts == Counter()
    assert env.trainer.tune_calls == tunes
    assert env.status(job_id) == ROUTES[route]
    assert files_of(job_dir) == files
    assert env.store.active_job_id == holder
    assert env.store.get_locked_child(job_id) is None
    assert {job.job_id for job in env.store.list()} == jobs

    _load(env, env.tmp_path / "train.csv")
    started = env.post(f"/api/jobs/{job_id}/{route}", json=body_of(route))
    assert started.status_code == 200, started.text
    join_worker(env.client)
    assert env.status(started.json()["job_id"]) == "completed"
    # The same counters move on a launch, so the zeros above mean something.
    assert counts["admit"] == 1
    assert counts[_LAUNCHER[route]] == 1
    children = 0 if route == "unpause" else 1
    assert counts["acquire_parent_lock"] == children
    assert counts["create_child"] == children
    assert counts["claim"] == children


@pytest.mark.parametrize(
    ("route", "body", "code"),
    [
        ("retune", {"n_trials": 0}, "INVALID_PARAM"),
        ("retune", {"n_trials": 1, "boundary_threshold": 0.9}, "INVALID_PARAM"),
        ("resume", {}, "PICKLE_INCOMPATIBLE"),
        ("unpause", None, "JOB_NOT_PAUSED"),
    ],
)
def test_the_checks_before_p0125_still_answer_first(
    route: str,
    body: dict[str, Any] | None,
    code: str,
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id = _parent(env, "retune" if route == "unpause" else route)
    _load_different(env, "values")
    if route == "resume":

        def refuse(*args: Any) -> None:
            raise StudyNotResumableError(
                "The stored study is inconsistent. Start a new Tune.",
                state="inconsistent",
            )

        monkeypatch.setattr(env.ws.backend, "verify_study_resumable", refuse)

    refused = env.post(f"/api/jobs/{job_id}/{route}", json=body)

    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == code


@pytest.mark.parametrize("route", ROUTES)
def test_a_relaunch_with_no_data_loaded_answers_as_before(route: str, env: Env) -> None:
    job_id = _parent(env, route)
    env.ws.dataframe = None
    env.ws.data_ref = None

    res = env.post(f"/api/jobs/{job_id}/{route}", json=body_of(route))

    if route == "unpause":
        assert res.status_code == 400
        assert res.json()["error"]["code"] == "WORKSPACE_NO_DATA"
        assert env.status(job_id) == "paused"
        return
    assert res.status_code == 200, res.text
    child = env.store.get(res.json()["job_id"])
    assert child is not None and child.status == "failed"
    assert child.error is not None and "No data loaded" in child.error
