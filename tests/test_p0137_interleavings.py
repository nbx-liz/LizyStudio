"""Additional P-0137 HTTP interleavings using deterministic barriers."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from lizystudio.api import jobs as jobs_api
from lizystudio.services import _training_core, subprocess_runner, training_retune
from lizystudio.services.inference import InferenceStore
from tests.lifecycle_seed import seed_status
from tests.p0127_support import Launches, launch, use_subprocess
from tests.p0137_support import ObservedDelete, assert_clean, assert_mark_count
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker, metric
from tests.test_p0137_delete import parent_and_child
from tests.test_p0137_refusals import assert_error, infer, inference_parent

__all__ = ["env"]


@pytest.mark.parametrize("point", ["admission", "join"])
@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_timeout_settles_child_before_gate(
    env: Env, monkeypatch: pytest.MonkeyPatch, point: str, mode: str
) -> None:
    parent = inference_parent(env, monkeypatch)
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    save, child_gate = Gate(), Gate()
    monkeypatch.setattr(InferenceStore, "create", save.wrap(InferenceStore.create))
    if point == "admission":
        monkeypatch.setattr(env.store, "admit", child_gate.wrap(env.store.admit))
    else:
        monkeypatch.setattr(
            training_retune,
            "_join_previous_thread",
            child_gate.wrap(training_retune._join_previous_thread),
        )
    inference = Call(lambda: infer(env, parent))
    try:
        save.wait_reached()
        request = Call(lambda: launch(env, f"/api/jobs/{parent}/retune"))
        child_gate.wait_reached()
        (child,) = env.store.get_child_job_ids(parent)
        observation = ObservedDelete(monkeypatch, env.store, [parent, child])
        monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)
        try:
            delete = observation.begin(env.client, f"/api/jobs/{parent}?cascade=true")
            observation.assert_waiting()
            observation.wait.release.set()
            assert_error(delete.result(), 409, "JOB_STOPPING")
            assert env.status(child) == "cancelled"
            assert_clean(env.store, [child])
            assert env.store.get_locked_child(parent) == child
        finally:
            observation.wait.release.set()
    finally:
        child_gate.release.set()
        save.release.set()
    assert_error(request.result(), 409, "JOB_CONFLICT")
    assert inference.result().status_code == 200
    assert env.trainer.tune_calls == 0
    assert env.status(child) == "cancelled"
    assert env.store.get_locked_child(parent) is None
    assert_clean(env.store, [parent, child])


def test_paused_log_writer_times_out_and_can_unpause(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    training, log = Gate(), Gate()
    env.trainer.tune_gate = training
    monkeypatch.setattr(
        _training_core, "_persist_job_log", log.wrap(_training_core._persist_job_log)
    )
    response = env.post("/api/workspace/tune")
    assert response.status_code == 200, response.text
    job = response.json()["job_id"]
    observation = ObservedDelete(monkeypatch, env.store, [job])
    monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)
    try:
        training.wait_reached()
        assert env.post(f"/api/jobs/{job}/pause").status_code == 200
        training.release.set()
        log.wait_reached()
        delete = observation.begin(env.client, f"/api/jobs/{job}")
        observation.assert_waiting()
        assert_error(env.post(f"/api/jobs/{job}/unpause"), 409, "JOB_BEING_DELETED")
        observation.wait.release.set()
        assert_error(delete.result(), 409, "JOB_STOPPING")
        assert env.status(job) == "paused"
        assert env.store.active_job_id == job
    finally:
        training.release.set()
        log.release.set()
        observation.wait.release.set()
        join_worker(env.client)
    assert env.post(f"/api/jobs/{job}/unpause").status_code == 200
    join_worker(env.client)
    assert_clean(env.store, [job])


class UnconfirmedProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.kills = 0
        self.closes = 0
        self.stdin = SimpleNamespace(close=self.close)

    def close(self) -> None:
        self.closes += 1

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float) -> int:
        if self.returncode is None:
            raise subprocess.TimeoutExpired("child", timeout)
        return self.returncode

    def kill(self) -> None:
        self.kills += 1


@pytest.mark.parametrize("supervisor_error", [False, True])
def test_unconfirmed_child_outlives_supervisor(
    env: Env, monkeypatch: pytest.MonkeyPatch, supervisor_error: bool
) -> None:
    root, parent = parent_and_child(env, 1)
    proc = UnconfirmedProcess()
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess", lambda: True
    )
    monkeypatch.setattr(
        subprocess_runner.subprocess, "Popen", lambda *args, **kwargs: proc
    )

    def stop_polling(*args: Any, **kwargs: Any) -> None:
        if supervisor_error:
            raise RuntimeError("supervision failed")

    monkeypatch.setattr(subprocess_runner, "_poll_progress", stop_polling)
    response = launch(env, f"/api/jobs/{parent}/retune")
    assert response.status_code == 200, response.text
    child = response.json()["job_id"]
    join_worker(env.client)
    assert proc.kills == 1 and proc.closes == 1 and proc.poll() is None
    observation = ObservedDelete(monkeypatch, env.store, [root, child])
    monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)
    try:
        delete = observation.begin(env.client, f"/api/jobs/{root}?cascade=true")
        observation.assert_waiting()
        observation.wait.release.set()
        assert_error(delete.result(), 409, "JOB_STOPPING")
        assert observation.removals == []
    finally:
        proc.returncode = 0
        observation.wait.release.set()
    assert env.client.delete(f"/api/jobs/{root}?cascade=true").status_code == 200
    assert not env.store.job_dir(child).exists()
    assert_clean(env.store, [root, child])


def test_exception_during_wait_removes_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, parent = parent_and_child(env, 1)
    gate = Gate()
    env.trainer.tune_gate = gate
    response = launch(env, f"/api/jobs/{parent}/retune")
    assert response.status_code == 200, response.text
    child = response.json()["job_id"]
    pending = env.store.create(
        backend_name="lizyml",
        config=env.config,
        data_ref=env.ws.data_ref,
        job_type="tune",
        parent_job_id=root,
    ).job_id
    before = metric(env.client, "tune", "cancelled")

    def fail_wait(seconds: float) -> None:
        raise RuntimeError("wait failed")

    try:
        gate.wait_reached()
        with monkeypatch.context() as patch:
            module = sys.modules.get("lizystudio.services._job_deletion")
            if module is not None:
                patch.setattr(module, "sleep", fail_wait)
            with pytest.raises(RuntimeError, match="wait failed"):
                env.client.delete(f"/api/jobs/{root}?cascade=true")
        assert all(
            env.store.path_for(j, "meta").is_file() for j in [root, child, pending]
        )
        for job_id in [root, child, pending]:
            assert_mark_count(env.store, job_id, 0)
        assert env.status(pending) == "cancelled"
        assert env.rec.terminal_frames(pending) == ["error:JOB_CANCELLED"]
        assert metric(env.client, "tune", "cancelled") == before + 1
    finally:
        gate.release.set()
        join_worker(env.client)
    assert env.client.delete(f"/api/jobs/{root}?cascade=true").status_code == 200
    assert env.rec.terminal_frames(pending) == ["error:JOB_CANCELLED"]
    assert_clean(env.store, [root, child, pending])


@pytest.mark.parametrize("abort_failure", [False, True])
@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_delete_waits_for_failed_launch_cleanup(
    env: Env, monkeypatch: pytest.MonkeyPatch, abort_failure: bool, mode: str
) -> None:
    root, parent = parent_and_child(env, 1)
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    launches = Launches(monkeypatch)
    gate = Gate()

    def fail_start() -> None:
        raise RuntimeError("thread start failed")

    def fail_abort(*args: Any, **kwargs: Any) -> None:
        raise OSError("abort failed")

    launches.before_start = fail_start
    if abort_failure:
        monkeypatch.setattr(env.store, "abort", fail_abort)
        monkeypatch.setattr(env.store, "abandon", gate.wrap(env.store.abandon))
    else:
        monkeypatch.setattr(env.store, "abort", gate.wrap(env.store.abort))
    request = Call(lambda: launch(env, f"/api/jobs/{parent}/retune"))
    observation = None
    try:
        # On the base the failing abort never reaches abandon; the request
        # then leaves its slot live, which is the observable failure.
        if abort_failure and "lizystudio.services._job_deletion" not in sys.modules:
            with pytest.raises(OSError, match="abort failed"):
                request.result()
            assert env.store.active_job_id is None
        gate.wait_reached()
        child = env.store.active_job_id
        assert child is not None
        observation = ObservedDelete(monkeypatch, env.store, [root, child])
        delete = observation.begin(env.client, f"/api/jobs/{root}?cascade=true")
        observation.assert_waiting()
    finally:
        gate.release.set()
        if observation is not None:
            observation.wait.release.set()
    with pytest.raises(RuntimeError, match="thread start failed"):
        request.result()
    assert delete.result().status_code == 200
    assert not env.store.job_dir(child).exists()
    assert_clean(env.store, [root, child])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_overlapping_delete_keeps_first_mark(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    parent = inference_parent(env, monkeypatch)
    gate = Gate()
    monkeypatch.setattr(InferenceStore, "create", gate.wrap(InferenceStore.create))
    request = Call(lambda: infer(env, parent))
    first = ObservedDelete(monkeypatch, env.store, [parent])
    second = None
    try:
        gate.wait_reached()
        delete1 = first.begin(env.client, f"/api/jobs/{parent}")
        first.assert_waiting()
        monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)
        second = ObservedDelete(monkeypatch, env.store, [parent])
        delete2 = second.begin(env.client, f"/api/jobs/{parent}")
        second.assert_waiting()
        assert_mark_count(env.store, parent, 2)
        second.wait.release.set()
        assert_error(delete2.result(), 409, "JOB_STOPPING")
        assert_mark_count(env.store, parent, 1)
        assert_error(infer(env, parent), 409, "JOB_BEING_DELETED")
    finally:
        gate.release.set()
        first.wait.release.set()
        if second is not None:
            second.wait.release.set()
    assert request.result().status_code == 200
    assert delete1.result().status_code == 200
    assert_clean(env.store, [parent])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_cascade_keeps_fixed_targets_across_other_delete(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    root = inference_parent(env, monkeypatch)
    parent = root
    ids = [root]
    for _ in range(2):
        child = env.store.create(
            backend_name="lizyml",
            config=env.config,
            data_ref=env.ws.data_ref,
            job_type="tune",
            parent_job_id=parent,
        ).job_id
        seed_status(env.store, child, "completed")
        ids.append(child)
        parent = child
    gate = Gate()
    monkeypatch.setattr(InferenceStore, "create", gate.wrap(InferenceStore.create))
    request = Call(lambda: infer(env, root))
    observation = ObservedDelete(monkeypatch, env.store, ids)
    try:
        gate.wait_reached()
        delete = observation.begin(env.client, f"/api/jobs/{root}?cascade=true")
        observation.assert_waiting()
        assert env.client.delete(f"/api/jobs/{ids[1]}").status_code == 200
        assert env.store.job_dir(ids[2]).is_dir()
    finally:
        gate.release.set()
        observation.wait.release.set()
    assert request.result().status_code == 200
    response = delete.result()
    assert response.status_code == 200, response.text
    assert response.json()["removed_job_ids"] == ids
    assert all(not env.store.job_dir(j).exists() for j in ids)
    assert_clean(env.store, ids)
