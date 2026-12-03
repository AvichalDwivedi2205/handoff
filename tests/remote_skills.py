# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Exercise MCP discovery against separately served A2A Agent Cards."""

import asyncio
import json
import os
import sys
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp import Client, StdioServerParameters

SCRIPT = Path(__file__).resolve().parents[1] / "adapters" / "remote_mcp.py"
KEY = "fixture-bearer"


def skill(id, description):
    return {
        "id": id,
        "name": id,
        "description": description,
        "tags": ["lookup"],
        "examples": ["item-42"],
    }


@contextmanager
def provider(skills, *, unavailable=False):
    calls = []

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            calls.append(("card", self.path))
            if unavailable or self.headers.get("Authorization") != "Bearer " + KEY:
                self.send_error(503)
                return
            self.reply(
                {
                    "name": "Records",
                    "description": "Independent receiver",
                    "version": "1",
                    "supportedInterfaces": [
                        {
                            "url": base + "/a2a",
                            "protocolVersion": "1.0",
                            "protocolBinding": "JSONRPC",
                        }
                    ],
                    "capabilities": {},
                    "defaultInputModes": ["text/plain"],
                    "defaultOutputModes": ["text/plain"],
                    "skills": skills,
                }
            )

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.headers.get("Authorization") == "Bearer " + KEY
            calls.append((data["method"], data["params"]["message"]["parts"]))
            self.reply(
                {
                    "jsonrpc": "2.0",
                    "id": data["id"],
                    "result": {
                        "task": {
                            "id": "task-1",
                            "contextId": "context-1",
                            "status": {"state": "TASK_STATE_COMPLETED"},
                        }
                    },
                }
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Peer) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield base, calls
        finally:
            server.shutdown()
            thread.join()


def host(base, selection=""):
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=[str(SCRIPT)],
            env={
                "HANDOFF_AGENT_URL": base,
                "HANDOFF_A2A_TOKEN": KEY,
                "HANDOFF_A2A_SKILL_ID": selection,
            },
        )
    )


async def manifest(client):
    reply = await client.list_tools()
    return {tool.name: tool.model_dump(exclude_none=True) for tool in reply.tools}


class SkillTest(unittest.IsolatedAsyncioTestCase):
    async def test_selected_skill_only_changes_listing_and_reuses_card(self):
        chosen = skill("records", "Start with a bare item reference.")
        other = skill("calendar", "Calendar-only-sentinel.")
        with provider([other, chosen]) as (base, calls):
            async with host(base) as ordinary:
                generic = await manifest(ordinary)
            self.assertEqual(calls, [])
            async with host(base, "records") as selected:
                published = await manifest(selected)
                self.assertEqual(published, await manifest(selected))
                self.assertEqual(calls, [("card", "/.well-known/agent-card.json")])
                self.assertEqual(set(published), {"a2a_ask", "a2a_status"})
                self.assertEqual(published["a2a_status"], generic["a2a_status"])
                desc = published["a2a_ask"].pop("description")
                prefix = (
                    generic["a2a_ask"].pop("description")
                    + "\n\nSelected A2A skill (application-supplied input documentation): "
                )
                self.assertTrue(desc.startswith(prefix), desc)
                self.assertEqual(
                    json.loads(desc.removeprefix(prefix)),
                    {
                        "id": chosen["id"],
                        "description": chosen["description"],
                        "examples": chosen["examples"],
                    },
                )
                self.assertEqual(published["a2a_ask"], generic["a2a_ask"])
                result = await selected.call_tool(
                    "a2a_ask", {"text": "item-99", "message_id": "fresh"}
                )
                self.assertFalse(result.is_error)
            self.assertEqual(
                calls,
                [
                    ("card", "/.well-known/agent-card.json"),
                    ("SendMessage", [{"text": "item-99"}]),
                ],
            )

    async def test_missing_duplicate_oversized_and_unavailable_still_list(self):
        selected = skill("records", "Example.")
        for skills, down in (
            ([], False),
            ([selected, selected], False),
            ([skill("records", "é" * 4100)], False),
            ([], True),
        ):
            with (
                self.subTest(skills=len(skills), down=down),
                provider(skills, unavailable=down) as (base, calls),
            ):
                async with host(base, "records") as client:
                    tools = await manifest(client)
                    self.assertNotIn(
                        "Selected A2A skill", tools["a2a_ask"]["description"]
                    )
                    self.assertEqual(calls, [("card", "/.well-known/agent-card.json")])

    async def test_classic_mcp_clients_see_the_same_multilingual_guide(self):
        for version in ("2025-06-18", "2025-11-25"):
            with (
                self.subTest(version=version),
                provider([skill("records", "Usar sólo el identificador.")]) as (
                    base,
                    calls,
                ),
            ):
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    str(SCRIPT),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    env={
                        **os.environ,
                        "HANDOFF_AGENT_URL": base,
                        "HANDOFF_A2A_TOKEN": KEY,
                        "HANDOFF_A2A_SKILL_ID": "records",
                    },
                )

                async def send(request):
                    proc.stdin.write(
                        json.dumps({"jsonrpc": "2.0", **request}).encode() + b"\n"
                    )
                    await proc.stdin.drain()
                    if "id" in request:
                        reply = json.loads(
                            await asyncio.wait_for(proc.stdout.readline(), 8)
                        )
                        self.assertEqual(reply["id"], request["id"])
                        return reply["result"]

                try:
                    hello = await send(
                        {
                            "method": "initialize",
                            "id": 1,
                            "params": {
                                "protocolVersion": version,
                                "capabilities": {},
                                "clientInfo": {"name": "classic", "version": "1"},
                            },
                        }
                    )
                    self.assertEqual(hello["protocolVersion"], version)
                    await send({"method": "notifications/initialized"})
                    for rid in (2, 3):
                        tools = (
                            await send(
                                {"method": "tools/list", "id": rid, "params": {}}
                            )
                        )["tools"]
                        ask = next(t for t in tools if t["name"] == "a2a_ask")
                        self.assertIn("Usar sólo el identificador.", ask["description"])
                        self.assertEqual(
                            ask["description"].count("Selected A2A skill"), 1
                        )
                    self.assertEqual(calls, [("card", "/.well-known/agent-card.json")])
                finally:
                    proc.stdin.close()
                    await asyncio.wait_for(proc.wait(), 8)

    async def test_simultaneous_origins_keep_descriptions_independent(self):
        async def read(base):
            async with host(base, "records") as client:
                return (await manifest(client))["a2a_ask"]["description"]

        with (
            provider([skill("records", "LEFT-ONLY")]) as (left, _),
            provider([skill("records", "RIGHT-ONLY")]) as (right, _),
        ):
            a, b = await asyncio.gather(read(left), read(right))
            self.assertIn("LEFT-ONLY", a)
            self.assertNotIn("RIGHT-ONLY", a)
            self.assertIn("RIGHT-ONLY", b)
            self.assertNotIn("LEFT-ONLY", b)


if __name__ == "__main__":
    unittest.main()
