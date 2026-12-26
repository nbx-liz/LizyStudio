"""Re-tune / Resume / Lineage API endpoints (H-0062 Phase B).

Extracted from ``api/jobs.py`` (H-0062 cleanup) so the retune-specific
validation, lock management, and request/response models can evolve
independently of the standard CRUD endpoints. The endpoints live on the
same ``router`` instance imported from ``api.jobs`` so URL paths and
``app.include_router`` wiring are unchanged.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, model_validator
from pydantic_core import PydanticCustomError

from lizystudio.api._lifecycle_http import launch_reserved
from lizystudio.api.deps import get_broadcaster
from lizystudio.api.errors import (
    JobNotCompletedError,
    JobNotFoundError,
    ParentLockedError,
    StudioError,
    pickle_incompatible_from,
)
from lizystudio.api.jobs import _get_job_or_404, router
from lizystudio.api.models import LineageResponse, RetuneJobResponse
from lizystudio.backends.base import BackendAdapter
from lizystudio.backends.exceptions import (
    CheckpointIncompatibleError,
    ResumeSourceMissingError,
)
from lizystudio.services._training_core import LaunchData
from lizystudio.services._tune_body import _build_optuna_study_name
from lizystudio.services.data import require_job_data
from lizystudio.services.jobs import Job, JobStore, get_job_store
from lizystudio.services.workspace import WorkspaceState, get_workspace
from lizystudio.ws.progress import ProgressBroadcaster

# Hard upper bound on Re-tune n_trials. Mirrors lizyml's
# _MAX_RE_TUNE_TRIALS_PER_ROUND so a Re-tune child cannot smuggle
# a larger workload than a Phase A re_tune round could.
_MAX_RETUNE_TRIALS = 10_000


class RetuneRequest(BaseModel):
    """Body of ``POST /api/jobs/{id}/retune``.

    Uses ``extra='forbid'`` so unknown fields are rejected rather than
    silently dropped (CLAUDE.md Python security rule, H-0062 review).
    """

    model_config = ConfigDict(extra="forbid")

    n_trials: int
    expand_boundary: bool | None = None
    boundary_threshold: float | None = None


class ResumeRequest(BaseModel):
    """Body of ``POST /api/jobs/{id}/resume``."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def refuse_n_trials(cls, value: Any) -> Any:
        if isinstance(value, dict) and "n_trials" in value:
            raise PydanticCustomError(
                "resume_trial_count",
                "Resume takes no n_trials: it runs the trials the Tune has left. "
                "Use Re-tune on the completed job to add trials.",
            )
        return value


def _validate_n_trials(n_trials: int) -> int:
    if n_trials < 1:
        raise StudioError("INVALID_PARAM", f"n_trials must be >= 1, got {n_trials}")
    if n_trials > _MAX_RETUNE_TRIALS:
        raise StudioError(
            "INVALID_PARAM",
            f"n_trials must be <= {_MAX_RETUNE_TRIALS}, got {n_trials}",
        )
    return n_trials


def _validate_boundary_threshold(threshold: float | None) -> None:
    """Mirror lizyml's ``Model.tune`` constraint at the API layer.

    Without this, an out-of-range value would only fail asynchronously
    inside the worker thread, leaving the user staring at a generic
    "child failed" error instead of an immediate 400.
    """
    if threshold is None:
        return
    if not (0.0 < threshold < 0.5):
        raise StudioError(
            "INVALID_PARAM",
            f"boundary_threshold must be in (0.0, 0.5), got {threshold}",
        )


def _require_tune_job_with_checkpoint(
    parent: Job, job_store: JobStore, backend: BackendAdapter
) -> None:
    """Validate that *parent* can host a Re-tune child (H-0062).

    H-0062 Decision 2026-04-14: Grandchild retune (re-tuning a retune
    child) is now allowed. Each child carries its own model.pkl that
    continues the Optuna study, so chaining A -> B -> C is a natural
    extension of the Re-tune UX and matches user expectations. The
    original MVP restriction was removed after UX feedback showed users
    naturally expected to continue tuning from the latest result
    instead of jumping back to the original parent.

    The remaining checks are structural (tune job, model.pkl present)
    plus the synchronous pickle compatibility check so a version
    mismatch surfaces as ``PICKLE_INCOMPATIBLE`` (400) on the POST
    itself rather than as a failed background child job.
    """
    if parent.job_type != "tune":
        raise StudioError(
            "INVALID_PARAM",
            f"Job {parent.job_id} is not a tune job (type={parent.job_type})",
        )
    parent_dir = job_store.job_dir(parent.job_id)
    checkpoint = parent_dir / "model.pkl"
    if not checkpoint.exists():
        raise StudioError(
            "CHECKPOINT_MISSING",
            (
                f"Job {parent.job_id} has no model.pkl checkpoint; "
                "re-tune/resume unavailable"
            ),
        )
    # H-0062 / H-0068: delegate compatibility checks to the adapter so
    # this router never learns about a specific backend's sidecar
    # format. Missing sidecars remain tolerated (legacy checkpoints);
    # corrupted sidecars and version mismatches both surface as
    # ``CheckpointIncompatibleError`` which we translate to the
    # Studio-domain ``PickleIncompatibleError`` for the JSON envelope.
    try:
        backend.verify_checkpoint_compatibility(parent_dir)
    except CheckpointIncompatibleError as exc:
        raise pickle_incompatible_from(parent.job_id, exc) from exc


def _missing_resume_source(
    job_id: str, artifact: Literal["optuna.db", "model_meta.json"]
) -> StudioError:
    if artifact == "optuna.db":
        message = (
            f"Job {job_id} keeps no study of its own (optuna.db is missing), "
            "as happens with a Re-tune child. Start from the original job."
        )
    else:
        message = (
            f"Job {job_id} has no model_meta.json, which means no trial finished. "
            "Start a new Tune."
        )
    return StudioError("CHECKPOINT_MISSING", message)


def _require_resume_source(
    ws: WorkspaceState, parent: Job, job_store: JobStore
) -> None:
    if parent.job_type != "tune":
        raise StudioError(
            "INVALID_PARAM",
            f"Job {parent.job_id} is not a tune job (type={parent.job_type})",
        )
    directory = job_store.job_dir(parent.job_id)
    if not (directory / "optuna.db").exists():
        raise _missing_resume_source(parent.job_id, "optuna.db")
    if not (directory / "model_meta.json").exists():
        raise _missing_resume_source(parent.job_id, "model_meta.json")
    _require_valid_parent_config(ws, parent)
    try:
        ws.backend.verify_study_resumable(
            directory / "optuna.db", _build_optuna_study_name(parent.job_id)
        )
    except ResumeSourceMissingError as exc:
        raise _missing_resume_source(parent.job_id, exc.artifact) from exc
    except CheckpointIncompatibleError as exc:
        raise pickle_incompatible_from(parent.job_id, exc) from exc


def _claim_retune_slot(parent_job_id: str, job_store: JobStore) -> str:
    """Return the placeholder that must be swapped in later via rebind.

    The lock is acquired with a provisional placeholder so we never
    leave the slot held if child creation fails.
    """
    placeholder = f"pending_{parent_job_id}"
    if not job_store.acquire_parent_lock(parent_job_id, placeholder):
        job_store.check_available(parent_job_id)
        raise ParentLockedError(
            parent_job_id, job_store.get_locked_child(parent_job_id)
        )
    return placeholder


def _require_valid_parent_config(ws: WorkspaceState, parent: Job) -> None:
    """Apply the /fit and /tune config gate to the stored parent config (P-0116 D5)."""
    from lizystudio.api.workspace import require_relaunchable_config

    require_relaunchable_config(ws, parent.config)


def _require_parent_data(ws: WorkspaceState, parent: Job) -> LaunchData:
    """409 ``DATA_MISMATCH`` when other data than the parent's is loaded (P-0125).

    The trials continue on the parent's data and the final Fit uses the checked
    data, so other data would mix two datasets in one job. With no data loaded
    the launcher fails the child, as before. The caller holds no lock yet and
    no child exists.
    """
    view = ws.launch_view()
    if view.dataframe is not None:
        require_job_data(view.dataframe, parent.data_ref)
    return LaunchData.from_view(view)


def _start_child(
    job_store: JobStore,
    broadcaster: ProgressBroadcaster,
    child: Job,
    reset_gen: int,
    **kwargs: Any,
) -> None:
    """Launch a retune / resume child created with *reset_gen* (P-0119).

    The launcher admits the child (claiming the slot when it is empty); a
    slot held by another job, or a reset since ``create_child``, answers
    409 ``JOB_CONFLICT`` and leaves the child settled.
    """
    from lizystudio.services.training import start_retune_async

    launch_reserved(
        job_store,
        broadcaster,
        child,
        lambda: start_retune_async(
            job_store=job_store,
            broadcaster=broadcaster,
            child_job=child,
            reset_gen=reset_gen,
            **kwargs,
        ),
    )


@router.post("/{job_id}/retune", response_model=RetuneJobResponse)
def retune_job(
    job_id: str,
    body: RetuneRequest,
    job_store: JobStore = Depends(get_job_store),
    ws: WorkspaceState = Depends(get_workspace),
    broadcaster: ProgressBroadcaster = Depends(get_broadcaster),
) -> dict[str, str]:
    """Start a Re-tune child job from a completed parent Tune (H-0062).

    P-0119: the child is admitted when its launch starts, claiming the
    empty slot. When another job holds the slot, or the workspace was
    reset after the child was created, the answer is 409
    ``JOB_CONFLICT`` and the child is settled (``failed`` or
    ``cancelled``).
    """
    parent = _get_job_or_404(job_id, job_store)
    job_store.check_available(job_id)
    if parent.status != "completed":
        raise JobNotCompletedError(job_id)
    _require_tune_job_with_checkpoint(parent, job_store, ws.backend)
    _require_valid_parent_config(ws, parent)
    _validate_n_trials(body.n_trials)
    _validate_boundary_threshold(body.boundary_threshold)
    data = _require_parent_data(ws, parent)

    placeholder = _claim_retune_slot(job_id, job_store)
    # Single try/except so a failure path never double-releases. On a
    # successful start_retune_async return the lock stays held and is
    # released by the launcher's own finally block when the worker
    # thread eventually finishes (success / failure / cancellation).
    started = False
    try:
        child, reset_gen = job_store.create_child(
            backend_name=parent.backend_name,
            config=parent.config,
            data_ref=parent.data_ref,
            job_type="tune",
            parent_job_id=parent.job_id,
        )
        # H-0062 Bugfix 2026-04-14 (4): atomic placeholder -> child
        # rebind. The previous release+acquire pair opened a race
        # window where another request could claim the slot between
        # the two operations and the second acquire silently returned
        # False. rebind_parent_lock does the swap under the single
        # mutex so no window exists.
        if not job_store.rebind_parent_lock(parent.job_id, placeholder, child.job_id):
            # Another request stole the slot between claim and rebind.
            # Surface it as a 409 so the caller can retry, and
            # explicitly remove the newly-created child so it does not
            # leak as an orphan pending row.
            job_store.delete(child.job_id)
            raise ParentLockedError(
                parent.job_id, job_store.get_locked_child(parent.job_id)
            )

        _start_child(
            job_store,
            broadcaster,
            child,
            reset_gen,
            ws=ws,
            parent_job=parent,
            n_trials=body.n_trials,
            expand_boundary=body.expand_boundary,
            boundary_threshold=body.boundary_threshold,
            mode="retune",
            data=data,
        )
        started = True
    finally:
        if not started:
            job_store.release_parent_lock(parent.job_id)
    return {"job_id": child.job_id, "parent_job_id": parent.job_id}


@router.post("/{job_id}/resume", response_model=RetuneJobResponse)
def resume_job(
    job_id: str,
    body: ResumeRequest,
    job_store: JobStore = Depends(get_job_store),
    ws: WorkspaceState = Depends(get_workspace),
    broadcaster: ProgressBroadcaster = Depends(get_broadcaster),
) -> dict[str, str]:
    """Continue a failed Tune's own study in a new child job (P-0136).

    The child runs the remaining trials from the inherited plan, then the
    final Fit. The original study stays with the failed job.

    P-0119: admission and the 409 ``JOB_CONFLICT`` answers are the same
    as for ``POST /jobs/{job_id}/retune``.
    """
    parent = _get_job_or_404(job_id, job_store)
    job_store.check_available(job_id)
    if parent.status != "failed":
        raise StudioError(
            "JOB_NOT_FAILED",
            f"Resume is only available on failed tune jobs (status={parent.status})",
        )
    _require_resume_source(ws, parent, job_store)
    data = _require_parent_data(ws, parent)

    placeholder = _claim_retune_slot(job_id, job_store)
    started = False
    try:
        child, reset_gen = job_store.create_child(
            backend_name=parent.backend_name,
            config=parent.config,
            data_ref=parent.data_ref,
            job_type="tune",
            parent_job_id=parent.job_id,
        )
        # H-0062 Bugfix 2026-04-14 (4): atomic rebind, see retune_job.
        if not job_store.rebind_parent_lock(parent.job_id, placeholder, child.job_id):
            job_store.delete(child.job_id)
            raise ParentLockedError(
                parent.job_id, job_store.get_locked_child(parent.job_id)
            )

        _start_child(
            job_store,
            broadcaster,
            child,
            reset_gen,
            ws=ws,
            parent_job=parent,
            mode="resume",
            data=data,
        )
        started = True
    finally:
        if not started:
            job_store.release_parent_lock(parent.job_id)
    return {"job_id": child.job_id, "parent_job_id": parent.job_id}


@router.get("/{job_id}/lineage", response_model=LineageResponse)
def get_job_lineage(
    job_id: str,
    job_store: JobStore = Depends(get_job_store),
) -> dict[str, Any]:
    """Return the lineage subtree rooted at *job_id* (H-0062)."""
    tree = job_store.get_lineage_tree(job_id)
    if tree is None:
        raise JobNotFoundError(job_id)
    return {"tree": tree}
