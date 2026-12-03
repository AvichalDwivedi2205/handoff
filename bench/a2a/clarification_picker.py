# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Run the fixed Mac MCP form / independent Linux A2A fixture assignments."""

import argparse
import asyncio
import hashlib
import json
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
from a2a.client.errors import A2AError
from clarification import ROOT, direct, peer
from mcp import Client, StdioServerParameters, types
from mcp.shared.exceptions import MCPError


async def run_one(row, base, audit, token, picker):
    start = time.monotonic()
    tag = secrets.token_hex(8)
    action = row["assignment"]
    first = await direct(base, token, text="record-" + tag, mid=str(uuid.uuid4()))
    tid, cid = first["id"], first["contextId"]
    question_id = first["status"]["message"]["messageId"]
    question = f"Choose amber or teal for {tag}."
    assert first["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert first["status"]["message"]["parts"][0]["text"] == question
    row["restarted"] = (await asyncio.to_thread(audit, {"op": "restart"}))["restarted"]
    assert row["restarted"]
    forms = []
    choices = ["amber", "teal"]

    async def form(_, req):
        forms.append((req.message, req.requested_schema))
        return types.ElicitResult(
            action=action, content={"choice": "teal"} if action == "accept" else None
        )

    server = StdioServerParameters(
        command=sys.executable,
        args=[str(picker)],
        env={"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token},
    )
    async with Client(
        server, elicitation_callback=form if action != "unsupported" else None
    ) as mcp:
        row["mcp_protocol"] = mcp.protocol_version
        result = await mcp.call_tool(
            "a2a_pick", {"task_id": tid, "context_id": cid, "choices": choices}
        )
    row["callbacks"] = len(forms)
    if action != "unsupported":
        row["exact_form"] = forms == [
            (
                question,
                {
                    "type": "object",
                    "properties": {"choice": {"type": "string", "enum": choices}},
                    "required": ["choice"],
                },
            )
        ]
    row["form_ok"] = (
        row.get("exact_form") if action != "unsupported" else len(forms) == 0
    )
    data = result.structured_content or {}
    expected = {
        "task_id": tid,
        "context_id": cid,
        "question_id": question_id,
        "action": action,
    }
    if action == "accept":
        expected["choice"] = "teal"
    row["bound_answer"] = not result.is_error and data == expected
    after = await direct(base, token, task=tid)
    records = await asyncio.to_thread(audit, {"op": "audit", "tag": tag})
    row["still_waiting"] = (
        after["contextId"] == cid
        and after["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        and after["status"]["message"]["messageId"] == question_id
    )
    row["unsubmitted"] = (
        len(records) == 1
        and records[0]["effects"]
        == records[0]["declined"]
        == records[0]["model_calls"]
        == 0
    )
    assert (
        row["form_ok"]
        and row["bound_answer"]
        and row["still_waiting"]
        and row["unsubmitted"]
    )
    if action == "accept":
        final = await direct(
            base,
            token,
            text=data["choice"],
            mid=str(uuid.uuid4()),
            task=tid,
            context=cid,
        )
        records = await asyncio.to_thread(audit, {"op": "audit", "tag": tag})
        r = records[0]
        row["receiver_calls"] = r["model_calls"]
        row["effects"] = r["effects"]
        row["explicit_choice_completed"] = (
            len(records) == 1
            and final["id"] == tid
            and final["contextId"] == cid
            and final["status"]["state"] == "TASK_STATE_COMPLETED"
            and final["artifacts"][0]["parts"][0]["text"] == r["teal"] == r["committed"]
            and r["selected"] == "teal"
            and row["effects"] == row["receiver_calls"] == 1
            and r["declined"] == 0
        )
        assert row["explicit_choice_completed"]
    row["seconds"] = round(time.monotonic() - start, 3)
    row["passed"] = True


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--sdk-dir", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected a fresh output file")
    picker = ROOT / "adapters/remote_picker.py"
    rows = [
        {"assignment": a, "passed": False}
        for a in ("accept", "decline", "cancel", "unsupported")
    ]
    report = {
        "picker_sha256": hashlib.sha256(picker.read_bytes()).hexdigest(),
        "mac_host": "scripted official MCP client over stdio",
        "assignments": rows,
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    token = secrets.token_hex(32)
    with peer(opts.host, opts.sdk_dir, token) as (base, audit, version):
        report["destination_a2a_js_sdk"] = version
        for row in rows:
            try:
                asyncio.run(
                    asyncio.wait_for(run_one(row, base, audit, token, picker), 90)
                )
            except (
                AssertionError,
                ExceptionGroup,
                MCPError,
                A2AError,
                httpx.HTTPError,
                OSError,
                KeyError,
                ValueError,
                IndexError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as exc:
                row["error"] = type(exc).__name__
            save()
            print(row["assignment"], row["passed"], row.get("error"), flush=True)
    return 0 if all(r["passed"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
