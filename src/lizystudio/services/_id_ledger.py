"""Persistent reservations shared by job and inference stores (P-0130)."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

LEDGER_NAME = ".used_ids"
MAX_ID_DRAWS = 100


class IdCandidatesExhaustedError(RuntimeError):
    """Every candidate in a creation attempt was already used."""


class IdLedger:
    """One empty file per used ID in a jobs directory."""

    def __init__(self, jobs_dir: Path) -> None:
        self._jobs_dir = jobs_dir
        self._directory = jobs_dir / LEDGER_NAME
        self._imported = False

    def _prepare_directory(self) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        if self._directory.is_symlink():
            raise OSError(
                errno.ELOOP, "The ID ledger must be a directory", self._directory
            )

    def claim(self, identifier: str) -> bool:
        """Reserve a plain filename. A False result means it was already used."""
        if (
            not identifier
            or identifier in {".", ".."}
            or Path(identifier).name != identifier
        ):
            raise ValueError(f"Invalid ID ledger filename: {identifier!r}")
        self._prepare_directory()
        try:
            fd = os.open(
                self._directory / identifier,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            return False
        os.close(fd)
        return True

    def import_existing(self) -> None:
        """Import surviving IDs before issuing new IDs through this store."""
        if self._imported:
            return
        self._prepare_directory()
        for job in self._jobs_dir.iterdir():
            if job.name == LEDGER_NAME or not _is_directory(job):
                continue
            self.claim(job.name)
            try:
                inferences = list((job / "inferences").iterdir())
            except FileNotFoundError:
                # A job without inferences, including one deleted mid-scan.
                continue
            for inference in inferences:
                if _is_directory(inference):
                    self.claim(inference.name)
        self._imported = True


def _is_directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.stat().st_mode)
    except FileNotFoundError:
        return False
