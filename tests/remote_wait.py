# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Check the portable bridge's bounded status observation and task binding."""

import asyncio
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import httpx
from a2a.client.errors import A2AClientError
from a2a.types import (
    Message,
    Part,
    Role,
    SendMessageResponse,
    StreamResponse,
    Task,
    TaskState,
)
from confirmed_choices import App as TaskPeer
from confirmed_choices import task
from mcp import Client, StdioServerParameters
from remote_stream import TASK, peer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters"))
from remote_mcp import a2a_ask, a2a_status, wait_for_task


def snapshot(state, id="task"):
    return Task(id=id, status={"state": state})


class ReadOnlyTest(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_host_refuses_sends_before_discovery_and_reads_with_same_credential(
        self,
    ):
        app = ThreadingHTTPServer(("127.0.0.1", 0), TaskPeer)
        app.url = f"http://127.0.0.1:{app.server_port}"
        app.token, app.task, app.trace = "test-reader", task(), []
        app.advertise = app.echo = False
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        threading.Thread(
            target=app.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()
        script = Path(__file__).resolve().parents[1] / "adapters/remote_mcp.py"
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(script), "--read-only"],
            env={
                "HANDOFF_AGENT_URL": app.url,
                "HANDOFF_A2A_TOKEN": app.token,
                "HANDOFF_A2A_SKILL_ID": "choose",
                "HANDOFF_A2A_STREAM_SEND": "1",
            },
        )
        async with Client(params) as client:
            tools = (await client.list_tools()).tools
            self.assertEqual([t.name for t in tools], ["a2a_status"])
            self.assertIn("history_length", tools[0].input_schema["properties"])
            # Send tools/call explicitly to test the server even if the host hides unknown tools.
            denied = await client.session.call_tool(
                "a2a_ask", {"text": "start", "message_id": "unused"}
            )
            self.assertTrue(denied.is_error)
            self.assertIn("a2a_ask", denied.content[0].text)
            self.assertEqual(app.trace, [])
            seen = await client.call_tool(
                "a2a_status", {"task_id": "task", "history_length": 1}
            )
            self.assertFalse(seen.is_error)
            self.assertEqual(
                seen.structured_content or json.loads(seen.content[0].text), app.task
            )
            missing = await client.call_tool("a2a_status", {"task_id": "missing"})
            self.assertTrue(missing.is_error)
            self.assertIn("task ID returned by the agent", missing.content[0].text)
            self.assertNotIn("a2a_ask", missing.content[0].text)
        self.assertEqual(
            [r["method"] for r in app.trace], ["AgentCard", "GetTask", "GetTask"]
        )
        self.assertTrue(all(r["authorized"] for r in app.trace))


class WaitTest(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_and_paused_states(self):
        client = AsyncMock(subscribe=None)
        for state in (
            TaskState.TASK_STATE_AUTH_REQUIRED,
            TaskState.TASK_STATE_INPUT_REQUIRED,
            TaskState.TASK_STATE_COMPLETED,
            TaskState.TASK_STATE_FAILED,
            TaskState.TASK_STATE_CANCELED,
        ):
            t = snapshot(state)
            self.assertIs(await wait_for_task(client, t, 1), t)
        t = snapshot(TaskState.TASK_STATE_SUBMITTED)
        self.assertIs(await wait_for_task(client, t, 0), t)
        client.get_task.assert_not_awaited()

    async def test_deadline_preserves_last_observed_state_and_cancels_read(self):
        submitted = snapshot(TaskState.TASK_STATE_SUBMITTED)
        working = snapshot(TaskState.TASK_STATE_WORKING)
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def get(request):
            self.assertEqual(request.id, "task")
            if not started.is_set():
                started.set()
                return working
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        client = AsyncMock(subscribe=None)
        client.get_task.side_effect = get
        self.assertIs(await wait_for_task(client, submitted, 1), working)
        self.assertTrue(cancelled.is_set())

    async def test_retries_disconnected_reads_and_propagates_denials(self):
        client = AsyncMock(subscribe=None)
        accepted = snapshot(TaskState.TASK_STATE_SUBMITTED)
        complete = snapshot(TaskState.TASK_STATE_COMPLETED)
        interrupted = A2AClientError("connection lost")
        interrupted.__cause__ = httpx.ConnectError("offline")
        client.get_task.side_effect = [interrupted, complete]
        self.assertIs(await wait_for_task(client, accepted, 2), complete)
        self.assertEqual(
            [c.args[0].id for c in client.get_task.await_args_list], ["task", "task"]
        )
        denial = A2AClientError("unauthorized")
        client.get_task.side_effect = denial
        with self.assertRaises(A2AClientError) as cm:
            await wait_for_task(client, accepted, 2)
        self.assertIs(cm.exception, denial)

    async def test_rejects_misdirected_read_and_propagates_cancellation(self):
        client = AsyncMock(subscribe=None)
        client.get_task.return_value = snapshot(TaskState.TASK_STATE_COMPLETED, "other")
        t = snapshot(TaskState.TASK_STATE_SUBMITTED)
        with self.assertRaises(ValueError):
            await wait_for_task(client, t, 1)
        client.get_task.return_value = Task(
            id=t.id,
            context_id="changed",
            status={"state": TaskState.TASK_STATE_COMPLETED},
        )
        with self.assertRaises(ValueError):
            await wait_for_task(client, t, 1)
        client.get_task.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await wait_for_task(client, t, 1)


class HistoryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock(subscribe=None)
        self.ctx = SimpleNamespace(
            request_context=SimpleNamespace(
                lifespan_context=AsyncMock(return_value=self.client)
            )
        )

    def task(self, state, *ids):
        return Task(
            id=TASK,
            context_id="context",
            status={"state": state},
            history=[
                Message(message_id=i, role=Role.ROLE_USER, parts=[Part(text=i)])
                for i in ids
            ],
        )

    async def test_wire_presence_on_both_sdk_bindings_through_stdio(self):
        script = Path(__file__).resolve().parents[1] / "adapters/remote_mcp.py"
        for binding in ("JSONRPC", "HTTP+JSON"):
            with (
                self.subTest(binding=binding),
                peer(binding, "polling") as (url, calls),
            ):
                params = StdioServerParameters(
                    command=sys.executable,
                    args=[str(script)],
                    env={"HANDOFF_AGENT_URL": url},
                )
                async with Client(params) as mcp:
                    for limit in (None, 0, 3, 2_147_483_647):
                        args = {"task_id": TASK}
                        if limit is not None:
                            args["history_length"] = limit
                        result = await mcp.call_tool("a2a_status", args)
                        self.assertFalse(result.is_error)
                        if binding == "JSONRPC":
                            method, fields, _ = calls[-1]
                            expected = {"id": TASK}
                            if limit is not None:
                                expected["historyLength"] = limit
                            self.assertEqual((method, fields), ("GetTask", expected))
                        else:
                            # The independent peer records the raw final path segment.
                            route = urlsplit(calls[-1][1]["id"])
                            self.assertEqual(route.path, TASK)
                            self.assertEqual(
                                parse_qs(route.query),
                                {"historyLength": [str(limit)]}
                                if limit is not None
                                else {},
                            )
                    for invalid in (-1, 2_147_483_648, True):
                        result = await mcp.call_tool(
                            "a2a_status", {"task_id": TASK, "history_length": invalid}
                        )
                        self.assertTrue(result.is_error)
                    self.assertEqual(len(calls), 4)

    async def test_polling_preserves_requested_length_and_bounds_returned_history(self):
        for limit, expected in (
            (None, ["one", "two", "three"]),
            (0, []),
            (2, ["two", "three"]),
        ):
            with self.subTest(limit=limit):
                self.client.get_task.reset_mock()
                self.client.get_task.side_effect = [
                    self.task(TaskState.TASK_STATE_WORKING, "obsolete"),
                    self.task(TaskState.TASK_STATE_COMPLETED, "one", "two", "three"),
                ]
                returned = await a2a_status(TASK, self.ctx, 1, history_length=limit)
                self.assertEqual(
                    [m["messageId"] for m in returned.get("history", [])], expected
                )
                if limit == 0:
                    self.assertNotIn("history", returned)
                requests = [
                    call.args[0] for call in self.client.get_task.await_args_list
                ]
                self.assertEqual(len(requests), 2)
                for request in requests:
                    self.assertEqual(
                        request.HasField("history_length"), limit is not None
                    )
                    if limit is not None:
                        self.assertEqual(request.history_length, limit)

    async def test_stream_snapshot_reconciles_requested_history_across_advanced_turn(
        self,
    ):
        initial = self.task(TaskState.TASK_STATE_WORKING, "initial")
        streamed = self.task(TaskState.TASK_STATE_INPUT_REQUIRED)
        current = self.task(TaskState.TASK_STATE_WORKING, "answer", "new turn")

        async def subscribe(request):
            self.assertEqual(request.id, TASK)
            yield StreamResponse(task=streamed)

        self.client.subscribe = subscribe
        self.client.get_task.side_effect = [initial, current]
        result = await a2a_status(TASK, self.ctx, 1, history_length=2)
        self.assertEqual(
            [m["messageId"] for m in result["history"]], ["answer", "new turn"]
        )
        self.assertEqual(result["status"]["state"], "TASK_STATE_WORKING")
        self.assertEqual(
            [c.args[0].history_length for c in self.client.get_task.await_args_list],
            [2, 2],
        )
        for field in ("id", "context_id"):
            with self.subTest(field=field):
                wrong = self.task(TaskState.TASK_STATE_COMPLETED, "foreign")
                setattr(wrong, field, "different")
                self.client.get_task.side_effect = [initial, wrong]
                with self.assertRaisesRegex(ValueError, "changed the task or context"):
                    await a2a_status(TASK, self.ctx, 1, history_length=2)

    async def test_full_stream_with_sufficient_history_uses_one_read(self):
        async def subscribe(_):
            yield StreamResponse(
                task=self.task(TaskState.TASK_STATE_COMPLETED, "first", "last")
            )

        self.client.subscribe = subscribe
        for limit, expected in ((1, ["last"]), (0, [])):
            with self.subTest(limit=limit):
                self.client.get_task.reset_mock()
                self.client.get_task.return_value = self.task(
                    TaskState.TASK_STATE_WORKING
                )
                result = await a2a_status(TASK, self.ctx, 1, history_length=limit)
                self.assertEqual(
                    [m["messageId"] for m in result.get("history", [])], expected
                )
                self.client.get_task.assert_awaited_once()

    async def test_quiet_stream_timing_out_keeps_one_complete_requested_snapshot(self):
        cancelled = asyncio.Event()
        initial = self.task(TaskState.TASK_STATE_SUBMITTED, "opening")

        async def subscribe(_):
            yield StreamResponse(task=self.task(TaskState.TASK_STATE_WORKING))
            await asyncio.Future()

        async def get(request):
            self.assertEqual(request.history_length, 3)
            if self.client.get_task.await_count == 1:
                return initial
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        self.client.subscribe = subscribe
        self.client.get_task.side_effect = get
        async with asyncio.timeout(2):
            result = await a2a_status(TASK, self.ctx, 1, history_length=3)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(result["status"]["state"], "TASK_STATE_SUBMITTED")
        self.assertEqual([m["messageId"] for m in result["history"]], ["opening"])

    async def test_rejects_explicit_foreign_history_identifiers(self):
        for field in ("task_id", "context_id"):
            task = self.task(TaskState.TASK_STATE_COMPLETED, "foreign")
            setattr(task.history[0], field, "other")
            self.client.get_task.return_value = task
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(
                    ValueError, "history for a different task or context"
                ),
            ):
                await a2a_status(TASK, self.ctx, history_length=1)


class AskTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Mock()
        self.discover = AsyncMock(return_value=self.client)
        self.ctx = SimpleNamespace(
            request_context=SimpleNamespace(lifespan_context=self.discover)
        )

    def respond(self, event):
        async def send(_request):
            yield event

        self.client.send_message = Mock(side_effect=send)

    async def test_followup_binds_opaque_ids_to_the_new_message(self):
        task = Task(
            id="task/a",
            context_id="team/a",
            status={"state": TaskState.TASK_STATE_INPUT_REQUIRED},
        )
        self.respond(SendMessageResponse(task=task))
        returned = await a2a_ask(
            "teal", "new-message", self.ctx, 1, task.id, task.context_id
        )
        self.assertEqual(returned["task"]["id"], "task/a")
        msg = self.client.send_message.call_args.args[0].message
        self.assertEqual(
            (msg.task_id, msg.context_id, msg.message_id),
            ("task/a", "team/a", "new-message"),
        )
        self.assertEqual(msg.parts[0].text, "teal")

    async def test_rejects_initial_response_bound_to_another_task_or_context(self):
        for wrong_task, wrong_context in (("other", "ctx"), ("task", "other")):
            for event in (
                SendMessageResponse(task=Task(id=wrong_task, context_id=wrong_context)),
                SendMessageResponse(
                    message=Message(task_id=wrong_task, context_id=wrong_context)
                ),
            ):
                with self.subTest(
                    response=event.WhichOneof("payload"),
                    id=wrong_task,
                    context=wrong_context,
                ):
                    self.respond(event)
                    with self.assertRaisesRegex(
                        ValueError, "different task or context"
                    ):
                        await a2a_ask(
                            "answer", "new-message", self.ctx, 1, "task", "ctx"
                        )
                    self.client.get_task.assert_not_called()

    async def test_direct_message_and_omitted_ids_are_preserved(self):
        reply = Message(
            message_id="reply", role=Role.ROLE_AGENT, parts=[Part(text="hello")]
        )
        self.respond(SendMessageResponse(message=reply))
        event = await a2a_ask("hi", "initial", self.ctx, wait_seconds=1)
        self.assertEqual(event["message"]["parts"], [{"text": "hello"}])
        sent = self.client.send_message.call_args.args[0].message
        self.assertEqual((sent.task_id, sent.context_id), ("", ""))
        reply.task_id, reply.context_id = "task", "ctx"
        self.respond(SendMessageResponse(message=reply))
        event = await a2a_ask("answer", "followup", self.ctx, task_id="task")
        self.assertEqual(event["message"]["contextId"], "ctx")
        self.assertEqual(
            self.client.send_message.call_args.args[0].message.context_id, ""
        )

    async def test_empty_explicit_identifiers_fail_before_discovery(self):
        for ids in (
            {"task_id": ""},
            {"task_id": " "},
            {"context_id": ""},
            {"context_id": "\t"},
        ):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                await a2a_ask("answer", "new-message", self.ctx, **ids)
        self.discover.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
