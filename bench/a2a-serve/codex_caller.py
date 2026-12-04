"""Stock Codex read-only CLI invocation and native event interpretation."""

import json


def command(cfg, prompt):
    settings = {
        "model_reasoning_effort": "low",
        "mcp_servers.remote.command": cfg["command"],
        "mcp_servers.remote.args": cfg["args"],
        "mcp_servers.remote.env_vars": list(cfg["env"]),
        "mcp_servers.remote.enabled_tools": ["delegate_review"],
        "mcp_servers.remote.tools.delegate_review.approval_mode": "approve",
        "mcp_servers.remote.tool_timeout_sec": 148,
        **{
            "features." + k: False
            for k in ("plugins", "hooks", "apps", "shell_tool", "unified_exec")
        },
    }
    flags = [
        v for k, value in settings.items() for v in ("-c", k + "=" + json.dumps(value))
    ]
    return [
        "codex",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "-s",
        "read-only",
        "-m",
        "gpt-6.2-sol",
        *flags,
        "--json",
        prompt,
    ]


def turn(events):
    threads = [e["thread_id"] for e in events if e.get("type") == "thread.started"]
    items = [e["item"] for e in events if e.get("type") == "item.completed"]
    calls = []
    for item in items:
        if item["type"] == "mcp_tool_call":
            calls.append(
                {
                    "tool": item.get("tool"),
                    "result": {
                        "isError": (
                            item.get("status") != "completed"
                            or (item.get("result") or {}).get("isError", False)
                        )
                    },
                }
            )
        elif item["type"] not in ("agent_message", "reasoning", "todo_list"):
            calls.append({"tool": item["type"], "result": {"isError": True}})
    done = [e for e in events if e.get("type") == "turn.completed"]
    return (
        threads[0] if len(threads) == 1 else None,
        calls,
        [i["text"] for i in items if i["type"] == "agent_message"],
        len(threads) == len(done) == 1,
        [e.get("usage", {}) for e in done],
    )
