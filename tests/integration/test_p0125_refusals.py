"""Different data is refused before a real Tune is relaunched (P-0125).

Acceptance criteria 1 and 2 on real checkpoints and studies. The counts of the
steps a refusal must not reach are in
``tests/regression/test_reg_0625_relaunch_data_mismatch.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.p0125_support import (
    KINDS,
    ROUTES,
    Kind,
    RelaunchEnv,
    assert_mismatch,
    body_of,
    different,
    files_of,
    finish,
    load,
    store_of,
    write_data,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("route", ROUTES)
def test_the_job_its_checkpoint_and_its_study_stay_as_they_were(
    route: str, kind: Kind, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    parent = env.parent(route)
    other = write_data(tmp_path / "other.parquet", different(env.frame, kind))
    url = f"/api/jobs/{parent.job_id}/{route}"

    with env.app() as client:
        store = store_of(client)
        job_dir = store.job_dir(parent.job_id)
        files = files_of(job_dir)
        assert {"model.pkl", "optuna.db", "meta.json"} <= set(files)
        load(client, other)

        refused = client.post(url, json=body_of(route))

        assert_mismatch(refused, filename="train.parquet", rows=300, columns=4)
        assert files_of(job_dir) == files
        assert store.active_job_id == (parent.job_id if route == "unpause" else None)
        assert [job.job_id for job in store.list()] == [parent.job_id]
        assert (env.trainings, env.tunings) == (0, 0)

        load(client, env.data)
        done = finish(client, client.post(url, json=body_of(route)))
    assert done["status"] == "completed", done["error"]
