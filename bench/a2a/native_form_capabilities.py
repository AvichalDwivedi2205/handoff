# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""Record native MCP handshake capabilities without requesting user input."""

import argparse
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from importlib.metadata import version
from pathlib import Path

from mcp import types
from mcp.server.mcpserver import Context, MCPServer

SCRIPT = Path(__file__).resolve()
MIN_REVISION = "2026-07-28"
PROMPT = "Use only the project MCP probe server. Call its capability_probe tool once. Return just its exact text, unchanged. Do not use shell, files, web or other tools. If unavailable, say so."


def revision(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
        else None
    )


def capabilities(raw):
    if not isinstance(raw, dict):
        return {"elicitation": "unobserved"}
    elicitation = raw.get("elicitation")
    if elicitation is None:
        mode = "absent"
    elif not isinstance(elicitation, dict):
        mode = "unrecognized"
    elif "form" in elicitation:
        mode = "explicit_form_and_url" if "url" in elicitation else "explicit_form"
    elif "url" in elicitation:
        mode = "url_only"
    else:
        mode = "implicit_form" if not elicitation else "unrecognized"
    return {
        "elicitation": mode,
        "known_capability_keys": sorted(
            set(raw)
            & {
                "experimental",
                "extensions",
                "roots",
                "sampling",
                "elicitation",
                "tasks",
            }
        ),
    }


def append(path, data):
    with path.open("a") as f:
        f.write(json.dumps(data) + "\n")


def provide(path):
    server = MCPServer("Capability probe", log_level="ERROR")

    @server.tool(
        annotations=types.ToolAnnotations(
            read_only_hint=True, destructive_hint=False, open_world_hint=False
        )
    )
    def capability_probe(ctx: Context) -> str:
        """Return a one-time test receipt. This local read-only tool does not request any input."""
        receipt = secrets.token_hex(15)
        caps = ctx.client_capabilities
        raw = (
            None
            if caps is None
            else caps.model_dump(mode="json", by_alias=True, exclude_none=True)
        )
        append(
            path,
            {
                "event": "tool_execution",
                "revision": revision(ctx.protocol_version),
                **capabilities(raw),
                "receipt_sha256": hashlib.sha256(receipt.encode()).hexdigest(),
            },
        )
        return receipt

    server.run(transport="stdio")


def wire(path):
    # Forward the unaltered stdio frames to the same official MCP implementation
    # as the connector. Persist only bounded, allowlisted protocol fields.
    with subprocess.Popen(
        [sys.executable, SCRIPT, "provide", path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as server:
        init_ids = set()

        def forward_requests():
            try:
                for line in sys.stdin.buffer:
                    msg = json.loads(line)
                    params = msg.get("params", {})
                    if msg.get("method") == "initialize":
                        init_ids.add(msg.get("id"))
                        append(
                            path,
                            {
                                "event": "initialize_request",
                                "revision": revision(params.get("protocolVersion")),
                                **capabilities(params.get("capabilities")),
                            },
                        )
                    if msg.get("method") == "tools/call":
                        meta = params.get("_meta") or {}
                        append(
                            path,
                            {
                                "event": "tool_request",
                                "revision": revision(
                                    meta.get("io.modelcontextprotocol/protocolVersion")
                                ),
                                **capabilities(
                                    meta.get(
                                        "io.modelcontextprotocol/clientCapabilities"
                                    )
                                ),
                            },
                        )
                    server.stdin.write(line)
                    server.stdin.flush()
            except (BrokenPipeError, ValueError):
                pass
            finally:
                server.stdin.close()

        thread = threading.Thread(target=forward_requests, daemon=True)
        thread.start()
        try:
            for line in server.stdout:
                msg = json.loads(line)
                if msg.get("id") in init_ids and "method" not in msg:
                    init_ids.discard(msg["id"])
                    append(
                        path,
                        {
                            "event": "initialize_response",
                            "revision": revision(
                                msg.get("result", {}).get("protocolVersion")
                            ),
                        },
                    )
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
        finally:
            if server.poll() is None:
                server.terminate()


def command(host, project, private, config):
    args = config["args"]
    executable = config["command"]
    if host == "codex":
        options = {
            "mcp_servers.probe.command": executable,
            "mcp_servers.probe.args": args,
            "mcp_servers.probe.tools.capability_probe.approval_mode": "approve",
            "model_reasoning_effort": "low",
        }
        flags = [a for k, v in options.items() for a in ["-c", k + "=" + json.dumps(v)]]
        return [
            "codex",
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "-s",
            "read-only",
            "-m",
            "gpt-6.2-sol",
            *flags,
            "--json",
            PROMPT,
        ], {}
    if host == "claude":
        path = private / "mcp.json"
        path.write_text(json.dumps({"mcpServers": {"probe": config}}))
        return [
            "claude",
            "-p",
            "--strict-mcp-config",
            "--mcp-config",
            str(path),
            "--permission-mode",
            "dontAsk",
            "--tools",
            "",
            "--allowedTools",
            "mcp__probe__capability_probe",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--model",
            "claude-haiku-5-5",
            "--output-format",
            "json",
            "--",
            PROMPT,
        ], {}
    cursor = project / ".cursor"
    cursor.mkdir()
    (cursor / "mcp.json").write_text(json.dumps({"mcpServers": {"probe": config}}))
    (cursor / "cli.json").write_text(
        json.dumps(
            {"permissions": {"allow": ["Mcp(probe:capability_probe)"], "deny": []}}
        )
    )
    cfg = private / "config"
    cfg.mkdir()
    sandbox = (
        "(version 1) (allow default) (deny file-read-data (literal "
        + json.dumps(str(Path.home() / ".cursor/mcp.json"))
        + "))"
    )
    return [
        "/usr/bin/sandbox-exec",
        "-p",
        sandbox,
        "cursor-agent",
        "--print",
        "--trust",
        "--approve-mcps",
        "--sandbox",
        "enabled",
        "--workspace",
        str(project),
        "--output-format",
        "stream-json",
        PROMPT,
    ], {"CURSOR_CONFIG_DIR": str(cfg)}


def native(row):
    host = row["host"]
    row["version"] = subprocess.check_output(
        ["cursor-agent" if host == "cursor" else host, "--version"],
        text=True,
        timeout=10,
    ).strip()
    with tempfile.TemporaryDirectory(prefix="native-form-", dir="/tmp") as t:
        private = Path(t)
        project = private / "project"
        project.mkdir()
        audit = private / "wire.jsonl"
        config = {"command": sys.executable, "args": [str(SCRIPT), "wire", str(audit)]}
        cmd, options = command(host, project, private, config)
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {
                "T3CODE_THREAD_ID",
                "CODEX_THREAD_ID",
                "CODEX_SESSION_ID",
                "CLAUDECODE",
            }
        }
        with subprocess.Popen(
            cmd,
            cwd=project,
            env=env | options,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as proc:
            try:
                out, err = proc.communicate(timeout=120)
            except subprocess.TimeoutExpired:
                row["timeout"] = True
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    out, err = proc.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    out, err = proc.communicate()
        row["exit"] = proc.returncode
        if proc.returncode != 0:
            message = (out + " " + err).lower()
            row["failure_signals"] = [
                name
                for name, terms in {
                    "authentication": (
                        "not logged in",
                        "not authenticated",
                        "login required",
                        "authentication_error",
                        "invalid api key",
                    ),
                    "usage_limit": (
                        "usage limit",
                        "rate limit",
                        "rate_limit",
                        "hit your limit",
                        "capacity",
                    ),
                    "model_unavailable": (
                        "selected model",
                        "model not found",
                        "not have access to the model",
                    ),
                    "configuration": (
                        "invalid config",
                        "schema validation failed",
                        "unknown option",
                        "requires --",
                    ),
                    "permission": ("permission denied", "not trusted", "not permitted"),
                    "network_error": (
                        "connection refused",
                        "connection error",
                        "network error",
                        "failed to connect",
                    ),
                    "context_required": ("not a git", "not a trusted", "trust this"),
                    "invocation": (
                        "input must be provided",
                        "cannot be launched inside",
                        "session persistence",
                        "requires verbose",
                    ),
                    "provider_error": (
                        "api error",
                        "internal server error",
                        "unprocessable",
                        "invalid_request_error",
                    ),
                }.items()
                if any(term in message for term in terms)
            ]
        evidence = (
            [json.loads(l) for l in audit.read_text().splitlines()]
            if audit.exists()
            else []
        )
        receipts = [
            e.pop("receipt_sha256") for e in evidence if e["event"] == "tool_execution"
        ]
        row["protocol_events"] = evidence
        row["tool_executions"] = len(receipts)
        if host == "claude":
            try:
                final = json.loads(out).get("result", "")
            except ValueError:
                final = ""
        else:
            final = ""
            for line in out.splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if host == "cursor" and e.get("type") == "assistant":
                    final = "".join(
                        v.get("text", "")
                        for v in e["message"]["content"]
                        if v.get("type") == "text"
                    )
                if (
                    host == "codex"
                    and e.get("type") == "item.completed"
                    and e["item"].get("type") == "agent_message"
                ):
                    final = e["item"]["text"]
        row["exact_visible_receipt"] = (
            hashlib.sha256(final.strip().encode()).hexdigest() in receipts
        )
        calls = [e for e in evidence if e["event"] == "tool_execution"]
        row["modern_connector_capability"] = None
        if calls and all(
            e["revision"] is not None and e["elicitation"] != "unobserved"
            for e in calls
        ):
            row["modern_connector_capability"] = all(
                e["revision"] >= MIN_REVISION
                and e["elicitation"]
                in {"implicit_form", "explicit_form", "explicit_form_and_url"}
                for e in calls
            )
        row["passed"] = (
            row["exit"] == 0 and len(receipts) == 1 and row["exact_visible_receipt"]
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--claude-diagnostic", action="store_true")
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected a fresh output file")
    rows = [
        {"host": s, "passed": False}
        for s in (
            ("claude",) if opts.claude_diagnostic else ("cursor", "claude", "codex")
        )
    ]
    report = {
        "assignments": rows,
        "server_sdk": version("mcp"),
        "elicitation_requests_sent": 0,
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    with ThreadPoolExecutor(3) as pool:
        futures = {pool.submit(native, r): r for r in rows}
        for f in as_completed(futures):
            row = futures[f]
            try:
                f.result()
            except (
                OSError,
                ValueError,
                KeyError,
                IndexError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as exc:
                row["error"] = type(exc).__name__
            save()
            print(
                row["host"],
                row["passed"],
                row.get("modern_connector_capability"),
                flush=True,
            )
    return 0 if all(x["passed"] for x in rows) else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["provide"]:
        provide(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["wire"]:
        wire(Path(sys.argv[2]))
    else:
        raise SystemExit(main())
