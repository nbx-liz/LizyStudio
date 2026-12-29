"""User path restrictions at the API entry points."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import lizystudio.security as security
from lizystudio.api.errors import StudioError
from lizystudio.backends.types import DataRef
from lizystudio.services import data as data_service
from lizystudio.services import inference as inference_service
from tests.lifecycle_seed import seed_job

pytestmark = pytest.mark.integration


@pytest.fixture()
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "files"
    directory.mkdir()
    monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", directory)
    return directory


def test_hidden_directory_listing(client: TestClient, root: Path) -> None:
    hidden = root / ".private"
    hidden.mkdir()
    (hidden / "data.csv").write_text("x,y\n1,2\n")
    visible = root / "visible"
    visible.mkdir()
    (visible / "data.csv").write_text("x,y\n1,2\n")
    refused = client.get("/api/files", params={"path": str(hidden)})
    assert refused.json() == {"path": str(hidden), "parent": None, "entries": []}
    accepted = client.get("/api/files", params={"path": str(visible)})
    assert accepted.json()["entries"][0]["name"] == "data.csv"


def test_hidden_data_path(client: TestClient, root: Path) -> None:
    hidden = root / ".data.csv"
    hidden.write_text("x,y\n1,2\n")
    visible = root / "data.csv"
    visible.write_text("x,y\n1,2\n")
    refused = client.post("/api/workspace/data/path", json={"path": str(hidden)})
    assert refused.status_code == 400
    assert refused.json()["code"] == "PATH_NOT_FOUND"
    assert "LIZYSTUDIO_FILES_ROOT" in refused.json()["detail"]
    accepted = client.post("/api/workspace/data/path", json={"path": str(visible)})
    assert accepted.json()["data_ref"]["path"] == str(visible)


def test_listing_filters_before_metadata(
    client: TestClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hidden = root / ".hidden"
    hidden.mkdir()
    (hidden / "data.csv").write_text("x,y\n1,2\n")
    visible = root / "data.csv"
    visible.write_text("x,y\n1,2\n")
    refused = root / "alias.csv"
    refused.symlink_to(hidden / "data.csv")
    outside = root.parent / "other.csv"
    outside.write_text("x,y\n1,2\n")
    outside_alias = root / "outside.csv"
    outside_alias.symlink_to(outside)
    allowed = root / "visible.csv"
    allowed.symlink_to(visible)
    dot_alias = root / ".visible.csv"
    dot_alias.symlink_to(visible)

    touched = []
    for name in ("is_file", "is_dir", "stat"):
        original = getattr(Path, name)

        def counted(
            path: Path,
            *args: Any,
            original: Any = original,
            name: str = name,
            **kwargs: Any,
        ) -> Any:
            if path in {hidden, refused, dot_alias, outside_alias}:
                touched.append((path, name))
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, name, counted)

    response = client.get("/api/files", params={"path": str(root)})
    assert {entry["name"] for entry in response.json()["entries"]} == {
        "data.csv",
        "visible.csv",
    }
    assert touched == []


def test_hidden_root_and_visible_target(
    client: TestClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected_root = root / ".selected"
    selected_root.mkdir()
    data = selected_root / "data.csv"
    data.write_text("x,y\n1,2\n")
    alias = selected_root / ".alias.csv"
    alias.symlink_to(data)
    monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", selected_root)
    response = client.post("/api/workspace/data/path", json={"path": str(alias)})
    assert response.json()["data_ref"]["path"] == str(data)
    listing = client.get("/api/files", params={"path": str(selected_root)})
    assert listing.status_code == 200
    assert [entry["name"] for entry in listing.json()["entries"]] == ["data.csv"]


def test_resolution_failures(root: Path) -> None:
    loop = root / "loop"
    loop.symlink_to(loop)
    outside = root.parent / "outside.csv"
    outside.write_text("x,y\n1,2\n")
    alias = root / "alias.csv"
    alias.symlink_to(outside)
    valid = root / "data.csv"
    valid.write_text("x,y\n1,2\n")
    for candidate in (loop, alias, root / "invalid\0name"):
        with pytest.raises(StudioError) as exc:
            security.resolve_user_path(candidate)
        assert exc.value.code == "PATH_NOT_FOUND"
        assert exc.value.status_code == 400
        assert "LIZYSTUDIO_FILES_ROOT" in exc.value.message
        assert "allowed root" in exc.value.message
        assert str(outside) not in exc.value.message
        assert security.resolve_user_path(valid) == valid


@pytest.fixture()
def fitted_job(client: TestClient, root: Path) -> tuple[str, pd.DataFrame]:
    fixture = Path(__file__).parent / "fixtures" / "lizyml" / "binary_no_cal"
    frame = pd.read_csv(fixture / "data.csv")
    config = json.loads((fixture / "config.json").read_text())
    backend = client.app.state.workspace.backend
    model = backend.create_model(config, frame)
    fit_result = backend.fit(model)
    model_path = backend.export_model(model, str(root / "model"))
    job_store = client.app.state.job_store
    job = job_store.create(
        backend_name="lizyml",
        config=config,
        data_ref=DataRef(
            source_type="path",
            path="data.csv",
            filename="data.csv",
            fingerprint="test",
            shape=frame.shape,
        ),
        job_type="fit",
    )
    job.status = "completed"
    job.fit_result = fit_result
    job.model_path = model_path
    seed_job(job_store, job)
    return job.job_id, frame


@pytest.mark.parametrize("chunked", [False, True], ids=["direct", "chunked"])
def test_inference_submitted_format(
    client: TestClient,
    root: Path,
    fitted_job: tuple[str, pd.DataFrame],
    monkeypatch: pytest.MonkeyPatch,
    chunked: bool,
) -> None:
    job_id, frame = fitted_job
    parquet = root / "parquet_data"
    frame.to_parquet(parquet)
    gzip = root / "gzip_data"
    frame.to_csv(gzip, compression="gzip", index=False)
    hidden = root / ".data.csv"
    frame.to_csv(hidden, index=False)

    def infer(path: Path) -> Any:
        return client.post(
            "/api/inference/run",
            json={"job_id": job_id, "data": {"source_type": "path", "path": str(path)}},
        )

    denied = infer(hidden)
    assert denied.status_code == 400
    assert denied.json()["error"]["code"] == "PATH_NOT_FOUND"
    assert str(hidden) not in denied.json()["error"]["message"]
    assert client.get("/api/inference/history", params={"job_id": job_id}).json() == []

    def assert_prediction(response: Any, alias: Path) -> None:
        assert response.status_code == 200, response.text
        inf_id = response.json()["inf_id"]
        records = client.get("/api/inference/history", params={"job_id": job_id}).json()
        record = next(item for item in records if item["inf_id"] == inf_id)
        assert record["data_ref"]["path"] == str(alias)
        assert record["data_ref"]["filename"] == alias.name
        assert record["data_ref"]["shape"] == list(frame.shape)
        predictions = client.get(
            f"/api/inference/{inf_id}/predictions", params={"job_id": job_id}
        )
        assert predictions.status_code == 200, predictions.text
        assert predictions.json()["total_rows"] == len(frame)

    assert 0 < gzip.stat().st_size <= data_service.CHUNKED_LOAD_THRESHOLD_BYTES
    if chunked:
        monkeypatch.setattr(data_service, "CHUNKED_LOAD_THRESHOLD_BYTES", 0)
    for filename, target in (("input.parquet", parquet), ("input.csv.gz", gzip)):
        alias = root / filename
        alias.symlink_to(target)
        assert_prediction(infer(alias), alias)

    # Exercise the returned-path contract using two generated data files.
    # The submitted alias changes after validation, while the opened
    # dataframe must still come from the validated location.
    data = root / "stable.csv"
    frame.to_csv(data, index=False)
    if not chunked:
        assert 0 < data.stat().st_size <= data_service.CHUNKED_LOAD_THRESHOLD_BYTES
    other = root.parent / "other.csv"
    frame.iloc[:-1].to_csv(other, index=False)
    alias = root / "changing.csv"
    alias.symlink_to(data)
    original_resolve = security.resolve_user_path

    def resolve_then_change(path: Path) -> Path:
        resolved = original_resolve(path)
        if path == alias:
            alias.unlink()
            alias.symlink_to(other)
        return resolved

    with monkeypatch.context() as patch:
        patch.setattr("lizystudio.api.inference.resolve_user_path", resolve_then_change)
        result = infer(alias)
    assert alias.readlink() == other
    assert_prediction(result, alias)


def test_inference_direct_gzip_uses_checked_path(
    client: TestClient,
    root: Path,
    fitted_job: tuple[str, pd.DataFrame],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id, frame = fitted_job
    checked = root / "gzip_data"
    frame.to_csv(checked, compression="gzip", index=False)
    other = root.parent / "other_gzip_data"
    frame.iloc[:-1].to_csv(other, compression="gzip", index=False)
    assert 0 < checked.stat().st_size <= data_service.CHUNKED_LOAD_THRESHOLD_BYTES
    assert len(pd.read_csv(checked, compression="gzip")) == len(frame)
    assert len(pd.read_csv(other, compression="gzip")) == len(frame) - 1

    alias = root / "input.csv.gz"
    alias.symlink_to(checked)
    original_load = inference_service.load_dataframe
    calls = 0

    def load_after_change(*args: Any, **kwargs: Any) -> pd.DataFrame:
        nonlocal calls
        calls += 1
        if calls == 1:
            alias.unlink()
            alias.symlink_to(other)
        return original_load(*args, **kwargs)

    monkeypatch.setattr(inference_service, "load_dataframe", load_after_change)
    response = client.post(
        "/api/inference/run",
        json={"job_id": job_id, "data": {"source_type": "path", "path": str(alias)}},
    )
    assert calls == 1
    assert response.status_code == 200, response.text
    inf_id = response.json()["inf_id"]
    records = client.get("/api/inference/history", params={"job_id": job_id}).json()
    record = next(item for item in records if item["inf_id"] == inf_id)
    assert record["data_ref"]["path"] == str(alias)
    assert record["data_ref"]["filename"] == alias.name
    assert record["data_ref"]["shape"] == list(frame.shape)
    predictions = client.get(
        f"/api/inference/{inf_id}/predictions", params={"job_id": job_id}
    )
    assert predictions.status_code == 200, predictions.text
    assert predictions.json()["total_rows"] == len(frame)


def test_export_destination_checks(
    client: TestClient,
    root: Path,
    fitted_job: tuple[str, pd.DataFrame],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id, _ = fitted_job
    endpoint = f"/api/jobs/{job_id}/export"

    def export(kind: str, path: Path) -> Any:
        return client.post(
            endpoint, json={"export_type": kind, "output_path": str(path)}
        )

    clean = root / "clean"
    clean.mkdir()
    response = export("model", clean)
    assert response.json()["exported_path"] == str(clean)
    names = [entry.name for entry in clean.iterdir()]
    assert names

    hidden = root / ".destination"
    outside = root.parent / "destination"
    report_folder = root / "reports.v2"
    report_folder.mkdir()
    report = report_folder / f"report_{job_id}.html"
    for destination in (hidden, outside):
        destination.write_text("original")
        for name in [*names, "unused"]:
            folder = root / "model_export"
            folder.mkdir()
            entry = folder / name
            entry.symlink_to(destination)
            response = export("model", folder)
            assert response.status_code == 400
            assert response.json()["error"]["code"] == "PATH_NOT_FOUND"
            assert str(destination) not in response.json()["error"]["message"]
            assert list(folder.iterdir()) == [entry]
            assert destination.read_text() == "original"
            entry.unlink()
            folder.rmdir()

        report.symlink_to(destination)
        response = export("report", report_folder)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "PATH_NOT_FOUND"
        assert destination.read_text() == "original"
        report.unlink()
    assert export("report", report_folder).json()["exported_path"] == str(report)
    assert report.read_text().startswith("<!DOCTYPE html>")
    no_suffix = root / "report_data"
    no_suffix.touch()
    alias = root / "report.html"
    alias.symlink_to(no_suffix)
    assert export("report", alias).json()["exported_path"] == str(no_suffix)
    assert no_suffix.read_text().startswith("<!DOCTYPE html>")

    # The output path used for the write must be the validated destination
    # even if the submitted alias changes before the service is invoked.
    original_resolve = security.resolve_user_path
    model_target = root / "model_target"
    model_target.mkdir()
    alternate_folder = root.parent / "alternate_folder"
    alternate_folder.mkdir()
    model_alias = root / "model_alias"
    model_alias.symlink_to(model_target)
    report_target = root / "report_target"
    report_target.touch()
    alternate_report = root.parent / "alternate_report"
    alternate_report.write_text("original")
    report_alias = root / "changing.html"
    report_alias.symlink_to(report_target)
    replacements = {
        model_alias: alternate_folder,
        report_alias: alternate_report,
    }

    def resolve_then_change(path: Path) -> Path:
        resolved = original_resolve(path)
        if path in replacements:
            path.unlink()
            path.symlink_to(replacements[path])
        return resolved

    with monkeypatch.context() as patch:
        patch.setattr(security, "resolve_user_path", resolve_then_change)
        assert export("model", model_alias).json()["exported_path"] == str(model_target)
        assert export("report", report_alias).json()["exported_path"] == str(
            report_target
        )
    assert list(alternate_folder.iterdir()) == []
    assert alternate_report.read_text() == "original"
    assert {entry.name for entry in model_target.iterdir()} == set(names)
    assert report_target.read_text().startswith("<!DOCTYPE html>")

    new_root = root / ".selected"
    new_root.mkdir()
    monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", new_root)
    assert export("model", new_root / "model").json()["exported_path"] == str(
        new_root / "model"
    )
    new_report = new_root / "report.html"
    assert export("report", new_report).json()["exported_path"] == str(new_report)


@pytest.mark.parametrize(
    "place", ["hidden-folder", "hidden-name", "hidden-link", "outside-link"]
)
@pytest.mark.parametrize(
    "operation", ["load", "inference", "model", "report-folder", "report-file"]
)
def test_refused_path_table(
    client: TestClient,
    root: Path,
    fitted_job: tuple[str, pd.DataFrame],
    operation: str,
    place: str,
) -> None:
    job_id, frame = fitted_job
    filename = {
        "load": "data.csv",
        "inference": "data.csv",
        "model": "export",
        "report-folder": "reports",
        "report-file": "report.html",
    }[operation]
    hidden = root / ".hidden"
    hidden.mkdir()
    outside = root.parent / "outside"
    outside.mkdir()
    target = {
        "hidden-folder": hidden / filename,
        "hidden-name": root / f".{filename}",
        "hidden-link": hidden / filename,
        "outside-link": outside / filename,
    }[place]
    submitted = target
    if place.endswith("-link"):
        submitted = root / filename
        submitted.symlink_to(target)
    visible = root / f"visible-{filename}"
    if operation in ("load", "inference"):
        frame.to_csv(target, index=False)
        frame.to_csv(visible, index=False)
    elif operation in ("model", "report-folder"):
        target.mkdir()
    else:
        target.write_text("original")

    def send(path: Path) -> Any:
        if operation == "load":
            return client.post("/api/workspace/data/path", json={"path": str(path)})
        if operation == "inference":
            return client.post(
                "/api/inference/run",
                json={
                    "job_id": job_id,
                    "data": {"source_type": "path", "path": str(path)},
                },
            )
        return client.post(
            f"/api/jobs/{job_id}/export",
            json={
                "export_type": "model" if operation == "model" else "report",
                "output_path": str(path),
            },
        )

    refused = send(submitted)
    assert refused.status_code == 400, refused.text
    error = refused.json() if operation == "load" else refused.json()["error"]
    assert error["code"] == "PATH_NOT_FOUND"
    message = error["detail"] if operation == "load" else error["message"]
    assert "LIZYSTUDIO_FILES_ROOT" in message
    assert str(target) not in message
    if place == "outside-link":
        assert "allowed root" in message
        assert str(root) in message
    else:
        assert "Hidden files and folders" in message
    assert client.get("/api/workspace/status").json()["has_data"] is False
    assert client.get("/api/inference/history", params={"job_id": job_id}).json() == []
    if operation in ("model", "report-folder"):
        assert list(target.iterdir()) == []
    elif operation == "report-file":
        assert target.read_text() == "original"
    control = send(visible)
    assert control.status_code == 200, control.text
    if operation == "load":
        assert control.json()["data_ref"]["path"] == str(visible)
    elif operation == "inference":
        assert (
            len(client.get("/api/inference/history", params={"job_id": job_id}).json())
            == 1
        )
    elif operation == "model":
        assert list(visible.iterdir())
    elif operation == "report-folder":
        assert (visible / f"report_{job_id}.html").is_file()
    else:
        assert visible.read_text().startswith("<!DOCTYPE html>")


def test_inference_hidden_root(
    client: TestClient,
    root: Path,
    fitted_job: tuple[str, pd.DataFrame],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id, frame = fitted_job
    selected = root / ".selected"
    selected.mkdir()
    data = selected / "data.csv"
    frame.to_csv(data, index=False)
    monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", selected)
    response = client.post(
        "/api/inference/run",
        json={"job_id": job_id, "data": {"source_type": "path", "path": str(data)}},
    )
    assert response.status_code == 200, response.text
    records = client.get("/api/inference/history", params={"job_id": job_id}).json()
    assert len(records) == 1
    assert records[0]["data_ref"]["path"] == str(data)
    assert records[0]["data_ref"]["shape"] == list(frame.shape)


@pytest.mark.parametrize("kind", ["model", "report-file", "report-folder"])
def test_export_non_utf8_target(
    client: TestClient, root: Path, fitted_job: tuple[str, pd.DataFrame], kind: str
) -> None:
    job_id, _ = fitted_job
    target = root / os.fsdecode(b"target_\xff")
    alias = root / ("report.html" if kind == "report-file" else "output")
    if kind == "report-file":
        target.touch()
    else:
        target.mkdir()
    alias.symlink_to(target)
    response = client.post(
        f"/api/jobs/{job_id}/export",
        json={
            "export_type": "model" if kind == "model" else "report",
            "output_path": str(alias),
        },
    )
    assert response.status_code == 200, response.text
    exported = Path(response.json()["exported_path"])
    assert exported.is_absolute()
    assert exported.exists()
    written = target / f"report_{job_id}.html" if kind == "report-folder" else target
    assert exported.samefile(written)
    if kind == "model":
        assert json.loads((written / "metadata.json").read_text())
        assert (written / "fit_result.pkl").stat().st_size > 0
    else:
        assert written.read_text().startswith("<!DOCTYPE html>")


@pytest.fixture()
def non_utf8_root(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = root / os.fsdecode(b"r\xff")
    target.mkdir()
    alias = root / "selected"
    alias.symlink_to(target)
    monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", alias)
    return alias


@pytest.mark.parametrize("operation", ["load", "inference", "model", "report"])
def test_non_utf8_root_refusal(
    client: TestClient,
    root: Path,
    fitted_job: tuple[str, pd.DataFrame],
    non_utf8_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    job_id, frame = fitted_job
    client = TestClient(client.app, raise_server_exceptions=False)
    filename = {
        "load": "outside.csv",
        "inference": "outside.csv",
        "model": "outside-model",
        "report": "outside.html",
    }[operation]
    outside = root / filename
    if operation in ("load", "inference"):
        frame.to_csv(outside, index=False)

    def send(path: Path) -> Any:
        if operation == "load":
            return client.post("/api/workspace/data/path", json={"path": str(path)})
        if operation == "inference":
            return client.post(
                "/api/inference/run",
                json={
                    "job_id": job_id,
                    "data": {"source_type": "path", "path": str(path)},
                },
            )
        return client.post(
            f"/api/jobs/{job_id}/export",
            json={"export_type": operation, "output_path": str(path)},
        )

    refused = send(outside)
    assert refused.status_code == 400, refused.text
    error = refused.json() if operation == "load" else refused.json()["error"]
    assert error["code"] == "PATH_NOT_FOUND"
    message = error["detail"] if operation == "load" else error["message"]
    assert "allowed root" in message
    assert str(root / r"r\udcff") in message
    assert "LIZYSTUDIO_FILES_ROOT" in message
    assert str(outside) not in message
    assert client.get("/api/workspace/status").json()["has_data"] is False
    assert client.get("/api/inference/history", params={"job_id": job_id}).json() == []
    assert list(non_utf8_root.iterdir()) == []
    if operation in ("model", "report"):
        assert not outside.exists()

    # The ordinary UTF-8 root provides a readable workspace data reference.
    if operation == "load":
        monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", root)
        visible = root / "data.csv"
    else:
        visible = non_utf8_root / filename.replace("outside", "visible")
    if operation in ("load", "inference"):
        frame.to_csv(visible, index=False)
    control = send(visible)
    assert control.status_code == 200, control.text
    if operation == "load":
        assert control.json()["data_ref"]["path"] == str(visible)
    elif operation == "inference":
        records = client.get("/api/inference/history", params={"job_id": job_id}).json()
        assert len(records) == 1
        assert records[0]["data_ref"]["path"] == str(visible)
    elif operation == "model":
        assert (visible / "metadata.json").is_file()
    else:
        assert visible.read_text().startswith("<!DOCTYPE html>")


def test_export_relative_non_utf8_cwd(
    client: TestClient,
    fitted_job: tuple[str, pd.DataFrame],
    non_utf8_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id, _ = fitted_job
    monkeypatch.chdir(non_utf8_root.resolve())
    response = client.post(
        f"/api/jobs/{job_id}/export",
        json={"export_type": "report", "output_path": "report.html"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["exported_path"] == "report.html"
    assert (non_utf8_root / "report.html").read_text().startswith("<!DOCTYPE html>")


@pytest.mark.parametrize("kind", ["model", "report"])
@pytest.mark.parametrize("place", ["hidden", "outside"])
def test_export_dangling_destination(
    client: TestClient,
    root: Path,
    fitted_job: tuple[str, pd.DataFrame],
    kind: str,
    place: str,
) -> None:
    job_id, _ = fitted_job
    target = root / ".missing" if place == "hidden" else root.parent / "missing"
    folder = root / "output"
    folder.mkdir()
    entry = folder / ("metadata.json" if kind == "model" else f"report_{job_id}.html")
    entry.symlink_to(target)
    endpoint = f"/api/jobs/{job_id}/export"
    response = client.post(
        endpoint, json={"export_type": kind, "output_path": str(folder)}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "PATH_NOT_FOUND"
    assert not target.exists()
    assert list(folder.iterdir()) == [entry]
    assert entry.is_symlink() and entry.readlink() == target
    entry.unlink()
    control = client.post(
        endpoint, json={"export_type": kind, "output_path": str(folder)}
    )
    assert control.status_code == 200, control.text
    assert entry.is_file()
