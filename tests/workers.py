# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""Exercise the installed receiver through independent MCP client processes."""

import argparse
import asyncio
import hashlib
import json
import secrets
import subprocess
import sys
import tempfile
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adapters"))
from ready_worker import ExchangeFailed, drain_ready, work_once

TOOLS = {"handoff_claim", "handoff_renew", "handoff_release", "handoff_complete"}


def uid():
    return str(uuid.uuid4())


@asynccontextmanager
async def session(command, args, *, notice=False):
    params = StdioServerParameters(command=str(command), args=list(map(str, args)))
    async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
        await client.initialize()
        found = {t.name for t in (await client.list_tools()).tools}
        if notice:
            assert found == {"handoff_open_notice", "handoff_answer_notice"}
        else:
            assert found in (
                TOOLS,
                TOOLS | {"handoff_exchange"},
                TOOLS | {"handoff_exchange", "handoff_ready"},
            )
        yield client


async def call(client, name, key, *, error=False, **kwargs):
    response = await client.call_tool(
        "handoff_" + name, {"claim_id": key, **kwargs}, read_timeout_seconds=15
    )
    assert response.is_error == error, response.content
    return response.content[0].text if error else json.loads(response.content[0].text)


async def exchange(client, completions, capacity, *, error=False):
    res = await client.call_tool(
        "handoff_exchange",
        {"completions": completions, "capacity": capacity},
        read_timeout_seconds=15,
    )
    assert res.is_error == error, res.content
    return res.content[0].text if error else json.loads(res.content[0].text)


def check_equal(expected, actual):
    assert actual == expected, (expected, actual)


async def run(binary, size, workers, folder, offline_return, compat=None):
    profiles = {p: folder / p for p in ("source", "receiver", "other")}

    def command(p, *args):
        return [str(binary), "--home", str(profiles[p]), *map(str, args)]

    def cli(p, *args):
        return json.loads(subprocess.check_output(command(p, *args), timeout=10))

    keys = {
        p: cli(
            p, "init", "--host", "custom-runtime", "--thread", p, "--project", folder
        )["public_key"]
        for p in profiles
    }
    for p, peer in [
        ("receiver", "source"),
        ("source", "receiver"),
        ("receiver", "other"),
        ("other", "receiver"),
    ]:
        cli(
            p,
            "pair",
            "--name",
            peer,
            "--key",
            keys[peer],
            "--via",
            f"socket:{profiles[peer]}/peer.sock",
        )

    def worker(name, seconds=30, executable=None):
        cmd = command(
            "receiver",
            "worker",
            "--peer",
            "source",
            "--name",
            name,
            "--lease-seconds",
            seconds,
        )
        return session(executable or cmd[0], cmd[1:])

    def ask(p, text, *extra):
        return cli(p, "ask", "receiver", text, *extra)["id"]

    async def answer_at_origin(key, expected):
        for _ in range(160):
            result = cli("source", "status", key)["result_at_origin_connector"]
            if result:
                check_equal(expected, result["answer"])
                return
            await asyncio.sleep(0.05)
        raise AssertionError("reply never reached the source")

    async with AsyncExitStack() as stack:

        async def cleanup(proc):
            if proc.returncode is None:
                proc.terminate()
            await asyncio.wait_for(proc.wait(), 5)

        async def start_service(p):
            path = profiles[p]
            proc = await asyncio.create_subprocess_exec(
                *command(p, "serve"), stdout=asyncio.subprocess.DEVNULL
            )
            stack.push_async_callback(cleanup, proc)
            for _ in range(150):
                if (path / "peer.sock").exists():
                    break
                await asyncio.sleep(0.02)
            assert proc.returncode is None and (path / "peer.sock").exists()
            return proc

        services = {p: await start_service(p) for p in profiles}

        if compat:
            async with worker("previous-worker", executable=compat) as previous:
                assert (await call(previous, "claim", uid()))["state"] == "empty"
        hidden = ask("other", "private to a different grant")
        asset = folder / "small.txt"
        asset.write_text("attachment")
        restricted = ask("source", "private attachment", "--attach", asset)
        req = ask("source", "work one")
        old = uid()
        async with worker("one", 2) as one:
            tools = (await one.list_tools()).tools
            complete = next(t for t in tools if t.name == "handoff_complete")
            supports_exchange = any(t.name == "handoff_exchange" for t in tools)
            supports_next = "claim_next" in complete.input_schema["properties"]
            next_args = {"claim_next": True} if supports_next else {}
            if any(t.name == "handoff_ready" for t in tools):
                ready = await one.call_tool("handoff_ready", {})
                grant = json.loads(ready.content[0].text)
                assert grant == {
                    "peer": "source",
                    "peer_key": keys["source"],
                    "receiver_key": keys["receiver"],
                    "worker": "one",
                    "scope": "text_requests",
                }
                for unavailable in (hidden, restricted, uid()):
                    assert (await call(one, "claim", uid(), request_id=unavailable))[
                        "state"
                    ] == "empty"
                selected = ask("source", "later addressed notice")
                claim = uid()
                addressed = await call(one, "claim", claim, request_id=selected)
                assert addressed["request_id"] == selected
                assert (
                    await call(one, "claim", claim, request_id=selected)
                ) == addressed
                await call(one, "claim", claim, request_id=req, error=True)
                await call(one, "complete", claim, answer="only the selected notice")
                await answer_at_origin(selected, "only the selected notice")
                print(
                    "PASS live grant identity, exact notice selection, isolation and immutable claim replay",
                    flush=True,
                )
            first = await call(one, "claim", old)
            assert first["state"] == "held" and first["request_id"] == req
        async with worker("one", 2) as one, worker("two", 5) as two:
            # The original MCP process has exited completely.
            assert (await call(one, "claim", old)) == first
            await call(two, "complete", old, answer="wrong worker", error=True)
            await call(two, "ask", uid(), peer="other", goal="forbidden", error=True)
            await call(two, "inbox", uid(), error=True)
            await asyncio.sleep(0.3)
            renewed = await call(one, "renew", old)
            assert renewed["expires_at_ms"] > first["expires_at_ms"]
            assert (await call(two, "claim", uid()))["state"] == "empty"
            new = uid()
            replacement = await call(two, "claim", new, wait_seconds=5)
            assert replacement["request_id"] == req
            assert (await call(one, "claim", old))["state"] == "expired"
            await call(one, "complete", old, answer="late", error=True)
            assert (await call(two, "release", new))["state"] == "released"
            assert (await call(two, "release", new))["state"] == "released"
            await call(two, "complete", new, answer="released", error=True)
            final = uid()
            assert (await call(one, "claim", final))["request_id"] == req
            answer = secrets.token_hex(12)
            receipt = await call(one, "complete", final, answer=answer)
            assert receipt["state"] == "completed"
        async with worker("one") as one:
            assert (await call(one, "complete", final, answer=answer)) == receipt
            await call(one, "complete", final, answer="different", error=True)
            assert (await call(one, "claim", final)) == receipt
        await answer_at_origin(req, answer)
        print(
            "PASS lost claim response, renewal, expired and released worker fencing, completion replay after reconnect",
            flush=True,
        )

        if any(t.name == "handoff_ready" for t in tools):
            # These are independent CLI launches. Losing the reservation response must
            # leave the original request unopened and never schedule a second turn.
            prefix = ("worker", "--peer", "source", "--name", "listener")
            target = uid().upper()
            ask("source", "targeted notice", "--id", target)
            pending = ask("source", "second notice")

            def reserve():
                return cli(
                    "receiver", *prefix, "next-notice", "--host", "custom-runtime"
                )

            def snapshot(rid):
                return cli("source", "status", rid, "--observe-peer")[
                    "peer_observation"
                ]["stage"]

            def hidden_snapshot(rid):
                result = subprocess.run(
                    command("source", "status", rid, "--observe-peer"),
                    capture_output=True,
                    timeout=5,
                )
                assert result.returncode != 0 and not result.stdout.strip()

            hidden_snapshot(target)
            cli("receiver", "observation-access", "source", "enable")
            assert snapshot(target) == "stored"
            notices = await asyncio.gather(
                *(asyncio.to_thread(reserve) for _ in range(3))
            )
            assert sum(n["state"] == "reserved" for n in notices) == 1
            assert sum(n["state"] == "needs_attention" for n in notices) == 2
            assert all(n["request_id"] == target for n in notices)
            assert reserve() == {"state": "needs_attention", "request_id": target}
            assert cli(
                "receiver",
                "worker",
                "--peer",
                "other",
                "--name",
                "unrelated",
                "next-notice",
                "--host",
                "custom-runtime",
            ) == {"state": "needs_attention", "request_id": None}
            assert snapshot(target) == "wake_reserved"
            cli("receiver", *prefix, "attention", target)
            assert snapshot(target) == "needs_attention"
            original = cli("receiver", "inbox", "--id", target)[0]
            assert (
                original["notification"] == "receiver_needs_attention"
                and not original["opened_locally"]
            )
            config = cli("receiver", *prefix, "--for-notice", target, "--print-config")[
                "mcpServers"
            ]["handoff_receiver"]
            async with session(config["command"], config["args"], notice=True) as bound:
                for name, args in [
                    ("handoff_claim", {"claim_id": uid()}),
                    ("handoff_open_notice", {"id": pending}),
                    ("handoff_answer_notice", {"answer": "premature"}),
                ]:
                    assert (await bound.call_tool(name, args)).is_error
                opened = await bound.call_tool("handoff_open_notice", {})
                assert json.loads(opened.content[0].text)["request_id"] == target
                assert snapshot(target) == "needs_attention"
                args = {"answer": "selected"}
                assert not (
                    await bound.call_tool("handoff_answer_notice", args)
                ).is_error
                assert not (
                    await bound.call_tool("handoff_answer_notice", args)
                ).is_error
                assert (
                    await bound.call_tool(
                        "handoff_answer_notice", {"answer": "changed"}
                    )
                ).is_error
            assert (
                cli("receiver", *prefix, "claim-status", target)["state"] == "completed"
            )
            assert not cli("receiver", "inbox", "--id", pending)[0]["opened_locally"]
            assert snapshot(target) == "reply_committed"
            assert reserve()["request_id"] == pending
            assert (
                cli("receiver", *prefix, "park-notice", pending)["state"]
                == "parked_by_operator"
            )
            assert reserve()["state"] == "empty"
            assert snapshot(pending) == "parked"
            cli("receiver", "observation-access", "source", "disable")
            hidden_snapshot(target)
            cli("receiver", "reply", "source", pending, "clean up fixture")
            await answer_at_origin(target, "selected")
            print(
                "PASS concurrent notice reservation, unopened inspection, scoped MCP tools, exact mixed-case ID and completion replay",
                flush=True,
            )

        if "state" in complete.input_schema["properties"]:
            question = ask("source", "owner needs a detail")
            cli(
                "receiver",
                "reply",
                "source",
                question,
                "Which one?",
                "--state",
                "input-required",
            )
            status = cli("source", "status", question, "--wait-seconds", "3")
            assert status["wait_outcome"] == "input_required"
            assert status["result_at_origin_connector"]["text"] == "Which one?"
            request = ask("source", "cancel this specific notice")
            prefix = ("worker", "--peer", "source", "--name", "typed-notice")
            config = cli(
                "receiver", *prefix, "--for-notice", request, "--print-config"
            )["mcpServers"]["handoff_receiver"]
            async with session(config["command"], config["args"], notice=True) as bound:
                assert not (await bound.call_tool("handoff_open_notice", {})).is_error
                args = {"state": "canceled", "answer": "Declined."}
                assert (
                    await bound.call_tool(
                        "handoff_answer_notice", dict(args, id=question)
                    )
                ).is_error
                first = await bound.call_tool("handoff_answer_notice", args)
                repeated = await bound.call_tool("handoff_answer_notice", args)
                assert not first.is_error and first.content == repeated.content
                assert (
                    await bound.call_tool(
                        "handoff_answer_notice", {"answer": "Declined."}
                    )
                ).is_error
            status = cli("source", "status", request, "--wait-seconds", "3")
            assert status["wait_outcome"] == "canceled"
            assert status["result_at_origin_connector"]["text"] == "Declined."
            print(
                "PASS owner question and scoped notice cancellation, same-state replay and changed-state fencing",
                flush=True,
            )

        # Drop the entire response stream, then kill the worker as soon as the
        # independent inbox reports a durable reply. The new client knows only its claim ID.
        req = ask("source", "discard both acknowledgements")
        successor_req = (
            ask("source", "next after disconnect") if supports_next else None
        )
        lost_id = uid()
        answer = secrets.token_hex(12)
        blind = await asyncio.create_subprocess_exec(
            *command("receiver", "worker", "--peer", "source", "--name", "loss-test"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
        )
        try:
            frames = [
                {
                    "id": 0,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "loss-test", "version": "1"},
                    },
                },
                {"method": "notifications/initialized"},
                {
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "handoff_claim",
                        "arguments": {"claim_id": lost_id},
                    },
                },
                {
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "handoff_complete",
                        "arguments": {
                            "claim_id": lost_id,
                            "answer": answer,
                            **next_args,
                        },
                    },
                },
            ]
            for frame in frames:
                blind.stdin.write(
                    (json.dumps({"jsonrpc": "2.0", **frame}) + "\n").encode()
                )
            await blind.stdin.drain()
            for _ in range(100):
                entry = next(x for x in cli("receiver", "inbox") if x["id"] == req)
                if entry["reply_id"]:
                    break
                await asyncio.sleep(0.02)
            assert entry["reply_id"]
        finally:
            if blind.returncode is None:
                blind.kill()
            await blind.wait()
        async with worker("loss-test") as recovered:
            await call(
                recovered,
                "complete",
                lost_id,
                answer="different",
                error=True,
                **next_args,
            )
            receipt = await call(
                recovered, "complete", lost_id, answer=answer, **next_args
            )
            assert (
                receipt["reply_id"] == entry["reply_id"]
                and receipt["request_id"] == req
            )
            if supports_next:
                successor = receipt["next"]
                assert (
                    successor["state"] == "held"
                    and successor["request_id"] == successor_req
                )
                assert (
                    await call(
                        recovered, "complete", lost_id, answer=answer, claim_next=True
                    )
                    == receipt
                )
                key = successor["claim_id"]
                done = await call(
                    recovered, "complete", key, answer="second", claim_next=True
                )
                assert done["next"] == {"state": "empty"}
                later = ask("source", "arrived after empty")
                assert (
                    await call(
                        recovered, "complete", key, answer="second", claim_next=True
                    )
                    == done
                )
                replay = await call(
                    recovered, "complete", lost_id, answer=answer, claim_next=True
                )
                assert (
                    replay["next"]["state"] == "completed"
                    and replay["next"]["claim_id"] == key
                )
                available = await call(recovered, "claim", uid())
                assert available["request_id"] == later
                await call(recovered, "complete", available["claim_id"], answer="third")
                await answer_at_origin(successor_req, "second")
                await answer_at_origin(later, "third")
        await answer_at_origin(req, answer)
        print(
            (
                "PASS lost completion response and restarted worker recovered the original reply and successor; empty replay stayed empty"
                if supports_next
                else "PASS original reply recovered after worker restart"
            ),
            flush=True,
        )

        async with worker("alpha") as alpha, worker("beta") as beta:
            rid = ask("source", "one job")
            a, b = uid(), uid()
            ca, cb = await asyncio.gather(
                call(alpha, "claim", a), call(beta, "claim", b)
            )
            assert sorted([ca["state"], cb["state"]]) == ["empty", "held"]
            active, k = (alpha, a) if ca["state"] == "held" else (beta, b)
            # The local owner can answer a request that was claimed by a worker.
            cli("receiver", "reply", "source", rid, "operator resolved")
            await call(active, "complete", k, answer="obsolete", error=True)
            assert (await call(active, "claim", k))["state"] == "answered_elsewhere"
            await answer_at_origin(rid, "operator resolved")

        if supports_exchange:
            # A dropped acknowledgement reserves two successors. Resume with a
            # fresh MCP process, then require a replacement before releasing the slow job.
            goals = ["bootstrap", "blocked", "quick", "replacement"]
            ready_ids = [ask("source", goal) for goal in goals]
            released = asyncio.Event()
            active = 0
            peak = 0

            async def execute(item):
                nonlocal active, peak
                goal = item["message"]["goal"]
                active += 1
                peak = max(peak, active)
                try:
                    if goal == "blocked":
                        await asyncio.wait_for(released.wait(), 10)
                    if goal == "replacement":
                        # The first fast reply is already committed, while its sibling waits.
                        await answer_at_origin(ready_ids[2], "done quick")
                        released.set()
                    return "done " + goal
                finally:
                    active -= 1

            async with worker("ready-worker") as client:

                class LoseExchangeResponse:
                    async def call_tool(self, name, arguments):
                        response = await client.call_tool(name, arguments)
                        if name == "handoff_exchange":
                            assert not response.is_error
                            raise ConnectionResetError("discard committed response")
                        return response

                try:
                    await work_once(
                        LoseExchangeResponse(), execute, claim_id=uid(), slots=2
                    )
                except ExchangeFailed as failure:
                    assert isinstance(failure.__cause__, ConnectionResetError)
                    manifest = failure.arguments
                else:
                    raise AssertionError("lost exchange went unreported")

            async with worker("ready-worker") as client:

                async def submit(completions, capacity):
                    return await exchange(client, completions, capacity)

                replay = await submit(**manifest)
                assert [r["request_id"] for r in replay["next"]] == ready_ids[1:3]
                assert await drain_ready(replay["next"], execute, submit, slots=2) == 3
                assert peak == 2 and active == 0 and released.is_set()
                terminal = await submit(**manifest)
                assert (
                    await drain_ready(terminal["next"], execute, submit, slots=2) == 0
                )
                assert await work_once(client, execute, claim_id=uid(), slots=2) == 0
            for key, goal in zip(ready_ids, goals, strict=True):
                await answer_at_origin(key, "done " + goal)
            print(
                "PASS ready worker reconnected after lost acknowledgement and refilled a free slot while a sibling was blocked",
                flush=True,
            )

            requests = [ask("source", f"batch {i}") for i in range(6)]
            async with worker("batch-owner") as owner, worker("other-worker") as other:
                keys = [uid(), uid()]
                for i, key in enumerate(keys):
                    assert (await call(owner, "claim", key))["request_id"] == requests[
                        i
                    ]
                answers = [
                    {"claim_id": k, "answer": f"done {i}"} for i, k in enumerate(keys)
                ]
                await exchange(other, answers, 4, error=True)
                await exchange(
                    owner,
                    [answers[0], {"claim_id": uid(), "answer": "unknown"}],
                    4,
                    error=True,
                )
                await exchange(owner, [answers[0], answers[0]], 4, error=True)
                await exchange(owner, answers, 5, error=True)
                await exchange(owner, answers, -1, error=True)
                await exchange(owner, [], 4, error=True)
                await exchange(owner, answers * 3, 4, error=True)
                assert (await call(owner, "claim", keys[0]))["state"] == "held"

            # An external worker commits and loses its response. Only persisted arguments
            # and the original worker name are available to the replacement process.
            blind = await asyncio.create_subprocess_exec(
                *command(
                    "receiver", "worker", "--peer", "source", "--name", "batch-owner"
                ),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
            )
            try:
                for frame in [
                    {
                        "id": 0,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "batch-test", "version": "1"},
                        },
                    },
                    {"method": "notifications/initialized"},
                    {
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "handoff_exchange",
                            "arguments": {"completions": answers, "capacity": 4},
                        },
                    },
                ]:
                    blind.stdin.write(
                        (json.dumps({"jsonrpc": "2.0", **frame}) + "\n").encode()
                    )
                await blind.stdin.drain()
                await answer_at_origin(requests[1], "done 1")
            finally:
                if blind.returncode is None:
                    blind.kill()
                await blind.wait()

            async with worker("batch-owner") as a, worker("batch-owner") as b:
                after, again = await asyncio.gather(
                    exchange(a, answers, 4), exchange(b, answers, 4)
                )
                assert after == again
                assert [c["request_id"] for c in after["completed"]] == requests[:2]
                assert [c["request_id"] for c in after["next"]] == requests[2:]
                assert len({c["claim_id"] for c in after["next"]}) == 4
                await exchange(a, list(reversed(answers)), 4, error=True)
                await exchange(a, answers, 3, error=True)
                await exchange(
                    a, [answers[0], {**answers[1], "answer": "changed"}], 4, error=True
                )
                follow = [
                    {"claim_id": c["claim_id"], "answer": "batch result"}
                    for c in after["next"]
                ]
                # Zero capacity commits a batch while leaving waiting work available.
                later = ask("source", "later job")
                assert (await exchange(a, follow, 0))["next"] == []
                assert (await exchange(b, follow, 0))["next"] == []
                replay = await exchange(a, answers, 4)
                assert all(
                    c["state"] == "completed" and "message" not in c
                    for c in replay["next"]
                )
                last = await call(a, "claim", uid())
                assert last["request_id"] == later
                empty_args = [{"claim_id": last["claim_id"], "answer": "last"}]
                assert (await exchange(a, empty_args, 4))["next"] == []
                another = ask("source", "after empty")
                assert (await exchange(b, empty_args, 4))["next"] == []
                item = await call(b, "claim", uid())
                assert item["request_id"] == another
                await call(b, "complete", item["claim_id"], answer="done")
            for rid in requests[2:]:
                await answer_at_origin(rid, "batch result")
            print(
                "PASS lost batch response, concurrent replay, immutable reservation, wrong worker and all-or-nothing validation",
                flush=True,
            )

            async with worker("leased-batch", 1) as a, worker("reassign") as b:
                jobs = [ask("source", f"lease fence {i}") for i in range(3)]
                first = await call(a, "claim", uid())
                args = [{"claim_id": first["claim_id"], "answer": "leased"}]
                original = await exchange(a, args, 2)
                assert [r["request_id"] for r in original["next"]] == jobs[1:]
                await asyncio.sleep(1.1)
                expired = await exchange(a, args, 2)
                assert all(
                    r["state"] == "expired" and "message" not in r
                    for r in expired["next"]
                )
                await exchange(
                    a,
                    [
                        {"claim_id": r["claim_id"], "answer": "late"}
                        for r in original["next"]
                    ],
                    0,
                    error=True,
                )
                for rid in jobs[1:]:
                    active = await call(b, "claim", uid())
                    assert active["request_id"] == rid
                    await call(b, "complete", active["claim_id"], answer="reassigned")
                cli(
                    "receiver",
                    "worker-access",
                    "--peer",
                    "source",
                    "--name",
                    "leased-batch",
                    "disable",
                )
                await exchange(a, args, 2, error=True)
                print(
                    "PASS expired batch leases were reassigned; a suspended worker could not replay a batch",
                    flush=True,
                )

        expected = {}
        for _ in range(size):
            goal = secrets.token_hex(12)
            expected[ask("source", goal)] = hashlib.sha256(goal.encode()).hexdigest()
        first_id = next(iter(expected))
        snapshot = cli("receiver", "inbox")
        assert len(snapshot) == 100 and first_id not in {
            item["id"] for item in snapshot
        }
        if offline_return:
            await cleanup(services["source"])
        observed = []
        async with AsyncExitStack() as children:
            clients = [
                await children.enter_async_context(
                    worker(f"pool-{i}", executable=compat if i % 3 == 1 else None)
                )
                for i in range(workers)
            ]

            async def drain_batch(client):
                first = await call(client, "claim", uid())
                items = [] if first["state"] == "empty" else [first]
                while items:
                    answers = []
                    for item in items:
                        rid = item["request_id"]
                        assert item["state"] == "held" and rid not in {
                            hidden,
                            restricted,
                        }
                        observed.append(rid)
                        answers.append(
                            {
                                "claim_id": item["claim_id"],
                                "answer": hashlib.sha256(
                                    item["message"]["goal"].encode()
                                ).hexdigest(),
                            }
                        )
                    result = await exchange(client, answers, 4)
                    assert [r["claim_id"] for r in result["completed"]] == [
                        r["claim_id"] for r in answers
                    ]
                    items = result["next"]

            async def drain(client, ask_next):
                item = await call(client, "claim", uid())
                while item["state"] != "empty":
                    k = item["claim_id"]
                    rid = item["request_id"]
                    assert item["state"] == "held" and rid not in {hidden, restricted}
                    observed.append(rid)
                    answer = hashlib.sha256(
                        item["message"]["goal"].encode()
                    ).hexdigest()
                    args = {"claim_next": True} if ask_next else {}
                    completed = await call(client, "complete", k, answer=answer, **args)
                    assert completed["state"] == "completed"
                    item = (
                        completed["next"]
                        if ask_next
                        else await call(client, "claim", uid())
                    )

            # Check FIFO from the worker's queue before introducing concurrency.
            k = uid()
            assert (await call(clients[0], "claim", k))["request_id"] == first_id
            await call(clients[0], "release", k)
            await asyncio.gather(
                *(
                    (
                        drain_batch(client)
                        if supports_exchange and i % 3 == 0
                        else drain(client, supports_next and i % 2 == 0)
                    )
                    for i, client in enumerate(clients)
                )
            )
            assert len(observed) == size and set(observed) == set(expected)
            if offline_return:
                assert (
                    cli("source", "status", first_id)["result_at_origin_connector"]
                    is None
                )
                await start_service("source")
            for rid, digest in expected.items():
                await answer_at_origin(rid, digest)
            if offline_return:
                print(
                    f"PASS sender listener offline throughout processing; {size} queued replies arrived after restart",
                    flush=True,
                )
            isolated = ask("source", "selective suspension")
            key = uid()
            assert (await call(clients[0], "claim", key))["request_id"] == isolated

            def access(action):
                return cli(
                    "receiver",
                    "worker-access",
                    "--peer",
                    "source",
                    "--name",
                    "pool-0",
                    action,
                )

            assert access("disable")["released_claims"] == 1
            assert access("disable")["released_claims"] == 0
            await call(clients[0], "renew", key, error=True)
            async with worker("substitute") as sub:
                taken = uid()
                assert (await call(sub, "claim", taken))["request_id"] == isolated
                await call(sub, "complete", taken, answer="substitute")
            access("enable")
            await call(clients[0], "claim", uid(), error=True)
            async with worker("pool-0") as resumed:
                assert (await call(resumed, "claim", key))["state"] == "revoked"
                assert (await call(resumed, "claim", uid()))["state"] == "empty"
            await answer_at_origin(isolated, "substitute")
            active_worker = await children.enter_async_context(worker("peer-revoke"))
            pending = ask("source", "revoke test")
            k = uid()
            assert (await call(active_worker, "claim", k))["request_id"] == pending
            cli("receiver", "revoke", "source")
            await call(active_worker, "complete", k, answer="revoked", error=True)
            await call(clients[0], "claim", k, error=True)
        print(
            f"PASS {size}/{size} distinct exact replies with {workers} concurrent MCP workers; oldest item recovered beyond the 100-item display",
            flush=True,
        )
        print(
            "PASS peer isolation, attachment exclusion, owner override, selective suspension, re-enable fencing and peer revocation",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, default=ROOT / "target/debug/handoff")
    parser.add_argument(
        "--compat-bin",
        type=Path,
        help="initialize worker tables and run a subset of pool workers with the previous binary",
    )
    parser.add_argument("--size", type=int, default=128)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument(
        "--offline-return",
        action="store_true",
        help="stop the sender listener while workers complete the backlog",
    )
    args = parser.parse_args()
    if args.size <= 100 or not 1 <= args.workers <= 32:
        parser.error("size must exceed 100 and workers must be 1–32")
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        asyncio.run(
            run(
                args.bin.resolve(),
                args.size,
                args.workers,
                Path(tmp),
                args.offline_return,
                args.compat_bin.resolve() if args.compat_bin else None,
            )
        )
