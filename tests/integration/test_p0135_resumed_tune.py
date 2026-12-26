"""An unpause continues the sampler sequence in lizyml 0.27 (P-0135)."""

from __future__ import annotations

import optuna
import pytest

from tests.integration.test_p0128_pause_inside_round import Tune, _kept
from tests.integration.test_p0128_pause_inside_round import tune as tune
from tests.p0118_support import MODES, Mode, study_of, tune_config

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("seed", [None, 4294967295], ids=["default", "upper"])
def test_unpause_keeps_the_trials_and_samples_new_parameters(
    mode: Mode, seed: int | None, tune: Tune
) -> None:
    space = {
        "learning_rate": {"type": "float", "low": 0.01, "high": 0.2, "log": True},
        "max_depth": {"type": "int", "low": 3, "high": 8},
        "feature_fraction": {"type": "float", "low": 0.5, "high": 1.0},
    }
    config = tune_config(n_trials=8, space=space)
    if seed is not None:
        config["training"]["seed"] = seed
        config["split"]["random_state"] = seed
    tune.start(config)
    paused = tune.run(mode, pause_in=3, budget=None)
    assert paused.status == "paused", paused.error
    before = _kept(tune.trials)
    assert len(before) == 4
    study_name = study_of(tune.store, paused).study_name

    done = tune.run(mode, budget=None)

    assert done.status == "completed", done.error
    assert done.job_id == paused.job_id
    assert study_of(tune.store, done).study_name == study_name
    trials = tune.trials
    assert len(trials) == 8
    assert all(t.state == optuna.trial.TrialState.COMPLETE for t in trials)
    assert _kept(trials)[:4] == before
    assert len({frozenset(t.params.items()) for t in trials}) == 8
