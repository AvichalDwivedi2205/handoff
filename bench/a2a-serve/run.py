# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""Run two private, single-assignment cross-device workflows with a stock Mac caller."""

import argparse
import contextlib
import hashlib
import http.server
import json
import os
import platform
import re
import secrets
import shlex
import socket
import subprocess as sp
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path.extend(
    [str(BENCH / "revision-review/lost-return"), str(BENCH / "a2a"), str(BENCH)]
)
import codex_caller
from claude_turn import read_turn
from device import devices
from rpc import ask

QUESTION = (
    "In this checkout, read pyproject.toml's [project.scripts] and receipt.txt using your read tool. "
    "Report the exact CLI name, its full Python import entry point, and the exact receipt. Return those three values."
)
CLAUDE = "claude-haiku-5-5"
RUN_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    AssertionError,
    RuntimeError,
    sp.SubprocessError,
)


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


class Forward:
    def __init__(self, host, port):
        self.host = host
        self.port = port
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.local = sock.getsockname()[1]
        self.proc = None

    def start(self):
        self.proc = sp.Popen(
            [
                "ssh",
                "-S",
                "none",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "ExitOnForwardFailure=yes",
                "-N",
                "-T",
                "-L",
                f"127.0.0.1:{self.local}:127.0.0.1:{self.port}",
                self.host,
            ],
            stdin=sp.DEVNULL,
            stdout=sp.DEVNULL,
        )
        for _ in range(100):
            if self.proc.poll() is not None:
                raise RuntimeError("SSH forward failed")
            try:
                with socket.create_connection(("127.0.0.1", self.local), 0.1):
                    return
            except OSError:
                time.sleep(0.05)
        raise TimeoutError("SSH forward")

    def stop(self):
        if self.proc is not None:
            self.proc.terminate()
            self.proc.wait(8)


def desktop(scratch, submit, host):
    key = secrets.token_hex(32)

    class Relay(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.headers.get("Authorization") != "Bearer " + key:
                self.send_error(403)
                return
            try:
                n = int(self.headers["Content-Length"])
                if n > 8192:
                    raise ValueError("question too large")
                answer = submit(json.loads(self.rfile.read(n))["text"])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"answer": answer}).encode())
            except RUN_ERRORS as exc:
                self.send_error(502, type(exc).__name__)

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Relay) as endpoint:
        thread = threading.Thread(target=endpoint.serve_forever, daemon=True)
        thread.start()
        try:
            cfg = {
                "mcpServers": {
                    "remote": {
                        "command": sys.executable,
                        "args": [str(HERE / "caller.py")],
                        "env": {
                            "REVIEW_URL": "http://127.0.0.1:"
                            + str(endpoint.server_port),
                            "REVIEW_GRANT": key,
                        },
                    }
                }
            }
            conf = scratch / "caller.json"
            conf.write_text(json.dumps(cfg))
            conf.chmod(0o600)
            session = str(uuid.uuid4())
            prompt = (
                "Call delegate_review exactly once with this exact text: "
                + json.dumps(QUESTION)
                + ". Return the reviewer's three values."
            )
            args = [
                "claude",
                "-p",
                "--session-id",
                session,
                "--model",
                CLAUDE,
                "--strict-mcp-config",
                "--mcp-config",
                str(conf),
                "--tools",
                "",
                "--permission-mode",
                "dontAsk",
                "--allowedTools",
                "mcp__remote__delegate_review",
                "--disable-slash-commands",
                "--no-session-persistence",
                "--max-budget-usd",
                "0.50",
                "--verbose",
                "--output-format",
                "stream-json",
                "--",
                prompt,
            ]
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("HANDOFF_", "T3CODE_"))
                and k not in ("CLAUDECODE", "CODEX_SESSION_ID", "CODEX_THREAD_ID")
            }
            env.update(
                MCP_TOOL_TIMEOUT="145000", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1"
            )
            if host == "codex":
                cfg_remote = cfg["mcpServers"]["remote"]
                args = codex_caller.command(cfg_remote, prompt)
                env.update(cfg_remote["env"])
            start = time.monotonic()
            try:
                proc = sp.run(
                    args,
                    input="",
                    capture_output=True,
                    text=True,
                    cwd=scratch,
                    check=False,
                    timeout=150,
                    env=env,
                )
                raw, code = proc.stdout, proc.returncode
            except sp.TimeoutExpired as exc:
                raw = exc.stdout or b""
                raw = raw.decode() if isinstance(raw, bytes) else raw
                code = "deadline"
            events = []
            for line in raw.splitlines():
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
            if host == "codex":
                session, uses, answers, ok, usage = codex_caller.turn(events)
            else:
                uses, answers, ok, usage = read_turn(events, session)
            return {
                "exit": code,
                "reported_caller_tokens": [
                    {
                        k: u[k]
                        for k in (
                            "input_tokens",
                            "output_tokens",
                            "cache_read_input_tokens",
                            "cache_creation_input_tokens",
                        )
                        if k in u
                    }
                    for u in usage
                ],
                "session_id": session,
                "session_completed": ok,
                "final_answers": answers,
                "tool_calls": [
                    {
                        "tool": u["tool"],
                        "result_error": u.get("result", {}).get("isError"),
                    }
                    for u in uses
                ],
                "caller_ms": round((time.monotonic() - start) * 1000),
            }
        finally:
            endpoint.shutdown()
            thread.join()


def run(args, root, route):
    directory = args.remote_root
    label = (
        ("cal-" if args.calibrate else "scored-") + route + "-" + uuid.uuid4().hex[:8]
    )
    dest = directory / "destination.py"

    def remote(*cmd):
        return sp.check_output(
            ["ssh", "-T", "-o", "BatchMode=yes", args.host, shlex.join(map(str, cmd))],
            text=True,
        ).strip()

    def action(name):
        return remote("python3", dest, directory, name, label)

    action("setup")
    row = {
        "route": route,
        "fixture": label,
        "caller_model": CLAUDE if args.caller == "claude" else "gpt-6.2-sol",
        "linux_model": "ollama/qwen2.5:14b-instruct",
    }
    submit_log = {}
    row["exchange"] = submit_log
    try:
        with contextlib.ExitStack() as stack:
            start = time.monotonic()
            if route == "serve":
                stack.callback(action, "stop")
                conf = json.loads(action("serve"))
                link = Forward(args.host, conf["port"])
                stack.callback(link.stop)
                link.start()
                url = f"http://127.0.0.1:{link.local}/"
                token = conf["token"]
                row["receiver_entrypoint"] = "a2a-serve start opencode (ACP)"
            else:
                token = secrets.token_hex(32)

                def prepare(write):
                    write(
                        "operation.py",
                        "import os, sys\nif sys.argv[2]=='worker':\n os.execv(sys.executable, [sys.executable,"
                        + repr(str(dest))
                        + ","
                        + repr(str(directory))
                        + ",'worker',sys.argv[1]])\n",
                    )
                    write(
                        "params",
                        json.dumps({"workspace": str(directory / label / "workspace")}),
                    )

                dev = stack.enter_context(
                    devices(
                        args.host,
                        args.handoff.resolve(),
                        root,
                        token,
                        prepare_receiver=prepare,
                    )
                )
                link = dev["link"]
                url = dev["url"] + "/a2a"
                row.update(
                    receiver_entrypoint="handoff worker to opencode run (CLI)",
                    handoff_mac_sha256=digest(args.handoff),
                    handoff_linux_sha256=dev["linux_binary_sha256"],
                )
            row["setup_ms"] = round((time.monotonic() - start) * 1000)

            def cut():
                link.stop()
                if route == "serve":
                    with socket.socket() as probe:
                        probe.settimeout(1)
                        closed = probe.connect_ex(("127.0.0.1", link.local)) != 0
                else:
                    closed = link.probe() != 0
                submit_log["private_data_route_closed"] = closed
                if not closed:
                    raise RuntimeError("data route still reachable after cut")
                link.start()

            start_caller = time.monotonic()

            def submit(text):
                if submit_log:
                    raise ValueError("one dispatch per assignment")
                submit_log["question"] = text
                try:
                    return ask(url, token, text, cut, submit_log, start_caller + 145)
                except RUN_ERRORS as exc:
                    submit_log["error"] = type(exc).__name__ + (
                        " " + str(exc)
                        if isinstance(exc, (TimeoutError, ValueError))
                        else ""
                    )
                    raise

            if args.calibrate:
                try:
                    submit(
                        "Read receipt.txt using your read tool and report its exact contents."
                    )
                except RUN_ERRORS as exc:
                    row["calibration_error"] = type(exc).__name__
            else:
                row["caller"] = desktop(root, submit, args.caller)
            if route == "handoff":
                try:
                    row["receiver_witness"] = json.loads(
                        remote("cat", directory / label / "witness.json")
                    )
                except sp.CalledProcessError:
                    pass
    except RUN_ERRORS as exc:
        row["run_error"] = type(exc).__name__
    finally:
        row["observer"] = json.loads(action("observe"))
    return row


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", required=True)
    p.add_argument("--caller", choices=("claude", "codex"), default="claude")
    p.add_argument("--remote-root", type=Path, required=True)
    p.add_argument(
        "--handoff", type=Path, default=BENCH.parent / "target/release/handoff"
    )
    p.add_argument("--route", choices=("serve", "handoff", "both"), default="both")
    p.add_argument("--calibrate", action="store_true")
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.host) or not re.fullmatch(
        r"/tmp/hsrv-[a-zA-Z0-9]+", str(args.remote_root)
    ):
        raise ValueError("expected an SSH alias and dedicated remote scratch root")
    if args.out.exists():
        raise ValueError("use a new output path")
    results = {
        "mode": "calibration" if args.calibrate else "scored",
        "question": QUESTION,
        "plan_sha256": digest(HERE / "plan.md"),
        "mac_arch": platform.machine(),
        "claude_version": sp.check_output(["claude", "--version"], text=True).strip(),
        "assignments": [],
    }
    results["caller"] = args.caller
    if args.caller == "codex":
        results["followup_plan_sha256"] = digest(HERE / "codex-plan.md")
        results["codex_version"] = sp.check_output(
            ["codex", "--version"], text=True
        ).strip()
    snapshot = sp.check_output(
        [
            "ssh",
            "-T",
            args.host,
            shlex.join(["cat", str(args.remote_root / "pyproject.toml")]),
        ]
    )
    results["project"] = {
        "repo": "pypa/build",
        "revision": "60e8752f69178d2b2c3563e9c8fa17aa6e11b12c",
        "pyproject_sha256": hashlib.sha256(snapshot).hexdigest(),
        "scripts": tomllib.loads(snapshot.decode())["project"]["scripts"],
    }
    get = lambda cmd: sp.check_output(
        ["ssh", "-T", args.host, shlex.join(map(str, cmd))], text=True
    )
    results["linux_binary_sha256"] = json.loads(
        get(
            [
                "python3",
                args.remote_root / "destination.py",
                args.remote_root,
                "fingerprints",
            ]
        )
    )
    results["versions"] = {
        "serve": get([args.remote_root / "bin/a2a-serve", "version"])
        .strip()
        .splitlines(),
        "opencode": get([args.remote_root / "bin/opencode", "--version"]).strip(),
        "ollama": json.loads(
            get(["curl", "-fsS", "http://127.0.0.1:11434/api/version"])
        )["version"],
        "handoff_mac": sp.check_output([args.handoff, "--version"], text=True).strip(),
    }
    models = json.loads(get(["curl", "-fsS", "http://127.0.0.1:11434/api/tags"]))[
        "models"
    ]
    results["ollama_model_digest"] = next(
        m["digest"] for m in models if m["name"] == "qwen2.5:14b-instruct"
    )
    for route in ("serve", "handoff") if args.route == "both" else (args.route,):
        with tempfile.TemporaryDirectory(prefix="hsr-", dir="/tmp") as tmp:
            try:
                row = run(args, Path(tmp), route)
            except RUN_ERRORS as exc:
                row = {"route": route, "setup_error": type(exc).__name__}
                print(f"{route}: {type(exc).__name__}: {exc}", file=sys.stderr)
            results["assignments"].append(row)
            args.out.write_text(json.dumps(results, indent=2) + "\n")
            print(route, row.get("exchange", {}).get("observed_state"), flush=True)


if __name__ == "__main__":
    main()
