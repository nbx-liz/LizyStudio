"""P-0134 rows 1–3: repeat early pauses in real Tunes, including after restart."""

from pathlib import Path

import pytest

from tests.p0125_support import RelaunchEnv, load
from tests.p0126_support import Children, needs_proc
from tests.p0134_support import (
    assert_completed,
    assert_paused_without_study,
    child_app,
    finish_child,
    pause_child_without_study,
    pause_thread,
    unpause,
)

pytestmark = pytest.mark.integration


@needs_proc
@pytest.mark.parametrize("pauses", [2, 4])
def test_repeated_subprocess_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pauses: int
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    children = Children(tmp_path, monkeypatch)
    with child_app(env, children) as client:
        job_id = pause_child_without_study(client, children)
        for _ in range(pauses - 1):
            pause_child_without_study(client, children, job_id)
        finish_child(client, children, job_id)


def test_repeated_thread_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    with env.app("thread") as client:
        load(client, env.data)
        job_id = pause_thread(client, monkeypatch)
        assert_paused_without_study(client, job_id, env.trainings, first=True)
        pause_thread(client, monkeypatch, job_id)
        assert_paused_without_study(client, job_id, env.trainings, first=False)
        unpause(client, job_id)
        assert_completed(client, job_id)


@needs_proc
def test_repeated_pauses_across_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    children = Children(tmp_path, monkeypatch)
    with child_app(env, children) as client:
        job_id = pause_child_without_study(client, children)
        pause_child_without_study(client, children, job_id)

    with child_app(env, children) as restarted:
        assert_paused_without_study(
            restarted, job_id, children.events().count("train"), first=False
        )
        finish_child(restarted, children, job_id)
