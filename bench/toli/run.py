# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Compare two published agent-communication interfaces on a physical Mac and Linux host."""

import argparse
import asyncio
import hashlib
import json
import secrets
import signal
import sys
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "a2a"))
from clarification import direct
from clarification_handoff import endpoints
from device import Agent
from pair import A2A, toli_pair


def handoff_turn(base, token, row, tag):
    def send(text, **ids):
        return asyncio.run(direct(base, token, text=text, mid=str(uuid.uuid4()), **ids))

    question = send("record-" + tag)
    row["stage"] = "question"
    state = question["status"]
    row["question_state"] = state["state"]
    row["question_exact"] = (
        state["state"] == "TASK_STATE_INPUT_REQUIRED"
        and state.get("message", {}).get("parts", [{}])[0].get("text")
        == f"Choose amber or teal for {tag}."
    )
    if not row["question_exact"]:
        return None
    root = question["id"]
    result = send(row["choice"], task=root, context=question["contextId"])
    row["stage"] = "terminal"
    row["terminal_state"] = result["status"]["state"]
    row["same_task_completed"] = (
        result["id"] == root
        and result["contextId"] == question["contextId"]
        and row["terminal_state"] == "TASK_STATE_COMPLETED"
    )
    return root, result.get("artifacts", [{}])[0].get("parts", [{}])[0].get("text")


def toli_turn(agent, row, tag):
    def until(task, state):
        deadline = time.monotonic() + 55
        while time.monotonic() < deadline:
            info = agent.tool(
                "get_delegated_task_updates",
                task_id=task["task_id"],
                after_version=task["version"],
                wait_seconds=4,
            )
            if info["state"] == state or info["state"] in (
                "failed",
                "canceled",
                "completed",
                "rejected",
            ):
                return info
            task = info
        raise TimeoutError("Toli task state")

    first = agent.tool("delegate", peer="bob", message="record-" + tag)
    row["stage"] = "question"
    # Initial and follow-up sends may themselves return after the next transition.
    question = agent.tool("get_delegated_task_updates", task_id=first["task_id"])
    if question["state"] != "input-required":
        question = until(question, "input-required")
    row["question_state"] = question["state"]
    row["question_exact"] = (
        question["state"] == "input-required"
        and question["task_id"] == first["task_id"]
        and question["messages"] == [f"Choose amber or teal for {tag}."]
    )
    if not row["question_exact"]:
        return None
    message = agent.tool("reply", task_id=question["task_id"], message=row["choice"])
    row["stage"] = "terminal"
    result = agent.tool("get_delegated_task_updates", task_id=message["task_id"])
    if result["state"] != "completed":
        result = until(result, "completed")
    row["terminal_state"] = result["state"]
    row["same_task_completed"] = (
        result["task_id"] == first["task_id"] and result["state"] == "completed"
    )
    values = [a["text"] for a in result["artifacts"] if a["name"] == "answer"]
    return first["task_id"], values[0] if len(values) == 1 else None


def timeout(*_):
    raise TimeoutError("90s task budget expired")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--assets", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--binary", type=Path, default=HERE.parents[1] / "target/release/handoff"
    )
    p.add_argument("--remote-binary")
    opts = p.parse_args()
    if opts.output.exists():
        p.error("use a fresh output path")
    report = {
        "plan_sha256": hashlib.sha256((HERE / "plan.md").read_bytes()).hexdigest(),
        "toli_commit": "f635e31fec23db005b56e217c989bd0125d44474",
        "handoff_darwin_sha256": hashlib.sha256(opts.binary.read_bytes()).hexdigest(),
        "destination_application_sha256": hashlib.sha256(
            (A2A / "clarification_worker.py").read_bytes()
        ).hexdigest(),
        "model": "qwen2.5:14b-instruct",
        "topology": "physical Darwin arm64 requester and Linux amd64 receiver; loopback and SSH",
        "assignments": [],
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    token = secrets.token_hex(32)
    with ExitStack() as services:
        save()
        report["setup_stage"] = "Toli"
        save()
        url, taudit, hashes = services.enter_context(toli_pair(opts.host, opts.assets))
        agent = Agent(url)
        report["toli_binary_sha256"] = hashes
        report["setup_stage"] = "Handoff"
        save()
        base, haudit, digest = services.enter_context(endpoints(opts, token))
        report["handoff_linux_sha256"] = digest
        report["setup_stage"] = "ready"
        save()
        signal.signal(signal.SIGALRM, timeout)
        for block, choice, arms in (
            (1, "amber", ("toli", "handoff")),
            (2, "teal", ("handoff", "toli")),
        ):
            for arm in arms:
                tag = secrets.token_hex(8)
                row = {
                    "block": block,
                    "arm": arm,
                    "choice": choice,
                    "stage": "submission",
                    "passed": False,
                }
                report["assignments"].append(row)
                start = time.monotonic()
                try:
                    signal.alarm(90)
                    outcome = (
                        toli_turn(agent, row, tag)
                        if arm == "toli"
                        else handoff_turn(base, token, row, tag)
                    )
                    if outcome:
                        root, value = outcome
                        row["stage"] = "audit"
                        records = (taudit if arm == "toli" else haudit)(
                            {"op": "audit", "tag": tag}
                        )
                        row["ledger_rows"] = len(records)
                        if len(records) == 1:
                            record = records[0]
                            row.update(
                                destination_root_matches=root == record["task"],
                                selected_choice_matches=record["selected"] == choice,
                                visible_value_exact=value
                                == record[choice]
                                == record["committed"],
                                model_calls=record["model_calls"],
                                committed_selections=record["effects"],
                            )
                            row["passed"] = bool(
                                row["same_task_completed"]
                                and row["destination_root_matches"]
                                and row["selected_choice_matches"]
                                and row["visible_value_exact"]
                                and row["model_calls"]
                                == row["committed_selections"]
                                == 1
                            )
                except Exception as exc:
                    row["error"] = type(exc).__name__
                finally:
                    signal.alarm(0)
                    row["seconds_with_audit"] = round(time.monotonic() - start, 3)
                    save()
                print(arm, choice, row["passed"], row.get("error", ""), flush=True)


if __name__ == "__main__":
    main()
