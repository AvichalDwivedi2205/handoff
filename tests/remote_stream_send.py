# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Verify one-write streaming submission against independent JSON-RPC and REST wire peers."""

import asyncio
import json
import os
import socket
import sys
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from a2a.utils.errors import UnsupportedOperationError
from mcp import Client, StdioServerParameters
from mcp.server.mcpserver.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adapters"))
from remote_mcp import QUESTION_BINDING, a2a_ask, a2a_status, remote

MID = "stable-owner-message-id"
TASK, CONTEXT = "original", "same-context"
IDS = {"taskId": TASK, "contextId": CONTEXT}
OUTPUT = [{"artifactId": "r", "parts": [{"text": "full destination receipt"}]}]


def task(state, **rest):
    return {
        "id": TASK,
        "contextId": CONTEXT,
        "status": {"state": "TASK_STATE_" + state},
        **rest,
    }


@contextmanager
def peer(binding, scenario):
    ops = []
    state = SimpleNamespace(closed=threading.Event(), stop=threading.Event())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def emit(self, payload):
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if self.headers.get("A2A-Extensions") == QUESTION_BINDING:
                self.send_header("A2A-Extensions", QUESTION_BINDING)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path.startswith("/.well-known/"):
                self.emit(
                    {
                        "name": "fixture",
                        "description": "portable stream",
                        "version": "1",
                        "supportedInterfaces": [
                            {
                                "url": base,
                                "protocolBinding": binding,
                                "protocolVersion": "1.0",
                            }
                        ],
                        "capabilities": {
                            "streaming": scenario != "unadvertised",
                            "extensions": [{"uri": QUESTION_BINDING}],
                        },
                        "defaultInputModes": ["text/plain"],
                        "defaultOutputModes": ["text/plain"],
                        "skills": [],
                    }
                )
            else:
                self.operation("GetTask", {"id": self.path.split("/")[-1]}, None)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("content-length", 0)))
            body = json.loads(raw) if raw else {}
            if binding == "JSONRPC":
                self.operation(body["method"], body["params"], body["id"])
            else:
                routes = {
                    "/message:send": "SendMessage",
                    "/message:stream": "SendStreamingMessage",
                    f"/tasks/{TASK}:subscribe": "SubscribeToTask",
                }
                self.operation(routes[self.path], body, None)

        def operation(self, method, args, rid):
            ops.append(
                (
                    method,
                    args,
                    self.headers.get("Authorization"),
                    self.headers.get("A2A-Extensions"),
                )
            )

            def wrap(value):
                return (
                    {"jsonrpc": "2.0", "id": rid, "result": value}
                    if rid is not None
                    else value
                )

            finished = task("COMPLETED", artifacts=OUTPUT)
            if method == "SendMessage":
                self.emit(wrap({"task": finished}))
                return
            if method == "GetTask":
                current = finished
                if scenario == "drop_then_subscribe":
                    current = task("WORKING")
                if scenario == "new_question":
                    current = task("INPUT_REQUIRED")
                    current["status"]["message"] = {
                        **IDS,
                        "messageId": "q2",
                        "role": "ROLE_AGENT",
                        "parts": [{"text": "second question"}],
                    }
                self.emit(wrap(current))
                return
            if scenario == "explicit_error":
                self.emit(
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "error": {
                            "code": -32004,
                            "message": "fixture denies streaming",
                        },
                    }
                )
                return
            if scenario == "no_headers":
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def event(data):
                self.wfile.write(b"data: " + json.dumps(wrap(data)).encode() + b"\n\n")
                self.wfile.flush()

            if method == "SubscribeToTask":
                event({"task": finished})
                return
            if scenario == "silent_before":
                state.stop.wait(3)
                return
            if scenario == "delta_before_anchor":
                event(
                    {"statusUpdate": {**IDS, "status": {"state": "TASK_STATE_WORKING"}}}
                )
                return
            if scenario == "direct":
                event(
                    {
                        "message": {
                            "messageId": "direct-response",
                            "role": "ROLE_AGENT",
                            "parts": [{"text": "direct"}],
                        }
                    }
                )
            elif scenario == "ready":
                event({"task": finished})
            elif scenario == "empty":
                return
            else:
                initial = task("WORKING")
                if scenario == "wrong_first":
                    initial["id"] = "other"
                event({"task": initial})
                if scenario in ("drop_after", "drop_then_subscribe"):
                    return
                if scenario == "silent_after":
                    state.stop.wait(3)
                    return
                event(
                    {
                        "artifactUpdate": {
                            **IDS,
                            "artifact": {
                                "artifactId": "r",
                                "parts": [{"text": "incomplete"}],
                            },
                        }
                    }
                )
                status = {"state": "TASK_STATE_COMPLETED"}
                if scenario == "new_question":
                    status = {
                        "state": "TASK_STATE_INPUT_REQUIRED",
                        "message": {
                            **IDS,
                            "messageId": "q1",
                            "role": "ROLE_AGENT",
                            "parts": [{"text": "first question"}],
                        },
                    }
                event(
                    {
                        "statusUpdate": {
                            **IDS,
                            "contextId": "wrong"
                            if scenario == "wrong_update"
                            else CONTEXT,
                            "status": status,
                        }
                    }
                )
            # Keep writing while the client pool is still open; a completed client must
            # release this stream without relying on server exit or closing its entire pool.
            while not state.stop.wait(0.03):
                try:
                    self.wfile.write(b": idle\n\n")
                    self.wfile.flush()
                except OSError:
                    state.closed.set()
                    return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as app:
        base = f"http://127.0.0.1:{app.server_port}"
        thread = threading.Thread(
            target=app.serve_forever, kwargs={"poll_interval": 0.02}
        )
        thread.start()
        try:
            yield base, ops, state
        finally:
            state.stop.set()
            app.shutdown()
            thread.join()


class SubmitTest(unittest.IsolatedAsyncioTestCase):
    async def exercise(
        self,
        scenario,
        binding="JSONRPC",
        *,
        flag="1",
        portable=True,
        seconds=1,
        guard=False,
        status=False,
        error=None,
    ):
        with (
            peer(binding, scenario) as (base, ops, state),
            patch.dict(
                os.environ,
                HANDOFF_AGENT_URL=base,
                HANDOFF_A2A_TOKEN="fixture",
                HANDOFF_A2A_STREAM_SEND=flag,
            ),
        ):
            async with remote(None, allow_stream_send=portable) as find:
                ctx = SimpleNamespace(
                    request_context=SimpleNamespace(lifespan_context=find)
                )
                if status:
                    call = a2a_status(TASK, ctx, seconds)
                else:
                    route = (
                        {"task_id": TASK, "context_id": CONTEXT}
                        if guard or scenario == "wrong_first"
                        else {}
                    )
                    if guard:
                        route["expected_question_id"] = "confirmed"
                    call = a2a_ask("work", MID, ctx, seconds, **route)
                if error:
                    with self.assertRaises(error) as caught:
                        await call
                    if error is ToolError:
                        self.assertIn(MID, str(caught.exception))
                        self.assertIn("may have accepted", str(caught.exception))
                    result = None
                else:
                    result = await call
                if (
                    scenario in ("ready", "direct", "deltas")
                    and flag == "1"
                    and portable
                    and seconds
                    and not guard
                    and not status
                ):
                    self.assertTrue(
                        await asyncio.to_thread(state.closed.wait, 1),
                        "SDK did not close active HTTP stream",
                    )
            methods = [m for m, _, _, _ in ops]
            writes = [
                args
                for m, args, _, _ in ops
                if m in ("SendMessage", "SendStreamingMessage")
            ]
            self.assertEqual(len(writes), 0 if status else 1)
            if writes:
                self.assertEqual(writes[0]["message"]["messageId"], MID)
            self.assertTrue(all(auth == "Bearer fixture" for _, _, auth, _ in ops))
            if guard:
                self.assertTrue(all(ext == QUESTION_BINDING for _, _, _, ext in ops))
            return methods, result

    async def test_full_message_full_task_and_deltas_on_both_bindings(self):
        for binding in ("JSONRPC", "HTTP+JSON"):
            for mode in ("ready", "direct", "deltas", "new_question"):
                with self.subTest(binding=binding, mode=mode):
                    methods, result = await self.exercise(mode, binding)
                    self.assertEqual(
                        methods,
                        ["SendStreamingMessage"]
                        + (["GetTask"] if mode in ("deltas", "new_question") else []),
                    )
                    if mode == "direct":
                        self.assertEqual(
                            result["message"]["parts"], [{"text": "direct"}]
                        )
                    elif mode == "new_question":
                        self.assertEqual(
                            result["task"]["status"]["message"]["messageId"], "q2"
                        )
                    else:
                        self.assertEqual(result["task"]["artifacts"], OUTPUT)

    async def test_lost_or_silent_submits_never_replay(self):
        for mode in ("empty", "no_headers", "silent_before", "delta_before_anchor"):
            with self.subTest(mode=mode):
                methods, _ = await self.exercise(mode, error=ToolError)
                self.assertEqual(methods, ["SendStreamingMessage"])
        for mode in ("drop_after", "drop_then_subscribe", "silent_after"):
            methods, result = await self.exercise(mode)
            self.assertEqual(
                methods,
                ["SendStreamingMessage", "GetTask"]
                + (["SubscribeToTask"] if mode == "drop_then_subscribe" else []),
            )
            self.assertEqual(result["task"]["artifacts"], OUTPUT)
        for mode in ("wrong_first", "wrong_update"):
            methods, _ = await self.exercise(mode, error=ValueError)
            self.assertEqual(methods, ["SendStreamingMessage"])
        methods, _ = await self.exercise(
            "explicit_error", error=UnsupportedOperationError
        )
        self.assertEqual(methods, ["SendStreamingMessage"])

    async def test_default_restricted_guarded_and_nonstreaming_routes(self):
        for kwargs in (
            {"flag": "0"},
            {"flag": ""},
            {"portable": False},
            {"seconds": 0},
        ):
            self.assertEqual(
                (await self.exercise("ready", **kwargs))[0], ["SendMessage"]
            )
        self.assertEqual((await self.exercise("unadvertised"))[0], ["SendMessage"])
        self.assertEqual(
            (await self.exercise("ready", guard=True))[0], ["GetTask", "SendMessage"]
        )
        self.assertEqual((await self.exercise("ready", status=True))[0], ["GetTask"])

    async def test_caller_cancellation_has_no_second_write(self):
        with (
            peer("JSONRPC", "silent_before") as (base, ops, _),
            patch.dict(os.environ, HANDOFF_AGENT_URL=base, HANDOFF_A2A_STREAM_SEND="1"),
        ):
            async with remote(None, allow_stream_send=True) as find:
                call = asyncio.create_task(
                    a2a_ask(
                        "work",
                        MID,
                        SimpleNamespace(
                            request_context=SimpleNamespace(lifespan_context=find)
                        ),
                        5,
                    )
                )
                async with asyncio.timeout(1):
                    while not ops:
                        await asyncio.sleep(0.01)
                call.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await call
            self.assertEqual([c[0] for c in ops], ["SendStreamingMessage"])

    async def test_standalone_mcp_process_opt_in(self):
        with peer("JSONRPC", "deltas") as (base, ops, _):
            spec = StdioServerParameters(
                command=sys.executable,
                args=[str(ROOT / "adapters/remote_mcp.py")],
                env={"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_STREAM_SEND": "1"},
            )
            async with Client(spec) as host:
                result = await host.call_tool(
                    "a2a_ask", {"text": "work", "message_id": MID, "wait_seconds": 2}
                )
                self.assertFalse(result.is_error)
                body = result.structured_content or json.loads(result.content[0].text)
                self.assertEqual(body["task"]["artifacts"], OUTPUT)
            self.assertEqual([c[0] for c in ops], ["SendStreamingMessage", "GetTask"])


if __name__ == "__main__":
    unittest.main()
