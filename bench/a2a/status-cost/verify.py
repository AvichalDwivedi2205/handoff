"""Verify the registered work and recompute throughput and nearest-rank p95."""

import gzip
import json
import math
import sys
from pathlib import Path
from statistics import median

LABELS = (
    "submitted / omitted",
    "completed / omitted",
    "submitted / two",
    "completed / two",
)


def p95_ns(values):
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def read(path):
    with gzip.open(path, "rt") as source:
        data = json.load(source)
    assert len(data["groups"]) == 16
    blocks = {}
    for pair in range(1, 9):
        arms = ["before", "after"] if pair % 2 else ["after", "before"]
        loads = [1, 10] if pair in {1, 4, 5, 8} else [10, 1]
        for j, arm in enumerate(arms):
            row = data["groups"][2 * (pair - 1) + j]
            assert (row["pair"], row["arm"], row["setup"]) == (pair, arm, "complete")
            assert [g["load"] for g in row["groups"]] == loads
            for g in row["groups"]:
                load = g["load"]
                assert g["passed"] and g["elapsed_ns"] > 0
                assert set(g["latency_ns"]) == set(map(str, range(load)))
                classes = [[] for _ in LABELS]
                count = 2048 if load == 1 else 512
                assert g["planned"] == count * load
                for lane, values in g["latency_ns"].items():
                    assert len(values) == count and all(n > 0 for n in values)
                    for i, n in enumerate(values):
                        classes[(i + int(lane)) % 4].append(n)
                all_ns = [v for group in classes for v in group]
                blocks[pair, arm, load] = {
                    "p95_us": p95_ns(all_ns) / 1000,
                    "reads_s": len(all_ns) * 1e9 / g["elapsed_ns"],
                    **{
                        name: p95_ns(values) / 1000
                        for name, values in zip(LABELS, classes, strict=True)
                    },
                }
    return blocks


def main():
    path = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(__file__).with_name("results.json.gz")
    )
    blocks = read(path)
    for load in (1, 10):
        print(
            f"{load} readers\nPair | Before p95 µs | After p95 µs | Before reads/s | After reads/s"
        )
        for p in range(1, 9):
            old, new = (blocks[p, arm, load] for arm in ("before", "after"))
            print(
                f"{p} | {old['p95_us']:.2f} | {new['p95_us']:.2f} | {old['reads_s']:.1f} | {new['reads_s']:.1f}"
            )
        for metric in ["p95_us", "reads_s", *LABELS]:
            before = [blocks[p, "before", load][metric] for p in range(1, 9)]
            after = [blocks[p, "after", load][metric] for p in range(1, 9)]
            ratio = [b / a for a, b in zip(before, after, strict=True)]
            adverse = sum(r < 1 if metric == "reads_s" else r > 1 for r in ratio)
            print(
                f"{metric} medians {median(before):.2f} → {median(after):.2f}, median paired ratio {median(ratio):.4f}, {adverse}/8 in adverse direction"
            )
    print("Verified 114,688 scored reads.")


if __name__ == "__main__":
    main()
