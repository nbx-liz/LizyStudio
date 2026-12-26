"""Capture and validate a failed Tune's study without writing to its directory."""

from __future__ import annotations

import logging
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import optuna
from lizyml import tuning

from lizystudio.backends.exceptions import (
    CheckpointIncompatibleError,
    ResumeSourceMissingError,
    StudyNotResumableError,
)

from . import study_continuation
from .pickle_compat import MODEL_META
from .unpause_version import verify_sidecar_minor

logger = logging.getLogger(__name__)


def _database_refusal(exc: Exception) -> StudyNotResumableError:
    logger.warning("Resume cannot read the study: %s", exc, exc_info=True)
    return StudyNotResumableError(
        "The stored study cannot be read. Start a new Tune.", state="unreadable"
    )


def _copy_database(source: Path, snapshot: Path) -> None:
    with closing(
        sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as read:
        # Establish a read transaction before backup retries on a locked file.
        read.execute("BEGIN")
        read.execute("SELECT name FROM sqlite_master").fetchall()
        with closing(sqlite3.connect(snapshot)) as write:
            read.backup(write)


@contextmanager
def _capture(storage_path: Path) -> Iterator[Path]:
    if not storage_path.exists():
        raise ResumeSourceMissingError("optuna.db")
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / "optuna.db"
        sidecar = storage_path.parent / MODEL_META
        try:
            data = sidecar.read_bytes()
        except FileNotFoundError as exc:
            if not storage_path.exists():
                raise ResumeSourceMissingError("optuna.db") from exc
            raise ResumeSourceMissingError("model_meta.json") from exc
        except OSError as exc:
            logger.warning("Resume cannot read the sidecar: %s", exc, exc_info=True)
            raise CheckpointIncompatibleError(
                "The failed job's checkpoint sidecar (model_meta.json) is unreadable. "
                "Start a new Tune.",
                kind="corrupt_meta",
                recovery_hint="Start a new Tune",
            ) from exc
        snapshot.with_name(MODEL_META).write_bytes(data)
        try:
            _copy_database(storage_path, snapshot)
        except (sqlite3.Error, OSError) as exc:
            if not storage_path.exists():
                raise ResumeSourceMissingError("optuna.db") from exc
            # Preserve the version refusal's precedence over a study refusal.
            verify_sidecar_minor(snapshot.with_name(MODEL_META), state="failed")
            raise _database_refusal(exc) from exc
        yield snapshot


@contextmanager
def _storage(
    path: Path, *, captured: bool = False
) -> Iterator[optuna.storages.RDBStorage]:
    try:
        storage = optuna.storages.RDBStorage(
            f"sqlite:///{path.resolve().as_uri()}?uri=true"
        )
    except Exception as exc:  # noqa: BLE001 — opening Optuna's storage can fail
        if captured:
            raise _database_refusal(exc) from exc
        raise
    try:
        yield storage
    finally:
        try:
            storage.remove_session()
        finally:
            storage.engine.dispose()


@contextmanager
def _checked_capture(
    storage_path: Path, study_name: str
) -> Iterator[tuple[Path, optuna.storages.RDBStorage]]:
    with _capture(storage_path) as snapshot:
        verify_sidecar_minor(snapshot.with_name(MODEL_META), state="failed")
        with _storage(snapshot, captured=True) as storage:
            try:
                lineage = tuning.read_study_lineage(storage, study_name)
            except Exception as exc:  # noqa: BLE001 — Optuna and lizyml read failures
                raise _database_refusal(exc) from exc
            try:
                study_continuation.require_continuable(lineage)
            except StudyNotResumableError as exc:
                raise StudyNotResumableError(
                    f"{exc} Start a new Tune.", state=exc.state
                ) from exc
            if not lineage.rounds:
                raise StudyNotResumableError(
                    "The stored study has no recorded round. Start a new Tune.",
                    state=lineage.state,
                )
            if lineage.rounds[-1].status == "failed":
                raise StudyNotResumableError(
                    "Every trial in the last round failed. Start a new Tune.",
                    state=lineage.state,
                )
            yield snapshot, storage


def verify_study_resumable(storage_path: Path, study_name: str) -> None:
    with _checked_capture(storage_path, study_name):
        pass


def copy_study_for_resume(
    storage_path: Path, study_name: str, to_path: Path, to_name: str
) -> None:
    with _checked_capture(storage_path, study_name) as (snapshot, source):
        with _storage(to_path) as destination:
            optuna.copy_study(
                from_study_name=study_name,
                from_storage=source,
                to_storage=destination,
                to_study_name=to_name,
            )
        to_path.with_name(MODEL_META).write_bytes(
            snapshot.with_name(MODEL_META).read_bytes()
        )
