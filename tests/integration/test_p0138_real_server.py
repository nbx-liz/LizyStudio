"""Request admission through a loopback uvicorn server."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn

import lizystudio.security as security
from lizystudio.server import create_app

pytestmark = pytest.mark.integration


def test_admission_on_read_only_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(security, "ALLOWED_FILES_ROOT", tmp_path)
    first = tmp_path / "first.csv"
    first.write_text(
        "x,target\n" + "".join(f"{i + 123456},{i % 2}\n" for i in range(50))
    )
    second = tmp_path / "second.csv"
    second.write_text("x,target\n" + "".join(f"{i},{i % 2}\n" for i in range(50)))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(), log_config=None))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while (
                not server.started and thread.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            assert server.started
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                connection.request(
                    "GET", "/api/workspace/status", headers={"Host": "unlisted.example"}
                )
                response = connection.getresponse()
                assert response.status == 403
                assert json.loads(response.read())["code"] == "HOST_NOT_ALLOWED"
                connection.request(
                    "GET",
                    "/api/workspace/status",
                    headers={"Host": f"localhost:{port}"},
                )
                response = connection.getresponse()
                assert response.status == 200
                assert json.loads(response.read())["has_data"] is False

                def request(
                    method: str,
                    path: str,
                    body: object = None,
                    *,
                    host: str = f"localhost:{port}",
                    origin: str | None = None,
                ) -> tuple[int, dict[str, Any]]:
                    headers = {"Host": host}
                    if origin is not None:
                        headers["Origin"] = origin
                    payload = None
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                        payload = json.dumps(body)
                    connection.request(method, path, body=payload, headers=headers)
                    reply = connection.getresponse()
                    return reply.status, json.loads(reply.read())

                workspace = "/api/workspace"
                status, loaded = request(
                    "POST", f"{workspace}/data/path", {"path": str(first)}
                )
                assert status == 200
                assert loaded["data_ref"]["path"] == str(first)
                status, config = request(
                    "GET", f"{workspace}/config/defaults?task=binary&target=target"
                )
                assert status == 200
                status, saved = request("PUT", f"{workspace}/config", config)
                assert status == 200
                status, preview = request("GET", f"{workspace}/data/preview")
                assert status == 200
                assert preview["data"][0]["x"] == 123456

                def assert_unchanged() -> None:
                    assert request("GET", f"{workspace}/data/preview") == (200, preview)
                    assert request("GET", f"{workspace}/config") == (
                        200,
                        saved["config"],
                    )
                    status, body = request("GET", f"{workspace}/status")
                    assert status == 200
                    assert body["data_ref"]["filename"] == first.name

                for method, path, body in (
                    ("POST", f"{workspace}/data/path", {"path": str(second)}),
                    ("GET", f"{workspace}/data/preview", None),
                ):
                    status, refused = request(method, path, body, host="evil.example")
                    assert status == 403
                    assert refused["code"] == "HOST_NOT_ALLOWED"
                    assert "data" not in refused
                    assert "123456" not in json.dumps(refused)
                    assert_unchanged()
                status, refused = request(
                    "POST", f"{workspace}/reset", origin="http://evil.example"
                )
                assert status == 403
                assert refused["code"] == "ORIGIN_NOT_ALLOWED"
                assert_unchanged()

                with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
                    raw.sendall(
                        (
                            f"POST {workspace}/reset HTTP/1.1\r\n"
                            f"Host: localhost:{port}\r\n"
                            "Host: evil.example\r\nContent-Length: 0\r\n"
                            "Connection: close\r\n\r\n"
                        ).encode("ascii")
                    )
                    with raw.makefile("rb") as stream:
                        assert 400 <= int(stream.readline().split()[1]) < 500
                assert_unchanged()
                assert request("POST", f"{workspace}/reset") == (200, {"status": "ok"})
                status, body = request("GET", f"{workspace}/status")
                assert status == 200
                assert body["has_data"] is False and body["has_config"] is False
                # Correcting only the Host permits the previously refused load.
                status, body = request(
                    "POST", f"{workspace}/data/path", {"path": str(second)}
                )
                assert status == 200
                assert body["data_ref"]["path"] == str(second)
            finally:
                connection.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()
