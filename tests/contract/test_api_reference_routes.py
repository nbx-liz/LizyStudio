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
_ENDPOINTS = "| Method | Path | Description |"
_WEBSOCKETS = "| Path | Direction | Description |"
_FENCED = "(a fenced block)"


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


def _visible(markdown: str) -> str:
    """The document without its fenced blocks, each replaced by one line.

    A fence can hide any text after it, so only one form is read: a line of
    three backticks with an optional language opens a block, and a line of three
    backticks alone closes it. HTML can hide text as well and is refused.
    """
    lines: list[str] = []
    in_fence = False
    for line in markdown.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            known = r"```" if in_fence else r"```[a-z]*"
            assert re.fullmatch(known, line), f"unreadable: fence {line!r}"
            in_fence = not in_fence
            if in_fence:
                lines.append(_FENCED)
        elif not in_fence:
            html = line.lstrip().startswith("<") or "<!--" in line
            assert not html, f"unreadable: HTML {line!r}"
            lines.append(line)
    assert not in_fence, "unreadable: a fence that is not closed"
    return "\n".join(lines)


def _documented(markdown: str) -> list[Route]:
    """The rows of the endpoint tables in the Endpoints section.

    Only one way to write such a table is read, one that Markdown renders as a
    table. Anything else in the section that could look like a row is an error,
    not a row to count or to skip.
    """
    _, *sections = re.split(r"(?m)^## Endpoints$", _visible(markdown))
    assert len(sections) == 1, "unreadable: not one visible Endpoints section"
    section = re.split(r"(?m)^#{1,2}(?:[ \t]|$)", sections[0])[0]
    assert _FENCED not in section, "unreadable: a fence in Endpoints"
    # An indented table can be code, an indented "#" may or may not end the
    # section, and a line of "-" or "=" makes a heading.
    other = re.search(r"(?m)^[ \t]+(#|\S.*\|)|^[ \t]*(-+|=+)[ \t]*$", section)
    assert not other, f"unreadable: {other and other[0]!r}"
    rows: list[Route] = []
    for block in re.split(r"\n[ \t]*\n", section.strip()):
        if "|" not in block:
            continue
        lines = block.split("\n")
        assert lines[0] in (_ENDPOINTS, _WEBSOCKETS) and re.fullmatch(
            r"\|(-+\|){3}", "".join(lines[1:2])
        ), f"unreadable: {block!r}"
        for line in lines[2:]:
            method = r"([A-Z]+) \| " if lines[0] == _ENDPOINTS else "()"
            row = re.fullmatch(rf"\| {method}`(/[^`\s|]*)` \| \S.* \|", line)
            assert row and row[1] in {*_METHODS, ""}, f"unreadable: {line!r}"
            if row[1]:
                rows.append((row[1], _shape(row[2])))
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


_HEAD = f"{_ENDPOINTS}\n|---|---|---|\n"
_TABLE = f"# API\n\n## Endpoints\n\n{_HEAD}"
_ROW = "| GET | `/a` | text |\n"
_ROW_B = "| GET | `/b` | text |\n"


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
            {("GET", "/a"), ("GET", "/b")},
            f"{_TABLE}{_ROW}\n## Notes\n\n{_HEAD}{_ROW_B}",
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


@pytest.mark.parametrize(
    "added",
    [
        pytest.param("| get | `/b` | text |\n", id="lower-case-method"),
        pytest.param("| GET | /b | text |\n", id="path-without-code"),
        pytest.param("|  GET  | `/b` | text |\n", id="padded-row"),
        pytest.param("GET | `/b` | text\n", id="row-without-outer-pipes"),
        pytest.param("| --- | `/b` | text |\n", id="dashes-as-method"),
        pytest.param("| GET | `/{a|b}` | text |\n", id="pipe-in-path"),
        pytest.param(f"\n{_ENDPOINTS}\n{_ROW_B}", id="no-separator"),
        pytest.param(f"\n{_ENDPOINTS}\n", id="header-only"),
        pytest.param(f"\n{_WEBSOCKETS}\n|---|---|---|\n{_ROW_B}", id="other-table"),
        pytest.param(f"\nNotes\n---\n\n{_HEAD}{_ROW_B}", id="underlined-heading"),
        pytest.param(f"\n  ## Notes\n\n{_HEAD}{_ROW_B}", id="indented-heading"),
        pytest.param(f"\n{_ROW_B}", id="row-without-table"),
        pytest.param(f"\n| Verb | Path | Text |\n|---|---|---|\n{_ROW_B}", id="header"),
        pytest.param(f"\n~~~\n\n{_HEAD}{_ROW_B}\n~~~\n", id="tilde-fence"),
        pytest.param(f"\n```\n\n{_HEAD}{_ROW_B}\n```\n", id="backtick-fence"),
        pytest.param(f"\n<!--\n\n{_HEAD}{_ROW_B}\n-->\n", id="comment"),
        pytest.param(f"\n    {_ENDPOINTS}\n    |---|---|---|\n", id="indented"),
    ],
)
def test_a_row_that_may_not_render_is_refused(added: str) -> None:
    assert _documented(_TABLE + _ROW) == [("GET", "/a")]
    with pytest.raises(AssertionError, match="^unreadable: "):
        _documented(_TABLE + _ROW + added)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("```\n", "\n## Error codes\n```\n"),
        ("~~~~ text\n```\n", "\n## Error codes\n~~~~\n"),
        ("```\n", ""),
        ("```\n```~`\n\n", ""),
        ("```\n```json\n\n", "\n## Error codes\n```\n"),
        ("````\n```\n", "\n## Error codes\n````\n"),
        ("   ```\n", "\n## Error codes\n   ```\n"),
        ("<!--\n", "\n## Error codes\n-->\n"),
        ("<pre>\n", "\n## Error codes\n</pre>\n"),
    ],
    ids=[
        "backticks",
        "tildes",
        "not-closed",
        "mixed-marker",
        "language-in-fence",
        "longer-fence",
        "indented-fence",
        "comment",
        "html",
    ],
)
def test_a_hidden_section_is_refused(before: str, after: str) -> None:
    section = _TABLE.removeprefix("# API\n") + _ROW
    example = "# API\n\n```json\n{}\n```\n"
    assert _documented(example + section) == [("GET", "/a")]
    with pytest.raises(AssertionError, match="^unreadable: "):
        _documented(example + before + section + after)
