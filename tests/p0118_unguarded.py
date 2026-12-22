"""A backend without the ``BackendMemoryGuard`` capability (P-0118 tests).

It answers every ``BackendAdapter`` method through a real lizyml adapter whose
budget was never set, and has neither the budget entry nor the estimate: any
attempt to use them is an ``AttributeError``.
"""

from __future__ import annotations

from typing import Any

from lizystudio.backends.lizyml.adapter import LizyMLAdapter

_GUARD_NAMES = frozenset(
    {"set_memory_budget", "memory_budget_bytes", "estimate_fit_memory"}
)


class UnguardedAdapter:
    def __init__(self) -> None:
        self._inner = LizyMLAdapter()

    def __getattr__(self, name: str) -> Any:
        if name in _GUARD_NAMES or name == "_inner":
            raise AttributeError(name)
        return getattr(self._inner, name)
