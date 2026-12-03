"""Create and summarize the five-pair field pilot. Runs offline with Python 3.10+."""

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

FIELDS = (
    "pair",
    "route",
    "handoff",
    "outcome",
    "author_operated",
    "different_project",
    "elapsed_minutes",
    "active_operator_minutes",
    "repairs",
)
ASSIGNMENTS = [
    (str(pair), route, handoff)
    for pair in range(1, 6)
    for route in ("current", "handoff")
    for handoff in ("first", "second")
]
OUTCOMES = {"pending", "verified", "missed", "declined"}


def initialize(path):
    with path.open("x", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(FIELDS)
        for assignment in ASSIGNMENTS:
            writer.writerow([*assignment, "pending", "", "", "", "", ""])


def read_sheet(path):
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError("Use the columns produced by init.")
        for number, row in enumerate(reader, 2):
            key = tuple(row[name] for name in FIELDS[:3])
            if (
                None in row
                or None in row.values()
                or key not in ASSIGNMENTS
                or key in rows
                or row["outcome"] not in OUTCOMES
            ):
                raise ValueError(f"Invalid or duplicate assignment on line {number}.")
            for name in ("author_operated", "different_project"):
                if row[name] not in {"", "yes", "no"}:
                    raise ValueError(
                        f"Expected yes, no or blank for {name} on line {number}."
                    )
            if row["different_project"] and key[2] == "first":
                raise ValueError(
                    f"Record a project change only for a second handoff on line {number}."
                )
            for name in ("elapsed_minutes", "active_operator_minutes", "repairs"):
                raw = row[name]
                if raw == "":
                    row[name] = None
                    continue
                value = int(raw) if name == "repairs" else float(raw)
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f"Invalid {name} on line {number}.")
                row[name] = value
            rows[key] = row
    if len(rows) != len(ASSIGNMENTS):
        raise ValueError(
            "Keep all 20 assigned rows. Mark an unobserved handoff pending."
        )
    return rows


def summarize(rows):
    result = {}
    for route in ("current", "handoff"):
        route_rows = [r for r in rows.values() if r["route"] == route]
        first = [r for r in route_rows if r["handoff"] == "first"]
        second = [r for r in route_rows if r["handoff"] == "second"]
        repeat_pairs = [
            r["pair"]
            for r in second
            if rows[r["pair"], route, "first"]["outcome"] == r["outcome"] == "verified"
            and r["different_project"] == "yes"
            and r["author_operated"] == "no"
        ]
        first_times = [
            r["elapsed_minutes"]
            for r in first
            if r["outcome"] == "verified" and r["elapsed_minutes"] is not None
        ]
        observed = [r for r in route_rows if r["outcome"] != "pending"]
        summary = {
            "assigned_pairs": len(first),
            "first_verified": sum(r["outcome"] == "verified" for r in first),
            "first_verified_with_recorded_time": len(first_times),
            "median_minutes_to_first_verified_among_timed_successes": statistics.median(
                first_times
            )
            if first_times
            else None,
            "verified_author_free_repeat_on_different_project": len(repeat_pairs),
            "assignments_by_outcome": {
                outcome: sum(r["outcome"] == outcome for r in route_rows)
                for outcome in sorted(OUTCOMES)
            },
        }
        for name in ("active_operator_minutes", "repairs"):
            values = [r[name] for r in observed if r[name] is not None]
            verified = summary["assignments_by_outcome"]["verified"]
            fully_measured = len(values) == len(observed) == len(route_rows)
            summary[name] = {
                "observed_assignments": len(observed),
                "with_measurement": len(values),
                "sum_of_recorded_values": sum(values) if values else None,
                "per_verified_including_all_attempts": sum(values) / verified
                if fully_measured and verified
                else None,
            }
        result[route] = summary
    repeats = result["handoff"]["verified_author_free_repeat_on_different_project"]
    result["adoption_gate"] = {
        "observed_qualifying_pairs": repeats,
        "assigned_pairs": 5,
        "target_pairs": 3,
        "target_observed": repeats >= 3,
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "report"))
    parser.add_argument("sheet", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "init":
            initialize(args.sheet)
        else:
            print(
                json.dumps(summarize(read_sheet(args.sheet)), indent=2, allow_nan=False)
            )
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
