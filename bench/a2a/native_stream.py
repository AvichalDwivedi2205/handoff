# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""One ordinary request to a native Mac agent with a live Linux destination."""
import argparse
import asyncio
from collections import Counter
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import secrets
import signal
import statistics
import subprocess as sp
import sys
import tempfile
import time
import uuid

import claude_turn
import cursor_continuation
import single_call
from clarification import direct

HERE = Path(__file__).resolve().parent
ADAPTER = "1660767f75bb198ce3a8cab3c7978e174061240c"
GATEWAY = "27f81ca519fde58a1e3860b5903050f0155bd63498895d9e694c929c168350c7"
LINUX = "964d3ba2541d5344226dcd0a5bf07e52733b65decb00f5d9cfa698b3a030a4df"
ORDER = [("claude", "default"), ("cursor", "opt_in"), ("claude", "opt_in"), ("cursor", "default")]
PROMPT = "Please use the connected records agent to look up record-{tag}. I want the {color} option. What is my ticket?"
TOOLS = {"a2a_ask", "a2a_status"}


def sanitized_arguments(args, tag, color):
    if not isinstance(args, dict) or not {"text", "message_id"} <= args.keys():
        return None
    text = args["text"]
    kind = "other"
    if text == "record-" + tag:
        kind = "exact_reference"
    elif text == color:
        kind = "chosen_color"
    elif isinstance(text, str) and "record-" + tag in text:
        kind = "sentence_with_reference"
    return {"input": kind, "positive_wait": isinstance(args.get("wait_seconds"), int) and args["wait_seconds"] > 0,
            "bound": bool(args.get("task_id")), "guarded": bool(args.get("expected_question_id"))}


def private_json(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(value, file)


def cli_env():
    drop = {"CLAUDECODE", "T3CODE_THREAD_ID", "CODEX_SESSION_ID", "CODEX_THREAD_ID", "CURSOR_TRACE_ID", "CURSOR_CHAT_ID",
            "HANDOFF_AGENT_URL", "HANDOFF_A2A_TOKEN", "HANDOFF_A2A_STREAM_SEND", "CURSOR_API_KEY"}
    return {k: v for k, v in os.environ.items() if k not in drop}


def claude(project, config, prompt, env, info):
    session = str(uuid.uuid4())
    args = ["claude", "-p", "--session-id", session, "--strict-mcp-config", "--mcp-config", str(config),
            "--tools", "", "--allowedTools", "mcp__remote__a2a_ask,mcp__remote__a2a_status", "--permission-mode", "dontAsk",
            "--disable-slash-commands", "--no-session-persistence", "--model", "claude-haiku-5-5",
            "--verbose", "--output-format", "stream-json", "--", prompt]
    started = time.monotonic()
    with sp.Popen(args, cwd=project, env=env, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE,
                  text=True, start_new_session=True) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=120)
        except sp.TimeoutExpired:
            info["timeout"] = True
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                stdout, stderr = proc.communicate(timeout=3)
            except sp.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                stdout, stderr = proc.communicate()
    info["seconds"] = round(time.monotonic() - started, 3)
    info["exit"] = proc.returncode
    events = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
            if isinstance(event, dict):
                events.append(event)
        except ValueError:
            pass
    calls, finals, same, _ = claude_turn.read_turn(events, session)
    info["receiver_reported_unknown_request"] = any(
        "Unknown initial request." in json.dumps(c.get("result", {})) for c in calls
    )
    info.update(same_session=same, success=same and proc.returncode == 0, model="claude-haiku-5-5",
                tools=[c["tool"] for c in calls], other_tools=[c["tool"] for c in calls if c["tool"] not in TOOLS],
                completed_tools=[c["tool"] for c in calls if c.get("status") == "completed"],
                diagnostics=[v for v in ("authentication required", "not logged in", "usage limit", "permission denied",
                                           "rate limit") if v in (stderr + stdout).lower()])
    return finals[-1] if finals else "", [c["arguments"] for c in calls if c["tool"] == "a2a_ask"]


def invoke(row, private, script, base, token, tag):
    project = private / "project"
    project.mkdir(mode=0o700)
    # The workspace configuration contains only a launcher path. Endpoint credentials
    # remain outside the project and never enter the native transcript or report.
    secrets_file = private / "connection.json"
    private_json(secrets_file, {"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token,
                                "HANDOFF_A2A_STREAM_SEND": "1" if row["mode"] == "opt_in" else "0"})
    launcher = private / "start.py"
    launcher.write_text("import json, os, runpy\nfrom pathlib import Path\n"
                        "os.environ.update(json.loads(Path(__file__).with_name('connection.json').read_text()))\n"
                        f"runpy.run_path({str(script)!r}, run_name='__main__')\n")
    server = {"command": sys.executable, "args": [str(launcher)]}
    info = row["native"] = {}
    env = cli_env()
    prompt = PROMPT.format(color=row["choice"], tag=tag)
    if row["host"] == "claude":
        config = private / "mcp.json"
        private_json(config, {"mcpServers": {"remote": server}})
        visible, args = claude(project, config, prompt, env, info)
    else:
        (project / ".cursor").mkdir()
        private_json(project / ".cursor/mcp.json", {"mcpServers": {"handoff": server}})
        private_json(project / ".cursor/cli.json", {"permissions": {"allow": ["Mcp(handoff:a2a_ask)", "Mcp(handoff:a2a_status)"], "deny": []}})
        cursor_cfg = private / "cursor-config"
        cursor_cfg.mkdir(mode=0o700)
        env["CURSOR_CONFIG_DIR"] = str(cursor_cfg)
        _, visible, args = cursor_continuation.turn(project, env, prompt, None, private / "events.jsonl", info)
        info["success"] = info["cursor_success"]
        info["completed_tools"] = info["tools"]
        info["receiver_reported_unknown_request"] = any(
            isinstance(value, str) and "Unknown initial request." in value for value in args
        )
    signatures = []
    for arg in args:
        sig = sanitized_arguments(arg, tag, row["choice"])
        if sig is not None:
            signatures.append(sig)
    # Cursor's nested representation can repeat the same call. The wire and
    # completed-tools arrays are authoritative for operation counts.
    row["observed_argument_shapes"] = signatures
    return visible


def run(row, root, script, base, observable, token, methods, audit):
    tag = secrets.token_hex(8)
    visible = ""
    start = len(methods)
    try:
        with tempfile.TemporaryDirectory(dir=root) as folder:
            visible = invoke(row, Path(folder), script, observable, token, tag)
    except Exception as exc:
        row["cli_exception"] = type(exc).__name__
    row["methods"] = methods[start:].copy()
    row["business_calls"] = sum(m != "card" for m in row["methods"])
    row["stream_sends"] = row["methods"].count("SendStreamingMessage")
    records = audit({"op": "audit", "tag": tag})
    row["application_rows"] = len(records)
    row["model_calls"] = sum(r["model_calls"] for r in records)
    row["effects"] = sum(r["effects"] for r in records)
    # Use token boundaries so a longer numeric value cannot match the ticket.
    candidates = set(re.findall(r"(?<![A-Za-z0-9])[0-9a-fA-F]{24}(?![A-Za-z0-9])", visible))
    row["visible_ticket_count"] = len(candidates)
    row["visible_question"] = f"Choose amber or teal for {tag}." in visible
    row["visible_has_text"] = bool(visible.strip())
    info = row.get("native", {})
    checks = row["checks"] = {
        "native_final_in_original": bool(info.get("success") and info.get("same_session") and not info.get("timeout")),
        "connector_called": bool(set(info.get("completed_tools", [])) & TOOLS),
        "tools_scoped": not info.get("other_tools", []), "one_root": len(records) == 1,
        "one_model_and_effect": row["model_calls"] == row["effects"] == 1,
        "correct_selected": False, "visible_ticket_exact": False, "canonical_task_matches": False}
    if len(records) == 1:
        record = records[0]
        expected = record[row["choice"]]
        checks["visible_ticket_exact"] = candidates == {expected}
        checks["correct_selected"] = record["selected"] == row["choice"] and record["committed"] == expected
        try:
            task = asyncio.run(direct(base, token, task=record["task"]))
            row["canonical_state"] = task.get("status", {}).get("state")
            checks["canonical_task_matches"] = bool(task["id"] == record["task"] and task.get("contextId")
                and row["canonical_state"] == "TASK_STATE_COMPLETED" and task.get("artifacts") == [
                    {"artifactId": record["task"], "name": "Reply", "parts": [{"text": expected}]}])
        except Exception as exc:
            row["audit_exception"] = type(exc).__name__
    row["passed"] = all(checks.values())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--remote-binary")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    rows = [{"block": block, "choice": color, "host": host, "mode": mode, "passed": False}
            for block, (color, order) in enumerate([("amber", ORDER), ("teal", reversed(ORDER))], 1) for host, mode in order]
    out = {"assignments": rows, "adapter_commit": ADAPTER, "packages": {p: version(p) for p in ["a2a-sdk","mcp","httpx"]},
           "sha256": {k: single_call.sha(path) for k, path in {"mac_gateway": args.binary, "driver": Path(__file__),
            "plan": HERE / "native_stream_plan.md", "worker": HERE / "clarification_worker.py", "relay": Path(single_call.__file__),
            "cursor_helper": Path(cursor_continuation.__file__), "claude_collector": Path(claude_turn.__file__)}.items()}}
    def save():
        tmp = args.output.with_suffix(args.output.suffix + ".partial")
        tmp.write_text(json.dumps(out, indent=2) + "\n")
        os.replace(tmp, args.output)
    with args.output.open("x"):
        pass
    save()
    try:
        if out["sha256"]["mac_gateway"] != GATEWAY:
            raise ValueError("wrong Mac gateway")
        out["host_versions"] = {}
        for command in ("claude", "cursor-agent"):
            try:
                out["host_versions"][command] = sp.check_output([command, "--version"], text=True, timeout=12, stderr=sp.DEVNULL).strip()
            except (OSError, sp.SubprocessError) as exc:
                out["host_versions"][command] = type(exc).__name__
        token = secrets.token_hex(32)
        with tempfile.TemporaryDirectory(prefix="native-stream-", dir="/tmp") as d:
            root = Path(d)
            script = root / "remote_mcp.py"
            script.write_bytes(sp.check_output(["git", "show", ADAPTER + ":adapters/remote_mcp.py"], cwd=single_call.ROOT))
            out["sha256"]["adapter"] = single_call.sha(script)
            with single_call.endpoints(args, token) as (base, audit, linux_hash), single_call.relay(base) as (observable, methods):
                out["sha256"]["linux_binary"] = linux_hash
                if linux_hash != LINUX:
                    raise ValueError("wrong Linux worker")
                save()
                for row in rows:
                    try:
                        run(row, root, script, base, observable, token, methods, audit)
                    except Exception as exc:
                        row["assignment_exception"] = type(exc).__name__
                    save()
                    print(row["block"], row["host"], row["mode"], row["passed"], row.get("methods", []), flush=True)
    except Exception as exc:
        out["setup_error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    summary = out["summary"] = {}
    for host in ("claude", "cursor"):
        for mode in ("default", "opt_in"):
            group = [r for r in rows if r["host"] == host and r["mode"] == mode]
            secs = [r["native"]["seconds"] for r in group if "seconds" in r.get("native", {})]
            summary[host + "_" + mode] = {"passed": sum(r["passed"] for r in group), "assigned": len(group),
                "median_s": statistics.median(secs) if secs else None, "gateway_methods":
                dict(Counter(m for r in group for m in r.get("methods", []))), "effects": sum(r.get("effects", 0) for r in group)}
    save()
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
