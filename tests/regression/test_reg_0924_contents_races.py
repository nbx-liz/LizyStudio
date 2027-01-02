"""P-0143 contents checks at the workspace write and job reservation barriers."""

from __future__ import annotations

import threading
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from lizystudio.api import workspace as ws_api
from lizystudio.backends.types import DataRef
from lizystudio.services.data import load_dataframe, make_data_ref
from lizystudio.services.jobs import JobStore
from lizystudio.services.workspace import WorkspaceState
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
    URL,
    assert_code,
    jobs,
    name,
    other_path,
    send,
    snapshot,
    upload,
)

__all__ = ["env"]

CONFIG_WRITES = SIX[:4]
LAUNCHES = SIX[4:]
COMMITS = (
    *((kind, "workspace_write") for kind in CONFIG_WRITES),
    *((kind, "launch_write") for kind in LAUNCHES),
)


def set_data(env: Env, path: Path) -> None:
    frame = load_dataframe(str(path))
    ref = make_data_ref(
        frame, source_type="path", path=str(path.resolve()), filename=path.name
    )
    env.ws.set_data(frame, ref)


@pytest.mark.parametrize("kind", ["put", "import"])
@pytest.mark.parametrize("take_slot", [True, False])
def test_a_holder_taken_during_the_early_check_has_priority(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, take_slot: bool
) -> None:
    shown = name(env)
    path = other_path(env)
    # The replacement has 40 rows, so an ignored header reaches a validation error.
    body = changed(env.config, 41)
    original = ws_api.require_config_unlocked
    holder = None
    try:
        if kind == "import" and take_slot:
            # Stage a paused Tune before the import holds the TestClient's loop.
            holder, _ = hold_slot(env, "paused")
            env.store.release_active(holder)

        gate = Gate()

        def check_unlocked(job_store: JobStore) -> None:
            original(job_store)
            gate.hold()

        monkeypatch.setattr(ws_api, "require_config_unlocked", check_unlocked)
        call = Call(lambda: send(env, kind, shown, body))
        try:
            gate.wait_reached()
            if kind == "import":
                if holder is not None:
                    assert env.store.claim_active(holder)
                set_data(env, path)
            else:
                if take_slot:
                    holder, _ = hold_slot(env, "paused")
                load_path(env, path)
            after_load = state(env), env.store.list()
            frame = env.ws.dataframe
        finally:
            gate.release.set()

        response = call.result()
        if take_slot:
            assert response.json()["code"] == "WORKSPACE_LOCKED", (
                "P-0143: a holder taken during the early check answers first"
            )
        else:
            assert response.json()["code"] == "WORKSPACE_REPLACED"
        assert response.status_code == 409, response.text
        assert (state(env), env.store.list()) == after_load
        assert env.ws.dataframe is frame
        assert env.store.active_job_id == holder
    finally:
        if holder is not None:
            env.store.release_active(holder)


@pytest.mark.parametrize("reset", [False, True])
def test_status_reports_contents_and_refit_activity_from_one_view(
    env: Env, monkeypatch: pytest.MonkeyPatch, reset: bool
) -> None:
    shown = name(env)
    original_path = str((env.tmp_path / "train.csv").resolve())
    path = other_path(env)
    launch_view = env.ws.launch_view
    refits = ExitStack()

    def replace_after_copy() -> WorkspaceState:
        view: WorkspaceState = launch_view()
        if reset:
            env.ws.reset()
        else:
            set_data(env, path)
        refits.enter_context(env.ws.refit_running())
        return view

    monkeypatch.setattr(env.ws, "launch_view", replace_after_copy)
    with refits:
        response = env.client.get(f"{URL}/status")
        assert env.ws.contents_id != shown
        assert env.ws.has_running_refits
        if reset:
            assert env.ws.dataframe is None
            assert not env.ws.config

    assert response.status_code == 200, response.text
    status = response.json()
    assert status["contents_id"] == shown
    assert status["data_ref"]["path"] == original_path
    assert status["has_data"] is True
    assert status["has_config"] is True
    assert status["refit_running"] is False


@pytest.mark.parametrize("kind", SIX)
def test_an_empty_contents_header_names_other_contents(env: Env, kind: str) -> None:
    shown = name(env)
    before = snapshot(env)
    body = changed(env.config) if kind in LAUNCHES else None
    assert_code(send(env, kind, "", body), 409, "WORKSPACE_REPLACED")
    assert snapshot(env) == before
    assert name(env) == shown


@pytest.mark.parametrize("kind", LAUNCHES)
@pytest.mark.parametrize("take_slot", [False, True])
@pytest.mark.parametrize(
    ("barrier", "with_body"),
    [
        ("launch_view", False),
        ("create_and_reserve", False),
        ("create_and_reserve", True),
    ],
)
def test_a_launch_overtaken_before_its_view_or_reservation(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    take_slot: bool,
    barrier: str,
    with_body: bool,
) -> None:
    shown = name(env)
    before_jobs = jobs(env)
    body = changed(env.config) if with_body else None
    if body is not None:
        body.pop("tuning", None)

    gate = Gate()
    target = env.ws if barrier == "launch_view" else env.store
    monkeypatch.setattr(target, barrier, gate.wrap(getattr(target, barrier)))
    call = Call(lambda: send(env, kind, shown, body))
    try:
        gate.wait_reached()
        holder = reserve(env) if take_slot else None
        if holder is None:
            env.reset()
        else:
            # The HTTP reset would cancel the job holding the slot.
            env.ws.reset()
    finally:
        gate.release.set()

    if holder is None:
        assert_code(call.result(), 409, "WORKSPACE_REPLACED")
        assert jobs(env) == before_jobs
        assert env.store.active_job_id is None
    else:
        assert_code(call.result(), 409, "JOB_CONFLICT")
        after_jobs = jobs(env)
        assert len(after_jobs) == len(before_jobs) + 1
        assert [job for job in after_jobs if job["job_id"] != holder] == before_jobs
        assert env.store.active_job_id == holder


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
                set_data(env, path)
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


class CommitLock:
    """Hold the armed request just before it acquires the lifecycle lock."""

    def __init__(self, lock: threading.Lock, gate: Gate) -> None:
        self._lock = lock
        self._gate = gate
        self.thread: threading.Thread | None = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self.thread is threading.current_thread():
            self.thread = None
            self._gate.hold()
        return self._lock.acquire(blocking, timeout)

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> CommitLock:
        self.acquire()
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()


@pytest.mark.parametrize("take_slot", [False, True])
@pytest.mark.parametrize(
    ("kind", "barrier"),
    [
        *((kind, "slot_gate") for kind in SIX),
        *((kind, "create_and_reserve") for kind in LAUNCHES),
    ],
)
def test_contents_are_checked_under_the_commit_lock(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    barrier: str,
    take_slot: bool,
) -> None:
    path = other_path(env)
    body = changed(env.config) if kind in LAUNCHES and barrier == "slot_gate" else None
    if body is not None:
        body.pop("tuning", None)

    holder = None
    try:
        if take_slot:
            holder, _ = hold_slot(env, "paused")
            env.store.release_active(holder)
        shown = name(env)
        gate = Gate()
        lock = CommitLock(env.store._lc.lock, gate)
        commit = getattr(env.store, barrier)

        def arm_commit(*args: Any, **kwargs: Any) -> Any:
            # Earlier acquisitions, such as the PUT and import checks, pass.
            lock.thread = threading.current_thread()
            return commit(*args, **kwargs)

        monkeypatch.setattr(env.store._lc, "lock", lock)
        monkeypatch.setattr(env.store, barrier, arm_commit)
        try:
            call = Call(lambda: send(env, kind, shown, body))
            gate.wait_reached()
            with env.store.lifecycle_lock:
                if holder is not None:
                    assert env.store.claim_active(holder)
                # The held import occupies the TestClient's event loop.
                set_data(env, path)
                after_load = state(env), env.store.list()
                contents_id = env.ws.contents_id
                frame = env.ws.dataframe
        finally:
            gate.release.set()

        if holder is None:
            code = "WORKSPACE_REPLACED"
        else:
            code = "JOB_CONFLICT" if kind in LAUNCHES else "WORKSPACE_LOCKED"
        assert_code(call.result(), 409, code)
        assert (state(env), env.store.list()) == after_load
        assert contents_id != shown
        assert env.ws.contents_id == contents_id
        assert env.ws.dataframe is frame
        assert env.store.active_job_id == holder
    finally:
        if holder is not None:
            env.store.release_active(holder)


@pytest.mark.parametrize("route", ["import", "fit", "tune"])
@pytest.mark.parametrize("replacement", ["data", "reset"])
def test_named_write_keeps_lock_until_saved(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str, replacement: str
) -> None:
    shown = name(env)
    config = changed(env.config)
    if route != "import":
        config.pop("tuning", None)
    path = other_path(env)
    frame = load_dataframe(str(path))
    ref = make_data_ref(
        frame, source_type="path", path=str(path.resolve()), filename=path.name
    )
    gate = Gate()
    monkeypatch.setattr(
        env.ws, "set_config_and_overrides", gate.wrap(env.ws.set_config_and_overrides)
    )
    write = Call(lambda: send(env, route, shown, config))
    gate.wait_reached()

    attempted = threading.Event()

    def replace() -> str:
        attempted.set()
        with env.store.lifecycle_lock:
            if replacement == "data":
                return env.ws.set_data(frame, ref)
            env.ws.reset()
            return env.ws.contents_id

    other = Call(replace)
    try:
        assert attempted.wait(5), "the replacement did not start"
        overtook = other.finished_within(0.5)
    finally:
        gate.release.set()

    answer = write.result()
    replacement_id = other.result()
    assert not overtook
    if answer.status_code == 200 and route != "import":
        join_worker(env.client)
    elif answer.status_code != 200:
        assert route in ("fit", "tune"), answer.text
        assert (answer.status_code, answer.json()["code"]) == (
            409,
            "WORKSPACE_REPLACED",
        ), answer.text
    assert env.ws.contents_id == replacement_id != shown
    if replacement == "data":
        assert env.ws.data_ref == ref
        assert env.ws.dataframe is frame
        assert env.ws.config["split"] == config["split"]
    else:
        assert env.ws.data_ref is None
        assert env.ws.dataframe is None
        assert env.ws.config == {}


@pytest.mark.parametrize("route", ["upload", "reset"])
def test_replacement_holds_the_lifecycle_lock(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    held: list[bool] = []

    if route == "upload":
        set_data = env.ws.set_data

        def checked_set_data(frame: pd.DataFrame, ref: DataRef) -> str:
            held.append(env.store.lifecycle_lock.locked())
            return set_data(frame, ref)

        monkeypatch.setattr(env.ws, "set_data", checked_set_data)
        answer = upload(env)
    else:
        reset = env.ws.reset

        def checked_reset() -> None:
            held.append(env.store.lifecycle_lock.locked())
            reset()

        monkeypatch.setattr(env.ws, "reset", checked_reset)
        answer = env.reset()
    assert answer.status_code == 200, answer.text
    assert held == [True]
