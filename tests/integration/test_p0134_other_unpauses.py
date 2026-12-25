"""P-0134 rows 4 and 7: preserve the refusal and cancel admission rules."""

from pathlib import Path

import pytest

from lizystudio.api import jobs as jobs_api
from tests.p0118_support import study_of
from tests.p0125_support import RelaunchEnv, store_of
from tests.p0126_support import Children, needs_proc
from tests.p0134_support import (
    WAIT,
    assert_status,
    await_route_gate,
    child_app,
    disarm,
    lineage_of,
    pause_child,
    pause_child_without_study,
)
from tests.regression.p0119_harness import Call, Gate, app_parts, join_worker

pytestmark = [pytest.mark.integration, needs_proc]


def test_finished_trial_without_sidecar_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    children = Children(tmp_path, monkeypatch)
    with child_app(env, children) as client:
        job_id = pause_child(client, children, point="train")
        store = store_of(client)
        job = store.get(job_id)
        assert job is not None
        lineage = lineage_of(client, job_id)
        assert lineage.state == "open"
        (round_record,) = lineage.rounds
        assert round_record.n_finished == 1
        before = study_of(store, job).trials
        assert len(before) == 1
        assert before[0].state.is_finished()
        (store.job_dir(job_id) / "model_meta.json").unlink()
        previous = children.all()
        trainings = children.events().count("train")
        assert trainings > 0
        ws, _, _ = app_parts(client)
        worker = ws.previous_job_thread()
        disarm(children)

        res = client.post(f"/api/jobs/{job_id}/unpause")

        assert res.status_code == 400, res.text
        error = res.json()["error"]
        assert error["code"] == "PICKLE_INCOMPATIBLE"
        assert error["details"]["kind"] == "missing_meta"
        join_worker(client, timeout=WAIT)
        assert_status(client, job_id, "paused")
        assert ws.previous_job_thread() is worker
        assert children.all() == previous
        assert children.events().count("train") == trainings
        assert study_of(store, job).trials == before


def test_cancel_wins_against_second_unpause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    children = Children(tmp_path, monkeypatch)
    with child_app(env, children) as client:
        job_id = pause_child_without_study(client, children)
        pause_child_without_study(client, children, job_id)
        previous = children.all()
        ws, store, _ = app_parts(client)
        worker = ws.previous_job_thread()
        disarm(children)

        gate = Gate(timeout=WAIT)
        monkeypatch.setattr(
            jobs_api, "start_tune_async", gate.wrap(jobs_api.start_tune_async)
        )
        call = Call(lambda: client.post(f"/api/jobs/{job_id}/unpause"))
        cancel: Call | None = None
        try:
            await_route_gate(gate, call)
            cancel = Call(lambda: client.post(f"/api/jobs/{job_id}/cancel"))
            res = cancel.result(timeout=30)
            assert res.status_code == 200, res.text
            assert res.json() == {"status": "cancelled"}
            assert_status(client, job_id, "cancelled")
        finally:
            gate.release.set()
            try:
                answer = call.result(timeout=WAIT)
            finally:
                if cancel is not None:
                    cancel.result(timeout=WAIT)

        assert answer.status_code == 400, answer.text
        assert answer.json()["error"]["code"] == "JOB_NOT_PAUSED"
        assert gate.calls == 1
        join_worker(client, timeout=WAIT)
        assert_status(client, job_id, "cancelled")
        assert ws.previous_job_thread() is worker
        assert children.all() == previous
        assert children.events().count("train") == 0
        assert store.active_job_id is None
