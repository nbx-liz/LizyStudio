"""A revoked retune worker writes no checkpoint into a deleted child (P-0125).

The worker compares the data before it copies the parent's checkpoint, so a
Reset and a Delete can run between its start and that copy (DC8). The copy
revalidates the run at the moment it writes.
"""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from lizystudio.api import workspace as workspace_api
from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.services import training_resume, training_retune
from lizystudio.services._job_deletion import admit_delete
from lizystudio.services._job_sinks import ChildOutcomeSink
from lizystudio.services.jobs import Job, JobStore
from tests.lifecycle_seed import admit_running, admitted_sink
from tests.p0125_support import RelaunchEnv, body_of, files_of, finish, load, store_of
from tests.p0137_support import ObservedDelete

pytestmark = pytest.mark.integration

_CHECKPOINT = {"model.pkl", "model_meta.json"}
_WAIT = 60.0


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RelaunchEnv:
    return RelaunchEnv(tmp_path, monkeypatch)


def _left(job_dir: Path) -> set[str]:
    return set(files_of(job_dir)) if job_dir.exists() else set()


def _new_child(store: JobStore, parent: Job) -> Job:
    child, _ = store.create_child(
        backend_name=parent.backend_name,
        config=parent.config,
        data_ref=parent.data_ref,
        job_type="tune",
        parent_job_id=parent.job_id,
    )
    return child


def _run(env: RelaunchEnv, store: JobStore, parent: Job, child: Job, sink: Any) -> Job:
    return training_retune.run_retune(
        parent_job=parent,
        child_job=child,
        job_store=store,
        backend=LizyMLAdapter(),
        dataframe=env.frame,
        n_trials=1,
        expand_boundary=None,
        boundary_threshold=None,
        sink=sink,
    )


@pytest.mark.parametrize("route", ["retune", "resume"])
def test_a_deleted_child_gets_no_checkpoint_and_the_parent_relaunches(
    route: str, env: RelaunchEnv
) -> None:
    """The worker waits at core entry while the child is reset and deleted."""
    parent = env.parent(route)
    url = f"/api/jobs/{parent.job_id}/{route}"
    reached, release, ended = (threading.Event() for _ in range(3))
    module = training_resume if route == "resume" else training_retune
    core = module._run_job_core

    def held(**kwargs: Any) -> Job:
        reached.set()
        assert release.wait(_WAIT)
        try:
            return core(**kwargs)
        finally:
            ended.set()

    env.patch.setattr(module, "_run_job_core", held)
    env.patch.setattr(workspace_api, "_RESET_WAIT_TIMEOUT", 0.2)
    with env.app("thread") as client:
        load(client, env.data)
        store = store_of(client)
        child = client.post(url, json=body_of(route)).json()["job_id"]
        assert reached.wait(_WAIT)
        assert client.post("/api/workspace/reset").status_code == 200
        observation = ObservedDelete(env.patch, store, [child])
        try:
            delete = observation.begin(client, f"/api/jobs/{child}")
            observation.assert_waiting()
        finally:
            release.set()
            observation.wait.release.set()
        assert delete.result().status_code == 200
        assert not store.job_dir(child).exists()
        assert ended.wait(_WAIT)

        assert not _CHECKPOINT & _left(store.job_dir(child))
        assert (env.trainings, env.tunings) == (0, 0)
        assert store.get(child) is None

        load(client, env.data)
        done = finish(client, client.post(url, json=body_of(route)))
        assert done["status"] == "completed", done["error"]
        assert not _CHECKPOINT & _left(store.job_dir(child))


def test_a_revocation_waits_for_the_copy_that_is_running(env: RelaunchEnv) -> None:
    """The check and the copy are one step: Reset cannot end the run between."""
    parent = env.parent("retune")
    store = JobStore(env.jobs_dir)
    child = _new_child(store, parent)
    copying, release = threading.Event(), threading.Event()
    copy2 = shutil.copy2

    def held_copy(*args: Any, **kwargs: Any) -> Any:
        copying.set()
        assert release.wait(_WAIT)
        return copy2(*args, **kwargs)

    env.patch.setattr(shutil, "copy2", held_copy)
    sink = admitted_sink(store, child)
    worker = threading.Thread(target=_run, args=(env, store, parent, child, sink))
    revoke = threading.Thread(target=store.force_release, args=(child.job_id,))
    worker.start()
    assert copying.wait(_WAIT)
    revoke.start()
    revoke.join(0.3)
    assert revoke.is_alive()
    release.set()
    revoke.join(_WAIT)
    worker.join(_WAIT)
    assert not (revoke.is_alive() or worker.is_alive())
    ended = store.get(child.job_id)
    assert ended is not None and ended.status == "cancelled"


def test_a_child_marked_for_a_cascade_delete_copies_nothing(env: RelaunchEnv) -> None:
    """Delete of the parent flags a live child, whose token it leaves alone."""
    parent = env.parent("retune")
    store = JobStore(env.jobs_dir)
    child = _new_child(store, parent)
    sink = admitted_sink(store, child)
    token = sink.token
    assert token is not None and store.start(token)
    marked: list[str] = []
    try:
        admit_delete(store._lc, parent.job_id, cascade=True, marked=marked, effects=[])
        done = _run(env, store, parent, child, sink)
    finally:
        store.finish_writer(token)
        with store.lifecycle_lock:
            store._lc.writers.unmark(marked)

    assert done.status == "cancelled"
    assert not _CHECKPOINT & _left(store.job_dir(child.job_id))


@pytest.mark.parametrize("how", ["cancelled", "deleted"])
def test_a_child_process_copies_nothing_once_its_job_was_ended(
    how: str, env: RelaunchEnv
) -> None:
    """The child has no run token: the CANCEL file and the job itself tell it.

    A second store stands for the child process: it shares only the files.
    """
    parent = env.parent("retune")
    server = JobStore(env.jobs_dir)
    child = _new_child(server, parent)
    token = admit_running(server, child)
    if how == "cancelled":
        assert server.cancel(child.job_id).accepted
    else:
        server.force_release(child.job_id)
        assert server.delete(child.job_id) == [child.job_id]

    process = JobStore(env.jobs_dir)
    _run(env, process, parent, child, ChildOutcomeSink(process, token.run_gen))

    assert not _CHECKPOINT & _left(server.job_dir(child.job_id))
