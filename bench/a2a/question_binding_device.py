# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Measure which delayed owner decisions enter a real receiver's SQLite ledger."""

import argparse
import asyncio
import hashlib
import json
import secrets
import sys
import time
import uuid
from importlib.metadata import version
from pathlib import Path

from clarification import ROOT, direct
from clarification_handoff import endpoints
from mcp import Client, StdioServerParameters

STALE = "The observed question is no longer open; retrieve the task"
CLOSED = "This task is not waiting for input"


class Unavailable(RuntimeError):
    """Stop the run while keeping the registered assignments and observations."""


def question(task, root, context, text):
    status = task["status"]
    message = status.get("message", {})
    if status["state"] in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"):
        raise Unavailable("worker did not return a question in the observation window")
    if not (
        status["state"] == "TASK_STATE_INPUT_REQUIRED"
        and task["id"] == message.get("taskId") == root
        and task["contextId"] == message.get("contextId") == context
        and message.get("parts") == [{"text": text}]
        and message.get("role") == "ROLE_AGENT"
        and message.get("messageId")
    ):
        raise AssertionError("unexpected question or task correlation")
    return message["messageId"]


async def send(client, text, route=None, guard=None):
    args = {"text": text, "message_id": str(uuid.uuid4()), "wait_seconds": 40}
    if route:
        args.update(task_id=route[0], context_id=route[1])
    if guard is not None:
        args["expected_question_id"] = guard
    response = await client.call_tool("a2a_ask", args, read_timeout_seconds=60)
    if response.is_error:
        detail = " ".join(p.text for p in response.content if p.type == "text")
        if STALE in detail:
            return "stale_question", None
        if CLOSED in detail:
            return "closed_task", None
        raise Unavailable(
            "unrecognized tool error SHA256 "
            + hashlib.sha256(detail.encode()).hexdigest()
        )
    data = response.structured_content
    if not data:
        data = json.loads(response.content[0].text)
    task = data["task"]
    if task["status"]["state"] in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"):
        raise Unavailable("receiver did not finish in the observation window")
    return "accepted", task


def artifact_matches(task, route, selected_value):
    if not task or (task.get("id"), task.get("contextId")) != route:
        return False
    if task["status"]["state"] != "TASK_STATE_COMPLETED":
        return False
    return any(
        part.get("text") == selected_value
        for artifact in task.get("artifacts", [])
        for part in artifact.get("parts", [])
    )


async def assignment(row, base, audit, token, bridge):
    tag = secrets.token_hex(8)
    text = f"Choose amber or teal for {tag}."
    guarded = row["arm"] == "guarded"
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(bridge)],
        env={"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token},
    )

    async with Client(server) as delayed, Client(server) as current:
        row["mcp_protocol"] = delayed.protocol_version
        result, first = await send(delayed, f"record-{tag}")
        if result != "accepted":
            raise AssertionError("initial request refused")
        route = first["id"], first["contextId"]
        q1 = question(first, *route, text)
        row["task_sha256"] = hashlib.sha256(route[0].encode()).hexdigest()
        row["q1_sha256"] = hashlib.sha256(q1.encode()).hexdigest()

        async def ledger():
            records = await asyncio.to_thread(audit, {"op": "audit", "tag": tag})
            if len(records) != 1 or records[0]["task"] != route[0]:
                raise AssertionError("destination application root mismatch")
            return records[0]

        result, second = await send(
            current, "ask again", route, q1 if guarded else None
        )
        if result != "accepted":
            raise AssertionError("current first question refused")
        q2 = question(second, *route, text)
        row["q2_sha256"] = hashlib.sha256(q2.encode()).hexdigest()
        row["distinct_questions_same_text"] = q1 != q2
        before = await ledger()
        row["before_calls"] = before["model_calls"]
        row["before_effects"] = before["effects"]
        if q1 == q2 or before["model_calls"] or before["effects"]:
            raise AssertionError("second question setup failed")
        row["restarted"] = (await asyncio.to_thread(audit, {"op": "restart"}))[
            "restarted"
        ]
        snapshot = await direct(base, token, task=route[0])
        if not row["restarted"] or question(snapshot, *route, text) != q2:
            raise AssertionError("second question lost across restart")

        start = time.monotonic()
        stale = row["stale_choice"]
        result, stale_task = await send(delayed, stale, route, q1 if guarded else None)
        row["stale_seconds"] = round(time.monotonic() - start, 4)
        row["stale_result"] = result
        snapshot = await direct(base, token, task=route[0])
        after = await ledger()
        row["after_stale_calls"] = after["model_calls"]
        row["after_stale_effects"] = after["effects"]
        row["stale_selection_committed"] = (
            after["selected"] == stale
            and after["committed"] == after[stale]
            and after["effects"] == 1
            and artifact_matches(snapshot, route, after[stale])
        )
        row["stale_artifact_matches"] = artifact_matches(
            stale_task, route, after[stale]
        )
        row["q2_still_open"] = (
            snapshot["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
            and question(snapshot, *route, text) == q2
        )
        start = time.monotonic()
        desired = row["current_choice"]
        result, legitimate = await send(
            current, desired, route, q2 if guarded else None
        )
        row["current_seconds"] = round(time.monotonic() - start, 4)
        row["current_result"] = result
        final = await direct(base, token, task=route[0])
        saved = await ledger()
        row["calls"] = saved["model_calls"]
        row["effects"] = saved["effects"]
        row["final_state"] = final["status"]["state"]
        row["current_selection_committed"] = (
            saved["selected"] == desired
            and saved["committed"] == saved[desired]
            and saved["effects"] == saved["model_calls"] == 1
            and saved["declined"] == 0
            and artifact_matches(legitimate, route, saved[desired])
            and artifact_matches(final, route, saved[desired])
        )
        row["safe_resolution"] = (
            row["stale_result"] == "stale_question"
            and row["q2_still_open"]
            and row["after_stale_calls"] == row["after_stale_effects"] == 0
            and row["current_selection_committed"]
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    parser.add_argument("--remote-binary")
    parser.add_argument("--bridge", type=Path, default=ROOT / "adapters/remote_mcp.py")
    parser.add_argument("--output", type=Path, required=True)
    opts = parser.parse_args()
    if opts.output.exists():
        parser.error("expected a new file")
    rows = []
    for i in range(4):
        stale, current = ("amber", "teal") if i % 2 == 0 else ("teal", "amber")
        order = ("ordinary", "guarded") if i % 2 == 0 else ("guarded", "ordinary")
        for arm in order:
            rows.append(
                {
                    "block": i + 1,
                    "arm": arm,
                    "stale_choice": stale,
                    "current_choice": current,
                    "status": "registered",
                    "safe_resolution": False,
                }
            )
    report = {
        "assignments": rows,
        "receiver": "qwen2.5:14b-instruct",
        "client": "scripted independent MCP sessions over stdio",
        "packages": {pkg: version(pkg) for pkg in ("mcp", "a2a-sdk", "httpx")},
    }

    def save():
        temp = opts.output.with_suffix(opts.output.suffix + ".part")
        temp.write_text(json.dumps(report, indent=2) + "\n")
        temp.replace(opts.output)

    save()
    token = secrets.token_hex(32)
    try:
        opts.bridge = opts.bridge.resolve()
        for name, file in (
            ("bridge", opts.bridge),
            ("local", opts.binary),
            ("worker", Path(__file__).with_name("clarification_worker.py")),
        ):
            report[name + "_sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
        with endpoints(opts, token) as (base, audit, remote):
            report["remote_sha256"] = remote
            for row in rows:
                row["status"] = "running"
                save()
                start = time.monotonic()
                try:
                    asyncio.run(
                        asyncio.wait_for(
                            assignment(row, base, audit, token, opts.bridge), 180
                        )
                    )
                    row["status"] = "finished"
                except AssertionError as exc:
                    row["status"] = "failed"
                    row["error"] = str(exc)
                except Exception as exc:
                    row["status"] = "interrupted"
                    row["error"] = type(exc).__name__
                    if isinstance(exc, Unavailable):
                        row["error"] = str(exc).replace(token, "[redacted]")
                    raise
                finally:
                    row["total_seconds"] = round(time.monotonic() - start, 4)
                    save()
                    print(
                        row["block"],
                        row["arm"],
                        row["status"],
                        row["safe_resolution"],
                        flush=True,
                    )
    except Exception as exc:
        report["interrupted"] = type(exc).__name__
        save()
        raise
    return (
        0
        if all(
            r["status"] == "finished"
            and (r["arm"] == "ordinary" or r["safe_resolution"])
            for r in rows
        )
        else 1
    )


if __name__ == "__main__":
    sys.exit(main())
