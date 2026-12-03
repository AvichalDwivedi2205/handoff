"""Score the bounded-exchange experiments. Read runner JSON or its gzipped equivalent."""

import argparse
import collections
import gzip
import json
import math
from pathlib import Path

from score import check, percentile

HERE = Path(__file__).resolve().parent
MODES = {
    "candidate": "exchange4",
    "0.7 atomic": "claim-next",
    "0.7 pipelined four": "window4",
    "SDK leased": "window4",
    "exchange one": "exchange1",
}
SCENARIOS = {
    "delay": (804101, 20, [1, 8], 8, "local stdio"),
    "local": (804102, 20, [1, 8, 32], 0, "local stdio"),
    "ssh": (804103, 20, [1, 8], 0, "SSH"),
    "mixed": (804104, 16, [8], 8, "local stdio"),
}


def load(folder, name):
    path = folder / f"batch-{name}.json"
    if path.exists():
        return json.loads(path.read_text())
    with gzip.open(str(path) + ".gz", "rt") as f:
        return json.load(f)


def score_batch(folder):
    results = {}
    paired = {}
    count = 0
    hashes = None
    for scenario, (seed, rounds, loads, delay, transport) in SCENARIOS.items():
        run = load(folder, scenario)
        check(
            (
                run["seed"],
                run["concurrencies"],
                run["injected_worker_rtt_ms"],
                run["worker_transport"],
            )
            == (seed, loads, delay, transport),
            "wrong scenario",
        )
        check(
            run["worker_modes"] == MODES
            and run["one_slow_digest_per_burst"] == (scenario == "mixed")
            and run["connection_pools"] == "one per arm",
            "wrong worker configuration",
        )
        check(len(run["blocks"]) == 5, "five starts required")
        if hashes is None:
            hashes = run["binaries"]
        check(
            hashes == run["binaries"]
            and hashes["candidate"] == hashes["exchange one"]
            and hashes["0.7 atomic"] == hashes["0.7 pipelined four"],
            "inconsistent builds",
        )
        expected = {(n, r, c): c for n in MODES for r in range(rounds) for c in loads}
        pooled = collections.defaultdict(list)
        for b in run["blocks"]:
            samples = b["samples"]
            check(
                collections.Counter(
                    (r["arm"], r["round"], r["concurrency"]) for r in samples
                )
                == expected,
                "incomplete or duplicate samples",
            )
            check(
                all(
                    b["reconnect"][n]["client_reconnected"]
                    and b["reconnect"][n][
                        "completed_task_recovered_after_server_restart"
                    ]
                    for n in MODES
                ),
                "durable task retrieval failed",
            )
            for row in samples:
                check(math.isfinite(row["ms"]) and row["ms"] > 0, "invalid timing")
                pooled[row["arm"], row["concurrency"]].append(row)
            if scenario == "mixed":
                check(
                    collections.Counter(
                        (r["arm"], r["round"]) for r in samples if r["slow_item"]
                    )
                    == {(a, i): 1 for a in MODES for i in range(rounds)},
                    "mixed workload mismatch",
                )
            if scenario == "delay":
                tail = {
                    n: percentile(
                        [
                            r["ms"]
                            for r in samples
                            if r["arm"] == n and r["concurrency"] == 8
                        ],
                        0.95,
                    )
                    for n in MODES
                }
                for n in ("0.7 atomic", "0.7 pipelined four"):
                    paired.setdefault(n, []).append(
                        100 * (1 - tail["candidate"] / tail[n])
                    )
            count += len(samples)
        results[scenario] = {}
        for (arm, c), rows in pooled.items():
            cell = {
                "n": len(rows),
                "reply_p95_ms": percentile([r["ms"] for r in rows], 0.95),
            }
            if scenario == "mixed":
                fast = [r["ms"] for r in rows if not r["slow_item"]]
                cell.update(
                    fast_median_ms=percentile(fast, 0.5),
                    fast_p95_ms=percentile(fast, 0.95),
                )
            results[scenario].setdefault(c, {})[arm] = cell

    def reduction(n):
        arms = results["delay"][8]
        return 100 * (1 - arms["candidate"]["reply_p95_ms"] / arms[n]["reply_p95_ms"])

    faults = load(folder, "pending")
    recovered = collections.Counter(
        (r["arm"], r["repeat"], r["crash"], r["outcome"]) for r in faults
    ) == {
        (a, i, c, "exact"): 1
        for a in ("0.7", "candidate", "SDK leased")
        for i in range(3)
        for c in (False, True)
    }
    serial = reduction("0.7 atomic")
    pipeline = reduction("0.7 pipelined four")
    return {
        "primary_passed": serial >= 30
        and sum(x > 0 for x in paired["0.7 atomic"]) >= 4
        and pipeline >= -10
        and recovered,
        "pipeline_superiority_gate_met": pipeline >= 10
        and sum(x > 0 for x in paired["0.7 pipelined four"]) >= 4,
        "primary_reduction_percent": serial,
        "pipeline_reduction_percent": pipeline,
        "paired_reductions_percent": paired,
        "pending_recovery_passed": recovered,
        "verified_replies": count,
        "results": results,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", type=Path, default=HERE)
    report = score_batch(p.parse_args().data_dir)
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["primary_passed"] else 1)
