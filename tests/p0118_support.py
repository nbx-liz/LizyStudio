"""Shared data, configs and job runs of the P-0118 memory guard tests.

The estimates below were measured on lizyml 0.24.0, and are the same on 0.27.0,
with this data and config
(binary, 300 rows, 3 numeric columns, 4 folds, ``n_estimators`` 20). A Fit
keeps 5 boosters, a trial 4. Both double with each step of ``max_depth``.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Literal

import numpy as np
import optuna
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.services._job_lifecycle import JobLifecycle
from lizystudio.services.data import load_dataframe, make_data_ref
from lizystudio.services.jobs import Job, JobStore
from lizystudio.services.subprocess_runner import run_job_in_subprocess
from lizystudio.services.training import (
    _build_optuna_storage_url,
    _build_optuna_study_name,
    run_fit,
    run_retune,
    run_tune,
)
from tests import p0118_spy as spy
from tests.lifecycle_seed import admit_running, admitted_sink

GIB = 2**30
BUDGET_ENV = "LIZYSTUDIO_TRAINING_MEMORY_BUDGET_GIB"
FOLDS = 4
SUMMARY_PREFIX = "Memory budget, report "

Mode = Literal["thread", "subprocess"]
MODES: tuple[Mode, ...] = ("thread", "subprocess")


def fit_bytes(depth: int) -> int:
    """The measured Fit estimate at ``max_depth`` *depth* (3 to 9)."""
    return 179968 * 2 ** (depth - 3)


def trial_bytes(depth: int) -> int:
    """The measured trial estimate at ``max_depth`` *depth* (3 to 9)."""
    return 167168 * 2 ** (depth - 3)


def per_trial(budget: int, folds: int = FOLDS) -> int:
    """floor(budget x n / (n + 1)), written independently of the source."""
    return (budget * folds) // (folds + 1)


def binary_frame(rows: int = 300, columns: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    frame = pd.DataFrame({f"x{i}": rng.normal(size=rows) for i in range(columns)})
    frame["y"] = rng.integers(0, 2, size=rows)
    return frame


def write_frame(path: Path, frame: pd.DataFrame) -> Path:
    frame.to_parquet(path)
    return path


def fit_config(*, depth: int | None = None, folds: int = FOLDS) -> dict[str, Any]:
    config = LizyMLAdapter().get_default_config("binary", "y")
    config["split"]["n_splits"] = folds
    config["features"]["auto_categorical"] = False
    config["model"]["params"]["n_estimators"] = 20
    if depth is not None:
        config["model"]["params"]["max_depth"] = depth
    return config


def tune_config(
    *,
    n_trials: int = 6,
    space: dict[str, Any] | None = None,
    re_tune: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config = fit_config()
    config["evaluation"]["metrics"] = ["auc"]
    config["tuning"] = {
        "optuna": {
            "params": {"n_trials": n_trials, "direction": "maximize"},
            "space": space or {"max_depth": {"type": "int", "low": 3, "high": 9}},
        }
    }
    if re_tune is not None:
        config["tuning"]["re_tune"] = re_tune
    return config


class Broadcaster:
    """Records every frame, thread-safe."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._lock = threading.Lock()

    def _record(self, kind: str, **kwargs: Any) -> None:
        with self._lock:
            self.calls.append((kind, kwargs))

    def send_progress(self, job_id: str, **kwargs: Any) -> None:
        self._record("progress", **kwargs)

    def send_completed(self, job_id: str, message: str = "") -> None:
        self._record("completed", message=message)

    def send_error(
        self, job_id: str, message: str, code: str = "BACKEND_ERROR"
    ) -> None:
        self._record("error", message=message, code=code)

    def send_paused(self, job_id: str, **kwargs: Any) -> None:
        self._record("paused")

    def send_warning(self, job_id: str, message: str) -> None:
        self._record("warning", message=message)

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [kwargs for k, kwargs in self.calls if k == kind]


def new_job(store: JobStore, config: dict[str, Any], data: Path) -> Job:
    return store.create(
        backend_name="lizyml",
        config=config,
        data_ref=make_data_ref(
            load_dataframe(str(data)),
            source_type="path",
            path=str(data),
            filename=data.name,
        ),
        job_type="tune" if config.get("tuning") else "fit",
    )


def run_job(
    store: JobStore,
    job: Job,
    data: Path,
    *,
    mode: Mode,
    budget: int | None,
    broadcaster: Broadcaster | None = None,
    unpause: bool = False,
    parent: Job | None = None,
    n_trials: int = 2,
    resume: bool = False,
) -> Job:
    """Run *job* the way the launchers do, under *budget* bytes.

    ``None`` is no budget, and then names nothing P-0118 added, so that a
    parent job can also be made on a tree without it.
    """
    if mode == "subprocess":
        extra: dict[str, Any] = {}
        if budget is not None:
            extra["memory_budget_bytes"] = budget
        if unpause:
            extra["resume_from_existing_study"] = True
        if parent is not None:
            extra.update(
                mode="resume" if resume else "retune", parent_job_id=parent.job_id
            )
            if not resume:
                extra["retune_n_trials"] = n_trials
        return run_job_in_subprocess(
            job=job,
            job_store=store,
            broadcaster=broadcaster,  # type: ignore[arg-type]
            backend_name="lizyml",
            data_path=str(data),
            token=admit_running(store, job),
            **extra,
        )
    backend = LizyMLAdapter()
    if budget is not None:
        backend.set_memory_budget(budget)
    common: dict[str, Any] = {
        "job_store": store,
        "backend": backend,
        "dataframe": load_dataframe(str(data)),
        "broadcaster": broadcaster,
        "sink": admitted_sink(store, job, broadcaster),
    }
    if parent is not None:
        if resume:
            from lizystudio.services.training_resume import run_resume

            return run_resume(parent_job_id=parent.job_id, child_job=job, **common)
        return run_retune(
            parent_job=parent,
            child_job=job,
            n_trials=n_trials,
            expand_boundary=False,
            boundary_threshold=None,
            **common,
        )
    if job.job_type == "fit":
        return run_fit(job=job, config=job.config, **common)
    return run_tune(
        job=job, config=job.config, resume_from_existing_study=unpause, **common
    )


def fail_after_trials(patch: pytest.MonkeyPatch, count: int) -> None:
    """Interrupt an open round just before the next trial is allocated."""
    ask = optuna.Study.ask

    def stop(self: optuna.Study, *args: Any, **kwargs: Any) -> Any:
        if len(self.trials) == count:
            raise RuntimeError("synthetic interruption before next trial")
        return ask(self, *args, **kwargs)

    patch.setattr(optuna.Study, "ask", stop)


#: The text of an estimate's error (``None``: the spy's own), and what a refusal
#: shows of it: the same words, on one line.
CAUSES: list[tuple[str | None, str]] = [
    (None, "ValueError: p0118 assessment failure."),
    (
        "no bins in '/srv/p0118 data/model.txt'\nline\x07two",
        "ValueError: no bins in '/srv/p0118 data/model.txt' line two.",
    ),
    (
        "'train' //srv/data.json has no usable folds for 'validation'",
        "ValueError: 'train' //srv/data.json has no usable folds for 'validation'.",
    ),
]


def assert_names_the_cause(message: str, cause: str) -> None:
    """*message* is one printable line that names *cause*."""
    assert f"could not be estimated: {cause}" in message
    assert message.isprintable()


def record_statuses(patch: pytest.MonkeyPatch) -> list[str]:
    """Every status the primitive writes from now on, in order (P-0119)."""
    written: list[str] = []
    real = JobLifecycle._write_status_locked

    def write(self: JobLifecycle, job_id: str, status: str, **kwargs: Any) -> None:
        written.append(status)
        real(self, job_id, status, **kwargs)

    patch.setattr(JobLifecycle, "_write_status_locked", write)
    return written


def study_url(store: JobStore, job: Job) -> str:
    return _build_optuna_storage_url(store.job_dir(job.job_id))


def study_of(store: JobStore, job: Job) -> optuna.Study:
    return optuna.load_study(
        study_name=_build_optuna_study_name(job.job_id),
        storage=study_url(store, job),
    )


def reloaded(store: JobStore, job: Job) -> Job:
    found = store.get(job.job_id)
    assert found is not None
    return found


def summaries(job: Job) -> list[str]:
    return [w for w in job.warnings if w.startswith(SUMMARY_PREFIX)]


def wait_done(client: TestClient, job_id: str, timeout: float = 60.0) -> dict[str, Any]:
    """Poll ``GET /api/jobs/{id}`` until the job is terminal."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body: dict[str, Any] = client.get(f"/api/jobs/{job_id}").json()
        if body["status"] in ("completed", "failed", "cancelled"):
            return body
        time.sleep(0.05)
    msg = f"job {job_id} did not finish in {timeout}s"
    raise AssertionError(msg)


def wait_parent_free(store: JobStore, parent_id: str, timeout: float = 10.0) -> None:
    """The worker frees the parent after the slot, so the slot alone is early."""
    deadline = time.monotonic() + timeout
    while (child := store.get_locked_child(parent_id)) is not None:
        assert time.monotonic() < deadline, child
        time.sleep(0.02)


def wait_slot_free(store: JobStore, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while store.active_job_id is not None:
        assert time.monotonic() < deadline, store.active_job_id
        time.sleep(0.02)


def depths_of(trials: list[Any]) -> list[int]:
    return [t.params["max_depth"] for t in trials]


def split_by_limit(
    study: optuna.Study, budget: int, start: int = 0
) -> tuple[list[int], list[int]]:
    """The depths of the trials from *start*: within the trial limit, over it."""
    depths = depths_of(study.trials[start:])
    limit = per_trial(budget)
    light = [d for d in depths if trial_bytes(d) <= limit]
    return light, [d for d in depths if trial_bytes(d) > limit]


def trial_leaves(spy_file: Path) -> list[int]:
    """The leaves trained by trials: all calls but the auto-fit's last 5."""
    return spy.trained_leaves(spy_file)[:-5]


def pause_after_round_one(
    store: JobStore,
    data: Path,
    config: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    mode: Mode,
    budget: int | None,
) -> Job:
    """Run until a pause between two rounds parks the job, round 1 closed."""
    job = new_job(store, config, data)
    monkeypatch.setenv(spy.PAUSE_FLAG, str(store.path_for(job.job_id, "pause_flag")))
    paused = run_job(store, job, data, mode=mode, budget=budget)
    assert paused.status == "paused", paused.error
    monkeypatch.delenv(spy.PAUSE_FLAG)
    store.clear_pause(job.job_id)
    return reloaded(store, job)
