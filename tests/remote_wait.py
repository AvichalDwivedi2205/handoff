# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Check the portable bridge's bounded status observation and task binding."""

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
from a2a.client.errors import A2AClientError
from a2a.types import Message, Part, Role, SendMessageResponse, Task, TaskState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters"))
from remote_mcp import a2a_ask, wait_for_task


def snapshot(state, id="task"):
    return Task(id=id, status={"state": state})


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
