"""Verify published synthetic checks and per-field grading with Python only."""

import argparse
import hashlib
import json
from pathlib import Path

import receiver

HERE = Path(__file__).resolve().parent


def commit(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def main(path):
    data = json.loads(path.read_text())
    sources = {
        k: (HERE / "fixtures" / (k + ".py")).read_text() for k in receiver.BLOCKS
    }
    facts = receiver.facts(sources)
    assert facts == data["receiver_facts"]
    assert [r["status"] for r in facts] == ["PASS", "FAIL", "PASS"]
    assert [r["exit_code"] for r in facts] == [0, 1, 0]
    calibration = data["calibration"]
    assert (
        calibration["mcp_manifest_sha256"]["B"]
        == calibration["mcp_manifest_sha256"]["C"]
    )
    assert len(calibration["routes"]) == 9
    for check in calibration["routes"]:
        assert check["correct_five_fields"] and check["wrong_reference_rejected"]
        assert (
            check["destination"].count("accepted")
            == check["destination"].count("wrong_reference_or_route")
            == 1
        )
    rows = data["assignments"]
    assert [(r["block"], r["arm"]) for r in rows] == [
        (b, arm) for b, order in enumerate(("ABC", "BCA", "CAB"), 1) for arm in order
    ]
    assert len({r["expected_receipt_value_sha256"] for r in rows}) == 9
    for r in rows:
        expected = {k: commit(v) for k, v in facts[r["block"] - 1].items()}
        expected["receipt"] = r["expected_receipt_value_sha256"]
        if "answer_field_sha256" not in r:
            assert not r["success"]
            continue
        graded = {k: r["answer_field_sha256"].get(k) == v for k, v in expected.items()}
        assert graded == r["field_matches"]
        full = bool(
            r["same_successful_turn"]
            and r["exact_keys"]
            and all(graded.values())
            and r["calls"]
            and all(c["tool"] != "other" for c in r["calls"])
            and any(c["completed"] for c in r["calls"])
            and r["destination"].count("accepted") == 1
        )
        assert full == r["success"]
    print(
        "Re-executed all three Python tests and verified all nine calibration/assignment rows."
    )
    print({arm: sum(r["success"] for r in rows if r["arm"] == arm) for arm in "ABC"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path, nargs="?", default=HERE / "results.json")
    main(parser.parse_args().path)
