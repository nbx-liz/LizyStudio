"""Contract: the endpoint tables of ``docs/api.md`` list exactly the routes
the application serves (#629).

The reference once missed five shipped routes for seven releases. Only the
method and the path are compared; the descriptions stay prose.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

from lizystudio.server import create_app

pytestmark = pytest.mark.unit

Route = tuple[str, str]

_API_MD = Path(__file__).resolve().parents[2] / "docs" / "api.md"
# The operations of an OpenAPI path item.
_METHODS = {"GET", "PUT", "POST", "DELETE", "OPTIONS", "HEAD", "PATCH", "TRACE"}


def _shape(path: str) -> str:
    """The path without the names of its parameters."""
    return re.sub(r"\{[^}]*\}", "{}", path)


def _served() -> set[Route]:
    return {
        (method.upper(), _shape(path))
        for path, operations in create_app().openapi()["paths"].items()
        for method in operations
        if method.upper() in _METHODS
    }


def _documented(markdown: str) -> list[Route]:
    """The rows of the ``Method | Path`` tables in the Endpoints section.

    A line of such a table that names no method or no path is an error, not a
    line to skip.
    """
    section = markdown.split("\n## Endpoints\n", 1)[1].split("\n## ", 1)[0]
    rows: list[Route] = []
    in_fence = in_table = False
    for line in section.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if in_fence or not line.strip():
            in_table = False
        elif cells[:2] == ["Method", "Path"]:
            in_table = True
        elif in_table and not re.fullmatch(r":?-+:?", cells[0]):
            path = re.fullmatch(r"`(/[^`\s]*)`", cells[1]) if cells[1:] else None
            assert cells[0] in _METHODS and path, f"unreadable endpoint row: {line}"
            rows.append((cells[0], _shape(path[1])))
    return rows


def _differences(served: set[Route], markdown: str) -> dict[str, list[Route]]:
    def resolve(route: Route) -> Route:
        # The server redirects ``/x`` to ``/x/`` when it serves only the latter.
        redirected = (route[0], route[1] + "/")
        return redirected if route not in served and redirected in served else route

    rows = Counter(resolve(route) for route in _documented(markdown))
    return {
        "routes without a row": sorted(served - set(rows)),
        "rows without a route": sorted(set(rows) - served),
        "routes with two rows": sorted(route for route, n in rows.items() if n > 1),
    }


_NONE: dict[str, list[Route]] = {
    "routes without a row": [],
    "rows without a route": [],
    "routes with two rows": [],
}


def test_every_route_has_a_row_and_every_row_a_route() -> None:
    served = _served()
    assert served, "the application lists no routes"
    assert _differences(served, _API_MD.read_text(encoding="utf-8")) == _NONE


_TABLE = "# API\n\n## Endpoints\n\n| Method | Path | Text |\n|---|---|---|\n"
_ROW = "| GET | `/a` | text |\n"


@pytest.mark.parametrize(
    ("served", "markdown", "expected"),
    [
        pytest.param({("GET", "/a")}, _TABLE + _ROW, {}, id="equal"),
        pytest.param({("GET", "/a/")}, _TABLE + _ROW, {}, id="redirected"),
        pytest.param(
            {("GET", "/a"), ("HEAD", "/a")},
            _TABLE + _ROW,
            {"routes without a row": [("HEAD", "/a")]},
            id="head-route-without-row",
        ),
        pytest.param(
            {("GET", "/a")},
            _TABLE + _ROW + "| HEAD | `/a` | text |\n",
            {"rows without a route": [("HEAD", "/a")]},
            id="head-row-without-route",
        ),
        pytest.param(
            {("GET", "/a"), ("GET", "/a/")},
            _TABLE + _ROW,
            {"routes without a row": [("GET", "/a/")]},
            id="both-slash-forms-served",
        ),
        pytest.param(
            {("GET", "/a")},
            _TABLE + _ROW + "|  GET  |`/b`  | text |\n",
            {"rows without a route": [("GET", "/b")]},
            id="padded-row",
        ),
        pytest.param(
            {("GET", "/a")},
            _TABLE + _ROW + "GET | `/b` | text\n",
            {"rows without a route": [("GET", "/b")]},
            id="row-without-outer-pipes",
        ),
        pytest.param(
            {("GET", "/a"), ("GET", "/b")},
            _TABLE
            + _ROW
            + "\n## Notes\n\n| Method | Path |\n|---|---|\n| GET | `/b` |\n",
            {"routes without a row": [("GET", "/b")]},
            id="row-outside-the-section",
        ),
        pytest.param(
            {("GET", "/a")},
            _TABLE + _ROW + _ROW,
            {"routes with two rows": [("GET", "/a")]},
            id="two-rows",
        ),
    ],
)
def test_differences_are_reported(
    served: set[Route], markdown: str, expected: dict[str, list[Route]]
) -> None:
    assert _differences(served, markdown) == _NONE | expected


@pytest.mark.parametrize("row", ["| get | `/b` | text |\n", "| GET | /b | text |\n"])
def test_an_unreadable_row_is_refused(row: str) -> None:
    with pytest.raises(AssertionError, match="unreadable endpoint row"):
        _differences({("GET", "/a")}, _TABLE + _ROW + row)
