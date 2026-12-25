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

import pytest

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

# Neither the removal nor a later look at the basetemp is permitted.
_REFUSES_REMOVAL = """
import os
import shutil


def test_passes(tmp_path_factory):
    base = str(tmp_path_factory.mktemp("shared").parent)
    real_stat = os.stat

    def refuse(path, *args, **kwargs):
        raise PermissionError(13, "refused by the test", str(path))

    def stat(path, *args, **kwargs):
        return (refuse if str(path) == base else real_stat)(path, *args, **kwargs)

    def rmtree(path, *args, **kwargs):
        os.stat = os.lstat = stat
        refuse(path)

    shutil.rmtree = rmtree
"""

_REMOVES_IT_ITSELF = """
import shutil


def test_passes(tmp_path_factory):
    shutil.rmtree(tmp_path_factory.mktemp("shared").parent)
"""


def _run(
    tmp_path: Path,
    source: str,
    *options: str,
    given: str | None = None,
    basetemp: bool = True,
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
    command += ["--basetemp", given or str(base)] if basetemp else []
    command += [*options, str(sample)]
    path = os.pathsep.join([str(_REPO / "tests"), str(_REPO / "src")])
    env = {**os.environ, "PYTHONPATH": path, "PYTHONDONTWRITEBYTECODE": "1"}
    env["PYTEST_DEBUG_TEMPROOT"] = str(
        base.parent
    )  # where a run without the option writes
    env.pop("PYTEST_ADDOPTS", None)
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
    assert not [p.name for p in base.iterdir() if p.name.startswith("test_passes")]


def test_the_retention_override_keeps_everything(tmp_path: Path) -> None:
    child, base = _run(tmp_path, _USES_BOTH, "-o", "tmp_path_retention_policy=all")
    assert child.returncode == 0, child.stdout + child.stderr
    assert _names(base) == {"own.txt", "shared.txt"}


def test_a_run_without_the_option_keeps_its_files(tmp_path: Path) -> None:
    child, base = _run(tmp_path, _USES_BOTH, basetemp=False)
    assert child.returncode == 0, child.stdout + child.stderr
    assert _names(base.parent) == {"own.txt", "shared.txt"}


def test_a_basetemp_the_tests_removed_is_not_reported(tmp_path: Path) -> None:
    child, base = _run(tmp_path, _REMOVES_IT_ITSELF)
    assert child.returncode == 0, child.stdout + child.stderr
    assert not base.exists()
    assert "could not remove basetemp" not in child.stdout + child.stderr


def test_an_unused_basetemp_is_left_alone(tmp_path: Path) -> None:
    """pytest empties a given basetemp on first use only; here it was never used."""
    base = tmp_path / "given" / "t"
    base.mkdir(parents=True)
    (base / "callers.txt").write_text("x", encoding="utf-8")
    child, _ = _run(tmp_path, _USES_NONE)
    assert child.returncode == 0, child.stdout + child.stderr
    assert _names(base) == {"callers.txt"}


def test_only_the_directory_pytest_used_is_removed(tmp_path: Path) -> None:
    """pytest reads ``link/../t`` as text; the kernel follows the link elsewhere."""
    (tmp_path / "real" / "inner").mkdir(parents=True)
    (tmp_path / "real" / "t").mkdir()
    (tmp_path / "real" / "t" / "callers.txt").write_text("x", encoding="utf-8")
    (tmp_path / "link").symlink_to(tmp_path / "real" / "inner")
    child, _ = _run(tmp_path, _USES_BOTH, given=f"{tmp_path}/link/../t")
    assert child.returncode == 0, child.stdout + child.stderr
    assert _names(tmp_path / "real" / "t") == {"callers.txt"}
    assert not (tmp_path / "t").exists()


@pytest.mark.parametrize(
    "options", [(), ("-W", "error")], ids=["default", "warnings-as-errors"]
)
def test_a_failed_removal_is_reported_and_does_not_fail_the_run(
    tmp_path: Path, options: tuple[str, ...]
) -> None:
    child, base = _run(tmp_path, _REFUSES_REMOVAL, *options)
    assert child.returncode == 0, child.stdout + child.stderr
    assert base.exists()
    lines = [
        line
        for line in child.stderr.splitlines()
        if "could not remove basetemp" in line
    ]
    assert len(lines) == 1, child.stdout + child.stderr
