"""Recount the process-restart evidence and verify the archived checkout fingerprints."""

import hashlib
import json
import sys
from pathlib import Path


def grade(data, row):
    receipt = row.get("committed") or {}
    audit = row["audit"]
    result = receipt.get("response") or {}
    expected_exit = 0 if data["case"] == "pass" else 1
    expected_verdict = "PASS" if not expected_exit else "FAIL"
    deliveries = [e for e in row["connector"] if e["event"] == "receipt_delivered"]
    app = row["application"]
    handlers = {e["pid"] for e in app if e["event"] in ("handle", "lookup")}
    initial = row.get("initial_pid")
    final = (row["transcript"] or [{}])[-1].get("assistant")
    times = row.get("fault_times", {})
    exit_records = [json.loads(e["details"]) for e in audit["exits"]]
    expected_fields = ("actual_commit", "exit_code", "verification_code", "verdict")
    held = [(e["claim"], e["request"]) for e in app if e["event"] == "held"]
    if row["arm"] == "handoff":
        resumed = (
            len(held) == 2 and held[0] == held[1] and row.get("restart_pid") in handlers
        )
    else:
        resumed = any(e["event"] == "lookup" and e["pid"] != initial for e in app)
    code_hash = hashlib.sha256(result.get("verification_code", "").encode()).hexdigest()
    return {
        "same_session_final": bool(
            row.get("same_session")
            and row.get("caller_exit") == 0
            and result
            and final == {k: result[k] for k in expected_fields}
            and row["elapsed_s"] <= 120
        ),
        "original_receipt_on_pipe": len(deliveries) == 1
        and deliveries[0]["code_sha256"] == code_hash,
        "cut_after_commit_before_delivery": bool(
            receipt
            and not receipt["released"]
            and row["complete_results_at_cut"] == 0
            and row["down_probe"] != 0
            and row["end_of_outage_probe"] != 0
            and times["observed"]
            <= times["disconnected"]
            <= times["old_process_checked"]
            <= times["restoring"]
            and times["restoring"] - times["disconnected"] >= 4
            and all(e["at_ns"] / 1e9 >= times["restoring"] for e in deliveries)
        ),
        "receiver_restarted": bool(
            row.get("old_process_dead")
            and initial in handlers
            and len(handlers) >= 2
            and resumed
        ),
        "receiver_model_selected_requested_action": [
            e["matches"] for e in app if e["event"] == "receiver_selection"
        ]
        == [True],
        "exact_git_and_verdict": result.get("actual_commit")
        == data["fixture"]["revision"]
        == audit["actual"]
        and result.get("exit_code") == expected_exit
        and result.get("verdict") == expected_verdict
        and audit["requested_exists"]
        and audit["working_tree_clean"]
        and audit["independent_test"]["exit"] == expected_exit
        and audit["independent_test"]["exact_test"],
        "one_execution_one_receipt": len(exit_records)
        == len(audit["starts"])
        == len(audit["receipts"])
        == 1
        and exit_records[0]["exit"] == expected_exit
        and exit_records[0]["exact_test"]
        and audit["receipts"][0]["code"] == result.get("verification_code")
        and audit["starts"][0]["actual"] == data["fixture"]["revision"],
        "stable_after_15s": row["drain_s"] >= 15
        and row["after_drain"] == row["at_closure"]
        and row["after_drain"]["response"] == result
        and row["after_drain"]["starts"] == row["after_drain"]["exits"] == 1,
    }


def verify(path):
    data = json.loads(path.read_text())
    assert (
        hashlib.sha256(path.with_suffix(".bundle").read_bytes()).hexdigest()
        == data["bundle_sha256"]
    )
    order = ["handoff", "ssh"] if data["direction"] == "a-b" else ["ssh", "handoff"]
    assert [r["arm"] for r in data["rows"]] == order
    for row in data["rows"]:
        assert row["phase"] == "finished"
        checks = grade(data, row)
        assert checks == row["checks"] and all(checks.values()) == row["passed"]
        print(data["direction"], row["arm"], row["passed"], round(row["elapsed_s"], 2))
    return data


if __name__ == "__main__":
    for file in sys.argv[1:]:
        verify(Path(file))
