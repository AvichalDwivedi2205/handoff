"""Compare production GetTask builds and durable peer servers on shared fixtures."""

import argparse
import gzip
import importlib.util
import json
import platform
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PEER = HERE.parent / "status-rust"
spec = importlib.util.spec_from_file_location("rust_peers", PEER / "run.py")
peer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(peer)
# Each arm occupies an early, middle and late position.
ORDERS = ("BHRAGC", "RAGCBH", "GCBHRA")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "handoff", "rust", "go", "cached", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument(
        "--peer-pins",
        type=Path,
        help="JSON object with R, A and G executable digests for a separately registered replication",
    )
    args = parser.parse_args()
    bins = {
        key: path.resolve()
        for key, path in zip(
            "BHRAGC",
            [args.before, args.handoff, args.rust, args.rust, args.go, args.cached],
            strict=True,
        )
    }
    hashes = {key: peer.peers.sha(path) for key, path in bins.items()}
    sources = [
        HERE / "plan.md",
        Path(__file__).resolve(),
        HERE / "control/src/main.rs",
        HERE / "control/Cargo.lock",
        HERE / "control/Cargo.toml",
        PEER / "run.py",
        peer.SUITE / "sample.py",
        peer.SUITE / "run.py",
        peer.peers.HERE / "run.py",
        ROOT / "tests/a2a_turns.py",
        ROOT / "src/a2a.rs",
        ROOT / "Cargo.toml",
        ROOT / "Cargo.lock",
    ]
    with gzip.open(PEER / "calibration.json.gz", "rt") as f:
        frozen = json.load(f)
    pins = (
        json.loads(args.peer_pins.read_bytes())
        if args.peer_pins
        else frozen["binaries"]
    )
    for key in "RAG":
        assert hashes[key] == pins[key], key
    data = {
        "binaries": hashes,
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "source_sha256": {str(p.relative_to(ROOT)): peer.peers.sha(p) for p in sources},
        "blocks": [],
    }
    if args.peer_pins:
        data["replication_pins_sha256"] = peer.peers.sha(args.peer_pins)
    args.out.touch(exist_ok=False)
    peer.peers.save(args.out, data)
    for order in ORDERS:
        block = {"order": order, "servers": []}
        data["blocks"].append(block)
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, ExitStack() as stack:
            folder = Path(tmp)
            token = secrets.token_hex(32)
            pair, tasks, foreign = peer.suite.fixture(
                bins["B"], folder, stack, token, secrets.token_hex(32), 64
            )
            block.update(tasks=tasks, foreign=foreign)
            seed = json.dumps(
                [{"owner": "owner", "task": t} for t in tasks]
                + [{"owner": "other", "task": foreign}]
            )
            for arm, filename in [("R", "rust.db"), ("G", "go.db")]:
                subprocess.run(
                    [bins[arm], "seed", folder / filename],
                    input=seed,
                    text=True,
                    check=True,
                )
            # Use a separate WAL database for the cached control, matching Handoff.
            cached = folder / "cached"
            cached.mkdir()
            with (
                closing(sqlite3.connect(folder / "rust.db")) as src,
                closing(sqlite3.connect(cached / "rust.db")) as dst,
            ):
                src.backup(dst)
                assert dst.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
            for arm in order:
                row = {"arm": arm}
                block["servers"].append(row)
                peer.peers.save(args.out, data)
                try:
                    if arm in "BH":
                        server = peer.peers.measuring_server(
                            "H", None, folder, token, pair, bins[arm]
                        )
                    else:
                        server = peer.server(
                            arm, bins, cached if arm == "C" else folder, token, pair
                        )
                    with server as endpoint:
                        probes = peer.record_server(endpoint, tasks, foreign, row)
                        row["measurement"] = peer.suite.measure(endpoint, probes)
                        assert row["measurement"]["passed"], (
                            "response or timing verification failed"
                        )
                except Exception as e:
                    row["error"] = f"{type(e).__name__}: {e}"[:700]
                peer.peers.save(args.out, data)
                print(order, arm, row.get("error", "ok"), flush=True)


if __name__ == "__main__":
    main()
