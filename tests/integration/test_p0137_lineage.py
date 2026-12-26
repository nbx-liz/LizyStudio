"""Real Re-tune study ownership and unpause preflight barriers (P-0137)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import optuna
import pytest

from tests.p0125_support import RelaunchEnv, finish, load, store_of
from tests.p0137_support import ObservedDelete, assert_clean, children_with_extra_holds
from tests.regression.p0119_harness import (
    Call,
    Gate,
    app_parts,
    join_worker,
    short_reset_wait,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("mode", "case"),
    [
        (mode, case)
        for mode in ("thread", "subprocess")
        for case in ("noncascade", "cascade", "bad-json", "bad-shape", "bad-version")
    ]
    + [("thread", "reset")],
)
def test_retune_grandchild_writes_ancestral_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, case: str
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    root = env.parent("retune").job_id
    contents = {
        "bad-json": "broken",
        "bad-shape": "null",
        "bad-version": '{"format_version":999}',
    }
    with env.app(mode) as client:
        load(client, env.data)
        store = store_of(client)
        parent = finish(
            client, client.post(f"/api/jobs/{root}/retune", json={"n_trials": 1})
        )["job_id"]
        join_worker(client, timeout=60)
        gate = Gate(timeout=60)
        children = None
        paths: list[str] = []
        if mode == "subprocess":
            children = children_with_extra_holds(tmp_path, monkeypatch)
            children.hold("ask", stubborn=True)
        else:
            ask = optuna.Study.ask

            def held_ask(study: Any, *args: Any, **kwargs: Any) -> Any:
                storage = getattr(study._storage, "_backend", study._storage)
                paths.append(storage.url)
                gate.hold()
                return ask(study, *args, **kwargs)

            monkeypatch.setattr(optuna.Study, "ask", held_ask)
        response = client.post(f"/api/jobs/{parent}/retune", json={"n_trials": 1})
        assert response.status_code == 200, response.text
        child = response.json()["job_id"]
        ws, _, _ = app_parts(client)
        worker = ws.previous_job_thread()
        assert worker is not None
        ids = [root, parent, child]
        observation = None
        try:
            if children is not None:
                children.held_at("ask")
                paths.append((children.dir / "ask-storage").read_text())
            else:
                gate.wait_reached()
            assert paths == [f"sqlite:///{store.job_dir(root) / 'optuna.db'}"]
            if case == "noncascade":
                response = client.delete(f"/api/jobs/{root}")
                assert response.status_code == 409, response.text
                assert response.json()["error"]["code"] == "PARENT_HAS_ACTIVE_CHILDREN"
                assert response.json()["error"]["details"]["active_children"] == [child]
                assert not store.is_cancel_requested(child)
                assert store.active_job_id == child
                assert all(store.path_for(j, "meta").is_file() for j in ids)
            else:
                if case in contents:
                    store.path_for(parent, "meta").write_text(
                        contents[case], encoding="utf-8"
                    )
                if case == "reset":
                    with short_reset_wait(monkeypatch, 0.1):
                        assert client.post("/api/workspace/reset").status_code == 200
                    assert store.get(child).status == "cancelled"
                observation = ObservedDelete(monkeypatch, store, ids)
                url = f"/api/jobs/{root}" + ("" if case == "reset" else "?cascade=true")
                delete = observation.begin(client, url)
                observation.assert_waiting()
                if case != "reset":
                    assert store.path_for(child, "cancel_flag").is_file()
                if case == "cascade":
                    refusal = client.post(
                        f"/api/jobs/{parent}/retune", json={"n_trials": 1}
                    )
                    assert refusal.status_code == 409, refusal.text
                    assert refusal.json()["error"]["code"] == "JOB_BEING_DELETED"
        finally:
            gate.release.set()
            if children is not None:
                children.release("ask")
            if observation is not None:
                observation.wait.release.set()
            try:
                worker.join(60)
                assert not worker.is_alive()
            finally:
                if children is not None:
                    children.kill_all()
        if case == "noncascade":
            assert client.delete(f"/api/jobs/{root}").status_code == 200
        else:
            response = delete.result()
            assert response.status_code == 200, response.text
            if case == "cascade":
                assert response.json()["removed_job_ids"] == ids
                assert all(not store.job_dir(j).exists() for j in ids)
            else:
                assert store.get(child).status == "cancelled"
        assert not store.job_dir(root).exists()
        assert_clean(store, ids if case == "cascade" else [root, child])


@pytest.mark.parametrize("mode", ["thread", "subprocess"])
def test_delete_waits_for_real_unpause_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    env = RelaunchEnv(tmp_path, monkeypatch)
    job = env.parent("unpause").job_id
    with env.app(mode) as client:
        load(client, env.data)
        ws, store, _ = app_parts(client)
        assert (store.job_dir(job) / "optuna.db").is_file()
        gate = Gate(timeout=60)
        original = ws.backend.verify_study_continuable
        monkeypatch.setattr(ws.backend, "verify_study_continuable", gate.wrap(original))
        request = Call(lambda: client.post(f"/api/jobs/{job}/unpause"))
        observation = ObservedDelete(monkeypatch, store, [job])
        try:
            gate.wait_reached()
            delete = observation.begin(client, f"/api/jobs/{job}")
            observation.assert_waiting()
        finally:
            gate.release.set()
            observation.wait.release.set()
        assert request.result().status_code in (404, 409)
        assert delete.result().status_code == 200
        assert env.trainings == 0 and env.tunings == 0
        assert not store.job_dir(job).exists()
        assert_clean(store, [job])
