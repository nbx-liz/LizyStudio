"""Common backend-layer exceptions (H-0068).

Moving these types here lets the service and API layers catch them
without importing from any specific backend package, and lets adapters
signal cancellation / checkpoint-incompatibility through a stable
contract.

Historical locations re-export from this module for backwards
compatibility — identity is preserved so ``except CancelledError``
catches across :mod:`lizystudio.services.training`,
:mod:`lizystudio.services._training_core`, and backend mixins all
match the same class.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar, Literal


class CancelledError(Exception):
    """Raised when a long-running backend operation is cancelled.

    Adapters may raise this directly from a progress-callback bridge to
    short-circuit ``fit`` / ``tune`` when :func:`JobStore.is_cancel_requested`
    returns ``True``.
    """


class PausedError(Exception):
    """Raised when a long-running backend operation observes a pause request.

    Pause is the first non-terminal mid-flight unwind in the Job state
    machine (P-0099 R-1.4 / v3-20).  ``_run_job_core`` catches this in a
    dedicated except-branch that writes ``status="paused"`` and KEEPS
    ownership of ``active_job_id`` so the same job id can be resumed in
    place via the /unpause endpoint — pre-fix the cancel/failure finally
    block would have released the slot, defeating in-place resume.

    Adapters raise this from a progress-callback bridge when
    :meth:`JobStore.is_pause_requested` returns ``True``, mirroring the
    cancel observation point so the subprocess child's fresh JobStore can
    react via the on-disk PAUSE flag.
    """


class CheckpointIncompatibleError(Exception):
    """Raised when a previously-saved checkpoint cannot be loaded.

    Typical reasons:

    - pickle schema version mismatch
    - ML backend version mismatch
    - corrupted / truncated sidecar ``model_meta.json``

    Adapters translate their own pickle / dependency errors into this
    type so the API layer can return a consistent envelope without
    importing backend-specific symbols.

    P-0107 (v3-26c): structured fields ``kind``, ``recovery_hint``, and
    ``suggested_fix`` propagate the backend's classification through to
    the HTTP envelope. ``kind`` should be one of:
    ``"schema_mismatch"`` / ``"lizyml_version_mismatch"`` /
    ``"corrupt_meta"`` / ``"missing_meta"`` (an unpause found no
    sidecar for its study, P-0117 D3) / ``"study_not_resumable"``
    (:class:`StudyNotResumableError`, P-0116 D3) / ``"unknown"`` (the
    last is the safe fallback for legacy call sites and future
    second-backend extensions).
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str = "unknown",
        recovery_hint: str | None = None,
        suggested_fix: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.recovery_hint = recovery_hint
        self.suggested_fix = suggested_fix


class StudyNotResumableError(CheckpointIncompatibleError):
    """Raised when an unpause finds a stored study it cannot continue (P-0116 D3).

    The study's lizyml record is missing (``legacy``: written before lizyml
    0.19), cannot be read (``unreadable``), or contradicts itself
    (``inconsistent``).  ``state`` carries lizyml's study state so a caller
    can tell them apart; the recovery is the same for each, a new Tune.
    """

    def __init__(self, message: str, *, state: str) -> None:
        super().__init__(
            message,
            kind="study_not_resumable",
            recovery_hint="Start a new Tune",
        )
        self.state = state


class ResumeSourceMissingError(FileNotFoundError):
    """A Resume source disappeared before its capture completed."""

    def __init__(self, artifact: Literal["optuna.db", "model_meta.json"]) -> None:
        super().__init__(f"The original job was deleted or its {artifact} is missing.")
        self.artifact = artifact


class CheckpointPreflightError(Exception):
    """Raised when the target directory cannot host a checkpoint.

    Signalled by :meth:`BackendCore.preflight_checkpoint_dir` before
    tuning starts so the caller can fail fast (directory not writable,
    serialization library cannot round-trip, etc.).  The service layer
    translates this to
    :class:`~lizystudio.api.errors.PicklePreflightFailedError` for the
    HTTP envelope.
    """


class IncompatibleFormatVersionError(Exception):
    """Raised when an on-disk JSON artefact carries a ``format_version``
    this runtime does not know how to read (C-9 / H-0081).

    The storage layer tolerates missing ``format_version`` keys by
    treating them as v0 and running the identity migration, so existing
    workspaces keep loading without user action. Unknown versions (e.g.
    a workspace written by a future runtime) surface through this
    exception so the user sees a clear error rather than silently
    corrupted state.
    """


class LegacyFormatProtectionError(Exception):
    """Raised when a write would overwrite a legacy on-disk artefact
    without explicit opt-in (P-0103 v3-25c / R-4.1).

    The storage layer auto-migrates v0 / v1 / ... artefacts to the
    current ``STUDIO_FORMAT_VERSION`` in memory, but historically the
    next ``write_versioned_json`` call would silently bump the on-disk
    version and any future migration that loses fields would silently
    truncate customer data.

    To prevent that class of silent destruction:

    - Reading a legacy file is always permitted (callers can still
      browse historical workspaces).
    - Writing back to a path whose existing file declares
      ``format_version < STUDIO_FORMAT_VERSION`` requires the env var
      ``LIZYSTUDIO_ALLOW_LEGACY_WRITE=1`` to opt in. Otherwise the
      writer raises this exception.

    Recovery: the user can re-run their ``lizystudio`` server with the
    env var set after explicitly backing up the legacy workspace.
    """

    def __init__(self, path: Path | str, detected_version: int) -> None:
        super().__init__(
            f"Refusing to overwrite legacy artefact at {path} "
            f"(format_version={detected_version}). Set "
            "LIZYSTUDIO_ALLOW_LEGACY_WRITE=1 to opt in to upgrading "
            "this file to the current schema."
        )
        self.path = path
        self.detected_version = detected_version


class PlotNotAvailableError(Exception):
    """Raised when a plot type is not in the backend's dispatch table
    (Issue #355).

    The lizyml ``EvaluationMixin`` dispatch is a closed enumeration;
    any request for a plot type the backend does not advertise is a
    client-side mistake (or a frontend that has not yet been told the
    backend's capabilities). The API layer translates this to HTTP
    404 with code ``PLOT_NOT_AVAILABLE``, so the caller can recover
    gracefully without seeing a server-error envelope.

    Pre-fix the backend raised a bare ``ValueError`` here, which the
    API funnelled through ``except Exception: raise BackendError`` and
    emitted as a 500 — that hid every Inference run's SHAP fan-out
    behind a scary console error during the v0.3.0 release rehearsal.
    """

    def __init__(self, plot_type: str, available: list[str]) -> None:
        super().__init__(
            f"Plot type {plot_type!r} is not available (available: {available})"
        )
        self.plot_type = plot_type
        self.available = available


class RefitRequiredError(Exception):
    """Raised when a stored model needs a new Fit before an operation (P-0116 D4).

    Models written by an older backend version can lack what the current
    one needs.  ``kind`` names the case:

    * ``"shap_per_fold_state_missing"``: SHAP needs per-fold pipeline
      states the artifact does not hold;
    * ``"export_param_names"``: the stored ``model.params`` hold names the
      current backend routes elsewhere, listed in ``names``.

    The API layer translates this to HTTP 400 with code ``REFIT_REQUIRED``.
    Each adapter raises it only for its exact symptom; other failures of the
    same operation stay generic backend errors.
    """

    def __init__(
        self,
        message: str,
        *,
        kind: Literal["shap_per_fold_state_missing", "export_param_names"],
        names: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.names = names


class TuningFailedError(Exception):
    """Raised when a tune ends without a usable trial (P-0116 D5, #691).

    lizyml raises ``TUNING_FAILED`` when every trial of a round fails.  The
    adapter re-raises it as this type so the job reports the cause under its
    own code instead of as a generic backend error.  The message is lizyml's
    user message, followed by the first trial error when lizyml reports one
    (lizyml 0.19+).
    """


class SearchSpaceRefusedError(Exception):
    """Raised when the backend refuses the search space before any trial (P-0116 D1).

    lizyml 0.20 judges the space when a tune starts and refuses it with
    ``CONFIG_INVALID`` (a bound off its step grid, two dims for one
    parameter, a dim a training setting or smart parameter owns, a choice
    the task cannot train on).  The adapter re-raises it as this type so the
    job reports the cause under its own code.  ``dims`` names the refused
    dims by catalog key when the backend reported them, and is empty
    otherwise.
    """

    def __init__(self, message: str, *, dims: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.dims = dims


class BackendRefusalError(Exception):
    """A backend refusal the adapter classified, with its reason (P-0117 D2).

    The adapter translates its library's coded errors into a subclass of
    this type through one classification table, so the API and the job
    report a Studio code, the backend's own code, the reason and a remedy
    instead of a generic backend error.

    ``message`` never holds a local path: the adapter builds it from the
    backend's user message only for input refusals, whose messages name the
    data, and from fixed text otherwise.  ``context`` is an allowlisted,
    JSON-safe subset of the backend's structured context.  ``code`` is the
    Studio error code both the API envelope and the job's error carry.
    """

    code: ClassVar[str] = "BACKEND_ERROR"

    def __init__(
        self,
        message: str,
        *,
        backend_code: str,
        reason: str,
        remedy: str,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.backend_code = backend_code
        self.reason = reason
        self.remedy = remedy
        self.context: dict[str, Any] = dict(context or {})


class BackendInputError(BackendRefusalError):
    """The backend refused the user's data (P-0117 D2): HTTP 400."""

    code: ClassVar[str] = "BACKEND_INPUT_REJECTED"


class BackendArtifactError(BackendRefusalError):
    """The backend cannot read a stored model artifact (P-0117 D2): HTTP 409."""

    code: ClassVar[str] = "MODEL_ARTIFACT_INVALID"


class TrainingMemoryRefusedError(BackendRefusalError):
    """A training was stopped before it started, for its memory (P-0118).

    ``reason`` is ``over_budget`` (the estimate is over the budget),
    ``estimate_failed`` (there is no estimate to judge) or, for a tuning round
    the budget cannot be applied to, ``device_not_cpu`` or the backend's own
    reason.  ``message`` names the cause of a failed estimate in the
    backend's or the exception's own words, as one printable line of at most
    300 characters (``error_text``); paths in those words are kept.
    """

    code: ClassVar[str] = "TRAINING_MEMORY_REFUSED"


__all__ = [
    "BackendArtifactError",
    "BackendInputError",
    "BackendRefusalError",
    "CancelledError",
    "CheckpointIncompatibleError",
    "CheckpointPreflightError",
    "IncompatibleFormatVersionError",
    "LegacyFormatProtectionError",
    "PausedError",
    "PlotNotAvailableError",
    "RefitRequiredError",
    "ResumeSourceMissingError",
    "SearchSpaceRefusedError",
    "StudyNotResumableError",
    "TrainingMemoryRefusedError",
    "TuningFailedError",
]
