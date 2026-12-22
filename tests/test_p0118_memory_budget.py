"""The memory budget: its value, its way to the workers, its texts (P-0118)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from lizystudio.backends import memory_budget as mb
from lizystudio.backends.base import (
    BackendAdapter,
    BackendMemoryGuard,
    memory_budget_of,
    memory_guard_of,
)
from lizystudio.backends.lizyml.adapter import LizyMLAdapter
from lizystudio.backends.lizyml.memory_guard import RoundBudget
from lizystudio.server import create_app
from lizystudio.services import _training_core, subprocess_runner
from lizystudio.services.memory_guard import apply_memory_budget
from tests.p0118_unguarded import UnguardedAdapter

pytestmark = pytest.mark.unit

GIB = 2**30


# --- The value (criterion 8) --------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, 4 * GIB),
        ("4", 4 * GIB),
        ("0.5", GIB // 2),
        ("0.1", 107374182),  # 107374182.4, rounded down
        ("1000000", 1_000_000 * GIB),
        ("1e1", 10 * GIB),
        ("3.7", 3972844748),  # exact; a float product would also be near this
        ("off", None),
    ],
)
def test_an_accepted_value_becomes_bytes(raw: str | None, expected: int | None) -> None:
    assert mb.parse_memory_budget(raw) == expected


BAD_VALUES = [
    "",
    " ",
    "four",
    "OFF",
    "off ",
    "0",
    "-1",
    "0.09999999999999999999999",
    "1000000.00000000001",
    "1e999999",
    "nan",
    "snan",
    "inf",
    "-inf",
    "4_0",
    "\uff14",  # a full-width 4
    "4GiB",
    "4,5",
]


@pytest.mark.parametrize("raw", BAD_VALUES)
def test_any_other_value_stops_the_server_from_starting(
    raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(mb.BUDGET_ENV, raw)
    with pytest.raises(ValueError, match=mb.BUDGET_ENV) as refused:
        create_app()
    assert "0.1 to 1000000, or 'off'" in str(refused.value)


@pytest.mark.parametrize(
    ("raw", "expected", "text"),
    [
        (None, 4 * GIB, str(4 * GIB)),
        ("0.5", GIB // 2, "536870912"),
        ("off", None, "off"),
    ],
)
def test_the_server_gives_its_backend_the_budget_and_logs_it(
    raw: str | None,
    expected: int | None,
    text: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("LIZYSTUDIO_JOBS_DIR", str(tmp_path))
    if raw is None:
        monkeypatch.delenv(mb.BUDGET_ENV, raising=False)
    else:
        monkeypatch.setenv(mb.BUDGET_ENV, raw)
    app = create_app()
    # Read once: what the variable becomes later changes nothing.
    monkeypatch.setenv(mb.BUDGET_ENV, "7")
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    with TestClient(app) as client:
        backend = client.app.state.workspace.backend  # type: ignore[attr-defined]
        assert backend.memory_budget_bytes == expected
    line = f"event='training_memory.budget' process=server bytes={text} guard=present"
    assert [r.getMessage() for r in caplog.records].count(line) == 1


@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "4"])
def test_the_adapter_takes_whole_positive_bytes_only(bad: Any) -> None:
    adapter = LizyMLAdapter()
    with pytest.raises(ValueError, match="memory budget"):
        adapter.set_memory_budget(bad)
    assert adapter.memory_budget_bytes is None


# --- The way to the child ------------------------------------------------------


@pytest.mark.parametrize("budget", [12345, None])
def test_the_launcher_hands_the_child_the_backend_budget(
    budget: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_run(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return kwargs["job"]

    monkeypatch.setattr(subprocess_runner, "run_job_in_subprocess", fake_run)
    monkeypatch.setattr(_training_core, "record_outcome", lambda *a, **k: None)
    backend = LizyMLAdapter()
    backend.set_memory_budget(budget)
    ws: Any = SimpleNamespace(backend=backend, data_ref=SimpleNamespace(path="/d.csv"))

    _training_core._run_subprocess_job(
        ws, MagicMock(), MagicMock(), None, token=MagicMock(), epoch=0
    )

    assert [c["memory_budget_bytes"] for c in calls] == [budget]


@pytest.mark.parametrize("budget", [12345, None])
def test_the_child_arguments_always_name_the_budget(
    budget: int | None, tmp_path: Path
) -> None:
    job = SimpleNamespace(job_id="j", config={}, job_type="fit")
    args_path, _ = subprocess_runner._write_child_args(
        job=job,  # type: ignore[arg-type]
        job_store=SimpleNamespace(jobs_dir=tmp_path),  # type: ignore[arg-type]
        backend_name="lizyml",
        data_path="d.csv",
        mode="job",
        parent_job_id=None,
        retune_n_trials=0,
        retune_expand_boundary=None,
        retune_boundary_threshold=None,
        memory_budget_bytes=budget,
    )
    written = json.loads(Path(args_path).read_text())
    Path(args_path).unlink()
    assert "memory_budget_bytes" in written
    assert written["memory_budget_bytes"] == budget


def test_a_child_without_a_budget_in_its_arguments_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dispatched: list[Any] = []
    monkeypatch.setattr(subprocess_runner, "_install_sigterm_handler", lambda: None)
    monkeypatch.setattr(subprocess_runner, "JobStore", MagicMock())
    monkeypatch.setattr(
        subprocess_runner, "_child_dispatch", lambda *a: dispatched.append(a)
    )
    args = tmp_path / "args.json"
    args.write_text(
        json.dumps(
            {
                "job_id": "j",
                "jobs_dir": str(tmp_path),
                "backend_name": "lizyml",
                "data_path": "d.csv",
            }
        )
    )
    with pytest.raises(KeyError, match="memory_budget_bytes"):
        subprocess_runner._child_main(str(args), str(tmp_path / "p.jsonl"))
    assert dispatched == []


def test_a_childs_line_reaches_the_server_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    broadcaster = MagicMock()
    line = "event='training_memory.decision' point=worker_fit outcome=pass"
    frame = json.dumps({"type": "memory_log", "message": line + "\nforged"})

    subprocess_runner._forward_progress(frame, "job_1", broadcaster)

    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 1
    assert "job=job_1" in messages[0]
    assert line in messages[0]
    assert "\n" not in messages[0]
    assert broadcaster.mock_calls == []


# --- The capability (criterion 11) --------------------------------------------


def test_only_a_backend_with_every_member_has_the_guard() -> None:
    adapter = LizyMLAdapter()
    assert memory_guard_of(adapter) is adapter
    assert isinstance(adapter, BackendMemoryGuard)
    assert memory_guard_of(UnguardedAdapter()) is None
    assert memory_budget_of(UnguardedAdapter()) is None
    # A mock answers any name; it has not declared the capability.
    assert memory_guard_of(MagicMock()) is None


def test_the_guard_is_not_part_of_the_backend_contract() -> None:
    assert BackendMemoryGuard not in BackendAdapter.__mro__


def test_a_backend_without_the_guard_is_logged_as_such(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    apply_memory_budget(UnguardedAdapter(), GIB, process="server")
    assert "guard=absent" in caplog.records[-1].getMessage()


# --- Texts --------------------------------------------------------------------


def test_two_amounts_never_print_alike_or_as_zero() -> None:
    assert mb.gib_texts(int(5.68 * GIB), 4 * GIB) == ("5.68 GiB", "4.00 GiB")
    needed, allowed = mb.gib_texts(4 * GIB + 1, 4 * GIB)
    assert needed != allowed
    assert float(mb.gib_texts(1000, 4 * GIB)[0].split()[0]) > 0
    assert mb.gib_texts(GIB, GIB) == ("1.00 GiB", "1.00 GiB")


def _lizyml_error(code: str, context: dict[str, Any]) -> Any:
    return SimpleNamespace(
        code=SimpleNamespace(value=code), user_message="lizyml says", context=context
    )


@pytest.mark.parametrize("count", [None, 0, -1, True, "3"])
def test_a_round_that_stopped_no_trial_keeps_lizymls_message(count: Any) -> None:
    context = {} if count is None else {"memory_refused_this_call": count}
    error = _lizyml_error("TUNING_FAILED", context)
    assert RoundBudget(10, 8).no_trial_message(error) is None


def test_the_rest_of_a_round_is_not_blamed_on_the_budget() -> None:
    context = {
        "memory_refused_this_call": 2,
        "trial_states": {"trials": 7, "FAIL": 4, "PRUNED": 3, "interrupted": 0},
        "first_error": "boom",
    }
    message = RoundBudget(5 * GIB, 4 * GIB).no_trial_message(
        _lizyml_error("TUNING_FAILED", context)
    )
    assert message is not None
    assert "2 of the 7 trials" in message
    assert "other 5" in message
    assert "4.00 GiB" in message
    assert "5.00 GiB" in message
    assert "First trial error: boom" in message


@pytest.mark.parametrize(
    ("code", "reason", "expected"),
    [
        ("CONFIG_INVALID", "memory_budget_device_not_cpu", "device_not_cpu"),
        (
            "CONFIG_INVALID",
            "memory_estimate_unsupported",
            "memory_estimate_unsupported",
        ),
        ("CONFIG_INVALID", "invalid_memory_budget", "invalid_memory_budget"),
        ("CONFIG_INVALID", "memory_budget_device_not_cpu_x", None),
        ("TUNING_FAILED", "memory_budget_device_not_cpu", None),
    ],
)
def test_only_lizymls_own_budget_refusals_are_translated(
    code: str, reason: str, expected: str | None
) -> None:
    found = RoundBudget(10, 8).refusal(_lizyml_error(code, {"reason": reason}))
    assert (None if found is None else found.reason) == expected
