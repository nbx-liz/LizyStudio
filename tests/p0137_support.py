"""Barrier observations for the P-0137 deletion tests."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from lizystudio.services import jobs
from lizystudio.services.jobs import JobStore
from tests.regression.p0119_harness import WAIT, Call, Gate


def children_with_extra_holds(tmp_path: Path, patch: pytest.MonkeyPatch) -> Any:
    from tests.p0126_support import Children

    children = Children(tmp_path, patch)
    site = Path(os.environ["PYTHONPATH"]) / "sitecustomize.py"
    hold_path = Path(__file__).with_name("p0137_hold.py").resolve()
    with site.open("a", encoding="utf-8") as file:
        file.write(
            "\nextra_spec = importlib.util.spec_from_file_location("
            f"'p0137_hold', {str(hold_path)!r})\n"
            "extra = importlib.util.module_from_spec(extra_spec)\n"
            "extra_spec.loader.exec_module(extra)\n"
            "extra.install(module)\n"
        )
    return children


class ObservedDelete:
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, store: JobStore, ids: list[str]
    ) -> None:
        self.directories = [store.job_dir(job_id) for job_id in ids]
        self.removals: list[Path] = []
        self.wait = Gate()
        self.observed = threading.Event()
        self.wait_started = threading.Event()
        original = jobs.shutil.rmtree

        def remove(path: Any, *args: Any, **kwargs: Any) -> None:
            if Path(path) in self.directories:
                self.removals.append(Path(path))
            original(path, *args, **kwargs)

        monkeypatch.setattr(jobs.shutil, "rmtree", remove)
        deletion = sys.modules.get("lizystudio.services._job_deletion")
        if deletion is not None:
            original_sleep = deletion.sleep

            def sleeping(seconds: float) -> None:
                self.wait_started.set()
                self.observed.set()
                self.wait.hold()
                original_sleep(seconds)

            monkeypatch.setattr(deletion, "sleep", sleeping)

    def begin(self, client: Any, url: str) -> Call:
        def delete() -> Any:
            try:
                return client.delete(url)
            finally:
                self.observed.set()

        return Call(delete)

    def assert_waiting(self) -> None:
        assert self.observed.wait(WAIT), "Delete neither waited nor answered"
        assert not self.removals, "Delete removed a directory while a writer was held"
        assert all(d.is_dir() and (d / "meta.json").is_file() for d in self.directories)
        assert self.wait_started.is_set(), (
            "Delete answered before entering the writer wait"
        )
        self.wait.wait_reached()


def assert_clean(store: JobStore, ids: list[str]) -> None:
    with store.lifecycle_lock:
        for job_id in ids:
            assert job_id not in store._lc._tokens
            assert not any(token.job_id == job_id for token in store._lc._passed_gate)
            assert not store._lc.writers.marks.get(job_id)
            assert not store._lc.writers.requests.get(job_id)
            assert store.active_job_id != job_id
            assert not store.is_cancel_requested(job_id)
            assert not store.is_pause_requested(job_id)
        assert not store._lc.writers.worker_tokens(set(ids))


def assert_mark_count(store: JobStore, job_id: str, count: int) -> None:
    with store.lifecycle_lock:
        assert store._lc.writers.marks[job_id] == count
