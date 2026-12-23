"""``POST /fit`` and the worker's Fit are held to the memory budget (P-0118).

Real lizyml behind the real app; ``lightgbm.train`` is the recording,
shrinking stand-in of :mod:`tests.p0118_spy`, so no case allocates the memory
its config asks for, guard or no guard.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lizystudio.api import workspace as workspace_api
from lizystudio.server import create_app
from lizystudio.services.data import load_dataframe
from lizystudio.services.jobs import JobStore
from tests import p0118_spy as spy
from tests.data_seed import ref_of
from tests.p0118_support import (
    BUDGET_ENV,
    CAUSES,
    MODES,
    Mode,
    assert_names_the_cause,
    binary_frame,
    fit_bytes,
    fit_config,
    wait_done,
    wait_slot_free,
    write_frame,
)

pytestmark = pytest.mark.integration

MakeClient = Callable[..., AbstractContextManager[TestClient]]


@pytest.fixture()
def spy_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "trained.txt"
    monkeypatch.setenv(spy.SPY_FILE, str(path))
    monkeypatch.setenv("PYTHONPATH", spy.child_environment(tmp_path))
    spy.install(monkeypatch.setattr)
    return path


@pytest.fixture()
def data(tmp_path: Path) -> Path:
    return write_frame(tmp_path / "train.parquet", binary_frame())


@pytest.fixture()
def make_client(
    tmp_path: Path, data: Path, spy_file: Path, monkeypatch: pytest.MonkeyPatch
) -> MakeClient:
    """The app with the data loaded. ``budget`` is the environment variable's
    value; ``budget_bytes`` then replaces it with one below its minimum."""

    @contextmanager
    def make(
        *, budget: str | None = None, budget_bytes: int | None = None
    ) -> Iterator[TestClient]:
        monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_path / "jobs"))
        monkeypatch.setattr(
            "lizystudio.security.ALLOWED_FILES_ROOT",
            Path(tempfile.gettempdir()).resolve(),
        )
        if budget is None:
            monkeypatch.delenv(BUDGET_ENV, raising=False)
        else:
            monkeypatch.setenv(BUDGET_ENV, budget)
        with TestClient(create_app()) as client:
            loaded = client.post("/api/workspace/data/path", json={"path": str(data)})
            assert loaded.status_code == 200, loaded.text
            if budget_bytes is not None:
                backend = client.app.state.workspace.backend  # type: ignore[attr-defined]
                backend.set_memory_budget(budget_bytes)
            yield client

    return make


def _store(client: TestClient) -> JobStore:
    store: JobStore = client.app.state.job_store  # type: ignore[attr-defined]
    return store


def _fit(client: TestClient, config: dict[str, Any]) -> Any:
    return client.post("/api/workspace/fit", json={"config": config})


def _refused(client: TestClient, config: dict[str, Any], spy_file: Path) -> Any:
    """Post a Fit that must be refused with no trace; return its one entry."""
    response = _fit(client, config)

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    entries = body["validation_errors"]
    assert len(entries) == 1
    assert entries[0]["severity"] == "error"
    assert client.get("/api/jobs").json() == []
    assert _store(client).active_job_id is None
    assert spy.trained_leaves(spy_file) == []
    return entries[0]


def test_the_spy_sees_every_booster_of_a_fit(
    make_client: MakeClient, spy_file: Path
) -> None:
    """Precondition of every "0 trainings" below: 4 folds and the refit."""
    with make_client() as client:
        started = _fit(client, fit_config(depth=3))
        assert started.status_code == 200, started.text
        done = wait_done(client, started.json()["job_id"])

    assert done["status"] == "completed", done["error"]
    assert spy.trained_leaves(spy_file) == [8] * 5


# --- 1. The refusal -----------------------------------------------------------


@pytest.mark.parametrize("depth", [-1, 13, 16, 17, 30])
def test_a_fit_with_a_deep_auto_num_leaves_is_refused(
    depth: int, make_client: MakeClient, spy_file: Path
) -> None:
    config = fit_config(depth=depth)
    del config["model"]["params"]["n_estimators"]
    with make_client() as client:
        entry = _refused(client, config, spy_file)

    assert entry["path"] == "model.params.max_depth"
    assert "Max Depth" in entry["message"]
    assert "4.00 GiB" in entry["message"]
    assert BUDGET_ENV in entry["message"]
    if depth == 16:
        assert "GiB" in entry["message"].split("4.00 GiB")[0]


@pytest.mark.parametrize("depth", [-1, 13, 16, 17, 30])
def test_the_same_depth_with_default_leaves_is_accepted(
    depth: int, make_client: MakeClient, spy_file: Path
) -> None:
    config = fit_config(depth=depth)
    config["model"]["auto_num_leaves"] = False
    with make_client() as client:
        started = _fit(client, config)
        assert started.status_code == 200, started.text
        done = wait_done(client, started.json()["job_id"])

    assert done["status"] == "completed", done["error"]
    assert len(spy.trained_leaves(spy_file)) == 5


def test_off_accepts_the_refused_config_unchanged(
    make_client: MakeClient, spy_file: Path
) -> None:
    with make_client(budget="off") as client:
        started = _fit(client, fit_config(depth=17))
        assert started.status_code == 200, started.text
        done = wait_done(client, started.json()["job_id"])

    assert done["status"] == "completed", done["error"]
    assert spy.trained_leaves(spy_file) == [131072] * 5


def test_an_explicit_num_leaves_points_at_num_leaves(
    make_client: MakeClient, spy_file: Path
) -> None:
    config = fit_config()
    config["model"]["auto_num_leaves"] = False
    config["model"]["params"].update(num_leaves=131072, n_estimators=1500)
    with make_client() as client:
        entry = _refused(client, config, spy_file)

    assert entry["path"] == "model.params.num_leaves"
    assert "Num Leaves" in entry["message"]
    assert BUDGET_ENV in entry["message"]


def test_default_leaves_with_many_rounds_points_at_n_estimators(
    make_client: MakeClient, spy_file: Path
) -> None:
    config = fit_config()
    config["model"]["auto_num_leaves"] = False
    config["model"]["params"]["n_estimators"] = 5_000_000
    with make_client() as client:
        entry = _refused(client, config, spy_file)

    assert entry["path"] == "model.params.n_estimators"
    assert "n_estimators" in entry["message"]
    assert BUDGET_ENV in entry["message"]


def test_a_refused_body_config_stays_in_the_workspace(
    make_client: MakeClient, spy_file: Path
) -> None:
    with make_client(budget_bytes=fit_bytes(6)) as client:
        _refused(client, fit_config(depth=8), spy_file)
        stored = client.get("/api/workspace/config").json()

    assert stored["model"]["params"]["max_depth"] == 8


# --- 2. The boundary ----------------------------------------------------------


def test_the_request_accepts_equal_and_refuses_one_byte_over(
    make_client: MakeClient, spy_file: Path
) -> None:
    with make_client(budget_bytes=fit_bytes(5) - 1) as client:
        entry = _refused(client, fit_config(depth=5), spy_file)
        # The two amounts must not print alike.
        amounts = [w for w in entry["message"].split() if w.startswith("0.0")]
        assert len(set(amounts)) == 2, entry["message"]

        client.app.state.workspace.backend.set_memory_budget(  # type: ignore[attr-defined]
            fit_bytes(5)
        )
        started = _fit(client, fit_config(depth=5))
        assert started.status_code == 200, started.text
        wait_done(client, started.json()["job_id"])


# --- 3. No estimate -----------------------------------------------------------


@pytest.mark.parametrize(("text", "cause"), CAUSES)
def test_a_request_whose_estimate_fails_is_refused_with_the_reason(
    text: str | None,
    cause: str,
    make_client: MakeClient,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(spy.ASSESS_FAIL_LEAVES, "16")
    if text is not None:
        monkeypatch.setenv(spy.ASSESS_FAIL_TEXT, text)
    with make_client() as client:
        entry = _refused(client, fit_config(depth=4), spy_file)

    assert_names_the_cause(entry["message"], cause)
    assert BUDGET_ENV in entry["message"]


# --- 4. What slips past the request ------------------------------------------


def test_data_replaced_during_the_request_starts_no_job(
    make_client: MakeClient,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check passes on the light data; heavy data loaded before the job
    exists is refused there (P-0129), so the worker never sees it."""
    heavy = binary_frame(columns=30)
    real_check = workspace_api.fit_memory_errors

    with make_client(budget_bytes=fit_bytes(5)) as client:
        workspace = client.app.state.workspace  # type: ignore[attr-defined]

        def check_then_load(*args: Any) -> Any:
            errors = real_check(*args)
            write_frame(data, heavy)
            frame = load_dataframe(str(data))
            workspace.set_data(frame, ref_of(frame, data))
            return errors

        monkeypatch.setattr(workspace_api, "fit_memory_errors", check_then_load)
        started = _fit(client, fit_config(depth=5))
        assert _store(client).list() == []

    assert started.status_code == 409, started.text
    assert started.json()["code"] == "JOB_CONFLICT"
    assert spy.trained_leaves(spy_file) == []


@pytest.mark.parametrize("mode", MODES)
def test_a_heavy_fit_the_request_let_through_is_stopped_by_the_worker(
    mode: Mode,
    make_client: MakeClient,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker checks for itself, whatever the request's check answered."""
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess",
        lambda: mode == "subprocess",
    )
    write_frame(data, binary_frame(columns=30))

    with make_client(budget_bytes=fit_bytes(5)) as client:
        monkeypatch.setattr(workspace_api, "fit_memory_errors", lambda *a: [])
        started = _fit(client, fit_config(depth=5))
        assert started.status_code == 200, started.text
        done = wait_done(client, started.json()["job_id"])
        wait_slot_free(_store(client))

    assert done["status"] == "failed"
    assert done["error"].startswith("TRAINING_MEMORY_REFUSED")
    assert spy.trained_leaves(spy_file) == []


def test_put_config_saves_a_heavy_config_without_an_estimate(
    make_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lizyml import Model

    estimates: list[Any] = []
    monkeypatch.setattr(
        Model, "estimate_memory", lambda self, *a, **k: estimates.append((a, k))
    )
    with make_client() as client:
        saved = client.put("/api/workspace/config", json=fit_config(depth=17))

    assert saved.status_code == 200, saved.text
    assert estimates == []


# --- 11. A backend without the capability ------------------------------------


def test_a_backend_without_the_capability_fits_as_before(
    make_client: MakeClient, spy_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lizystudio.backends import registry
    from tests.p0118_unguarded import UnguardedAdapter

    monkeypatch.setitem(registry._ADAPTERS, "lizyml", UnguardedAdapter)
    with make_client() as client:
        started = _fit(client, fit_config(depth=17))
        assert started.status_code == 200, started.text
        done = wait_done(client, started.json()["job_id"])

    assert done["status"] == "completed", done["error"]
    assert spy.trained_leaves(spy_file) == [131072] * 5
