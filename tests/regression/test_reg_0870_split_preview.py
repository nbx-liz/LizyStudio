"""Regression #870: arithmetic fold sizes and stored split spellings."""

from __future__ import annotations

from itertools import product
from typing import Any

import pytest
from lizyml.splitters.purged_time_series import PurgedTimeSeriesSplitter
from lizyml.splitters.time_series import TimeSeriesSplitter

from lizystudio.services import data

# Shared with the HTTP regression so both entry points check the same cases.
# Each case carries the stored fields, effective preview options, and fold sizes.
SPLIT_CASES = [
    pytest.param(
        103,
        {"method": "time_series"},
        (0, None, None),
        [(23, 20), (43, 20), (63, 20), (83, 20)],
        id="time-remainder",
    ),
    pytest.param(
        100,
        {"method": "time_series", "test_size_max": 5},
        (0, None, 5),
        [(80, 5), (85, 5), (90, 5), (95, 5)],
        id="time-test-limit",
    ),
    pytest.param(
        100,
        {"method": "time_series", "train_size_max": 10, "test_size_max": 5},
        (0, 10, 5),
        [(10, 5)] * 4,
        id="time-both-limits",
    ),
    pytest.param(
        100,
        {"method": "time_series", "gap": 25},
        (25, None, None),
        [(0, 20), (15, 20), (35, 20), (55, 20)],
        id="time-large-gap",
    ),
    pytest.param(
        100,
        {"method": "time_series", "test_size_max": 30},
        (0, None, 30),
        [(0, 30), (10, 30), (40, 30), (70, 30)],
        id="time-large-test",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "purge_gap": 7},
        (7, None, None),
        [(13, 20), (33, 20), (53, 20), (73, 20)],
        id="purged-gap",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "purge_gap": 25},
        (25, None, None),
        [(15, 20), (35, 20), (55, 20)],
        id="purged-skips-fold",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "test_size_max": 5},
        (0, None, 5),
        [(20, 5), (40, 5), (60, 5), (80, 5)],
        id="purged-test-limit",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "train_size_max": 10, "test_size_max": 30},
        (0, 10, 30),
        [(10, 20)] * 4,
        id="purged-both-limits",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "train_size_max": 0},
        (0, 0, None),
        [(20, 20), (40, 20), (60, 20), (80, 20)],
        id="purged-zero-limit",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "purge_window": 7.0},
        (7, None, None),
        [(13, 20), (33, 20), (53, 20), (73, 20)],
        id="purged-legacy-window",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "purge_gap": 3, "embargo": 4.0},
        (7, None, None),
        [(13, 20), (33, 20), (53, 20), (73, 20)],
        id="purged-legacy-embargo",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "purge_gap": 3, "embargo_pct": 4.0},
        (7, None, None),
        [(13, 20), (33, 20), (53, 20), (73, 20)],
        id="purged-legacy-embargo-pct",
    ),
    pytest.param(
        100,
        {"method": "purged_time_series", "purge_gap": 3, "gap": 4.0},
        (7, None, None),
        [(13, 20), (33, 20), (53, 20), (73, 20)],
        id="purged-legacy-gap",
    ),
    pytest.param(
        100,
        {
            "method": "group_time_series",
            "gap": 1,
            "train_size_max": 2,
            "test_size_max": 1,
        },
        (1, None, None),
        [(19, 20), (39, 20), (59, 20), (79, 20)],
        id="group-time-control",
    ),
]


@pytest.mark.parametrize("n,split,options,expected", SPLIT_CASES)
def test_fixed_sizes(
    n: int,
    split: dict[str, Any],
    options: tuple[int, int | None, int | None],
    expected: list[tuple[int, int]],
) -> None:
    gap, train_limit, test_limit = options
    preview = data.compute_split_preview(
        n,
        split["method"],
        4,
        gap=gap,
        max_train_size=train_limit,
        max_test_size=test_limit,
    )
    assert [(f.train_size, f.valid_size) for f in preview.folds] == expected
    assert [f.fold for f in preview.folds] == list(range(len(expected)))
    assert preview.n_splits == 4


@pytest.mark.parametrize("n,split,options,expected", SPLIT_CASES)
def test_stored_options(
    n: int,
    split: dict[str, Any],
    options: tuple[int, int | None, int | None],
    expected: list[tuple[int, int]],
) -> None:
    actual = data.split_preview_options(split)
    assert actual == options
    assert all(value is None or type(value) is int for value in actual)


@pytest.mark.parametrize("strategy", ["time_series", "purged_time_series"])
def test_matches_lizyml_grid(strategy: str) -> None:
    compared = 0
    for n, s, gap, train_limit, test_limit in product(
        (60, 97, 100, 103),
        (2, 4, 7),
        (0, 7, 25),
        (None, 0, 1, 10, 500),
        (None, 1, 5, 30),
    ):
        if strategy == "time_series":
            splitter = TimeSeriesSplitter(
                s, gap=gap, max_train_size=train_limit, max_test_size=test_limit
            )
            try:
                expected = [
                    (len(train), len(valid)) for train, valid in splitter.split(n)
                ]
            except ValueError:
                # Oversized gaps or test windows are intentionally previewed even
                # when TimeSeriesSplitter rejects them (fixed cases above).
                continue
        else:
            splitter = PurgedTimeSeriesSplitter(
                s, purge_gap=gap, max_train_size=train_limit, max_test_size=test_limit
            )
            expected = [(len(train), len(valid)) for train, valid in splitter.split(n)]
        compared += 1
        preview = data.compute_split_preview(
            n,
            strategy,
            s,
            gap=gap,
            max_train_size=train_limit,
            max_test_size=test_limit,
        )
        case = (strategy, n, s, gap, train_limit, test_limit)
        assert [(f.train_size, f.valid_size) for f in preview.folds] == expected, case
        assert [f.fold for f in preview.folds] == list(range(len(expected))), case
    assert compared > 200
