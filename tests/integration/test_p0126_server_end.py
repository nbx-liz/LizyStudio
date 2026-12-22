"""A training child ends with its server, however the server ends (P-0126).

Acceptance criteria 1 and 2, against a real server in subprocess mode. Only
the server's own pid is signalled; the child is held in Python meanwhile, so
that nothing but the end of its server can end it.
"""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.p0126_support import EXIT_LIMIT, LAUNCHES, ServerEnv, needs_proc, server_env

pytestmark = [pytest.mark.integration, needs_proc]

_SIGNALS = (signal.SIGTERM, signal.SIGKILL)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ServerEnv]:
    with server_env(tmp_path, monkeypatch) as found:
        yield found


@pytest.mark.parametrize("signum", _SIGNALS, ids=lambda s: s.name)
@pytest.mark.parametrize("launch", LAUNCHES)
def test_a_child_held_in_training_ends_with_its_server(
    launch: str, signum: signal.Signals, env: ServerEnv
) -> None:
    parent_id = env.parent_of(launch)
    server = env.server()
    env.children.hold("train")
    env.launch(server, launch, parent_id)
    child = env.children.held_at("train")
    assert env.children.all() == [child]

    signalled = server.end(signum)

    child.seconds_to_end(EXIT_LIMIT)
    seconds = time.monotonic() - signalled
    print(f"P0126 child gone after {signum.name}, {launch}: {seconds:.3f} s")
    assert env.children.events(child).count("train") == 1


@pytest.fixture()
def interruptible() -> Iterator[None]:
    """An ignored SIGINT (a run started with ``&``) is inherited through
    exec; a handled one is not."""
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, previous)


def _ignores_sigint(pid: int) -> bool:
    status = Path(f"/proc/{pid}/status").read_text()
    ignored = int(status.split("SigIgn:")[1].split()[0], 16)
    return bool(ignored & 1 << (signal.SIGINT - 1))


def test_a_ctrl_c_ends_the_server_and_its_child_without_a_crash(
    interruptible: None, env: ServerEnv
) -> None:
    server = env.server(own_group=True)
    env.children.hold("train")
    job_id = server.start("fit")
    child = env.children.held_at("train")
    assert not _ignores_sigint(server.proc.pid)
    assert not _ignores_sigint(child.pid)
    assert os.getpgid(child.pid) == server.proc.pid

    server.interrupt_group()

    child.seconds_to_end(EXIT_LIMIT)
    logs = [server.log, env.jobs_dir / job_id / "execution.log"]
    for text in (log.read_text() for log in logs):
        assert "Fatal Python error" not in text
        assert "Exception in thread" not in text


@pytest.mark.parametrize("point", ["startup", "pandas", "lizyml"])
@pytest.mark.parametrize("signum", _SIGNALS, ids=lambda s: s.name)
def test_a_child_held_in_its_startup_never_trains_once_its_server_ended(
    signum: signal.Signals, point: str, env: ServerEnv
) -> None:
    """Held before the entry module runs, when the first heavy import begins,
    and between two of them (pandas is loaded, lizyml is not)."""
    server = env.server()
    env.children.hold(point)
    job_id = server.start("fit")
    child = env.children.held_at(point)
    reached = env.children.events(child)
    assert ("pandas" in reached[:-1]) == (point == "lizyml")

    signalled = server.end(signum)
    env.children.release(point)

    child.seconds_to_end(EXIT_LIMIT)
    seconds = time.monotonic() - signalled
    print(f"P0126 child gone after {signum.name}, held at {point}: {seconds:.3f} s")
    assert "train" not in env.children.events()
    assert not (env.jobs_dir / job_id / "outcome.json").exists()
