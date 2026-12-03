# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Connect a stdio MCP host to one operator-selected A2A agent."""

import asyncio
import ipaddress
import os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict
from mcp.server.mcpserver import Context, MCPServer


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


@server.tool()
async def a2a_ask(text: str, message_id: str, ctx: Context) -> dict:
    """Send a text handoff to the configured agent. Use a fresh message ID per logical request and retain the returned task ID for status."""
    if not text.strip() or not message_id.strip():
        raise ValueError("Both text and message_id are required")
    request = SendMessageRequest(
        message=Message(
            message_id=message_id, role=Role.ROLE_USER, parts=[Part(text=text)]
        )
    )
    client = await ctx.request_context.lifespan_context()
    async for event in client.send_message(request):
        return MessageToDict(event)
    raise RuntimeError("Agent returned no task or message")


@server.tool()
async def a2a_status(task_id: str, ctx: Context) -> dict:
    """Read the configured agent's current task state and output artifacts."""
    client = await ctx.request_context.lifespan_context()
    return MessageToDict(await client.get_task(GetTaskRequest(id=task_id)))


if __name__ == "__main__":
    origin(os.environ["HANDOFF_AGENT_URL"])
    server.run(transport="stdio")
