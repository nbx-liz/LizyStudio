"""The fingerprint and the one comparison of data with a job (P-0125).

Acceptance criterion 6, and the function half of criterion 4.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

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
    assert _fingerprint(_frame()) == "n1:056c16a9d6c6f627"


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


@pytest.mark.parametrize("shape", [(4, 4), (3, 5), (4, 3)])
def test_the_shape_is_compared_beside_the_fingerprint(shape: tuple[int, int]) -> None:
    assert not matches_data_ref(_frame(), replace(_ref(_frame()), shape=shape))


@pytest.mark.parametrize("fingerprint", ["", "n1:", "n2:0123456789abcdef", "abc123"])
def test_a_fingerprint_that_cannot_match_refuses(fingerprint: str) -> None:
    ref = replace(_ref(_frame()), fingerprint=fingerprint)
    assert not matches_data_ref(_frame(), ref)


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
