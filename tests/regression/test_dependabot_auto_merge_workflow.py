"""Regression tests for the ``Dependabot auto-merge`` workflow's trigger.

Since 2026-12-02 GitHub blocks ``pull_request_target`` by default in public
repositories. The run ends in ``startup_failure`` before any job exists, so
the auto-merge workflow silently stopped enabling auto-merge: 22 of 22 runs
failed from 2026-12-07 on, and green minor/patch PRs were left open. The
workflow now uses ``pull_request``, which is also the event of GitHub's own
Dependabot auto-merge example.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
AUTO_MERGE = WORKFLOWS / "dependabot-auto-merge.yml"


def _load(path: Path) -> dict[Any, Any]:
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(workflow, dict), f"{path} is not a mapping"
    return workflow


def _events(path: Path) -> set[str]:
    """The event names under ``on:``, in any of its three spellings."""
    workflow = _load(path)
    # YAML 1.1 reads the bare key ``on`` as the boolean True.
    on = workflow["on"] if "on" in workflow else workflow[True]
    return {on} if isinstance(on, str) else set(on)


def test_no_workflow_uses_the_blocked_event() -> None:
    paths = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    assert AUTO_MERGE in paths
    blocked = [p.name for p in paths if "pull_request_target" in _events(p)]
    assert blocked == []


def test_auto_merge_runs_on_pull_requests_to_develop() -> None:
    workflow = _load(AUTO_MERGE)
    assert _events(AUTO_MERGE) == {"pull_request"}
    assert workflow[True]["pull_request"]["branches"] == ["develop"]


def test_auto_merge_raises_the_read_only_dependabot_token() -> None:
    # Dependabot's ``pull_request`` runs get a read-only token unless the
    # workflow asks for more; ``gh pr merge --auto`` needs both scopes.
    assert _load(AUTO_MERGE)["permissions"] == {
        "contents": "write",
        "pull-requests": "write",
    }


def test_auto_merge_is_limited_to_dependabot_minor_and_patch() -> None:
    (job,) = _load(AUTO_MERGE)["jobs"].values()
    # The actor, not the PR author: fetch-metadata verifies only the first
    # commit, so an author check would also arm auto-merge after a person
    # pushed to a Dependabot branch.
    assert job["if"] == "github.actor == 'dependabot[bot]'"
    (merge,) = [s for s in job["steps"] if "gh pr merge" in s.get("run", "")]
    allowed = {
        clause.strip().removeprefix("steps.meta.outputs.update-type == ")
        for clause in merge["if"].split("||")
    }
    assert allowed == {
        "'version-update:semver-minor'",
        "'version-update:semver-patch'",
    }
