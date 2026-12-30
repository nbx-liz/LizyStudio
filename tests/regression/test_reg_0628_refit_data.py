"""P-0142 Re-fit reads, authorises and validates the job's data before writing."""

from __future__ import annotations

import os
import shutil
from copy import deepcopy
from dataclasses import replace
from gzip import BadGzipFile
from pathlib import Path

import pytest

from lizystudio import security
from lizystudio.api.errors import PathNotFoundError
from lizystudio.services import data
from lizystudio.services.jobs import Job
from tests.regression.p0119_harness import Env, env, join_worker
from tests.regression.test_reg_0628_refit import (
    URL,
    assert_equal_config,
    assert_refused,
    other_inputs,
    refit,
    seed_job,
)
from tests.regression.test_reg_0843_workspace_lock import state, uploads

__all__ = ["env", "uploads"]


def test_changed_value_gets_a_new_data_ref(env: Env) -> None:
    job = seed_job(env)
    other_inputs(env)
    path = Path(job.data_ref.path)
    path.write_text(path.read_text().replace("0,20,0\n", "0,777,0\n", 1))

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    assert response.json()["data"] == "loaded_changed"
    assert_equal_config(env, job.config, str(path))
    preview = env.client.get(f"{URL}/data/preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["data"][0]["age"] == 777
    assert env.ws.data_ref.shape == job.data_ref.shape
    expected = data.make_data_ref(
        data.load_dataframe(str(path)),
        source_type="path",
        path=str(path),
        filename=path.name,
    )
    assert env.ws.data_ref.fingerprint == expected.fingerprint
    assert env.ws.data_ref.fingerprint != job.data_ref.fingerprint

    fit = env.client.post(f"{URL}/fit")
    assert fit.status_code == 200, fit.text
    join_worker(env.client)
    assert env.status(fit.json()["job_id"]) == "completed"


def test_refit_reads_and_stores_the_resolved_path(env: Env) -> None:
    """Using the job's path would select the wrong reader or store the link."""
    original = env.ws.data_ref
    target = Path(original.path).resolve()
    link = env.tmp_path / "linked_data.parquet"
    link.symlink_to(target)
    job = seed_job(env, data_ref=replace(original, path=str(link)))
    other_inputs(env)

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    assert response.json()["data"] == "loaded"
    assert env.ws.data_ref.path == str(target)
    assert_equal_config(env, job.config, str(target))


@pytest.mark.parametrize(
    "kind", ["removed", "outside", "hidden", "untracked_upload", "unreadable"]
)
def test_unavailable_file(env: Env, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    original = env.ws.data_ref
    path = Path(original.path)
    other_inputs(env)
    if kind == "removed":
        path.unlink()
    elif kind == "outside":
        allowed = env.tmp_path / "allowed"
        allowed.mkdir()
        link = allowed / "outside.csv"
        link.symlink_to(path)
        path = link
        monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", allowed)
    elif kind == "hidden":
        hidden = env.tmp_path / ".hidden"
        hidden.mkdir()
        path = Path(shutil.copyfile(path, hidden / path.name))
    elif kind == "unreadable":
        path.chmod(0)
        if os.access(path, os.R_OK):
            pytest.skip("the current user can read a file with mode 0")

    source_type = "upload" if kind == "untracked_upload" else "path"
    job = seed_job(
        env,
        data_ref=replace(original, path=str(path), source_type=source_type),
    )
    before = state(env)

    response = refit(env, job.job_id)

    assert_refused(env, response, 409, "JOB_DATA_UNAVAILABLE", before)
    assert job.data_ref.filename in response.json()["detail"]


def _upload_job(env: Env, uploads: Path) -> Job:
    filename = "original-name.csv"
    content = Path(env.ws.data_ref.path).read_bytes()
    response = env.client.post(
        f"{URL}/data/upload", files={"file": (filename, content, "text/csv")}
    )
    assert response.status_code == 200, response.text
    job = seed_job(env)
    assert Path(job.data_ref.path).parent == uploads
    return job


def test_upload_is_unavailable_after_reset(env: Env, uploads: Path) -> None:
    job = _upload_job(env, uploads)
    env.reset()
    assert not Path(job.data_ref.path).exists()
    other_inputs(env)
    before = state(env)

    response = refit(env, job.job_id)

    assert_refused(env, response, 409, "JOB_DATA_UNAVAILABLE", before)
    assert job.data_ref.filename in response.json()["detail"]


def test_tracked_upload_keeps_its_original_name(env: Env, uploads: Path) -> None:
    job = _upload_job(env, uploads)
    other_inputs(env)

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    assert response.json()["data"] == "loaded"
    assert_equal_config(env, job.config, job.data_ref.path)
    assert env.ws.data_ref.source_type == "upload"
    assert env.ws.data_ref.filename == "original-name.csv"


def test_tracked_upload_outside_allowed_root(
    env: Env, uploads: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _upload_job(env, uploads)
    other_inputs(env)
    allowed = env.tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", allowed)
    with pytest.raises(PathNotFoundError, match="within allowed root"):
        security.resolve_user_path(Path(job.data_ref.path))

    response = refit(env, job.job_id)

    assert response.status_code == 200, response.text
    assert response.json()["data"] == "loaded"
    assert env.ws.data_ref.source_type == "upload"
    assert env.ws.data_ref.filename == "original-name.csv"


@pytest.mark.parametrize(
    "kind", ["empty_csv", "large_csv", "large_parquet", "bad_gzip", "damaged_parquet"]
)
def test_invalid_file(env: Env, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    original = env.ws.data_ref
    path = Path(original.path)
    if kind in ("large_parquet", "damaged_parquet"):
        path = path.with_suffix(".parquet")
        dataframe = env.ws.dataframe
        if kind == "damaged_parquet":
            dataframe = dataframe.head(50)
        dataframe.to_parquet(path)
    elif kind == "bad_gzip":
        path = path.with_suffix(".csv.gz")
    job = seed_job(env, data_ref=replace(original, path=str(path), filename=path.name))
    other_inputs(env)
    before = state(env)
    if kind == "empty_csv":
        path.write_text("")
    elif kind == "bad_gzip":
        path.write_bytes(b"not gzip")
        with pytest.raises(BadGzipFile) as error:
            data.load_dataframe(str(path))
        assert error.value.errno is None
    elif kind == "damaged_parquet":
        # Overwrite column bytes while leaving the Parquet footer intact.
        with path.open("r+b") as file:
            file.seek(60)
            file.write(b"\xff" * 40)
        with pytest.raises(OSError) as error:
            data.load_dataframe(str(path))
        assert error.value.errno is None
    else:
        monkeypatch.setenv("LIZYSTUDIO_MAX_DF_MEMORY", "1")
        if kind == "large_csv":
            monkeypatch.setattr(data, "CHUNKED_LOAD_THRESHOLD_BYTES", 0)

    assert_refused(env, refit(env, job.job_id), 400, "FILE_INVALID", before)


def test_validation_uses_the_rows_read_for_the_job(env: Env) -> None:
    config = deepcopy(env.config)
    config["split"]["n_splits"] = 10
    job = seed_job(env, config=config)
    other_inputs(env)
    before = state(env)
    path = Path(job.data_ref.path)
    lines = path.read_text().splitlines(keepends=True)
    path.write_text("".join(lines[:7]))
    assert len(env.ws.dataframe) >= 10

    response = refit(env, job.job_id)

    assert_refused(env, response, 422, "VALIDATION_ERROR", before)
    assert response.json()["validation_errors"][0]["path"] == "split.n_splits"
