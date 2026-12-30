"""P-0142 Re-fit requests. The shared config cases exercise refit_config directly."""

from __future__ import annotations

import json
import math
import shutil
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from httpx import Response

from lizystudio.api import workspace as ws_api
from lizystudio.backends.types import DataRef
from lizystudio.services._job_metadata import read_job_json, write_job_json
from lizystudio.services.jobs import Job
from tests.regression.p0119_harness import Call, Env, Gate, env, seed_persisted_job
from tests.regression.test_reg_0804_re_tune_refusal import upload_yaml
from tests.regression.test_reg_0843_workspace_lock import hold_slot, reserve, state

__all__ = ["env"]

URL = "/api/workspace"
_OTHER_CSV = "feature,label\n" + "".join(f"{i},{i % 2}\n" for i in range(40))
_CASES = Path(__file__).resolve().parents[1] / "fixtures" / "refit_config_cases.json"


def seed_job(
    env: Env,
    *,
    status: str = "completed",
    job_type: str = "fit",
    config: dict[str, Any] | None = None,
    data_ref: DataRef | None = None,
) -> Job:
    return seed_persisted_job(
        env.store,
        job_type=job_type,
        status=status,
        config=env.config if config is None else config,
        data_ref=env.ws.data_ref if data_ref is None else data_ref,
    )


def load_path(env: Env, path: Path) -> None:
    response = env.client.post(f"{URL}/data/path", json={"path": str(path)})
    assert response.status_code == 200, response.text


def other_inputs(env: Env) -> None:
    """Load unrelated data, a config for it and stored Tune intent."""
    path = env.tmp_path / "other_inputs.csv"
    path.write_text(_OTHER_CSV)
    load_path(env, path)
    config = deepcopy(env.config)
    config["data"]["target"] = "label"
    config["split"]["n_splits"] = 9
    response = env.client.put(f"{URL}/config", json=config)
    assert response.status_code == 200, response.text
    response = env.client.put(f"{URL}/config/tuning-overrides", json={"n_trials": 7})
    assert response.status_code == 200, response.text


def refit(env: Env, job_id: str, *, replace: bool = True) -> Response:
    return env.client.post(
        f"{URL}/config/from-job", json={"job_id": job_id, "replace": replace}
    )


def hold_after_data_read(monkeypatch: pytest.MonkeyPatch) -> Gate:
    gate = Gate()
    original = ws_api.refit_data

    def read(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        gate.hold()
        return result

    monkeypatch.setattr(ws_api, "refit_data", read)
    return gate


def assert_refused(
    env: Env,
    response: Response,
    status: int,
    code: str,
    before: tuple[Any, ...],
) -> None:
    assert response.status_code == status, response.text
    answer = response.json()
    error = answer.get("error", answer)
    assert error.get("code") == code, response.text
    assert state(env) == before


def assert_equal_config(
    env: Env, config: dict[str, Any], used_path: str
) -> dict[str, Any]:
    response = env.client.get(f"{URL}/config")
    assert response.status_code == 200, response.text
    stored: dict[str, Any] = response.json()
    expected = {key: value for key, value in config.items() if key != "tuning"}
    expected["data"] = {**expected["data"], "path": used_path}
    assert {key: value for key, value in stored.items() if key != "tuning"} == expected
    return stored


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_refit_fit_job(env: Env, status: str) -> None:
    job = seed_job(env, status=status)
    env.store.path_for(job.job_id, "fit_result").write_text("{")
    other_inputs(env)

    response = refit(env, job.job_id)

    assert response.status_code == 200, (
        "P-0142: Re-fit loads the data and the config of the job"
    )
    assert response.json()["data"] == "loaded"
    stored = assert_equal_config(env, job.config, job.data_ref.path)
    assert env.ws.data_ref == job.data_ref
    assert response.json()["config"] == stored
    assert stored["tuning"]["optuna"]["params"]["n_trials"] == 7

    data_ref = env.ws.data_ref
    dataframe = env.ws.dataframe
    again = refit(env, job.job_id)
    assert again.status_code == 200, again.text
    assert again.json()["data"] == "kept"
    assert env.ws.data_ref is data_ref
    assert env.ws.dataframe is dataframe

    other_path = env.tmp_path / "same_data.csv"
    shutil.copyfile(job.data_ref.path, other_path)
    load_path(env, other_path)
    data_ref = env.ws.data_ref
    dataframe = env.ws.dataframe
    elsewhere = refit(env, job.job_id)
    assert elsewhere.status_code == 200, elsewhere.text
    assert elsewhere.json()["data"] == "kept"
    assert env.ws.data_ref is data_ref
    assert env.ws.dataframe is dataframe
    assert_equal_config(env, job.config, str(other_path.resolve()))


def test_refit_keeps_stored_nan(env: Env) -> None:
    job = seed_job(env)
    upload_yaml(env, {"boundary_threshold": ".nan"})
    assert math.isnan(env.ws.config["tuning"]["re_tune"]["boundary_threshold"])

    response = refit(env, job.job_id, replace=True)

    assert response.status_code == 200, "P-0142: a stored NaN does not block Re-fit"
    assert math.isnan(env.ws.config["tuning"]["re_tune"]["boundary_threshold"])


def test_refit_keeps_nan_in_tuning_overrides(env: Env) -> None:
    job = seed_job(env)
    other_inputs(env)
    intent = {
        "space": {"learning_rate": {"type": "float", "low": math.nan, "high": 0.3}},
    }
    # httpx rejects NaN when using json=.
    put = env.client.put(
        f"{URL}/config/tuning-overrides",
        content=json.dumps(intent),
        headers={"Content-Type": "application/json"},
    )
    assert put.status_code == 200, put.text
    overrides = env.ws.tuning_overrides
    assert overrides is not None
    assert math.isnan(overrides.space["learning_rate"]["low"])

    response = refit(env, job.job_id, replace=True)

    assert response.status_code == 200, response.text
    overrides = env.ws.tuning_overrides
    assert overrides is not None
    assert math.isnan(overrides.space["learning_rate"]["low"])


def put_learning_rate_choices(env: Env, second: float, **intent: Any) -> None:
    intent["space"] = {
        "learning_rate": {"type": "categorical", "choices": [0.1, second]}
    }
    # Send JSON with NaN the same way as the float-range case above.
    response = env.client.put(
        f"{URL}/config/tuning-overrides",
        content=json.dumps(intent),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text


def test_refit_keeps_nan_in_categorical_choices(env: Env) -> None:
    job = seed_job(env)
    other_inputs(env)
    put_learning_rate_choices(env, math.nan)

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    overrides = env.ws.tuning_overrides
    assert overrides is not None
    first, second = overrides.space["learning_rate"]["choices"]
    assert first == 0.1
    assert math.isnan(second)


@pytest.mark.parametrize("nan_first", [True, False])
def test_refit_refuses_concurrent_change_to_or_from_nan(
    env: Env, monkeypatch: pytest.MonkeyPatch, nan_first: bool
) -> None:
    job = seed_job(env)
    other_inputs(env)
    initial, changed = (math.nan, 0.2) if nan_first else (0.2, math.nan)
    put_learning_rate_choices(env, initial)
    gate = hold_after_data_read(monkeypatch)
    call = Call(lambda: refit(env, job.job_id))
    try:
        gate.wait_reached()
        put_learning_rate_choices(env, changed)
        before = state(env)
    finally:
        gate.release.set()

    assert_refused(env, call.result(), 409, "WORKSPACE_CHANGED", before)


def test_patch_compares_stored_nan_as_unequal(env: Env) -> None:
    put_learning_rate_choices(env, math.nan, evaluation_metrics=None)
    before = env.client.get(f"{URL}/config/tuning-snapshot")
    assert before.status_code == 200, before.text
    snapshot = before.json()
    assert snapshot["tuning_overrides"]["evaluation_metrics"] is None
    assert snapshot["tuning_effective"]["user_set_paths"] == [
        "evaluation_metrics",
        "space.learning_rate",
    ]

    patch = env.client.patch(
        f"{URL}/config",
        json={"ops": [{"op": "set", "path": "training.seed", "value": 7}]},
    )
    assert patch.status_code == 200, patch.text
    assert patch.json()["config"]["training"]["seed"] == 7

    after = env.client.get(f"{URL}/config/tuning-snapshot")
    assert after.status_code == 200, after.text
    stored = after.json()
    # PATCH reabsorbs the unequal legacy view, which omits the explicit null.
    assert stored["tuning_overrides"]["evaluation_metrics"] is None
    assert stored["tuning_effective"]["user_set_paths"] == ["space.learning_rate"]
    overrides = env.ws.tuning_overrides
    assert overrides is not None
    assert math.isnan(overrides.space["learning_rate"]["choices"][1])


@pytest.mark.parametrize("kind", ["fit", "tune"])
def test_stored_nan_refuses_job_start_but_allows_refit(env: Env, kind: str) -> None:
    upload_yaml(env, {"expand_boundary": ".nan"})
    before = state(env)

    response = env.client.post(f"{URL}/{kind}")

    assert response.status_code == 409, "P-0140: a stored NaN still refuses a job start"
    assert response.json()["code"] == "JOB_CONFLICT", response.text
    assert state(env) == before
    assert env.store.list() == []

    job = seed_job(env)
    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    assert math.isnan(env.ws.config["tuning"]["re_tune"]["expand_boundary"])


def test_refit_returns_validation_warnings(env: Env) -> None:
    """An empty validation_errors on success would drop the MAPE warning."""
    defaults = env.client.get(f"{URL}/config/defaults?task=regression&target=target")
    assert defaults.status_code == 200, defaults.text
    config = defaults.json()
    config["evaluation"]["metrics"] = ["mape"]
    config["split"]["n_splits"] = 5
    path = env.tmp_path / "regression.csv"
    path.write_text("x,target\n" + "".join(f"{i},{i}\n" for i in range(50)))
    load_path(env, path)
    job = seed_job(env, config=config)
    other_inputs(env)

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    validation = env.client.post(f"{URL}/config/validate")
    assert validation.status_code == 200, validation.text
    warnings = response.json()["validation_errors"]
    assert warnings == validation.json()["errors"]
    assert warnings
    assert all(warning["severity"] == "warning" for warning in warnings)


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_refit_tune_job(env: Env, status: str) -> None:
    config = deepcopy(env.config)
    config["model"]["params"] = {"num_leaves": 20, "learning_rate": 0.1}
    config["training"]["early_stopping"]["inner_valid_explicit"] = True
    config["tuning"] = {
        "optuna": {"params": {"n_trials": 99}},
        "re_tune": {"n_rounds": 3},
    }
    job = seed_job(env, status=status, job_type="tune", config=config)
    result_path = env.store.path_for(job.job_id, "tune_result")
    best_params = {"num_leaves": 32, "max_depth": 6}
    expected = deepcopy(config)
    if status == "completed":
        write_job_json(result_path, {"best_params": best_params})
        expected["model"]["params"] = {"learning_rate": 0.1, **best_params}
        expected["training"]["early_stopping"]["inner_valid_explicit"] = False
    else:
        result_path.write_text("{")

    other_inputs(env)
    re_tune = {"n_rounds": 2}
    put = env.client.put(
        f"{URL}/config", json={**env.ws.config, "tuning": {"re_tune": re_tune}}
    )
    assert put.status_code == 200, put.text
    intent = {
        "space": {"learning_rate": {"type": "float", "low": 0.02, "high": 0.3}},
        "n_trials": 7,
    }
    put = env.client.put(f"{URL}/config/tuning-overrides", json=intent)
    assert put.status_code == 200, put.text
    overrides = env.ws.tuning_overrides

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    stored = assert_equal_config(env, expected, job.data_ref.path)
    assert response.json()["config"] == stored
    assert env.ws.tuning_overrides is overrides
    assert overrides.model_dump(exclude_unset=True) == intent
    assert stored["tuning"]["re_tune"] == re_tune


@pytest.mark.parametrize(
    "case", json.loads(_CASES.read_text()), ids=lambda c: c["name"]
)
def test_shared_config_case(env: Env, case: dict[str, Any]) -> None:
    from lizystudio.services.workspace_refit import refit_config

    job = seed_job(env, job_type="tune", config=deepcopy(case["config"]))
    write_job_json(
        env.store.path_for(job.job_id, "tune_result"),
        {"best_params": case["best_params"]},
    )

    assert refit_config(env.store, job) == case["expected"]
    assert job.config == case["config"]


@pytest.mark.parametrize(
    "payload",
    [
        None,
        "{",
        "[]",
        "{}",
        '{"best_params":[]}',
        '{"format_version":999}',
        pytest.param("[" * 10000, id="deep-json"),
        pytest.param('{"format_version":-1,"best_params":[]}', id="negative-version"),
    ],
)
def test_unavailable_tune_result(env: Env, payload: str | None) -> None:
    job = seed_job(env, job_type="tune")
    if payload is not None:
        env.store.path_for(job.job_id, "tune_result").write_text(payload)
    other_inputs(env)
    before = state(env)

    assert_refused(env, refit(env, job.job_id), 409, "JOB_RESULT_UNAVAILABLE", before)


@pytest.mark.parametrize("status", ["pending", "running", "paused", "cancelled"])
def test_job_is_not_refittable(env: Env, status: str) -> None:
    job = seed_job(env, status=status)
    other_inputs(env)
    before = state(env)

    assert_refused(env, refit(env, job.job_id), 400, "JOB_NOT_REFITTABLE", before)


@pytest.mark.parametrize("status", ["pending", "running", "paused"])
def test_slot_holder_is_not_refittable(env: Env, status: str) -> None:
    job_id, finish = hold_slot(env, status)
    try:
        before = state(env)
        assert_refused(env, refit(env, job_id), 400, "JOB_NOT_REFITTABLE", before)
    finally:
        finish()


@pytest.mark.parametrize(
    "job_id",
    ["unknown-job", "", "..", "../jobs", "a/b", "\x00", "a" * 5000, "\ud800"],
    ids=["unknown", "empty", "parent", "relative", "slash", "nul", "long", "surrogate"],
)
def test_missing_job_id(env: Env, job_id: str) -> None:
    other_inputs(env)
    before = state(env)

    response = env.client.post(
        f"{URL}/config/from-job",
        content=json.dumps({"job_id": job_id, "replace": True}),
        headers={"Content-Type": "application/json"},
    )

    assert_refused(env, response, 404, "JOB_NOT_FOUND", before)


@pytest.mark.parametrize(
    "payload",
    [
        "{",
        "[]",
        "3",
        "{}",
        '{"format_version":999}',
        pytest.param("[" * 10000, id="deep-json"),
        pytest.param('{"format_version":-1}', id="negative-version"),
    ],
)
def test_unreadable_job_row(env: Env, payload: str) -> None:
    job = seed_job(env)
    env.store.path_for(job.job_id, "meta").write_text(payload)
    other_inputs(env)
    before = state(env)

    assert_refused(env, refit(env, job.job_id), 404, "JOB_NOT_FOUND", before)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("fingerprint", None, id="null-fingerprint"),
        pytest.param("path", None, id="null-path"),
        pytest.param("filename", 1, id="numeric-filename"),
        pytest.param("source_type", "unknown", id="unknown-source-type"),
        pytest.param("shape", [1], id="short-shape"),
        pytest.param("shape", [1, "2"], id="string-in-shape"),
    ],
)
def test_unreadable_job_data_ref(env: Env, field: str, value: Any) -> None:
    job = seed_job(env)
    path = env.store.path_for(job.job_id, "meta")
    row = read_job_json(path)
    row["data_ref"][field] = value
    write_job_json(path, row)
    other_inputs(env)
    before = state(env)

    assert_refused(env, refit(env, job.job_id), 404, "JOB_NOT_FOUND", before)


def test_replace_is_optional_in_openapi(env: Env) -> None:
    """openapi-typescript treats properties with schema defaults as required."""
    response = env.client.get("/openapi.json")

    assert response.status_code == 200, response.text
    schema = response.json()["components"]["schemas"]["ConfigFromJobRequest"]
    assert "replace" not in schema.get("required", [])
    assert "default" not in schema["properties"]["replace"]


def test_unknown_request_field(env: Env) -> None:
    job = seed_job(env)
    other_inputs(env)
    before = state(env)

    response = env.client.post(
        f"{URL}/config/from-job",
        json={"job_id": job.job_id, "replace": True, "extra": True},
    )

    assert_refused(env, response, 422, "VALIDATION_ERROR", before)


@pytest.mark.parametrize("status", ["pending", "running", "paused"])
def test_workspace_locked(env: Env, status: str) -> None:
    job = seed_job(env)
    other_inputs(env)
    _, finish = hold_slot(env, status)
    before = state(env)
    try:
        assert_refused(env, refit(env, job.job_id), 409, "WORKSPACE_LOCKED", before)
    finally:
        finish()


@pytest.mark.parametrize(
    ("replace", "code"),
    [(False, "WORKSPACE_NOT_EMPTY"), (True, "WORKSPACE_LOCKED")],
)
def test_refit_checks_workspace_before_reading_job_data(
    env: Env, replace: bool, code: str
) -> None:
    """The page asks for confirmation on WORKSPACE_NOT_EMPTY and reports a
    running job on WORKSPACE_LOCKED before any data or result file is read
    (P-0142, design steps 2 and 3).
    """
    job = seed_job(env)
    other_inputs(env)
    Path(job.data_ref.path).unlink()
    finish: Callable[[], None] | None = None
    if replace:
        _, finish = hold_slot(env, "pending")

    try:
        before = state(env)
        assert_refused(env, refit(env, job.job_id, replace=replace), 409, code, before)
    finally:
        if finish is not None:
            finish()


def test_ended_job_still_has_the_slot(env: Env) -> None:
    job = seed_job(env)
    other_inputs(env)
    holder = reserve(env)
    path = env.store.path_for(holder, "meta")
    write_job_json(path, {**read_job_json(path), "status": "completed"})
    assert env.store.active_job_id == holder

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    assert_equal_config(env, job.config, job.data_ref.path)


@pytest.mark.parametrize("existing", ["data", "config"])
@pytest.mark.parametrize("explicit", [False, True])
def test_refit_without_replace(env: Env, existing: str, explicit: bool) -> None:
    job = seed_job(env)
    other_inputs(env)
    if existing == "data":
        env.ws.set_config({})
    else:
        env.ws.dataframe = env.ws.data_ref = None
    before = state(env)

    body: dict[str, Any] = {"job_id": job.job_id}
    if explicit:
        body["replace"] = False
    response = env.client.post(f"{URL}/config/from-job", json=body)

    assert_refused(env, response, 409, "WORKSPACE_NOT_EMPTY", before)
    env.reset()
    response = env.client.post(f"{URL}/config/from-job", json=body)
    assert response.status_code == 200, response.text
    assert_equal_config(env, job.config, job.data_ref.path)
