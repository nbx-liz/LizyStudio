"""P-0130 inference claims and publication ordering."""

import errno
import os
from pathlib import Path

import pandas as pd
import pytest

from lizystudio.services.inference import InferenceStore
from lizystudio.services.jobs import JobStore
from tests.regression.p0119_harness import Gate
from tests.regression.p0130_harness import (
    FIRST,
    SECOND,
    THIRD,
    assert_saved,
    candidate_ids,
    files_under,
    inference_dir,
    job_args,
    ledger_file,
    new_inference,
    predict,
    predictions,
    race_processes,
    reaper,
    record,
    run_while_held,
    save_inference,
)

__all__ = ["reaper"]


def test_live_inference_collision(tmp_path, tmp_jobs_dir, monkeypatch):
    store = JobStore(tmp_jobs_dir)
    job = store.create(**job_args())
    candidate_ids(monkeypatch, "inf", FIRST)
    old = predict(store, job, tmp_path)
    path = inference_dir(tmp_jobs_dir, job.job_id, old.inf_id)
    before = files_under(path)
    assert len(before) == 3

    drawn = candidate_ids(monkeypatch, "inf", FIRST, SECOND)
    new = predict(store, job, tmp_path, value=3)
    assert new.inf_id == f"inf_{SECOND}"
    assert files_under(path) == before
    assert drawn == [FIRST, SECOND]
    assert_saved(tmp_jobs_dir, new)
    after = files_under(inference_dir(tmp_jobs_dir, job.job_id, new.inf_id))
    assert all(after[name] != payload for name, payload in before.items())


def test_unlisted_inference_directory_wins_mkdir(
    tmp_path, tmp_jobs_dir, monkeypatch, reaper
):
    store = JobStore(tmp_jobs_dir)
    job = store.create(**job_args())
    target = inference_dir(tmp_jobs_dir, job.job_id, f"inf_{FIRST}")
    target.parent.mkdir()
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
    drawn = candidate_ids(monkeypatch, "inf", FIRST, SECOND)
    new = run_while_held(gate, lambda: predict(store, job, tmp_path), plant_directory)
    assert new.inf_id == f"inf_{SECOND}"
    assert files_under(target) == {"existing": b"keep"}
    assert drawn == [FIRST, SECOND]
    assert ledger_file(tmp_jobs_dir, target.name).is_file()
    assert_saved(tmp_jobs_dir, new)


def test_cross_process_inference_claim(tmp_path, tmp_jobs_dir):
    store = JobStore(tmp_jobs_dir)
    parents = tuple(store.create(**job_args()).job_id for _ in range(2))
    ids = race_processes(tmp_path, tmp_jobs_dir, "inf", parents)
    assert ids in ([f"inf_{FIRST}", f"inf_{THIRD}"], [f"inf_{SECOND}", f"inf_{FIRST}"])
    for parent, identifier in zip(parents, ids, strict=True):
        rows = InferenceStore(tmp_jobs_dir).list(parent)
        assert [row.inf_id for row in rows] == [identifier]
        assert_saved(tmp_jobs_dir, rows[0])
    assert {item.name for item in (tmp_jobs_dir / ".used_ids").iterdir()} == {
        *parents,
        *ids,
    }


@pytest.mark.parametrize(
    "last_available", [False, True], ids=["exhausted", "last-draw"]
)
def test_inference_limit(tmp_path, tmp_jobs_dir, monkeypatch, last_available):
    store = JobStore(tmp_jobs_dir)
    old_job = store.create(**job_args())
    live_job = store.create(**job_args())
    save_inference(tmp_jobs_dir, old_job.job_id, f"inf_{FIRST}")
    save_inference(tmp_jobs_dir, live_job.job_id, f"inf_{SECOND}")
    assert store.delete(old_job.job_id) == [old_job.job_id]
    assert not store.job_dir(old_job.job_id).exists()
    live_path = store.job_dir(live_job.job_id)
    old_path = inference_dir(tmp_jobs_dir, live_job.job_id, f"inf_{SECOND}")
    before = files_under(live_path)
    before_inference = files_under(old_path)
    draws = [FIRST, SECOND] * 50
    if last_available:
        draws[-1] = THIRD
    drawn = candidate_ids(monkeypatch, "inf", *draws)

    if last_available:
        new = predict(store, live_job, tmp_path)
        assert new.inf_id == f"inf_{THIRD}"
        assert_saved(tmp_jobs_dir, new)
    else:
        with pytest.raises(RuntimeError, match="100"):
            predict(store, live_job, tmp_path)
        assert files_under(live_path) == before
        assert {p.name for p in (live_path / "inferences").iterdir()} == {
            f"inf_{SECOND}"
        }
    assert drawn == draws
    assert files_under(old_path) == before_inference


@pytest.mark.parametrize(
    "failure", ["claim-permission", "claim-capacity", "mkdir", "predictions", "metrics"]
)
def test_failed_inference_is_unlisted(tmp_path, tmp_jobs_dir, monkeypatch, failure):
    store = JobStore(tmp_jobs_dir)
    job = store.create(**job_args())
    reader = InferenceStore(tmp_jobs_dir)
    inf_id = f"inf_{FIRST}"
    marker = ledger_file(tmp_jobs_dir, inf_id)
    target = inference_dir(tmp_jobs_dir, job.job_id, inf_id)
    error = (
        OSError(errno.ENOSPC, "no space left")
        if failure == "claim-capacity"
        else PermissionError(f"{failure} denied")
    )
    opened, mkdir, write_text = os.open, Path.mkdir, Path.write_text

    def fail_open(path, *args, **kwargs):
        if Path(path) == marker:
            raise error
        return opened(path, *args, **kwargs)

    def fail_mkdir(path, *args, **kwargs):
        if path == target:
            raise error
        return mkdir(path, *args, **kwargs)

    def fail_predictions(*args, **kwargs):
        raise error

    def fail_metrics(path, *args, **kwargs):
        if path == target / "metrics.json":
            raise error
        return write_text(path, *args, **kwargs)

    drawn = candidate_ids(monkeypatch, "inf", FIRST, SECOND)
    with monkeypatch.context() as fault:
        if failure.startswith("claim-"):
            fault.setattr(os, "open", fail_open)
        elif failure == "mkdir":
            fault.setattr(Path, "mkdir", fail_mkdir)
        elif failure == "predictions":
            fault.setattr(pd.DataFrame, "to_parquet", fail_predictions)
        else:
            fault.setattr(Path, "write_text", fail_metrics)
        with pytest.raises(OSError) as raised:
            predict(store, job, tmp_path)
    assert raised.value is error
    assert drawn == [FIRST]
    assert reader.list(job.job_id) == []
    assert reader.list_all() == []
    assert marker.is_file() == (not failure.startswith("claim-"))
    if marker.is_file():
        drawn = candidate_ids(monkeypatch, "inf", FIRST, SECOND)
        new = predict(store, job, tmp_path)
        assert new.inf_id == f"inf_{SECOND}"
        assert drawn == [FIRST, SECOND]
        assert_saved(tmp_jobs_dir, new)


@pytest.mark.parametrize("collision", ["ledger", "mkdir"])
def test_direct_save_refuses_used_id(tmp_jobs_dir, collision):
    from lizystudio.services import inference

    jobs = JobStore(tmp_jobs_dir)
    job = jobs.create(**job_args())
    store = InferenceStore(tmp_jobs_dir)
    old = save_inference(tmp_jobs_dir, job.job_id, f"inf_{FIRST}")
    if collision == "mkdir":
        # Warm up the import before removing just the old claim.
        store.save(record(job.job_id, f"inf_{THIRD}"), predictions())
        ledger_file(tmp_jobs_dir, old.inf_id).unlink(missing_ok=True)
    before = files_under(jobs.job_dir(job.job_id))

    collision_error = getattr(inference, "InferenceIdInUseError", RuntimeError)
    with pytest.raises(collision_error, match=old.inf_id):
        store.save(record(job.job_id, old.inf_id, 3), predictions(3), {"mae": 3})
    assert files_under(jobs.job_dir(job.job_id)) == before
    assert ledger_file(tmp_jobs_dir, old.inf_id).is_file()


@pytest.mark.parametrize("site", ["parent", "metrics"])
def test_unrelated_file_exists_is_not_a_collision(tmp_jobs_dir, monkeypatch, site):
    jobs = JobStore(tmp_jobs_dir)
    job = jobs.create(**job_args())
    store = InferenceStore(tmp_jobs_dir)
    drawn = candidate_ids(monkeypatch, "inf", FIRST, SECOND)
    error = FileExistsError(f"{site} already exists")
    parent = inference_dir(tmp_jobs_dir, job.job_id, f"inf_{FIRST}").parent
    mkdir, write_text = Path.mkdir, Path.write_text

    def fail_mkdir(path, *args, **kwargs):
        if path == parent:
            raise error
        return mkdir(path, *args, **kwargs)

    def fail_write_text(path, *args, **kwargs):
        if path.name == "metrics.json":
            raise error
        return write_text(path, *args, **kwargs)

    if site == "parent":
        monkeypatch.setattr(Path, "mkdir", fail_mkdir)
    else:
        monkeypatch.setattr(Path, "write_text", fail_write_text)
    with pytest.raises(FileExistsError) as raised:
        new_inference(store, job.job_id)
    assert raised.value is error
    assert drawn == [FIRST]
    assert store.list(job.job_id) == []


def test_direct_save_validates_path_before_import(tmp_jobs_dir, monkeypatch):
    from lizystudio.services._id_ledger import IdLedger

    jobs = JobStore(tmp_jobs_dir)
    job = jobs.create(**job_args())
    store = InferenceStore(tmp_jobs_dir)
    imports = []
    import_existing = IdLedger.import_existing

    def track_import(self):
        imports.append(self)
        import_existing(self)

    monkeypatch.setattr(IdLedger, "import_existing", track_import)
    before = files_under(tmp_jobs_dir)
    with pytest.raises(ValueError, match="outside allowed root"):
        store.save(record(job.job_id, "../../../escape"), predictions())
    assert imports == []
    assert files_under(tmp_jobs_dir) == before
    # This path stays within jobs_dir but is not one ledger file name.
    with pytest.raises(ValueError):
        store.save(record(job.job_id, "subdirectory/escape"), predictions())
    assert files_under(tmp_jobs_dir) == before
