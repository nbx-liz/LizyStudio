"""Pause and unpause over HTTP, with real children (P-0128, #719).

Acceptance criteria 2 (a restart between the two), 6 (cancel) and 8 (a
Re-tune or Resume child refuses a pause).
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import optuna
import pytest
from fastapi.testclient import TestClient
from lizyml.tuning import read_study_lineage

from lizystudio.services import subprocess_runner
from lizystudio.services.data import load_dataframe, make_data_ref
from lizystudio.services.jobs import JobStore
from lizystudio.services.training import _build_optuna_study_name
from tests.lifecycle_seed import seed_status
from tests.p0118_support import (
    record_statuses,
    reloaded,
    study_of,
    study_url,
    tune_config,
    wait_slot_free,
)
from tests.p0125_support import LIGHT_SPACE, RelaunchEnv, finish, load, store_of
from tests.p0126_support import Children, Identity, needs_proc, wait_for

pytestmark = [pytest.mark.integration, needs_proc]

FOLDS = 4
_COMPLETE = optuna.trial.TrialState.COMPLETE


class App:
    """The app in subprocess mode, with children that can be held."""

    def __init__(self, tmp_path: Path, patch: pytest.MonkeyPatch) -> None:
        self.env = RelaunchEnv(tmp_path, patch)
        self.children = Children(tmp_path, patch)
        self.patch = patch

    def start(self, client: TestClient, config: dict[str, Any]) -> str:
        res = client.post("/api/workspace/tune", json={"config": config})
        assert res.status_code == 200, res.text
        return str(res.json()["job_id"])

    def hold_in_trial(self, nth: int) -> None:
        """Hold the next child in the *nth* trial (from 1) that it runs."""
        self.children.hold("train", (nth - 1) * FOLDS + 1)

    def pause_held(self, client: TestClient, job_id: str) -> None:
        self.children.held_at("train")
        assert client.post(f"/api/jobs/{job_id}/pause").status_code == 200
        self.children.release("train")
        wait_for(lambda: self.status(client, job_id) == "paused", "paused job")

    def status(self, client: TestClient, job_id: str) -> str:
        return str(client.get(f"/api/jobs/{job_id}").json()["status"])

    def kept(self, client: TestClient, job_id: str) -> list[tuple[Any, ...]]:
        """The stored trials; their numbers are consecutive."""
        found = self.trials(client, job_id)
        assert [t.number for t in found] == list(range(len(found)))
        return [
            (t.state, t.params, t.values, t.datetime_start, t.datetime_complete)
            for t in found
        ]

    def trials(self, client: TestClient, job_id: str) -> list[Any]:
        store = store_of(client)
        job = store.get(job_id)
        assert job is not None
        return study_of(store, job).trials

    def rounds(self, client: TestClient, job_id: str) -> list[tuple[int, int, str]]:
        store = store_of(client)
        job = store.get(job_id)
        assert job is not None
        url, name = study_url(store, job), _build_optuna_study_name(job_id)
        found = read_study_lineage(url, name).rounds
        return [(r.n_trials, r.n_finished, r.status) for r in found]


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[App]:
    found = App(tmp_path, monkeypatch)
    try:
        yield found
    finally:
        found.children.kill_all()


@pytest.fixture()
def client(app: App) -> Iterator[TestClient]:
    with app.env.app("subprocess") as found:
        load(found, app.env.data)
        yield found


# --- 2. Two pauses of one job, with a restart after the first ------------------


def test_a_paused_tune_goes_on_after_a_restart_and_a_second_pause(app: App) -> None:
    re_tune = {"n_rounds": 3, "n_trials": 5, "expand_boundary": False}
    config = tune_config(n_trials=3, space=LIGHT_SPACE, re_tune=re_tune)
    with app.env.app("subprocess") as client:
        load(client, app.env.data)
        app.hold_in_trial(5)
        job_id = app.start(client, config)
        app.pause_held(client, job_id)
        first = app.kept(client, job_id)
        assert len(first) == 5
        assert app.rounds(client, job_id) == [(3, 3, "completed"), (5, 2, "open")]

    with app.env.app("subprocess") as client:
        assert app.status(client, job_id) == "paused"
        load(client, app.env.data)
        app.hold_in_trial(5)  # trial 10 of the study: the second of round 3
        res = client.post(f"/api/jobs/{job_id}/unpause")
        assert res.status_code == 200, res.text
        app.pause_held(client, job_id)
        assert app.rounds(client, job_id) == [
            (3, 3, "completed"),
            (5, 5, "completed"),
            (5, 2, "open"),
        ]
        second = app.kept(client, job_id)
        assert len(second) == 10
        assert second[:5] == first

        done = finish(client, client.post(f"/api/jobs/{job_id}/unpause"))

        assert done["status"] == "completed", done["error"]
        last = app.kept(client, job_id)
        assert len(last) == 13
        assert last[:10] == second
        assert {state for state, *_ in last} == {_COMPLETE}
        assert len(done["tune_result"]["trials"]) == 13


# --- 6. Cancel ----------------------------------------------------------------


class _Watch:
    """What the child reported, and the ``paused`` frames of the server."""

    def __init__(self, app: App, client: TestClient) -> None:
        self.outcomes: list[str | None] = []
        self.paused_frames = 0
        self.statuses = record_statuses(app.patch)
        #: Called with the outcome read, before the parent commits it.
        self.before_commit: Any = lambda: None
        real_read = subprocess_runner.read_outcome

        def read_outcome(path: Path) -> Any:
            found = real_read(path)
            self.outcomes.append(None if found is None else found.outcome.status)
            self.before_commit()
            return found

        def send_paused(*args: Any, **kwargs: Any) -> None:
            self.paused_frames += 1

        app.patch.setattr(subprocess_runner, "read_outcome", read_outcome)
        broadcaster = client.app.state.broadcaster  # type: ignore[attr-defined]
        app.patch.setattr(broadcaster, "send_paused", send_paused)


def _held_tune(app: App, client: TestClient) -> tuple[str, Identity]:
    """A Tune of 8 trials whose child is held inside its second trial."""
    app.hold_in_trial(2)
    job_id = app.start(client, tune_config(n_trials=8, space=LIGHT_SPACE))
    return job_id, app.children.held_at("train")


@pytest.mark.parametrize("also_pause", [False, True])
def test_the_child_itself_ends_as_cancelled(
    also_pause: bool, app: App, client: TestClient
) -> None:
    # Without the parent's SIGTERM only the child's own check can stop it.
    app.patch.setattr(subprocess.Popen, "terminate", lambda self: None)
    watch = _Watch(app, client)
    job_id, _ = _held_tune(app, client)
    if also_pause:
        assert client.post(f"/api/jobs/{job_id}/pause").status_code == 200
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
    app.children.release("train")
    wait_slot_free(store_of(client), 60)

    assert watch.outcomes == ["cancelled"]
    assert app.status(client, job_id) == "cancelled"
    assert len(app.trials(client, job_id)) == 2
    assert watch.statuses == ["running", "cancelled"]
    assert watch.paused_frames == 0


def test_a_cancel_after_the_child_stopped_for_a_pause_wins(
    app: App, client: TestClient
) -> None:
    watch = _Watch(app, client)
    job_id, _ = _held_tune(app, client)

    def cancel() -> None:
        assert store_of(client).cancel(job_id).accepted

    watch.before_commit = cancel
    assert client.post(f"/api/jobs/{job_id}/pause").status_code == 200
    app.children.release("train")
    wait_slot_free(store_of(client), 60)

    assert watch.outcomes == ["paused"]
    assert app.status(client, job_id) == "cancelled"
    assert len(app.trials(client, job_id)) == 2
    assert watch.statuses == ["running", "cancelled"]
    assert watch.paused_frames == 0


def test_a_sigterm_without_a_cancel_still_ends_as_cancelled(
    app: App, client: TestClient
) -> None:
    watch = _Watch(app, client)
    job_id, child = _held_tune(app, client)
    os.kill(child.pid, signal.SIGTERM)
    wait_slot_free(store_of(client), 60)

    assert watch.outcomes == ["cancelled"]
    assert app.status(client, job_id) == "cancelled"
    assert watch.statuses == ["running", "cancelled"]
    assert watch.paused_frames == 0


# --- 8. A Re-tune or Resume child ---------------------------------------------


@pytest.mark.parametrize("route", ["retune", "resume"])
def test_a_running_child_refuses_a_pause_and_goes_on(route: str, app: App) -> None:
    parent = app.env.parent(route, open_resume=True)
    with app.env.app("subprocess") as client:
        load(client, app.env.data)
        app.children.hold("train")
        started = client.post(
            f"/api/jobs/{parent.job_id}/{route}",
            json={} if route == "resume" else {"n_trials": 2},
        )
        assert started.status_code == 200, started.text
        child_id = started.json()["job_id"]
        app.children.held_at("train")

        res = client.post(f"/api/jobs/{child_id}/pause")

        assert res.status_code == 400, res.text
        assert res.json()["error"]["code"] == "JOB_NOT_PAUSEABLE"
        assert not store_of(client).path_for(child_id, "pause_flag").exists()
        app.children.release("train")
        done = finish(client, started)
        assert done["status"] == "completed", done["error"]
        trials = parent.config["tuning"]["optuna"]["params"]["n_trials"]
        assert len(done["tune_result"]["trials"]) == trials + (
            2 if route == "retune" else 0
        )


def test_a_child_paused_before_the_update_can_only_be_cancelled(app: App) -> None:
    """Refused before any other check: with no data loaded, a check after them
    answers ``WORKSPACE_NO_DATA``."""
    parent = app.env.parent("retune")
    store = JobStore(app.env.jobs_dir)
    ref = make_data_ref(
        load_dataframe(str(app.env.data)),
        source_type="path",
        path=str(app.env.data),
        filename=app.env.data.name,
    )
    child = store.create(
        backend_name="lizyml",
        config=parent.config,
        data_ref=ref,
        job_type="tune",
        parent_job_id=parent.job_id,
    )
    seed_status(store, child.job_id, "paused")

    with app.env.app("subprocess") as client:
        assert store_of(client).active_job_id == child.job_id

        res = client.post(f"/api/jobs/{child.job_id}/unpause")

        assert res.status_code == 400, res.text
        assert res.json()["error"]["code"] == "JOB_NOT_PAUSEABLE"
        assert reloaded(store, child).status == "paused"
        assert client.post(f"/api/jobs/{child.job_id}/cancel").status_code == 200
        assert reloaded(store, child).status == "cancelled"
        assert store_of(client).active_job_id is None
