# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Two Rust gateways, one real SDK subscription and a writer advancing between delta and read."""

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import ExitStack, aclosing, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from a2a_turns import get, local_pair, message, send, uid
from mcp import Client, StdioServerParameters
from mcp.server.mcpserver.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adapters"))
from remote_mcp import AgentOperations, a2a_ask, a2a_status, remote


async def case(binary, path, cleanup, operation, later, guarded):
    pair = local_pair(binary, None, path, cleanup)
    _, reader = pair.gateway(binary)
    _, writer = pair.gateway(binary)
    displayed = "Which sample?"
    q1 = q2 = previous = None
    uri, token = reader
    trace = []

    def custody():
        pair.cli(path / "origin", "sync")
        with closing(sqlite3.connect(path / "origin/state.db")) as db:
            continuations = db.execute("select count(*) from a2a_turns").fetchone()[0]
        delivered = {
            r["id"] for r in pair.cli(path / "dest", "inbox") if r["kind"] == "ask"
        }
        return continuations, delivered

    with patch.dict(
        os.environ, HANDOFF_AGENT_URL=uri.removesuffix("/a2a"), HANDOFF_A2A_TOKEN=token
    ):
        async with remote(None) as discover:
            network = await discover()
            assert network.subscribe is not None, (
                "build the streaming-capable local gateway"
            )

            async def subscribe(request):
                nonlocal q1, q2, previous
                async with aclosing(network.subscribe(request)) as stream:
                    async for event in stream:
                        kind = event.WhichOneof("payload")
                        if kind == "task":
                            root, context = event.task.id, event.task.context_id
                            rid, claim = pair.receive("look up the sample", root=root)
                            q1 = pair.respond(rid, claim, displayed, "input-required")
                        elif kind == "status_update":
                            # The exact decoded Q1 delta already reached this client. Interpose
                            # another real writer before the bridge can reconcile with GetTask.
                            assert event.status_update.status.message.message_id == q1
                            trace.append(q1)
                            other = message(
                                "advance Q1", taskId=root, contextId=context
                            )
                            assert send(writer, other)["result"]["task"]["id"] == root
                            rid, claim = pair.receive(
                                "advance Q1", root=root, parent=root
                            )
                            previous = rid
                            if later == "question":
                                q2 = pair.respond(
                                    rid, claim, displayed, "input-required"
                                )
                                assert q2 != q1
                            else:
                                pair.respond(rid, claim, "finished independently")
                        yield event

            async def observed(**options):
                verified = await discover(**options)
                return AgentOperations(
                    verified.send_message, verified.get_task, subscribe
                )

            ctx = SimpleNamespace(
                request_context=SimpleNamespace(lifespan_context=observed)
            )
            if operation == "status":
                first = send(writer, message("look up the sample"))["result"]["task"]
                returned = await a2a_status(first["id"], ctx, 4)
            else:
                returned = (await a2a_ask("look up the sample", uid(), ctx, 4))["task"]
            root, context = returned["id"], returned["contextId"]
            current = get(writer, root)["result"]
            assert trace == [q1] and q1 and returned == current
            if later == "question":
                assert current["status"]["message"]["messageId"] == q2
                assert current["status"]["message"]["parts"] == [{"text": displayed}]
            else:
                assert current["status"]["state"] == "TASK_STATE_COMPLETED"
                assert current["artifacts"][0]["parts"] == [
                    {"text": "finished independently"}
                ]

            before = custody()
            assert before[0] == 1 and len(before[1]) == 2
            if guarded:
                try:
                    await a2a_ask(
                        "old Q1 answer",
                        uid(),
                        ctx,
                        task_id=root,
                        context_id=context,
                        expected_question_id=q1,
                    )
                except ToolError as exc:
                    reason = (
                        "observed question is no longer open"
                        if q2
                        else "not waiting for input"
                    )
                    assert reason in str(exc)
                else:
                    raise AssertionError("old guarded response was accepted")
                assert custody() == before and get(writer, root)["result"] == current
                if q2:
                    await a2a_ask(
                        "fresh Q2 answer",
                        uid(),
                        ctx,
                        task_id=root,
                        context_id=context,
                        expected_question_id=q2,
                    )
                    rid, claim = pair.receive(
                        "fresh Q2 answer", root=root, parent=previous
                    )
                    pair.respond(rid, claim, "fresh answer committed")
                    after = custody()
                    assert after[0] == 2 and len(after[1] - before[1]) == 1
            else:
                assert q2
                await a2a_ask(
                    "old Q1 answer", uid(), ctx, task_id=root, context_id=context
                )
                rid, claim = pair.receive("old Q1 answer", root=root, parent=previous)
                pair.respond(rid, claim, "old answer applied to Q2")
                after = custody()
                assert after[0] == 2 and len(after[1] - before[1]) == 1
                assert get(writer, root)["result"]["artifacts"][0]["parts"] == [
                    {"text": "old answer applied to Q2"}
                ]


async def check_id_reuse(binary, path, cleanup):
    pair = local_pair(binary, None, path, cleanup)
    _, (url, token) = pair.gateway(binary)
    for stream in ("0", "1"):
        config = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "adapters/remote_mcp.py")],
            env={
                "HANDOFF_AGENT_URL": url.removesuffix("/a2a"),
                "HANDOFF_A2A_TOKEN": token,
                "HANDOFF_A2A_STREAM_SEND": stream,
            },
        )
        async with Client(config) as host:
            args = {"text": "check this record", "message_id": uid()}
            first = await host.call_tool("a2a_ask", args)
            assert not first.is_error
            root = json.loads(first.content[0].text)["task"]["id"]
            rid, claim = pair.receive(args["text"], root=root)
            pair.respond(rid, claim, "original result")
            args["wait_seconds"] = 1
            replay = await host.call_tool("a2a_ask", args)
            assert not replay.is_error
            task = json.loads(replay.content[0].text)["task"]
            assert task["id"] == root and task["artifacts"][0]["parts"] == [
                {"text": "original result"}
            ]
            changed = await host.call_tool(
                "a2a_ask", {**args, "text": "a different record"}
            )
            assert (
                changed.is_error
                and "message_id already belongs to a different message"
                in changed.content[0].text
            )
        pair.cli(path / "origin", "sync")
        incoming = {
            r["id"] for r in pair.cli(path / "dest", "inbox") if r["kind"] == "ask"
        }
        assert incoming == pair.seen
    print(
        "PASS exact retries and actionable ID conflicts on unary and streaming submits"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    binary = parser.parse_args().binary.resolve()
    with (
        tempfile.TemporaryDirectory(dir="/tmp", prefix="id-reuse-") as tmp,
        ExitStack() as cleanup,
    ):
        asyncio.run(check_id_reuse(binary, Path(tmp), cleanup))
    cases = [
        (operation, later, True)
        for operation in ("ask", "status")
        for later in ("question", "complete")
    ]
    cases.append(("ask", "question", False))
    for operation, later, guarded in cases:
        with (
            tempfile.TemporaryDirectory(dir="/tmp", prefix="turn-race-") as tmp,
            ExitStack() as cleanup,
        ):
            asyncio.run(case(binary, Path(tmp), cleanup, operation, later, guarded))
        print(
            f"PASS {operation}, peer advances to {later}, {'guarded' if guarded else 'unguarded control'}"
        )


if __name__ == "__main__":
    main()
