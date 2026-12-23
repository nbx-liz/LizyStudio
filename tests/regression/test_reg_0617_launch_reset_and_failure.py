"""#617 / P-0127: the launch write against a reset, and launches that fail.

A reset must not be undone by the launch write (the P-0114 fence), and only a
launch that passed the start gate moves ``current_job_id``.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from lizystudio.services import _training_core, training
from tests.p0127_support import (
    KINDS,
    Launches,
    current_id,
    launch,
    prepare,
    record_other_job,
)
from tests.regression.p0119_harness import (
    Call,
    Env,
    Gate,
    env,
    short_reset_wait,
)

__all__ = ["env"]


@pytest.mark.parametrize("kind", KINDS)
def test_reset_between_the_start_gate_and_the_write_drops_the_write(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """AC4: the write is attempted after the reset, and dropped."""
    launches = Launches(monkeypatch)
    url = prepare(env, kind)
    record_other_job(env)
    gate = Gate()
    attempts: list[tuple[str, bool]] = []
    start_gate: list[bool] = []
    write = env.ws.note_current_job
    start = env.store.start

    def note(job_id: str, *, epoch: int) -> bool:
        by = "worker" if launches.in_worker() else "launch"
        if by == "launch":
            gate.hold()
        written = write(job_id, epoch=epoch)
        attempts.append((by, written))
        return written

    def spy_start(token: Any) -> bool:
        start_gate.append(start(token))
        return start_gate[-1]

    monkeypatch.setattr(env.ws, "note_current_job", note)
    monkeypatch.setattr(env.store, "start", spy_start)
    with short_reset_wait(monkeypatch, 0.3):
        call = Call(lambda: launch(env, url))
        gate.wait_reached()
        assert start_gate == [True]
        assert launches.threads == []
        env.reset()
        gate.release.set()
        assert call.result().status_code == 200
    launches.join_all()

    assert attempts[0] == ("launch", False)
    assert not any(written for _, written in attempts)
    assert len(launches.threads) == 1
    assert current_id(env) is None
    assert env.ws.previous_job_thread() is None


@pytest.mark.parametrize("kind", KINDS)
def test_reset_between_the_write_and_the_thread_start_clears_the_id(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """AC4: the id is seen written, the reset clears it, and neither the
    worker nor its registration brings it back."""
    launches = Launches(monkeypatch)
    url = prepare(env, kind)
    other = record_other_job(env)
    gate = Gate()
    launches.before_start = gate.hold
    with short_reset_wait(monkeypatch, 0.3):
        call = Call(lambda: launch(env, url))
        gate.wait_reached()
        job_id = env.store.active_job_id
        assert job_id is not None
        assert current_id(env) == job_id != other
        env.reset()
        assert current_id(env) is None
        gate.release.set()
        assert call.result().status_code == 200
    launches.join_all()

    assert len(launches.threads) == 1
    assert current_id(env) is None
    assert env.ws.previous_job_thread() is None


@pytest.mark.parametrize(("kind", "status"), [("fit", "failed"), ("unpause", "paused")])
def test_a_failed_join_leaves_the_id_alone(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, status: str
) -> None:
    """AC5: the previous worker never ends, so the launch is refused."""
    launches = Launches(monkeypatch)
    url = prepare(env, kind)
    other = record_other_job(env)
    started = len(launches.threads)
    stuck = threading.Thread(target=Gate().hold, daemon=True)
    stuck.start()
    env.ws.register_job_thread(stuck, epoch=env.ws.current_epoch(), job_id=other)
    monkeypatch.setattr(_training_core, "_JOIN_TIMEOUT", 0.05)

    assert launch(env, url).status_code == 409
    assert current_id(env) == other
    (launched,) = (j for j in env.store.list() if j.job_id != other)
    assert launched.status == status
    assert len(launches.threads) == started


@pytest.mark.parametrize("kind", ["fit", "unpause"])
def test_a_launch_refused_at_the_start_gate_leaves_the_id_alone(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """AC5: the run is revoked during the join (a force-release, without the
    workspace reset that would clear the id anyway)."""
    launches = Launches(monkeypatch)
    url = prepare(env, kind)
    other = record_other_job(env)
    started = len(launches.threads)
    gate = Gate()
    monkeypatch.setattr(
        training, "_join_previous_thread", gate.wrap(training._join_previous_thread)
    )
    call = Call(lambda: launch(env, url))
    gate.wait_reached()
    job_id = env.store.active_job_id
    assert job_id is not None
    env.store.force_release(job_id)
    gate.release.set()

    assert call.result().status_code == 409
    assert current_id(env) == other
    assert env.status(job_id) == "cancelled"
    assert len(launches.threads) == started


@pytest.mark.parametrize(
    ("kind", "cancel", "status"),
    [
        ("fit", False, "failed"),
        ("unpause", False, "paused"),
        ("fit", True, "cancelled"),
        ("unpause", True, "cancelled"),
    ],
)
def test_a_failed_thread_start_keeps_the_id_on_that_job(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, cancel: bool, status: str
) -> None:
    """AC5: the job the user last tried to start stays the current one."""
    launches = Launches(monkeypatch)
    url = prepare(env, kind)
    other = record_other_job(env)
    launched: list[str] = []

    def fail() -> None:
        job_id = env.store.active_job_id
        assert job_id is not None
        launched.append(job_id)
        if cancel:
            r = env.post(f"/api/jobs/{job_id}/cancel")
            assert r.status_code == 200, r.text
        raise RuntimeError("thread start failed")

    launches.before_start = fail
    with pytest.raises(RuntimeError, match="thread start failed"):
        launch(env, url)

    assert len(launched) == 1
    assert current_id(env) == launched[0] != other
    assert env.status(launched[0]) == status
    assert env.store.active_job_id == (launched[0] if status == "paused" else None)
