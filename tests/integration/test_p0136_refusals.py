"""P-0136 O3: a Resume refusal at the HTTP admission boundary."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

import optuna
import pytest
from lizyml import tuning
from lizyml.tuning import StudyLineage, read_study_lineage

from lizystudio.services.jobs import JobStore
from tests import p0118_spy as spy
from tests.lifecycle_seed import seed_job, seed_status
from tests.p0118_support import new_job, run_job, study_of, study_url, tune_config
from tests.p0125_support import (
    LIGHT_SPACE,
    RelaunchEnv,
    different,
    files_of,
    finish,
    load,
    store_of,
    write_data,
)
from tests.regression.p0119_harness import join_worker

pytestmark = pytest.mark.integration

REQUEST_MESSAGE = (
    "Resume takes no n_trials: it runs the trials the Tune has left. "
    "Use Re-tune on the completed job to add trials."
)


def count_admission(store: JobStore, patch: pytest.MonkeyPatch) -> Counter[str]:
    counts: Counter[str] = Counter()

    def watch(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def counted(*args: Any, **kwargs: Any) -> Any:
            counts[name] += 1
            return real(*args, **kwargs)

        patch.setattr(owner, name, counted)

    for name in ("create_child", "acquire_parent_lock", "admit"):
        watch(store, name)
    watch(store._slot, "claim")
    return counts


@pytest.mark.parametrize(
    ("case", "status", "code", "kind", "words"),
    [
        ("completed", 400, "JOB_NOT_FAILED", None, "status=completed"),
        ("fit", 400, "INVALID_PARAM", None, "not a tune job"),
        ("no_db", 400, "CHECKPOINT_MISSING", None, "original job"),
        ("retune_child", 400, "CHECKPOINT_MISSING", None, "original job"),
        ("no_meta", 400, "CHECKPOINT_MISSING", None, "new Tune"),
        ("config", 422, "VALIDATION_ERROR", None, None),
        ("corrupt_meta", 400, "PICKLE_INCOMPATIBLE", "corrupt_meta", None),
        ("version", 400, "PICKLE_INCOMPATIBLE", "lizyml_version_mismatch", "0.24"),
        ("0x.27y", 400, "PICKLE_INCOMPATIBLE", "lizyml_version_mismatch", "0x.27y"),
        ("0.27y.0", 400, "PICKLE_INCOMPATIBLE", "lizyml_version_mismatch", "0.27y.0"),
        ("legacy", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", "legacy"),
        ("unreadable", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", "unreadable"),
        (
            "inconsistent",
            400,
            "PICKLE_INCOMPATIBLE",
            "study_not_resumable",
            "inconsistent",
        ),
        ("unnumbered", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", "round"),
        ("absent", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", "round"),
        ("no_round", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", "round"),
        ("bad_db", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", None),
        ("hot_journal", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", None),
        ("failed_single", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", "failed"),
        ("failed_first", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", "failed"),
        ("failed_second", 400, "PICKLE_INCOMPATIBLE", "study_not_resumable", "failed"),
        (
            "previous_version",
            400,
            "PICKLE_INCOMPATIBLE",
            "lizyml_version_mismatch",
            "0.24",
        ),
        ("other_data", 409, "DATA_MISMATCH", None, "Load that data again"),
        ("number", 422, "VALIDATION_ERROR", None, "Request validation failed"),
        ("null", 422, "VALIDATION_ERROR", None, "Request validation failed"),
    ],
)
def test_refusal_before_admission(
    case: str,
    status: int,
    code: str,
    kind: str | None,
    words: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    parent = make_parent(env, case)
    with env.app() as client:
        store = store_of(client)
        folder = store.job_dir(parent.job_id)
        name = f"studio-tune-{parent.job_id}"
        if case == "retune_child":
            assert not (folder / "optuna.db").exists()
        else:
            lineage = read_study_lineage(study_url(store, parent), name)
            assert lineage.state == (
                "failed" if case.startswith("failed_") else "completed"
            )
        assert (folder / "model_meta.json").is_file()
        load(client, env.data)
        body = alter_parent(case, env, store, parent, client)
        before = files_of(folder)
        counts = count_admission(store, monkeypatch)
        response = client.post(f"/api/jobs/{parent.job_id}/resume", json=body)
        if response.status_code == 200:
            finish(client, response)
            join_worker(client)
        assert response.status_code == status, response.text
        error = response.json()["error"]
        assert error["code"] == code
        if kind is not None:
            assert error["details"]["kind"] == kind
        if words is not None:
            assert words in error["message"]
        if kind == "study_not_resumable":
            assert "Start a new Tune" in error["message"]
        if case in ("number", "null"):
            assert [e["msg"] for e in error["details"]["errors"]] == [REQUEST_MESSAGE]
        if case == "config":
            assert [e["path"] for e in error["details"]["errors"]] == ["split.method"]
        assert counts == Counter()
        assert store.get_child_job_ids(parent.job_id) == []
        assert store.get_locked_child(parent.job_id) is None
        assert store.active_job_id is None
        assert files_of(folder) == before


def make_parent(env: RelaunchEnv, case: str) -> Any:
    if case == "retune_child":
        original = env.parent("retune")
        with env.app() as client:
            load(client, env.data)
            done = finish(
                client,
                client.post(
                    f"/api/jobs/{original.job_id}/retune", json={"n_trials": 1}
                ),
            )
            join_worker(client)
            assert done["status"] == "completed", done["error"]
            store = store_of(client)
            seed_status(store, done["job_id"], "failed")
            child = store.get(done["job_id"])
            assert child is not None
            return child
    if not case.startswith("failed_") and case != "previous_version":
        return env.parent("resume")
    two_rounds = {"n_rounds": 2, "n_trials": 2, "expand_boundary": False}
    store = JobStore(env.jobs_dir)
    config = tune_config(
        n_trials=2,
        space=LIGHT_SPACE,
        re_tune=None if case == "failed_single" else two_rounds,
    )
    cutoff = 17 if case == "previous_version" else 9 if case == "failed_second" else 1
    with env.patch.context() as patch:
        patch.setenv(spy.FAIL_FROM_CALL, str(cutoff))
        parent = run_job(
            store,
            new_job(store, config, env.data),
            env.data,
            mode="thread",
            budget=None,
        )
    assert parent.status == "failed", parent.error
    return parent


def hot_journal(db: Path) -> None:
    script = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("PRAGMA journal_mode=DELETE")
conn.execute("PRAGMA cache_size=1")
conn.execute("BEGIN IMMEDIATE")
conn.execute("CREATE TABLE journal_probe (data BLOB)")
conn.executemany("INSERT INTO journal_probe VALUES (zeroblob(4096))", [()] * 100)
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", script, str(db)], check=True, timeout=30)
    assert db.with_name(db.name + "-journal").exists()
    with (
        closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn,
        pytest.raises(sqlite3.OperationalError),
    ):
        conn.execute("SELECT * FROM sqlite_master").fetchall()


def alter_parent(
    case: str, env: RelaunchEnv, store: JobStore, parent: Any, client: Any
) -> dict[str, Any]:
    folder = store.job_dir(parent.job_id)
    db = folder / "optuna.db"
    meta = folder / "model_meta.json"
    if case == "completed":
        parent.status = "completed"
        seed_job(store, parent)
    elif case == "fit":
        parent.job_type = "fit"
        seed_job(store, parent)
    elif case == "no_db":
        db.unlink()
    elif case == "retune_child":
        assert parent.parent_job_id is not None
    elif case == "no_meta":
        meta.unlink()
    elif case == "config":
        parent.config["task"] = "regression"
        parent.config["split"]["method"] = "stratified_kfold"
        seed_job(store, parent)
    elif case == "corrupt_meta":
        meta.write_text("{")
    elif case in ("version", "previous_version", "0x.27y", "0.27y.0"):
        record = json.loads(meta.read_text())
        record["lizyml_version"] = (
            "0.24.0" if case in ("version", "previous_version") else case
        )
        meta.write_text(json.dumps(record))
    elif case == "legacy":
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("DELETE FROM study_user_attributes")
    elif case == "unreadable":
        study_of(store, parent).set_user_attr("lizyml:study", "bad")
    elif case == "inconsistent":
        study_of(store, parent).set_user_attr("lizyml:round:bad", {})
    elif case == "unnumbered":
        env.patch.setattr(
            tuning,
            "read_study_lineage",
            lambda *_: StudyLineage(state="open"),
        )
    elif case in ("absent", "no_round"):
        study = study_of(store, parent)
        attrs = study.user_attrs
        url, name = study_url(store, parent), study.study_name
        optuna.delete_study(study_name=name, storage=url)
        if case == "no_round":
            study = optuna.create_study(
                study_name=name, storage=url, direction="maximize"
            )
            study.set_user_attr("lizyml:study", attrs["lizyml:study"])
    elif case == "bad_db":
        db.write_bytes(b"not SQLite")
    elif case == "hot_journal":
        hot_journal(db)
    elif case.startswith("failed_"):
        assert (
            read_study_lineage(study_url(store, parent), f"studio-tune-{parent.job_id}")
            .rounds[-1]
            .status
            == "failed"
        )
    elif case == "other_data":
        load(
            client,
            write_data(env.tmp_path / "other.parquet", different(env.frame, "values")),
        )
    elif case == "number":
        return {"n_trials": 1}
    elif case == "null":
        return {"n_trials": None}
    else:
        raise AssertionError(case)
    return {}
