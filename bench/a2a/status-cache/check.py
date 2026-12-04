"""Recount the archived GetTask measurements from client histograms and scope probes."""

import argparse
import gzip
import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
spec = importlib.util.spec_from_file_location(
    "peer_check", HERE.parent / "status-rust/check.py"
)
peer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(peer)
ORDERS = ("BHRAGC", "RAGCBH", "GCBHRA")
SCOPE = {
    "wrong_bearer_http": 401,
    "foreign_http": 200,
    "foreign_error": -32001,
    "foreign_has_result": False,
}


def read(path):
    with gzip.open(path, "rt") as src:
        return json.load(src)


def verify(path, peer_pins=None):
    data = read(path)
    original = read(HERE.parent / "status-rust/calibration.json.gz")
    pins = original["binaries"]
    if "replication_pins_sha256" in data:
        assert peer_pins is not None, "pass the registered replication pins"
        encoded = peer_pins.read_bytes()
        assert hashlib.sha256(encoded).hexdigest() == data["replication_pins_sha256"]
        pins = json.loads(encoded)
    for key in "RAG":
        assert data["binaries"][key] == pins[key]
    assert set(data["binaries"]) == set(ORDERS[0])
    for name, digest in data["source_sha256"].items():
        content = (ROOT / name).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            content = subprocess.check_output(
                ["git", "show", f"38905fc:{name}"], cwd=ROOT
            )
        assert hashlib.sha256(content).hexdigest() == digest, name
    assert [b["order"] for b in data["blocks"]] == list(ORDERS)
    arms = {a: [] for a in ORDERS[0]}
    failures = []
    for b in data["blocks"]:
        assert "".join(row["arm"] for row in b["servers"]) == b["order"]
        tasks = b["tasks"]
        assert (
            len(tasks)
            == len({t["id"] for t in tasks})
            == len({t["contextId"] for t in tasks})
            == 128
        )
        assert b["foreign"]["id"] not in {t["id"] for t in tasks}
        for i, t in enumerate(tasks):
            assert t["status"]["state"] == "TASK_STATE_" + (
                "COMPLETED" if i % 2 else "SUBMITTED"
            )
        for row in b["servers"]:
            if "error" in row:
                failures.append([b["order"], row["arm"], row["error"]])
                continue
            assert row["scope_checks"] == SCOPE
            peer.checks.check_probes(tasks, row)
            arms[row["arm"]].append(peer.checks.measured(row["measurement"]))
    summary = {}
    for arm, runs in arms.items():
        if len(runs) == len(ORDERS):
            summary[arm] = {
                m: median(v[m] for v in runs) for m in ("reads_s", "p95_ms")
            }
    pairs = {}
    for other in "BRAGC":
        if "H" not in summary or other not in summary:
            continue
        r, p = [
            [a[m] / b[m] for a, b in zip(arms["H"], arms[other], strict=True)]
            for m in ("reads_s", "p95_ms")
        ]
        reverse = [[1 / v for v in values] for values in (r, p)]
        pairs[other] = {
            "rate_ratios": r,
            "p95_ratios": p,
            "median_rate_ratio": median(r),
            "median_p95_ratio": median(p),
            "winner": "H"
            if peer.winner(r, p)
            else other
            if peer.winner(*reverse)
            else None,
        }
    return {
        "medians": summary,
        "comparisons": pairs,
        "failures": failures,
        "attempted": sum(r["attempted"] for runs in arms.values() for r in runs),
        "checked_by_cutoff": sum(
            r["checked_by_cutoff"] for runs in arms.values() for r in runs
        ),
        "blocks": {
            a: [{m: r[m] for m in ("reads_s", "p95_ms", "drain")} for r in runs]
            for a, runs in arms.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?", default=HERE / "results.json.gz")
    parser.add_argument("--peer-pins", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.path, args.peer_pins), indent=2))
