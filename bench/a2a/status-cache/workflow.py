"""Recount completed digest handoffs per active burst second and restart outcomes."""

import argparse
import gzip
import json
import math
from pathlib import Path
from statistics import median

from check import peer

HERE = Path(__file__).resolve().parent


def verify(path, seed=429107):
    with gzip.open(path, "rt") as f:
        data = json.load(f)
    assert data["seed"] == seed and len(data["blocks"]) == 5
    assert data["concurrencies"] == [8] and data["connection_pools"] == "one per arm"
    assert (
        data["worker_transport"] == "local stdio"
        and data["injected_worker_rtt_ms"] == 0
    )
    assert (
        data["sdk_versions"]["@a2a-js/sdk"] == "1.3.0"
        and not data["one_slow_digest_per_burst"]
    )
    arms = {"before": [], "candidate": [], "SDK leased": []}
    assert data["worker_modes"] == {
        "before": "ready4",
        "candidate": "ready4",
        "SDK leased": "window-ready",
    }
    expected = {
        "client_reconnected": True,
        "completed_task_recovered_after_server_restart": True,
    }
    for block in data["blocks"]:
        assert set(block["reconnect"]) == set(arms)
        assert len(block["samples"]) == 3 * 24 * 8 and len(block["batches"]) == 3 * 24
        for a in arms:
            assert block["reconnect"][a] == expected
            samples = [r for r in block["samples"] if r["arm"] == a]
            batches = [r for r in block["batches"] if r["arm"] == a]
            assert all(
                s["concurrency"] == 8 and 0 <= s["worker_claim_ms"] <= s["ms"]
                for s in samples
            )
            assert sorted(b["round"] for b in batches) == list(range(24))
            for batch in batches:
                times = [s["ms"] for s in samples if s["round"] == batch["round"]]
                assert (
                    len(times) == 8
                    and 0 < max(times) <= batch["ms"]
                    and batch["concurrency"] == 8
                )
            rate = len(samples) * 1000 / sum(b["ms"] for b in batches)
            p95 = sorted(s["ms"] for s in samples)[math.ceil(0.95 * len(samples)) - 1]
            arms[a].append(
                {
                    "completed": len(samples),
                    "tasks_s": rate,
                    "p95_ms": p95,
                    "to_claim_p50_ms": median(s["worker_claim_ms"] for s in samples),
                    "after_claim_p50_ms": median(
                        s["ms"] - s["worker_claim_ms"] for s in samples
                    ),
                }
            )
    summary = {
        a: {
            m: median(v[m] for v in runs)
            for m in ("tasks_s", "p95_ms", "to_claim_p50_ms", "after_claim_p50_ms")
        }
        for a, runs in arms.items()
    }
    wins = {}
    for other in ("before", "SDK leased"):
        rates, p95 = [
            [x[m] / y[m] for x, y in zip(arms["candidate"], arms[other], strict=True)]
            for m in ("tasks_s", "p95_ms")
        ]
        wins[other] = {
            "median_rate_ratio": median(rates),
            "median_p95_ratio": median(p95),
            "winner": "candidate"
            if peer.winner(rates, p95)
            else other
            if peer.winner([1 / r for r in rates], [1 / r for r in p95])
            else None,
        }
    return {"summary": summary, "comparisons": wins, "blocks": arms}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?", default=HERE / "workflow.json.gz")
    parser.add_argument("--seed", type=int, default=429107)
    args = parser.parse_args()
    print(json.dumps(verify(args.path, args.seed), indent=2))
