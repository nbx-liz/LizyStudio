"""P-0140: a Tune refuses unusable Re-tune settings before reserving a job."""

from __future__ import annotations

import json
import math
import re
from typing import Any
from unittest.mock import Mock

import pytest
import yaml
from fastapi.testclient import TestClient
from httpx import Response

from lizystudio.api import workspace as workspace_api
from lizystudio.backends.base import BackendCore
from lizystudio.backends.lizyml.config_compat import parse_re_tune
from lizystudio.services.jobs import Job
from tests.regression.p0119_harness import Env, join_worker
from tests.regression.test_reg_0799_one_tune_store import (
    URL,
    env,
    patch,
    put,
    upload,
    view,
)

__all__ = ["env"]

pytestmark = pytest.mark.integration

THRESHOLD = "boundary_threshold"
ZERO_THRESHOLD = "must be in (0.0, 0.5), got 0.0"
HUGE_HEX = "0x" + "f" * 4000
HUGE = int(HUGE_HEX, 16)
TOO_LARGE = "a value too large to show"


def assert_refused(
    env: Env,
    response: Response,
    before: list[Job],
    expected: list[tuple[str, str]],
) -> None:
    assert response.status_code == 422, (
        "P-0140: an unusable Re-tune setting starts a job"
    )
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    actual = [
        (entry["path"], entry["message"], entry["severity"], entry["suggested_fix"])
        for entry in body["validation_errors"]
    ]
    assert actual == [
        (f"tuning.re_tune.{field}", message, "error", None)
        for field, message in expected
    ]
    assert env.store.list() == before
    assert env.store.active_job_id is None


def assert_started(env: Env, response: Response, before: list[Job]) -> None:
    assert response.status_code == 200, response.text
    after = env.store.list()
    expected_ids = {job.job_id for job in before}
    expected_ids.add(response.json()["job_id"])
    assert {job.job_id for job in after} == expected_ids
    assert len(after) == len(before) + 1
    join_worker(env.client)


def assert_parse_error(re_tune: dict[str, Any], field: str, message: str) -> None:
    with pytest.raises(ValueError) as exc:
        parse_re_tune(re_tune)
    assert str(exc.value) == f"re_tune.{field} {message}"


def re_tune_contexts(field: str) -> list[dict[str, int | bool]]:
    if field == "n_rounds":
        return [{}]
    if field == "n_trials":
        return [{"n_rounds": rounds} for rounds in (1, 2)]
    return [
        {"n_rounds": rounds, "expand_boundary": expand}
        for rounds in (1, 3)
        for expand in (True, False)
    ]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("n_rounds", 0, "must be >= 1, got 0"),
        ("n_rounds", 21, "must be <= 20, got 21"),
        ("n_rounds", 1.5, "must be an integer, got 1.5"),
        ("n_rounds", 2.0, "must be an integer, got 2.0"),
        ("n_rounds", True, "must be an integer, got True"),
        ("n_rounds", None, "must be an integer, got None"),
        ("n_rounds", "3", "must be an integer, got '3'"),
        ("n_trials", 0, "must be >= 1, got 0"),
        ("n_trials", 10001, "must be <= 10000, got 10001"),
        ("n_trials", 5.0, "must be an integer, got 5.0"),
        ("n_trials", True, "must be an integer, got True"),
        ("n_trials", "5", "must be an integer, got '5'"),
        (THRESHOLD, 0, "must be in (0.0, 0.5), got 0.0"),
        (THRESHOLD, 0.5, "must be in (0.0, 0.5), got 0.5"),
        (THRESHOLD, -0.1, "must be in (0.0, 0.5), got -0.1"),
        (THRESHOLD, "0.1", "must be a number, got '0.1'"),
        (THRESHOLD, True, "must be a number, got True"),
    ],
)
def test_unusable_settings(env: Env, field: str, value: Any, message: str) -> None:
    for context in re_tune_contexts(field):
        re_tune = {**context, field: value}
        put(env, {"re_tune": re_tune})
        before = env.store.list()
        response = env.post(f"{URL}/tune")
        assert_refused(env, response, before, [(field, message)])
        assert_parse_error(re_tune, field, message)


@pytest.mark.parametrize(
    ("re_tune", "expected"),
    [
        ({}, (1, {})),
        ({"n_rounds": 1}, (1, {})),
        ({"n_rounds": 20, "n_trials": None}, (20, {})),
        ({"n_trials": 1, THRESHOLD: None}, (1, {"n_trials": 1})),
        ({"n_trials": 10000}, (1, {"n_trials": 10000})),
        ({THRESHOLD: 0.05}, (1, {THRESHOLD: 0.05})),
        (
            {"n_rounds": 2, THRESHOLD: 0.49, "expand_boundary": "no"},
            (2, {THRESHOLD: 0.49, "expand_boundary": True}),
        ),
    ],
)
def test_usable_settings(
    env: Env, re_tune: dict[str, Any], expected: tuple[int, dict[str, Any]]
) -> None:
    put(env, {"re_tune": re_tune})
    before = env.store.list()
    assert_started(env, env.post(f"{URL}/tune"), before)
    assert parse_re_tune(re_tune) == expected


def upload_yaml(env: Env, entries: dict[str, str]) -> None:
    config = {k: v for k, v in env.config.items() if k != "tuning"}
    document = yaml.safe_dump(config) + "tuning:\n  re_tune:\n"
    document += "".join(f"    {field}: {value}\n" for field, value in entries.items())
    # The upload saves before serializing its answer. Read the saved value
    # directly so these checks also cover values that fail JSON serialization.
    client = TestClient(env.client.app, raise_server_exceptions=False)
    client.post(
        f"{URL}/config/upload", files={"file": ("config.yaml", document.encode())}
    )


@pytest.mark.parametrize(
    ("field", "yaml_value", "expected", "message"),
    [
        (THRESHOLD, ".nan", math.nan, "must be in (0.0, 0.5), got nan"),
        (THRESHOLD, ".inf", math.inf, "must be in (0.0, 0.5), got inf"),
        (THRESHOLD, "-.inf", -math.inf, "must be in (0.0, 0.5), got -inf"),
        pytest.param(
            THRESHOLD,
            "1" + "0" * 400,
            10**400,
            "must be in (0.0, 0.5), got " + "1" + "0" * 400,
            id="threshold-overflows-float",
        ),
        *[
            pytest.param(
                field, raw, expected, f"{requirement}, got {TOO_LARGE}", id=case
            )
            for field, upper, type_ in (
                ("n_rounds", "must be <= 20", "must be an integer"),
                ("n_trials", "must be <= 10000", "must be an integer"),
                (THRESHOLD, "must be in (0.0, 0.5)", "must be a number"),
            )
            for raw, expected, requirement, case in (
                (HUGE_HEX, HUGE, upper, f"{field}-huge"),
                (f"[{HUGE_HEX}]", [HUGE], type_, f"{field}-huge-in-list"),
                (
                    f"{{value: {HUGE_HEX}}}",
                    {"value": HUGE},
                    type_,
                    f"{field}-huge-in-dict",
                ),
            )
        ],
        pytest.param(
            "n_rounds",
            f"-{HUGE_HEX}",
            -HUGE,
            f"must be >= 1, got {TOO_LARGE}",
            id="n_rounds-negative-huge",
        ),
        pytest.param(
            "n_trials",
            f"-{HUGE_HEX}",
            -HUGE,
            f"must be >= 1, got {TOO_LARGE}",
            id="n_trials-negative-huge",
        ),
    ],
)
def test_yaml_values(
    env: Env, field: str, yaml_value: str, expected: Any, message: str
) -> None:
    for context in re_tune_contexts(field):
        yaml_context = {key: json.dumps(value) for key, value in context.items()}
        upload_yaml(env, {**yaml_context, field: yaml_value})
        stored = env.ws.config["tuning"]["re_tune"]
        if isinstance(expected, float) and math.isnan(expected):
            assert math.isnan(stored[field])
        else:
            assert stored[field] == expected
        before = env.store.list()
        response = env.post(f"{URL}/tune")
        assert_refused(env, response, before, [(field, message)])
        assert_parse_error(stored, field, message)
        if TOO_LARGE in message:
            actual = response.json()["validation_errors"][0]["message"]
            assert TOO_LARGE in actual
            assert re.search(r"\d{50}", actual) is None


@pytest.mark.parametrize(
    ("trials", "trials_message"),
    [
        ("0", "must be >= 1, got 0"),
        (HUGE_HEX, f"must be <= 10000, got {TOO_LARGE}"),
        (f"[{HUGE_HEX}]", f"must be an integer, got {TOO_LARGE}"),
    ],
    ids=["small", "huge", "huge-in-list"],
)
def test_reports_errors_in_order(env: Env, trials: str, trials_message: str) -> None:
    upload_yaml(env, {"n_rounds": "0", "n_trials": trials, THRESHOLD: "0"})
    before = env.store.list()
    errors = [
        ("n_rounds", "must be >= 1, got 0"),
        ("n_trials", trials_message),
        (THRESHOLD, ZERO_THRESHOLD),
    ]
    assert_refused(env, env.post(f"{URL}/tune"), before, errors)
    assert_parse_error(env.ws.config["tuning"]["re_tune"], *errors[0])


@pytest.mark.parametrize(
    ("entries", "errors"),
    [
        (
            {"n_rounds": "0", "n_trials": "0"},
            [("n_rounds", "must be >= 1, got 0"), ("n_trials", "must be >= 1, got 0")],
        ),
        (
            {"n_rounds": "0", "n_trials": HUGE_HEX},
            [
                ("n_rounds", "must be >= 1, got 0"),
                ("n_trials", "must be <= 10000, got a value too large to show"),
            ],
        ),
        (
            {"n_rounds": "0", "n_trials": f"[{HUGE_HEX}]"},
            [
                ("n_rounds", "must be >= 1, got 0"),
                ("n_trials", "must be an integer, got a value too large to show"),
            ],
        ),
        (
            {"n_rounds": "0", THRESHOLD: "0"},
            [
                ("n_rounds", "must be >= 1, got 0"),
                ("boundary_threshold", "must be in (0.0, 0.5), got 0.0"),
            ],
        ),
        (
            {"n_trials": "0", THRESHOLD: "0"},
            [
                ("n_trials", "must be >= 1, got 0"),
                ("boundary_threshold", "must be in (0.0, 0.5), got 0.0"),
            ],
        ),
    ],
)
def test_reports_exactly_two_errors(
    env: Env, entries: dict[str, str], errors: list[tuple[str, str]]
) -> None:
    upload_yaml(env, entries)
    before = env.store.list()
    assert_refused(env, env.post(f"{URL}/tune"), before, errors)
    assert_parse_error(env.ws.config["tuning"]["re_tune"], *errors[0])


@pytest.mark.parametrize("body_mode", ["with-tuning", "without-tuning", "no-body"])
def test_refusal_does_not_reserve_or_launch(
    env: Env, monkeypatch: pytest.MonkeyPatch, body_mode: str
) -> None:
    reserve = Mock(wraps=env.store.create_and_reserve)
    launch = Mock(wraps=workspace_api.launch_reserved)
    monkeypatch.setattr(env.store, "create_and_reserve", reserve)
    monkeypatch.setattr(workspace_api, "launch_reserved", launch)

    def tune(rounds: int) -> Response:
        tuning = {"re_tune": {"n_rounds": rounds}}
        config = {k: v for k, v in env.config.items() if k != "tuning"}
        if body_mode == "with-tuning":
            config["tuning"] = tuning
        else:
            put(env, tuning)
        if body_mode == "no-body":
            return env.client.post(f"{URL}/tune")
        return env.client.post(f"{URL}/tune", json={"config": config})

    before = env.store.list()
    assert_refused(env, tune(0), before, [("n_rounds", "must be >= 1, got 0")])
    assert reserve.call_count == launch.call_count == 0

    assert_started(env, tune(2), before)
    assert reserve.call_count == launch.call_count == 1


@pytest.mark.parametrize("writer", ["put", "patch", "yaml", "json"])
def test_saving_and_validating_stays_permissive(env: Env, writer: str) -> None:
    put(env, {"re_tune": {THRESHOLD: 0.2}})
    assert view(env)["tuning"]["re_tune"][THRESHOLD] == 0.2

    tuning = {"re_tune": {THRESHOLD: 0}}
    body = {**env.config, "tuning": tuning}
    if writer == "put":
        response = env.client.put(f"{URL}/config", json=body)
    elif writer == "patch":
        response = patch(
            env, {"op": "set", "path": f"tuning.re_tune.{THRESHOLD}", "value": 0}
        )
    elif writer == "yaml":
        response = upload(env, tuning)
    else:
        response = env.client.post(
            f"{URL}/config/upload",
            files={"file": ("config.json", json.dumps(body).encode())},
        )
    assert response.status_code == 200, response.text
    config = view(env)
    assert config["tuning"]["re_tune"][THRESHOLD] == 0

    validated = env.post(f"{URL}/config/validate", json=config)
    assert validated.status_code == 200, validated.text
    assert validated.json()["valid"] is True
    assert all("re_tune" not in entry["path"] for entry in validated.json()["errors"])
    before = env.store.list()
    assert_refused(env, env.post(f"{URL}/tune"), before, [(THRESHOLD, ZERO_THRESHOLD)])


def test_refused_body_is_saved(env: Env) -> None:
    put(env, {"re_tune": {"n_rounds": 2}})
    before = env.store.list()
    re_tune = {"n_rounds": 0, "n_trials": 9}
    body = {**env.config, "tuning": {"re_tune": re_tune}}
    response = env.post(f"{URL}/tune", json={"config": body})
    assert_refused(env, response, before, [("n_rounds", "must be >= 1, got 0")])
    assert view(env)["tuning"]["re_tune"] == re_tune


def test_default_backend_gate_is_permissive(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        type(env.ws.backend), "validate_re_tune", BackendCore.validate_re_tune
    )
    put(env, {"re_tune": {THRESHOLD: 0}})
    before = env.store.list()
    assert_started(env, env.post(f"{URL}/tune"), before)


def test_fit_with_unusable_re_tune_starts(env: Env) -> None:
    put(env, {"re_tune": {THRESHOLD: 0}})
    before = env.store.list()
    assert_started(env, env.post(f"{URL}/fit"), before)
