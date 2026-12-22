"""The parent side of the P-0126 (Issue #621) tests: processes, holds, a server.

Nothing here uses a name P-0126 added to ``src``, so the tests fail on a tree
without it by what they observe: a child that goes on, or a pipe that is not
there. A process is always named by its pid and start time.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests import p0126_hold as child_side
from tests.p0118_support import fit_config, tune_config
from tests.p0125_support import LIGHT_SPACE, ROUTES, TWO_ROUNDS, RelaunchEnv, body_of

#: The tests identify processes and pipes through ``/proc``.
needs_proc = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")

#: How long a child may outlive its server (P-0126 criteria 1 to 3).
EXIT_LIMIT = 5.0
#: A server or a child spawns, imports and runs within this, also under load.
SLOW = 90.0

LAUNCHES = ("fit", "tune", *ROUTES)
CONFIGS = {
    "fit": fit_config(depth=3),
    "tune": tune_config(n_trials=2, space=LIGHT_SPACE),
    "two rounds": tune_config(n_trials=2, space=LIGHT_SPACE, re_tune=TWO_ROUNDS),
}
#: Two trials of 4 folds train first; this is the auto-fit's first call.
AUTO_FIT_CALL = 9


@dataclass(frozen=True)
class Identity:
    pid: int
    started: str

    @classmethod
    def parse(cls, text: str) -> Identity:
        pid, started = text.split()
        return cls(int(pid), started)

    def alive(self) -> bool:
        """The same process still runs; an unreaped zombie has ended."""
        try:
            stat = Path(f"/proc/{self.pid}/stat").read_text()
        except (FileNotFoundError, ProcessLookupError):
            return False
        fields = stat.rpartition(")")[2].split()
        return fields[19] == self.started and fields[0] not in ("Z", "X")

    def seconds_to_end(self, limit: float) -> float:
        """Wait until the process ended; fail when it outlives *limit*."""
        began = time.monotonic()
        while self.alive():
            waited = time.monotonic() - began
            assert waited < limit, f"child {self.pid} still runs after {waited:.1f} s"
            time.sleep(0.005)
        return time.monotonic() - began


class ExitWatch:
    """Times the end of a child from now on, while the test goes on."""

    def __init__(self, child: Identity, limit: float) -> None:
        self._child = child
        self._limit = limit
        self._seconds: float | None = None
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()

    def _watch(self) -> None:
        with contextlib.suppress(AssertionError):  # reported by the join
            self._seconds = self._child.seconds_to_end(self._limit)

    def assert_ended_in_time(self) -> None:
        self._thread.join(self._limit + 5)
        assert self._seconds is not None, (
            f"child {self._child.pid} outlived its server by {self._limit} s"
        )


def wait_for(ready: Callable[[], Any], what: str, timeout: float = SLOW) -> Any:
    deadline = time.monotonic() + timeout
    while not (found := ready()):
        assert time.monotonic() < deadline, f"no {what} within {timeout} s"
        time.sleep(0.02)
    return found


class Children:
    """The test side of :mod:`tests.p0126_hold`."""

    def __init__(self, tmp_path: Path, patch: pytest.MonkeyPatch) -> None:
        self.dir = tmp_path / "p0126"
        self.dir.mkdir()
        patch.setenv(child_side.DIR, str(self.dir))
        patch.setenv("PYTHONPATH", child_side.child_environment(tmp_path))
        patch.setenv("OMP_NUM_THREADS", "2")

    def hold(self, point: str, nth: int = 1, *, stubborn: bool = False) -> None:
        for name in ("reached", "release"):
            (self.dir / f"{point}.{name}").unlink(missing_ok=True)
        words = [point, str(nth), *(["stubborn"] if stubborn else [])]
        (self.dir / "hold").write_text(" ".join(words))

    def held_at(self, point: str) -> Identity:
        """Wait until a child is held at *point*, and check that it runs."""
        reached = self.dir / f"{point}.reached"
        text = wait_for(
            lambda: reached.exists() and reached.read_text(), f"child at {point}"
        )
        child = Identity.parse(text)
        assert child.alive()
        return child

    def release(self, point: str) -> None:
        (self.dir / f"{point}.release").touch()

    def fail_from(self, call: int) -> None:
        (self.dir / "fail_from").write_text(str(call))

    def events(self, child: Identity | None = None) -> list[str]:
        """What the children (or one of them) reached, in order."""
        found = [line.split() for line in self._lines("events")]
        return [what for pid, what in found if child is None or int(pid) == child.pid]

    def all(self) -> list[Identity]:
        return [Identity.parse(line) for line in self._lines("children")]

    def kill_all(self) -> None:
        for child in self.all():
            if child.alive():
                with contextlib.suppress(ProcessLookupError):
                    os.kill(child.pid, signal.SIGKILL)

    def _lines(self, name: str) -> list[str]:
        path = self.dir / name
        return path.read_text().splitlines() if path.exists() else []


class Server:
    """A real ``python -m lizystudio`` in forced subprocess mode."""

    def __init__(self, jobs_dir: Path, log: Path, *, own_group: bool) -> None:
        self.jobs_dir = jobs_dir
        self.own_group = own_group
        env = {
            **os.environ,
            "LIZYSTUDIO_FORCE_SUBPROCESS": "1",
            "LIZYSTUDIO_JOBS_DIR": str(jobs_dir),
            "LIZYSTUDIO_FILES_ROOT": str(jobs_dir.parent),
        }
        with log.open("wb") as out:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "lizystudio", "--port", "0"],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=own_group,
            )
        self.log = log

    def wait_ready(self) -> Server:
        """Wait until it answers; its startup recovery has written by then."""

        def port() -> str | None:
            text = self.log.read_text()
            assert self.proc.poll() is None, text
            found = re.search(r"running on http://127\.0\.0\.1:(\d+)", text)
            return found and found[1]

        self.url = f"http://127.0.0.1:{wait_for(port, 'server')}"
        return self

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        # One connection per call: none is left open to delay the shutdown.
        with httpx.Client(trust_env=False, timeout=30) as client:
            res = client.request(method, self.url + path, json=body)
        assert res.status_code == 200, res.text
        found: dict[str, Any] = res.json()
        return found

    def load(self, data: Path) -> None:
        self.call("POST", "/api/workspace/data/path", {"path": str(data)})

    def start(self, config: str) -> str:
        """Fit or Tune one of :data:`CONFIGS`; return the job id."""
        kind = "fit" if config == "fit" else "tune"
        body = {"config": CONFIGS[config]}
        return str(self.call("POST", f"/api/workspace/{kind}", body)["job_id"])

    def relaunch(self, route: str, job_id: str) -> str:
        found = self.call("POST", f"/api/jobs/{job_id}/{route}", body_of(route))
        return str(found["job_id"])

    def job(self, job_id: str) -> dict[str, Any]:
        return self.call("GET", f"/api/jobs/{job_id}")

    def wait_status(self, job_id: str, *wanted: str) -> dict[str, Any]:
        def settled() -> dict[str, Any] | None:
            job = self.job(job_id)
            return job if job["status"] not in ("pending", "running") else None

        job: dict[str, Any] = wait_for(settled, f"end of {job_id}")
        assert job["status"] in wanted, job
        return job

    def end(self, signum: signal.Signals) -> float:
        """Signal the server process alone, wait until it is gone, and return
        the time of the signal."""
        signalled = time.monotonic()
        os.kill(self.proc.pid, signum)
        self.proc.wait(30)
        return signalled

    def interrupt_group(self) -> None:
        """What Ctrl-C in a terminal does: SIGINT to the server's whole
        process group, its children included. Wait until the server is gone."""
        assert self.own_group, "this would interrupt the test run"
        os.killpg(self.proc.pid, signal.SIGINT)
        self.proc.wait(30)


class ServerEnv:
    """The jobs, data, servers and children of one test."""

    def __init__(self, tmp_path: Path, patch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self._env = RelaunchEnv(tmp_path, patch)
        self.data = self._env.data
        self.jobs_dir = self._env.jobs_dir
        self.children = Children(tmp_path, patch)
        self.servers: list[Server] = []

    def server(self, *, load: bool = True, own_group: bool = False) -> Server:
        """Start a server on the same jobs, with the data loaded."""
        log = self.tmp_path / f"server{len(self.servers)}.log"
        server = Server(self.jobs_dir, log, own_group=own_group)
        self.servers.append(server)
        server.wait_ready()
        if load:
            server.load(self.data)
        return server

    def launch(self, server: Server, name: str, parent_id: str | None) -> str:
        if parent_id is None:
            return server.start(name)
        return server.relaunch(name, parent_id)

    def parent_of(self, name: str) -> str | None:
        """A job made by an earlier run, for the routes that start from one."""
        return self._env.parent(name).job_id if name in ROUTES else None

    def close(self) -> None:
        for server in self.servers:
            if server.proc.poll() is None:
                server.proc.kill()
            server.proc.wait(30)
        self.children.kill_all()


@contextlib.contextmanager
def server_env(tmp_path: Path, patch: pytest.MonkeyPatch) -> Iterator[ServerEnv]:
    env = ServerEnv(tmp_path, patch)
    try:
        yield env
    finally:
        env.close()
