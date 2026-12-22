"""After a restart: the old child is gone and its job directory is left alone.

P-0126 acceptance criteria 3 and 7. What the startup recovery writes is not
new; that nothing changes the directory after it is.
"""

from __future__ import annotations

import signal
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.services.jobs import JobStore
from tests.p0118_support import study_of
from tests.p0125_support import files_of
from tests.p0126_support import (
    AUTO_FIT_CALL,
    EXIT_LIMIT,
    ExitWatch,
    Identity,
    ServerEnv,
    needs_proc,
    server_env,
    wait_for,
)

pytestmark = [pytest.mark.integration, needs_proc]

#: For what might still be written once the old child is gone.
_LATER = 1.0


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ServerEnv]:
    with server_env(tmp_path, monkeypatch) as found:
        yield found


def _stored_status(env: ServerEnv, job_id: str) -> str:
    job = JobStore(env.jobs_dir).get(job_id)
    assert job is not None
    return job.status


def _assert_left_alone(env: ServerEnv, job_id: str, child: Identity) -> None:
    """Nothing changes the directory after the recovery wrote to it.

    A *child* that is still there is let go only after the snapshot, and has
    all the time it needs to finish and write.
    """
    job_dir = env.jobs_dir / job_id
    before = files_of(job_dir)
    assert {"model.pkl", "optuna.db"} <= before.keys()
    env.children.release("train")
    wait_for(lambda: not child.alive(), "end of the old child")
    time.sleep(_LATER)
    after = files_of(job_dir)
    names = sorted(before.keys() | after.keys())
    changed = [name for name in names if before.get(name) != after.get(name)]
    assert changed == [], "written to after the recovery"


def _records(trials: list[Any]) -> list[tuple[Any, ...]]:
    return [
        (t.number, t.state, t.params, t.values, t.datetime_start, t.datetime_complete)
        for t in trials
    ]


@pytest.mark.parametrize("cancelled", [False, True], ids=["running", "cancelling"])
def test_the_recovered_job_is_not_written_to_by_its_old_child(
    cancelled: bool, env: ServerEnv
) -> None:
    """The child is held in the automatic Fit, so its checkpoint and study
    are on disk. For the cancel it also outlasts the parent's SIGTERM, which
    keeps the row ``running`` with the mark when the server goes. The new
    server starts at once, so its recovery and an old child that goes on
    overlap; when the child ended is asserted last."""
    server = env.server()
    env.children.hold("train", AUTO_FIT_CALL, stubborn=cancelled)
    job_id = server.start("tune")
    child = env.children.held_at("train")
    if cancelled:
        server.call("POST", f"/api/jobs/{job_id}/cancel")
    server.end(signal.SIGKILL)
    watch = ExitWatch(child, EXIT_LIMIT)
    assert _stored_status(env, job_id) == "running"
    assert (env.jobs_dir / job_id / "CANCEL").exists() == cancelled

    restarted = env.server(load=False)

    _assert_left_alone(env, job_id, child)
    expected = "cancelled" if cancelled else "failed"
    assert restarted.job(job_id)["status"] == expected
    assert env.children.all() == [child]
    watch.assert_ended_in_time()


def test_a_paused_job_stays_paused_and_can_still_be_continued(env: ServerEnv) -> None:
    server = env.server()
    env.children.hold("train")
    job_id = server.start("two rounds")
    child = env.children.held_at("train")
    server.call("POST", f"/api/jobs/{job_id}/pause")
    env.children.release("train")
    server.wait_status(job_id, "paused")
    assert not child.alive()
    server.end(signal.SIGKILL)

    restarted = env.server()

    assert restarted.job(job_id)["status"] == "paused"
    _assert_left_alone(env, job_id, child)
    assert restarted.relaunch("unpause", job_id) == job_id
    restarted.wait_status(job_id, "completed")


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGKILL])
def test_a_tune_cut_off_in_its_automatic_fit_can_be_resumed(
    signum: signal.Signals, env: ServerEnv
) -> None:
    server = env.server()
    env.children.hold("train", AUTO_FIT_CALL)
    job_id = server.start("tune")
    child = env.children.held_at("train")
    assert (env.jobs_dir / job_id / "model.pkl").is_file()
    server.end(signum)
    child.seconds_to_end(EXIT_LIMIT)
    env.children.release("train")

    restarted = env.server()
    assert restarted.job(job_id)["status"] == "failed"
    store = JobStore(env.jobs_dir)
    parent = store.get(job_id)
    assert parent is not None
    before = _records(study_of(store, parent).trials)
    resumed_id = restarted.relaunch("resume", job_id)
    restarted.wait_status(resumed_id, "completed")

    resumed = store.get(resumed_id)
    assert resumed is not None and resumed.tune_result is not None
    # The study a resumed job goes on with is the one in its checkpoint.
    checkpoint = LizyMLAdapter().load_checkpoint(store.job_dir(resumed_id))
    after = _records(checkpoint._study.trials)
    assert len(before) == 2
    assert len(after) == 3
    assert after[:2] == before
    shown = [(t["number"], t["params"]) for t in resumed.tune_result.trials]
    assert shown == [(number, params) for number, _, params, *_ in after]
