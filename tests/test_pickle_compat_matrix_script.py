"""Tests for scripts/pickle_compat_matrix.sh (Issue #836).

The script reported success for a past version that it had never verified.
It runs here as Nightly runs it, except that a stand-in ``uv`` takes the place
of the downloads: a throwaway venv gets a ``python`` that writes the sidecar
the real save step writes, or a damaged one, or none.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import lizyml
import pytest

pytestmark = pytest.mark.integration

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "pickle_compat_matrix.sh"
PAST = "0.21.0 0.22.0 0.23.0"

UV = """#!/usr/bin/env bash
set -eu
case "$1" in
    run) shift 2; exec "$REAL_PYTHON" "$@" ;;
    venv) mkdir -p "${@: -1}/bin"; cp "$FAKE_PYTHON" "${@: -1}/bin/python" ;;
    pip) ;;
    *) exit 64 ;;
esac
"""

# Called as: python - <output directory>, with the save script on stdin.
SAVE = """#!/usr/bin/env bash
set -eu
cat > /dev/null
version="$(basename "$2")"
sidecar='{"pickle_schema": 1, "lizyml_version": "'"$version"'"}'
if [ "$version" = "$DAMAGED_VERSION" ]; then
    [ "$DAMAGE" = missing ] && exit 0
    sidecar="$DAMAGE"
fi
printf '%s' "$sidecar" > "$2/model_meta.json"
"""


def _run(
    tmp_path: Path, versions: str, damaged: str = "", damage: str = ""
) -> subprocess.CompletedProcess[str]:
    tools = tmp_path / "bin"
    tools.mkdir()
    save = tmp_path / "save"
    for path, text in ((tools / "uv", UV), (save, SAVE)):
        path.write_text(text)
        path.chmod(0o755)
    return subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            **os.environ,
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "REAL_PYTHON": sys.executable,
            "FAKE_PYTHON": str(save),
            "ARTEFACT_DIR": str(tmp_path / "artefacts"),
            "PAST_VERSIONS": versions,
            "DAMAGED_VERSION": damaged,
            "DAMAGE": damage,
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_every_past_version_is_verified(tmp_path: Path) -> None:
    res = _run(tmp_path, PAST)

    assert res.returncode == 0, res.stdout + res.stderr
    assert "Verified 3 past minor(s)" in res.stdout
    assert "all past versions correctly rejected" in res.stdout


@pytest.mark.parametrize(
    ("version", "damage"),
    [
        ("0.21.0", "missing"),
        ("0.22.0", "missing"),
        ("0.23.0", "missing"),
        ("0.22.0", '{"pickle_schema": 1, "lizyml_ver'),
        ("0.22.0", '{"x":' + "[" * 10_000),
        ("0.22.0", "[]"),
        ("0.22.0", '{"pickle_schema": 1}'),
        ("0.22.0", '{"pickle_schema": 1, "lizyml_version": "0.21.0"}'),
    ],
    ids=[
        "first",
        "middle",
        "last",
        "cut-off",
        "too-deep",
        "no-object",
        "no-version",
        "other",
    ],
)
def test_a_version_that_was_not_verified_fails_by_name(
    tmp_path: Path, version: str, damage: str
) -> None:
    res = _run(tmp_path, PAST, version, damage)

    assert res.returncode == 1, res.stdout + res.stderr
    failed = res.stdout.split("FAILED:")[1]
    assert f"  {version}: not verified" in failed
    assert "correctly rejected" not in res.stdout


@pytest.mark.parametrize("damage", ["", "missing"], ids=["saved", "missing"])
def test_a_version_named_twice_counts_once(tmp_path: Path, damage: str) -> None:
    res = _run(tmp_path, "0.21.0 0.21.0", "0.21.0" if damage else "", damage)

    if damage:
        assert res.returncode == 1, res.stdout + res.stderr
        assert res.stdout.count("  0.21.0: not verified") == 1
    else:
        assert res.returncode == 0, res.stdout + res.stderr
        assert "Verified 1 past minor(s)" in res.stdout


def test_an_empty_list_selects_the_default_versions(tmp_path: Path) -> None:
    """Owner ruling on Issue #836."""
    res = _run(tmp_path, "")

    assert res.returncode == 0, res.stdout + res.stderr
    assert "Verified 3 past minor(s)" in res.stdout


@pytest.mark.parametrize("versions", [" ", lizyml.__version__], ids=["none", "current"])
def test_a_run_that_verified_nothing_fails(tmp_path: Path, versions: str) -> None:
    res = _run(tmp_path, versions)

    assert res.returncode == 1, res.stdout + res.stderr
    assert "no past version was verified" in res.stdout
    assert "correctly rejected" not in res.stdout
