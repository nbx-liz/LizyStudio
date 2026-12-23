"""Regression tests for #617 / P-0127: the workspace names the job from its
launch, not from its end.

Before P-0127 a Fit, Tune or unpause wrote ``current_job_id`` only when it
ended, so a page opened during the training came back empty or showed the
previous job's results. Every interleaving is ordered by gates.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from lizystudio.backends.types import FitSummary
from lizystudio.services import training
from tests.p0127_support import (
    OLD_FIT,
    OLD_TUNE,
    Launches,
    current_id,
    launch,
    prepare,
    record_other_job,
    use_subprocess,
    workspace_status,
)
from tests.regression.p0119_harness import WAIT, Call, Env, Gate, env

__all__ = ["env"]

_NEW_FIT = FitSummary(metrics={"accuracy": 0.999}, fold_count=5, params=[])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
@pytest.mark.parametrize("kind", ["fit", "tune", "unpause"])
def test_status_names_the_job_while_its_worker_has_written_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, mode: str
) -> None:
    """AC1: the worker is held at its entry. Once the POST has answered, the
    status names the new job; the previous summaries are not cleared."""
    launches = Launches(monkeypatch)
    url = prepare(env, kind)
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    other = record_other_job(env)
    entry = Gate()
    launches.at_entry = entry.hold

    r = launch(env, url)
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    entry.wait_reached()

    status = workspace_status(env)
    assert status["current_job_id"] == job_id != other
    assert status["has_result"] is True
    assert env.ws.workspace_fit_result is OLD_FIT
    assert env.ws.workspace_tune_result is OLD_TUNE
    assert env.status(job_id) == "running"

    entry.release.set()
    launches.join_all()
    assert env.status(job_id) == "completed"
    assert current_id(env) == job_id


def test_a_late_completion_of_the_previous_job_does_not_take_the_id_back(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: the previous worker has released the slot and is held right before
    its workspace write. The next launch writes only after its real join."""
    launches = Launches(monkeypatch)
    before_write = Gate()
    monkeypatch.setattr(
        training, "record_outcome", before_write.wrap(training.record_outcome)
    )
    first = launch(env, "/api/workspace/fit").json()["job_id"]
    before_write.wait_reached()
    previous = launches.threads[0]
    assert env.ws.previous_job_thread() is previous
    assert env.store.active_job_id is None

    joining = threading.Event()
    real_join = previous.join

    def join(timeout: float | None = None) -> None:
        joining.set()
        real_join(timeout)

    monkeypatch.setattr(previous, "join", join)
    training_gate = Gate()
    env.trainer.fit_gate = training_gate
    call = Call(lambda: launch(env, "/api/workspace/fit"))
    assert joining.wait(WAIT), "the next launch never joined the previous worker"
    second = env.store.active_job_id
    assert second not in (None, first)
    assert current_id(env) != second, "written before the join"

    before_write.release.set()
    assert call.result().json()["job_id"] == second
    training_gate.wait_reached()
    assert not previous.is_alive()  # its completion write is behind us
    assert current_id(env) == second

    training_gate.release.set()
    launches.join_all()
    assert current_id(env) == second


def test_the_launch_write_comes_before_the_worker_and_its_completion(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3: the job ends before ``Thread.start`` returns. The worker already
    finds its id, and the id and the results left behind are its own."""
    launches = Launches(monkeypatch)
    record_other_job(env)
    seen_at_entry: list[str | None] = []
    launches.at_entry = lambda: seen_at_entry.append(env.ws.current_job_id)
    launches.after_start = _wait_for_exit
    monkeypatch.setattr(env.ws.backend, "fit", _fit_new)

    r = launch(env, "/api/workspace/fit")
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    launches.join_all()

    assert seen_at_entry == [job_id]
    assert env.status(job_id) == "completed"
    assert current_id(env) == job_id
    assert env.ws.workspace_fit_result is not None
    assert env.ws.workspace_fit_result.metrics == _NEW_FIT.metrics
    assert env.ws.workspace_tune_result is None


def _wait_for_exit(worker: threading.Thread) -> None:
    worker.join(WAIT)
    assert not worker.is_alive(), "the worker outlived Thread.start"


def _fit_new(*_args: Any, **_kwargs: Any) -> FitSummary:
    return _NEW_FIT
