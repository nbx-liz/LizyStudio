"""P-0139: one Tune intent store through the real config and launch routes."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from lizystudio.services.workspace import (
    absorb_legacy_tuning,
    get_legacy_config_view,
    get_tuning_snapshot,
)
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker
from tests.regression.test_reg_0843_workspace_lock import (
    multipart,
    reserve,
    send_in_two_parts,
)
from tests.regression.test_reg_734_retune_write_matrix import _wait_terminal

__all__ = ["env"]

pytestmark = pytest.mark.integration

URL = "/api/workspace"
RE_TUNE = {"n_rounds": 2, "n_trials": 1}
OLD_TUNING = {"optuna": {"params": {"n_trials": 7}}, "re_tune": RE_TUNE}
ABSENT = object()


def put(env: Env, tuning: Any) -> dict[str, Any]:
    body = {k: v for k, v in env.config.items() if k != "tuning"}
    if tuning is not ABSENT:
        body["tuning"] = tuning
    r = env.client.put(f"{URL}/config", json=body)
    assert r.status_code == 200, r.text
    return r.json()["config"]


def upload(env: Env, tuning: Any) -> Any:
    body = {k: v for k, v in env.config.items() if k != "tuning"}
    if tuning is not ABSENT:
        body["tuning"] = tuning
    return env.client.post(
        f"{URL}/config/upload",
        files={"file": ("config.yaml", yaml.safe_dump(body).encode())},
    )


def patch(env: Env, *ops: dict[str, Any]) -> Any:
    return env.client.patch(f"{URL}/config", json={"ops": list(ops)})


def job_config(env: Env, kind: str = "tune", **kwargs: Any) -> dict[str, Any]:
    r = env.post(f"{URL}/{kind}", **kwargs)
    assert r.status_code == 200, r.text
    job = env.store.get(r.json()["job_id"])
    assert job is not None
    config = job.config
    join_worker(env.client)
    return config


def view(env: Env) -> dict[str, Any]:
    return env.client.get(f"{URL}/config").json()


def download(env: Env) -> dict[str, Any]:
    r = env.client.get(f"{URL}/config/download")
    assert r.status_code == 200, r.text
    return yaml.safe_load(r.text)


def assert_stores(env: Env, raw: Any, overrides: dict[str, Any]) -> None:
    assert env.ws.config.get("tuning") == raw
    assert env.ws.tuning_overrides is not None
    assert env.ws.tuning_overrides.model_dump(exclude_unset=True) == overrides


def stored_pair(env: Env) -> tuple[dict, dict | None]:
    overrides = env.ws.tuning_overrides
    return copy.deepcopy(
        (
            env.ws.config,
            overrides.model_dump(exclude_unset=True) if overrides is not None else None,
        )
    )


@pytest.mark.parametrize(
    ("operation", "trials", "timeout", "re_tune"),
    [
        ("put", 7, None, None),
        ("round_trip", 7, None, RE_TUNE),
        ("fresh_import", 11, None, None),
        ("replace_import", 11, None, None),
        ("absent_import", None, None, None),
        ("patch_trials", 13, None, None),
        ("patch_timeout", 7, 30, None),
    ],
)
def test_three_reads(
    env: Env, operation: str, trials: int | None, timeout: int | None, re_tune: Any
) -> None:
    if operation == "round_trip":
        put(env, OLD_TUNING)
        exported = download(env)
        put(env, None)
        r = env.client.post(
            f"{URL}/config/upload",
            files={"file": ("config.yaml", yaml.safe_dump(exported).encode())},
        )
        assert r.status_code == 200, r.text
    elif operation in ("fresh_import", "replace_import", "absent_import"):
        if operation != "fresh_import":
            put(env, OLD_TUNING)
        r = upload(
            env,
            ABSENT
            if operation == "absent_import"
            else {"optuna": {"params": {"n_trials": 11}}},
        )
        assert r.status_code == 200, r.text
    else:
        put(env, {"optuna": {"params": {"n_trials": 7}}})
        if operation.startswith("patch"):
            field, value = (
                ("n_trials", 13) if operation == "patch_trials" else ("timeout", 30)
            )
            r = patch(
                env,
                {"op": "set", "path": f"tuning.optuna.params.{field}", "value": value},
            )
            assert r.status_code == 200, r.text

    expected: dict[str, Any] = {}
    if trials is not None:
        params = {"n_trials": trials}
        if timeout is not None:
            params["timeout"] = timeout
        expected["optuna"] = {"params": params}
    if re_tune is not None:
        expected["re_tune"] = re_tune
    for config in (view(env), download(env)):
        assert config.get("tuning") == (expected or None)
    assert download(env) == view(env)
    actual = job_config(env)["tuning"]
    assert actual["optuna"]["params"]["n_trials"] == (trials or 50)
    assert actual["optuna"]["params"]["timeout"] == timeout
    assert actual.get("re_tune") == re_tune


@pytest.mark.parametrize("route", ["put", "patch", "upload", "fit", "tune"])
@pytest.mark.parametrize(
    ("tuning", "raw", "overrides"),
    [
        (ABSENT, {"re_tune": RE_TUNE}, {"n_trials": 7}),
        (None, None, {}),
        ({}, None, {}),
        ({"optuna": {"params": {"n_trials": 11}}}, None, {"n_trials": 11}),
        ({"re_tune": {}}, {"re_tune": {}}, {}),
        (
            {"model_params": {}, "optuna": {"params": {"timeout": 30}}},
            None,
            {"timeout": 30},
        ),
    ],
    ids=["absent", "null", "empty", "values", "retune", "unsupported"],
)
def test_write_matrix(
    env: Env, route: str, tuning: Any, raw: Any, overrides: dict
) -> None:
    put(env, OLD_TUNING)
    body = {k: v for k, v in env.config.items() if k != "tuning"}
    if tuning is not ABSENT:
        body["tuning"] = tuning
    if route == "put":
        put(env, tuning)
    elif route == "upload":
        r = upload(env, tuning)
        assert r.status_code == 200, r.text
        if tuning is ABSENT:
            raw, overrides = None, {}
    elif route == "patch":
        ops = [{"op": "set", "path": "training.seed", "value": 5}]
        if tuning is not ABSENT:
            ops.append({"op": "set", "path": "tuning", "value": tuning})
        r = patch(env, *ops)
        assert r.status_code == 200, r.text
    else:
        job = job_config(env, route, json={"config": body})
        if route == "fit":
            assert job.get("tuning") == raw
        else:
            assert job["tuning"].get("re_tune") == (raw or {}).get("re_tune")
            assert job["tuning"]["optuna"]["params"]["n_trials"] == overrides.get(
                "n_trials", 50
            )
            assert job["tuning"]["optuna"]["params"]["timeout"] == overrides.get(
                "timeout"
            )
            assert "model_params" not in job["tuning"]
    assert_stores(env, raw, overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"timeout": 30},
        {"n_trials": 11, "timeout": None},
        {"space": {}, "evaluation_metrics": None, "direction": "maximize"},
    ],
)
def test_flat_write_and_reset(env: Env, overrides: dict) -> None:
    put(env, OLD_TUNING)
    r = env.client.put(f"{URL}/config/tuning-overrides", json=overrides)
    assert r.status_code == 200, r.text
    assert_stores(env, {"re_tune": RE_TUNE}, overrides)
    env.reset()
    assert env.ws.config == {}
    assert env.ws.tuning_overrides is None


@pytest.mark.parametrize(
    "path",
    ["training.seed", "tuning.optuna.space.x", "tuning.optuna.params.n_trials.x"],
)
def test_unchanged_tuning_keeps_intent(env: Env, path: str) -> None:
    put(env, OLD_TUNING)
    r = env.client.put(
        f"{URL}/config/tuning-overrides",
        json={
            "n_trials": 7,
            "space": {},
            "evaluation_metrics": None,
            "direction": "maximize",
        },
    )
    assert r.status_code == 200
    before = env.ws.tuning_overrides
    r = patch(env, {"op": "unset", "path": path})
    assert r.status_code == 200, r.text
    assert env.ws.tuning_overrides is before
    assert_stores(
        env,
        {"re_tune": RE_TUNE},
        {
            "n_trials": 7,
            "space": {},
            "evaluation_metrics": None,
            "direction": "maximize",
        },
    )


def test_patch_absent_to_null_clears_hidden_intent(env: Env) -> None:
    put(env, ABSENT)
    r = env.client.put(
        f"{URL}/config/tuning-overrides", json={"space": {}, "evaluation_metrics": None}
    )
    assert r.status_code == 200, r.text
    assert "tuning" not in view(env)
    assert_stores(env, None, {"space": {}, "evaluation_metrics": None})

    r = patch(env, {"op": "set", "path": "tuning", "value": None})
    assert r.status_code == 200, r.text
    assert "tuning" not in env.ws.config
    assert env.ws.tuning_overrides is not None
    assert env.ws.tuning_overrides.model_fields_set == set()


def test_patch_merge_and_unset(env: Env) -> None:
    put(env, {**OLD_TUNING, "evaluation": {"metrics": ["auc"]}})
    for path, value, expected in [
        (
            "tuning.optuna.params",
            {"timeout": 30},
            {"n_trials": 7, "timeout": 30, "evaluation_metrics": ["auc"]},
        ),
        (
            "tuning",
            {"optuna": {"params": {"timeout": 30}}},
            {"timeout": 30, "evaluation_metrics": ["auc"]},
        ),
    ]:
        r = patch(env, {"op": "merge", "path": path, "value": value})
        assert r.status_code == 200, r.text
        assert_stores(env, {"re_tune": RE_TUNE}, expected)
    r = patch(env, {"op": "set", "path": "tuning.optuna.params.n_trials", "value": 13})
    assert r.status_code == 200
    assert_stores(
        env,
        {"re_tune": RE_TUNE},
        {"n_trials": 13, "timeout": 30, "evaluation_metrics": ["auc"]},
    )
    r = patch(env, {"op": "unset", "path": "tuning.optuna.params.n_trials"})
    assert r.status_code == 200
    assert_stores(
        env, {"re_tune": RE_TUNE}, {"timeout": 30, "evaluation_metrics": ["auc"]}
    )
    r = patch(env, {"op": "set", "path": "tuning.re_tune.n_trials", "value": True})
    assert r.status_code == 200
    assert env.ws.config["tuning"]["re_tune"]["n_trials"] is True
    r = patch(env, {"op": "unset", "path": "tuning"})
    assert r.status_code == 200
    assert_stores(env, None, {})


@pytest.mark.parametrize(
    "task_op",
    [
        {"op": "set", "path": "task", "value": "regression"},
        {"op": "unset", "path": "task"},
    ],
)
def test_patch_direction_uses_patched_task(env: Env, task_op: dict) -> None:
    put(env, OLD_TUNING)
    r = patch(
        env,
        task_op,
        {"op": "set", "path": "tuning.optuna.params.direction", "value": "maximize"},
    )
    assert r.status_code == 200, r.text
    assert_stores(env, {"re_tune": RE_TUNE}, {"n_trials": 7, "direction": "maximize"})


@pytest.mark.parametrize("inverted", [False, True])
def test_export_import(env: Env, inverted: bool) -> None:
    original = put(
        env,
        {
            "optuna": {
                "params": {"n_trials": 7, "timeout": 30},
                "space": {
                    "learning_rate": {
                        "type": "float",
                        "low": 0.2 if inverted else 0.01,
                        "high": 0.1,
                    },
                },
            },
            "evaluation": {"metrics": ["auc", {"precision_at_k": {"k": 5}}]},
            "re_tune": RE_TUNE,
        },
    )
    assert view(env) == original
    exported = env.client.get(f"{URL}/config/download")
    assert exported.status_code == 200, exported.text
    assert yaml.safe_load(exported.content) == original

    def tune_result() -> Any:
        if not inverted:
            return job_config(env)["tuning"]
        r = env.post(f"{URL}/tune")
        assert r.status_code == 422, r.text
        assert not env.store.list()
        errors = r.json()["validation_errors"]
        matching = [
            e for e in errors if e["path"] == "tuning.optuna.space.learning_rate"
        ]
        assert len(matching) == 1
        assert matching[0]["message"]
        return matching

    first = tune_result()
    put(
        env,
        {
            "optuna": {
                "params": {"n_trials": 11, "timeout": 60},
                "space": {"learning_rate": {"type": "float", "low": 0.02, "high": 0.3}},
            },
            "evaluation": {"metrics": ["logloss"]},
            "re_tune": {"n_rounds": 3, "n_trials": 2},
        },
    )
    r = env.client.post(
        f"{URL}/config/upload",
        files={"file": ("config.yaml", exported.content)},
    )
    assert r.status_code == 200, r.text
    assert view(env) == original
    assert json.dumps(view(env)) == json.dumps(original)
    assert tune_result() == first


def test_export_import_preserves_metric_key_order(env: Env) -> None:
    csv = env.tmp_path / "regression.csv"
    csv.write_text("x,target\n" + "".join(f"{i},{i * 2 + 1}\n" for i in range(60)))
    assert env.post(f"{URL}/data/path", json={"path": str(csv)}).status_code == 200
    body = env.client.get(f"{URL}/config/defaults?task=regression&target=target").json()
    body["tuning"] = {
        "optuna": {"params": {"n_trials": 7, "timeout": 30, "direction": "maximize"}},
        "evaluation": {"metrics": [{"rmse": {}, "r2": {}}]},
    }
    r = env.client.put(f"{URL}/config", json=body)
    assert r.status_code == 200, r.text
    original = view(env)
    assert original["tuning"] == body["tuning"]
    exported = env.client.get(f"{URL}/config/download")
    assert exported.status_code == 200, exported.text
    body["tuning"] = {
        "optuna": {"params": {"n_trials": 11, "timeout": 60}},
        "evaluation": {"metrics": ["mae"]},
    }
    r = env.client.put(f"{URL}/config", json=body)
    assert r.status_code == 200, r.text
    assert view(env) != original
    r = env.client.post(
        f"{URL}/config/upload", files={"file": ("config.yaml", exported.content)}
    )
    assert r.status_code == 200, r.text
    assert view(env) == original
    assert json.dumps(view(env)) == json.dumps(original)


def test_absorption_is_pure_and_view_is_defensive(env: Env) -> None:
    put(env, OLD_TUNING)
    before = stored_pair(env)
    result = absorb_legacy_tuning(
        env.ws, {**env.config, "tuning": {"optuna": {"params": {"n_trials": 11}}}}
    )
    assert stored_pair(env) == before
    raw, overrides = result
    assert raw == {k: v for k, v in env.config.items() if k != "tuning"}
    assert overrides.model_dump(exclude_unset=True) == {"n_trials": 11}
    returned = get_legacy_config_view(env.ws)
    returned["training"]["seed"] = 999
    returned["tuning"]["re_tune"]["n_rounds"] = 999
    assert stored_pair(env) == before
    body = {k: v for k, v in env.config.items() if k != "tuning"}
    raw, overrides = absorb_legacy_tuning(env.ws, body)
    assert raw == {**body, "tuning": {"re_tune": RE_TUNE}}
    assert overrides is env.ws.tuning_overrides
    env.reset()
    raw, overrides = absorb_legacy_tuning(env.ws, body)
    assert raw == body
    assert overrides is None
    assert stored_pair(env) == ({}, None)


def test_nested_view_and_snapshot_do_not_share_state(env: Env) -> None:
    tuning = {
        "evaluation": {"metrics": [{"precision_at_k": {"k": 5}}]},
        "optuna": {
            "space": {"boosting": {"type": "categorical", "choices": ["gbdt", "dart"]}}
        },
    }
    put(env, tuning)
    before = stored_pair(env)
    response = get_legacy_config_view(env.ws)
    response["tuning"]["evaluation"]["metrics"][0]["precision_at_k"]["k"] = 999
    response["tuning"]["optuna"]["space"]["boosting"]["choices"].append("extra")
    snap = get_tuning_snapshot(env.ws)
    snap["tuning_overrides"]["evaluation_metrics"][0]["precision_at_k"]["k"] = 999
    snap["tuning_effective"]["space"]["boosting"]["choices"].append("extra")
    assert stored_pair(env) == before


def test_empty_metrics_are_stored_but_not_materialized_in_job(env: Env) -> None:
    put(env, {"optuna": {"params": {"n_trials": 7}}, "evaluation": {"metrics": []}})
    assert_stores(env, None, {"n_trials": 7, "evaluation_metrics": []})
    assert view(env)["tuning"]["evaluation"] == {"metrics": []}
    assert download(env) == view(env)
    tuning = job_config(env)["tuning"]
    assert "evaluation" not in tuning
    assert tuning["optuna"]["params"]["n_trials"] == 7


@pytest.mark.parametrize(
    "op",
    [
        {"op": [], "path": "tuning"},
        {"op": "set", "path": 7},
        {"op": "bad", "path": "tuning"},
    ],
)
def test_patch_refusal_keeps_pair(env: Env, op: dict) -> None:
    put(env, OLD_TUNING)
    original = stored_pair(env)
    r = patch(env, {"op": "unset", "path": "tuning"}, op)
    assert (r.status_code, r.json()["code"]) == (422, "INVALID_PATCH")
    assert stored_pair(env) == original


@pytest.mark.parametrize(
    "route", ["put", "patch", "upload", "overrides", "fit", "tune"]
)
@pytest.mark.parametrize("cause", ["locked", "reset"])
def test_presave_conflict_keeps_pair(env: Env, route: str, cause: str) -> None:
    put(env, OLD_TUNING)
    before = stored_pair(env)
    assert before[0]["tuning"] == {"re_tune": RE_TUNE}
    assert before[1] == {"n_trials": 7}
    tuning = {"optuna": {"params": {"n_trials": 11}}, "re_tune": {"n_rounds": 3}}
    candidate = {**env.config, "tuning": tuning}
    method, path, payload = {
        "put": ("PUT", "config", candidate),
        "patch": (
            "PATCH",
            "config",
            {"ops": [{"op": "set", "path": "tuning", "value": tuning}]},
        ),
        "upload": ("POST", "config/upload", candidate),
        "overrides": (
            "PUT",
            "config/tuning-overrides",
            {"n_trials": 11, "timeout": 30},
        ),
        "fit": ("POST", "fit", {"config": candidate}),
        "tune": ("POST", "tune", {"config": candidate}),
    }[route]
    content = json.dumps(payload).encode()
    if route == "upload":
        content_type, content = multipart("config.json", content)
    else:
        content_type = "application/json"
    if cause == "locked":
        reserve(env)
        response = env.client.request(
            method,
            f"{URL}/{path}",
            content=content,
            headers={"content-type": content_type},
        )
        code = "JOB_CONFLICT" if route in ("fit", "tune") else "WORKSPACE_LOCKED"
        assert (response.status_code, response.json()["code"]) == (409, code)
        assert stored_pair(env) == before
    else:
        gate = Gate()
        call = Call(
            lambda: send_in_two_parts(
                env, method, f"{URL}/{path}", content_type, content, gate
            )
        )
        gate.wait_reached()
        env.reset()
        gate.release.set()
        status, answer = call.result()
        assert (status, answer["code"]) == (409, "WORKSPACE_RESET")
        assert stored_pair(env) == ({}, None)


@pytest.mark.parametrize("route", ["fit", "tune"])
def test_later_launch_refusal_keeps_accepted_pair(env: Env, route: str) -> None:
    put(env, OLD_TUNING)
    tuning = {
        "optuna": {"params": {"n_trials": 11}},
        "re_tune": {"n_rounds": 3},
    }
    expected = {"n_trials": 11}
    if route == "fit":
        env.ws.dataframe = env.ws.data_ref = None
    else:
        row = {"type": "float", "low": 0.5, "high": 0.01}
        tuning["optuna"]["space"] = {"learning_rate": row}
        expected["space"] = {"learning_rate": row}
    r = env.post(f"{URL}/{route}", json={"config": {**env.config, "tuning": tuning}})
    assert (r.status_code, r.json()["code"]) == (
        (400, "WORKSPACE_NO_DATA") if route == "fit" else (422, "VALIDATION_ERROR")
    )
    assert stored_pair(env) == (
        {**env.config, "tuning": {"re_tune": {"n_rounds": 3}}},
        expected,
    )
    assert env.store.list() == []


def test_explicit_direction_and_lizyml_refusal(
    client: TestClient, tmp_path: Path
) -> None:
    csv = tmp_path / "regression.csv"
    csv.write_text("x,target\n" + "".join(f"{i},{i * 2 + 1}\n" for i in range(60)))
    assert client.post(f"{URL}/data/path", json={"path": str(csv)}).status_code == 200
    body = client.get(f"{URL}/config/defaults?task=regression&target=target").json()
    body["evaluation"] = {"metrics": ["r2"]}
    body["tuning"] = {"optuna": {"params": {"n_trials": 2, "direction": "minimize"}}}
    assert client.put(f"{URL}/config", json=body).status_code == 200
    # A freshly absorbed direction agreeing with the Tune default is dropped.
    assert (
        "direction"
        not in client.get(f"{URL}/config").json()["tuning"]["optuna"]["params"]
    )
    r = client.put(
        f"{URL}/config/tuning-overrides", json={"n_trials": 2, "direction": "maximize"}
    )
    assert r.status_code == 200
    view = client.get(f"{URL}/config").json()
    changed = copy.deepcopy(view)
    changed["tuning"]["optuna"]["params"]["n_trials"] = 3
    r = client.put(f"{URL}/config", json=changed)
    assert r.status_code == 200
    assert r.json()["config"]["tuning"]["optuna"]["params"]["direction"] == "maximize"
    failures = []
    for payload in (None, {"config": r.json()["config"]}):
        r = client.post(f"{URL}/tune", json=payload)
        assert r.status_code == 200, r.text
        job = _wait_terminal(client, r.json()["job_id"])
        assert job["status"] == "failed", job
        failures.append(job["error"])
        join_worker(client)
    assert failures[0] == failures[1]
    assert "direction" in failures[0].lower()


def test_derived_direction_requires_same_explicit_value(env: Env) -> None:
    for current, expected in [
        ("minimize", {}),
        ("maximize", {"direction": "maximize"}),
    ]:
        response = env.client.put(
            f"{URL}/config/tuning-overrides", json={"direction": current}
        )
        assert response.status_code == 200, response.text
        assert stored_pair(env)[1] == {"direction": current}
        put(env, {"optuna": {"params": {"direction": "maximize"}}})
        assert_stores(env, None, expected)
