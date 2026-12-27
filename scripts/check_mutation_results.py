"""Check that a nightly mutation report records at least one tested mutant."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# mutmut 3's save_cicd_stats exports these fields. The total also includes
# not_checked and caught_by_type_check, which are omitted from its export.
MUTMUT_STATUSES = (
    "killed",
    "survived",
    "no_tests",
    "skipped",
    "suspicious",
    "timeout",
    "check_was_interrupted_by_user",
    "segfault",
)

# Status enum from mutation-testing-report-schema used by Stryker 10.
STRYKER_STATUSES = (
    "Killed",
    "Survived",
    "NoCoverage",
    "CompileError",
    "RuntimeError",
    "Timeout",
    "Ignored",
    "Pending",
)


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value!r}")


def _mutmut_counts(report: dict) -> dict[str, int]:
    fields = {"total", *MUTMUT_STATUSES}
    if report.keys() != fields:
        raise ValueError("unexpected mutmut statistics fields")
    if any(type(report[key]) is not int or report[key] < 0 for key in fields):
        raise ValueError("mutmut counts must be nonnegative integers")
    counts = {status: report[status] for status in MUTMUT_STATUSES}
    remainder = report["total"] - sum(counts.values())
    if remainder < 0:
        raise ValueError("mutmut status counts exceed total")
    counts["unreported"] = remainder
    counts["total"] = report["total"]
    return counts


def _valid_position(position: object) -> bool:
    return isinstance(position, dict) and all(
        type(position.get(key)) is int and position[key] >= 1
        for key in ("line", "column")
    )


def _stryker_counts(report: dict) -> dict[str, int]:
    # The installed JSON reporter emits schemaVersion 1.0. Validate the
    # required report, file and mutant fields used to interpret its results;
    # optional presentation and test metadata do not affect the counts.
    if report.get("schemaVersion") != "1.0":
        raise ValueError("unsupported Stryker schemaVersion")
    thresholds = report.get("thresholds")
    if not isinstance(thresholds, dict) or any(
        type(thresholds.get(key)) is not int or not 0 <= thresholds[key] <= 100
        for key in ("high", "low")
    ):
        raise ValueError("invalid Stryker thresholds")

    files = report.get("files")
    if not isinstance(files, dict):
        raise ValueError("Stryker files must be an object")
    counts = dict.fromkeys(STRYKER_STATUSES, 0)
    seen_ids: set[str] = set()
    for name, file in files.items():
        if (
            not isinstance(file, dict)
            or not isinstance(file.get("language"), str)
            or not isinstance(file.get("source"), str)
            or not isinstance(file.get("mutants"), list)
        ):
            raise ValueError(f"invalid Stryker file entry {name!r}")
        for mutant in file["mutants"]:
            if (
                not isinstance(mutant, dict)
                or not isinstance(mutant.get("id"), str)
                or not isinstance(mutant.get("mutatorName"), str)
                or not isinstance(mutant.get("location"), dict)
            ):
                raise ValueError(f"invalid Stryker mutant in {name!r}")
            if not all(
                _valid_position(mutant["location"].get(key)) for key in ("start", "end")
            ):
                raise ValueError(f"invalid Stryker mutant location in {name!r}")
            mutant_id = mutant["id"]
            if mutant_id in seen_ids:
                raise ValueError(f"duplicate Stryker mutant id {mutant_id!r}")
            seen_ids.add(mutant_id)
            status = mutant.get("status")
            if not isinstance(status, str) or status not in counts:
                raise ValueError(f"unknown Stryker mutant status {status!r}")
            counts[status] += 1
    return {
        "total": sum(counts.values()),
        **{status.lower(): count for status, count in counts.items()},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=("mutmut", "stryker"))
    parser.add_argument("report", type=Path)
    args = parser.parse_args()

    try:
        report = json.loads(
            args.report.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if not isinstance(report, dict):
            raise ValueError("expected an object")
        if args.tool == "mutmut":
            counts = _mutmut_counts(report)
        else:
            counts = _stryker_counts(report)
    except OSError as exc:
        print(f"ERROR: cannot read {args.report}: {exc}", file=sys.stderr)
        return 1
    except (ValueError, RecursionError) as exc:
        print(f"ERROR: invalid report {args.report}: {exc}", file=sys.stderr)
        return 1

    print(
        f"{args.tool}: " + ", ".join(f"{key}={value}" for key, value in counts.items())
    )
    if not any(counts[status] for status in ("killed", "survived", "timeout")):
        print(f"ERROR: {args.tool}: no mutants tested", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
