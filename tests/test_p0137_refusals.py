"""P-0137 admission of requests crossing an HTTP Delete."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from lizystudio.api import jobs as jobs_api
from lizystudio.services.inference import InferenceStore
from tests.lifecycle_seed import seed_job, seed_status
from tests.p0127_support import launch, prepare, use_subprocess
from tests.p0137_support import ObservedDelete, assert_clean
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker

__all__ = ["env"]


def inference_parent(env: Env, monkeypatch: pytest.MonkeyPatch) -> str:
    parent = prepare(env, "retune").split("/")[-2]
    job = env.store.get(parent)
    assert job is not None
    job.model_path = "model"
    seed_job(env.store, job)
    backend = env.ws.backend
    monkeypatch.setattr(backend, "load_model", lambda path: object())
    monkeypatch.setattr(backend, "model_info", lambda model: {"target": "target"})
    monkeypatch.setattr(
        backend,
        "predict",
        lambda *args, **kwargs: SimpleNamespace(
            predictions=pd.DataFrame({"pred": [1] * 60}), warnings=[]
        ),
    )
    return parent


def infer(env: Env, parent: str) -> Any:
    return env.post(
        "/api/inference/run",
        json={
            "job_id": parent,
            "data": {"source_type": "path", "path": env.ws.data_ref.path},
            "evaluate": False,
        },
    )


def assert_error(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_delete_before_inference_save(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    parent = inference_parent(env, monkeypatch)
    prediction = env.ws.backend.predict
    gate = Gate()

    def predict(*args: Any, **kwargs: Any) -> Any:
        result = prediction(*args, **kwargs)
        gate.hold()
        return result

    monkeypatch.setattr(env.ws.backend, "predict", predict)
    request = Call(lambda: infer(env, parent))
    try:
        gate.wait_reached()
        assert env.client.delete(f"/api/jobs/{parent}").status_code == 200
        assert not env.store.job_dir(parent).exists()
    finally:
        gate.release.set()
    assert_error(request.result(), 404, "JOB_NOT_FOUND")
    assert not env.store.job_dir(parent).exists()
    assert_clean(env.store, [parent])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_delete_waits_for_inference_save_and_refuses_new_requests(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    parent = inference_parent(env, monkeypatch)
    gate = Gate()
    monkeypatch.setattr(InferenceStore, "create", gate.wrap(InferenceStore.create))
    request = Call(lambda: infer(env, parent))
    observation = ObservedDelete(monkeypatch, env.store, [parent])
    try:
        gate.wait_reached()
        delete = observation.begin(env.client, f"/api/jobs/{parent}")
        observation.assert_waiting()
        assert_error(infer(env, parent), 409, "JOB_BEING_DELETED")
        assert env.store.acquire_parent_lock(parent, "other-request")
        try:
            assert_error(
                launch(env, f"/api/jobs/{parent}/retune"), 409, "JOB_BEING_DELETED"
            )
            assert env.store.get_locked_child(parent) == "other-request"
        finally:
            env.store.release_parent_lock(parent)
        assert not env.store.get_child_job_ids(parent)
    finally:
        gate.release.set()
        observation.wait.release.set()
    assert request.result().status_code == 200
    assert delete.result().status_code == 200
    assert not env.store.job_dir(parent).exists()
    assert_clean(env.store, [parent])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_retune_parent_deleted_before_create_child(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    url = prepare(env, "retune")
    parent = url.split("/")[-2]
    gate = Gate()
    monkeypatch.setattr(env.store, "create_child", gate.wrap(env.store.create_child))
    request = Call(lambda: launch(env, url))
    try:
        gate.wait_reached()
        assert env.client.delete(f"/api/jobs/{parent}").status_code == 200
    finally:
        gate.release.set()
    assert_error(request.result(), 404, "JOB_NOT_FOUND")
    assert env.trainer.tune_calls == 0
    assert env.store.get_locked_child(parent) is None
    assert env.store.list() == []
    assert_clean(env.store, [parent])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_unpause_deleted_after_study_check(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    parent = env.start_paused_tune()
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    gate = Gate()
    monkeypatch.setattr(
        jobs_api, "start_tune_async", gate.wrap(jobs_api.start_tune_async)
    )
    request = Call(lambda: env.post(f"/api/jobs/{parent}/unpause"))
    try:
        gate.wait_reached()
        assert env.client.delete(f"/api/jobs/{parent}").status_code == 200
    finally:
        gate.release.set()
    assert_error(request.result(), 404, "JOB_NOT_FOUND")
    join_worker(env.client)
    assert env.trainer.tune_calls == 1
    assert not env.store.job_dir(parent).exists()
    assert_clean(env.store, [parent])


def test_delete_waits_for_unpause_study_check(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = env.start_paused_tune()
    gate = Gate()
    monkeypatch.setattr(
        jobs_api, "verify_unpause_study", gate.wrap(jobs_api.verify_unpause_study)
    )
    request = Call(lambda: env.post(f"/api/jobs/{parent}/unpause"))
    observation = ObservedDelete(monkeypatch, env.store, [parent])
    try:
        gate.wait_reached()
        delete = observation.begin(env.client, f"/api/jobs/{parent}")
        observation.assert_waiting()
        assert_error(env.post(f"/api/jobs/{parent}/unpause"), 409, "JOB_BEING_DELETED")
        assert gate.calls == 1
    finally:
        gate.release.set()
        observation.wait.release.set()
    assert request.result().status_code in (404, 409)
    assert delete.result().status_code == 200
    assert env.trainer.tune_calls == 1
    assert not env.store.job_dir(parent).exists()
    assert_clean(env.store, [parent])


def child_parent(env: Env, root: str, route: str) -> str:
    job = env.store.create(
        backend_name="lizyml",
        config=env.config,
        data_ref=env.ws.data_ref,
        job_type="tune",
        parent_job_id=root,
    )
    seed_status(env.store, job.job_id, "completed" if route == "retune" else "failed")
    directory = env.store.job_dir(job.job_id)
    (directory / "model.pkl").write_bytes(b"checkpoint")
    if route == "resume":
        (directory / "optuna.db").write_bytes(b"study")
        (directory / "model_meta.json").write_text("{}")
    return job.job_id


@pytest.mark.parametrize("route", ["retune", "resume"])
@pytest.mark.parametrize("gone", [False, True])
@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_delete_refusal_precedes_parent_locked_after_validation(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str, gone: bool, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    root = inference_parent(env, monkeypatch)
    parent = child_parent(env, root, route)
    assert env.store.acquire_parent_lock(parent, "holder")
    lock_gate, save_gate = Gate(), Gate()
    monkeypatch.setattr(
        env.store, "acquire_parent_lock", lock_gate.wrap(env.store.acquire_parent_lock)
    )
    monkeypatch.setattr(InferenceStore, "create", save_gate.wrap(InferenceStore.create))
    request = Call(
        lambda: env.post(
            f"/api/jobs/{parent}/{route}",
            json={} if route == "resume" else {"n_trials": 1},
        )
    )
    observation = None
    try:
        lock_gate.wait_reached()
        if gone:
            assert (
                env.client.delete(f"/api/jobs/{root}?cascade=true").status_code == 200
            )
        else:
            inference = Call(lambda: infer(env, root))
            save_gate.wait_reached()
            observation = ObservedDelete(monkeypatch, env.store, [root, parent])
            delete = observation.begin(env.client, f"/api/jobs/{root}?cascade=true")
            observation.assert_waiting()
        lock_gate.release.set()
        assert_error(
            request.result(),
            404 if gone else 409,
            "JOB_NOT_FOUND" if gone else "JOB_BEING_DELETED",
        )
        assert env.store.get_locked_child(parent) == "holder"
        assert env.store.get_child_job_ids(parent) == []
    finally:
        lock_gate.release.set()
        save_gate.release.set()
        env.store.release_parent_lock(parent)
        if observation is not None:
            observation.wait.release.set()
    if not gone:
        assert inference.result().status_code == 200
        assert delete.result().status_code == 200
    assert env.store.get_locked_child(parent) is None
    assert env.trainer.tune_calls == 0
    assert_clean(env.store, [root, parent])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_only_ancestor_marked_refuses_child_admission_and_allows_retry(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    root = inference_parent(env, monkeypatch)
    parent = child_parent(env, root, "retune")
    gate = Gate()
    monkeypatch.setattr(InferenceStore, "create", gate.wrap(InferenceStore.create))
    inference = Call(lambda: infer(env, root))
    observation = ObservedDelete(monkeypatch, env.store, [root])
    monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)
    try:
        gate.wait_reached()
        delete = observation.begin(env.client, f"/api/jobs/{root}")
        observation.assert_waiting()
        response = launch(env, f"/api/jobs/{parent}/retune")
        assert_error(response, 409, "JOB_CONFLICT")
        (child,) = env.store.get_child_job_ids(parent)
        assert env.status(child) == "cancelled"
        assert env.trainer.tune_calls == 0
        assert env.store.get_locked_child(parent) is None
        observation.wait.release.set()
        assert_error(delete.result(), 409, "JOB_STOPPING")
    finally:
        gate.release.set()
        observation.wait.release.set()
    assert inference.result().status_code == 200
    response = launch(env, f"/api/jobs/{parent}/retune")
    assert response.status_code == 200, response.text
    join_worker(env.client)
    assert env.status(child) == "cancelled"
    assert_clean(env.store, [root, parent, child, response.json()["job_id"]])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
@pytest.mark.parametrize("route", ["retune", "resume"])
def test_create_child_checks_mark_after_lock_and_retry_after_timeout(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str, route: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    root = inference_parent(env, monkeypatch)
    parent = child_parent(env, root, route)
    save, create = Gate(), Gate()
    monkeypatch.setattr(InferenceStore, "create", save.wrap(InferenceStore.create))
    monkeypatch.setattr(env.store, "create_child", create.wrap(env.store.create_child))
    inference = Call(lambda: infer(env, root))
    observation = ObservedDelete(monkeypatch, env.store, [root, parent])
    monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)

    def relaunch() -> Any:
        return env.post(
            f"/api/jobs/{parent}/{route}",
            json={} if route == "resume" else {"n_trials": 1},
        )

    try:
        save.wait_reached()
        request = Call(relaunch)
        create.wait_reached()
        assert env.store.get_locked_child(parent) == f"pending_{parent}"
        delete = observation.begin(env.client, f"/api/jobs/{root}?cascade=true")
        observation.assert_waiting()
        create.release.set()
        assert_error(request.result(), 409, "JOB_BEING_DELETED")
        assert env.store.get_child_job_ids(parent) == []
        assert env.store.get_locked_child(parent) is None
        checkpoint = env.store.job_dir(parent) / (
            "optuna.db" if route == "resume" else "model.pkl"
        )
        saved_checkpoint = checkpoint.read_bytes()
        checkpoint.unlink()
        try:
            assert_error(relaunch(), 409, "JOB_BEING_DELETED")
        finally:
            checkpoint.write_bytes(saved_checkpoint)
        assert_error(infer(env, root), 409, "JOB_BEING_DELETED")
        observation.wait.release.set()
        assert_error(delete.result(), 409, "JOB_STOPPING")
    finally:
        create.release.set()
        save.release.set()
        observation.wait.release.set()
    assert inference.result().status_code == 200
    assert infer(env, root).status_code == 200
    response = relaunch()
    assert response.status_code == 200, response.text
    assert env.store.get(response.json()["job_id"]) is not None
    join_worker(env.client)
    assert env.store.get_locked_child(parent) is None
    assert_clean(env.store, [root, parent, response.json()["job_id"]])
