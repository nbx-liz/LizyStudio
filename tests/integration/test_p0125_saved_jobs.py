"""Jobs saved before P-0125 are compared by the formula that made them.

Acceptance criterion 4 at the API: a 0.24 job without ``n1:`` relaunches on its
own data and is refused on other values; a 0.21 job answers what it did before.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from tests.p0118_support import MODES, Mode
from tests.p0125_support import (
    ROUTES,
    RelaunchEnv,
    as_saved_before_p0125,
    assert_mismatch,
    body_of,
    copy_job,
    different,
    finish,
    load,
    old_fingerprint,
    store_of,
    write_data,
)

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_LEGACY_JOBS = _FIXTURES / "lizyml021" / "jobs"
_LEGACY_DATA = _FIXTURES / "lizyml" / "binary_no_cal" / "data.csv"
_TUNED_021, _PAUSED_021 = "job_b957fd80", "job_a598af37"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("route", ROUTES)
def test_a_job_with_an_old_fingerprint_relaunches_on_its_own_data_only(
    route: str, mode: Mode, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    parent = env.parent(route)
    as_saved_before_p0125(env.jobs_dir, parent.job_id, env.frame)
    other = write_data(tmp_path / "other.parquet", different(env.frame, "values"))
    url = f"/api/jobs/{parent.job_id}/{route}"

    with env.app(mode) as client:
        load(client, other)
        refused = client.post(url, json=body_of(route))
        assert_mismatch(refused, filename="train.parquet", rows=300, columns=4)

        load(client, env.data)
        done = finish(client, client.post(url, json=body_of(route)))
        finished = store_of(client).get(done["job_id"])

    assert done["status"] == "completed", done["error"]
    # A child inherits the reference as it was saved.
    assert finished is not None
    assert finished.data_ref.fingerprint == old_fingerprint(env.frame)


@pytest.mark.parametrize("same", [True, False])
@pytest.mark.parametrize("route", ROUTES)
def test_a_021_job_is_refused_for_its_version_on_any_data(
    route: str, same: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    job_id = _PAUSED_021 if route == "unpause" else _TUNED_021
    meta_path = copy_job(_LEGACY_JOBS / job_id, env.jobs_dir) / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["status"] = ROUTES[route]  # no 0.21 fixture is a failed Tune
    meta_path.write_text(json.dumps(meta))
    frame = pd.read_csv(_LEGACY_DATA)
    loaded = frame if same else different(frame, "values", "Fare")
    data = write_data(tmp_path / "data.csv", loaded)

    with env.app() as client:
        load(client, data)
        res = client.post(f"/api/jobs/{job_id}/{route}", json=body_of(route))

    assert res.status_code == 400, res.text
    assert res.json()["error"]["code"] == "PICKLE_INCOMPATIBLE"
