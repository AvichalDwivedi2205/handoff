"""Digest executor shared by local stdio and the SSH benchmark."""

import asyncio
import hashlib
import json
import sys
import uuid
from types import SimpleNamespace


async def worker(
    proc, on_claim, gate=None, mode="separate", rtt_ms=0, ready_policy=None
):
    seq = 0

    async def exchange(*calls):
        nonlocal seq
        ids = []
        frames = []
        for method, params in calls:
            seq += 1
            ids.append(seq)
            frames.append(
                json.dumps(
                    {"jsonrpc": "2.0", "id": seq, "method": method, "params": params}
                ).encode()
                + b"\n"
            )
        if rtt_ms:
            await asyncio.sleep(rtt_ms / 2000)
        proc.stdin.writelines(frames)
        await proc.stdin.drain()
        replies = {}
        for _ in calls:
            line = await proc.stdout.readline()
            if not line:
                raise EOFError("worker endpoint closed")
            response = json.loads(line)
            result = response["result"]
            if result.get("isError"):
                raise ValueError(result["content"])
            replies[response["id"]] = result
        if rtt_ms:
            await asyncio.sleep(rtt_ms / 2000)
        return [replies[i] for i in ids]

    def tool(name, **arguments):
        return "tools/call", {"name": "handoff_" + name, "arguments": arguments}

    def claim(wait=5):
        return tool("claim", claim_id=str(uuid.uuid4()), wait_seconds=wait)

    def body(response):
        return json.loads(response["content"][0]["text"])

    async def answer(item):
        text = item["message"]["goal"]
        if text.startswith("slow40:"):
            await asyncio.sleep(0.040)
        if gate:
            gate.with_suffix(".started").touch()
            while not gate.exists():
                await asyncio.sleep(0.01)
        return hashlib.sha256(text.encode()).hexdigest()

    async def finish_group(answers, capacity):
        if mode in ("window4", "window-ready"):
            calls = [tool("complete", **args) for args in answers] + [
                claim(0) for _ in range(capacity)
            ]
            responses = [body(r) for r in await exchange(*calls)]
            return {
                "completed": responses[: len(answers)],
                "next": [r for r in responses[len(answers) :] if r["state"] != "empty"],
            }
        return body(
            (await exchange(tool("exchange", completions=answers, capacity=capacity)))[
                0
            ]
        )

    async def observed_answer(item):
        on_claim(item["message"]["goal"])
        return await answer(item)

    await exchange(
        (
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "bench", "version": "1"},
            },
        )
    )
    proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    items = []
    while True:
        if not items:
            first = body((await exchange(claim()))[0])
            if first["state"] == "empty":
                continue
            if mode in ("ready4", "window-ready"):
                await ready_policy([first], observed_answer, finish_group)
                continue
            items = [first]
        for item in items:
            if item["state"] != "held":
                raise ValueError(item["state"])
            on_claim(item["message"]["goal"])
        if mode == "barrier4":
            texts = await asyncio.gather(*(answer(item) for item in items))
        else:
            texts = [await answer(item) for item in items]
        answers = [
            {"claim_id": item["claim_id"], "answer": text}
            for item, text in zip(items, texts, strict=True)
        ]
        if mode in ("exchange1", "exchange4", "barrier4", "window4"):
            result = await finish_group(answers, 1 if mode == "exchange1" else 4)
            completed, items = result["completed"], result["next"]
        elif mode == "pipelined":
            done, next_item = [
                body(r) for r in await exchange(tool("complete", **answers[0]), claim())
            ]
            completed, items = (
                [done],
                [next_item] if next_item["state"] != "empty" else [],
            )
        elif mode == "claim-next":
            done = body(
                (await exchange(tool("complete", **answers[0], claim_next=True)))[0]
            )
            completed, items = (
                [done],
                [done["next"]] if done["next"]["state"] != "empty" else [],
            )
        else:
            completed, items = (
                [body((await exchange(tool("complete", **answers[0])))[0])],
                [],
            )
        if [r["claim_id"] for r in completed] != [
            a["claim_id"] for a in answers
        ] or any(r["state"] != "completed" for r in completed):
            raise ValueError("worker completion mismatch")


async def remote(mode, ready_policy=None):
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=1024 * 1024)
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
    )
    transport, protocol = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, sys.stdout.buffer
    )
    writer = asyncio.StreamWriter(transport, protocol, None, loop)

    def observed(text):
        print(json.dumps({"claimed": text}), file=sys.stderr, flush=True)

    try:
        await worker(
            SimpleNamespace(stdin=writer, stdout=reader),
            observed,
            mode=mode,
            ready_policy=ready_policy,
        )
    except EOFError:
        pass
    finally:
        writer.close()


if __name__ == "__main__":
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "adapters"))
    from ready_worker import drain_ready

    asyncio.run(remote(sys.argv[1], drain_ready))
