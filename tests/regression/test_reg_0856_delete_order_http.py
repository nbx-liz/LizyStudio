"""P-0132: HTTP cancel/delete and reader/delete interleavings."""

from __future__ import annotations

from typing import Any

import pytest

from lizystudio.services._job_metadata import write_job_json
from tests.lifecycle_seed import admit_running, seed_status
from tests.regression.p0119_harness import Call, Env, env
from tests.regression.p0132_harness import (
    RecordingLock,
    Removal,
    ThreadGate,
    assert_gone,
    data_ref,
    hold_flag_replace,
    hold_read,
)

__all__ = ["env"]
pytestmark = pytest.mark.integration


def create_job(env: Env, parent_id: str | None = None) -> str:
    job, _ = env.store.create_child(
        backend_name="lizyml",
        config={},
        data_ref=data_ref(),
        job_type="tune",
        parent_job_id=parent_id,
    )
    return job.job_id


def assert_error(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


def test_cancel_first_then_cascade(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Row 1: the cancel of a live child finishes before its removal."""
    store = env.store
    parent = create_job(env)
    seed_status(store, parent, "completed")
    child = create_job(env, parent)
    job = store.get(child)
    assert job is not None
    token = admit_running(store, job)
    parent_dir = store.job_dir(parent)
    directory = store.job_dir(child)
    files = set(directory.iterdir())
    lock = RecordingLock(store, monkeypatch)
    removal = Removal(monkeypatch, directory, lock)
    cache = ThreadGate()
    original_clear = store.model_cache.clear_for
    parent_model = str(store.path_for(parent, "model"))

    def clear_for(path: str) -> None:
        if path == parent_model:
            cache.hold()
        original_clear(path)

    monkeypatch.setattr(store.model_cache, "clear_for", clear_for)
    flag = hold_flag_replace(monkeypatch, directory / "CANCEL")
    delete = Call(lambda: env.client.delete(f"/api/jobs/{parent}?cascade=true"))
    cancel = None
    try:
        cache.wait_reached()
        assert not parent_dir.exists()
        assert lock.owner is None, "model cache eviction holds the lifecycle lock"
        attempt = lock.watch(cache.thread)
        cancel = Call(lambda: env.post(f"/api/jobs/{child}/cancel"))
        flag.wait_reached()
        cache.release.set()
        lock.assert_waiting(attempt, actor="delete")
        assert lock.owner is not None and lock.owner.thread is flag.thread
        assert files <= set(directory.iterdir())
        assert removal.meta.is_file()
        flag.release.set()
        assert cancel.result().status_code == 200
        removal.gate.wait_reached()
        removal.gate.release.set()
        response = delete.result()
        assert response.status_code == 200, response.text
        assert response.json()["removed_job_ids"] == [parent, child]
        assert attempt.got.is_set() and attempt.released.is_set()
        removal.assert_ordered()
        assert_gone(store, parent_dir, directory)
    finally:
        cache.release.set()
        flag.release.set()
        removal.gate.release.set()
        assert delete.finished_within(10)
        if cancel is not None:
            assert cancel.finished_within(10)
        assert store.abandon(token)


def test_cancel_during_cascade(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Row 2: an earlier route read cannot authorize a cancel during removal."""
    store = env.store
    parent = create_job(env)
    seed_status(store, parent, "completed")
    child = create_job(env, parent)
    job = store.get(child)
    assert job is not None
    token = admit_running(store, job)
    parent_dir = store.job_dir(parent)
    directory = store.job_dir(child)
    lock = RecordingLock(store, monkeypatch)
    removal = Removal(monkeypatch, directory, lock)
    before_cancel = ThreadGate()
    monkeypatch.setattr(store, "cancel", before_cancel.wrap(store.cancel))
    earlier = Call(lambda: env.post(f"/api/jobs/{child}/cancel"))
    delete = None
    fresh = None
    try:
        before_cancel.wait_reached()
        attempt = lock.watch(before_cancel.thread)
        delete = Call(lambda: env.client.delete(f"/api/jobs/{parent}?cascade=true"))
        removal.gate.wait_reached()
        before_cancel.release.set()
        lock.assert_waiting(attempt, actor="cancel")
        assert lock.owner is not None and lock.owner.thread is removal.gate.thread
        assert directory.is_dir()
        fresh = Call(lambda: env.post(f"/api/jobs/{child}/cancel"))
        assert_error(fresh.result(timeout=3), 404, "JOB_NOT_FOUND")
        removal.gate.release.set()
        assert_error(earlier.result(), 400, "JOB_NOT_RUNNING")
        response = delete.result()
        assert response.status_code == 200, response.text
        assert response.json()["removed_job_ids"] == [parent, child]
        assert attempt.got.is_set() and attempt.released.is_set()
        removal.assert_ordered()
        assert_gone(store, parent_dir, directory)
    finally:
        before_cancel.release.set()
        removal.gate.release.set()
        assert earlier.finished_within(10)
        for call in (delete, fresh):
            if call is not None:
                assert call.finished_within(10)
        assert store.abandon(token)


@pytest.mark.parametrize("artifact", ["meta", "fit_result", "tune_result"])
def test_get_loses_row(
    env: Env, monkeypatch: pytest.MonkeyPatch, artifact: str
) -> None:
    """Row 5 (a-c): the real GET was opening a file that delete removes."""
    store = env.store
    job_id = create_job(env)
    directory = store.job_dir(job_id)
    path = store.path_for(job_id, artifact)
    if artifact == "fit_result":
        write_job_json(path, {"metrics": {}, "fold_count": 2, "params": []})
    elif artifact == "tune_result":
        write_job_json(
            path,
            {
                "best_params": {},
                "best_score": 0.5,
                "trials": [],
                "metric_name": "auc",
                "direction": "maximize",
            },
        )
    gate = hold_read(monkeypatch, path)
    reader = Call(lambda: env.client.get(f"/api/jobs/{job_id}"))
    gate.wait_reached()
    delete = Call(lambda: env.client.delete(f"/api/jobs/{job_id}"))
    try:
        response = delete.result()
        assert response.status_code == 200, response.text
        assert_gone(store, directory)
    finally:
        gate.release.set()
    assert_error(reader.result(), 404, "JOB_NOT_FOUND")


def test_cancel_loses_meta_during_removal(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row 5(d): a reader sees a missing row while the directory still exists."""
    store = env.store
    job_id = create_job(env)
    directory = store.job_dir(job_id)
    lock = RecordingLock(store, monkeypatch)
    removal = Removal(monkeypatch, directory, lock)
    read = hold_read(monkeypatch, directory / "meta.json")
    cancel = Call(lambda: env.post(f"/api/jobs/{job_id}/cancel"))
    read.wait_reached()
    delete = Call(lambda: env.client.delete(f"/api/jobs/{job_id}"))
    try:
        removal.gate.wait_reached()
        assert directory.is_dir()
        read.release.set()
        assert_error(cancel.result(timeout=3), 404, "JOB_NOT_FOUND")
    finally:
        read.release.set()
        removal.gate.release.set()
    response = delete.result()
    assert response.status_code == 200, response.text
    assert_gone(store, directory)
