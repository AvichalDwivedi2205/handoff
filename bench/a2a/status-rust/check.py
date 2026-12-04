"""Validate matched requests, scope and counts; rank only fully qualified server arms."""

import argparse
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "sustained_checks", HERE.parent / "status-sustained/verify.py"
)
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


def read(path):
    with gzip.open(path, "rt") as src:
        return json.load(src)


def ratio(first, second):
    return [a / b for a, b in zip(first, second, strict=True)]


def winner(rates, p95):
    return (
        median(rates) >= 1.1 and min(rates) > 1 and median(p95) <= 0.90 and max(p95) < 1
    )


def verify(path, cal_path):
    d = read(path)
    cal = read(cal_path)
    assert cal["calibration"] and not d["calibration"]
    assert hashlib.sha256(cal_path.read_bytes()).hexdigest() == d["calibration_sha256"]
    assert (
        d["binaries"] == cal["binaries"] and d["source_sha256"] == cal["source_sha256"]
    )
    for name, h in d["source_sha256"].items():
        assert hashlib.sha256((HERE.parents[2] / name).read_bytes()).hexdigest() == h, (
            name
        )
    arms = {k: [] for k in "HRAG"}
    expected_scope = {
        "wrong_bearer_http": 401,
        "foreign_http": 200,
        "foreign_error": -32001,
        "foreign_has_result": False,
    }
    (qualification,) = cal["blocks"]
    assert (
        qualification["order"]
        == "".join(row["arm"] for row in qualification["servers"])
        == "HRAG"
    )
    eligible = set()
    for row in qualification["servers"]:
        if row.get("qualified") and not row.get("error"):
            assert row["scope_checks"] == expected_scope
            checks.check_probes(qualification["tasks"], row)
            eligible.add(row["arm"])
    failures = []
    sizes = {k: [] for k in arms}
    assert [b["order"] for b in d["blocks"]] == ["HRAG", "RGHA", "GARH", "AHGR"]
    for b in d["blocks"]:
        assert "".join(r["arm"] for r in b["servers"]) == b["order"]
        tasks = b["tasks"]
        assert len(tasks) == len({t["id"] for t in tasks}) == len(
            {t["contextId"] for t in tasks}
        ) == 128 and b["foreign"]["id"] not in {t["id"] for t in tasks}
        assert all(
            t["status"]["state"]
            == "TASK_STATE_" + ("COMPLETED" if i % 2 else "SUBMITTED")
            for i, t in enumerate(tasks)
        )
        for row in b["servers"]:
            a = row["arm"]
            if row.get("error"):
                failures.append((b["order"], a, row["error"]))
                continue
            assert (
                a in eligible
                and row["qualified"]
                and row["scope_checks"] == expected_scope
            )
            sizes[a].append(checks.check_probes(tasks, row))
            arms[a].append(checks.measured(row["measurement"]))
    counts = {k: sum(v["attempted"] for v in bs) for k, bs in arms.items()}
    summary = {
        k: {
            metric: median(b[metric] for b in bs)
            for metric in ("reads_s", "p50_ms", "p95_ms")
        }
        for k, bs in arms.items()
        if len(bs) == 4
    }
    pairs = {}
    for ctrl in "RAG":
        if ctrl not in summary or "H" not in summary:
            continue
        ratios = [
            ratio([r[key] for r in arms["H"]], [r[key] for r in arms[ctrl]])
            for key in ("reads_s", "p95_ms")
        ]
        reverse = [[1 / v for v in values] for values in ratios]
        pairs[ctrl] = {
            "H_over_peer_rate": median(ratios[0]),
            "H_over_peer_p95": median(ratios[1]),
            "all_rate_ratios": ratios[0],
            "all_p95_ratios": ratios[1],
            "winner": "H" if winner(*ratios) else ctrl if winner(*reverse) else None,
            "max_wire_byte_difference": max(
                abs(x - y)
                for bs, cs in zip(sizes["H"], sizes[ctrl], strict=True)
                for x, y in zip(bs, cs, strict=True)
            ),
        }
    return {
        "summary": summary,
        "counts": counts,
        "comparisons": pairs,
        "failed_assignments": failures,
        "blocks": {
            k: [{key: b[key] for key in ("reads_s", "p95_ms", "drain")} for b in bs]
            for k, bs in arms.items()
        },
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("results", type=Path, nargs="?", default=HERE / "results.json.gz")
    p.add_argument("--calibration", type=Path, default=HERE / "calibration.json.gz")
    a = p.parse_args()
    print(json.dumps(verify(a.results, a.calibration), indent=2))
