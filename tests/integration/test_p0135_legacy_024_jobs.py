"""The jobs written by lizyml 0.24 remain readable, but cannot continue tuning."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import optuna
import pandas as pd
import plotly.io as pio
import pytest
from fastapi.testclient import TestClient
from lizyml import Model, PredictionResult

from lizystudio.server import create_app
from lizystudio.services.jobs import JobStore

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LEGACY_JOBS = _FIXTURES / "lizyml024" / "jobs"
LEGACY_DATA = _FIXTURES / "lizyml" / "binary_no_cal" / "data.csv"
FIT_JOB = "job_6ee7c5f4"
TUNED_JOB = "job_01d4ab97"
PAUSED_JOB = "job_01ea3ab2"
COMPLETED_JOBS = (FIT_JOB, TUNED_JOB)
ALL_JOBS = (FIT_JOB, TUNED_JOB, PAUSED_JOB)

_BINARY_PLOTS = [
    "learning-curve",
    "roc-curve",
    "importance",
    "oof-distribution",
    "shap-summary",
]
EXPECTED_PLOTS = {FIT_JOB: _BINARY_PLOTS, TUNED_JOB: [*_BINARY_PLOTS, "tuning"]}


@pytest.fixture()
def legacy_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    jobs_dir = tmp_path / "jobs"
    for job_id in ALL_JOBS:
        src = LEGACY_JOBS / job_id
        assert (src / "meta.json").is_file(), f"lizyml 0.24 fixture missing: {src}"
        shutil.copytree(src, jobs_dir / job_id)
        meta_path = jobs_dir / job_id / "meta.json"
        meta = json.loads(meta_path.read_text())
        if meta["model_path"] is not None:
            meta["model_path"] = str(jobs_dir / job_id / "model")
        meta_path.write_text(json.dumps(meta))
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(jobs_dir))
    tmp_root = Path(tempfile.gettempdir()).resolve()
    monkeypatch.setenv("LIZYSTUDIO_FILES_ROOT", str(tmp_root))
    monkeypatch.setattr("lizystudio.security.ALLOWED_FILES_ROOT", tmp_root)
    with TestClient(create_app()) as client:
        yield client


def _job_store(client: TestClient) -> JobStore:
    app: Any = client.app
    store: JobStore = app.state.job_store
    return store


def _assert_refused_024(res: Any) -> None:
    assert res.status_code == 400, res.text
    error = res.json()["error"]
    assert error["code"] == "PICKLE_INCOMPATIBLE"
    assert error["details"]["kind"] == "lizyml_version_mismatch"
    assert "0.24.0" in error["message"]


def test_the_fixtures_were_written_by_lizyml_024() -> None:
    # A re-capture would stop exercising the 0.24 compatibility contract.
    for job_id in COMPLETED_JOBS:
        metadata = json.loads(
            (LEGACY_JOBS / job_id / "model" / "metadata.json").read_text()
        )
        assert metadata["lizyml_version"] == "0.24.0"
    for job_id in (TUNED_JOB, PAUSED_JOB):
        sidecar = json.loads((LEGACY_JOBS / job_id / "model_meta.json").read_text())
        assert sidecar["lizyml_version"] == "0.24.0"


@pytest.mark.parametrize("job_id", COMPLETED_JOBS)
def test_metrics_and_every_plot_of_024_jobs_keep_working(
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
        figure = pio.from_json(res.json()["plotly_json"])
        assert len(figure.data) > 0, plot_type


@pytest.mark.parametrize("job_id", COMPLETED_JOBS)
def test_inference_and_exports_of_024_jobs_keep_working(
    legacy_client: TestClient,
    tmp_path: Path,
    job_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "infer.csv"
    shutil.copyfile(LEGACY_DATA, data)
    frame = pd.read_csv(data)

    results: list[PredictionResult] = []
    real_predict = Model.predict

    def predict(
        self: Model, X: pd.DataFrame, *, return_shap: bool = False
    ) -> PredictionResult:
        result = real_predict(self, X, return_shap=return_shap)
        results.append(result)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Model, "predict", predict)
        inference = legacy_client.post(
            "/api/inference/run",
            json={
                "job_id": job_id,
                "data": {"source_type": "path", "path": str(data)},
                "return_shap": True,
            },
        )
    assert inference.status_code == 200, inference.text
    (result,) = results
    assert result.shap_values is not None
    assert result.shap_values.ndim == 2
    assert result.shap_values.shape[0] == len(frame)
    assert result.shap_values.shape[1] > 0

    code = legacy_client.get(f"/api/jobs/{job_id}/export-code")
    assert code.status_code == 200, code.text
    assert code.headers["content-type"] == "application/zip"
    project = tmp_path / "project"
    with zipfile.ZipFile(io.BytesIO(code.content)) as archive:
        archive.extractall(project)
    out = project / "predictions.csv"
    proc = subprocess.run(
        [sys.executable, str(project / "predict.py"), str(data), "-o", str(out)],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    assert len(pd.read_csv(out)["pred"]) == len(frame) == 418

    model = legacy_client.post(
        f"/api/jobs/{job_id}/export",
        json={"export_type": "model", "output_path": str(tmp_path / "out")},
    )
    assert model.status_code == 200, model.text
    exported = Model.load(model.json()["exported_path"])
    assert len(exported.predict(frame.drop(columns=["Survived"])).pred) == len(frame)


def _trials_024(job_dir: Path) -> list[tuple[Any, ...]]:
    study = optuna.load_study(
        storage=f"sqlite:///{(job_dir / 'optuna.db').resolve()}",
        study_name=f"studio-tune-{job_dir.name}",
    )
    return [(t.number, t.state, t.params, t.values) for t in study.trials]


def test_retune_of_a_024_tune_is_refused_and_the_row_stays(
    legacy_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app: Any = legacy_client.app
    job_store = _job_store(legacy_client)
    before = {j.job_id for j in job_store.list()}
    job_dir = job_store.job_dir(TUNED_JOB)
    parent = job_store.get(TUNED_JOB)
    assert parent is not None and parent.status == "completed"
    trials_before = _trials_024(job_dir)
    assert len(trials_before) == 3
    study_before = (job_dir / "optuna.db").read_bytes()
    sidecar_before = (job_dir / "model_meta.json").read_bytes()
    app.state.workspace.set_data(pd.read_csv(LEGACY_DATA), parent.data_ref)

    launched: list[object] = []
    monkeypatch.setattr(
        "lizystudio.services.training.start_retune_async",
        lambda **kw: launched.append(kw),
    )

    res = legacy_client.post(f"/api/jobs/{TUNED_JOB}/retune", json={"n_trials": 2})

    _assert_refused_024(res)
    assert launched == []
    assert {j.job_id for j in job_store.list()} == before
    parent = job_store.get(TUNED_JOB)
    assert parent is not None and parent.status == "completed"
    assert job_store.get_locked_child(TUNED_JOB) is None
    assert (job_dir / "optuna.db").read_bytes() == study_before
    assert _trials_024(job_dir) == trials_before
    assert (job_dir / "model_meta.json").read_bytes() == sidecar_before


def test_unpause_of_a_024_paused_tune_is_refused_before_the_job_starts(
    legacy_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app: Any = legacy_client.app
    job_store = _job_store(legacy_client)
    before = {j.job_id for j in job_store.list()}
    job_dir = job_store.job_dir(PAUSED_JOB)
    job = job_store.get(PAUSED_JOB)
    assert job is not None and job.status == "paused"
    trials_before = _trials_024(job_dir)
    assert len(trials_before) == 2
    assert all(state.is_finished() for _, state, _, _ in trials_before)
    study_before = (job_dir / "optuna.db").read_bytes()
    sidecar_before = (job_dir / "model_meta.json").read_bytes()
    app.state.workspace.set_data(pd.read_csv(LEGACY_DATA), job.data_ref)

    launched: list[object] = []
    monkeypatch.setattr(
        "lizystudio.api.jobs.start_tune_async", lambda **kw: launched.append(kw)
    )

    res = legacy_client.post(f"/api/jobs/{PAUSED_JOB}/unpause")

    _assert_refused_024(res)
    assert res.json()["error"]["details"]["recovery_hint"] == "Start a new Tune"
    assert launched == []
    assert {j.job_id for j in job_store.list()} == before
    reloaded = job_store.get(PAUSED_JOB)
    assert reloaded is not None and reloaded.status == "paused"
    assert json.loads((job_dir / "meta.json").read_text())["status"] == "paused"
    assert (job_dir / "optuna.db").read_bytes() == study_before
    assert _trials_024(job_dir) == trials_before
    assert (job_dir / "model_meta.json").read_bytes() == sidecar_before
