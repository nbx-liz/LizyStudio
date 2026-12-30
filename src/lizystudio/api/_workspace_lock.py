"""The workspace lock at the HTTP boundary (P-0089, P-0129).

While a job holds the slot, its config and its data must stay what the job
was created with. Every route that changes them commits through
:func:`workspace_write` or :func:`launch_write`: the holder check, the
contents or reset check and the write are one step under the lifecycle lock,
so neither a launch nor a reset can fall between them.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import Response
from fastapi.routing import APIRoute

from lizystudio.api.deps import get_workspace
from lizystudio.api.errors import (
    JobConflictError,
    LaunchInputsChangedError,
    WorkspaceLockedError,
    WorkspaceReplacedError,
    WorkspaceResetError,
)

if TYPE_CHECKING:
    from lizystudio.services._job_lifecycle_types import SlotHolder
    from lizystudio.services.jobs import JobStore
    from lizystudio.services.workspace import WorkspaceState


class ArrivalEpochRoute(APIRoute):
    """Notes the reset epoch when a request arrives.

    FastAPI reads the whole body before it calls a route or a dependency, so
    a reset during a slow upload would go unseen there.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def noting_epoch(request: Request) -> Response:
            request.state.arrival_epoch = get_workspace(request).current_epoch()
            return await handler(request)

        return noting_epoch


def arrival_epoch(request: Request) -> int:
    """FastAPI dependency: the reset epoch the request arrived in."""
    epoch: int = request.state.arrival_epoch
    return epoch


def _refuse_config(holder: SlotHolder | None) -> None:
    if holder is not None:
        raise WorkspaceLockedError(holder.job_id)


def _refuse_data(holder: SlotHolder | None) -> None:
    """A ``paused`` holder admits data: a restart drops the frame, and the
    Tune cannot be resumed before the user loads it again (P-0125)."""
    if holder is not None and holder.status != "paused":
        raise WorkspaceLockedError(holder.job_id, what="Data")


def _refuse_launch(holder: SlotHolder | None) -> None:
    if holder is not None:
        raise JobConflictError(holder.job_id)


def require_config_unlocked(job_store: JobStore) -> None:
    """Refuse a config write before its content is read; the commit checks again."""
    _refuse_config(job_store.slot_holder())


def require_data_unlocked(job_store: JobStore) -> None:
    """Refuse a data load before the file is read; the commit checks again."""
    _refuse_data(job_store.slot_holder())


def require_workspace_contents(
    ws: WorkspaceState,
    contents_id: str | None,
    *,
    check_holder: Callable[[], None] | None = None,
) -> None:
    """Refuse a write if X-Workspace-Contents names other contents.

    Before a commit, the caller can give a newly arrived holder priority.
    """
    if contents_id is not None and ws.contents_id != contents_id:
        if check_holder is not None:
            check_holder()
        raise WorkspaceReplacedError()


def require_config_contents(
    ws: WorkspaceState, job_store: JobStore, contents_id: str | None
) -> None:
    """Check X-Workspace-Contents for a config write, giving the holder priority."""
    require_workspace_contents(
        ws, contents_id, check_holder=lambda: require_config_unlocked(job_store)
    )


def require_launch_contents(
    view: WorkspaceState, job_store: JobStore, contents_id: str | None
) -> None:
    """Check X-Workspace-Contents for a launch, giving the holder priority.

    A matching ID still lets the launch validate its config in the usual order.
    """
    require_workspace_contents(
        view, contents_id, check_holder=lambda: _refuse_launch(job_store.slot_holder())
    )


def _require_write_target(
    ws: WorkspaceState,
    epoch: int,
    contents_id: str | None,
    holder: SlotHolder | None,
    refuse_holder: Callable[[SlotHolder | None], None],
) -> None:
    """Check the reset epoch first for legacy callers, or use X-Workspace-Contents."""
    if contents_id is None and ws.current_epoch() != epoch:
        raise WorkspaceResetError()
    refuse_holder(holder)
    require_workspace_contents(ws, contents_id)


@contextmanager
def workspace_write(
    ws: WorkspaceState,
    job_store: JobStore,
    *,
    epoch: int,
    data: bool = False,
    contents_id: str | None = None,
) -> Iterator[None]:
    """Commit a workspace write, or refuse it: 409 ``WORKSPACE_LOCKED`` under a
    job, 409 ``WORKSPACE_RESET`` when the workspace was cleared since *epoch*
    (:func:`arrival_epoch`).

    With X-Workspace-Contents, check the holder first and refuse a different
    ID with 409 ``WORKSPACE_REPLACED``.

    The body runs under the lifecycle lock: store what is ready, read nothing
    from disk.
    """
    with job_store.slot_gate() as holder:
        _require_write_target(
            ws, epoch, contents_id, holder, _refuse_data if data else _refuse_config
        )
        yield


@contextmanager
def launch_write(
    ws: WorkspaceState,
    job_store: JobStore,
    *,
    epoch: int,
    contents_id: str | None = None,
) -> Iterator[None]:
    """:func:`workspace_write` for the config in the body of ``/fit`` and
    ``/tune``, which answer an occupied slot with 409 ``JOB_CONFLICT``.

    X-Workspace-Contents also requires the named ID before saving the config.
    """
    with job_store.slot_gate() as holder:
        _require_write_target(ws, epoch, contents_id, holder, _refuse_launch)
        yield


def require_same_inputs(
    ws: WorkspaceState, launched: WorkspaceState, *, contents_id: str | None = None
) -> None:
    """Refuse a launch whose validated inputs (*launched*, a
    :meth:`~WorkspaceState.launch_view`) are no longer the workspace's.

    Runs in the lock section that takes the slot. From there on the slot
    itself keeps the inputs unchanged.

    X-Workspace-Contents also fences a reload or Re-fit of identical inputs.
    """
    require_workspace_contents(ws, contents_id)
    if not ws.has_inputs_of(launched):
        raise LaunchInputsChangedError()
