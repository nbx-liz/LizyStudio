"""Request admission checks at the application boundary."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from starlette.types import Message
from starlette.websockets import WebSocketDisconnect

from lizystudio.backends.types import DataRef
from lizystudio.server import create_app
from lizystudio.ws.progress import get_allowed_ws_origins
from tests.lifecycle_seed import seed_job

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "host",
    [
        "localhost:",
        "localhost:65536",
        "localhost:x",
        "",
        "localhost.example",
        "127.0.0.1.example",
        "localhost, testserver",
        "user@localhost",
        "localhost:port",
        "[::1",
        "unlisted.example",
    ],
)
def test_invalid_host(client: TestClient, host: str) -> None:
    response = client.get("/api/workspace/status", headers={"host": host})
    assert response.status_code == 403
    assert response.json()["code"] == "HOST_NOT_ALLOWED"
    assert client.get("/api/workspace/status").json()["has_data"] is False


@pytest.mark.parametrize(
    ("variable", "entry"),
    [
        ("LIZYSTUDIO_ALLOWED_HOSTS", "localhost:80"),
        ("LIZYSTUDIO_ALLOWED_HOSTS", "*"),
        ("LIZYSTUDIO_ALLOWED_HOSTS", "http://a"),
        ("LIZYSTUDIO_ALLOWED_HOSTS", "user@localhost"),
        ("LIZYSTUDIO_ALLOWED_HOSTS", "a b"),
        ("LIZYSTUDIO_CORS_ALLOWED_ORIGINS", "http://localhost/"),
        ("LIZYSTUDIO_CORS_ALLOWED_ORIGINS", "*"),
        ("LIZYSTUDIO_WS_ALLOWED_ORIGINS", "*"),
        ("LIZYSTUDIO_WS_ALLOWED_ORIGINS", "https://localhost/path"),
    ],
)
def test_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch, variable: str, entry: str
) -> None:
    monkeypatch.setenv(variable, entry)
    with pytest.raises(ValueError) as exc:
        create_app()
    assert variable in str(exc.value)
    assert entry in str(exc.value)
    monkeypatch.delenv(variable)
    get_allowed_ws_origins.cache_clear()
    create_app()


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST:8501",
        "localhost.",
        "127.0.0.1:9000",
        "192.168.1.5",
        "[::1]:8501",
        "testserver",
    ],
)
def test_valid_host(client: TestClient, host: str) -> None:
    response = client.get("/api/workspace/status", headers={"host": host})
    assert response.status_code == 200
    assert response.json()["has_data"] is False


@pytest.mark.parametrize(
    ("headers", "method", "code"),
    [
        ([], "GET", "HOST_NOT_ALLOWED"),
        (
            [(b"host", b"localhost"), (b"host", b"testserver")],
            "GET",
            "HOST_NOT_ALLOWED",
        ),
        ([(b"host", b"local\xffhost")], "GET", "HOST_NOT_ALLOWED"),
        ([(b"host", b"[::1")], "GET", "HOST_NOT_ALLOWED"),
        (
            [
                (b"host", b"localhost"),
                (b"origin", b"http://localhost"),
                (b"origin", b"http://localhost"),
            ],
            "POST",
            "ORIGIN_NOT_ALLOWED",
        ),
        (
            [(b"host", b"localhost"), (b"origin", b"http://local\xffhost")],
            "POST",
            "ORIGIN_NOT_ALLOWED",
        ),
    ],
)
def test_raw_header_refusal(
    client: TestClient, headers: list[tuple[bytes, bytes]], method: str, code: str
) -> None:
    messages: list[Message] = []

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise AssertionError("Unexpected receive")

    async def send(message: Message) -> None:
        messages.append(message)

    async def request() -> None:
        await client.app(
            {
                "type": "http",
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": "/api/workspace/status",
                "raw_path": b"/api/workspace/status",
                "query_string": b"",
                "headers": headers,
                "server": ("localhost", 8501),
                "client": ("127.0.0.1", 1234),
                "root_path": "",
            },
            receive,
            send,
        )

    asyncio.run(asyncio.wait_for(request(), timeout=2))
    assert messages[0]["status"] == 403
    body = json.loads(messages[1]["body"])
    assert body["code"] == code
    control = client.request(method, "/api/workspace/status")
    if method == "GET":
        assert control.json()["has_data"] is False
    else:
        assert control.json()["detail"] == "Method Not Allowed"


@pytest.fixture()
def probe_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("LIZYSTUDIO_CORS_ALLOWED_ORIGINS", "https://http.example")
    monkeypatch.setenv("LIZYSTUDIO_WS_ALLOWED_ORIGINS", "https://ws.example")
    monkeypatch.setenv("LIZYSTUDIO_ALLOWED_HOSTS", "testserver, custom.example")
    app = create_app()

    @app.api_route("/guard-probe", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def probe() -> dict[str, bool]:
        return {"reached": True}

    app.router.routes.insert(0, app.router.routes.pop())
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "origin",
    [
        "null",
        "",
        "http://localhost:9001",
        "https://localhost:9000",
        "http://localhost:9000/",
        "http://localhost:65536",
        "https://ws.example",
        "http://localhost.:9000",
    ],
)
def test_origin_refusal(probe_client: TestClient, method: str, origin: str) -> None:
    headers = {"host": "localhost:9000", "origin": origin}
    response = probe_client.request(method, "/guard-probe", headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
    headers["origin"] = "http://localhost:9000"
    assert probe_client.request(method, "/guard-probe", headers=headers).json() == {
        "reached": True
    }


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        ("localhost:80", "http://localhost"),
        ("localhost.", "http://localhost."),
        ("custom.example", "https://http.example"),
        ("http.example", None),
        ("ws.example", None),
    ],
)
def test_accepted_origins(
    probe_client: TestClient, host: str, origin: str | None
) -> None:
    headers = {"host": host}
    if origin is not None:
        headers["origin"] = origin
    assert probe_client.post("/guard-probe", headers=headers).json() == {
        "reached": True
    }


def test_read_only_and_preflight(probe_client: TestClient) -> None:
    headers = {"origin": "https://ws.example"}
    assert probe_client.get("/guard-probe", headers=headers).json() == {"reached": True}
    headers["access-control-request-method"] = "POST"
    assert probe_client.options("/guard-probe", headers=headers).status_code == 400
    headers["origin"] = "https://http.example"
    accepted = probe_client.options("/guard-probe", headers=headers)
    assert accepted.status_code == 200
    assert accepted.headers["access-control-allow-origin"] == "https://http.example"
    headers["host"] = "localhost:"
    refused = probe_client.options("/guard-probe", headers=headers)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "HOST_NOT_ALLOWED"


def test_unknown_method_checks_origin(probe_client: TestClient) -> None:
    invalid = probe_client.request("TRACE", "/guard-probe", headers={"origin": "null"})
    assert invalid.status_code == 403
    assert invalid.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
    valid = probe_client.request("TRACE", "/guard-probe")
    assert valid.status_code == 405
    assert valid.json()["detail"] == "Method Not Allowed"


def test_refusal_headers_and_metrics(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    registry = client.app.state.metrics.registry

    def count(name: str) -> float:
        return sum(
            sample.value
            for metric in registry.collect()
            for sample in metric.samples
            if sample.name == name
        )

    names = ("lizystudio_requests_total", "lizystudio_request_duration_seconds_count")
    before = [count(name) for name in names]
    with caplog.at_level(logging.WARNING):
        response = client.get("/api/workspace/status", headers={"host": "localhost:x"})
    assert response.status_code == 403
    assert "localhost:x" not in caplog.text
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body == {
        "type": "about:blank",
        "title": "Forbidden",
        "status": 403,
        "detail": body["detail"],
        "code": "HOST_NOT_ALLOWED",
        "details": {},
        "validation_errors": None,
    }
    assert "LIZYSTUDIO_ALLOWED_HOSTS" in body["detail"]
    assert [count(name) for name in names] == before
    accepted = client.get("/api/workspace/status")
    assert accepted.json()["has_data"] is False
    assert [count(name) for name in names] == [value + 1 for value in before]
    for header in (
        "content-security-policy",
        "x-content-type-options",
        "x-frame-options",
        "referrer-policy",
        "permissions-policy",
    ):
        assert response.headers[header] == accepted.headers[header]


def test_ws_same_origin_and_refused_handshake(
    probe_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    broadcaster = probe_client.app.state.broadcaster
    path = "/ws/jobs/probe/progress"
    with (
        patch.object(
            broadcaster, "subscribe", wraps=broadcaster.subscribe
        ) as subscribe,
        pytest.raises(WebSocketDisconnect) as exc,
        probe_client.websocket_connect(
            path, headers={"host": "localhost:9000", "origin": "https://http.example"}
        ),
    ):
        pytest.fail("Unexpected WebSocket accept")
    assert exc.value.code == 1008
    subscribe.assert_not_called()
    assert "ORIGIN_NOT_ALLOWED WS" in caplog.text
    subscribed = threading.Event()
    original_subscribe = broadcaster.subscribe

    def subscribe_and_signal(job_id: str) -> Any:
        queue = original_subscribe(job_id)
        subscribed.set()
        return queue

    with (
        patch.object(broadcaster, "subscribe", side_effect=subscribe_and_signal),
        probe_client.websocket_connect(
            path, headers={"host": "localhost:9000", "origin": "http://localhost:9000"}
        ) as session,
    ):
        assert subscribed.wait(timeout=2)
        broadcaster.send_progress("probe", current=1, total=2, message="test")
        assert session.receive_json()["type"] == "progress"
        broadcaster.send_completed("probe", "done")
        assert session.receive_json()["type"] == "completed"


def test_ws_host_refusal(
    probe_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    broadcaster = probe_client.app.state.broadcaster
    path = "/ws/jobs/host-probe/progress"
    with (
        patch.object(
            broadcaster, "subscribe", wraps=broadcaster.subscribe
        ) as subscribe,
        pytest.raises(WebSocketDisconnect) as exc,
        probe_client.websocket_connect(path, headers={"host": "localhost:"}),
    ):
        pytest.fail("Unexpected WebSocket accept")
    assert exc.value.code == 1008
    subscribe.assert_not_called()
    assert "HOST_NOT_ALLOWED WS" in caplog.text
    with probe_client.websocket_connect(path, headers={"host": "localhost:9000"}) as ws:
        broadcaster.send_completed("host-probe", "done")
        assert ws.receive_json()["type"] == "completed"


def _headers(host: str | None, origin: str | None = None) -> list[tuple[bytes, bytes]]:
    return [
        (name, value.encode("ascii"))
        for name, value in ((b"host", host), (b"origin", origin))
        if value is not None
    ]


def _with_headers(client: TestClient, headers: list[tuple[bytes, bytes]]) -> TestClient:
    # Preserve absent and repeated fields in the raw ASGI scope.
    async def app(scope: Any, receive: Any, send: Any) -> None:
        scope["headers"] = [
            (key, value)
            for key, value in scope["headers"]
            if key not in (b"host", b"origin")
        ] + headers
        await client.app(scope, receive, send)

    return TestClient(app)


def _ws_messages(
    client: TestClient, headers: list[tuple[bytes, bytes]]
) -> tuple[list[Message], int]:
    broadcaster = client.app.state.broadcaster
    broadcaster.send_completed("table", "done")
    messages: list[Message] = []

    async def receive() -> Message:
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        messages.append(message)

    async def connect() -> None:
        await client.app(
            {
                "type": "websocket",
                "scheme": "ws",
                "http_version": "1.1",
                "path": "/ws/jobs/table/progress",
                "raw_path": b"/ws/jobs/table/progress",
                "query_string": b"",
                "headers": headers,
                "server": ("localhost", 8501),
                "client": ("127.0.0.1", 1234),
                "root_path": "",
                "subprotocols": [],
            },
            receive,
            send,
        )

    with patch.object(
        broadcaster, "subscribe", wraps=broadcaster.subscribe
    ) as subscribe:
        asyncio.run(asyncio.wait_for(connect(), timeout=2))
        return messages, subscribe.call_count


def _assert_ws_accepted(client: TestClient, headers: list[tuple[bytes, bytes]]) -> None:
    messages, count = _ws_messages(client, headers)
    assert [message["type"] for message in messages] == [
        "websocket.accept",
        "websocket.send",
    ]
    assert json.loads(messages[1]["text"])["type"] == "completed"
    assert count == 1


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST:8501",
        "localhost.",
        "127.0.0.1:9000",
        "192.168.1.5",
        "[::1]:8501",
        "http.example",
        "ws.example",
        "custom.example",
    ],
)
def test_host_table_accepted(probe_client: TestClient, host: str) -> None:
    headers = _headers(host)
    assert (
        _with_headers(probe_client, headers)
        .get("/api/workspace/status")
        .json()["has_data"]
        is False
    )
    _assert_ws_accepted(probe_client, headers)


@pytest.mark.parametrize("transport", ["http", "websocket"])
@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "localhost.evil.example",
        "127.0.0.1.evil.example",
        "evil.example:localhost",
        "localhost:x",
        "localhost:65536",
        "localhost, evil.example",
        "user@localhost",
        "[::1",
        "",
        None,
        "duplicate",
    ],
)
def test_host_table_refused(
    probe_client: TestClient,
    host: str | None,
    transport: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    headers = _headers(host, "https://ws.example")
    if host == "duplicate":
        headers = _headers("localhost", "https://ws.example") + [
            (b"host", b"evil.example")
        ]
    valid = _headers("localhost", "https://ws.example")
    if transport == "http":
        response = _with_headers(probe_client, headers).get("/api/workspace/status")
        assert response.status_code == 403
        assert response.json()["code"] == "HOST_NOT_ALLOWED"
        assert (
            _with_headers(probe_client, valid)
            .get("/api/workspace/status")
            .json()["has_data"]
            is False
        )
    else:
        messages, count = _ws_messages(probe_client, headers)
        assert messages == [{"type": "websocket.close", "code": 1008}]
        assert count == 0
        assert "HOST_NOT_ALLOWED WS /ws/jobs/table/progress" in caplog.text
        _assert_ws_accepted(probe_client, valid)


_ORIGIN_REFUSALS = [
    ("localhost:9000", "http://evil.example"),
    ("localhost:9000", "http://localhost:9001"),
    ("localhost:9000", "https://localhost:9000"),
    ("localhost.", "http://localhost"),
    ("localhost", "http://localhost."),
    ("localhost", "null"),
    ("localhost", ""),
    ("localhost", "duplicate"),
    ("localhost", "http://localhost/path"),
    ("localhost", "http://localhost:65536"),
]
_ORIGIN_ACCEPTS = [
    ("localhost:9000", None),
    ("localhost:9000", "http://localhost:9000"),
    ("localhost.", "http://localhost."),
    ("localhost:80", "http://localhost"),
    ("localhost", "http://localhost:80"),
]


def _origin_headers(host: str, origin: str | None) -> list[tuple[bytes, bytes]]:
    if origin == "duplicate":
        return _headers(host, f"http://{host}") + [(b"origin", b"http://evil.example")]
    return _headers(host, origin)


@pytest.mark.parametrize(
    ("host", "origin", "allowed"),
    [
        *[(host, origin, False) for host, origin in _ORIGIN_REFUSALS],
        ("localhost", "https://http.example", False),
        *[(host, origin, True) for host, origin in _ORIGIN_ACCEPTS],
        ("localhost", "https://ws.example", True),
    ],
)
def test_ws_origin_table(
    probe_client: TestClient,
    host: str,
    origin: str | None,
    allowed: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    headers = _origin_headers(host, origin)
    if allowed:
        _assert_ws_accepted(probe_client, headers)
    else:
        messages, count = _ws_messages(probe_client, headers)
        assert [message["type"] for message in messages] == ["websocket.close"]
        assert messages[0]["code"] == 1008
        assert count == 0
        assert "ORIGIN_NOT_ALLOWED WS /ws/jobs/table/progress" in caplog.text
        assert messages == [{"type": "websocket.close", "code": 1008}]
        _assert_ws_accepted(probe_client, _headers(host, f"http://{host}"))


@pytest.fixture()
def saved_workspace(
    probe_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    monkeypatch.setattr("lizystudio.security.ALLOWED_FILES_ROOT", tmp_path)
    csv = tmp_path / "data.csv"
    csv.write_text("x,target\n" + "".join(f"{i},{i % 2}\n" for i in range(50)))
    assert (
        probe_client.post(
            "/api/workspace/data/path", json={"path": str(csv)}
        ).status_code
        == 200
    )
    config = probe_client.get(
        "/api/workspace/config/defaults?task=binary&target=target"
    ).json()
    saved = probe_client.put("/api/workspace/config", json=config)
    assert saved.status_code == 200, saved.text
    return saved.json()["config"]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    ("host", "origin", "allowed"),
    [
        *[(host, origin, False) for host, origin in _ORIGIN_REFUSALS],
        ("localhost", "https://ws.example", False),
        *[(host, origin, True) for host, origin in _ORIGIN_ACCEPTS],
        ("localhost", "https://http.example", True),
    ],
)
def test_http_origin_table(
    probe_client: TestClient,
    saved_workspace: dict[str, Any],
    method: str,
    host: str,
    origin: str | None,
    allowed: bool,
) -> None:
    store = probe_client.app.state.job_store
    job = store.create(
        backend_name="lizyml",
        config=saved_workspace,
        data_ref=DataRef(
            source_type="path",
            path="data.csv",
            filename="data.csv",
            fingerprint="test",
            shape=(50, 2),
        ),
        job_type="fit",
    )
    job.status = "completed"
    seed_job(store, job)
    job_path = f"/api/jobs/{job.job_id}"
    config_path = "/api/workspace/config"
    path = {
        "POST": "/api/workspace/reset",
        "PUT": config_path,
        "PATCH": config_path,
        "DELETE": job_path,
    }[method]
    before_status = probe_client.get("/api/workspace/status").json()
    before_preview = probe_client.get("/api/workspace/data/preview").json()
    before_job = probe_client.get(job_path).json()
    n_splits = 3 if saved_workspace["split"]["n_splits"] != 3 else 4
    config = {
        **saved_workspace,
        "split": {**saved_workspace["split"], "n_splits": n_splits},
    }
    body = {
        "PUT": config,
        "PATCH": {"ops": [{"op": "set", "path": "split.n_splits", "value": n_splits}]},
    }.get(method)

    def send(headers: list[tuple[bytes, bytes]]) -> Any:
        return _with_headers(probe_client, headers).request(method, path, json=body)

    result = send(_origin_headers(host, origin))
    if not allowed:
        assert result.status_code == 403, result.text
        assert (result.json()["error"] if method == "DELETE" else result.json())[
            "code"
        ] == "ORIGIN_NOT_ALLOWED"
        assert probe_client.get("/api/workspace/status").json() == before_status
        assert probe_client.get("/api/workspace/data/preview").json() == before_preview
        assert probe_client.get(config_path).json() == saved_workspace
        assert probe_client.get(job_path).json() == before_job
        result = send(_headers(host, f"http://{host}"))
    assert result.status_code == 200, result.text
    if method == "POST":
        assert probe_client.get("/api/workspace/status").json()["has_data"] is False
        assert probe_client.get(config_path).json() == {}
    elif method == "DELETE":
        assert probe_client.get(job_path).json()["error"]["code"] == "JOB_NOT_FOUND"
    else:
        assert probe_client.get(config_path).json()["split"]["n_splits"] == n_splits


@pytest.mark.parametrize(
    "path", ["/api/workspace", "/api/workspace/status", "/api/workspaces", "/api/jobs"]
)
@pytest.mark.parametrize(
    ("header", "value", "code", "variable"),
    [
        ("host", "unlisted.example", "HOST_NOT_ALLOWED", "LIZYSTUDIO_ALLOWED_HOSTS"),
        (
            "origin",
            "https://unlisted.example",
            "ORIGIN_NOT_ALLOWED",
            "LIZYSTUDIO_CORS_ALLOWED_ORIGINS",
        ),
    ],
)
def test_error_contract_on_route(
    client: TestClient,
    path: str,
    header: str,
    value: str,
    code: str,
    variable: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    refused = client.post(path, headers={header: value}, follow_redirects=False)
    assert refused.status_code == 403
    body = refused.json()
    if path in ("/api/workspace", "/api/workspace/status"):
        message = body["detail"]
        assert body == {
            "type": "about:blank",
            "title": "Forbidden",
            "status": 403,
            "detail": message,
            "code": code,
            "details": {},
            "validation_errors": None,
        }
        assert refused.headers["content-type"] == "application/problem+json"
    else:
        message = body["error"]["message"]
        assert body == {"error": {"code": code, "message": message, "details": {}}}
        assert refused.headers["content-type"] == "application/json"
    assert variable in message
    assert value not in refused.text
    assert value not in caplog.text
    assert f"{code} POST {path}" in caplog.text
    control = client.post(path, follow_redirects=False)
    assert control.status_code != 403
    for name in (
        "content-security-policy",
        "x-content-type-options",
        "x-frame-options",
        "referrer-policy",
        "permissions-policy",
    ):
        assert refused.headers[name] == control.headers[name]


@pytest.mark.parametrize("raw", ["", " , , "])
@pytest.mark.parametrize(
    "variable",
    [
        "LIZYSTUDIO_ALLOWED_HOSTS",
        "LIZYSTUDIO_CORS_ALLOWED_ORIGINS",
        "LIZYSTUDIO_WS_ALLOWED_ORIGINS",
    ],
)
def test_blank_configuration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    variable: str,
    raw: str,
) -> None:
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv(variable, raw)
    with TestClient(create_app()) as client:
        assert (
            client.get("/api/workspace/status", headers={"host": "localhost"}).json()[
                "has_data"
            ]
            is False
        )
        assert client.post(
            "/api/workspace/reset",
            headers={"host": "localhost", "origin": "http://localhost:5173"},
        ).json() == {"status": "ok"}
        if variable == "LIZYSTUDIO_WS_ALLOWED_ORIGINS" and raw:
            messages, count = _ws_messages(
                client, _headers("localhost", "http://localhost:5173")
            )
            assert [message["type"] for message in messages] == ["websocket.close"]
            assert messages[0]["code"] == 1008
            assert count == 0
            _assert_ws_accepted(client, _headers("localhost"))
        else:
            _assert_ws_accepted(client, _headers("localhost", "http://localhost:5173"))


@pytest.mark.parametrize(
    ("variable", "entry"),
    [
        ("LIZYSTUDIO_ALLOWED_HOSTS", "extra.example"),
        ("LIZYSTUDIO_CORS_ALLOWED_ORIGINS", "https://extra.example"),
        ("LIZYSTUDIO_WS_ALLOWED_ORIGINS", "https://extra.example"),
    ],
)
def test_blank_entries_with_valid_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    entry: str,
) -> None:
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv(variable, f", {entry} , ,")
    with TestClient(create_app()) as client:
        assert (
            client.get(
                "/api/workspace/status", headers={"host": "extra.example"}
            ).json()["has_data"]
            is False
        )
        if variable == "LIZYSTUDIO_CORS_ALLOWED_ORIGINS":
            assert client.post(
                "/api/workspace/reset", headers={"host": "localhost", "origin": entry}
            ).json() == {"status": "ok"}
        elif variable == "LIZYSTUDIO_WS_ALLOWED_ORIGINS":
            _assert_ws_accepted(client, _headers("localhost", entry))
        else:
            _assert_ws_accepted(client, _headers(entry))


@pytest.mark.parametrize("websocket", [False, True])
def test_refusal_log_escapes_path(
    client: TestClient, caplog: pytest.LogCaptureFixture, websocket: bool
) -> None:
    if websocket:
        path = "/ws/jobs/one%0Atwo/progress"
        method = "WS"
        with (
            pytest.raises(WebSocketDisconnect) as exc,
            client.websocket_connect(path, headers={"host": "unlisted.example"}),
        ):
            pytest.fail("Unexpected WebSocket accept")
        assert exc.value.code == 1008
    else:
        path = "/api/one%0Atwo"
        method = "GET"

        @client.app.get("/api/one\ntwo")
        def probe() -> dict[str, str]:
            return {"status": "ok"}

        # Keep the probe reachable when the built SPA has a catch-all route.
        client.app.router.routes.insert(0, client.app.router.routes.pop())
        response = client.get(path, headers={"host": "unlisted.example"})
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "lizystudio.request_guard"
    ]
    escaped = path.replace("%0A", r"\n")
    assert messages == [f"HOST_NOT_ALLOWED {method} {escaped}"]
    assert len(messages[0].splitlines()) == 1
    if websocket:
        client.app.state.broadcaster.send_completed("one\ntwo", "done")
        with client.websocket_connect(path) as session:
            assert session.receive_json()["type"] == "completed"
    else:
        assert client.get(path).json() == {"status": "ok"}
