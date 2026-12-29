"""Merge catalog search rows with stored Tune intent."""

from typing import Any


def is_fixed_row(row: Any) -> bool:
    return isinstance(row, dict) and row.get("type") == "fixed"


def merge_space(
    defaults: dict[str, dict[str, Any]], overrides: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    return {
        key: row
        for key, row in {**defaults, **overrides}.items()
        if not is_fixed_row(row)
    }
