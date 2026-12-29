"""P-0123: Fixed search rows survive writes and suppress catalog defaults."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
import yaml

from lizystudio.backends.base import BackendCore
from lizystudio.backends.lizyml import LizyMLAdapter
from lizystudio.backends.lizyml_ui_schema import _SEARCH_SPACE_CATALOG
from lizystudio.backends.types import TuningDefaults, TuningOverrides
from tests.regression.p0119_harness import Env
from tests.regression.test_reg_0799_one_tune_store import (
    URL,
    download,
    env,
    job_config,
    patch,
    put,
    upload,
    view,
)

__all__ = ["env"]

pytestmark = pytest.mark.integration

DEFAULT_KEYS = (
    "num_leaves_ratio",
    "min_data_in_leaf_ratio",
    "min_data_in_bin_ratio",
    "n_estimators",
    "learning_rate",
    "max_depth",
    "max_bin",
    "feature_fraction",
    "bagging_fraction",
    "bagging_freq",
    "lambda_l2",
    "early_stopping.rounds",
    "validation_ratio",
)
FIXED = {"type": "fixed"}
RATE = {"type": "float", "low": 0.01, "high": 0.1}


def effective(env: Env) -> dict[str, Any]:
    response = env.client.get(f"{URL}/config/tuning-snapshot")
    assert response.status_code == 200, response.text
    return response.json()["tuning_effective"]


@pytest.mark.parametrize("key", DEFAULT_KEYS)
def test_fixed_catalog_row_is_stored_but_not_searched(env: Env, key: str) -> None:
    defaults = LizyMLAdapter().get_tuning_defaults("binary").space
    put(env, {"optuna": {"space": {key: FIXED}}})
    assert view(env)["tuning"]["optuna"]["space"] == {key: FIXED}

    snapshot = effective(env)
    space = snapshot["space"]
    assert key not in space, "P-0123: a Fixed row is still in the effective space"
    assert snapshot["user_set_paths"] == [f"space.{key}"]
    expected = {name: defaults[name] for name in DEFAULT_KEYS if name != key}
    assert len(space) == 12
    assert space == expected
    launched = job_config(env)["tuning"]["optuna"]["space"]
    assert launched == expected
    if key != "max_bin":
        for rows in (space, launched):
            assert rows["max_bin"]["choices"] == [15, 63, 127, 255, 511]
            assert all(type(choice) is int for choice in rows["max_bin"]["choices"])


@pytest.mark.parametrize("route", ["put", "overrides", "upload", "fit", "tune"])
def test_mark_replaces_stored_range(env: Env, route: str) -> None:
    put(env, {"optuna": {"space": {"learning_rate": RATE}}})
    space = {"learning_rate": FIXED}
    tuning = {"optuna": {"space": space}}
    if route == "put":
        put(env, tuning)
    elif route == "overrides":
        response = env.client.put(
            f"{URL}/config/tuning-overrides", json={"space": space}
        )
        assert response.status_code == 200, response.text
    elif route == "upload":
        response = upload(env, tuning)
        assert response.status_code == 200, response.text
        assert response.json()["validation_errors"] == []
    else:
        body = {**env.config, "tuning": tuning}
        config = job_config(env, route, json={"config": body})
        job_space = config.get("tuning", {}).get("optuna", {}).get("space", {})
        assert "learning_rate" not in job_space
    assert view(env)["tuning"]["optuna"]["space"] == space


def test_patch_merges_marks_and_preserves_them_on_unrelated_edit(env: Env) -> None:
    put(env, {"optuna": {"space": {"learning_rate": RATE}}})
    response = patch(
        env,
        {
            "op": "merge",
            "path": "tuning.optuna.space",
            "value": {"early_stopping.rounds": FIXED},
        },
    )
    assert response.status_code == 200, response.text
    assert view(env)["tuning"]["optuna"]["space"]["early_stopping.rounds"] == FIXED
    response = patch(env, {"op": "set", "path": "training.seed", "value": 5})
    assert response.status_code == 200, response.text
    assert view(env)["tuning"]["optuna"]["space"]["early_stopping.rounds"] == FIXED

    response = patch(
        env,
        {
            "op": "merge",
            "path": "tuning.optuna.space.learning_rate",
            "value": FIXED,
        },
    )
    assert response.status_code == 200, response.text
    assert view(env)["tuning"]["optuna"]["space"] == {
        "early_stopping.rounds": FIXED,
        "learning_rate": {**RATE, **FIXED},
    }
    for space in (
        effective(env)["space"],
        job_config(env)["tuning"]["optuna"]["space"],
    ):
        assert "learning_rate" not in space
        assert "early_stopping.rounds" not in space


def test_download_and_upload_restore_the_mark(env: Env) -> None:
    put(env, {"optuna": {"space": {"learning_rate": FIXED}}})
    before = view(env)
    job_tuning = job_config(env)["tuning"]
    exported = download(env)
    put(env, {"optuna": {"space": {"learning_rate": RATE}}})
    assert view(env)["tuning"]["optuna"]["space"]["learning_rate"] == RATE

    response = env.client.post(
        f"{URL}/config/upload",
        files={"file": ("config.yaml", yaml.safe_dump(exported).encode())},
    )
    assert response.status_code == 200, response.text
    assert response.json()["validation_errors"] == []
    assert view(env) == before
    assert job_config(env)["tuning"] == job_tuning


def test_only_untouched_rows_follow_catalog_changes(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = LizyMLAdapter().get_tuning_defaults("binary").space
    put(env, {"optuna": {"space": {"learning_rate": defaults["learning_rate"]}}})
    for key, low in (("learning_rate", 0.001), ("lambda_l2", 0.0001)):
        row = next(row for row in _SEARCH_SPACE_CATALOG if row["key"] == key)
        monkeypatch.setitem(row["default_range"], "low", low)

    space = effective(env)["space"]
    assert space["learning_rate"] == defaults["learning_rate"]
    assert space["lambda_l2"] == {**defaults["lambda_l2"], "low": 0.0001}
    assert job_config(env)["tuning"]["optuna"]["space"] == space


@pytest.mark.parametrize("route", ["put", "upload"])
def test_old_config_keeps_all_explicit_rows(env: Env, route: str) -> None:
    old = LizyMLAdapter().get_tuning_defaults("binary").space
    assert set(old) == set(DEFAULT_KEYS)
    old["max_bin"]["choices"] = ["15", "63", "127", "255", "511"]
    tuning = {"optuna": {"space": old}}
    if route == "put":
        put(env, tuning)
    else:
        response = upload(env, tuning)
        assert response.status_code == 200, response.text
        assert response.json()["validation_errors"] == []
    edited = deepcopy(view(env))
    assert edited["tuning"]["optuna"]["space"] == old
    edited["tuning"]["optuna"]["space"]["learning_rate"] = RATE
    response = env.client.put(f"{URL}/config", json=edited)
    assert response.status_code == 200, response.text
    assert view(env)["tuning"]["optuna"]["space"] == {**old, "learning_rate": RATE}
    assert sorted(effective(env)["user_set_paths"]) == sorted(
        f"space.{key}" for key in DEFAULT_KEYS
    )


class _CatalogBackend(BackendCore):
    def get_tuning_defaults(self, task: str) -> TuningDefaults:
        depth = {"type": "int", "low": 3, "high": 9}
        return TuningDefaults(space={"learning_rate": RATE, "max_depth": depth})


def test_backend_core_drops_mark_and_keeps_its_path() -> None:
    tuning = _CatalogBackend().compute_effective_tuning(
        "binary", TuningOverrides(space={"learning_rate": {**RATE, **FIXED}})
    )
    assert tuning.space == {"max_depth": {"type": "int", "low": 3, "high": 9}}
    assert tuning.user_set_paths == ["space.learning_rate"]
