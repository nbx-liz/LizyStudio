"""P-0139: force the readers and writers across the publication boundaries."""

from __future__ import annotations

import dataclasses
import threading
from typing import Any

import anyio.to_thread
import pandas as pd
import pytest
import yaml
from fastapi import Request

from lizystudio.api import workspace as ws_api
from lizystudio.services.workspace import WorkspaceState
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker
from tests.regression.test_reg_0799_one_tune_store import URL, put, upload, view
from tests.regression.test_reg_0843_workspace_lock import multipart, send_in_two_parts

__all__ = ["env"]
pytestmark = pytest.mark.integration

OLD = {"optuna": {"params": {"n_trials": 7}}, "re_tune": {"n_rounds": 2}}
NEW = {"optuna": {"params": {"n_trials": 11}}, "re_tune": {"n_rounds": 3}}


def assert_pair(config: dict, tuning: dict) -> None:
    expected = tuning["optuna"]["params"]["n_trials"]
    assert config["tuning"]["optuna"]["params"]["n_trials"] == expected
    assert config["tuning"]["re_tune"] == tuning["re_tune"]


@pytest.mark.parametrize("reader", ["get", "download", "validate", "snapshot", "tune"])
def test_split_publication(
    env: Env, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    put(env, OLD)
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
    regression = env.client.get(
        f"{URL}/config/defaults?task=regression&target=target"
    ).json()
    # The task changes catalog metrics, so snapshot can detect a torn pair.
    candidate = {**regression, "tuning": NEW}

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
        assert_pair(captured[-1], NEW)
        assert r.status_code == 200, r.text
        job = env.store.get(r.json()["job_id"])
        assert job is not None
        assert_pair(job.config, NEW)
        join_worker(env.client)
    else:
        r = call.result()
        unlocked.release.set()
        assert write.result().status_code == 200
        assert r.status_code == 200, r.text
        if reader == "snapshot":
            snap = r.json()
            assert snap["tuning_effective"]["n_trials"] == 11
            assert (
                snap["tuning_defaults"]["evaluation_metrics"]
                == env.ws.backend.get_tuning_defaults("regression").evaluation_metrics
            )
        elif reader == "validate":
            assert_pair(captured[-1], NEW)
        else:
            assert_pair(r.json() if reader == "get" else yaml.safe_load(r.text), NEW)
    assert capture_attempted.is_set(), "reader did not acquire its own capture lock"


@pytest.mark.parametrize("route", ["put", "patch", "upload"])
@pytest.mark.parametrize("before_capture", [False, True])
def test_answer_uses_one_capture(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str, before_capture: bool
) -> None:
    ws_api.config_update(
        {**env.config, "tuning": OLD}, env.ws, env.store, env.ws.current_epoch()
    )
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
    if route == "put":
        call = Call(
            lambda: env.client.put(f"{URL}/config", json={**env.config, "tuning": NEW})
        )
    elif route == "patch":
        call = Call(
            lambda: env.client.patch(
                f"{URL}/config",
                json={"ops": [{"op": "set", "path": "tuning", "value": NEW}]},
            )
        )
    else:
        call = Call(lambda: upload(env, NEW))
    gate.wait_reached()
    ws_api.config_update(
        {**env.config, "tuning": OLD}, env.ws, env.store, env.ws.current_epoch()
    )
    gate.release.set()
    r = call.result()
    assert r.status_code == 200, r.text
    assert_pair(r.json()["config"], OLD if before_capture else NEW)
    assert_pair(view(env), OLD)


@pytest.mark.parametrize("reader", ["download", "validate"])
@pytest.mark.parametrize("before_capture", [False, True])
def test_reset_at_capture(
    env: Env, monkeypatch: pytest.MonkeyPatch, reader: str, before_capture: bool
) -> None:
    regression = env.client.get(
        f"{URL}/config/defaults?task=regression&target=target"
    ).json()
    regression["evaluation"] = {"metrics": ["mape"]}
    assert (
        env.client.put(f"{URL}/config", json={**regression, "tuning": OLD}).status_code
        == 200
    )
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
        assert_pair(yaml.safe_load(r.text), OLD)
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
    before = (env.ws.config, env.ws.tuning_overrides)
    gate.release.set()
    r = call.result()
    assert (r.status_code, r.json()["code"]) == (409, "WORKSPACE_LOCKED")
    assert (env.ws.config, env.ws.tuning_overrides) == before


def test_upload_changes_only_overrides_before_slot(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(env, OLD)
    gate = Gate()
    monkeypatch.setattr(
        env.store, "create_and_reserve", gate.wrap(env.store.create_and_reserve)
    )
    call = Call(lambda: env.post(f"{URL}/tune"))
    gate.wait_reached()
    before = env.ws.config
    assert upload(env, {**OLD, "optuna": NEW["optuna"]}).status_code == 200
    assert env.ws.config == before
    gate.release.set()
    r = call.result()
    assert (r.status_code, r.json()["code"]) == (409, "JOB_CONFLICT")
    assert env.store.list() == []
    assert_pair(view(env), {**OLD, "optuna": NEW["optuna"]})
