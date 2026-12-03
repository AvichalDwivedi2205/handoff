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
import time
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
def provider(skills, *, unavailable=False, state=None):
    calls = []
    if state is None:
        state = {}
    observations = state.setdefault("observations", [])
    state.setdefault("headers", {"Cache-Control": "private, max-age=60"})

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, data, headers=None):
            body = json.dumps(data).encode()
            self.send_response(200)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            calls.append(("card", self.path))
            headers = state["headers"].copy()
            etag = self.headers.get("If-None-Match")
            modified = self.headers.get("If-Modified-Since")
            status = state.get("status", 200)
            if unavailable or self.headers.get("Authorization") != "Bearer " + KEY:
                status = 503
            if status == 200 and (
                (etag and etag == headers.get("ETag"))
                or (not etag and modified and modified == headers.get("Last-Modified"))
            ):
                status = 304
            observations.append(
                {"status": status, "if_none_match": etag, "if_modified_since": modified}
            )
            if delay := state.get("delay"):
                time.sleep(delay)
            if status != 200:
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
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
                },
                headers,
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


def host(base, selection="", *, script=SCRIPT):
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=[str(script)],
            env={
                "HANDOFF_AGENT_URL": base,
                "HANDOFF_A2A_TOKEN": KEY,
                "HANDOFF_A2A_SKILL_ID": selection,
            },
        )
    )


async def manifest(client):
    reply = await client.list_tools(cache_mode="bypass")
    return {tool.name: tool.model_dump(exclude_none=True) for tool in reply.tools}


class SkillTest(unittest.IsolatedAsyncioTestCase):
    async def assert_preflight(self, base, selection, expected):
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(SCRIPT),
            "--check",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={
                **os.environ,
                "HANDOFF_AGENT_URL": base,
                "HANDOFF_A2A_TOKEN": KEY,
                "HANDOFF_A2A_SKILL_ID": selection,
            },
        )
        stdout, stderr = await proc.communicate()
        self.assertEqual(
            json.loads(stdout),
            {
                "scope": "agent_card_discovery",
                "status": expected,
                "execution_requests": 0,
            },
        )
        self.assertEqual(
            proc.returncode, 0 if expected in {"selected", "unselected"} else 1
        )
        self.assertEqual(stderr, b"")

    async def test_operator_preflight_statuses_and_read_only_scope(self):
        selected = skill("records", "never-print-this-description")
        for entries, selection, down, expected in (
            ([selected], "records", False, "selected"),
            ([selected], "", False, "unselected"),
            ([selected], "recrods", False, "missing"),
            ([selected, selected], "records", False, "ambiguous"),
            ([skill("records", "   ")], "records", False, "empty_description"),
            ([skill("records", "é" * 2200)], "records", False, "too_large"),
            ([selected], "records", True, "unavailable"),
            ([selected], "", True, "unavailable"),
        ):
            with (
                self.subTest(expected=expected, selection=selection),
                provider(entries, unavailable=down) as (base, calls),
            ):
                await self.assert_preflight(base, selection, expected)
                self.assertEqual(calls, [("card", "/.well-known/agent-card.json")])

    async def test_operator_preflight_rejects_url_credentials_and_redirects(self):
        with (
            provider([]) as (other, other_calls),
            provider(
                [], state={"status": 302, "headers": {"Location": other + "/card"}}
            ) as (base, calls),
        ):
            await self.assert_preflight(
                base.replace("://", "://private:password@"), "records", "unavailable"
            )
            self.assertEqual(calls, [])
            await self.assert_preflight(base, "records", "unavailable")
            self.assertEqual(calls, [("card", "/.well-known/agent-card.json")])
            self.assertEqual(other_calls, [])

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

    async def test_conditional_revalidation_update_removal_denial_and_recovery(self):
        entries = [skill("records", "GRAMMAR-A")]
        state = {"headers": {"Cache-Control": "no-cache", "ETag": '"v1"'}}
        with provider(entries, state=state) as (base, calls):
            async with host(base + "/prefix/", "records") as client:

                async def guide():
                    return (await manifest(client))["a2a_ask"]["description"]

                self.assertIn("GRAMMAR-A", await guide())
                self.assertIn("GRAMMAR-A", await guide())
                entries[0] = skill("records", "GRAMMAR-B")
                state["headers"]["ETag"] = '"v2"'
                self.assertIn("GRAMMAR-B", await guide())
                entries.clear()
                state["headers"]["ETag"] = '"v3"'
                self.assertNotIn("Selected A2A skill", await guide())
                entries.append(skill("records", "GRAMMAR-C"))
                state["headers"]["ETag"] = '"v4"'
                self.assertIn("GRAMMAR-C", await guide())
                state["status"] = 403
                self.assertNotIn("Selected A2A skill", await guide())
                state["status"] = 200
                self.assertIn("GRAMMAR-C", await guide())
        self.assertEqual(
            [(r["status"], r["if_none_match"]) for r in state["observations"]],
            [
                (200, None),
                (304, '"v1"'),
                (200, '"v1"'),
                (200, '"v2"'),
                (200, '"v3"'),
                (403, '"v4"'),
                (200, None),
            ],
        )
        self.assertEqual(calls, [("card", "/prefix/.well-known/agent-card.json")] * 7)

    async def test_no_store_stale_age_and_last_modified(self):
        modified = "Wed, 21 Oct 2015 07:28:00 GMT"
        state = {"headers": {"Cache-Control": "no-store, max-age=300", "ETag": '"a"'}}
        with provider([skill("records", "GUIDE")], state=state) as (base, _):
            async with host(base, "records") as client:
                for _ in range(2):
                    self.assertIn(
                        "GUIDE", (await manifest(client))["a2a_ask"]["description"]
                    )
                state["headers"] = {
                    "Age": "100",
                    "Cache-Control": "max-age=60",
                    "Last-Modified": modified,
                }
                for _ in range(2):
                    self.assertIn(
                        "GUIDE", (await manifest(client))["a2a_ask"]["description"]
                    )
                state["headers"] = {
                    "Cache-Control": "max-age=60",
                    "Last-Modified": modified,
                }
                for _ in range(2):
                    self.assertIn(
                        "GUIDE", (await manifest(client))["a2a_ask"]["description"]
                    )
        self.assertEqual(
            [
                (r["status"], r["if_none_match"], r["if_modified_since"])
                for r in state["observations"]
            ],
            [(200, None, None)] * 3 + [(304, None, modified)] * 2,
        )

    async def test_wildcard_validator_and_quoted_extension_do_not_hide_changes(self):
        entries = [skill("records", "START")]
        state = {"headers": {"ETag": "*", "Cache-Control": 'example="a,max-age=600,b"'}}
        with provider(entries, state=state) as (base, calls):
            async with host(base, "records") as client:
                self.assertIn(
                    "START", (await manifest(client))["a2a_ask"]["description"]
                )
                entries[0] = skill("records", "CHANGE")
                self.assertIn(
                    "CHANGE", (await manifest(client))["a2a_ask"]["description"]
                )
            self.assertEqual(len(calls), 2)
            self.assertIsNone(state["observations"][-1]["if_none_match"])

    async def test_concurrent_lists_share_refresh_and_timeout_never_serves_stale(self):
        state = {"headers": {"ETag": '"v1"'}, "delay": 0.2}
        with provider([skill("records", "CURRENT")], state=state) as (base, calls):
            async with host(base, "records") as client:
                initial = await manifest(client)
                self.assertIn("CURRENT", initial["a2a_ask"]["description"])
                concurrent = await asyncio.gather(*(manifest(client) for _ in range(4)))
                self.assertEqual(concurrent, [initial] * 4)
                self.assertEqual(len(calls), 2)
                state["delay"] = 3
                self.assertNotIn(
                    "Selected A2A skill",
                    (await manifest(client))["a2a_ask"]["description"],
                )
                state["delay"] = 0
                self.assertEqual(initial, await manifest(client))
                self.assertIsNone(state["observations"][-1]["if_none_match"])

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

                async def send(request, proc=proc):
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
