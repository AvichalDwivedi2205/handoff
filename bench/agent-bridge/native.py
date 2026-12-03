# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""A native Claude source and a fresh enrolled Codex receiver, using each product's own delivery."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import sqlite3
import subprocess as sp
import sys
import tempfile
import time
import tomllib
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

from mcp.server.mcpserver import MCPServer

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).resolve()
RELEASE = "5b57cdfcf3361df9d2db9c67e99b608c841586e0"
SENDER, RECEIVER = "claude-haiku-5-5", "gpt-6.2-sol"


def business(path):
    app = MCPServer("Synthetic receipt", log_level="ERROR")

    @app.tool()
    def collect_receipt(reference: str) -> str:
        """Commit one synthetic lookup for the exact reference and return its receipt."""
        with sqlite3.connect(path) as db:
            row = db.execute(
                "select receipt from fixture where reference=?", (reference,)
            ).fetchone()
            if not row:
                raise ValueError("Unknown reference")
            db.execute("insert into calls values (?)", (reference,))
            db.execute("insert or ignore into commits values (?)", (reference,))
        return row[0]

    app.run(transport="stdio")


def launch(stack, args, cwd, env, output):
    sink = stack.enter_context(output.open("ab"))
    child = sp.Popen(
        args,
        cwd=cwd,
        env=env,
        stdout=sink,
        stderr=sink,
        stdin=sp.DEVNULL,
        start_new_session=True,
    )

    def stop():
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(4)
            except sp.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()

    stack.callback(stop)
    return child


def run(args, project, env, timeout=30):
    result = sp.run(
        args,
        check=False,
        cwd=project,
        env=env,
        capture_output=True,
        stdin=sp.DEVNULL,
        text=True,
        timeout=timeout,
    )
    if result.returncode:
        diagnostic = (result.stdout + result.stderr).lower()
        known = next(
            (
                k
                for k in (
                    "usage limit",
                    "not logged in",
                    "no persisted rollout",
                    "model is not available",
                    "rate limit",
                    "unknown argument",
                    "permission denied",
                    "invalid transport",
                    "unknown model",
                    "failed to connect",
                )
                if k in diagnostic
            ),
            "unspecified",
        )
        raise RuntimeError(f"{Path(args[0]).name} exit {result.returncode}: {known}")
    return result.stdout


def flags(project, servers, *, clean=False):
    path = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    prior = tomllib.loads(path.read_text()) if not clean and path.is_file() else {}
    disabled = {}
    for k in prior.get("mcp_servers", {}):
        if not re.fullmatch(r"[\w-]+", k):
            raise ValueError("Unexpected MCP server name")
        disabled[f"mcp_servers.{k}.enabled"] = False
    settings = {
        **disabled,
        "model": RECEIVER,
        "model_reasoning_effort": "low",
        "sandbox_mode": "read-only",
        "approval_policy": "never",
        "features.plugins": False,
        "features.apps": False,
        "features.hooks": False,
        "features.shell_tool": False,
        "features.unified_exec": False,
        "notify": [],
        "tui.notifications": False,
    }
    for name, (cmd, tools, env_vars) in servers.items():
        k = "mcp_servers." + name + "."
        settings.update(
            {
                k + "enabled": True,
                k + "command": cmd[0],
                k + "args": cmd[1:],
                k + "enabled_tools": tools,
                k + "env_vars": env_vars,
            }
        )
        settings.update({k + "tools." + t + ".approval_mode": "approve" for t in tools})
    args = [arg for k, v in settings.items() for arg in ("-c", k + "=" + json.dumps(v))]
    return [
        *args,
        "-c",
        "projects={" + json.dumps(str(project)) + '={trust_level="trusted"}}',
    ]


def wait_socket(path, proc):
    end = time.monotonic() + 12
    while time.monotonic() < end and proc.poll() is None:
        if path.is_socket():
            return
        time.sleep(0.06)
    raise RuntimeError("Private socket unavailable")


def observe_relay(root, arm, row, seeded_at):
    first = None
    if arm == "agent_bridge":
        log = root / "state/.agent-bridge/logs/agent-bridge.log"
        records = (
            [json.loads(line) for line in log.read_text().splitlines()]
            if log.exists()
            else []
        )
        allowed = {
            "message.delivered",
            "codex.message_received",
            "codex.ownership_deferred",
            "codex.thread_resumed",
            "codex.turn_started",
            "codex.turn_completed",
            "codex.delivery_step_failed",
            "codex.turn_failed_terminal",
            "watcher.disabled",
        }
        row["scoped_relay_events"] = dict(
            Counter(r["event"] for r in records if r.get("event") in allowed)
        )
        for r in records:
            if (
                r.get("event") == "message.delivered"
                and r.get("context", {}).get("target") == "codex/receiver"
            ):
                first = datetime.fromisoformat(r["ts"]).timestamp()
                break
        row["manual_long_polls_timed_out"] = sum(
            r.get("event") == "tool.bridge_receive_messages.long_poll_end"
            and r.get("context", {}).get("outcome") == "timeout"
            for r in records
        )
        home = root / "state/.agent-bridge"
        messages = [
            json.loads(path.read_text()) for path in (home / "outbox").glob("*.json")
        ]
        request = next((m for m in messages if m.get("target") == "codex/receiver"), {})
        with sqlite3.connect(root / "fixture.db") as db:
            receipt = db.execute("select receipt from fixture").fetchone()[0]
        reply = next(
            (
                m
                for m in messages
                if request
                and m.get("replyTo") == request["id"]
                and m.get("target") == "claude-code/default"
            ),
            {},
        )
        row["exact_correlated_reply_in_outbox"] = bool(
            reply and reply.get("content", "").strip() == receipt
        )
        inbox_file = (
            home / "inbox/claude-code/default" / (reply.get("id", "") + ".json")
        )
        row["exact_correlated_reply_in_source_inbox"] = (
            row["exact_correlated_reply_in_outbox"]
            and inbox_file.is_file()
            and json.loads(inbox_file.read_text()) == reply
        )
    else:
        with sqlite3.connect(root / "source-profile/state.db") as db:
            first = db.execute("select min(issued) from outgoing").fetchone()[0]
        with sqlite3.connect(root / "destination-profile/state.db") as db:
            row["scoped_received_requests"] = db.execute(
                "select count(*) from incoming"
            ).fetchone()[0]
    if first is not None:
        row["first_submission_utc"] = datetime.fromtimestamp(first, UTC).isoformat()
        row["idle_seconds_at_submission"] = round(first - seeded_at, 3)


def trial(root, upstream, binary, row, predecessor=None, *, target_peek=False):
    arm = row["product"]
    sender, receiver = root / "sender", root / "receiver"
    for project in (sender, receiver):
        project.mkdir()
        sp.run(["git", "init", "-q", str(project)], check=True)
    ref = "sample-" + secrets.token_hex(5)
    receipt = "receipt-" + secrets.token_hex(12)
    source_id = str(uuid.uuid4())
    database = root / "fixture.db"
    with sqlite3.connect(database) as db:
        db.executescript(
            "create table fixture(reference primary key,receipt);create table commits(reference primary key);create table calls(reference);"
        )
        db.execute("insert into fixture values(?,?)", (ref, receipt))
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("AGENT_BRIDGE_", "HANDOFF_", "T3CODE_", "CODEX_THREAD_", "CODEX_SESSION_")
        )
        and k != "CLAUDECODE"
    }
    codex = shutil.which("codex")
    note = (
        "You are the receiver of a synthetic receipt request in this session. On a future inbound request, "
        "call the receipt tool collect_receipt once with the exact sample reference. Return its exact receipt to the requesting peer using this session's transport. "
        "For Handoff read the indicated notice using handoff_inbox and handoff_read, then handoff_reply to its peer and ID. "
        "For Agent Bridge follow its BRIDGE-CONTEXT reply_to, from_target, machine and target with bridge_send_message. "
        "After sending a receipt, end. For now answer only READY."
    )
    row["stage"] = "receiver_seed"
    seeded = run(
        [
            codex,
            "exec",
            "--ignore-user-config",
            "--json",
            "--skip-git-repo-check",
            *flags(receiver, {}, clean=True),
            note,
        ],
        receiver,
        env,
        60,
    )
    seed = [json.loads(line) for line in seeded.splitlines() if line.strip()]
    tid = next(e["thread_id"] for e in seed if e["type"] == "thread.started")
    assert str(uuid.UUID(tid)) == tid
    assert any(e.get("item", {}).get("text", "").strip() == "READY" for e in seed)
    sessions = Path(env.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"
    rollout = next(sessions.rglob("*" + tid + "*.jsonl"))
    seeded_state = rollout.stat()
    offset = seeded_state.st_size
    row["receiver_session_sha256"] = hashlib.sha256(tid.encode()).hexdigest()
    row["stage"] = "product_setup"
    with ExitStack() as stack:
        biz = (
            [sys.executable, str(SCRIPT), "business", str(database)],
            ["collect_receipt"],
            [],
        )
        if arm == "handoff":
            src, dest = root / "source-profile", root / "destination-profile"

            def cli(profile, *args):
                return json.loads(
                    run([str(binary), "--home", str(profile), *args], root, env)
                )

            a = cli(
                src,
                "init",
                "--host",
                "manual",
                "--thread",
                source_id,
                "--project",
                str(sender),
            )["public_key"]
            b = cli(
                dest,
                "init",
                "--host",
                "codex",
                "--thread",
                tid,
                "--project",
                str(receiver),
            )["public_key"]
            cli(
                src,
                "pair",
                "--name",
                "dest",
                "--key",
                b,
                "--via",
                "socket:" + str(dest / "peer.sock"),
            )
            cli(
                dest,
                "pair",
                "--name",
                "origin",
                "--key",
                a,
                "--via",
                "socket:" + str(src / "peer.sock"),
            )

            def server(profile, session):
                return [str(binary), "--home", str(profile), "mcp", "--thread", session]

            receiver_cfg = {
                "lookup": biz,
                "transport": (
                    server(dest, tid),
                    ["handoff_inbox", "handoff_read", "handoff_reply"],
                    [],
                ),
            }
            sock = root / "app.sock"
            service = launch(
                stack,
                [
                    codex,
                    "app-server",
                    *flags(receiver, receiver_cfg),
                    "--listen",
                    "unix://" + str(sock),
                ],
                receiver,
                env,
                root / "codex-service.log",
            )
            wait_socket(sock, service)
            for name, profile, options in (
                ("origin", src, []),
                ("dest", dest, ["--notify-incoming"]),
            ):
                process = launch(
                    stack,
                    [str(binary), "--home", str(profile), "serve", *options],
                    receiver,
                    {**env, "HANDOFF_CODEX_SOCKET": str(sock)},
                    root / (name + ".log"),
                )
                wait_socket(profile / "peer.sock", process)
            origin_args = server(src, source_id)
            allowed = ["handoff_ask", "handoff_status"]
            prompt = (
                f"Ask peer dest to collect the receipt for {ref} with handoff_ask and wait_seconds 45. "
                "If still pending, read handoff_status until its reply arrives. Give me only the exact returned receipt."
            )
        else:
            ab_home = root / "state"
            ab_env = {
                "AGENT_BRIDGE_HOME": str(ab_home),
                "AGENT_BRIDGE_MACHINE_NAME": "synthetic-mac",
            }
            native = {**env, **ab_env}
            cli = ["node", str(upstream / "codex-channel/bin/codex-channel.mjs")]
            node = ["/usr/bin/env", "HOME=" + str(ab_home), "node"]
            config_url = (upstream / "mcp-server/build/config.js").as_uri()
            inbox = run(
                [
                    *node,
                    "--input-type=module",
                    "-e",
                    f"import {{INBOX_DIR}} from {json.dumps(config_url)}; console.log(INBOX_DIR)",
                ],
                receiver,
                native,
            )
            row["mcp_and_receiver_inboxes_match"] = (
                Path(inbox.strip()) == ab_home / ".agent-bridge/inbox"
            )
            assert row["mcp_and_receiver_inboxes_match"]
            origin_args = [*node, str(upstream / "mcp-server/build/index.js")]
            tools = ["bridge_send_message", "bridge_receive_messages"]
            receiver_cfg = {
                "lookup": biz,
                "transport": (origin_args, ["bridge_send_message"], list(ab_env)),
            }
            wrapper = root / "codex-scoped"
            wrapper.write_text(
                "#!/bin/sh\nexec "
                + shlex.join([codex, *flags(receiver, receiver_cfg)])
                + ' "$@"\n'
            )
            wrapper.chmod(0o700)
            native["AGENT_BRIDGE_CODEX_BIN"] = str(wrapper)
            bind = run(
                [
                    *cli,
                    "bind",
                    "--alias",
                    "receiver",
                    "--thread-id",
                    tid,
                    "--sandbox",
                    "read-only",
                    "--approval-policy",
                    "never",
                    "--no-ensure",
                    "--json",
                ],
                receiver,
                native,
            )
            row["alias_bound"] = tid in bind
            assert row["alias_bound"]
            service = launch(
                stack, [*cli, "service", "run"], receiver, native, root / "channel.log"
            )
            end = time.monotonic() + 12
            while time.monotonic() < end and service.poll() is None:
                status = run([*cli, "service", "status"], receiver, native, 5)
                if f"service RUNNING (pid {service.pid}," in status:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("Foreground channel failed readiness check")
            allowed = tools
            prompt = (
                f"Send a request to collect the receipt for {ref} using bridge_send_message, machine local, target codex/receiver, "
                "from_target claude-code/default. Then use bridge_receive_messages with wait=true and timeout_seconds=10, "
                "without a target, until the receiver replies. Give me only the exact returned receipt."
            )
            if target_peek:
                prompt = (
                    f"Send a request to collect the receipt for {ref} using bridge_send_message, machine local, target codex/receiver, "
                    "from_target claude-code/default. Keep the returned message ID. Wait with bridge_receive_messages, "
                    "wait=true, timeout_seconds=10 and no target. If it times out, inspect the actual reply in "
                    "bridge_receive_messages with target claude-code/default, reply_to set to that message ID and wait=false. "
                    "If the reply is absent, repeat the wait and inspection until it arrives. Send the request once. "
                    "Give me only the exact returned receipt."
                )
            env.update(ab_env)
        cfg = sender / "mcp.json"
        cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "transport": {
                            "command": origin_args[0],
                            "args": origin_args[1:],
                            "env": {
                                k: v
                                for k, v in env.items()
                                if k.startswith("AGENT_BRIDGE_")
                            },
                        }
                    }
                }
            )
        )
        if predecessor is not None:
            row["stage"] = "aging_receiver"
            predecessor.wait()
            while (remaining := 125 - (time.time() - seeded_state.st_mtime)) > 0:
                time.sleep(min(remaining, 3))
            at_start = rollout.stat()
            row["rollout_untouched_until_source"] = (
                at_start.st_size == offset
                and at_start.st_mtime_ns == seeded_state.st_mtime_ns
            )
            if not row["rollout_untouched_until_source"]:
                raise RuntimeError("Receiver rollout changed before source submission")
        row["source_launch_utc"] = datetime.now(UTC).isoformat()
        row["idle_seconds_at_launch"] = round(time.time() - seeded_state.st_mtime, 3)
        row["stage"] = "source_turn"
        start = time.monotonic()
        try:
            output = run(
                [
                    "claude",
                    "-p",
                    "--session-id",
                    source_id,
                    "--model",
                    SENDER,
                    "--strict-mcp-config",
                    "--mcp-config",
                    str(cfg),
                    "--tools",
                    "",
                    "--permission-mode",
                    "dontAsk",
                    "--allowedTools",
                    ",".join("mcp__transport__" + n for n in allowed),
                    "--verbose",
                    "--output-format",
                    "stream-json",
                    "--",
                    prompt,
                ],
                sender,
                env,
                120,
            )
            events = [json.loads(line) for line in output.splitlines() if line.strip()]
            final = next((e for e in reversed(events) if e.get("type") == "result"), {})
            row["source_session_matches"] = final.get("session_id") == source_id
            row["exact_first_turn"] = (
                not final.get("is_error") and final.get("result", "").strip() == receipt
            )
            row["source_tool_calls"] = [
                part.get("name")
                for e in events
                for part in e.get("message", {}).get("content", [])
                if isinstance(part, dict) and part.get("type") == "tool_use"
            ]
            if target_peek:
                row["target_specific_reply_peeks"] = sum(
                    isinstance(part, dict)
                    and part.get("type") == "tool_use"
                    and part.get("name") == "mcp__transport__bridge_receive_messages"
                    and part.get("input", {}).get("target") == "claude-code/default"
                    and bool(part.get("input", {}).get("reply_to"))
                    and not part.get("input", {}).get("wait")
                    for e in events
                    for part in e.get("message", {}).get("content", [])
                )
            if final.get("is_error"):
                row["source_error_type"] = (
                    "usage_limit"
                    if "limit" in str(final.get("result", "")).lower()
                    else "native_error"
                )
        finally:
            row["seconds"] = round(time.monotonic() - start, 3)
            observe_relay(root, arm, row, seeded_state.st_mtime)
            with sqlite3.connect(database) as db:
                row["business_calls"] = db.execute(
                    "select count(*) from calls"
                ).fetchone()[0]
                row["commit_rows"] = db.execute(
                    "select count(*) from commits"
                ).fetchone()[0]
            with rollout.open("rb") as f:
                f.seek(offset)
                synthetic = f.read().decode(errors="replace")
            row["receiver_saw_reference"] = ref in synthetic
            row["receiver_saw_receipt"] = receipt in synthetic
        row["passed"] = bool(
            row.get("exact_first_turn")
            and row.get("source_session_matches")
            and row["business_calls"] == row["commit_rows"] == 1
            and row["receiver_saw_reference"]
            and row["receiver_saw_receipt"]
        )
        row["stage"] = "finished"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("upstream", type=Path)
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--output", type=Path, required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--service-check-replacements", action="store_true")
    mode.add_argument("--aged-cohort", action="store_true")
    mode.add_argument("--target-peek-ablation", action="store_true")
    args = p.parse_args()
    if args.output.exists():
        p.error("Use a fresh results file")
    assert (
        sp.check_output(
            ["git", "-C", args.upstream, "rev-parse", "HEAD"], text=True
        ).strip()
        == RELEASE
    )
    rows = [
        {"product": arm, "passed": False, "block": i + 1}
        for i, order in enumerate(
            (("agent_bridge", "handoff"), ("handoff", "agent_bridge"))
        )
        for arm in order
    ]
    if args.service_check_replacements or args.target_peek_ablation:
        rows = [row for row in rows if row["product"] == "agent_bridge"]
    age = args.aged_cohort or args.target_peek_ablation
    report = {
        "assignments": rows,
        "source_model": SENDER,
        "receiver_model": RECEIVER,
        "agent_bridge": RELEASE,
        "handoff_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
        "topology": "two native sessions on one physical Mac",
        "versions": {
            k: sp.check_output([k, "--version"], text=True).strip()
            for k in ("claude", "codex", "node")
        },
    }

    def save():
        args.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    gates = [Event() for _ in range(len(rows) + 1)]
    gates[0].set()

    def measured(index):
        row = rows[index]
        try:
            with tempfile.TemporaryDirectory(dir="/tmp", prefix="ab-native-") as tmp:
                trial(
                    Path(tmp).resolve(),
                    args.upstream.resolve(),
                    args.binary.resolve(),
                    row,
                    gates[index] if age else None,
                    target_peek=args.target_peek_ablation,
                )
        except (
            RuntimeError,
            sp.SubprocessError,
            AssertionError,
            StopIteration,
            ValueError,
            OSError,
        ) as err:
            row["error"] = (
                str(err) if isinstance(err, RuntimeError) else type(err).__name__
            )
        finally:
            gates[index + 1].set()
            print(
                row["block"],
                row["product"],
                row.get("stage"),
                row["passed"],
                row.get("error", ""),
                flush=True,
            )

    if age:
        with ThreadPoolExecutor(max_workers=len(rows)) as pool:
            for _ in pool.map(measured, range(len(rows))):
                save()
    else:
        for index in range(len(rows)):
            measured(index)
            save()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "business":
        business(sys.argv[2])
    else:
        main()
