"""Existing root refusals and successful abort cleanup (P-0137)."""

from __future__ import annotations

from typing import Any

import pytest

from lizystudio.services import training
from lizystudio.services._job_lifecycle_types import Outcome
from tests.p0127_support import Launches, launch, prepare, use_subprocess
from tests.p0137_support import ObservedDelete, assert_clean
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker
from tests.test_p0137_refusals import assert_error

__all__ = ["env"]


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
@pytest.mark.parametrize("kind", ["fit", "tune", "unpause"])
def test_root_with_live_run_in_join_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str, kind: str
) -> None:
    url = prepare(env, kind)
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    gate = Gate()
    monkeypatch.setattr(
        training, "_join_previous_thread", gate.wrap(training._join_previous_thread)
    )
    request = Call(lambda: launch(env, url))
    try:
        gate.wait_reached()
        job = env.store.active_job_id
        assert job is not None
        row = env.store.path_for(job, "meta").read_bytes()
        token = env.store._lc._tokens[job]
        assert_error(env.client.delete(f"/api/jobs/{job}"), 400, "JOB_RUNNING")
        assert env.store.path_for(job, "meta").read_bytes() == row
        assert env.store.active_job_id == job and env.store.is_live(token)
        assert not env.store.is_cancel_requested(job)
        assert not env.store.is_pause_requested(job)
    finally:
        gate.release.set()
    assert request.result().status_code == 200
    join_worker(env.client)
    assert env.client.delete(f"/api/jobs/{job}").status_code == 200
    if hasattr(env.store._lc, "writers"):
        assert_clean(env.store, [job])


def test_root_admitted_after_route_read_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = env.store.create(
        backend_name="lizyml",
        config=env.config,
        data_ref=env.ws.data_ref,
        job_type="tune",
    )
    gate = Gate()
    get = env.store.get

    def held_get(job_id: str) -> Any:
        row = get(job_id)
        if job_id == job.job_id:
            gate.hold()
        return row

    monkeypatch.setattr(env.store, "get", held_get)
    request = Call(lambda: env.client.delete(f"/api/jobs/{job.job_id}"))
    try:
        gate.wait_reached()
        token = env.store.admit(
            job.job_id,
            expect="pending",
            reset_gen=env.store.capture_reset_gen(),
            slot_rule="claim",
        )
        row = env.store.path_for(job.job_id, "meta").read_bytes()
    finally:
        gate.release.set()
    assert_error(request.result(), 400, "JOB_RUNNING")
    assert env.store.path_for(job.job_id, "meta").read_bytes() == row
    assert env.store.is_live(token) and env.store.active_job_id == job.job_id
    assert not env.store.is_cancel_requested(job.job_id)
    assert not env.store.is_pause_requested(job.job_id)
    env.store.commit(token, Outcome(status="completed"))
    assert env.client.delete(f"/api/jobs/{job.job_id}").status_code == 200
    if hasattr(env.store._lc, "writers"):
        assert_clean(env.store, [job.job_id])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
@pytest.mark.parametrize("kind", ["retune", "unpause"])
def test_delete_after_successful_abort_does_not_wait(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str, kind: str
) -> None:
    url = prepare(env, kind)
    parent = url.split("/")[-2]
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    launches = Launches(monkeypatch)

    def fail() -> None:
        raise RuntimeError("thread start failed")

    launches.before_start = fail
    with pytest.raises(RuntimeError, match="thread start failed"):
        launch(env, url)
    if kind == "unpause":
        job = parent
        assert env.status(job) == "paused"
        assert env.store.active_job_id == job
    else:
        (job,) = env.store.get_child_job_ids(parent)
        assert env.status(job) == "failed"
        assert env.store.active_job_id is None
    observation = ObservedDelete(monkeypatch, env.store, [job])
    try:
        assert env.client.delete(f"/api/jobs/{job}").status_code == 200
        assert not observation.wait_started.is_set()
    finally:
        observation.wait.release.set()
    assert not env.store.job_dir(job).exists()
    if hasattr(env.store._lc, "writers"):
        assert_clean(env.store, [job])
