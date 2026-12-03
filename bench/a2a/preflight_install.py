# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""Check the public operator command against an independently served, private card."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from remote_skills import KEY, provider, skill  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.revision):
        parser.error("Pass a full Git commit.")
    url = f"https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/{args.revision}/adapters/remote_mcp.py"
    with urlopen(url, timeout=20) as response:
        source_hash = hashlib.sha256(response.read()).hexdigest()

    rows = []
    with tempfile.TemporaryDirectory() as cwd:
        for selection, expected, exit_code in [
            ("records", "selected", 0),
            ("recrods", "missing", 1),
        ]:
            with provider([skill("records", "Look up one record.")]) as (base, calls):
                proc = subprocess.run(
                    ["uv", "run", "--script", url, "--check"],
                    cwd=cwd,
                    env={
                        **os.environ,
                        "HANDOFF_AGENT_URL": base,
                        "HANDOFF_A2A_TOKEN": KEY,
                        "HANDOFF_A2A_SKILL_ID": selection,
                    },
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            status = json.loads(proc.stdout)
            rows.append({
                "selection": selection,
                "result": status,
                "exit_code": proc.returncode,
                "observed_requests": calls,
                "passed": (
                    proc.returncode == exit_code
                    and status == {
                        "scope": "agent_card_discovery",
                        "status": expected,
                        "execution_requests": 0,
                    }
                    and calls == [("card", "/.well-known/agent-card.json")]
                ),
            })
    report = {"url": url, "download_sha256": source_hash, "assignments": rows}
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    return 0 if all(row["passed"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
