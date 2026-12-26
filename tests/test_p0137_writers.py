"""P-0137 writer lifetime and launch failure tests."""

from __future__ import annotations

from typing import Any

import pytest

from lizystudio.services._job_lifecycle_types import RunToken
from tests.p0127_support import Launches, launch, prepare
from tests.regression.p0119_harness import Env, env

__all__ = ["env"]


def test_worker_entries_are_per_run() -> None:
    from lizystudio.services._job_writers import JobWriters

    writers = JobWriters()
    old = RunToken("child", 1)
    new = RunToken("child", 2, "paused")
    writers.start(old, ("parent", "root"))
    writers.start(new, ("parent", "root"))
    assert writers.worker_tokens({"root"}) == {old, new}
    writers.finish(new)
    assert writers.worker_tokens({"parent"}) == {old}
    writers.finish(old)
    assert writers.worker_tokens({"child"}) == set()


def test_child_poll_outlives_supervisor() -> None:
    from lizystudio.services._job_writers import JobWriters

    writers = JobWriters()
    token = RunToken("child", 1)
    returncode = None
    writers.start(token, ("parent",))
    writers.keep_process(token, lambda: returncode)
    writers.finish(token)
    assert writers.worker_tokens({"parent"}) == {token}
    returncode = 0
    assert writers.worker_tokens({"parent"}) == set()


def test_confirmed_child_exit_does_not_release_supervisor() -> None:
    from lizystudio.services._job_writers import JobWriters

    writers = JobWriters()
    token = RunToken("child", 1)
    writers.start(token, ("root",))
    writers.keep_process(token, lambda: 0)
    assert writers.worker_tokens({"root"}) == {token}
    writers.finish(token)
    assert writers.worker_tokens({"root"}) == set()


def test_failed_abort_revokes_run_and_releases_slot(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    launches = Launches(monkeypatch)
    url = prepare(env, "retune")
    tokens: list[RunToken] = []

    def fail_start() -> None:
        raise RuntimeError("thread start failed")

    def fail_abort(token: RunToken, error: str) -> Any:
        tokens.append(token)
        raise OSError("terminal write failed")

    launches.before_start = fail_start
    monkeypatch.setattr(env.store, "abort", fail_abort)
    with pytest.raises(RuntimeError, match="thread start failed"):
        launch(env, url)
    assert len(tokens) == 1
    assert not env.store.is_live(tokens[0])
    assert env.store.active_job_id is None
    assert env.trainer.tune_calls == 0
