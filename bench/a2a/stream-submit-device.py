# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Compare native SDK submissions and both settings of one MCP connector."""
import argparse
import asyncio
from collections import Counter
from importlib.metadata import version
import json
import os
from pathlib import Path
import secrets
import statistics
import tempfile

import single_call as original

HERE = Path(__file__).resolve().parent
FROZEN_DRIVER = "952fbea50f144bd890339c04eabb02cf00bb5d46e51a7e9e675328491b6f9af9"
FROZEN_GATEWAY_SOURCE = "d23a5017f67bbc53a9f700b9fc0f26087fc85637112909956ca9c209c40eac2d"
FROZEN_LINUX = "964d3ba2541d5344226dcd0a5bf07e52733b65decb00f5d9cfa698b3a030a4df"
SEND = {"SendMessage", "SendStreamingMessage"}
ARMS = ("blocking", "streaming", "opt_in", "default")


def setup_bridge(directory, bridge):
    # The original stdio caller passes an explicit environment. Set the option
    # inside the launched process, before running the unmodified candidate bytes.
    captured = directory / "remote_mcp.py"
    captured.write_bytes(bridge.read_bytes())
    launchers = {}
    for arm, setting in (("opt_in", "1"), ("default", "0")):
        program = directory / (arm + ".py")
        program.write_text(
            "import os, runpy\n"
            "from pathlib import Path\n"
            f"os.environ['HANDOFF_A2A_STREAM_SEND'] = '{setting}'\n"
            "runpy.run_path(str(Path(__file__).with_name('remote_mcp.py')), run_name='__main__')\n"
        )
        launchers[arm] = program
    return captured, launchers


def assignments():
    rows = []
    for block, (choice, arms) in enumerate(original.ORDER, 1):
        for arm in (*arms, "default"):
            rows.append({"block": block, "choice": choice, "arm": "opt_in" if arm == "bridge" else arm,
                         "cohort": "auxiliary" if arm == "default" else "primary", "passed": False})
    return rows


def summarize(rows):
    report = {}
    for arm in ARMS:
        subset = [r for r in rows if r["arm"] == arm]
        result = {"passed": sum(r["passed"] for r in subset), "assigned": len(subset)}
        report[arm] = result
        total = 0
        for phase in ("question", "answer"):
            stages = [r[phase] for r in subset if phase in r]
            methods = Counter(method for stage in stages for method in stage["methods"])
            total += sum(count for method, count in methods.items() if method != "card")
            result[phase] = {"observed": len(stages), "methods": dict(methods),
                             "median_ms": statistics.median(s["elapsed_ms"] for s in stages) if stages else None}
        result["business_calls"] = total
        result["model_calls"] = sum(r.get("model_calls", 0) for r in subset)
        result["durable_effects"] = sum(r.get("durable_effects", 0) for r in subset)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--gateway-source", type=Path, required=True)
    parser.add_argument("--remote-binary")
    parser.add_argument("--bridge", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = assignments()
    report = {"rows": rows, "packages": {k: version(k) for k in ("a2a-sdk", "mcp", "httpx")},
              "option": "HANDOFF_A2A_STREAM_SEND", "gateway_source_revision": "5d3545a9c853a1be1a97a3708ee051ff6d7900b0",
              "sha256": {name: original.sha(p) for name, p in {
                  "gateway": args.binary, "gateway_source": args.gateway_source, "original_driver": Path(original.__file__),
                  "driver": Path(__file__), "plan": HERE / "stream-submit-device-plan.md", "linux_app": HERE / "clarification_worker.py",
                  "paired_devices": HERE.parent / "effect_crash.py", "endpoint_setup": HERE / "clarification_handoff.py"}.items()}}
    def save():
        tmp = args.output.with_suffix(".partial")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        os.replace(tmp, args.output)
    with args.output.open("x"):
        pass
    save()
    try:
        if report["sha256"]["gateway_source"] != FROZEN_GATEWAY_SOURCE or report["sha256"]["original_driver"] != FROZEN_DRIVER:
            raise ValueError("source differs from registered gateway or original driver")
        token = secrets.token_hex(32)
        with tempfile.TemporaryDirectory() as temporary:
            bridge, launchers = setup_bridge(Path(temporary), args.bridge)
            report["sha256"]["bridge"] = original.sha(bridge)
            report["launcher_sha256"] = {k: original.sha(v) for k, v in launchers.items()}
            save()
            with original.endpoints(args, token) as (base, audit, linux_hash), original.relay(base) as (url, methods):
                report["sha256"]["linux_binary"] = linux_hash
                if linux_hash != FROZEN_LINUX:
                    raise ValueError("Linux binary differs from registered control")
                for row in rows:
                    arm = row["arm"]
                    trial = {"block": row["block"], "choice": row["choice"], "arm": "bridge" if arm in launchers else arm,
                             "passed": False}
                    try:
                        asyncio.run(original.trial(trial, url, token, methods, launchers.get(arm, bridge), audit))
                    except Exception as exc:
                        row["error"] = type(exc).__name__
                    for k, v in trial.items():
                        if k not in ("arm", "choice", "block"):
                            row[k] = v
                    counts = [Counter(row.get(phase, {}).get("methods", [])) for phase in ("question", "answer")]
                    row["one_executing_send_per_turn"] = all(sum(c[m] for m in SEND) == 1 for c in counts)
                    intended = "SendStreamingMessage" if arm in ("streaming", "opt_in") else "SendMessage"
                    row["configured_method_used"] = all(c[intended] == 1 for c in counts)
                    row["passed"] = row["passed"] and row["one_executing_send_per_turn"] and row["configured_method_used"]
                    save()
                    print(row["block"], arm, row["passed"], [dict(c) for c in counts], flush=True)
    except Exception as exc:
        report["setup_error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    summary = report["summary"] = summarize(rows)
    report["gate"] = all(r["passed"] for r in rows) and (
        summary["blocking"]["business_calls"] == summary["streaming"]["business_calls"] == 6
        and summary["opt_in"]["business_calls"] <= 12
        and summary["opt_in"]["business_calls"] < summary["default"]["business_calls"])
    save()
    return int(not report["gate"])


if __name__ == "__main__":
    raise SystemExit(main())
