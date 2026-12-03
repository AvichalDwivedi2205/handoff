# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Connect a stdio MCP host to one operator-selected A2A agent."""

import asyncio
import ipaddress
import os
from contextlib import asynccontextmanager
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.client.errors import A2AClientError, A2AClientTimeoutError
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict
from mcp.server.mcpserver import Context, MCPServer
from pydantic import Field

WaitSeconds = Annotated[int, Field(strict=True, ge=0, le=45)]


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

    async with httpx.AsyncClient(
        event_hooks={"request": [check_destination]},
        follow_redirects=False,
        trust_env=False,
        timeout=30,
    ) as http:
        factory = ClientFactory(
            ClientConfig(
                streaming=False,
                polling=True,
                httpx_client=http,
                accepted_output_modes=["text/plain"],
                supported_protocol_bindings=["JSONRPC", "HTTP+JSON"],
            )
        )
        client = None
        lock = asyncio.Lock()

        async def discover():
            nonlocal client
            async with lock:
                if client is None:
                    client = await factory.create_from_url(base)
                return client

        yield discover


server = MCPServer("Handoff remote", lifespan=remote, log_level="WARNING")


async def wait_for_task(client, task, seconds):
    """Keep the last confirmed snapshot if the optional observation times out."""
    pending = (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING)
    if not seconds or task.status.state not in pending:
        return task
    delay = 0.1
    task_id = task.id
    if not task_id:
        raise ValueError("Agent returned a pending task without an ID")
    try:
        async with asyncio.timeout(seconds):
            while task.status.state in pending:
                await asyncio.sleep(delay)
                delay = min(1, delay * 2)
                try:
                    updated = await client.get_task(GetTaskRequest(id=task_id))
                except (
                    httpx.NetworkError,
                    httpx.RemoteProtocolError,
                    httpx.TimeoutException,
                    A2AClientTimeoutError,
                ):
                    continue
                except A2AClientError as error:
                    # The SDK wraps HTTPX transport failures in this base class.
                    if isinstance(
                        error.__cause__, (httpx.NetworkError, httpx.RemoteProtocolError)
                    ):
                        continue
                    raise
                if updated.id != task_id or updated.context_id != task.context_id:
                    raise ValueError(
                        "Agent changed the task or context during the wait"
                    )
                task = updated
    except TimeoutError:
        pass
    return task


@server.tool()
async def a2a_ask(
    text: str,
    message_id: str,
    ctx: Context,
    wait_seconds: WaitSeconds = 0,
    task_id: str | None = None,
    context_id: str | None = None,
) -> dict:
    """Send a user message. For an input-required task, relay the question in status.message as the entire user-facing reply, verbatim, unless the user requested another format. Wait for the user's decision. To answer on the same task, supply its task_id, its returned context_id if available, and a fresh message_id. Reuse the message ID only for the same message. Optionally wait up to 45 seconds after acceptance."""
    if not text.strip() or not message_id.strip():
        raise ValueError("Both text and message_id are required")
    msg = Message(message_id=message_id, role=Role.ROLE_USER, parts=[Part(text=text)])
    for name, value in (("task_id", task_id), ("context_id", context_id)):
        if value is not None:
            if not value.strip():
                raise ValueError(f"{name} must be a nonempty identifier when supplied")
            setattr(msg, name, value)
    request = SendMessageRequest(message=msg)
    client = await ctx.request_context.lifespan_context()
    async for event in client.send_message(request):
        if event.HasField("task"):
            returned_id, returned_context = event.task.id, event.task.context_id
        elif event.HasField("message"):
            returned_id, returned_context = (
                event.message.task_id,
                event.message.context_id,
            )
        else:
            raise RuntimeError("Agent returned no task or message")
        if (task_id is not None and returned_id != task_id) or (
            context_id is not None and returned_context != context_id
        ):
            raise ValueError(
                "Agent returned a different task or context for this message"
            )
        if wait_seconds and event.HasField("task"):
            task = await wait_for_task(client, event.task, wait_seconds)
            return {"task": MessageToDict(task)}
        return MessageToDict(event)
    raise RuntimeError("Agent returned no task or message")


@server.tool()
async def a2a_status(task_id: str, ctx: Context, wait_seconds: WaitSeconds = 0) -> dict:
    """Read a task and its output artifacts. For an input-required task, relay the question in status.message as the entire user-facing reply, verbatim, unless the user requested another format. Wait for the user's decision. Optionally wait up to 45 seconds after the read for a pending task to advance."""
    client = await ctx.request_context.lifespan_context()
    task = await client.get_task(GetTaskRequest(id=task_id))
    if task.id != task_id:
        raise ValueError("Agent returned a different task ID")
    return MessageToDict(await wait_for_task(client, task, wait_seconds))


if __name__ == "__main__":
    origin(os.environ["HANDOFF_AGENT_URL"])
    server.run(transport="stdio")
