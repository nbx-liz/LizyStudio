"""P-0133 launch ownership without a server or an event loop."""

from dataclasses import FrozenInstanceError, fields
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest

from lizystudio.services import _training_core as core
from lizystudio.services import training, training_retune
from lizystudio.services.jobs import JobStore
from lizystudio.services.workspace import WorkspaceState
from tests.data_seed import ref_of
from tests.lifecycle_seed import admit_running, reserve_for_launch

pytestmark = pytest.mark.unit
NO_DATA = "No data loaded in workspace; cannot re-tune"
NO_PATH = (
    "Re-tune requires a file-backed dataset when OpenMP is active; "
    "please re-upload or save the current data before retrying"
)


@pytest.fixture()
def ws() -> WorkspaceState:
    workspace = WorkspaceState(backend=MagicMock())
    frame = pd.DataFrame({"x": [1, 2]})
    workspace.set_data(frame, ref_of(frame, "/a.csv"))
    return workspace


def replace(ws: WorkspaceState) -> None:
    frame = pd.DataFrame({"x": [3, 4]})
    ws.set_data(frame, ref_of(frame, "/b.csv"))


def snapshot(ws: WorkspaceState) -> Any:
    return core.LaunchData.from_view(ws.launch_view())


def test_launch_data_is_a_frozen_three_field_view(ws: WorkspaceState) -> None:
    view = ws.launch_view()
    data = core.LaunchData.from_view(view)
    ws.reset()
    replace(ws)
    assert {field.name for field in fields(data)} == {"dataframe", "path", "epoch"}
    assert data.dataframe is view.dataframe
    assert data.path == "/a.csv"
    assert data.epoch == view.current_epoch() != ws.current_epoch()
    with pytest.raises(FrozenInstanceError):
        data.path = "/b.csv"  # type: ignore[misc]
    ws.reset()
    empty = snapshot(ws)
    assert empty.dataframe is None and empty.path is None


@pytest.mark.parametrize("route", ["fit", "tune", "retune", "resume"])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("subprocess", [False, True])
def test_launchers_capture_before_the_join(
    route: str,
    explicit: bool,
    subprocess: bool,
    ws: WorkspaceState,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = JobStore(tmp_path / "jobs")
    assert ws.data_ref is not None
    parent = store.create(
        backend_name="lizyml", config={}, data_ref=ws.data_ref, job_type="tune"
    )
    relaunch = route in ("retune", "resume")
    child = store.create(
        backend_name="lizyml",
        config={},
        data_ref=ws.data_ref,
        job_type="fit" if route == "fit" else "tune",
        parent_job_id=parent.job_id if relaunch else None,
    )
    frame = ws.dataframe
    extra = {"data": snapshot(ws)} if explicit else {}
    if explicit:
        replace(ws)
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess", lambda: subprocess
    )
    expected_path = "/a.csv"
    calls: list[Any] = []

    def run_process(**kwargs: Any) -> Any:
        calls.append(kwargs["data_path"])
        return child

    def run_thread(**kwargs: Any) -> Any:
        calls.append(kwargs["dataframe"])
        return child

    monkeypatch.setattr(
        "lizystudio.services.subprocess_runner.run_job_in_subprocess", run_process
    )
    monkeypatch.setattr(training, "run_fit", run_thread)
    monkeypatch.setattr(training, "run_tune", run_thread)
    monkeypatch.setattr(training_retune, "run_retune", run_thread)
    monkeypatch.setattr(training_retune, "run_resume", run_thread)
    module = training_retune if relaunch else training
    monkeypatch.setattr(module, "_join_previous_thread", replace)
    common = dict(
        ws=ws,
        job_store=store,
        broadcaster=MagicMock(),
        reset_gen=reserve_for_launch(store, child),
        **extra,
    )
    if relaunch:
        if route == "retune":
            common.update(n_trials=1, expand_boundary=None, boundary_threshold=None)
        training_retune.start_retune_async(
            **common,
            parent_job=parent,
            child_job=child,
            mode="retune" if route == "retune" else "resume",
        )
    else:
        launcher = (
            training.start_fit_async if route == "fit" else training.start_tune_async
        )
        launcher(**common, job=child, config={}, dataframe=frame)
    worker = ws.previous_job_thread()
    assert worker is not None
    worker.join(5)
    assert not worker.is_alive()
    assert len(calls) == 1
    if subprocess:
        assert calls[0] == expected_path
    else:
        assert calls[0] is frame


@pytest.mark.parametrize("helper", ["shared", "retune"])
@pytest.mark.parametrize("explicit", [False, True])
def test_subprocess_helpers_accept_optional_data(
    helper: str,
    explicit: bool,
    ws: WorkspaceState,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = JobStore(tmp_path / "jobs")
    assert ws.data_ref is not None
    job = store.create(
        backend_name="lizyml", config={}, data_ref=ws.data_ref, job_type="tune"
    )
    token = admit_running(store, job)
    extra = {"data": snapshot(ws)} if explicit else {}
    replace(ws)
    calls: list[str] = []

    def run_process(**kwargs: Any) -> Any:
        calls.append(kwargs["data_path"])
        return job

    monkeypatch.setattr(
        "lizystudio.services.subprocess_runner.run_job_in_subprocess", run_process
    )
    if helper == "shared":
        core._run_subprocess_job(ws, job, store, None, token=token, epoch=0, **extra)
    else:
        training_retune._run_retune_subprocess(
            ws=ws,
            job_store=store,
            broadcaster=None,
            parent_job=job,
            child_job=job,
            n_trials=1,
            expand_boundary=None,
            boundary_threshold=None,
            epoch=0,
            token=token,
            **extra,
        )
    assert calls == ["/a.csv" if explicit else "/b.csv"]


@pytest.mark.parametrize(
    ("case", "subprocess", "error"),
    [
        ("launch_empty", False, NO_DATA),
        ("launch_pathless", True, NO_PATH),
        ("live_empty", False, NO_DATA),
        ("live_pathless", True, NO_PATH),
        ("epoch", False, NO_DATA),
        ("epoch", True, NO_DATA),
        ("launch_pathless_live_empty", True, NO_PATH),
        ("epoch_live_pathless", True, NO_PATH),
    ],
)
def test_retune_precheck_uses_launch_then_live_then_epoch(
    case: str,
    subprocess: bool,
    error: str,
    ws: WorkspaceState,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = JobStore(tmp_path / "jobs")
    assert ws.data_ref is not None
    parent = store.create(
        backend_name="lizyml", config={}, data_ref=ws.data_ref, job_type="tune"
    )
    child = store.create(
        backend_name="lizyml",
        config={},
        data_ref=ws.data_ref,
        job_type="tune",
        parent_job_id=parent.job_id,
    )
    if case == "launch_empty":
        ws.reset()
    elif case.startswith("launch_pathless"):
        ws.data_ref = None
    data = snapshot(ws)
    if case.startswith("epoch"):
        ws.reset()
    replace(ws)

    def join(workspace: WorkspaceState) -> None:
        if case in ("live_empty", "launch_pathless_live_empty"):
            workspace.reset()
        elif case in ("live_pathless", "epoch_live_pathless"):
            workspace.data_ref = None

    monkeypatch.setattr(training_retune, "_join_previous_thread", join)
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess", lambda: subprocess
    )
    runner = MagicMock()
    monkeypatch.setattr(training_retune, "run_retune", runner)
    monkeypatch.setattr(training_retune, "_run_retune_subprocess", runner)
    assert store.acquire_parent_lock(parent.job_id, child.job_id)
    epoch = ws.current_epoch()
    notes: list[tuple[str, int, str | None]] = []
    note = ws.note_current_job

    def record_note(job_id: str, *, epoch: int) -> bool:
        notes.append((job_id, epoch, store.active_job_id))
        return note(job_id, epoch=epoch)

    monkeypatch.setattr(ws, "note_current_job", record_note)
    training_retune.start_retune_async(
        ws=ws,
        job_store=store,
        broadcaster=MagicMock(),
        parent_job=parent,
        child_job=child,
        n_trials=1,
        expand_boundary=None,
        boundary_threshold=None,
        mode="retune",
        reset_gen=store.capture_reset_gen(),
        data=data,
    )
    worker = ws.previous_job_thread()
    if worker is not None:
        worker.join(5)
        assert not worker.is_alive()
    runner.assert_not_called()
    found = store.get(child.job_id)
    assert found is not None
    assert (found.status, found.error) == ("failed", error)
    assert ws.previous_job_thread() is None
    assert store.active_job_id is None
    assert store.get_locked_child(parent.job_id) is None
    assert notes == [(child.job_id, epoch, child.job_id)]
    assert ws.current_job_id == (child.job_id if ws.current_epoch() == epoch else None)
