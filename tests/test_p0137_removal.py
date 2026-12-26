"""P-0137 fixed-target removal and gate refusal cases."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lizystudio.services import jobs
from tests.lifecycle_seed import seed_status
from tests.p0127_support import launch, use_subprocess
from tests.p0137_support import assert_clean, assert_mark_count
from tests.regression.p0119_harness import Call, Env, Gate, env, metric
from tests.test_p0137_delete import parent_and_child
from tests.test_p0137_refusals import assert_error

__all__ = ["env"]


def new_child(env: Env, parent: str, status: str) -> str:
    child = env.store.create(
        backend_name="lizyml",
        config=env.config,
        data_ref=env.ws.data_ref,
        job_type="tune",
        parent_job_id=parent,
    ).job_id
    seed_status(env.store, child, status)
    return child


@pytest.mark.parametrize("status", ["completed", "pending"])
@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_cascade_removes_child_with_broken_results(
    env: Env, monkeypatch: pytest.MonkeyPatch, status: str, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    root, _ = parent_and_child(env, 1)
    child = new_child(env, root, status)
    env.store.path_for(child, "tune_result").write_text("broken", encoding="utf-8")
    before = metric(env.client, "tune", "cancelled")
    response = env.client.delete(f"/api/jobs/{root}?cascade=true")
    assert response.status_code == 200, response.text
    assert response.json()["removed_job_ids"] == [root, child]
    assert not env.store.job_dir(child).exists()
    if status == "pending":
        assert env.rec.terminal_frames(child) == ["error:JOB_CANCELLED"]
        assert metric(env.client, "tune", "cancelled") == before + 1
    if hasattr(env.store._lc, "writers"):
        assert_clean(env.store, [root, child])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_child_held_before_admission_is_refused_after_delete(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    root, parent = parent_and_child(env, 1)
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    gate = Gate()
    monkeypatch.setattr(env.store, "admit", gate.wrap(env.store.admit))
    request = Call(lambda: launch(env, f"/api/jobs/{parent}/retune"))
    try:
        gate.wait_reached()
        (child,) = env.store.get_child_job_ids(parent)
        assert env.client.delete(f"/api/jobs/{root}?cascade=true").status_code == 200
        assert not env.store.job_dir(child).exists()
    finally:
        gate.release.set()
    assert_error(request.result(), 409, "JOB_CONFLICT")
    assert env.trainer.tune_calls == 0
    assert env.store.get_locked_child(parent) is None
    assert env.store.get(child) is None
    assert not env.store.job_dir(child).exists()
    if hasattr(env.store._lc, "writers"):
        assert_clean(env.store, [root, child])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_exception_during_second_removal_keeps_paused_slot(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "subprocess":
        use_subprocess(monkeypatch)
    root, _ = parent_and_child(env, 1)
    paused = new_child(env, root, "paused")
    terminal = new_child(env, root, "completed")
    pending = new_child(env, root, "pending")
    before = metric(env.client, "tune", "cancelled")
    with env.store.lifecycle_lock:
        env.store._slot.claim(paused)
    iterdir = Path.iterdir
    rmtree = jobs.shutil.rmtree

    def ordered(path: Path) -> Any:
        entries = iterdir(path)
        if path == env.store.jobs_dir:
            return iter(sorted(entries, key=lambda entry: entry.name == terminal))
        return entries

    def fail_removal(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == env.store.job_dir(terminal):
            raise RuntimeError("second removal failed")
        rmtree(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", ordered)
        patch.setattr(jobs.shutil, "rmtree", fail_removal)
        with pytest.raises(RuntimeError, match="second removal failed"):
            env.client.delete(f"/api/jobs/{root}?cascade=true")
    assert not env.store.job_dir(root).exists()
    assert env.status(paused) == "paused"
    assert env.store.active_job_id == paused
    for job_id in [root, paused, terminal, pending]:
        assert_mark_count(env.store, job_id, 0)
    assert env.status(pending) == "cancelled"
    assert env.rec.terminal_frames(pending) == ["error:JOB_CANCELLED"]
    assert metric(env.client, "tune", "cancelled") == before + 1
    assert env.client.delete(f"/api/jobs/{paused}").status_code == 200
    assert env.client.delete(f"/api/jobs/{pending}").status_code == 200
    assert env.rec.terminal_frames(pending) == ["error:JOB_CANCELLED"]
    assert_clean(env.store, [root, paused, terminal, pending])
