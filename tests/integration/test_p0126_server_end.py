"""A training child ends with its server, however the server ends (P-0126).

Acceptance criteria 1 and 2, against a real server in subprocess mode. Only
the server's own pid is signalled; the child is held in Python meanwhile, so
that nothing but the end of its server can end it.
"""

from __future__ import annotations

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
