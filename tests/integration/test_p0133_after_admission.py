"""P-0133 rows 3, 4 and 7: admission and the last data check."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from tests.p0118_support import MODES, Mode
from tests.p0125_support import finish, load, store_of
from tests.p0126_support import needs_proc
from tests.p0133_support import (
    LAUNCHES,
    RELAUNCHES,
    LaunchEnv,
    assert_child_free,
    assert_workspace_data,
    held_call,
    hold_join,
    launch,
    launcher_of,
    load_other,
    workspace_of,
)
from tests.p0133_support import launch_env as launch_env
from tests.regression.p0119_harness import CHILD_WAIT, Call, Gate, join_worker

pytestmark = [pytest.mark.integration, needs_proc]


@pytest.mark.parametrize("route", LAUNCHES)
@pytest.mark.parametrize("mode", MODES)
def test_data_is_owned_after_admission(env: LaunchEnv, route: str, mode: Mode) -> None:
    parent = env.parent(route) if route in RELAUNCHES else None
    module, name = launcher_of(route)
    real: Callable[..., str] = getattr(module, name)
    gate = Gate(timeout=CHILD_WAIT)
    seen: list[Any] = []

    def wrapped(**kwargs: Any) -> str:
        seen.append(kwargs.get("data"))
        if parent is None:
            gate.hold()
        return real(**kwargs)

    env.patch.setattr(module, name, wrapped)
    if parent is not None:
        hold_join(env, route, gate)
    with env.app(mode) as client:
        load(client, env.a)
        frame = workspace_of(client).dataframe

        def intervene() -> None:
            rejection = client.post(
                "/api/workspace/data/path", json={"path": str(env.b)}
            )
            assert rejection.status_code == 409, rejection.text
            assert rejection.json()["code"] == "WORKSPACE_LOCKED"
            load_other(env, client)

        response = held_call(gate, lambda: launch(client, route, parent), intervene)
        done = finish(client, response)
        [data] = seen
        assert data is not None and done["status"] == "completed", (
            f"checked data supplied={data is not None}, "
            f"status={done['status']}, error={done['error']}"
        )
        assert data.path == str(env.a)
        assert data.dataframe is frame
        env.assert_trained_on_a(client, response, mode, env.a)
        assert_workspace_data(client, env.b, env.other)


def test_unpause_uses_the_loaded_path_when_the_stored_one_is_gone(
    env: LaunchEnv,
) -> None:
    parent = env.parent("unpause")
    env.data.unlink()
    with env.app("subprocess") as client:
        load(client, env.a)
        env.children.hold("startup")
        actor = Call(lambda: launch(client, "unpause", parent))
        try:
            child = env.children.held_at("startup")
        finally:
            env.children.release("startup")
            response = actor.result(CHILD_WAIT)
        env.assert_trained_on_a(client, response, "subprocess", env.a)
        child.seconds_to_end(CHILD_WAIT)


@pytest.mark.parametrize("route", RELAUNCHES)
@pytest.mark.parametrize("mode", MODES)
def test_worker_still_checks_the_data_it_gets(
    env: LaunchEnv, route: str, mode: Mode
) -> None:
    parent = env.parent(route)
    module, name = launcher_of(route)
    real: Callable[..., str] = getattr(module, name)

    def wrapped(**kwargs: Any) -> str:
        if mode == "thread" and route == "unpause":
            kwargs["dataframe"] = env.other
        elif mode == "thread":
            kwargs["data"] = replace(kwargs["data"], dataframe=env.other)
        else:
            kwargs["data"] = replace(kwargs["data"], path=str(env.b))
        return real(**kwargs)

    env.patch.setattr(module, name, wrapped)
    with env.app(mode) as client:
        load(client, env.a)
        done = finish(client, launch(client, route, parent))
        join_worker(client, CHILD_WAIT)
        assert done["status"] == "failed"
        assert done["error"].startswith("DATA_MISMATCH: "), done["error"]
        assert env.trainings == 0
        assert env.tunings == 0
        assert env.paths == ([str(env.b)] if mode == "subprocess" else [])
        assert len(env.children.all()) == (1 if mode == "subprocess" else 0)
        assert_workspace_data(client, env.a, env.frame)
        if route != "unpause":
            child = assert_child_free(client, parent)
            directory = store_of(client).job_dir(child.job_id)
            assert not (directory / "model.pkl").exists()
            assert not (directory / "model_meta.json").exists()
