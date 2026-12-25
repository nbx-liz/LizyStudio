"""While the server runs: every run ends its child and gives back the pipe.

P-0126 acceptance criteria 4 and 5, through the app and the production launch
path with real children. This process is the server here, so it holds the
write ends; a pipe is named by its inode, which a reused fd cannot fake.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lizystudio.services import _child_entry, subprocess_runner
from lizystudio.services.jobs import JobStore
from tests.p0118_support import new_job, run_job, study_of, wait_slot_free
from tests.p0125_support import (
    RelaunchEnv,
    different,
    finish,
    load,
    store_of,
    write_data,
)
from tests.p0126_support import CONFIGS, SLOW, Children, needs_proc, wait_for

pytestmark = [pytest.mark.integration, needs_proc]


# The app fixture replaces ``subprocess.Popen`` with a recorder.
_POPEN = subprocess.Popen


class Launch:
    """One child this process launched, and the pipe to it."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdin is not None, "the child was started without a pipe"
        self.proc = proc
        self.pipe = os.fstat(proc.stdin.fileno()).st_ino


def writers_of(pid: int | str, pipes: set[int]) -> set[int]:
    """The *pipes* that process *pid* can write to."""
    found = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            inode = os.stat(fd).st_ino
            info = Path(f"/proc/{pid}/fdinfo/{fd.name}").read_text()
        except FileNotFoundError:
            continue  # the fd that lists this directory
        flags = int(info.split("flags:")[1].split()[0], 8)
        if inode in pipes and flags & os.O_ACCMODE != os.O_RDONLY:
            found.add(inode)
    return found


def holders_here(launches: list[Launch]) -> set[int]:
    """The pipes of *launches* that have any fd left in this process."""
    links = {f"pipe:[{launch.pipe}]": launch.pipe for launch in launches}
    found = set()
    for fd in Path("/proc/self/fd").iterdir():
        try:
            found.add(links.get(os.readlink(fd)))
        except FileNotFoundError:
            continue
    return {pipe for pipe in found if pipe is not None}


class App:
    """The app in subprocess mode; its launches are recorded."""

    def __init__(self, tmp_path: Path, patch: pytest.MonkeyPatch) -> None:
        self.env = RelaunchEnv(tmp_path, patch)
        self.children = Children(tmp_path, patch)
        self.patch = patch
        self.launches: list[Launch] = []
        self._procs: list[subprocess.Popen[bytes]] = []
        original = _POPEN

        def popen(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
            proc = original(*args, **kwargs)
            if _child_entry.MODULE not in args[0]:
                return proc
            self._procs.append(proc)
            self.launches.append(Launch(proc))
            return proc

        patch.setattr(subprocess_runner.subprocess, "Popen", popen)

    def assert_all_given_back(self, *exit_codes: int) -> None:
        """Every child was reaped with these codes, and no pipe is left."""
        assert [launch.proc.returncode for launch in self.launches] == [*exit_codes]
        assert [child.alive() for child in self.children.all()] == [False] * len(
            exit_codes
        )
        assert holders_here(self.launches) == set()

    def close(self) -> None:
        for proc in self._procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait(10)
        self.children.kill_all()


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[App]:
    found = App(tmp_path, monkeypatch)
    try:
        yield found
    finally:
        found.close()


@pytest.fixture()
def client(app: App) -> Iterator[TestClient]:
    with app.env.app("subprocess") as found:
        load(found, app.env.data)
        yield found


def _start(client: TestClient, config: str) -> Any:
    kind = "fit" if config == "fit" else "tune"
    return client.post(f"/api/workspace/{kind}", json={"config": CONFIGS[config]})


def test_fit_tune_and_retune_complete_with_exit_code_0(
    app: App, client: TestClient
) -> None:
    assert finish(client, _start(client, "fit"))["status"] == "completed"
    tuned = finish(client, _start(client, "tune"))
    assert tuned["status"] == "completed"
    url = f"/api/jobs/{tuned['job_id']}/retune"
    retuned = finish(client, client.post(url, json={"n_trials": 1}))
    assert retuned["status"] == "completed"
    app.assert_all_given_back(0, 0, 0)


def test_a_pause_ends_the_child_and_an_unpause_goes_on_in_a_new_one(
    app: App, client: TestClient
) -> None:
    store = store_of(client)
    app.children.hold("train")
    job_id = _start(client, "two rounds").json()["job_id"]
    app.children.held_at("train")
    assert client.post(f"/api/jobs/{job_id}/pause").status_code == 200
    app.children.release("train")
    wait_for(lambda: client.get(f"/api/jobs/{job_id}").json()["status"] == "paused", "")
    app.assert_all_given_back(0)
    paused = store.get(job_id)
    assert paused is not None
    first = [trial.params for trial in study_of(store, paused).trials]

    done = finish(client, client.post(f"/api/jobs/{job_id}/unpause"))

    assert (done["job_id"], done["status"]) == (job_id, "completed")
    after = [trial.params for trial in study_of(store, paused).trials]
    assert len(first) == 1  # the trial that ran when the pause came (P-0128)
    assert len(after) == 4
    assert after[:1] == first
    app.assert_all_given_back(0, 0)
    assert len(set(app.children.all())) == 2


def test_a_cancel_ends_the_child(app: App, client: TestClient) -> None:
    app.children.hold("train")
    started = _start(client, "fit")
    app.children.held_at("train")
    job_id = started.json()["job_id"]
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
    assert finish(client, started)["status"] == "cancelled"
    # The child turns the SIGTERM into its own cancelled outcome.
    app.assert_all_given_back(0)


def test_a_failed_job_ends_its_child(app: App, client: TestClient) -> None:
    write_data(app.env.data, different(app.env.frame, "values"))
    assert finish(client, _start(client, "fit"))["status"] == "failed"
    app.assert_all_given_back(0)


def test_an_exception_in_the_supervisor_kills_the_child(
    app: App, client: TestClient
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        app.children.held_at("train")
        msg = "p0126 supervisor failure"
        raise OSError(msg)

    app.patch.setattr(subprocess_runner, "_poll_progress", broken)
    app.children.hold("train")
    done = finish(client, _start(client, "fit"))
    assert done["status"] == "failed"
    assert "p0126 supervisor failure" in done["error"]
    app.assert_all_given_back(-9)


def test_a_child_that_survives_the_kill_ends_when_its_pipe_is_closed(
    app: App, client: TestClient
) -> None:
    # Run out twice while the child is held; the third wait has to reap it.
    app.patch.setattr(subprocess_runner, "_WAIT_TIMEOUT", 3.0)
    app.patch.setattr(
        subprocess_runner,
        "_poll_progress",
        lambda *_a, **_k: app.children.held_at("train"),
    )
    kills: list[int] = []
    app.patch.setattr(_POPEN, "kill", lambda proc: kills.append(proc.pid))
    app.children.hold("train")
    done = finish(client, _start(client, "fit"))
    # Read before anything here waits for the child: the supervisor reaped it.
    app.assert_all_given_back(1)
    assert done["status"] == "failed"
    assert kills == [app.launches[0].proc.pid]


def test_two_children_at_once_hold_no_write_end_of_either_pipe(
    app: App, tmp_path: Path
) -> None:
    """Criterion 5. Two stores, because one store admits one job at a time."""
    app.children.hold("train")
    data = app.env.data

    def fit(name: str) -> str:
        store = JobStore(tmp_path / name)
        job = new_job(store, CONFIGS["fit"], data)
        done = run_job(store, job, data, mode="subprocess", budget=None)
        wait_slot_free(store)
        return done.status

    with ThreadPoolExecutor(2) as pool:
        runs = [pool.submit(fit, name) for name in ("one", "two")]
        try:
            wait_for(lambda: app.children.events().count("train") == 2, "two trainings")
            pipes = {launch.pipe for launch in app.launches}
            pids = {launch.proc.pid for launch in app.launches}
            assert len(pipes) == len(pids) == 2
            assert pids == {child.pid for child in app.children.all()}
            assert [child.alive() for child in app.children.all()] == [True, True]
            for launch in app.launches:
                assert os.stat(f"/proc/{launch.proc.pid}/fd/0").st_ino == launch.pipe
                assert writers_of(launch.proc.pid, pipes) == set()
            # The same look finds both write ends where they belong.
            assert writers_of("self", pipes) == pipes
            assert holders_here(app.launches) == pipes
        finally:
            app.children.release("train")
        assert [run.result(SLOW) for run in runs] == ["completed", "completed"]
    app.assert_all_given_back(0, 0)
