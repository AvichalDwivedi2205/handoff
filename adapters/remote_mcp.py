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
                if updated.id != task_id:
                    raise ValueError(
                        "Agent returned a different task ID during the wait"
                    )
                task = updated
    except TimeoutError:
        pass
    return task


@server.tool()
async def a2a_ask(
    text: str, message_id: str, ctx: Context, wait_seconds: WaitSeconds = 0
) -> dict:
    """Send one text request. Use a fresh message ID per logical request. Optionally wait up to 45 seconds after task acceptance for an answer or a request for input. A pending task can be checked by ID."""
    if not text.strip() or not message_id.strip():
        raise ValueError("Both text and message_id are required")
    request = SendMessageRequest(
        message=Message(
            message_id=message_id, role=Role.ROLE_USER, parts=[Part(text=text)]
        )
    )
    client = await ctx.request_context.lifespan_context()
    async for event in client.send_message(request):
        if wait_seconds and event.HasField("task"):
            task = await wait_for_task(client, event.task, wait_seconds)
            return {"task": MessageToDict(task)}
        return MessageToDict(event)
    raise RuntimeError("Agent returned no task or message")


@server.tool()
async def a2a_status(task_id: str, ctx: Context, wait_seconds: WaitSeconds = 0) -> dict:
    """Read a task and its output artifacts. Optionally wait up to 45 seconds after that read for a pending task to advance to an answer or a request for input."""
    client = await ctx.request_context.lifespan_context()
    task = await client.get_task(GetTaskRequest(id=task_id))
    if task.id != task_id:
        raise ValueError("Agent returned a different task ID")
    return MessageToDict(await wait_for_task(client, task, wait_seconds))


if __name__ == "__main__":
    origin(os.environ["HANDOFF_AGENT_URL"])
    server.run(transport="stdio")
