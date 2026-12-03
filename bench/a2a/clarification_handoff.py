# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Exercise a real Handoff gateway and remote worker across an owner decision."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess as sp
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx
from a2a.client.errors import A2AError
from clarification import ROOT, next_line, run_one, stop
from effect_crash import paired_devices


@contextmanager
def endpoints(opts, token):
    handles = {}

    @contextmanager
    def receiver(remote, directory):
        script = directory / "clarification_worker.py"
        remote(
            "cat > " + shlex.quote(str(script)),
            input=Path(__file__).with_name(script.name).read_text(),
        )
        command = ["python3", "-u", str(script), str(directory)]
        pid = None

        def terminate():
            nonlocal pid
            if pid is not None:
                remote("kill " + pid + " 2>/dev/null || true")
                pid = None

        def start():
            nonlocal pid
            old = pid
            terminate()
            pid = remote(
                f"nohup {shlex.join([*command, 'run'])} >{directory}/app.log 2>&1 </dev/null & echo $!"
            )
            if not pid.isdecimal():
                pid = None
                raise RuntimeError("worker PID unavailable")
            return old != pid

        handles["restart"] = start
        handles["audit"] = lambda q: json.loads(
            remote(shlex.join([*command, "audit"]), input=json.dumps(q))
        )
        try:
            start()
            yield
        finally:
            terminate()

    with ExitStack() as stack:
        _, _, local, digest = stack.enter_context(
            paired_devices(
                opts.host, opts.binary, opts.remote_binary, receiver_setup=receiver
            )
        )
        gateway = None
        address = "127.0.0.1:0"

        def close():
            if gateway is not None and gateway.poll() is None:
                stop(gateway)

        stack.callback(close)

        def start():
            nonlocal gateway, address
            previous = gateway.pid if gateway is not None else None
            close()
            gateway = sp.Popen(
                [
                    opts.binary.resolve(),
                    "--home",
                    local / "profile",
                    "a2a",
                    "--peer",
                    "peer",
                    "--listen",
                    address,
                ],
                env=dict(os.environ, HANDOFF_A2A_TOKEN=token),
                stderr=sp.PIPE,
                text=True,
            )
            match = re.fullmatch(
                r"Handoff A2A listening on (127\.0\.0\.1:\d+)",
                next_line(gateway.stderr, 8),
            )
            if not match or (previous and match[1] != address):
                raise RuntimeError("gateway failed to bind the expected address")
            address = match[1]
            return previous != gateway.pid

        def audit(q):
            if q["op"] == "restart":
                return {"restarted": handles["restart"]() and start()}
            return handles["audit"](q)

        start()
        yield "http://" + address, audit, digest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--remote-binary")
    p.add_argument("--bridge", type=Path, default=ROOT / "adapters/remote_mcp.py")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected a new output file")
    opts.bridge = opts.bridge.resolve()
    rows = []
    for harness, choice, arms in (
        ("codex", "amber", ("direct", "candidate")),
        ("claude", "teal", ("candidate", "direct")),
    ):
        for arm in arms:
            for decision in (choice, "decline"):
                if arm == "direct" and (decision == "decline") != (harness == "claude"):
                    continue
                rows.append(
                    {
                        "harness": harness,
                        "arm": arm,
                        "decision": decision,
                        "passed": False,
                    }
                )
    report = {
        "assignments": rows,
        "local_sha256": hashlib.sha256(opts.binary.read_bytes()).hexdigest(),
        "bridge_sha256": hashlib.sha256(opts.bridge.read_bytes()).hexdigest(),
        "receiver": "qwen2.5:14b-instruct",
        "sources": {
            h: sp.check_output([h, "--version"], text=True).strip()
            for h in ("codex", "claude")
        },
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    token = secrets.token_hex(32)
    with endpoints(opts, token) as (base, audit, digest):
        report["remote_sha256"] = digest
        for row in rows:
            try:
                with tempfile.TemporaryDirectory(prefix="clarify-handoff-") as tmp:
                    project = Path(tmp)
                    sp.run(["git", "init", "-q", project], check=True)
                    run_one(row, opts, base, audit, token, project)
            except (
                OSError,
                A2AError,
                httpx.HTTPError,
                RuntimeError,
                StopIteration,
                ValueError,
                KeyError,
                IndexError,
                sp.SubprocessError,
            ) as error:
                row["error"] = type(error).__name__
            save()
            print(
                row["harness"],
                row["arm"],
                row["decision"],
                row["passed"],
                row.get("terminal"),
                row.get("error"),
                flush=True,
            )


if __name__ == "__main__":
    main()
