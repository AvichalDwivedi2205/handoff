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


def evaluate(rows, check_workspace=False):
    assert [r["case"] for r in rows] == list(EXPECTED)
    scores = {}
    sessions = set()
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
        if check_workspace:
            hashes = obs.get("session_hashes", [])
            valid &= bool(
                obs.get("instance_used_workspace")
                and len(hashes) == 1
                and not sessions.intersection(hashes)
            )
            sessions.update(hashes)
        if case == "unavailable":
            valid &= "error" in obs["event_types"] and not obs["reads"]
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


def evaluate_serve(rows):
    assert [row["case"] for row in rows] == ["present", "missing"]
    scores = {}
    for row in rows:
        case = row["case"]
        obs = row.get("observer", {})
        records = obs.get("opencode_tool_records", [])
        valid = bool(
            row.get("disconnected")
            and row.get("same_task_fresh_read")
            and not row.get("error")
        )
        if case == "present":
            valid &= (
                row.get("observed_state") == "TASK_STATE_COMPLETED"
                and any(obs["receipt"] in text for text in row.get("artifacts", []))
                and any(
                    tool["tool"] == "read"
                    and tool["file"] == "receipt.txt"
                    and tool["status"] == "completed"
                    for tool in records
                )
            )
        else:
            valid &= (
                row.get("observed_state")
                in {"TASK_STATE_FAILED", "TASK_STATE_INPUT_REQUIRED"}
                and bool(row.get("observed_answer"))
                and not row.get("artifacts")
                and any(
                    tool["tool"] == "read"
                    and tool["status"] in {"error", "pending", "running"}
                    for tool in records
                )
            )
        scores[case] = valid
    return scores


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "results",
        type=Path,
        nargs="?",
        default=Path(__file__).with_name("workspace-results.json"),
    )
    p.add_argument("--explicit-workspace", action="store_true")
    p.add_argument(
        "--serve",
        action="store_true",
        help="Score the two registered Serve assignments",
    )
    args = p.parse_args()
    rows = json.loads(args.results.read_text())
    if args.serve:
        scores = evaluate_serve(rows)
    else:
        scores = evaluate(
            rows,
            args.explicit_workspace or args.results.name == "workspace-results.json",
        )
    print(json.dumps(scores))
    raise SystemExit(0 if all(scores.values()) else 1)
