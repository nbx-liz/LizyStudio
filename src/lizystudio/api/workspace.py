"""Workspace API router (BLUEPRINT §5.2).

Covers: status, reset, data, config, fit, tune.
"""

from __future__ import annotations

import logging
import tempfile
from copy import copy
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

import yaml
from fastapi import (
    APIRouter,
    Body,
    Depends,
    Header,
    Query,
    Request,  # noqa: F401
    UploadFile,
)
from fastapi.responses import Response
from pydantic import BaseModel  # noqa: F401

import lizystudio.security as security
from lizystudio.api._lifecycle_http import (
    LIFECYCLE_WAIT_INTERVAL,
    LIFECYCLE_WAIT_TIMEOUT,
    launch_reserved,
    teardown_active_job,
)
from lizystudio.api._workspace_lock import (
    ArrivalEpochRoute,
    arrival_epoch,
    launch_write,
    require_config_contents,
    require_config_unlocked,
    require_data_unlocked,
    require_launch_contents,
    require_same_inputs,
    workspace_write,
)
from lizystudio.api.deps import get_broadcaster
from lizystudio.api.errors import (
    ConfigImportError,
    FileInvalidError,
    InvalidPatchError,
    JobConflictError,
    JobNotFoundError,
    JobNotRefittableError,
    PathNotFoundError,
    ValidationError,
    WorkspaceChangedError,
    WorkspaceNoConfigError,
    WorkspaceNoDataError,
    WorkspaceNotEmptyError,
)
from lizystudio.api.models import (
    ColumnsResponseModel,
    ConfigFromJobRequest,
    ConfigFromJobResponse,
    ConfigPatchResponse,
    ConfigUpdateResponse,
    DataLoadResponse,
    JobStartResponse,
    PreviewResponseModel,
    SplitPreviewResponseModel,
    TuningOverridesUpdateResponse,
    TuningSnapshotResponse,
    ValidationResponse,
    WorkspaceFitRequest,
    WorkspaceStatusResponse,
    WorkspaceTuneRequest,
    problem_responses,
)
from lizystudio.backends.types import TuningOverrides
from lizystudio.security import (
    check_dataframe_memory,
    read_upload_checked,
    resolve_user_path,
)
from lizystudio.services._training_core import LaunchData
from lizystudio.services.data import (
    analyze_columns,
    compute_split_preview,
    get_column_value_counts,
    get_describe,
    get_preview,
    load_dataframe,
    make_data_ref,
    split_preview_options,
)
from lizystudio.services.jobs import JobStore, get_job_store
from lizystudio.services.memory_guard import fit_memory_errors
from lizystudio.services.training import (
    start_fit_async,
    start_tune_async,
)
from lizystudio.services.workspace import (
    WorkspaceState,
    _same_json,
    absorb_legacy_tuning,
    apply_config_patch,
    get_backend_name,
    get_config_schema,
    get_default_config,
    get_legacy_config_view,
    get_tuning_snapshot,
    get_workspace,
    legacy_config_from_view,
    load_config_from_file,
    materialize_tuning_for_job,
    relaunch_rule_errors,
    update_tuning_overrides,
    validate_config,
    validate_nonempty_search_for_tune,
    validate_search_space_for_tune,
)
from lizystudio.services.workspace_refit import refit_config, refit_data
from lizystudio.ws.progress import ProgressBroadcaster

router = APIRouter(route_class=ArrivalEpochRoute)
_log = logging.getLogger(__name__)

WorkspaceContents = Annotated[str | None, Header(alias="X-Workspace-Contents")]


def _blocking_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return only ``severity="error"`` entries (#394 / PR-D1).

    PR-B4 introduced ``severity`` on validation entries; PR-C2 added
    ``severity="warning"`` advisories that must not block Fit/Tune.
    Pre-PR-B4 callers omit the field entirely, so we default missing
    values to ``"error"`` to preserve the legacy "any error blocks"
    semantics.
    """
    return [e for e in errors if e.get("severity", "error") == "error"]


def _raise_if_blocking(errors: list[dict[str, Any]]) -> None:
    """Refuse a config write that has a blocking entry (P-0110).

    The 422 Problem Details body carries every entry, warnings included,
    so the client can show the whole picture; only ``severity="error"``
    entries decide the refusal (P-0100). A 200 therefore always means
    the config was saved (INV-API-1).
    """
    if _blocking_errors(errors):
        raise ValidationError(errors)


def require_relaunchable_config(ws: WorkspaceState, config: dict[str, Any]) -> None:
    """Raise :class:`ValidationError` if a newer rule refuses a stored config.

    Without this, a stored regression config that asks for stratification
    would start another job that fails asynchronously, instead of the 422
    ``/fit`` and ``/tune`` give before a job starts (P-0116 D5).
    """
    blocking = relaunch_rule_errors(ws, config)
    if blocking:
        raise ValidationError(blocking)


# --- Status / Reset ---


@router.get("/status", response_model=WorkspaceStatusResponse)
def workspace_status(
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
) -> dict[str, Any]:
    """Return current workspace state summary.

    ``current_job_id`` names the job the workspace launched last, from right
    before its worker starts (P-0127); a page opened without ``?job_id=``
    returns to that job. ``has_result`` tells whether a Fit summary is held.
    A job writes its summary when it ends, so while one runs this is about an
    earlier job. Both live in memory only: a reset or a server restart clears
    them.

    ``active_job`` is the job that locks the workspace, whatever launched it
    (P-0129): the writes below refuse for exactly this job. It is ``null``
    once the job has ended, and a paused Tune keeps it over a restart.

    ``contents_id`` is the value to send in X-Workspace-Contents.
    ``refit_running`` tells whether any Re-fit request is in progress.
    """
    holder = job_store.slot_holder()
    view = ws.launch_view()
    has_config = bool(view.config)
    data_ref = view.data_ref
    return {
        "has_data": view.dataframe is not None,
        "has_config": has_config,
        "has_result": view.workspace_fit_result is not None,
        "contents_id": view.contents_id,
        "refit_running": view.has_running_refits,
        "data_ref": {
            "filename": data_ref.filename,
            "shape": data_ref.shape,
            "path": data_ref.path,
        }
        if data_ref
        else None,
        "current_job_id": view.current_job_id,
        "active_job": None if holder is None else asdict(holder),
        "files_root": str(security.ALLOWED_FILES_ROOT),
    }


# H-0063 / Issue #99: the reset wait must be long enough to let a
# subprocess runner complete its cancel + proc.wait cycle. The
# subprocess path uses ``_WAIT_TIMEOUT = 10s`` in
# ``subprocess_runner.run_job_in_subprocess``, so we give the cancel
# that much plus a small buffer before declaring the slot orphaned and
# force-releasing. Without this margin, a reset during a legitimate
# tune could force-release the slot seconds before the subprocess is
# done tearing down, leaving a zombie child still writing to the
# progress file while the parent has already accepted a new fit.
_RESET_WAIT_TIMEOUT = LIFECYCLE_WAIT_TIMEOUT
_RESET_WAIT_INTERVAL = LIFECYCLE_WAIT_INTERVAL


@router.post("/reset")
def workspace_reset(
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    broadcaster: ProgressBroadcaster = Depends(get_broadcaster),
) -> dict[str, str]:
    """Reset all workspace state.

    Cancels and drains any background fit / tune first, then clears
    workspace state. The order is fixed (P-0119): (1) in one lifecycle
    lock section, advance the lifecycle reset generation (an older
    request can no longer be admitted) and cancel the active job; (2)
    wait for its slot, and force-release it if it does not drain, which
    ends the job ``cancelled``; (3) clear the workspace. The workspace is
    cleared *after* the slot wait so the shutting-down runner still sees
    live ``ws.dataframe`` / ``ws.model`` references.

    P-0129: a launch can take the slot between (2) and (3), from the
    workspace that is about to be cleared; (1) and (2) then run again.

    The reset invalidates the old X-Workspace-Contents value.
    """
    while True:
        teardown_active_job(
            job_store,
            broadcaster,
            timeout=_RESET_WAIT_TIMEOUT,
            interval=_RESET_WAIT_INTERVAL,
        )
        # P-0129: under the lifecycle lock, like every workspace write, so a
        # request either wrote before this and is cleared, or is refused.
        with job_store.lifecycle_lock:
            if job_store.active_job_id is None:
                ws.reset()
                return {"status": "ok"}


# --- Data endpoints (BLUEPRINT §5.2 Data) ---


class DataPathRequest(BaseModel):
    path: str


@router.post(
    "/data/path", response_model=DataLoadResponse, responses=problem_responses(409)
)
def data_load_path(
    body: DataPathRequest,
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    epoch: int = Depends(arrival_epoch),
) -> dict[str, Any]:
    """Load data from a local file path.

    Uses the resolved path from ``resolve_user_path`` for the
    subsequent exists / read operations so a symlink swap between the
    allow-list check and the actual load cannot redirect to a file
    outside ``ALLOWED_FILES_ROOT``.

    P-0129: refused with 409 ``WORKSPACE_LOCKED`` while a job is pending or
    running. A paused Tune admits it, because it needs the data to resume.

    Returns the load's new ID for X-Workspace-Contents.
    """
    require_data_unlocked(job_store)
    resolved = resolve_user_path(Path(body.path))
    if not resolved.exists():
        raise PathNotFoundError(str(resolved))
    try:
        df = load_dataframe(str(resolved))
    except (FileNotFoundError, OSError) as exc:
        # File vanished between the exists() check and the read, or the
        # filesystem rejected the access outright.
        raise PathNotFoundError(str(resolved)) from exc
    except Exception as exc:  # noqa: BLE001 - pandas raises a wide variety
        raise FileInvalidError(str(exc)) from exc
    memory_usage_bytes = check_dataframe_memory(df)
    data_ref = make_data_ref(
        df, source_type="path", path=str(resolved), filename=resolved.name
    )
    with workspace_write(ws, job_store, epoch=epoch, data=True):
        contents_id = ws.set_data(df, data_ref)
    return {
        "data_ref": asdict(data_ref),
        "memory_usage_bytes": memory_usage_bytes,
        "contents_id": contents_id,
    }


@router.post(
    "/data/upload", response_model=DataLoadResponse, responses=problem_responses(409)
)
async def data_upload(
    file: UploadFile,
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    epoch: int = Depends(arrival_epoch),
) -> dict[str, Any]:
    """Upload a CSV/Parquet file. Locked like ``POST /data/path`` (P-0129).

    Returns the upload's new ID for X-Workspace-Contents.
    """
    require_data_unlocked(job_store)
    filename = file.filename or "upload"
    suffix = Path(filename).suffix
    if suffix not in (".csv", ".parquet"):
        raise FileInvalidError(f"Unsupported file type: {suffix}. Use .csv or .parquet")
    try:
        content = await read_upload_checked(file)
    except ValueError as exc:
        raise FileInvalidError(str(exc)) from exc
    with tempfile.NamedTemporaryFile(
        delete=False, suffix=suffix, prefix="lizystudio_"
    ) as tmp:
        tmp.write(content)
        tmp_name = tmp.name
    try:
        try:
            df = load_dataframe(tmp_name)
        except Exception as exc:
            raise FileInvalidError(str(exc)) from exc
        memory_usage_bytes = check_dataframe_memory(df)
        data_ref = make_data_ref(
            df, source_type="upload", path=tmp_name, filename=filename
        )
        with workspace_write(ws, job_store, epoch=epoch, data=True):
            contents_id = ws.set_data(df, data_ref)
            ws.track_temp_file(tmp_name)
    except BaseException:
        # Refused or failed: the workspace does not own the staged file.
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return {
        "data_ref": asdict(data_ref),
        "memory_usage_bytes": memory_usage_bytes,
        "contents_id": contents_id,
    }


@router.get("/data/preview", response_model=PreviewResponseModel)
def data_preview(
    rows: int = Query(default=50, ge=1, le=10000),
    max_cols: int | None = Query(default=None, ge=1, le=20000),
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Return first N rows of loaded data.

    ``max_cols`` (P-0097) caps the per-row column count so the wide-
    DataFrame UI (Issue #361) does not have to ship 10k+ columns to the
    browser on every preview call. ``total_cols`` in the response still
    reflects the ground-truth column count.
    """
    if ws.dataframe is None:
        raise WorkspaceNoDataError()
    return get_preview(ws.dataframe, rows=rows, max_cols=max_cols)


@router.get("/data/columns", response_model=ColumnsResponseModel)
def data_columns(
    target: str | None = None,
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Return column analysis with auto-detection (BLUEPRINT §4.2.1)."""
    if ws.dataframe is None:
        raise WorkspaceNoDataError()
    result = analyze_columns(ws.dataframe, target=target)
    return asdict(result)


@router.get("/data/describe")
def data_describe(
    ws: WorkspaceState = Depends(get_workspace),
) -> list[dict[str, Any]]:
    """Return descriptive statistics for all columns."""
    if ws.dataframe is None:
        raise WorkspaceNoDataError()
    return get_describe(ws.dataframe)


@router.get("/data/column-stats/{col}")
def data_column_stats(
    col: str,
    top_n: int = 20,
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Return value distribution for a single column (H-0046)."""
    if ws.dataframe is None:
        raise WorkspaceNoDataError()
    try:
        stats = get_column_value_counts(ws.dataframe, col, top_n=top_n)
    except KeyError as exc:
        raise PathNotFoundError(str(exc)) from exc
    return asdict(stats)


@router.get("/data/split-preview", response_model=SplitPreviewResponseModel)
def data_split_preview(
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Return approximate fold sizes for the current CV split config.

    Computes sizes arithmetically from n_rows and config — no sklearn needed.
    Requires both data and config (with ``split.method`` and ``split.n_splits``)
    to be set in the workspace.
    """
    ws = ws.launch_view()
    if ws.dataframe is None:
        raise WorkspaceNoDataError()
    if not ws.config:
        raise WorkspaceNoConfigError()
    split_cfg = ws.config.get("split", {})
    strategy = split_cfg.get("method", "")
    n_splits = split_cfg.get("n_splits", 5)
    gap, max_train_size, max_test_size = split_preview_options(split_cfg)
    n_rows = len(ws.dataframe)
    preview = compute_split_preview(
        n_rows,
        strategy,
        n_splits,
        gap=gap,
        max_train_size=max_train_size,
        max_test_size=max_test_size,
    )
    return asdict(preview)


# --- Config endpoints (BLUEPRINT §5.2 Config) ---


@router.get("/config/schema")
def config_schema(
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Return the backend's config JSON Schema."""
    return get_config_schema(ws)


@router.get("/config/defaults")
def config_defaults(
    task: str,
    target: str,
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Return a complete default config for the given task and target."""
    return get_default_config(ws, task, target)


@router.get("/config")
def config_get(
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Return the current workspace config.

    PR-4b: the response includes a materialised ``tuning`` block
    synthesised from ``ws.tuning_overrides`` so the legacy pre-PR-5
    frontend keeps seeing ``config.tuning`` even after the storage
    rename. Once PR-5 ships, the frontend reads
    ``GET /config/tuning-snapshot`` directly and this compat shim
    becomes load-bearing only for YAML download / CLI consumers.
    """
    return get_legacy_config_view(ws)


@router.put(
    "/config",
    response_model=ConfigUpdateResponse,
    responses=problem_responses(409, 422),
)
def config_update(
    body: dict[str, Any],
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    epoch: int = Depends(arrival_epoch),
    contents_id: WorkspaceContents = None,
) -> dict[str, Any]:
    """Update config with validation.

    P-0124: a 2xx answers ``config`` with the stored view
    (:func:`get_legacy_config_view`), equal to the next ``GET /config``.

    P-0089 / Issue #279: while a fit/tune job is actively running, the
    config it was created with must be immutable. Cross-hook competing
    writes (CV strategy radio, Folds NumberInput, target/task
    RadioGroup) used to land mid-run and silently corrupt the config
    the job's checkpoint and ``meta.json`` were based on. Reject such
    writes with 409 ``WORKSPACE_LOCKED`` so the frontend can surface a
    clear toast and re-sync. A job that has ended locks nothing, even
    before the runner frees its slot, so a re-fit right after a fit is
    not refused.

    X-Workspace-Contents, when supplied, requires the named contents.
    """
    require_config_unlocked(job_store)
    require_config_contents(ws, job_store, contents_id)
    errors = validate_config(ws, body)
    _raise_if_blocking(errors)
    # P-0109 PR-4b: legacy PUT /config payloads still carry the
    # materialised ``tuning`` block (pre-PR-5 frontend). Divert it
    # into ``ws.tuning_overrides`` so the storage rename stays
    # consistent, then store the stripped config so the workspace
    # never holds two copies of the same intent.
    with workspace_write(ws, job_store, epoch=epoch, contents_id=contents_id):
        ws.set_config_and_overrides(*absorb_legacy_tuning(ws, body))
    # P-0124 (INV-W1): answer with the stored view, the same function
    # GET /config uses, never the request body. ``validation_errors``
    # stays the result for the submitted body, computed before absorb.
    return {"config": get_legacy_config_view(ws), "validation_errors": errors}


@router.post(
    "/config/from-job",
    response_model=ConfigFromJobResponse,
    responses=problem_responses(400, 404, 409, 422),
)
def config_from_job(
    body: ConfigFromJobRequest,
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    epoch: int = Depends(arrival_epoch),
) -> dict[str, Any]:
    """Put a completed or failed job's inputs into the workspace for Re-fit.

    Returns the committed view's new ID for X-Workspace-Contents.
    """
    with ws.refit_running():
        job = job_store.read_row(body.job_id)
        if job is None:
            raise JobNotFoundError(body.job_id)
        if job.status not in ("completed", "failed"):
            raise JobNotRefittableError(body.job_id)
        require_config_unlocked(job_store)
        view = ws.launch_view()
        if not body.replace and (view.dataframe is not None or view.config):
            raise WorkspaceNotEmptyError()

        config = refit_config(job_store, job)
        dataframe, data_ref, outcome = refit_data(view, job.data_ref)
        data_section = config.get("data")
        config["data"] = {
            **(data_section if isinstance(data_section, dict) else {}),
            "path": data_ref.path,
        }
        candidate = copy(view)
        candidate.dataframe = dataframe
        candidate.data_ref = data_ref
        errors = validate_config(candidate, config)
        _raise_if_blocking(errors)

        with workspace_write(ws, job_store, epoch=epoch):
            if not body.replace and (ws.dataframe is not None or ws.config):
                raise WorkspaceNotEmptyError()
            if not ws.has_inputs_of(view, nan_equal=True):
                raise WorkspaceChangedError()
            committed = ws.replace_inputs(
                *absorb_legacy_tuning(ws, config), dataframe, data_ref
            )
        return {
            "config": legacy_config_from_view(committed),
            "validation_errors": errors,
            "data": outcome,
            "contents_id": committed.contents_id,
        }


@router.patch(
    "/config", response_model=ConfigPatchResponse, responses=problem_responses(409)
)
def config_patch(
    body: dict[str, Any],
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    epoch: int = Depends(arrival_epoch),
    contents_id: WorkspaceContents = None,
) -> dict[str, Any]:
    """Partially update config via patch operations (H-0037).

    P-0124: a 2xx answers ``config`` with the stored view
    (:func:`get_legacy_config_view`), equal to the next ``GET /config``.

    P-0089 / Issue #279: same running-lock semantics as
    ``config_update``. Patches against a locked workspace return 409
    so the frontend can drop the in-flight edit and re-fetch.

    P-0129: the config is read and written in one step, so a patch cannot
    undo another write that lands between the two.

    X-Workspace-Contents, when supplied, requires the named contents.
    """
    with workspace_write(ws, job_store, epoch=epoch, contents_id=contents_id):
        if not ws.config:
            raise WorkspaceNoConfigError()
        ops = body.get("ops", [])
        if not isinstance(ops, list):
            raise InvalidPatchError("'ops' must be a list")
        try:
            stored = get_legacy_config_view(ws)
            patched = apply_config_patch(stored, ops)
        except ValueError as exc:
            raise InvalidPatchError(str(exc)) from exc
        # Presence and value both matter: absent and null are distinct.
        if ("tuning" in stored) == ("tuning" in patched) and _same_json(
            stored.get("tuning"), patched.get("tuning")
        ):
            patched.pop("tuning", None)
        else:
            patched.setdefault("tuning", None)
        ws.set_config_and_overrides(*absorb_legacy_tuning(ws, patched))
    # P-0124 (INV-W1): the stored view, as GET /config returns it.
    return {"config": get_legacy_config_view(ws)}


@router.get("/config/tuning-snapshot", response_model=TuningSnapshotResponse)
def config_tuning_snapshot(
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Return the Tune-tab intent/effective split (P-0109 PR-4a).

    Produces ``{tuning_effective, tuning_defaults}`` derived live from
    the currently-persisted ``ws.config["tuning"]`` via the adapter's
    catalog (see :func:`get_tuning_snapshot` for the projection rule).

    The endpoint is read-only and storage-shape neutral: PR-4b will move
    the workspace to persist sparse :class:`TuningOverrides` directly,
    at which point the projection from legacy nested shape becomes a
    pass-through. The frontend (PR-5) consumes this snapshot to render
    Tune-tab rows without the racing seed-then-edit useEffects.
    """
    return get_tuning_snapshot(ws)


@router.put(
    "/config/tuning-overrides",
    response_model=TuningOverridesUpdateResponse,
    responses=problem_responses(409),
)
def config_tuning_overrides_update(
    body: TuningOverrides,
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    epoch: int = Depends(arrival_epoch),
    contents_id: WorkspaceContents = None,
) -> dict[str, Any]:
    """Apply sparse Tune overrides and return the resulting effective config.

    Body is parsed as :class:`TuningOverrides` (P-0109): every field is
    optional, ``extra="forbid"`` catches typos, and Pydantic's
    ``model_fields_set`` lets the merge distinguish "explicit None" from
    "unset" (INV-T1 / Q4).

    The legacy ``ws.config["tuning"]`` block is rebuilt from the
    effective result so the existing tune-job path and the PUT /config
    GET round-trip keep working unchanged — PR-4b moves storage to the
    sparse form. The same workspace-lock semantics as PUT /config apply:
    a tune job that is still running blocks the write with 409 (P-0089).

    X-Workspace-Contents, when supplied, requires the named contents.
    """
    with workspace_write(ws, job_store, epoch=epoch, contents_id=contents_id):
        return update_tuning_overrides(ws, body)


@router.post("/config/validate", response_model=ValidationResponse)
def config_validate(
    body: dict[str, Any] | None = None,
    ws: WorkspaceState = Depends(get_workspace),
) -> dict[str, Any]:
    """Validate config without saving.

    If no body is provided, validates the current workspace config.
    """
    if body is None:
        ws = ws.launch_view()
        if not ws.config:
            raise WorkspaceNoConfigError()
        config = legacy_config_from_view(ws)
    else:
        config = body
        if not config:
            raise WorkspaceNoConfigError()
    errors = validate_config(ws, config)
    return {"valid": len(_blocking_errors(errors)) == 0, "errors": errors}


@router.post(
    "/config/upload",
    response_model=ConfigUpdateResponse,
    responses=problem_responses(400, 409, 422),
)
async def config_upload(
    file: UploadFile,
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    epoch: int = Depends(arrival_epoch),
    contents_id: WorkspaceContents = None,
) -> dict[str, Any]:
    """Load config from an uploaded YAML/JSON file.

    P-0124: a 2xx answers ``config`` with the stored view
    (:func:`get_legacy_config_view`), equal to the next ``GET /config``.

    P-0129: refused with 409 ``WORKSPACE_LOCKED`` under a job, like
    ``PUT /config``.

    X-Workspace-Contents, when supplied, requires the named contents.
    """
    require_config_unlocked(job_store)
    require_config_contents(ws, job_store, contents_id)
    try:
        content = await read_upload_checked(file)
    except ValueError as exc:
        raise FileInvalidError(str(exc)) from exc
    filename = file.filename or "config.yaml"
    try:
        config = load_config_from_file(ws, content, filename)
    except Exception as exc:
        raise ConfigImportError(str(exc)) from exc
    errors = validate_config(ws, config)
    _raise_if_blocking(errors)
    with workspace_write(ws, job_store, epoch=epoch, contents_id=contents_id):
        config.setdefault("tuning", None)
        ws.set_config_and_overrides(*absorb_legacy_tuning(ws, config))
    # P-0124 (INV-W1): the stored view, as GET /config returns it;
    # ``validation_errors`` is the result for the file that was read.
    return {"config": get_legacy_config_view(ws), "validation_errors": errors}


@router.get("/config/download")
def config_download(
    ws: WorkspaceState = Depends(get_workspace),
) -> Response:
    """Download the current config as YAML."""
    view = ws.launch_view()
    if not view.config:
        raise WorkspaceNoConfigError()
    content = yaml.dump(
        legacy_config_from_view(view),
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
    )
    return Response(
        content=content,
        media_type="application/x-yaml",
        headers={"Content-Disposition": "attachment; filename=config.yaml"},
    )


# --- Fit / Tune endpoints (BLUEPRINT §5.2 Fit/Tune) ---


@router.post(
    "/fit",
    response_model=JobStartResponse,
    responses=problem_responses(400, 409, 422),
)
def workspace_fit(
    body: Annotated[WorkspaceFitRequest, Body()] = WorkspaceFitRequest(),
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    broadcaster: ProgressBroadcaster = Depends(get_broadcaster),
    epoch: int = Depends(arrival_epoch),
    contents_id: WorkspaceContents = None,
) -> dict[str, Any]:
    """Create a fit job (thread managed by Service layer).

    P-0086 (Issue #251): ``body.config`` may be provided to atomically
    overwrite ``ws.config`` at fit time, closing the race window between
    a pending ``PUT /config`` and the ``POST /fit`` call. The body is
    declared with a ``WorkspaceFitRequest()`` default (rather than
    ``| None``) because ``from __future__ import annotations`` together
    with ``Optional`` + ``Depends`` breaks FastAPI's body detection,
    causing the parameter to be parsed as a query string.

    P-0119: the job is created holding the slot, and admitted
    (``running``) by the launcher before it waits for the previous
    worker. A reset or a cancel between the two, or a failed wait,
    answers 409 ``JOB_CONFLICT``; the job is then ``cancelled`` or
    ``failed``.

    P-0129: ``body.config`` is saved only while no job holds the slot. The
    job starts only with the config, the Tune settings and the data this
    request validated; when one of them changed since, the answer is 409
    ``JOB_CONFLICT`` and no job is created.

    X-Workspace-Contents, when supplied, requires the named contents both
    when saving a body config and when reserving the job.
    """
    require_launch_contents(ws, job_store, contents_id)
    # P-0086: apply body.config first so validate runs against what the
    # caller actually wants to fit, and so ws.config ends up matching
    # the config recorded in the job's meta.json.
    if body.config is not None:
        candidate = body.config
        errors = validate_config(ws, candidate)
        # PR-D1 / Issue #394: only severity="error" entries block Fit;
        # severity="warning" advisories (e.g. mape on zero target) must
        # not raise here — the user has already seen the yellow banner
        # and chosen to proceed. ``_blocking_errors`` defaults missing
        # severity to "error" for pre-PR-B4 backward compatibility.
        blocking = _blocking_errors(errors)
        if blocking:
            raise ValidationError(blocking)
        # P-0109 PR-4b: same compat shim as PUT /config — divert any
        # ``tuning`` block in the body into ``ws.tuning_overrides`` so
        # the storage rename stays consistent through every config-set
        # entry point.
        with launch_write(ws, job_store, epoch=epoch, contents_id=contents_id):
            ws.set_config_and_overrides(*absorb_legacy_tuning(ws, candidate))
            view = ws.launch_view()
    else:
        view = ws.launch_view()
        require_launch_contents(view, job_store, contents_id)
    if not view.config:
        raise WorkspaceNoConfigError()
    if view.dataframe is None or view.data_ref is None:
        raise WorkspaceNoDataError()
    errors = validate_config(view, view.config)
    blocking = _blocking_errors(errors)
    if blocking:
        raise ValidationError(blocking)
    # P-0118: refuse a Fit over the memory budget before any job exists. The
    # worker checks again just before training, on the data it loaded.
    too_heavy = fit_memory_errors(view.backend, view.config, view.dataframe)
    if too_heavy:
        raise ValidationError(too_heavy)
    # CRITICAL-2: atomically claim the active slot and create the job
    # metadata in a single critical section so two concurrent
    # /fit requests cannot race past the has_active_job check and
    # leave an orphan "failed" job on disk.
    # P-0119: the reservation and the request's lifecycle reset generation
    # are taken in one lock section; the launcher admits with them.
    reservation = job_store.create_and_reserve(
        backend_name=get_backend_name(ws),
        config=view.config,
        data_ref=view.data_ref,
        job_type="fit",
        check=lambda: require_same_inputs(ws, view, contents_id=contents_id),
    )
    if reservation is None:
        raise JobConflictError(job_store.active_job_id or "unknown")
    job, reset_gen = reservation
    dataframe = view.dataframe
    job_id = launch_reserved(
        job_store,
        broadcaster,
        job,
        lambda: start_fit_async(
            ws=ws,
            job_store=job_store,
            broadcaster=broadcaster,
            config=view.config,
            dataframe=dataframe,
            job=job,
            reset_gen=reset_gen,
            data=LaunchData.from_view(view),
        ),
    )
    return {"job_id": job_id}


@router.post(
    "/tune",
    response_model=JobStartResponse,
    responses=problem_responses(400, 409, 422),
)
def workspace_tune(
    body: Annotated[WorkspaceTuneRequest, Body()] = WorkspaceTuneRequest(),
    ws: WorkspaceState = Depends(get_workspace),
    job_store: JobStore = Depends(get_job_store),
    broadcaster: ProgressBroadcaster = Depends(get_broadcaster),
    epoch: int = Depends(arrival_epoch),
    contents_id: WorkspaceContents = None,
) -> dict[str, Any]:
    """Create a tune job (thread managed by Service layer).

    P-0086 (Issue #251): ``body.config`` may be provided to atomically
    overwrite ``ws.config`` at tune time. See ``workspace_fit`` above
    for the rationale behind the ``WorkspaceTuneRequest()`` default.

    P-0119, P-0129: admission and the 409 ``JOB_CONFLICT`` answers are the
    same as for ``POST /fit``.

    X-Workspace-Contents, when supplied, requires the named contents both
    when saving a body config and when reserving the job.
    """
    require_launch_contents(ws, job_store, contents_id)
    # P-0086: same semantics as workspace_fit — body.config wins and
    # updates ws.config before tuning injection / validation runs.
    if body.config is not None:
        candidate = body.config
        errors = validate_config(ws, candidate)
        # PR-D1 / Issue #394: severity-aware gating — see workspace_fit
        # above for the full rationale.
        blocking = _blocking_errors(errors)
        if blocking:
            raise ValidationError(blocking)
        # P-0109 PR-4b: divert any ``tuning`` block into
        # ``ws.tuning_overrides``; same compat shim as workspace_fit.
        with launch_write(ws, job_store, epoch=epoch, contents_id=contents_id):
            ws.set_config_and_overrides(*absorb_legacy_tuning(ws, candidate))
            view = ws.launch_view()
    else:
        view = ws.launch_view()
        require_launch_contents(view, job_store, contents_id)
    if not view.config:
        raise WorkspaceNoConfigError()
    if view.dataframe is None or view.data_ref is None:
        raise WorkspaceNoDataError()
    # P-0109 PR-4b / INV-T6: materialize the effective Tune config from
    # ``ws.tuning_overrides`` into the per-job config snapshot at
    # job-start time. ``job.config["tuning"]`` is frozen here so the
    # tune run remains reproducible even if the backend catalog evolves
    # between this PUT and the next one. Replaces the legacy default-
    # tuning injection (was inlined as a hardcoded ``{n_trials: 50,
    # timeout: None, space: {}}``); direction is now resolved through
    # the adapter (INV-T3) instead of via the hardcoded maximize set.
    job_config = materialize_tuning_for_job(view)
    errors = validate_config(view, job_config)
    blocking = _blocking_errors(errors)
    if blocking:
        raise ValidationError(blocking)
    re_tune = job_config["tuning"].get("re_tune")
    if isinstance(re_tune, dict):
        re_tune_errors = view.backend.validate_re_tune(re_tune)
        if re_tune_errors:
            raise ValidationError(re_tune_errors)
    # P-0108 / Issue #474: run-gate-only check for structurally-broken
    # tuning.optuna.space entries (inverted Range, log+low<=0). Kept out
    # of ``validate_config`` so the save gate (``PUT /config``) stays
    # permissive for WIP edits — see services.workspace docstring.
    space_errors = validate_search_space_for_tune(view, job_config)
    if space_errors:
        raise ValidationError(space_errors)
    search_errors = validate_nonempty_search_for_tune(view, job_config)
    if search_errors:
        raise ValidationError(search_errors)
    # CRITICAL-2: atomic create + slot claim, see workspace_fit above.
    # P-0119: the reservation and the request's lifecycle reset generation
    # are taken in one lock section; the launcher admits with them.
    reservation = job_store.create_and_reserve(
        backend_name=get_backend_name(ws),
        config=job_config,
        data_ref=view.data_ref,
        job_type="tune",
        check=lambda: require_same_inputs(ws, view, contents_id=contents_id),
    )
    if reservation is None:
        raise JobConflictError(job_store.active_job_id or "unknown")
    job, reset_gen = reservation
    dataframe = view.dataframe
    job_id = launch_reserved(
        job_store,
        broadcaster,
        job,
        lambda: start_tune_async(
            ws=ws,
            job_store=job_store,
            broadcaster=broadcaster,
            config=job_config,
            dataframe=dataframe,
            job=job,
            reset_gen=reset_gen,
            data=LaunchData.from_view(view),
        ),
    )
    return {"job_id": job_id}
