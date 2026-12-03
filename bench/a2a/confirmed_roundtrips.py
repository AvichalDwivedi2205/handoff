# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Count the HTTP requests caused by a form through the official stdio MCP client."""

import argparse
import asyncio
import hashlib
import json
import secrets
import sys
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from confirmed_choices import Client, ConfirmedTest, manual, read

SCENARIOS = ("accept", "stale_before_resume", "change_at_send", "decline")


async def measure(row, connector):
    fixture = ConfirmedTest()
    fixture.setUp()
    try:
        app = fixture.app
        app.token = secrets.token_hex(24)
        params = fixture.server.model_copy(
            update={
                "args": [str(connector)],
                "env": {**fixture.server.env, "HANDOFF_A2A_TOKEN": app.token},
            }
        )
        scenario = row["scenario"]
        async with Client(params, elicitation_callback=manual) as client:
            state = await fixture.open(client)
            row["open"] = app.trace.copy()
            app.trace.clear()
            if scenario == "stale_before_resume":
                app.task["status"]["message"]["messageId"] = "v2"
            app.race = scenario == "change_at_send"
            action = "decline" if scenario == "decline" else "accept"
            result = await fixture.resume(
                client, state, action, "teal" if action == "accept" else None
            )
            row["resume"] = app.trace.copy()
            row["effects"] = len(app.effects)
            row["sends"] = len(app.sends)
            row["terminal_or_pending"] = app.task["status"]["state"]
            if scenario in ("stale_before_resume", "change_at_send"):
                expected_error = (
                    "displayed question changed"
                    if scenario == "stale_before_resume"
                    else "observed question is no longer open"
                )
                assert result.is_error and expected_error in result.content[0].text
                assert (
                    app.task["status"]["message"]["messageId"] == "v2"
                    and not app.effects
                )
                assert len(app.sends) == int(scenario == "change_at_send")
            elif scenario == "decline":
                assert (
                    read(result)["action"] == "decline"
                    and not app.sends
                    and not app.effects
                )
                assert app.task["status"]["message"]["messageId"] == "v1"
            else:
                output = read(result)
                assert output["action"] == "submitted" and app.effects == [
                    (output["message_id"], "v1", "teal")
                ]
                assert (
                    len(app.sends) == 1
                    and row["terminal_or_pending"] == "TASK_STATE_COMPLETED"
                )
            for request in row["open"] + row["resume"]:
                assert request["authorized"]
                if request["method"] != "AgentCard":
                    assert request["guard"]
            row["passed"] = True
    finally:
        fixture.doCleanups()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--connector", type=Path, default=ROOT / "adapters/confirmed_choices.py"
    )
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected a new results file")
    source = opts.connector.resolve()
    rows = [
        {"block": i, "scenario": scenario, "passed": False}
        for i in range(1, 6)
        for scenario in SCENARIOS
    ]
    report = {
        "sources": {
            name: hashlib.sha256((source.parent / name).read_bytes()).hexdigest()
            for name in ("confirmed_choices.py", "remote_picker.py", "remote_mcp.py")
        },
        "packages": {s: version(s) for s in ("a2a-sdk", "mcp", "httpx")},
        "assignments": rows,
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    for row in rows:
        try:
            asyncio.run(asyncio.wait_for(measure(row, source), 30))
        finally:
            save()
    for scenario in SCENARIOS:
        matches = [r for r in rows if r["scenario"] == scenario]
        print(scenario, "events per resumption:", [len(r["resume"]) for r in matches])


if __name__ == "__main__":
    main()
