"""P-0139: each discarded Tune setting is named, with its neighbours kept."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from lizystudio.api import workspace as ws_api
from lizystudio.services.workspace import extract_overrides_from_legacy_tuning
from tests.regression.p0119_harness import Env, env
from tests.regression.test_reg_0799_one_tune_store import (
    URL,
    assert_stores,
    download,
    job_config,
    put,
    stored_pair,
    upload,
    view,
)

__all__ = ["env"]

pytestmark = pytest.mark.integration


def warning_paths(errors: list[dict[str, Any]]) -> list[str]:
    return [
        e["path"]
        for e in errors
        if e["severity"] == "warning" and e["path"].startswith("tuning")
    ]


CASES = [
    ({"model_params": {"learning_rate": 0.1}}, "tuning.model_params"),
    ({"model_params": {}}, "tuning.model_params"),
    ({"model_params": None}, "tuning.model_params"),
    ({"training": {}}, "tuning.training"),
    ({"unknown": None}, "tuning.unknown"),
    ({"optuna": {"space_mode": "merge"}}, "tuning.optuna.space_mode"),
    ({"optuna": {"_private": {}}}, "tuning.optuna._private"),
    ({"evaluation": []}, "tuning.evaluation"),
    ({"evaluation": {"metrics": "auc"}}, "tuning.evaluation.metrics"),
    ({"evaluation": {"unknown": None}}, "tuning.evaluation.unknown"),
    ({"optuna": {"space": {"learning_rate": 1}}}, "tuning.optuna.space.learning_rate"),
    ({"re_tune": 1}, "tuning.re_tune"),
    ({"optuna": {"params": {"timeout": 1.5}}}, "tuning.optuna.params.timeout"),
]


@pytest.mark.parametrize(("extra", "path"), CASES)
@pytest.mark.parametrize("route", ["put", "upload", "validate", "fit", "tune"])
def test_dropped_setting(
    env: Env, route: str, extra: dict, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tuning = dict(extra)
    optuna = dict(tuning.get("optuna", {}))
    optuna["params"] = {**optuna.get("params", {}), "n_trials": 7}
    tuning["optuna"] = optuna
    body = {**env.config, "tuning": tuning}
    if route == "put":
        r = env.client.put(f"{URL}/config", json=body)
        assert r.status_code == 200, r.text
        errors = r.json()["validation_errors"]
    elif route == "upload":
        r = upload(env, tuning)
        assert r.status_code == 200, r.text
        errors = r.json()["validation_errors"]
    elif route == "validate":
        r = env.post(f"{URL}/config/validate", json=body)
        assert r.status_code == 200 and r.json()["valid"], r.text
        errors = r.json()["errors"]
    else:
        validate = ws_api.validate_config
        captured = []

        def capture(ws: Any, config: dict) -> list:
            errors = validate(ws, config)
            if config == body:
                captured.extend(errors)
            return errors

        monkeypatch.setattr(ws_api, "validate_config", capture)
        job = job_config(env, route, json={"config": body})
        errors = captured
        if route == "fit":
            assert "tuning" not in job
        else:
            defaults = env.ws.backend.get_tuning_defaults("binary")
            assert job["tuning"] == {
                "optuna": {
                    "params": {"n_trials": 7, "timeout": None},
                    "space": defaults.space,
                },
                "evaluation": {"metrics": defaults.evaluation_metrics},
            }
    assert warning_paths(errors) == [path]
    warning = next(e for e in errors if e["path"] == path)
    assert warning["suggested_fix"] is None
    assert "LizyStudio does not use" in warning["message"]
    if route != "validate":
        assert_stores(env, None, {"n_trials": 7})


@pytest.mark.parametrize(
    ("tuning", "raw", "overrides"),
    [
        (None, None, {}),
        ({}, None, {}),
        ({"optuna": {}}, None, {}),
        ({"optuna": {"params": {}, "space": {}}}, None, {}),
        ({"evaluation": None, "re_tune": None}, None, {}),
        ({"evaluation": {}, "re_tune": {}}, {"re_tune": {}}, {}),
        ({"evaluation": {"metrics": None}}, None, {}),
        ({"evaluation": {"metrics": []}}, None, {"evaluation_metrics": []}),
    ],
)
@pytest.mark.parametrize("route", ["put", "upload", "validate"])
def test_empty_forms(
    env: Env, tuning: Any, raw: Any, overrides: dict, route: str
) -> None:
    put(env, {"optuna": {"params": {"n_trials": 7}}})
    before = stored_pair(env)
    body = {**env.config, "tuning": tuning}
    if route == "upload":
        r = upload(env, tuning)
    elif route == "validate":
        r = env.post(f"{URL}/config/validate", json=body)
    else:
        r = env.client.put(f"{URL}/config", json=body)
    assert r.status_code == 200, r.text
    if route == "validate":
        assert r.json()["valid"]
        assert warning_paths(r.json()["errors"]) == []
        assert stored_pair(env) == before
    else:
        assert warning_paths(r.json()["validation_errors"]) == []
        assert_stores(env, raw, overrides)
        expected = dict(raw or {})
        if "evaluation_metrics" in overrides:
            expected["evaluation"] = {"metrics": overrides["evaluation_metrics"]}
        for config in (view(env), download(env)):
            assert config.get("tuning") == (expected or None)
            assert ("tuning" in config) == bool(expected)


def test_validate_uses_view(env: Env) -> None:
    put(env, None)
    r = env.client.put(f"{URL}/config/tuning-overrides", json={"n_trials": None})
    assert r.status_code == 200, r.text
    r = env.post(f"{URL}/config/validate")
    assert not r.json()["valid"]
    assert "tuning.optuna.params.n_trials" in [e["path"] for e in r.json()["errors"]]
    env.reset()
    r = env.client.put(f"{URL}/config/tuning-overrides", json={"n_trials": 7})
    assert r.status_code == 200
    for r in [
        env.post(f"{URL}/config/validate"),
        env.client.get(f"{URL}/config/download"),
    ]:
        assert (r.status_code, r.json()["code"]) == (400, "WORKSPACE_NO_CONFIG")


@pytest.mark.parametrize(
    "tuning",
    [
        "bad",
        {"optuna": None},
        {"optuna": {"params": None}},
        {"optuna": {"params": {"unknown": 1}}},
        {"optuna": {"space": None}},
        {"optuna": {"space": "bad"}},
        {"optuna": {"space_mode": "bad"}},
    ],
)
@pytest.mark.parametrize("route", ["put", "upload", "fit", "tune"])
def test_backend_rejection_suppresses_drop_warnings(
    env: Env, tuning: Any, route: str
) -> None:
    put(
        env,
        {
            "optuna": {"params": {"n_trials": 7}},
            "re_tune": {"n_rounds": 2, "n_trials": 1},
        },
    )
    before = stored_pair(env)
    assert before[0]["tuning"] == {"re_tune": {"n_rounds": 2, "n_trials": 1}}
    assert before[1] == {"n_trials": 7}
    body = {**env.config, "tuning": tuning}
    if isinstance(tuning, dict):
        body["tuning"] = {
            **tuning,
            "model_params": {},
            "re_tune": {"n_rounds": 3, "n_trials": 2},
        }
    r = env.post(f"{URL}/config/validate", json=body)
    assert r.status_code == 200 and not r.json()["valid"], r.text
    assert warning_paths(r.json()["errors"]) == []
    assert any(e["severity"] == "error" for e in r.json()["errors"])
    assert stored_pair(env) == before
    if route == "put":
        r = env.client.put(f"{URL}/config", json=body)
    elif route == "upload":
        r = upload(env, body["tuning"])
    else:
        r = env.post(f"{URL}/{route}", json={"config": body})
    assert r.status_code == 422, r.text
    assert warning_paths(r.json()["validation_errors"]) == []
    assert stored_pair(env) == before
    assert env.store.list() == []


@pytest.mark.parametrize(("trials", "expected"), [("7", 7), (True, 1)])
def test_convertible_values_are_kept(env: Env, trials: Any, expected: int) -> None:
    body = {**env.config, "tuning": {"optuna": {"params": {"n_trials": trials}}}}
    r = env.client.put(f"{URL}/config", json=body)
    assert r.status_code == 200, r.text
    assert warning_paths(r.json()["validation_errors"]) == []
    assert_stores(env, None, {"n_trials": expected})
    assert type(env.ws.tuning_overrides.n_trials) is int


def test_multiple_drops_use_the_same_extraction() -> None:
    row = {"type": "float", "low": 0.01, "high": 0.1}
    overrides, dropped = extract_overrides_from_legacy_tuning(
        {
            1: {},
            "optuna": {
                "params": {"n_trials": 7, "timeout": 1.5, "unknown": None},
                "space": {"learning_rate": row, "bad": None, "bad_dict": {1: 2}},
                "_unknown": {},
            },
            "evaluation": {"metrics": ["auc"], "unknown": None},
            "re_tune": 1,
        }
    )
    assert dropped == [
        "tuning.1",
        "tuning.optuna._unknown",
        "tuning.optuna.params.timeout",
        "tuning.optuna.params.unknown",
        "tuning.optuna.space.bad",
        "tuning.optuna.space.bad_dict",
        "tuning.evaluation.unknown",
        "tuning.re_tune",
    ]
    assert overrides.model_dump(exclude_unset=True) == {
        "n_trials": 7,
        "space": {"learning_rate": row},
        "evaluation_metrics": ["auc"],
    }


@pytest.mark.parametrize(
    ("tuning", "dropped_path", "expected"),
    [
        ("x", "tuning", {}),
        (
            {"optuna": 1, "evaluation": {"metrics": ["auc"]}},
            "tuning.optuna",
            {"evaluation_metrics": ["auc"]},
        ),
        (
            {"optuna": {"params": 1}, "evaluation": {"metrics": ["auc"]}},
            "tuning.optuna.params",
            {"evaluation_metrics": ["auc"]},
        ),
        (
            {"optuna": {"space": 1, "params": {"n_trials": 7}}},
            "tuning.optuna.space",
            {"n_trials": 7},
        ),
    ],
)
def test_malformed_container_is_named_once(
    tuning: Any, dropped_path: str, expected: dict
) -> None:
    overrides, dropped = extract_overrides_from_legacy_tuning(tuning)
    assert dropped == [dropped_path]
    assert overrides.model_dump(exclude_unset=True) == expected


def test_workspace_findings_do_not_suppress_drops(env: Env) -> None:
    regression = env.client.get(
        f"{URL}/config/defaults?task=regression&target=target"
    ).json()
    regression["evaluation"] = {"metrics": ["mape"]}
    regression["tuning"] = {"model_params": {}}
    env.ws.dataframe = pd.DataFrame({"target": [0] * 60})
    r = env.post(f"{URL}/config/validate", json=regression)
    assert r.status_code == 200 and r.json()["valid"], r.text
    assert [(e["path"], e["severity"]) for e in r.json()["errors"]] == [
        ("evaluation.metrics", "warning"),
        ("tuning.model_params", "warning"),
    ]
    regression["split"]["n_splits"] = 61
    r = env.post(f"{URL}/config/validate", json=regression)
    assert not r.json()["valid"]
    assert [(e["path"], e["severity"]) for e in r.json()["errors"]] == [
        ("split.n_splits", "error"),
        ("evaluation.metrics", "warning"),
        ("tuning.model_params", "warning"),
    ]
