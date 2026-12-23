"""Jobs written by lizyml 0.21 keep working under 0.24, or refuse clearly (#829).

The fixtures under ``tests/fixtures/lizyml021/jobs/`` are real jobs LizyStudio
0.10.0 on lizyml 0.21.1 wrote (see that directory's README): a Fit, a completed
Tune and a paused Tune.  Under the installed lizyml:

* the completed Fit and Tune show metrics and every plot, predict with SHAP,
  export code and export the model;
* retune of the completed Tune and unpause of the paused one are refused with
  400 ``PICKLE_INCOMPATIBLE`` before any job starts, and the rows stay.

``test_p0117_legacy_020_jobs.py`` is the same check for lizyml 0.20.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import optuna
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from lizystudio.server import create_app
from lizystudio.services.jobs import JobStore

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LEGACY_JOBS = _FIXTURES / "lizyml021" / "jobs"
# The 0.21 jobs were trained on this file (byte-identical copy).
LEGACY_DATA = _FIXTURES / "lizyml" / "binary_no_cal" / "data.csv"

FIT_JOB = "job_dbf2caf8"
TUNED_JOB = "job_b957fd80"
PAUSED_JOB = "job_a598af37"
COMPLETED_JOBS = (FIT_JOB, TUNED_JOB)
ALL_JOBS = (FIT_JOB, TUNED_JOB, PAUSED_JOB)

_BINARY_PLOTS = [
    "learning-curve",
    "roc-curve",
    "importance",
    "oof-distribution",
    "shap-summary",
]
# The exact lists: /plots drops a plot whose probe raises, so a discovered
# list would let a regression shrink the tested set (DC1).
EXPECTED_PLOTS = {FIT_JOB: _BINARY_PLOTS, TUNED_JOB: [*_BINARY_PLOTS, "tuning"]}


@pytest.fixture()
def legacy_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    jobs_dir = tmp_path / "jobs"
    for job_id in ALL_JOBS:
        src = LEGACY_JOBS / job_id
        assert (src / "meta.json").is_file(), f"fixture missing: {src}"
        shutil.copytree(src, jobs_dir / job_id)
        meta_path = jobs_dir / job_id / "meta.json"
        meta = json.loads(meta_path.read_text())
        if meta["model_path"] is not None:
            meta["model_path"] = str(jobs_dir / job_id / "model")
        meta_path.write_text(json.dumps(meta))
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(jobs_dir))
    tmp_root = Path(tempfile.gettempdir()).resolve()
    monkeypatch.setenv("LIZYSTUDIO_FILES_ROOT", str(tmp_root))
    import lizystudio.security as sec

    monkeypatch.setattr(sec, "ALLOWED_FILES_ROOT", tmp_root)
    with TestClient(create_app()) as c:
        yield c


def _job_store(client: TestClient) -> JobStore:
    app: Any = client.app
    store: JobStore = app.state.job_store
    return store


def _assert_refused(res: Any) -> None:
    assert res.status_code == 400, res.text
    error = res.json()["error"]
    assert error["code"] == "PICKLE_INCOMPATIBLE"
    assert error["details"]["kind"] == "lizyml_version_mismatch"
    assert "0.21.1" in error["message"]


def test_the_fixtures_were_written_by_lizyml_021() -> None:
    # A re-capture would silently turn every test below into a same-version
    # test (DC5).
    for job_id in COMPLETED_JOBS:
        metadata = json.loads(
            (LEGACY_JOBS / job_id / "model" / "metadata.json").read_text()
        )
        assert metadata["lizyml_version"] == "0.21.1"
        assert metadata["format_version"] == 5
    for job_id in (TUNED_JOB, PAUSED_JOB):
        sidecar = json.loads((LEGACY_JOBS / job_id / "model_meta.json").read_text())
        assert sidecar["lizyml_version"] == "0.21.1"


@pytest.mark.parametrize("job_id", COMPLETED_JOBS)
def test_metrics_and_every_plot_of_021_jobs_keep_working(
    legacy_client: TestClient, job_id: str
) -> None:
    metrics = legacy_client.get(f"/api/jobs/{job_id}/metrics")
    assert metrics.status_code == 200, metrics.text
    assert metrics.json()
    listed = legacy_client.get(f"/api/jobs/{job_id}/plots")
    assert listed.status_code == 200, listed.text
    assert listed.json() == EXPECTED_PLOTS[job_id]
    for plot_type in EXPECTED_PLOTS[job_id]:
        res = legacy_client.get(f"/api/jobs/{job_id}/plot/{plot_type}")
        assert res.status_code == 200, f"{plot_type}: {res.text}"


@pytest.mark.parametrize("job_id", COMPLETED_JOBS)
def test_inference_and_exports_of_021_jobs_keep_working(
    legacy_client: TestClient, tmp_path: Path, job_id: str
) -> None:
    data = tmp_path / "infer.csv"
    shutil.copyfile(LEGACY_DATA, data)

    inference = legacy_client.post(
        "/api/inference/run",
        json={
            "job_id": job_id,
            "data": {"source_type": "path", "path": str(data)},
            "return_shap": True,
        },
    )
    assert inference.status_code == 200, inference.text

    code = legacy_client.get(f"/api/jobs/{job_id}/export-code")
    assert code.status_code == 200, code.text
    assert code.headers["content-type"] == "application/zip"

    model = legacy_client.post(
        f"/api/jobs/{job_id}/export",
        json={"export_type": "model", "output_path": str(tmp_path / "out")},
    )
    assert model.status_code == 200, model.text


def test_retune_of_a_021_tune_is_refused_and_the_row_stays(
    legacy_client: TestClient,
) -> None:
    job_store = _job_store(legacy_client)
    before = {j.job_id for j in job_store.list()}

    res = legacy_client.post(f"/api/jobs/{TUNED_JOB}/retune", json={"n_trials": 2})

    _assert_refused(res)
    assert {j.job_id for j in job_store.list()} == before
    parent = job_store.get(TUNED_JOB)
    assert parent is not None and parent.status == "completed"
    assert job_store.get_locked_child(TUNED_JOB) is None


def _trial_states(job_dir: Path) -> list[str]:
    study = optuna.load_study(
        storage=f"sqlite:///{(job_dir / 'optuna.db').resolve()}",
        study_name=f"studio-tune-{PAUSED_JOB}",
    )
    return [t.state.name for t in study.trials]


def test_unpause_of_a_021_paused_tune_is_refused_before_the_job_starts(
    legacy_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app: Any = legacy_client.app
    job_store = _job_store(legacy_client)
    job_dir = job_store.job_dir(PAUSED_JOB)
    job = job_store.get(PAUSED_JOB)
    assert job is not None and job.status == "paused"
    trials_before = _trial_states(job_dir)
    assert len(trials_before) == 30
    sidecar_before = (job_dir / "model_meta.json").read_bytes()
    app.state.workspace.set_data(pd.read_csv(LEGACY_DATA), job.data_ref)

    launched: list[object] = []
    from lizystudio.api import jobs as jobs_api

    monkeypatch.setattr(jobs_api, "start_tune_async", lambda **kw: launched.append(kw))

    res = legacy_client.post(f"/api/jobs/{PAUSED_JOB}/unpause")

    _assert_refused(res)
    assert res.json()["error"]["details"]["recovery_hint"] == "Start a new Tune"
    assert launched == []
    reloaded = job_store.get(PAUSED_JOB)
    assert reloaded is not None and reloaded.status == "paused"
    assert json.loads((job_dir / "meta.json").read_text())["status"] == "paused"
    assert _trial_states(job_dir) == trials_before
    assert (job_dir / "model_meta.json").read_bytes() == sidecar_before
