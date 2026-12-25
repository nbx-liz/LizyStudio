"""Shared pieces of the P-0127 (#617) launch tests.

``start_worker`` is the only code that makes a worker thread, so
:class:`Launches` swaps the ``Thread`` it uses: a test can hold a launch right
before the thread starts, hold the worker at its entry, or make the start fail.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from lizystudio.backends.types import FitSummary, TuningSummary
from lizystudio.services import _training_core
from tests.lifecycle_seed import fake_child_exit
from tests.regression.p0119_harness import WAIT, Env, seed_persisted_job

OLD_FIT = FitSummary(metrics={"accuracy": 0.111}, fold_count=3, params=[])
OLD_TUNE = TuningSummary(
    best_params={"learning_rate": 0.111},
    best_score=0.111,
    trials=[],
    metric_name="auc",
    direction="maximize",
)
KINDS = ("fit", "tune", "retune")


class Launches:
    """Records the worker threads and runs the test's hooks around them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.threads: list[threading.Thread] = []
        self.before_start: Callable[[], None] | None = None
        self.after_start: Callable[[threading.Thread], None] | None = None
        self.at_entry: Callable[[], None] | None = None
        launches = self

        class Worker(threading.Thread):
            def start(self) -> None:
                if launches.before_start is not None:
                    launches.before_start()
                super().start()
                launches.threads.append(self)
                if launches.after_start is not None:
                    launches.after_start(self)

            def run(self) -> None:
                if launches.at_entry is not None:
                    launches.at_entry()
                super().run()

        self.worker_type = Worker
        monkeypatch.setattr(_training_core, "threading", SimpleNamespace(Thread=Worker))

    def in_worker(self) -> bool:
        return isinstance(threading.current_thread(), self.worker_type)

    def join_all(self) -> None:
        for thread in self.threads:
            thread.join(WAIT)
            assert not thread.is_alive(), "the worker thread did not finish"


def use_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """Subprocess mode with a child that reports ``completed`` at once."""
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess", lambda: True
    )
    fake_child_exit(monkeypatch, status="completed")


def workspace_status(env: Env) -> dict[str, Any]:
    r = env.client.get("/api/workspace/status")
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def current_id(env: Env) -> str | None:
    value: str | None = workspace_status(env)["current_job_id"]
    return value


def record_other_job(env: Env) -> str:
    """Leave the workspace on another, completed job with its own results."""
    other = seed_persisted_job(
        env.store, job_type="fit", status="completed", data_ref=env.ws.data_ref
    ).job_id
    assert env.ws.record_completion(
        fit_result=OLD_FIT,
        tune_result=OLD_TUNE,
        job_id=other,
        epoch=env.ws.current_epoch(),
    )
    assert current_id(env) == other
    return other


def prepare(env: Env, kind: str) -> str:
    """Set up what *kind* launches from; return the URL that launches it."""
    if kind == "unpause":
        return f"/api/jobs/{env.start_paused_tune()}/unpause"
    if kind == "retune":
        parent = seed_persisted_job(
            env.store,
            job_type="tune",
            status="completed",
            config=env.config,
            data_ref=env.ws.data_ref,
        )
        (env.store.job_dir(parent.job_id) / "model.pkl").write_bytes(b"fake")
        return f"/api/jobs/{parent.job_id}/retune"
    return f"/api/workspace/{kind}"


def launch(env: Env, url: str) -> Any:
    if url.endswith("/retune"):
        return env.post(url, json={"n_trials": 1})
    return env.post(url)
