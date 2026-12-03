# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Official A2A Python SDK control for this settled-task-only comparison."""

import os
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import GetTaskRequest, TaskState
from google.protobuf.json_format import MessageToDict
from mcp.server.mcpserver import Context, MCPServer
from pydantic import Field


@asynccontextmanager
async def lifespan(_):
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + os.environ["HANDOFF_A2A_TOKEN"]},
        trust_env=False,
    ) as http:
        client = await ClientFactory(
            ClientConfig(httpx_client=http, streaming=False, polling=False)
        ).create_from_url(os.environ["HANDOFF_AGENT_URL"])
        yield client


server = MCPServer("direct", lifespan=lifespan)
WaitSeconds = Annotated[int, Field(strict=True, ge=0, le=45)]
HistoryLength = Annotated[
    int,
    Field(
        strict=True,
        ge=0,
        le=2_147_483_647,
        description="Maximum recent messages to return. Zero omits history. Omit to use the agent's default.",
    ),
]


@server.tool()
async def a2a_status(
    task_id: str,
    ctx: Context,
    wait_seconds: WaitSeconds = 0,
    history_length: HistoryLength | None = None,
) -> dict:
    """Read a task, its output artifacts and recent message history. Optionally wait up to 45 seconds after that read for a pending task to advance to an answer or a request for input."""
    task = await ctx.request_context.lifespan_context.get_task(
        GetTaskRequest(id=task_id, history_length=history_length)
    )
    if task.id != task_id or task.status.state != TaskState.TASK_STATE_COMPLETED:
        raise ValueError("This benchmark control expects a completed fixture task")
    return MessageToDict(task)


if __name__ == "__main__":
    server.run()
