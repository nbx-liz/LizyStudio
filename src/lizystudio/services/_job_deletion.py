"""Admission and wait for HTTP deletion (P-0137)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from time import monotonic, sleep
from typing import TYPE_CHECKING

from lizystudio.api.errors import (
    JobNotFoundError,
    JobRunningError,
    JobStoppingError,
    ParentHasActiveChildrenError,
)
from lizystudio.services._id_ledger import LEDGER_NAME
from lizystudio.services._job_lifecycle_types import (
    CANCELLED_CODE,
    CANCELLED_MESSAGE,
    LifecycleEffects,
    Outcome,
    RunToken,
)
from lizystudio.services._job_metadata import JobHeader, JobMetadataStore

if TYPE_CHECKING:
    from lizystudio.services._job_lifecycle import JobLifecycle

_logger = logging.getLogger(__name__)
_ACTIVE = {"pending", "running", "paused"}


def scan_headers(meta: JobMetadataStore, requested: str) -> dict[str, JobHeader]:
    headers: dict[str, JobHeader] = {}
    root = meta.jobs_dir.resolve()
    ledger = (root / LEDGER_NAME).resolve()
    for directory in meta.jobs_dir.iterdir():
        try:
            target = directory.resolve()
            if target.parent != root or target == ledger or not target.is_dir():
                continue
            if not (target / "meta.json").exists():
                continue
            headers[directory.name] = meta.read_header(directory.name)
        except Exception:  # noqa: BLE001
            if directory.name == requested:
                raise
            _logger.warning(
                "Skipping unreadable job header %s", directory.name, exc_info=True
            )
    return headers


def descendants(headers: dict[str, JobHeader], job_id: str) -> list[str]:
    children: dict[str, list[str]] = {}
    for child, header in headers.items():
        if header.parent is not None:
            children.setdefault(header.parent, []).append(child)
    queue = list(children.get(job_id, ()))
    seen = {job_id}
    result: list[str] = []
    while queue:
        child = queue.pop()
        if child in seen:
            continue
        seen.add(child)
        result.append(child)
        queue.extend(children.get(child, ()))
    return result


def _stop_descendant(
    lc: JobLifecycle, job_id: str, header: JobHeader | None
) -> LifecycleEffects | None:
    token = lc._tokens.get(job_id)
    if token is not None and token in lc._passed_gate:
        lc._flags.request_cancel(job_id)
        return None
    if header is None or (token is None and header.status != "pending"):
        return None
    try:
        job = lc._meta.load_meta_job(job_id)
    except Exception:  # noqa: BLE001
        _logger.warning("Cannot read descendant job %s", job_id, exc_info=True)
        job = None
    else:
        lc._write_status_locked(
            job_id,
            "cancelled",
            error=None,
            completed_at=datetime.now(UTC).isoformat(),
            metadata_only=True,
        )
    if token is not None:
        lc._revoke_locked(job_id)
    lc._settle_flags_and_slot_locked(job_id, "cancelled")
    if job is None:
        return None
    return lc._effects(
        job, Outcome(status="cancelled", code=CANCELLED_CODE, message=CANCELLED_MESSAGE)
    )


def admit_delete(
    lc: JobLifecycle,
    job_id: str,
    *,
    cascade: bool,
    marked: list[str],
    effects: list[LifecycleEffects],
) -> set[RunToken]:
    """Fix the targets and stop descendants under one lifecycle lock."""
    with lc.lock:
        headers = scan_headers(lc._meta, job_id)
        if job_id not in headers:
            raise JobNotFoundError(job_id)
        if headers[job_id].status == "running" or job_id in lc._tokens:
            raise JobRunningError(job_id)
        children = descendants(headers, job_id)
        affected = {job_id, *children}
        workers = lc.writers.worker_tokens(affected)
        live = [
            token.job_id
            for token in sorted(workers, key=lambda token: token.run_gen)
            if lc._is_live_locked(token) and token.job_id != job_id
        ]
        if not cascade:
            active = [
                child
                for child in children
                if headers[child].status in _ACTIVE or child in lc._tokens
            ]
            active = list(dict.fromkeys([*active, *live]))
            if active:
                raise ParentHasActiveChildrenError(job_id, active)
        marked.extend([job_id, *children] if cascade else [job_id])
        lc.writers.marks.update(marked)
        if cascade:
            for child in dict.fromkeys([*children, *live]):
                effect = _stop_descendant(lc, child, headers.get(child))
                if effect is not None:
                    effects.append(effect)
        targets = set(marked)
        return {
            token
            for token in workers
            if token.job_id in targets
            or targets.intersection(lc.writers.workers[token].ancestors)
        }


def _clear_waited_cancellations(
    lc: JobLifecycle, targets: set[str], observed: set[RunToken]
) -> None:
    # Reset can leave a CANCEL flag for a revoked writer. Clear it only when
    # this deletion has confirmed that the retained cancelled job has ended.
    for job_id in {token.job_id for token in observed} - targets:
        if (
            job_id in lc._tokens
            or lc.writers.requests[job_id]
            or lc.writers.worker_tokens({job_id})
        ):
            continue
        try:
            status = lc._meta.read_header(job_id).status
        except Exception:  # noqa: BLE001
            _logger.warning("Cannot read cancelled writer %s", job_id, exc_info=True)
            continue
        if status == "cancelled":
            lc._settle_flags_and_slot_locked(job_id, "cancelled")


def wait_for_writers(
    lc: JobLifecycle,
    targets: list[str],
    *,
    observed: set[RunToken],
    timeout: float,
    interval: float,
) -> None:
    deadline = monotonic() + timeout
    target_ids = set(targets)
    while True:
        with lc.lock:
            workers = lc.writers.worker_tokens(target_ids)
            observed.update(workers)
            requests = target_ids.intersection(lc.writers.requests)
            if not workers and not requests:
                _clear_waited_cancellations(lc, target_ids, observed)
                return
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise JobStoppingError(targets[0])
        sleep(min(remaining, interval))
