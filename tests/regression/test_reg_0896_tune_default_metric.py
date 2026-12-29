"""P-0141: Tune jobs use the task default when no metric is chosen."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from tests.regression.p0119_harness import join_worker
from tests.regression.test_reg_734_retune_write_matrix import _wait_terminal

pytestmark = pytest.mark.integration

URL = "/api/workspace"


def load(
    client: TestClient, tmp_path: Path, task: str, fit_metrics: list[str]
) -> dict[str, Any]:
    csv_path = tmp_path / "train.csv"
    classes = {"binary": 2, "multiclass": 3}.get(task)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["x", "target"])
        for i in range(120):
            target = i % classes if classes is not None else i * 2 + 1
            writer.writerow([i % 17, target])
    response = client.post(f"{URL}/data/path", json={"path": str(csv_path)})
    assert response.status_code == 200, response.text
    response = client.get(f"{URL}/config/defaults?task={task}&target=target")
    assert response.status_code == 200, response.text
    config = response.json()
    config["evaluation"] = {"metrics": fit_metrics}
    config["tuning"] = {"optuna": {"params": {"n_trials": 2}}}
    return config


def tune(client: TestClient) -> dict[str, Any]:
    response = client.post(f"{URL}/tune")
    assert response.status_code == 200, response.text
    job = _wait_terminal(client, response.json()["job_id"])
    join_worker(client)
    return job


@pytest.mark.parametrize(
    ("task", "fit_metrics", "metrics", "metric_name", "direction"),
    [
        ("regression", ["r2", "mae"], ["rmse"], "rmse", "minimize"),
        ("multiclass", ["logloss", "accuracy"], ["auc"], "auc", "maximize"),
        (
            "binary",
            ["accuracy"],
            ["auc", "auc_pr", "brier", "logloss"],
            "auc",
            "maximize",
        ),
    ],
)
def test_tune_uses_task_default_without_a_choice(
    client: TestClient,
    tmp_path: Path,
    task: str,
    fit_metrics: list[str],
    metrics: list[str],
    metric_name: str,
    direction: str,
) -> None:
    config = load(client, tmp_path, task, fit_metrics)
    saved = client.put(f"{URL}/config", json=config)
    response = client.get(f"{URL}/config/tuning-snapshot")
    snapshot = response.json()
    assert snapshot["tuning_effective"]["evaluation_metrics"] == metrics, (
        "P-0141: Tune metrics without a choice"
    )
    assert saved.status_code == 200, saved.text
    assert response.status_code == 200, response.text
    assert snapshot["tuning_defaults"]["evaluation_metrics"] == metrics
    assert snapshot["tuning_defaults"]["direction"] == direction
    assert snapshot["tuning_effective"]["direction"] == direction
    assert "evaluation_metrics" not in snapshot["tuning_effective"]["user_set_paths"]

    job = tune(client)
    assert job["status"] == "completed", job
    assert job["config"]["tuning"]["evaluation"]["metrics"] == metrics
    assert job["tune_result"]["metric_name"] == metric_name
    assert job["tune_result"]["direction"] == direction


@pytest.mark.parametrize(
    ("task", "fit_metrics", "metrics", "metric_name"),
    [
        ("regression", ["r2"], ["mae", "huber"], "mae"),
        (
            "binary",
            ["accuracy"],
            [{"precision_at_k": {"k": 5}}, "f1"],
            "precision_at_k",
        ),
    ],
)
def test_tune_uses_stored_metrics_in_order(
    client: TestClient,
    tmp_path: Path,
    task: str,
    fit_metrics: list[str],
    metrics: list[str | dict[str, dict[str, int]]],
    metric_name: str,
) -> None:
    config = load(client, tmp_path, task, fit_metrics)
    config["tuning"]["evaluation"] = {"metrics": metrics}
    response = client.put(f"{URL}/config", json=config)
    assert response.status_code == 200, response.text
    response = client.get(f"{URL}/config/tuning-snapshot")
    assert response.status_code == 200, response.text
    assert response.json()["tuning_effective"]["evaluation_metrics"] == metrics

    job = tune(client)
    assert job["status"] == "completed", job
    assert job["config"]["tuning"]["evaluation"]["metrics"] == metrics
    assert job["tune_result"]["metric_name"] == metric_name


def test_tune_default_metric_rejects_conflicting_direction(
    client: TestClient, tmp_path: Path
) -> None:
    config = load(client, tmp_path, "regression", ["r2"])
    params = config["tuning"]["optuna"]["params"]
    params["direction"] = "maximize"
    response = client.put(f"{URL}/config", json=config)
    assert response.status_code == 200, response.text
    response = client.get(f"{URL}/config")
    assert response.status_code == 200, response.text
    assert response.json()["tuning"]["optuna"]["params"]["direction"] == "maximize"

    job = tune(client)
    assert job["status"] == "failed", job
    assert "metric 'rmse' requires 'minimize'" in job["error"]

    del params["direction"]
    response = client.put(f"{URL}/config", json=config)
    assert response.status_code == 200, response.text
    job = tune(client)
    assert job["status"] == "completed", job
    assert job["tune_result"]["metric_name"] == "rmse"
    assert job["tune_result"]["direction"] == "minimize"


@pytest.mark.parametrize("route", ["put", "upload"])
@pytest.mark.parametrize("direction", [None, "maximize", "minimize"])
def test_empty_tune_metrics_fall_back_to_fit(
    client: TestClient, tmp_path: Path, route: str, direction: str | None
) -> None:
    config = load(client, tmp_path, "multiclass", ["accuracy"])
    config["tuning"]["evaluation"] = {"metrics": []}
    if direction is not None:
        config["tuning"]["optuna"]["params"]["direction"] = direction
    if route == "put":
        response = client.put(f"{URL}/config", json=config)
    else:
        response = client.post(
            f"{URL}/config/upload",
            files={"file": ("config.yaml", yaml.safe_dump(config).encode())},
        )
    assert response.status_code == 200, response.text
    response = client.get(f"{URL}/config")
    assert response.status_code == 200, response.text
    stored = response.json()["tuning"]
    assert stored["evaluation"]["metrics"] == []
    params = stored["optuna"]["params"]
    if direction == "minimize":
        assert params["direction"] == "minimize"
    else:
        assert "direction" not in params

    job = tune(client)
    assert "evaluation" not in job["config"]["tuning"]
    if direction == "minimize":
        assert job["status"] == "failed", job
        assert "metric 'accuracy' requires 'maximize'" in job["error"]
    else:
        assert job["status"] == "completed", job
        assert job["tune_result"]["metric_name"] == "accuracy"
        assert job["tune_result"]["direction"] == "maximize"
