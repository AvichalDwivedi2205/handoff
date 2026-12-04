# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""Recreate the development comparison with two fresh task receipts on a private Linux GPU host."""

import argparse
import json
import re
import shlex
import subprocess as sp
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", required=True)
    p.add_argument("--caller", choices=("claude", "codex"), default="claude")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument(
        "--handoff", type=Path, default=HERE.parents[1] / "target/release/handoff"
    )
    args = p.parse_args()
    if args.out.exists() or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", args.host):
        p.error("requires a fresh output path and an SSH alias")
    ssh = [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        args.host,
    ]
    root = sp.check_output(
        [*ssh, "umask 077; mktemp -d /tmp/hsrv-XXXXXXXX"], text=True
    ).strip()
    if not re.fullmatch(r"/tmp/hsrv-[a-zA-Z0-9]+", root):
        raise ValueError("unexpected remote scratch directory")
    try:
        sp.run(
            [
                "scp",
                "-q",
                str(HERE / "provision.py"),
                str(HERE / "destination.py"),
                args.host + ":" + root + "/",
            ],
            check=True,
        )
        cmd = shlex.join(["python3", root + "/provision.py", root])
        install = json.loads(sp.check_output([*ssh, cmd], text=True))
        print("Pinned destination binaries and project fixture ready.", flush=True)
        sp.run(
            [
                sys.executable,
                str(HERE / "run.py"),
                "--host",
                args.host,
                "--caller",
                args.caller,
                "--remote-root",
                root,
                "--handoff",
                str(args.handoff),
                "--out",
                str(args.out),
            ],
            check=True,
        )
        report = json.loads(args.out.read_text())
        report["provisioning"] = install
        args.out.write_text(json.dumps(report, indent=2) + "\n")
    finally:
        sp.run([*ssh, shlex.join(["rm", "-rf", "--", root])], check=True)


if __name__ == "__main__":
    main()
