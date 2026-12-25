"""O4: a reset and a data swap cannot authorize writes to another study."""

from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import optuna
import pytest

from lizystudio.services import training
from lizystudio.services.jobs import JobStore
from tests.p0118_support import (
    MODES,
    Mode,
    fail_after_trials,
    new_job,
    run_job,
    tune_config,
    wait_done,
)
from tests.p0125_support import (
    LIGHT_SPACE,
    RelaunchEnv,
    different,
    finish,
    load,
    store_of,
    write_data,
)
from tests.regression.p0119_harness import Gate, join_worker, short_reset_wait

pytestmark = pytest.mark.integration

CAPTURES = "P0136_CAPTURES"


def install_capture_spy(setattr_: Any) -> None:
    connect = sqlite3.connect

    def wrapped(database: Any, *args: Any, **kwargs: Any) -> Any:
        if "mode=ro" in str(database):
            with open(os.environ[CAPTURES], "a", encoding="utf-8") as file:
                file.write(f"{os.getpid()} {threading.get_ident()}\n")
        return connect(database, *args, **kwargs)

    setattr_(sqlite3, "connect", wrapped)


@pytest.mark.parametrize("mode", MODES)
def test_worker_data_mismatch_precedes_any_capture(
    mode: Mode,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    parent = env.parent("resume")
    captures = tmp_path / "captures.txt"
    monkeypatch.setenv(CAPTURES, str(captures))
    install_capture_spy(monkeypatch.setattr)
    with (Path(os.environ["PYTHONPATH"]) / "sitecustomize.py").open("a") as file:
        file.write(
            "\nfrom tests.integration.test_p0136_worker_ownership "
            "import install_capture_spy\ninstall_capture_spy(setattr)\n"
        )
    launch = training.start_retune_async

    def swap(**kwargs: Any) -> str:
        other = different(env.frame, "values")
        if mode == "thread":
            kwargs["data"] = replace(kwargs["data"], dataframe=other)
        else:
            write_data(env.data, other)
        return launch(**kwargs)

    monkeypatch.setattr(training, "start_retune_async", swap)
    with env.app(mode) as client:
        load(client, env.data)
        done = finish(client, client.post(f"/api/jobs/{parent.job_id}/resume", json={}))
        join_worker(client)
        assert done["status"] == "failed"
        assert done["error"].startswith("DATA_MISMATCH: "), done["error"]
        lines = [line.split() for line in env.checked.read_text().splitlines()]
        [worker] = [
            f"{pid} {thread}" for pid, thread, action in lines if action == "refused"
        ]
        captured = captures.read_text().splitlines() if captures.exists() else []
        assert captured.count(worker) == 0
        assert (env.trainings, env.tunings) == (0, 0)
        assert not (store_of(client).job_dir(done["job_id"]) / "optuna.db").exists()


def test_retune_and_resume_after_reset_use_different_studies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    store = JobStore(env.jobs_dir)
    config = tune_config(
        n_trials=2,
        space=LIGHT_SPACE,
        re_tune={"n_rounds": 2, "n_trials": 4, "expand_boundary": False},
    )
    with monkeypatch.context() as patch:
        fail_after_trials(patch, 3)
        parent = run_job(
            store,
            new_job(store, config, env.data),
            env.data,
            mode="thread",
            budget=None,
        )
    assert parent.status == "failed"
    from tests.p0118_support import wait_parent_free

    with env.app() as client:
        load(client, env.data)
        first = finish(
            client, client.post(f"/api/jobs/{parent.job_id}/resume", json={})
        )
        join_worker(client)
        assert first["status"] == "completed", first["error"]
        retune_gate = Gate(timeout=15)
        resume_gate = Gate(timeout=15)
        paths: list[str] = []
        ask = optuna.Study.ask

        def hold(study: optuna.Study, *args: Any, **kwargs: Any) -> Any:
            trial = ask(study, *args, **kwargs)
            if len(paths) < 2:
                storage = study._storage
                paths.append(getattr(storage, "_backend", storage).url)
                (retune_gate if len(paths) == 1 else resume_gate).hold()
            return trial

        monkeypatch.setattr(optuna.Study, "ask", hold)
        old = client.post(f"/api/jobs/{first['job_id']}/retune", json={"n_trials": 2})
        assert old.status_code == 200, old.text
        try:
            retune_gate.wait_reached()
            with short_reset_wait(monkeypatch, 0.2):
                assert client.post("/api/workspace/reset").status_code == 200
            load(client, env.data)
            second = client.post(f"/api/jobs/{parent.job_id}/resume", json={})
            assert second.status_code == 200, second.text
            resume_gate.wait_reached()
            assert len(paths) == 2 and paths[0] != paths[1]
        finally:
            retune_gate.release.set()
            resume_gate.release.set()
            join_worker(client)
        assert wait_done(client, old.json()["job_id"])["status"] == "cancelled"
        wait_parent_free(store_of(client), first["job_id"])
        done = finish(client, second)
        assert done["status"] == "completed", done["error"]
        assert len(done["tune_result"]["trials"]) == 6


def test_completed_resume_can_retune_after_original_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    parent = env.parent("resume")
    with env.app() as client:
        load(client, env.data)
        first = finish(
            client, client.post(f"/api/jobs/{parent.job_id}/resume", json={})
        )
        join_worker(client)
        assert first["status"] == "completed", first["error"]
        assert client.delete(f"/api/jobs/{parent.job_id}").status_code == 200
        done = finish(
            client,
            client.post(f"/api/jobs/{first['job_id']}/retune", json={"n_trials": 1}),
        )
        join_worker(client)
        assert done["status"] == "completed", done["error"]
