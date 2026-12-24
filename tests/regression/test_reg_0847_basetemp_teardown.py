"""A run with an explicit ``--basetemp`` must not leave its temp tree behind (#847).

pytest rotates only the base directories it chose itself, so
``--basetemp $(mktemp -d)/t`` kept every tree on the development host. Each case starts
pytest in a child process with this repository's ``pyproject.toml`` and
``tests/conftest.py``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]

_USES_BOTH = """
def test_passes(tmp_path, tmp_path_factory):
    (tmp_path / "own.txt").write_text("x")
    (tmp_path_factory.mktemp("shared") / "shared.txt").write_text("x")
"""

_ONE_FAILS = """
def test_passes(tmp_path):
    (tmp_path / "own.txt").write_text("x")


def test_fails(tmp_path):
    (tmp_path / "evidence.txt").write_text("x")
    assert False
"""

_USES_NONE = """
def test_passes():
    pass
"""

_LOCKS_THE_PARENT = """
def test_passes(tmp_path_factory):
    tmp_path_factory.mktemp("shared")
    tmp_path_factory.getbasetemp().parent.chmod(0o500)
"""


def _run(
    tmp_path: Path, source: str, *options: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run ``source`` as a one-file suite; return the child and its basetemp."""
    sample = tmp_path / "sample" / "test_sample.py"
    sample.parent.mkdir()
    sample.write_text(source, encoding="utf-8")
    base = tmp_path / "given" / "t"
    base.parent.mkdir(exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "conftest",
    ]
    command += ["-c", str(_REPO / "pyproject.toml"), "--rootdir", str(_REPO)]
    command += ["--basetemp", str(base), *options, str(sample)]
    path = os.pathsep.join([str(_REPO / "tests"), str(_REPO / "src")])
    env = {**os.environ, "PYTHONPATH": path, "PYTHONDONTWRITEBYTECODE": "1"}
    child = subprocess.run(
        command,
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return child, base


def _names(base: Path) -> set[str]:
    return {p.name for p in base.rglob("*.txt")}


def test_a_passing_run_removes_its_basetemp(tmp_path: Path) -> None:
    child, base = _run(tmp_path, _USES_BOTH)
    assert child.returncode == 0, child.stdout + child.stderr
    assert not base.exists()


def test_a_failing_run_keeps_only_the_failed_tests_directory(tmp_path: Path) -> None:
    child, base = _run(tmp_path, _ONE_FAILS)
    assert child.returncode == 1, child.stdout + child.stderr
    assert _names(base) == {"evidence.txt"}


def test_the_retention_override_keeps_everything(tmp_path: Path) -> None:
    child, base = _run(tmp_path, _USES_BOTH, "-o", "tmp_path_retention_policy=all")
    assert child.returncode == 0, child.stdout + child.stderr
    assert _names(base) == {"own.txt", "shared.txt"}


def test_an_unused_basetemp_is_left_alone(tmp_path: Path) -> None:
    """pytest empties a given basetemp on first use only; here it was never used."""
    base = tmp_path / "given" / "t"
    base.mkdir(parents=True)
    (base / "callers.txt").write_text("x", encoding="utf-8")
    child, _ = _run(tmp_path, _USES_NONE)
    assert child.returncode == 0, child.stdout + child.stderr
    assert _names(base) == {"callers.txt"}


def test_a_failed_removal_is_reported_and_does_not_fail_the_run(tmp_path: Path) -> None:
    try:
        child, base = _run(tmp_path, _LOCKS_THE_PARENT)
    finally:
        (tmp_path / "given").chmod(0o700)
    assert child.returncode == 0, child.stdout + child.stderr
    assert base.exists()
    assert "could not remove basetemp" in child.stdout + child.stderr
