# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Compare two MCP bridges and direct A2A task subscription on one remote peer."""
import argparse
import asyncio
import base64
from collections import Counter
from contextlib import ExitStack, aclosing, contextmanager
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shlex
import socket
import statistics
import subprocess as sp
import sys
import tempfile
import time
import uuid

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.client.errors import A2AError
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest, SubscribeToTaskRequest
from google.protobuf.json_format import MessageToDict
from mcp import Client, StdioServerParameters
from native_effect import ROOT, SSH, next_line, stop

HERE = Path(__file__).resolve().parent
ARMS = ("poll", "auto", "sdk")
CASES = ("ready", "snapshot", "deltas", "drop", "timeout", "rejected")
OLD = "95fda484f9f85a414fa75fc36a3265bff21dd865"
WORKING = "TASK_STATE_WORKING"


def digest(source):
    return hashlib.sha256(source.read_bytes()).hexdigest()


def schedule():
    return [
        {"block": block + 1, "case": name, "arm": ARMS[(offset + pos + block) % 3]}
        for block in range(2)
        for pos, name in enumerate(CASES if block == 0 else reversed(CASES))
        for offset in range(3)
    ]


@contextmanager
def physical(host, token):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", host):
        raise ValueError("invalid SSH alias")
    with ExitStack() as cleanup:
        boot = "import base64,sys;exec(compile(base64.b64decode(sys.stdin.readline()),'stream-peer.py','exec'))"
        service = sp.Popen([*SSH, host, shlex.join(["python3", "-u", "-c", boot])],
                           stdin=sp.PIPE, stdout=sp.PIPE, text=True)
        def close():
            service.stdin.close()
            try:
                service.wait(10)
            except sp.TimeoutExpired:
                stop(service)
        cleanup.callback(close)
        service.stdin.write(base64.b64encode((HERE / "stream-peer.py").read_bytes()).decode() + "\n")

        def rpc(payload):
            service.stdin.write(json.dumps(payload) + "\n")
            service.stdin.flush()
            return json.loads(next_line(service.stdout, 12))

        info = rpc({"token": token})
        port = info.pop("port")
        tunnel = sp.Popen([*SSH, "-o", "ControlPath=none", "-o", "ExitOnForwardFailure=yes", "-N",
                           "-L", f"127.0.0.1:{port}:127.0.0.1:{port}", host])
        cleanup.callback(stop, tunnel)
        deadline = time.monotonic() + 10
        while tunnel.poll() is None and time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.3):
                    break
            except OSError:
                time.sleep(.05)
        else:
            raise RuntimeError("loopback forward unavailable")
        yield f"http://127.0.0.1:{port}", rpc, info


async def sdk_roundtrip(base, token, tag, mid, seconds):
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, trust_env=False, timeout=12) as http:
        card = await A2ACardResolver(http, base).get_agent_card()
        def client(streaming):
            return ClientFactory(ClientConfig(httpx_client=http, streaming=streaming, polling=True,
                                               accepted_output_modes=["text/plain"])).create(card)
        send, reader = client(False), client(True)
        message = Message(message_id=mid, role=Role.ROLE_USER, parts=[Part(text=tag)])
        async with aclosing(send.send_message(SendMessageRequest(message=message))) as responses:
            task = MessageToDict((await anext(responses)).task)
        if task["status"]["state"] != WORKING:
            return task
        tid, cid = task["id"], task["contextId"]
        def bound(value):
            if (value["id"], value["contextId"]) != (tid, cid):
                raise ValueError("SDK reference received another task")
            return value
        async def read():
            return bound(MessageToDict(await reader.get_task(GetTaskRequest(id=tid))))
        try:
            async with asyncio.timeout(seconds):
                for _ in range(2):
                    try:
                        async with aclosing(reader.subscribe(SubscribeToTaskRequest(id=tid))) as events:
                            async for item in events:
                                if item.HasField("task"):
                                    task = bound(MessageToDict(item.task))
                                    if task["status"]["state"] != WORKING:
                                        return task
                                elif item.HasField("status_update") and MessageToDict(item.status_update.status).get("state") != WORKING:
                                    if (item.status_update.task_id, item.status_update.context_id) != (tid, cid):
                                        raise ValueError("SDK reference received another task's update")
                                    task = await read()
                                    if task["status"]["state"] != WORKING:
                                        return task
                    except (A2AError, httpx.TransportError):
                        pass
                    task = await read()
                    if task["status"]["state"] != WORKING:
                        return task
                while task["status"]["state"] == WORKING:
                    await asyncio.sleep(.25)
                    task = await read()
        except TimeoutError:
            pass
        return task


async def run_arm(base, token, paths, row, tag, mid, seconds):
    arm = row["arm"]
    if arm == "sdk":
        start = time.perf_counter()
        try:
            return await sdk_roundtrip(base, token, tag, mid, seconds)
        finally:
            row["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 2)
    server = StdioServerParameters(command=sys.executable, args=[str(paths[arm])],
                                   env={"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token})
    async with Client(server) as host:
        row["mcp_protocol"] = host.protocol_version
        start = time.perf_counter()
        try:
            result = await host.call_tool("a2a_ask", {"text": tag, "message_id": mid, "wait_seconds": seconds})
        finally:
            row["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 2)
        if result.is_error:
            raise ValueError("MCP tool returned an error")
        content = result.structured_content if result.structured_content is not None else json.loads(result.content[0].text)
        return content["task"]


def verify(row, task, audit, mid):
    case = row["case"]
    row.update(methods=audit["methods"], server_sse_events=audit["events"],
               effect_rows=len(audit["effects"]), task_rows=len(audit["tasks"]))
    methods = Counter(row["methods"])
    row["reads"] = methods["GetTask"] + methods["SubscribeToTask"]
    row["checks"] = checks = {
        "one_send": methods["SendMessage"] == 1 and methods["SendStreamingMessage"] == 0,
        "one_task": len(audit["tasks"]) == 1,
        "advertised_stream_attempted_if_needed": case == "ready" or row["arm"] == "poll" or methods["SubscribeToTask"] > 0,
    }
    if not checks["one_task"] or task is None:
        return False
    saved = audit["tasks"][0]
    success = case not in ("timeout", "rejected")
    state = "TASK_STATE_COMPLETED" if success else ("TASK_STATE_REJECTED" if case == "rejected" else WORKING)
    checks.update(correct_ids=(task.get("id"), task.get("contextId")) == (saved["id"], saved["context"]),
                  message_id=saved["mid"] == mid, state=task.get("status", {}).get("state") == saved["state"] == state,
                  effects=audit["effects"] == ([{"task": saved["id"], "value": saved["receipt"]}] if success else []),
                  artifact=task.get("artifacts", []) == ([{"artifactId": saved["aid"], "parts": [{"text": saved["receipt"]}]}] if success else []))
    if case == "rejected":
        checks["decision"] = task.get("status", {}).get("message") == {
            "messageId": saved["aid"], "taskId": saved["id"], "contextId": saved["context"],
            "role": "ROLE_AGENT", "parts": [{"text": "Fixture declined this request."}]}
    if case == "timeout":
        checks["bounded_return"] = row["elapsed_ms"] < 5000
    return all(checks.values())


def error_label(exc):
    if isinstance(exc, ExceptionGroup):
        return ", ".join(error_label(e) for e in exc.exceptions)
    return str(exc) if isinstance(exc, ValueError) else type(exc).__name__


def summaries(rows):
    result = {}
    for case in CASES:
        result[case] = {}
        for arm in ARMS:
            cases = [r for r in rows if r["case"] == case and r["arm"] == arm]
            times = [r["elapsed_ms"] for r in cases if "elapsed_ms" in r]
            result[case][arm] = {"succeeded": sum(r.get("passed", False) for r in cases), "assigned": len(cases),
                                 "reads_by_block": [r.get("reads") for r in cases],
                                 "elapsed_ms_median": round(statistics.median(times), 2) if times else None}
    return result


async def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--candidate-dir", type=Path, default=ROOT / "adapters")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    rows = schedule()
    data = {"cases": rows, "python": platform.python_version(), "origin": platform.system(),
            "sdk": version("a2a-sdk"), "mcp": version("mcp"), "httpx": version("httpx"), "old_commit": OLD}
    def save():
        temp = args.output.with_suffix(args.output.suffix + ".partial")
        temp.write_text(json.dumps(data, indent=2) + "\n")
        os.replace(temp, args.output)
    with args.output.open("x"):
        pass
    save()
    token = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as directory:
        dest = Path(directory)
        old = dest / "poll"
        old.mkdir()
        baseline = old / "remote_mcp.py"
        baseline.write_bytes(sp.check_output(["git", "show", OLD + ":adapters/remote_mcp.py"], cwd=ROOT))
        candidate = dest / "candidate"
        candidate.mkdir()
        # Capture siblings to isolate package imports from concurrent workspace edits.
        for path in args.candidate_dir.glob("*.py"):
            (candidate / path.name).write_bytes(path.read_bytes())
        paths = {"poll": baseline, "auto": candidate / "remote_mcp.py"}
        data["sha256"] = {k: digest(v) for k, v in paths.items()}
        data["candidate_python_files"] = {v.name: digest(v) for v in sorted(candidate.glob("*.py"))}
        data["fixture_sha256"] = {k: digest(HERE / k) for k in ("stream-peer.py", "stream-observation.py", "stream-observation-plan.md")}
        try:
            if data["sha256"]["poll"] == data["sha256"]["auto"]:
                raise ValueError("candidate identical to polling baseline")
            with physical(args.host, token) as (base, rpc, info):
                data["peer"] = info
                for row in rows:
                    tag, mid = secrets.token_hex(12), str(uuid.uuid4())
                    seconds = 2 if row["case"] == "timeout" else 10
                    rpc({"op": "configure", "tag": tag, "case": row["case"]})
                    task = None
                    try:
                        async with asyncio.timeout(seconds + 20):
                            task = await run_arm(base, token, paths, row, tag, mid, seconds)
                    except Exception as exc:
                        row["error"] = error_label(exc)
                    row["passed"] = verify(row, task, rpc({"op": "audit", "tag": tag}), mid)
                    print(row["block"], row["case"], row["arm"], row["passed"], row["methods"], flush=True)
                    save()
        except Exception as exc:
            data["setup_or_observer_error"] = error_label(exc)
        finally:
            data["summary"] = summaries(rows)
            save()
    return int(not all(row.get("passed", False) for row in rows))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
