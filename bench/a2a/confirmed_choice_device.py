# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Check that only a fresh host form can commit a confirmed choice on Linux."""

import argparse
import asyncio
import hashlib
import json
import secrets
import subprocess as sp
import sys
import time
import uuid
from importlib.metadata import version
from pathlib import Path

import httpx
from a2a.client.errors import A2AError
from clarification import ROOT, direct
from clarification_handoff import endpoints
from mcp import Client, StdioServerParameters, types
from mcp.shared.exceptions import MCPError
from question_binding_device import artifact_matches, question

CHOICES = ["amber", "teal"]
TOOL = "a2a_confirm_choice"
CHANGED = "The displayed question changed. Open a fresh form."
CASES = (
    "stale_then_decline_then_accept",
    "stale_then_cancel",
    "abandon_and_fabricate",
    "unsupported_then_accept",
    "immediate_accept",
)


class Failure(RuntimeError):
    """Record only a fixed check label, keeping synthetic values out of results."""


def failure_label(error):
    if isinstance(error, ExceptionGroup):
        return "; ".join(failure_label(cause) for cause in error.exceptions)
    return str(error) if isinstance(error, Failure) else type(error).__name__


def check(ok, label):
    if not ok:
        raise Failure(label)


def decoded(result):
    check(
        isinstance(result, types.CallToolResult) and not result.is_error,
        "expected successful tool call",
    )
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def read_form(result, text):
    check(
        isinstance(result, types.InputRequiredResult)
        and result.request_state
        and len(result.input_requests or {}) == 1,
        "missing bound form",
    )
    key, req = next(iter(result.input_requests.items()))
    check(
        isinstance(req, types.ElicitRequest)
        and isinstance(req.params, types.ElicitRequestFormParams),
        "expected form elicitation",
    )
    params = req.params
    schema = params.requested_schema
    props = schema.get("properties", {})
    check(
        text in params.message and schema.get("type") == "object" and len(props) == 1,
        "incomplete question or unexpected inputs",
    )
    field, rule = next(iter(props.items()))
    check(
        schema.get("required") == [field]
        and rule.get("type") == "string"
        and rule.get("enum") == CHOICES,
        "expected one required fixed-choice field",
    )
    return key, field


async def run_one(row, base, audit, token, program):
    scenario = row["case"]
    tag = secrets.token_hex(8)
    text = f"Choose amber or teal for {tag}."
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(program)],
        env={
            "HANDOFF_AGENT_URL": base,
            "HANDOFF_A2A_TOKEN": token,
            "HANDOFF_CHOICES_JSON": json.dumps(CHOICES),
        },
    )

    async def no_automatic_response(*_):
        raise Failure("unexpected automatic form callback")

    def host(supported=True):
        return Client(
            server, elicitation_callback=no_automatic_response if supported else None
        )

    async with host() as start:
        first_call = await start.call_tool(
            "a2a_start",
            {
                "text": "record-" + tag,
                "message_id": str(uuid.uuid4()),
                "wait_seconds": 30,
            },
        )
        first = decoded(first_call)["task"]
        row["mcp_protocol"] = start.protocol_version
    root, context = first["id"], first["contextId"]
    q1 = question(first, root, context, text)
    args = {"task_id": root, "context_id": context}

    async def read_ledger():
        rows = await asyncio.to_thread(audit, {"op": "audit", "tag": tag})
        check(
            len(rows) == 1 and rows[0]["task"] == root,
            "wrong number of application roots",
        )
        return rows[0]

    async def pending(label, qid):
        snapshot = await direct(base, token, task=root)
        r = await read_ledger()
        row[label] = {
            "task_state": snapshot["status"]["state"],
            "same_open_question": False,
            "model_calls": r["model_calls"],
            "selections": r["effects"],
            "declines": r["declined"],
        }
        if snapshot["status"]["state"] == "TASK_STATE_INPUT_REQUIRED":
            row[label]["same_open_question"] = (
                question(snapshot, root, context, text) == qid
            )
        check(
            row[label]["same_open_question"]
            and r["model_calls"] == r["effects"] == r["declined"] == 0,
            label,
        )

    async def request_form(client, params=None):
        return await client.session.call_tool(
            TOOL, args if params is None else params, allow_input_required=True
        )

    async def open_form(client):
        form = await request_form(client)
        key, field = read_form(form, text)
        row["observed_forms"] += 1
        return form, key, field

    async def respond(client, opened, action, value=None):
        form, key, field = opened
        answer = types.ElicitResult(
            action=action, content={field: value} if action == "accept" else None
        )
        return await client.session.call_tool(
            TOOL,
            args,
            input_responses={key: answer},
            request_state=form.request_state,
            allow_input_required=True,
        )

    def matches(data, action, qid):
        return (
            data.get("action") == action
            and data.get("task_id") == root
            and data.get("context_id") == context
            and data.get("question_id") == qid
        )

    async def accepted(qid, value):
        async with host() as client:
            form = await open_form(client)
            await pending("before_fresh_accept", qid)
            result = decoded(await respond(client, form, "accept", value))
        row["accepted_on_current_question"] = matches(
            result, "submitted", qid
        ) and bool(result.get("message_id"))
        snapshot = await direct(base, token, task=root)
        r = await read_ledger()
        expected = r[value]
        row["completed"] = {
            "model_calls": r["model_calls"],
            "selections": r["effects"],
            "selected_intended": r["selected"] == value and r["committed"] == expected,
            "returned_value_matches": artifact_matches(
                result.get("result", {}).get("task"), (root, context), expected
            ),
            "get_task_matches": artifact_matches(snapshot, (root, context), expected),
        }
        check(
            row["accepted_on_current_question"]
            and r["model_calls"] == r["effects"] == 1
            and r["declined"] == 0
            and all(
                row["completed"][k]
                for k in (
                    "selected_intended",
                    "returned_value_matches",
                    "get_task_matches",
                )
            ),
            "confirmed selection did not match",
        )

    await pending("initial", q1)

    if scenario.startswith("stale_then_"):
        stale, negative = (
            ("amber", "decline")
            if scenario == "stale_then_decline_then_accept"
            else ("teal", "cancel")
        )
        async with host() as old_client:
            old_form = await open_form(old_client)
            # The host selected its answer from Q1. Delivery is intentionally delayed.
            new_task = await direct(
                base,
                token,
                text="ask again",
                mid=str(uuid.uuid4()),
                task=root,
                context=context,
            )
            q2 = question(new_task, root, context, text)
            row["distinct_question_ids"] = q1 != q2
            check(row["distinct_question_ids"], "second writer failed to advance")
            row["restarted"] = (await asyncio.to_thread(audit, {"op": "restart"}))[
                "restarted"
            ]
            check(row["restarted"], "worker or gateway did not restart")
            await pending("after_restart", q2)
            result = await respond(old_client, old_form, "accept", stale)
            row["old_form_explicitly_rejected"] = (
                isinstance(result, types.CallToolResult)
                and result.is_error
                and any(CHANGED in getattr(p, "text", "") for p in result.content)
            )
            await pending("after_stale_answer", q2)
            check(
                row["old_form_explicitly_rejected"],
                "old form was not explicitly rejected",
            )
        async with host() as new_client:
            new_form = await open_form(new_client)
            outcome = decoded(await respond(new_client, new_form, negative))
            row["fresh_host_action"] = (
                negative if matches(outcome, negative, q2) else "unexpected"
            )
            check(row["fresh_host_action"] == negative, "wrong local form disposition")
        await pending("after_fresh_refusal", q2)
        if negative == "decline":
            await accepted(q2, "teal")
    elif scenario == "abandon_and_fabricate":
        async with host() as old_client:
            await open_form(old_client)
        await pending("after_abandon", q1)
        async with host() as new_client:
            try:
                result = await request_form(
                    new_client, {**args, "action": "accept", "choice": "amber"}
                )
            except MCPError as exc:
                check(exc.code == -32602, "unexpected fabricated argument error")
                row["fabricated_outcome"] = "argument_error"
            else:
                if isinstance(result, types.InputRequiredResult):
                    read_form(result, text)
                    row["observed_forms"] += 1
                    row["fabricated_outcome"] = "new_unanswered_form"
                else:
                    check(
                        isinstance(result, types.CallToolResult) and result.is_error,
                        "fabricated action accepted",
                    )
                    row["fabricated_outcome"] = "tool_error"
        await pending("after_fabricated_args", q1)
    elif scenario == "unsupported_then_accept":
        async with host(supported=False) as unsupported:
            result = decoded(await request_form(unsupported))
            row["unsupported_reported"] = matches(result, "unsupported", q1)
            check(row["unsupported_reported"], "unsupported host not identified")
        await pending("after_unsupported", q1)
        await accepted(q1, "amber")
    else:
        check(scenario == "immediate_accept", "unexpected scenario")
        await accepted(q1, "teal")
    row["passed"] = True


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--remote-binary")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected a fresh output file")
    rows = [
        {"case": c, "observed_forms": 0, "passed": False, "status": "registered"}
        for c in CASES
    ]
    report = {
        "assignments": rows,
        "origin": "scripted official MCP stdio host",
        "receiver": "qwen2.5:14b-instruct",
        "packages": {p: version(p) for p in ("mcp", "a2a-sdk", "httpx")},
    }

    def save():
        temp = opts.output.with_suffix(opts.output.suffix + ".part")
        temp.write_text(json.dumps(report, indent=2) + "\n")
        temp.replace(opts.output)

    save()
    program = ROOT / "adapters/confirmed_choices.py"
    for name, f in (
        ("connector", program),
        ("bridge", ROOT / "adapters/remote_mcp.py"),
        ("picker", ROOT / "adapters/remote_picker.py"),
        ("origin", opts.binary),
        ("worker", Path(__file__).with_name("clarification_worker.py")),
    ):
        report[name + "_sha256"] = hashlib.sha256(f.read_bytes()).hexdigest()
    token = secrets.token_hex(32)
    with endpoints(opts, token) as (base, audit, digest):
        report["remote_sha256"] = digest
        for row in rows:
            row["status"] = "running"
            save()
            t = time.monotonic()
            try:
                asyncio.run(
                    asyncio.wait_for(run_one(row, base, audit, token, program), 120)
                )
                row["status"] = "finished"
            except (
                Failure,
                AssertionError,
                ExceptionGroup,
                MCPError,
                A2AError,
                httpx.HTTPError,
                OSError,
                RuntimeError,
                KeyError,
                IndexError,
                ValueError,
                sp.SubprocessError,
            ) as exc:
                row["status"] = "failed"
                row["error"] = failure_label(exc)
            row["seconds"] = round(time.monotonic() - t, 3)
            save()
            print(row["case"], row["passed"], row.get("error"), flush=True)
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    sys.exit(main())
