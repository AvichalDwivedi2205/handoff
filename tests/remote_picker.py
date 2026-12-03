# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Check form negotiation and binding through real MCP stdio and A2A HTTP calls."""

import asyncio
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp import Client, StdioServerParameters, types
from mcp.shared.exceptions import MCPError

ROOT = Path(__file__).resolve().parents[1]
CHOICES = ["amber", "teal"]
QUESTION = "Choose amber or teal."


def task():
    return {
        "id": "task",
        "contextId": "ctx",
        "status": {
            "state": "TASK_STATE_INPUT_REQUIRED",
            "message": {
                "messageId": "v1",
                "role": "ROLE_AGENT",
                "taskId": "task",
                "contextId": "ctx",
                "parts": [{"text": QUESTION}],
            },
        },
    }


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, val):
        raw = json.dumps(val).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.respond(
            {
                "name": "Choice fixture",
                "version": "1",
                "description": "Fixed question",
                "supportedInterfaces": [
                    {
                        "url": self.server.url + "/a2a",
                        "protocolVersion": "1.0",
                        "protocolBinding": "JSONRPC",
                    }
                ],
                "capabilities": {},
                "defaultInputModes": ["text/plain"],
                "defaultOutputModes": ["text/plain"],
                "skills": [
                    {
                        "id": "choose",
                        "name": "choose",
                        "description": "choose",
                        "tags": ["test"],
                    }
                ],
            }
        )

    def do_POST(self):
        rpc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(rpc["method"])
        self.respond({"jsonrpc": "2.0", "id": rpc["id"], "result": self.server.task})


class PickerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.http.url = f"http://127.0.0.1:{self.http.server_port}"
        self.http.task = task()
        self.http.calls = []
        t = threading.Thread(target=self.http.serve_forever, daemon=True)
        t.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.params = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "adapters/remote_picker.py")],
            env={"HANDOFF_AGENT_URL": self.http.url},
        )
        self.args = {"task_id": "task", "context_id": "ctx", "choices": CHOICES}

    def tearDown(self):
        self.assertTrue(self.http.calls)
        self.assertEqual(set(self.http.calls), {"GetTask"})

    async def test_actions_and_unsupported(self):
        async def callback(_, req):
            nonlocal seen
            seen += 1
            self.assertEqual(req.message, QUESTION)
            self.assertEqual(
                req.requested_schema,
                {
                    "type": "object",
                    "properties": {"choice": {"type": "string", "enum": CHOICES}},
                    "required": ["choice"],
                },
            )
            return types.ElicitResult(
                action=action,
                content={"choice": "teal"} if action == "accept" else None,
            )

        for action in ["accept", "decline", "cancel", "unsupported"]:
            seen = 0
            async with Client(
                self.params,
                elicitation_callback=callback if action != "unsupported" else None,
            ) as client:
                self.assertEqual(
                    [t.name for t in (await client.list_tools()).tools], ["a2a_pick"]
                )
                result = await client.call_tool("a2a_pick", self.args)
                self.assertFalse(result.is_error, result.content)
                out = {
                    "action": action,
                    "task_id": "task",
                    "context_id": "ctx",
                    "question_id": "v1",
                }
                if action == "accept":
                    out["choice"] = "teal"
                self.assertEqual(result.structured_content, out)
                self.assertEqual(seen, int(action != "unsupported"))

    async def test_url_only_form_capability_is_distinguished(self):
        # The official Python client advertises both modes together. Send a raw
        # current-revision stdio request to exercise clients that advertise one mode.
        for modes, form_allowed in (
            ({"url": {}}, False),
            ({"form": {}}, True),
            ({}, True),
        ):
            meta = {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientInfo": {
                    "name": "mode test",
                    "version": "1",
                },
                "io.modelcontextprotocol/clientCapabilities": {"elicitation": modes},
            }
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                *self.params.args,
                env=self.params.env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
            try:
                msg = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "_meta": meta,
                        "name": "a2a_pick",
                        "arguments": self.args,
                    },
                }
                proc.stdin.write((json.dumps(msg) + "\n").encode())
                await proc.stdin.drain()
                line = await asyncio.wait_for(proc.stdout.readline(), 8)
                result = json.loads(line)["result"]
                if form_allowed:
                    self.assertEqual(result["resultType"], "input_required")
                else:
                    self.assertEqual(
                        result["structuredContent"]["action"], "unsupported"
                    )
            finally:
                proc.stdin.close()
                await proc.wait()

    async def test_wrong_bound_task_question_and_terminal_state(self):
        async def no_form(*_):
            self.fail("unexpected form")

        async with Client(self.params, elicitation_callback=no_form) as client:
            for obj, key, value in [
                ("task", "id", "sibling"),
                ("task", "contextId", "foreign"),
                ("status", "state", "TASK_STATE_COMPLETED"),
                ("message", "contextId", "foreign"),
                ("message", "taskId", "sibling"),
                ("message", "role", "ROLE_USER"),
                ("message", "messageId", ""),
                ("message", "parts", [{"text": "first"}, {"text": "second"}]),
            ]:
                self.http.task = task()
                target = {
                    "task": self.http.task,
                    "status": self.http.task["status"],
                    "message": self.http.task["status"]["message"],
                }[obj]
                target[key] = value
                result = await client.call_tool("a2a_pick", self.args)
                self.assertTrue(result.is_error, (obj, key, value))
                self.assertRegex(
                    result.content[0].text,
                    "Task or context mismatch|not waiting for input|single text question",
                )

    async def test_stale_form_altered_choices_or_unsolicited_response(self):
        async def no_resolve(*_):
            self.fail("this test drives the second round explicitly")

        async with Client(self.params, elicitation_callback=no_resolve) as client:

            async def open_form(args):
                return await client.session.call_tool(
                    "a2a_pick", args, allow_input_required=True
                )

            args = self.args
            form = await open_form(args)
            self.assertIsInstance(form, types.InputRequiredResult)
            valid = {
                "choice": types.ElicitResult(
                    action="accept", content={"choice": "teal"}
                )
            }
            for args_delta, state in (
                ({}, "invalid"),
                ({"choices": list(reversed(CHOICES))}, form.request_state),
            ):
                with self.assertRaisesRegex(
                    MCPError, "Invalid or expired requestState"
                ):
                    await client.session.call_tool(
                        "a2a_pick",
                        args | args_delta,
                        input_responses=valid,
                        request_state=state,
                    )
            for changes, state, response in [
                (
                    {},
                    form.request_state,
                    {
                        "choice": types.ElicitResult(
                            action="accept", content={"choice": "green"}
                        )
                    },
                ),
                (
                    {},
                    form.request_state,
                    {
                        "choice": types.ElicitResult(
                            action="accept",
                            content={"choice": "teal", "other": "extra"},
                        )
                    },
                ),
            ]:
                result = await client.session.call_tool(
                    "a2a_pick",
                    args | changes,
                    input_responses=response,
                    request_state=state,
                )
                self.assertTrue(result.is_error)
            self.http.task["status"]["message"]["messageId"] = "v2"
            result = await client.session.call_tool(
                "a2a_pick",
                args,
                input_responses=valid,
                request_state=form.request_state,
            )
            self.assertTrue(result.is_error)
            self.http.task["status"]["message"]["messageId"] = "v1"
            self.http.task["status"]["message"]["parts"] = [{"text": "Changed text"}]
            result = await client.session.call_tool(
                "a2a_pick",
                args,
                input_responses=valid,
                request_state=form.request_state,
            )
            self.assertTrue(result.is_error)


if __name__ == "__main__":
    unittest.main()
