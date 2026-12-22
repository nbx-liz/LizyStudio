"""The worker trains nothing on data that is not its job's (P-0125).

Acceptance criterion 5. The API check passed, or a Fit or Tune has none; the
data then changed before the worker trained. Training is counted in the
process where it would run (:mod:`tests.p0118_spy`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lizystudio.api import jobs as jobs_api
from lizystudio.services.data import load_dataframe, make_data_ref
from lizystudio.services.jobs import JobStore
from tests.p0118_support import (
    MODES,
    Broadcaster,
    Mode,
    binary_frame,
    fit_config,
    new_job,
    run_job,
    tune_config,
    wait_parent_free,
)
from tests.p0125_support import (
    LIGHT_SPACE,
    ROUTES,
    RelaunchEnv,
    body_of,
    different,
    files_of,
    finish,
    load,
    same_bits,
    store_of,
    write_data,
)

pytestmark = pytest.mark.integration

_JOBS = {
    "fit": fit_config(depth=3),
    "tune": tune_config(n_trials=2, space=LIGHT_SPACE),
}


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RelaunchEnv:
    return RelaunchEnv(tmp_path, monkeypatch)


def _assert_nothing_trained(
    env: RelaunchEnv,
    client: TestClient,
    done: dict[str, Any],
    filename: str = "train.parquet",
) -> None:
    assert (env.trainings, env.tunings) == (0, 0)
    assert done["status"] == "failed"
    assert done["error"].startswith("DATA_MISMATCH: "), done["error"]
    assert f"'{filename}' (300 rows, 4 columns)" in done["error"]
    assert "\n" not in done["error"]
    store = store_of(client)
    assert store.active_job_id is None
    job_dir = store.job_dir(done["job_id"])
    assert not (job_dir / "model").exists()
    assert not (job_dir / "outcome.json").exists()


def _assert_child_never_started(
    env: RelaunchEnv, client: TestClient, parent_id: str, done: dict[str, Any]
) -> None:
    """No trial, no copied checkpoint, and the parent is free again."""
    store = store_of(client)
    wait_parent_free(store, parent_id)
    _assert_nothing_trained(env, client, done)
    child_files = files_of(store.job_dir(done["job_id"]))
    assert not {"model.pkl", "model_meta.json"} & set(child_files)


# --- Thread mode --------------------------------------------------------------


@pytest.mark.parametrize("kind", _JOBS)
def test_a_thread_fit_or_tune_given_other_data_trains_nothing(
    kind: str, env: RelaunchEnv
) -> None:
    with env.app("thread") as client:
        load(client, env.data)
        # The recorded reference stays; the frame the worker gets does not.
        workspace: Any = client.app.state.workspace  # type: ignore[attr-defined]
        workspace.dataframe = different(env.frame, "values")
        res = client.post(f"/api/workspace/{kind}", json={"config": _JOBS[kind]})
        _assert_nothing_trained(env, client, finish(client, res))


def test_a_thread_unpause_given_other_data_trains_nothing(env: RelaunchEnv) -> None:
    parent = env.parent("unpause")
    launch = jobs_api.start_tune_async

    def launch_on_other_data(**kwargs: Any) -> str:
        other = different(env.frame, "values")
        return launch(**{**kwargs, "dataframe": other})

    env.patch.setattr(jobs_api, "start_tune_async", launch_on_other_data)
    with env.app("thread") as client:
        load(client, env.data)
        job_dir = store_of(client).job_dir(parent.job_id)
        study = files_of(job_dir)["optuna.db"]
        res = client.post(f"/api/jobs/{parent.job_id}/unpause")
        _assert_nothing_trained(env, client, finish(client, res))
        assert files_of(job_dir)["optuna.db"] == study


@pytest.mark.parametrize("route", ["retune", "resume"])
def test_a_thread_child_whose_data_was_replaced_after_the_check_trains_nothing(
    route: str, env: RelaunchEnv
) -> None:
    parent = env.parent(route)
    other = different(env.frame, "values")
    ref = make_data_ref(
        other, source_type="path", path="/other.csv", filename="other.csv"
    )
    with env.app("thread") as client:
        load(client, env.data)
        store = store_of(client)
        workspace: Any = client.app.state.workspace  # type: ignore[attr-defined]
        lock = store.acquire_parent_lock

        def lock_after_a_new_load(*args: Any) -> bool:
            workspace.set_data(other, ref)
            return lock(*args)

        env.patch.setattr(store, "acquire_parent_lock", lock_after_a_new_load)
        res = client.post(f"/api/jobs/{parent.job_id}/{route}", json=body_of(route))
        _assert_child_never_started(env, client, parent.job_id, finish(client, res))


# --- Subprocess mode ----------------------------------------------------------


@pytest.mark.parametrize("kind", _JOBS)
def test_a_child_that_reads_an_overwritten_file_trains_nothing(
    kind: str, env: RelaunchEnv
) -> None:
    with env.app("subprocess") as client:
        load(client, env.data)
        write_data(env.data, different(env.frame, "values"))
        res = client.post(f"/api/workspace/{kind}", json={"config": _JOBS[kind]})
        _assert_nothing_trained(env, client, finish(client, res))


@pytest.mark.parametrize("route", ROUTES)
def test_a_relaunched_child_that_reads_an_overwritten_file_trains_nothing(
    route: str, env: RelaunchEnv
) -> None:
    parent = env.parent(route)
    with env.app("subprocess") as client:
        load(client, env.data)
        write_data(env.data, different(env.frame, "values"))
        res = client.post(f"/api/jobs/{parent.job_id}/{route}", json=body_of(route))
        done = finish(client, res)
        if route == "unpause":
            _assert_nothing_trained(env, client, done)
        else:
            _assert_child_never_started(env, client, parent.job_id, done)


@pytest.mark.parametrize("mode", MODES)
def test_a_fit_given_the_bits_of_its_floats_as_integers_trains_nothing(
    mode: Mode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = binary_frame().assign(x0=[0.0, 1.0] * 150)
    env = RelaunchEnv(tmp_path, monkeypatch, ".csv", frame)
    with env.app(mode) as client:
        load(client, env.data)
        write_data(env.data, same_bits(frame))
        workspace: Any = client.app.state.workspace  # type: ignore[attr-defined]
        workspace.dataframe = load_dataframe(str(env.data))
        res = client.post("/api/workspace/fit", json={"config": _JOBS["fit"]})
        _assert_nothing_trained(env, client, finish(client, res), "train.csv")


@pytest.mark.parametrize("value", [{"a": 1}, [1, 2], {"a": [{"b": 1}]}])
def test_a_child_that_reads_values_with_no_hash_reports_the_mismatch(
    value: Any, env: RelaunchEnv
) -> None:
    """Such a frame has no fingerprint, so it is not the recorded data."""
    store = JobStore(env.jobs_dir)
    job = new_job(store, _JOBS["fit"], env.data)
    write_data(env.data, env.frame.assign(x0=[value] * len(env.frame)))
    broadcaster = Broadcaster()

    done = run_job(
        store, job, env.data, mode="subprocess", budget=None, broadcaster=broadcaster
    )

    assert done.status == "failed"
    assert done.error is not None and done.error.startswith("DATA_MISMATCH: ")
    assert "'train.parquet' (300 rows, 4 columns)" in done.error
    [error] = broadcaster.of("error")
    assert (error["code"], error["message"]) == ("DATA_MISMATCH", done.error)
    assert (env.trainings, env.tunings) == (0, 0)
    assert store.active_job_id is None


# --- Both modes: what the browser is told -------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_the_refusal_is_one_coded_error_frame(mode: Mode, env: RelaunchEnv) -> None:
    store = JobStore(env.jobs_dir)
    job = new_job(store, _JOBS["fit"], env.data)
    write_data(env.data, different(env.frame, "values"))
    broadcaster = Broadcaster()

    done = run_job(
        store, job, env.data, mode=mode, budget=None, broadcaster=broadcaster
    )

    [error] = broadcaster.of("error")
    assert error["code"] == "DATA_MISMATCH"
    assert error["message"] == done.error
    assert (env.trainings, env.tunings) == (0, 0)
