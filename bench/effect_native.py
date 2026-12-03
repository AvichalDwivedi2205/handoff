"""Observe a resumed native Codex turn across a remote worker death."""

import argparse
import hashlib
import json
import os
import secrets
import subprocess as sp
import tempfile
import time
import uuid
from pathlib import Path

from effect_crash import ROOT, paired_devices


def cli_output(argv, project, env):
    raw = sp.check_output(argv, cwd=project, env=env, text=True, timeout=120)
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def trial(row, project, env, thread, binary, profile, there):
    rid = str(uuid.uuid4())
    goal = "ticket-" + secrets.token_hex(12)
    job = {"id": rid, "goal": goal, "arm": row["arm"], "fault": "after_commit"}
    cfg = {
        "mcp_servers.handoff.command": str(binary),
        "mcp_servers.handoff.args": ["--home", str(profile), "mcp", "--thread", thread],
        "mcp_servers.handoff.enabled_tools": ["handoff_ask"],
        "mcp_servers.handoff.tools.handoff_ask.approval_mode": "approve",
        "model_reasoning_effort": "low",
    }
    flags = [
        v for key, value in cfg.items() for v in ("-c", key + "=" + json.dumps(value))
    ]
    params = {"peer": "peer", "id": rid, "goal": goal, "wait_seconds": 45}
    prompt = (
        "Call handoff_ask exactly once with "
        + json.dumps(params)
        + ". Return only the ticket ID from the peer's answer. Do not use other tools."
    )
    start = time.monotonic()
    with sp.Popen(
        [
            "codex",
            "exec",
            "resume",
            "--ignore-user-config",
            *flags,
            "--json",
            thread,
            prompt,
        ],
        cwd=project,
        env=env,
        text=True,
        stdout=sp.PIPE,
        stderr=sp.DEVNULL,
    ) as proc:
        try:
            there("await_request", job)
            [row["exit_before_completion"]] = there("initial", [job])
            [before] = there("audit", [job])
            row["rows_before_restart"] = len(before)
            there("restart", [job])
            [after] = there("audit", [job])
            row["committed_rows"] = len(after)
            stdout, _ = proc.communicate(
                timeout=max(0.01, 120 - (time.monotonic() - start))
            )
            row["seconds_to_native_final"] = round(time.monotonic() - start, 3)
            events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
            items = [e["item"] for e in events if e["type"] == "item.completed"]
            calls = [i for i in items if i["type"] == "mcp_tool_call"]
            finals = [i["text"].strip() for i in items if i["type"] == "agent_message"]
            row["mcp_calls"] = len(calls)
            row["same_thread"] = any(
                e["type"] == "thread.started" and e["thread_id"] == thread
                for e in events
            )
            row["turn_usage"] = [
                e["usage"]
                for e in events
                if e["type"] == "turn.completed" and "usage" in e
            ]
            ticket = before[0] if len(before) == 1 else None
            reply = {}
            if (
                len(calls) == 1
                and calls[0].get("tool") == "handoff_ask"
                and calls[0].get("status") == "completed"
            ):
                for part in (calls[0].get("result") or {}).get("content", []):
                    if part.get("type") == "text":
                        status = json.loads(part["text"]).get("status") or {}
                        if status.get("wait_outcome") == "reply":
                            reply = status.get("result_at_origin_connector") or {}
            row["correlated_tool_answer"] = reply.get("request") == rid
            row["tool_returned_original"] = bool(
                ticket
                and row["correlated_tool_answer"]
                and reply.get("answer") == ticket
            )
            row["native_final_is_original"] = bool(
                ticket and finals and finals[-1] == ticket
            )
            row["passed"] = (
                proc.returncode == 0
                and row["same_thread"]
                and row["native_final_is_original"]
                and row["tool_returned_original"]
                and len(after) == 1
                and after == before
                and row["seconds_to_native_final"] <= 120
            )
            row["observed"] = True
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    parser.add_argument("--remote-binary")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="gpt-6.2-sol")
    opts = parser.parse_args()
    binary = opts.binary.resolve()
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"T3CODE_THREAD_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"}
    }
    arms = ["adapter", "native", "retry_only"]
    rows = [
        {"block": b + 1, "arm": arms[(b + i) % 3], "passed": False, "observed": False}
        for b in range(3)
        for i in range(3)
    ]
    report = {
        "codex": sp.check_output(["codex", "--version"], text=True).strip(),
        "model": opts.model,
        "local_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "assignments": rows,
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    for block in range(3):
        batch = rows[3 * block : 3 * block + 3]
        try:
            with tempfile.TemporaryDirectory(prefix="he-origin-") as tmp:
                project = Path(tmp)
                sp.run(["git", "init", "-q", project], check=True)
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
                origin = {"host": "codex", "project": str(project), "thread": thread}
                with paired_devices(opts.host, binary, opts.remote_binary, origin) as (
                    _,
                    there,
                    local,
                    rbhash,
                ):
                    report["linux_sha256"] = rbhash
                    for row in batch:
                        try:
                            trial(
                                row,
                                project,
                                env,
                                thread,
                                binary,
                                local / "profile",
                                there,
                            )
                        except (
                            OSError,
                            ValueError,
                            KeyError,
                            TimeoutError,
                            sp.SubprocessError,
                        ) as error:
                            row["error"] = type(error).__name__
                        save()
                        print(
                            f"block {block + 1}, {row['arm']}, pass={row['passed']}",
                            flush=True,
                        )
        except (
            OSError,
            ValueError,
            KeyError,
            StopIteration,
            RuntimeError,
            sp.SubprocessError,
        ) as error:
            for row in batch:
                if not row["observed"] and "error" not in row:
                    row["setup_error"] = type(error).__name__
            save()


if __name__ == "__main__":
    main()
