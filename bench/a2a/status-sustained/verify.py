"""Audit the saved scope/shape checks, request schedules, counts and latency histograms."""

import argparse
import collections
import gzip
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ORDERS = ("HJS", "JSH", "SHJ")


def percentile(hist, q):
    target = math.ceil(sum(hist.values()) * q)
    count = 0
    for upper, n in sorted(hist.items()):
        count += n
        if count >= target:
            return upper / 100  # ten microseconds per bucket, expressed in milliseconds
    raise ValueError("empty histogram")


def check_probes(tasks, server):
    sizes = []
    assert len(server["probes"]) == 2 * len(tasks)
    for no, p in enumerate(server["probes"]):
        # Each (submitted, completed) task pair has the four baseline probe classes.
        task = tasks[(no // 4) * 2 + no % 2]
        limit = 0 if no % 4 < 2 else 2
        assert p["request"]["params"] == {"id": task["id"], "historyLength": limit}
        assert len(p["raw_body"].encode()) == p["bytes"]
        value = json.loads(p["raw_body"])
        expected = {**task, "status": task["status"].copy()}
        actual = value["result"]
        stamp = actual["status"]["timestamp"]
        assert datetime.fromisoformat(stamp) == datetime.fromisoformat(
            task["status"]["timestamp"]
        )
        expected["status"]["timestamp"] = stamp
        if limit:
            expected["history"] = task["history"][-limit:]
        else:
            expected.pop("history")
            assert actual.pop("history", []) == []
        assert value == {"jsonrpc": "2.0", "id": 1, "result": expected}
        sizes.append(p["bytes"])
    return sizes


def measured(g):
    assert g["passed"] and (
        g["warm_seconds"],
        g["measure_seconds"],
        g["bucket_ns"],
    ) == (12, 20, 10_000)
    assert sorted(l["lane"] for l in g["lanes"]) == list(range(10))
    complete = attempted = warm = drain = 0
    seconds = [0] * 20
    hists = [collections.Counter() for _ in range(21)]
    exposure = [0] * 256
    for lane in g["lanes"]:
        assert len(lane["durations"]) == 21 and len(lane["checked"]) == 20
        n = lane["attempted"]
        start = lane["start_probe"]
        assert start == (lane["lane"] * 17 + lane["warm"]) % 256 and n >= 256
        quot, remainder = divmod(n, 256)
        implied = [quot + ((i - start) % 256 < remainder) for i in range(256)]
        assert lane["probes"] == implied
        assert n == sum(lane["checked"]) + lane["drain"] and lane["drain"] in (0, 1)
        for sec, hist in enumerate(lane["durations"]):
            h = {int(k): v for k, v in hist.items()}
            assert all(k > 0 and v > 0 for k, v in h.items())
            assert sum(h.values()) == (
                lane["checked"][sec] if sec < 20 else lane["drain"]
            )
            hists[sec].update(h)
            if sec < 20:
                seconds[sec] += lane["checked"][sec]
        exposure = [a + b for a, b in zip(exposure, implied, strict=True)]
        attempted += n
        warm += lane["warm"]
        drain += lane["drain"]
    complete = sum(seconds)
    hist = sum(hists, collections.Counter())
    assert attempted == complete + drain == sum(hist.values()) == sum(exposure)
    return {
        "warm_reads": warm,
        "attempted": attempted,
        "checked_by_cutoff": complete,
        "drain": drain,
        "reads_s": complete / 20,
        "p50_ms": percentile(hist, 0.5),
        "p95_ms": percentile(hist, 0.95),
        "per_second": [
            {"checked": n, "p50_ms": percentile(h, 0.5), "p95_ms": percentile(h, 0.95)}
            for n, h in zip(seconds, hists[:20], strict=True)
        ],
        "probe_exposure_range": [min(exposure), max(exposure)],
        "class_totals": [sum(exposure[i::4]) for i in range(4)],
    }


def verify(path):
    data = json.load(gzip.open(path, "rt"))
    assert not data["calibration"] and [b["order"] for b in data["blocks"]] == list(
        ORDERS
    )
    for name, h in data["source_sha256"].items():
        assert hashlib.sha256((HERE.parent / name).read_bytes()).hexdigest() == h
    result = {
        "arms": {arm: {"blocks": []} for arm in "HJS"},
        "comparisons": {},
        "warm_reads": 0,
        "measured_attempts": 0,
        "checked_by_cutoff": 0,
        "drained": 0,
    }
    for block in data["blocks"]:
        tasks = block["tasks"]
        assert (
            len(tasks)
            == len({t["id"] for t in tasks})
            == len({t["contextId"] for t in tasks})
            == 128
        )
        assert block["foreign"]["id"] not in {t["id"] for t in tasks}
        assert "".join(s["arm"] for s in block["servers"]) == block["order"]
        assert len({t["history"][0]["parts"][0]["text"] for t in tasks}) == 128
        assert len({t["artifacts"][0]["parts"][0]["text"] for t in tasks[1::2]}) == 64
        sizes = None
        for server in block["servers"]:
            assert server["scope_checks"] == {
                "wrong_bearer_http": 401,
                "foreign_http": 200,
                "foreign_error": -32001,
                "foreign_has_result": False,
            }
            counts = check_probes(tasks, server)
            if sizes is None:
                sizes = counts
            assert sizes == counts
            row = measured(server["measurement"])
            result["arms"][server["arm"]]["blocks"].append(row)
            for key, field in (
                ("warm_reads", "warm_reads"),
                ("measured_attempts", "attempted"),
                ("checked_by_cutoff", "checked_by_cutoff"),
                ("drained", "drain"),
            ):
                result[key] += row[field]
    for a in result["arms"].values():
        for k in ("reads_s", "p50_ms", "p95_ms"):
            a[k] = median(r[k] for r in a["blocks"])
    for comp in "JS":
        pairs = list(
            zip(
                result["arms"]["H"]["blocks"],
                result["arms"][comp]["blocks"],
                strict=True,
            )
        )
        p = [a["p95_ms"] / b["p95_ms"] for a, b in pairs]
        t = [a["reads_s"] / b["reads_s"] for a, b in pairs]
        result["comparisons"][comp] = {
            "p95_ratio": median(p),
            "throughput_ratio": median(t),
            "p95_ratios": p,
            "throughput_ratios": t,
            "passes": median(p) <= 0.9
            and median(t) >= 1.1
            and max(p) < 1
            and min(t) > 1,
        }
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path, nargs="?", default=HERE / "results.json.gz")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()
    report = verify(args.path)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            report["measured_attempts"],
            "verified;",
            report["checked_by_cutoff"],
            "by cutoff;",
            report["drained"],
            "drained;",
            report["warm_reads"],
            "warm",
        )
        for arm, summary in report["arms"].items():
            print(arm, summary["reads_s"], summary["p50_ms"], summary["p95_ms"])
        for arm, c in report["comparisons"].items():
            print("H vs", arm, c)
