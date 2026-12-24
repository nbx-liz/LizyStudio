"""Regression tests for missing values in the data preview (Issue #855).

A Parquet file can hold columns that refuse an empty string (categories,
nullable numbers and booleans) or whose missing value cannot be serialized
(dates, durations). The preview answered 500 for each of them.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from lizystudio.services.data import load_dataframe

pytestmark = pytest.mark.integration

DATES = pd.to_datetime(["2024-01-01", None, "2024-01-03"])

# The type the column has after the load, the column with its second value
# missing, and what the preview shows.
COLUMNS: dict[str, tuple[str, pd.Series, list[Any]]] = {
    "category": (
        "category",
        pd.Series(["c1", None, "c3"], dtype="category"),
        ["c1", "", "c3"],
    ),
    "Int64": ("Int64", pd.Series([1, None, 3], dtype="Int64"), [1, "", 3]),
    "Float64": (
        "Float64",
        pd.Series([0.5, None, 1.5], dtype="Float64"),
        [0.5, "", 1.5],
    ),
    "boolean": (
        "boolean",
        pd.Series([True, None, False], dtype="boolean"),
        [True, "", False],
    ),
    "datetime": (
        "datetime64[us]",
        pd.Series(DATES.as_unit("us")),
        ["2024-01-01T00:00:00", "", "2024-01-03T00:00:00"],
    ),
    "datetime_tz": (
        "datetime64[us, UTC]",
        pd.Series(DATES.as_unit("us").tz_localize("UTC")),
        ["2024-01-01T00:00:00Z", "", "2024-01-03T00:00:00Z"],
    ),
    "timedelta": (
        "timedelta64[us]",
        pd.Series(pd.to_timedelta(["1D", None, "3D"]).as_unit("us")),
        ["P1D", "", "P3D"],
    ),
    "float64": ("float64", pd.Series([0.5, None, 1.5]), [0.5, "", 1.5]),
    # Text would be loaded as a string column, decimals stay objects.
    "object": (
        "object",
        pd.Series([Decimal("1.10"), None, Decimal("3.30")], dtype="object"),
        ["1.10", "", "3.30"],
    ),
    "string": (
        "string",
        pd.Series(["s1", None, "s3"], dtype="string"),
        ["s1", "", "s3"],
    ),
}


def _preview(client: TestClient, path: Path) -> dict[str, Any]:
    loaded = client.post("/api/workspace/data/path", json={"path": str(path)})
    assert loaded.status_code == 200, loaded.text
    res = client.get("/api/workspace/data/preview?rows=3")
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


@pytest.mark.parametrize("name", COLUMNS)
def test_parquet_preview_shows_a_missing_value_as_empty(
    client: TestClient, tmp_path: Path, name: str
) -> None:
    dtype, column, shown = COLUMNS[name]
    path = tmp_path / "data.parquet"
    pd.DataFrame({"n": [1, 2, 3], "x": column}).to_parquet(path)
    assert str(load_dataframe(str(path))["x"].dtype) == dtype

    body = _preview(client, path)

    assert body["columns"] == ["n", "x"]
    assert [row["x"] for row in body["data"]] == shown
    assert [type(row["x"]) for row in body["data"]] == [type(v) for v in shown]
    assert [row["n"] for row in body["data"]] == [1, 2, 3]


def test_csv_preview_is_unchanged(client: TestClient, tmp_path: Path) -> None:
    path = tmp_path / "data.csv"
    path.write_text("i,f,s,b,m\n1,0.5,x,True,\n2,,,False,\n3,2.0,z,True,\n")

    rows = _preview(client, path)["data"]

    assert [list(row.values()) for row in rows] == [
        [1, 0.5, "x", True, ""],
        [2, "", "", False, ""],
        [3, 2.0, "z", True, ""],
    ]
    # 1 == 1.0 == True in Python, but not in the JSON.
    assert [type(v) for v in rows[0].values()] == [int, float, str, bool, str]
    assert [type(v) for v in rows[2].values()] == [int, float, str, bool, str]
