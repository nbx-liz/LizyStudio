"""P-0132: store-level removal ordering, readers and best-effort errors."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lizystudio.services._job_lifecycle_types import AdmissionRefused, Outcome
from lizystudio.services.jobs import JobStore
from tests.lifecycle_seed import admit_running
from tests.regression.p0119_harness import Call, Reaper
from tests.regression.p0132_harness import (
    RecordingLock,
    Removal,
    ThreadGate,
    assert_gone,
    data_ref,
    hold_flag_replace,
    hold_read,
    unlink_matcher,
)

pytestmark = pytest.mark.unit


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[JobStore]:
    reaper = Reaper()
    try:
        yield JobStore(tmp_path / "jobs")
    finally:
        reaper.close()


def create(store: JobStore, parent_id: str | None = None) -> str:
    job, _ = store.create_child(
        backend_name="lizyml",
        config={},
        data_ref=data_ref(),
        job_type="tune",
        parent_job_id=parent_id,
    )
    return job.job_id


@pytest.mark.parametrize("operation", ["pause", "reset", "commit", "admit"])
def test_lifecycle_waits_for_removal(
    store: JobStore, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """Row 3 (a-d): all lifecycle writers run after the whole removal."""
    parent_id = create(store) if operation == "admit" else None
    job_id = create(store, parent_id)
    job = store.get(job_id)
    assert job is not None
    token = admit_running(store, job) if operation != "admit" else None
    generation = store.capture_reset_gen()
    directory = store.job_dir(job_id)
    lock = RecordingLock(store, monkeypatch)
    removal = Removal(monkeypatch, directory, lock)
    delete = Call(lambda: store.delete(job_id))
    removal.gate.wait_reached()
    start = ThreadGate()

    def operate() -> Any:
        start.hold()
        if operation == "pause":
            return store.pause(job_id)
        if operation == "reset":
            return store.reset_cancel_active()
        if operation == "commit":
            assert token is not None
            return store.commit(token, Outcome(status="completed"))
        return store.admit(
            job_id, expect="pending", reset_gen=generation, slot_rule="claim"
        )

    other = Call(operate)
    start.wait_reached()
    attempt = lock.watch(start.thread)
    start.release.set()
    try:
        lock.assert_waiting(attempt, actor=operation)
        assert lock.owner is not None and lock.owner.thread is removal.gate.thread
        assert directory.is_dir()
        assert not removal.meta.exists()
    finally:
        removal.gate.release.set()
    assert delete.result() == [job_id]
    if operation == "commit":
        with pytest.raises(FileNotFoundError):
            other.result()
    elif operation == "admit":
        with pytest.raises(AdmissionRefused):
            other.result()
    else:
        other.result()
    assert attempt.got.is_set() and attempt.released.is_set()
    removal.assert_ordered()
    assert_gone(store, directory)
    if token is not None:
        assert store.abandon(token)


@pytest.mark.parametrize("flag", ["cancel", "pause"])
def test_raw_flag_precedes_removal(
    store: JobStore, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """Row 4: a delete waits for a raw flag's atomic move."""
    job_id = create(store)
    directory = store.job_dir(job_id)
    lock = RecordingLock(store, monkeypatch)
    removal = Removal(monkeypatch, directory, lock)
    flag_gate = hold_flag_replace(monkeypatch, directory / flag.upper())
    request = Call(lambda: getattr(store, f"request_{flag}")(job_id))
    flag_gate.wait_reached()
    start = ThreadGate()
    delete = Call(start.wrap(lambda: store.delete(job_id)))
    start.wait_reached()
    attempt = lock.watch(start.thread)
    start.release.set()
    try:
        lock.assert_waiting(attempt, actor="delete")
        assert lock.owner is not None and lock.owner.thread is flag_gate.thread
        assert removal.meta.is_file()
    finally:
        flag_gate.release.set()
        removal.gate.release.set()
    request.result()
    assert delete.result() == [job_id]
    assert attempt.got.is_set() and attempt.released.is_set()
    removal.gate.wait_reached()
    removal.assert_ordered()
    assert_gone(store, directory)


def test_log_lost_between_check_and_read(
    store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row 5(e): the log vanishes while the reader is opening it."""
    job_id = create(store)
    path = store.path_for(job_id, "log")
    path.write_text("log", encoding="utf-8")
    gate = hold_read(monkeypatch, path)
    reader = Call(lambda: store.get_log(job_id))
    gate.wait_reached()
    delete = Call(lambda: store.delete(job_id))
    try:
        assert delete.result() == [job_id]
    finally:
        gate.release.set()
    assert reader.result() == ""


@pytest.mark.parametrize("meta_denied", [False, True], ids=["present", "denied"])
def test_damaged_row_raises_original_error(
    store: JobStore, monkeypatch: pytest.MonkeyPatch, meta_denied: bool
) -> None:
    """Row 6 (a-b): sidecar loss alone is a damaged row."""
    job_id = create(store)
    meta = store.path_for(job_id, "meta")
    fit = store.path_for(job_id, "fit_result")
    fit.write_text("{}", encoding="utf-8")
    original_read = Path.read_text
    original_stat = Path.stat
    error = FileNotFoundError("fit result disappeared")
    failed = False

    def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal failed
        if path == fit:
            failed = True
            raise error
        return original_read(path, *args, **kwargs)

    def stat(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if failed and meta_denied and path == meta:
            raise PermissionError("meta stat refused")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "stat", stat)
    with pytest.raises(FileNotFoundError) as caught:
        store.get(job_id)
    assert caught.value is error


@pytest.mark.parametrize("partial", [False, True], ids=["gone", "partial"])
def test_two_collected_deletes(
    store: JobStore, monkeypatch: pytest.MonkeyPatch, partial: bool
) -> None:
    """Row 7 (a-b): the second delete rechecks under the lock."""
    job_id = create(store)
    directory = store.job_dir(job_id)
    refused = None
    if partial:
        refused = directory / "protected" / "file"
        refused.parent.mkdir()
        refused.touch()
        refused.parent.chmod(0o500)

    lock = RecordingLock(store, monkeypatch)
    removal = Removal(monkeypatch, directory, lock, refuse_once=refused)
    collected = ThreadGate()
    scan = store._lineage.get_child_job_ids

    def scan_children(current: str) -> list[str]:
        children = scan(current)
        if not collected.reached.is_set():
            collected.hold()
        return children

    monkeypatch.setattr(store._lineage, "get_child_job_ids", scan_children)
    second = Call(lambda: store.delete(job_id, cascade=True))
    collected.wait_reached()
    first = Call(lambda: store.delete(job_id, cascade=True))
    removal.gate.wait_reached()
    attempt = lock.watch(collected.thread)
    collected.release.set()
    try:
        lock.assert_waiting(attempt, actor="second delete")
        assert lock.owner is not None and lock.owner.thread is removal.gate.thread
    finally:
        removal.gate.release.set()
    assert first.result() == [job_id]
    assert second.result() == [job_id]
    assert attempt.got.is_set() and attempt.released.is_set()
    removal.assert_ordered(removals=2 if partial else 1)
    assert_gone(store, directory)


@pytest.mark.parametrize("refusal", ["other_file", "meta"])
def test_incomplete_removal_warns_and_cascade_continues(
    store: JobStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    refusal: str,
) -> None:
    """Row 8: real rmtree refusal paths preserve best-effort answers."""
    parent_id = create(store)
    child_id = create(store, parent_id)
    directory = store.job_dir(parent_id)
    child_dir = store.job_dir(child_id)
    meta = directory / "meta.json"
    other = directory / "other"
    other.touch()
    protected = directory / "protected"
    if refusal == "other_file":
        protected.mkdir()
        (protected / "file").touch()
        protected.chmod(0o500)
    else:
        original_unlink = os.unlink
        matches = unlink_matcher(meta)

        def unlink(path: Any, *, dir_fd: int | None = None) -> None:
            if matches(path, dir_fd):
                raise PermissionError("meta unlink refused")
            original_unlink(path, dir_fd=dir_fd)

        monkeypatch.setattr(os, "unlink", unlink)

    try:
        assert store.delete(parent_id, cascade=True) == [parent_id, child_id]
        assert directory.is_dir()
        assert not other.exists()
        assert_gone(store, child_dir)
        assert meta.exists() == (refusal == "meta")
        assert [row.job_id for row in store.list()] == (
            [parent_id] if refusal == "meta" else []
        )
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.name == "lizystudio.services.jobs"
            and record.levelname == "WARNING"
        ]
        assert warnings == [f"event='job.delete_incomplete' job={parent_id}"]
    finally:
        if protected.exists():
            protected.chmod(0o700)
