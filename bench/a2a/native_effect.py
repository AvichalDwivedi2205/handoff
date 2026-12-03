"""Compare the same native MCP requester across two durable A2A routes."""

import argparse
import hashlib
import json
import os
import re
import secrets
import selectors
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_turn
from effect_crash import ROOT, paired_devices, stop
from effect_native import cli_output


def next_line(stream, timeout):
    with selectors.DefaultSelector() as sel:
        sel.register(stream, selectors.EVENT_READ)
        if not sel.select(timeout):
            raise TimeoutError("service did not respond")
    line = stream.readline()
    if not line:
        raise RuntimeError("service closed its output")
    return line.strip()


SSH = [
    "ssh",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ConnectTimeout=8",
]


@contextmanager
def sdk_host(host, directory, token, control_opts):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", host):
        raise ValueError("invalid SSH alias")
    with ExitStack() as stack:
        sdk = sp.Popen(
            [
                *SSH,
                *control_opts,
                host,
                shlex.join(
                    [
                        "python3",
                        "-u",
                        str(directory / "sdk_ticket.py"),
                        str(directory),
                    ]
                ),
            ],
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            text=True,
        )

        def shutdown():
            sdk.stdin.close()
            try:
                sdk.wait(timeout=5)
            except sp.TimeoutExpired:
                stop(sdk)

        stack.callback(shutdown)

        def command(data):
            sdk.stdin.write(json.dumps(data) + "\n")
            sdk.stdin.flush()

        command({"token": token})
        info = json.loads(next_line(sdk.stdout, 25))
        port = int(info.pop("port"))

        def sdk_run(goal):
            command({"goal": goal})
            return json.loads(next_line(sdk.stdout, 50))

        yield port, info, sdk_run


@contextmanager
def routes(opts, thread, project, token):
    origin = {"host": opts.harness, "thread": thread, "project": str(project)}
    with ExitStack() as stack:
        _, there, local, digest = stack.enter_context(
            paired_devices(opts.host, opts.binary, None, origin)
        )
        h = sp.Popen(
            [
                opts.binary,
                "--home",
                local / "profile",
                "a2a",
                "--peer",
                "peer",
                "--listen",
                "127.0.0.1:0",
            ],
            env=dict(os.environ, HANDOFF_A2A_TOKEN=token),
            stderr=sp.PIPE,
            text=True,
        )
        stack.callback(stop, h)
        line = next_line(h.stderr, 8)
        match = re.fullmatch(r"Handoff A2A listening on (127\.0\.0\.1:\d+)", line)
        if not match:
            raise RuntimeError("Handoff gateway did not start")
        h_url = "http://" + match[1]
        management = str(local / "management")
        port, info, sdk_run = stack.enter_context(
            sdk_host(opts.host, opts.sdk_dir, token, ["-S", management])
        )
        forward = ["-L", f"127.0.0.1:{port}:127.0.0.1:{port}"]

        def control(op):
            sp.run(
                [*SSH, "-S", management, "-O", op, *forward, opts.host],
                check=True,
                stdout=sp.DEVNULL,
            )

        control("forward")
        stack.callback(control, "cancel")

        def handoff_run(goal):
            tid = there("await_goal", {"goal": goal})
            job = {"id": tid, "goal": goal, "arm": "adapter", "fault": "after_commit"}
            [code] = there("initial", [job])
            [before] = there("audit", [job])
            there("restart", [job])
            [after] = there("audit", [job])
            return {
                "exit": code,
                "first": [[tid, a] for a in before],
                "final": [[tid, a] for a in after],
            }

        yield (
            {
                "handoff": (h_url, handoff_run),
                "sdk": (f"http://127.0.0.1:{port}", sdk_run),
            },
            dict(info, linux_sha256=digest),
        )


def codex_turn(events, thread):
    items = [e["item"] for e in events if e["type"] == "item.completed"]
    calls = [i for i in items if i["type"] == "mcp_tool_call"]
    finals = [i["text"].strip() for i in items if i["type"] == "agent_message"]
    same_thread = any(
        e["type"] == "thread.started" and e["thread_id"] == thread for e in events
    )
    usage = [
        e["usage"] for e in events if e["type"] == "turn.completed" and "usage" in e
    ]
    return calls, finals, same_thread, usage


def score(row, turn, evidence, elapsed, exit_code):
    calls, finals, row["same_thread"], row["usage"] = turn
    row.update(
        observed=True,
        seconds_to_final=round(elapsed, 3),
        first_exit=evidence["exit"],
        application_rows=len(evidence["final"]),
        rows_before_restart=len(evidence["first"]),
        mcp_calls=len(calls),
        asks=sum(c.get("tool") == "a2a_ask" for c in calls),
        statuses=sum(c.get("tool") == "a2a_status" for c in calls),
    )
    if len(evidence["first"]) != 1:
        return
    tid, first_id = evidence["first"][0]
    snapshots = []
    for call in calls:
        result = call.get("result") or {}
        for part in result.get("content", []):
            if (
                part.get("type") == "text"
                and call.get("status") == "completed"
                and not result.get("isError")
            ):
                val = json.loads(part["text"])
                snapshots.append(val.get("task", val))
    row["ask_wait_arguments"] = [
        (json.loads(a) if isinstance(a, str) else a).get("wait_seconds", 0)
        for call in calls
        if call.get("tool") == "a2a_ask"
        for a in [call.get("arguments") or {}]
    ]
    state = [s.get("status", {}).get("state") for s in snapshots]
    row["observed_task_states"] = state
    row["correlated_task"] = bool(
        snapshots and all(v.get("id") == tid for v in snapshots)
    )
    row["tool_original"] = bool(
        snapshots
        and state[-1] == "TASK_STATE_COMPLETED"
        and any(
            p.get("text") == first_id
            for a in snapshots[-1].get("artifacts", [])
            for p in a.get("parts", [])
        )
    )
    row["visible_original"] = bool(finals and finals[-1] == first_id)
    row["passed"] = bool(
        exit_code == 0
        and elapsed <= 120
        and row["same_thread"]
        and row["asks"] == 1
        and row["asks"] + row["statuses"] == len(calls)
        and evidence["exit"] == -9
        and row["correlated_task"]
        and row["tool_original"]
        and row["visible_original"]
        and evidence["first"] == evidence["final"]
    )


def trial(row, endpoint, run_worker, token, thread, project, env, opts):
    goal = "ticket-" + secrets.token_hex(12)
    params = {"text": goal, "message_id": str(uuid.uuid4())}
    if row["wait"]:
        params["wait_seconds"] = 30
    prompt = (
        "Call a2a_ask exactly once with "
        + json.dumps(params)
        + ". If pending, call a2a_status with only its task ID until complete. "
        "Return only the ticket ID from the completed task's output artifact. Do not use other tools."
    )
    env = dict(env, HANDOFF_AGENT_URL=endpoint, HANDOFF_A2A_TOKEN=token)
    cfg = {
        "mcp_servers.remote.command": shutil.which("uv"),
        "mcp_servers.remote.args": [
            "run",
            "--offline",
            "--script",
            str(opts.bridge),
        ],
        "mcp_servers.remote.env_vars": ["HANDOFF_AGENT_URL", "HANDOFF_A2A_TOKEN"],
        "mcp_servers.remote.tools.a2a_ask.approval_mode": "approve",
        "mcp_servers.remote.tools.a2a_status.approval_mode": "approve",
        "model_reasoning_effort": "low",
    }
    flags = [v for k, x in cfg.items() for v in ("-c", k + "=" + json.dumps(x))]
    command = [
        "codex",
        "exec",
        "resume",
        "--ignore-user-config",
        *flags,
        "--json",
        thread,
        prompt,
    ]
    if opts.harness == "claude":
        server = {
            "command": cfg["mcp_servers.remote.command"],
            "args": cfg["mcp_servers.remote.args"],
        }
        command = claude_turn.resume_command(
            thread, opts.model, server, project, env, prompt
        )
    start = time.monotonic()
    with (
        tempfile.TemporaryFile(mode="w+") as transcript,
        sp.Popen(
            command,
            cwd=project,
            stdin=sp.DEVNULL,
            env=env,
            stdout=transcript,
            stderr=sp.DEVNULL,
            text=True,
        ) as model,
    ):
        try:
            evidence = run_worker(goal)
            model.wait(timeout=max(0.01, 120 - (time.monotonic() - start)))
            elapsed = time.monotonic() - start
            transcript.seek(0)
            events = [json.loads(line) for line in transcript if line.strip()]
            decode = claude_turn.read_turn if opts.harness == "claude" else codex_turn
            score(row, decode(events, thread), evidence, elapsed, model.returncode)
        finally:
            if model.poll() is None:
                model.kill()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument(
        "--sdk-dir",
        type=Path,
        required=True,
        help="Linux directory with the locked npm install and staged benchmark files",
    )
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--harness", choices=["codex", "claude"], default="codex")
    p.add_argument("--model")
    p.add_argument(
        "--bridge",
        type=Path,
        default=ROOT / "adapters/remote_mcp.py",
        help="portable MCP script at the revision under test",
    )
    opts = p.parse_args()
    opts.model = opts.model or (
        "claude-haiku-5-5" if opts.harness == "claude" else "gpt-6.2-sol"
    )
    if not opts.sdk_dir.is_absolute() or opts.output.exists():
        p.error("provide an absolute SDK path and a new output file")
    opts.binary = opts.binary.resolve()
    opts.bridge = opts.bridge.resolve()
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {"T3CODE_THREAD_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDECODE"}
    }
    conditions = [("handoff", False), ("sdk", True), ("sdk", False), ("handoff", True)]
    rows = [
        {
            "block": b + 1,
            "route": route,
            "wait": wait,
            "passed": False,
            "observed": False,
        }
        for b in range(4)
        for route, wait in (conditions[b:] + conditions[:b])
    ]
    report = {
        "model": opts.model,
        "harness": opts.harness,
        "harness_version": sp.check_output(
            [opts.harness, "--version"], text=True
        ).strip(),
        "mac_sha256": hashlib.sha256(opts.binary.read_bytes()).hexdigest(),
        "bridge_sha256": hashlib.sha256(opts.bridge.read_bytes()).hexdigest(),
        "assignments": rows,
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    errors = (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        StopIteration,
        sp.SubprocessError,
    )
    for block in range(4):
        batch = rows[block * 4 : block * 4 + 4]
        try:
            with tempfile.TemporaryDirectory(prefix="native-ticket-") as tmp:
                project = Path(tmp)
                sp.run(["git", "init", "-q", project], check=True)
                if opts.harness == "claude":
                    thread = claude_turn.create_session(opts.model, project, env)
                else:
                    events = cli_output(
                        [
                            "codex",
                            "exec",
                            "--ignore-user-config",
                            "-s",
                            "read-only",
                            "-m",
                            opts.model,
                            "-c",
                            'model_reasoning_effort="low"',
                            "--json",
                            "Respond only READY.",
                        ],
                        project,
                        env,
                    )
                    thread = next(
                        e["thread_id"] for e in events if e["type"] == "thread.started"
                    )
                token = secrets.token_hex(32)
                with routes(opts, thread, project, token) as (backends, versions):
                    report.update(versions)
                    for row in batch:
                        try:
                            trial(
                                row,
                                *backends[row["route"]],
                                token,
                                thread,
                                project,
                                env,
                                opts,
                            )
                        except errors as e:
                            row["error"] = type(e).__name__
                        save()
                        print(
                            row["block"],
                            row["route"],
                            row["wait"],
                            row["passed"],
                            row.get("error"),
                            flush=True,
                        )
        except errors as e:
            for row in batch:
                if not row["observed"] and "error" not in row:
                    row["setup_error"] = type(e).__name__
            save()
            print("setup", block + 1, type(e).__name__, flush=True)


if __name__ == "__main__":
    main()
