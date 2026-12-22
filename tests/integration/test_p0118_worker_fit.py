"""The worker holds a Fit to the memory budget just before training (P-0118).

The same service code in both modes, real lizyml, and the recording
``lightgbm.train`` of :mod:`tests.p0118_spy`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.backends.memory_budget import gib_texts
from lizystudio.services.jobs import JobStore
from tests import p0118_spy as spy
from tests.p0118_support import (
    BUDGET_ENV,
    GIB,
    MODES,
    SAFE_CAUSES,
    Mode,
    assert_names_the_cause,
    binary_frame,
    fit_bytes,
    fit_config,
    new_job,
    reloaded,
    run_job,
    write_frame,
)

pytestmark = pytest.mark.integration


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


@pytest.mark.parametrize("mode", MODES)
def test_an_estimate_equal_to_the_budget_trains(
    mode: Mode, tmp_path: Path, data: Path, spy_file: Path
) -> None:
    store = JobStore(tmp_path / "jobs")
    job = new_job(store, fit_config(depth=5), data)

    done = run_job(store, job, data, mode=mode, budget=fit_bytes(5))

    assert done.status == "completed", done.error
    assert spy.trained_leaves(spy_file) == [32] * 5


@pytest.mark.parametrize("mode", MODES)
def test_one_byte_over_the_budget_is_refused_before_training(
    mode: Mode, tmp_path: Path, data: Path, spy_file: Path
) -> None:
    store = JobStore(tmp_path / "jobs")
    job = new_job(store, fit_config(depth=5), data)

    done = run_job(store, job, data, mode=mode, budget=fit_bytes(5) - 1)

    assert done.status == "failed"
    assert done.error is not None
    assert done.error.startswith("TRAINING_MEMORY_REFUSED")
    assert "Max Depth" in done.error
    assert BUDGET_ENV in done.error
    assert spy.trained_leaves(spy_file) == []
    assert store.active_job_id is None


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("text", "cause"), SAFE_CAUSES)
def test_a_worker_whose_estimate_fails_trains_nothing(
    text: str | None,
    cause: str,
    mode: Mode,
    tmp_path: Path,
    data: Path,
    spy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(spy.ASSESS_FAIL_LEAVES, "16")
    if text is not None:
        monkeypatch.setenv(spy.ASSESS_FAIL_TEXT, text)
    store = JobStore(tmp_path / "jobs")
    job = new_job(store, fit_config(depth=4), data)

    done = run_job(store, job, data, mode=mode, budget=fit_bytes(9))

    assert done.status == "failed"
    assert done.error is not None
    # The API and the WebSocket send the first line; the traceback stays below.
    assert_names_the_cause(done.error.splitlines()[0], cause)
    assert spy.trained_leaves(spy_file) == []
    assert store.active_job_id is None


def test_the_worker_estimate_uses_the_params_the_fit_trains_with(
    spy_file: Path,
) -> None:
    from lizystudio.backends.exceptions import TrainingMemoryRefusedError

    adapter = LizyMLAdapter()
    adapter.set_memory_budget(fit_bytes(5))
    model = adapter.create_model(fit_config(depth=3), binary_frame())

    with pytest.raises(TrainingMemoryRefusedError) as refused:
        adapter.fit(model, params={"max_depth": 8})

    assert refused.value.reason == "over_budget"
    assert spy.trained_leaves(spy_file) == []


def test_a_refused_direct_fit_sends_one_coded_error_frame(
    tmp_path: Path, data: Path, spy_file: Path
) -> None:
    from tests.p0118_support import Broadcaster

    store = JobStore(tmp_path / "jobs")
    broadcaster = Broadcaster()
    job = new_job(store, fit_config(depth=8), data)

    run_job(
        store,
        job,
        data,
        mode="subprocess",
        budget=fit_bytes(5),
        broadcaster=broadcaster,
    )

    errors = broadcaster.of("error")
    assert [e["code"] for e in errors] == ["TRAINING_MEMORY_REFUSED"]
    assert reloaded(store, job).status == "failed"


@pytest.mark.parametrize(
    ("depth", "amount"),
    [
        (13, "5.68 GiB"),
        (16, "45.42 GiB"),
        (17, "90.84 GiB"),
        (30, "90.84 GiB"),
        (-1, "90.84 GiB"),
    ],
)
def test_the_estimate_of_the_default_fit_is_the_one_the_proposal_records(
    depth: int, amount: str
) -> None:
    """300 rows, 5 columns, Studio's default config; nothing is trained."""
    adapter = LizyMLAdapter()
    config = adapter.get_default_config("binary", "y")
    config["model"]["params"]["max_depth"] = depth

    found = adapter.estimate_fit_memory(config, binary_frame(columns=5))

    assert gib_texts(found.estimate_bytes, 4 * GIB) == (amount, "4.00 GiB")
    assert found.path == "model.params.max_depth"
