"""Execute a failed Tune's Resume child using its own copied study."""

from __future__ import annotations

import os
import shutil
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lizystudio.backends.base import BackendAdapter, ProgressCallback
from lizystudio.backends.exceptions import CancelledError, ResumeSourceMissingError
from lizystudio.backends.types import FitSummary, TuningSummary
from lizystudio.services._job_sinks import OutcomeSink
from lizystudio.services._training_core import _run_job_core, _run_pickle_preflight
from lizystudio.services._tune_body import (
    _build_optuna_storage_url,
    _build_optuna_study_name,
    execute_tune,
)
from lizystudio.services.data import require_job_data
from lizystudio.services.jobs import Job, JobStore

if TYPE_CHECKING:
    from lizystudio.ws.progress import ProgressBroadcaster


def _install_study(
    parent_id: str,
    child_id: str,
    store: JobStore,
    backend: BackendAdapter,
    sink: OutcomeSink,
    parent_dir: Path,
    child_dir: Path,
) -> None:
    staging = child_dir / ".resume-copy"

    def discard() -> None:
        # A worker process has its own lock and can stop between the two renames.
        if not (child_dir / "optuna.db").exists():
            (child_dir / "model_meta.json").unlink(missing_ok=True)
        with suppress(FileNotFoundError):
            shutil.rmtree(staging)

    try:
        if not store.write_files_if_live(child_id, sink.token, staging.mkdir):
            raise CancelledError
        backend.copy_study_for_resume(
            parent_dir / "optuna.db",
            _build_optuna_study_name(parent_id),
            staging / "optuna.db",
            _build_optuna_study_name(child_id),
        )

        def publish() -> None:
            os.replace(staging / "model_meta.json", child_dir / "model_meta.json")
            os.replace(staging / "optuna.db", child_dir / "optuna.db")

        # Keep the ordered publication together under the lifecycle lock.
        if not store.write_files_if_live(child_id, sink.token, publish):
            raise CancelledError
    finally:
        # Only the first SIGTERM raises KeyboardInterrupt, so two attempts suffice.
        try:
            discard()
        finally:
            discard()


def run_resume(
    *,
    parent_job_id: str,
    child_job: Job,
    job_store: JobStore,
    backend: BackendAdapter,
    dataframe: Any,
    broadcaster: ProgressBroadcaster | None = None,
    sink: OutcomeSink,
) -> Job:
    """Copy a checked capture and continue the inherited Tune plan."""

    def pickle_preflight(adapter: BackendAdapter, directory: Path) -> None:
        if not job_store.write_files_if_live(
            child_job.job_id,
            sink.token,
            partial(_run_pickle_preflight, adapter, directory),
        ):
            raise CancelledError

    def execute(cb: ProgressCallback) -> tuple[FitSummary, TuningSummary | None, str]:
        require_job_data(dataframe, child_job.data_ref, training=True)
        if job_store.get(parent_job_id) is None:
            raise ResumeSourceMissingError("optuna.db")
        child_dir = job_store.job_dir(child_job.job_id)
        _install_study(
            parent_job_id,
            child_job.job_id,
            job_store,
            backend,
            sink,
            job_store.job_dir(parent_job_id),
            child_dir,
        )
        return execute_tune(
            job_id=child_job.job_id,
            job_store=job_store,
            backend=backend,
            config=child_job.config,
            dataframe=dataframe,
            checkpoint_dir=child_dir,
            storage_url=_build_optuna_storage_url(child_dir),
            study_name=_build_optuna_study_name(child_job.job_id),
            cb=cb,
            resume_from_existing_study=True,
            pickle_preflight=pickle_preflight,
        )

    return _run_job_core(
        job=child_job,
        job_store=job_store,
        broadcaster=broadcaster,
        execute_fn=execute,
        sink=sink,
    )
