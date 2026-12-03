# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Count real client operations at a Rust A2A gateway paired with a Linux worker."""

import argparse
import asyncio
import hashlib
import http.client
import json
import secrets
import statistics
import sys
import threading
import time
import uuid
from collections import Counter
from contextlib import AsyncExitStack, aclosing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.types import SendMessageRequest
from clarification_handoff import endpoints
from google.protobuf.json_format import MessageToDict, ParseDict
from mcp import Client, StdioServerParameters

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLAN = HERE / "single_call_plan.md"
ORDER = (
    ("amber", ("blocking", "streaming", "bridge")),
    ("teal", ("streaming", "bridge", "blocking")),
    ("amber", ("bridge", "blocking", "streaming")),
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def relay(base):
    """Rewrite discovery location only; forward all business calls to the real gateway."""
    upstream = urlsplit(base)
    methods = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def forward(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            card = self.command == "GET" and self.path == "/.well-known/agent-card.json"
            if not card and not (self.command == "POST" and self.path == "/a2a"):
                return self.send_error(404)
            methods.append("card" if card else json.loads(body)["method"])
            conn = http.client.HTTPConnection(
                upstream.hostname, upstream.port, timeout=25
            )
            try:
                headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() not in ("connection", "host")
                }
                conn.request(self.command, self.path, body, headers)
                response = conn.getresponse()
                media = response.getheader("Content-Type", "application/octet-stream")
                self.send_response(response.status)
                self.send_header("Content-Type", media)
                if ext := response.getheader("A2A-Extensions"):
                    self.send_header("A2A-Extensions", ext)
                if media.startswith("text/event-stream"):
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for line in response:
                        self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    data = response.read()
                    if card and response.status == 200:
                        advertised = json.loads(data)
                        (interface,) = advertised["supportedInterfaces"]
                        assert (
                            interface["url"] == base + "/a2a"
                            and interface["protocolBinding"] == "JSONRPC"
                        )
                        interface["url"] = observable + "/a2a"
                        data = json.dumps(advertised).encode()
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                conn.close()

        do_GET = forward
        do_POST = forward

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        observable = "http://127.0.0.1:" + str(server.server_port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield observable, methods
        finally:
            server.shutdown()
            thread.join()


async def direct_call(client, text, mid, root, context):
    message = {"messageId": mid, "role": "ROLE_USER", "parts": [{"text": text}]}
    if root:
        message.update(taskId=root, contextId=context)
    req = ParseDict({"message": message}, SendMessageRequest())
    task = None
    async with aclosing(client.send_message(req)) as events:
        async for event in events:
            value = MessageToDict(event)
            if "task" in value:
                if task is not None:
                    raise ValueError(
                        "unexpected second full snapshot in this gateway workload"
                    )
                task = value["task"]
                continue
            if task is None:
                raise ValueError("delta before initial task")
            (delta,) = value.values()
            if delta["taskId"] != task["id"] or delta["contextId"] != task["contextId"]:
                raise ValueError("delta identifiers changed")
            if "statusUpdate" in value:
                task["status"] = delta["status"]
            elif (
                "artifactUpdate" in value
                and delta.get("lastChunk")
                and not delta.get("append")
            ):
                task.setdefault("artifacts", []).append(delta["artifact"])
            else:
                raise ValueError(
                    "unsupported payload for single complete text artifact fixture"
                )
    if task is None:
        raise ValueError("empty result")
    return task


async def trial(row, base, token, methods, bridge, audit):
    async with AsyncExitStack() as cleanup:
        if row["arm"] == "bridge":
            host = await cleanup.enter_async_context(
                Client(
                    StdioServerParameters(
                        command=sys.executable,
                        args=[str(bridge)],
                        env={"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token},
                    )
                )
            )
        else:
            http = await cleanup.enter_async_context(
                httpx.AsyncClient(
                    headers={"Authorization": "Bearer " + token},
                    trust_env=False,
                    timeout=20,
                )
            )
        sdk = None
        tag = secrets.token_hex(8)
        root = context = None
        for phase, text in (("question", "record-" + tag), ("answer", row["choice"])):
            offset = len(methods)
            started = time.perf_counter()
            try:
                async with asyncio.timeout(20):
                    if row["arm"] == "bridge":
                        args = {
                            "text": text,
                            "message_id": str(uuid.uuid4()),
                            "wait_seconds": 20,
                        }
                        if root:
                            args.update(task_id=root, context_id=context)
                        result = await host.call_tool("a2a_ask", args)
                        if result.is_error:
                            raise ValueError("MCP tool error")
                        data = result.structured_content or json.loads(
                            result.content[0].text
                        )
                        task = data["task"]
                    else:
                        if sdk is None:
                            card = await A2ACardResolver(http, base).get_agent_card()
                            sdk = ClientFactory(
                                ClientConfig(
                                    httpx_client=http,
                                    streaming=row["arm"] == "streaming",
                                    polling=False,
                                    accepted_output_modes=["text/plain"],
                                )
                            ).create(card)
                        task = await direct_call(
                            sdk, text, str(uuid.uuid4()), root, context
                        )
            finally:
                row[phase] = {
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    "methods": list(methods[offset:]),
                }
            if phase == "question":
                root, context = task["id"], task["contextId"]
                question = task["status"]
                row["question_exact"] = bool(
                    root
                    and context
                    and question["state"] == "TASK_STATE_INPUT_REQUIRED"
                    and question["message"]["parts"]
                    == [{"text": f"Choose amber or teal for {tag}."}]
                )
                if not row["question_exact"]:
                    return
            else:
                row["completed_on_original"] = (
                    root == task["id"]
                    and context == task["contextId"]
                    and task["status"]["state"] == "TASK_STATE_COMPLETED"
                )
                records = audit({"op": "audit", "tag": tag})
                row["application_rows"] = len(records)
                if len(records) == 1:
                    (record,) = records
                    expected = record[row["choice"]]
                    row.update(
                        ledger_root_matches=record["task"] == root,
                        choice_matches=record["selected"] == row["choice"],
                        value_matches=task.get("artifacts")
                        == [
                            {
                                "artifactId": root,
                                "name": "Reply",
                                "parts": [{"text": expected}],
                            }
                        ]
                        and expected == record["committed"],
                        model_calls=record["model_calls"],
                        durable_effects=record["effects"],
                    )
                    counts = [
                        sum(m != "card" for m in row[k]["methods"])
                        for k in ("question", "answer")
                    ]
                    row["passed"] = all(
                        (
                            row["completed_on_original"],
                            row["ledger_root_matches"],
                            row["choice_matches"],
                            row["value_matches"],
                            row["model_calls"] == row["durable_effects"] == 1,
                            row["arm"] == "bridge" or counts == [1, 1],
                        )
                    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--remote-binary")
    p.add_argument("--bridge", type=Path, default=ROOT / "adapters/remote_mcp.py")
    p.add_argument("--output", required=True, type=Path)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("supply a new output path")
    opts.bridge = opts.bridge.resolve()
    report = {
        "plan_sha256": sha(PLAN),
        "driver_sha256": sha(Path(__file__)),
        "gateway_sha256": sha(opts.binary),
        "bridge_sha256": sha(opts.bridge),
        "linux_app_sha256": sha(HERE / "clarification_worker.py"),
        "packages": {pkg: version(pkg) for pkg in ("a2a-sdk", "mcp", "httpx")},
        "rows": [],
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    token = secrets.token_hex(32)
    with (
        endpoints(opts, token) as (base, audit, linux_hash),
        relay(base) as (observable, methods),
    ):
        report["linux_binary_sha256"] = linux_hash
        save()
        for block, (choice, arms) in enumerate(ORDER, 1):
            for arm in arms:
                row = {"block": block, "choice": choice, "arm": arm, "passed": False}
                report["rows"].append(row)
                try:
                    asyncio.run(
                        trial(row, observable, token, methods, opts.bridge, audit)
                    )
                except Exception as exc:
                    row["error"] = type(exc).__name__
                save()
                print(block, arm, row["passed"], row.get("error", ""), flush=True)
    report["summary"] = {}
    for arm in ORDER[0][1]:
        rows = [r for r in report["rows"] if r["arm"] == arm]
        report["summary"][arm] = {
            "passed": sum(r["passed"] for r in rows),
            "assigned": len(rows),
        }
        for phase in ("question", "answer"):
            obs = [r[phase] for r in rows if phase in r]
            report["summary"][arm][phase] = {
                "observed": len(obs),
                "methods": dict(Counter(m for r in obs for m in r["methods"])),
                "median_ms": statistics.median([r["elapsed_ms"] for r in obs])
                if obs
                else None,
            }
    save()


if __name__ == "__main__":
    main()
