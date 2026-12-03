# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Run the registered, deterministic tools/list comparison on loopback."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from remote_skills import SCRIPT, host, manifest, provider, skill

BASELINE = "d5057021c0fa15de638d5a96fb80e2f32253d305"
PLAN = "c848850"


async def observe(script):
    entries = []
    state = {"headers": {"Cache-Control": "no-cache"}}
    rows = []
    with provider(entries, state=state) as (base, calls):
        async with host(base, "records", script=script) as client:
            for version, advertised, status in (
                (1, "A", 200),
                (1, "A", 200),
                (2, "B", 200),
                (3, None, 200),
                (4, "B", 200),
                (4, "B", 403),
            ):
                entries[:] = [skill("records", advertised)] if advertised else []
                state["headers"]["ETag"] = f'"v{version}"'
                state["status"] = status
                first = len(state["observations"])
                tools = await manifest(client)
                _, found, hint = tools["a2a_ask"]["description"].partition(
                    "Selected A2A skill (application-supplied input documentation): "
                )
                rows.append(
                    {
                        "advertised": advertised,
                        "peer_status": status,
                        "visible_guide": json.loads(hint)["description"]
                        if found
                        else None,
                        "http": state["observations"][first:],
                    }
                )
    return {
        "adapter_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
        "execution_requests": sum(kind != "card" for kind, _ in calls),
        "rows": rows,
    }


def main(output):
    with tempfile.TemporaryDirectory() as temp:
        old = Path(temp) / "remote_mcp.py"
        old.write_bytes(
            subprocess.check_output(
                ["git", "show", BASELINE + ":adapters/remote_mcp.py"], cwd=ROOT
            )
        )
        result = {
            "registration": PLAN,
            "baseline_commit": BASELINE,
            "host": "Python MCP Client 2.3.0 over stdio; explicit uncached tools/list",
            "network": "authenticated loopback, synthetic grammar",
            "baseline": asyncio.run(observe(old)),
            "candidate": asyncio.run(observe(SCRIPT)),
        }
        output.write_text(json.dumps(result, indent=2) + "\n")
        for arm in ("baseline", "candidate"):
            print(
                arm,
                [r["visible_guide"] for r in result[arm]["rows"]],
                "execution requests",
                result[arm]["execution_requests"],
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    main(parser.parse_args().out)
