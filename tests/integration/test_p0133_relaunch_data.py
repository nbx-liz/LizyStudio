"""P-0133 rows 1 and 2: the request owns the checked frame and path."""

from __future__ import annotations

import pytest

from lizystudio.services.workspace import WorkspaceState
from tests.p0118_support import MODES, Mode
from tests.p0125_support import assert_mismatch, load
from tests.p0126_support import needs_proc
from tests.p0133_support import (
    RELAUNCHES,
    LaunchEnv,
    assert_workspace_data,
    held_call,
    launch,
    launcher_of,
    workspace_of,
)
from tests.p0133_support import launch_env as launch_env
from tests.regression.p0119_harness import CHILD_WAIT, Call, Gate

pytestmark = [pytest.mark.integration, needs_proc]


@pytest.mark.parametrize("route", RELAUNCHES)
@pytest.mark.parametrize("mode", MODES)
def test_data_checked_before_launcher_is_kept(
    env: LaunchEnv, route: str, mode: Mode
) -> None:
    parent = env.parent(route)
    module, name = launcher_of(route)
    gate = Gate(timeout=CHILD_WAIT)
    env.patch.setattr(module, name, gate.wrap(getattr(module, name)))
    with env.app(mode) as client:
        load(client, env.a)
        response = held_call(
            gate, lambda: launch(client, route, parent), lambda: load(client, env.b)
        )
        env.assert_trained_on_a(client, response, mode, env.a)
        assert_workspace_data(client, env.b, env.other)


@pytest.mark.parametrize("route", RELAUNCHES)
@pytest.mark.parametrize(
    ("variant", "mode"),
    [
        ("a", "subprocess"),
        ("b", "subprocess"),
        ("c", "subprocess"),
        ("d", "subprocess"),
        ("d", "thread"),
    ],
)
def test_route_takes_one_view(
    env: LaunchEnv, route: str, variant: str, mode: Mode
) -> None:
    parent = env.parent(route)
    gate = Gate(timeout=CHILD_WAIT)
    original = WorkspaceState.launch_view
    with env.app(mode) as client:
        load(client, env.a)
        ws = workspace_of(client)
        saved = original(ws)
        if variant == "d":
            load(client, env.b)
        calls: list[WorkspaceState] = []

        def view(workspace: WorkspaceState) -> WorkspaceState:
            if workspace is not ws:
                return original(workspace)
            if variant in ("a", "b"):
                gate.hold()
            result = saved if variant == "d" else original(workspace)
            if variant == "c":
                gate.hold()
            calls.append(result)
            return result

        env.patch.setattr(WorkspaceState, "launch_view", view)
        path = env.b if variant in ("b", "d") else env.c
        if variant == "d":
            response = Call(lambda: launch(client, route, parent)).result(CHILD_WAIT)
        else:
            response = held_call(
                gate,
                lambda: launch(client, route, parent),
                lambda: load(client, path),
                message="the route took no view",
            )
        assert calls, "the route took no view"
        assert len(calls) == 1, "the route or launcher took a second view"
        if variant == "b":
            assert_mismatch(response, filename=env.data.name, rows=300, columns=4)
            assert env.paths == []
            assert env.children.all() == []
            assert env.trainings == 0
        else:
            expected = env.c if variant == "a" else env.a
            env.assert_trained_on_a(client, response, mode, expected)
        assert_workspace_data(
            client, path, env.other if variant in ("b", "d") else env.frame
        )
