"""P-0137 Delete admission and writer barriers, using the fast HTTP harness."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from lizystudio.api import jobs as jobs_api
from lizystudio.services import _training_core, training_retune
from tests.lifecycle_seed import seed_status
from tests.p0127_support import Launches, launch, prepare, use_subprocess
from tests.p0137_support import ObservedDelete, assert_clean, assert_mark_count
from tests.regression.p0119_harness import (
    Call,
    Env,
    Gate,
    env,
    join_worker,
    metric,
    short_reset_wait,
)

__all__ = ["env"]


def parent_and_child(env: Env, depth: int) -> tuple[str, str]:
    url = prepare(env, "retune")
    root = url.split("/")[-2]
    parent = root
    if depth == 2:
        job = env.store.create(
            backend_name="lizyml",
            config=env.config,
            data_ref=env.ws.data_ref,
            job_type="tune",
            parent_job_id=root,
        )
        parent = job.job_id
        seed_status(env.store, parent, "completed")
        (env.store.job_dir(parent) / "model.pkl").write_bytes(b"fake")
    return root, parent


@pytest.mark.parametrize(
    ("depth", "position"),
    [(1, "training"), (2, "training"), (1, "results"), (1, "log")],
)
def test_cascade_waits_for_training(
    env: Env, monkeypatch: pytest.MonkeyPatch, depth: int, position: str
) -> None:
    root, parent = parent_and_child(env, depth)
    training = Gate()
    if position == "training":
        env.trainer.tune_gate = training
    elif position == "results":
        monkeypatch.setattr(
            env.store, "write_results", training.wrap(env.store.write_results)
        )
    else:
        monkeypatch.setattr(
            _training_core,
            "_persist_job_log",
            training.wrap(_training_core._persist_job_log),
        )
    response = launch(env, f"/api/jobs/{parent}/retune")
    assert response.status_code == 200, response.text
    child = response.json()["job_id"]
    ids = list(dict.fromkeys([root, parent, child]))
    observation = ObservedDelete(monkeypatch, env.store, ids)
    try:
        training.wait_reached()
        delete = observation.begin(env.client, f"/api/jobs/{root}?cascade=true")
        observation.assert_waiting()
        if position != "log":
            assert env.store.path_for(child, "cancel_flag").is_file()
    finally:
        training.release.set()
        observation.wait.release.set()
    response = delete.result()
    assert response.status_code == 200, response.text
    join_worker(env.client)
    assert set(response.json()["removed_job_ids"]) == set(ids)
    assert all(not env.store.job_dir(job_id).exists() for job_id in ids)
    assert all(
        env.client.get(f"/api/jobs/{job_id}").status_code == 404 for job_id in ids
    )
    assert_clean(env.store, ids)


def test_non_cascade_refuses_active_grandchild(
    env: Env,
) -> None:
    root, parent = parent_and_child(env, 2)
    training = Gate()
    env.trainer.tune_gate = training
    response = launch(env, f"/api/jobs/{parent}/retune")
    assert response.status_code == 200, response.text
    child = response.json()["job_id"]
    try:
        training.wait_reached()
        response = env.client.delete(f"/api/jobs/{root}")
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "PARENT_HAS_ACTIVE_CHILDREN"
        assert response.json()["error"]["details"]["active_children"] == [child]
        assert not env.store.is_cancel_requested(child)
        assert env.store.active_job_id == child
        assert all(
            env.store.path_for(j, "meta").is_file() for j in [root, parent, child]
        )
    finally:
        training.release.set()
        join_worker(env.client)
    assert env.client.delete(f"/api/jobs/{root}").status_code == 200
    assert_clean(env.store, [root, child])


def test_cascade_times_out_without_removal(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, parent = parent_and_child(env, 1)
    training = Gate()
    env.trainer.tune_gate = training
    response = launch(env, f"/api/jobs/{parent}/retune")
    assert response.status_code == 200, response.text
    child = response.json()["job_id"]
    ids = [root, child]
    observation = ObservedDelete(monkeypatch, env.store, ids)
    monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)
    try:
        training.wait_reached()
        before = [set(env.store.job_dir(j).iterdir()) for j in ids]
        delete = observation.begin(env.client, f"/api/jobs/{root}?cascade=true")
        observation.assert_waiting()
        observation.wait.release.set()
        response = delete.result()
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "JOB_STOPPING"
        assert not observation.removals
        for job_id in ids:
            assert_mark_count(env.store, job_id, 0)
        assert all(
            files <= set(env.store.job_dir(j).iterdir())
            for j, files in zip(ids, before, strict=True)
        )
    finally:
        training.release.set()
        observation.wait.release.set()
        join_worker(env.client)
    assert env.status(child) == "cancelled"
    assert env.client.delete(f"/api/jobs/{root}?cascade=true").status_code == 200
    assert_clean(env.store, ids)


@pytest.mark.parametrize("content", ["null", '{"format_version":999}'])
@pytest.mark.parametrize("cascade", [False, True])
def test_unrelated_bad_header_does_not_block_delete(
    env: Env, content: str, cascade: bool
) -> None:
    root, _ = parent_and_child(env, 1)
    other, _ = parent_and_child(env, 1)
    env.store.path_for(other, "meta").write_text(content, encoding="utf-8")
    response = env.client.delete(f"/api/jobs/{root}?cascade={str(cascade).lower()}")
    assert response.status_code == 200, response.text
    assert not env.store.job_dir(root).exists()
    assert env.store.job_dir(other).is_dir()


def test_delete_waits_after_reset(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    training = Gate()
    env.trainer.tune_gate = training
    response = env.post("/api/workspace/tune")
    assert response.status_code == 200, response.text
    job = response.json()["job_id"]
    old_thread = env.ws.previous_job_thread()
    observation = ObservedDelete(monkeypatch, env.store, [job])
    try:
        training.wait_reached()
        with short_reset_wait(monkeypatch, 0.1):
            env.reset()
        assert env.status(job) == "cancelled"
        delete = observation.begin(env.client, f"/api/jobs/{job}")
        observation.assert_waiting()
    finally:
        training.release.set()
        observation.wait.release.set()
        assert old_thread is not None
        old_thread.join(10)
        assert not old_thread.is_alive()
    assert delete.result().status_code == 200
    assert not env.store.job_dir(job).exists()
    assert_clean(env.store, [job])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_cascade_waits_between_gate_and_start(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    root, parent = parent_and_child(env, 1)
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    launches = Launches(monkeypatch)
    gate = Gate()
    launches.before_start = gate.hold
    retune = Call(lambda: launch(env, f"/api/jobs/{parent}/retune"))
    try:
        gate.wait_reached()
        child = env.store.active_job_id
        assert child is not None
        observation = ObservedDelete(monkeypatch, env.store, [root, child])
        try:
            delete = observation.begin(env.client, f"/api/jobs/{root}?cascade=true")
            observation.assert_waiting()
        finally:
            observation.wait.release.set()
    finally:
        gate.release.set()
    assert retune.result().status_code == 200
    launches.join_all()
    assert delete.result().status_code == 200
    assert not env.store.job_dir(child).exists()
    assert_clean(env.store, [root, child])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_cascade_revokes_child_inside_join(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    root, parent = parent_and_child(env, 1)
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    gate = Gate()
    monkeypatch.setattr(
        training_retune,
        "_join_previous_thread",
        gate.wrap(training_retune._join_previous_thread),
    )
    retune = Call(lambda: launch(env, f"/api/jobs/{parent}/retune"))
    try:
        gate.wait_reached()
        child = env.store.active_job_id
        assert child is not None
        response = env.client.delete(f"/api/jobs/{root}?cascade=true")
        assert response.status_code == 200, response.text
        assert not env.store.job_dir(child).exists()
    finally:
        gate.release.set()
    response = retune.result()
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "JOB_CONFLICT"
    assert env.trainer.tune_calls == 0
    assert not env.store.job_dir(child).exists()
    assert env.store.get_locked_child(parent) is None
    assert_clean(env.store, [root, child])


def test_failed_cancel_keeps_rows_and_emits_prior_settle(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, parent = parent_and_child(env, 1)
    gate = Gate()
    env.trainer.tune_gate = gate
    response = launch(env, f"/api/jobs/{parent}/retune")
    assert response.status_code == 200, response.text
    live = response.json()["job_id"]
    pending = env.store.create(
        backend_name="lizyml",
        config=env.config,
        data_ref=env.ws.data_ref,
        job_type="tune",
        parent_job_id=root,
    ).job_id
    observation = ObservedDelete(monkeypatch, env.store, [root, live, pending])
    before = metric(env.client, "tune", "cancelled")
    replace = os.replace
    iterdir = Path.iterdir

    def ordered(path: Path) -> Any:
        entries = iterdir(path)
        if path == env.store.jobs_dir:
            # The existing depth-first walk pops the last child first.
            return iter(sorted(entries, key=lambda entry: entry.name == pending))
        return entries

    def reject_cancel(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if Path(destination) == env.store.path_for(live, "cancel_flag"):
            raise OSError("cannot write CANCEL")
        replace(source, destination, *args, **kwargs)

    try:
        gate.wait_reached()
        with monkeypatch.context() as fault:
            fault.setattr(os, "replace", reject_cancel)
            fault.setattr(Path, "iterdir", ordered)
            response = env.client.delete(f"/api/jobs/{root}?cascade=true")
        assert response.status_code == 500, response.text
        assert response.json()["error"]["code"] == "CANCEL_NOT_PERSISTED"
        assert observation.removals == []
        for job_id in [root, live, pending]:
            assert_mark_count(env.store, job_id, 0)
        assert not env.store.is_cancel_requested(live)
        assert env.status(pending) == "cancelled"
        assert env.rec.terminal_frames(pending) == ["error:JOB_CANCELLED"]
        assert metric(env.client, "tune", "cancelled") == before + 1
    finally:
        gate.release.set()
        observation.wait.release.set()
        join_worker(env.client)
    assert env.client.delete(f"/api/jobs/{root}?cascade=true").status_code == 200
    assert_clean(env.store, [root, live, pending])
