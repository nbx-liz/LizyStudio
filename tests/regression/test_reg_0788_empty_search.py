"""P-0123: only a new Tune launch requires rows that can be searched."""

from __future__ import annotations

from typing import Any, cast

import pandas as pd
import pytest

from lizystudio.api import workspace as ws_api
from lizystudio.backends.base import BackendAdapter, BackendCore
from lizystudio.backends.lizyml import LizyMLAdapter
from lizystudio.backends.lizyml_ui_schema import _SEARCH_SPACE_CATALOG
from lizystudio.backends.types import TuningDefaults, TuningOverrides
from tests.lifecycle_seed import reserve_for_launch
from tests.regression.p0119_harness import (
    Call,
    Env,
    Gate,
    join_worker,
    seed_persisted_job,
)
from tests.regression.test_reg_0799_one_tune_store import URL, env, job_config, put
from tests.test_retune_api import _make_completed_tune_job, _make_failed_tune_job

__all__ = ["env"]

pytestmark = pytest.mark.integration

FIXED = {"type": "fixed"}
RATE = {"type": "float", "low": 0.01, "high": 0.1}
ALL_FIXED = {
    row["key"]: FIXED
    for row in _SEARCH_SPACE_CATALOG
    if row.get("default_mode") in ("range", "choice")
}


def test_all_fixed_can_be_saved_but_cannot_launch(env: Env) -> None:
    put(env, {"optuna": {"space": ALL_FIXED}})
    response = env.post(f"{URL}/tune")
    paths = [e["path"] for e in response.json().get("validation_errors", [])]
    assert paths == ["tuning.optuna.space"], (
        "P-0123: the refusal does not name the empty search"
    )
    assert_empty_search(env, response)

    put(env, {"optuna": {"space": {**ALL_FIXED, "learning_rate": RATE}}})
    assert job_config(env)["tuning"]["optuna"]["space"] == {"learning_rate": RATE}


def assert_empty_search(env: Env, response: Any) -> None:
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    (error,) = body["validation_errors"]
    assert error["path"] == "tuning.optuna.space"
    assert error["severity"] == "error"
    assert "searches no row" in error["message"]
    assert "Range or Choice" in error["suggested_fix"]
    assert env.store.list() == []
    assert env.store.active_job_id is None


@pytest.mark.parametrize(
    ("space", "reason"),
    [
        (ALL_FIXED, "searches no row"),
        ({"early_stopping_rounds": FIXED}, "both set the lizyml parameter"),
    ],
)
def test_search_checks_use_the_launch_view(
    env: Env, monkeypatch: pytest.MonkeyPatch, space: dict[str, Any], reason: str
) -> None:
    put(env, {"optuna": {"space": space}})
    gate = Gate()
    monkeypatch.setattr(
        ws_api,
        "materialize_tuning_for_job",
        gate.wrap(ws_api.materialize_tuning_for_job),
    )
    launch = Call(lambda: env.post(f"{URL}/tune"))
    gate.wait_reached()
    # Remove the marks from the live workspace after the launch took its view.
    put(env, {"optuna": {"space": {"learning_rate": RATE}}})
    gate.release.set()

    response = launch.result()
    assert response.status_code == 422, response.text
    (error,) = response.json()["validation_errors"]
    assert reason in error["message"]
    assert env.store.list() == []


def test_launch_body_decides_which_rows_are_searched(env: Env) -> None:
    put(env, {"optuna": {"space": {"learning_rate": RATE}}})
    response = env.post(
        f"{URL}/tune",
        json={"config": {**env.config, "tuning": {"optuna": {"space": ALL_FIXED}}}},
    )
    assert_empty_search(env, response)

    put(env, {"optuna": {"space": ALL_FIXED}})
    space = {**ALL_FIXED, "learning_rate": RATE}
    launched = job_config(
        env,
        json={"config": {**env.config, "tuning": {"optuna": {"space": space}}}},
    )
    assert launched["tuning"]["optuna"]["space"] == {"learning_rate": RATE}


@pytest.mark.parametrize("switch", ["model", "model.params", "early_stopping"])
@pytest.mark.parametrize(
    ("enabled", "include_rate"), [(False, False), (True, False), (False, True)]
)
def test_only_wire_rows_count(
    env: Env, switch: str, enabled: bool, include_rate: bool
) -> None:
    if switch == "early_stopping":
        env.config["training"]["early_stopping"]["enabled"] = enabled
        dependent = {"early_stopping.rounds", "validation_ratio"}
    else:
        model = env.config["model"]
        target = model if switch == "model" else model["params"]
        target["auto_num_leaves"] = enabled
        dependent = {"num_leaves_ratio"}
    space = {key: mark for key, mark in ALL_FIXED.items() if key not in dependent}
    if include_rate:
        space["learning_rate"] = RATE
    put(env, {"optuna": {"space": space}})

    if enabled or include_rate:
        job_config(env)
    else:
        assert_empty_search(env, env.post(f"{URL}/tune"))


def test_catalog_only_row_is_dropped_on_the_wire(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = env.ws.backend.get_tuning_defaults("binary")
    monkeypatch.setattr(
        env.ws.backend,
        "get_tuning_defaults",
        lambda _task: TuningDefaults(
            space={"num_leaves_ratio": defaults.space["num_leaves_ratio"]}
        ),
    )
    env.config["model"]["auto_num_leaves"] = False
    put(env, {"optuna": {"space": {}}})
    assert_empty_search(env, env.post(f"{URL}/tune"))


def test_added_search_row_can_be_the_only_one(env: Env) -> None:
    put(env, {"optuna": {"space": {**ALL_FIXED, "min_split_gain": RATE}}})
    assert job_config(env)["tuning"]["optuna"]["space"] == {"min_split_gain": RATE}


class _NoCatalogBackend(BackendCore):
    info = LizyMLAdapter().info
    estimate_fit_memory = export_model = plot = tune = fit = None

    def __init__(self) -> None:
        self.checked: list[dict[str, Any]] = []

    def validate_config(self, config: dict[str, Any]) -> list[dict[str, Any]]:
        return []

    def create_model(self, config: dict[str, Any], dataframe: pd.DataFrame) -> object:
        return object()

    def validate_search_space(self, space: dict[str, Any]) -> list[dict[str, Any]]:
        self.checked.append(space)
        next(iter(space))
        return []


def test_backend_with_no_catalog_can_launch_without_rows(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _NoCatalogBackend()
    env.trainer.install(monkeypatch, backend)
    env.ws.backend = cast(BackendAdapter, backend)
    config = job_config(env)
    assert config["tuning"]["optuna"]["space"] == {}
    assert backend.checked == []


@pytest.mark.parametrize(
    "space",
    [
        {
            "early_stopping.rounds": FIXED,
            "early_stopping_rounds": {"type": "int", "low": 50, "high": 200},
        },
        {"early_stopping_rounds": FIXED},
    ],
)
def test_mark_collides_with_a_searched_alias(
    env: Env, space: dict[str, dict[str, Any]]
) -> None:
    put(env, {"optuna": {"space": space}})
    response = env.post(f"{URL}/tune")
    assert response.status_code == 422, response.text
    (error,) = response.json()["validation_errors"]
    assert error["path"].startswith("tuning.optuna.space.")
    assert "both set the lizyml parameter 'early_stopping_rounds'" in error["message"]
    assert env.store.list() == []
    assert env.store.active_job_id is None


def test_two_marks_for_one_setting_do_not_collide(env: Env) -> None:
    marks = {"early_stopping.rounds": FIXED, "early_stopping_rounds": FIXED}
    put(env, {"optuna": {"space": marks}})
    space = job_config(env)["tuning"]["optuna"]["space"]
    assert "early_stopping.rounds" not in space
    assert "early_stopping_rounds" not in space


@pytest.mark.parametrize("route", ["retune", "resume"])
def test_relaunch_ignores_workspace_marks(env: Env, route: str) -> None:
    put(env, {"optuna": {"space": ALL_FIXED}})
    data_ref = env.ws.data_ref
    assert data_ref is not None
    if route == "retune":
        parent = _make_completed_tune_job(env.client, data_ref)
        body = {"n_trials": 1}
    else:
        parent = _make_failed_tune_job(env.client, data_ref)
        body = {}
    response = env.post(f"/api/jobs/{parent}/{route}", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["parent_job_id"] == parent
    join_worker(env.client)


def test_unpause_ignores_workspace_marks(env: Env) -> None:
    env.ws.set_tuning_overrides(TuningOverrides(space=ALL_FIXED))
    config = {**env.config, "tuning": {"optuna": {"space": {"learning_rate": RATE}}}}
    job = seed_persisted_job(
        env.store,
        job_type="tune",
        status="paused",
        config=config,
        data_ref=env.ws.data_ref,
    )
    reserve_for_launch(env.store, job)
    response = env.post(f"/api/jobs/{job.job_id}/unpause")
    assert response.status_code == 200, response.text
    assert response.json()["job_id"] == job.job_id
    join_worker(env.client)
    assert env.status(job.job_id) == "completed"
