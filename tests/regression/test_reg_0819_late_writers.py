"""P-0130 launch rollback and stale-writer interleavings."""

import pytest

from lizystudio.api.errors import JobNotFoundError
from lizystudio.services import inference, training
from lizystudio.services.inference import InferenceStore
from lizystudio.services.jobs import JobStore
from tests.p0137_support import ObservedDelete
from tests.regression.p0119_harness import (
    Call,
    Gate,
    env,
    join_worker,
    seed_persisted_job,
)
from tests.regression.p0130_harness import (
    FIRST,
    SECOND,
    THIRD,
    assert_saved,
    candidate_ids,
    files_under,
    job_args,
    ledger_file,
    predict,
    reaper,
    run_while_held,
)

__all__ = ["env", "reaper"]


def _tune_parent(env, status="completed"):
    parent = seed_persisted_job(
        env.store,
        job_type="tune",
        status=status,
        config=env.config,
        data_ref=env.ws.data_ref,
    )
    (env.store.job_dir(parent.job_id) / "model.pkl").write_bytes(b"checkpoint")
    if status == "failed":
        (env.store.job_dir(parent.job_id) / "optuna.db").write_bytes(b"study")
        (env.store.job_dir(parent.job_id) / "model_meta.json").write_text("{}")
    return parent.job_id


def test_inference_writer_after_parent_delete(
    tmp_path, tmp_jobs_dir, monkeypatch, reaper
):
    store = JobStore(tmp_jobs_dir)
    job = store.create(**job_args())
    candidate_ids(monkeypatch, "inf", FIRST)
    old = predict(store, job, tmp_path)
    assert_saved(tmp_jobs_dir, old)

    gate = Gate()
    attempts = []
    seam = "_compute_inference_metrics"
    compute = getattr(inference, seam)

    def delayed_write(*args, **kwargs):
        result = compute(*args, **kwargs)
        gate.hold()
        attempts.append(seam)
        return result

    drawn = candidate_ids(monkeypatch, "inf", FIRST, SECOND)

    def delete():
        assert store.delete(job.job_id) == [job.job_id]
        assert not store.job_dir(job.job_id).exists()

    with monkeypatch.context() as patch:
        patch.setattr(inference, seam, delayed_write)
        with pytest.raises(JobNotFoundError):
            run_while_held(gate, lambda: predict(store, job, tmp_path, 3), delete)
    assert attempts == [seam]
    assert not store.job_dir(job.job_id).exists()
    assert drawn == []
    surviving = store.create(**job_args())
    new = predict(store, surviving, tmp_path, 3)
    assert new.inf_id == f"inf_{SECOND}"
    assert drawn == [FIRST, SECOND]
    assert_saved(tmp_jobs_dir, new)
    assert InferenceStore(tmp_jobs_dir).list_all() == [new]
    assert ledger_file(tmp_jobs_dir, old.inf_id).is_file()


@pytest.mark.integration
class TestLateWritersHttp:
    @pytest.mark.parametrize("mode", ["retune", "resume"])
    @pytest.mark.parametrize("reopen", [False, True], ids=["same-store", "reopened"])
    def test_launch_rollback_does_not_free_id(self, env, monkeypatch, mode, reopen):
        parent_id = _tune_parent(env, "completed" if mode == "retune" else "failed")
        old_id = f"job_{FIRST}"
        gate = Gate()
        rolled_back = []
        delete = env.store.delete

        def fail_rebind(parent, placeholder, child):
            assert (parent, child) == (parent_id, old_id)
            assert env.store.get(child) is not None
            return False

        def record_rollback(job_id, **kwargs):
            removed = delete(job_id, **kwargs)
            rolled_back.extend(removed)
            return removed

        monkeypatch.setattr(env.store, "rebind_parent_lock", fail_rebind)
        monkeypatch.setattr(env.store, "delete", record_rollback)
        candidate_ids(monkeypatch, "job", FIRST)
        response = env.post(
            f"/api/jobs/{parent_id}/{mode}",
            json={} if mode == "resume" else {"n_trials": 1},
        )
        assert response.status_code == 409, response.text
        assert rolled_back == [old_id]
        assert not env.store.job_dir(old_id).exists()

        creator = JobStore(env.store.jobs_dir) if reopen else env.store
        drawn = candidate_ids(monkeypatch, "job", FIRST, SECOND)
        new = run_while_held(
            gate,
            lambda: (gate.hold(), creator.create(**job_args()))[1],
            lambda: _assert_deleted(creator, old_id),
        )
        assert new.job_id == f"job_{SECOND}"
        assert drawn == [FIRST, SECOND]

    @pytest.mark.parametrize(
        "writer", ["write_results", "commit", "admit", "settle_reservation"]
    )
    def test_deleted_child_writer_cannot_reach_new_job(self, env, monkeypatch, writer):
        parent_id = _tune_parent(env)
        store = env.store
        child_id = f"job_{FIRST}"
        gate = Gate()
        invoke = getattr(store, writer)
        attempted = []
        active_writer = writer in {"write_results", "commit"}

        def gated(key, *args, **kwargs):
            job_id = key.job_id if active_writer else key
            if job_id == child_id:
                if not gate.reached.is_set() and active_writer:
                    token = args[0] if writer == "write_results" else key
                    assert token is not None and store.is_live(token)
                gate.hold()
                attempted.append(job_id)
            return invoke(key, *args, **kwargs)

        def fail_launch(**kwargs):
            raise training.PreviousJobStillRunningError(
                "controlled pre-admission failure"
            )

        monkeypatch.setattr(store, writer, gated)
        if writer == "settle_reservation":
            monkeypatch.setattr(training, "start_retune_async", fail_launch)

        candidate_ids(monkeypatch, "job", FIRST)
        request = Call(
            lambda: env.post(f"/api/jobs/{parent_id}/retune", json={"n_trials": 1})
        )
        observation = None
        try:
            gate.wait_reached()
            if active_writer:
                assert store.active_job_id == child_id
                observation = ObservedDelete(monkeypatch, store, [parent_id, child_id])
                delete = observation.begin(
                    env.client, f"/api/jobs/{parent_id}?cascade=true"
                )
                observation.assert_waiting()
            else:
                assert env.status(child_id) == "pending"
                response = env.client.delete(f"/api/jobs/{child_id}")
                assert response.status_code == 200, response.text
                assert store.active_job_id is None

                _assert_deleted(store, child_id)
            drawn = candidate_ids(monkeypatch, "job", FIRST, SECOND, THIRD)
            new = store.create(**job_args())
            victim = store.job_dir(new.job_id)
            before = files_under(victim)
        finally:
            gate.release.set()
            if observation is not None:
                observation.wait.release.set()
        response = request.result()
        join_worker(env.client)
        if observation is not None:
            deleted = delete.result()
            assert deleted.status_code == 200, deleted.text
            assert set(deleted.json()["removed_job_ids"]) == {parent_id, child_id}
            assert not store.job_dir(parent_id).exists()
            _assert_deleted(store, child_id)
        assert attempted and attempted[0] == child_id
        assert new.job_id == f"job_{SECOND}"
        assert drawn == [FIRST, SECOND]
        assert response.status_code == (200 if active_writer else 409), response.text
        assert files_under(victim) == before
        assert env.status(new.job_id) == "pending"
        assert store.active_job_id is None

        if active_writer:
            retried = candidate_ids(monkeypatch, "job", FIRST, THIRD)
        follow_up = env.post("/api/workspace/fit")
        assert follow_up.status_code == 200, follow_up.text
        follow_up_id = follow_up.json()["job_id"]
        join_worker(env.client)
        assert follow_up_id == f"job_{THIRD}"
        if active_writer:
            assert retried == [FIRST, THIRD]
        assert env.status(follow_up_id) == "completed"
        assert store.active_job_id is None


def _assert_deleted(store, job_id):
    assert not store.job_dir(job_id).exists()
