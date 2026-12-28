"""P-0139: force the readers and writers across the publication boundaries."""

from __future__ import annotations

import copy
import dataclasses
import threading
from contextlib import contextmanager
from typing import Any

import anyio.to_thread
import pandas as pd
import pytest
import yaml
from fastapi import Request

from lizystudio.api import workspace as ws_api
from lizystudio.services.workspace import WorkspaceState
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker
from tests.regression.test_reg_0799_one_tune_store import (
    URL,
    job_config,
    put,
    stored_pair,
    upload,
    view,
)
from tests.regression.test_reg_0843_workspace_lock import multipart, send_in_two_parts

__all__ = ["env"]
pytestmark = pytest.mark.integration

OLD = {"optuna": {"params": {"n_trials": 7}}, "re_tune": {"n_rounds": 2}}
NEW = {"optuna": {"params": {"n_trials": 11}}, "re_tune": {"n_rounds": 3}}


def write_config(env: Env, route: str, body: dict) -> Any:
    if route == "put":
        return env.client.put(f"{URL}/config", json=body)
    if route == "patch":
        ops = [
            {"op": "set", "path": "training.seed", "value": body["training"]["seed"]}
        ]
        if "tuning" in body:
            ops.append({"op": "set", "path": "tuning", "value": body["tuning"]})
        return env.client.patch(f"{URL}/config", json={"ops": ops})
    if route == "upload":
        return env.client.post(
            f"{URL}/config/upload",
            files={"file": ("config.yaml", yaml.safe_dump(body).encode())},
        )
    return env.post(f"{URL}/{route}", json={"config": body})


@pytest.mark.parametrize("route", ["put", "patch", "upload", "fit", "tune"])
def test_every_route_publishes_pair_under_one_lock(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    old = copy.deepcopy(env.config)
    old["training"]["seed"] = 7
    old["tuning"] = OLD
    new = copy.deepcopy(old)
    new["training"]["seed"] = 11
    new["tuning"] = NEW

    def write(body: dict) -> None:
        response = write_config(env, route, body)
        assert response.status_code == 200, response.text
        join_worker(env.client)

    write(old)
    old_pair = stored_pair(env)
    write(new)
    new_pair = stored_pair(env)
    assert old_pair[0] != new_pair[0]
    assert old_pair[1] != new_pair[1]
    write(old)
    assert stored_pair(env) == old_pair
    assignments = []
    released_pairs = []

    class ObserveState(WorkspaceState):
        def __setattr__(self, name: str, value: Any) -> None:
            if self is env.ws and name in ("config", "tuning_overrides"):
                assignments.append((name, observed_lock.owner == threading.get_ident()))
            super().__setattr__(name, value)

    class ObserveLock:
        def __init__(self) -> None:
            self.lock = threading.Lock()
            self.owner: int | None = None

        def __enter__(self) -> None:
            self.lock.acquire()
            self.owner = threading.get_ident()

        def __exit__(self, *_args: Any) -> None:
            # Capture immediately before unlocking, while no competing
            # writer can alter the pair visible at this release.
            released_pairs.append(stored_pair(env))
            self.owner = None
            self.lock.release()

    observed_lock = ObserveLock()
    monkeypatch.setattr(env.ws, "__class__", ObserveState)
    monkeypatch.setattr(env.ws, "_lock", observed_lock)
    write(new)
    assert assignments
    assert all(owned for _, owned in assignments), assignments
    for pair in released_pairs:
        assert pair in (old_pair, new_pair), "mixed pair at lock release"
    assert new_pair in released_pairs
    assert stored_pair(env) == new_pair
    assert sorted(name for name, _ in assignments) == ["config", "tuning_overrides"]


@pytest.mark.parametrize("before_capture", [False, True])
def test_snapshot_uses_one_capture(
    env: Env, monkeypatch: pytest.MonkeyPatch, before_capture: bool
) -> None:
    old = {**env.config, "tuning": {**OLD, "evaluation": {"metrics": ["auc"]}}}
    new = env.client.get(f"{URL}/config/defaults?task=regression&target=target").json()
    new["evaluation"] = {"metrics": ["mae"]}
    new["tuning"] = {**NEW, "evaluation": {"metrics": ["mae"]}}

    def publish(body: dict) -> dict:
        response = write_config(env, "put", body)
        assert response.status_code == 200, response.text
        return env.client.get(f"{URL}/config/tuning-snapshot").json()

    expected_old = publish(old)
    expected_new = publish(new)
    assert expected_old != expected_new
    assert publish(old) == expected_old
    gate = Gate()
    original = env.ws.launch_view

    def capture() -> WorkspaceState:
        if before_capture:
            gate.hold()
        result = original()
        if not before_capture:
            gate.hold()
        return result

    monkeypatch.setattr(env.ws, "launch_view", capture)
    call = Call(lambda: env.client.get(f"{URL}/config/tuning-snapshot"))
    gate.wait_reached()
    assert publish(new) == expected_new
    gate.release.set()
    response = call.result()
    assert response.status_code == 200, response.text
    assert response.json() == (expected_new if before_capture else expected_old)


@pytest.mark.parametrize(
    ("route", "competing"),
    [
        (route, competing)
        for route in ("put", "fit", "tune")
        for competing in ("overrides", "retune", "direction")
    ]
    + [("upload", "direction"), ("patch", "retune")],
)
def test_absorption_uses_state_inside_write_section(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str, competing: str
) -> None:
    put(env, OLD)
    body = copy.deepcopy(env.config)
    body.pop("tuning", None)
    body["training"]["seed"] = 11
    if competing == "direction":
        response = env.client.put(
            f"{URL}/config/tuning-overrides",
            json={"n_trials": 7, "direction": "maximize"},
        )
        assert response.status_code == 200, response.text
        body["tuning"] = {
            "optuna": {"params": {"n_trials": 11, "direction": "maximize"}},
            "re_tune": NEW["re_tune"],
        }

    section = "launch_write" if route in ("fit", "tune") else "workspace_write"
    gate = Gate()
    monkeypatch.setattr(ws_api, section, gate.wrap(getattr(ws_api, section)))
    call = Call(lambda: write_config(env, route, body))
    gate.wait_reached()
    if competing == "retune":
        response = write_config(env, "put", {**env.config, "tuning": NEW})
        assert response.status_code == 200, response.text
        assert response.json()["config"]["tuning"] == NEW
    elif route == "upload":
        # Upload runs on the event loop. A direct call lets the competing
        # writer enter its section while that loop is held.
        ws_api.config_tuning_overrides_update(
            ws_api.TuningOverrides(n_trials=13),
            env.ws,
            env.store,
            env.ws.current_epoch(),
        )
        assert stored_pair(env)[1] == {"n_trials": 13}
    else:
        response = env.client.put(
            f"{URL}/config/tuning-overrides", json={"n_trials": 13}
        )
        assert response.status_code == 200, response.text
        assert stored_pair(env)[1] == {"n_trials": 13}
    gate.release.set()
    response = call.result()
    assert response.status_code == 200, response.text
    join_worker(env.client)
    expected_tuning = OLD if competing == "overrides" else NEW
    expected_trials = 13 if competing == "overrides" else 11
    assert stored_pair(env) == (
        {
            **env.config,
            "training": body["training"],
            "tuning": {"re_tune": expected_tuning["re_tune"]},
        },
        {"n_trials": expected_trials},
    )


@pytest.mark.parametrize("route", ["fit", "tune"])
@pytest.mark.parametrize("with_body", [False, True])
def test_launch_job_uses_captured_inputs(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str, with_body: bool
) -> None:
    old = copy.deepcopy(env.config)
    old["training"]["seed"] = 7
    old["tuning"] = OLD
    assert write_config(env, "put", old).status_code == 200
    old_pair = stored_pair(env)
    kwargs = {"json": {"config": old}} if with_body else {}
    expected_job = job_config(env, route, **kwargs)
    captured = Gate()
    reserve_slot = Gate()
    original = env.ws.launch_view

    def capture() -> WorkspaceState:
        result = original()
        captured.hold()
        return result

    original_write = ws_api.launch_write

    @contextmanager
    def capture_after_write(*args: Any, **kwargs: Any):
        with original_write(*args, **kwargs):
            yield
        captured.hold()

    if with_body:
        monkeypatch.setattr(ws_api, "launch_write", capture_after_write)
    else:
        monkeypatch.setattr(env.ws, "launch_view", capture)
    monkeypatch.setattr(
        env.store, "create_and_reserve", reserve_slot.wrap(env.store.create_and_reserve)
    )
    answered = threading.Event()

    def launch() -> Any:
        try:
            return env.post(f"{URL}/{route}", **kwargs)
        finally:
            # Wake the test if validation refuses the request before reservation.
            answered.set()
            reserve_slot.reached.set()

    call = Call(launch)
    captured.wait_reached()
    response = env.client.patch(
        f"{URL}/config",
        json={
            "ops": [
                {"op": "set", "path": "training.seed", "value": 11},
                {"op": "set", "path": "tuning", "value": NEW},
                {"op": "set", "path": "split.n_splits", "value": "many"},
            ]
        },
    )
    assert response.status_code == 200, response.text
    assert stored_pair(env) != old_pair
    captured.release.set()
    reserve_slot.wait_reached()
    if answered.is_set():
        response = call.result()
        assert response.status_code == 200, response.text
        pytest.fail("launch returned without reserving a job")
    assert write_config(env, "put", old).status_code == 200
    assert stored_pair(env) == old_pair
    reserve_slot.release.set()
    response = call.result()
    assert response.status_code == 200, response.text
    job = env.store.get(response.json()["job_id"])
    assert job is not None
    assert job.config == expected_job
    join_worker(env.client)


@pytest.mark.parametrize("reader", ["get", "download", "validate", "snapshot", "tune"])
def test_split_publication(
    env: Env, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    regression = env.client.get(
        f"{URL}/config/defaults?task=regression&target=target"
    ).json()
    regression["training"]["seed"] = 11
    regression["split"]["n_splits"] = 4
    # The task changes catalog metrics, so snapshot can detect a torn pair.
    candidate = {**regression, "tuning": NEW}
    response = env.client.put(f"{URL}/config", json=candidate)
    assert response.status_code == 200, response.text
    expected = view(env)
    expected_snapshot = env.client.get(f"{URL}/config/tuning-snapshot").json()
    expected_job = job_config(env) if reader == "tune" else None
    old = copy.deepcopy(env.config)
    old["training"]["seed"] = 7
    old["split"]["n_splits"] = 3
    response = env.client.put(f"{URL}/config", json={**old, "tuning": OLD})
    assert response.status_code == 200, response.text
    arrival = Gate()
    assignment = Gate()
    unlocked = Gate()
    capture_attempted = threading.Event()
    reader_progress = threading.Event()
    writer: int | None = None
    assignment_owner: int | None = None

    class ObserveState(WorkspaceState):
        def __setattr__(self, name: str, value: Any) -> None:
            nonlocal writer, assignment_owner
            super().__setattr__(name, value)
            if name in ("config", "tuning_overrides") and writer is None:
                writer = threading.get_ident()
                assignment_owner = observed_lock.owner
                assignment.hold()

    class ObserveLock:
        def __init__(self) -> None:
            self.lock = threading.Lock()
            self.owner: int | None = None

        def __enter__(self) -> None:
            # Signal before acquisition: the reader really reached the lock,
            # even when the writer still holds it. Arrival has already
            # passed current_epoch(), so this is the route's own capture.
            if writer is not None and threading.get_ident() != writer:
                capture_attempted.set()
                reader_progress.set()
            self.lock.acquire()
            self.owner = threading.get_ident()

        def __exit__(self, *_args: Any) -> None:
            self.owner = None
            self.lock.release()
            if writer == threading.get_ident() and assignment.reached.is_set():
                unlocked.hold()

    observed_lock = ObserveLock()
    monkeypatch.setattr(env.ws, "__class__", ObserveState)
    monkeypatch.setattr(env.ws, "_lock", observed_lock)

    def workspace_after_arrival(request: Request) -> WorkspaceState:
        # FastAPI resolves this dependency after ArrivalEpochRoute has
        # recorded the epoch. Hold in its worker thread so the writer's
        # HTTP request can still progress on the event loop.
        assert request.state.arrival_epoch == env.ws._epoch
        arrival.hold()
        return ws_api.get_workspace(request)

    monkeypatch.setitem(
        env.client.app.dependency_overrides,
        ws_api.get_workspace,
        workspace_after_arrival,
    )
    captured = []
    validate = ws_api.validate_config
    validated = threading.Event()

    def record(ws: Any, config: dict) -> list:
        if assignment.reached.is_set():
            captured.append(config)
            validated.set()
            # A lock-free capture can already reach validation while the
            # writer is held. Tune still needs the lifecycle slot later.
            reader_progress.set()
        return validate(ws, config)

    monkeypatch.setattr(ws_api, "validate_config", record)

    def read() -> Any:
        try:
            if reader == "get":
                return env.client.get(f"{URL}/config")
            if reader == "download":
                return env.client.get(f"{URL}/config/download")
            if reader == "snapshot":
                return env.client.get(f"{URL}/config/tuning-snapshot")
            return env.post(
                f"{URL}/{'tune' if reader == 'tune' else 'config/validate'}"
            )
        finally:
            # A lock-free reader can return without acquiring the lock.
            reader_progress.set()
            validated.set()

    call = Call(read)
    arrival.wait_reached()
    write = Call(lambda: env.client.put(f"{URL}/config", json=candidate))
    assignment.wait_reached()
    assert assignment_owner == writer, "writer did not own the publication lock"
    arrival.release.set()
    assert reader_progress.wait(10), "reader neither reached the capture nor returned"
    assignment.release.set()
    unlocked.wait_reached()
    # While the writer is held immediately after releasing its first
    # publication lock, the reader can complete its capture.
    if reader == "tune":
        # The slot is held by the write; the Tune can validate but cannot
        # reserve until the writer leaves the lifecycle section.
        assert validated.wait(10), "Tune did not validate its captured inputs"
        unlocked.release.set()
        assert write.result().status_code == 200
        r = call.result()
        assert captured[-1] == expected_job
        assert r.status_code == 200, r.text
        job = env.store.get(r.json()["job_id"])
        assert job is not None
        assert job.config == expected_job
        join_worker(env.client)
    else:
        r = call.result()
        unlocked.release.set()
        assert write.result().status_code == 200
        assert r.status_code == 200, r.text
        if reader == "snapshot":
            assert r.json() == expected_snapshot
        elif reader == "validate":
            assert captured[-1] == expected
        else:
            assert (r.json() if reader == "get" else yaml.safe_load(r.text)) == expected
    assert capture_attempted.is_set(), "reader did not acquire its own capture lock"


@pytest.mark.parametrize("route", ["put", "patch", "upload"])
@pytest.mark.parametrize("before_capture", [False, True])
def test_answer_uses_one_capture(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str, before_capture: bool
) -> None:
    old = copy.deepcopy(env.config)
    old["training"]["seed"] = 7
    old["split"]["n_splits"] = 3
    old["tuning"] = OLD
    new = copy.deepcopy(old)
    new["training"]["seed"] = 11
    new["split"]["n_splits"] = 4
    new["tuning"] = NEW

    def write() -> Any:
        if route == "put":
            return env.client.put(f"{URL}/config", json=new)
        if route == "patch":
            return env.client.patch(
                f"{URL}/config",
                json={
                    "ops": [
                        {"op": "set", "path": "training.seed", "value": 11},
                        {"op": "set", "path": "split.n_splits", "value": 4},
                        {"op": "set", "path": "tuning", "value": NEW},
                    ]
                },
            )
        return env.client.post(
            f"{URL}/config/upload",
            files={"file": ("config.yaml", yaml.safe_dump(new).encode())},
        )

    def restore_old() -> dict:
        response = env.client.put(f"{URL}/config", json=old)
        assert response.status_code == 200, response.text
        return view(env)

    expected_old = restore_old()
    response = write()
    assert response.status_code == 200, response.text
    expected_new = view(env)
    assert restore_old() == expected_old
    gate = Gate()
    original = env.ws.launch_view

    def capture() -> WorkspaceState:
        # PATCH takes a first capture while in its write section. Only
        # suspend the capture after that section (the answer).
        answering = env.ws.config.get("tuning", {}).get("re_tune") == NEW["re_tune"]
        if answering and before_capture:
            gate.hold()
        result = original()
        if answering and not before_capture:
            gate.hold()
        return result

    monkeypatch.setattr(env.ws, "launch_view", capture)
    call = Call(write)
    gate.wait_reached()
    # Upload holds the event loop at the capture. Invoke the competing PUT
    # handler directly so it can publish while that loop is suspended.
    response = ws_api.config_update(old, env.ws, env.store, env.ws.current_epoch())
    assert response["config"] == expected_old
    gate.release.set()
    r = call.result()
    assert r.status_code == 200, r.text
    assert r.json()["config"] == (expected_old if before_capture else expected_new)
    assert view(env) == expected_old


@pytest.mark.parametrize("reader", ["download", "validate"])
@pytest.mark.parametrize("before_capture", [False, True])
def test_reset_at_capture(
    env: Env, monkeypatch: pytest.MonkeyPatch, reader: str, before_capture: bool
) -> None:
    regression = env.client.get(
        f"{URL}/config/defaults?task=regression&target=target"
    ).json()
    regression["evaluation"] = {"metrics": ["mape"]}
    regression["training"]["seed"] = 7
    assert (
        env.client.put(f"{URL}/config", json={**regression, "tuning": OLD}).status_code
        == 200
    )
    expected = view(env)
    # Make the saved fold count invalid by loading fewer rows.
    env.ws.dataframe = pd.DataFrame({"target": [0, 1]})
    env.ws.data_ref = dataclasses.replace(env.ws.data_ref, shape=(2, 1))
    gate = Gate()
    original = env.ws.launch_view

    def capture() -> WorkspaceState:
        if before_capture:
            gate.hold()
        result = original()
        if not before_capture:
            gate.hold()
        return result

    monkeypatch.setattr(env.ws, "launch_view", capture)
    call = Call(
        lambda: (
            env.client.get(f"{URL}/config/download")
            if reader == "download"
            else env.post(f"{URL}/config/validate")
        )
    )
    gate.wait_reached()
    env.reset()
    gate.release.set()
    r = call.result()
    if before_capture:
        assert (r.status_code, r.json()["code"]) == (400, "WORKSPACE_NO_CONFIG")
    elif reader == "download":
        assert r.status_code == 200
        assert yaml.safe_load(r.text) == expected
    else:
        assert r.status_code == 200
        assert [(e["path"], e["severity"]) for e in r.json()["errors"]] == [
            ("split.n_splits", "error"),
            ("evaluation.metrics", "warning"),
        ]


def test_upload_body_arrives_after_reset(env: Env) -> None:
    put(env, OLD)
    gate = Gate()
    content_type, body = multipart(
        "config.yaml", yaml.safe_dump({**env.config, "tuning": NEW}).encode()
    )
    call = Call(
        lambda: send_in_two_parts(
            env, "POST", f"{URL}/config/upload", content_type, body, gate
        )
    )
    gate.wait_reached()
    env.reset()
    gate.release.set()
    status, answer = call.result()
    assert (status, answer["code"]) == (409, "WORKSPACE_RESET")
    assert env.ws.config == {}
    assert env.ws.tuning_overrides is None


def test_upload_overtaken_by_job(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    put(env, OLD)
    gate = Gate()
    original = ws_api.read_upload_checked

    async def read(file: Any) -> bytes:
        await anyio.to_thread.run_sync(gate.hold)
        return await original(file)

    monkeypatch.setattr(ws_api, "read_upload_checked", read)
    call = Call(lambda: upload(env, NEW))
    gate.wait_reached()
    reserved = env.store.create_and_reserve(
        backend_name="lizyml",
        config=env.ws.config,
        data_ref=env.ws.data_ref,
        job_type="fit",
    )
    assert reserved is not None
    before = stored_pair(env)
    gate.release.set()
    r = call.result()
    assert (r.status_code, r.json()["code"]) == (409, "WORKSPACE_LOCKED")
    assert stored_pair(env) == before


def test_upload_changes_only_overrides_before_slot(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(env, OLD)
    expected = view(env)
    expected["tuning"]["optuna"] = NEW["optuna"]
    gate = Gate()
    monkeypatch.setattr(
        env.store, "create_and_reserve", gate.wrap(env.store.create_and_reserve)
    )
    call = Call(lambda: env.post(f"{URL}/tune"))
    gate.wait_reached()
    before = copy.deepcopy(env.ws.config)
    assert upload(env, {**OLD, "optuna": NEW["optuna"]}).status_code == 200
    assert stored_pair(env) == (before, {"n_trials": 11})
    gate.release.set()
    r = call.result()
    assert (r.status_code, r.json()["code"]) == (409, "JOB_CONFLICT")
    assert env.store.list() == []
    assert view(env) == expected
    assert stored_pair(env) == (before, {"n_trials": 11})
