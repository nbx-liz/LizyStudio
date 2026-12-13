"""Regression tests for the ``Dependabot auto-merge`` workflow's trigger.

Since 2026-12-02 GitHub blocks ``pull_request_target`` by default in public
repositories. The run ends in ``startup_failure`` before any job exists, so
the auto-merge workflow silently stopped enabling auto-merge: 22 of 22 runs
failed from 2026-12-07 on, and green minor/patch PRs were left open. The
workflow now uses ``pull_request``, which is also the event of GitHub's own
Dependabot auto-merge example.

The tests compare text and do not parse the YAML. PyYAML and GitHub read some
files differently (``on`` as a boolean, duplicate keys, explicit tags), so a
parsed comparison can pass on a workflow that GitHub would not start.
"""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
AUTO_MERGE = WORKFLOWS / "dependabot-auto-merge.yml"

MINOR = "steps.meta.outputs.update-type == 'version-update:semver-minor'"
PATCH = "steps.meta.outputs.update-type == 'version-update:semver-patch'"

# The job condition tests the actor, not the PR author: fetch-metadata verifies
# only the first commit, so an author check would also arm auto-merge after a
# person pushed to a Dependabot branch. Dependabot's ``pull_request`` runs get
# a read-only token unless ``permissions`` asks for more.
EXPECTED = f"""\
name: Dependabot auto-merge
on:
  pull_request:
    branches: [develop]
permissions:
  contents: write
  pull-requests: write
jobs:
  dependabot:
    if: github.actor == 'dependabot[bot]'
    runs-on: ubuntu-latest
    steps:
      - name: Fetch dependabot metadata
        id: meta
        uses: dependabot/fetch-metadata@VERSION
      - name: Enable auto-merge for minor/patch updates
        if: {MINOR} || {PATCH}
        run: gh pr merge --auto --squash "$PR_URL"
        env:
          PR_URL: ${{{{ github.event.pull_request.html_url }}}}
          GH_TOKEN: ${{{{ secrets.GITHUB_TOKEN }}}}
"""


def _code(path: Path) -> str:
    """The file without blank lines and whole-line comments."""
    lines = path.read_text(encoding="utf-8").split("\n")
    kept = [ln for ln in lines if ln.strip(" ") and not ln.lstrip(" ").startswith("#")]
    return "\n".join(kept) + "\n"


def test_no_workflow_uses_the_blocked_event() -> None:
    paths = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    assert AUTO_MERGE in paths
    assert [p.name for p in paths if "pull_request_target" in _code(p)] == []


def test_auto_merge_workflow_is_exactly_the_reviewed_one() -> None:
    """Everything but the action's version, which Dependabot itself updates."""
    code, pinned = re.subn(
        r"(?m)(?<=fetch-metadata@)(v\d+(\.\d+){0,2}|[0-9a-f]{40}( # v[\d.]+)?)$",
        "VERSION",
        _code(AUTO_MERGE),
    )
    assert pinned == 1, "fetch-metadata must be pinned to a tag or a commit"
    assert code == EXPECTED
