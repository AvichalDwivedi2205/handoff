# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0","a2a-sdk==1.4.0","httpx==0.29.0"]
# ///
"""A2A sender to a dedicated remote worker and back, using pre-paired disposable profiles."""

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import tempfile
import uuid
from pathlib import Path

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def run(args):
    binargs = [str(args.bin.resolve()), "--home", str(args.origin.resolve())]
    env = {
        **os.environ,
        "HANDOFF_SSH_CONFIG": str(args.ssh_config.resolve()),
        "HANDOFF_A2A_TOKEN": secrets.token_hex(32),
    }
    ssh = [
        "-T",
        "-F",
        str(args.ssh_config.resolve()),
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "--",
        args.worker_host,
    ]
    gateway = await asyncio.create_subprocess_exec(
        *binargs,
        "a2a",
        "--peer",
        args.peer,
        "--listen",
        "127.0.0.1:0",
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )

    async def cli(*cmd):
        return await asyncio.to_thread(
            subprocess.check_output, [*binargs, *cmd], env=env, timeout=20
        )

    try:
        line = (await asyncio.wait_for(gateway.stderr.readline(), 10)).decode()
        assert line.startswith("Handoff A2A listening on "), line
        base = "http://" + line.split()[-1]
        async with httpx.AsyncClient(
            headers={"Authorization": "Bearer " + env["HANDOFF_A2A_TOKEN"]},
            trust_env=False,
        ) as http:
            client = await ClientFactory(
                ClientConfig(httpx_client=http, streaming=False, polling=True)
            ).create_from_url(base)

            async def submit():
                ticket = secrets.token_hex(12)
                request = SendMessageRequest(
                    message=Message(
                        message_id=str(uuid.uuid4()),
                        role=Role.ROLE_USER,
                        parts=[Part(text="Reply with this ticket exactly: " + ticket)],
                    )
                )
                event = await anext(client.send_message(request))
                assert event.task.id
                await cli("sync")
                return event.task.id, ticket

            async def verify(task_id, ticket):
                await cli("collect", task_id)
                result = await client.get_task(GetTaskRequest(id=task_id))
                assert result.artifacts[0].parts[0].text == ticket

            task_id, ticket = await submit()
            params = StdioServerParameters(command="ssh", args=ssh)
            claim_id = str(uuid.uuid4())

            async def worker_call(session, tool, **kw):
                res = await session.call_tool(
                    "handoff_" + tool, {"claim_id": claim_id, **kw}
                )
                assert not res.is_error, res.content
                return json.loads(res.content[0].text)

            async with stdio_client(params) as (r, w), ClientSession(r, w) as worker:
                await worker.initialize()
                assert {t.name for t in (await worker.list_tools()).tools} == {
                    "handoff_claim",
                    "handoff_renew",
                    "handoff_release",
                    "handoff_complete",
                }
                first = await worker_call(worker, "claim", wait_seconds=5)
                assert first["request_id"] == task_id
            async with stdio_client(params) as (r, w), ClientSession(r, w) as worker:
                await worker.initialize()
                replay = await worker_call(worker, "claim")
                assert replay == first
                answer = replay["message"]["goal"].split()[-1]
                assert (await worker_call(worker, "complete", answer=answer))[
                    "state"
                ] == "completed"
            await verify(task_id, ticket)
            print(
                "PASS A2A task received by a scoped MCP worker over SSH, reclaimed after disconnect, exact answer collected at origin",
                flush=True,
            )

            if args.claude:
                task_id, ticket = await submit()
                with tempfile.TemporaryDirectory() as directory:
                    conf = Path(directory) / "mcp.json"
                    conf.write_text(
                        json.dumps(
                            {"mcpServers": {"work": {"command": "ssh", "args": ssh}}}
                        )
                    )
                    prompt = (
                        "Use handoff_claim with claim_id "
                        + str(uuid.uuid4())
                        + ". Read the task, follow its ticket instruction, then call handoff_complete with the same claim_id "
                        "and your answer. Report the ticket after completion."
                    )
                    cmd = [
                        "claude",
                        "-p",
                        "--strict-mcp-config",
                        "--mcp-config",
                        str(conf),
                        "--tools",
                        "",
                        "--allowedTools",
                        "mcp__work__handoff_claim",
                        "mcp__work__handoff_complete",
                        "--disable-slash-commands",
                        "--no-session-persistence",
                        "--verbose",
                        "--output-format",
                        "stream-json",
                        "--",
                        prompt,
                    ]
                    output = await asyncio.to_thread(
                        subprocess.check_output, cmd, cwd=directory, timeout=120
                    )
                events = [json.loads(line) for line in output.splitlines()]
                tools = {
                    p.get("name")
                    for e in events
                    if e.get("type") == "assistant"
                    for p in e.get("message", {}).get("content", [])
                    if p.get("type") == "tool_use"
                }
                assert {
                    "mcp__work__handoff_claim",
                    "mcp__work__handoff_complete",
                } <= tools
                assert ticket in events[-1]["result"]
                await verify(task_id, ticket)
                print(
                    "PASS Claude Code claimed the remote task and committed its exact ticket back to the A2A sender",
                    flush=True,
                )
    finally:
        if gateway.returncode is None:
            gateway.terminate()
        await gateway.wait()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--bin",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "target/release/handoff",
    )
    p.add_argument(
        "--origin",
        type=Path,
        required=True,
        help="dedicated test origin with an outbound peer route",
    )
    p.add_argument("--peer", required=True)
    p.add_argument(
        "--worker-host",
        required=True,
        help="dedicated SSH alias with an owner-configured worker command",
    )
    p.add_argument("--ssh-config", type=Path, required=True)
    p.add_argument(
        "--claude", action="store_true", help="also use a live Claude Code model turn"
    )
    asyncio.run(run(p.parse_args()))
