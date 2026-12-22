"""From the environment variable to the worker, through the real app (P-0118)."""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lizystudio.backends import registry
from lizystudio.server import create_app
from tests import p0118_spy as spy
from tests.p0118_support import (
    BUDGET_ENV,
    MODES,
    Mode,
    binary_frame,
    fit_config,
    summaries,
    tune_config,
    wait_done,
    wait_slot_free,
    write_frame,
)
from tests.p0118_unguarded import UnguardedAdapter

pytestmark = pytest.mark.integration


@pytest.fixture()
def spy_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "trained.txt"
    monkeypatch.setenv(spy.SPY_FILE, str(path))
    monkeypatch.setenv("PYTHONPATH", spy.child_environment(tmp_path))
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(
        "lizystudio.security.ALLOWED_FILES_ROOT", Path(tempfile.gettempdir()).resolve()
    )
    spy.install(monkeypatch.setattr)
    return path


def _load(client: TestClient, tmp_path: Path) -> None:
    data = write_frame(tmp_path / "train.parquet", binary_frame())
    loaded = client.post("/api/workspace/data/path", json={"path": str(data)})
    assert loaded.status_code == 200, loaded.text


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("raw", "text"), [("0.5", "536870912"), ("off", "off")])
def test_the_worker_applies_the_value_the_server_started_with(
    raw: str,
    text: str,
    mode: Mode,
    tmp_path: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess",
        lambda: mode == "subprocess",
    )
    monkeypatch.setenv(BUDGET_ENV, raw)
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    with TestClient(create_app()) as client:
        # A child that read the variable would not even parse this.
        monkeypatch.setenv(BUDGET_ENV, "not a budget")
        _load(client, tmp_path)
        started = client.post(
            "/api/workspace/fit", json={"config": fit_config(depth=3)}
        )
        assert started.status_code == 200, started.text
        job_id = started.json()["job_id"]
        done = wait_done(client, job_id)
        wait_slot_free(client.app.state.job_store)  # type: ignore[attr-defined]
        log = client.app.state.job_store.get_log(job_id)  # type: ignore[attr-defined]

    assert done["status"] == "completed", done["error"]
    lines = [r.getMessage() for r in caplog.records if r.name == "uvicorn.error"]
    assert sum(f"process=server bytes={text} guard=present" in m for m in lines) == 1
    child = f"process=child bytes={text} guard=present"
    in_child = 1 if mode == "subprocess" else 0
    assert sum(child in m for m in lines) == in_child
    assert log.count(child) == in_child
    decisions = 0 if raw == "off" else 1
    for point in ("fit_request", "worker_fit"):
        found = [m for m in lines if f"point={point} outcome=pass" in m]
        assert len(found) == decisions, lines
        assert all(f"budget={text}" in m for m in found)


@pytest.mark.parametrize("mode", MODES)
def test_a_heavy_tune_under_the_servers_budget_stops_trials_in_its_worker(
    mode: Mode, tmp_path: Path, spy_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bytes reach ``Model.tune`` in both modes: depth 17 asks for 131072
    leaves, far over the budget; nothing but depth 3 trains."""
    monkeypatch.setattr(
        "lizystudio.services.openmp_detect.should_use_subprocess",
        lambda: mode == "subprocess",
    )
    monkeypatch.setenv(BUDGET_ENV, "0.1")
    space = {"max_depth": {"type": "categorical", "choices": [3, 17]}}
    with TestClient(create_app()) as client:
        _load(client, tmp_path)
        started = client.post(
            "/api/workspace/tune",
            json={"config": tune_config(n_trials=6, space=space)},
        )
        assert started.status_code == 200, started.text
        job_id = started.json()["job_id"]
        done = wait_done(client, job_id)
        job: Any = client.app.state.job_store.get(job_id)  # type: ignore[attr-defined]

    assert done["status"] == "completed", done["error"]
    assert set(spy.trained_leaves(spy_file)) == {8}
    assert len(summaries(job)) == 1


def test_a_backend_without_the_capability_tunes_as_before(
    tmp_path: Path, spy_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(registry._ADAPTERS, "lizyml", UnguardedAdapter)
    monkeypatch.setenv(BUDGET_ENV, "0.1")
    space = {"max_depth": {"type": "categorical", "choices": [17]}}
    with TestClient(create_app()) as client:
        _load(client, tmp_path)
        started = client.post(
            "/api/workspace/tune",
            json={"config": tune_config(n_trials=2, space=space)},
        )
        assert started.status_code == 200, started.text
        done = wait_done(client, started.json()["job_id"])

    assert done["status"] == "completed", done["error"]
    trained = spy.trained_leaves(spy_file)
    assert len(trained) == 2 * 4 + 5
    # The route adds the default num_leaves_ratio to the space.
    assert min(trained) > 2**15
