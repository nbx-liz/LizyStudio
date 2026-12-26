"""Data, app runs and assertions of the P-0125 (Issue #625) tests.

Nothing here uses a name P-0125 added to ``src``, so the API and worker tests
fail on a tree without it by what they observe, not by an import error.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from lizystudio.server import create_app
from lizystudio.services._job_warnings import install_job_warning_hooks
from lizystudio.services.jobs import Job, JobStore
from tests import p0118_spy as spy
from tests.p0118_support import (
    Mode,
    binary_frame,
    fail_after_trials,
    new_job,
    pause_after_round_one,
    run_job,
    tune_config,
    wait_done,
    wait_slot_free,
)

Kind = Literal["values", "names", "rows"]
KINDS: tuple[Kind, ...] = ("values", "names", "rows")

#: Each relaunch route, and how the job it starts from ended.
ROUTES = {"unpause": "paused", "retune": "completed", "resume": "failed"}

LIGHT_SPACE = {"max_depth": {"type": "int", "low": 3, "high": 4}}
TWO_ROUNDS = {"n_rounds": 2, "n_trials": 2, "expand_boundary": False}


def different(frame: pd.DataFrame, kind: Kind, column: str = "x0") -> pd.DataFrame:
    """*frame* with one kind of difference; the rest stays as it was."""
    if kind == "values":
        return frame.assign(**{column: frame[column] + 1})
    if kind == "names":
        return frame.rename(columns={column: f"{column}_renamed"})
    return pd.concat([frame, frame.iloc[:50]], ignore_index=True)


def same_bits(frame: pd.DataFrame, column: str = "x0") -> pd.DataFrame:
    """*frame* with a float column replaced by the integers of its bits."""
    return frame.assign(**{column: frame[column].to_numpy().view("i8")})


def write_data(path: Path, frame: pd.DataFrame) -> Path:
    """Write *frame* as the suffix of *path* says."""
    if path.suffix == ".csv":
        frame.to_csv(path, index=False)
    else:
        frame.to_parquet(path)
    return path


def old_fingerprint(frame: pd.DataFrame) -> str:
    """The fingerprint every job before P-0125 recorded."""
    rows = pd.util.hash_pandas_object(frame)
    return hashlib.sha256(rows.to_numpy().tobytes()).hexdigest()[:16]


def body_of(route: str) -> dict[str, Any] | None:
    if route == "unpause":
        return None
    return {} if route == "resume" else {"n_trials": 1}


def files_of(job_dir: Path) -> dict[str, bytes]:
    """Every file of the job: status, flags, outcome, checkpoint and study."""
    return {
        str(path.relative_to(job_dir)): path.read_bytes()
        for path in sorted(job_dir.rglob("*"))
        if path.is_file()
    }


def assert_mismatch(response: Any, *, filename: str, rows: int, columns: int) -> None:
    """The 409 names the job's file and shape, and says to load it again."""
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "DATA_MISMATCH"
    message = error["message"]
    assert filename in message
    assert f"{rows} rows, {columns} columns" in message
    assert "Load that data again" in message


class RelaunchEnv:
    """A jobs directory, a data file and the recorded training of one test."""

    def __init__(
        self,
        tmp_path: Path,
        patch: pytest.MonkeyPatch,
        suffix: str = ".parquet",
        frame: pd.DataFrame | None = None,
    ) -> None:
        self.tmp_path = tmp_path
        self.patch = patch
        self.jobs_dir = tmp_path / "jobs"
        self.frame = binary_frame() if frame is None else frame
        self.data = write_data(tmp_path / f"train{suffix}", self.frame)
        self.trained = tmp_path / "trained.txt"
        self.tuned = tmp_path / "tuned.txt"
        self.checked = tmp_path / "checked.txt"
        patch.setenv(spy.SPY_FILE, str(self.trained))
        patch.setenv(spy.CHECK_FILE, str(self.checked))
        patch.setenv("PYTHONPATH", spy.child_environment(tmp_path))
        patch.setenv("LIZYSTUDIO_JOBS_DIR", str(self.jobs_dir))
        patch.setattr(
            "lizystudio.security.ALLOWED_FILES_ROOT",
            Path(tempfile.gettempdir()).resolve(),
        )
        spy.install(patch.setattr)
        install_job_warning_hooks()

    def parent(self, route: str, *, open_resume: bool = False) -> Job:
        """A real Tune of :attr:`data` that ended as *route* needs."""
        store = JobStore(self.jobs_dir)
        ending = ROUTES[route]
        config = tune_config(
            n_trials=3 if open_resume and ending == "failed" else 2,
            space=LIGHT_SPACE,
            re_tune=TWO_ROUNDS if ending == "paused" else None,
        )
        if ending == "paused":
            return pause_after_round_one(
                store, self.data, config, self.patch, mode="thread", budget=None
            )
        job = new_job(store, config, self.data)
        with self.patch.context() as patch:
            if ending == "failed":
                if open_resume:
                    fail_after_trials(patch, 2)
                else:
                    # Two trials of 4 folds train; the auto-fit's first call fails.
                    patch.setenv(spy.FAIL_FROM_CALL, "9")
            done = run_job(store, job, self.data, mode="thread", budget=None)
        assert done.status == ending, done.error
        assert (store.job_dir(job.job_id) / "model.pkl").is_file()
        return done

    @contextmanager
    def app(self, mode: Mode = "thread") -> Iterator[TestClient]:
        """The app in *mode*, with no data loaded; its training is recorded."""
        self.patch.setattr(
            "lizystudio.services.openmp_detect.should_use_subprocess",
            lambda: mode == "subprocess",
        )
        self.patch.setenv(spy.TUNE_FILE, str(self.tuned))
        self.trained.unlink(missing_ok=True)
        self.checked.unlink(missing_ok=True)
        with TestClient(create_app()) as client:
            yield client

    @property
    def trainings(self) -> int:
        """``lightgbm.train`` calls in the server and in its children."""
        return len(spy.trained_leaves(self.trained))

    @property
    def tunings(self) -> int:
        """``Model.tune`` calls in the server and in its children."""
        return len(self.tuned.read_text().split()) if self.tuned.exists() else 0

    def steps_of_the_trainer(self, mode: Mode) -> list[str]:
        """What the one worker that trained did, in order: ``accepted`` or
        ``refused`` for a comparison, ``trained`` for a training call.

        The API compares too, on a request thread; those are left out.
        """
        lines = [line.split() for line in self.checked.read_text().splitlines()]
        [worker] = {(pid, thread) for pid, thread, what in lines if what == "trained"}
        assert (int(worker[0]) == os.getpid()) == (mode == "thread")
        return [what for pid, thread, what in lines if (pid, thread) == worker]


def store_of(client: TestClient) -> JobStore:
    store: JobStore = client.app.state.job_store  # type: ignore[attr-defined]
    return store


def load(client: TestClient, path: Path) -> None:
    res = client.post("/api/workspace/data/path", json={"path": str(path)})
    assert res.status_code == 200, res.text


def upload(client: TestClient, path: Path, filename: str) -> None:
    res = client.post(
        "/api/workspace/data/upload", files={"file": (filename, path.read_bytes())}
    )
    assert res.status_code == 200, res.text


def finish(client: TestClient, response: Any) -> dict[str, Any]:
    """Wait for the job a launch route started, and for its slot."""
    assert response.status_code == 200, response.text
    done = wait_done(client, response.json()["job_id"])
    wait_slot_free(store_of(client))
    return done


def as_saved_before_p0125(jobs_dir: Path, job_id: str, frame: pd.DataFrame) -> None:
    """Give the stored job the fingerprint an earlier Studio wrote for *frame*."""
    meta_path = jobs_dir / job_id / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["data_ref"]["fingerprint"] = old_fingerprint(frame)
    meta_path.write_text(json.dumps(meta))


def copy_job(source: Path, jobs_dir: Path) -> Path:
    target = jobs_dir / source.name
    shutil.copytree(source, target)
    return target
