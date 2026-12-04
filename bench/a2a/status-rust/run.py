"""Run the registered sustained read comparison with the published client and fixture."""

import argparse
import gzip
import importlib.util
import json
import os
import platform
import secrets
import select
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUITE = HERE.parent / "status-sustained"
sys.path.insert(0, str(SUITE))
spec = importlib.util.spec_from_file_location("sustained_suite", SUITE / "run.py")
suite = importlib.util.module_from_spec(spec)
spec.loader.exec_module(suite)
peers = suite.peers
ORDERS = ("HRAG", "RGHA", "GARH", "AHGR")
ROOT = HERE.parents[2]


@contextmanager
def server(arm, bins, folder, token, pair):
    if arm == "H":
        with peers.measuring_server(
            "H", None, folder, token, pair, bins[arm]
        ) as endpoint:
            yield endpoint
        return
    db = folder / ("go.db" if arm == "G" else "rust.db")
    with subprocess.Popen(
        [bins[arm], "minimal" if arm == "A" else "sdk", db],
        env={**os.environ, "STATUS_BEARER": token},
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            if not select.select([proc.stdout], [], [], 10)[0]:
                raise RuntimeError("server readiness deadline")
            port = int(proc.stdout.readline().strip())
            yield (f"http://127.0.0.1:{port}/a2a", token)
        finally:
            peers.stop(proc)


def record_server(endpoint, tasks, foreign, row):
    probes = []
    row["probes"] = []
    for start in range(0, len(tasks), 2):
        mini = {"arm": row["arm"]}
        try:
            probes.extend(
                peers.expected_probes(
                    endpoint, tasks[start : start + 2], foreign["id"], mini
                )
            )
        except Exception:
            row["unmatched_samples"] = []
            for task in tasks[start : start + 2]:
                for limit in (0, 2):
                    _, status, body = peers.rpc(
                        endpoint, {"id": task["id"], "historyLength": limit}
                    )
                    row["unmatched_samples"].append(
                        {"status": status, "body": body.decode()}
                    )
            raise
        if "scope_checks" in row:
            assert row["scope_checks"] == mini["scope_checks"]
        row["scope_checks"] = mini["scope_checks"]
        row["probes"].extend(mini["probes"])
    return probes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("handoff", "rust", "go", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--calibration", action="store_true")
    mode.add_argument("--qualified-by", type=Path)
    args = p.parse_args()
    bins = {
        key: val.resolve()
        for key, val in zip(
            "HRAG", [args.handoff, args.rust, args.rust, args.go], strict=True
        )
    }
    hashes = {a: peers.sha(b) for a, b in bins.items()}
    assert hashes["H"] == peers.EXE
    sources = [
        HERE / "run.py",
        SUITE / "sample.py",
        SUITE / "run.py",
        peers.HERE / "run.py",
        ROOT / "tests/a2a_turns.py",
        *sorted((HERE / "peer/src").rglob("*.rs")),
        HERE / "peer/Cargo.toml",
        HERE / "peer/Cargo.lock",
        *sorted((HERE / "go-peer").glob("*.go")),
        HERE / "go-peer/go.mod",
        HERE / "go-peer/go.sum",
    ]
    sources = [src for src in sources if "target" not in src.parts]
    data = {
        "plan": "3ef37b2",
        "calibration": args.calibration,
        "binaries": hashes,
        "source_sha256": {str(f.relative_to(ROOT)): peers.sha(f) for f in sources},
        "platform": platform.platform(),
        "python": platform.python_version(),
        "blocks": [],
    }
    qualified = set(bins)
    if args.qualified_by:
        with gzip.open(args.qualified_by, "rt") as raw:
            cal = json.load(raw)
        assert (
            cal["calibration"]
            and len(cal["blocks"]) == 1
            and hashes == cal["binaries"]
            and data["source_sha256"] == cal["source_sha256"]
        )
        qualified = {
            r["arm"] for r in cal["blocks"][0]["servers"] if r.get("qualified")
        }
        assert "H" in qualified and len(qualified) >= 2
        data["calibration_sha256"] = peers.sha(args.qualified_by)
    args.out.touch(exist_ok=False)
    peers.save(args.out, data)
    for order in ORDERS[:1] if args.calibration else ORDERS:
        block = {"order": order, "servers": []}
        data["blocks"].append(block)
        with (
            tempfile.TemporaryDirectory(prefix="hrsc-", dir="/tmp") as tmp,
            ExitStack() as stack,
        ):
            folder = Path(tmp)
            token = secrets.token_hex(32)
            pair, tasks, foreign = suite.fixture(
                bins["H"],
                folder,
                stack,
                token,
                secrets.token_hex(32),
                2 if args.calibration else 64,
            )
            block.update(tasks=tasks, foreign=foreign)
            seed = json.dumps(
                [{"owner": "owner", "task": t} for t in tasks]
                + [{"owner": "other", "task": foreign}]
            )
            for arm, db in [("R", "rust.db"), ("G", "go.db")]:
                if arm in qualified or (arm == "R" and "A" in qualified):
                    subprocess.run(
                        [bins[arm], "seed", folder / db],
                        input=seed,
                        text=True,
                        check=True,
                    )
            for arm in order:
                row = {"arm": arm, "qualified": False}
                block["servers"].append(row)
                if arm in qualified:
                    try:
                        with server(arm, bins, folder, token, pair) as endpoint:
                            probes = record_server(endpoint, tasks, foreign, row)
                            row["qualified"] = True
                            if not args.calibration:
                                row["measurement"] = suite.measure(endpoint, probes)
                                assert row["measurement"]["passed"]
                    except Exception as e:
                        row["error"] = f"{type(e).__name__}: {e}"[:700]
                else:
                    row["error"] = "Failed qualification"
                peers.save(args.out, data)
                print(order, arm, row.get("error", "ok"), flush=True)


if __name__ == "__main__":
    main()
