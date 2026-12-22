"""The trial limit on every route that runs trials (P-0118 design 3).

Each row of the route table: how often ``Model.tune`` is called, and with
which ``memory_budget_bytes``. Then the default Tunes through the real app.
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from lizyml import Model

from lizystudio.backends.exceptions import CancelledError
from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.server import create_app
from lizystudio.services._job_warnings import install_job_warning_hooks
from tests import p0118_spy as spy
from tests.p0118_support import (
    BUDGET_ENV,
    GIB,
    binary_frame,
    fit_bytes,
    per_trial,
    tune_config,
    wait_done,
    write_frame,
)

pytestmark = pytest.mark.integration

#: Not a multiple of any fold count + 1, so the floor shows.
BUDGET = fit_bytes(9) + 1
SPLITS = ("stratified_kfold", "blocked_group_kfold")
STUDY = "p0118-routes"
RE_TUNE = {"n_rounds": 3, "n_trials": 1, "expand_boundary": False}


@pytest.fixture(autouse=True)
def spy_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "trained.txt"
    monkeypatch.setenv(spy.SPY_FILE, str(path))
    spy.install(monkeypatch.setattr)
    install_job_warning_hooks()
    return path


@pytest.fixture()
def tune_calls(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []
    real = Model.tune

    def tune(self: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs.get("memory_budget_bytes", "absent"))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Model, "tune", tune)
    return calls


def _case(split: str) -> tuple[dict[str, Any], pd.DataFrame, int]:
    """A Tune config, its data and its fold count."""
    config = tune_config(
        n_trials=2, space={"max_depth": {"type": "int", "low": 3, "high": 4}}
    )
    frame = binary_frame()
    if split == "stratified_kfold":
        return config, frame, 4
    frame["period"] = np.repeat([1, 2, 3], 100)
    frame["group"] = np.tile(np.arange(30), 10)
    config["split"] = {
        "method": "blocked_group_kfold",
        "blocks": {"col": "period", "cutoffs": [3]},
        "groups": {"col": "group", "n_splits": 3},
    }
    return config, frame, 3


def _adapter() -> LizyMLAdapter:
    adapter = LizyMLAdapter()
    adapter.set_memory_budget(BUDGET)
    return adapter


def _storage(tmp_path: Path) -> dict[str, str]:
    return {
        "storage": f"sqlite:///{tmp_path / 'optuna.db'}",
        "study_name": STUDY,
    }


@pytest.mark.parametrize("split", SPLITS)
def test_every_round_of_a_tune_gets_the_limit(
    split: str, tmp_path: Path, tune_calls: list[Any]
) -> None:
    config, frame, folds = _case(split)
    adapter = _adapter()

    adapter.tune(
        adapter.create_model(config, frame), re_tune=RE_TUNE, **_storage(tmp_path)
    )

    assert tune_calls == [per_trial(BUDGET, folds)] * 3


@pytest.mark.parametrize("split", SPLITS)
def test_a_retune_from_a_checkpoint_gets_the_limit(
    split: str, tmp_path: Path, tune_calls: list[Any]
) -> None:
    config, frame, folds = _case(split)
    adapter = _adapter()
    adapter.tune(adapter.create_model(config, frame), checkpoint_dir=tmp_path)
    tune_calls.clear()

    adapter.tune(
        adapter.load_checkpoint(tmp_path, allowed_root=tmp_path),
        re_tune={"n_rounds": 1, "n_trials": 1},
        resume=True,
    )

    assert tune_calls == [per_trial(BUDGET, folds)]


@pytest.mark.parametrize("split", SPLITS)
def test_an_unpause_without_a_study_gets_the_limit_from_round_one(
    split: str, tmp_path: Path, tune_calls: list[Any]
) -> None:
    config, frame, folds = _case(split)
    adapter = _adapter()

    adapter.tune(
        adapter.create_model(config, frame),
        re_tune=RE_TUNE,
        resume=True,
        **_storage(tmp_path),
    )

    assert tune_calls == [per_trial(BUDGET, folds)] * 3


@pytest.mark.parametrize("split", SPLITS)
def test_an_unpause_of_an_open_round_gets_the_limit(
    split: str, tmp_path: Path, tune_calls: list[Any]
) -> None:
    config, frame, folds = _case(split)
    adapter = _adapter()

    def cancel_on_the_first_trial(**kwargs: Any) -> None:
        if kwargs.get("trial_results"):
            raise CancelledError

    with pytest.raises(KeyboardInterrupt):
        adapter.tune(
            adapter.create_model(config, frame),
            on_progress=cancel_on_the_first_trial,
            re_tune=RE_TUNE,
            **_storage(tmp_path),
        )
    tune_calls.clear()

    adapter.tune(
        adapter.create_model(config, frame),
        re_tune=RE_TUNE,
        resume=True,
        **_storage(tmp_path),
    )

    assert tune_calls == [per_trial(BUDGET, folds)] * 3


@pytest.mark.parametrize("split", SPLITS)
def test_an_unpause_of_the_rounds_left_gets_the_limit(
    split: str, tmp_path: Path, tune_calls: list[Any]
) -> None:
    config, frame, folds = _case(split)
    adapter = _adapter()
    adapter.tune(adapter.create_model(config, frame), **_storage(tmp_path))
    tune_calls.clear()

    adapter.tune(
        adapter.create_model(config, frame),
        re_tune=RE_TUNE,
        resume=True,
        **_storage(tmp_path),
    )

    assert tune_calls == [per_trial(BUDGET, folds)] * 2


@pytest.mark.parametrize("split", SPLITS)
def test_a_restore_calls_neither_tune_nor_the_estimate(
    split: str,
    tmp_path: Path,
    tune_calls: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, frame, _ = _case(split)
    adapter = _adapter()
    adapter.tune(adapter.create_model(config, frame), **_storage(tmp_path))
    tune_calls.clear()
    estimates: list[Any] = []
    monkeypatch.setattr(Model, "estimate_memory", lambda self: estimates.append(1))

    restored = adapter.tune(
        adapter.create_model(config, frame), resume=True, **_storage(tmp_path)
    )

    assert tune_calls == []
    assert estimates == []
    assert len(restored.trials) == 2


@pytest.mark.parametrize("split", SPLITS)
def test_a_trial_keeps_as_many_boosters_as_the_limit_assumes(split: str) -> None:
    """The contract the limit rests on: a trial holds n boosters, a Fit n + 1."""
    config, frame, folds = _case(split)
    model = LizyMLAdapter().create_model(config, frame)

    trial = model.estimate_tune_memory().envelope

    assert trial is not None
    assert trial.n_boosters == folds
    assert model.estimate_memory().n_boosters == folds + 1


@pytest.mark.parametrize(("over", "trains"), [(0, True), (1, False)])
def test_a_trial_equal_to_its_limit_trains_and_one_byte_over_does_not(
    over: int, trains: bool, spy_file: Path
) -> None:
    from tests.p0118_support import trial_bytes

    config, frame, _ = _case("stratified_kfold")
    config["tuning"]["optuna"]["space"]["max_depth"] = {
        "type": "categorical",
        "choices": [5],
    }
    config["tuning"]["optuna"]["params"]["n_trials"] = 1
    # The smallest budget whose 4/5, rounded down, is the wanted limit.
    limit = trial_bytes(5) - over
    budget = (limit * 5 + 3) // 4
    assert per_trial(budget) == limit
    adapter = LizyMLAdapter()
    adapter.set_memory_budget(budget)
    model = adapter.create_model(config, frame)

    if trains:
        adapter.tune(model)
        assert spy.trained_leaves(spy_file) == [32] * 4
    else:
        from lizystudio.backends.exceptions import TuningFailedError

        with pytest.raises(TuningFailedError):
            adapter.tune(model)
        assert spy.trained_leaves(spy_file) == []


# --- 10. The default Tunes, through the app -----------------------------------


def _default_frame(classes: int | None) -> pd.DataFrame:
    rng = np.random.default_rng(1)
    rows = 3000 if classes == 30 else 600
    frame = pd.DataFrame(rng.normal(size=(rows, 5)), columns=list("abcde"))
    if classes is None:
        frame["y"] = rng.normal(size=rows)
    else:
        frame["y"] = np.arange(rows) % classes
    return frame


@pytest.mark.parametrize(
    ("task", "classes"),
    [("binary", 2), ("regression", None), ("multiclass", 4), ("multiclass", 30)],
)
def test_a_default_tune_trains_a_trial_under_the_default_budget(
    task: str,
    classes: int | None,
    tmp_path: Path,
    spy_file: Path,
    tune_calls: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data = write_frame(tmp_path / "train.parquet", _default_frame(classes))
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.delenv(BUDGET_ENV, raising=False)
    monkeypatch.setattr(
        "lizystudio.security.ALLOWED_FILES_ROOT",
        Path(tempfile.gettempdir()).resolve(),
    )
    envelopes: list[Any] = []
    monkeypatch.setattr(
        Model, "estimate_tune_memory", lambda self, **k: envelopes.append(k)
    )
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    with TestClient(create_app()) as client:
        client.post("/api/workspace/data/path", json={"path": str(data)})
        config = client.get(
            "/api/workspace/config/defaults", params={"task": task, "target": "y"}
        ).json()
        config["tuning"] = {"optuna": {"params": {"n_trials": 6}, "space": {}}}
        started = client.post("/api/workspace/tune", json={"config": config})
        assert started.status_code == 200, started.text
        done = wait_done(client, started.json()["job_id"], timeout=120)

    assert done["status"] == "completed", done["error"]
    assert tune_calls == [per_trial(4 * GIB, 5)]
    # At least one trial (5 folds) beside the auto-fit (5 folds and the refit).
    assert len(spy.trained_leaves(spy_file)) >= 5 + 6
    assert envelopes == []
    # The server log carries the passes too (the firing-rate evidence).
    lines = [r.getMessage() for r in caplog.records if r.name == "uvicorn.error"]
    decisions = [m for m in lines if "event='training_memory.decision'" in m]
    assert sum("point=tune_round outcome=pass" in m for m in decisions) == 1
    assert sum("point=trial evaluated=6 " in m for m in decisions) == 1
    assert sum("point=worker_fit outcome=pass" in m for m in decisions) == 1
