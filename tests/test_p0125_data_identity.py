"""The fingerprint and the one comparison of data with a job (P-0125).

Acceptance criterion 6, and the function half of criterion 4.
"""

from __future__ import annotations

import io
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from lizystudio.backends.types import DataRef
from lizystudio.services.data import make_data_ref, matches_data_ref
from tests.p0125_support import KINDS, Kind, different, old_fingerprint

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).resolve().parent / "fixtures"
_LEGACY_JOBS = _FIXTURES / "lizyml021" / "jobs"
# The 0.21 jobs were trained on this file (byte-identical copy).
_LEGACY_DATA = _FIXTURES / "lizyml" / "binary_no_cal" / "data.csv"


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {"n": [1, 2, 3], "same": [1, 2, 3], "f": [0.5, 1.5, -2.0], "s": list("abc")}
    )


def _ref(frame: pd.DataFrame) -> DataRef:
    return make_data_ref(
        frame, source_type="path", path="/data/train.csv", filename="train.csv"
    )


def _fingerprint(frame: pd.DataFrame) -> str:
    return _ref(frame).fingerprint


def _old_ref(frame: pd.DataFrame) -> DataRef:
    return replace(_ref(frame), fingerprint=old_fingerprint(frame))


# --- 6. The fingerprint -------------------------------------------------------


def test_the_fingerprint_of_a_fixed_frame_is_pinned() -> None:
    """A change of this value refuses every job recorded with the old one."""
    assert _fingerprint(_frame()) == "n1:c125f498384d43d8"


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param(_frame().rename(columns={"f": "g"}), id="renamed"),
        pytest.param(_frame()[["same", "n", "s", "f"]], id="reordered"),
        pytest.param(_frame().assign(f=[0.5, 1.5, -2.5]), id="value"),
        # Two columns of equal values whose names trade places.
        pytest.param(
            _frame().rename(columns={"n": "same", "same": "n"}), id="names_swapped"
        ),
    ],
)
def test_a_difference_changes_the_fingerprint(changed: pd.DataFrame) -> None:
    assert changed.shape == _frame().shape
    assert _fingerprint(changed) != _fingerprint(_frame())
    assert not matches_data_ref(changed, _ref(_frame()))


def test_a_comma_in_a_name_is_not_a_boundary() -> None:
    rows = [[1, 2], [3, 4]]
    left = pd.DataFrame(rows, columns=["a,b", "c"])
    right = pd.DataFrame(rows, columns=["a", "b,c"])
    assert _fingerprint(left) != _fingerprint(right)


@pytest.mark.parametrize(
    "columns",
    [
        [0, 1],
        [pd.Timestamp("2026-01-01"), pd.Timestamp("2026-01-02")],
        pd.MultiIndex.from_tuples([("a", 1), ("a", 2)]),
        ["é", "line\nbreak"],
        pd.Index(["\ud800", "é"], dtype=object),
    ],
)
def test_any_column_label_can_be_fingerprinted(columns: Any) -> None:
    """Every load makes a fingerprint, so no label may raise."""
    frame = pd.DataFrame([[1, 2], [3, 4]], columns=columns)
    assert matches_data_ref(frame.copy(), _ref(frame))


def test_the_dtype_name_is_not_part_of_the_fingerprint() -> None:
    """The Proposal accepts this gap: equal values, another dtype."""
    frame = _frame()
    assert _fingerprint(frame.astype({"s": "category"})) == _fingerprint(frame)


def test_the_row_index_is_part_of_the_fingerprint() -> None:
    """As in the old formula, and in lizyml's own check of a stored study."""
    assert _fingerprint(_frame().set_axis([5, 6, 7])) != _fingerprint(_frame())


def _column(values: Any, dtype: Any) -> pd.DataFrame:
    return pd.DataFrame({"f": pd.Series(values, dtype=dtype)})


def _raw(values: list[int], dtype: str) -> pd.DataFrame:
    return pd.DataFrame({"f": np.array(values, dtype=dtype)})


def _csv(text: str) -> pd.DataFrame:
    return pd.read_csv(io.StringIO(text))


#: Unequal columns whose bits pandas reads as the same unsigned integers, or
#: whose objects it hashes as the same text.
_HASHED_ALIKE = {
    "csv_float_int": (
        _csv("f\n0.0\n1.0\n"),
        _csv("f\n0\n4607182418800017408\n"),
    ),
    "int8_int16": (_raw([-1], "i1"), _raw([255], "i2")),
    "int64_uint64": (_raw([-1], "i8"), _raw([2**64 - 1], "u8")),
    "float32_int32": (_raw([1], "f4"), _raw([1065353216], "i4")),
    "float32_float64": (_raw([1], "f4"), _raw([1], "f8") * 1065353216 * 2**-1074),
    "datetime_units": (_raw([5], "M8[s]"), _raw([5], "M8[ns]")),
    "datetime_int": (_raw([5], "M8[ns]"), _raw([5], "i8")),
    "timedelta_units": (_raw([5], "m8[s]"), _raw([5], "m8[ns]")),
    "timedelta_datetime": (_raw([5], "m8[ns]"), _raw([5], "M8[ns]")),
    "zone_naive": (
        _raw([5], "M8[ns]").apply(lambda column: column.dt.tz_localize("UTC")),
        _raw([5], "M8[ns]"),
    ),
    "nullable": (_column([-1, None], "Int8"), _column([255, None], "Int16")),
    "nullable_unsigned": (_column([-1], "Int64"), _column([2**64 - 1], "UInt64")),
    "arrow": (_column([-1], "int8[pyarrow]"), _column([255], "int16[pyarrow]")),
    "periods": (
        _column(pd.PeriodIndex.from_ordinals([5], freq="D"), None),
        _column(pd.PeriodIndex.from_ordinals([5], freq="M"), None),
    ),
    "categories": (
        _raw([-1], "i1").astype("category"),
        _raw([255], "i2").astype("category"),
    ),
    "bytes_text": (_column([b"a"], object), _column(["a"], object)),
    "decimal_text": (_column([Decimal("1.5")], object), _column(["1.5"], object)),
    "date_text": (_column([date(2026, 1, 2)], object), _column(["2026-01-02"], object)),
}


@pytest.mark.parametrize("where", ["column", "index", "index_level"])
@pytest.mark.parametrize("name", _HASHED_ALIKE)
def test_unequal_values_that_pandas_hashes_alike_do_not_match(
    name: str, where: str
) -> None:
    left, right = _HASHED_ALIKE[name]
    if where != "column":
        keys = ["f"] if where == "index" else ["f", "k"]
        left = left.assign(k=1, y=0).set_index(keys)
        right = right.assign(k=1, y=0).set_index(keys)
    assert left.shape == right.shape
    assert matches_data_ref(left.copy(), _ref(left))
    assert not matches_data_ref(right, _ref(left))
    assert not matches_data_ref(left, _ref(right))


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (_raw([-1, 2], "i1"), _raw([-1, 2], "i8")),
        (_raw([1, 2], "u2"), _raw([1, 2], "u8")),
        (_raw([1, 2], "f4") / 2, _raw([1, 2], "f8") / 2),
        (_column([1, 2], "Int8"), _raw([1, 2], "i8")),
        (_column([1, None], "Int8"), _column([1, None], "Int64")),
        (_column(["a", None], object), _column(["a", None], "str")),
        (_column(["b", None, "a"], "str"), _column(["b", None, "a"], "category")),
        (
            _column(["a", None], object),
            _column(["a", None], object).astype("category"),
        ),
        (_raw([3, 1, 3], "i8"), _raw([3, 1, 3], "i8").astype("category")),
        (
            _column([None, None], "str"),
            _column([None, None], "str").astype("category"),
        ),
    ],
)
def test_equal_values_of_another_width_or_container_match(
    left: pd.DataFrame, right: pd.DataFrame
) -> None:
    assert matches_data_ref(right, _ref(left))
    assert matches_data_ref(left, _ref(right))


def test_columns_that_share_a_name_are_each_compared() -> None:
    frame = pd.DataFrame([[1, 0.5], [2, 1.5]], columns=["a", "a"])
    other = pd.DataFrame([[1, 0.5], [2, 2.5]], columns=["a", "a"])
    assert matches_data_ref(frame.copy(), _ref(frame))
    assert not matches_data_ref(other, _ref(frame))


@pytest.mark.parametrize(
    "frame",
    [
        pd.DataFrame(),
        pd.DataFrame(index=[1, 2]),
        pd.DataFrame({"a": []}),
        _column([None, None], object),
        _column([True, None], "boolean"),
        _column([1.5, None], "Float32"),
        _column([1, "a", None, 2.5], object),
        _column([(1, 2), (3, 4)], object),
        _raw([1, 2], "c8"),
        _raw([1, 2], "f2"),
        _column(pd.interval_range(0, 2), None),
        _column([0, 0, 1], pd.SparseDtype("int64", 0)),
        _column(pd.to_datetime(["2026-01-01", None]).tz_localize("Asia/Tokyo"), None),
        _column(pd.to_datetime(["2026-01-01", None]), "timestamp[us][pyarrow]"),
        _column([1, None], "int64[pyarrow]"),
        _column([1.5, None], "double[pyarrow]"),
        _column([True, None], "bool[pyarrow]"),
        _column(["a", None], "string[pyarrow]"),
        _column([1.5, 2.5, 1.5], "category"),
    ],
)
def test_any_frame_has_a_stable_fingerprint_and_is_left_as_it_was(
    frame: pd.DataFrame,
) -> None:
    before = frame.copy(deep=True)
    assert matches_data_ref(before, _ref(frame))
    pd.testing.assert_frame_equal(frame, before)


# --- The comparison -----------------------------------------------------------


def test_the_same_data_matches_whatever_its_path_and_name() -> None:
    ref = replace(_ref(_frame()), source_type="upload", path="/x", filename="y.csv")
    assert matches_data_ref(_frame(), ref)


@pytest.mark.parametrize("kind", KINDS)
def test_different_data_does_not_match_a_new_ref(kind: Kind) -> None:
    assert not matches_data_ref(different(_frame(), kind, "n"), _ref(_frame()))


def test_an_old_ref_is_compared_by_the_formula_that_made_it() -> None:
    ref = _old_ref(_frame())
    assert matches_data_ref(_frame(), ref)
    assert not matches_data_ref(different(_frame(), "values", "n"), ref)
    assert not matches_data_ref(different(_frame(), "rows", "n"), ref)
    # The accepted gap: the old formula never saw the names.
    assert matches_data_ref(different(_frame(), "names", "n"), ref)
    # Accepted too: nor how the bits of a number are read.
    floats, integers = _HASHED_ALIKE["csv_float_int"]
    assert matches_data_ref(integers, _old_ref(floats))


@pytest.mark.parametrize("shape", [(4, 4), (3, 5), (4, 3)])
def test_the_shape_is_compared_beside_the_fingerprint(shape: tuple[int, int]) -> None:
    assert not matches_data_ref(_frame(), replace(_ref(_frame()), shape=shape))


@pytest.mark.parametrize("fingerprint", ["", "n1:", "n2:0123456789abcdef", "abc123"])
def test_a_fingerprint_that_cannot_match_refuses(fingerprint: str) -> None:
    ref = replace(_ref(_frame()), fingerprint=fingerprint)
    assert not matches_data_ref(_frame(), ref)


@pytest.mark.parametrize("old", [True, False])
@pytest.mark.parametrize(
    "value", [{"a": 1}, [1, 2], np.array([1, 2]), {"a": [{"b": np.array([1])}]}]
)
def test_values_with_no_hash_do_not_match_and_are_logged(
    value: Any, old: bool, caplog: pytest.LogCaptureFixture
) -> None:
    frame = _frame().assign(f=[value] * 3)
    ref = _old_ref(_frame()) if old else _ref(_frame())
    with caplog.at_level("WARNING", logger="lizystudio.services.data"):
        assert not matches_data_ref(frame, ref)
    [record] = caplog.records
    assert "unhashable type" in record.getMessage()
    with pytest.raises(TypeError, match="unhashable type"):
        _ref(frame)  # a load of such a file answers as it did


def test_missing_data_or_a_missing_ref_refuses() -> None:
    assert not matches_data_ref(None, _ref(_frame()))
    assert not matches_data_ref(_frame(), None)


@pytest.mark.parametrize("job_id", ["job_dbf2caf8", "job_b957fd80", "job_a598af37"])
def test_jobs_lizyml_021_wrote_are_compared_with_their_data(job_id: str) -> None:
    raw = json.loads((_LEGACY_JOBS / job_id / "meta.json").read_text())["data_ref"]
    ref = DataRef(**{**raw, "shape": tuple(raw["shape"])})
    assert ref.fingerprint == "e7fabc99d1c0212c"
    frame = pd.read_csv(_LEGACY_DATA)

    assert matches_data_ref(frame, ref)
    assert not matches_data_ref(different(frame, "values", "Fare"), ref)
    assert not matches_data_ref(different(frame, "rows"), ref)
