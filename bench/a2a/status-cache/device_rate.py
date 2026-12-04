# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Measure complete Handoff round trips with the receiver and digest worker on Linux."""

import argparse
import asyncio
import gzip
import hashlib
import importlib.util
import json
import math
import secrets
import sys
import tempfile
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
BENCH = HERE.parents[1]
sys.path.extend(
    [str(BENCH / "revision-review/lost-return"), str(HERE.parent), str(BENCH)]
)
from device import devices

spec = importlib.util.spec_from_file_location("workflow_runner", HERE.parent / "run.py")
flow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flow)


def write_archive(path, data):
    tmp = path.with_suffix(".partial")
    with gzip.open(tmp, "wt") as f:
        json.dump(data, f, separators=(",", ":"))
    tmp.replace(path)


async def score(url, token, batches, row, trace=False):
    headers = {"Authorization": "Bearer " + token, "A2A-Version": "1.0"}
    async with httpx.AsyncClient(
        headers=headers, trust_env=False, timeout=50
    ) as client:

        async def one(text):
            start = time.perf_counter_ns()
            result = await flow.rpc(client, url, "SendMessage", flow.request(text))
            task = result["result"]["task"]
            flow.verify(task, text)
            elapsed = (time.perf_counter_ns() - start) / 1e6
            result = {"id": task["id"], "digest": flow.digest(text), "ms": elapsed}
            if trace:
                result["client_done_ns"] = time.time_ns()
            return result

        for group in batches:
            start = time.perf_counter_ns()
            results = await asyncio.gather(*(one(text) for text in group))
            elapsed = (time.perf_counter_ns() - start) / 1e6
            row["bursts"].append({"ms": elapsed, "tasks": results})
            # Prove the result persisted at the origin, outside the timing window.
            status = await flow.rpc(client, url, "GetTask", {"id": results[-1]["id"]})
            assert status["result"]["id"] == results[-1]["id"]
            flow.verify(status["result"], group[-1])
            row["recovered"].append(status["result"]["id"])


def run(args):
    bins = {"B": args.before.resolve()}
    linux = {"B": args.before_linux}
    orders = ("B",) if args.profile else ("BH", "HB")
    if not args.profile:
        bins["H"] = args.handoff.resolve()
        linux["H"] = args.handoff_linux
    data = {
        "binaries": {
            k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in bins.items()
        },
        "blocks": [],
        "profile": args.profile,
        "candidate_linux": args.handoff_linux is not None,
    }
    args.out.touch(exist_ok=False)

    def prepare(write):
        write("operation.py", (HERE / "device_worker.py").read_text())
        write("digest_worker.py", (HERE.parent / "digest_worker.py").read_text())
        write(
            "ready_worker.py", (BENCH.parent / "adapters/ready_worker.py").read_text()
        )

    for order in orders:
        batches = [[secrets.token_hex(32) for _ in range(8)] for _ in range(11)]
        block = {
            "order": order,
            "task_digests": [list(map(flow.digest, b)) for b in batches],
            "arms": [],
        }
        data["blocks"].append(block)
        for arm in order:
            row = {"arm": arm, "bursts": [], "recovered": []}
            block["arms"].append(row)
            write_archive(args.out, data)
            try:
                with tempfile.TemporaryDirectory(dir="/tmp", prefix="hdr-") as tmp:
                    token = secrets.token_hex(32)
                    with devices(
                        args.host, bins[arm], Path(tmp), token, prepare_receiver=prepare,
                        remote_binary=linux[arm], trace=args.profile,
                    ) as remote:
                        row["linux_binary"] = remote["linux_binary_sha256"]
                        try:
                            asyncio.run(score(
                                remote["url"] + "/a2a", token, batches, row, trace=args.profile
                            ))
                        finally:
                            if args.profile:
                                local_trace = Path(tmp) / "phases"
                                row["mac_phases"] = local_trace.read_text().splitlines() if local_trace.exists() else []
                                row["linux_phases"] = remote["command"]("phases")
                            row["linux_claims"] = remote["command"]("audit")
            except Exception as err:
                row["error"] = f"{type(err).__name__}"
                print(arm, "failed", type(err).__name__, file=sys.stderr)
            write_archive(args.out, data)
            print(order, arm, row.get("error", "ok"), flush=True)


def verify(path):
    with gzip.open(path, "rt") as f:
        data = json.load(f)
    orders = ["B"] if data.get("profile") else ["BH", "HB"]
    assert [b["order"] for b in data["blocks"]] == orders
    rates = []
    binaries = {}
    for b in data["blocks"]:
        assert b["order"] == "".join(r["arm"] for r in b["arms"])
        assert len(b["task_digests"]) == 11
        for r in b["arms"]:
            if "error" in r:
                rates.append(
                    {"order": b["order"], "arm": r["arm"], "error": r["error"]}
                )
                continue
            binaries.setdefault(r["arm"], set()).add(r["linux_binary"])
            assert len(r["bursts"]) == len(r["recovered"]) == 11
            observed = []
            for expected, burst, recovered in zip(
                b["task_digests"], r["bursts"], r["recovered"], strict=True
            ):
                tasks = burst["tasks"]
                assert len(tasks) == 8 and [t["digest"] for t in tasks] == expected
                assert tasks[-1]["id"] == recovered and all(
                    0 < t["ms"] <= burst["ms"] for t in tasks
                )
                observed.extend(tasks)
            assert len({t["id"] for t in observed}) == 88
            assert sorted(r["linux_claims"]) == sorted(t["digest"] for t in observed)
            measured = observed[8:]
            rates.append(
                {
                    "order": b["order"],
                    "arm": r["arm"],
                    "completed": len(measured),
                    "tasks_s": len(measured)
                    * 1000
                    / sum(x["ms"] for x in r["bursts"][1:]),
                    "p95_ms": sorted(x["ms"] for x in measured)[
                        math.ceil(0.95 * len(measured)) - 1
                    ],
                }
            )
    assert all(len(hashes) == 1 for hashes in binaries.values())
    if not data.get("candidate_linux"):
        assert len(set().union(*binaries.values())) <= 1
    return rates


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host")
    p.add_argument("--before", type=Path)
    p.add_argument("--handoff", type=Path)
    p.add_argument("--out", type=Path, default=HERE / "device.json.gz")
    p.add_argument("--check", action="store_true")
    p.add_argument("--profile", action="store_true", help="one instrumented baseline assignment")
    p.add_argument("--before-linux", "--profile-linux", type=Path, help="explicit baseline Linux executable")
    p.add_argument("--handoff-linux", type=Path, help="candidate-only Linux executable")
    a = p.parse_args()
    if not a.check:
        if not a.host or not a.before or (not a.profile and not a.handoff):
            p.error("supply the SSH alias and Mac builds, or use --check")
        if a.profile and (not a.before_linux or a.handoff_linux):
            p.error("--profile requires --before-linux and no --handoff-linux")
        run(a)
    print(json.dumps(verify(a.out), indent=2))
