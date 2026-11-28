"""Issue #799 root 1: a config write must answer with the stored view.

``GET /config`` returns ``get_legacy_config_view`` (stored config plus a
sparse ``tuning`` block synthesised from the tuning overrides).  The write
routes answer with the request body (PUT, upload) or the raw stored config
(PATCH), so the frontend caches something the server would not return.

Each case is ``xfail(strict=True)`` until root 1 is fixed; then it must pass.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from httpx import Response

pytestmark = pytest.mark.integration

_XFAIL = pytest.mark.xfail(strict=True, reason="#799 root 1")


def _defaults(client: TestClient) -> dict[str, Any]:
    res = client.get("/api/workspace/config/defaults?task=binary&target=y")
    assert res.status_code == 200
    return res.json()


def _with_tuning(client: TestClient, tuning: dict[str, Any]) -> dict[str, Any]:
    body = copy.deepcopy(_defaults(client))
    body["tuning"] = tuning
    return body


def _put_empty_tuning(client: TestClient) -> Response:
    # An empty tuning block is absorbed into overrides; the view omits it.
    return client.put("/api/workspace/config", json=_with_tuning(client, {}))


def _put_derived_direction(client: TestClient) -> Response:
    # The metric-derived direction is dropped on absorb (P-0116 D5), so the
    # view lacks it while the body (and the answer) carries it.
    tuning = {"optuna": {"params": {"direction": "maximize", "n_trials": 7}}}
    return client.put("/api/workspace/config", json=_with_tuning(client, tuning))


def _patch_after_override(client: TestClient) -> Response:
    # The stored config holds no tuning; the view adds it from the overrides.
    tuning = {"optuna": {"params": {"n_trials": 7}}}
    put = client.put("/api/workspace/config", json=_with_tuning(client, tuning))
    assert put.status_code == 200, put.text
    ops = [{"op": "set", "path": "training.seed", "value": 5}]
    return client.patch("/api/workspace/config", json={"ops": ops})


def _upload_after_override(client: TestClient) -> Response:
    # Upload keeps ``tuning`` in the stored config, while the view takes it
    # from the (older) overrides: answer says 11 trials, GET says 7.
    first = {"optuna": {"params": {"n_trials": 7}}}
    put = client.put("/api/workspace/config", json=_with_tuning(client, first))
    assert put.status_code == 200, put.text
    body = _with_tuning(client, {"optuna": {"params": {"n_trials": 11}}})
    payload = yaml.safe_dump(body).encode()
    return client.post(
        "/api/workspace/config/upload", files={"file": ("c.yaml", payload)}
    )


_CASES: list[tuple[str, Callable[[TestClient], Response]]] = [
    ("put_empty_tuning", _put_empty_tuning),
    ("put_derived_direction", _put_derived_direction),
    ("patch_after_override", _patch_after_override),
    ("upload_after_override", _upload_after_override),
]


@pytest.mark.parametrize(
    ("write"),
    [pytest.param(fn, id=name, marks=_XFAIL) for name, fn in _CASES],
)
def test_write_answer_config_equals_next_get(
    client: TestClient, write: Callable[[TestClient], Response]
) -> None:
    res = write(client)
    assert res.status_code == 200, res.text
    answered = res.json()["config"]
    stored_view = client.get("/api/workspace/config").json()
    assert answered == stored_view
