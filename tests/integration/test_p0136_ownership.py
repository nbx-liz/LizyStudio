"""O4: barriers at the capture, copy and publication boundaries."""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import optuna
import pytest
from lizyml.tuning import read_study_lineage

from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.services.training import _prepare_tune_config
from tests.integration.test_p0136_refusals import count_admission
from tests.p0118_support import study_of, study_url, wait_parent_free, wait_slot_free
from tests.p0125_support import RelaunchEnv, files_of, finish, load, store_of
from tests.p0126_support import wait_for
from tests.p0133_support import held_call
from tests.p0136_support import PUBLICATION_FLAG, enable_publication_hold
from tests.p0137_support import ObservedDelete
from tests.regression.p0119_harness import (
    Call,
    Gate,
    app_parts,
    join_worker,
    short_reset_wait,
)

pytestmark = pytest.mark.integration


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RelaunchEnv:
    return RelaunchEnv(tmp_path, monkeypatch)


def hold_capture(env: RelaunchEnv, *, number: int = 2, after: bool = False) -> Gate:
    """Hold the requested read-only connection, or its completed backup."""
    gate = Gate(timeout=10)
    connect = sqlite3.connect
    calls = 0

    class Connection(sqlite3.Connection):
        def backup(self, *args: Any, **kwargs: Any) -> None:
            super().backup(*args, **kwargs)
            gate.hold()

    def wrapped(database: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        if "mode=ro" in str(database):
            calls += 1
            if calls == number:
                if after:
                    kwargs["factory"] = Connection
                else:
                    gate.hold()
        return connect(database, *args, **kwargs)

    env.patch.setattr(sqlite3, "connect", wrapped)
    return gate


@contextmanager
def held_worker(gate: Gate):
    try:
        gate.wait_reached()
        yield
    finally:
        gate.release.set()


def resume(client: Any, parent: Any) -> Any:
    return client.post(f"/api/jobs/{parent.job_id}/resume", json={})


def test_parent_delete_between_admission_and_capture(env: RelaunchEnv) -> None:
    parent = env.parent("resume", open_resume=True)
    capture = hold_capture(env)
    deleting = Gate(timeout=30)
    with env.app() as client:
        load(client, env.data)
        store = store_of(client)
        env.patch.setattr(store, "delete", deleting.wrap(store.delete))
        actor = Call(lambda: store.delete(parent.job_id))
        try:
            deleting.wait_reached()
            started = resume(client, parent)
            assert started.status_code == 200, started.text
            with held_worker(capture):
                deleting.release.set()
                assert actor.result(10) == [parent.job_id]
            done = finish(client, started)
            assert done["status"] == "failed"
            assert "The original job was deleted" in done["error"]
            assert not (store.job_dir(parent.job_id) / "optuna.db").exists()
        finally:
            deleting.release.set()
            capture.release.set()
            actor.result(10)
            join_worker(client)


@pytest.mark.parametrize("when", ["admission", "worker"])
def test_missing_database_is_never_recreated(env: RelaunchEnv, when: str) -> None:
    parent = env.parent("resume", open_resume=True)
    gate = hold_capture(env, number=1 if when == "admission" else 2)
    with env.app() as client:
        load(client, env.data)
        store = store_of(client)
        db = store.job_dir(parent.job_id) / "optuna.db"
        try:
            if when == "admission":
                response = held_call(gate, lambda: resume(client, parent), db.unlink)
                assert response.status_code == 400
                assert response.json()["error"]["code"] == "CHECKPOINT_MISSING"
                assert store.get_child_job_ids(parent.job_id) == []
            else:
                started = resume(client, parent)
                assert started.status_code == 200
                with held_worker(gate):
                    db.unlink()
                done = finish(client, started)
                assert done["status"] == "failed"
                assert "The original job was deleted" in done["error"]
                assert not (store.job_dir(done["job_id"]) / "optuna.db").exists()
            assert db.parent.exists()
            assert not db.exists()
        finally:
            gate.release.set()
            join_worker(client)


@pytest.mark.parametrize("remove", ["parent", "sidecar"])
def test_missing_sidecar_respects_database_precedence(
    env: RelaunchEnv, remove: str
) -> None:
    parent = env.parent("resume", open_resume=True)
    gate = Gate(timeout=10)
    with env.app() as client:
        load(client, env.data)
        store = store_of(client)
        directory = store.job_dir(parent.job_id)
        meta = directory / "model_meta.json"
        before = files_of(directory)
        read = Path.read_bytes

        def held_read(path: Path) -> bytes:
            if path == meta:
                gate.hold()
            return read(path)

        env.patch.setattr(Path, "read_bytes", held_read)
        counts = count_admission(store, env.patch)

        def disappear() -> None:
            if remove == "parent":
                deleted = client.delete(f"/api/jobs/{parent.job_id}")
                assert deleted.status_code == 200, deleted.text
                assert not directory.exists()
            else:
                meta.unlink()

        response = held_call(gate, lambda: resume(client, parent), disappear)
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "CHECKPOINT_MISSING"
        if remove == "parent":
            assert response.json()["error"]["message"] == (
                f"Job {parent.job_id} keeps no study of its own (optuna.db is missing),"
                " as happens with a Re-tune child. Start from the original job."
            )
            assert not directory.exists()
            assert store.list() == []
        else:
            assert response.json()["error"]["message"] == (
                f"Job {parent.job_id} has no model_meta.json, which means no trial "
                "finished. Start a new Tune."
            )
            del before["model_meta.json"]
            assert files_of(directory) == before
        assert counts == Counter()
        assert store.get_child_job_ids(parent.job_id) == []
        assert store.get_locked_child(parent.job_id) is None
        assert store.active_job_id is None


def test_cascade_delete_after_install_does_not_recreate_study(env: RelaunchEnv) -> None:
    parent = env.parent("resume", open_resume=True)
    gate = Gate(timeout=10)
    rmtree = shutil.rmtree

    def hold_cleanup(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path).name == ".resume-copy":
            gate.hold()
        rmtree(path, *args, **kwargs)

    env.patch.setattr(shutil, "rmtree", hold_cleanup)
    with env.app("thread") as client:
        load(client, env.data)
        store = store_of(client)
        started = resume(client, parent)
        assert started.status_code == 200, started.text
        child = started.json()["job_id"]
        directory = store.job_dir(child)
        observation = ObservedDelete(env.patch, store, [parent.job_id, child])
        try:
            with held_worker(gate):
                assert (directory / "optuna.db").is_file()
                actor = observation.begin(
                    client, f"/api/jobs/{parent.job_id}?cascade=true"
                )
                observation.assert_waiting()
            observation.wait.release.set()
            deleted = actor.result()
            assert deleted.status_code == 200, deleted.text
            assert set(deleted.json()["removed_job_ids"]) == {parent.job_id, child}
            assert not store.job_dir(parent.job_id).exists()
            assert not directory.exists()
        finally:
            observation.wait.release.set()
            join_worker(client)
        assert not directory.exists()
        assert store.get(child) is None


@pytest.mark.parametrize("revoke", ["cancel", "reset", "reset_delete"])
def test_revoked_child_during_copy_publishes_nothing(
    env: RelaunchEnv, revoke: str
) -> None:
    parent = env.parent("resume", open_resume=True)
    gate = Gate(timeout=15)
    copy = optuna.copy_study

    def held_copy(**kwargs: Any) -> None:
        copy(**kwargs)
        gate.hold()

    with env.app("thread") as client:
        load(client, env.data)
        store = store_of(client)
        with env.patch.context() as patch:
            patch.setattr(optuna, "copy_study", held_copy)
            started = resume(client, parent)
            assert started.status_code == 200, started.text
            child = started.json()["job_id"]
            directory = store.job_dir(child)
            workspace, _, _ = app_parts(client)
            worker = workspace.previous_job_thread()
            assert worker is not None
            observation = None
            try:
                with held_worker(gate):
                    assert (directory / ".resume-copy" / "optuna.db").is_file()
                    assert not (directory / "optuna.db").exists()
                    if revoke == "cancel":
                        assert (
                            client.post(f"/api/jobs/{child}/cancel").status_code == 200
                        )
                    else:
                        with short_reset_wait(patch, 0.2):
                            assert (
                                client.post("/api/workspace/reset").status_code == 200
                            )
                        if revoke == "reset_delete":
                            observation = ObservedDelete(patch, store, [child])
                            actor = observation.begin(client, f"/api/jobs/{child}")
                            observation.assert_waiting()
                if observation is not None:
                    observation.wait.release.set()
                    assert actor.result().status_code == 200
                    assert not directory.exists()
            finally:
                if observation is not None:
                    observation.wait.release.set()
                # Reset clears the workspace's reference to this worker.
                worker.join(60)
                assert not worker.is_alive()
        for name in ("optuna.db", "model_meta.json", ".resume-copy"):
            assert not (directory / name).exists(), name
        if revoke == "reset_delete":
            assert not directory.exists()
            assert store.get(child) is None
        else:
            assert client.get(f"/api/jobs/{child}").json()["status"] == "cancelled"
        wait_parent_free(store, parent.job_id)
        wait_slot_free(store)
        if revoke != "cancel":
            load(client, env.data)
        assert finish(client, resume(client, parent))["status"] == "completed"
        join_worker(client)


@pytest.mark.parametrize("revoke", ["cancel", "reset"])
def test_revoked_child_at_publication_keeps_both_or_neither(
    env: RelaunchEnv, revoke: str
) -> None:
    parent = env.parent("resume", open_resume=True)
    gate = Gate(timeout=15)
    with env.app("thread") as client:
        load(client, env.data)
        store = store_of(client)
        write_files = store.write_files_if_live

        def held_write(job_id: str, token: Any, write: Any) -> bool:
            result = write_files(job_id, token, write)
            if result and (store.job_dir(job_id) / "model_meta.json").is_file():
                gate.hold()
            return result

        with env.patch.context() as patch:
            patch.setattr(store, "write_files_if_live", held_write)
            started = resume(client, parent)
            assert started.status_code == 200, started.text
            child = started.json()["job_id"]
            directory = store.job_dir(child)
            workspace, _, _ = app_parts(client)
            worker = workspace.previous_job_thread()
            assert worker is not None
            try:
                with held_worker(gate):
                    assert (directory / "model_meta.json").is_file()
                    if revoke == "cancel":
                        assert (
                            client.post(f"/api/jobs/{child}/cancel").status_code == 200
                        )
                    else:
                        with short_reset_wait(patch, 0.2):
                            assert (
                                client.post("/api/workspace/reset").status_code == 200
                            )
            finally:
                worker.join(60)
                assert not worker.is_alive()
        assert client.get(f"/api/jobs/{child}").json()["status"] == "cancelled"
        assert (directory / "model_meta.json").exists() == (
            directory / "optuna.db"
        ).exists()
        assert not (directory / ".resume-copy").exists()
        wait_parent_free(store, parent.job_id)
        wait_slot_free(store)
        if revoke == "reset":
            load(client, env.data)
        assert finish(client, resume(client, parent))["status"] == "completed"
        join_worker(client)


@pytest.mark.parametrize("revoke", ["cancel", "reset"])
@pytest.mark.parametrize(
    "point", ["staging-created", "sidecar-published", "staging-removal"]
)
def test_subprocess_revoked_during_study_installation(
    env: RelaunchEnv, revoke: str, point: str
) -> None:
    parent = env.parent("resume", open_resume=True)
    flag = enable_publication_hold(env, point)
    with env.app("subprocess") as client:
        load(client, env.data)
        store = store_of(client)
        started = resume(client, parent)
        assert started.status_code == 200, started.text
        child = started.json()["job_id"]
        directory = store.job_dir(child)
        workspace, _, _ = app_parts(client)
        worker = workspace.previous_job_thread()
        assert worker is not None
        try:
            wait_for(flag.exists, f"child {point}")
            staging = directory / ".resume-copy"
            assert staging.is_dir()
            assert (directory / "model_meta.json").is_file() == (
                point != "staging-created"
            )
            assert (directory / "optuna.db").is_file() == (point == "staging-removal")
            assert (staging / "optuna.db").is_file() == (point == "sidecar-published")
            assert not (staging / "model_meta.json").exists()
            if revoke == "cancel":
                assert client.post(f"/api/jobs/{child}/cancel").status_code == 200
            else:
                assert client.post("/api/workspace/reset").status_code == 200
        finally:
            worker.join(60)
            assert not worker.is_alive()
        assert client.get(f"/api/jobs/{child}").json()["status"] == "cancelled"
        assert (directory / "model_meta.json").exists() == (
            directory / "optuna.db"
        ).exists()
        assert (directory / "optuna.db").is_file() == (point == "staging-removal")
        assert not (directory / ".resume-copy").exists()
        wait_parent_free(store, parent.job_id)
        wait_slot_free(store)
        env.patch.delenv(PUBLICATION_FLAG)
        if revoke == "reset":
            load(client, env.data)
        assert finish(client, resume(client, parent))["status"] == "completed"
        join_worker(client)


def test_snapshot_survives_parent_removal(env: RelaunchEnv) -> None:
    parent = env.parent("resume", open_resume=True)
    capture = hold_capture(env, after=True)
    replaced: list[bytes] = []
    real_replace = os.replace

    def replace(source: Any, dest: Any, *args: Any, **kwargs: Any) -> None:
        if Path(dest).name == "optuna.db" and Path(source).parent != Path(dest).parent:
            replaced.append(Path(dest).with_name("model_meta.json").read_bytes())
        real_replace(source, dest, *args, **kwargs)

    env.patch.setattr(os, "replace", replace)
    with env.app() as client:
        load(client, env.data)
        store = store_of(client)
        directory = store.job_dir(parent.job_id)
        before = (directory / "model_meta.json").read_bytes()
        started = resume(client, parent)
        try:
            with held_worker(capture):
                assert store.delete(parent.job_id) == [parent.job_id]
            done = finish(client, started)
            assert done["status"] == "completed", done["error"]
            assert replaced == [before]
            assert not directory.exists()
        finally:
            join_worker(client)


def hold_before_capture(env: RelaunchEnv, store: Any) -> Gate:
    # The base also calls this primitive before copying its checkpoint.
    gate = Gate(timeout=10)
    env.patch.setattr(
        store, "write_files_if_live", gate.wrap(store.write_files_if_live)
    )
    return gate


def test_worker_checks_captured_version(env: RelaunchEnv) -> None:
    parent = env.parent("resume", open_resume=True)
    captured = hold_capture(env, after=True)
    with env.app() as client:
        load(client, env.data)
        store = store_of(client)
        before = hold_before_capture(env, store)
        meta = store.job_dir(parent.job_id) / "model_meta.json"
        original = meta.read_bytes()
        started = resume(client, parent)
        try:
            with held_worker(before):
                import json

                changed = json.loads(original)
                changed["lizyml_version"] = "0.24.0"
                meta.write_text(json.dumps(changed))
            with held_worker(captured):
                meta.write_bytes(original)
            done = finish(client, started)
            assert done["status"] == "failed"
            assert "0.24.0" in done["error"] and "Start a new Tune" in done["error"]
            assert not (store.job_dir(done["job_id"]) / "optuna.db").exists()
        finally:
            before.release.set()
            captured.release.set()
            join_worker(client)


def test_copy_uses_the_checked_snapshot(env: RelaunchEnv) -> None:
    parent = env.parent("resume", open_resume=True)
    copy = Gate(timeout=10)
    real_copy = optuna.copy_study
    env.patch.setattr(optuna, "copy_study", copy.wrap(real_copy))
    with env.app() as client:
        load(client, env.data)
        store = store_of(client)
        original = study_of(store, parent)
        records = original.trials
        seen: list[Any] = []
        ask = optuna.Study.ask

        def observe(study: optuna.Study, *args: Any, **kwargs: Any) -> Any:
            if study.study_name != original.study_name:
                seen.append(study.trials)
            return ask(study, *args, **kwargs)

        env.patch.setattr(optuna.Study, "ask", observe)
        started = resume(client, parent)
        try:
            with held_worker(copy):
                adapter = LizyMLAdapter()
                model = adapter.create_model(
                    _prepare_tune_config(parent.config), env.frame
                )
                adapter.tune(
                    model,
                    resume=True,
                    storage=study_url(store, parent),
                    study_name=original.study_name,
                )
                assert len(original.trials) == len(records) + 1
            done = finish(client, started)
            assert done["status"] == "completed", done["error"]
            assert seen == [records]
        finally:
            join_worker(client)


def test_worker_refuses_changed_lineage(env: RelaunchEnv) -> None:
    parent = env.parent("resume")
    with env.app() as client:
        load(client, env.data)
        store = store_of(client)
        gate = hold_before_capture(env, store)
        started = resume(client, parent)
        try:
            with held_worker(gate):
                study = study_of(store, parent)
                trial = study.ask()
                trial.suggest_int("extra_dimension", 1, 2)
                study.tell(trial, 0.5)
                assert (
                    read_study_lineage(study_url(store, parent), study.study_name).state
                    == "inconsistent"
                )
            done = finish(client, started)
            assert done["status"] == "failed"
            assert "Start a new Tune" in done["error"]
            assert "inconsistent" in done["error"]
            assert not (store.job_dir(done["job_id"]) / "optuna.db").exists()
        finally:
            join_worker(client)


def test_interrupted_copy_is_not_published(env: RelaunchEnv) -> None:
    parent = env.parent("resume", open_resume=True)
    gate = Gate(timeout=10)

    def partial_copy(**kwargs: Any) -> None:
        source = optuna.load_study(
            study_name=kwargs["from_study_name"], storage=kwargs["from_storage"]
        )
        target = optuna.create_study(
            study_name=kwargs["to_study_name"],
            storage=kwargs["to_storage"],
            direction="maximize",
        )
        target.add_trial(source.trials[0])
        gate.hold()
        raise RuntimeError("interrupted study copy")

    with env.app() as client:
        load(client, env.data)
        store = store_of(client)
        try:
            with env.patch.context() as patch:
                patch.setattr(optuna, "copy_study", partial_copy)
                started = resume(client, parent)
                child_id = started.json()["job_id"]
                directory = store.job_dir(child_id)
                with held_worker(gate):
                    assert not (directory / "optuna.db").exists()
                    assert len(list(directory.rglob("optuna.db"))) == 1
                done = finish(client, started)
                join_worker(client)
            assert done["status"] == "failed"
            assert not list(directory.rglob("optuna.db"))
            refused = client.post(f"/api/jobs/{child_id}/resume", json={})
            assert refused.status_code == 400
            assert refused.json()["error"]["code"] == "CHECKPOINT_MISSING"
            assert finish(client, resume(client, parent))["status"] == "completed"
        finally:
            gate.release.set()
            join_worker(client)
