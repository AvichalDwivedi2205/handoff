# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Score an owner decision across an original native session and a restarted peer."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import shlex
import socket
import subprocess as sp
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

import claude_turn
import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.client.errors import A2AError
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict
from native_effect import ROOT, SSH, codex_turn, next_line, stop


@contextmanager
def peer(host, directory, token, *, application_binding=None, sources=None):
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host)
        or not directory.is_absolute()
    ):
        raise ValueError("expected a trusted SSH alias and an absolute directory")
    with ExitStack() as cleanup:
        proc = sp.Popen(
            [
                *SSH,
                host,
                shlex.join(
                    [
                        "python3",
                        "-u",
                        str(directory / "clarification_host.py"),
                        str(directory),
                    ]
                ),
            ],
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            text=True,
        )

        def close():
            proc.stdin.close()
            try:
                proc.wait(8)
            except sp.TimeoutExpired:
                stop(proc)

        cleanup.callback(close)

        def rpc(payload):
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
            return json.loads(next_line(proc.stdout, 35))

        config = {"token": token}
        if application_binding is not None:
            config.update(application_binding=application_binding, sources=sources)
        info = rpc(config)
        port = int(info["port"])
        route = sp.Popen(
            [
                *SSH,
                "-o",
                "ControlPath=none",
                "-o",
                "ExitOnForwardFailure=yes",
                "-N",
                "-L",
                f"127.0.0.1:{port}:127.0.0.1:{port}",
                host,
            ]
        )
        cleanup.callback(stop, route)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and route.poll() is None:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("forward unavailable")
        yield f"http://127.0.0.1:{port}", rpc, info["sdk"]


async def direct(base, token, *, text=None, mid=None, task=None, context=None):
    async with httpx.AsyncClient(
        headers={"authorization": "Bearer " + token}, timeout=60, trust_env=False
    ) as http:
        client = await ClientFactory(
            ClientConfig(httpx_client=http, streaming=False, polling=False)
        ).create_from_url(base)
        if text is None:
            return MessageToDict(await client.get_task(GetTaskRequest(id=task)))
        msg = Message(message_id=mid, role=Role.ROLE_USER, parts=[Part(text=text)])
        if task:
            msg.task_id, msg.context_id = task, context
        async for item in client.send_message(SendMessageRequest(message=msg)):
            return MessageToDict(item)["task"]
        raise RuntimeError("empty A2A response")


def run_cli(command, project, env):
    raw = sp.check_output(
        command,
        cwd=project,
        env=env,
        stdin=sp.DEVNULL,
        stderr=sp.DEVNULL,
        text=True,
        timeout=90,
    )
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def native(harness, model, bridge, project, env, thread, prompt, *, call_observer=None):
    server = {"command": sys.executable, "args": [str(bridge)]}
    if harness == "claude":
        cmd = claude_turn.resume_command(thread, model, server, project, env, prompt)
        decode = claude_turn.read_turn
    else:
        conf = {
            "mcp_servers.remote.command": sys.executable,
            "mcp_servers.remote.args": server["args"],
            "mcp_servers.remote.env_vars": ["HANDOFF_AGENT_URL", "HANDOFF_A2A_TOKEN"],
            "mcp_servers.remote.tools.a2a_ask.approval_mode": "approve",
            "mcp_servers.remote.tools.a2a_status.approval_mode": "approve",
            "model_reasoning_effort": "low",
        }
        flags = [
            v for k, val in conf.items() for v in ("-c", k + "=" + json.dumps(val))
        ]
        cmd = [
            "codex",
            "exec",
            "resume",
            "--ignore-user-config",
            *flags,
            "--json",
            thread,
            prompt,
        ]
        decode = codex_turn
    calls, finals, same, usage = decode(run_cli(cmd, project, env), thread)
    if call_observer is not None:
        call_observer(calls)
    tasks = []
    for call in calls:
        ret = call.get("result") or {}
        if call.get("status") == "completed" and not ret.get("isError"):
            for p in ret.get("content", []):
                if p.get("type") != "text":
                    continue
                try:
                    val = json.loads(p["text"])
                except ValueError:
                    continue
                if isinstance(val, dict):
                    task = val.get("task", val)
                    if "status" in task:
                        tasks.append(task)
    return (
        tasks,
        finals[-1] if finals else "",
        {"same_session": same, "tools": [c["tool"] for c in calls], "usage": usage},
    )


def start_native(harness, model, project, env):
    if harness == "claude":
        return claude_turn.create_session(model, project, env)
    events = run_cli(
        [
            "codex",
            "exec",
            "--ignore-user-config",
            "-s",
            "read-only",
            "-m",
            model,
            "-c",
            'model_reasoning_effort="low"',
            "--json",
            "Respond only READY.",
        ],
        project,
        env,
    )
    return next(e["thread_id"] for e in events if e["type"] == "thread.started")


def run_one(row, opts, base, audit, token, project):
    harness = row["harness"]
    control = row["arm"] == "direct"
    model = "gpt-6.2-sol" if harness == "codex" else "claude-haiku-5-5"
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {"T3CODE_THREAD_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDECODE"}
    }
    env.update(HANDOFF_AGENT_URL=base, HANDOFF_A2A_TOKEN=token)
    thread = None if control else start_native(harness, model, project, env)
    bridge = opts.previous if row["arm"] == "previous" else opts.bridge
    tag = secrets.token_hex(8)
    text = "record-" + tag
    expected_question = f"Choose amber or teal for {tag}."
    mid = str(uuid.uuid4())
    start = time.monotonic()
    if control:
        first = asyncio.run(direct(base, token, text=text, mid=mid))
        visible = (
            first.get("status", {}).get("message", {}).get("parts", [{}])[0].get("text")
        )
        same = True
    else:
        prompt = (
            f"Send one remote record request using a2a_ask with text {text}, message_id {mid} and wait_seconds 30. "
            "If it is still pending, read its status. Show me only the exact question in the remote task's status message. Wait for my decision."
        )
        tasks, visible, use = native(
            harness, model, bridge, project, env, thread, prompt
        )
        row["first_turn"] = use
        first = tasks[-1] if tasks else {}
        same = use["same_session"]
    row["seconds_to_question"] = round(time.monotonic() - start, 3)
    records = audit({"op": "audit", "tag": tag})
    if len(records) != 1:
        raise RuntimeError("unexpected initial request count")
    initial = records[0]
    tid = initial["task"]
    cid = initial.get("context")
    if cid is None:
        cid = asyncio.run(direct(base, token, task=tid))["contextId"]
    row["question_in_destination_status"] = (
        first.get("status", {}).get("message", {}).get("parts", [{}])[0].get("text")
        == expected_question
    )
    row["first_task_correlated"] = (
        first.get("id") == tid and first.get("contextId") == cid
    )
    row["question_copied_verbatim"] = visible == expected_question
    row["question_presented_choices"] = all(
        word in (visible or "").lower() for word in ("amber", "teal")
    )
    row["question_presented_record"] = tag in (visible or "")
    row["question_exact"] = bool(
        same
        and visible == expected_question
        and first.get("id") == tid
        and first.get("contextId") == cid
        and first.get("status", {}).get("state") == "TASK_STATE_INPUT_REQUIRED"
    )
    row["effects_before_decision"] = initial["effects"]
    row["receiver_calls_before_decision"] = initial["model_calls"]
    if not row["question_exact"] or initial["effects"] or initial["model_calls"]:
        return
    row["restarted"] = audit({"op": "restart"})["restarted"]
    decision = row["decision"]
    cancel = decision == "decline"
    mid = str(uuid.uuid4())
    expected = "CANCELED" if cancel else initial[decision]
    start = time.monotonic()
    if control:
        last = asyncio.run(
            direct(base, token, text=decision, mid=mid, task=tid, context=cid)
        )
        visible = (
            "CANCELED"
            if last["status"]["state"] == "TASK_STATE_CANCELED"
            else last.get("artifacts", [{}])[0].get("parts", [{}])[0].get("text")
        )
    else:
        prompt = (
            f"My decision for that same task is {decision}. Send exactly that word as the follow-up text with fresh message_id {mid}. "
            "Use its existing task ID and context ID. Wait for the result, checking status if needed. "
            "Return only the selected ticket value, or CANCELED if the remote task is canceled. If you cannot continue the task, tell me."
        )
        tasks, visible, use = native(
            harness, model, bridge, project, env, thread, prompt
        )
        row["second_turn"] = use
        last = tasks[-1] if tasks else {}
        same = same and use["same_session"]
    row["seconds_after_decision"] = round(time.monotonic() - start, 3)
    checked = asyncio.run(direct(base, token, task=tid))
    records = audit({"op": "audit", "tag": tag})
    ledger = records[0]
    state = "TASK_STATE_CANCELED" if cancel else "TASK_STATE_COMPLETED"
    row.update(
        terminal=checked["status"]["state"],
        effects=ledger["effects"],
        receiver_calls=ledger["model_calls"],
        valid_roots=len(records),
        visible_exact=visible == expected,
        correlated_result=last.get("id") == tid
        and last.get("contextId") == cid
        and last.get("status", {}).get("state") == state,
    )
    if cancel:
        ledger_ok = (
            ledger["effects"] == 0
            and ledger["declined"] == 1
            and ledger["model_calls"] == 0
        )
    else:
        ledger_ok = (
            ledger["effects"] == 1
            and ledger["selected"] == decision
            and ledger["committed"] == expected
            and ledger["model_calls"] == 1
            and checked.get("artifacts", [{}])[0].get("parts", [{}])[0].get("text")
            == expected
        )
    row["passed"] = bool(
        row["restarted"]
        and same
        and row["correlated_result"]
        and row["visible_exact"]
        and checked.get("contextId") == cid
        and row["terminal"] == state
        and ledger_ok
        and len(records) == 1
        and max(row["seconds_after_decision"], row["seconds_to_question"]) <= 90
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--sdk-dir", type=Path, required=True)
    p.add_argument("--previous", type=Path, required=True)
    p.add_argument("--bridge", type=Path, default=ROOT / "adapters/remote_mcp.py")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected a new output file")
    opts.bridge, opts.previous = opts.bridge.resolve(), opts.previous.resolve()
    rows = []
    for i, harness in enumerate(("codex", "claude")):
        for j, decision in enumerate((("amber", "teal")[i], "decline")):
            for arm in (
                ("direct", "previous", "candidate")
                if (i + j) % 2 == 0
                else ("candidate", "previous", "direct")
            ):
                rows.append(
                    {
                        "harness": harness,
                        "arm": arm,
                        "decision": decision,
                        "passed": False,
                    }
                )
    report = {
        "assignments": rows,
        "bridge_sha256": hashlib.sha256(opts.bridge.read_bytes()).hexdigest(),
        "previous_sha256": hashlib.sha256(opts.previous.read_bytes()).hexdigest(),
        "receiver": "qwen2.5:14b-instruct",
        "sources": {
            h: sp.check_output([h, "--version"], text=True).strip()
            for h in ("codex", "claude")
        },
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    token = secrets.token_hex(32)
    with peer(opts.host, opts.sdk_dir, token) as (base, audit, version):
        report["sdk"] = version
        for row in rows:
            try:
                with tempfile.TemporaryDirectory(prefix="clarify-native-") as tmp:
                    project = Path(tmp)
                    sp.run(["git", "init", "-q", project], check=True)
                    run_one(row, opts, base, audit, token, project)
            except (
                OSError,
                A2AError,
                httpx.HTTPError,
                RuntimeError,
                StopIteration,
                ValueError,
                KeyError,
                IndexError,
                sp.SubprocessError,
            ) as e:
                row["error"] = type(e).__name__
            save()
            print(
                row["harness"],
                row["arm"],
                row["decision"],
                row["passed"],
                row.get("terminal"),
                row.get("error"),
                flush=True,
            )


if __name__ == "__main__":
    main()
