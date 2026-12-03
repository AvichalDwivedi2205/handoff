# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0","mcp==2.3.0","httpx==0.29.0"]
# ///
"""Cross-SDK compatibility and fault tests using fresh private profiles."""

import argparse
import asyncio
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest, TaskState
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
GOAL = "Return the receiver's test ticket."


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=5)


def wait_file(path):
    for _ in range(120):
        if path.exists():
            return
        time.sleep(0.05)
    raise AssertionError(f"missing {path.name}")


async def independent_agent(tmp):
    agent_script = tmp / "a2a_agent.mjs"
    shutil.copyfile(ROOT / "tests/a2a_agent.mjs", agent_script)
    agent = await asyncio.create_subprocess_exec(
        "node", agent_script, stdout=asyncio.subprocess.PIPE
    )
    try:
        remote_base = (
            (await asyncio.wait_for(agent.stdout.readline(), 10)).decode().strip()
        )
        assert remote_base.startswith("http://127.0.0.1:")
        external = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "adapters/remote_mcp.py")],
            env={"HANDOFF_AGENT_URL": remote_base},
        )
        async with (
            stdio_client(external) as (reader, writer),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()
            for extra in ({}, {"wait_seconds": 2}):
                challenge = secrets.token_hex(12)
                response = await session.call_tool(
                    "a2a_ask", {"text": challenge, "message_id": str(uuid.uuid4()), **extra}
                )
                assert not response.is_error, response
                message = json.loads(response.content[0].text)["message"]
                assert (
                    message["parts"][0]["text"] == "Independent agent received " + challenge
                )
        print(
            "PASS MCP bridge called a separate HTTP+JSON JavaScript SDK agent, receiving a direct message",
            flush=True,
        )
    finally:
        if agent.returncode is None:
            agent.terminate()
        await agent.wait()


async def run(opts, stack, tmp):
    origin, dest = tmp / "origin", tmp / "dest"

    def command(profile):
        binary = opts.peer_bin if profile == dest and opts.peer_bin else opts.bin
        return [binary.resolve(), "--home", profile]

    def cli(profile, *args):
        return json.loads(
            subprocess.check_output([*command(profile), *args], timeout=15)
        )

    source_key = cli(
        origin,
        "init",
        "--host",
        "python-service",
        "--thread",
        "gateway",
        "--project",
        tmp,
    )["public_key"]
    dest_key = cli(
        dest,
        "init",
        "--host",
        "custom.worker",
        "--thread",
        "isolated",
        "--project",
        tmp,
    )["public_key"]
    cli(
        origin,
        "pair",
        "--name",
        "worker",
        "--key",
        dest_key,
        "--via",
        f"socket:{dest}/peer.sock",
    )
    cli(
        dest,
        "pair",
        "--name",
        "source",
        "--key",
        source_key,
        "--via",
        f"socket:{origin}/peer.sock",
    )

    def start(profile, *args, env=None, stderr=None):
        proc = subprocess.Popen(
            [*command(profile), *args],
            env=env,
            stderr=stderr,
            stdout=subprocess.DEVNULL,
        )
        stack.callback(stop, proc)
        return proc

    token = secrets.token_hex(32)
    env = {**os.environ, "HANDOFF_A2A_TOKEN": token}

    def gateway(port=0, environment=env):
        proc = start(
            origin,
            "a2a",
            "--peer",
            "worker",
            "--listen",
            f"127.0.0.1:{port}",
            env=environment,
            stderr=subprocess.PIPE,
        )
        address = proc.stderr.readline().decode().strip()
        assert address.startswith("Handoff A2A listening on "), address
        return proc, "http://" + address.split()[-1]

    gateway_proc, base = gateway()
    port = base.split(":")[-1]
    auth = {"Authorization": "Bearer " + token, "A2A-Version": "1.0"}
    start(origin, "serve")
    wait_file(origin / "peer.sock")
    ticket = "ticket-" + secrets.token_hex(12)
    (dest / "ticket").write_text(ticket)
    wake = tmp / "wake"
    wake.write_text("""#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
event = json.load(sys.stdin)
assert event["version"] == 1 and event["session"] == "isolated" and event["host"] == "custom.worker"
assert set(event) == {"version","kind","host","session","peer","message_id","request_id"}
if event["kind"] == "request":
    dest = Path(os.environ["TEST_DEST"])
    cmd = [os.environ["TEST_HANDOFF"], "--home", str(dest)]
    peer, mid = event["peer"], event["message_id"]
    request = json.loads(subprocess.check_output(cmd + ["read",peer,mid]))
    assert request["message"]["goal"] == "Return the receiver's test ticket."
    subprocess.run(cmd + ["reply",peer,mid,(dest/"ticket").read_text()], check=True)
    with (dest/"events").open("a") as f: print(mid,file=f)
""")
    wake.chmod(0o700)
    msg_id = str(uuid.uuid4())
    message = {"messageId": msg_id, "role": "ROLE_USER", "parts": [{"text": GOAL}]}
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SendMessage",
        "params": {"message": message, "configuration": {"returnImmediately": True}},
    }
    async with httpx.AsyncClient(timeout=10, trust_env=False) as http:

        async def rpc(body, endpoint=base, headers=auth):
            return await http.post(endpoint + "/a2a", json=body, headers=headers)

        assert (await rpc(payload, headers={})).status_code == 401
        assert (
            await rpc(payload, headers={"Authorization": "Bearer " + token})
        ).json()["error"]["code"] == -32009
        assert (await rpc(payload, headers={**auth, "A2A-Version": "0.3"})).json()[
            "error"
        ]["code"] == -32009
        assert (
            await rpc(
                {**payload, "params": {"message": {**message, "parts": [{"data": {}}]}}}
            )
        ).json()["error"]["code"] == -32005
        async with httpx.AsyncClient(headers=auth, trust_env=False) as sdk_http:
            factory = ClientFactory(
                ClientConfig(httpx_client=sdk_http, streaming=False, polling=True)
            )
            client = await factory.create_from_url(base)
            request = SendMessageRequest(
                message=Message(
                    message_id=msg_id, role=Role.ROLE_USER, parts=[Part(text=GOAL)]
                )
            )
            event = anext(client.send_message(request))
            submitted = (await event).task
            assert submitted.status.state == TaskState.TASK_STATE_SUBMITTED
            initial_id = submitted.id
            retry = await asyncio.gather(*[rpc(payload) for _ in range(8)])
            assert all(r.json()["result"]["task"]["id"] == initial_id for r in retry)
            changed = {**message, "parts": [{"text": "Different content"}]}
            assert (await rpc({**payload, "params": {"message": changed}})).json()[
                "error"
            ]["code"] == -32602
            if opts.offline_timeout:
                timed_out = await http.post(
                    base + "/a2a",
                    json={**payload, "params": {"message": message}},
                    headers=auth,
                    timeout=55,
                )
                assert timed_out.status_code == 504
                assert timed_out.json()["error"]["data"]["taskId"] == initial_id
                print(
                    "PASS blocking offline send timed out with the original recoverable task ID",
                    flush=True,
                )
            stop(gateway_proc)
            _, resumed = gateway(port)
            assert resumed == base
            other_token = secrets.token_hex(32)
            _, other = gateway(environment={**env, "HANDOFF_A2A_TOKEN": other_token})
            lookup = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "GetTask",
                "params": {"id": initial_id},
            }
            assert (
                await rpc(
                    lookup,
                    other,
                    {"Authorization": "Bearer " + other_token, "A2A-Version": "1.0"},
                )
            ).json()["error"]["code"] == -32001
            assert not (dest / "events").exists()
            start(
                dest,
                "serve",
                "--notify-incoming",
                env={
                    **os.environ,
                    "HANDOFF_WAKE_ADAPTER": str(wake),
                    "TEST_DEST": str(dest),
                    "TEST_HANDOFF": str(command(dest)[0]),
                },
            )
            for _ in range(140):
                task = await client.get_task(GetTaskRequest(id=initial_id))
                if task.status.state == TaskState.TASK_STATE_COMPLETED:
                    break
                await asyncio.sleep(0.1)
            assert task.artifacts[0].parts[0].text == ticket
            wait_file(dest / "events")
            assert (dest / "events").read_text().splitlines() == [initial_id]
            print(
                "PASS Python A2A SDK, offline send, eight concurrent replays, restart, scoped access, exact reply and one wake",
                flush=True,
            )

        remote_env = {"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token}
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "adapters/remote_mcp.py")],
            env=remote_env,
        )
        async with (
            stdio_client(params) as (reader, writer),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()
            assert {t.name for t in (await session.list_tools()).tools} == {
                "a2a_ask",
                "a2a_status",
            }
            result = await session.call_tool(
                "a2a_ask", {"text": GOAL, "message_id": str(uuid.uuid4())}
            )
            assert not result.is_error, result
            task_id = json.loads(result.content[0].text)["task"]["id"]
            for _ in range(80):
                result = await session.call_tool("a2a_status", {"task_id": task_id})
                body = json.loads(result.content[0].text)
                if body["status"]["state"] == "TASK_STATE_COMPLETED":
                    break
                await asyncio.sleep(0.1)
            assert body["artifacts"][0]["parts"][0]["text"] == ticket
            waited = await session.call_tool(
                "a2a_ask", {"text": GOAL, "message_id": str(uuid.uuid4()), "wait_seconds": 5}
            )
            assert not waited.is_error, waited
            task = json.loads(waited.content[0].text)["task"]
            assert task["status"]["state"] == "TASK_STATE_COMPLETED"
            assert task["artifacts"][0]["parts"][0]["text"] == ticket
            invalid = await session.call_tool("a2a_status", {"task_id": task["id"], "wait_seconds": 46})
            assert invalid.is_error, invalid
        print(
            "PASS portable MCP-to-A2A bridge, discovery, ask and status through official Python clients",
            flush=True,
        )

        if opts.node_dir:
            js_folder = Path(
                stack.enter_context(tempfile.TemporaryDirectory(dir=opts.node_dir))
            )
            script = js_folder / "a2a_client.mjs"
            shutil.copyfile(ROOT / "tests/a2a_client.mjs", script)
            for op, identifier in [("get", initial_id), ("send", str(uuid.uuid4()))]:
                completed = json.loads(
                    await asyncio.to_thread(
                        subprocess.check_output,
                        ["node", script, base, op, identifier],
                        env=env,
                        timeout=15,
                    )
                )
                assert completed["status"]["state"] == "TASK_STATE_COMPLETED"
                assert completed["artifacts"][0]["parts"][0]["text"] == ticket
            print(
                "PASS JavaScript A2A SDK, resumed Python task and completed a separate blocking send",
                flush=True,
            )

            await independent_agent(js_folder)

        if opts.ssh_host:
            guest_code = """
import json,platform,sys,uuid,urllib.request
base,token,goal=json.load(sys.stdin)
payload={"jsonrpc":"2.0","id":1,"method":"SendMessage","params":{"message":{
    "messageId":str(uuid.uuid4()),"role":"ROLE_USER","parts":[{"text":goal}]}}}
request=urllib.request.Request(base+"/a2a",json.dumps(payload).encode(),
    {"Content-Type":"application/json","A2A-Version":"1.0","Authorization":"Bearer "+token})
with urllib.request.urlopen(request,timeout=20) as resp:
    print(json.dumps([platform.system(),json.load(resp)["result"]["task"]]))
"""
            opts_ssh = ["-F", opts.ssh_config] if opts.ssh_config else []
            cmd = [
                "ssh",
                *opts_ssh,
                "-T",
                "-o",
                "BatchMode=yes",
                "-o",
                "ExitOnForwardFailure=yes",
                "-R",
                f"127.0.0.1:{port}:127.0.0.1:{port}",
                "--",
                opts.ssh_host,
                shlex.join(["python3", "-I", "-c", guest_code]),
            ]
            system, task = json.loads(
                await asyncio.to_thread(
                    subprocess.check_output,
                    cmd,
                    input=json.dumps([base, token, GOAL]),
                    text=True,
                    timeout=30,
                )
            )
            assert task["artifacts"][0]["parts"][0]["text"] == ticket
            print(
                "PASS "
                + system
                + " guest submitted and received the exact answer over an SSH tunnel",
                flush=True,
            )

        if opts.claude:
            config = tmp / "mcp.json"
            config.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "handoff": {
                                "command": sys.executable,
                                "args": [str(ROOT / "adapters/remote_mcp.py")],
                                "env": remote_env,
                            }
                        }
                    }
                )
            )
            prompt = (
                'Use only the handoff MCP tools. Call a2a_ask with the text "'
                + GOAL
                + '" and message_id '
                + str(uuid.uuid4())
                + ". Call a2a_status until the task is completed. "
                "Return the exact ticket from the artifact. Do not guess."
            )
            before = len((dest / "events").read_text().splitlines())
            output = await asyncio.to_thread(
                subprocess.check_output,
                [
                    "claude",
                    "-p",
                    "--strict-mcp-config",
                    "--mcp-config",
                    config,
                    "--disable-slash-commands",
                    "--no-session-persistence",
                    "--tools",
                    "",
                    "--allowedTools",
                    "mcp__handoff__a2a_ask",
                    "mcp__handoff__a2a_status",
                    "--verbose",
                    "--output-format",
                    "stream-json",
                    "--",
                    prompt,
                ],
                cwd=tmp,
                timeout=120,
            )
            events = [json.loads(line) for line in output.splitlines()]
            used = {
                part.get("name")
                for event in events
                if event.get("type") == "assistant"
                for part in event.get("message", {}).get("content", [])
                if part.get("type") == "tool_use"
            }
            assert {"mcp__handoff__a2a_ask", "mcp__handoff__a2a_status"} <= used, used
            assert ticket in events[-1]["result"], events[-1].get("subtype")
            assert len((dest / "events").read_text().splitlines()) == before + 1
            print(
                "PASS Claude Code returned the exact receiver-only ticket via MCP and A2A",
                flush=True,
            )

        cli(origin, "revoke", "worker")
        for call in [lookup, payload]:
            assert (await rpc(call)).json()["error"]["code"] == -32001
        print(
            "PASS running gateway observed peer revocation on reads and sends",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", default=ROOT / "target/debug/handoff", type=Path)
    parser.add_argument(
        "--peer-bin",
        type=Path,
        help="use a different Handoff build on the receiving side",
    )
    parser.add_argument(
        "--node-dir", help="directory with npm-installed @a2a-js/sdk@1.3.0"
    )
    parser.add_argument(
        "--claude",
        action="store_true",
        help="also run one live Claude Code session using the configured account",
    )
    parser.add_argument(
        "--ssh-host", help="optional SSH alias for a separate Python 3 client"
    )
    parser.add_argument(
        "--ssh-config", help="optional path to an SSH client configuration"
    )
    parser.add_argument(
        "--client-only",
        action="store_true",
        help="exercise the portable bridge and independent agent without a Rust service",
    )
    parser.add_argument(
        "--offline-timeout",
        action="store_true",
        help="also exercise the 45-second blocking wait deadline",
    )
    options = parser.parse_args()
    if options.client_only:
        if not options.node_dir:
            parser.error("--client-only needs --node-dir")
        with tempfile.TemporaryDirectory(dir=options.node_dir) as folder:
            asyncio.run(independent_agent(Path(folder)))
        sys.exit(0)
    with tempfile.TemporaryDirectory(dir="/tmp") as folder, ExitStack() as stack:
        asyncio.run(run(options, stack, Path(folder)))
