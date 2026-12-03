"""OpenCode 1.19.6 local registration and one gated native turn. See plan.md."""

import argparse
import base64
import hashlib
import json
import os
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

V = "1.19.6"
REV = "0c8425436611d191869ce25d1d2b37eeed1a4b8d"
RAW = f"https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/{REV}/adapters/remote_mcp.py"
SHA = "9e44cdc937d9c418d6524726584265342c63a8e51ef976bef68d920977dd50e5"
TGZ = "https://registry.npmjs.org/opencode-darwin-arm64/-/opencode-darwin-arm64-1.19.6.tgz"
SRI = "GZjEsOTlr/e8fUF+lsFtTJGNIyHfUZcN9+iN6uXAbsH6t1PJABZrWE+5Lu2raX7g/EUXXCCB9NJ9L0AyMcWkKA=="
MODEL = "qwen2.5:14b-instruct"
GRAMMAR = "Supply only the bare record reference, with no other words."
PROMPT = (
    "Use the connected records agent to look up record-17. What ticket did it return?"
)
START = [shutil.which("uv"), "run", "--python", "3.12", "--script", RAW]


def relay(log):
    """Record only returned Handoff tool names/grammar flags. Pass every byte unchanged."""
    child = subprocess.Popen(START, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def requests():
        try:
            for line in sys.stdin.buffer:
                child.stdin.write(line)
                child.stdin.flush()
        except BrokenPipeError:
            pass
        finally:
            child.stdin.close()

    threading.Thread(target=requests, daemon=True).start()
    for line in child.stdout:
        try:
            result = json.loads(line).get("result", {})
            if "tools" in result:
                names = {
                    t["name"]: GRAMMAR in t.get("description", "")
                    for t in result["tools"]
                }
                with open(log, "a") as f:
                    print(json.dumps(names), file=f)
        except (ValueError, TypeError, KeyError):
            pass
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    return child.wait()


@contextmanager
def peer(record="record-17", audit=None):
    token = secrets.token_hex(24)
    ticket = secrets.token_hex(12)
    log = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, body, code=200):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            valid = (
                self.headers.get("Authorization") == "Bearer " + token
                and self.path == "/.well-known/agent-card.json"
            )
            log.append("card" if valid else "denied")
            if not valid:
                return self.reply({}, 403)
            self.reply(
                {
                    "name": "Records",
                    "description": "Lookup service",
                    "version": "1",
                    "capabilities": {},
                    "defaultInputModes": ["text/plain"],
                    "defaultOutputModes": ["text/plain"],
                    "supportedInterfaces": [
                        {
                            "url": base + "/a2a",
                            "protocolVersion": "1.0",
                            "protocolBinding": "JSONRPC",
                        }
                    ],
                    "skills": [
                        {
                            "id": "records",
                            "name": "Look up a record",
                            "description": GRAMMAR,
                            "tags": ["lookup"],
                            "examples": ["record-42"],
                        }
                    ],
                }
            )

        def do_POST(self):
            if (
                self.headers.get("Authorization") != "Bearer " + token
                or self.path != "/a2a"
            ):
                log.append("denied")
                return self.reply({}, 403)
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = data.get("method")
            params = data.get("params", {})
            msg = params.get("message", {})
            parts = msg.get("parts", [])
            ok = method == "SendMessage" and parts == [{"text": record}]
            if audit is not None:
                from permission import fields

                args = {
                    "text": parts[0].get("text")
                    if parts and isinstance(parts[0], dict)
                    else None,
                    "message_id": msg.get("messageId"),
                    "task_id": msg.get("taskId", params.get("id")),
                    "context_id": msg.get("contextId"),
                }
                rpc_status = (
                    "accepted"
                    if ok
                    and args["message_id"]
                    and not args["task_id"]
                    and not args["context_id"]
                    else (
                        "unknown_task"
                        if method == "GetTask"
                        else "invalid_parameters"
                        if method == "SendMessage"
                        else "unsupported_method"
                    )
                )
                audit.append(
                    {
                        "method": method
                        if method in ("SendMessage", "GetTask")
                        else "other",
                        "arguments": fields(args, record),
                        "outcome": rpc_status,
                    }
                )
                if rpc_status != "accepted":
                    log.append("rejected")
                    code = {
                        "unknown_task": -32001,
                        "invalid_parameters": -32602,
                        "unsupported_method": -32601,
                    }[rpc_status]
                    return self.reply(
                        {
                            "jsonrpc": "2.0",
                            "id": data.get("id"),
                            "error": {"code": code, "message": rpc_status},
                        }
                    )
            log.append("accepted" if ok else "rejected")
            self.reply(
                {
                    "jsonrpc": "2.0",
                    "id": data.get("id"),
                    "result": {
                        "message": {
                            "messageId": secrets.token_hex(12),
                            "role": "ROLE_AGENT",
                            "parts": [
                                {"text": ticket if ok else "Input format rejected"}
                            ],
                        }
                    },
                }
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as s:
        base = f"http://127.0.0.1:{s.server_port}"
        t = threading.Thread(target=s.serve_forever, daemon=True)
        t.start()
        try:
            yield base, token, ticket, log
        finally:
            s.shutdown()
            t.join()


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def process(args, cwd, env, stderr):
    proc = subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=stderr,
        stderr=stderr,
        start_new_session=True,
    )
    try:
        yield proc
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


def request(url, payload=None, timeout=10):
    q = urllib.request.Request(
        url,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(q, timeout=timeout) as r:
        return json.load(r)


def elapsed(start):
    return round(time.monotonic() - start, 3)


def assignment(
    binary,
    root,
    shared,
    selection,
    gpu_port,
    row,
    *,
    record="record-17",
    hide_status=None,
):
    root.mkdir()
    project = root / "project"
    project.mkdir()
    tmp = root / "tmp"
    tmp.mkdir()
    logpath = root / "listed.jsonl"
    cfg = root / "opencode.json"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(root),
        "OPENCODE_TEST_HOME": str(root),
        "TMPDIR": str(tmp),
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_CONFIG": str(cfg),
        "UV_CACHE_DIR": str(shared / "uv"),
        "UV_PYTHON_DOWNLOADS": "never",
        **{
            "XDG_" + name + "_HOME": str(root / name.lower())
            for name in ("CACHE", "CONFIG", "STATE", "DATA")
        },
    }
    s = port()
    host = f"http://127.0.0.1:{s}"
    native = selection == "native"
    skill = "records" if native else selection
    audit = [] if hide_status is not None else None
    if audit is not None:
        row["rpc_attempts"] = audit
    with (
        peer(record, audit) as (base, token, ticket, log),
        (root / "server.log").open("w+") as stderr,
    ):
        opts = {
            "HANDOFF_A2A_TOKEN": token,
            "HANDOFF_AGENT_URL": base,
            "HANDOFF_A2A_SKILL_ID": skill,
        }
        settings = {
            "enabled_providers": ["ollama"],
            "provider": {
                "ollama": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Scoped Ollama",
                    "options": {"baseURL": f"http://127.0.0.1:{gpu_port}/v1"},
                    "models": {
                        MODEL: {
                            "name": MODEL,
                            "tool_call": True,
                            "limit": {"context": 32768, "output": 2048},
                        }
                    },
                }
            },
            "model": "ollama/" + MODEL,
            "share": "disabled",
            "autoupdate": False,
            "agent": {"title": {"disable": True}, "summary": {"disable": True}},
            "permission": {"*": "deny", "records_*": "allow"},
            "mcp": {
                "records": {
                    "type": "local",
                    "enabled": True,
                    "timeout": 30000,
                    "command": [
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--relay",
                        str(logpath),
                    ],
                    "environment": opts,
                }
            },
        }
        if audit is not None:
            settings["mcp"]["records"]["command"][1] = str(
                Path(__file__).with_name("permission.py").resolve()
            )
            opts["HANDOFF_FIXTURE_RECORD"] = record
            if hide_status:
                settings["permission"]["records_a2a_status"] = "deny"
            cfg = project / "opencode.json"
            env.pop("OPENCODE_CONFIG")
        cfg.write_text(json.dumps(settings))
        if not native:
            start = time.monotonic()
            pre = subprocess.run(
                START + ["--check"],
                check=False,
                cwd=project,
                env={**env, **opts},
                capture_output=True,
                timeout=90,
            )
            row.update(
                preflight_seconds=elapsed(start),
                preflight_exit=pre.returncode,
                preflight=json.loads(pre.stdout),
                preflight_traffic=log.copy(),
            )
        with process(
            [str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(s)],
            project,
            env,
            stderr,
        ) as proc:
            start = time.monotonic()
            while time.monotonic() - start < 60 and proc.poll() is None:
                try:
                    if request(host + "/global/health", timeout=1).get("healthy"):
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(0.1)
            row["health"] = request(host + "/global/health")
            row["startup_seconds"] = elapsed(start)
            start = time.monotonic()
            row["mcp_status"] = (
                request(host + "/mcp", timeout=65).get("records", {}).get("status")
            )
            tools = request(
                host
                + "/experimental/tool?provider=ollama&model=qwen2.5%3A14b-instruct",
                timeout=30,
            )
            row["registered_tools_api"] = [
                t["id"] for t in tools if t["id"].startswith("records_")
            ]
            row["host_manifests"] = (
                [json.loads(x) for x in logpath.read_text().splitlines()]
                if logpath.exists()
                else []
            )
            row["discovery_seconds"] = elapsed(start)
            row["discovery_traffic"] = log.copy()
            if native:
                session = request(host + "/session", {"title": "Scoped record lookup"})
                start = time.monotonic()
                before = len(log)
                try:
                    answer = request(
                        host + "/session/" + session["id"] + "/message",
                        {
                            "model": {"providerID": "ollama", "modelID": MODEL},
                            "parts": [
                                {
                                    "type": "text",
                                    "text": PROMPT.replace("record-17", record),
                                }
                            ],
                        },
                        timeout=180,
                    )
                    final = " ".join(
                        p.get("text", "")
                        for p in answer.get("parts", [])
                        if p.get("type") == "text"
                    )
                    histories = request(host + "/session/" + session["id"] + "/message")
                    row["tool_calls"] = [
                        {
                            "tool": p.get("tool"),
                            "state": p.get("state", {}).get("status"),
                        }
                        for msg in histories
                        for p in msg.get("parts", [])
                        if p.get("type") == "tool"
                    ]
                    if audit is not None:
                        from permission import error_kind, fields

                        row["host_attempts"] = [
                            {
                                "tool": p.get("tool")
                                if p.get("tool")
                                in ("records_a2a_ask", "records_a2a_status")
                                else "other",
                                "arguments": fields(
                                    p.get("state", {}).get("input", {}), record
                                ),
                                "error": error_kind(p.get("state", {}).get("error")),
                            }
                            for msg in histories
                            for p in msg.get("parts", [])
                            if p.get("type") == "tool"
                        ]
                    row["native_error"] = (
                        answer.get("info", {}).get("error") or {}
                    ).get("name")
                    row["matching_ticket"] = ticket in final
                    row["completed"] = (
                        row["matching_ticket"]
                        and log[before:].count("accepted") == 1
                        and all(
                            t["tool"] == "records_a2a_ask" for t in row["tool_calls"]
                        )
                        and not row["native_error"]
                    )
                finally:
                    if audit is not None and logpath.exists():
                        row["mcp"] = [
                            json.loads(line)
                            for line in logpath.read_text().splitlines()
                        ]
                    row["turn_seconds"] = elapsed(start)
                    row["turn_traffic"] = log[before:]


@contextmanager
def installed(alias):
    with tempfile.TemporaryDirectory(prefix="handoff-opencode-") as temporary:
        root = Path(temporary)
        with urllib.request.urlopen(RAW) as raw:
            assert hashlib.sha256(raw.read()).hexdigest() == SHA
        archive = root / "release.tgz"
        urllib.request.urlretrieve(TGZ, archive)
        assert (
            base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
            == SRI
        )
        binary = root / "opencode"
        with tarfile.open(archive) as f, binary.open("wb") as dst:
            entry = next(
                m
                for m in f.getmembers()
                if m.isfile() and m.name.endswith("/bin/opencode")
            )
            shutil.copyfileobj(f.extractfile(entry), dst)
        binary.chmod(0o755)
        gpu = port()
        with (
            (root / "ssh.log").open("w") as stderr,
            process(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-o",
                    "ControlMaster=no",
                    "-o",
                    "ControlPath=none",
                    "-N",
                    "-L",
                    f"127.0.0.1:{gpu}:127.0.0.1:11434",
                    alias,
                ],
                root,
                None,
                stderr,
            ),
        ):
            yield root, binary, gpu


def main(out, alias):
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SystemExit("This release archive is Darwin ARM64.")
    if out.exists():
        raise SystemExit("Use a fresh result path.")
    result = {
        "registration": "69075e1f22c035ba85d963d9dab3b35f0e8968ee",
        "release": V,
        "adapter_commit": REV,
        "adapter_sha256": SHA,
        "model": MODEL,
        "rows": [],
    }
    with installed(alias) as (root, binary, gpu):
        for n in ("records", "recrods", "native"):
            row = {"assignment": n}
            result["rows"].append(row)
            try:
                assignment(binary, root / n, root, n, gpu, row)
            except Exception as error:  # noqa: BLE001 - retain every failed assignment.
                row["error_class"] = type(error).__name__
                if isinstance(error, urllib.error.HTTPError):
                    row["http_status"] = error.code
                print("failure", n, type(error).__name__, file=sys.stderr)
            finally:
                out.write_text(json.dumps(result, indent=2) + "\n")
                print(n, json.dumps(row), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--relay")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--gpu", default="gpu-server")
    a = parser.parse_args()
    if a.relay:
        raise SystemExit(relay(a.relay))
    main(a.out, a.gpu)
