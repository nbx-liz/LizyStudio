"""Contract: the endpoint tables of ``docs/api.md`` list exactly the routes
the application serves (#629).

The reference once missed five shipped routes for seven releases. Only the
method and the path are compared; the descriptions stay prose.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from lizystudio.server import create_app

pytestmark = pytest.mark.unit

_API_MD = Path(__file__).resolve().parents[2] / "docs" / "api.md"
_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_ROW = re.compile(rf"^\| ({'|'.join(_METHODS)}) \| `([^`]+)` \|", re.MULTILINE)


def _key(method: str, path: str) -> tuple[str, str]:
    """Ignore the name of a path parameter and a trailing slash, which the
    server redirects."""
    return method, re.sub(r"\{[^}]*\}", "{}", path).rstrip("/")


def _served() -> set[tuple[str, str]]:
    paths = create_app().openapi()["paths"]
    return {
        _key(method.upper(), path)
        for path, operations in paths.items()
        for method in operations
        if method.upper() in _METHODS
    }


def _documented() -> list[tuple[str, str]]:
    return [_key(m, p) for m, p in _ROW.findall(_API_MD.read_text(encoding="utf-8"))]


def test_every_route_has_a_row_and_every_row_a_route() -> None:
    served = _served()
    documented = _documented()
    assert served, "the application lists no routes"

    assert served - set(documented) == set(), "routes without a row in docs/api.md"
    assert set(documented) - served == set(), "rows that name no route"
    assert len(documented) == len(set(documented)), "a route has two rows"
