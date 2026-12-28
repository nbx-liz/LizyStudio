"""Issue #843 / P-0129: nothing changes the workspace under a job.

P-0089 refused ``PUT`` / ``PATCH /config`` while a job held the slot. An
import, a data load and the config in the body of a refused launch still got
through, and a launch could start with other inputs than it had validated.
The tests observe the answers and the stored state only, so they run on a
tree without P-0129 and fail there by what they see.
"""

from __future__ import annotations

import copy
import json
import tempfile
from collections.abc import Callable
from dataclasses import fields
from pathlib import Path
from typing import Any

import anyio.to_thread
import pytest
from fastapi.testclient import TestClient

from lizystudio.api import workspace as ws_api
from lizystudio.server import create_app
from lizystudio.services.jobs import Job
from tests.regression.p0119_harness import Call, Env, Gate, env, join_worker

__all__ = ["env"]

OTHER_CSV = "x0,target\n" + "".join(f"{i},{i % 2}\n" for i in range(40))
CONFIG_WRITES = ("put", "patch", "overrides", "import")
DATA_WRITES = ("path", "upload")
HOLDERS = ("pending", "running", "paused")


@pytest.fixture
def uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The directory the server stages uploads in, empty at the start."""
    staged = tmp_path / "staged"
    staged.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(staged))
    return staged


def changed(config: dict[str, Any], folds: int = 9) -> dict[str, Any]:
    out = copy.deepcopy(config)
    out["split"]["n_splits"] = folds
    return out


def write(env: Env, kind: str) -> Any:
    """One request that would change the workspace."""
    client = env.client
    if kind == "put":
        return client.put("/api/workspace/config", json=changed(env.config))
    if kind == "patch":
        ops = [{"op": "set", "path": "split.n_splits", "value": 9}]
        return client.patch("/api/workspace/config", json={"ops": ops})
    if kind == "overrides":
        return client.put(
            "/api/workspace/config/tuning-overrides", json={"n_trials": 7}
        )
    if kind == "import":
        body = json.dumps(changed(env.config)).encode()
        return client.post(
            "/api/workspace/config/upload",
            files={"file": ("c.json", body, "application/json")},
        )
    if kind == "path":
        other = env.tmp_path / "other.csv"
        other.write_text(OTHER_CSV)
        return client.post("/api/workspace/data/path", json={"path": str(other)})
    assert kind == "upload"
    return client.post(
        "/api/workspace/data/upload",
        files={"file": ("other.csv", OTHER_CSV.encode(), "text/csv")},
    )


def state(env: Env) -> tuple[Any, ...]:
    ws = env.ws
    rows = None if ws.dataframe is None else len(ws.dataframe)
    return copy.deepcopy((ws.config, ws.tuning_overrides, ws.data_ref, rows))


def reserve(env: Env) -> str:
    """A job that holds the slot and is not admitted yet."""
    reservation = env.store.create_and_reserve(
        backend_name="lizyml",
        config=env.config,
        data_ref=env.ws.data_ref,
        job_type="fit",
    )
    assert reservation is not None
    return str(reservation[0].job_id)


def hold_slot(env: Env, status: str) -> tuple[str, Callable[[], None]]:
    """A holder in *status*, and what lets it go on."""
    if status == "pending":
        return reserve(env), lambda: None
    if status == "paused":
        return env.start_paused_tune(), lambda: None
    gate = Gate()
    env.trainer.fit_gate = gate
    r = env.post("/api/workspace/fit")
    assert r.status_code == 200, r.text
    gate.wait_reached()

    def finish() -> None:
        gate.release.set()
        join_worker(env.client)

    return str(r.json()["job_id"]), finish


def active_job(env: Env) -> Any:
    return env.client.get("/api/workspace/status").json()["active_job"]


@pytest.mark.parametrize("status", HOLDERS)
@pytest.mark.parametrize("kind", (*CONFIG_WRITES, *DATA_WRITES))
def test_a_write_under_a_job(env: Env, uploads: Path, kind: str, status: str) -> None:
    job_id, finish = hold_slot(env, status)
    before = state(env)

    r = write(env, kind)

    if kind in DATA_WRITES and status == "paused":
        # A restart drops the data, and an unpause needs it back.
        assert r.status_code == 200, r.text
        assert env.ws.data_ref.shape == (40, 2)
        return
    assert (r.status_code, r.json()["code"]) == (409, "WORKSPACE_LOCKED"), r.text
    assert r.json()["details"]["job_id"] == job_id
    assert state(env) == before
    assert list(uploads.glob("lizystudio_*")) == []
    finish()


@pytest.mark.parametrize("status", HOLDERS)
@pytest.mark.parametrize("route", ["fit", "tune"])
def test_a_refused_launch_does_not_save_its_config(
    env: Env, route: str, status: str
) -> None:
    _, finish = hold_slot(env, status)
    before = state(env)
    body = changed(env.config)
    body["tuning"] = {"optuna": {"params": {"n_trials": 7}}}

    r = env.post(f"/api/workspace/{route}", json={"config": body})

    assert (r.status_code, r.json()["code"]) == (409, "JOB_CONFLICT"), r.text
    assert state(env) == before
    finish()


def test_the_lock_answers_before_the_content_is_checked(env: Env) -> None:
    reserve(env)
    client = env.client
    answers = [
        client.post("/api/workspace/data/path", json={"path": "/no/such.csv"}),
        client.post(
            "/api/workspace/data/upload", files={"file": ("a.txt", b"x", "text/plain")}
        ),
        client.post(
            "/api/workspace/config/upload", files={"file": ("a.yaml", b"[", "x/y")}
        ),
        client.put("/api/workspace/config", json={"task": "nonsense"}),
    ]
    assert [r.json()["code"] for r in answers] == ["WORKSPACE_LOCKED"] * 4


@pytest.mark.parametrize("route", ["fit", "tune"])
def test_what_a_launch_refused_for_another_reason_saves(env: Env, route: str) -> None:
    """Unchanged by P-0129: an invalid config is not saved, a valid one is
    saved before the missing data refuses the launch."""
    before = env.ws.config
    invalid = {**changed(env.config), "task": "nonsense"}
    r = env.post(f"/api/workspace/{route}", json={"config": invalid})
    assert r.status_code == 422, r.text
    assert env.ws.config == before

    env.ws.dataframe = env.ws.data_ref = None
    r = env.post(f"/api/workspace/{route}", json={"config": changed(env.config)})
    assert (r.status_code, r.json()["code"]) == (400, "WORKSPACE_NO_DATA")
    assert env.ws.config["split"]["n_splits"] == 9


#: The last step of each route before it writes, by its name in the router.
LAST_STEP = {
    "put": "validate_config",
    "import": "validate_config",
    "path": "make_data_ref",
    "upload": "make_data_ref",
}


@pytest.mark.parametrize("event", ["job", "reset"])
@pytest.mark.parametrize("kind", LAST_STEP)
def test_a_write_overtaken_before_it_lands(
    env: Env,
    uploads: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    event: str,
) -> None:
    gate = Gate()
    step = LAST_STEP[kind]
    monkeypatch.setattr(ws_api, step, gate.wrap(getattr(ws_api, step)))
    call = Call(lambda: write(env, kind))
    gate.wait_reached()
    if event == "job":
        reserve(env)
    else:
        env.ws.reset()
    before = state(env)
    gate.release.set()

    r = call.result()

    expected = "WORKSPACE_LOCKED" if event == "job" else "WORKSPACE_RESET"
    assert (r.status_code, r.json()["code"]) == (409, expected), r.text
    assert state(env) == before
    assert list(uploads.glob("lizystudio_*")) == []


@pytest.mark.parametrize("event", ["fit", "reset"])
@pytest.mark.parametrize("kind", ["put", "patch", "overrides", "import", "path"])
def test_nothing_falls_between_the_checks_and_the_write(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, event: str
) -> None:
    """A launch or a reset waits for a write that has passed its checks."""
    setter = {"overrides": "set_tuning_overrides", "path": "set_data"}.get(
        kind, "set_config_and_overrides"
    )
    gate = Gate()
    monkeypatch.setattr(env.ws, setter, gate.wrap(getattr(env.ws, setter)))
    call = Call(lambda: write(env, kind))
    gate.wait_reached()
    path = "/api/workspace/fit" if event == "fit" else "/api/workspace/reset"
    other = Call(lambda: env.post(path))
    overtook = other.finished_within(0.5)
    gate.release.set()

    assert call.result().status_code == 200
    answer = other.result()

    if event == "reset":
        assert answer.status_code == 200
        assert state(env) == ({}, None, None, None)
    elif answer.status_code == 200:  # it came to read the inputs after the write
        join_worker(env.client)
        [job] = env.store.list()
        assert job.config["split"] == env.ws.config["split"]
        assert job.data_ref == env.ws.data_ref
    else:
        assert (answer.status_code, answer.json()["code"]) == (409, "JOB_CONFLICT")
        assert env.store.list() == []
    assert not overtook


def send_in_two_parts(
    env: Env, method: str, path: str, content_type: str, body: bytes, gate: Gate
) -> tuple[int, Any]:
    """One request whose last body part is held at *gate* (a slow client; the
    test client sends a body in one piece)."""
    parts = [body[:20], body[20:]]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        if len(parts) == 1:
            await anyio.to_thread.run_sync(gate.hold)
        part = parts.pop(0)
        return {"type": "http.request", "body": part, "more_body": bool(parts)}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    headers = [
        (b"host", b"testserver"),
        (b"content-type", content_type.encode()),
        (b"content-length", str(len(body)).encode()),
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }
    assert env.client.portal is not None
    env.client.portal.call(env.client.app, scope, receive, send)
    answer = b"".join(m.get("body", b"") for m in sent[1:])
    return sent[0]["status"], json.loads(answer)


def multipart(filename: str, content: bytes) -> tuple[str, bytes]:
    head = (
        "--BOUNDARY\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    )
    body = head.encode() + content + b"\r\n--BOUNDARY--\r\n"
    return "multipart/form-data; boundary=BOUNDARY", body


@pytest.mark.parametrize("kind", ["upload", "import", "path", "put", "overrides"])
def test_a_body_still_arriving_at_a_reset_changes_nothing(
    env: Env, uploads: Path, kind: str
) -> None:
    """The request began before the reset, whenever its body ends."""
    config = json.dumps(changed(env.config)).encode()
    csv = {"path": str(env.tmp_path / "train.csv"), "note": "x" * 40}
    method, path, (content_type, body) = {
        "upload": ("POST", "data/upload", multipart("o.csv", OTHER_CSV.encode())),
        "import": ("POST", "config/upload", multipart("c.json", config)),
        "path": ("POST", "data/path", ("application/json", json.dumps(csv).encode())),
        "put": ("PUT", "config", ("application/json", config)),
        "overrides": (
            "PUT",
            "config/tuning-overrides",
            ("application/json", b'{"n_trials": 7, "timeout": 60}'),
        ),
    }[kind]
    gate = Gate()
    call = Call(
        lambda: send_in_two_parts(
            env, method, f"/api/workspace/{path}", content_type, body, gate
        )
    )
    gate.wait_reached()
    env.reset()
    gate.release.set()

    status, answer = call.result()

    assert (status, answer.get("code")) == (409, "WORKSPACE_RESET"), answer
    assert state(env) == ({}, None, None, None)
    assert list(uploads.glob("lizystudio_*")) == []


def test_a_job_that_starts_during_a_reset_does_not_outlive_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot was empty when the reset looked, and the workspace not yet."""
    drained, training = Gate(), Gate()
    real = ws_api.teardown_active_job

    def teardown(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        drained.hold()

    monkeypatch.setattr(ws_api, "teardown_active_job", teardown)
    env.trainer.fit_gate, env.trainer.fit_cb_calls = training, 1
    reset = Call(env.reset)
    drained.wait_reached()
    launched = env.post("/api/workspace/fit")
    assert launched.status_code == 200, launched.text
    training.wait_reached()
    drained.release.set()
    reset.finished_within(0.5)
    training.release.set()
    reset.result()

    assert env.status(launched.json()["job_id"]) == "cancelled"
    assert active_job(env) is None
    assert state(env) == ({}, None, None, None)
    env.trainer.fit_gate, env.trainer.fit_cb_calls = None, 0
    env.reseed()
    assert env.post("/api/workspace/fit").status_code == 200
    join_worker(env.client)


@pytest.mark.parametrize("route", ["fit", "tune"])
def test_a_launch_overtaken_by_a_reset_saves_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    gate = Gate()
    monkeypatch.setattr(ws_api, "validate_config", gate.wrap(ws_api.validate_config))
    call = Call(
        lambda: env.post(f"/api/workspace/{route}", json={"config": env.config})
    )
    gate.wait_reached()
    env.ws.reset()
    gate.release.set()
    r = call.result()
    assert (r.status_code, r.json()["code"]) == (409, "WORKSPACE_RESET"), r.text
    assert env.ws.config == {}
    assert env.store.list() == []


def test_a_load_that_starts_while_a_reset_waits_leaves_nothing(
    env: Env, uploads: Path
) -> None:
    """The reset waits for the job; an upload in that time is refused or wiped."""
    _, finish = hold_slot(env, "running")
    reset = Call(env.reset)
    assert not reset.finished_within(0.3)
    write(env, "upload")
    finish()
    reset.result()
    assert env.ws.dataframe is None and env.ws.data_ref is None
    assert list(uploads.glob("lizystudio_*")) == []


def test_two_patches_at_once_both_land(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Gate()
    monkeypatch.setattr(
        ws_api, "apply_config_patch", gate.wrap(ws_api.apply_config_patch)
    )

    def patch(path: str, value: Any) -> Any:
        ops = [{"op": "set", "path": path, "value": value}]
        return env.client.patch("/api/workspace/config", json={"ops": ops})

    real = env.ws.set_config_and_overrides
    first_saves = Gate()
    monkeypatch.setattr(env.ws, "set_config_and_overrides", first_saves.wrap(real))
    gate.release.set()
    first = Call(lambda: patch("split.n_splits", 9))
    first_saves.wait_reached()  # it has read the config, and not written yet
    second = Call(lambda: patch("training.seed", 7))
    second.finished_within(0.5)
    first_saves.release.set()
    assert [first.result().status_code, second.result().status_code] == [200, 200]
    saved = env.ws.config
    assert (saved["split"]["n_splits"], saved["training"]["seed"]) == (9, 7)


class HeldReservations:
    """Holds each launch right before it takes the slot, in arrival order."""

    def __init__(self, env: Env, monkeypatch: pytest.MonkeyPatch, count: int) -> None:
        self.gates = [Gate() for _ in range(count)]
        self._next = iter(self.gates)
        real = env.store.create_and_reserve

        def held(**kwargs: Any) -> Any:
            gate = next(self._next, None)
            if gate is not None:
                gate.hold()
            return real(**kwargs)

        monkeypatch.setattr(env.store, "create_and_reserve", held)


@pytest.mark.parametrize("what", ["put", "overrides", "path"])
@pytest.mark.parametrize("with_body", [False, True])
@pytest.mark.parametrize("route", ["fit", "tune"])
def test_a_launch_whose_inputs_changed_is_refused(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    with_body: bool,
    what: str,
) -> None:
    held = HeldReservations(env, monkeypatch, 1)
    body = {"json": {"config": env.config}} if with_body else {}
    call = Call(lambda: env.post(f"/api/workspace/{route}", **body))
    held.gates[0].wait_reached()
    assert write(env, what).status_code == 200
    after = state(env)
    held.gates[0].release.set()

    r = call.result()

    assert (r.status_code, r.json()["code"]) == (409, "JOB_CONFLICT"), r.text
    assert "changed while the job was starting" in r.json()["detail"]
    assert env.store.list() == []
    assert env.store.active_job_id is None
    assert state(env) == after


@pytest.mark.parametrize(
    ("first", "second", "refused"),
    [
        ({}, {"timeout": None}, True),
        ({"n_trials": 5}, {"n_trials": 5, "space": {}}, True),
        ({"space": {"a": {"v": [0, 1]}}}, {"space": {"a": {"v": [False, True]}}}, True),
        ({"timeout": None}, {"timeout": None}, False),
    ],
)
@pytest.mark.parametrize("route", ["fit", "tune"])
def test_a_launch_sees_every_change_of_the_tune_settings(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    first: dict[str, Any],
    second: dict[str, Any],
    refused: bool,
) -> None:
    """An explicit ``null`` is another setting than an absent one, and ``False``
    another value than ``0``, though Python calls each pair equal."""
    monkeypatch.setattr(ws_api, "validate_config", lambda *a: [])
    monkeypatch.setattr(ws_api, "validate_search_space_for_tune", lambda *a: [])
    url = "/api/workspace/config/tuning-overrides"
    assert env.client.put(url, json=first).status_code == 200
    held = HeldReservations(env, monkeypatch, 1)
    call = Call(lambda: env.post(f"/api/workspace/{route}"))
    held.gates[0].wait_reached()
    assert env.client.put(url, json=second).status_code == 200
    held.gates[0].release.set()

    r = call.result()

    if refused:
        assert (r.status_code, r.json()["code"]) == (409, "JOB_CONFLICT"), r.text
        assert env.store.list() == []
    else:
        assert r.status_code == 200, r.text
        join_worker(env.client)


def test_the_same_config_saved_again_does_not_refuse_the_launch(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = HeldReservations(env, monkeypatch, 1)
    call = Call(lambda: env.post("/api/workspace/fit"))
    held.gates[0].wait_reached()
    r = env.client.put("/api/workspace/config", json=env.config)
    assert r.status_code == 200, r.text
    held.gates[0].release.set()
    assert call.result().status_code == 200
    join_worker(env.client)


@pytest.mark.parametrize("failing_read", [1, 2])
@pytest.mark.parametrize("route", ["fit", "tune"])
def test_an_unsteady_holder_row_does_not_skip_the_input_check(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str, failing_read: int
) -> None:
    """Another launch saved its config and took the slot; its row fails one of
    the reads made for this launch. Whatever that read decides, no job starts
    from the inputs that were replaced."""
    held = HeldReservations(env, monkeypatch, 1)
    call = Call(lambda: env.post(f"/api/workspace/{route}"))
    held.gates[0].wait_reached()
    assert write(env, "put").status_code == 200
    other = reserve(env)
    real, reads = env.store._meta.get, []

    def unsteady(job_id: str) -> Any:
        if job_id == other:
            reads.append(job_id)
            if len(reads) == failing_read:
                raise OSError("transient")
        return real(job_id)

    monkeypatch.setattr(env.store._meta, "get", unsteady)
    held.gates[0].release.set()

    r = call.result()

    assert (r.status_code, r.json()["code"]) == (409, "JOB_CONFLICT"), r.text
    assert [job.job_id for job in env.store.list()] == [other]


@pytest.mark.parametrize("first_to_go", [0, 1])
@pytest.mark.parametrize("route", ["fit", "tune"])
def test_of_two_launches_the_one_that_saved_last_starts(
    env: Env, monkeypatch: pytest.MonkeyPatch, route: str, first_to_go: int
) -> None:
    held = HeldReservations(env, monkeypatch, 2)
    training = Gate()
    env.trainer.fit_gate = env.trainer.tune_gate = training
    calls = []
    for i, folds in enumerate((4, 9)):
        body = changed(env.config, folds)
        body["tuning"] = {"optuna": {"params": {"n_trials": folds}}}
        calls.append(
            Call(lambda b=body: env.post(f"/api/workspace/{route}", json={"config": b}))
        )
        held.gates[i].wait_reached()
    held.gates[first_to_go].release.set()
    calls[first_to_go].result()
    held.gates[1 - first_to_go].release.set()

    answers = [call.result() for call in calls]

    assert [r.status_code for r in answers] == [409, 200], [r.text for r in answers]
    assert answers[0].json()["code"] == "JOB_CONFLICT"
    [job] = env.store.list()
    assert job.job_id == answers[1].json()["job_id"]
    assert job.config["split"]["n_splits"] == 9
    assert env.ws.config["split"]["n_splits"] == 9
    assert env.ws.tuning_overrides.n_trials == 9
    training.release.set()
    join_worker(env.client)


def test_active_job_from_the_start_to_the_end_of_a_job(env: Env) -> None:
    assert active_job(env) is None
    pending = reserve(env)
    assert active_job(env) == {"job_id": pending, "status": "pending"}
    env.reset()
    assert active_job(env) is None
    env.reseed()

    child, _ = env.store.create_child(
        backend_name="lizyml", config={}, data_ref=env.ws.data_ref, job_type="tune"
    )
    assert env.status(child.job_id) == "pending"
    assert active_job(env) is None  # it takes the slot when it is admitted

    running, finish = hold_slot(env, "running")
    assert active_job(env) == {"job_id": running, "status": "running"}
    assert env.post(f"/api/jobs/{running}/cancel").status_code == 200
    assert active_job(env) == {"job_id": running, "status": "running"}
    finish()
    assert active_job(env) is None

    env.trainer.fit_gate = None
    paused = env.start_paused_tune()
    assert active_job(env) == {"job_id": paused, "status": "paused"}


def test_a_paused_job_locks_the_config_after_a_restart(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paused = env.start_paused_tune()
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(env.store.jobs_dir))
    with TestClient(create_app()) as client:
        status = client.get("/api/workspace/status").json()
        assert status["active_job"] == {"job_id": paused, "status": "paused"}
        assert status["has_data"] is False
        r = client.put("/api/workspace/config", json=env.config)
        assert r.json()["details"]["job_id"] == paused
        path = str(tmp_path / "train.csv")
        r = client.post("/api/workspace/data/path", json={"path": path})
        assert r.status_code == 200, r.text


def test_an_ended_job_that_still_holds_the_slot_locks_nothing(env: Env) -> None:
    job_id = reserve(env)
    meta = env.store.path_for(job_id, "meta")
    row = json.loads(meta.read_text())
    meta.write_text(json.dumps({**row, "status": "completed"}))
    assert env.store.active_job_id == job_id
    assert active_job(env) is None
    assert write(env, "import").status_code == 200
    assert write(env, "path").status_code == 200


# One wrong value in a row that is otherwise sound.
FIELD_DAMAGE: dict[str, dict[str, Any]] = {
    "unknown status": {"status": "unheard-of"},
    "status": {"status": []},
    "created_at": {"created_at": 42},
    "job_id": {"job_id": "job_elsewhere"},
}
DAMAGE = (
    "missing",
    "{",
    "[]",
    "null",
    '{"format_version": 999}',
    *FIELD_DAMAGE,
)


def spoil(meta: Path, damage: str) -> None:
    if damage == "missing":
        meta.unlink()
    elif damage in FIELD_DAMAGE:
        row = json.loads(meta.read_text())
        meta.write_text(json.dumps({**row, **FIELD_DAMAGE[damage]}))
    else:
        meta.write_text(damage)


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("live", [True, False])
def test_a_holder_whose_row_cannot_be_read(env: Env, live: bool, damage: str) -> None:
    """With a live run it still holds the lock; without one it holds nothing,
    as the next launch takes the slot from it."""
    if live:
        job_id, finish = hold_slot(env, "running")
    else:
        job_id, finish = reserve(env), lambda: None
    meta = env.store.path_for(job_id, "meta")
    row = meta.read_text()
    spoil(meta, damage)
    try:
        assert active_job(env) == (
            {"job_id": job_id, "status": "running"} if live else None
        )
        assert write(env, "put").status_code == (409 if live else 200)
        assert write(env, "path").status_code == (409 if live else 200)
        assert env.client.put("/api/workspace/config", json=env.config).status_code == (
            409 if live else 200
        )
        if not live:
            env.reseed()
            assert env.post("/api/workspace/fit").status_code == 200
            join_worker(env.client)
    finally:
        meta.write_text(row)
        finish()


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("live", [True, False])
def test_a_reset_with_a_damaged_holder_row(
    env: Env, monkeypatch: pytest.MonkeyPatch, live: bool, damage: str
) -> None:
    monkeypatch.setattr(ws_api, "_RESET_WAIT_TIMEOUT", 0.2)
    if live:
        job_id, finish = hold_slot(env, "running")
    else:
        job_id, finish = reserve(env), lambda: None
    meta = env.store.path_for(job_id, "meta")
    row = meta.read_text()
    spoil(meta, damage)
    try:
        r = env.post("/api/workspace/reset")
        assert r.status_code == 200, r.text
        status = env.client.get("/api/workspace/status").json()
        assert (status["has_data"], status["active_job"]) == (False, None)
        assert env.store.active_job_id is None
        assert write(env, "put").status_code == 200
        assert write(env, "path").status_code == 200
    finally:
        meta.write_text(row)
        finish()
    # The late end of the run changes nothing of the cleared workspace.
    assert active_job(env) is None
    assert env.ws.config["split"]["n_splits"] == 9


@pytest.mark.parametrize("damage", DAMAGE)
def test_a_restart_with_a_damaged_row(
    env: Env, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    paused = env.start_paused_tune()
    damaged = "job_damaged"
    source = env.store.path_for(paused, "meta")
    meta = env.store.jobs_dir / damaged / "meta.json"
    meta.parent.mkdir()
    meta.write_text(json.dumps({**json.loads(source.read_text()), "job_id": damaged}))
    spoil(meta, damage)
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(env.store.jobs_dir))
    with TestClient(create_app()) as client:
        r = client.get("/api/workspace/status")
        assert r.json()["active_job"] == {"job_id": paused, "status": "paused"}
        r = client.put("/api/workspace/config", json=env.config)
        assert r.json()["code"] == "WORKSPACE_LOCKED"
    # Now the paused row itself is the damaged one: nothing holds the lock.
    spoil(source, damage)
    with TestClient(create_app()) as client:
        assert client.get("/api/workspace/status").json()["active_job"] is None
        r = client.put("/api/workspace/config", json=env.config)
        assert r.status_code == 200, r.text


@pytest.mark.parametrize("name", [f.name for f in fields(Job)])
def test_every_field_of_a_row_is_checked(env: Env, name: str) -> None:
    """Each value a row holds has its type, or the row counts as damaged."""
    job_id = reserve(env)
    meta = env.store.path_for(job_id, "meta")
    row = json.loads(meta.read_text())
    if name in ("fit_result", "tune_result"):
        assert name not in row  # kept in its own file
        return
    # Malformed warnings are read as none, and the job stays usable (P-0117).
    meta.write_text(json.dumps({**row, name: 42}))
    listed = [job.job_id for job in env.store.list()]
    assert listed == ([job_id] if name == "warnings" else [])


def test_a_job_that_is_force_released_is_told_to_stop(env: Env) -> None:
    """The holder at the end of a reset's wait may have started after the
    reset cancelled the one before it."""
    job_id, finish = hold_slot(env, "running")
    env.store.force_release(job_id)
    assert env.store.is_cancel_requested(job_id)
    finish()


def test_the_api_description_names_the_lock(env: Env) -> None:
    spec = env.client.app.openapi()  # type: ignore[attr-defined]
    status = spec["components"]["schemas"]["WorkspaceStatusResponse"]
    assert "active_job" in status["required"]
    assert {"type": "null"} in status["properties"]["active_job"]["anyOf"]
    holder = spec["components"]["schemas"]["ActiveJobModel"]
    assert sorted(holder["properties"]["status"]["enum"]) == sorted(HOLDERS)
    routes = [
        ("put", "config"),
        ("patch", "config"),
        ("put", "config/tuning-overrides"),
        ("post", "config/upload"),
        ("post", "data/path"),
        ("post", "data/upload"),
        ("post", "fit"),
        ("post", "tune"),
    ]
    undeclared = [
        (method, path)
        for method, path in routes
        if "application/problem+json"
        not in spec["paths"][f"/api/workspace/{path}"][method]["responses"]
        .get("409", {})
        .get("content", {})
    ]
    assert undeclared == []
