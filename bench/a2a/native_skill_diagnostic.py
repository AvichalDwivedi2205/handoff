# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Retain redacted gateway causes during a fresh four-session diagnostic."""
import argparse
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import subprocess as sp
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from mcp import Client, StdioServerParameters
from mcp.shared.exceptions import MCPError

import native_skill as skill
import native_stream as native
from native_skill_observer import Boundary, relay
from single_call import endpoints, sha

HERE = Path(__file__).resolve().parent
REVISION = "16c61472c2e42814cdc5761bf556b34a1179c9e1"
GATEWAY = "a7b3fd2eb9c82fda1bf759423373b3e9cd985ca816d44cf97eefea1d129e767f"


def tool_category(result, *, error=False):
    if not error:
        return "tool_success"
    text = str(result).lower()
    for needle, category in [("internal error", "generic_internal_error"), ("validation error", "tool_input_validation"),
                              ("not waiting for input", "closed_task"), ("no longer open", "stale_question"),
                              ("task not found", "unknown_task"), ("invalid param", "invalid_parameter"),
                              ("not authorized", "access_denied")]:
        if needle in text:
            return category
    return "unclassified_tool_error"


@contextmanager
def capture_native(row):
    collect = native.claude_turn.read_turn
    def wrapped(events, thread):
        output = collect(events, thread)
        row["mcp_results"] = []
        for use in output[0]:
            result = use.get("result")
            row["mcp_results"].append({
                "tool": use["tool"] if use["tool"] in native.TOOLS else "other_tool",
                "outcome": tool_category(result, error=result.get("isError", False)) if result is not None else "no_result",
            })
        return output
    with patch.object(native.claude_turn, "read_turn", wrapped):
        yield


async def controls(base, actual, token, selected, audit, observer, rows):
    server = StdioServerParameters(command=sys.executable, args=[str(selected)],
        env={"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token, "HANDOFF_A2A_STREAM_SEND": "0"})
    tag, alternate, mid = secrets.token_hex(8), secrets.token_hex(8), str(uuid.uuid4())
    first = {"text": "record-" + tag, "message_id": mid, "wait_seconds": 12}
    async with Client(server) as host:
        async def call(label, args):
            row = {"control": label}
            rows.append(row)
            observer.owner = label
            try:
                ret = await host.call_tool("a2a_ask", args)
            except MCPError as exc:
                row["mcp_result"] = tool_category(exc, error=True)
                return {}
            row["mcp_result"] = tool_category(ret.content, error=ret.is_error)
            if ret.is_error:
                return {}
            return (ret.structured_content or json.loads(ret.content[0].text)).get("task", {})
        opened = await call("control_open", first)
        tid, ctx = opened["id"], opened["contextId"]
        final = await call("control_continue", {"text": "amber", "message_id": str(uuid.uuid4()), "task_id": tid,
                                               "context_id": ctx, "wait_seconds": 12})
        replay = await call("control_replay", first)
        changed = await call("control_conflict", {**first, "text": "record-" + alternate})
    original = audit({"op": "audit", "tag": tag})
    other = audit({"op": "audit", "tag": alternate})
    canonical = await native.direct(actual, token, task=tid)
    (record,) = original
    result = {
        "one_correct_effect": record["task"] == tid and record["selected"] == "amber" and record["effects"] == record["model_calls"] == 1
                              and record["committed"] == record["amber"] and not other,
        "canonical_value": canonical["id"] == tid and canonical["contextId"] == ctx and canonical["artifacts"][0]["parts"] == [{"text": record["amber"]}],
        "first_question": opened["status"]["state"] == "TASK_STATE_INPUT_REQUIRED",
        "continuation": final["id"] == tid and final["contextId"] == ctx and final["status"]["state"] == "TASK_STATE_COMPLETED",
        "replay": replay["id"] == tid and replay["contextId"] == ctx,
        "conflict": not changed and rows[-1]["mcp_result"] != "tool_success"}
    # The control stages are separately named assignments. Their explicit parent
    # references and message-ID repeats must therefore point to an earlier one.
    sends = [r for r in observer.rows if r["method"] == "SendMessage"]
    result.update({
        "all_http_200": len(sends) == 4 and all(r["http_status"] == 200 for r in sends),
        "new_root": sends[0]["responses"][0]["root"] == "first_observed" and sends[0]["message_id_use"] == "first_observed",
        "bound_root": sends[1]["parent_task"] == sends[1]["parent_context"] == "earlier_assignment"
                      and sends[1]["responses"][0]["matches_parent_task"] and sends[1]["responses"][0]["matches_parent_context"],
        "same_id_replay": sends[2]["message_id_use"] == "repeat_other_assignment" and sends[2]["same_content_as_first"]
                          and sends[2]["responses"][0]["root"] == "reused_earlier_assignment",
        "same_id_conflict": sends[3]["message_id_use"] == "repeat_other_assignment" and not sends[3]["same_content_as_first"]
                            and sends[3]["responses"] == [{"outcome": "rpc_error", "rpc_code": -32602, "category": "message_id_content_conflict"}]})
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--remote-binary")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    observer = Boundary()
    rows = [{"ordinal": i, "choice": color, "mode": "selected", "host": "claude", "passed": False}
            for i, color in enumerate(("amber", "teal", "amber", "teal"), 1)]
    report = {"native_assignments": rows, "control_calls": [], "wire": observer.rows, "bridge_revision": REVISION,
              "sha256": {k: sha(p) for k,p in {"driver":Path(__file__), "observer":HERE/"native_skill_observer.py",
              "plan":HERE/"native_skill_diagnostic_plan.md", "gateway":opts.binary, "native_driver":Path(native.__file__),
              "selected_driver":Path(skill.__file__), "skill":HERE/"native_skill_card.json","worker":HERE/"clarification_worker.py"}.items()}}
    def save():
        tmp = opts.output.with_suffix(opts.output.suffix + ".partial")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        os.replace(tmp, opts.output)
    with opts.output.open("x"):
        pass
    save()
    try:
        if report["sha256"]["gateway"] != GATEWAY:
            raise ValueError("wrong gateway")
        report["claude"] = sp.check_output(["claude","--version"], text=True, timeout=10).strip()
        token = secrets.token_hex(32)
        with tempfile.TemporaryDirectory(prefix="native-diagnostic-", dir="/tmp") as tmp:
            root = Path(tmp)
            source = root/"origin.py"
            source.write_bytes(sp.check_output(["git","show",REVISION+":adapters/remote_mcp.py"], cwd=native.single_call.ROOT))
            card = root/"owner.json"
            card.write_bytes((HERE/"native_skill_card.json").read_bytes())
            common, _, programs, plain, expected = skill.wrapped_sources(root, source, json.loads(card.read_bytes())[0])
            report["sha256"]["adapter"] = sha(common)
            conf = SimpleNamespace(host=opts.host, binary=skill.gateway_program(root, opts.binary, card), remote_binary=opts.remote_binary)
            with endpoints(conf, token) as (base, audit, linux), relay(base, observer) as url:
                report["sha256"]["linux"] = linux
                if linux != native.LINUX:
                    raise ValueError("wrong Linux worker")
                report["preflight"] = asyncio.run(skill.preflight(url, token, programs, json.loads(card.read_bytes())[0], plain, expected))
                report["control_checks"] = asyncio.run(controls(url, base, token, programs["selected"], audit, observer, report["control_calls"]))
                save()
                if not all(report["control_checks"].values()):
                    raise ValueError("observer controls failed")
                for row in rows:
                    observer.owner = "native_" + str(row["ordinal"])
                    try:
                        with capture_native(row):
                            native.run(row, root, programs["selected"], base, url, token, observer.methods, audit)
                    except Exception as exc:
                        row["assignment_exception"] = type(exc).__name__
                    save()
                    print(row["ordinal"], row["passed"], row.get("methods", []), flush=True)
    except Exception as exc:
        report["setup_error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    report["summary"] = {"native_passed": sum(r["passed"] for r in rows), "assigned": len(rows),
                         "observed": sum("checks" in r for r in rows)}
    save()
    return int("setup_error" in report or report["summary"]["observed"] != len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
