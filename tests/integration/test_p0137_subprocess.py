"""The real training child and parent supervisor must both finish writing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lizystudio.api import jobs as jobs_api
from lizystudio.services import subprocess_runner
from tests.lifecycle_seed import seed_status
from tests.p0125_support import RelaunchEnv, finish, load, store_of
from tests.p0126_support import needs_proc
from tests.p0137_support import (
    ObservedDelete,
    assert_clean,
    assert_mark_count,
    children_with_extra_holds,
)
from tests.regression.p0119_harness import Gate, app_parts, join_worker, metric

pytestmark = [pytest.mark.integration, needs_proc]


@pytest.mark.parametrize(
    ("depth", "point"),
    [
        (1, "train"),
        (2, "train"),
        (1, "outcome-before"),
        (1, "outcome-after"),
        (1, "server-results"),
        (1, "server-log"),
    ],
)
def test_cascade_waits_for_subprocess_writers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, depth: int, point: str
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    root = env.parent("retune").job_id
    parent = root
    with env.app("subprocess") as client:
        load(client, env.data)
        store = store_of(client)
        if depth == 2:
            parent = finish(
                client, client.post(f"/api/jobs/{root}/retune", json={"n_trials": 1})
            )["job_id"]
            join_worker(client, timeout=60)
        child_hold = children_with_extra_holds(tmp_path, monkeypatch)
        gate = Gate(timeout=60)
        if point == "server-results":
            original = store.write_results

            def write_results(job: Any, token: Any) -> bool:
                if job.tune_result is not None:
                    gate.hold()
                return original(job, token)

            monkeypatch.setattr(store, "write_results", write_results)
        elif point == "server-log":
            monkeypatch.setattr(
                subprocess_runner,
                "_truncate_log_if_needed",
                gate.wrap(subprocess_runner._truncate_log_if_needed),
            )
        else:
            child_hold.hold(point, stubborn=True)
        response = client.post(f"/api/jobs/{parent}/retune", json={"n_trials": 1})
        assert response.status_code == 200, response.text
        child = response.json()["job_id"]
        ids = list(dict.fromkeys([root, parent, child]))
        observation = ObservedDelete(monkeypatch, store, ids)
        try:
            if point.startswith("server-"):
                gate.wait_reached()
            else:
                child_hold.held_at(point)
            delete = observation.begin(client, f"/api/jobs/{root}?cascade=true")
            observation.assert_waiting()
            assert store.path_for(child, "cancel_flag").is_file()
        finally:
            child_hold.release(point)
            gate.release.set()
            observation.wait.release.set()
            try:
                join_worker(client, timeout=60)
            finally:
                child_hold.kill_all()
        response = delete.result()
        assert response.status_code == 200, response.text
        assert set(response.json()["removed_job_ids"]) == set(ids)
        assert all(not store.job_dir(j).exists() for j in ids)
        assert all(client.get(f"/api/jobs/{j}").status_code == 404 for j in ids)
        assert_clean(store, ids)


@pytest.mark.parametrize("failure", ["timeout", "wait-exception"])
def test_subprocess_delete_failure_preserves_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    import sys

    env = RelaunchEnv(tmp_path, monkeypatch)
    root = env.parent("retune").job_id
    with env.app("subprocess") as client:
        load(client, env.data)
        store = store_of(client)
        children = children_with_extra_holds(tmp_path, monkeypatch)
        children.hold("train", stubborn=True)
        response = client.post(f"/api/jobs/{root}/retune", json={"n_trials": 1})
        assert response.status_code == 200, response.text
        child = response.json()["job_id"]
        observation = ObservedDelete(monkeypatch, store, [root, child])
        monkeypatch.setattr(jobs_api, "_DELETE_WAIT_TIMEOUT", 0.1, raising=False)
        if failure == "wait-exception":
            deletion = sys.modules.get("lizystudio.services._job_deletion")
            if deletion is not None:
                sleep = deletion.sleep

                def fail_sleep(seconds: float) -> None:
                    sleep(seconds)
                    raise RuntimeError("wait failed")

                monkeypatch.setattr(deletion, "sleep", fail_sleep)
        try:
            children.held_at("train")
            before = [set(store.job_dir(j).iterdir()) for j in [root, child]]
            delete = observation.begin(client, f"/api/jobs/{root}?cascade=true")
            observation.assert_waiting()
            observation.wait.release.set()
            if failure == "timeout":
                response = delete.result()
                assert response.status_code == 409, response.text
                assert response.json()["error"]["code"] == "JOB_STOPPING"
            else:
                with pytest.raises(RuntimeError, match="wait failed"):
                    delete.result()
            assert observation.removals == []
            for job_id in [root, child]:
                assert_mark_count(store, job_id, 0)
            assert all(
                files <= set(store.job_dir(j).iterdir())
                for j, files in zip([root, child], before, strict=True)
            )
        finally:
            children.release("train")
            observation.wait.release.set()
            try:
                join_worker(client, timeout=60)
            finally:
                children.kill_all()
        assert store.get(child).status == "cancelled"
        assert client.delete(f"/api/jobs/{root}?cascade=true").status_code == 200
        assert_clean(store, [root, child])


def test_subprocess_cancel_not_persisted_preserves_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    env = RelaunchEnv(tmp_path, monkeypatch)
    parent = env.parent("retune")
    root = parent.job_id
    with env.app("subprocess") as client:
        load(client, env.data)
        store = store_of(client)
        children = children_with_extra_holds(tmp_path, monkeypatch)
        children.hold("train", stubborn=True)
        response = client.post(f"/api/jobs/{root}/retune", json={"n_trials": 1})
        assert response.status_code == 200, response.text
        child = response.json()["job_id"]
        pending = store.create(
            backend_name=parent.backend_name,
            config=parent.config,
            data_ref=parent.data_ref,
            job_type="tune",
            parent_job_id=root,
        ).job_id
        seed_status(store, pending, "pending")
        observation = ObservedDelete(monkeypatch, store, [root, child, pending])
        before = metric(client, "tune", "cancelled")
        _, _, broadcaster = app_parts(client)
        frames: list[str] = []
        send_error = broadcaster.send_error

        def record_error(job_id: str, message: str, **kwargs: Any) -> None:
            if job_id == pending:
                frames.append(str(kwargs.get("code")))
            send_error(job_id, message, **kwargs)

        monkeypatch.setattr(broadcaster, "send_error", record_error)
        replace, iterdir = os.replace, Path.iterdir

        def ordered(path: Path) -> Any:
            entries = iterdir(path)
            if path == store.jobs_dir:
                return iter(sorted(entries, key=lambda entry: entry.name == pending))
            return entries

        def reject_cancel(source: Any, dest: Any, *args: Any, **kwargs: Any) -> None:
            if Path(dest) == store.path_for(child, "cancel_flag"):
                raise OSError("cannot write CANCEL")
            replace(source, dest, *args, **kwargs)

        try:
            children.held_at("train")
            with monkeypatch.context() as patch:
                patch.setattr(Path, "iterdir", ordered)
                patch.setattr(os, "replace", reject_cancel)
                response = client.delete(f"/api/jobs/{root}?cascade=true")
            assert response.status_code == 500, response.text
            assert response.json()["error"]["code"] == "CANCEL_NOT_PERSISTED"
            assert observation.removals == []
            for job_id in [root, child, pending]:
                assert_mark_count(store, job_id, 0)
            assert not store.is_cancel_requested(child)
            assert store.get(pending).status == "cancelled"
            assert metric(client, "tune", "cancelled") == before + 1
            assert frames == ["JOB_CANCELLED"]
        finally:
            children.release("train")
            observation.wait.release.set()
            try:
                join_worker(client, timeout=60)
            finally:
                children.kill_all()
        assert client.delete(f"/api/jobs/{root}?cascade=true").status_code == 200
        assert frames == ["JOB_CANCELLED"]
        assert_clean(store, [root, child, pending])
