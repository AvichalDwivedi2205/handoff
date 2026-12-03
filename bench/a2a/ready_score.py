"""Score the ready-worker comparison and the independently seeded replication."""

import argparse
import gzip
import json
from collections import Counter, defaultdict
from math import isfinite
from pathlib import Path

from score import check, percentile

MODES = {
    "barrier": "barrier4",
    "candidate": "ready4",
    "serial": "exchange4",
    "SDK leased": "window-ready",
}


def score_condition(folder, name, seed, mixed):
    path = folder / f"ready-{name}.json"
    if path.exists():
        run = json.loads(path.read_text())
    else:
        with gzip.open(str(path) + ".gz", "rt") as stream:
            run = json.load(stream)
    check(
        run["seed"] == seed
        and run["worker_modes"] == MODES
        and run["injected_worker_rtt_ms"] == 8
        and run["concurrencies"] == [8]
        and run["worker_transport"] == "local stdio"
        and run["connection_pools"] == "one per arm"
        and run["one_slow_digest_per_burst"] == mixed
        and len(run["blocks"]) == 5,
        "unexpected workload or process count",
    )
    check(
        set(run["binaries"]) == {"candidate", "serial", "barrier"}
        and len(set(run["binaries"].values())) == 1,
        "different Handoff builds",
    )
    check(run["sdk_versions"]["@a2a-js/sdk"] == "1.3.0", "unexpected SDK")
    all_times, short_times = defaultdict(list), defaultdict(list)
    paired = []
    for block in run["blocks"]:
        by_arm = defaultdict(list)
        rows = block["samples"]
        expect = {(n, i, 8): 8 for n in MODES for i in range(24)}
        check(
            Counter((r["arm"], r["round"], r["concurrency"]) for r in rows) == expect,
            "missing or duplicate samples",
        )
        if mixed:
            check(
                Counter((r["arm"], r["round"]) for r in rows if r["slow_item"])
                == {(n, i): 1 for n in MODES for i in range(24)},
                "wrong straggler count",
            )
        for n in MODES:
            recovery = block["reconnect"][n]
            check(
                recovery["client_reconnected"]
                and recovery["completed_task_recovered_after_server_restart"],
                "reconnect failed",
            )
        for row in rows:
            arm, ms = row["arm"], row["ms"]
            check(isfinite(ms) and ms > 0, "invalid time")
            all_times[arm].append(ms)
            if not row.get("slow_item", False):
                by_arm[arm].append(ms)
                short_times[arm].append(ms)
        paired.append(
            100
            * (
                1
                - percentile(by_arm["candidate"], 0.5)
                / percentile(by_arm["barrier"], 0.5)
            )
        )
    return {
        "per_arm": {
            n: {
                "n": len(all_times[n]),
                "fast_n": len(short_times[n]),
                "fast_median_ms": percentile(short_times[n], 0.5),
                "all_p95_ms": percentile(all_times[n], 0.95),
            }
            for n in MODES
        },
        "paired_median_reductions_percent": paired,
    }


def score_run(folder, suffix, seed):
    mixed = score_condition(folder, "mixed" + suffix, seed, True)
    uniform = score_condition(folder, "uniform" + suffix, seed + 1, False)

    def change(case, metric):
        arms = case["per_arm"]
        return 100 * (1 - arms["candidate"][metric] / arms["barrier"][metric])

    median = change(mixed, "fast_median_ms")
    mixed_tail = change(mixed, "all_p95_ms")
    uniform_tail = change(uniform, "all_p95_ms")
    passed = (
        median >= 15
        and sum(v > 0 for v in mixed["paired_median_reductions_percent"]) >= 4
        and mixed_tail >= -10
        and uniform_tail >= -10
    )
    return {
        "passed": passed,
        "mixed_fast_median_reduction_percent": median,
        "mixed_all_p95_reduction_percent": mixed_tail,
        "uniform_all_p95_reduction_percent": uniform_tail,
        "mixed": mixed,
        "uniform": uniform,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir", type=Path, default=Path(__file__).resolve().parent
    )
    folder = parser.parse_args().data_dir
    reports = [score_run(folder, "", 861401), score_run(folder, "-repeat", 861411)]
    print(json.dumps(reports, indent=2))
    raise SystemExit(0 if all(r["passed"] for r in reports) else 1)
