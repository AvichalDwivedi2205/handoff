# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Score host-form decisions through official MCP stdio, JSON-RPC and a separate effect log."""

import json
import socket
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from uuid import UUID

from mcp import Client, StdioServerParameters, types
from mcp.shared.exceptions import MCPError
from remote_picker import CHOICES, QUESTION, ROOT, Provider, task

URI = "https://github.com/AvichalDwivedi2205/handoff/blob/main/extensions/question-binding-v1.md"
ARGS = {"task_id": "task", "context_id": "ctx"}
TOOL = "a2a_confirm_choice"


class App(Provider):
    def trace(self, method):
        app = self.server
        app.trace.append(
            {
                "method": method,
                "guard": self.headers.get("A2A-Extensions") == URI,
                "authorized": self.headers.get("Authorization")
                == (f"Bearer {app.token}" if app.token else None),
            }
        )

    def do_GET(self):
        self.trace("AgentCard")
        super().do_GET()

    def respond(self, val):
        if "supportedInterfaces" in val and self.server.advertise:
            val["capabilities"] = {"extensions": [{"uri": URI}]}
        raw = json.dumps(val).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if self.headers.get("A2A-Extensions") == URI and self.server.echo:
            self.send_header("A2A-Extensions", URI)
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        rpc = json.loads(self.rfile.read(int(self.headers["content-length"])))
        app = self.server
        self.trace(rpc["method"])
        envelope = {"jsonrpc": "2.0", "id": rpc["id"]}
        if rpc["method"] == "GetTask":
            if rpc["params"]["id"] != app.task["id"]:
                self.respond(
                    {**envelope, "error": {"code": -32001, "message": "Task not found"}}
                )
            else:
                self.respond({**envelope, "result": app.task})
            return
        assert rpc["method"] == "SendMessage"
        msg = rpc["params"]["message"]
        if "taskId" not in msg:
            app.starts.append(msg)
            self.respond({**envelope, "result": {"task": app.task}})
            return
        app.sends.append(msg)
        if app.drop == "before":
            app.drop = None
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        if app.race:
            app.task["status"]["message"]["messageId"] = "v2"
            app.race = False
        assert self.headers["A2A-Extensions"] == URI
        assert (msg["taskId"], msg["contextId"]) == ("task", "ctx")
        expected = msg["metadata"][URI]["expectedQuestionMessageId"]
        if app.task["status"].get("message", {}).get("messageId") != expected:
            self.respond(
                {
                    **envelope,
                    "error": {
                        "code": -32004,
                        "message": "The observed question is no longer open; retrieve the task",
                    },
                }
            )
            return
        text = msg["parts"][0]["text"]
        app.effects.append((msg["messageId"], expected, text))
        app.task = {
            "id": "task",
            "contextId": "ctx",
            "status": {"state": "TASK_STATE_COMPLETED"},
            "artifacts": [{"artifactId": "record", "parts": [{"text": text}]}],
        }
        if app.drop == "after":
            app.drop = None
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.respond({**envelope, "result": {"task": app.task}})


def decision(action, choice=None):
    return {
        "choice": types.ElicitResult(
            action=action, content={"choice": choice} if choice is not None else None
        )
    }


def read(result):
    assert not result.is_error, result.content
    return result.structured_content or json.loads(result.content[0].text)


async def manual(*_):
    raise AssertionError("this test resolves the form explicitly")


class ConfirmedTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = ThreadingHTTPServer(("127.0.0.1", 0), App)
        self.app.url = f"http://127.0.0.1:{self.app.server_port}"
        self.app.task = task()
        self.app.trace, self.app.token = [], None
        self.app.effects, self.app.sends, self.app.starts = [], [], []
        self.app.echo = self.app.advertise = True
        self.app.race = False
        self.app.drop = None
        threading.Thread(
            target=self.app.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)
        self.server = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "adapters/confirmed_choices.py")],
            env={
                "HANDOFF_AGENT_URL": self.app.url,
                "HANDOFF_CHOICES_JSON": json.dumps(CHOICES),
            },
        )

    async def open(self, c):
        form = await c.session.call_tool(TOOL, ARGS, allow_input_required=True)
        self.assertIsInstance(form, types.InputRequiredResult)
        form_req = form.input_requests["choice"].params
        self.assertEqual(form_req.message, QUESTION)
        self.assertEqual(
            form_req.requested_schema["properties"]["choice"]["enum"], CHOICES
        )
        return form.request_state

    async def resume(self, c, state, action, choice=None):
        return await c.session.call_tool(
            TOOL, ARGS, request_state=state, input_responses=decision(action, choice)
        )

    async def test_surface_and_no_form(self):
        async with Client(self.server) as c:
            tools = {
                t.name: t.input_schema["properties"]
                for t in (await c.list_tools()).tools
            }
            self.assertEqual(set(tools), {TOOL, "a2a_start", "a2a_status"})
            self.assertEqual(set(tools[TOOL]), {"task_id", "context_id"})
            self.assertEqual(
                set(tools["a2a_start"]), {"text", "message_id", "wait_seconds"}
            )
            self.assertTrue(
                (
                    await c.call_tool(
                        "a2a_start", {"text": "teal", "message_id": "extra", **ARGS}
                    )
                ).is_error
            )
            self.assertTrue(
                (await c.call_tool(TOOL, {**ARGS, "choice": "teal"})).is_error
            )
            self.assertEqual(
                read(
                    await c.call_tool(
                        "a2a_start", {"text": "create record", "message_id": "root"}
                    )
                )["task"]["id"],
                "task",
            )
            self.assertEqual(
                read(await c.call_tool("a2a_status", {"task_id": "task"}))["id"], "task"
            )
            self.assertEqual(
                read(await c.call_tool(TOOL, ARGS))["action"], "unsupported"
            )
        self.assertEqual(len(self.app.starts), 1)
        self.assertEqual(self.app.sends, [])

    async def test_unknown_task_names_available_start_tool(self):
        async with Client(self.server) as c:
            result = await c.call_tool("a2a_status", {"task_id": "missing"})
            self.assertTrue(result.is_error)
            self.assertIn("a2a_start with a fresh message_id", result.content[0].text)
            self.assertNotIn("a2a_ask", result.content[0].text)
        self.assertEqual(self.app.starts, [])
        self.assertEqual(self.app.sends, [])

    async def test_decline_cancel_and_fabricated_responses(self):
        async with Client(self.server, elicitation_callback=manual) as c:
            for action in ("decline", "cancel"):
                state = await self.open(c)
                self.assertEqual(
                    read(await self.resume(c, state, action))["action"], action
                )
                altered = await self.resume(c, state, "accept", "teal")
                self.assertTrue(altered.is_error)
            for fake in ("made-up", None):
                try:
                    res = await self.resume(c, fake, "accept", "teal")
                except MCPError:
                    continue
                self.assertTrue(res.is_error)
            state = await self.open(c)
            self.assertTrue(
                (await self.resume(c, state, "accept", "out of enum")).is_error
            )
        self.assertEqual(self.app.sends, [])

    async def test_stale_form_and_fresh_opposite_choice(self):
        async with Client(self.server, elicitation_callback=manual) as c:
            stale = await self.open(c)
            self.app.task["status"]["message"]["messageId"] = "v2"
            res = await self.resume(c, stale, "accept", "amber")
            self.assertTrue(res.is_error)
            self.assertIn("displayed question changed", res.content[0].text)
            self.assertEqual(self.app.sends, [])
            current = await self.open(c)
            accepted = read(await self.resume(c, current, "accept", "teal"))
            self.assertEqual(accepted["action"], "submitted")
            self.assertEqual(
                accepted["result"]["task"]["status"]["state"], "TASK_STATE_COMPLETED"
            )
            self.assertTrue(UUID(accepted["message_id"]))
        self.assertEqual(self.app.effects, [(accepted["message_id"], "v2", "teal")])

    async def test_question_changes_after_final_read(self):
        async with Client(self.server, elicitation_callback=manual) as c:
            current = await self.open(c)
            self.app.race = True
            result = await self.resume(c, current, "accept", "amber")
            self.assertTrue(result.is_error)
            self.assertIn("observed question is no longer open", result.content[0].text)
        self.assertEqual(len(self.app.sends), 1)
        self.assertEqual(self.app.effects, [])

    async def test_lost_write_and_lost_receipt(self):
        for dropped in ("before", "after"):
            self.app.task = task()
            self.app.sends.clear()
            self.app.effects.clear()
            async with Client(self.server, elicitation_callback=manual) as c:
                current = await self.open(c)
                self.app.drop = dropped
                self.assertTrue(
                    (await self.resume(c, current, "accept", "teal")).is_error
                )
                self.assertTrue(
                    (await self.resume(c, current, "accept", "amber")).is_error
                )
                repeat = read(await self.resume(c, current, "accept", "teal"))
                self.assertEqual(
                    repeat["action"],
                    "submitted" if dropped == "before" else "check_task",
                )
                self.assertEqual(
                    repeat["result"]["task"]["status"]["state"], "TASK_STATE_COMPLETED"
                )
            self.assertEqual(len(self.app.sends), 2 if dropped == "before" else 1)
            self.assertEqual(
                {m["messageId"] for m in self.app.sends}, {repeat["message_id"]}
            )
            self.assertEqual(self.app.effects, [(repeat["message_id"], "v1", "teal")])

    async def test_restarted_connector_and_missing_activation(self):
        async with Client(self.server, elicitation_callback=manual) as c:
            old = await self.open(c)
        async with Client(self.server, elicitation_callback=manual) as c:
            with self.assertRaisesRegex(MCPError, "Invalid or expired requestState"):
                await self.resume(c, old, "accept", "teal")
            self.app.echo = False
            self.assertTrue((await c.session.call_tool(TOOL, ARGS)).is_error)
        self.app.echo = True
        self.app.advertise = False
        async with Client(self.server, elicitation_callback=manual) as c:
            self.assertTrue((await c.session.call_tool(TOOL, ARGS)).is_error)
        self.assertEqual(self.app.sends, [])


if __name__ == "__main__":
    unittest.main()
