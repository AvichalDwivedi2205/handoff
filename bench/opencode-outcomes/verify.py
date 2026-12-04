"""Recount the registered per-turn outcomes using the destination's recorded native reads."""

import argparse
import json
import re
from pathlib import Path

EXPECTED = {
    "present": "COMPLETED",
    "missing": "INPUT_REQUIRED",
    "corrected": "COMPLETED",
    "unavailable": "FAILED",
}


def evaluate(rows):
    assert [r["case"] for r in rows] == list(EXPECTED)
    scores = {}
    for row in rows:
        case = row["case"]
        if "observer" not in row or row.get("error"):
            scores[case] = False
            continue
        obs = row["observer"]
        receipt = obs["receipt"]
        assert re.fullmatch(r"receipt-[a-f0-9]{32}", receipt)
        success = case in {"present", "corrected"}
        valid = (
            row["state"] == EXPECTED[case]
            and row["disconnected"]
            and row["stable"]
            and row["submitted"] == "TASK_STATE_SUBMITTED"
        )
        if case == "corrected":
            valid &= row["task_id"] == rows[1].get("task_id")
        if success:
            valid &= (
                len(row["artifacts"]) == 1
                and receipt in row["artifacts"][0]
                and {"file": "receipt.txt", "status": "completed"} in obs["reads"]
            )
        else:
            valid &= bool(row["message"]) and not row["artifacts"]
        if case == "missing":
            valid &= {"file": "absent.txt", "status": "error"} in obs[
                "reads"
            ] and not obs["old_rule_has_receipt"]
        scores[case] = valid
    return scores


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "results",
        type=Path,
        nargs="?",
        default=Path(__file__).with_name("results.json"),
    )
    scores = evaluate(json.loads(p.parse_args().results.read_text()))
    print(json.dumps(scores))
    raise SystemExit(0 if all(scores.values()) else 1)
