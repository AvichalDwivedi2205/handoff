# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx==0.29.0"]
# ///
"""Inspect slow Handoff bursts using read-only snapshots of disposable benchmark profiles."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import random
import secrets
import sqlite3
import tempfile
import time
from contextlib import AsyncExitStack, closing
from pathlib import Path

import httpx
from run import arm, measure


def snapshot(root, texts):
    """Summarize progress without storing task content or opening a write transaction."""
    with (
        closing(
            sqlite3.connect((root / "origin/state.db").as_uri() + "?mode=ro", uri=True)
        ) as origin,
        closing(
            sqlite3.connect((root / "dest/state.db").as_uri() + "?mode=ro", uri=True)
        ) as dest,
    ):
        # The benchmark issues only one burst at a time. Each origin row is one ask.
        latest = origin.execute(
            """SELECT id, json_extract(body,'$.goal'), state, next_attempt,
                      EXISTS(SELECT 1 FROM returns WHERE request=o.id)
               FROM outgoing o ORDER BY rowid DESC LIMIT ?""",
            (len(texts),),
        )
        sources = {
            text: (ident, state, due, returned)
            for ident, text, state, due, returned in latest
        }
        states = []
        for text in texts:
            if text not in sources:
                states.append({"origin": "unobserved"})
                continue
            ident, state, due, returned = sources[text]
            received = dest.execute(
                """SELECT i.reply, o.state, o.next_attempt,
                          (SELECT c.state FROM worker_claims c WHERE c.peer=i.peer AND c.request=i.id
                           ORDER BY c.rowid DESC LIMIT 1)
                   FROM incoming i LEFT JOIN outgoing o ON o.id=i.reply WHERE i.id=?""",
                (ident,),
            ).fetchone()
            states.append(
                {
                    "origin": state,
                    "origin_next_attempt": due,
                    "at_worker_profile": received is not None,
                    "claim": received[3] if received else None,
                    "reply_custody": received[1] if received else None,
                    "reply_next_attempt": received[2] if received else None,
                    "answer_at_origin": bool(returned),
                }
            )
    return states


async def trial(opts, rng, controlled):
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        root = Path(folder) / "state"
        gate = Path(folder) / "release" if controlled else None
        token = secrets.token_hex(32)
        async with AsyncExitStack() as stack:
            inst = await arm(
                stack,
                root,
                "candidate",
                opts.binary.resolve(),
                None,
                {**os.environ, "HANDOFF_A2A_TOKEN": token},
                gate=gate,
            )
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    headers={"Authorization": "Bearer " + token, "A2A-Version": "1.0"},
                    trust_env=False,
                    timeout=50,
                )
            )
            if not controlled:
                await measure(client, inst, rng.randbytes(32).hex())
            peak = 0.0
            slow = []
            count = 1 if controlled else opts.rounds
            for i in range(count):
                texts = [rng.randbytes(32).hex() for _ in range(8)]
                start = time.perf_counter()
                batch = asyncio.gather(*(measure(client, inst, text) for text in texts))
                while not batch.done():
                    await asyncio.wait([batch], timeout=opts.threshold_ms / 1000)
                    if not batch.done():
                        slow.append(
                            {
                                "round": i,
                                "elapsed_ms": (time.perf_counter() - start) * 1000,
                                "unix_seconds": time.time(),
                                "states": await asyncio.to_thread(
                                    snapshot, root, texts
                                ),
                            }
                        )
                        if gate and any(
                            row["claim"] == "held" for row in slow[-1]["states"]
                        ):
                            gate.touch()
                samples = await batch
                peak = max(peak, max(r["ms"] for r in samples))
            if controlled:
                assert any(r["claim"] == "held" for s in slow for r in s["states"]), (
                    slow
                )
            return {"verified": count * 8, "max_request_ms": peak, "snapshots": slow}


async def main(opts):
    rng = random.Random(opts.seed)
    report = {
        "platform": platform.platform(),
        "binary_sha256": hashlib.sha256(opts.binary.read_bytes()).hexdigest(),
        "seed": opts.seed,
        "threshold_ms": opts.threshold_ms,
        "rounds_per_start": opts.rounds,
        "gated_control": await trial(opts, rng, True),
        "starts": [],
    }
    for _ in range(opts.blocks):
        report["starts"].append(await trial(opts, rng, False))
        opts.out.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--seed", type=int, default=782917)
    p.add_argument("--blocks", type=int, default=4)
    p.add_argument("--rounds", type=int, default=200)
    p.add_argument("--threshold-ms", type=int, default=250)
    args = p.parse_args()
    if min(args.blocks, args.rounds, args.threshold_ms) < 1:
        p.error("positive sample counts and threshold required")
    asyncio.run(main(args))
