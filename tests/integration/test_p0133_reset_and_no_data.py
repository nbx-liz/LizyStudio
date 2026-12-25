"""P-0133 rows 5 and 6: resets and launches with missing data."""

from __future__ import annotations

from dataclasses import replace

import pytest

from lizystudio.services import _training_core
from tests.p0118_support import MODES, Mode
from tests.p0125_support import load, store_of
from tests.p0126_support import needs_proc
from tests.p0133_support import (
    NO_DATA,
    NO_PATH,
    LaunchEnv,
    assert_child_free,
    held_call,
    hold_join,
    launch,
    workspace_of,
)
from tests.p0133_support import launch_env as launch_env
from tests.regression.p0119_harness import CHILD_WAIT, Call, Gate, short_reset_wait

pytestmark = [pytest.mark.integration, needs_proc]
ROUTES = ("retune", "resume")


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("order", ["a", "b", "c", "d"])
def test_reset_still_wins(env: LaunchEnv, route: str, mode: Mode, order: str) -> None:
    parent = env.parent(route)
    gate = Gate(timeout=CHILD_WAIT)
    during_join = order in ("a", "c")
    with env.app(mode) as client:
        load(client, env.a)
        store = store_of(client)
        if during_join:
            hold_join(env, route, gate)
        else:
            env.patch.setattr(store, "create_child", gate.wrap(store.create_child))

        def intervene() -> None:
            reset = client.post("/api/workspace/reset")
            assert reset.status_code == 200, reset.text
            if order in ("c", "d"):
                load(client, env.a)

        with short_reset_wait(env.patch, 0.3):
            response = held_call(gate, lambda: launch(client, route, parent), intervene)
        assert response.status_code == (409 if order == "c" else 200), response.text
        child = assert_child_free(client, parent)
        if order != "c":
            assert response.json()["job_id"] == child.job_id
        if during_join:
            assert child.status == "cancelled"
            if order == "c":
                assert response.json()["error"]["code"] == "JOB_CONFLICT"
        else:
            assert (child.status, child.error) == ("failed", NO_DATA)
        assert env.trainings == 0
        assert env.paths == []
        assert env.children.all() == []


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    ("mode", "pathless"),
    [("thread", False), ("subprocess", False), ("subprocess", True)],
)
@pytest.mark.parametrize("late_load", [False, True])
def test_missing_data_at_request_stays_missing(
    env: LaunchEnv, route: str, mode: Mode, pathless: bool, late_load: bool
) -> None:
    parent = env.parent(route)
    with env.app(mode) as client:
        if pathless:
            load(client, env.a)
            ws = workspace_of(client)
            assert ws.data_ref is not None
            ws.set_data(env.frame, replace(ws.data_ref, path=""))
        if late_load:
            store = store_of(client)
            gate = Gate(timeout=CHILD_WAIT)
            env.patch.setattr(store, "create_child", gate.wrap(store.create_child))
            response = held_call(
                gate, lambda: launch(client, route, parent), lambda: load(client, env.a)
            )
        else:
            response = launch(client, route, parent)
        assert response.status_code == 200, response.text
        child = assert_child_free(client, parent)
        assert response.json()["job_id"] == child.job_id
        assert (child.status, child.error) == (
            "failed",
            NO_PATH if pathless else NO_DATA,
        )
        assert env.trainings == 0
        assert env.paths == []
        assert env.children.all() == []
        status = client.get("/api/workspace/status")
        assert status.status_code == 200, status.text
        assert status.json()["current_job_id"] == child.job_id


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("load_before_child", [False, True])
def test_failed_relaunch_cannot_replace_newer_fit(
    env: LaunchEnv, route: str, load_before_child: bool
) -> None:
    parent = env.parent(route)
    gate = Gate(timeout=CHILD_WAIT)
    create_gate = Gate(timeout=CHILD_WAIT)
    with env.app("thread") as client:
        store = store_of(client)
        if load_before_child:
            env.patch.setattr(
                store, "create_child", create_gate.wrap(store.create_child)
            )
        env.patch.setattr(
            _training_core, "emit_effects", gate.wrap(_training_core.emit_effects)
        )
        fit_id: str | None = None
        fit_trainings = 0

        def intervene() -> None:
            nonlocal fit_id, fit_trainings
            assert store.active_job_id is None
            [child_id] = store.get_child_job_ids(parent.job_id)
            child = store.get(child_id)
            assert child is not None
            assert (child.status, child.error) == ("failed", NO_DATA)
            assert env.trainings == 0
            if not load_before_child:
                load(client, env.a)
            response = launch(client, "fit", None)
            env.assert_trained_on_a(client, response, "thread", env.a)
            fit_id = response.json()["job_id"]
            fit_trainings = env.trainings
            status = client.get("/api/workspace/status")
            assert status.status_code == 200, status.text
            assert status.json()["current_job_id"] == fit_id

        actor = Call(lambda: launch(client, route, parent))
        try:
            if load_before_child:
                create_gate.wait_reached()
                Call(lambda: load(client, env.a)).result(CHILD_WAIT)
                create_gate.release.set()
            gate.wait_reached()
            Call(intervene).result(CHILD_WAIT)
        finally:
            create_gate.release.set()
            gate.release.set()
            response = actor.result(CHILD_WAIT)
        assert response.status_code == 200, response.text
        child = assert_child_free(client, parent)
        assert response.json()["job_id"] == child.job_id
        assert (child.status, child.error) == ("failed", NO_DATA)
        assert env.trainings == fit_trainings > 0
        assert env.tunings == 0
        assert env.paths == []
        assert env.children.all() == []
        assert fit_id is not None and fit_id != child.job_id
        status = client.get("/api/workspace/status")
        assert status.status_code == 200, status.text
        assert status.json()["current_job_id"] == fit_id


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("mode", MODES)
def test_missing_data_then_reset_and_reload_during_join(
    env: LaunchEnv, route: str, mode: Mode
) -> None:
    parent = env.parent(route)
    gate = Gate(timeout=CHILD_WAIT)
    hold_join(env, route, gate)
    with env.app(mode) as client, short_reset_wait(env.patch, 0.3):

        def intervene() -> None:
            reset = client.post("/api/workspace/reset")
            assert reset.status_code == 200, reset.text
            load(client, env.a)

        response = held_call(gate, lambda: launch(client, route, parent), intervene)
        assert response.status_code == 200, response.text
        child = assert_child_free(client, parent)
        assert response.json()["job_id"] == child.job_id
        assert child.status == "cancelled"
        assert env.trainings == 0
        assert env.paths == []
        assert env.children.all() == []
