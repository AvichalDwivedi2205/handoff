# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Connect a stdio MCP host to one operator-selected A2A agent."""

import asyncio
import ipaddress
import os
from collections.abc import Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, replace
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from a2a.client import A2ACardResolver, ClientCallContext, ClientConfig, ClientFactory
from a2a.client.errors import A2AClientError, A2AClientTimeoutError
from a2a.types import (
    GetTaskRequest,
    Message,
    Part,
    Role,
    SendMessageRequest,
    SubscribeToTaskRequest,
    TaskState,
)
from a2a.utils.errors import (
    MethodNotFoundError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from google.protobuf.json_format import MessageToDict
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

QUESTION_BINDING = "https://github.com/AvichalDwivedi2205/handoff/blob/main/extensions/question-binding-v1.md"
ExpectedQuestion = Annotated[
    str,
    Field(
        min_length=1,
        max_length=512,
        description="The status.message.messageId the user answered. Requires an endpoint advertising question binding. A stale answer is rejected.",
    ),
]
WaitSeconds = Annotated[int, Field(strict=True, ge=0, le=45)]
PENDING = (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING)
INTERRUPTED = (
    httpx.NetworkError,
    httpx.RemoteProtocolError,
    httpx.TimeoutException,
    A2AClientTimeoutError,
)


@dataclass(frozen=True)
class AgentOperations:
    send_message: Callable
    get_task: Callable
    subscribe: Callable | None


def origin(url):
    parsed = urlsplit(url)
    if (
        parsed.username is not None
        or parsed.password is not None
        or not parsed.hostname
    ):
        raise ValueError(
            "An absolute agent URL without embedded credentials is required"
        )
    try:
        local = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        local = parsed.hostname == "localhost"
    if parsed.scheme != "https" and not (local and parsed.scheme == "http"):
        raise ValueError("Use HTTPS or an HTTP loopback tunnel")
    return (
        parsed.scheme,
        parsed.hostname,
        parsed.port or (443 if parsed.scheme == "https" else 80),
    )


@asynccontextmanager
async def remote(_server):
    base = os.environ["HANDOFF_AGENT_URL"]
    trusted = origin(base)
    token = os.environ.get("HANDOFF_A2A_TOKEN")

    async def check_destination(request):
        if origin(str(request.url)) != trusted:
            raise ValueError(
                "Discovered interface is outside the configured agent origin"
            )
        if token:
            request.headers["authorization"] = f"Bearer {token}"

    async def check_activation(response):
        if (
            response.request.headers.get("a2a-extensions") == QUESTION_BINDING
            and response.is_success
        ):
            active = (
                uri.strip()
                for uri in response.headers.get("a2a-extensions", "").split(",")
            )
            if QUESTION_BINDING not in active:
                raise ToolError(
                    "Endpoint did not acknowledge question binding. Read the original task before retrying the identical guarded message."
                )

    async with httpx.AsyncClient(
        event_hooks={"request": [check_destination], "response": [check_activation]},
        follow_redirects=False,
        trust_env=False,
        timeout=30,
    ) as http:
        config = ClientConfig(
            streaming=False,
            polling=True,
            httpx_client=http,
            accepted_output_modes=["text/plain"],
            supported_protocol_bindings=["JSONRPC", "HTTP+JSON"],
        )
        client = None
        supported = set()
        lock = asyncio.Lock()

        async def discover(*, require_binding=False):
            nonlocal client, supported
            async with lock:
                if client is None:
                    card = await A2ACardResolver(http, base).get_agent_card()
                    unary = ClientFactory(config).create(card)
                    # In the SDK, enabling streaming also changes the *send* operation.
                    # Only the subscription client may use that mode.
                    subscribe = None
                    if card.capabilities.streaming:
                        stream = ClientFactory(replace(config, streaming=True)).create(
                            card
                        )
                        subscribe = stream.subscribe
                    client = AgentOperations(
                        unary.send_message, unary.get_task, subscribe
                    )
                    supported = {ext.uri for ext in card.capabilities.extensions}
                if require_binding and QUESTION_BINDING not in supported:
                    raise ToolError(
                        "This endpoint does not advertise question binding. The guarded decision was not sent."
                    )
                return client

        yield discover


server = MCPServer("Handoff remote", lifespan=remote, log_level="WARNING")


def check_route(returned_id, returned_context, task_id, context_id):
    if returned_id != task_id or returned_context != context_id:
        raise ValueError("Agent changed the task or context during the wait")


@asynccontextmanager
async def tolerate_interruption():
    try:
        yield
    except INTERRUPTED:
        pass
    except A2AClientError as error:
        # The transport wraps HTTPX connection failures in the SDK's base error.
        if not isinstance(error.__cause__, INTERRUPTED):
            raise


async def observe_subscription(client, task, deadline):
    """Follow one stream. Only an early loss of delivery is eligible for resubscription."""
    task_id, context_id = task.id, task.context_id
    try:
        async with (
            asyncio.timeout_at(deadline),
            tolerate_interruption(),
            aclosing(client.subscribe(SubscribeToTaskRequest(id=task_id))) as stream,
        ):
            async for event in stream:
                kind = event.WhichOneof("payload")
                if kind == "task":
                    updated = event.task
                    check_route(updated.id, updated.context_id, task_id, context_id)
                    task = updated
                    if task.status.state not in PENDING:
                        return task, "full_snapshot"
                elif kind in ("status_update", "artifact_update"):
                    updated = getattr(event, kind)
                    check_route(
                        updated.task_id, updated.context_id, task_id, context_id
                    )
                    if kind == "status_update" and updated.status.state not in PENDING:
                        return task, "final_delta"
                else:
                    raise ValueError("Unexpected event on the task subscription")
    except TimeoutError:
        return task, "deadline"
    except (UnsupportedOperationError, MethodNotFoundError):
        return task, "unsupported"
    return task, "interrupted"


async def read_current(client, task):
    async with tolerate_interruption():
        updated = await client.get_task(GetTaskRequest(id=task.id))
        check_route(updated.id, updated.context_id, task.id, task.context_id)
        return updated
    return None


async def wait_for_task(client, task, seconds):
    """Return complete snapshots and bound every optional read to a single deadline."""
    if not seconds or task.status.state not in PENDING:
        return task
    if not task.id:
        raise ValueError("Agent returned a pending task without an ID")
    clock = asyncio.get_running_loop()
    deadline = clock.time() + seconds
    try:
        async with asyncio.timeout_at(deadline):
            if client.subscribe is not None:
                # Leave enough time for one authoritative GetTask on a quiet stream.
                stream_deadline = deadline - min(0.25, seconds / 10)
                for _ in range(2):
                    task, reason = await observe_subscription(
                        client, task, stream_deadline
                    )
                    if reason == "full_snapshot":
                        return task
                    current = await read_current(client, task)
                    if current is not None:
                        task = current
                        if task.status.state not in PENDING or reason == "final_delta":
                            return task
                    if reason == "deadline" or clock.time() >= stream_deadline:
                        return task
                    if current is None or reason != "interrupted":
                        break
            delay = 0.1
            while task.status.state in PENDING:
                await asyncio.sleep(delay)
                delay = min(1, delay * 2)
                current = await read_current(client, task)
                if current is not None:
                    task = current
    except TimeoutError:
        pass
    return task


async def bound_task(client, task_id, context_id):
    call = ClientCallContext(service_parameters={"A2A-Extensions": QUESTION_BINDING})
    snapshot = await client.get_task(GetTaskRequest(id=task_id), context=call)
    if snapshot.id != task_id or (
        context_id is not None and snapshot.context_id != context_id
    ):
        raise ToolError(
            "Preflight returned a different task or context. The decision was not sent."
        )
    return snapshot, call


def user_message(text, message_id, task_id=None, context_id=None):
    if not text.strip() or not message_id.strip():
        raise ValueError("Both text and message_id are required")
    msg = Message(message_id=message_id, role=Role.ROLE_USER, parts=[Part(text=text)])
    for name, value in (("task_id", task_id), ("context_id", context_id)):
        if value is not None:
            if not value.strip():
                raise ValueError(f"{name} must be a nonempty identifier when supplied")
            setattr(msg, name, value)
    return msg


async def submit_message(client, msg, wait_seconds, *, binding=None):
    if binding is None:
        events = client.send_message(SendMessageRequest(message=msg))
    else:
        call, expected_question_id = binding
        msg.metadata.update(
            {QUESTION_BINDING: {"expectedQuestionMessageId": expected_question_id}}
        )
        msg.extensions.append(QUESTION_BINDING)
        events = client.send_message(SendMessageRequest(message=msg), context=call)
    try:
        async for event in events:
            if event.HasField("task"):
                returned_id, returned_context = event.task.id, event.task.context_id
            elif event.HasField("message"):
                returned_id, returned_context = (
                    event.message.task_id,
                    event.message.context_id,
                )
            else:
                raise RuntimeError("Agent returned no task or message")
            if (msg.task_id and returned_id != msg.task_id) or (
                msg.context_id and returned_context != msg.context_id
            ):
                raise ValueError(
                    "Agent returned a different task or context for this message"
                )
            if wait_seconds and event.HasField("task"):
                task = await wait_for_task(client, event.task, wait_seconds)
                return {"task": MessageToDict(task)}
            return MessageToDict(event)
    except UnsupportedOperationError as exc:
        # Expose these two actionable protocol outcomes to the calling harness.
        # Other upstream error text remains outside the MCP tool response.
        if exc.message in {
            "The observed question is no longer open; retrieve the task",
            "This task is not waiting for input",
        }:
            raise ToolError(exc.message) from exc
        raise
    raise RuntimeError("Agent returned no task or message")


@server.tool()
async def a2a_ask(
    text: str,
    message_id: str,
    ctx: Context,
    wait_seconds: WaitSeconds = 0,
    task_id: str | None = None,
    context_id: str | None = None,
    expected_question_id: ExpectedQuestion | None = None,
) -> dict:
    """Send a user message. To answer a task's question, supply its task_id, its returned context_id if available, and a fresh message_id for the answer. Reuse the message ID only for the same message. Optionally wait up to 45 seconds after acceptance."""
    msg = user_message(text, message_id, task_id, context_id)
    discover = ctx.request_context.lifespan_context
    if expected_question_id is None:
        return await submit_message(await discover(), msg, wait_seconds)
    if not task_id or not expected_question_id.strip():
        raise ValueError(
            "A guarded answer needs the existing task ID and question message ID"
        )
    client = await discover(require_binding=True)
    _, call = await bound_task(client, task_id, context_id)
    return await submit_message(
        client, msg, wait_seconds, binding=(call, expected_question_id)
    )


@server.tool()
async def a2a_status(task_id: str, ctx: Context, wait_seconds: WaitSeconds = 0) -> dict:
    """Read a task and its output artifacts. Optionally wait up to 45 seconds after that read for a pending task to advance to an answer or a request for input."""
    return await read_status(task_id, ctx, wait_seconds, start_tool="a2a_ask")


async def read_status(task_id, ctx, wait_seconds, *, start_tool):
    client = await ctx.request_context.lifespan_context()
    try:
        task = await client.get_task(GetTaskRequest(id=task_id))
    except TaskNotFoundError as error:
        raise ToolError(
            "No accessible A2A task has that ID. Use a2a_status for a task ID returned by the agent. "
            f"To send a new request or an application record reference, use {start_tool} with a fresh message_id."
        ) from error
    if task.id != task_id:
        raise ValueError("Agent returned a different task ID")
    return MessageToDict(await wait_for_task(client, task, wait_seconds))


if __name__ == "__main__":
    origin(os.environ["HANDOFF_AGENT_URL"])
    server.run(transport="stdio")
