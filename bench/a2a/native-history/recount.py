"""Check the registered assignments and display every synthetic native answer for review."""

import hashlib
import json
from collections import Counter
from pathlib import Path

from verify import grade

HERE = Path(__file__).resolve().parent


def main():
    data = json.loads((HERE / "results.json").read_text())
    for file, digest in data["source_sha256"].items():
        assert hashlib.sha256((HERE / file).read_bytes()).hexdigest() == digest
    manifests = data["calibration"]["manifests"]
    assert manifests["new"] == manifests["sdk"]
    assert "history_length" not in manifests["old"]["input"]["properties"]
    rows = data["assignments"]
    assert [(row["host"], row["arm"]) for row in rows] == [
        ("claude", "old"),
        ("claude", "new"),
        ("claude", "sdk"),
        ("codex", "sdk"),
        ("codex", "new"),
        ("codex", "old"),
    ]
    assert len({r["task"] for r in rows}) == 2
    for host in ("claude", "codex"):
        group = [r for r in rows if r["host"] == host]
        assert len({r["task"] for r in group}) == 1
        assert all(r["expected"] == group[0]["expected"] for r in group)
        assert all(r["ledger_before"] == group[0]["ledger_before"] for r in group)
    passed = Counter()
    for row in rows:
        assert row["dispatch"] == "finished" and row["same_successful_turn"]
        assert grade(row) == row["grade"]
        assert row["grade"]["stable_ledger"] and row["grade"]["verified_read"]
        (call,) = row["tools"]
        assert call["completed"] and call["exact_task"] and call["name"] == "a2a_status"
        card, read = row["traffic"]
        assert card == {"method": "card", "allowed": True, "http": 200}
        assert read["method"] == "GetTask" and read["exact_task"] and read["returned"]
        assert read["artifact_count"] == 1
        assert read["history_count"] == (0 if row["arm"] == "old" else 3)
        assert call["history_length"] == read["limit"]
        passed[row["arm"]] += row["grade"]["passed"]
        print(row["host"], row["arm"], row["seconds"], row["final"], sep="\n")
    print("Recorded mechanical successes, out of two sessions per route", dict(passed))


if __name__ == "__main__":
    main()
