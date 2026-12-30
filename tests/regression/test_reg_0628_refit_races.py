"""P-0142 Re-fit commits through the workspace gate and publishes one state."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest

from lizystudio.api import workspace as ws_api
from lizystudio.services import workspace
from tests.regression.p0119_harness import Call, Env, Gate, env
from tests.regression.test_reg_0628_refit import (
    URL,
    assert_refused,
    hold_after_data_read,
    load_path,
    other_inputs,
    refit,
    seed_job,
)
from tests.regression.test_reg_0843_workspace_lock import (
    hold_slot,
    send_in_two_parts,
    state,
    write,
)

__all__ = ["env"]


@pytest.mark.parametrize(
    ("event", "code"),
    [
        ("reset", "WORKSPACE_RESET"),
        ("put", "WORKSPACE_CHANGED"),
        ("overrides", "WORKSPACE_CHANGED"),
        ("path", "WORKSPACE_CHANGED"),
        ("job", "WORKSPACE_LOCKED"),
        ("paused_tune", "WORKSPACE_LOCKED"),
    ],
)
def test_refit_overtaken_by_a_workspace_change(
    env: Env, monkeypatch: pytest.MonkeyPatch, event: str, code: str
) -> None:
    job = seed_job(env)
    other_inputs(env)
    gate = hold_after_data_read(monkeypatch)
    call = Call(lambda: refit(env, job.job_id))
    finish: Callable[[], None] | None = None
    paused_job: str | None = None
    try:
        gate.wait_reached()
        if event == "reset":
            env.reset()
        elif event == "job":
            _, finish = hold_slot(env, "running")
        elif event == "paused_tune":
            paused_job = env.start_paused_tune()
        elif event == "overrides":
            response = env.client.put(
                f"{URL}/config/tuning-overrides", json={"n_trials": 11}
            )
            assert response.status_code == 200, response.text
        else:
            response = write(env, event)
            assert response.status_code == 200, response.text
        before = state(env)
        gate.release.set()

        assert_refused(env, call.result(), 409, code, before)
    finally:
        gate.release.set()
        if finish is not None:
            finish()
        if paused_job is not None:
            cancelled = env.post(f"/api/jobs/{paused_job}/cancel")
            assert cancelled.status_code == 200, cancelled.text
            assert env.status(paused_job) == "cancelled"

    response = refit(env, job.job_id)
    assert response.status_code == 200, response.text


def test_refit_uses_the_epoch_at_arrival(env: Env) -> None:
    """Taking the epoch in the route would miss a reset during the body read."""
    job = seed_job(env)
    body = json.dumps({"job_id": job.job_id, "replace": True}).encode()
    gate = Gate()
    call = Call(
        lambda: send_in_two_parts(
            env, "POST", f"{URL}/config/from-job", "application/json", body, gate
        )
    )
    try:
        gate.wait_reached()
        env.reset()
    finally:
        gate.release.set()

    status, answer = call.result()

    assert (status, answer.get("code")) == (409, "WORKSPACE_RESET"), answer
    assert state(env) == ({}, None, None, None)


@pytest.mark.parametrize("filled", ["data", "config"])
def test_late_fill_without_replace(
    env: Env, monkeypatch: pytest.MonkeyPatch, filled: str
) -> None:
    job = seed_job(env)
    other_inputs(env)
    config = env.ws.config
    path = Path(env.ws.data_ref.path)
    overrides = env.ws.tuning_overrides
    env.reset()
    env.ws.set_tuning_overrides(overrides)
    gate = hold_after_data_read(monkeypatch)
    call = Call(lambda: refit(env, job.job_id, replace=False))
    try:
        gate.wait_reached()
        if filled == "data":
            load_path(env, path)
        else:
            response = env.client.put(f"{URL}/config", json=config)
            assert response.status_code == 200, response.text
        before = state(env)
    finally:
        gate.release.set()

    assert_refused(env, call.result(), 409, "WORKSPACE_NOT_EMPTY", before)


def test_refit_returns_its_committed_config(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = deepcopy(env.config)
    config["split"]["n_splits"] = 5
    job = seed_job(env, config=config)
    other_inputs(env)
    put_config = deepcopy(job.config)
    put_config["split"]["n_splits"] = 9
    put_config.pop("tuning", None)
    original = ws_api.workspace_write
    ran = False

    @contextmanager
    def put_after_write(*args: Any, **kwargs: Any) -> Iterator[None]:
        nonlocal ran
        with original(*args, **kwargs):
            yield
        if not ran:
            ran = True
            put = env.client.put(f"{URL}/config", json=put_config)
            assert put.status_code == 200, put.text

    monkeypatch.setattr(ws_api, "workspace_write", put_after_write)
    response = refit(env, job.job_id)

    assert ran
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["config"]["split"]["n_splits"] == job.config["split"]["n_splits"]
    stored = env.client.get(f"{URL}/config")
    assert stored.status_code == 200, stored.text
    assert stored.json()["split"]["n_splits"] == put_config["split"]["n_splits"]


def test_split_preview_reads_one_state(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = deepcopy(env.config)
    config["split"].update(method="kfold", n_splits=5)
    job = seed_job(env, config=config)
    other_inputs(env)
    config = deepcopy(env.ws.config)
    config["split"]["method"] = "kfold"
    put = env.client.put(f"{URL}/config", json=config)
    assert put.status_code == 200, put.text
    url = f"{URL}/data/split-preview"
    old = env.client.get(url)
    assert old.status_code == 200, old.text
    original = ws_api.split_preview_options
    ran = False

    def options(split: dict[str, Any]) -> tuple[int, int | None, int | None]:
        nonlocal ran
        result = original(split)
        if not ran:
            ran = True
            response = refit(env, job.job_id)
            assert response.status_code == 200, response.text
        return result

    monkeypatch.setattr(ws_api, "split_preview_options", options)
    preview = env.client.get(url)

    assert ran
    assert preview.status_code == 200, preview.text
    new = env.client.get(url)
    assert new.status_code == 200, new.text
    assert old.json() != new.json()
    assert preview.json() in (old.json(), new.json())


def test_status_reads_one_state(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    job = seed_job(env)
    other_inputs(env)
    env.ws.set_config({})
    old_shape = list(env.ws.data_ref.shape)
    saw_config = False
    ran = False

    class RefitOnDataRef(type(env.ws)):
        def __getattribute__(self, name: str) -> Any:
            nonlocal saw_config, ran
            if name == "config":
                saw_config = True
            elif name == "data_ref" and saw_config and not ran:
                ran = True
                response = refit(env, job.job_id)
                assert response.status_code == 200, response.text
            return super().__getattribute__(name)

    monkeypatch.setattr(env.ws, "__class__", RefitOnDataRef)

    response = env.client.get(f"{URL}/status")

    assert ran
    assert response.status_code == 200, response.text
    answer = response.json()
    pair = answer["has_config"], answer["data_ref"]["shape"]
    assert pair in ((False, old_shape), (True, list(job.data_ref.shape)))


def test_validation_reads_one_state(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = env.client.get(f"{URL}/config/defaults?task=regression&target=target")
    assert defaults.status_code == 200, defaults.text
    body = defaults.json()
    body["evaluation"]["metrics"] = ["mape"]
    body["split"]["n_splits"] = 10

    new_data = env.tmp_path / "new_data.csv"
    new_data.write_text("x,target\n" + "".join(f"{i},{i}\n" for i in range(50)))
    load_path(env, new_data)
    job_config = deepcopy(body)
    job_config["split"]["n_splits"] = 5
    job = seed_job(env, config=job_config)

    old_data = env.tmp_path / "old_data.csv"
    old_data.write_text("x,target\n" + "".join(f"{i},{i}\n" for i in range(1, 7)))
    load_path(env, old_data)
    url = f"{URL}/config/validate"
    old = env.client.post(url, json=body)
    assert old.status_code == 200, old.text
    original = workspace._workspace_split_errors
    ran = False

    def split_errors(
        ws: workspace.WorkspaceState, config: dict[str, Any]
    ) -> list[dict[str, Any]]:
        nonlocal ran
        errors = original(ws, config)
        if not ran:
            ran = True
            response = refit(env, job.job_id)
            assert response.status_code == 200, response.text
        return errors

    monkeypatch.setattr(workspace, "_workspace_split_errors", split_errors)
    validation = env.client.post(url, json=body)

    assert ran
    assert validation.status_code == 200, validation.text
    new = env.client.post(url, json=body)
    assert new.status_code == 200, new.text
    assert old.json() != new.json()
    assert validation.json() in (old.json(), new.json())


def test_refit_replaces_all_inputs_in_one_lock_hold(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = seed_job(env)
    other_inputs(env)
    original_lock = env.ws._lock

    class CountingLock:
        def __init__(self) -> None:
            self.acquisitions = 0
            self.held: int | None = None

        def __enter__(self) -> None:
            original_lock.acquire()
            self.acquisitions += 1
            self.held = self.acquisitions

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            self.held = None
            original_lock.release()

    lock = CountingLock()
    fields = {"config", "tuning_overrides", "dataframe", "data_ref"}
    assignments: list[tuple[str, int | None]] = []

    class RecordingWorkspace(type(env.ws)):
        def __setattr__(self, name: str, value: Any) -> None:
            if self is env.ws and name in fields:
                assignments.append((name, lock.held))
            super().__setattr__(name, value)

    monkeypatch.setattr(env.ws, "__class__", RecordingWorkspace)
    monkeypatch.setattr(env.ws, "_lock", lock)

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    assert len(assignments) == len(fields)
    assert {name for name, _ in assignments} == fields
    (acquisition,) = {held for _, held in assignments}
    assert acquisition is not None
