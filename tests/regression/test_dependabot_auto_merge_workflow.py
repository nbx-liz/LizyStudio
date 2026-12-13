"""Regression tests for the ``Dependabot auto-merge`` workflow's trigger.

Since 2026-12-02 GitHub blocks ``pull_request_target`` by default in public
repositories. The run ends in ``startup_failure`` before any job exists, so
the auto-merge workflow silently stopped enabling auto-merge: 22 of 22 runs
failed from 2026-12-07 on, and green minor/patch PRs were left open. The
workflow now uses ``pull_request``, which is also the event of GitHub's own
Dependabot auto-merge example.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
AUTO_MERGE = WORKFLOWS / "dependabot-auto-merge.yml"


class _StrictLoader(yaml.BaseLoader):
    """Read every scalar as written and refuse duplicate keys.

    PyYAML's default loaders read ``on``, ``yes`` and ``true`` as one boolean
    key and let the last duplicate win. Either would hide a workflow that
    GitHub no longer starts.
    """

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Any, Any]:
        mapping = super().construct_mapping(node, deep=deep)
        assert len(mapping) == len(node.value), f"duplicate key{node.start_mark}"
        return mapping


def _load(path: Path) -> dict[str, Any]:
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=_StrictLoader)
    assert isinstance(workflow, dict), f"{path} is not a mapping"
    return workflow


def test_no_workflow_uses_the_blocked_event() -> None:
    paths = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    assert AUTO_MERGE in paths
    events = {p.name: _load(p)["on"] for p in paths}
    blocked = [
        name
        for name, on in events.items()
        if "pull_request_target" in ([on] if isinstance(on, str) else on)
    ]
    assert blocked == []


def test_auto_merge_workflow_is_exactly_the_reviewed_one() -> None:
    """Compare everything but the action's version.

    A partial check lets a broken workflow pass: an extra ``types:`` filter,
    a job-level ``permissions:`` override or a renamed step id each stop
    auto-merge without touching the trigger.
    """
    workflow = _load(AUTO_MERGE)
    (metadata, *rest) = workflow["jobs"]["dependabot"]["steps"]
    action, _, version = metadata["uses"].partition("@")
    assert re.fullmatch(r"v\d+(\.\d+){0,2}|[0-9a-f]{40}", version), version
    workflow["jobs"]["dependabot"]["steps"] = [{**metadata, "uses": action}, *rest]

    assert workflow == {
        "name": "Dependabot auto-merge",
        "on": {"pull_request": {"branches": ["develop"]}},
        # Dependabot's ``pull_request`` runs get a read-only token unless the
        # workflow asks for more; ``gh pr merge --auto`` needs both scopes.
        "permissions": {"contents": "write", "pull-requests": "write"},
        "jobs": {
            "dependabot": {
                # The actor, not the PR author: fetch-metadata verifies only
                # the first commit, so an author check would also arm
                # auto-merge after a person pushed to a Dependabot branch.
                "if": "github.actor == 'dependabot[bot]'",
                "runs-on": "ubuntu-latest",
                "steps": [
                    {
                        "name": "Fetch dependabot metadata",
                        "id": "meta",
                        "uses": "dependabot/fetch-metadata",
                    },
                    {
                        "name": "Enable auto-merge for minor/patch updates",
                        "if": (
                            "steps.meta.outputs.update-type == "
                            "'version-update:semver-minor' || "
                            "steps.meta.outputs.update-type == "
                            "'version-update:semver-patch'"
                        ),
                        "run": 'gh pr merge --auto --squash "$PR_URL"',
                        "env": {
                            "PR_URL": "${{ github.event.pull_request.html_url }}",
                            "GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}",
                        },
                    },
                ],
            }
        },
    }
