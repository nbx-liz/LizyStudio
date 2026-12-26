"""The same data is accepted, whatever file it is loaded from (P-0125).

Acceptance criterion 3: the API check and the worker's check just before
training pass right data on the five paths, in thread and subprocess mode.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

import pytest

from tests.p0118_support import MODES, Mode, fit_config, tune_config
from tests.p0125_support import (
    LIGHT_SPACE,
    ROUTES,
    RelaunchEnv,
    body_of,
    finish,
    load,
    store_of,
    upload,
)

pytestmark = pytest.mark.integration

_LAUNCHES = {
    "fit": {"config": fit_config(depth=3)},
    "tune": {"config": tune_config(n_trials=2, space=LIGHT_SPACE)},
}


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("suffix", [".csv", ".parquet"])
@pytest.mark.parametrize("how", ["path", "upload"])
@pytest.mark.parametrize("route", ROUTES)
def test_a_copy_of_the_original_file_completes_the_relaunch(
    route: str,
    how: Literal["path", "upload"],
    suffix: str,
    mode: Mode,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch, suffix)
    parent = env.parent(route, open_resume=True)
    copy = tmp_path / f"another name{suffix}"
    shutil.copyfile(env.data, copy)

    with env.app(mode) as client:
        if how == "path":
            load(client, copy)
        else:
            upload(client, copy, copy.name)
        res = client.post(f"/api/jobs/{parent.job_id}/{route}", json=body_of(route))
        done = finish(client, res)

    assert done["status"] == "completed", done["error"]
    assert env.trainings > 0
    assert env.tunings > 0


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("suffix", [".csv", ".parquet"])
def test_fit_tune_and_a_chain_of_retunes_run_on_one_load(
    suffix: str, mode: Mode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Training leaves the loaded frame as it was, so each check still passes."""
    env = RelaunchEnv(tmp_path, monkeypatch, suffix)

    with env.app(mode) as client:
        load(client, env.data)
        done = finish(client, client.post("/api/workspace/fit", json=_LAUNCHES["fit"]))
        assert done["status"] == "completed", done["error"]
        assert env.trainings > 0
        done = finish(
            client, client.post("/api/workspace/tune", json=_LAUNCHES["tune"])
        )
        assert done["status"] == "completed", done["error"]
        for _ in range(2):
            url = f"/api/jobs/{done['job_id']}/retune"
            done = finish(client, client.post(url, json={"n_trials": 1}))
            assert done["status"] == "completed", done["error"]
        refs = {job.data_ref.fingerprint for job in store_of(client).list()}

    assert len(refs) == 1
    assert refs.pop().startswith("n1:")


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("route", ["fit", "tune", *ROUTES])
def test_the_worker_compares_and_accepts_the_data_before_it_trains(
    route: str, mode: Mode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The comparison is the real one, in the process and thread that train."""
    env = RelaunchEnv(tmp_path, monkeypatch)
    url, body = f"/api/workspace/{route}", _LAUNCHES.get(route)
    if route in ROUTES:
        url, body = f"/api/jobs/{env.parent(route).job_id}/{route}", body_of(route)

    with env.app(mode) as client:
        load(client, env.data)
        done = finish(client, client.post(url, json=body))

    assert done["status"] == "completed", done["error"]
    assert env.trainings > 0
    steps = env.steps_of_the_trainer(mode)
    assert steps == ["accepted", *["trained"] * env.trainings]
