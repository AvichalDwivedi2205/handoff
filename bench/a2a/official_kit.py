"""Run a frozen subset of the upstream A2A ACTS corpus against a disposable gateway."""

import argparse
import collections
import hashlib
import json
import os
import re
import secrets
import subprocess as sp
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from a2a_turns import local_pair, stop

REV = "604239c697f03f9b1c012c918caf3bb543c8e4ed"
PLAN = HERE / "official_kit_plan.md"
BEHAVIORS = (
    "tck-complete-task",
    "tck-long-running",
    "tck-stream-basic",
    "tck-multi-turn",
)
LAUNCH = """import os, acts_runner, run_acts
acts_runner.ACTS_AUTH_TOKEN = os.environ.pop("HANDOFF_KIT_FIXTURE_BEARER")
raise SystemExit(run_acts.main())
"""


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def service(binary, directory, stack):
    pair = local_pair(binary, None, directory, stack)
    origin, dest = directory / "origin", directory / "dest"
    pair.cli(
        dest,
        "pair",
        "--name",
        "origin",
        "--key",
        pair.cli(origin, "card")["public_key"],
        "--via",
        "socket:" + str(origin / "peer.sock"),
    )
    proc = sp.Popen([binary, "--home", origin, "serve"], stdout=sp.DEVNULL)
    stack.callback(stop, proc)
    gateway, (url, credential) = pair.gateway(binary)
    worker = sp.Popen(
        [
            binary,
            "--home",
            dest,
            "worker",
            "--peer",
            "origin",
            "--name",
            "acts-fixture",
        ],
        stdin=sp.PIPE,
        stdout=sp.PIPE,
        text=True,
    )
    stack.callback(stop, worker)
    finished = threading.Event()
    calls = collections.Counter()
    errors = []

    def tool(name, args):
        wire = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
        worker.stdin.write(json.dumps(wire) + "\n")
        worker.stdin.flush()
        result = json.loads(worker.stdout.readline())["result"]
        if result.get("isError"):
            raise RuntimeError("worker tool failed: " + name)
        return json.loads(result["content"][0]["text"])

    def perform():
        while not finished.is_set():
            claim = str(uuid.uuid4())
            item = tool("handoff_claim", {"claim_id": claim, "wait_seconds": 1})
            if item["state"] != "held":
                continue
            text = item["message"]["goal"]
            prefix = text.split(maxsplit=1)[0]
            if prefix == "tck-long-running":
                time.sleep(1.5)
            if prefix == "tck-stream-basic":
                time.sleep(0.05)
            if prefix == "tck-multi-turn" or text == "here is more input":
                answer = {
                    "state": "input_required",
                    "answer": "Please choose the next input.",
                }
            elif prefix in BEHAVIORS or text == "done":
                answer = {"answer": "Fixture completed."}
            else:
                raise ValueError("unexpected application operation")
            tool("handoff_complete", {"claim_id": claim, **answer})
            calls[prefix if prefix in BEHAVIORS else "continuation"] += 1

    def run():
        try:
            perform()
        except Exception as exc:
            errors.append(type(exc).__name__ + ": " + str(exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def close():
        finished.set()
        thread.join(timeout=3)

    stack.callback(close)
    return url.removesuffix("/a2a"), credential, calls, errors


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--kit",
        type=Path,
        required=True,
        help="untouched upstream Git checkout at pinned commit",
    )
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("provide a fresh result path")
    kit = opts.kit.resolve()
    rev = sp.check_output(["git", "-C", kit, "rev-parse", "HEAD"], text=True).strip()
    changes = sp.check_output(
        ["git", "-C", kit, "status", "--porcelain", "--untracked-files=no"], text=True
    )
    if rev != REV or changes:
        p.error("use the exact clean upstream commit " + REV)
    cases = PLAN.read_text().split("```text\n", 1)[1].split("```", 1)[0].split()
    assert len(set(cases)) == len(cases) and all(
        re.fullmatch(r"[A-Z0-9-]+", c) for c in cases
    )
    with (
        tempfile.TemporaryDirectory(prefix="ha-", dir="/tmp") as tmp,
        ExitStack() as stack,
    ):
        directory = Path(tmp)
        base, token, calls, errors = service(opts.binary.resolve(), directory, stack)
        behaviors = directory / "behaviors.json"
        behaviors.write_text(
            json.dumps(
                {"acts_version": "1.0", "behaviors": [{"prefix": s} for s in BEHAVIORS]}
            )
        )
        result = sp.run(
            [
                "uv",
                "run",
                "--locked",
                "--no-dev",
                "--python",
                "3.11",
                "python",
                "-c",
                LAUNCH,
                "--sut-url",
                base,
                "--sdk",
                "handoff",
                "--language",
                "rust",
                "--transport",
                "jsonrpc",
                "--behaviors",
                str(behaviors),
                "--json",
                *[a for id_ in cases for a in ("-t", id_)],
            ],
            cwd=kit,
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "HANDOFF_KIT_FIXTURE_BEARER": token, "UV_FROZEN": "1"},
        )
        if not result.stdout.strip().startswith("{"):
            raise RuntimeError(
                "kit setup failed: " + result.stderr.replace(token, "[redacted]")[-900:]
            )
        if token in result.stdout:
            raise RuntimeError("upstream report contains private fixture credential")
        report = json.loads(result.stdout)
        observed = [r["id"] for suite in report["suites"] for r in suite["tests"]]
        assert sorted(observed) == sorted(cases)
        evidence = {
            "kit_revision": rev,
            "kit_lock_sha256": sha(kit / "uv.lock"),
            "plan_sha256": sha(PLAN),
            "binary_sha256": sha(opts.binary),
            "driver_sha256": sha(Path(__file__)),
            "upstream_exit_code": result.returncode,
            "worker_completed_calls": dict(calls),
            "worker_errors": errors,
            "report": report,
        }
        opts.output.write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps(report["summary"]))
        for suite in report["suites"]:
            for test in suite["tests"]:
                if test["result"] != "pass":
                    print(
                        test["id"],
                        test["result"],
                        test.get("failure", test.get("skip_reason")),
                    )
        if errors:
            raise RuntimeError("receiver errors: " + repr(errors))


if __name__ == "__main__":
    main()
