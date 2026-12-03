# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Run the frozen native structured-output comparison with the original direct tool."""

import argparse
import asyncio
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import verify
from mcp import Client, StdioServerParameters

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run as original

PLAN = "6e42a8534112ade0d879a3395d4a015a476e644a"
TOOL = "mcp__remote__get_check_result"


async def calibration(base, ready, audit, cache):
    # In the first pair, the two scored records use block zero. This calibration
    # uses a third grant, scoped to a different reference and CI record.
    g = original.grant_for(ready, 1, "C", "cal")
    spec = StdioServerParameters(**original.config("C", g, base, cache))
    async with Client(spec) as client:
        tools = (await client.list_tools()).tools
        assert [t.name for t in tools] == ["get_check_result"]
        reply = await client.call_tool("get_check_result", {"run_reference": g["ref"]})
        expected = {**ready["facts"][1], "receipt": g["receipt"]}
        assert not reply.is_error and original.result_record(reply) == expected
    events = audit(g)
    assert events == ["accepted"]
    return {
        "correct_five_fields": True,
        "destination": events,
        "tool_manifest": tools[0].model_dump(by_alias=True, exclude_none=True),
    }


def native(row, project, config):
    session = str(uuid.uuid4())
    allowed = [TOOL]
    extras = []
    if row["arm"] == "schema":
        allowed.append("StructuredOutput")
        extras = ["--json-schema", (HERE / "schema.json").read_text()]
    cmd = [
        "claude",
        "-p",
        "--session-id",
        session,
        "--model",
        original.MODEL,
        "--strict-mcp-config",
        "--mcp-config",
        str(config),
        "--tools",
        "",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        ",".join(allowed),
        "--disable-slash-commands",
        "--no-session-persistence",
        "--max-budget-usd",
        "0.50",
        "--verbose",
        "--output-format",
        "stream-json",
        *extras,
        "--",
        original.PROMPT.format(ref=row["reference"]),
    ]
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "CLAUDECODE",
            "T3CODE_THREAD_ID",
            "CODEX_SESSION_ID",
            "CODEX_THREAD_ID",
            "CURSOR_TRACE_ID",
            "CURSOR_CHAT_ID",
        )
        and not k.startswith("HANDOFF_")
    }
    started = time.monotonic()
    timeout = False
    with subprocess.Popen(
        cmd,
        cwd=project,
        env=env,
        text=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as child:
        try:
            raw, _ = child.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            timeout = True
            os.killpg(child.pid, signal.SIGTERM)
            try:
                raw, _ = child.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                raw, _ = child.communicate()
    duration = round(time.monotonic() - started, 3)
    events = []
    for line in raw.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            events.append(e)
    calls, _, same, _ = original.read_turn(events, session)
    end = next(
        (
            e
            for e in reversed(events)
            if e.get("type") == "result" and e.get("session_id") == session
        ),
        {},
    )
    summary = []
    for call in calls:
        name = call["tool"]
        record = {
            "tool": name
            if name in ("StructuredOutput", "get_check_result")
            else "other",
            "completed": call.get("status") == "completed"
            and call.get("result", {}).get("isError") is False,
        }
        if name == "get_check_result":
            args = call.get("arguments") or {}
            ref = args.get("run_reference") if isinstance(args, dict) else None
            record["reference"] = (
                "exact" if ref == row["reference"] else "wrong_or_absent"
            )
        summary.append(record)
    return {
        "session": session,
        "allowlist": allowed,
        "same_successful_turn": bool(same and child.returncode == 0 and not timeout),
        "exit": child.returncode,
        "timeout": timeout,
        "seconds": duration,
        "calls": summary,
        "result_text": end.get("result", ""),
        "structured_output": end.get("structured_output"),
        "usage": original.numeric(end.get("usage", {})),
        "model_usage": original.numeric(end.get("modelUsage", {})),
        "reported_turns": end.get("num_turns"),
        "reported_cost_usd": end.get("total_cost_usd"),
        "result_subtype": end.get("subtype"),
    }


def run(alias, path):
    version = subprocess.check_output(["claude", "--version"], text=True).strip()
    assert version.startswith("2.1.332 ")
    schema = (HERE / "schema.json").read_bytes()
    assert json.loads(schema)["additionalProperties"] is False
    expected_facts = original.receiver.facts(original.sources())
    report = {
        "registration": PLAN,
        "model": original.MODEL,
        "cli": version,
        "schema_sha256": hashlib.sha256(schema).hexdigest(),
        "fixture_paths": list(original.receiver.BLOCKS),
        "assignments": [],
    }
    # Reserve the new path before opening the first grant or native session.
    with path.open("x") as f:
        json.dump(report, f)
    with tempfile.TemporaryDirectory(prefix="synthetic-ci-structured-") as temp:
        root = Path(temp)
        for pair, (block, arms) in enumerate(verify.ORDER, 1):
            with original.destination(alias) as (base, ready, audit):
                assert ready["facts"] == expected_facts
                if pair == 1:
                    report["receiver"] = {
                        "system": ready["system"],
                        "python": ready["python"],
                    }
                    report["calibration"] = asyncio.run(
                        calibration(base, ready, audit, root / "cache")
                    )
                for kind, arm in zip(("cal", "trial"), arms, strict=True):
                    grant = original.grant_for(ready, block, "C", kind)
                    project = root / f"p-{pair}-{arm}"
                    project.mkdir()
                    cfg = root / f"settings-{pair}-{arm}.json"
                    with os.fdopen(
                        os.open(cfg, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600), "w"
                    ) as f:
                        json.dump(
                            {
                                "mcpServers": {
                                    "remote": original.config(
                                        "C", grant, base, root / "cache"
                                    )
                                }
                            },
                            f,
                        )
                    row = {
                        "pair": pair,
                        "arm": arm,
                        "reference": grant["ref"],
                        "oracle": {
                            **ready["facts"][block],
                            "receipt": grant["receipt"],
                        },
                        "dispatch": "started",
                    }
                    report["assignments"].append(row)
                    original.write(path, report)
                    try:
                        row.update(native(row, project, cfg))
                        # Only the synthetic final answer is public. Access tokens never
                        # appear in prompts. Refuse to publish a grant echoed by a tool.
                        output = json.dumps(
                            [row["result_text"], row["structured_output"]]
                        )
                        if any(g["cap"] in output for g in ready["grants"]):
                            row["result_text"] = "[redacted access grant]"
                            row["structured_output"] = None
                            raise ValueError("private output")
                        row["dispatch"] = "finished"
                    except Exception as error:  # noqa: BLE001 - preserve every dispatched assignment.
                        row["dispatch"] = "error"
                        row["error_class"] = type(error).__name__
                    row["destination"] = audit(grant)
                    row["grade"] = verify.score(row)
                    original.write(path, report)
                    print(
                        pair,
                        arm,
                        row["dispatch"],
                        row["grade"]["delivery"],
                        row["grade"]["full_machine"],
                        row["grade"]["full_semantic"],
                        flush=True,
                    )
    verify.main(path)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--gpu", required=True)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    run(args.gpu, args.out)
