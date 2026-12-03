# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx==0.29.0"]
# ///
"""Observe accepted, unfinished tasks through client loss and full-stack restart."""

import argparse
import asyncio
import json
import os
import secrets
import shutil
import tempfile
import time
import uuid
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from run import HERE, arm, request, rpc, verify


async def observe(root, js, name, binary, crash, worker_mode="separate"):
    gate = root / "release"
    text = uuid.uuid4().hex
    env = {**os.environ, "HANDOFF_A2A_TOKEN": secrets.token_hex(32)}
    headers = {
        "Authorization": "Bearer " + env["HANDOFF_A2A_TOKEN"],
        "A2A-Version": "1.0",
    }
    async with AsyncExitStack() as outer:
        stack = await outer.enter_async_context(AsyncExitStack())
        inst = await arm(
            stack,
            root / "state",
            name,
            binary,
            js,
            env,
            gate=gate,
            worker_mode=worker_mode,
        )
        async with httpx.AsyncClient(
            headers=headers, trust_env=False, timeout=10
        ) as origin:
            res = await rpc(origin, inst["url"], "SendMessage", request(text, True))
            task = res["result"]["task"]
            assert task["status"]["state"] == "TASK_STATE_SUBMITTED", task
        for _ in range(500):
            if gate.with_suffix(".started").exists():
                break
            await asyncio.sleep(0.01)
        assert gate.with_suffix(".started").exists(), "executor never started"
        ident = task["id"]
        async with httpx.AsyncClient(headers=headers, trust_env=False) as client:
            check = await rpc(client, inst["url"], "GetTask", {"id": ident})
            assert check["result"]["status"]["state"] == "TASK_STATE_SUBMITTED"
            if crash:
                await stack.aclose()
                inst = await arm(
                    outer,
                    root / "state",
                    name,
                    binary,
                    js,
                    env,
                    restore=True,
                    worker_mode=worker_mode,
                    gate=gate,
                )
            gate.touch()
            start = time.perf_counter()
            while True:
                r = await rpc(client, inst["url"], "GetTask", {"id": ident})
                if "error" in r:
                    assert r["error"]["code"] == -32001, r
                    outcome = "missing"
                    break
                state = r["result"]["status"]["state"]
                if state == "TASK_STATE_COMPLETED":
                    verify(r["result"], text)
                    outcome = "exact"
                    break
                assert state == "TASK_STATE_SUBMITTED", state
                if time.perf_counter() - start >= 10:
                    outcome = "pending_at_10s"
                    break
                await asyncio.sleep(0.05)
        return {
            "arm": name,
            "crash": crash,
            "outcome": outcome,
            "observation_ms": (time.perf_counter() - start) * 1000,
        }


async def run(args):
    results = []
    for repeat in range(args.repeats):
        for crash in (False, True):

            async def scenario(name, binary, crash=crash, repeat=repeat):
                with tempfile.TemporaryDirectory(dir="/tmp") as folder:
                    root = Path(folder)
                    (root / "node_modules").symlink_to(
                        args.js_dir.resolve() / "node_modules"
                    )
                    shutil.copy(HERE / "sdk.mjs", root / "sdk.mjs")
                    shutil.copy(HERE / "sdk_jobs.mjs", root / "sdk_jobs.mjs")
                    row = await observe(
                        root,
                        args.js_dir.resolve(),
                        name,
                        binary,
                        crash,
                        args.candidate_mode if name == "candidate" else "separate",
                    )
                    row["repeat"] = repeat
                    return row

            rows = await asyncio.gather(
                *(
                    scenario(n, b)
                    for n, b in [
                        ("candidate", args.candidate),
                        (args.previous_label, args.previous),
                        *(
                            [("SDK leased", None)]
                            if args.sdk_leased
                            else [("SDK SQLite", None), ("SDK memory", None)]
                        ),
                    ]
                )
            )
            results.extend(rows)
            args.out.write_text(json.dumps(results, indent=2) + "\n")
            print(repeat, crash, [(r["arm"], r["outcome"]) for r in rows], flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ["previous", "candidate", "js-dir", "out"]:
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument(
        "--candidate-mode",
        choices=("separate", "claim-next", "exchange4", "ready4"),
        default="separate",
    )
    p.add_argument(
        "--candidate-claim-next",
        dest="candidate_mode",
        action="store_const",
        const="claim-next",
    )
    p.add_argument("--sdk-leased", action="store_true")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--previous-label", default="0.4")
    asyncio.run(run(p.parse_args()))
