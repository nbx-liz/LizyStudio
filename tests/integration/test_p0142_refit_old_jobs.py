"""Re-fit uses the input records and Tune values from older lizyml jobs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from lizystudio.services._job_metadata import read_job_json
from lizystudio.services.data import load_dataframe, make_data_ref
from tests.regression.p0119_harness import Env, env
from tests.regression.test_reg_0628_refit import assert_equal_config, refit

__all__ = ["env"]

pytestmark = pytest.mark.integration
_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_LEGACY_DATA = _FIXTURES / "lizyml" / "binary_no_cal" / "data.csv"


@pytest.mark.parametrize(
    ("version", "fit_id", "tune_id"),
    [
        ("lizyml015", "job_1802e487", "job_92ea6d27"),
        ("lizyml020", "job_cc625b97", "job_e1afdffa"),
        ("lizyml021", "job_dbf2caf8", "job_b957fd80"),
        ("lizyml024", "job_6ee7c5f4", "job_01d4ab97"),
    ],
    ids=["0.15", "0.20", "0.21", "0.24"],
)
def test_refit_old_fit_and_tune(
    env: Env, version: str, fit_id: str, tune_id: str
) -> None:
    """Copying the job's data_ref would keep its legacy fingerprint."""
    data_path = env.tmp_path / "legacy_data.csv"
    shutil.copyfile(_LEGACY_DATA, data_path)
    used_path = str(data_path.resolve())
    expected_data_ref = make_data_ref(
        load_dataframe(used_path),
        source_type="path",
        path=used_path,
        filename=data_path.name,
    )
    for job_id, outcome in ((fit_id, "loaded"), (tune_id, "kept")):
        source = _FIXTURES / version / "jobs" / job_id
        shutil.copytree(source, env.store.jobs_dir / job_id)
        meta_path = env.store.path_for(job_id, "meta")
        row = json.loads(meta_path.read_text())
        assert row["status"] == "completed"
        row["data_ref"]["path"] = str(data_path)
        meta_path.write_text(json.dumps(row))

        expected = row["config"]
        if job_id == tune_id:
            result = read_job_json(env.store.path_for(job_id, "tune_result"))
            expected["model"]["params"].update(result["best_params"])
            expected["training"]["early_stopping"]["inner_valid_explicit"] = False

        response = refit(env, job_id)

        assert response.status_code == 200, response.text
        assert_equal_config(env, expected, used_path)
        assert response.json()["data"] == outcome
        assert env.ws.data_ref.fingerprint == expected_data_ref.fingerprint
        recorded_fingerprint = row["data_ref"]["fingerprint"]
        if version == "lizyml024":
            assert recorded_fingerprint == expected_data_ref.fingerprint
        else:
            assert not recorded_fingerprint.startswith("n1:")
            assert recorded_fingerprint != expected_data_ref.fingerprint
