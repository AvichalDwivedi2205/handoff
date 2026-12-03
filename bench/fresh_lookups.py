"""Run six balanced blocks on independently prepared, disposable Codex/T3 sessions."""

import argparse
import concurrent.futures
import hashlib
import itertools
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARMS = ("same_turn", "previous", "native")


def episode(args, block, arm):
    env = dict(os.environ, T3CODE_HOME=str(args.t3_base))
    for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "T3CODE_THREAD_ID"):
        env.pop(key, None)

    def invoke(argv, timeout):
        return subprocess.run(
            argv,
            cwd=args.project,
            env=env,
            text=True,
            capture_output=True,
            check=True,
            timeout=timeout,
        ).stdout

    phase = "origin_setup"
    try:
        init = invoke(
            [
                "codex",
                "exec",
                "--ignore-user-config",
                "-m",
                args.model,
                "-c",
                'model_reasoning_effort="low"',
                "--json",
                "Reply only READY for this disposable integration test.",
            ],
            120,
        )
        events = [json.loads(line) for line in init.splitlines()]
        if not any(e["type"] == "turn.completed" for e in events):
            raise RuntimeError("origin unavailable")
        origin = next(e["thread_id"] for e in events if e["type"] == "thread.started")
        phase = "recipient_setup_or_driver"
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "trial.json"
            invoke(
                [
                    sys.executable,
                    ROOT / "bench/live_returns.py",
                    "--arm",
                    arm,
                    "--model",
                    args.model,
                    "--codex-thread",
                    origin,
                    "--fresh-recipient",
                    *(["--enroll-recipient"] if args.enroll_recipient else []),
                    "--t3-base",
                    args.t3_base,
                    "--project",
                    args.project,
                    "--previous",
                    args.binary,
                    "--binary",
                    args.binary,
                    "--t3-cli",
                    args.t3_cli,
                    "--output",
                    output,
                ],
                300,
            )
            trial = json.loads(output.read_text())["rows"][0]
        # Keep measurement data. Profiles, session IDs, lookup keys and transcripts stay local.
        keep = (
            "failed_phase",
            "readiness_verified",
            "enrollment_s",
            "origin_turns",
            "exact",
            "seconds",
            "tool_result_correct",
            "origin_output_correct",
            "destination_confirmed",
            "trace_s",
            "trace_error",
        )
        row = {k: trial[k] for k in keep if k in trial}
        if "error" in trial:
            row["error_type"] = trial["error"].partition(":")[0]
    except (
        OSError,
        subprocess.SubprocessError,
        RuntimeError,
        ValueError,
        StopIteration,
        KeyError,
    ) as error:
        row = {
            "exact": False,
            "failed_phase": phase,
            "error_type": type(error).__name__,
        }
    row.update(block=block, arm=arm)
    print(
        block,
        arm,
        row["exact"],
        row.get("seconds", row.get("failed_phase")),
        flush=True,
    )
    return row


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "t3-base", "t3-cli", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument(
        "--same-turn-only",
        action="store_true",
        help="Retest six fresh same-turn lookups.",
    )
    p.add_argument("--jobs", type=int, choices=range(1, 7), default=1)
    p.add_argument("--enroll-recipient", action="store_true", help="Verify the scoped receiving CLI in the native session before each same-turn lookup.")
    options = p.parse_args()
    if options.enroll_recipient and not options.same_turn_only:
        p.error("--enroll-recipient requires --same-turn-only")
    for key in ("project", "t3_base", "t3_cli", "output"):
        setattr(options, key, getattr(options, key).resolve())
    options.binary = options.binary.resolve()
    orders = (
        [("same_turn",)] * 6
        if options.same_turn_only
        else list(itertools.permutations(ARMS))
    )
    report = {
        "design": "six fresh same-turn lookups"
        if options.same_turn_only
        else "six counterbalanced blocks, a fresh origin and destination per assignment",
        "recipient_enrollment": options.enroll_recipient,
        "deadline_s": 120,
        "same_turn_wait_s": 45,
        "jobs": options.jobs,
        "model": options.model,
        "codex": subprocess.check_output(["codex", "--version"], text=True).strip(),
        "t3": subprocess.check_output([options.t3_cli, "--version"], text=True).strip(),
        "binary_sha256": hashlib.sha256(options.binary.read_bytes()).hexdigest(),
        "rows": [],
    }
    with concurrent.futures.ThreadPoolExecutor(options.jobs) as pool:
        # Each block runs one arm at a time. Complete each position across blocks
        # before advancing so concurrent blocks cannot share session queues.
        for position in range(len(orders[0])):
            pending = [
                pool.submit(episode, options, i, order[position])
                for i, order in enumerate(orders, 1)
            ]
            for task in concurrent.futures.as_completed(pending):
                report["rows"].append(task.result())
                tmp = options.output.with_suffix(".tmp")
                tmp.write_text(json.dumps(report, indent=2) + "\n")
                tmp.replace(options.output)
    same_turn = [r for r in report["rows"] if r["arm"] == "same_turn"]
    verified = sum(r["exact"] for r in same_turn)
    print(f"Verified {verified} of {len(same_turn)} same-turn assignments.")
    raise SystemExit(0 if len(same_turn) == 6 and verified >= 5 else 1)
