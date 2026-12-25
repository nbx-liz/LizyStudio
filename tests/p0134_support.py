"""Real Tune launches and pause assertions shared by the P-0134 API tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from lizyml.tuning import StudyLineage, read_study_lineage

from lizystudio.services.training import _build_optuna_study_name
from tests.p0118_support import study_url, tune_config
from tests.p0125_support import LIGHT_SPACE, RelaunchEnv, load, store_of
from tests.p0126_support import Children, wait_for
from tests.regression.p0119_harness import Call, Gate, app_parts, join_worker

WAIT = 90.0


def start_tune(client: TestClient) -> str:
    res = client.post(
        "/api/workspace/tune",
        json={"config": tune_config(n_trials=3, space=LIGHT_SPACE)},
    )
    assert res.status_code == 200, res.text
    job_id: str = res.json()["job_id"]
    return job_id


def unpause(client: TestClient, job_id: str) -> str:
    res = client.post(f"/api/jobs/{job_id}/unpause")
    assert res.status_code == 200, res.text
    assert res.json() == {"status": "unpause_started", "job_id": job_id}
    return job_id


def request_pause(client: TestClient, job_id: str) -> None:
    res = client.post(f"/api/jobs/{job_id}/pause")
    assert res.status_code == 200, res.text
    assert res.json() == {"status": "pause_requested"}


def assert_status(client: TestClient, job_id: str, status: str) -> None:
    job = store_of(client).get(job_id)
    assert job is not None
    assert job.status == status, job.error


def lineage_of(client: TestClient, job_id: str) -> StudyLineage:
    store = store_of(client)
    job = store.get(job_id)
    assert job is not None
    assert (store.job_dir(job_id) / "optuna.db").is_file()
    return read_study_lineage(study_url(store, job), _build_optuna_study_name(job_id))


def assert_paused_without_study(
    client: TestClient, job_id: str, trainings: int, *, first: bool
) -> None:
    assert_status(client, job_id, "paused")
    assert trainings == 0
    job_dir = store_of(client).job_dir(job_id)
    assert not (job_dir / "model_meta.json").exists()
    db = job_dir / "optuna.db"
    if first:
        # The lineage reader would create this file.
        assert not db.exists()
    else:
        assert db.is_file()
        assert lineage_of(client, job_id).state == "absent"


def assert_completed(client: TestClient, job_id: str) -> None:
    join_worker(client, timeout=WAIT)
    assert_status(client, job_id, "completed")
    lineage = lineage_of(client, job_id)
    assert lineage.state == "completed"
    (round_record,) = lineage.rounds
    assert (round_record.round, round_record.status) == (1, "completed")
    assert (round_record.n_trials, round_record.n_finished) == (3, 3)


@contextmanager
def child_app(env: RelaunchEnv, children: Children) -> Iterator[TestClient]:
    with env.app("subprocess") as client:
        try:
            load(client, env.data)
            yield client
        finally:
            children.release("startup")
            children.release("train")
            children.kill_all()
            try:
                join_worker(client, timeout=WAIT)
            finally:
                children.kill_all()


def pause_child(
    client: TestClient,
    children: Children,
    job_id: str | None = None,
    *,
    point: str = "startup",
) -> str:
    previous = children.all()
    children.hold(point)
    try:
        job_id = start_tune(client) if job_id is None else unpause(client, job_id)
        child = children.held_at(point)
        assert children.all() == [*previous, child]
        request_pause(client, job_id)
    finally:
        children.release(point)
    join_worker(client, timeout=WAIT)
    assert not child.alive()
    assert_status(client, job_id, "paused")
    return job_id


def pause_thread(
    client: TestClient, patch: pytest.MonkeyPatch, job_id: str | None = None
) -> str:
    ws, _, _ = app_parts(client)
    gate = Gate(timeout=WAIT)
    with patch.context() as scoped:
        scoped.setattr(ws.backend, "tune", gate.wrap(ws.backend.tune))
        try:
            job_id = start_tune(client) if job_id is None else unpause(client, job_id)
            gate.wait_reached()
            request_pause(client, job_id)
        finally:
            gate.release.set()
            join_worker(client, timeout=WAIT)
    assert gate.calls == 1
    return job_id


def disarm(children: Children) -> None:
    (children.dir / "hold").unlink(missing_ok=True)


def finish_child(client: TestClient, children: Children, job_id: str) -> None:
    previous = children.all()
    disarm(children)
    unpause(client, job_id)
    assert_completed(client, job_id)
    new = children.all()
    assert new[:-1] == previous
    assert len(new) == len(previous) + 1
    assert not new[-1].alive()
    assert children.events(new[-1]).count("train") > 0


def pause_child_without_study(
    client: TestClient, children: Children, job_id: str | None = None
) -> str:
    first = job_id is None
    job_id = pause_child(client, children, job_id)
    assert_paused_without_study(
        client, job_id, children.events().count("train"), first=first
    )
    return job_id


def await_route_gate(gate: Gate, call: Call) -> None:
    wait_for(
        lambda: gate.reached.is_set() or call.finished_within(0),
        "unpause to reach the launcher or return",
        timeout=WAIT,
    )
    assert gate.reached.is_set(), call.result().text
