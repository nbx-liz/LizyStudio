"""O3: the established missing-job, conflict and no-data answers survive."""

from pathlib import Path

import pytest

from tests.p0125_support import RelaunchEnv, files_of, load, store_of
from tests.regression.p0119_harness import join_worker

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("case", ["missing", "parent_locked", "slot_held", "no_data"])
def test_resume_preserves_admission_answers(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    parent = env.parent("resume")
    with env.app() as client:
        store = store_of(client)
        before = files_of(store.job_dir(parent.job_id))
        if case != "no_data":
            load(client, env.data)
        if case == "missing":
            response = client.post("/api/jobs/job_missing/resume", json={})
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "JOB_NOT_FOUND"
        elif case == "parent_locked":
            assert store.acquire_parent_lock(parent.job_id, "held_child")
            response = client.post(f"/api/jobs/{parent.job_id}/resume", json={})
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "PARENT_LOCKED"
            assert store.get_locked_child(parent.job_id) == "held_child"
            assert store.get_child_job_ids(parent.job_id) == []
            store.release_parent_lock(parent.job_id)
        elif case == "slot_held":
            holder = store.create_and_claim_active(
                backend_name=parent.backend_name,
                config=parent.config,
                data_ref=parent.data_ref,
                job_type="tune",
            )
            assert holder is not None
            response = client.post(f"/api/jobs/{parent.job_id}/resume", json={})
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "JOB_CONFLICT"
            assert store.active_job_id == holder.job_id
            assert store.get_locked_child(parent.job_id) is None
        else:
            response = client.post(f"/api/jobs/{parent.job_id}/resume", json={})
            assert response.status_code == 200
            join_worker(client)
            child = store.get(response.json()["job_id"])
            assert child is not None and child.status == "failed"
            assert child.error == "No data loaded in workspace; cannot re-tune"
            assert store.get_locked_child(parent.job_id) is None
            assert store.active_job_id is None
        assert files_of(store.job_dir(parent.job_id)) == before
