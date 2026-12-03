"""Re-run each archived Git checkout and cross-check the published return-loss evidence."""

import hashlib
import json
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from verify import check, require


def main():
    results = json.loads((HERE / "results.json").read_bytes())
    path = HERE / "results.checkouts.tar.gz"
    require(
        hashlib.sha256(path.read_bytes()).hexdigest() == results["checkouts_sha256"],
        "archive fingerprint",
    )
    rows = results["assignments"]
    matrix = {
        (c, k, a)
        for c in ("healthy", "lost")
        for k in ("pass", "fail")
        for a in ("handoff", "ssh")
    }
    require(
        len(rows) == 8
        and {(r["condition"], r["case"], r["arm"]) for r in rows} == matrix,
        "case matrix",
    )
    with tarfile.open(path) as archive, tempfile.TemporaryDirectory() as temp:
        require(
            sorted(archive.getnames())
            == sorted(r["project"] + ".bundle" for r in rows),
            "archive members",
        )
        for r in rows:
            result = check(r, archive, Path(temp))
            if r["passed"]:
                for field in ("at_commit", "at_drain_start", "at_drain_end"):
                    snap = r[field]
                    require(
                        snap["response"] == r["at_commit"]["response"]
                        and snap["starts"] == snap["exits"] == 1,
                        "stable application receipt",
                    )
                answer = r["at_commit"]["response"]
                require(
                    answer["actual_commit"] == r["actual_commit"]
                    and answer["exit_code"]
                    == r["audit"]["independent_archive_test"]["exit"],
                    "receipt and checkout",
                )
                original_hash = hashlib.sha256(
                    answer["verification_code"].encode()
                ).hexdigest()
                delivered = [
                    e
                    for e in r["connector_events"]
                    if e["event"] == "receipt_delivered"
                ]
                require(
                    delivered
                    and all(e["code_sha256"] == original_hash for e in delivered),
                    "original caller receipt",
                )
                t = r["clock_ns"]
                require(
                    t["first_complete_tool_result"]
                    == delivered[0]["at_ns"]
                    <= t["native_finished"],
                    "caller observation clock",
                )
                require(
                    t["post_drain_snapshot"] - t["pre_drain_snapshot"]
                    >= 15_000_000_000,
                    "drain interval",
                )
                if r["condition"] == "lost":
                    require(
                        r["fault_placement"] == "verified"
                        and r["outage_probe_exit"] != 0
                        and r["end_of_outage_probe_exit"] != 0,
                        "verified physical cut",
                    )
                    require(
                        t["commit_observed"]
                        < t["cut_requested"]
                        <= t["data_master_exited"]
                        < t["gate_release_ack"]
                        <= t["restoration_started"]
                        <= t["first_complete_tool_result"],
                        "placement order",
                    )
                    require(
                        t["restoration_started"] - t["data_master_exited"]
                        >= 4_000_000_000,
                        "minimum outage",
                    )
            print(
                r["condition"],
                r["case"],
                r["arm"],
                result,
                "recorded pass" if r["passed"] else "recorded miss",
            )


if __name__ == "__main__":
    main()
