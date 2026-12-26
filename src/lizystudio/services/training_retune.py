"""Re-tune / Resume launcher service (H-0062 Phase B).

Extracted from ``training.py`` (H-0062 cleanup) so the retune-specific
helpers can evolve without inflating the shared training module.

Public entry points:
- ``run_retune`` -- synchronous execution body shared by both the thread
  and subprocess paths.
- ``start_retune_async`` -- background launcher used by the API layer.

Internal helpers (``_copy_checkpoint_to_child``,
``_retune_worker``, ``_run_retune_subprocess``) are kept as
module-private functions and are not part of the public surface.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from lizystudio.backends.base import (
    BackendAdapter,
    ProgressCallback,
    memory_budget_of,
)
from lizystudio.backends.exceptions import CancelledError
from lizystudio.backends.types import FitSummary, TuningSummary
from lizystudio.services._job_lifecycle_types import AdmissionRefused, RunToken
from lizystudio.services._job_sinks import OutcomeSink, ParentCommitSink, emit_effects
from lizystudio.services._job_warnings import current_collector
from lizystudio.services._training_core import (
    LaunchData,
    _fail_escaped_job,
    _join_previous_thread,
    _prepare_autofit_config,
    _run_job_core,
    _run_pickle_preflight,
    _run_subprocess_job,
    _save_tuning_plot,
    record_outcome,
    start_worker,
)
from lizystudio.services._tune_refusals import tune_section
from lizystudio.services.data import require_job_data
from lizystudio.services.jobs import Job, JobStore
from lizystudio.services.training_resume import run_resume

if TYPE_CHECKING:
    from lizystudio.services.workspace import WorkspaceState
    from lizystudio.ws.progress import ProgressBroadcaster

_logger = logging.getLogger(__name__)


def _copy_checkpoint_to_child(parent_dir: Path, child_dir: Path) -> None:
    """Copy the parent's model.pkl and model_meta.json into the child dir."""
    import shutil

    child_dir.mkdir(parents=True, exist_ok=True)
    for filename in ("model.pkl", "model_meta.json"):
        src = parent_dir / filename
        if src.exists():
            shutil.copy2(src, child_dir / filename)


def run_retune(
    *,
    parent_job: Job,
    child_job: Job,
    job_store: JobStore,
    backend: BackendAdapter,
    dataframe: Any,
    n_trials: int,
    expand_boundary: bool | None,
    boundary_threshold: float | None,
    broadcaster: ProgressBroadcaster | None = None,
    sink: OutcomeSink,
) -> Job:
    """Execute a Re-tune child job (H-0062); outcome to *sink*.

    Copies the parent's ``model.pkl`` into the child's job directory,
    loads it via the adapter's ``load_checkpoint``, then calls
    ``backend.tune`` with a ``re_tune`` override so the Optuna study is
    continued for the requested n_trials. Subsequent trials are saved
    back to the child's own checkpoint via the standard bridge callback.

    P-0125: *dataframe* is compared with the reference the child inherited
    before the checkpoint is copied and before any trial; the trials train on
    the parent's data, which the checkpoint holds, and the final Fit on
    *dataframe*. The copy and the preflight run inside the core, so a failure
    there also reaches the job from a subprocess child. A Reset and a Delete
    can run before the copy, so it is made only while the run is still live.
    """
    parent_dir = job_store.job_dir(parent_job.job_id)
    child_dir = job_store.job_dir(child_job.job_id)

    def execute(
        cb: ProgressCallback,
    ) -> tuple[FitSummary, TuningSummary | None, str]:
        require_job_data(dataframe, child_job.data_ref, training=True)
        if not job_store.write_files_if_live(
            child_job.job_id,
            sink.token,
            lambda: _copy_checkpoint_to_child(parent_dir, child_dir),
        ):
            raise CancelledError
        _run_pickle_preflight(backend, child_dir)
        # CRITICAL-1: constrain cloudpickle deserialization to the
        # studio's own jobs directory so a compromised checkpoint file
        # elsewhere on disk cannot trigger arbitrary code execution.
        model = backend.load_checkpoint(child_dir, allowed_root=job_store.jobs_dir)
        # H-0062: single-round resume. We pass resume=True so the loaded
        # Optuna study is continued for the requested n_trials instead
        # of being thrown away. n_trials and the boundary-expand kwargs
        # are applied to the FIRST round (which is the only round here).
        re_tune_block: dict[str, Any] = {
            "n_rounds": 1,
            "n_trials": n_trials,
        }
        if expand_boundary is not None:
            re_tune_block["expand_boundary"] = expand_boundary
        if boundary_threshold is not None:
            re_tune_block["boundary_threshold"] = boundary_threshold

        # P-0118: one warning for the trials this run stopped for memory.
        with tune_section(
            current_collector(), cb, budget=memory_budget_of(backend)
        ) as tune_cb:
            tune_result: TuningSummary = backend.tune(
                model,
                on_progress=tune_cb,
                re_tune=re_tune_block,
                checkpoint_dir=child_dir,
                resume=True,
            )

        _save_tuning_plot(backend, model, child_dir)

        fit_config = _prepare_autofit_config(child_job.config, tune_result.best_params)
        model2 = backend.create_model(fit_config, dataframe)
        fit_result: FitSummary = backend.fit(model2, on_progress=cb)
        model_dir = str(child_dir / "model")
        backend.export_model(model2, model_dir)
        return fit_result, tune_result, model_dir

    return _run_job_core(
        job=child_job,
        job_store=job_store,
        broadcaster=broadcaster,
        execute_fn=execute,
        sink=sink,
    )


def _run_retune_subprocess(
    *,
    ws: WorkspaceState,
    job_store: JobStore,
    broadcaster: ProgressBroadcaster | None,
    parent_job: Job,
    child_job: Job,
    n_trials: int,
    expand_boundary: bool | None,
    boundary_threshold: float | None,
    epoch: int,
    token: RunToken,
    data: LaunchData | None = None,
) -> Job:
    """Execute a Re-tune child job in a subprocess (H-0062).

    Delegates to the shared ``_run_subprocess_job`` orchestrator
    (Issue #118); a missing file-backed dataset aborts the admission there.
    """
    return _run_subprocess_job(
        ws,
        child_job,
        job_store,
        broadcaster,
        token=token,
        mode="retune",
        parent_job_id=parent_job.job_id,
        retune_n_trials=n_trials,
        retune_expand_boundary=expand_boundary,
        retune_boundary_threshold=boundary_threshold,
        missing_data_error=(
            "subprocess retune requires a file-backed dataset "
            "(ws.data_ref.path is empty)"
        ),
        epoch=epoch,
        data=data,
    )


def _retune_inline_error(
    dataframe: Any, path: str | None, use_subprocess: bool
) -> str | None:
    """Why the retune cannot start with these inputs, or ``None``."""
    if dataframe is None:
        return "No data loaded in workspace; cannot re-tune"
    if use_subprocess and not path:
        # Subprocess path reads the dataframe from disk in the child, so an
        # in-memory-only dataset cannot be re-tuned under OpenMP without
        # first being saved; the thread path would be ~8x slower.
        return (
            "Re-tune requires a file-backed dataset when OpenMP is active; "
            "please re-upload or save the current data before retrying"
        )
    return None


def _retune_precheck(
    ws: WorkspaceState, data: LaunchData, use_subprocess: bool, epoch: int
) -> str | None:
    """After the join, require data and refuse a reset since the view."""
    error = _retune_inline_error(data.dataframe, data.path, use_subprocess)
    if error is not None:
        return error
    ref = ws.data_ref
    error = _retune_inline_error(
        ws.dataframe, ref.path if ref is not None else None, use_subprocess
    )
    if error is not None:
        return error
    if data.epoch != epoch:
        return "No data loaded in workspace; cannot re-tune"
    return None


def start_retune_async(
    *,
    ws: WorkspaceState,
    job_store: JobStore,
    broadcaster: ProgressBroadcaster,
    parent_job: Job,
    child_job: Job,
    n_trials: int | None = None,
    expand_boundary: bool | None = None,
    boundary_threshold: float | None = None,
    mode: Literal["retune", "resume"],
    reset_gen: int,
    data: LaunchData | None = None,
) -> str:
    """Admit the Re-tune / Resume child and spawn its worker (H-0062, P-0119).

    Admission happens here at the launcher entry, before the join: the child
    claims the slot when it is empty (thread and subprocess mode alike), and
    a slot held by another job, or a *reset_gen* older than the current one
    (a reset ran after ``create_child``), refuses it with
    :class:`AdmissionRefused` and settles the child. The per-parent lock the
    API acquired is released when the worker ends; on a refusal the API's
    own ``finally`` releases it.

    When ``should_use_subprocess()`` is True (OpenMP present), the work runs
    in a child process to avoid the daemon-thread OpenMP slowdown (H-0062
    Bugfix 2026-04-14).
    """
    from lizystudio.services.openmp_detect import should_use_subprocess

    params = None
    if mode == "retune":
        if n_trials is None:
            raise TypeError("Re-tune requires n_trials")
        params = (n_trials, expand_boundary, boundary_threshold)

    # P-0114: the workspace reset generation, captured before the join.
    epoch = ws.current_epoch()
    if data is None:
        data = LaunchData.from_view(ws.launch_view())
    try:
        token = job_store.admit(
            child_job.job_id, expect="pending", reset_gen=reset_gen, slot_rule="claim"
        )
    except AdmissionRefused as exc:
        emit_effects(job_store, broadcaster, exc.effects)
        raise
    use_subprocess = should_use_subprocess()
    run = _retune_worker(
        ws=ws,
        job_store=job_store,
        broadcaster=broadcaster,
        parent_job=parent_job,
        child_job=child_job,
        params=params,
        mode=mode,
        epoch=epoch,
        token=token,
        use_subprocess=use_subprocess,
        data=data,
    )
    started = start_worker(
        ws=ws,
        job_store=job_store,
        broadcaster=broadcaster,
        token=token,
        run=run,
        epoch=epoch,
        join=lambda w: _join_previous_thread(w),
        precheck=lambda: _retune_precheck(ws, data, use_subprocess, epoch),
    )
    if not started:
        # The early-fail path settled the child; free the parent.
        job_store.release_parent_lock(parent_job.job_id)
    return child_job.job_id


def _retune_worker(
    *,
    ws: WorkspaceState,
    job_store: JobStore,
    broadcaster: ProgressBroadcaster,
    parent_job: Job,
    child_job: Job,
    params: tuple[int, bool | None, float | None] | None,
    mode: str,
    epoch: int,
    token: RunToken,
    use_subprocess: bool,
    data: LaunchData,
) -> Callable[[], None]:
    """The retune worker thread body."""
    retune: dict[str, Any] = {
        "ws": ws,
        "job_store": job_store,
        "broadcaster": broadcaster,
        "parent_job": parent_job,
        "child_job": child_job,
    }
    if params is not None:
        n_trials, expand_boundary, boundary_threshold = params
        retune.update(
            n_trials=n_trials,
            expand_boundary=expand_boundary,
            boundary_threshold=boundary_threshold,
        )

    def _run() -> None:
        # H-0062: always point the workspace at the child so a failed /
        # cancelled / crashed retune still surfaces in the Results Panel.
        ws.note_current_job(child_job.job_id, epoch=epoch)
        try:
            if mode == "resume":
                _resume_worker(
                    retune,
                    epoch=epoch,
                    token=token,
                    data=data,
                    use_subprocess=use_subprocess,
                )
            elif use_subprocess:
                _run_retune_subprocess(**retune, epoch=epoch, token=token, data=data)
            else:
                _retune_in_thread(retune, epoch=epoch, token=token, data=data)
        except Exception as exc:  # noqa: BLE001
            _settle_retune_crash(retune, exc, mode=mode, epoch=epoch, token=token)
        finally:
            # Always release the per-parent lock, even when run_retune raised.
            job_store.release_parent_lock(parent_job.job_id)
            _logger.info(
                "event='retune.finished' mode=%s parent=%s child=%s",
                mode,
                parent_job.job_id,
                child_job.job_id,
            )

    return _run


def _resume_worker(
    common: dict[str, Any],
    *,
    epoch: int,
    token: RunToken,
    data: LaunchData,
    use_subprocess: bool,
) -> None:
    ws = common["ws"]
    store = common["job_store"]
    broadcaster = common["broadcaster"]
    child = common["child_job"]
    parent_id = common["parent_job"].job_id
    if use_subprocess:
        _run_subprocess_job(
            ws,
            child,
            store,
            broadcaster,
            token=token,
            mode="resume",
            parent_job_id=parent_id,
            epoch=epoch,
            data=data,
            missing_data_error=(
                "subprocess retune requires a file-backed dataset "
                "(ws.data_ref.path is empty)"
            ),
        )
    else:
        finished = run_resume(
            parent_job_id=parent_id,
            child_job=child,
            job_store=store,
            backend=ws.backend,
            dataframe=data.dataframe,
            broadcaster=broadcaster,
            sink=ParentCommitSink(store, broadcaster, token),
        )
        record_outcome(ws, finished, epoch=epoch)


def _retune_in_thread(
    retune: dict[str, Any], *, epoch: int, token: RunToken, data: LaunchData
) -> None:
    """Thread mode: run the retune in this worker and record its outcome."""
    ws = retune["ws"]
    job_store = retune["job_store"]
    broadcaster = retune["broadcaster"]
    finished = run_retune(
        parent_job=retune["parent_job"],
        child_job=retune["child_job"],
        job_store=job_store,
        backend=ws.backend,
        dataframe=data.dataframe,
        n_trials=retune["n_trials"],
        expand_boundary=retune["expand_boundary"],
        boundary_threshold=retune["boundary_threshold"],
        broadcaster=broadcaster,
        sink=ParentCommitSink(job_store, broadcaster, token),
    )
    record_outcome(ws, finished, epoch=epoch)


def _settle_retune_crash(
    retune: dict[str, Any],
    exc: Exception,
    *,
    mode: str,
    epoch: int,
    token: RunToken,
) -> None:
    """H-0062 Bugfix 2026-04-14 (6): an unexpected exception must still settle
    the child; P-0119: a ``failed`` commit of its token, which is a no-op once
    the core has committed."""
    _logger.exception(
        "event='retune.worker_crash' mode=%s parent=%s child=%s",
        mode,
        retune["parent_job"].job_id,
        retune["child_job"].job_id,
    )
    _fail_escaped_job(
        ws=retune["ws"],
        job=retune["child_job"],
        job_store=retune["job_store"],
        broadcaster=retune["broadcaster"],
        exc=exc,
        epoch=epoch,
        token=token,
    )
