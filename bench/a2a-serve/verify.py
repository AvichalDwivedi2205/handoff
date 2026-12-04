"""Check integrity and score each dispatch against independent destination-side evidence."""

import argparse
import hashlib
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE = "9fe741aa945d7a827ffcb413be6f046ec8a534f6ad4bc1db9121b2b516e7f904"
SCRIPTS = {"pyproject-build": "build.__main__:entrypoint"}


def score(row, question):
    obs = row["observer"]
    receipt = obs["receipt"]
    assert (
        re.fullmatch(r"receipt-[0-9a-f]{32}", receipt)
        and obs["pyproject_sha256"] == FIXTURE
    )
    exchange = row["exchange"]
    assert receipt not in exchange.get("question", "")
    expected = [*SCRIPTS, *SCRIPTS.values(), receipt]

    def matches(text):
        return [
            bool(
                re.search(
                    r"(?<![a-zA-Z0-9_:-])" + re.escape(value) + r"(?![a-zA-Z0-9_:-])",
                    text,
                )
            )
            for value in expected
        ]

    files = {
        v["file"]
        for v in obs["opencode_tool_records"]
        if v["tool"] == "read" and v["status"] == "completed"
    }
    caller = row.get("caller", {})
    answer = (caller.get("final_answers") or [""])[-1]
    destination_values = matches(exchange.get("observed_answer", ""))
    caller_values = matches(answer)
    dispatch = bool(exchange.get("task_id"))
    assert not dispatch or re.fullmatch(r"[a-f0-9-]{36}", exchange["task_id"])
    launch = caller.get("tool_calls", [])
    verified = (
        dispatch
        and launch == [{"tool": "delegate_review", "result_error": False}]
        and exchange["question"] == question
        and caller["session_completed"]
        and all(caller_values)
        and all(destination_values)
        and files == {"receipt.txt", "pyproject.toml"}
        and exchange["observed_state"] == "TASK_STATE_COMPLETED"
        and exchange["same_task_fresh_read"]
        and exchange["private_data_route_closed"]
    )
    return {
        "route": row["route"],
        "dispatched": dispatch,
        "full_review_pass": verified,
        "destination_name_entrypoint_receipt": destination_values,
        "caller_name_entrypoint_receipt": caller_values,
        "successful_reads": sorted(files),
        "recovered_task": exchange.get("same_task_fresh_read", False),
        "observed_state": exchange.get("observed_state"),
        "caller_ms": caller.get("caller_ms"),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("results", type=Path, nargs="?", default=HERE / "results.json")
    args = p.parse_args()
    results = json.loads(args.results.read_text())
    assert (
        results["mode"] == "scored"
        and results["plan_sha256"]
        == hashlib.sha256((HERE / "plan.md").read_bytes()).hexdigest()
    )
    assert (
        results["project"]["pyproject_sha256"] == FIXTURE
        and results["project"]["scripts"] == SCRIPTS
    )
    if results.get("caller") == "codex":
        assert (
            results["followup_plan_sha256"]
            == hashlib.sha256((HERE / "codex-plan.md").read_bytes()).hexdigest()
        )
    rows = results["assignments"]
    assert [r["route"] for r in rows] == ["serve", "handoff"]
    assert len({r["observer"]["receipt"] for r in rows if "observer" in r}) == sum(
        "observer" in r for r in rows
    )
    for row in rows:
        print(
            json.dumps(
                score(row, results["question"])
                if "observer" in row
                else {
                    "route": row["route"],
                    "full_review_pass": False,
                    "setup_error": row.get("setup_error"),
                }
            )
        )


if __name__ == "__main__":
    main()
