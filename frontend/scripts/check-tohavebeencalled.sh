#!/bin/bash
# CI guard: forbid bare .toHaveBeenCalled() and .toBeCalled() in test files.
#
# Issue #537: the v0.6.2 Target-select bug cluster (#529 / #530 / #531)
# slipped past the unit suite because assertions checked *that* a mock was
# called, not *how many times*. A callback firing 4-9 times when it should
# fire once satisfies ``.toHaveBeenCalled()`` silently. The audit converted
# every existing site to ``.toHaveBeenCalledTimes(N)``; this guard stops a
# regression from landing a new bare assertion.
#
# Allowed (NOT flagged):
#   - ``.toHaveBeenCalledTimes(N)``  — the count-precise form
#   - ``.not.toHaveBeenCalled()``    — already encodes a count of 0
#   - ``.toHaveBeenCalledWith(...)`` — asserts args, a different question
# The corresponding toBeCalled aliases follow the same rules.
#
# Exit 1 if any bare call assertion is found.
# Usage: bash scripts/check-tohavebeencalled.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
FRONTEND_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

cd "$FRONTEND_DIR"

if ! command -v grep >/dev/null 2>&1; then
  echo "ERROR: grep is required but not found in PATH." >&2
  exit 2
fi

echo "Scanning src/ test files for bare .toHaveBeenCalled() or .toBeCalled() (Issue #537 guard)..."

# Collect candidate lines, preserving both filenames and line numbers.
# grep status 1 means no matches; any other nonzero status means the scan
# failed and must propagate to CI.
PATTERN='\.(toHaveBeenCalled|toBeCalled)\(\)'
if MATCHES="$(grep -raHnE \
  --include='*.test.ts' --include='*.test.tsx' \
  "$PATTERN" src/)"; then
  :
else
  status=$?
  if [[ "$status" -ne 1 ]]; then
    echo "ERROR: grep failed to scan src/ (exit $status)." >&2
    exit "$status"
  fi
fi

VIOLATIONS=""
# Scan one line at a time. Recognize complete strings (including escapes),
# comments and allowed negated calls together, in source order.
DOUBLE_QUOTED='"([^"\\]|\\.)*"'
SINGLE_QUOTED="'([^'\\\\]|\\\\.)*'"
TEMPLATE_QUOTED='`([^`\\]|\\.)*`'
COMMENTS='//.*|/\*([^*]|\*+[^*/])*\*+/'
IGNORED_PATTERN="^($DOUBLE_QUOTED|$SINGLE_QUOTED|$TEMPLATE_QUOTED|$COMMENTS|\\.not$PATTERN)"
if [[ -n "$MATCHES" ]]; then
  while IFS= read -r line; do
    # Skip grep's filename and line number; keep the original for reporting.
    remaining="${line#*:}"
    remaining="${remaining#*:}"
    while [[ -n "$remaining" ]]; do
      if [[ "$remaining" =~ $IGNORED_PATTERN ]]; then
        remaining="${remaining:${#BASH_REMATCH[0]}}"
      elif [[ "$remaining" =~ ^$PATTERN ]]; then
        VIOLATIONS+="${line}"$'\n'
        break
      else
        remaining="${remaining:1}"
      fi
    done
  done <<< "$MATCHES"
fi

if [[ -n "$VIOLATIONS" ]]; then
  echo ""
  echo "ERROR: bare .toHaveBeenCalled() or .toBeCalled() found in test files:"
  echo ""
  printf '%s' "$VIOLATIONS"
  echo ""
  echo "Fix: assert the intended call count, not just the fact of a call."
  echo "  expect(spy).toHaveBeenCalled()  ->  expect(spy).toHaveBeenCalledTimes(N)"
  echo "  When N is not 1, add a one-line comment naming the reason."
  echo "  See CLAUDE.md section 7 (Flaky / test-quality conventions)."
  exit 1
fi

echo "OK: no bare .toHaveBeenCalled() or .toBeCalled() in test files."
