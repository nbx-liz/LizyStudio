"""P-0123: lizyml trains with the Fixed value in every trial."""

from pathlib import Path
from typing import Any

import lightgbm
import pytest
from optuna.trial import TrialState

from lizystudio.backends.lizyml import LizyMLAdapter
from tests.regression.p0119_harness import Env, join_worker
from tests.regression.test_reg_0799_one_tune_store import URL, env, job_config, put

__all__ = ["env"]

pytestmark = [pytest.mark.integration, pytest.mark.slow]


def test_real_tune_uses_fixed_learning_rate(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.config["model"]["params"] = {"learning_rate": 0.02, "n_estimators": 5}
    put(
        env,
        {
            "optuna": {
                "params": {"n_trials": 2},
                "space": {
                    "learning_rate": {"type": "fixed"},
                    "n_estimators": {"type": "fixed"},
                },
            }
        },
    )
    response = env.post(f"{URL}/tune")
    assert response.status_code == 200, "P-0123: a Tune with a Fixed row was refused"
    job = env.store.get(response.json()["job_id"])
    assert job is not None
    config = job.config
    join_worker(env.client)
    assert "learning_rate" not in config["tuning"]["optuna"]["space"]

    rates: list[float] = []
    original_train = lightgbm.train

    def track_learning_rate(
        params: dict[str, Any], *args: Any, **kwargs: Any
    ) -> lightgbm.Booster:
        rates.append(params["learning_rate"])
        return original_train(params, *args, **kwargs)

    monkeypatch.setattr(lightgbm, "train", track_learning_rate)
    adapter = LizyMLAdapter()
    model = adapter.create_model(config, env.ws.dataframe)
    adapter.tune(model, checkpoint_dir=tmp_path / "checkpoint")
    trials = model._study.trials
    assert any(trial.state == TrialState.COMPLETE for trial in trials)
    assert all("learning_rate" not in trial.params for trial in trials)
    assert rates and all(rate == 0.02 for rate in rates)


def test_real_tune_uses_the_stored_seed_and_the_clicked_boolean(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.config["training"]["seed"] = 5
    env.config["training"]["early_stopping"]["enabled"] = False
    env.config["model"]["params"] = {"early_stopping.enabled": True, "n_estimators": 5}
    put(
        env,
        {
            "optuna": {
                "params": {"n_trials": 2},
                "space": {"learning_rate": {"type": "float", "low": 0.01, "high": 0.1}},
            }
        },
    )
    config = job_config(env)

    calls: list[tuple[Any, bool]] = []
    original_train = lightgbm.train

    def track_training(
        params: dict[str, Any], *args: Any, **kwargs: Any
    ) -> lightgbm.Booster:
        seed = params.get("seed", params.get("random_state"))
        has_early_stopping = any(
            type(callback).__name__ == "_EarlyStoppingCallback"
            for callback in kwargs["callbacks"]
        )
        calls.append((seed, has_early_stopping))
        return original_train(params, *args, **kwargs)

    monkeypatch.setattr(lightgbm, "train", track_training)
    adapter = LizyMLAdapter()
    model = adapter.create_model(config, env.ws.dataframe)
    adapter.tune(model, checkpoint_dir=tmp_path / "checkpoint")
    assert calls
    assert all(seed == 5 for seed, _ in calls)
    assert all(has_early_stopping for _, has_early_stopping in calls)
