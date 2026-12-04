"""Measure verified reads while a separate writer commits at a fixed interval."""

import argparse
import json
import importlib.util
import secrets
import sqlite3
import tempfile
import threading
import time
from contextlib import ExitStack, closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("status_cache_runner", HERE / "run.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
peer = runner.peer
from check import SCOPE, peer as audit


def commits(path, ready, done, log):
    try:
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS bench_counter (id INTEGER PRIMARY KEY,n INTEGER)"
            )
            db.execute("INSERT OR IGNORE INTO bench_counter VALUES(1,0)")
            db.commit()
            start = time.monotonic_ns()
            ready.set()
            while not done.wait(0.1):
                db.execute("UPDATE bench_counter SET n=n+1 WHERE id=1")
                db.commit()
                log["at_ms"].append((time.monotonic_ns() - start) / 1e6)
            log["elapsed_ms"] = (time.monotonic_ns() - start) / 1e6
    except Exception as err:
        log["error"] = repr(err)
    finally:
        ready.set()


def run(args):
    bins = {"B": args.before.resolve(), "H": args.handoff.resolve()}
    data = {"binaries": {a: peer.peers.sha(p) for a, p in bins.items()}, "blocks": []}
    args.out.touch(exist_ok=False)
    for order in ("HB", "BH"):
        block = {"order": order, "servers": []}
        data["blocks"].append(block)
        with tempfile.TemporaryDirectory(dir="/tmp") as temp, ExitStack() as stack:
            root = Path(temp)
            token = secrets.token_hex(32)
            pair, tasks, foreign = peer.suite.fixture(
                bins["B"], root, stack, token, secrets.token_hex(32), 64
            )
            block.update(tasks=tasks, foreign=foreign)
            for arm in order:
                row = {"arm": arm, "writer": {"at_ms": []}}
                block["servers"].append(row)
                try:
                    with peer.peers.measuring_server(
                        "H", None, root, token, pair, bins[arm]
                    ) as endpoint:
                        probes = peer.record_server(endpoint, tasks, foreign, row)
                        ready, done = threading.Event(), threading.Event()
                        writer = threading.Thread(
                            target=commits,
                            args=(root / "origin/state.db", ready, done, row["writer"]),
                        )
                        writer.start()
                        try:
                            assert ready.wait(8) and "error" not in row["writer"]
                            row["measurement"] = peer.suite.measure(endpoint, probes)
                            assert row["measurement"]["passed"]
                        finally:
                            done.set()
                            writer.join()
                        assert "error" not in row["writer"]
                except Exception as err:
                    row["error"] = repr(err)
                peer.peers.save(args.out, data)
                print(order, arm, row.get("error", "ok"), flush=True)


def verify(path):
    import gzip

    with gzip.open(path, "rt") as src:
        data = json.load(src)
    assert [b["order"] for b in data["blocks"]] == ["HB", "BH"]
    out = []
    for b in data["blocks"]:
        assert b["order"] == "".join(r["arm"] for r in b["servers"])
        for r in b["servers"]:
            assert "error" not in r and r["scope_checks"] == SCOPE
            audit.checks.check_probes(b["tasks"], r)
            stats = audit.checks.measured(r["measurement"])
            writer = r["writer"]
            stamps = [0] + writer["at_ms"]
            assert all(
                later - earlier >= 99 for earlier, later in zip(stamps, stamps[1:])
            )
            assert len(stamps) > 2 and writer["elapsed_ms"] >= stamps[-1]
            out.append(
                {
                    "order": b["order"],
                    "arm": r["arm"],
                    "reads_s": stats["reads_s"],
                    "p95_ms": stats["p95_ms"],
                    "attempted": stats["attempted"],
                    "commit_rate": len(writer["at_ms"]) * 1000 / writer["elapsed_ms"],
                }
            )
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=HERE / "pressure.json.gz")
    parser.add_argument("--before", type=Path)
    parser.add_argument("--handoff", type=Path)
    parser.add_argument("--check", action="store_true")
    opts = parser.parse_args()
    if not opts.check:
        if not opts.before or not opts.handoff:
            parser.error("supply both builds or use --check")
        run(opts)
    print(json.dumps(verify(opts.out), indent=2))
