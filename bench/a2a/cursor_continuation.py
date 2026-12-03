# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0","mcp==2.3.0","httpx==0.29.0"]
# ///
"""Measure a resumed native Cursor conversation against a restarted Linux A2A peer."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import signal
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from a2a.client.errors import A2AError
from clarification import direct, peer
from portable_start import URL


def values(obj):
    """Cursor serializes some protobuf tool values as embedded JSON strings."""
    yield obj
    if isinstance(obj, dict):
        for x in obj.values():
            yield from values(x)
    elif isinstance(obj, list):
        for x in obj:
            yield from values(x)
    elif isinstance(obj, str) and obj.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(obj)
        except ValueError:
            return
        yield from values(parsed)


def turn(project, env, prompt, thread, trace, info):
    # Cursor also discovers the user's home MCP file. Keep the benchmark's
    # per-process approval limited to the single temporary project server.
    home_mcp = Path.home() / ".cursor/mcp.json"
    sandbox = (
        "(version 1) (allow default) (deny file-read-data (literal "
        + json.dumps(str(home_mcp))
        + "))"
    )
    args = [
        "/usr/bin/sandbox-exec",
        "-p",
        sandbox,
        "cursor-agent",
        "--print",
        "--trust",
        "--approve-mcps",
        "--sandbox",
        "enabled",
        "--workspace",
        str(project),
        "--output-format",
        "stream-json",
    ]
    if thread is not None:
        args.extend(["--resume", thread])
    start = time.monotonic()
    with subprocess.Popen(
        [*args, prompt],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=project,
        env=env,
        start_new_session=True,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            info["timeout"] = True
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                stdout, stderr = proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                stdout, stderr = proc.communicate()
    info["seconds"] = round(time.monotonic() - start, 3)
    trace.write_text(stdout)
    trace.with_suffix(".stderr").write_text(stderr)
    info["exit"] = proc.returncode
    diagnostic = (stderr + " " + stdout).lower()
    info["diagnostics"] = [
        marker
        for marker in (
            "not logged in",
            "authentication required",
            "usage limit",
            "permission denied",
            "not available",
            "not enabled",
            "rate limit",
            "requires approval",
            "failed to connect",
            "invalid project config",
            "schema validation failed",
        )
        if marker in diagnostic
    ]
    events = []
    for line in stdout.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    info["stream_events"] = len(events)
    sessions = {e["session_id"] for e in events if e.get("session_id")}
    info["same_session"] = len(sessions) == 1 and (
        thread is None or sessions == {thread}
    )
    model = next((e.get("model") for e in events if e.get("type") == "system"), None)
    if model:
        info["model"] = model
    findings = []
    seen_tools = []
    info["rejected_tools"] = []
    for e in events:
        if e.get("type") != "tool_call" or e.get("subtype") != "completed":
            continue
        content = e.get("tool_call", {})
        nested = list(values(content))
        kind = content.get("case") or next(iter(content), "")
        name = next(
            (
                v["toolName"]
                for v in nested
                if isinstance(v, dict) and isinstance(v.get("toolName"), str)
            ),
            None,
        )
        seen_tools.append(name if name in {"a2a_ask", "a2a_status"} else str(kind))
        if str(kind) != "mcpToolCall" and "mcpToolCall" not in nested:
            continue
        if name in {"a2a_ask", "a2a_status"}:
            if any(isinstance(v, dict) and "rejected" in v for v in nested):
                info["rejected_tools"].append(name)
            findings.extend(nested)
    info["tools"] = seen_tools
    info["native_ask"] = "a2a_ask" in seen_tools
    info["other_tools"] = [
        n
        for n in seen_tools
        if n
        not in (
            "a2a_ask",
            "a2a_status",
            "getMcpToolsToolCall",
            "listMcpResourcesToolCall",
        )
    ]
    assistant = [e for e in events if e.get("type") == "assistant"]
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    visible = (
        "".join(
            p.get("text", "")
            for p in assistant[-1]["message"]["content"]
            if p.get("type") == "text"
        )
        if assistant
        else result.get("result", "")
    )
    info["cursor_success"] = result.get("subtype") == "success" and proc.returncode == 0
    return next(iter(sessions), None), visible.strip(), findings


def witnessed(findings, rid, cid, state):
    return any(
        isinstance(v, dict)
        and v.get("id") == rid
        and v.get("contextId") == cid
        and v.get("status", {}).get("state") == state
        for v in findings
    )


def run_case(row, base, audit, token, case, trace, allowlist):
    project = case / "project"
    (project / ".cursor").mkdir(parents=True)
    (case / "config").mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "T3CODE_THREAD_ID",
            "CODEX_SESSION_ID",
            "CODEX_THREAD_ID",
            "CURSOR_TRACE_ID",
            "CURSOR_CHAT_ID",
            "HANDOFF_AGENT_URL",
            "HANDOFF_A2A_TOKEN",
            "CURSOR_API_KEY",
        }
    }
    env.update(CURSOR_CONFIG_DIR=str(case / "config"))
    (project / ".cursor/mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "handoff": {
                        "command": "uv",
                        "args": ["run", "--script", URL],
                        "env": {"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token},
                    }
                }
            }
        )
    )
    if allowlist:
        (project / ".cursor/cli.json").write_text(
            json.dumps(
                {
                    "permissions": {
                        "allow": ["Mcp(handoff:a2a_ask)", "Mcp(handoff:a2a_status)"],
                        "deny": [],
                    }
                }
            )
        )
    tag = secrets.token_hex(8)
    question = f"Choose amber or teal for {tag}."
    instructions = "Use only the project handoff MCP server. Do not use shell, files, web, or other servers. If the server is unavailable, say so."
    prompt = (
        instructions
        + f" Call a2a_ask with text record-{tag}, message_id {uuid.uuid4()} and wait_seconds 30. "
        "If pending, read its status. Show the exact remote question to me and wait for my decision."
    )
    first = row["first"] = {}
    sid, visible, evidence = turn(
        project, env, prompt, None, trace / "first.jsonl", first
    )
    first["question_visible"] = question in visible
    if sid:
        row["session_sha256"] = hashlib.sha256(sid.encode()).hexdigest()
    ledger = audit({"op": "audit", "tag": tag})
    row["roots_before"] = len(ledger)
    row["calls_before"] = sum(a["model_calls"] for a in ledger)
    row["effects_before"] = sum(a["effects"] for a in ledger)
    if first.get("timeout"):
        row["failure"] = "first native turn timed out"
        return
    if len(ledger) != 1:
        row["failure"] = "initial request absent or duplicated"
        return
    record = ledger[0]
    rid, cid = record["task"], record["context"]
    snap = asyncio.run(direct(base, token, task=rid))
    first["native_task"] = witnessed(evidence, rid, cid, "TASK_STATE_INPUT_REQUIRED")
    initial_ok = (
        snap["id"] == rid
        and snap["contextId"] == cid
        and snap["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        and snap["status"]["message"]["parts"] == [{"text": question}]
    )
    if not (
        sid
        and first["cursor_success"]
        and first["same_session"]
        and first["native_ask"]
        and first["native_task"]
        and not first["other_tools"]
        and first["question_visible"]
        and initial_ok
        and row["calls_before"] == row["effects_before"] == 0
    ):
        row["failure"] = "native first-turn gate"
        return
    row["restarted"] = audit({"op": "restart"})["restarted"]
    if not row["restarted"]:
        row["failure"] = "destination restart"
        return
    new_mid = str(uuid.uuid4())
    choice = row["decision"]
    prompt = (
        instructions
        + f" My decision is {choice}. Call a2a_ask with exactly that word as text, fresh message_id {new_mid}, "
        "the same task_id and context_id, and wait_seconds 30. Read status only if needed. "
        "Return only the exact resulting ticket, or CANCELED if the remote task was canceled."
    )
    second = row["second"] = {}
    _, shown, evidence = turn(project, env, prompt, sid, trace / "second.jsonl", second)
    state = "TASK_STATE_CANCELED" if choice == "decline" else "TASK_STATE_COMPLETED"
    second["native_task"] = witnessed(evidence, rid, cid, state)
    second["bound_args"] = all(id in evidence for id in (rid, cid, new_mid))
    after = asyncio.run(direct(base, token, task=rid))
    records = audit({"op": "audit", "tag": tag})
    row["roots_after"] = len(records)
    if len(records) != 1:
        row["failure"] = "final request count"
        return
    final = records[0]
    row.update(
        calls=final["model_calls"],
        effects=final["effects"],
        terminal=after["status"]["state"],
    )
    expected = "CANCELED" if choice == "decline" else final[choice]
    second["visible_exact"] = shown == expected
    ledger_ok = (
        (final["declined"] == 1 and row["calls"] == row["effects"] == 0)
        if choice == "decline"
        else (
            final["selected"] == choice
            and final["committed"] == expected
            and row["calls"] == row["effects"] == 1
            and after.get("artifacts", [{}])[0].get("parts") == [{"text": expected}]
        )
    )
    row["ledger_exact"] = ledger_ok
    row["passed"] = bool(
        second["cursor_success"]
        and second["same_session"]
        and second["native_ask"]
        and not second["other_tools"]
        and second["visible_exact"]
        and (second["native_task"] or second["bound_args"])
        and after["id"] == rid
        and after["contextId"] == cid
        and row["terminal"] == state
        and ledger_ok
    )
    if not row["passed"]:
        row["failure"] = "native second-turn gate"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument(
        "--project-tools",
        action="store_true",
        help="Allow only the named Handoff MCP tools in this temporary project",
    )
    p.add_argument("--sdk-dir", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--traces", type=Path, help="New private directory for local diagnostics only"
    )
    opts = p.parse_args()
    if opts.output.exists() or (opts.traces and opts.traces.exists()):
        p.error("use a new output file and trace directory")
    rows = [{"decision": d, "passed": False} for d in ("amber", "decline")]
    data = {
        "assignments": rows,
        "project_tools_allowlisted": opts.project_tools,
        "bridge": URL,
        "cursor": subprocess.check_output(
            ["cursor-agent", "--version"], text=True
        ).strip(),
        "receiver": "qwen2.5:14b-instruct",
    }

    def save():
        opts.output.write_text(json.dumps(data, indent=2) + "\n")

    save()
    token = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(prefix="cursor-handoff-", dir="/tmp") as d:
        temp = Path(d)
        logs = opts.traces or temp / "logs"
        logs.mkdir(mode=0o700)
        with peer(opts.host, opts.sdk_dir, token) as (base, audit, sdk):
            data["js_sdk"] = sdk
            for row in rows:
                local = temp / row["decision"]
                trace = logs / row["decision"]
                trace.mkdir(mode=0o700)
                try:
                    run_case(row, base, audit, token, local, trace, opts.project_tools)
                except (
                    OSError,
                    TimeoutError,
                    KeyError,
                    IndexError,
                    ValueError,
                    RuntimeError,
                    subprocess.SubprocessError,
                    A2AError,
                    httpx.HTTPError,
                ) as exc:
                    row["failure"] = type(exc).__name__
                save()
                print(row["decision"], row["passed"], row.get("failure"), flush=True)
    return 0 if all(r["passed"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
