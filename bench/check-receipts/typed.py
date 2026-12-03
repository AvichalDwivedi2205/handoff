# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""One typed read-only MCP, two backend implementations with identical public tools."""

import json
import os
import shutil
import uuid
from contextlib import asynccontextmanager

import httpx
from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

RAW = "https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0c8425436611d191869ce25d1d2b37eeed1a4b8d/adapters/remote_mcp.py"


@asynccontextmanager
async def setup(_):
    if os.environ["CHECK_ARM"] == "B":
        env = {
            k: os.environ[k]
            for k in (
                "HANDOFF_AGENT_URL",
                "HANDOFF_A2A_TOKEN",
                "HANDOFF_A2A_SKILL_ID",
                "UV_CACHE_DIR",
            )
        }
        async with Client(
            StdioServerParameters(
                command=shutil.which("uv"),
                args=["run", "--python", "3.12", "--script", RAW],
                env=env,
            )
        ) as client:

            async def read(ref):
                reply = await client.call_tool(
                    "a2a_ask", {"text": ref, "message_id": str(uuid.uuid4())}
                )
                if reply.is_error:
                    raise ToolError("Lookup rejected")
                return reply.structured_content or json.loads(reply.content[0].text)

            yield read
    else:
        async with httpx.AsyncClient(
            base_url=os.environ["HANDOFF_AGENT_URL"],
            headers={"Authorization": "Bearer " + os.environ["HANDOFF_A2A_TOKEN"]},
            trust_env=False,
        ) as http:

            async def read(ref):
                reply = await http.post("/read", json={"run_reference": ref})
                if not reply.is_success:
                    raise ToolError("Lookup rejected")
                return reply.json()

            yield read


server = MCPServer("CI checks", lifespan=setup, log_level="WARNING")


@server.tool()
async def get_check_result(run_reference: str, ctx: Context) -> dict:
    """Read a completed CI check by its bare run reference. Returns status, exit code, source revision, test name and receipt."""
    return await ctx.request_context.lifespan_context(run_reference)


if __name__ == "__main__":
    server.run(transport="stdio")
