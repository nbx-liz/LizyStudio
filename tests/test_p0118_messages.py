"""The words of the memory refusals: causes, counts and safe text (P-0118)."""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from lizystudio.backends.error_text import MAX_REASON_CHARS, safe_reason, safe_text
from lizystudio.backends.exceptions import TrainingMemoryRefusedError
from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.backends.lizyml.memory_guard import RoundBudget
from lizystudio.services.memory_guard import fit_memory_errors

pytestmark = pytest.mark.unit

GIB = 2**30
_REFUSED = (
    "LizyMLError: [TUNING_FAILED] Trial refused by memory_budget_bytes: "
    "reason=over_budget budget=1"
)


# --- A round without a completed trial ----------------------------------------


def _message(context: dict[str, Any], **ended: int) -> str | None:
    error = SimpleNamespace(
        code=SimpleNamespace(value="TUNING_FAILED"),
        user_message="lizyml says",
        context=context,
    )
    return RoundBudget(5 * GIB, 4 * GIB).no_trial_message(error, Counter(ended))


def _context(
    stopped: int,
    *,
    trials: int,
    fail: int,
    pruned: int = 0,
    interrupted: int = 0,
    first: str = "boom",
) -> dict[str, Any]:
    return {
        "memory_refused_this_call": stopped,
        "trial_states": {
            "trials": trials,
            "FAIL": fail,
            "PRUNED": pruned,
            "interrupted": interrupted,
        },
        "first_error": first,
    }


@pytest.mark.parametrize("count", [None, 0, -1, True, "3"])
def test_a_round_that_stopped_no_trial_keeps_lizymls_message(count: Any) -> None:
    context = {} if count is None else {"memory_refused_this_call": count}
    assert _message(context) is None


def test_the_other_causes_of_a_round_are_counted_apart() -> None:
    message = _message(_context(2, trials=7, fail=4, pruned=3), fail=4, pruned=3)
    assert message is not None
    assert "2 of the 7 trials were stopped" in message
    assert "2 other trials failed for a different reason." in message
    assert "3 other trials ended by pruning." in message
    assert "before this run" not in message
    assert "First trial error: boom." in message
    assert "4.00 GiB" in message
    assert "5.00 GiB" in message


def test_the_trials_of_an_earlier_run_are_counted_apart() -> None:
    """The round holds 9 trials; this run ended 4 of them. Whether an earlier
    one was stopped for memory is not known, so no cause is given for it."""
    message = _message(
        _context(2, trials=9, fail=7, pruned=2, interrupted=1), fail=3, pruned=1
    )
    assert message is not None
    assert "2 of the 9 trials were stopped" in message
    assert "1 other trial failed for a different reason." in message
    assert "1 other trial ended by pruning." in message
    assert (
        "5 other trials ended before this run continued the round, "
        "1 of them interrupted." in message
    )


def test_a_first_error_that_was_a_refusal_points_at_the_log() -> None:
    message = _message(_context(1, trials=2, fail=2, first=_REFUSED), fail=2)
    assert message is not None
    assert "First trial error: LizyMLError" in message
    assert "The job log has the other errors." in message


def test_only_stopped_trials_mention_no_other() -> None:
    message = _message(_context(3, trials=3, fail=3, first=_REFUSED), fail=3)
    assert message is not None
    assert "3 of the 3 trials were stopped" in message
    assert "other" not in message
    assert "First trial error" not in message


@pytest.mark.parametrize(
    "states",
    [
        None,
        {"trials": 7, "FAIL": 4},
        {"trials": 7, "FAIL": 4, "PRUNED": 1, "interrupted": 0},
        {"trials": True, "FAIL": 1, "PRUNED": 0, "interrupted": 0},
    ],
)
def test_states_that_do_not_add_up_give_no_number(states: Any) -> None:
    message = _message(
        {"memory_refused_this_call": 2, "trial_states": states, "n_trials": 50}, fail=4
    )
    assert message is not None
    assert message.startswith("No trial completed: 2 trials were stopped")
    assert "The job log lists the other trials." in message
    assert "50" not in message


# --- The cause of an estimate that failed ------------------------------------


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("input+http://srv/x", "input+http:<path>"),
        ("input.ftp://srv/x", "input.ftp:<path>"),
        ("see https://srv/x now", "see https:<path> now"),
        ("(http://srv/x)", "(http:<path>"),
        ("read//srv/x", "read<path>"),
        ("'https://srv/my data/x' is gone", "'https:<path>' is gone"),
        ("'in[0]://srv/my data/x' is gone", "'in[0]:<path>' is gone"),
        ("'/srv//my data/x' is gone", "'<path>' is gone"),
        ("/srv//data/x is gone", "<path> is gone"),
        ("a // b, 1/2 and/or 3", "a // b, 1/2 and/or 3"),
    ],
)
def test_a_refusal_hides_whatever_follows_two_slashes(raw: str, shown: str) -> None:
    """A web address too: no rule tells its scheme from a word before a path."""
    assert safe_text(raw) == shown


def test_text_becomes_one_bounded_printable_line_without_paths() -> None:
    raw = "a\r\nb\x00c\u2028d /etc/x C:\\y \\\\host\\z file:///q " + "e" * 999
    text = safe_text(raw)
    assert text.startswith("a b c d <path> <path> <path> <path> eee")
    assert text.isprintable()
    assert len(text) == MAX_REASON_CHARS


class _Hostile(Exception):
    def __str__(self) -> str:
        raise RuntimeError


@pytest.mark.parametrize(
    ("exc", "text"),
    [
        (ValueError("no usable folds"), "ValueError: no usable folds"),
        (MemoryError(), "MemoryError"),
        (_Hostile(), "_Hostile"),
        (
            FileNotFoundError(2, "No such file", "/srv/a b.txt"),
            "FileNotFoundError: [Errno 2] No such file: '<path>'",
        ),
    ],
)
def test_the_reason_names_the_type_and_the_message(exc: Exception, text: str) -> None:
    assert safe_reason(exc) == text


def _model(result: Any) -> Any:
    def estimate_memory(params: Any = None) -> Any:
        if isinstance(result, Exception):
            raise result
        return result

    return SimpleNamespace(estimate_memory=estimate_memory)


def test_the_guards_own_checks_name_what_is_unusable() -> None:
    adapter = LizyMLAdapter()
    adapter.set_memory_budget(GIB)
    with pytest.raises(TrainingMemoryRefusedError, match="has no usable folds"):
        adapter._round_budget(_model(SimpleNamespace(n_boosters=1)))
    bad = SimpleNamespace(estimate_bytes=-1, cause="derived")
    with pytest.raises(TrainingMemoryRefusedError, match="has no usable size"):
        adapter.fit(_model(bad))


def test_a_lizyml_error_that_locates_a_file_keeps_its_message() -> None:
    from lizyml.core.exceptions import ErrorCode, LizyMLError

    adapter = LizyMLAdapter()
    adapter.set_memory_budget(GIB)
    error = LizyMLError(
        code=ErrorCode.CONFIG_INVALID,
        user_message="Bad bins in /srv/a b/bins.json.",
        context={"path": "/srv/a b/bins.json"},
    )
    with pytest.raises(TrainingMemoryRefusedError) as refused:
        adapter.fit(_model(error))
    assert "could not be estimated: Bad bins in <path>." in refused.value.message


class _OtherBackend:
    """A backend whose guard raises an error of its own."""

    memory_budget_bytes = 10

    def set_memory_budget(self, budget_bytes: int | None) -> None:
        raise AssertionError

    def estimate_fit_memory(self, config: Any, dataframe: Any) -> Any:
        msg = "no plan in /srv/plan.json"
        raise RuntimeError(msg)


def test_the_request_names_the_cause_of_any_backend() -> None:
    (entry,) = fit_memory_errors(_OtherBackend(), {}, pd.DataFrame())
    assert "estimated: RuntimeError: no plan in <path>." in entry["message"]
