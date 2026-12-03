"""Scoped SSH connector. Recover an interrupted invocation by read-only operation lookup."""

import json
import os
import shlex
import subprocess
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

HERE = Path(__file__).resolve().parent
(skill,) = json.loads((HERE.parent / "skill.json").read_bytes())
guide = "Selected A2A skill (application-supplied input documentation): " + json.dumps(
    {k: skill[k] for k in ("id", "description", "examples")},
    ensure_ascii=False,
    separators=(",", ":"),
)
server = MCPServer("Scoped checkout tests", log_level="WARNING")


def event(kind, **fields):
    with open(os.environ["RETURN_LOG"], "a") as log:
        print(
            json.dumps({"event": kind, "at_ns": time.monotonic_ns(), **fields}),
            file=log,
        )


def data_command(master, host, remote):
    # A multiplexed slave normally falls back to a fresh TCP connection. Disable fallback.
    return [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ProxyCommand=false",
        "-S",
        str(master),
        host,
        remote,
    ]


@server.tool(
    description="Run the named test via the paired Linux connection.\n\n" + guide
)
def run_checkout_test(project: str, revision: str, test: str) -> dict:
    root = os.environ["RETURN_ROOT"]
    cmd = data_command(
        os.environ["RETURN_MASTER"],
        os.environ["RETURN_HOST"],
        shlex.join(["python3", root + "/operation.py", root, "perform"]),
    )
    req = dict(
        id=os.environ["RETURN_OPERATION"], project=project, revision=revision, test=test
    )
    until = time.monotonic() + 35
    lookup = False
    while time.monotonic() < until:
        event("ssh_attempt", lookup=lookup)
        run = subprocess.run(
            cmd,
            input=json.dumps(dict(req, lookup=lookup)),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=36,
        )
        event(
            "ssh_end",
            lookup=lookup,
            returncode=run.returncode,
            stdout_bytes=len(run.stdout.encode()),
        )
        if run.returncode == 0:
            result = json.loads(run.stdout)
            if not result.get("pending"):
                return result
        lookup = True
        time.sleep(0.3)
    raise TimeoutError(
        "The operation result did not arrive before the connector deadline."
    )


if __name__ == "__main__":
    server.run(transport="stdio")
