"""Regression #870: preview reads the split saved via the workspace API."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.regression.test_reg_0870_split_preview import SPLIT_CASES

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("n,split,options,expected", SPLIT_CASES)
def test_saved_split_preview(
    client: TestClient,
    tmp_path: Path,
    n: int,
    split: dict[str, Any],
    options: tuple[int, int | None, int | None],
    expected: list[tuple[int, int]],
) -> None:
    csv_path = tmp_path / "train.csv"
    with csv_path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["time", "group", "feature", "target"])
        for i in range(n):
            writer.writerow([i, i // 5, i, i % 2])
    loaded = client.post("/api/workspace/data/path", json={"path": str(csv_path)})
    assert loaded.status_code == 200, loaded.text
    data = {"target": "target", "time_col": "time"}
    if split["method"] == "group_time_series":
        data["group_col"] = "group"
    saved = client.put(
        "/api/workspace/config",
        json={
            "config_version": 1,
            "task": "binary",
            "data": data,
            "model": {"name": "lgbm"},
            "split": {**split, "n_splits": 4},
        },
    )
    assert saved.status_code == 200, saved.text
    response = client.get("/api/workspace/data/split-preview")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "strategy": split["method"],
        "n_splits": 4,
        "folds": [
            {"fold": i, "train_size": train, "valid_size": valid}
            for i, (train, valid) in enumerate(expected)
        ],
    }
