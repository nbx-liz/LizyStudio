"""P-0143 contents checks at the workspace write and job reservation barriers."""

from __future__ import annotations

import pytest

from lizystudio.api import workspace as ws_api
from lizystudio.services.data import load_dataframe, make_data_ref
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker
from tests.regression.test_reg_0628_refit import load_path, refit, seed_job
from tests.regression.test_reg_0843_workspace_lock import (
    changed,
    hold_slot,
    reserve,
    state,
)
from tests.regression.test_reg_0924_contents import (
    SIX,
    assert_code,
    jobs,
    name,
    other_path,
    send,
    snapshot,
)

__all__ = ["env"]

CONFIG_WRITES = SIX[:4]
LAUNCHES = SIX[4:]
COMMITS = (
    *((kind, "workspace_write") for kind in CONFIG_WRITES),
    *((kind, "launch_write") for kind in LAUNCHES),
)


@pytest.mark.parametrize("event", ["load", "reload", "refit", "reset"])
@pytest.mark.parametrize(
    ("kind", "barrier", "with_body"),
    [
        *((kind, barrier, kind in LAUNCHES) for kind, barrier in COMMITS),
        *((kind, "create_and_reserve", False) for kind in LAUNCHES),
        *((kind, "create_and_reserve", True) for kind in LAUNCHES),
    ],
)
def test_a_request_overtaken_before_its_write_or_reservation(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    barrier: str,
    with_body: bool,
    event: str,
) -> None:
    train = env.tmp_path / "train.csv"
    job = None
    if event == "refit":
        config = changed(env.config, 6)
        config["data"]["path"] = str(train.resolve())
        config.pop("tuning", None)
        job = seed_job(env, config=config)
    before_jobs = jobs(env)
    body = changed(env.config) if with_body else None
    if body is not None:
        body.pop("tuning", None)
    shown = name(env)

    gate = Gate()
    target = env.store if barrier == "create_and_reserve" else ws_api
    monkeypatch.setattr(target, barrier, gate.wrap(getattr(target, barrier)))
    call = Call(lambda: send(env, kind, shown, body))
    try:
        gate.wait_reached()
        if event == "refit":
            assert job is not None
            if kind == "import":
                # The async import is holding the TestClient's event loop.
                env.ws.replace_inputs(job.config, None, env.ws.dataframe, job.data_ref)
            else:
                response = refit(env, job.job_id)
                assert response.status_code == 200, response.text
        elif event == "reset":
            if kind == "import":
                env.ws.reset()
            else:
                env.reset()
        else:
            path = other_path(env) if event == "load" else train
            if kind == "import":
                frame = load_dataframe(str(path))
                ref = make_data_ref(
                    frame,
                    source_type="path",
                    path=str(path.resolve()),
                    filename=path.name,
                )
                env.ws.set_data(frame, ref)
            else:
                load_path(env, path)
        after = state(env)
    finally:
        gate.release.set()

    assert_code(call.result(), 409, "WORKSPACE_REPLACED")
    assert snapshot(env) == (after, before_jobs)
    assert env.store.active_job_id is None
    if barrier == "create_and_reserve" and with_body:
        if event == "refit":
            assert job is not None
            assert env.ws.config == job.config
        elif event == "reset":
            assert env.ws.config == {}
        else:
            assert env.ws.config == body

    if event == "reset":
        load_path(env, train)
        response = send(env, "put", name(env), env.config)
        assert response.status_code == 200, response.text
    response = send(env, kind, name(env), body)
    assert response.status_code == 200, response.text
    if kind in LAUNCHES:
        join_worker(env.client)


@pytest.mark.parametrize("status", ["running", "paused"])
def test_an_existing_holder_has_priority_over_an_old_id(env: Env, status: str) -> None:
    shown = name(env)
    load_path(env, other_path(env))
    _, finish = hold_slot(env, status)
    try:
        before = snapshot(env)
        for kind in CONFIG_WRITES:
            assert_code(send(env, kind, shown), 409, "WORKSPACE_LOCKED")
            assert snapshot(env) == before
        malformed = send(env, "overrides", shown, {"n_trials": "invalid"})
        assert malformed.status_code == 422, malformed.text
        assert snapshot(env) == before

        config = changed(env.config)
        invalid = {**config, "task": "nonsense"}
        current = name(env)
        for kind in LAUNCHES:
            for body in (None, config, invalid):
                assert_code(send(env, kind, shown, body), 409, "JOB_CONFLICT")
                assert snapshot(env) == before
            for matching in (current, None):
                response = send(env, kind, matching, invalid)
                assert response.status_code == 422, response.text
                assert snapshot(env) == before
    finally:
        finish()


@pytest.mark.parametrize("with_header", [False, True])
@pytest.mark.parametrize("take_slot", [False, True])
@pytest.mark.parametrize(("kind", "barrier"), COMMITS)
def test_a_reset_and_a_new_holder_at_commit(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    barrier: str,
    take_slot: bool,
    with_header: bool,
) -> None:
    shown = name(env) if with_header else None
    body = changed(env.config) if kind in LAUNCHES else None
    gate = Gate()
    monkeypatch.setattr(ws_api, barrier, gate.wrap(getattr(ws_api, barrier)))
    call = Call(lambda: send(env, kind, shown, body))
    try:
        gate.wait_reached()
        holder = reserve(env) if take_slot else None
        env.ws.reset()
        after = state(env)
    finally:
        gate.release.set()

    if not with_header:
        code = "WORKSPACE_RESET"
    elif take_slot:
        code = "JOB_CONFLICT" if kind in LAUNCHES else "WORKSPACE_LOCKED"
    else:
        code = "WORKSPACE_REPLACED"
    assert_code(call.result(), 409, code)
    assert state(env) == after
    assert [job["job_id"] for job in jobs(env)] == ([] if holder is None else [holder])
