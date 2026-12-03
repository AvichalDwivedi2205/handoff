# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Exercise both A2A HTTP bindings against a separately implemented SSE peer."""

import asyncio
import json
import os
import socket
import sys
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from a2a.utils.errors import TaskNotFoundError
from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adapters"))
from remote_mcp import a2a_ask, a2a_status, remote

TASK = "original"
CONTEXT = "shared"


def snapshot(state, **more):
    return {
        "id": TASK,
        "contextId": CONTEXT,
        "status": {"state": "TASK_STATE_" + state},
        **more,
    }


@contextmanager
def peer(binding, scenario):
    calls = []
    close = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def emit(self, data):
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path.startswith("/.well-known/"):
                self.emit(
                    {
                        "name": "wire",
                        "version": "1",
                        "description": "fixture",
                        "supportedInterfaces": [
                            {
                                "url": base,
                                "protocolVersion": "1.0",
                                "protocolBinding": binding,
                            }
                        ],
                        "capabilities": {"streaming": scenario != "polling"},
                        "defaultInputModes": ["text/plain"],
                        "defaultOutputModes": ["text/plain"],
                        "skills": [],
                    }
                )
            else:
                self.serve_operation("GetTask", {"id": self.path.split("/")[-1]}, None)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = json.loads(raw) if raw else {}
            if binding == "JSONRPC":
                self.serve_operation(body["method"], body["params"], body["id"])
            elif self.path == "/message:send":
                self.serve_operation("SendMessage", body, None)
            elif self.path == f"/tasks/{TASK}:subscribe":
                self.serve_operation("SubscribeToTask", {"id": TASK}, None)
            else:
                self.send_error(404)

        def serve_operation(self, method, args, rpcid):
            calls.append((method, args, self.headers.get("authorization")))

            def wrap(payload):
                return (
                    {"jsonrpc": "2.0", "id": rpcid, "result": payload}
                    if rpcid is not None
                    else payload
                )

            def error(code):
                self.emit(
                    {
                        "jsonrpc": "2.0",
                        "id": rpcid,
                        "error": {"code": code, "message": "fixture"},
                    }
                )

            if method == "SendMessage":
                self.emit(wrap({"task": snapshot("SUBMITTED")}))
                return
            output = [
                {"artifactId": "result", "parts": [{"text": "complete artifact"}]}
            ]
            if method == "GetTask":
                gets = sum(c[0] == "GetTask" for c in calls)
                pending = (
                    len(calls) == 1
                    or scenario in ("always_pending", "new_turn")
                    or (
                        scenario in ("drop_resume", "unsupported_pending") and gets == 1
                    )
                    or (scenario == "two_drops" and gets <= 2)
                )
                self.emit(
                    wrap(
                        snapshot("WORKING")
                        if pending
                        else snapshot("COMPLETED", artifacts=output)
                    )
                )
                return
            if scenario in ("already_terminal", "unsupported_pending"):
                error(-32004)
                return
            if scenario == "denied":
                error(-32001)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def event(payload):
                self.wfile.write(
                    b"data: " + json.dumps(wrap(payload)).encode() + b"\n\n"
                )
                self.wfile.flush()

            event({"task": snapshot("WORKING")})
            ids = {"taskId": TASK, "contextId": CONTEXT}
            if scenario in ("silent", "always_pending"):
                close.wait(3)
            elif scenario in ("eof", "two_drops"):
                return
            elif scenario == "drop_resume":
                if sum(c[0] == "SubscribeToTask" for c in calls) == 2:
                    event({"task": snapshot("COMPLETED", artifacts=output)})
            elif scenario == "new_turn":
                event(
                    {
                        "statusUpdate": {
                            **ids,
                            "status": {"state": "TASK_STATE_INPUT_REQUIRED"},
                        }
                    }
                )
            elif scenario == "disconnect":
                self.connection.shutdown(socket.SHUT_RDWR)
            elif scenario == "full_snapshot":
                event({"task": snapshot("INPUT_REQUIRED")})
            elif scenario == "wrong_context":
                event(
                    {
                        "statusUpdate": {
                            **ids,
                            "contextId": "other",
                            "status": {"state": "TASK_STATE_COMPLETED"},
                        }
                    }
                )
            elif scenario == "wrong_artifact_task":
                event(
                    {
                        "artifactUpdate": {
                            **ids,
                            "taskId": "other",
                            "artifact": output[0],
                        }
                    }
                )
            else:
                event(
                    {
                        "artifactUpdate": {
                            **ids,
                            "artifact": {
                                "artifactId": "result",
                                "parts": [{"text": "partial"}],
                            },
                        }
                    }
                )
                event(
                    {
                        "statusUpdate": {
                            **ids,
                            "status": {"state": "TASK_STATE_COMPLETED"},
                        }
                    }
                )

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as host:
        base = f"http://127.0.0.1:{host.server_port}"
        thread = threading.Thread(
            target=host.serve_forever, kwargs={"poll_interval": 0.02}
        )
        thread.start()
        try:
            yield base, calls
        finally:
            close.set()
            host.shutdown()
            thread.join()


class SubscriptionTest(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, scenario, binding="JSONRPC", *, seconds=2, status=False):
        with (
            peer(binding, scenario) as (url, calls),
            patch.dict(
                os.environ, HANDOFF_AGENT_URL=url, HANDOFF_A2A_TOKEN="test-only"
            ),
        ):
            async with remote(None) as discover:
                ctx = SimpleNamespace(
                    request_context=SimpleNamespace(lifespan_context=discover)
                )
                if status:
                    task = await a2a_status(TASK, ctx, seconds)
                else:
                    task = (await a2a_ask("text", "one-id", ctx, seconds))["task"]
            for method, args, auth in calls:
                self.assertEqual(auth, "Bearer test-only")
                if method == "SendMessage":
                    self.assertTrue(args["configuration"]["returnImmediately"])
                    self.assertEqual(args["message"]["messageId"], "one-id")
                else:
                    self.assertEqual(args["id"], TASK)
            return task, [c[0] for c in calls]

    async def test_streaming_bindings_and_authoritative_chunk_reconciliation(self):
        for binding in ("JSONRPC", "HTTP+JSON"):
            for status in (True, False):
                with self.subTest(binding=binding, status=status):
                    task, methods = await self.exercise("delta", binding, status=status)
                    self.assertEqual(
                        methods,
                        [
                            "GetTask" if status else "SendMessage",
                            "SubscribeToTask",
                            "GetTask",
                        ],
                    )
                    self.assertEqual(
                        task["artifacts"][0]["parts"], [{"text": "complete artifact"}]
                    )

    async def test_races_disconnects_and_silent_stream(self):
        for scenario in ("already_terminal", "eof", "disconnect", "silent"):
            with self.subTest(scenario=scenario):
                start = time.monotonic()
                task, methods = await self.exercise(scenario, seconds=1)
                self.assertLess(time.monotonic() - start, 1.5)
                self.assertEqual(methods, ["SendMessage", "SubscribeToTask", "GetTask"])
                self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")

    async def test_immediate_polling_pause_integrity_and_denial(self):
        for scenario, seconds, methods in (
            ("delta", 0, ["SendMessage"]),
            ("polling", 2, ["SendMessage", "GetTask"]),
            ("full_snapshot", 2, ["SendMessage", "SubscribeToTask"]),
        ):
            task, seen = await self.exercise(scenario, seconds=seconds)
            self.assertEqual(seen, methods)
            if scenario == "full_snapshot":
                self.assertEqual(task["status"]["state"], "TASK_STATE_INPUT_REQUIRED")
        for scenario in ("wrong_context", "wrong_artifact_task"):
            with self.assertRaisesRegex(ValueError, "changed the task or context"):
                await self.exercise(scenario)
        with self.assertRaises(TaskNotFoundError):
            await self.exercise("denied")

    async def test_real_stdio_uses_unary_send_followed_by_subscribe(self):
        with peer("JSONRPC", "delta") as (base, calls):
            server = StdioServerParameters(
                command=sys.executable,
                args=[str(ROOT / "adapters/remote_mcp.py")],
                env={"HANDOFF_AGENT_URL": base},
            )
            async with Client(server) as mcp:
                result = await mcp.call_tool(
                    "a2a_ask", {"text": "work", "message_id": "once", "wait_seconds": 2}
                )
            self.assertFalse(result.is_error)
            payload = result.structured_content or json.loads(result.content[0].text)
            self.assertEqual(
                payload["task"]["artifacts"][0]["parts"][0]["text"],
                "complete artifact",
            )
            self.assertEqual(
                [c[0] for c in calls], ["SendMessage", "SubscribeToTask", "GetTask"]
            )

    async def test_cancelled_mcp_wait_never_resends_or_polls(self):
        with (
            peer("JSONRPC", "silent") as (base, calls),
            patch.dict(os.environ, HANDOFF_AGENT_URL=base),
        ):
            async with remote(None) as discover:
                ctx = SimpleNamespace(
                    request_context=SimpleNamespace(lifespan_context=discover)
                )
                waiting = asyncio.create_task(a2a_ask("once", "one-id", ctx, 4))
                async with asyncio.timeout(1):
                    while not any(c[0] == "SubscribeToTask" for c in calls):
                        await asyncio.sleep(0.01)
                waiting.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiting
            self.assertEqual([c[0] for c in calls], ["SendMessage", "SubscribeToTask"])

    async def test_recovery_after_confirmed_pending_read_is_bounded(self):
        subscribe, get = "SubscribeToTask", "GetTask"
        for mode, observation, expect in (
            ("drop_resume", [subscribe, get, subscribe], "COMPLETED"),
            ("two_drops", [subscribe, get, subscribe, get, get], "COMPLETED"),
            ("always_pending", [subscribe, get], "WORKING"),
            ("new_turn", [subscribe, get], "WORKING"),
            ("unsupported_pending", [subscribe, get, get], "COMPLETED"),
        ):
            with self.subTest(mode=mode):
                task, methods = await self.exercise(mode, seconds=1)
                self.assertEqual(methods, ["SendMessage", *observation])
                self.assertEqual(task["status"]["state"], "TASK_STATE_" + expect)


if __name__ == "__main__":
    unittest.main()
