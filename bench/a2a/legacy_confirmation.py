# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Drive an installed MCP server with JSON-RPC 2.0 over real, negotiated legacy stdio."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import sys
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from confirmed_choices import ARGS, CHOICES, QUESTION, TOOL, URI, ConfirmedTest

REVISIONS = ("2025-06-18", "2025-11-25")
CASES = (
    "accept",
    "decline",
    "cancel",
    "absent",
    "invalid_choice",
    "stale_then_fresh",
    "race_at_send",
)


async def frame(proc, message):
    proc.stdin.write((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())
    await proc.stdin.drain()


async def receive(proc):
    raw = await asyncio.wait_for(proc.stdout.readline(), 10)
    if not raw:
        raise RuntimeError("connector closed its stdio stream")
    message = json.loads(raw)
    assert message.get("jsonrpc") == "2.0", "expected JSON-RPC 2.0"
    return message


def outcome(reply):
    result = reply["result"]
    if result.get("isError"):
        text = " ".join(item.get("text", "") for item in result.get("content", []))
        if "displayed question changed" in text:
            return "stale_form"
        if "observed question is no longer open" in text:
            return "stale_at_send"
        if "one of the offered choices" in text:
            return "invalid_choice"
        return "unexpected_tool_error"
    payload = result.get("structuredContent")
    if payload is None:
        payload = json.loads(result["content"][0]["text"])
    return payload["action"]


async def call(proc, app, row, *, fresh=False):
    case = row["case"]
    req_id = 102 if fresh else 101
    await frame(
        proc,
        {
            "id": req_id,
            "method": "tools/call",
            "params": {"name": TOOL, "arguments": ARGS},
        },
    )
    forms_before = len(row["forms"])
    while True:
        msg = await receive(proc)
        if "method" not in msg:
            assert msg.get("id") == req_id and "result" in msg, "expected tool response"
            return outcome(msg)
        if msg["method"].startswith("notifications/"):
            continue
        assert msg["method"] == "elicitation/create" and "id" in msg, (
            "unexpected nested request"
        )
        params = msg["params"]
        schema = params["requestedSchema"]
        opts = schema["properties"]["choice"]["enum"]
        row["forms"].append(
            {
                "method": msg["method"],
                "step": "fresh" if fresh else "first",
                "mode": params.get("mode"),
                "question": params["message"],
                "values": opts,
            }
        )
        assert len(row["forms"]) == forms_before + 1, (
            "unexpected second form in one call"
        )
        assert params.get("mode", "form") == "form" and params["message"] == QUESTION
        assert schema["type"] == "object" and schema["required"] == ["choice"]
        assert set(schema["properties"]) == {"choice"} and opts == CHOICES, (
            "offered values changed"
        )
        assert case != "absent", "host capability absent but requested form"
        if not fresh and case == "stale_then_fresh":
            app.task["status"]["message"]["messageId"] = "v2"
        if case == "race_at_send":
            app.race = True
        action = case if case in ("decline", "cancel") else "accept"
        result = {"action": action}
        if action == "accept":
            value = (
                "green"
                if case == "invalid_choice"
                else ("amber" if case == "stale_then_fresh" and not fresh else "teal")
            )
            result["content"] = {"choice": value}
        await frame(proc, {"id": msg["id"], "result": result})


async def assignment(row, connector):
    fixture = ConfirmedTest()
    fixture.setUp()
    app = fixture.app
    app.token = secrets.token_hex(24)
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            connector,
            env={**os.environ, **fixture.server.env, "HANDOFF_A2A_TOKEN": app.token},
            stdin=-1,
            stdout=-1,
            stderr=asyncio.subprocess.DEVNULL,
        )
        rev, case = row["requested_revision"], row["case"]
        form_modes = {"form": {}, "url": {}} if rev == "2025-06-18" else {"form": {}}
        caps = {} if case == "absent" else {"elicitation": form_modes}
        row["capabilities"] = caps
        await frame(
            proc,
            {
                "id": 100,
                "method": "initialize",
                "params": {
                    "protocolVersion": rev,
                    "capabilities": caps,
                    "clientInfo": {"name": "Handoff legacy test host", "version": "1"},
                },
            },
        )
        initialized = await receive(proc)
        assert initialized.get("id") == 100 and "result" in initialized
        row["negotiated_revision"] = initialized["result"]["protocolVersion"]
        assert row["negotiated_revision"] == rev
        await frame(proc, {"method": "notifications/initialized"})
        outcome1 = await call(proc, app, row)
        row["initial_outcome"] = outcome1
        row["first_sends"] = len(app.sends)
        row["first_effects"] = len(app.effects)
        if case == "stale_then_fresh":
            if outcome1 == "unsupported":
                assert not row["forms"], "unsupported after opening a form"
                # The older arm cannot display the first question. Still expose Q2 and
                # attempt the same distinct second host call without counting a first form.
                app.task["status"]["message"]["messageId"] = "v2"
            row["next_question_untouched"] = (
                app.task["status"]["message"]["messageId"] == "v2" and not app.effects
            )
            assert row["next_question_untouched"], "stale choice changed the receiver"
            row["fresh_outcome"] = await call(proc, app, row, fresh=True)
        sends = [
            (
                m["metadata"][URI]["expectedQuestionMessageId"],
                m["parts"][0]["text"],
            )
            for m in app.sends
            if m.get("extensions") == [URI]
        ]
        row["sent_guards_and_choices"] = sends
        row["effects"] = [list(effect[1:]) for effect in app.effects]
        row["state"] = app.task["status"]["state"]
        row["http"] = app.trace.copy()
        assert len(sends) == len(app.sends), "a decision omitted its wire guard"
        assert all(
            x["authorized"] and (x["method"] == "AgentCard" or x["guard"])
            for x in row["http"]
        ), "unbound HTTP call"
        if outcome1 == "unsupported":
            row["scenario_passed"] = case == "absent"
            assert not row["forms"] and not sends and not app.effects
            assert "fresh_outcome" not in row or row["fresh_outcome"] == "unsupported"
        else:
            assert len(row["forms"]) == (2 if case == "stale_then_fresh" else 1)
            if case == "accept":
                assert (
                    outcome1 == "submitted"
                    and sends == [("v1", "teal")]
                    and row["effects"] == [["v1", "teal"]]
                )
            elif case == "stale_then_fresh":
                assert (
                    outcome1 == "stale_form"
                    and row["first_sends"] == row["first_effects"] == 0
                )
                assert (
                    row["fresh_outcome"] == "submitted"
                    and sends == [("v2", "teal")]
                    and row["effects"] == [["v2", "teal"]]
                )
            elif case == "race_at_send":
                assert (
                    outcome1 == "stale_at_send"
                    and sends == [("v1", "teal")]
                    and not app.effects
                )
                assert app.task["status"]["message"]["messageId"] == "v2"
            else:
                assert outcome1 == case
                assert (
                    not sends
                    and not app.effects
                    and app.task["status"]["message"]["messageId"] == "v1"
                )
            row["scenario_passed"] = True
        row["observed"] = True
    finally:
        if proc is not None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        fixture.doCleanups()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--connector", type=Path, default=ROOT / "adapters/confirmed_choices.py"
    )
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--baseline",
        action="store_true",
        help="expect the 0349169 unsupported legacy route",
    )
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected new output path")
    rows = [
        {
            "requested_revision": rev,
            "case": c,
            "forms": [],
            "observed": False,
            "scenario_passed": False,
        }
        for rev in REVISIONS
        for c in CASES
    ]
    src = opts.connector.resolve()
    report = {
        "assignments": rows,
        "sources": {
            f: hashlib.sha256((src.parent / f).read_bytes()).hexdigest()
            for f in ("remote_mcp.py", "remote_picker.py", "confirmed_choices.py")
        },
        "packages": {p: version(p) for p in ("a2a-sdk", "mcp", "httpx")},
        "host": "scripted raw stdio JSON-RPC; independent A2A HTTP application",
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    for row in rows:
        try:
            asyncio.run(asyncio.wait_for(assignment(row, src), 30))
        except (
            AssertionError,
            KeyError,
            RuntimeError,
            ValueError,
            TimeoutError,
        ) as error:
            row["error"] = type(error).__name__ + ": " + str(error)
        finally:
            save()
        print(
            row["requested_revision"],
            row["case"],
            row.get("initial_outcome"),
            row.get("fresh_outcome"),
            row["scenario_passed"],
            row.get("error", ""),
        )
    passed = all(
        r["observed"]
        and (
            r["initial_outcome"] == "unsupported"
            if opts.baseline
            else r["scenario_passed"]
        )
        for r in rows
    )
    report["expectation"] = (
        "unsupported baseline" if opts.baseline else "registered scenarios"
    )
    report["all_expected"] = passed
    save()
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
