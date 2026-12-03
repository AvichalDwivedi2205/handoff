"""One typed, owner-scoped SSH test action for a stdio MCP host."""

import json
import os
import shlex
import subprocess as sp
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

ROOT = Path(__file__).resolve().parent
(skill,) = json.loads((ROOT / "skill.json").read_text())
guide = "Selected A2A skill (application-supplied input documentation): " + json.dumps(
    {k: skill[k] for k in ("id", "description", "examples")},
    ensure_ascii=False,
    separators=(",", ":"),
)
server = MCPServer("Scoped checkout tests", log_level="WARNING")


@server.tool(
    description="Run the named test via the paired Linux connection.\n\n" + guide
)
def run_checkout_test(project: str, revision: str, test: str) -> dict:
    request = json.dumps({"project": project, "revision": revision, "test": test})
    # All SSH command tokens come from the trusted fixture configuration.
    # Model-supplied values are parsed as JSON by the isolated Linux action.
    command = shlex.join(
        [
            "python3",
            os.environ["REVIEW_RECEIVER"],
            os.environ["REVIEW_REMOTE_ROOT"],
            "execute",
        ]
    )
    start = time.monotonic()
    with open(os.environ["REVIEW_LOCAL_AUDIT"], "a") as audit:
        audit.write(json.dumps({"event": "ssh_start"}) + "\n")
    try:
        reply = sp.run(
            [
                "ssh",
                "-T",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-S",
                os.environ["REVIEW_MASTER"],
                os.environ["REVIEW_HOST"],
                command,
            ],
            input=request,
            text=True,
            stdout=sp.PIPE,
            stderr=sp.DEVNULL,
            check=True,
            timeout=22,
        )
        return json.loads(reply.stdout)
    finally:
        with open(os.environ["REVIEW_LOCAL_AUDIT"], "a") as audit:
            audit.write(
                json.dumps(
                    {
                        "event": "ssh_end",
                        "elapsed_ms": round(1000 * (time.monotonic() - start), 2),
                    }
                )
                + "\n"
            )


if __name__ == "__main__":
    server.run(transport="stdio")
