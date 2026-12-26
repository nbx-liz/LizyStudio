"""Inference API router (BLUEPRINT §5.4, H-0003).

Covers: run, upload-and-run, history, get, predictions, metrics, plot,
download, comparison.
"""

from __future__ import annotations

import tempfile
from dataclasses import asdict
from io import StringIO
from pathlib import Path
from typing import Any, Literal  # noqa: UP035

from fastapi import APIRouter, Depends, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import lizystudio.security as security
from lizystudio.api.errors import (
    FileInvalidError,
    InferenceNotFoundError,
    JobBeingDeletedError,
    JobNotCompletedError,
    JobNotFoundError,
    PathNotFoundError,
    PlotNotAvailableError,
    backend_error_from,
    refit_required_from,
)
from lizystudio.api.models import (
    ComparisonStatsResponse,
    InferenceMetricsResponse,
    InferenceRecordResponse,
    InferenceRunResponse,
    InferenceUploadResponse,
    PlotResponseModel,
    PredictionsResponse,
)
from lizystudio.backends.exceptions import (
    PlotNotAvailableError as _BackendPlotNotAvailable,
)
from lizystudio.backends.exceptions import (
    RefitRequiredError as _BackendRefitRequired,
)
from lizystudio.security import read_upload_checked, validate_path_within
from lizystudio.services.inference import (
    InferenceStore,
    get_comparison_stats,
    get_inference_plot,
    run_inference,
)
from lizystudio.services.jobs import JobStore, get_job_store
from lizystudio.services.workspace import WorkspaceState, get_workspace

router = APIRouter()


# --- Helpers ---


def _get_inf_store(job_store: JobStore) -> InferenceStore:
    return InferenceStore(job_store.jobs_dir)


def _get_job_or_404(job_id: str, job_store: JobStore) -> Any:
    from lizystudio.services.jobs import Job

    job: Job | None = job_store.get(job_id)
    if job is None:
        raise JobNotFoundError(job_id)
    if job.status != "completed":
        raise JobNotCompletedError(job_id)
    return job


# --- Run ---


class DataSource(BaseModel):
    source_type: Literal["path", "upload"]
    path: str


class RunRequest(BaseModel):
    job_id: str
    data: DataSource
    return_shap: bool = False
    evaluate: bool = True


@router.post("/run", response_model=InferenceRunResponse)
def inference_run(
    body: RunRequest,
    job_store: JobStore = Depends(get_job_store),
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, str]:
    """Run inference with a path to data (H-0009).

    Path validation is split by ``source_type``:

    * ``"path"`` — a user-supplied filesystem path. Must resolve to a
      location under ``ALLOWED_FILES_ROOT`` (default: the user's home
      directory) so the backend never reads files the operator did not
      intend to expose.
    * ``"upload"`` — a server-staged tempfile produced by
      ``POST /api/inference/upload``. The path lives under the OS temp
      dir (typically ``/tmp``), which is outside ``ALLOWED_FILES_ROOT``
      by design. We instead verify the path is tracked in
      ``WorkspaceState._temp_files``, ensuring the request cannot be
      forged with ``source_type="upload"`` against an arbitrary system
      file (Issue #374).
    """
    if body.data.source_type == "upload":
        if not ws.is_tracked_temp_file(body.data.path):
            raise PathNotFoundError(
                f"Upload path is not a server-staged tempfile: {body.data.path}"
            )
    else:
        try:
            validate_path_within(Path(body.data.path), security.ALLOWED_FILES_ROOT)
        except ValueError as exc:
            raise PathNotFoundError(str(exc)) from exc
    job = _get_job_or_404(body.job_id, job_store)
    try:
        record = run_inference(
            job=job,
            job_store=job_store,
            backend=ws.backend,
            data_path=body.data.path,
            return_shap=body.return_shap,
            evaluate=body.evaluate,
        )
        return {"inf_id": record.inf_id, "job_id": record.job_id}
    except (JobBeingDeletedError, JobNotFoundError):
        raise
    except Exception as exc:
        raise backend_error_from(exc) from exc
    finally:
        # HIGH-8: one-shot upload cleanup. Uploaded files previously
        # lingered in /tmp until ws.reset() ran, exhausting disk on
        # repeated 100 MB uploads. Path-mode runs leave the user's own
        # files alone.
        if body.data.source_type == "upload":
            ws.consume_temp_file(body.data.path)


@router.post("/upload", response_model=InferenceUploadResponse)
async def inference_upload(
    file: UploadFile,
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, str]:
    """Upload data file for inference (H-0015)."""
    suffix = ".csv"
    if file.filename and file.filename.endswith(".parquet"):
        suffix = ".parquet"
    try:
        content = await read_upload_checked(file)
    except ValueError as exc:
        raise FileInvalidError(str(exc)) from exc
    with tempfile.NamedTemporaryFile(
        suffix=suffix, delete=False, prefix="lizystudio_"
    ) as tmp:
        tmp.write(content)
        tmp_path = tmp.name
    ws.track_temp_file(tmp_path)
    return {"upload_path": tmp_path, "filename": file.filename or "upload"}


# --- Query ---


@router.get("/history", response_model=list[InferenceRecordResponse])
def inference_history(
    job_id: str | None = None,
    job_store: JobStore = Depends(get_job_store),
) -> list[dict[str, Any]]:
    """List inference records. job_id optional — omit for all records (H-0010)."""
    store = _get_inf_store(job_store)
    records = store.list_all() if job_id is None else store.list(job_id)
    return [asdict(r) for r in records]


@router.get("/{inf_id}", response_model=InferenceRecordResponse)
def inference_get(
    inf_id: str,
    job_id: str,
    job_store: JobStore = Depends(get_job_store),
) -> dict[str, Any]:
    """Get inference record metadata."""
    store = _get_inf_store(job_store)
    record = store.get(job_id, inf_id)
    if record is None:
        raise InferenceNotFoundError(inf_id)
    return asdict(record)


@router.get("/{inf_id}/predictions", response_model=PredictionsResponse)
def inference_predictions(
    inf_id: str,
    job_id: str,
    rows: int = Query(default=50, ge=1, le=10000),
    offset: int = Query(default=0, ge=0),
    job_store: JobStore = Depends(get_job_store),
) -> dict[str, Any]:
    """Get paginated predictions table."""
    store = _get_inf_store(job_store)
    record = store.get(job_id, inf_id)
    if record is None:
        raise InferenceNotFoundError(inf_id)
    return store.get_predictions(job_id, inf_id, rows=rows, offset=offset)


@router.get(
    "/{inf_id}/metrics",
    response_model=InferenceMetricsResponse,
    response_model_exclude_none=True,
)
def inference_metrics(
    inf_id: str,
    job_id: str,
    job_store: JobStore = Depends(get_job_store),
) -> dict[str, Any]:
    """Get inference metrics (requires ground truth)."""
    store = _get_inf_store(job_store)
    record = store.get(job_id, inf_id)
    if record is None:
        raise InferenceNotFoundError(inf_id)
    metrics = store.get_metrics(job_id, inf_id)
    if metrics is None:
        raise InferenceNotFoundError(f"{inf_id}/metrics (no ground truth)")
    return metrics


@router.get("/{inf_id}/plot/{plot_type}", response_model=PlotResponseModel)
def inference_plot(
    inf_id: str,
    plot_type: str,
    job_id: str,
    job_store: JobStore = Depends(get_job_store),
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, str]:
    """Get a plot from the model used for inference."""
    store = _get_inf_store(job_store)
    record = store.get(job_id, inf_id)
    if record is None:
        raise InferenceNotFoundError(inf_id)
    # Load model from the parent job and generate plot
    job = job_store.get(job_id)
    if job is None or job.model_path is None:
        raise JobNotFoundError(job_id)
    try:
        plot_data = get_inference_plot(job, ws.backend, plot_type)
        return {"plotly_json": plot_data.plotly_json}
    except _BackendPlotNotAvailable as exc:
        # Issue #355: 404 (client asked for an unsupported plot)
        # rather than 500 (genuine backend failure).
        raise PlotNotAvailableError(exc.plot_type, exc.available) from exc
    except _BackendRefitRequired as exc:
        # P-0116 D4: SHAP on a parent model lizyml 0.15 wrote.
        raise refit_required_from(exc) from exc
    except Exception as exc:
        raise backend_error_from(exc) from exc


@router.get(
    "/{inf_id}/download",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/csv": {}},
            "description": "Predictions CSV download (streaming).",
        }
    },
)
def inference_download(
    inf_id: str,
    job_id: str,
    job_store: JobStore = Depends(get_job_store),
) -> StreamingResponse:
    """Download predictions as CSV."""
    store = _get_inf_store(job_store)
    record = store.get(job_id, inf_id)
    if record is None:
        raise InferenceNotFoundError(inf_id)
    df = store.get_predictions_df(job_id, inf_id)
    if df is None:
        raise InferenceNotFoundError(inf_id)
    buf = StringIO()
    df.to_csv(buf, index=False)
    buf.seek(0)
    filename = f"inference_{inf_id}_{job_id}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/{inf_id}/comparison/{other_inf_id}",
    response_model=ComparisonStatsResponse,
)
def inference_comparison(
    inf_id: str,
    other_inf_id: str,
    job_id: str,
    job_store: JobStore = Depends(get_job_store),
) -> dict[str, Any]:
    """Compare two inference runs."""
    store = _get_inf_store(job_store)

    # Resolve task type from the job's config.
    # ``task`` lives at the top level of the LizyML config — the previous
    # lookup path ``config["model"]["task"]`` always fell through to the
    # ``"regression"`` default, silently masking binary jobs.
    task = "regression"
    record = store.get(job_id, inf_id)
    if record is not None:
        job = job_store.get(record.job_id)
        if job is not None:
            task = job.config.get("task", "regression")

    try:
        return get_comparison_stats(store, job_id, inf_id, other_inf_id, task=task)
    except ValueError as exc:
        raise InferenceNotFoundError(str(exc)) from exc
