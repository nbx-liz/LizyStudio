"""A recording, shrinking stand-in for ``lightgbm.train`` (P-0118 tests).

Installed in the test process by :func:`install`, and in a subprocess child by
the ``sitecustomize.py`` :func:`child_environment` writes (a parent's
monkeypatch never reaches a child). It appends the ``num_leaves`` lizyml
requested to a file, then trains a tiny model with the real ``lightgbm.train``,
so a missing guard is seen as a recorded call and never as an allocation.

Controls, all environment variables so that both processes read them:

- ``P0118_SPY_FILE``: where the requested ``num_leaves`` go, one per line;
- ``P0118_FAIL_LEAVES``: training this many leaves raises (an ordinary FAIL);
- ``P0118_ASSESS_FAIL_LEAVES``: estimating this many leaves raises (a trial
  whose memory cannot be assessed);
- ``P0118_ASSESS_FAIL_TEXT``: the text of that error;
- ``P0118_FAIL_FROM_CALL``: the n-th training call (from 1) and later raise;
- ``P0118_TUNE_FILE``: where the ``memory_budget_bytes`` of every
  ``Model.tune`` call goes, one per line, ``absent`` when it was not passed;
- ``P0118_PAUSE_FLAG``: this file, the PAUSE flag of the job, is created when a
  ``Model.tune`` call returned, which is a click between two rounds;
- ``P0128_PAUSE_IN_TRIAL``: with it, that file is created once this trial (from
  0) of the study has started instead, which is a click inside a round;
- ``P0128_TRAIN_SECONDS``: every training call takes this much longer;
- ``P0125_CHECK_FILE``: every comparison of data with a job, and every
  training call, goes here with the process and thread that made it.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

SPY_FILE = "P0118_SPY_FILE"
FAIL_LEAVES = "P0118_FAIL_LEAVES"
ASSESS_FAIL_LEAVES = "P0118_ASSESS_FAIL_LEAVES"
ASSESS_FAIL_TEXT = "P0118_ASSESS_FAIL_TEXT"
FAIL_FROM_CALL = "P0118_FAIL_FROM_CALL"
TUNE_FILE = "P0118_TUNE_FILE"
PAUSE_FLAG = "P0118_PAUSE_FLAG"
PAUSE_IN_TRIAL = "P0128_PAUSE_IN_TRIAL"
TRAIN_SECONDS = "P0128_TRAIN_SECONDS"
CHECK_FILE = "P0125_CHECK_FILE"

_SITECUSTOMIZE = """\
import sys
sys.path[:0] = [{root!r}, {root!r} + "/src"]
from tests.p0118_spy import install
install(setattr)
"""


def install(setattr_: Any) -> None:
    """Patch ``lightgbm.train`` and the provider's estimate through *setattr_*
    (``monkeypatch.setattr`` in a test, ``setattr`` in a child)."""
    import lightgbm
    import optuna
    from lizyml import Model
    from lizyml.estimators.lgbm.provider import LGBMProvider

    real_train = lightgbm.train
    real_estimate = LGBMProvider.estimate_memory
    real_tune = Model.tune
    real_ask = optuna.Study.ask

    def train(params: dict[str, Any], train_set: Any, *args: Any, **kwargs: Any) -> Any:
        leaves = int(params.get("num_leaves", 31))
        with open(os.environ[SPY_FILE], "a", encoding="utf-8") as f:
            f.write(f"{leaves}\n")
        _record_check("trained")
        time.sleep(float(os.environ.get(TRAIN_SECONDS, 0)))
        if os.environ.get(FAIL_LEAVES) == str(leaves):
            msg = "p0118 ordinary training failure"
            raise RuntimeError(msg)
        first = os.environ.get(FAIL_FROM_CALL)
        if first and len(trained_leaves(Path(os.environ[SPY_FILE]))) >= int(first):
            msg = "p0118 late training failure"
            raise RuntimeError(msg)
        small = {**params, "num_leaves": 4, "max_depth": 2, "device_type": "cpu"}
        kwargs["num_boost_round"] = 3
        return real_train(small, train_set, *args, **kwargs)

    def estimate_memory(self: Any, **kwargs: Any) -> Any:
        found = real_estimate(self, **kwargs)
        if os.environ.get(ASSESS_FAIL_LEAVES) == str(found.num_leaves):
            msg = os.environ.get(ASSESS_FAIL_TEXT, "p0118 assessment failure")
            raise ValueError(msg)
        return found

    def tune(self: Any, *args: Any, **kwargs: Any) -> Any:
        if TUNE_FILE in os.environ:
            with open(os.environ[TUNE_FILE], "a", encoding="utf-8") as f:
                f.write(f"{kwargs.get('memory_budget_bytes', 'absent')}\n")
        found = real_tune(self, *args, **kwargs)
        if PAUSE_FLAG in os.environ and PAUSE_IN_TRIAL not in os.environ:
            Path(os.environ[PAUSE_FLAG]).touch()
        return found

    def ask(self: Any, *args: Any, **kwargs: Any) -> Any:
        trial = real_ask(self, *args, **kwargs)
        if os.environ.get(PAUSE_IN_TRIAL) == str(trial.number):
            Path(os.environ[PAUSE_FLAG]).touch()
        return trial

    setattr_(lightgbm, "train", train)
    setattr_(Model, "tune", tune)
    setattr_(optuna.Study, "ask", ask)
    setattr_(LGBMProvider, "estimate_memory", estimate_memory)
    if CHECK_FILE in os.environ:
        _spy_on_comparison(setattr_)


def _spy_on_comparison(setattr_: Any) -> None:
    """Record the answers of the real comparison of data with a job (P-0125)."""
    from lizystudio.services import data

    # Absent on a tree without P-0125: the tests then fail on the record.
    real = getattr(data, "matches_data_ref", None)
    if real is None:
        return

    def matches_data_ref(*args: Any, **kwargs: Any) -> bool:
        same: bool = real(*args, **kwargs)
        _record_check("accepted" if same else "refused")
        return same

    setattr_(data, "matches_data_ref", matches_data_ref)


def _record_check(what: str) -> None:
    if CHECK_FILE in os.environ:
        with open(os.environ[CHECK_FILE], "a", encoding="utf-8") as f:
            f.write(f"{os.getpid()} {threading.get_ident()} {what}\n")


def trained_leaves(spy_file: Path) -> list[int]:
    """The ``num_leaves`` of every ``lightgbm.train`` call, in order."""
    if not spy_file.exists():
        return []
    return [int(line) for line in spy_file.read_text().split()]


def child_environment(tmp_path: Path) -> str:
    """A ``PYTHONPATH`` entry that installs the spy in every child process."""
    site_dir = tmp_path / "p0118_site"
    site_dir.mkdir(exist_ok=True)
    root = str(Path(__file__).resolve().parents[1])
    (site_dir / "sitecustomize.py").write_text(_SITECUSTOMIZE.format(root=root))
    return str(site_dir)
