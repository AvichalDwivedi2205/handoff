"""Recount every recorded read and paired timing contrast without a network or model."""

import argparse
import gzip
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ORDERS = ("HJS", "JSH", "SHJ", "HSJ", "SJH", "JHS")
CLASSES = ("submitted0", "completed0", "submitted2", "completed2")


def quantile(values, q):
    ordered = sorted(values)
    return ordered[math.ceil(len(ordered) * q) - 1] / 1_000_000


def summarize(path):
    data = json.load(gzip.open(path, "rt"))
    assert not data["calibration"] and len(data["blocks"]) == 6
    for name, h in data["source_sha256"].items():
        assert hashlib.sha256((HERE / name).read_bytes()).hexdigest() == h
    agg = {
        arm: {
            load: {"rows": [], "classes": {k: [] for k in CLASSES}} for load in (1, 10)
        }
        for arm in "HJS"
    }
    total = 0
    for number, block in enumerate(data["blocks"], 1):
        assert block["number"] == number and block["order"] == ORDERS[number - 1]
        assert "".join(r["arm"] for r in block["servers"]) == block["order"]
        submitted, completed = block["visible"]
        assert len(submitted["history"]) == 1 and len(completed["history"]) == 3
        assert block["foreign"]["id"] not in (submitted["id"], completed["id"])
        for r in block["servers"]:
            assert r["scope_checks"] == {
                "wrong_bearer_http": 401,
                "foreign_http": 200,
                "foreign_error": -32001,
                "foreign_has_result": False,
            }
            assert len(r["probes"]) == 4
            sizes = []
            for idx, p in enumerate(r["probes"]):
                src = block["visible"][idx % 2]
                n = 0 if idx < 2 else 2
                assert p["request"]["params"] == {"id": src["id"], "historyLength": n}
                assert len(p["raw_body"].encode()) == p["bytes"]
                value = json.loads(p["raw_body"])
                expected = {**src, "status": src["status"].copy()}
                actual = value["result"]
                stamp = actual["status"]["timestamp"]
                assert datetime.fromisoformat(stamp) == datetime.fromisoformat(
                    src["status"]["timestamp"]
                )
                expected["status"]["timestamp"] = stamp
                if n:
                    expected["history"] = src["history"][-n:]
                else:
                    expected.pop("history")
                    assert actual.pop("history", []) == []
                assert value == {"jsonrpc": "2.0", "id": 1, "result": expected}
                sizes.append(p["bytes"])
            assert [v["load"] for v in r["groups"]] == (
                [1, 10] if number % 2 else [10, 1]
            )
            for group in r["groups"]:
                load = group["load"]
                per_reader = 2048 if load == 1 else 512
                assert group["passed"] and group["planned"] == load * per_reader
                assert set(group["latency_ns"]) == {str(i) for i in range(load)}
                all_samples = []
                buckets = {k: [] for k in CLASSES}
                for lane, times in group["latency_ns"].items():
                    assert len(times) == per_reader and min(times) > 0
                    for i, v in enumerate(times):
                        buckets[CLASSES[(i + int(lane)) % 4]].append(v)
                    all_samples.extend(times)
                entry = agg[r["arm"]][load]
                entry["rows"].append(
                    {
                        "block": number,
                        "p50_ms": quantile(all_samples, 0.5),
                        "p95_ms": quantile(all_samples, 0.95),
                        "rate": len(all_samples) * 1e9 / group["elapsed_ns"],
                        "bytes": sizes,
                    }
                )
                for k, v in buckets.items():
                    entry["classes"][k].append(
                        {
                            "samples": len(v),
                            "p50_ms": quantile(v, 0.5),
                            "p95_ms": quantile(v, 0.95),
                        }
                    )
                total += len(all_samples)
    assert total == 129024
    result = {"verified_reads": total, "arms": {}, "comparisons": {}}
    for arm, loads in agg.items():
        result["arms"][arm] = {}
        for load, entry in loads.items():
            r = entry["rows"]
            result["arms"][arm][load] = {
                k: median(v[k] for v in r) for k in ("p50_ms", "p95_ms", "rate")
            }
            result["arms"][arm][load].update(
                blocks=r,
                classes={
                    k: {
                        "samples": sum(g["samples"] for g in groups),
                        **{
                            m: median(g[m] for g in groups)
                            for m in ("p50_ms", "p95_ms")
                        },
                    }
                    for k, groups in entry["classes"].items()
                },
            )
    for baseline in ("J", "S"):
        result["comparisons"][baseline] = {}
        for load in (1, 10):
            h = result["arms"]["H"][load]["blocks"]
            b = result["arms"][baseline][load]["blocks"]
            ps = [a["p95_ms"] / c["p95_ms"] for a, c in zip(h, b, strict=True)]
            rates = [a["rate"] / c["rate"] for a, c in zip(h, b, strict=True)]
            fp = sum(p < 1 for p in ps)
            ft = sum(v > 1 for v in rates)
            result["comparisons"][baseline][load] = {
                "p95_ratio": median(ps),
                "throughput_ratio": median(rates),
                "faster_p95_blocks": fp,
                "higher_throughput_blocks": ft,
                "passes": median(ps) <= 0.9
                and median(rates) >= 1.1
                and fp >= 5
                and ft >= 5,
                "paired_p95_ratios": ps,
                "paired_throughput_ratios": rates,
            }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?", default=HERE / "results.json.gz")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = summarize(args.path)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(result["verified_reads"], "verified reads")
        for arm, loads in result["arms"].items():
            for load, r in loads.items():
                print(
                    arm,
                    load,
                    "p50_ms",
                    round(r["p50_ms"], 4),
                    "p95_ms",
                    round(r["p95_ms"], 4),
                    "reads/s",
                    round(r["rate"], 1),
                )
        for baseline, loads in result["comparisons"].items():
            for load, r in loads.items():
                print(
                    "H vs",
                    baseline,
                    load,
                    "p95 ratio",
                    round(r["p95_ratio"], 4),
                    "rate ratio",
                    round(r["throughput_ratio"], 4),
                    "favorable blocks",
                    r["faster_p95_blocks"],
                    r["higher_throughput_blocks"],
                    "passes",
                    r["passes"],
                )
