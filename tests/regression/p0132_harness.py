"""Event barriers and observations for P-0132 directory removal."""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from lizystudio.backends.types import DataRef
from lizystudio.services.jobs import JobStore
from tests.regression.p0119_harness import Gate


class LockAttempt:
    """One acquisition, including its eventual release."""

    def __init__(self, thread: threading.Thread) -> None:
        self.thread = thread
        self.asked = threading.Event()
        self.got = threading.Event()
        self.released = threading.Event()


class RecordingLock:
    """Wrap the real lifecycle lock and expose the order of lock sections."""

    def __init__(self, store: JobStore, monkeypatch: pytest.MonkeyPatch) -> None:
        self._lock = store._lc.lock
        self._guard = threading.Lock()
        self.attempts: list[LockAttempt] = []
        self.owner: LockAttempt | None = None
        self._watched: dict[threading.Thread, LockAttempt] = {}
        monkeypatch.setattr(store._lc, "lock", self)

    def watch(self, thread: threading.Thread) -> LockAttempt:
        """Observe the next request from a thread stopped at a gate."""
        with self._guard:
            attempt = LockAttempt(thread)
            self._watched[thread] = attempt
            return attempt

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        thread = threading.current_thread()
        with self._guard:
            attempt = self._watched.pop(thread, None) or LockAttempt(thread)
            self.attempts.append(attempt)
            attempt.asked.set()
        acquired = self._lock.acquire(blocking, timeout)
        if acquired:
            with self._guard:
                self.owner = attempt
                attempt.got.set()
        return acquired

    def release(self) -> None:
        with self._guard:
            assert self.owner is not None
            self.owner.released.set()
            self.owner = None
            self._lock.release()

    def __enter__(self) -> RecordingLock:
        self.acquire()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.release()

    def assert_waiting(self, attempt: LockAttempt, *, actor: str) -> None:
        assert attempt.asked.wait(2), f"the {actor} did not ask for the lock"
        assert not attempt.got.is_set(), f"the {actor} got the held lock"
        assert self.owner is not None, "the held actor does not own the lock"
        assert self.owner.thread is not attempt.thread


class ThreadGate(Gate):
    """A gate that identifies the actual actor, including HTTP pool threads."""

    thread: threading.Thread

    def hold(self) -> None:
        self.thread = threading.current_thread()
        super().hold()


class Removal:
    """Observe the actual unlink and both ends of rmtree for one job."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        directory: Path,
        lock: RecordingLock,
        *,
        refuse_once: Path | None = None,
    ) -> None:
        self.gate = ThreadGate()
        self.unlinks: list[LockAttempt | None] = []
        self.sections: list[tuple[LockAttempt | None, LockAttempt | None]] = []
        self.lock = lock
        self.directory = directory
        self.meta = directory / "meta.json"
        self.meta_missing_at_start: list[bool] = []
        calls = 0
        original_unlink = os.unlink
        original_rmtree = shutil.rmtree
        matches_meta = unlink_matcher(self.meta)

        def unlink(path: Any, *, dir_fd: int | None = None) -> None:
            if matches_meta(path, dir_fd):
                original_unlink(path, dir_fd=dir_fd)
                self.unlinks.append(lock.owner)
            else:
                original_unlink(path, dir_fd=dir_fd)

        def rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
            nonlocal calls
            if Path(path) != directory:
                original_rmtree(path, *args, **kwargs)
                return
            calls += 1
            first = calls == 1
            before = lock.owner
            self.meta_missing_at_start.append(not self.meta.exists())
            if first:
                self.gate.hold()
            try:
                original_rmtree(path, *args, **kwargs)
            finally:
                if first and refuse_once is not None:
                    assert refuse_once.exists(), "the first removal was not refused"
                    refuse_once.parent.chmod(0o700)
                self.sections.append((before, lock.owner))

        monkeypatch.setattr(os, "unlink", unlink)
        monkeypatch.setattr("lizystudio.services.jobs.shutil.rmtree", rmtree)

    def assert_ordered(self, *, removals: int = 1) -> None:
        assert len(self.sections) == removals
        assert self.meta_missing_at_start == [True] * removals
        assert len(self.unlinks) == 1
        owner = self.unlinks[0]
        assert owner is not None, "meta.json was removed outside the lock"
        assert owner.thread is self.gate.thread
        before, after = self.sections[0]
        assert owner is before is after, "removal crossed lock sections"
        assert owner.released.is_set()
        for before, after in self.sections:
            assert before is not None and before is after
            assert before.released.is_set()


def unlink_matcher(target: Path) -> Any:
    """Match unlink of an exact file, including rmtree's relative dir_fd call."""
    parent = target.parent.stat()

    def matches(path: Any, dir_fd: int | None) -> bool:
        candidate = Path(os.fsdecode(path))
        if dir_fd is None or candidate.is_absolute():
            return candidate == target
        return candidate == Path(target.name) and os.path.samestat(
            os.fstat(dir_fd), parent
        )

    return matches


def data_ref() -> DataRef:
    return DataRef("path", "/unused.csv", "unused.csv", "abc", (10, 2))


def assert_gone(store: JobStore, *directories: Path) -> None:
    assert all(not directory.exists() for directory in directories)
    assert not list(store.jobs_dir.rglob("CANCEL"))
    assert not list(store.jobs_dir.rglob("PAUSE"))


def hold_read(monkeypatch: pytest.MonkeyPatch, path: Path) -> Gate:
    """Stop the real reader after its exists check, just before opening."""
    gate = Gate()
    original = Path.read_text

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == path:
            gate.hold()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return gate


def hold_flag_replace(monkeypatch: pytest.MonkeyPatch, path: Path) -> ThreadGate:
    gate = ThreadGate()
    original = os.replace

    def replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if Path(dst) == path:
            gate.hold()
        original(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    return gate
