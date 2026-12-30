"""Workspace volatile state — lives in app.state, injected via Depends."""

from __future__ import annotations

import copy
import dataclasses
import logging
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import pandas as pd
from fastapi import Request
from pydantic import ValidationError

from lizystudio.backends.base import BackendAdapter, config_search_space
from lizystudio.backends.search_space import is_fixed_row
from lizystudio.backends.types import (
    DataRef,
    FitSummary,
    TuningConfig,
    TuningOverrides,
    TuningSummary,
)

_logger = logging.getLogger(__name__)


def _same_json(a: Any, b: Any, *, nan_equal: bool = False) -> bool:
    """Compare JSON values by type and value.

    ``0``, ``0.0`` and ``False`` are distinct.
    ``nan_equal=True`` treats pairs of float NaNs as equal at any depth.
    """
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(
            _same_json(a[key], b[key], nan_equal=nan_equal) for key in a
        )
    if isinstance(a, list):
        return len(a) == len(b) and all(
            _same_json(left, right, nan_equal=nan_equal)
            for left, right in zip(a, b, strict=True)
        )
    if nan_equal and isinstance(a, float) and a != a and b != b:
        return True
    return bool(a == b)


def _tune_intent(overrides: TuningOverrides | None) -> dict[str, Any] | None:
    """What the user set: a field set to ``null`` is there, an unset one is not."""
    return None if overrides is None else overrides.model_dump(exclude_unset=True)


@dataclass
class WorkspaceState:
    """Mutable workspace state (per-process, volatile)."""

    backend: BackendAdapter
    config: dict[str, Any] = field(default_factory=dict)
    data_ref: DataRef | None = None
    dataframe: pd.DataFrame | None = None
    model: Any = None
    # P-0109 PR-4b: sparse Tune intent — the SSOT for the Tune tab.
    # Workspace persists ONLY user-set fields here (catalog defaults are
    # re-derived on demand by ``adapter.compute_effective_tuning``).
    # ``None`` means "never touched"; an empty ``TuningOverrides()``
    # instance means "explicitly cleared to catalog defaults". The two
    # are equivalent for effective computation but the distinction
    # survives across PUTs via Pydantic ``model_fields_set``.
    tuning_overrides: TuningOverrides | None = None
    # Result from the latest fit/tune executed in this session
    workspace_fit_result: FitSummary | None = None
    workspace_tune_result: TuningSummary | None = None
    current_job_id: str | None = None
    # Thread safety for background thread writes
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    # Background job thread tracking (H-0040)
    _job_thread: threading.Thread | None = field(default=None, repr=False)
    # Temp files to clean up on reset
    _temp_files: list[str] = field(default_factory=list, repr=False)
    # P-0114: reset generation. ``reset()`` advances it; a launcher captures
    # it on entry and the post-job writers drop writes from an older one, so
    # a worker launched before a reset cannot restore the state it cleared.
    _epoch: int = field(default=0, repr=False)
    contents_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    _running_refits: int = field(default=0, init=False, repr=False)

    def reset(self) -> None:
        """Clear the contents, leaving the backend and in-flight Re-fits alone.

        The new contents ID invalidates earlier X-Workspace-Contents headers.
        """
        with self._lock:
            self._epoch += 1
            self.contents_id = uuid4().hex
            self.config = {}
            self.tuning_overrides = None
            self.data_ref = None
            self.dataframe = None
            self.model = None
            self.workspace_fit_result = None
            self.workspace_tune_result = None
            self.current_job_id = None
            self._job_thread = None
            # Clean up tracked temp files
            for tmp in self._temp_files:
                Path(tmp).unlink(missing_ok=True)
            self._temp_files.clear()

    def track_temp_file(self, path: str) -> None:
        """Register a temp file for cleanup on reset."""
        with self._lock:
            self._temp_files.append(path)

    def consume_temp_file(self, path: str) -> bool:
        """Delete a previously tracked temp file and drop it from the list.

        Returns ``True`` when *path* was tracked (whether or not the
        unlink succeeded). Inference consumers call this right after a
        single-shot upload so ``/tmp`` does not fill up waiting for
        ``reset()``.
        """
        with self._lock:
            if path not in self._temp_files:
                return False
            self._temp_files.remove(path)
        Path(path).unlink(missing_ok=True)
        return True

    def is_tracked_temp_file(self, path: str) -> bool:
        """Return ``True`` when *path* is a server-staged upload tempfile.

        Used by ``/api/inference/run`` to authorise ``source_type=upload``
        paths without sending them through the user-facing
        ``ALLOWED_FILES_ROOT`` validation: server tempfiles live under
        the OS temp dir (typically ``/tmp``), which is intentionally
        outside the user's home root. Verifying membership in
        ``_temp_files`` (populated only by ``/api/*/upload`` endpoints)
        prevents an attacker from bypassing path validation by
        declaring ``source_type=upload`` with an arbitrary system path.
        """
        with self._lock:
            return path in self._temp_files

    def set_data(self, dataframe: pd.DataFrame, data_ref: DataRef) -> str:
        """Load data and return its new ID for X-Workspace-Contents."""
        with self._lock:
            self.dataframe = dataframe
            self.data_ref = data_ref
            self.contents_id = uuid4().hex
            return self.contents_id

    def set_config(self, config: dict[str, Any]) -> None:
        """Update the current config."""
        with self._lock:
            self.config = config

    def set_tuning_overrides(self, overrides: TuningOverrides | None) -> None:
        """Replace the persisted Tune intent (P-0109 PR-4b).

        Passing ``None`` clears the intent so the next effective
        computation falls back to pure catalog defaults. Threads writing
        the workspace state concurrently are serialised through the same
        lock as :meth:`set_config`.
        """
        with self._lock:
            self.tuning_overrides = overrides

    def set_config_and_overrides(
        self, config: dict[str, Any], overrides: TuningOverrides | None
    ) -> None:
        """Publish the config and its Tune intent as one workspace state."""
        with self._lock:
            self.config = config
            self.tuning_overrides = overrides

    def replace_inputs(
        self,
        config: dict[str, Any],
        overrides: TuningOverrides | None,
        dataframe: pd.DataFrame,
        data_ref: DataRef,
    ) -> WorkspaceState:
        """Publish the config and data together and return their committed view.

        The view carries the new ID for X-Workspace-Contents.
        """
        with self._lock:
            self.config = config
            self.tuning_overrides = overrides
            self.dataframe = dataframe
            self.data_ref = data_ref
            self.contents_id = uuid4().hex
            return copy.copy(self)

    @contextmanager
    def refit_running(self) -> Iterator[None]:
        """Count this Re-fit as running until it exits."""
        with self._lock:
            self._running_refits += 1
        try:
            yield
        finally:
            with self._lock:
                self._running_refits -= 1

    @property
    def has_running_refits(self) -> bool:
        """Whether this workspace view counted any running Re-fits."""
        return self._running_refits > 0

    # --- Launch inputs (P-0129) ---

    def launch_view(self) -> WorkspaceState:
        """This workspace as it is now, for one launch to validate and use.

        A shallow copy: every write replaces a field and changes no object in
        place, so a later write does not reach the copy.
        """
        with self._lock:
            return copy.copy(self)

    def has_inputs_of(self, view: WorkspaceState, *, nan_equal: bool = False) -> bool:
        """True while the config, the Tune settings and the data equal those
        of *view* and no reset ran since.

        Re-fit passes ``nan_equal=True`` to match pairs of float NaNs in the
        config and Tune settings. The default keeps a stored NaN unequal so
        a job start still refuses it (P-0140).
        """
        with self._lock:
            return (
                self._epoch == view._epoch
                and self.data_ref == view.data_ref
                and _same_json(self.config, view.config, nan_equal=nan_equal)
                and _same_json(
                    _tune_intent(self.tuning_overrides),
                    _tune_intent(view.tuning_overrides),
                    nan_equal=nan_equal,
                )
            )

    # --- Background job thread coordination (A-4) ---

    def current_epoch(self) -> int:
        """Return the reset generation (P-0114).

        Launchers call this on entry, before ``_join_previous_thread``, and
        pass the value to :meth:`register_job_thread`,
        :meth:`record_completion` and :meth:`note_current_job`.
        """
        with self._lock:
            return self._epoch

    def _is_stale_locked(self, epoch: int, *, kind: str, job_id: str) -> bool:
        """Return ``True`` (and log) when *epoch* predates the last reset.

        Caller must hold ``self._lock``. Logged at INFO: after a user reset,
        dropping the write is the designed outcome, not a fault.
        """
        if epoch == self._epoch:
            return False
        _logger.info(
            "event='workspace.stale_write_dropped' kind=%s job=%s "
            "launched_epoch=%d current_epoch=%d",
            kind,
            job_id,
            epoch,
            self._epoch,
        )
        return True

    def register_job_thread(
        self, thread: threading.Thread, *, epoch: int, job_id: str
    ) -> bool:
        """Record *thread* as the currently-active background job thread.

        Replaces any previously-registered handle under the workspace
        lock so the reader side (:meth:`previous_job_thread`) never sees
        a torn write when a new job is started while the previous one is
        still winding down. Returns ``False`` without registering when
        the workspace was reset after the launcher captured *epoch*.
        """
        with self._lock:
            if self._is_stale_locked(epoch, kind="register_job_thread", job_id=job_id):
                return False
            self._job_thread = thread
            return True

    def previous_job_thread(self) -> threading.Thread | None:
        """Return the most recently registered background job thread."""
        with self._lock:
            return self._job_thread

    def record_completion(
        self,
        *,
        fit_result: FitSummary | None,
        tune_result: TuningSummary | None,
        job_id: str,
        epoch: int,
    ) -> bool:
        """Atomically update the post-job workspace state.

        Fit / tune / retune launchers write three related fields when a
        job finishes: the fit summary, the tune summary, and the active
        job id. This method writes them together, under the workspace lock;
        ``/workspace/status`` reads them from a view taken under that lock.
        While a job runs the three do not match: the id names that job, and the
        summaries are still the previous job's (P-0127). Returns ``False``
        without writing when the workspace was reset after the launcher
        captured *epoch*.
        """
        with self._lock:
            if self._is_stale_locked(epoch, kind="record_completion", job_id=job_id):
                return False
            self.workspace_fit_result = fit_result
            self.workspace_tune_result = tune_result
            self.current_job_id = job_id
            return True

    def note_current_job(self, job_id: str, *, epoch: int) -> bool:
        """Update only the current job id: at every launch (P-0127), at the
        start of a retune worker and on the early-failure paths. Returns
        ``False`` without writing when the workspace was reset after the
        launcher captured *epoch*."""
        with self._lock:
            if self._is_stale_locked(epoch, kind="note_current_job", job_id=job_id):
                return False
            self.current_job_id = job_id
            return True


def get_workspace(request: Request) -> WorkspaceState:
    """FastAPI dependency — retrieve workspace from app.state."""
    return request.app.state.workspace  # type: ignore[no-any-return]


# --- Service-layer helpers for config operations (Phase 20) ---


def get_config_schema(ws: WorkspaceState) -> dict[str, Any]:
    """Return the backend's config JSON Schema."""
    return ws.backend.get_config_schema().json_schema


def get_default_config(ws: WorkspaceState, task: str, target: str) -> dict[str, Any]:
    """Generate a complete default config via the backend adapter."""
    return ws.backend.get_default_config(task, target)


def validate_config(ws: WorkspaceState, config: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate a config dict against the backend.

    PR-B4 / R-3.4: each error dict now carries ``severity`` and
    ``suggested_fix`` fields in addition to the legacy ``path`` and
    ``message``. Backend Pydantic errors default to
    ``severity="error"`` and ``suggested_fix=None`` because the schema
    has no canned repair text; workspace-aware validators
    (``_workspace_split_errors``) supply both fields directly.

    Normalizes Pydantic v2 error dicts to
    ``{path, message, severity, suggested_fix}`` for the frontend.
    """
    ws = WorkspaceState.launch_view(ws)
    raw_errors = ws.backend.validate_config(config)
    normalized: list[dict[str, Any]] = []
    for err in raw_errors:
        loc = err.get("loc", [])
        path = ".".join(str(p) for p in loc) if loc else err.get("path", "")
        message = err.get("msg", err.get("message", ""))
        if path or message:
            normalized.append(
                {
                    "path": path,
                    "message": message,
                    "severity": "error",
                    "suggested_fix": None,
                }
            )
    # Issue #268: workspace-aware validation. n_splits > n_rows is
    # accepted by Pydantic (no row-count knowledge inside the schema)
    # but explodes ~5s after Fit with sklearn's
    # "Cannot have number of splits greater than the number of samples".
    # Surfacing it here lets the existing "Fix validation errors first"
    # banner block the user before they even click Fit.
    normalized.extend(_workspace_split_errors(ws, config))
    # Issue #394: regression metrics that the loaded target column makes
    # mathematically impossible (MAPE on zero targets, RMSLE on negative
    # targets, R² on a constant target). Returned as severity="warning"
    # so the banner advises but does not block — the user can still fit
    # if they accept that lizyml will skip those metrics mid-fold.
    normalized.extend(_workspace_metric_compatibility_errors(ws, config))
    if not raw_errors:
        _, dropped = extract_overrides_from_legacy_tuning(config.get("tuning"))
        normalized.extend(
            {
                "path": path,
                "message": "LizyStudio does not use this Tune setting.",
                "severity": "warning",
                "suggested_fix": None,
            }
            for path in dropped
        )
    return normalized


# Backend validation rules added after stored jobs may have been created.
# A relaunch (``/retune``, ``/resume``, ``/unpause``) starts a job from a
# stored config that already passed the full gate when its job was created,
# so only these newer rules are re-checked there (P-0116 D5).
_RELAUNCH_RULE_TYPES = frozenset({"regression_stratify"})


def relaunch_rule_errors(
    ws: WorkspaceState, config: dict[str, Any]
) -> list[dict[str, Any]]:
    """Errors a relaunch must refuse: the newer rules only, normalized like
    :func:`validate_config`'s output."""
    return [
        {
            "path": ".".join(str(p) for p in err.get("loc", ())),
            "message": err.get("msg", ""),
            "severity": "error",
            "suggested_fix": None,
        }
        for err in ws.backend.validate_config(config)
        if err.get("type") in _RELAUNCH_RULE_TYPES
    ]


def _fixed_space_rows(ws: WorkspaceState) -> dict[str, dict[str, Any]]:
    if ws.tuning_overrides is None:
        return {}
    return {
        key: row for key, row in ws.tuning_overrides.space.items() if is_fixed_row(row)
    }


def validate_search_space_for_tune(
    ws: WorkspaceState, config: dict[str, Any]
) -> list[dict[str, Any]]:
    """Run-gate check for ``tuning.optuna.space`` (P-0108, Issue #474).

    Called from ``POST /api/workspace/tune`` AFTER
    ``validate_config`` so structurally-broken search spaces are
    rejected with a clear 422 *before* the tune job launches.

    Deliberately NOT folded into ``validate_config``: that function is
    shared by the save gate (``PUT /config``), which must remain
    permissive so users can ``PUT`` work-in-progress configs (inverted
    Range mid-keystroke, log+low=0 while raising Min, etc.) without
    losing their edits. See Issue #474 + PR #473 post-mortem.

    Returns the same ``{path, message, severity, suggested_fix}``
    envelope as ``validate_config`` so the same frontend renderer can
    surface either source. Include Fixed marks for alias collision checks.
    Skip backend validation when the merged space is empty.
    """
    space = {**config_search_space(config), **_fixed_space_rows(ws)}
    if not space:
        return []
    return ws.backend.validate_search_space(space)


def validate_nonempty_search_for_tune(
    ws: WorkspaceState, config: dict[str, Any]
) -> list[dict[str, Any]]:
    """Refuse a Tune when its catalog and overrides leave no searched rows."""
    has_rows = bool(config_search_space(config) or _fixed_space_rows(ws))
    if has_rows and not ws.backend.searched_space(config):
        return [
            {
                "path": "tuning.optuna.space",
                "message": "This config searches no row.",
                "severity": "error",
                "suggested_fix": "Set a row that this config uses to Range or Choice.",
            }
        ]
    return []


def _workspace_split_errors(
    ws: WorkspaceState, config: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return ``{path, message}`` errors for split.n_splits > n_rows.

    Returns an empty list when the workspace has no data loaded yet, or
    when the config is malformed in ways the Pydantic layer already
    flagged (defensive to avoid raising AttributeError on top of an
    unrelated validation failure).
    """
    data_ref = ws.data_ref
    if data_ref is None:
        return []
    n_rows = data_ref.shape[0]
    split = config.get("split") if isinstance(config, dict) else None
    if not isinstance(split, dict):
        return []
    n_splits_raw = split.get("n_splits")
    if not isinstance(n_splits_raw, int) or isinstance(n_splits_raw, bool):
        return []
    if n_splits_raw <= n_rows:
        return []
    return [
        {
            "path": "split.n_splits",
            "message": (
                f"n_splits={n_splits_raw} is greater than the number of "
                f"samples in the loaded dataset (n_rows={n_rows}). "
                f"Reduce Folds to at most {n_rows}."
            ),
            "severity": "error",
            "suggested_fix": (f"Set Folds (split.n_splits) to {n_rows} or fewer."),
        }
    ]


def _metric_entry_name(metric: Any) -> str | None:
    """Return the metric name from a MetricEntry (str or {name: params}).

    Mirrors the frontend's ``metricEntryName`` helper: a metric is either
    a plain string ``"auc"`` or a single-key dict ``{"precision_at_k":
    {"k": 20}}``. Anything else (None, multi-key dict, non-string key)
    returns None so callers can defensively skip malformed entries
    without raising.
    """
    if isinstance(metric, str):
        return metric
    if isinstance(metric, dict) and len(metric) == 1:
        key = next(iter(metric.keys()))
        if isinstance(key, str):
            return key
    return None


def _workspace_metric_compatibility_errors(
    ws: WorkspaceState, config: dict[str, Any]
) -> list[dict[str, Any]]:
    """Issue #394 / #403 (P-0106): warn before Fit when a configured metric
    is incompatible with the loaded dataset's target column.

    A thin envelope: it extracts the generic inputs from *config* and the
    loaded dataframe (task, target column, the parsed set of metric names),
    delegates the "which of these metrics has a target precondition" decision
    to the backend (``ws.backend.get_incompatible_metrics`` — the watchlist
    and ``suggested_fix`` prose are owned there, not here, so a second backend
    declares its own vocabulary), and wraps each returned advisory in the
    ``severity="warning"`` envelope. ``warning`` (not ``error``) so the banner
    advises but does not gate Fit — the underlying fit path may skip the metric
    or surface a clearer mid-fold error, but no data is destroyed by trying.

    Short-circuits to an empty list when no data is loaded, when the target
    column is missing, or when ``evaluation.metrics`` is empty / unparsable.
    Defensive on every layer because ``validate_config`` runs against
    arbitrary user input that the schema layer may also have rejected.
    """
    if ws.dataframe is None or not isinstance(config, dict):
        return []
    data = config.get("data")
    if not isinstance(data, dict):
        return []
    target = data.get("target")
    if not isinstance(target, str) or target not in ws.dataframe.columns:
        return []
    evaluation = config.get("evaluation")
    metrics = evaluation.get("metrics") if isinstance(evaluation, dict) else None
    if not isinstance(metrics, list) or not metrics:
        return []
    metric_names = {
        name for entry in metrics if (name := _metric_entry_name(entry)) is not None
    }
    if not metric_names:
        return []

    task = config.get("task")
    incompatible = ws.backend.get_incompatible_metrics(
        task if isinstance(task, str) else "",
        ws.dataframe[target],
        metric_names,
    )
    return [
        {
            "path": "evaluation.metrics",
            "message": entry.message,
            "severity": "warning",
            "suggested_fix": entry.suggested_fix,
        }
        for entry in incompatible
    ]


def load_config_from_file(
    ws: WorkspaceState, content: bytes, filename: str
) -> dict[str, Any]:
    """Parse an uploaded config file via the backend."""
    return ws.backend.load_config_from_file(content, filename)


def get_backend_name(ws: WorkspaceState) -> str:
    """Return the backend adapter name."""
    return ws.backend.info.name


# --- Config patch operations (H-0037) ---


# Allows letters, digits, underscores (single _ OK, __ rejected separately).
_PATH_RE = re.compile(r"^[a-zA-Z_]\w*(\.[a-zA-Z_]\w*)*$")
_ALLOWED_OPS = frozenset({"set", "unset", "merge"})


def apply_config_patch(
    config: dict[str, Any],
    ops: list[dict[str, Any]],
) -> dict[str, Any]:
    """Apply patch operations to a config dict and return a new copy.

    Each op is ``{"op": "set"|"unset"|"merge", ...}``.
    ``merge`` performs a **shallow** (1-level) merge.
    Raises ``ValueError`` on invalid path or op.
    """
    result = copy.deepcopy(config)
    for op_dict in ops:
        if not isinstance(op_dict, dict):
            msg = "Each op must be a dict"
            raise ValueError(msg)
        op = op_dict.get("op", "")
        path = op_dict.get("path", "")
        value = op_dict.get("value")

        if not isinstance(op, str) or op not in _ALLOWED_OPS:
            msg = f"Unsupported op: {op!r}. Allowed: {sorted(_ALLOWED_OPS)}"
            raise ValueError(msg)
        if not isinstance(path, str) or not _PATH_RE.match(path):
            msg = f"Invalid path: {path!r}"
            raise ValueError(msg)
        if "__" in path:
            msg = f"Path contains dunder: {path!r}"
            raise ValueError(msg)

        parts = path.split(".")
        _apply_single_op(result, parts, op, value)
    return result


def _apply_single_op(
    target: dict[str, Any],
    parts: list[str],
    op: str,
    value: Any,
) -> None:
    """Apply a single patch op at the given path."""
    # Navigate to parent
    current = target
    for part in parts[:-1]:
        if part not in current or not isinstance(current[part], dict):
            if op == "unset":
                return
            current[part] = {}
        current = current[part]

    key = parts[-1]
    if op == "set":
        current[key] = value
    elif op == "unset":
        current.pop(key, None)
    elif op == "merge":
        if not isinstance(value, dict):
            msg = f"merge value must be a dict, got {type(value).__name__}"
            raise ValueError(msg)
        existing = current.get(key, {})
        if not isinstance(existing, dict):
            existing = {}
        current[key] = {**existing, **value}


# --- Tune intent/effective split (P-0109 PR-4a) ------------------------------
#
# These helpers project the legacy ``config["tuning"]`` shape onto the
# P-0109 ``TuningOverrides`` type (and back) so the Tune-tab snapshot
# endpoint can answer ``GET /config/tuning-snapshot`` without owning the
# storage rename — that's PR-4b's job. The helpers keep the workspace
# in-memory storage unchanged (still ``ws.config["tuning"]`` in the
# legacy nested shape) while the API surface starts speaking the new
# two-layer (overrides + effective) language to the frontend.


def extract_overrides_from_legacy_tuning(
    tuning: Any,
) -> tuple[TuningOverrides, list[str]]:
    """Extract supported Tune fields and name every discarded setting.

    Empty containers clear the associated intent without a warning.
    Validate fields independently so an invalid value cannot discard a
    neighbouring valid setting.
    """
    dropped: list[str] = []
    data: dict[str, Any] = {}

    def keep(field: str, value: Any, path: str) -> None:
        try:
            validated = TuningOverrides.model_validate({field: value})
        except ValidationError:
            dropped.append(path)
        else:
            data[field] = getattr(validated, field)

    if not isinstance(tuning, dict):
        if tuning is not None:
            dropped.append("tuning")
        return TuningOverrides(), dropped

    for key in tuning:
        if key not in ("optuna", "evaluation", "re_tune"):
            dropped.append(f"tuning.{key}")
    optuna = tuning.get("optuna")
    if isinstance(optuna, dict):
        for key in optuna:
            if key not in ("params", "space"):
                dropped.append(f"tuning.optuna.{key}")
        params = optuna.get("params")
        if isinstance(params, dict):
            for key, value in params.items():
                path = f"tuning.optuna.params.{key}"
                if key in ("n_trials", "timeout", "direction"):
                    keep(key, value, path)
                else:
                    dropped.append(path)
        elif params is not None:
            dropped.append("tuning.optuna.params")
        space = optuna.get("space")
        if isinstance(space, dict):
            rows: dict[str, dict[str, Any]] = {}
            for key, value in space.items():
                if not isinstance(value, dict):
                    dropped.append(f"tuning.optuna.space.{key}")
                    continue
                try:
                    validated = TuningOverrides.model_validate({"space": {key: value}})
                except ValidationError:
                    dropped.append(f"tuning.optuna.space.{key}")
                else:
                    rows.update(validated.space)
            if rows:
                data["space"] = rows
        elif space is not None:
            dropped.append("tuning.optuna.space")
    elif optuna is not None:
        dropped.append("tuning.optuna")
    evaluation = tuning.get("evaluation")
    if isinstance(evaluation, dict):
        for key in evaluation:
            if key != "metrics":
                dropped.append(f"tuning.evaluation.{key}")
        metrics = evaluation.get("metrics")
        if isinstance(metrics, list):
            keep("evaluation_metrics", metrics, "tuning.evaluation.metrics")
        elif metrics is not None:
            dropped.append("tuning.evaluation.metrics")
    elif evaluation is not None:
        dropped.append("tuning.evaluation")
    re_tune = tuning.get("re_tune")
    if re_tune is not None and not isinstance(re_tune, dict):
        dropped.append("tuning.re_tune")
    return TuningOverrides.model_validate(data), dropped


def materialize_overrides_into_legacy_tuning(
    effective: TuningConfig,
    *,
    current_tuning: Any = None,
    explicit_direction: Literal["maximize", "minimize"] | None = None,
) -> dict[str, Any]:
    """Materialize a :class:`TuningConfig` back into the legacy nested shape.

    Produces a fresh dict suitable for assignment to
    ``config["tuning"]``. ``current_tuning`` (the previous legacy block,
    if any) is mined for non-Tune-overrides keys —
    ``optuna.params``-keys outside the four canonical ones,
    ``model_params``, and ``training`` — so a user's
    LizyML-only overrides survive a Tune-tab edit.

    The four canonical ``optuna.params`` keys are
    ``n_trials`` / ``timeout`` / ``direction`` plus any extras the user
    had set (e.g. ``study_name``). Re-tune state
    (``tuning.re_tune``) is also preserved.

    ``direction`` is written only when *explicit_direction* is given, the
    user's own choice (P-0116 D5).  ``effective.direction`` is derived from
    the first metric, and lizyml derives it the same way, so it is not
    sent; an inherited ``direction`` in *current_tuning* is dropped too.
    """
    existing: dict[str, Any] = (
        copy.deepcopy(current_tuning) if isinstance(current_tuning, dict) else {}
    )
    raw_optuna = existing.get("optuna")
    existing_optuna: dict[str, Any] = raw_optuna if isinstance(raw_optuna, dict) else {}
    raw_params = existing_optuna.get("params")
    existing_params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

    materialized_params: dict[str, Any] = dict(existing_params)
    materialized_params["n_trials"] = effective.n_trials
    materialized_params["timeout"] = effective.timeout
    if explicit_direction is not None:
        materialized_params["direction"] = explicit_direction
    else:
        materialized_params.pop("direction", None)

    out: dict[str, Any] = dict(existing)
    out["optuna"] = {
        **existing_optuna,
        "params": materialized_params,
        "space": dict(effective.space),
    }
    if effective.evaluation_metrics:
        out["evaluation"] = {"metrics": list(effective.evaluation_metrics)}
    elif "evaluation" in out:
        # Preserve a user-cleared metric list as ``[]`` so PUT semantics
        # round-trip — the alternative would silently re-seed defaults
        # the user just deleted.
        out["evaluation"] = {"metrics": []}
    return out


def _current_overrides(ws: WorkspaceState) -> TuningOverrides:
    """Return ``ws.tuning_overrides`` defaulted to an empty intent.

    Hides the ``None`` sentinel from callers that only need to compute
    an effective config — they treat "never touched" and "explicit
    empty" the same way. The distinction still surfaces via
    :attr:`TuningOverrides.model_fields_set` for callers that need it.
    """
    return ws.tuning_overrides if ws.tuning_overrides is not None else TuningOverrides()


def _current_task(ws: WorkspaceState) -> str:
    return str(ws.config.get("task", "")) if isinstance(ws.config, dict) else ""


def get_tuning_snapshot(ws: WorkspaceState) -> dict[str, Any]:
    """Build the response payload for ``GET /config/tuning-snapshot``.

    Returns ``{"tuning_effective", "tuning_defaults", "tuning_overrides"}``
    where each side is a plain dict the frontend consumes via the
    openapi-typescript surface. PR-4b makes ``ws.tuning_overrides`` the
    sole source of Tune intent — the snapshot endpoint reads it
    directly instead of extracting from legacy ``ws.config["tuning"]``.

    PR-6c adds ``tuning_overrides`` to the payload so the frontend can
    compute a future write body without round-tripping through the
    legacy ``GET/PUT /config`` shim. ``user_set_paths`` on the effective
    config records which settings came from stored overrides.
    """
    view = ws.launch_view()
    task = _current_task(view)
    overrides = _current_overrides(view)
    effective = view.backend.compute_effective_tuning(task, overrides)
    defaults = view.backend.get_tuning_defaults(task)
    return {
        "tuning_effective": effective.model_dump(mode="json"),
        "tuning_defaults": dataclasses.asdict(defaults),
        "tuning_overrides": overrides.model_dump(mode="json"),
    }


def update_tuning_overrides(
    ws: WorkspaceState,
    overrides: TuningOverrides,
) -> dict[str, Any]:
    """Persist *overrides* as the sole Tune intent (P-0109 PR-4b).

    Replaces ``ws.tuning_overrides`` outright (no merge with prior
    intent — the body is the full sparse intent). Echoes the resulting
    effective config so the caller can refresh its local state in a
    single round-trip.

    PR-4b removes the PR-4a write-back into ``ws.config["tuning"]`` —
    the legacy nested form is no longer the storage. ``workspace_tune``
    materializes the effective config into ``job.config["tuning"]`` at
    job-start time (INV-T6), and ``GET /config`` synthesizes the same
    block for legacy callers via :func:`get_legacy_config_view`.

    INV-T2 (P-0109): catalog evolution automatically propagates because
    catalog-only space keys are not stored — they're re-derived from
    ``adapter.get_tuning_defaults`` on every effective computation.
    """
    task = _current_task(ws)
    ws.set_tuning_overrides(overrides)
    effective = ws.backend.compute_effective_tuning(task, overrides)
    return {"tuning_effective": effective.model_dump(mode="json")}


def get_legacy_config_view(ws: WorkspaceState) -> dict[str, Any]:
    """Project ``ws.config`` + ``ws.tuning_overrides`` into the legacy shape.

    PR-4b stores ``tuning_overrides`` as a first-class workspace field;
    legacy callers (``GET /config`` consumers, YAML download, the
    pre-PR-5 frontend that still reads ``config.tuning``) keep seeing a
    ``config["tuning"]`` block synthesised here on demand.

    Sparse-emit invariant: the synthesised ``tuning`` block contains
    ONLY the fields the user explicitly set in
    ``ws.tuning_overrides`` (tracked via Pydantic ``model_fields_set``).
    This preserves the pre-PR-4b semantic that ``GET /config`` returns
    "what was PUT" — the legacy frontend treats absent fields as
    "user has not touched" and falls back to local UI defaults
    (e.g. N Trials SegmentedControl default = 50). The fully-materialised
    effective view (with all catalog defaults filled in) lives at
    ``GET /config/tuning-snapshot``, which PR-5 frontend consumes.

    INV-T6 (job-time freeze) is unaffected: ``materialize_tuning_for_job``
    *always* emits the complete effective into ``job.config["tuning"]``
    so tune jobs run with full optuna params + space regardless of
    sparseness here.
    """
    return legacy_config_from_view(ws.launch_view())


def legacy_config_from_view(view: WorkspaceState) -> dict[str, Any]:
    """Build the sparse stored view from an already captured state."""
    if not isinstance(view.config, dict):
        return {}
    overrides = _current_overrides(view)
    fields_set = overrides.model_fields_set
    out = {k: v for k, v in view.config.items() if k != "tuning"}
    optuna_params: dict[str, Any] = {}
    if "n_trials" in fields_set:
        optuna_params["n_trials"] = overrides.n_trials
    if "timeout" in fields_set:
        optuna_params["timeout"] = overrides.timeout
    if "direction" in fields_set:
        optuna_params["direction"] = overrides.direction
    optuna: dict[str, Any] = {}
    if optuna_params:
        optuna["params"] = optuna_params
    if overrides.space:
        optuna["space"] = {k: dict(v) for k, v in overrides.space.items()}
    tuning: dict[str, Any] = {}
    if optuna:
        tuning["optuna"] = optuna
    if "evaluation_metrics" in fields_set and overrides.evaluation_metrics is not None:
        tuning["evaluation"] = {"metrics": list(overrides.evaluation_metrics)}
    re_tune = _stored_re_tune(view.config)
    if re_tune is not None:
        tuning["re_tune"] = re_tune
    if tuning:
        out["tuning"] = tuning
    return copy.deepcopy(out)


def _stored_re_tune(config: dict[str, Any]) -> dict[str, Any] | None:
    """Return ``config["tuning"]["re_tune"]`` when it is a dict, else ``None``."""
    tuning = config.get("tuning")
    if not isinstance(tuning, dict):
        return None
    re_tune = tuning.get("re_tune")
    return re_tune if isinstance(re_tune, dict) else None


def absorb_legacy_tuning(
    ws: WorkspaceState, config: dict[str, Any]
) -> tuple[dict[str, Any], TuningOverrides | None]:
    """Extract ``config["tuning"]`` into ``ws.tuning_overrides`` (P-0109 PR-4b).

    Compat shim for legacy PUT /config payloads. The pre-PR-5 frontend
    still sends the materialized ``tuning`` block alongside the rest of
    the config; this helper diverts that block into the sparse intent
    store and returns the config WITHOUT the ``tuning`` key so the
    storage rename stays consistent. PUT /config flows that omit
    ``tuning`` leave ``ws.tuning_overrides`` unchanged.

    Issue #734: ``tuning.re_tune`` has no ``TuningOverrides`` field, so it
    stays in the returned config as ``{"tuning": {"re_tune": ...}}`` when it
    is a dict. ``materialize_tuning_for_job`` carries it into the job config
    and :func:`get_legacy_config_view` shows it. A ``tuning`` block without
    a dict ``re_tune`` (``null`` when the user switched Re-tune off) clears
    it; a body with no ``tuning`` key keeps the stored one, as it keeps
    the overrides. Only ``re_tune`` is kept: other non-overrides keys would be mined
    by ``materialize_overrides_into_legacy_tuning`` and resurrected.

    Returns the config and overrides to publish together without writing state.
    """
    if not isinstance(config, dict):
        return {}, ws.tuning_overrides
    if "tuning" not in config:
        # Like the overrides, a stored ``re_tune`` survives a body that
        # does not mention ``tuning`` at all.
        kept = dict(config)
        stored = _stored_re_tune(ws.config) if isinstance(ws.config, dict) else None
        if stored is not None:
            kept["tuning"] = {"re_tune": copy.deepcopy(stored)}
        return kept, ws.tuning_overrides
    tuning = config["tuning"]
    task = config.get("task")
    extracted, _ = extract_overrides_from_legacy_tuning(tuning)
    overrides = _drop_derived_direction(ws, str(task or ""), extracted)
    # Always store the absorbed overrides — even an empty intent is a
    # meaningful "user cleared tune state" signal. ``None`` is reserved
    # for "never touched" (post-reset, fresh workspace).
    stripped = {k: v for k, v in config.items() if k != "tuning"}
    re_tune = _stored_re_tune(config)
    if re_tune is not None:
        stripped["tuning"] = {"re_tune": copy.deepcopy(re_tune)}
    return stripped, overrides


def _drop_derived_direction(
    ws: WorkspaceState, task: str, overrides: TuningOverrides
) -> TuningOverrides:
    """Drop an absorbed ``direction`` that only repeats the metric's (P-0116 D5).

    The Tune tab writes the metric-derived direction into the legacy
    ``tuning`` block on every metric change, so it is not a user choice;
    kept as an override it would be sent to lizyml as one.  A direction that
    disagrees with the metric is kept, so lizyml refuses it (H-0099) rather
    than Studio dropping it silently (DC1).
    """
    if overrides.direction is None:
        return overrides
    current = ws.tuning_overrides
    if (
        current is not None
        and "direction" in current.model_fields_set
        and current.direction == overrides.direction
    ):
        return overrides
    without = TuningOverrides.model_validate(
        {
            name: getattr(overrides, name)
            for name in overrides.model_fields_set
            if name != "direction"
        }
    )
    derived = ws.backend.compute_effective_tuning(task, without).direction
    return without if derived == overrides.direction else overrides


def materialize_tuning_for_job(ws: WorkspaceState) -> dict[str, Any]:
    """Build the per-job config snapshot with the effective ``tuning`` block.

    Implements INV-T6 (P-0109 PR-4b): the job's persisted config must
    remain stable even as the catalog evolves. The effective Tune
    config is computed once here — from
    :attr:`WorkspaceState.tuning_overrides` if the user touched any
    Tune state, or from an empty :class:`TuningOverrides` (which the
    adapter resolves to pure catalog defaults) otherwise — and frozen
    into the returned dict.

    Unlike :func:`get_legacy_config_view`, this helper *always*
    materializes a ``tuning`` block: every tune job needs concrete
    Optuna params + direction + space at run time, regardless of
    whether the user ever opened the Tune tab. The caller hands the
    result to ``job_store.create_and_claim_active`` so ``job.config``
    carries the snapshot for the lifetime of the job (and on disk via
    ``meta.json``).
    """
    if not isinstance(ws.config, dict):
        return {}
    overrides = _current_overrides(ws)
    effective = ws.backend.compute_effective_tuning(_current_task(ws), overrides)
    out = dict(ws.config)
    out["tuning"] = materialize_overrides_into_legacy_tuning(
        effective,
        current_tuning=ws.config.get("tuning"),
        explicit_direction=overrides.direction,
    )
    return out
