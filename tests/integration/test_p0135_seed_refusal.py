"""Invalid seeds are refused before any booster or trial (P-0135)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import optuna
import pytest
from fastapi.testclient import TestClient

from lizystudio.services import subprocess_runner
from lizystudio.services.jobs import Job
from tests import p0118_spy as spy
from tests.integration.test_p0118_fit_guard import MakeClient, _store
from tests.integration.test_p0118_fit_guard import data as data
from tests.integration.test_p0118_fit_guard import make_client as make_client
from tests.integration.test_p0118_fit_guard import spy_file as spy_file
from tests.p0118_support import (
    BUDGET_ENV,
    MODES,
    Mode,
    fit_config,
    tune_config,
    wait_done,
    wait_slot_free,
)

pytestmark = pytest.mark.integration

REMEDY = "Set the seed to a whole number from 0 to 4294967295, then run again"
BAD_SEEDS = [
    ("training.seed", -1),
    ("training.seed", 4294967296),
    ("split.random_state", -1),
    ("training.early_stopping.inner_valid.random_state", -1),
    ("calibration.params.seed", -1),
]


@pytest.fixture()
def child_launches(mode: Mode, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess",
        lambda: mode == "subprocess",
    )
    launched: list[str] = []
    real_run = subprocess_runner.run_job_in_subprocess

    def run_child(**kwargs: Any) -> Job:
        launched.append(kwargs["job"].job_id)
        return real_run(**kwargs)

    monkeypatch.setattr(subprocess_runner, "run_job_in_subprocess", run_child)
    return launched


def _config(run: str, field: str, value: int) -> dict[str, Any]:
    config = fit_config(depth=3) if run == "fit" else tune_config(n_trials=2)
    if field == "calibration.params.seed":
        config["calibration"] = {"method": "isotonic", "params": {}}
    if field == "training.early_stopping.inner_valid.random_state":
        config["training"]["early_stopping"]["inner_valid_explicit"] = True
    holder = config
    *parents, key = field.split(".")
    for parent in parents:
        holder = holder[parent]
    holder[key] = value
    return config


def _assert_no_trials(client: TestClient, job_id: str) -> None:
    db = _store(client).job_dir(job_id) / "optuna.db"
    if db.exists():
        storage = f"sqlite:///{db.resolve()}"
        for summary in optuna.get_all_study_summaries(storage=storage):
            study = optuna.load_study(storage=storage, study_name=summary.study_name)
            assert study.trials == []


@pytest.mark.parametrize(("field", "value"), BAD_SEEDS)
@pytest.mark.parametrize(
    ("run", "budget", "mode"),
    [
        ("fit", None, "thread"),
        *(
            (run, budget, mode)
            for run, budget in [("fit", "off"), ("tune", None), ("tune", "off")]
            for mode in MODES
        ),
    ],
)
def test_out_of_range_seed_is_refused(
    run: str,
    budget: str | None,
    mode: Mode,
    field: str,
    value: int,
    make_client: MakeClient,
    spy_file: Path,
    child_launches: list[str],
) -> None:
    with make_client(budget=budget) as client:
        response = client.post(
            f"/api/workspace/{run}", json={"config": _config(run, field, value)}
        )
        if run == "fit" and budget is None:
            assert response.status_code == 422, response.text
            body = response.json()
            assert body["code"] == "VALIDATION_ERROR"
            (entry,) = body["validation_errors"]
            assert entry["path"] == field
            message = entry["message"]
            assert client.get("/api/jobs").json() == []
        else:
            assert response.status_code == 200, response.text
            job_id = response.json()["job_id"]
            done = wait_done(client, job_id)
            wait_slot_free(_store(client))
            assert done["status"] == "failed", done
            message = done["error"]
            assert "BACKEND_INPUT_REJECTED" in message, message
            if run == "tune":
                _assert_no_trials(client, job_id)
        assert REMEDY in message, message
        assert BUDGET_ENV not in message
        assert spy.trained_leaves(spy_file) == []
        assert len(child_launches) == int(mode == "subprocess")


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("seed", [0, 4294967295])
@pytest.mark.parametrize("run", ["fit", "tune"])
def test_in_range_seeds_train_and_complete(
    run: str,
    seed: int,
    mode: Mode,
    make_client: MakeClient,
    spy_file: Path,
    child_launches: list[str],
) -> None:
    config = _config(run, "training.seed", seed)
    config["split"]["random_state"] = seed
    with make_client() as client:
        response = client.post(f"/api/workspace/{run}", json={"config": config})
        assert response.status_code == 200, response.text
        done = wait_done(client, response.json()["job_id"])
        wait_slot_free(_store(client))
        assert done["status"] == "completed", done["error"]
        assert spy.trained_leaves(spy_file)
        assert len(child_launches) == int(mode == "subprocess")
