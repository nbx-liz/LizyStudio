"""Training service — run fit/tune jobs (BLUEPRINT §4.2.4, H-0002 B, H-0011).

Provides both synchronous `run_fit`/`run_tune` and async launcher helpers
`start_fit_async`/`start_tune_async` that handle thread creation and
workspace state updates (Phase 29 — Router must NOT own threads).

Shared lifecycle primitives (``_run_job_core``, ``_run_subprocess_job``,
progress callbacks, pickle preflight, etc.) live in
:mod:`lizystudio.services._training_core` as of the A-3 extraction.
Historical names are re-exported from this module for backwards
compatibility with callers such as the lizyml adapter's
``CancelledError`` lookup.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from lizystudio.backends.base import BackendAdapter, ProgressCallback
from lizystudio.backends.types import FitSummary, TuningSummary
from lizystudio.services._job_lifecycle_types import (
    AdmissionRefused,
    ExpectedStatus,
    RunToken,
    SlotRule,
)
from lizystudio.services._job_sinks import OutcomeSink, ParentCommitSink, emit_effects
from lizystudio.services._training_core import (  # noqa: F401
    _JOIN_TIMEOUT,
    CancelledError,
    LaunchData,
    PreviousJobStillRunningError,
    _fail_escaped_job,
    _join_previous_thread,
    _make_cancel_aware_cb,
    _prepare_autofit_config,
    _run_job_core,
    _run_pickle_preflight,
    _run_subprocess_job,
    _save_tuning_plot,
    _subprocess_duration_seconds,
    record_outcome,
    start_worker,
)
from lizystudio.services._tune_body import (  # noqa: F401
    _assert_inv_t3,
    _build_optuna_storage_url,
    _build_optuna_study_name,
    _extract_re_tune,
    _prepare_tune_config,
    execute_tune,
)
from lizystudio.services.data import require_job_data
from lizystudio.services.jobs import Job, JobStore

if TYPE_CHECKING:
    from lizystudio.services.workspace import WorkspaceState
    from lizystudio.ws.progress import ProgressBroadcaster

_logger = logging.getLogger(__name__)


def run_fit(
    *,
    job: Job,
    job_store: JobStore,
    backend: BackendAdapter,
    config: dict[str, Any],
    dataframe: Any,
    params: dict[str, Any] | None = None,
    broadcaster: ProgressBroadcaster | None = None,
    sink: OutcomeSink,
) -> Job:
    """Execute a fit job synchronously; the outcome goes to *sink* (P-0119)."""

    def execute(cb: ProgressCallback) -> tuple[FitSummary, TuningSummary | None, str]:
        require_job_data(dataframe, job.data_ref, training=True)
        model = backend.create_model(config, dataframe)
        fit_result: FitSummary = backend.fit(model, params=params, on_progress=cb)
        model_dir = str(job_store.path_for(job.job_id, "model"))
        backend.export_model(model, model_dir)
        return fit_result, None, model_dir

    return _run_job_core(
        job=job,
        job_store=job_store,
        broadcaster=broadcaster,
        execute_fn=execute,
        sink=sink,
    )


def verify_unpause_study(
    *, backend: BackendAdapter, job_store: JobStore, job: Job
) -> None:
    """Refuse an unpause whose stored study cannot be continued (P-0116 D4).

    Runs before ``POST /jobs/{id}/unpause`` relaunches the job, through the
    adapter's :meth:`verify_study_continuable`, which also refuses a study
    another backend version wrote (P-0117 D3).  The adapter finds the
    checkpoint sidecar beside the SQLite file the storage URL names, the
    job directory :func:`run_tune` passes as its ``checkpoint_dir``.  A job
    that never wrote its
    ``optuna.db`` has no study to judge, and the read would create the file,
    so it is skipped; the worker then starts the study as before.

    Raises:
        CheckpointIncompatibleError: from the adapter.
    """
    job_dir = job_store.job_dir(job.job_id)
    if not (job_dir / "optuna.db").is_file():
        return
    backend.verify_study_continuable(
        _build_optuna_storage_url(job_dir), _build_optuna_study_name(job.job_id)
    )


def run_tune(
    *,
    job: Job,
    job_store: JobStore,
    backend: BackendAdapter,
    config: dict[str, Any],
    dataframe: Any,
    broadcaster: ProgressBroadcaster | None = None,
    resume_from_existing_study: bool = False,
    sink: OutcomeSink,
) -> Job:
    """Execute a tune job: tune -> auto-fit with best params (H-0002 B).

    The outcome goes to *sink* (P-0119): the parent's primitive in thread
    mode, the legacy child writer in the subprocess child.

    ``resume_from_existing_study`` (Issue #554, R-1.4 INV-4) is the
    opt-in flag set by ``POST /jobs/{id}/unpause``. When True, the
    backend is called with ``resume=True`` and the job's storage, and
    decides from the stored study's rounds how to continue it up to
    ``tuning.re_tune``'s plan (P-0116 D3): it may run no trial and
    return the stored result, and it raises
    :class:`~lizystudio.backends.exceptions.CheckpointIncompatibleError`
    when the study cannot be continued, which fails the job.

    The default ``False`` preserves the legacy single-shot behaviour
    for initial Tune jobs that POST through ``/api/tune``.
    """
    # H-0062: checkpoint directory for incremental trial persistence.
    checkpoint_dir = job_store.job_dir(job.job_id)
    # P-0099 v3-20b: persistent Optuna storage per job. The job
    # directory is created lazily by the JobStore, so by the time
    # we hit lizyml's tuner the parent dir already exists for
    # SQLite to populate.
    storage_url = _build_optuna_storage_url(checkpoint_dir)
    study_name = _build_optuna_study_name(job.job_id)

    def execute(cb: ProgressCallback) -> tuple[FitSummary, TuningSummary | None, str]:
        require_job_data(dataframe, job.data_ref, training=True)
        return execute_tune(
            job_id=job.job_id,
            job_store=job_store,
            backend=backend,
            config=config,
            dataframe=dataframe,
            checkpoint_dir=checkpoint_dir,
            storage_url=storage_url,
            study_name=study_name,
            cb=cb,
            resume_from_existing_study=resume_from_existing_study,
            pickle_preflight=_run_pickle_preflight,
        )

    return _run_job_core(
        job=job,
        job_store=job_store,
        broadcaster=broadcaster,
        execute_fn=execute,
        sink=sink,
    )


# --- Async launchers (Phase 29: thread ownership in Service, not Router) ---


def _admit_or_raise(
    job_store: JobStore,
    broadcaster: ProgressBroadcaster | None,
    job: Job,
    *,
    expect: ExpectedStatus,
    reset_gen: int,
    slot_rule: SlotRule,
) -> RunToken:
    """Admit *job* at the launcher entry (P-0119), before the join.

    A refusal is re-raised after emitting the settle it caused (a refused
    reserved ``pending`` job is settled by the primitive).
    """
    try:
        return job_store.admit(
            job.job_id, expect=expect, reset_gen=reset_gen, slot_rule=slot_rule
        )
    except AdmissionRefused as exc:
        emit_effects(job_store, broadcaster, exc.effects)
        raise


class _Run:
    """One admitted run's worker body (thread target helpers, P-0119)."""

    def __init__(
        self,
        ws: WorkspaceState,
        job_store: JobStore,
        broadcaster: ProgressBroadcaster,
        token: RunToken,
        job: Job,
        epoch: int,
        data: LaunchData,
    ) -> None:
        self.ws = ws
        self.job_store = job_store
        self.broadcaster = broadcaster
        self.token = token
        self.job = job
        self.epoch = epoch
        self.data = data

    def guarded(self, body: Any) -> None:
        """Run *body*; an escaping exception fails the run through its token
        (Issue #612, P-0119), never leaving the job or the slot behind."""
        try:
            body()
        except Exception as exc:  # noqa: BLE001 — Issue #612: settle, never leak
            _fail_escaped_job(
                ws=self.ws,
                job=self.job,
                job_store=self.job_store,
                broadcaster=self.broadcaster,
                exc=exc,
                epoch=self.epoch,
                token=self.token,
            )

    def subprocess(self, **kwargs: Any) -> None:
        _run_subprocess_job(
            self.ws,
            self.job,
            self.job_store,
            self.broadcaster,
            token=self.token,
            epoch=self.epoch,
            data=self.data,
            **kwargs,
        )

    def thread(self, runner: Any, **kwargs: Any) -> None:
        finished = runner(
            job=self.job,
            job_store=self.job_store,
            backend=self.ws.backend,
            broadcaster=self.broadcaster,
            sink=ParentCommitSink(self.job_store, self.broadcaster, self.token),
            **kwargs,
        )
        record_outcome(self.ws, finished, epoch=self.epoch)


def start_fit_async(
    *,
    ws: WorkspaceState,
    job_store: JobStore,
    broadcaster: ProgressBroadcaster,
    config: dict[str, Any],
    dataframe: Any,
    job: Job,
    reset_gen: int,
    data: LaunchData | None = None,
) -> str:
    """Admit *job*, then spawn its fit worker thread (P-0119).

    *reset_gen* is the lifecycle reset generation the request captured with
    its reservation (``create_and_reserve``); admission refuses a stale one
    (INV-LC-6). Raises :class:`AdmissionRefused` and the join / start errors
    (after aborting the admission).
    """
    # P-0114: capture the workspace reset generation before the join, so a
    # reset during the join (or any time later) fences this launch's writes.
    epoch = ws.current_epoch()
    if data is None:
        data = LaunchData.from_view(ws.launch_view())
    token = _admit_or_raise(
        job_store,
        broadcaster,
        job,
        expect="pending",
        reset_gen=reset_gen,
        slot_rule="reserved",
    )
    from lizystudio.services.openmp_detect import should_use_subprocess

    use_subprocess = should_use_subprocess()

    run = _Run(ws, job_store, broadcaster, token, job, epoch, data)

    def _run() -> None:
        if use_subprocess:
            run.guarded(lambda: run.subprocess())
        else:
            run.guarded(lambda: run.thread(run_fit, config=config, dataframe=dataframe))

    _launch(ws, job_store, broadcaster, token, _run, epoch)
    return job.job_id


def _launch(
    ws: WorkspaceState,
    job_store: JobStore,
    broadcaster: ProgressBroadcaster | None,
    token: RunToken,
    run: Any,
    epoch: int,
) -> None:
    """:func:`start_worker` with this module's join (a test seam)."""
    start_worker(
        ws=ws,
        job_store=job_store,
        broadcaster=broadcaster,
        token=token,
        run=run,
        epoch=epoch,
        join=lambda w: _join_previous_thread(w),
    )


def start_tune_async(
    *,
    ws: WorkspaceState,
    job_store: JobStore,
    broadcaster: ProgressBroadcaster,
    config: dict[str, Any],
    dataframe: Any,
    job: Job,
    reset_gen: int,
    resume_from_existing_study: bool = False,
    data: LaunchData | None = None,
) -> str:
    """Admit *job*, then spawn its tune worker thread (P-0119).

    ``resume_from_existing_study`` (Issue #554, R-1.4 INV-4) is set only
    by the unpause path, so :func:`run_tune` continues the persisted
    Optuna study instead of spending the trial budget again (P-0116 D3).
    It also selects the admission: an unpause admits a ``paused`` job that
    holds its own slot; a new tune admits its ``pending`` reservation.
    """
    # P-0114: captured per invocation (``/unpause`` re-enters with the same
    # job id) and before the join; see :func:`start_fit_async`.
    epoch = ws.current_epoch()
    if data is None:
        data = LaunchData.from_view(ws.launch_view())
    unpause = resume_from_existing_study
    token = _admit_or_raise(
        job_store,
        broadcaster,
        job,
        expect="paused" if unpause else "pending",
        reset_gen=reset_gen,
        slot_rule="own" if unpause else "reserved",
    )
    from lizystudio.services.openmp_detect import should_use_subprocess

    use_subprocess = should_use_subprocess()

    run = _Run(ws, job_store, broadcaster, token, job, epoch, data)
    resume = resume_from_existing_study

    def _run() -> None:
        if use_subprocess:
            run.guarded(lambda: run.subprocess(resume_from_existing_study=resume))
        else:
            run.guarded(
                lambda: run.thread(
                    run_tune,
                    config=config,
                    dataframe=dataframe,
                    resume_from_existing_study=resume,
                )
            )

    _launch(ws, job_store, broadcaster, token, _run, epoch)
    return job.job_id


# ---------------------------------------------------------------------------
# Re-tune / Resume launcher (H-0062)
# ---------------------------------------------------------------------------
# Implementation moved to ``training_retune.py`` as part of the H-0062
# cleanup file split. Re-exported here so existing
# ``from lizystudio.services.training import start_retune_async, run_retune``
# call sites continue to work without churn.

from lizystudio.services.training_retune import (  # noqa: E402, F401
    _copy_checkpoint_to_child,
    _run_retune_subprocess,
    run_retune,
    start_retune_async,
)

# Public API surface: only symbols meant for external import.  The
# private names (``_run_job_core``, ``_JOIN_TIMEOUT``, etc.) remain
# reachable through this module for backwards compatibility with
# pre-existing tests and the lizyml adapter, but are intentionally
# omitted from ``__all__`` so ``from lizystudio.services.training
# import *`` does not leak them.
__all__ = [
    "CancelledError",
    "PreviousJobStillRunningError",
    "run_fit",
    "run_retune",
    "run_tune",
    "start_fit_async",
    "start_retune_async",
    "start_tune_async",
]
