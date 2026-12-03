# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Check the portable bridge's bounded status observation."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from a2a.client.errors import A2AClientError
from a2a.types import Task, TaskState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters"))
from remote_mcp import wait_for_task


def snapshot(state, id="task"):
    return Task(id=id, status={"state": state})


class WaitTest(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_and_paused_states(self):
        client = AsyncMock()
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

        client = AsyncMock()
        client.get_task.side_effect = get
        self.assertIs(await wait_for_task(client, submitted, 1), working)
        self.assertTrue(cancelled.is_set())

    async def test_retries_disconnected_reads_and_propagates_denials(self):
        client = AsyncMock()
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
        client = AsyncMock()
        client.get_task.return_value = snapshot(TaskState.TASK_STATE_COMPLETED, "other")
        t = snapshot(TaskState.TASK_STATE_SUBMITTED)
        with self.assertRaises(ValueError):
            await wait_for_task(client, t, 1)
        client.get_task.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await wait_for_task(client, t, 1)


if __name__ == "__main__":
    unittest.main()
