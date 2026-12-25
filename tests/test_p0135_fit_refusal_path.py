"""A classified Fit estimate refusal identifies its config field (P-0135)."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from lizystudio.backends.exceptions import BackendRefusalError
from lizystudio.services.memory_guard import fit_memory_errors


class RefusingBackend:
    memory_budget_bytes = 10

    def __init__(self, context: dict[str, Any]) -> None:
        self.context = context

    def set_memory_budget(self, budget_bytes: int | None) -> None:
        raise AssertionError

    def estimate_fit_memory(self, config: Any, dataframe: Any) -> Any:
        raise BackendRefusalError(
            "Seed rejected.",
            backend_code="CONFIG_INVALID",
            reason="seed_out_of_range",
            remedy="Correct the seed",
            context=self.context,
        )


@pytest.mark.parametrize("field", ["training.seed", None])
def test_a_classified_fit_refusal_uses_its_field_if_present(field: str | None) -> None:
    backend = RefusingBackend({} if field is None else {"field": field})
    assert fit_memory_errors(backend, {}, pd.DataFrame()) == [
        {
            "path": field or "",
            "message": "Seed rejected. Correct the seed.",
            "severity": "error",
            "suggested_fix": None,
        }
    ]
