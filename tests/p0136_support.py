"""Real Tune interruption and trial records shared by the Resume oracles."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any

import lightgbm
import optuna
from lizyml import Model

from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.services.training import _prepare_tune_config
from tests.p0118_support import binary_frame, tune_config
from tests.p0125_support import RelaunchEnv

RECORD = "P0136_RECORD"
STOP_TRIAL = "P0136_STOP_TRIAL"
STOP_TRIAL_START = "P0136_STOP_TRIAL_START"
STOP_BETWEEN = "P0136_STOP_BETWEEN"
STOP_FIT = "P0136_STOP_FIT"
KILL = "P0136_KILL"
PUBLICATION_FLAG = "P0136_PUBLICATION_FLAG"


def install_publication_hold() -> None:
    flag = os.environ.get(PUBLICATION_FLAG)
    if not flag:
        return
    flag_path = Path(flag)
    mkdir = Path.mkdir
    replace = os.replace
    rmtree = shutil.rmtree
    held = False

    def hold(point: str) -> None:
        nonlocal held
        if held or flag_path.name != point:
            return
        held = True
        flag_path.touch()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            time.sleep(0.02)
        raise AssertionError("publication hold did not receive a signal")

    def held_mkdir(path: Path, *args: Any, **kwargs: Any) -> None:
        mkdir(path, *args, **kwargs)
        if path.name == ".resume-copy":
            hold("staging-created")

    def held_replace(source: Any, dest: Any, *args: Any, **kwargs: Any) -> None:
        replace(source, dest, *args, **kwargs)
        if (
            Path(source).parent.name == ".resume-copy"
            and Path(dest).name == "model_meta.json"
        ):
            hold("sidecar-published")

    def held_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path).name == ".resume-copy":
            hold("staging-removal")
        rmtree(path, *args, **kwargs)

    Path.mkdir = held_mkdir
    os.replace = held_replace
    shutil.rmtree = held_rmtree


def enable_publication_hold(env: RelaunchEnv, point: str) -> Path:
    flag = env.tmp_path / point
    env.patch.setenv(PUBLICATION_FLAG, str(flag))
    site = Path(os.environ["PYTHONPATH"]) / "sitecustomize.py"
    with site.open("a", encoding="utf-8") as file:
        file.write(
            "\nfrom tests.p0136_support import install_publication_hold\n"
            "install_publication_hold()\n"
        )
    return flag


def install_trial_spy(setattr_: Any) -> None:
    """Record a trial when its worker first actually trains it."""
    real_ask = optuna.Study.ask
    real_train = lightgbm.train
    real_tune = Model.tune
    real_fit = Model.fit
    current: int | None = None
    recorded = False

    def record(text: str) -> None:
        with open(os.environ[RECORD], "a", encoding="utf-8") as file:
            file.write(text + "\n")

    def stop() -> None:
        if os.environ.get(KILL) == "1":
            os._exit(23)
        raise RuntimeError("P-0136 interrupted")

    def ask(self: optuna.Study, *args: Any, **kwargs: Any) -> Any:
        nonlocal current, recorded
        trial = real_ask(self, *args, **kwargs)
        current, recorded = trial.number, False
        if os.environ.get(STOP_TRIAL_START) == str(current):
            stop()
        return trial

    def train(*args: Any, **kwargs: Any) -> Any:
        nonlocal recorded
        if current is not None and not recorded:
            record(f"trial {current}")
            recorded = True
            if os.environ.get(STOP_TRIAL) == str(current):

                def stop_after_iteration(_: Any) -> None:
                    record(f"trial {current} iteration")
                    stop()

                kwargs["callbacks"] = [
                    *(kwargs.get("callbacks") or []),
                    stop_after_iteration,
                ]
        return real_train(*args, **kwargs)

    def tune(self: Model, *args: Any, **kwargs: Any) -> Any:
        nonlocal current
        try:
            result = real_tune(self, *args, **kwargs)
            if os.environ.get(STOP_BETWEEN) == "1":
                stop()
            return result
        finally:
            current = None

    def fit(self: Model, *args: Any, **kwargs: Any) -> Any:
        record("fit")
        if os.environ.get(STOP_FIT) == "1":
            stop()
        return real_fit(self, *args, **kwargs)

    setattr_(optuna.Study, "ask", ask)
    setattr_(lightgbm, "train", train)
    setattr_(Model, "tune", tune)
    setattr_(Model, "fit", fit)


def enable_trial_spy(env: RelaunchEnv) -> Path:
    record = env.tmp_path / "trial-record.txt"
    env.patch.setenv(RECORD, str(record))
    install_trial_spy(env.patch.setattr)
    site = Path(os.environ["PYTHONPATH"]) / "sitecustomize.py"
    with site.open("a", encoding="utf-8") as file:
        file.write(
            "\nfrom tests.p0136_support import install_trial_spy\n"
            "install_trial_spy(setattr)\n"
        )
    return record


def records(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


def seed_study_files(directory: Path, job_id: str) -> None:
    """Give a route-gate test a real study and a current version sidecar."""
    adapter = LizyMLAdapter()
    config = tune_config(
        n_trials=1, space={"max_depth": {"type": "int", "low": 3, "high": 4}}
    )
    model = adapter.create_model(_prepare_tune_config(config), binary_frame())
    adapter.tune(
        model,
        checkpoint_dir=directory,
        storage=f"sqlite:///{directory / 'optuna.db'}",
        study_name=f"studio-tune-{job_id}",
    )
