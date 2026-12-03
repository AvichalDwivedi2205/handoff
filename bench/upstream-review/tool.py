"""One scoped MCP tool, identical input and output contracts for both routes."""

import json
import os
import shlex
import subprocess
import sys
import uuid
from contextlib import asynccontextmanager

from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import Context, MCPServer


@asynccontextmanager
async def connection(_):
    op = os.environ["REVIEW_OP"]
    if os.environ["REVIEW_ROUTE"] == "handoff":
        config = StdioServerParameters(
            command=sys.executable,
            args=[os.environ["REVIEW_BRIDGE"]],
            env={
                "HANDOFF_AGENT_URL": os.environ["HANDOFF_AGENT_URL"],
                "HANDOFF_A2A_TOKEN": os.environ["HANDOFF_A2A_TOKEN"],
            },
        )
        async with Client(config) as client:

            async def run(revision, test):
                payload = {"id": op, "revision": revision, "test": test}
                result = await client.call_tool(
                    "a2a_ask",
                    {
                        "text": json.dumps(payload),
                        "message_id": str(uuid.uuid4()),
                        "wait_seconds": 35,
                    },
                )
                if result.is_error:
                    raise ValueError("gateway error")
                response = result.structured_content or json.loads(
                    result.content[0].text
                )
                task = response["task"]
                if task["status"]["state"] != "TASK_STATE_COMPLETED":
                    raise ValueError("worker result unavailable")
                return json.loads(task["artifacts"][0]["parts"][0]["text"])

            yield run
    else:
        import asyncio

        async def run(revision, test):
            root = os.environ["REVIEW_REMOTE"]
            command = shlex.join(["python3", root + "/upstream.py", root, "read"])
            cmd = [
                "ssh",
                "-T",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "ProxyCommand=false",
                "-S",
                os.environ["REVIEW_MASTER"],
                os.environ["REVIEW_HOST"],
                command,
            ]
            payload = {"id": op, "revision": revision, "test": test}
            result = await asyncio.to_thread(
                subprocess.run,
                cmd,
                input=json.dumps(payload),
                stdin=None,
                capture_output=True,
                text=True,
                timeout=35,
                check=True,
            )
            return json.loads(result.stdout)

        yield run


server = MCPServer("Linux checkout test", lifespan=connection, log_level="WARNING")


@server.tool()
async def run_checkout_test(revision: str, test: str, ctx: Context) -> dict:
    """Run the named pytest node on the enrolled humanize checkout at the specified full commit. Returns verdict, exit code, actual commit, test and verification code."""
    return await ctx.request_context.lifespan_context(revision, test)


if __name__ == "__main__":
    server.run(transport="stdio")
