"""Linux-only study helper. The stock agents run in separate disposable homes."""

import datetime
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import subprocess as sp
import sys
import time
import urllib.request
import uuid
from pathlib import Path

MODEL = "qwen2.5:14b-instruct"
base = Path(sys.argv[1])
action = sys.argv[2]


def emit(obj):
    print(json.dumps(obj))


def env(work):
    home = work.parent / "home"
    home.mkdir(exist_ok=True)
    return {
        "HOME": str(home),
        "PATH": str(base / "bin") + ":/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_CONFIG": str(work / "opencode.json"),
        **{
            "XDG_" + k.upper() + "_HOME": str(home / k)
            for k in ("config", "state", "cache", "data")
        },
    }


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def event_times(work):
    selected = {}
    files = [
        (
            work / ".a2a/state/server.log",
            'msg="task received"',
            "serve_task_received_utc",
        ),
        (
            work.parent / "home/data/opencode/log/opencode.log",
            'message="llm runtime selected"',
            "first_model_runtime_selected_utc",
        ),
    ]
    for path, marker, field in files:
        if path.is_file():
            for line in path.read_text(errors="replace").splitlines():
                if marker in line:
                    stamp = line.split()[0].split("=", 1)[1].replace("Z", "+00:00")
                    observed = datetime.datetime.fromisoformat(stamp).astimezone(
                        datetime.timezone.utc  # noqa: UP017 - destination supports Python 3.10
                    )
                    selected[field] = observed.isoformat(timespec="milliseconds")
                    break
    return selected


def setup(work):
    work.mkdir(parents=True)
    (work / "pyproject.toml").write_bytes((base / "pyproject.toml").read_bytes())
    (work / "receipt.txt").write_text("receipt-" + secrets.token_hex(16) + "\n")
    (work / "AGENTS.md").write_text(
        f"This workspace is {work}. Use the read tool with an absolute path. For pyproject.toml use {work}/pyproject.toml. For receipt.txt use {work}/receipt.txt. Only read files in this workspace.\n"
    )
    (work / "opencode.json").write_text(
        json.dumps(
            {
                "enabled_providers": ["ollama"],
                "provider": {
                    "ollama": {
                        "npm": "@ai-sdk/openai-compatible",
                        "name": "Study Ollama",
                        "options": {"baseURL": "http://127.0.0.1:11434/v1"},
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
                "permission": {
                    "*": "deny",
                    "read": "allow",
                    "glob": "allow",
                    "grep": "allow",
                },
            }
        )
    )


def serve(work):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    args = [
        str(base / "bin/a2a-serve"),
        "start",
        "opencode",
        "--dir",
        str(work),
        "--name",
        "review",
        "--sandbox",
        "local",
        "--private",
        "none",
        "--public",
        "none",
        "--port",
        str(port),
        "--model",
        "ollama/" + MODEL,
        "--allow-tools",
        "read,search",
        "--deny-tools",
        "execute,edit,delete,move",
        "--env",
        "OPENCODE_DISABLE_AUTOUPDATE=1",
        "--env",
        "OPENCODE_DISABLE_MODELS_FETCH=1",
        "--env",
        "OPENCODE_CONFIG=" + str(work / "opencode.json"),
    ]
    with (work.parent / "serve.log").open("w") as log:
        proc = sp.Popen(
            args,
            cwd=work,
            env=env(work),
            stdin=sp.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    (work.parent / "pid").write_text(str(proc.pid))
    for _ in range(120):
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/.well-known/agent-card.json", timeout=2
            ).close()
            break
        except OSError:
            if proc.poll() is not None:
                raise RuntimeError("Serve exited before readiness")
            time.sleep(0.1)
    else:
        raise TimeoutError("Serve card")
    code = sp.check_output(
        [
            args[0],
            "pair",
            "invite",
            "reviewer",
            "--owner",
            "--dir",
            str(work),
            "-o",
            "json",
        ],
        cwd=work,
        env=env(work),
        text=True,
    )
    invite = json.loads(code)["code"]
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/pair",
        data=json.dumps({"code": invite, "kind": "person"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    token = json.load(urllib.request.urlopen(req, timeout=5))["token"]
    emit({"port": port, "token": token})


def worker(root):
    params = json.loads((root / "params").read_text())
    work = Path(params["workspace"])
    binary = (root / "binary").read_text()
    args = [
        binary,
        "--home",
        str(root / "profile"),
        "worker",
        "--peer",
        "peer",
        "--name",
        "review",
        "--lease-seconds",
        "300",
    ]
    with sp.Popen(args, stdin=sp.PIPE, stdout=sp.PIPE, text=True) as client:

        def call(name, arguments):
            msg = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
            client.stdin.write(json.dumps(msg) + "\n")
            client.stdin.flush()
            res = json.loads(client.stdout.readline())["result"]
            if res.get("isError"):
                raise ValueError("worker call")
            return json.loads(res["content"][0]["text"])

        try:
            while True:
                claim = str(uuid.uuid4())
                item = call("handoff_claim", {"claim_id": claim, "wait_seconds": 1})
                if item["state"] != "held":
                    (root / "review-ready").touch()
                    continue
                child = sp.run(
                    [
                        str(base / "bin/opencode"),
                        "run",
                        "--format",
                        "json",
                        "--model",
                        "ollama/" + MODEL,
                        item["message"]["goal"],
                    ],
                    cwd=work,
                    check=False,
                    env=env(work),
                    capture_output=True,
                    text=True,
                    timeout=145,
                )
                events = [
                    json.loads(line)
                    for line in child.stdout.splitlines()
                    if line.startswith("{")
                ]
                texts = [e["part"]["text"] for e in events if e.get("type") == "text"]
                tools = [
                    e["part"].get("tool") for e in events if e.get("type") == "tool_use"
                ]
                (work.parent / "witness.json").write_text(
                    json.dumps(
                        {
                            "exit_code": child.returncode,
                            "tools": tools,
                            "event_types": [e.get("type") for e in events],
                        }
                    )
                )
                call(
                    "handoff_complete",
                    {
                        "claim_id": claim,
                        "answer": "\n".join(texts) or "Worker returned no text.",
                    },
                )
        finally:
            client.terminate()


if action == "worker":
    worker(Path(sys.argv[3]))
elif action == "fingerprints":
    emit({name: sha(base / "bin" / name) for name in ("a2a-serve", "opencode")})
else:
    work = base / sys.argv[3] / "workspace"
    if action == "setup":
        setup(work)
    elif action == "serve":
        serve(work)
    elif action == "observe":
        tools = []
        db = work.parent / "home/data/opencode/opencode.db"
        if db.exists():
            with sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True) as c:
                for (raw,) in c.execute("select data from part order by rowid"):
                    part = json.loads(raw)
                    if part.get("type") != "tool":
                        continue
                    state = part.get("state", {})
                    path = Path(state.get("input", {}).get("filePath", ""))
                    tools.append(
                        {
                            "tool": part.get("tool"),
                            "status": state.get("status"),
                            "file": path.name
                            if path.parent == work
                            and path.name in ("receipt.txt", "pyproject.toml")
                            else "other",
                        }
                    )
        emit(
            {
                "receipt": (work / "receipt.txt").read_text().strip(),
                "pyproject_sha256": sha(work / "pyproject.toml"),
                "opencode_tool_records": tools,
                "linux_log_times": event_times(work),
            }
        )
    elif action == "stop":
        import signal

        p = work.parent / "pid"
        if p.exists():
            try:
                os.killpg(int(p.read_text()), signal.SIGTERM)
            except ProcessLookupError:
                pass
