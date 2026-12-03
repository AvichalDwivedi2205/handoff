# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Negotiate and accept one synthetic decision with each historical official MCP client."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
CLIENTS = (("1.12.4", "2.11.7", "2025-06-18"), ("1.25.0", "2.14.4", "2025-11-25"))


async def client(connector):
    # This branch runs under the historical client SDK in its own dependency environment.
    from mcp import ClientSession, StdioServerParameters, types
    from mcp.client.stdio import stdio_client

    forms = []

    async def owner(_ctx, params):
        assert params.message == "Choose amber or teal."
        schema = params.requestedSchema
        assert schema["properties"]["choice"]["enum"] == ["amber", "teal"]
        forms.append(params.message)
        return types.ElicitResult(action="accept", content={"choice": "teal"})

    server = StdioServerParameters(
        command=os.environ["HANDOFF_TEST_SERVER_PYTHON"],
        args=[str(connector)],
        env={
            k: os.environ[k]
            for k in ("HANDOFF_AGENT_URL", "HANDOFF_A2A_TOKEN", "HANDOFF_CHOICES_JSON")
        },
    )
    async with (
        stdio_client(server) as (reader, writer),
        ClientSession(reader, writer, elicitation_callback=owner) as session,
    ):
        init = await session.initialize()
        result = await session.call_tool(
            "a2a_confirm_choice", {"task_id": "task", "context_id": "ctx"}
        )
        assert not result.isError and len(forms) == 1
        output = json.loads(result.content[0].text)
        assert output["action"] == "submitted" and output["question_id"] == "v1"
        assert output["result"]["task"]["artifacts"][0]["parts"] == [{"text": "teal"}]
        print(
            json.dumps(
                {
                    "sdk": version("mcp"),
                    "pydantic": version("pydantic"),
                    "revision": init.protocolVersion,
                    "callbacks": len(forms),
                    "message_id": output["message_id"],
                }
            )
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--client", action="store_true", help=argparse.SUPPRESS)
    p.add_argument(
        "--connector", type=Path, default=ROOT / "adapters/confirmed_choices.py"
    )
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    connector = args.connector.resolve()
    if args.client:
        asyncio.run(client(connector))
        return
    if args.output and args.output.exists():
        p.error("expected a new results file")
    sys.path.insert(0, str(ROOT / "tests"))
    from confirmed_choices import ConfirmedTest

    rows = [
        {"sdk": sdk, "pydantic": pyd, "expected_revision": rev, "passed": False}
        for sdk, pyd, rev in CLIENTS
    ]
    result = {
        "assignments": rows,
        "server_sdk": version("mcp"),
        "sources": {
            f: hashlib.sha256((connector.parent / f).read_bytes()).hexdigest()
            for f in ("confirmed_choices.py", "remote_mcp.py", "remote_picker.py")
        },
    }

    def save():
        if args.output:
            args.output.write_text(json.dumps(result, indent=2) + "\n")

    save()
    for row in rows:
        fixture = ConfirmedTest()
        fixture.setUp()
        try:
            fixture.app.token = secrets.token_hex(24)
            raw = subprocess.check_output(
                [
                    "uv",
                    "run",
                    "--no-project",
                    "--python",
                    sys.executable,
                    "--with",
                    "mcp==" + row["sdk"],
                    "--with",
                    "pydantic==" + row["pydantic"],
                    "python",
                    HERE,
                    "--client",
                    "--connector",
                    connector,
                ],
                env={
                    **os.environ,
                    **fixture.server.env,
                    "HANDOFF_A2A_TOKEN": fixture.app.token,
                    "HANDOFF_TEST_SERVER_PYTHON": sys.executable,
                },
                text=True,
                timeout=90,
            )
            received = json.loads(raw)
            assert (
                row["sdk"] == received["sdk"]
                and row["pydantic"] == received["pydantic"]
                and received["revision"] == row["expected_revision"]
            )
            assert (
                fixture.app.effects == [(received["message_id"], "v1", "teal")]
                and len(fixture.app.sends) == 1
            )
            assert all(
                r["authorized"] and (r["method"] == "AgentCard" or r["guard"])
                for r in fixture.app.trace
            )
            row.update(
                callbacks=received["callbacks"],
                negotiated_revision=received["revision"],
                guarded_sends=len(fixture.app.sends),
                effects=len(fixture.app.effects),
                passed=True,
            )
            print(
                row["sdk"],
                row["negotiated_revision"],
                "one callback, one correlated effect",
            )
        finally:
            fixture.doCleanups()
            save()


if __name__ == "__main__":
    main()
