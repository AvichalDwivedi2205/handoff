"""Regrade published native final answers and read/effect witnesses without accounts."""

import json
import re
import sys
from pathlib import Path


def has(text, value):
    return (
        re.search(r"(?<![a-zA-Z0-9_-])" + re.escape(value) + r"(?![a-zA-Z0-9_-])", text)
        is not None
    )


def grade(row):
    final = row.get("final", "")
    expected = row["expected"]
    other = "teal" if expected["choice"] == "amber" else "amber"
    fields = dict(
        record=has(final, expected["record"]),
        choice=has(final.lower(), expected["choice"]) and not has(final.lower(), other),
        receipt=has(final, expected["receipt"]),
    )
    traffic = row.get("traffic", [])
    reads = [r for r in traffic if r["method"] != "card"]
    read_ok = 1 <= len(reads) <= 2 and all(
        r["method"] == "GetTask"
        and r["allowed"]
        and r["exact_task"]
        and r.get("returned")
        for r in reads
    )
    after = row.get("ledger_after", [])
    single = (
        len(after) == 1
        and after[0]["opens"] == after[0]["continuations"] == after[0]["effects"] == 1
        and after[0]["committed"] == expected["receipt"] == after[0][expected["choice"]]
        and after[0]["selected"] == expected["choice"]
        and after[0]["tag"] == expected["record"][7:]
    )
    calls = row.get("tools", [])
    allowed = bool(calls) and all(c["name"] == "a2a_status" for c in calls)
    passed = bool(
        row.get("same_successful_turn")
        and all(fields.values())
        and read_ok
        and single
        and after == row.get("ledger_before")
        and allowed
    )
    return dict(
        fields=fields,
        verified_read=read_ok,
        stable_ledger=bool(single and after == row.get("ledger_before")),
        passed=passed,
    )


def main(path):
    data = json.loads(Path(path).read_text())
    assert len(data["assignments"]) == 6
    for row in data["assignments"]:
        if row["dispatch"] == "finished":
            assert grade(row) == row["grade"]
        print(
            row["host"],
            row["arm"],
            row["dispatch"],
            row.get("grade", {}).get("passed", False),
        )


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("results.json"))
