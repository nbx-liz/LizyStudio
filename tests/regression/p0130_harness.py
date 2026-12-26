"""Disk fixtures and barriers for the P-0130 acceptance tests."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from subprocess import PIPE, Popen
from threading import Event
from time import monotonic
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from lizystudio.backends.types import DataRef
from lizystudio.services import _job_metadata, inference
from lizystudio.services.inference import InferenceRecord, InferenceStore, run_inference
from lizystudio.services.jobs import Job, JobStore
from tests.regression.p0119_harness import Call, Gate, Reaper, seed_persisted_job

FIRST = "00000001"
SECOND = "00000002"
THIRD = "00000003"


def job_args(**changes: Any) -> dict[str, Any]:
    return {
        "backend_name": "lizyml",
        "config": {},
        "data_ref": DataRef("path", "train.csv", "train.csv", "train", (2, 2)),
        "job_type": "fit",
        **changes,
    }


def completed(store: JobStore, **changes: Any) -> Job:
    args = job_args(**changes)
    job = seed_persisted_job(
        store,
        status="completed",
        job_type=args["job_type"],
        config=args["config"],
        data_ref=args["data_ref"],
    )
    store.path_for(job.job_id, "fit_result").write_bytes(
        b'{"metrics":{},"fold_count":2,"params":[]}'
    )
    store.path_for(job.job_id, "model").write_bytes(b"trained model")
    return job


def candidate_ids(patch: pytest.MonkeyPatch, kind: str, *values: str) -> list[str]:
    candidates = iter(values)
    drawn: list[str] = []

    def draw() -> SimpleNamespace:
        value = next(candidates)
        drawn.append(value)
        return SimpleNamespace(hex=value)

    patch.setattr(_job_metadata if kind == "job" else inference, "uuid4", draw)
    return drawn


def files_under(directory: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


def ledger_file(jobs_dir: Path, identifier: str) -> Path:
    return jobs_dir / ".used_ids" / identifier


def record(job_id: str, inf_id: str, value: int = 0) -> InferenceRecord:
    return InferenceRecord(
        inf_id=inf_id,
        job_id=job_id,
        data_ref=DataRef("path", f"{value}.csv", f"{value}.csv", str(value), (2, 2)),
        has_ground_truth=True,
        created_at="2026-12-24T00:00:00+00:00",
        row_count=2,
        warnings=[f"warning {value}"],
    )


def predictions(value: int = 0) -> pd.DataFrame:
    return pd.DataFrame({"pred": [value, value]})


def save_inference(
    jobs_dir: Path, job_id: str, inf_id: str, value: int = 0
) -> InferenceRecord:
    entry = record(job_id, inf_id, value)
    InferenceStore(jobs_dir).save(entry, predictions(value), {"mae": value})
    return entry


def predict(
    store: JobStore, job: Job, tmp_path: Path, value: int = 0
) -> InferenceRecord:
    data_path = tmp_path / f"predict-{value}.csv"
    data_path.write_text("feature,target\n1,0\n2,1\n", encoding="utf-8")
    job.model_path = "trained-model"
    backend = SimpleNamespace(
        load_model=lambda path: object(),
        model_info=lambda model: {"target": "target", "task": "regression"},
        predict=lambda model, df, **kwargs: SimpleNamespace(
            predictions=predictions(value), warnings=[f"warning {value}"]
        ),
    )
    return run_inference(
        job=job, job_store=store, backend=backend, data_path=str(data_path)
    )


def new_inference(store: InferenceStore, job_id: str) -> InferenceRecord:
    return store.create(
        job_id=job_id,
        data_ref=record(job_id, "").data_ref,
        has_ground_truth=True,
        warnings=[],
        predictions=predictions(),
        metrics={"mae": 1},
    )


def inference_dir(jobs_dir: Path, job_id: str, inf_id: str) -> Path:
    return jobs_dir / job_id / "inferences" / inf_id


def assert_saved(jobs_dir: Path, entry: InferenceRecord) -> None:
    path = inference_dir(jobs_dir, entry.job_id, entry.inf_id)
    assert set(files_under(path)) == {
        "meta.json",
        "predictions.parquet",
        "metrics.json",
    }
    assert InferenceStore(jobs_dir).get(entry.job_id, entry.inf_id) == entry


@pytest.fixture
def reaper() -> Iterator[Reaper]:
    registry = Reaper()
    try:
        yield registry
    finally:
        registry.close()


def run_while_held(
    gate: Gate, actor: Callable[[], Any], intervening: Callable[[], None]
) -> Any:
    call = Call(actor)
    try:
        gate.wait_reached()
        intervening()
    finally:
        gate.release.set()
    result = call.result()
    assert gate.calls >= 1
    return result


def wait_for_file(path: Path) -> None:
    deadline = monotonic() + 20
    poll = Event()
    while not path.exists():
        assert monotonic() < deadline, f"barrier did not arrive: {path.name}"
        poll.wait(0.01)


def race_processes(
    tmp_path: Path, jobs_dir: Path, kind: str, parents: tuple[str, str]
) -> list[str]:
    # Import in the parent too so the base reports the missing seam immediately.
    from lizystudio.services._id_ledger import IdLedger  # noqa: F401

    children = []
    try:
        for index, (parent, fallback) in enumerate(
            zip(parents, (SECOND, THIRD), strict=True)
        ):
            children.append(
                Popen(
                    [
                        sys.executable,
                        "-m",
                        "tests.regression.p0130_harness",
                        str(tmp_path),
                        str(jobs_dir),
                        kind,
                        parent,
                        str(index),
                        fallback,
                    ],
                    stdout=PIPE,
                    stderr=PIPE,
                    text=True,
                )
            )
        for index in range(2):
            wait_for_file(tmp_path / f"ready-{index}")
        assert not ledger_file(jobs_dir, f"{kind}_{FIRST}").exists()
        (tmp_path / "release").touch()
        identifiers = []
        for child in children:
            out, err = child.communicate(timeout=20)
            assert child.returncode == 0, err
            identifiers.append(out.strip())
        assert sorted(
            (tmp_path / f"claimed-{index}").read_text() for index in range(2)
        ) == ["False", "True"]
        return identifiers
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


def _process(
    barrier: str, root: str, kind: str, parent: str, index: str, fallback: str
) -> None:
    from lizystudio.services._id_ledger import IdLedger

    jobs_dir = Path(root)
    path = Path(barrier)
    target = ledger_file(jobs_dir, f"{kind}_{FIRST}")
    open_file = os.open

    def gated_open(filename, *args, **kwargs):
        if os.fsdecode(filename) == str(target):
            (path / f"ready-{index}").touch()
            wait_for_file(path / "release")
        return open_file(filename, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        drawn = candidate_ids(patch, kind, FIRST, fallback)
        claim = IdLedger.claim

        def gated_claim(self: IdLedger, identifier: str) -> bool:
            # The import can call claim for existing directories. Synchronize
            # the ledger file's open for the first draw after import.
            if drawn == [FIRST] and identifier == f"{kind}_{FIRST}":
                with pytest.MonkeyPatch.context() as gate:
                    gate.setattr(os, "open", gated_open)
                    won = claim(self, identifier)
                (path / f"claimed-{index}").write_text(str(won))
                return won
            return claim(self, identifier)

        patch.setattr(IdLedger, "claim", gated_claim)
        if kind == "job":
            print(JobStore(jobs_dir).create(**job_args()).job_id)
        else:
            print(new_inference(InferenceStore(jobs_dir), parent).inf_id)


if __name__ == "__main__":
    _process(*sys.argv[1:])
