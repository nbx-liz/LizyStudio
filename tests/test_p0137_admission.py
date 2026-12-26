"""Existing root refusals and successful abort cleanup (P-0137)."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import Mock

import pytest

from lizystudio.api import jobs as jobs_api
from lizystudio.backends.exceptions import IncompatibleFormatVersionError
from lizystudio.services import jobs, training, training_retune
from lizystudio.services._job_lifecycle_types import Outcome
from tests.p0127_support import Launches, launch, prepare, use_subprocess
from tests.p0137_support import ObservedDelete, assert_clean, assert_mark_count
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker, metric
from tests.test_p0137_delete import parent_and_child
from tests.test_p0137_refusals import assert_error
from tests.test_p0137_removal import new_child

__all__ = ["env"]


def test_non_cascade_refuses_paused_descendant(env: Env) -> None:
    root, parent = parent_and_child(env, 2)
    child = new_child(env, parent, "paused")
    statuses = {root: "completed", parent: "completed", child: "paused"}
    before = {
        job_id: env.store.path_for(job_id, "meta").read_bytes() for job_id in statuses
    }
    for target in [root, parent]:
        response = env.client.delete(f"/api/jobs/{target}")
        assert_error(response, 409, "PARENT_HAS_ACTIVE_CHILDREN")
        assert response.json()["error"]["details"]["active_children"] == [child]
        assert {job_id: env.status(job_id) for job_id in statuses} == statuses
        assert all(env.store.job_dir(job_id).is_dir() for job_id in statuses)
        assert {
            job_id: env.store.path_for(job_id, "meta").read_bytes()
            for job_id in statuses
        } == before
        assert_clean(env.store, list(statuses))


@pytest.mark.parametrize(
    ("content", "expected_error"),
    [
        pytest.param("not JSON", json.JSONDecodeError, id="invalid-json"),
        pytest.param("null", AttributeError, id="null"),
        pytest.param(None, IncompatibleFormatVersionError, id="future-version"),
    ],
)
def test_non_cascade_refuses_live_descendant_through_bad_header(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    content: str | None,
    expected_error: type[Exception],
) -> None:
    root, parent = parent_and_child(env, 2)
    training_gate = Gate()
    env.trainer.tune_gate = training_gate
    monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1)
    try:
        response = launch(env, f"/api/jobs/{parent}/retune")
        assert response.status_code == 200, response.text
        child = response.json()["job_id"]
        training_gate.wait_reached()
        assert env.status(child) == "running"
        meta_path = env.store.path_for(parent, "meta")
        if content is None:
            row = json.loads(meta_path.read_text(encoding="utf-8"))
            row["format_version"] = 999
            content = json.dumps(row)
        meta_path.write_text(content, encoding="utf-8")
        with pytest.raises(expected_error):
            env.store._meta.read_header(parent)
        ids = [root, parent, child]
        observation = ObservedDelete(monkeypatch, env.store, ids)
        observation.wait.release.set()
        wait_for_writers = Mock(wraps=jobs.wait_for_writers)
        monkeypatch.setattr(jobs, "wait_for_writers", wait_for_writers)
        response = env.client.delete(f"/api/jobs/{root}")
        assert_error(response, 409, "PARENT_HAS_ACTIVE_CHILDREN")
        assert response.json()["error"]["details"]["active_children"] == [child]
        assert wait_for_writers.call_count == 0
        assert not observation.wait_started.is_set()
        assert not env.store.is_cancel_requested(child)
        for job_id in ids:
            assert_mark_count(env.store, job_id, 0)
        assert env.store.job_dir(root).is_dir()
    finally:
        training_gate.release.set()
        join_worker(env.client)
    assert env.status(child) == "completed"
    assert env.client.delete(f"/api/jobs/{root}").status_code == 200
    assert wait_for_writers.call_count == 1
    assert_clean(env.store, ids)


def test_cascade_removes_running_child_without_settling(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = parent_and_child(env, 1)
    child = new_child(env, root, "running")
    ids = [root, child]
    assert env.status(child) == "running"
    assert_clean(env.store, ids)
    flags = env.store._lc._flags
    request_cancel = flags.request_cancel
    cancel_requests: list[str] = []

    def record_cancel(job_id: str) -> None:
        cancel_requests.append(job_id)
        request_cancel(job_id)

    monkeypatch.setattr(flags, "request_cancel", record_cancel)
    try:
        env.store.request_cancel(root)
        assert cancel_requests == [root]
    finally:
        env.store.clear_cancel(root)
    assert not env.store.is_cancel_requested(root)
    before = metric(env.client, "tune", "cancelled")
    response = env.client.delete(f"/api/jobs/{root}?cascade=true")
    assert response.status_code == 200, response.text
    assert child not in cancel_requests
    assert set(response.json()["removed_job_ids"]) == set(ids)
    assert all(not env.store.job_dir(job_id).exists() for job_id in ids)
    assert env.rec.writes_of(child, "cancelled") == 0
    assert env.rec.terminal_frames(child) == []
    assert metric(env.client, "tune", "cancelled") == before
    assert_clean(env.store, ids)


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_retune_precheck_fails_after_cascade_delete(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    root, parent = parent_and_child(env, 1)
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    launches = Launches(monkeypatch)
    gate = Gate()
    monkeypatch.setattr(
        training_retune,
        "_join_previous_thread",
        gate.wrap(training_retune._join_previous_thread),
    )
    request = Call(lambda: launch(env, f"/api/jobs/{parent}/retune"))
    try:
        gate.wait_reached()
        child = env.store.active_job_id
        assert child is not None
        response = env.client.delete(f"/api/jobs/{root}?cascade=true")
        assert response.status_code == 200, response.text
        assert all(not env.store.job_dir(j).exists() for j in [root, child])
        monkeypatch.setattr(env.ws, "dataframe", None)
    finally:
        gate.release.set()
    response = request.result()
    assert response.status_code == 200, response.text
    assert response.json()["job_id"] == child
    assert env.rec.terminal_frames(child) == ["error:JOB_CANCELLED"]
    assert all(not env.store.job_dir(j).exists() for j in [root, child])
    listing = env.client.get("/api/jobs")
    assert listing.status_code == 200, listing.text
    assert not {root, child}.intersection(row["job_id"] for row in listing.json())
    assert launches.threads == []
    assert env.trainer.tune_calls == 0
    assert env.store.get_locked_child(parent) is None
    assert env.store.active_job_id is None
    assert_clean(env.store, [root, child])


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
