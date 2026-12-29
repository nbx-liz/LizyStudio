"""BackendAdapter Protocol — the contract between Service layer and ML backends.

H-0068 splits the previously monolithic ``BackendAdapter`` into five
capability-focused Protocols.  ``BackendAdapter`` itself remains a
runtime-checkable alias that inherits from all of them, so existing
``adapter: BackendAdapter`` type annotations keep working.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Literal, Protocol, cast, runtime_checkable

import pandas as pd

from lizystudio.backends.search_space import merge_space
from lizystudio.backends.types import (
    BackendInfo,
    ConfigSchema,
    FitMemoryEstimate,
    FitSummary,
    IncompatibleMetric,
    PlotData,
    PredictionSummary,
    TuningConfig,
    TuningDefaults,
    TuningOverrides,
    TuningSummary,
)


def config_search_space(config: dict[str, Any]) -> dict[str, Any]:
    """Read the configured Optuna search space, if present."""
    if not isinstance(config, dict):
        return {}
    tuning = config.get("tuning")
    optuna = tuning.get("optuna") if isinstance(tuning, dict) else None
    space = optuna.get("space") if isinstance(optuna, dict) else None
    return space if isinstance(space, dict) else {}


class ProgressCallback(Protocol):
    """Callable invoked by long-running operations to report progress.

    When *total* is ``0``, the operation length is unknown and the
    UI should display an indeterminate indicator (e.g. a pulsing bar).
    """

    def __call__(
        self, *, current: int, total: int, message: str, **extra: Any
    ) -> None: ...


# --------------------------------------------------------------------------- #
#  Split capability Protocols (H-0068)
# --------------------------------------------------------------------------- #


@runtime_checkable
class BackendCore(Protocol):
    """Core ML lifecycle: identification, config, training, inference, persistence.

    A minimal backend only needs to satisfy this Protocol to boot inside
    LizyStudio.  Evaluation / plotting / code export / UI schema are
    separate opt-in capabilities declared below.
    """

    # --- Identification ---

    @property
    def info(self) -> BackendInfo: ...

    # --- Config ---

    def get_config_schema(self) -> ConfigSchema: ...

    def validate_config(self, config: dict[str, Any]) -> list[dict[str, Any]]:
        """Return a list of validation errors (empty == valid)."""
        ...

    def get_incompatible_metrics(
        self,
        task: str,
        target_series: pd.Series,
        metric_names: set[str],
    ) -> list[IncompatibleMetric]:
        """Advisory: configured metrics whose preconditions the target violates.

        Called by ``Service.validate_config`` once it has confirmed a target
        column is loaded — *task* is the configured task (``"regression"`` /
        ``"binary"`` / ``"multiclass"`` / ``""`` if absent), *target_series*
        the loaded column, *metric_names* the set of metric names parsed from
        ``evaluation.metrics``. The backend owns which of those names have
        target preconditions (e.g. lizyml: MAPE undefined on zeros, RMSLE on
        negatives, R² on a constant target) and the ``suggested_fix`` text,
        which may reference backend-specific replacements.

        The Service wraps each entry in a ``severity="warning"`` envelope; it
        does not block Fit. A minimal backend declares no incompatibilities
        (default below).
        """
        return []

    def validate_re_tune(self, re_tune: dict[str, Any]) -> list[dict[str, Any]]:
        """Validate a stored ``tuning.re_tune`` dict for ``POST /tune``.

        Uses the worker's rules and returns blocking ``validate_config``-style
        entries with a ``tuning.re_tune.<field>`` path, a message, severity
        ``"error"``, and a suggested_fix. A backend with no Re-tune restrictions
        returns ``[]``.
        """
        return []

    def validate_search_space(self, space: dict[str, Any]) -> list[dict[str, Any]]:
        """Structural validation of an Optuna ``tuning.optuna.space`` dict.

        Called by ``Service.validate_search_space_for_tune`` from the
        ``POST /tune`` run-gate (P-0108, Issue #474). The role is to
        reject search-space entries that the backend cannot evaluate
        even in principle — e.g. lizyml's ``parse_space()`` rejects an
        inverted Range (``low >= high``) or a log distribution with
        non-positive lower bound. Without this gate the bad space slips
        past ``validate_config`` and only blows up deep inside the
        tuning loop as "All tuning trials failed".

        Returns ``[{path, message, severity, suggested_fix}]`` entries
        mirroring the ``validate_config`` envelope (P-0100), with one
        important shape constraint:

        - ``path`` always starts with ``"tuning.optuna.space.<param>"``
          so the frontend can surface the message next to the offending
          row.
        - ``severity`` is ``"error"`` (run-gate is blocking, unlike the
          metric-compat warnings).

        Adapter implementations skip rows marked ``{"type": "fixed"}`` when
        judging ranges or choices. If two names set one setting, keep marks
        for the collision check: refuse a mark beside a range or choice and
        accept two marks.

        **Out of scope.** Empty-choices categoricals are NOT a backend
        responsibility: the frontend's ``empty-choice-banner`` already
        owns that UX (transient editing state, Tune button disabled).
        The backend MUST filter that case out of the returned list so a
        legitimately-empty WIP categorical does not produce a 400 on the
        run-gate. See PR #473 (Wave 3.1a) post-mortem.

        A minimal backend (or one that does not use Optuna-style search
        spaces) returns ``[]`` (the default below).
        """
        return []

    def searched_space(self, config: dict[str, Any]) -> dict[str, Any]:
        """Return the rows of ``tuning.optuna.space`` a Tune with *config* searches."""
        return config_search_space(config)

    def get_tuning_defaults(self, task: str) -> TuningDefaults:
        """Return canonical Tune defaults for *task* (P-0109).

        The backend reads its own catalog (e.g. lizyml's
        ``search_space_catalog``, ``metric_direction``, canonical
        ``TASK_DEFAULT_METRICS``) and produces a
        :class:`~lizystudio.backends.types.TuningDefaults` describing
        the search space, evaluation metric list, and optimisation
        direction that the Tune tab should fall back to when the user
        has set no overrides.

        Used by the service layer in two places:

        1. ``GET /workspace/config`` response assembly — together with
           ``compute_effective_tuning(task, overrides)`` to project the
           workspace's persisted ``TuningOverrides`` into an effective
           ``TuningConfig`` the frontend can render directly.
        2. ``POST /workspace/tune`` — same projection, plus the
           resulting effective is snapshot-frozen into
           ``job.config.tuning`` (INV-T6: a job's config remains stable
           even as the catalog later evolves).

        A minimal backend (no Optuna catalog, no per-task metric set)
        returns ``TuningDefaults()`` — the empty defaults the trivial
        impl below provides. The effective Tune config for such a
        backend uses the user's overrides with the merge rule below.

        INV-T3 (P-0109): ``direction`` here is the single source of
        truth. ``services/training.py::_prepare_tune_config`` MUST NOT
        carry a duplicated maximize-metric set; instead it asserts the
        in-flight effective config's direction agrees with this method
        and fails fast on drift.

        INV-T5 (P-0109): each backend adapter is the SSOT for its own
        defaults. Frontend has no adapter-specific branches.
        """
        return TuningDefaults()

    def compute_effective_tuning(
        self, task: str, overrides: TuningOverrides
    ) -> TuningConfig:
        """Merge ``TuningDefaults(task)`` with *overrides* (P-0109).

        Pure function: same ``(task, overrides)`` always produces the
        same effective ``TuningConfig``. Side-effect free, no IO. The
        merge rule is per-field:

        - ``n_trials`` / ``timeout`` / ``direction``: override wins when
          present in ``overrides.model_fields_set``; otherwise fall back
          to the corresponding ``TuningDefaults`` field (or a sane
          backend-specific fallback like ``n_trials = 50`` when both
          override and default are absent).
        - ``space``: per-key dict merge — ``overrides.space[k]`` wins
          outright over ``defaults.space[k]``; keys present only in
          defaults survive; keys present only in overrides (e.g. user
          added a catalog-outside parameter via raw YAML import) also
          survive (INV-T2: catalog evolution never silently drops user
          customisations). Drop rows marked ``{"type": "fixed"}`` from
          the merged space and keep their keys in ``user_set_paths``.
        - ``evaluation_metrics``: list-level — when
          ``overrides.evaluation_metrics`` is non-None, replace the
          list; otherwise use ``defaults.evaluation_metrics``.
        - ``user_set_paths``: derived from
          ``overrides.model_fields_set`` plus per-key entries for
          ``space`` overrides, formatted as dot-paths (``"n_trials"``,
          ``"space.learning_rate"``, etc.).

        The trivial impl below covers a minimal backend with no catalog
        and no metric registry — it constructs the effective config
        from overrides alone with hardcoded fallbacks (``n_trials=50``
        / ``direction="minimize"``). Real adapters override this to
        consult their catalog and registry.

        INV-T3 (P-0109 PR-6b refinement): when a backend exposes a
        metric registry (as ``LizyMLAdapter`` does via
        ``lizyml_metrics.get_metric_directions``), it MUST derive
        ``direction`` from the *effective* first evaluation metric, not
        from the catalog's canonical default. Without this refinement,
        a user who overrides ``evaluation_metrics`` to flip from a
        maximize-metric to a minimize-metric (e.g. ``auc`` → ``logloss``)
        would silently keep the maximize direction, and the bug would
        be papered over by ``services/training.py::_prepare_tune_config``'s
        legacy direction-resolve block (deleted in PR-6b). The safe
        default below cannot do this lookup (no registry available);
        it documents the contract for subclass implementers.
        """
        defaults = self.get_tuning_defaults(task)
        fields_set = overrides.model_fields_set
        user_set: list[str] = []
        for name in ("n_trials", "timeout", "direction", "evaluation_metrics"):
            if name in fields_set:
                user_set.append(name)
        for key in overrides.space:
            user_set.append(f"space.{key}")
        merged_space = merge_space(defaults.space, overrides.space)
        merged_metrics = (
            overrides.evaluation_metrics
            if overrides.evaluation_metrics is not None
            else defaults.evaluation_metrics
        )
        direction: Literal["maximize", "minimize"]
        if overrides.direction is not None:
            direction = overrides.direction
        elif defaults.direction is not None:
            direction = defaults.direction
        else:
            direction = "minimize"
        return TuningConfig(
            n_trials=overrides.n_trials if overrides.n_trials is not None else 50,
            timeout=overrides.timeout if "timeout" in fields_set else None,
            direction=direction,
            space=merged_space,
            evaluation_metrics=merged_metrics,
            user_set_paths=user_set,
        )

    def get_default_config(self, task: str, target: str) -> dict[str, Any]:
        """Return a complete valid config with all defaults."""
        ...

    def load_config_from_file(self, content: bytes, filename: str) -> dict[str, Any]:
        """Parse YAML / JSON bytes into a config dict."""
        ...

    # --- Model lifecycle ---

    def create_model(self, config: dict[str, Any], dataframe: pd.DataFrame) -> Any:
        """Create an internal model object (opaque to callers)."""
        ...

    def fit(
        self,
        model: Any,
        *,
        params: dict[str, Any] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> FitSummary: ...

    def tune(
        self,
        model: Any,
        *,
        on_progress: ProgressCallback | None = None,
        re_tune: dict[str, Any] | None = None,
        checkpoint_dir: Any = None,
        resume: bool = False,
        storage: str | None = None,
        study_name: str | None = None,
    ) -> TuningSummary:
        """Run hyperparameter tuning.

        See H-0061 / H-0062 for ``re_tune`` / ``checkpoint_dir`` / ``resume``.

        ``storage`` and ``study_name`` (P-0099 v3-20b / R-1.4) are passed
        through to the backend's tuner so trial state is persisted to a
        durable, on-disk Optuna storage instead of an in-memory study.
        ``None`` (default) preserves the legacy in-memory behavior so
        existing callers and tests remain unchanged.

        Adapters that do not support persistent storage MUST raise
        :class:`NotImplementedError` when *storage* is non-None and
        document the limitation in their adapter README. The lizyml
        adapter accepts any URL form supported by Optuna 0.12.0+
        (e.g. ``"sqlite:///path/to.db"``).

        ``resume=True`` together with a non-None *storage* (the unpause
        call, P-0116 D3) means: continue the study stored under
        *storage* / *study_name* up to the plan of *re_tune* (its
        ``n_rounds``, default 1).  The adapter decides from what the study
        recorded: it may run no trial at all and return the stored result
        when every planned round already closed, it finishes an
        interrupted round with that round's recorded budget, and it runs
        the planned rounds not yet started.  When the stored study cannot
        be continued it raises
        :class:`~lizystudio.backends.exceptions.CheckpointIncompatibleError`
        (the lizyml adapter raises its subclass
        :class:`~lizystudio.backends.exceptions.StudyNotResumableError`).
        """
        ...

    def predict(
        self,
        model: Any,
        data: pd.DataFrame,
        *,
        return_shap: bool = False,
    ) -> PredictionSummary: ...

    # --- Checkpoint persistence (H-0062) ---

    def save_checkpoint(self, model: Any, path: Any) -> None:
        """Atomically persist an in-flight *model* into *path* as a pickle."""
        ...

    def load_checkpoint(self, path: Any, *, allowed_root: Any | None = None) -> Any:
        """Load a previously saved checkpoint from *path*.

        When *allowed_root* is supplied the resolved target must live
        within it — adapters should raise :class:`ValueError` otherwise.
        """
        ...

    def verify_checkpoint_compatibility(self, job_dir: Any) -> None:
        """Verify that a checkpoint at *job_dir* can be loaded (H-0068).

        Inspect backend-specific sidecar metadata (e.g. ``model_meta.json``)
        and raise :class:`~lizystudio.backends.exceptions.CheckpointIncompatibleError`
        when schema or runtime versions disagree.

        Missing sidecars are tolerated (legacy checkpoints pre-H-0062
        simply have none).  This method is a no-op in that case.
        """
        ...

    def verify_study_continuable(self, storage: str, study_name: str) -> None:
        """Refuse a stored tuning study that cannot be continued (P-0116 D4).

        Called by ``POST /jobs/{id}/unpause`` before the job is relaunched,
        so a study the backend would refuse in :meth:`tune` with
        ``resume=True`` is refused up front instead of failing the job.
        Raise :class:`~lizystudio.backends.exceptions.CheckpointIncompatibleError`
        for the studies ``tune`` would refuse (their lineage state), and also
        for a study whose checkpoint sidecar (``model_meta.json``
        ``lizyml_version``) differs in major.minor from the installed backend
        version, or cannot be read (P-0117 D3, A-2). A missing sidecar is
        accepted only when lineage is ``absent`` (P-0134), since reading
        storage before the first trial can create an empty database.
        The storage file must exist; the caller skips this check otherwise.
        """
        ...

    def verify_study_resumable(self, storage_path: Path, study_name: str) -> None:
        """Refuse a failed Tune whose captured study cannot be continued."""
        ...

    def copy_study_for_resume(
        self, storage_path: Path, study_name: str, to_path: Path, to_name: str
    ) -> None:
        """Validate and copy one capture, including its version sidecar."""
        ...

    def preflight_checkpoint_dir(self, job_dir: Any) -> None:
        """Fail fast before tune if *job_dir* cannot host a checkpoint (H-0068).

        Adapters implement backend-specific sanity checks — e.g. that
        the dir is writable and the serialization library (cloudpickle,
        joblib, onnx, ...) can round-trip a sentinel object.  Raise
        :class:`~lizystudio.backends.exceptions.CheckpointPreflightError`
        on failure; the service layer translates that into the
        API-facing ``PICKLE_PREFLIGHT_FAILED`` envelope.
        """
        ...

    # --- Persistence ---

    def export_model(self, model: Any, path: str) -> str:
        """Save model artifacts to *path*. Return the resolved path."""
        ...

    def load_model(self, path: str) -> Any:
        """Restore a model from an export directory."""
        ...

    def model_info(self, model: Any) -> dict[str, Any]:
        """Return model metadata (config, task, features, etc.)."""
        ...


@runtime_checkable
class BackendEvaluator(Protocol):
    """Post-training evaluation + interpretation capability."""

    def evaluate_table(self, model: Any) -> list[dict[str, Any]]: ...

    def split_summary(self, model: Any) -> list[dict[str, Any]]: ...

    def importance(self, model: Any, kind: str = "split") -> dict[str, float]: ...

    def importance_kinds(self, model: Any) -> list[str]:
        """Return the list of valid importance kind identifiers."""
        ...

    def learning_curve_metrics(self, model: Any) -> list[str]:
        """Return the metric names present in the learning curve history."""
        ...

    def confusion_matrix(
        self, model: Any, threshold: float = 0.5
    ) -> dict[str, Any]: ...


@runtime_checkable
class BackendPlotter(Protocol):
    """Plotly figure generation capability."""

    def plot(self, model: Any, plot_type: str, **kwargs: Any) -> PlotData: ...

    def available_plots(self, model: Any) -> list[str]: ...


@runtime_checkable
class BackendCodeExporter(Protocol):
    """Stand-alone Python code export capability."""

    def export_code(self, model: Any, path: str) -> str:
        """Generate standalone Python code from *model* into *path*."""
        ...


@runtime_checkable
class BackendUiSchemaProvider(Protocol):
    """UI metadata provider capability (H-0026, H-0055)."""

    def get_ui_schema(self) -> dict[str, Any]:
        """Return UI metadata (parameter hints, option sets, etc.)."""
        ...


@runtime_checkable
class BackendMemoryGuard(Protocol):
    """Optional capability: hold training to a memory budget (P-0118).

    Not part of :class:`BackendAdapter`: a backend without it trains with no
    memory check, as before. Callers find it with :func:`memory_guard_of`.

    A backend that has it must keep to the budget it was given in its own
    ``fit`` and ``tune``: refuse, before training, a Fit whose estimate is over
    the budget or that it cannot estimate, by raising
    :class:`~lizystudio.backends.exceptions.TrainingMemoryRefusedError`, and
    train no tuning trial over it.
    """

    @property
    def memory_budget_bytes(self) -> int | None:
        """The budget in bytes; ``None`` when nothing is checked."""
        ...

    def set_memory_budget(self, budget_bytes: int | None) -> None:
        """Take the budget. Called once per process, before any training."""
        ...

    def estimate_fit_memory(
        self, config: dict[str, Any], dataframe: pd.DataFrame
    ) -> FitMemoryEstimate:
        """Estimate a Fit of *config* on *dataframe* without training it."""
        ...


def memory_guard_of(backend: Any) -> BackendMemoryGuard | None:
    """*backend* as a :class:`BackendMemoryGuard`, or ``None`` without it.

    The members are looked up statically, as ``isinstance`` does from Python
    3.12 on; on 3.11 it would also accept an object that answers any name.
    """
    names = ("memory_budget_bytes", "set_memory_budget", "estimate_fit_memory")
    if any(inspect.getattr_static(backend, name, None) is None for name in names):
        return None
    return cast("BackendMemoryGuard", backend)


def memory_budget_of(backend: Any) -> int | None:
    """The budget *backend* applies; ``None`` when it checks nothing."""
    guard = memory_guard_of(backend)
    return None if guard is None else guard.memory_budget_bytes


# --------------------------------------------------------------------------- #
#  Aggregate contract (backwards-compat alias)
# --------------------------------------------------------------------------- #


@runtime_checkable
class BackendAdapter(
    BackendCore,
    BackendEvaluator,
    BackendPlotter,
    BackendCodeExporter,
    BackendUiSchemaProvider,
    Protocol,
):
    """Full-capability backend.

    Inherits every split Protocol so ``adapter: BackendAdapter`` type
    annotations and ``isinstance(x, BackendAdapter)`` checks keep
    working unchanged.  A second backend that only satisfies
    :class:`BackendCore` can still be registered via
    :func:`lizystudio.backends.registry.register_backend`, but callers
    that ask for the aggregate alias will type-error against it — which
    is the intended design.
    """


__all__ = [
    "BackendAdapter",
    "BackendCodeExporter",
    "BackendCore",
    "BackendEvaluator",
    "BackendMemoryGuard",
    "BackendPlotter",
    "BackendUiSchemaProvider",
    "ProgressCallback",
    "memory_budget_of",
    "memory_guard_of",
]
