"""Regression checks for CI guards and nightly mutation reporting (Issue #618)."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts/check_mutation_results.py"
TEST_FILES = [
    "tests/regression/test_inv_state_machine.py",
    "tests/regression/test_inv_pause_keeps_slot.py",
    "tests/regression/test_inv_slot_release.py",
    "tests/property/test_pbt_job_state_machine.py",
]


def _job(workflow: str, name: str) -> dict:
    path = ROOT / ".github" / "workflows" / workflow
    return yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"][name]


def test_bare_called_plugin_reaches_ci() -> None:
    job = _job("ci.yml", "frontend")
    assert not job.get("continue-on-error", False)
    assert job["needs"] == "changes"
    assert job["if"] == "${{ !cancelled() }}"
    check_steps = [step for step in job["steps"] if step.get("run") == "pnpm check"]
    assert len(check_steps) == 1
    assert not check_steps[0].get("continue-on-error", False)
    assert check_steps[0]["if"] == "needs.changes.outputs.frontend != 'false'"
    changes = _job("ci.yml", "changes")
    filter_step = next(step for step in changes["steps"] if step.get("id") == "filter")
    frontend_paths = yaml.safe_load(filter_step["with"]["filters"])["frontend"]
    assert "frontend/**" in frontend_paths
    assert [path for path in frontend_paths if path.startswith("!")] == [
        "!frontend/README.md"
    ]
    frontend = ROOT / "frontend"
    package = json.loads((frontend / "package.json").read_text(encoding="utf-8"))
    assert package["scripts"]["check"] == "biome check src/"
    config = json.loads((frontend / "biome.json").read_text(encoding="utf-8"))
    plugin = "./biome-plugins/no-bare-called.grit"
    assert plugin in config.get("plugins", [])
    assert (frontend / plugin).is_file()


def test_mutmut_selects_test_files_and_copies_package() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    mutmut = config["tool"]["mutmut"]
    assert mutmut["tests_dir"] == TEST_FILES
    assert "runner" not in mutmut
    assert "src/lizystudio" in mutmut["also_copy"]
    assert "--no-cov" in mutmut["pytest_add_cli_args"]
    assert not mutmut.get("mutate_only_covered_lines", False)


def test_stryker_loads_plugin_and_writes_json_report() -> None:
    config = json.loads(
        (ROOT / "frontend/stryker.conf.json").read_text(encoding="utf-8")
    )
    assert "@stryker-mutator/vitest-runner" in config.get("plugins", [])
    assert "json" in config["reporters"]
    assert config["jsonReporter"]["fileName"] == "stryker-report.json"
    assert not any(key.startswith("_comment") for key in config)
    assert config["thresholds"]["break"] == 0


def test_stryker_selects_funnel_test_files() -> None:
    frontend = ROOT / "frontend"
    config = json.loads((frontend / "stryker.conf.json").read_text(encoding="utf-8"))
    assert config["vitest"]["configFile"] == "vitest.mutation.config.ts"
    source = (frontend / config["vitest"]["configFile"]).read_text(encoding="utf-8")
    # Require one literal include array, with no globs or computed entries.
    includes = re.findall(r"(?m)^\s*include:\s*(\[[^\]]*\]),\s*$", source)
    assert len(includes) == 1
    files = ast.literal_eval(includes[0])
    assert files == [
        "src/hooks/useConfigWriteFunnel.test.ts",
        "src/hooks/useConfigWriteFunnel.pbt.test.ts",
        "src/hooks/useConfigWriteFunnel.hold.test.ts",
        "src/hooks/useConfigWriteFunnel.strict.test.tsx",
    ]
    for file in files:
        assert (frontend / file).is_file(), f"Missing mutation test file: {file}"


def _mutmut_report(**counts: int) -> dict:
    report = dict.fromkeys(
        [
            "killed",
            "survived",
            "total",
            "no_tests",
            "skipped",
            "suspicious",
            "timeout",
            "check_was_interrupted_by_user",
            "segfault",
        ],
        0,
    )
    report.update(counts)
    return report


def _stryker_report(*statuses: str) -> dict:
    return {
        "schemaVersion": "1.0",
        "thresholds": {"high": 100, "low": 0, "break": 0},
        "files": {
            "src/example.ts": {
                "language": "typescript",
                "source": "const a = true;",
                "mutants": [
                    {
                        "id": str(index),
                        "mutatorName": "BooleanLiteral",
                        "location": {
                            "start": {"line": 1, "column": 11},
                            "end": {"line": 1, "column": 15},
                        },
                        "status": status,
                    }
                    for index, status in enumerate(statuses)
                ],
            }
        },
    }


@pytest.mark.parametrize(
    ("tool", "report", "expected"),
    [
        ("mutmut", _mutmut_report(total=1, killed=1), "killed=1"),
        ("mutmut", _mutmut_report(total=1, survived=1), "survived=1"),
        ("mutmut", _mutmut_report(total=1, timeout=1), "timeout=1"),
        ("stryker", _stryker_report("Killed"), "killed=1"),
        ("stryker", _stryker_report("Survived"), "survived=1"),
        ("stryker", _stryker_report("Timeout"), "timeout=1"),
        (
            "stryker",
            _stryker_report("Pending", "Survived", "RuntimeError"),
            "survived=1",
        ),
    ],
    ids=[
        "mutmut-killed",
        "mutmut-survived",
        "mutmut-timeout",
        "stryker-killed",
        "stryker-survived",
        "stryker-timeout",
        "stryker-mixed",
    ],
)
def test_result_checker_accepts_tested_mutants(
    tmp_path: Path, tool: str, report: dict, expected: str
) -> None:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    result = _run_checker(tool, path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert expected in result.stdout


def _run_checker(tool: str, path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), tool, str(path)],
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("tool", "contents", "reason"),
    [
        ("mutmut", None, "cannot read"),
        ("stryker", None, "cannot read"),
        ("mutmut", "{", "invalid report"),
        ("stryker", "{", "invalid report"),
        ("mutmut", "{}", "invalid report"),
        ("stryker", "{}", "invalid report"),
        ("mutmut", json.dumps(_mutmut_report(total=2)), "no mutants tested"),
        (
            "mutmut",
            json.dumps(_mutmut_report(total=2, no_tests=1, segfault=1)),
            "no mutants tested",
        ),
        (
            "mutmut",
            json.dumps(_mutmut_report(total=1, killed=2)),
            "invalid report",
        ),
        (
            "mutmut",
            json.dumps(_mutmut_report(total=1, killed=True)),
            "invalid report",
        ),
        (
            "stryker",
            json.dumps(_stryker_report("Pending", "NoCoverage", "RuntimeError")),
            "no mutants tested",
        ),
        ("stryker", json.dumps(_stryker_report()), "no mutants tested"),
        (
            "stryker",
            json.dumps(_stryker_report("Killed", "Unknown")),
            "invalid report",
        ),
        (
            "stryker",
            json.dumps({"schemaVersion": "1.0", "files": {"bad": None}}),
            "invalid report",
        ),
        (
            "mutmut",
            json.dumps(_mutmut_report(total=1, killed=1)).replace(
                '"killed": 1', '"killed": 0, "killed": 1'
            ),
            "invalid report",
        ),
    ],
    ids=[
        "mutmut-missing",
        "stryker-missing",
        "mutmut-malformed-json",
        "stryker-malformed-json",
        "mutmut-unknown-shape",
        "stryker-unknown-shape",
        "mutmut-unchecked",
        "mutmut-no-tests-or-error",
        "mutmut-inconsistent-total",
        "mutmut-boolean-count",
        "stryker-no-tests-or-error",
        "stryker-empty",
        "stryker-unknown-status",
        "stryker-invalid-file",
        "mutmut-duplicate-key",
    ],
)
def test_result_checker_rejects_inconclusive_reports(
    tmp_path: Path, tool: str, contents: str | None, reason: str
) -> None:
    path = tmp_path / "report.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    result = _run_checker(tool, path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert reason in result.stderr


def test_nightly_mutation_job_checks_and_uploads_both_reports() -> None:
    job = _job("nightly.yml", "mutation-test")
    assert job["continue-on-error"] is True
    steps = job["steps"]
    commands = "\n".join(step.get("run", "") for step in steps)
    assert "|| true" not in commands
    for command in (
        "uv run mutmut run",
        "uv run mutmut export-cicd-stats",
        "pnpm mutation:test",
    ):
        assert sum(step.get("run") == command for step in steps) == 1
    assert all("continue-on-error" not in step for step in steps)
    run_index = next(
        i for i, step in enumerate(steps) if step.get("run") == "uv run mutmut run"
    )
    assert all(
        step.get("if") == "${{ !cancelled() }}" for step in steps[run_index + 1 :]
    )
    mutmut_report = "mutants/mutmut-cicd-stats.json"
    stryker_report = "frontend/stryker-report.json"
    assert "uv run mutmut export-cicd-stats" in commands
    for tool, report in (("mutmut", mutmut_report), ("stryker", stryker_report)):
        checker = next(
            step
            for step in steps
            if f"scripts/check_mutation_results.py {tool} {report}"
            in step.get("run", "")
        )
        uploader = next(
            step for step in steps if step.get("with", {}).get("path") == report
        )
        for step in (checker, uploader):
            assert step["if"] == "${{ !cancelled() }}"
            assert not step.get("continue-on-error", False)
        assert uploader["with"]["if-no-files-found"] == "error"

    for command in ("pnpm install --frozen-lockfile", "pnpm mutation:test"):
        step = next(step for step in steps if step.get("run") == command)
        assert step["if"] == "${{ !cancelled() }}"
        assert not step.get("continue-on-error", False)
