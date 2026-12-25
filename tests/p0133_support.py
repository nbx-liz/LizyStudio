"""Real training, checked-frame records and bounded launch races for P-0133."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from lizystudio.api import jobs as jobs_api
from lizystudio.api import workspace as workspace_api
from lizystudio.services import training, training_retune
from lizystudio.services.data import make_data_ref
from lizystudio.services.jobs import Job
from lizystudio.services.workspace import WorkspaceState
from tests.p0118_support import Mode, fit_config, tune_config, wait_parent_free
from tests.p0125_support import (
    LIGHT_SPACE,
    ROUTES,
    RelaunchEnv,
    body_of,
    different,
    finish,
    store_of,
    write_data,
)
from tests.p0126_hold import CHILD_MODULES
from tests.p0126_support import Children
from tests.regression.p0119_harness import CHILD_WAIT, Call, Gate, Reaper, join_worker

NO_DATA = "No data loaded in workspace; cannot re-tune"
NO_PATH = (
    "Re-tune requires a file-backed dataset when OpenMP is active; "
    "please re-upload or save the current data before retrying"
)
RELAUNCHES = tuple(ROUTES)
LAUNCHES = ("fit", "tune", *RELAUNCHES)
RECORD = "P0133_FIT_FILE"
PATH_RECORD = "P0133_PATH_FILE"


def fingerprint(frame: pd.DataFrame) -> str:
    return make_data_ref(frame, source_type="path", path="", filename="").fingerprint


def install_fit_recorder(setattr_: Any) -> None:
    """Record the frame used to create the model that the real adapter fits."""
    from lizystudio.backends.lizyml.lifecycle_mixin import LifecycleMixin

    create = LifecycleMixin.create_model
    fit = LifecycleMixin.fit
    frames: dict[int, str] = {}

    def create_model(self: Any, config: Any, dataframe: pd.DataFrame) -> Any:
        checked = fingerprint(dataframe)
        model = create(self, config, dataframe)
        frames[id(model)] = checked
        return model

    def fit_model(self: Any, model: Any, **kwargs: Any) -> Any:
        with open(os.environ[RECORD], "a", encoding="utf-8") as out:
            out.write(f"{os.getpid()} {frames[id(model)]}\n")
        return fit(self, model, **kwargs)

    setattr_(LifecycleMixin, "create_model", create_model)
    setattr_(LifecycleMixin, "fit", fit_model)


def install_path_recorder() -> None:
    """Record the file passed to the real child's data loader."""
    if not any(module in sys.orig_argv for module in CHILD_MODULES):
        return
    from lizystudio.services import data

    load = data.load_dataframe

    def record_path(path: str) -> pd.DataFrame:
        with open(os.environ[PATH_RECORD], "a", encoding="utf-8") as out:
            out.write(f"{path}\n")
        return load(path)

    data.load_dataframe = record_path


class LaunchEnv(RelaunchEnv):
    def __init__(self, tmp_path: Path, patch: pytest.MonkeyPatch) -> None:
        super().__init__(tmp_path, patch)
        self.a = write_data(tmp_path / "loaded-a.parquet", self.frame)
        self.other = different(self.frame, "values")
        self.b = write_data(tmp_path / "loaded-b.parquet", self.other)
        self.c = write_data(tmp_path / "loaded-c.parquet", self.frame)
        self.fits = tmp_path / "fits.txt"
        self.path_records = tmp_path / "paths.txt"
        patch.setenv(RECORD, str(self.fits))
        patch.setenv(PATH_RECORD, str(self.path_records))
        install_fit_recorder(patch.setattr)

        # Combine the real-child holds with the existing training spy.
        spy_site = Path(os.environ["PYTHONPATH"]) / "sitecustomize.py"
        self.children = Children(tmp_path, patch)
        child_site = Path(os.environ["PYTHONPATH"]) / "sitecustomize.py"
        with child_site.open("a", encoding="utf-8") as out:
            out.write(spy_site.read_text())
            out.write(
                "\nfrom tests.p0133_support import install_fit_recorder\n"
                "from tests.p0133_support import install_path_recorder\n"
                "install_fit_recorder(setattr)\n"
                "install_path_recorder()\n"
            )

    @property
    def paths(self) -> list[str]:
        if not self.path_records.exists():
            return []
        return self.path_records.read_text().splitlines()

    @contextmanager
    def app(self, mode: Mode = "thread") -> Iterator[TestClient]:
        self.fits.unlink(missing_ok=True)
        self.path_records.unlink(missing_ok=True)
        with super().app(mode) as client:
            try:
                yield client
            finally:
                join_worker(client, CHILD_WAIT)

    def assert_trained_on_a(
        self, client: TestClient, response: Any, mode: Mode, path: Path
    ) -> None:
        done = finish(client, response)
        join_worker(client, CHILD_WAIT)
        assert done["status"] == "completed", done["error"]
        assert self.trainings > 0
        assert self.fits.exists(), "no final Fit was recorded"
        records = [line.split() for line in self.fits.read_text().splitlines()]
        assert len(records) == 1, records
        pid, found = records[0]
        assert found == fingerprint(self.frame)
        assert (int(pid) == os.getpid()) == (mode == "thread")
        assert self.paths == ([str(path)] if mode == "subprocess" else [])
        assert len(self.children.all()) == (1 if mode == "subprocess" else 0)


@pytest.fixture(name="env")
def launch_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LaunchEnv]:
    reaper = Reaper()
    instance = LaunchEnv(tmp_path, monkeypatch)
    try:
        yield instance
    finally:
        instance.children.kill_all()
        reaper.close()


def workspace_of(client: TestClient) -> WorkspaceState:
    return client.app.state.workspace  # type: ignore[attr-defined, no-any-return]


def launch(client: TestClient, route: str, parent: Job | None) -> Any:
    if parent is not None:
        return client.post(f"/api/jobs/{parent.job_id}/{route}", json=body_of(route))
    config = (
        fit_config(depth=3)
        if route == "fit"
        else tune_config(n_trials=2, space=LIGHT_SPACE)
    )
    return client.post(f"/api/workspace/{route}", json={"config": config})


def launcher_of(route: str) -> tuple[Any, str]:
    if route == "unpause":
        return jobs_api, "start_tune_async"
    if route in RELAUNCHES:
        return training, "start_retune_async"
    return workspace_api, f"start_{route}_async"


def hold_join(env: LaunchEnv, route: str, gate: Gate) -> None:
    module = training_retune if route in ("retune", "resume") else training
    env.patch.setattr(
        module, "_join_previous_thread", gate.wrap(module._join_previous_thread)
    )


def held_call(
    gate: Gate,
    call: Callable[[], Any],
    intervene: Callable[[], Any],
    *,
    message: str = "the actor never reached the gate",
) -> Any:
    actor = Call(call)
    second: Call | None = None
    try:
        deadline = time.monotonic() + gate.timeout
        while not gate.reached.wait(0.05):
            assert not actor.finished_within(0), message
            assert time.monotonic() < deadline, message
        second = Call(intervene)
        second.result(CHILD_WAIT)
    finally:
        gate.release.set()
        try:
            response = actor.result(CHILD_WAIT)
        finally:
            if second is not None:
                second.result(CHILD_WAIT)
    return response


def load_other(env: LaunchEnv, client: TestClient) -> None:
    workspace_of(client).set_data(
        env.other,
        make_data_ref(
            env.other, source_type="path", path=str(env.b), filename=env.b.name
        ),
    )


def assert_workspace_data(client: TestClient, path: Path, frame: pd.DataFrame) -> None:
    workspace = workspace_of(client)
    assert workspace.data_ref is not None
    assert workspace.data_ref.path == str(path)
    assert workspace.dataframe is not None
    assert fingerprint(workspace.dataframe) == fingerprint(frame)


def assert_child_free(client: TestClient, parent: Job) -> Job:
    store = store_of(client)
    join_worker(client, CHILD_WAIT)
    wait_parent_free(store, parent.job_id, timeout=CHILD_WAIT)
    assert store.active_job_id is None
    [child_id] = store.get_child_job_ids(parent.job_id)
    child = store.get(child_id)
    assert child is not None
    return child
