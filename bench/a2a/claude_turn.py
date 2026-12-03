"""Collect native Claude Code tool results and final answers for the A2A comparison."""

import json
import os
import subprocess as sp
from pathlib import Path


def create_session(model, project, env):
    raw = sp.check_output(
        [
            "claude",
            "-p",
            "--strict-mcp-config",
            "--tools",
            "",
            "--model",
            model,
            "--output-format",
            "json",
            "--",
            "Respond only READY.",
        ],
        cwd=project,
        stdin=sp.DEVNULL,
        env=env,
        text=True,
        timeout=120,
    )
    result = json.loads(raw)
    if result.get("is_error") or not result.get("session_id"):
        raise RuntimeError("Claude session initialization failed")
    return result["session_id"]


def resume_command(thread, model, server, project, env, prompt):
    config = Path(project) / "mcp.json"
    with os.fdopen(
        os.open(config, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w"
    ) as f:
        json.dump(
            {
                "mcpServers": {
                    "remote": {
                        **server,
                        "env": {
                            k: env[k]
                            for k in ("HANDOFF_AGENT_URL", "HANDOFF_A2A_TOKEN")
                        },
                    }
                }
            },
            f,
        )
    return [
        "claude",
        "-p",
        "--resume",
        thread,
        "--model",
        model,
        "--strict-mcp-config",
        "--mcp-config",
        str(config),
        "--tools",
        "",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        "mcp__remote__a2a_ask,mcp__remote__a2a_status",
        "--verbose",
        "--output-format",
        "stream-json",
        "--",
        prompt,
    ]


def read_turn(events, thread):
    """Join tool uses to results by Claude's call ID and verify the final session."""
    uses = {}
    final = None
    for event in events:
        if event.get("type") == "result":
            final = event
        if event.get("session_id") != thread:
            continue
        parts = event.get("message", {}).get("content", [])
        for part in parts:
            if not isinstance(part, dict):
                continue
            if event["type"] == "assistant" and part.get("type") == "tool_use":
                uses[part["id"]] = {
                    "tool": part["name"].removeprefix("mcp__remote__"),
                    "arguments": part["input"],
                }
            if event["type"] == "user" and part.get("type") == "tool_result":
                call = uses.get(part["tool_use_id"])
                if call is not None:
                    content = part.get("content", [])
                    if isinstance(content, str):
                        content = [{"type": "text", "text": content}]
                    call.update(
                        status="completed",
                        result={
                            "content": content,
                            "isError": part.get("is_error", False),
                        },
                    )
    if final is None:
        return list(uses.values()), [], False, []
    return (
        list(uses.values()),
        [final.get("result", "").strip()],
        final["session_id"] == thread and not final["is_error"],
        [final.get("usage", {})],
    )
