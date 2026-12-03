"""Score the frozen Handoff 0.6 primary experiment. Exit nonzero on a failed gate."""

import argparse
import collections
import json
import math
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARMS = ("0.5", "candidate", "SDK SQLite", "SDK memory")


def percentile(values, fraction):
    return sorted(values)[math.ceil(fraction * len(values)) - 1]


def check(condition, message):
    if not condition:
        raise ValueError(message)


def score(data, faults):
    blocks = data["blocks"]
    check(
        len(blocks) == 7 and data["connection_pools"] == "one per arm",
        "expected seven starts and an HTTP pool per arm",
    )
    expected = {(arm, r, c): c for arm in ARMS for r in range(40) for c in (1, 8)}
    pooled = collections.defaultdict(list)
    elapsed = collections.Counter()
    reductions = []
    for block in blocks:
        for name, counts in (
            ("samples", expected),
            ("batches", dict.fromkeys(expected, 1)),
        ):
            rows = block[name]
            check(
                collections.Counter(
                    (r["arm"], r["round"], r["concurrency"]) for r in rows
                )
                == counts,
                f"incomplete or duplicated {name}",
            )
            check(
                all(math.isfinite(r["ms"]) and r["ms"] > 0 for r in rows),
                f"invalid timing in {name}",
            )
        local = collections.defaultdict(list)
        for r in block["samples"]:
            key = r["arm"], r["concurrency"]
            local[key].append(r["ms"])
            pooled[key].append(r["ms"])
        for r in block["batches"]:
            elapsed[r["arm"], r["concurrency"]] += r["ms"]
        reductions.append(
            1
            - percentile(local["candidate", 8], 0.95)
            / percentile(local["0.5", 8], 0.95)
        )

    def ratio(c):
        return percentile(pooled["candidate", c], 0.95) / percentile(
            pooled["0.5", c], 0.95
        )

    candidate_trials = {
        (r["repeat"], r["crash"]): r["outcome"]
        for r in faults
        if r["arm"] == "candidate"
    }
    gates = {
        "burst_p95_at_least_20_percent_lower": ratio(8) <= 0.8,
        "burst_p95_lower_in_at_least_six_starts": sum(d > 0 for d in reductions) >= 6,
        "serial_p95_up_at_most_10_percent": ratio(1) <= 1.1,
        "completed_results_survive_restart": all(
            b["reconnect"][arm]["completed_task_recovered_after_server_restart"]
            and b["reconnect"][arm]["client_reconnected"]
            for b in blocks
            for arm in ("0.5", "candidate")
        ),
        "original_pending_tasks_recovered": len(
            [r for r in faults if r["arm"] == "candidate"]
        )
        == 6
        and candidate_trials
        == {(rep, crash): "exact" for rep in range(3) for crash in (True, False)},
    }
    return {
        "passed": all(gates.values()),
        "gates": gates,
        "verified_by_runner": sum(len(x) for x in pooled.values()),
        "pooled_burst_p95_reduction_percent": 100 * (1 - ratio(8)),
        "per_start_burst_p95_reduction_percent": [100 * v for v in reductions],
        "median_start_burst_p95_reduction_percent": 100 * statistics.median(reductions),
        "arms": {
            arm: {
                str(c): {
                    "n": len(pooled[arm, c]),
                    "p50_ms": percentile(pooled[arm, c], 0.5),
                    "p95_ms": percentile(pooled[arm, c], 0.95),
                    "verified_per_active_second": 1000
                    * len(pooled[arm, c])
                    / elapsed[arm, c],
                }
                for c in (1, 8)
            }
            for arm in ARMS
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timing", type=Path, default=HERE / "burst.json")
    parser.add_argument("--faults", type=Path, default=HERE / "burst-pending.json")
    opts = parser.parse_args()
    report = score(
        json.loads(opts.timing.read_text()), json.loads(opts.faults.read_text())
    )
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
