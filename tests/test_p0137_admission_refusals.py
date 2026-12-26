"""P-0137 refusal precedence at the final admission barriers."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from lizystudio.api import jobs as jobs_api
from tests.p0127_support import Launches, prepare, use_subprocess
from tests.p0137_support import ObservedDelete, assert_clean, assert_mark_count
from tests.regression.p0119_harness import Call, Env, Gate, env
from tests.test_p0137_refusals import assert_error, child_parent

__all__ = ["env"]


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_unpause_marked_at_admission(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    record_property: Callable[[str, object], None],
) -> None:
    parent = env.start_paused_tune()
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    launches = Launches(monkeypatch)
    start, check = Gate(), Gate()
    monkeypatch.setattr(
        jobs_api, "start_tune_async", start.wrap(jobs_api.start_tune_async)
    )
    url = f"/api/jobs/{parent}"
    directory = env.store.job_dir(parent)
    files = set(directory.iterdir())
    first = Call(lambda: env.post(f"{url}/unpause"))
    observation = ObservedDelete(monkeypatch, env.store, [parent])
    monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)
    try:
        start.wait_reached()
        # Only the second unpause holds a study writer during Delete.
        monkeypatch.setattr(
            jobs_api, "verify_unpause_study", check.wrap(jobs_api.verify_unpause_study)
        )
        second = Call(lambda: env.post(f"{url}/unpause"))
        check.wait_reached()
        delete = observation.begin(env.client, url)
        observation.assert_waiting()
        assert_mark_count(env.store, parent, 1)
        start.release.set()
        assert_error(first.result(), 409, "JOB_BEING_DELETED")
        assert len(launches.threads) == 0

        observation.wait.release.set()
        assert_error(delete.result(), 409, "JOB_STOPPING")
        assert observation.removals == []
        assert files <= set(directory.iterdir())
        assert env.status(parent) == "paused"
        assert env.store.active_job_id == parent
        assert_mark_count(env.store, parent, 0)
        assert len(launches.threads) == 0
    finally:
        start.release.set()
        check.release.set()
        observation.wait.release.set()
    response = second.result()
    record_property("second_unpause_status", response.status_code)
    if response.status_code != 200:
        assert_error(response, 409, "JOB_CONFLICT")
        response = env.post(f"{url}/unpause")
    assert response.status_code == 200, response.text
    assert response.json()["job_id"] == parent
    launches.join_all()
    assert len(launches.threads) == 1
    assert env.status(parent) == "completed"
    assert_clean(env.store, [parent])


@pytest.mark.parametrize(
    ("place", "route"),
    [
        ("create_child", "retune"),
        ("create_child", "resume"),
        ("acquire_parent_lock", "retune"),
        ("acquire_parent_lock", "resume"),
        ("unpause_admission", "unpause"),
    ],
)
@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_missing_row_precedes_live_delete_mark(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str, place: str, route: str
) -> None:
    held, evict = Gate(), Gate()
    holder = None
    if route == "unpause":
        parent = env.start_paused_tune()
        monkeypatch.setattr(
            jobs_api, "start_tune_async", held.wrap(jobs_api.start_tune_async)
        )
    else:
        root = prepare(env, "retune").split("/")[-2]
        parent = child_parent(env, root, route)
        if place == "acquire_parent_lock":
            holder = "holder"
            assert env.store.acquire_parent_lock(parent, holder)
        monkeypatch.setattr(env.store, place, held.wrap(getattr(env.store, place)))
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    launches = Launches(monkeypatch)
    remaining = {job.job_id for job in env.store.list()} - {parent}
    url = f"/api/jobs/{parent}"
    payload = {"n_trials": 1} if route == "retune" else {}
    request = Call(lambda: env.post(f"{url}/{route}", json=payload))
    try:
        held.wait_reached()
        if place == "create_child":
            assert env.store.get_locked_child(parent) == f"pending_{parent}"
        else:
            assert env.store.get_locked_child(parent) == holder
        monkeypatch.setattr(
            env.store.model_cache,
            "clear_for",
            evict.wrap(env.store.model_cache.clear_for),
        )
        delete = Call(lambda: env.client.delete(url))
        evict.wait_reached()
        assert not env.store.job_dir(parent).exists()
        assert env.store.get(parent) is None
        assert hasattr(env.store._lc, "writers"), "Delete has no writer marks"
        assert_mark_count(env.store, parent, 1)
        held.release.set()
        assert_error(request.result(), 404, "JOB_NOT_FOUND")
        assert_mark_count(env.store, parent, 1)
        assert len(launches.threads) == 0
        assert {job.job_id for job in env.store.list()} == remaining
        assert env.store.get_child_job_ids(parent) == []
        assert env.store.get_locked_child(parent) == holder
    finally:
        held.release.set()
        evict.release.set()
        if holder is not None:
            env.store.release_parent_lock(parent)
    assert delete.result().status_code == 200
    assert env.store.get_locked_child(parent) is None
    assert not env.store.job_dir(parent).exists()
    assert_clean(env.store, [parent])
