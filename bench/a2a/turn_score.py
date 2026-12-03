"""Score the preregistered 0.7 worker comparison using the raw runner observations."""

import argparse
import collections
import json
import math
from pathlib import Path

from score import check, percentile

HERE = Path(__file__).resolve().parent
ARMS = {"candidate", "0.6 sequential", "0.6 pipeline", "SDK leased"}


def score_turn(path, faults):
    run = json.loads(path.read_text())
    check(
        run["injected_worker_rtt_ms"] == 8 and run["worker_transport"] == "local stdio",
        "wrong worker timing scenario",
    )
    check(
        run["worker_modes"]
        == {
            "candidate": "claim-next",
            "0.6 sequential": "separate",
            "0.6 pipeline": "pipelined",
            "SDK leased": "pipelined",
        },
        "wrong worker configurations",
    )
    check(len(run["blocks"]) == 5, "expected five process starts")
    expected = {(n, r, c): c for n in ARMS for r in range(20) for c in (1, 8)}
    for b in run["blocks"]:
        counts = collections.Counter(
            (r["arm"], r["round"], r["concurrency"]) for r in b["samples"]
        )
        check(counts == expected, "incomplete or duplicated measurements")
        check(
            all(
                r["worker_claim_ms"] is not None
                and math.isfinite(r["worker_claim_ms"])
                and r["worker_claim_ms"] >= 0
                and math.isfinite(r["ms"])
                and r["ms"] > 0
                for r in b["samples"]
            ),
            "invalid measurement",
        )

    def delta(rows, baseline, field):
        def p95(arm):
            return percentile(
                [r[field] for r in rows if r["concurrency"] == 8 and r["arm"] == arm],
                0.95,
            )

        return 100 * (1 - p95("candidate") / p95(baseline))

    pooled = [r for b in run["blocks"] for r in b["samples"]]

    def outcome(baseline, field, threshold):
        paired = [delta(b["samples"], baseline, field) for b in run["blocks"]]
        reduction = delta(pooled, baseline, field)
        return {
            "reduction_percent": reduction,
            "paired_reductions_percent": paired,
            "met": reduction >= threshold and sum(x > 0 for x in paired) >= 4,
        }

    primary = outcome("0.6 sequential", "worker_claim_ms", 25)
    pipeline = outcome("0.6 pipeline", "ms", 10)
    trials = json.loads(faults.read_text())
    recovered = collections.Counter(
        (r["arm"], r["repeat"], r["crash"], r["outcome"]) for r in trials
    ) == {
        (arm, rep, crash, "exact"): 1
        for arm in ("0.6", "candidate", "SDK leased")
        for rep in range(3)
        for crash in (True, False)
    }
    restarted = all(
        b["reconnect"][arm]["completed_task_recovered_after_server_restart"]
        and b["reconnect"][arm]["client_reconnected"]
        for b in run["blocks"]
        for arm in ARMS
    )
    return {
        "passed_primary_and_recovery": primary["met"] and recovered and restarted,
        "worker_claim_vs_sequential": primary,
        "reply_vs_pipeline": pipeline,
        "verified_in_primary": len(pooled),
        "pending_trials_recovered": recovered,
        "completed_tasks_recovered": restarted,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--timing", type=Path, default=HERE / "turn-delay.json")
    p.add_argument("--faults", type=Path, default=HERE / "turn-pending.json")
    options = p.parse_args()
    scores = score_turn(options.timing, options.faults)
    print(json.dumps(scores, indent=2))
    raise SystemExit(0 if scores["passed_primary_and_recovery"] else 1)
