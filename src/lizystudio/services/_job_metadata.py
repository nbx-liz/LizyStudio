"""Job metadata persistence — pure on-disk CRUD for the job index (#451).

Extracted from ``services/jobs.py`` so the latter can become a thin
orchestrator over focused collaborators (``JobMetadataStore``,
``ActiveJobSlot``, ``JobControlFlags``, ``JobLineage``).

This module owns:

- the :data:`Job` dataclass (persistent job metadata),
- the BLUEPRINT §3.4.4 on-disk layout (:data:`ARTIFACT_FILENAMES` +
  :func:`artifact_path`) and the cancel/pause IPC flag filenames,
- :class:`JobMetadataStore` — create / get / list / update + the
  versioned-JSON round-trip (C-9 / H-0081) for ``meta.json`` /
  ``fit_result.json`` / ``tune_result.json``.

It has **no** knowledge of concurrency (the active slot), cancel/pause
flags, or lineage — those concerns live in their own collaborators that
:class:`~lizystudio.services.jobs.JobStore` wires together.
"""

from __future__ import annotations

import builtins
import logging
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from lizystudio.backends.types import DataRef, FitSummary, TuningSummary
from lizystudio.security import validate_path_within
from lizystudio.services._id_ledger import (
    MAX_ID_DRAWS,
    IdCandidatesExhaustedError,
    IdLedger,
)
from lizystudio.storage.versions import read_versioned_json, write_versioned_json

_logger = logging.getLogger(__name__)


# Issue #152: filename of the on-disk cancel flag. In subprocess mode
# the child constructs a fresh JobStore whose in-memory
# ``_cancel_requested`` set is disjoint from the parent's. The flag
# file is the IPC channel that lets the child observe the parent's
# ``request_cancel`` between trials, so cooperative cancel (H-0011)
# actually fires before the SIGTERM escalation.
CANCEL_FLAG_FILENAME = "CANCEL"

# P-0099 v3-20c: on-disk pause flag mirrors the cancel-flag IPC pattern
# so the subprocess child's fresh JobStore observes pause requests at
# the cancel-aware callback boundary even though its in-memory
# ``_pause_requested`` set is disjoint from the parent's.
PAUSE_FLAG_FILENAME = "PAUSE"


# A-10: BLUEPRINT §3.4.4 on-disk layout for a single job. Centralising
# this map is the core of the path-layout SSOT — every artifact filename
# lives here, and every caller goes through ``JobStore.path_for`` (or
# the module-level :func:`artifact_path` helper, used by call sites
# that have a ``jobs_dir`` but no ``JobStore`` instance).
ArtifactKind = Literal[
    "meta",
    "fit_result",
    "tune_result",
    "model",
    "log",
    "tuning_plot",
    "cancel_flag",
    "pause_flag",
    "outcome",
]

ARTIFACT_FILENAMES: dict[ArtifactKind, str] = {
    "meta": "meta.json",
    "fit_result": "fit_result.json",
    "tune_result": "tune_result.json",
    "model": "model",  # directory (see load/save in adapters)
    "log": "execution.log",
    "tuning_plot": "tuning_plot.json",
    "cancel_flag": CANCEL_FLAG_FILENAME,
    "pause_flag": PAUSE_FLAG_FILENAME,
    # P-0119 PR-B: the subprocess child's outcome, read by the parent.
    "outcome": "outcome.json",
}


def artifact_path(jobs_dir: Path, job_id: str, kind: ArtifactKind) -> Path:
    """Resolve ``{jobs_dir}/{job_id}/<artifact>`` without a ``JobStore``.

    ``JobStore.path_for`` is the preferred entry point (it also applies
    path-traversal guards). This helper exists for call sites — e.g.
    :mod:`lizystudio.services.job_results` — that hold a ``Job`` and can
    derive ``jobs_dir`` from ``Job.model_path`` but do not own the
    ``JobStore`` instance. Callers are responsible for validating
    ``job_id`` when it is user-controlled.
    """
    return jobs_dir / job_id / ARTIFACT_FILENAMES[kind]


def write_job_json(path: Path, data: dict[str, Any]) -> None:
    """Write a Studio-owned JSON artefact with ``format_version`` embedded.

    Routes through :func:`lizystudio.storage.versions.write_versioned_json`
    (C-9 / H-0081) so every persisted file declares its schema version.
    ``data`` must already be a dict — fit/tune results and job meta all
    derive from ``asdict(...)`` so this is satisfied at the one call site
    that serialises a dataclass directly.
    """
    write_versioned_json(path, data)


def read_job_json(path: Path) -> dict[str, Any]:
    """Load a versioned JSON artefact and run migrations if needed.

    Returns the migrated domain payload with the ``format_version``
    sentinel stripped, so callers consume the same shape regardless of
    whether the file was written by a pre-C-9 or post-C-9 runtime
    (missing key is treated as v0 per H-0081).
    """
    _, payload = read_versioned_json(path)
    return payload


def _read_warnings(meta: dict[str, Any], job_id: str) -> list[str]:
    """The job's warnings from *meta* (P-0117 D4).

    Absent (a job written before the field) is ``[]``. A value that is not
    a list of strings is corruption of a Studio-written file: it is logged
    and read as ``[]`` rather than failing the load, so the job stays
    listable and its other data usable.
    """
    raw = meta.get("warnings", [])
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return list(raw)
    _logger.warning(
        "Job %s has malformed warnings in meta.json (%s); reading them as []",
        job_id,
        type(raw).__name__,
    )
    return []


JobStatus = Literal["pending", "running", "completed", "failed", "cancelled", "paused"]


@dataclass(frozen=True)
class JobHeader:
    parent: str | None
    status: str


# The type of every value in ``meta.json`` except ``data_ref`` and ``warnings``,
# which have their own readers.
_TEXT_FIELDS = ("status", "backend_name", "job_type", "created_at")
_OPTIONAL_TEXT_FIELDS = ("completed_at", "model_path", "error", "parent_job_id")


def _check_row(meta: dict[str, Any], job_id: str) -> None:
    """Raise ``ValueError`` when a value of *job_id*'s row has a wrong type, or
    the row names another job (P-0129).

    The lifecycle compares, sorts and writes by these values, so a wrong one
    must fail here, where the readers expect a damaged row.
    """
    wrong = [k for k in _TEXT_FIELDS if not isinstance(meta[k], str)]
    wrong += [
        k for k in _OPTIONAL_TEXT_FIELDS if not isinstance(meta.get(k), str | None)
    ]
    if not isinstance(meta["config"], dict):
        wrong.append("config")
    if meta["job_id"] != job_id:
        wrong.append("job_id")
    if wrong:
        msg = f"Damaged metadata of job {job_id}: {', '.join(wrong)}"
        raise ValueError(msg)


@dataclass
class Job:
    """Persistent job metadata."""

    job_id: str
    # P-0099 v3-20a: ``paused`` is a non-terminal state introduced for
    # R-1.4 (Tune long-run resumability, Issue #360). The state machine
    # contract (legal transitions, slot ownership, terminal vs non-
    # terminal classification) is declared in
    # ``tests/regression/test_inv_state_machine.py``; runtime assertion
    # of illegal transitions lives in the P-0119 lifecycle primitive's one
    # status writer (``JobLifecycle._write_status_locked``).
    status: JobStatus
    backend_name: str
    config: dict[str, Any]
    data_ref: DataRef
    job_type: Literal["fit", "tune"]
    created_at: str  # ISO-8601
    completed_at: str | None = None
    fit_result: FitSummary | None = None
    tune_result: TuningSummary | None = None
    model_path: str | None = None
    error: str | None = None
    # H-0062: job lineage for Re-tune / Resume child jobs. Optional so
    # existing jobs on disk (written before Phase B) continue to load.
    parent_job_id: str | None = None
    # P-0117 D4: distinct backend warnings raised while the job ran
    # (message text only; see ``services/_job_warnings.py``). Additive:
    # a ``meta.json`` written before the field loads with ``[]``.
    warnings: list[str] = field(default_factory=list)


class JobMetadataStore:
    """Disk-backed CRUD for job metadata (BLUEPRINT §3.4.2 / §3.4.4).

    Owns the read/write path and the ID ledger for ``jobs_dir``.
    """

    def __init__(self, jobs_dir: Path) -> None:
        self.jobs_dir = jobs_dir
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._ids = IdLedger(jobs_dir)

    def import_existing_ids(self) -> None:
        """Record IDs left by older versions of the store."""
        self._ids.import_existing()

    # --- Path resolution (A-10) ---

    def job_dir(self, job_id: str) -> Path:
        """Resolve the job directory with a path-traversal guard.

        Callers should prefer :meth:`path_for` for named artifacts and
        reserve :meth:`job_dir` for cases that need the directory itself
        (e.g. the checkpoint base dir for subprocess runners).
        """
        candidate = (self.jobs_dir / job_id).resolve()
        validate_path_within(candidate, self.jobs_dir)
        return candidate

    def path_for(self, job_id: str, kind: ArtifactKind) -> Path:
        """Resolve the on-disk path of a named job artifact.

        Backed by the module-level :data:`ARTIFACT_FILENAMES` map so the
        layout stays a single source of truth. The returned path is
        already guarded against traversal via :meth:`job_dir`.
        """
        return self.job_dir(job_id) / ARTIFACT_FILENAMES[kind]

    # --- CRUD ---

    def create(
        self,
        *,
        backend_name: str,
        config: dict[str, Any],
        data_ref: DataRef,
        job_type: Literal["fit", "tune"],
        parent_job_id: str | None = None,
    ) -> Job:
        """Create a new pending job and persist its metadata.

        When *parent_job_id* is provided the new job is recorded as a
        child in the lineage graph (H-0062).
        """
        self.import_existing_ids()
        for _ in range(MAX_ID_DRAWS):
            job_id = f"job_{uuid4().hex[:8]}"
            if not self._ids.claim(job_id):
                continue
            directory = self.jobs_dir.resolve() / job_id
            try:
                directory.mkdir()
            except FileExistsError:
                continue
            break
        else:
            raise IdCandidatesExhaustedError(
                f"All {MAX_ID_DRAWS} job ID candidates were already in use"
            )

        job = Job(
            job_id=job_id,
            status="pending",
            backend_name=backend_name,
            config=config,
            data_ref=data_ref,
            job_type=job_type,
            created_at=datetime.now(UTC).isoformat(),
            parent_job_id=parent_job_id,
        )
        self.save_meta(job)
        return job

    def read_header(self, job_id: str) -> JobHeader:
        """Read the fields used by lifecycle ancestry and Delete admission."""
        row = read_job_json(self.path_for(job_id, "meta"))
        parent = row.get("parent_job_id")
        status = row["status"]
        if (
            row["job_id"] != job_id
            or not isinstance(parent, str | None)
            or not isinstance(status, str)
        ):
            raise ValueError(f"Damaged header of job {job_id}")
        return JobHeader(parent, status)

    def get(self, job_id: str) -> Job | None:
        """Load a job by ID, returning ``None`` if its row disappears."""
        meta_path = self.path_for(job_id, "meta")
        if not meta_path.exists():
            return None
        try:
            return self.load_job(job_id)
        except FileNotFoundError:
            # A missing sidecar can also mean a damaged row. Only a missing
            # meta file confirms a delete.
            try:
                meta_path.stat()
            except FileNotFoundError:
                return None
            except OSError:
                pass
            raise

    def read_row(self, job_id: str) -> Job | None:
        """Read only the job row, treating an unreadable row as absent."""
        if job_id in ("", ".", "..") or Path(job_id).name != job_id:
            return None
        try:
            job_id.encode("utf-8")
        except UnicodeEncodeError:
            return None
        try:
            job = self.load_meta_job(job_id)
            ref = job.data_ref
            if (
                ref.source_type not in ("path", "upload")
                or not isinstance(ref.path, str)
                or not isinstance(ref.filename, str)
                or not isinstance(ref.fingerprint, str)
                or len(ref.shape) != 2
                or any(type(size) is not int for size in ref.shape)
            ):
                raise ValueError(f"Damaged data_ref of job {job_id}")
        except FileNotFoundError:
            return None
        except Exception:  # noqa: BLE001
            _logger.warning("Could not read job row %r", job_id, exc_info=True)
            return None
        return job

    def read_best_params(self, job_id: str) -> dict[str, Any] | None:
        """Read the best values without deserialising the full Tune result."""
        try:
            result = read_job_json(self.path_for(job_id, "tune_result"))
        except Exception:  # noqa: BLE001
            _logger.warning(
                "Could not read Tune result for job %r", job_id, exc_info=True
            )
            return None
        best_params = result.get("best_params")
        if not isinstance(best_params, dict):
            _logger.warning("No best_params object in Tune result for job %r", job_id)
            return None
        return best_params

    def list(
        self,
        *,
        status: str | None = None,
        sort: str = "created_at",
    ) -> builtins.list[Job]:
        """List all jobs, optionally filtered/sorted.

        Entries that disappear or become unreadable between ``iterdir``
        and :meth:`load_job` (concurrent delete, partial write, corrupted
        meta.json) are skipped with a warning rather than crashing the
        whole listing, which the startup recovery reads too. A damaged row
        can fail in any way, so every error counts.
        """
        jobs: builtins.list[Job] = []
        if not self.jobs_dir.exists():
            return jobs
        for d in self.jobs_dir.iterdir():
            if not d.is_dir() or not (d / "meta.json").exists():
                continue
            try:
                job = self.load_job(d.name)
            except Exception:  # noqa: BLE001
                _logger.warning(
                    "Skipping unreadable job directory %s", d.name, exc_info=True
                )
                continue
            if status is None or job.status == status:
                jobs.append(job)
        _SORTABLE_FIELDS = {
            "created_at",
            "completed_at",
            "status",
            "job_type",
            "backend_name",
        }
        safe_sort = sort if sort in _SORTABLE_FIELDS else "created_at"
        reverse = True  # newest first
        jobs.sort(key=lambda j: getattr(j, safe_sort) or "", reverse=reverse)
        return jobs

    def update(self, job: Job) -> None:
        """Persist results, model path and warnings — never the status.

        P-0119: ``status``, ``completed_at`` and ``error`` are owned by the
        lifecycle primitive; this write keeps the values already on disk, so
        a caller's in-memory copy cannot rewind or skip a transition. The
        caller (:meth:`JobStore.update`) holds the lifecycle lock, so the
        read and the write see no concurrent status write. A job with no
        ``meta.json`` yet is written as given.
        """
        self.save_meta(self._with_stored_status(job))
        self._write_sidecars(job)

    def write_status_locked(
        self,
        job_id: str,
        status: str,
        *,
        error: str | None,
        completed_at: str | None,
        metadata_only: bool = False,
    ) -> None:
        """Write the lifecycle fields of *job_id* (the primitive only).

        Caller must hold the lifecycle lock (P-0119); every other field is
        re-read from disk so the write changes nothing but the status.
        """
        job = self.load_meta_job(job_id) if metadata_only else self.load_job(job_id)
        job.status = status  # type: ignore[assignment]
        job.error = error
        job.completed_at = completed_at
        self.save_meta(job)

    def _with_stored_status(self, job: Job) -> Job:
        if not self.path_for(job.job_id, "meta").exists():
            return job
        stored = read_job_json(self.path_for(job.job_id, "meta"))
        return replace(
            job,
            status=stored["status"],
            completed_at=stored.get("completed_at"),
            error=stored.get("error"),
        )

    def _write_sidecars(self, job: Job) -> None:
        if job.fit_result is not None:
            write_job_json(
                self.path_for(job.job_id, "fit_result"),
                asdict(job.fit_result),
            )
        if job.tune_result is not None:
            write_job_json(
                self.path_for(job.job_id, "tune_result"),
                asdict(job.tune_result),
            )

    # --- Persistence internals ---

    def save_meta(self, job: Job) -> None:
        """Write ``meta.json`` for *job* (creating its directory)."""
        meta = {
            "job_id": job.job_id,
            "status": job.status,
            "backend_name": job.backend_name,
            "config": job.config,
            "data_ref": asdict(job.data_ref),
            "job_type": job.job_type,
            "created_at": job.created_at,
            "completed_at": job.completed_at,
            "model_path": job.model_path,
            "error": job.error,
            "parent_job_id": job.parent_job_id,
            "warnings": list(job.warnings),
        }
        write_job_json(self.path_for(job.job_id, "meta"), meta)

    def load_job(self, job_id: str) -> Job:
        """Deserialise a job (meta + fit/tune result sidecars) from disk.

        Raises the underlying ``OSError`` / ``json.JSONDecodeError`` /
        ``KeyError`` / ``ValueError`` if ``meta.json`` is missing or
        corrupt — callers that want a ``None`` fallback for a missing one
        should go through :meth:`get`.
        """
        job = self.load_meta_job(job_id)
        fit_path = self.path_for(job_id, "fit_result")
        if fit_path.exists():
            d = read_job_json(fit_path)
            job.fit_result = FitSummary(**d)

        tune_path = self.path_for(job_id, "tune_result")
        if tune_path.exists():
            d = read_job_json(tune_path)
            job.tune_result = TuningSummary(**d)
        return job

    def load_meta_job(self, job_id: str) -> Job:
        """Read the row without opening result files."""
        meta = read_job_json(self.path_for(job_id, "meta"))
        _check_row(meta, job_id)
        data_ref_dict = meta["data_ref"]
        data_ref_dict["shape"] = tuple(data_ref_dict["shape"])
        return Job(
            job_id=meta["job_id"],
            status=meta["status"],
            backend_name=meta["backend_name"],
            config=meta["config"],
            data_ref=DataRef(**data_ref_dict),
            job_type=meta["job_type"],
            created_at=meta["created_at"],
            completed_at=meta.get("completed_at"),
            model_path=meta.get("model_path"),
            error=meta.get("error"),
            parent_job_id=meta.get("parent_job_id"),
            warnings=_read_warnings(meta, job_id),
        )

    def get_log(self, job_id: str) -> str:
        """Read the execution log; return ``""`` if absent or removed."""
        log_path = self.path_for(job_id, "log")
        if not log_path.exists():
            return ""
        try:
            return log_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""
