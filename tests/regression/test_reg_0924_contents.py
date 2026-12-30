"""P-0143 workspace contents IDs, response snapshots and Re-fit activity."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import TracebackType
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from httpx import Response

from lizystudio.api import workspace as ws_api
from lizystudio.backends.types import DataRef, TuningOverrides
from lizystudio.server import create_app
from lizystudio.services.workspace import WorkspaceState
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker
from tests.regression.test_reg_0628_refit import (
    load_path,
    other_inputs,
    refit,
    seed_job,
)
from tests.regression.test_reg_0843_workspace_lock import OTHER_CSV, changed, state

__all__ = ["env"]

URL = "/api/workspace"
HEADER = "X-Workspace-Contents"
SIX = ("put", "patch", "overrides", "import", "fit", "tune")


def name(env: Env) -> str:
    contents_id: str = (
        env.client.get("/api/workspace/status").json().get("contents_id", "before")
    )
    return contents_id


def send(
    env: Env, kind: str, shown: str | None, config: dict[str, Any] | None = None
) -> Response:
    headers = {} if shown is None else {HEADER: shown}
    if kind == "patch":
        if config is None:
            config = {"ops": [{"op": "set", "path": "split.n_splits", "value": 9}]}
        return env.client.patch(f"{URL}/config", json=config, headers=headers)
    if kind == "overrides":
        if config is None:
            config = {"n_trials": 7}
        return env.client.put(
            f"{URL}/config/tuning-overrides", json=config, headers=headers
        )
    if kind in ("fit", "tune"):
        body = None if config is None else {"config": config}
        return env.client.post(f"{URL}/{kind}", json=body, headers=headers)
    if config is None:
        config = changed(env.config)
    if kind == "put":
        return env.client.put(f"{URL}/config", json=config, headers=headers)
    assert kind == "import"
    payload = json.dumps(config).encode()
    return env.client.post(
        f"{URL}/config/upload",
        files={"file": ("config.json", payload, "application/json")},
        headers=headers,
    )


def other_path(env: Env) -> Path:
    path = env.tmp_path / "other.csv"
    path.write_text(OTHER_CSV)
    return path


def upload(env: Env, shown: str | None = None) -> Response:
    headers = {} if shown is None else {HEADER: shown}
    return env.client.post(
        f"{URL}/data/upload",
        files={"file": ("other.csv", OTHER_CSV.encode(), "text/csv")},
        headers=headers,
    )


def jobs(env: Env) -> list[dict[str, Any]]:
    response = env.client.get("/api/jobs")
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()
    return rows


def snapshot(env: Env) -> tuple[tuple[Any, ...], list[dict[str, Any]]]:
    return state(env), jobs(env)


def assert_code(response: Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["code"] == code, response.text


def test_a_write_for_replaced_contents_is_refused(env: Env) -> None:
    shown = name(env)
    load_path(env, other_path(env))
    before = snapshot(env)
    response = send(env, "put", shown, env.config)
    assert response.status_code == 409, (
        "P-0143: a write for replaced contents is refused"
    )
    assert response.json()["code"] == "WORKSPACE_REPLACED"
    assert snapshot(env) == before
    response = send(env, "put", name(env), env.config)
    assert response.status_code == 200, response.text


def test_only_replacements_rename_the_contents(env: Env) -> None:
    seen = {name(env)}
    job = seed_job(env)
    path_body = {"path": str(other_path(env))}
    replacements = (
        lambda: env.client.post(f"{URL}/data/path", json=path_body),
        lambda: env.client.post(f"{URL}/data/path", json=path_body),
        lambda: upload(env),
        lambda: refit(env, job.job_id),
        lambda: refit(env, job.job_id),
    )
    for replace in replacements:
        response = replace()
        assert response.status_code == 200, response.text
        current = name(env)
        assert current not in seen
        assert response.json()["contents_id"] == current
        seen.add(current)
    assert response.json()["data"] == "kept"

    shown = name(env)
    folds = {"put": 9, "patch": 8, "import": 7, "fit": 4, "tune": 6}
    for kind in SIX:
        before_config = deepcopy(env.ws.config)
        before_overrides = deepcopy(env.ws.tuning_overrides)
        config: dict[str, Any] | None = None
        if kind == "patch":
            config = {
                "ops": [{"op": "set", "path": "split.n_splits", "value": folds[kind]}]
            }
        elif kind != "overrides":
            config = changed(env.config, folds[kind])
            if kind in ("fit", "tune"):
                config.pop("tuning", None)
        response = send(env, kind, shown, config)
        assert response.status_code == 200, response.text
        if kind in ("fit", "tune"):
            join_worker(env.client)
            assert env.ws.config == config
        if kind == "overrides":
            assert env.ws.tuning_overrides != before_overrides
            assert env.ws.tuning_overrides == TuningOverrides(n_trials=7)
        else:
            assert env.ws.config != before_config
            assert env.ws.config["split"]["n_splits"] == folds[kind]
        assert name(env) == shown

    env.reset()
    assert name(env) not in seen


@pytest.mark.parametrize("kind", ["path", "upload", "refit"])
def test_replacement_returns_its_own_id(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    ids: list[str] = []
    set_data = env.ws.set_data
    replace_inputs = env.ws.replace_inputs

    def set_data_twice(frame: pd.DataFrame, ref: DataRef) -> str:
        first = set_data(frame, ref)
        ids.append(env.ws.contents_id)
        set_data(frame, ref)
        return first

    def replace_inputs_twice(
        config: dict[str, Any],
        overrides: TuningOverrides | None,
        frame: pd.DataFrame,
        ref: DataRef,
    ) -> WorkspaceState:
        first = replace_inputs(config, overrides, frame, ref)
        ids.append(env.ws.contents_id)
        replace_inputs(config, overrides, frame, ref)
        return first

    if kind == "refit":
        job = seed_job(env)
        other_inputs(env)
        monkeypatch.setattr(env.ws, "replace_inputs", replace_inputs_twice)
        response = refit(env, job.job_id)
    else:
        monkeypatch.setattr(env.ws, "set_data", set_data_twice)
        if kind == "path":
            response = env.client.post(
                f"{URL}/data/path", json={"path": str(other_path(env))}
            )
        else:
            response = upload(env)

    assert response.status_code == 200, response.text
    assert ids == [response.json()["contents_id"]]
    assert name(env) != ids[0]


@pytest.mark.parametrize("kind", ["set_data", "replace_inputs", "reset"])
def test_contents_id_and_data_ref_are_assigned_in_one_lock_hold(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str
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
    assignments: list[tuple[str, int | None]] = []

    class RecordingWorkspace(type(env.ws)):
        def __setattr__(self, key: str, value: Any) -> None:
            if self is env.ws and key in {"contents_id", "data_ref"}:
                assignments.append((key, lock.held))
            super().__setattr__(key, value)

    monkeypatch.setattr(env.ws, "__class__", RecordingWorkspace)
    monkeypatch.setattr(env.ws, "_lock", lock)

    if kind == "set_data":
        load_path(env, other_path(env))
    elif kind == "replace_inputs":
        response = refit(env, job.job_id)
        assert response.status_code == 200, response.text
    else:
        env.reset()

    assert sorted(key for key, _ in assignments) == ["contents_id", "data_ref"]
    (acquisition,) = {held for _, held in assignments}
    assert acquisition is not None


@pytest.mark.parametrize("kind", SIX)
def test_replaced_takes_priority_over_content_checks(env: Env, kind: str) -> None:
    shown = name(env)
    load_path(env, other_path(env))
    before = snapshot(env)
    body = changed(env.config) if kind in ("fit", "tune") else None
    assert_code(send(env, kind, shown, body), 409, "WORKSPACE_REPLACED")
    assert snapshot(env) == before

    if kind in ("put", "import", "fit", "tune"):
        invalid = {**changed(env.config), "task": "nonsense"}
        assert_code(send(env, kind, shown, invalid), 409, "WORKSPACE_REPLACED")
        assert snapshot(env) == before
        response = send(env, kind, name(env), invalid)
        assert response.status_code == 422, response.text
        assert snapshot(env) == before
    elif kind == "patch":
        invalid = {"ops": [{"op": "merge", "path": "split", "value": 9}]}
        assert_code(send(env, kind, shown, invalid), 409, "WORKSPACE_REPLACED")
        assert snapshot(env) == before
    else:
        response = send(env, kind, shown, {"n_trials": "invalid"})
        assert response.status_code == 422, response.text
        assert snapshot(env) == before

    if kind in ("fit", "tune"):
        before_reset = name(env)
        env.reset()
        before = snapshot(env)
        assert_code(send(env, kind, before_reset), 409, "WORKSPACE_REPLACED")
        assert snapshot(env) == before
        assert_code(send(env, kind, name(env)), 400, "WORKSPACE_NO_CONFIG")
        assert snapshot(env) == before
    else:
        response = send(env, kind, None)
        assert response.status_code == 200, response.text


def test_replacement_routes_ignore_the_header(env: Env) -> None:
    job = seed_job(env)
    shown = name(env)
    path = other_path(env)
    load_path(env, path)
    headers = {HEADER: shown}
    response = env.client.post(
        f"{URL}/data/path", json={"path": str(path)}, headers=headers
    )
    assert response.status_code == 200, response.text
    response = upload(env, shown)
    assert response.status_code == 200, response.text
    response = env.client.post(
        f"{URL}/config/from-job",
        json={"job_id": job.job_id, "replace": True},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    response = env.client.post(f"{URL}/reset", headers=headers)
    assert response.status_code == 200, response.text


def test_status_reports_the_path_of_the_loaded_data(env: Env) -> None:
    original = str((env.tmp_path / "train.csv").resolve())
    config = changed(env.config)
    config["data"]["path"] = original
    response = send(env, "put", None, config)
    assert response.status_code == 200, response.text
    assert env.client.get(f"{URL}/status").json()["data_ref"]["path"] == original

    other = other_path(env).resolve()
    load_path(env, other)
    assert env.client.get(f"{URL}/config").json()["data"]["path"] == original
    status = env.client.get(f"{URL}/status").json()
    assert status["data_ref"]["path"] == str(other)


def test_contents_ids_do_not_survive_restart(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = name(env)
    with TestClient(create_app()) as client:
        restarted = Env(client, env.tmp_path, monkeypatch)
        assert name(restarted) != shown
        before = snapshot(restarted)
        for kind in SIX:
            body = changed(env.config) if kind in ("fit", "tune") else None
            assert_code(send(restarted, kind, shown, body), 409, "WORKSPACE_REPLACED")
            assert snapshot(restarted) == before


def test_cors_allows_the_contents_header(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = "https://app.example.com"
    monkeypatch.setenv("LIZYSTUDIO_CORS_ALLOWED_ORIGINS", origin)
    with TestClient(create_app()) as client:
        response = client.options(
            f"{URL}/config",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": HEADER.lower(),
            },
        )

    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == origin
    assert HEADER.lower() in {
        header.strip().lower()
        for header in response.headers["access-control-allow-headers"].split(",")
    }


def test_openapi_declares_the_optional_header_on_six_routes(env: Env) -> None:
    spec = env.client.app.openapi()  # type: ignore[attr-defined]
    routes: set[tuple[str, str]] = set()
    header_name = HEADER.lower()
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            for parameter in operation.get("parameters", []):
                is_header = parameter["in"] == "header"
                if is_header and parameter["name"].lower() == header_name:
                    assert parameter["required"] is False
                    routes.add((method, path))
    assert routes == {
        ("put", f"{URL}/config"),
        ("patch", f"{URL}/config"),
        ("put", f"{URL}/config/tuning-overrides"),
        ("post", f"{URL}/config/upload"),
        ("post", f"{URL}/fit"),
        ("post", f"{URL}/tune"),
    }


def is_refitting(env: Env) -> bool:
    running: bool = env.client.get(f"{URL}/status").json()["refit_running"]
    return running


@pytest.mark.parametrize("first_to_finish", [0, 1])
def test_status_counts_overlapping_refits(
    env: Env, monkeypatch: pytest.MonkeyPatch, first_to_finish: int
) -> None:
    assert is_refitting(env) is False
    job = seed_job(env)
    response = refit(env, job.job_id)
    assert response.status_code == 200, response.text
    assert is_refitting(env) is False

    read, data = Gate(), Gate()
    monkeypatch.setattr(env.store, "read_row", read.wrap(env.store.read_row))
    monkeypatch.setattr(ws_api, "refit_data", data.wrap(ws_api.refit_data))
    calls = [Call(lambda: refit(env, job.job_id))]
    try:
        read.wait_reached()
        assert is_refitting(env) is True
        calls.append(Call(lambda: refit(env, job.job_id)))
        data.wait_reached()
        assert is_refitting(env) is True
        (read, data)[first_to_finish].release.set()
        response = calls[first_to_finish].result()
        assert response.status_code == 200, response.text
        assert is_refitting(env) is True
    finally:
        read.release.set()
        data.release.set()
    response = calls[1 - first_to_finish].result()
    assert response.status_code == 200, response.text
    assert is_refitting(env) is False


def test_status_clears_refitting_after_refusals_and_an_exception(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = seed_job(env)
    assert_code(refit(env, job.job_id, replace=False), 409, "WORKSPACE_NOT_EMPTY")
    assert is_refitting(env) is False
    assert_code(refit(env, "unknown-job"), 404, "JOB_NOT_FOUND")
    assert is_refitting(env) is False

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("unexpected Re-fit failure")

    monkeypatch.setattr(ws_api, "refit_data", fail)
    with pytest.raises(RuntimeError, match="unexpected Re-fit failure"):
        refit(env, job.job_id)
    assert is_refitting(env) is False


def test_reset_during_refit_keeps_it_counted_until_it_exits(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = seed_job(env)
    gate = Gate()
    monkeypatch.setattr(ws_api, "refit_data", gate.wrap(ws_api.refit_data))
    call = Call(lambda: refit(env, job.job_id))
    try:
        gate.wait_reached()
        assert is_refitting(env) is True
        env.reset()
        assert is_refitting(env) is True
    finally:
        gate.release.set()
    assert_code(call.result(), 409, "WORKSPACE_RESET")
    assert is_refitting(env) is False
