"""The child's entry module, started by hand (P-0126 acceptance criterion 6)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from lizystudio.services.jobs import JobStore
from lizystudio.services.subprocess_runner import _write_child_args
from tests.p0118_support import binary_frame, new_job, write_frame
from tests.p0126_support import CONFIGS, EXIT_LIMIT, SLOW, Children, needs_proc

pytestmark = [pytest.mark.integration, needs_proc]

_ENTRY = "lizystudio.services._child_entry"
_FLAG = "--exit-with-parent"


class Started:
    """A Fit, its launch arguments and the children started for it."""

    def __init__(self, tmp_path: Path, patch: pytest.MonkeyPatch) -> None:
        data = write_frame(tmp_path / "train.parquet", binary_frame())
        store = JobStore(tmp_path / "jobs")
        job = new_job(store, CONFIGS["fit"], data)
        self.children = Children(tmp_path, patch)
        self.outcome = store.path_for(job.job_id, "outcome")
        self.log = tmp_path / "child.log"
        self.args = _write_child_args(
            job=job,
            job_store=store,
            backend_name="lizyml",
            data_path=str(data),
            mode="job",
            parent_job_id=None,
            retune_n_trials=0,
            retune_expand_boundary=None,
            retune_boundary_threshold=None,
        )

    def run(self, module: str, *flags: str, stdin: int) -> subprocess.Popen[bytes]:
        with self.log.open("wb") as log:
            return subprocess.Popen(
                [sys.executable, "-m", module, *flags, *self.args],
                stdin=stdin,
                stdout=log,
                stderr=subprocess.STDOUT,
            )


@pytest.fixture()
def fit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Started]:
    started = Started(tmp_path, monkeypatch)
    try:
        yield started
    finally:
        started.children.kill_all()
        for path in started.args:
            Path(path).unlink(missing_ok=True)


@pytest.fixture()
def ended_pipe() -> Iterator[int]:
    """The read end of a pipe whose write end is already closed."""
    read_end, write_end = os.pipe()
    os.close(write_end)
    yield read_end
    os.close(read_end)


@pytest.mark.parametrize("module", [_ENTRY, "lizystudio.services.subprocess_runner"])
def test_without_the_flag_the_child_ignores_its_stdin(
    module: str, fit: Started, ended_pipe: int
) -> None:
    proc = fit.run(module, stdin=ended_pipe)
    assert proc.wait(SLOW) == 0, fit.log.read_text()
    assert "train" in fit.children.events()
    assert fit.outcome.is_file()


def test_with_the_flag_the_child_ends_before_any_heavy_import(
    fit: Started, ended_pipe: int
) -> None:
    proc = fit.run(_ENTRY, _FLAG, stdin=ended_pipe)
    assert proc.wait(SLOW) == 1
    assert fit.children.events() == ["startup"]
    assert not fit.outcome.exists()
    # Nothing is written, so that nothing can block the exit.
    assert fit.log.read_text() == ""


def test_a_ctrl_c_still_stops_a_watched_child_cleanly(fit: Started) -> None:
    """The terminal sends SIGINT to the child too, before the pipe closes."""
    fit.children.hold("train")
    proc = fit.run(_ENTRY, _FLAG, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        child = fit.children.held_at("train")
        os.kill(proc.pid, signal.SIGINT)
        child.seconds_to_end(EXIT_LIMIT)
        assert proc.wait(SLOW) == 0
    finally:
        proc.stdin.close()
    assert fit.outcome.is_file()
    log = fit.log.read_text()
    assert "Fatal Python error" not in log
    assert "Exception in thread" not in log
