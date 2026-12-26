"""In-memory worker lifetimes (P-0137).

Operations run under the owning lifecycle lock. A worker may outlive its
run token and, if necessary, its supervisor.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from lizystudio.services._job_lifecycle_types import RunToken
from lizystudio.services._job_metadata import JobMetadataStore

_logger = logging.getLogger(__name__)


def ancestors(meta: JobMetadataStore, job_id: str) -> tuple[str, ...]:
    """Follow persisted parent IDs without loading result sidecars."""
    seen = {job_id}
    parents: list[str] = []
    while True:
        try:
            parent = meta.read_header(job_id).parent
        except Exception:  # noqa: BLE001
            _logger.warning("Cannot read ancestry of job %s", job_id, exc_info=True)
            break
        if parent is None or parent in seen:
            break
        parents.append(parent)
        seen.add(parent)
        job_id = parent
    return tuple(parents)


@dataclass
class WorkerWriter:
    ancestors: tuple[str, ...]
    poll: Callable[[], int | None] | None = None
    thread_done: bool = False


class JobWriters:
    def __init__(self) -> None:
        self.workers: dict[RunToken, WorkerWriter] = {}
        self.marks: Counter[str] = Counter()
        self.requests: Counter[str] = Counter()

    def unmark(self, targets: list[str]) -> None:
        for job_id in targets:
            self.marks[job_id] -= 1
            if not self.marks[job_id]:
                del self.marks[job_id]

    def start(self, token: RunToken, parents: tuple[str, ...]) -> None:
        self.workers[token] = WorkerWriter(parents)

    def keep_process(self, token: RunToken, poll: Callable[[], int | None]) -> None:
        writer = self.workers.get(token)
        if writer is not None:
            writer.poll = poll

    def finish(self, token: RunToken) -> None:
        writer = self.workers.get(token)
        if writer is None:
            return
        if writer.poll is None:
            del self.workers[token]
        else:
            writer.thread_done = True

    def worker_tokens(self, targets: set[str]) -> set[RunToken]:
        """Reap confirmed child exits and find workers affecting *targets*."""
        for token, writer in list(self.workers.items()):
            if (
                writer.thread_done
                and writer.poll is not None
                and writer.poll() is not None
            ):
                del self.workers[token]
        return {
            token
            for token, writer in self.workers.items()
            if token.job_id in targets or targets.intersection(writer.ancestors)
        }
