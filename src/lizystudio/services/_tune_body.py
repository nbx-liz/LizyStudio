"""Shared execution of a Tune and its final Fit."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lizystudio.backends.base import BackendAdapter, ProgressCallback, memory_budget_of
from lizystudio.backends.types import FitSummary, TuningSummary
from lizystudio.services._job_warnings import current_collector
from lizystudio.services._training_core import (
    _prepare_autofit_config,
    _save_tuning_plot,
)
from lizystudio.services._tune_refusals import tune_section

if TYPE_CHECKING:
    from lizystudio.services.jobs import JobStore

_logger = logging.getLogger("lizystudio.services.training")


def _extract_re_tune(config: dict[str, Any]) -> dict[str, Any] | None:
    """Extract the H-0061 ``re_tune`` block from a tune request config."""
    tuning = config.get("tuning")
    if not isinstance(tuning, dict):
        return None
    re_tune = tuning.get("re_tune")
    if not isinstance(re_tune, dict):
        return None
    return dict(re_tune)


def _prepare_tune_config(config: dict[str, Any]) -> dict[str, Any]:
    """Merge tuning-specific overrides into the top-level config for LizyML."""
    result = copy.deepcopy(config)
    tune_section = result.get("tuning", {})

    # Merge tuning.evaluation → top-level evaluation
    tune_eval = tune_section.get("evaluation")
    if isinstance(tune_eval, dict) and tune_eval:
        result["evaluation"] = dict(tune_eval)

    # Merge tuning.model_params → model.params
    tune_model_params = tune_section.get("model_params")
    if isinstance(tune_model_params, dict) and tune_model_params:
        model = dict(result.get("model", {}))
        existing_params = dict(model.get("params", {}))
        # Filter out internal keys (prefixed with _)
        clean_params = {
            k: v for k, v in tune_model_params.items() if not k.startswith("_")
        }
        model["params"] = {**existing_params, **clean_params}
        result["model"] = model

    # Merge tuning.training → training
    tune_training = tune_section.get("training")
    if isinstance(tune_training, dict) and tune_training:
        existing_training = dict(result.get("training", {}))
        result["training"] = {**existing_training, **tune_training}

    # Ensure evaluation.metrics is non-empty so LizyML knows what to optimize.
    eval_section = result.get("evaluation")
    eval_metrics = (
        (eval_section or {}).get("metrics", [])
        if isinstance(eval_section, dict)
        else []
    )
    if not eval_metrics:
        task = result.get("task", "")
        preferred: dict[str, str] = {
            "binary": "auc",
            "regression": "rmse",
            "multiclass": "auc",
        }
        default_metric = preferred.get(task, "")
        if default_metric:
            result["evaluation"] = {"metrics": [default_metric]}

    # P-0109 PR-6b: preserve the direction materialized by the adapter.
    # INV-T3 below surfaces drift from non-API callers.
    if "tuning" in result:
        result["tuning"] = {"optuna": result["tuning"].get("optuna", {})}

    return result


def _assert_inv_t3(
    tune_config: dict[str, Any],
    backend: BackendAdapter,
    *,
    job_id: str | None = None,
) -> None:
    """Surface INV-T3 drift between persisted direction and adapter SSOT."""
    tuning = tune_config.get("tuning")
    if not isinstance(tuning, dict):
        return
    optuna = tuning.get("optuna")
    if not isinstance(optuna, dict):
        return
    params = optuna.get("params")
    if not isinstance(params, dict):
        return
    persisted = params.get("direction")
    if persisted not in ("maximize", "minimize"):
        return
    task = tune_config.get("task")
    if not isinstance(task, str) or not task:
        return
    from lizystudio.services.workspace import extract_overrides_from_legacy_tuning

    overrides, _ = extract_overrides_from_legacy_tuning(tuning)
    try:
        effective = backend.compute_effective_tuning(task, overrides)
    except Exception:  # noqa: BLE001 — defensive against partial adapter impls
        _logger.exception(
            "INV-T3 check: compute_effective_tuning raised (job_id=%s, task=%r)",
            job_id,
            task,
        )
        return
    if effective.direction != persisted:
        _logger.warning(
            "INV-T3 drift: persisted direction=%r vs adapter SSOT=%r "
            "(job_id=%s, task=%r, first_metric=%s). "
            "Persisted value will be sent to the tuner verbatim — "
            "investigate the upstream caller.",
            persisted,
            effective.direction,
            job_id,
            task,
            effective.evaluation_metrics[0] if effective.evaluation_metrics else None,
        )


def _build_optuna_storage_url(job_dir: Path) -> str:
    """Build the per-job Optuna SQLite URL (P-0099 v3-20b / R-1.4)."""
    db_path = job_dir / "optuna.db"
    return f"sqlite:///{db_path.resolve()}"


def _build_optuna_study_name(job_id: str) -> str:
    """Build the Optuna study identifier (P-0099 v3-20b / R-1.4)."""
    return f"studio-tune-{job_id}"


def execute_tune(
    *,
    job_id: str,
    job_store: JobStore,
    backend: BackendAdapter,
    config: dict[str, Any],
    dataframe: Any,
    checkpoint_dir: Path,
    storage_url: str,
    study_name: str,
    cb: ProgressCallback,
    resume_from_existing_study: bool,
    pickle_preflight: Callable[[BackendAdapter, Path], None],
) -> tuple[FitSummary, TuningSummary | None, str]:
    """Tune with the job's study, then fit and export the best model."""
    tune_config = _prepare_tune_config(config)
    re_tune = _extract_re_tune(config)
    pickle_preflight(backend, checkpoint_dir)
    _assert_inv_t3(tune_config, backend, job_id=job_id)
    model = backend.create_model(tune_config, dataframe)
    # P-0118: one warning for the trials this run stopped for memory.
    with tune_section(
        current_collector(), cb, budget=memory_budget_of(backend)
    ) as tune_cb:
        tune_result: TuningSummary = backend.tune(
            model,
            on_progress=tune_cb,
            re_tune=re_tune,
            checkpoint_dir=checkpoint_dir,
            resume=resume_from_existing_study,
            storage=storage_url,
            study_name=study_name,
        )

    # The final Fit model does not retain the tuning history.
    _save_tuning_plot(backend, model, job_store.job_dir(job_id))

    fit_config = _prepare_autofit_config(config, tune_result.best_params)
    model2 = backend.create_model(fit_config, dataframe)
    fit_result: FitSummary = backend.fit(model2, on_progress=cb)
    model_dir = str(job_store.path_for(job_id, "model"))
    backend.export_model(model2, model_dir)
    return fit_result, tune_result, model_dir
