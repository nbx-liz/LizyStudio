"""The training memory budget: its value, its texts and its log (P-0118).

Backend-agnostic. The server reads :data:`BUDGET_ENV` once, at start, with
:func:`parse_memory_budget` and hands the bytes to the adapter; a subprocess
child gets the same bytes in its launch arguments and never reads the
variable. ``None`` stands for ``off``: nothing is checked.

Every decision is logged, passes included, so the firing rate of the guard
can be read from the server log (:func:`log_decision`). In the server the
line goes to uvicorn's logger, the one that prints INFO under ``lizystudio``.
A child has no such logger: it replaces the sink with one that hands the line
to the parent (``services/subprocess_runner.py``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from lizystudio.backends.types import FitMemoryEstimate

BUDGET_ENV = "LIZYSTUDIO_TRAINING_MEMORY_BUDGET_GIB"
OFF = "off"
GIB = 2**30

DEFAULT_GIB = 4
_MIN_GIB = Decimal("0.1")
_MAX_GIB = Decimal(1_000_000)

#: Where a decision was taken: the four points of P-0118.
POINT_FIT_REQUEST = "fit_request"
POINT_WORKER_FIT = "worker_fit"
POINT_TUNE_ROUND = "tune_round"
POINT_TRIAL = "trial"

PASS = "pass"
OVER_BUDGET = "over_budget"
UNASSESSABLE = "unassessable"

#: How every message ends that a different budget would change.
RAISE_HINT = f"raise {BUDGET_ENV} and restart the server"
#: The explicit way out, for what the estimate cannot judge.
OFF_HINT = f"To train without any memory check, start the server with {BUDGET_ENV}=off"


def parse_memory_budget(raw: str | None) -> int | None:
    """The budget in bytes for the variable's value *raw* (``None``: unset).

    ``None`` is returned for ``off`` alone. Any value that is not ``off`` or a
    number of GiB from 0.1 to 1,000,000 raises :class:`ValueError`, which
    stops the server from starting: a misspelt budget never means "no check".
    """
    if raw is None:
        return DEFAULT_GIB * GIB
    if raw == OFF:
        return None
    try:
        # Decimal also reads "1_0" and non-ASCII digits; neither is a number
        # a user means to write here.
        value = Decimal(raw) if raw.isascii() and "_" not in raw else None
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite() or not _MIN_GIB <= value <= _MAX_GIB:
        msg = (
            f"{BUDGET_ENV} must be a number of GiB from {_MIN_GIB} to {_MAX_GIB}, "
            f"or '{OFF}', got {raw!r}"
        )
        raise ValueError(msg)
    numerator, denominator = Fraction(value).as_integer_ratio()
    return numerator * GIB // denominator


def gib_texts(*amounts: int) -> tuple[str, ...]:
    """*amounts* in GiB, with as many decimals (2 to 12) as tell them apart."""
    texts: tuple[str, ...] = ()
    for digits in range(2, 13):
        texts = tuple(f"{amount / GIB:.{digits}f} GiB" for amount in amounts)
        zero = f"{0:.{digits}f} GiB"
        if len(set(texts)) == len(set(amounts)) and zero not in texts:
            break
    return texts


def not_estimated_message(cause: str) -> str:
    """Why a training with no estimate is refused; *cause* is safe to show."""
    return f"The memory of this training could not be estimated: {cause.rstrip('. ')}."


def over_budget_message(estimate: FitMemoryEstimate, budget: int) -> str:
    """What a Fit whose *estimate* is over *budget* is refused with."""
    needed, allowed = gib_texts(estimate.estimate_bytes, budget)
    return (
        f"This training is estimated to need {needed} of memory, over the "
        f"budget of {allowed}."
    )


def over_budget_remedy(estimate: FitMemoryEstimate) -> str:
    return f"{estimate.remedy}, or {RAISE_HINT}"


def _server_log(line: str) -> None:
    logging.getLogger("uvicorn.error").info("%s", line)


_sink: Callable[[str], None] = _server_log


@contextmanager
def log_sink(sink: Callable[[str], None]) -> Iterator[None]:
    """Send this process's lines to *sink* meanwhile. A subprocess child wraps
    its whole run in it."""
    global _sink
    previous, _sink = _sink, sink
    try:
        yield
    finally:
        _sink = previous


def log_line(event: str, **fields: str | int | None) -> None:
    """One ``event='training_memory.<event>'`` line; ``None`` prints ``off``."""
    parts = [f"{key}={OFF if v is None else v}" for key, v in fields.items()]
    _sink(" ".join([f"event='training_memory.{event}'", *parts]))


def log_decision(point: str, **fields: str | int | None) -> None:
    """Record one decision at *point*; see the module doc."""
    log_line("decision", point=point, **fields)


__all__ = [
    "BUDGET_ENV",
    "GIB",
    "OFF_HINT",
    "OVER_BUDGET",
    "PASS",
    "POINT_FIT_REQUEST",
    "POINT_TRIAL",
    "POINT_TUNE_ROUND",
    "POINT_WORKER_FIT",
    "RAISE_HINT",
    "UNASSESSABLE",
    "gib_texts",
    "log_decision",
    "log_line",
    "log_sink",
    "not_estimated_message",
    "over_budget_message",
    "over_budget_remedy",
    "parse_memory_budget",
]
