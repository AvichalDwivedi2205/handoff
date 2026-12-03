# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Check negotiation before a guarded MCP decision reaches an A2A endpoint."""

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp import Client, StdioServerParameters
from mcp.server.mcpserver.exceptions import ToolError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters"))
from remote_mcp import QUESTION_BINDING, a2a_ask, remote


class BindingTest(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, mode, error_message=None, *, via_stdio=False):
        methods = []

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def emit(self, obj, echo=False):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                if echo:
                    self.send_header("A2A-Extensions", QUESTION_BINDING)
                self.end_headers()
                self.wfile.write(json.dumps(obj).encode())

            def do_GET(self):
                extensions = [] if mode == "absent" else [{"uri": QUESTION_BINDING}]
                self.emit(
                    {
                        "name": "test",
                        "description": "question binding fixture",
                        "version": "1",
                        "supportedInterfaces": [
                            {
                                "url": base + "/rpc",
                                "protocolBinding": "JSONRPC",
                                "protocolVersion": "1.0",
                            }
                        ],
                        "capabilities": {"extensions": extensions},
                        "defaultInputModes": ["text/plain"],
                        "defaultOutputModes": ["text/plain"],
                        "skills": [],
                    }
                )

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                methods.append((req, self.headers.get("A2A-Extensions")))
                if mode == "unknown_task":
                    self.emit(
                        {
                            "id": req["id"],
                            "jsonrpc": "2.0",
                            "error": {
                                "code": -32001,
                                "message": "private upstream detail",
                            },
                        }
                    )
                    return
                task = {
                    "id": "task",
                    "contextId": "other" if mode == "wrong" else "ctx",
                    "status": {"state": "TASK_STATE_COMPLETED"},
                }
                if req["method"] == "SendMessage" and error_message:
                    self.emit(
                        {
                            "id": req["id"],
                            "jsonrpc": "2.0",
                            "error": {"code": -32004, "message": error_message},
                        },
                        echo=True,
                    )
                    return
                result = task if req["method"] == "GetTask" else {"task": task}
                self.emit(
                    {"id": req["id"], "jsonrpc": "2.0", "result": result},
                    echo=mode != "unacknowledged"
                    and not (
                        mode == "lost_send_echo" and req["method"] == "SendMessage"
                    ),
                )

        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as service:
            base = "http://127.0.0.1:" + str(service.server_port)
            thread = threading.Thread(
                target=service.serve_forever, kwargs={"poll_interval": 0.01}
            )
            thread.start()
            try:
                if via_stdio or error_message:
                    server = StdioServerParameters(
                        command=sys.executable,
                        args=[
                            str(
                                Path(__file__).resolve().parents[1]
                                / "adapters/remote_mcp.py"
                            )
                        ],
                        env={"HANDOFF_AGENT_URL": base},
                    )
                    async with Client(server) as client:
                        if mode == "unknown_task":
                            result = await client.call_tool(
                                "a2a_status",
                                {"task_id": "record-application-reference"},
                            )
                        else:
                            result = await client.call_tool(
                                "a2a_ask",
                                {
                                    "text": "teal",
                                    "message_id": "decision",
                                    "task_id": "task",
                                    "context_id": "ctx",
                                    "expected_question_id": "question",
                                },
                            )
                    self.assertTrue(result.is_error)
                    detail = " ".join(
                        block.text for block in result.content if block.type == "text"
                    )
                    return (methods, detail) if via_stdio else detail
                with patch.dict(os.environ, HANDOFF_AGENT_URL=base):
                    async with remote(None) as discover:
                        ctx = SimpleNamespace(
                            request_context=SimpleNamespace(lifespan_context=discover)
                        )
                        call = a2a_ask(
                            "teal",
                            "decision",
                            ctx,
                            task_id="task",
                            context_id="ctx",
                            expected_question_id="question",
                        )
                        if mode == "active":
                            self.assertEqual((await call)["task"]["id"], "task")
                        else:
                            with self.assertRaisesRegex(
                                ToolError,
                                {
                                    "absent": "advertise",
                                    "unacknowledged": "acknowledge",
                                    "wrong": "different task or context",
                                }[mode],
                            ):
                                await call
            finally:
                service.shutdown()
                thread.join()
        return methods

    async def test_stdio_exposes_only_recognized_question_conflicts(self):
        for expected in (
            "The observed question is no longer open; retrieve the task",
            "This task is not waiting for input",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, await self.exercise("active", expected))
        private_detail = "internal destination diagnostic"
        self.assertNotIn(private_detail, await self.exercise("active", private_detail))

    async def test_no_send_when_activation_or_preflight_fails(self):
        for mode, want in [
            ("absent", []),
            ("unacknowledged", ["GetTask"]),
            ("wrong", ["GetTask"]),
        ]:
            with self.subTest(mode=mode):
                seen = await self.exercise(mode)
                self.assertEqual([req["method"] for req, _ in seen], want)

    async def test_actual_mcp_reports_loss_of_activation_without_retrying(self):
        for mode, methods, detail in (
            ("absent", [], "was not sent"),
            ("unacknowledged", ["GetTask"], "did not acknowledge"),
            ("wrong", ["GetTask"], "was not sent"),
            ("lost_send_echo", ["GetTask", "SendMessage"], "Read the original task"),
        ):
            with self.subTest(mode=mode):
                seen, visible = await self.exercise(mode, via_stdio=True)
                self.assertEqual([req["method"] for req, _ in seen], methods)
                self.assertIn(detail, visible)

    async def test_missing_task_explains_routing_without_sending_any_work(self):
        seen, visible = await self.exercise("unknown_task", via_stdio=True)
        self.assertEqual([req["method"] for req, _ in seen], ["GetTask"])
        self.assertIn("No accessible A2A task has that ID", visible)
        self.assertIn("a2a_ask", visible)
        self.assertNotIn("private upstream detail", visible)

    async def test_retries_on_advanced_tasks_reach_the_servers_idempotency_check(self):
        seen = await self.exercise("active")
        self.assertEqual([req["method"] for req, _ in seen], ["GetTask", "SendMessage"])
        self.assertEqual(
            [header for _, header in seen], [QUESTION_BINDING, QUESTION_BINDING]
        )
        msg = seen[1][0]["params"]["message"]
        self.assertEqual(
            msg["metadata"][QUESTION_BINDING], {"expectedQuestionMessageId": "question"}
        )
        self.assertEqual(msg["extensions"], [QUESTION_BINDING])
        self.assertEqual(
            (msg["taskId"], msg["contextId"], msg["messageId"]),
            ("task", "ctx", "decision"),
        )


if __name__ == "__main__":
    unittest.main()
