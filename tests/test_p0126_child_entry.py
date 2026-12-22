"""The child's entry module in isolation (P-0126); real runs are in
``tests/integration/test_p0126_*.py``."""

from __future__ import annotations

import subprocess
import sys

import pytest

from lizystudio.services import _child_entry, subprocess_runner

_LIST_MODULES = (
    "import sys, lizystudio.services._child_entry;"
    "print(*{name.partition('.')[0] for name in sys.modules})"
)


def test_the_entry_loads_nothing_heavy_before_the_watch() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _LIST_MODULES],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    loaded = set(done.stdout.split())
    assert "lizystudio" in loaded
    assert loaded & {"numpy", "pandas", "lizyml", "lightgbm", "pydantic"} == set()


@pytest.mark.parametrize("flags", [[], [_child_entry.EXIT_WITH_PARENT]])
def test_only_the_flag_starts_the_watch(
    flags: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    monkeypatch.setattr(_child_entry, "_watch_parent", lambda: order.append("watch"))
    monkeypatch.setattr(
        subprocess_runner, "_child_main", lambda *paths: order.extend(paths)
    )
    _child_entry.main([*flags, "args.json", "progress.jsonl"])
    assert order == [*(["watch"] if flags else []), "args.json", "progress.jsonl"]


@pytest.mark.parametrize("argv", [[], ["args.json"], ["--other", "a", "b"]])
def test_wrong_arguments_print_the_usage(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        _child_entry.main(argv)
    assert raised.value.code == 1
    assert "Usage" in capsys.readouterr().err
