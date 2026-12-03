# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Cut a real SSH data connection after task acceptance, leaving the Linux SDK up."""

import argparse
import asyncio
import hashlib
import json
import secrets
import socket
import subprocess as sp
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from native_effect import ROOT, SSH, sdk_host, stop


async def open_link(host, port, stack):
    address = f"127.0.0.1:{port}"
    proc = await asyncio.to_thread(
        sp.Popen,
        [
            *SSH,
            "-o",
            "ControlPath=none",
            "-o",
            "ExitOnForwardFailure=yes",
            "-N",
            "-L",
            address + ":" + address,
            host,
        ],
    )
    stack.callback(stop, proc)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return proc
        except OSError:
            await asyncio.sleep(0.025)
    raise RuntimeError("SSH data forward unavailable")


async def trial(row, opts, port, token, worker):
    split = row["mode"] == "saved_id"
    path = opts.previous if row["mode"] == "previous_wait" else opts.candidate
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
        root = Path(tmp)
        link = await open_link(opts.host, port, cleanup)
        cfg = StdioServerParameters(
            command=sys.executable,
            args=[
                str(Path(__file__).with_name("observed_bridge.py")),
                str(path),
                str(root),
            ],
            env={
                "HANDOFF_AGENT_URL": f"http://127.0.0.1:{port}",
                "HANDOFF_A2A_TOKEN": token,
            },
        )
        async with stdio_client(cfg) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            goal = "ticket-" + secrets.token_hex(12)
            args = {"message_id": str(uuid.uuid4()), "text": goal}
            start = time.monotonic()
            async with asyncio.timeout(30):
                if split:
                    reply = await client.call_tool("a2a_ask", args)
                    task = json.loads(reply.content[0].text)["task"]
                    assert task["status"]["state"] == "TASK_STATE_SUBMITTED"
                    (root / "accepted").write_text(task["id"])
                    call = None
                else:
                    call = asyncio.create_task(
                        client.call_tool("a2a_ask", dict(args, wait_seconds=12))
                    )
                    while not (root / "accepted").exists():
                        if call.done():
                            raise RuntimeError(
                                "request ended before the acceptance observer"
                            )
                        await asyncio.sleep(0.01)
                try:
                    tid = (root / "accepted").read_text()
                    stop(link)
                    with socket.socket() as probe:
                        if probe.connect_ex(("127.0.0.1", port)) == 0:
                            raise RuntimeError("forward still connected")
                    down = time.monotonic()
                    (root / "continue").touch()
                    evidence = await asyncio.to_thread(worker, goal)
                    await asyncio.sleep(max(0, 3 - (time.monotonic() - down)))
                    await open_link(opts.host, port, cleanup)
                    row["down_seconds"] = round(time.monotonic() - down, 3)
                    if split:
                        reply = await client.call_tool(
                            "a2a_status", {"task_id": (root / "accepted").read_text()}
                        )
                    else:
                        reply = await call
                    row["seconds_to_check"] = round(time.monotonic() - start, 3)
                    row["mcp_calls"] = 2 if split else 1
                    row["mcp_error"] = reply.is_error
                    row["first_exit"] = evidence["exit"]
                    row["committed_rows"] = len(evidence["final"])
                    row["first_rows"] = len(evidence["first"])
                    row["http"] = [
                        json.loads(line)
                        for line in (root / "http.jsonl").read_text().splitlines()
                    ]
                    row["original"] = False
                    if not reply.is_error:
                        value = json.loads(reply.content[0].text)
                        task = value.get("task", value)
                        if (
                            task.get("status", {}).get("state")
                            == "TASK_STATE_COMPLETED"
                        ):
                            answer = task["artifacts"][0]["parts"][0]["text"]
                            row["original"] = task["id"] == tid and evidence[
                                "first"
                            ] == evidence["final"] == [[tid, answer]]
                    row["passed"] = bool(
                        row["original"]
                        and evidence["exit"] == -9
                        and row["seconds_to_check"] <= 30
                        and sum(method == "SendMessage" for method, _ in row["http"])
                        == 1
                    )
                    row["observed"] = True
                finally:
                    if call is not None and not call.done():
                        call.cancel()
                        await asyncio.gather(call, return_exceptions=True)


async def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--sdk-dir", type=Path, required=True)
    p.add_argument("--previous", type=Path, required=True)
    p.add_argument("--candidate", type=Path, default=ROOT / "adapters/remote_mcp.py")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists() or not opts.sdk_dir.is_absolute():
        p.error("expected unused report path and absolute SDK directory")
    modes = ["previous_wait", "candidate_wait", "saved_id"]
    rows = [
        {"block": b + 1, "mode": mode, "passed": False, "observed": False}
        for b in range(6)
        for mode in [modes[(i + b) % 3] for i in range(3)]
    ]
    report = {
        "previous_sha256": hashlib.sha256(opts.previous.read_bytes()).hexdigest(),
        "candidate_sha256": hashlib.sha256(opts.candidate.read_bytes()).hexdigest(),
        "assignments": rows,
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    for block in range(6):
        token = secrets.token_hex(32)
        batch = rows[3 * block : 3 * block + 3]
        try:
            with sdk_host(
                opts.host, opts.sdk_dir, token, ["-o", "ControlPath=none"]
            ) as (port, info, worker):
                report.update(info)
                for row in batch:
                    try:
                        await trial(row, opts, port, token, worker)
                    except (
                        ExceptionGroup,
                        AssertionError,
                        OSError,
                        RuntimeError,
                        ValueError,
                        KeyError,
                        sp.SubprocessError,
                    ) as error:
                        row["error"] = type(error).__name__
                    save()
                    print(
                        row["block"],
                        row["mode"],
                        row["passed"],
                        row.get("error"),
                        flush=True,
                    )
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            for row in batch:
                if not row["observed"] and "error" not in row:
                    row["setup_error"] = type(error).__name__
            save()


if __name__ == "__main__":
    asyncio.run(main())
