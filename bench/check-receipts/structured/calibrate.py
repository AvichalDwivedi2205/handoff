"""Throwaway native-schema calibration; no external tools and no CI records."""

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

SCHEMA = {
    "type": "object",
    "properties": {"marker": {"type": "string", "enum": ["SYNTHETIC-OK"]}},
    "required": ["marker"],
    "additionalProperties": False,
}


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tools", default="")
    opts = parser.parse_args()
    if opts.out.exists():
        raise SystemExit("Use a fresh evidence path")
    with tempfile.TemporaryDirectory() as project:
        start = time.monotonic()
        proc = subprocess.run(
            [
                "claude",
                "-p",
                "--model",
                "claude-haiku-5-5",
                "--strict-mcp-config",
                "--mcp-config",
                '{"mcpServers":{}}',
                "--tools",
                opts.tools,
                "--permission-mode",
                "dontAsk",
                "--allowedTools",
                "StructuredOutput",
                "--disable-slash-commands",
                "--no-session-persistence",
                "--max-budget-usd",
                "0.50",
                "--verbose",
                "--output-format",
                "stream-json",
                "--json-schema",
                json.dumps(SCHEMA),
                "--",
                "Return marker SYNTHETIC-OK.",
            ],
            cwd=project,
            env={k: v for k, v in os.environ.items() if k != "CLAUDECODE"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        seconds = round(time.monotonic() - start, 3)
    events = [
        json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")
    ]
    end = next((e for e in reversed(events) if e.get("type") == "result"), {})
    evidence = {
        "cli": subprocess.check_output(["claude", "--version"], text=True).strip(),
        "model": "claude-haiku-5-5",
        "tools_flag": opts.tools,
        "exit": proc.returncode,
        "seconds": seconds,
        "init_tools": [
            t
            for e in events
            if e.get("type") == "system" and e.get("subtype") == "init"
            for t in e.get("tools", [])
        ],
        "tool_uses": [
            p["name"]
            for e in events
            if e.get("type") == "assistant"
            for p in e.get("message", {}).get("content", [])
            if p.get("type") == "tool_use"
        ],
        "result": {
            k: end[k]
            for k in (
                "subtype",
                "is_error",
                "result",
                "structured_output",
                "total_cost_usd",
                "num_turns",
            )
            if k in end
        },
    }
    opts.out.write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence))


if __name__ == "__main__":
    main()
