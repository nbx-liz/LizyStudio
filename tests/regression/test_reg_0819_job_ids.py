"""P-0130 job claims, retries, and failure ordering."""

from pathlib import Path

import pytest

from lizystudio.services.jobs import JobStore
from lizystudio.storage import versions
from tests.regression.p0119_harness import Gate
from tests.regression.p0130_harness import (
    FIRST,
    SECOND,
    THIRD,
    candidate_ids,
    completed,
    files_under,
    job_args,
    ledger_file,
    race_processes,
    reaper,
    run_while_held,
)

__all__ = ["reaper"]


@pytest.mark.parametrize("route", ["direct", "reserve", "child"])
@pytest.mark.parametrize("ledger_present", [True, False], ids=["ledger", "mkdir"])
def test_live_job_collision(tmp_jobs_dir, monkeypatch, route, ledger_present):
    store = JobStore(tmp_jobs_dir)
    candidate_ids(monkeypatch, "job", FIRST)
    old = completed(store)
    old_dir = store.job_dir(old.job_id)
    before = files_under(old_dir)
    if not ledger_present:
        ledger_file(tmp_jobs_dir, old.job_id).unlink(missing_ok=True)

    drawn = candidate_ids(monkeypatch, "job", FIRST, SECOND)
    if route == "reserve":
        new, _ = store.create_and_reserve(**job_args())
        assert store.active_job_id == new.job_id
    elif route == "child":
        new, _ = store.create_child(**job_args(parent_job_id=old.job_id))
    else:
        new = store.create(**job_args())
    assert new.job_id == f"job_{SECOND}"
    assert files_under(old_dir) == before
    assert drawn == [FIRST, SECOND]
    assert ledger_file(tmp_jobs_dir, old.job_id).read_bytes() == b""


def test_unlisted_job_directory_wins_mkdir(tmp_jobs_dir, monkeypatch, reaper):
    store = JobStore(tmp_jobs_dir)
    target = store.job_dir(f"job_{FIRST}")
    mkdir = Path.mkdir
    gate = Gate()

    def gated_mkdir(path, *args, **kwargs):
        if path == target:
            gate.hold()
        return mkdir(path, *args, **kwargs)

    def plant_directory():
        mkdir(target)
        (target / "existing").write_bytes(b"keep")

    monkeypatch.setattr(Path, "mkdir", gated_mkdir)
    drawn = candidate_ids(monkeypatch, "job", FIRST, SECOND)
    new = run_while_held(gate, lambda: store.create(**job_args()), plant_directory)
    assert new.job_id == f"job_{SECOND}"
    assert files_under(target) == {"existing": b"keep"}
    assert drawn == [FIRST, SECOND]
    assert ledger_file(tmp_jobs_dir, target.name).is_file()


def test_cross_process_job_claim(tmp_path, tmp_jobs_dir):
    ids = race_processes(tmp_path, tmp_jobs_dir, "job", ("", ""))
    assert ids in ([f"job_{FIRST}", f"job_{THIRD}"], [f"job_{SECOND}", f"job_{FIRST}"])
    store = JobStore(tmp_jobs_dir)
    assert {job.job_id for job in store.list()} == set(ids)
    assert {item.name for item in (tmp_jobs_dir / ".used_ids").iterdir()} == set(ids)


@pytest.mark.parametrize("reopen", [False, True], ids=["same-store", "reopened"])
@pytest.mark.parametrize("victim", ["single", "child", "grandchild"])
def test_deleted_job_id_is_not_reused(
    tmp_jobs_dir, monkeypatch, reaper, reopen, victim
):
    store = JobStore(tmp_jobs_dir)
    parent = store.create(**job_args())
    child, _ = store.create_child(**job_args(parent_job_id=parent.job_id))
    grandchild, _ = store.create_child(**job_args(parent_job_id=child.job_id))
    target = {"single": parent, "child": child, "grandchild": grandchild}[victim]
    old = target.job_id.removeprefix("job_")
    drawn = candidate_ids(monkeypatch, "job", old, SECOND)
    gate = Gate()
    invoked = []

    def create():
        gate.hold()
        creator = JobStore(tmp_jobs_dir) if reopen else store
        invoked.append(creator)
        return creator.create(**job_args())

    def delete():
        assert target.job_id in store.delete(parent.job_id, cascade=victim != "single")
        assert not store.job_dir(target.job_id).exists()

    new = run_while_held(gate, create, delete)
    assert len(invoked) == 1 and (invoked[0] is not store) == reopen
    assert new.job_id == f"job_{SECOND}"
    assert drawn == [old, SECOND]
    assert not store.job_dir(target.job_id).exists()
    assert ledger_file(tmp_jobs_dir, target.job_id).is_file()


def test_create_waiting_at_claim_survives_delete(tmp_jobs_dir, monkeypatch, reaper):
    from lizystudio.services._id_ledger import IdLedger

    store = JobStore(tmp_jobs_dir)
    candidate_ids(monkeypatch, "job", FIRST)
    old = store.create(**job_args())
    gate = Gate()
    monkeypatch.setattr(IdLedger, "claim", gate.wrap(IdLedger.claim))
    drawn = candidate_ids(monkeypatch, "job", FIRST, SECOND)

    def delete():
        assert store.delete(old.job_id) == [old.job_id]
        assert not store.job_dir(old.job_id).exists()
        assert ledger_file(tmp_jobs_dir, old.job_id).is_file()

    new = run_while_held(gate, lambda: store.create(**job_args()), delete)
    assert new.job_id == f"job_{SECOND}"
    assert drawn == [FIRST, SECOND]
    assert ledger_file(tmp_jobs_dir, old.job_id).is_file()


def test_delete_waiting_at_rmtree_keeps_claim(tmp_jobs_dir, monkeypatch, reaper):
    from lizystudio.services import jobs

    store = JobStore(tmp_jobs_dir)
    candidate_ids(monkeypatch, "job", FIRST)
    old = store.create(**job_args())
    gate = Gate()
    monkeypatch.setattr(jobs.shutil, "rmtree", gate.wrap(jobs.shutil.rmtree))
    drawn = candidate_ids(monkeypatch, "job", FIRST, SECOND)
    marker = ledger_file(tmp_jobs_dir, old.job_id)

    def create():
        new = store.create(**job_args())
        assert new.job_id == f"job_{SECOND}"
        assert marker.read_bytes() == b""

    removed = run_while_held(gate, lambda: store.delete(old.job_id), create)
    assert removed == [old.job_id]
    assert drawn == [FIRST, SECOND]
    assert not store.job_dir(old.job_id).exists()
    assert marker.read_bytes() == b""


@pytest.mark.parametrize(
    "last_available", [False, True], ids=["exhausted", "last-draw"]
)
def test_reservation_limit(tmp_jobs_dir, monkeypatch, last_available):
    store = JobStore(tmp_jobs_dir)
    candidate_ids(monkeypatch, "job", FIRST, SECOND)
    deleted = store.create(**job_args())
    live = completed(store)
    assert store.delete(deleted.job_id) == [deleted.job_id]
    assert not store.job_dir(deleted.job_id).exists()
    before = files_under(store.job_dir(live.job_id))
    draws = [FIRST, SECOND] * 50
    if last_available:
        draws[-1] = THIRD
    drawn = candidate_ids(monkeypatch, "job", *draws)

    if last_available:
        new, _ = store.create_and_reserve(**job_args())
        assert new.job_id == f"job_{THIRD}"
        assert store.active_job_id == new.job_id
    else:
        with pytest.raises(RuntimeError, match="100"):
            store.create_and_reserve(**job_args())
        assert store.active_job_id is None
        assert {p.name for p in tmp_jobs_dir.iterdir()} == {".used_ids", live.job_id}
    assert drawn == draws
    assert files_under(store.job_dir(live.job_id)) == before


@pytest.mark.parametrize(
    "failure", ["claim-permission", "claim-capacity", "mkdir", "replace"]
)
def test_failed_creation_does_not_take_slot(tmp_jobs_dir, monkeypatch, failure):
    import errno
    import os

    store = JobStore(tmp_jobs_dir)
    marker = ledger_file(tmp_jobs_dir, f"job_{FIRST}")
    target = store.job_dir(marker.name)
    error = (
        OSError(errno.ENOSPC, "no space left")
        if failure == "claim-capacity"
        else PermissionError(f"{failure} denied")
    )
    opened, mkdir, replace = os.open, Path.mkdir, versions.os.replace

    def fail_open(path, *args, **kwargs):
        if Path(path) == marker:
            raise error
        return opened(path, *args, **kwargs)

    def fail_mkdir(path, *args, **kwargs):
        if path == target:
            raise error
        return mkdir(path, *args, **kwargs)

    def fail_replace(source, destination, *args, **kwargs):
        if destination == target / "meta.json":
            raise error
        return replace(source, destination, *args, **kwargs)

    drawn = candidate_ids(monkeypatch, "job", FIRST, SECOND)
    with monkeypatch.context() as fault:
        if failure.startswith("claim-"):
            fault.setattr(os, "open", fail_open)
        elif failure == "mkdir":
            fault.setattr(Path, "mkdir", fail_mkdir)
        else:
            fault.setattr(versions.os, "replace", fail_replace)
        with pytest.raises(OSError) as raised:
            store.create_and_reserve(**job_args())
    assert raised.value is error
    assert drawn == [FIRST]
    assert store.list() == []
    assert store.active_job_id is None
    assert marker.is_file() == (not failure.startswith("claim-"))
    if marker.is_file():
        drawn = candidate_ids(monkeypatch, "job", FIRST, SECOND)
        new, _ = store.create_and_reserve(**job_args())
        assert new.job_id == f"job_{SECOND}"
        assert drawn == [FIRST, SECOND]
