"""Bound synthetic lookup used by the two-device smoke test. Run via device_pilot.py."""

import hashlib
import json
import secrets
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

QWEN = "qwen2.5:14b-instruct"
CLAUDE = "claude-haiku-5-5"
TOOL = {
    "name": "lookup",
    "description": "Look up one key on the paired device.",
    "inputSchema": {
        "type": "object",
        "required": ["key"],
        "properties": {"key": {"type": "string"}},
    },
}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def emit(value):
    print(json.dumps(value), flush=True)


def read_line(conn):
    with conn.makefile("rb") as reader:
        line = reader.readline(16384)
    return json.loads(line)


class Peer:
    def __init__(self, root, arm, rid):
        self.root = Path(root)
        self.arm = arm
        self.rid = rid
        self.config = json.loads((self.root / "config.json").read_text())

    def cli(self, *args):
        return json.loads(
            subprocess.check_output(
                [self.config["bin"], "--home", self.root / "profile", *args],
                text=True,
                timeout=55,
            )
        )

    def lookup(self, key):
        if self.arm == "handoff":
            status = self.cli(
                "ask", "peer", key, "--id", self.rid, "--wait-seconds", "45"
            )["status"]
            reply = status["result_at_origin_connector"]
            if status["wait_outcome"] != "reply" or reply["request"] != self.rid:
                raise RuntimeError("uncorrelated reply")
            answer = reply["answer"]
        else:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(45)
                conn.connect(str(self.root / "to-control.sock"))
                conn.sendall((json.dumps({"id": self.rid, "key": key}) + "\n").encode())
                reply = read_line(conn)
            if reply["id"] != self.rid:
                raise RuntimeError("uncorrelated control reply")
            answer = reply["answer"]
        with (self.root / (self.rid + ".calls")).open("a") as log:
            log.write(json.dumps([key, digest(answer)]) + "\n")
        return answer

    def mcp(self, expected_key):
        for line in sys.stdin:
            req = json.loads(line)
            if "id" not in req:
                continue
            method = req["method"]
            if method == "initialize":
                result = {
                    "protocolVersion": req["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "device-lookup", "version": "1"},
                }
            elif method == "tools/list":
                result = {"tools": [TOOL]}
            elif method == "tools/call":
                p = req["params"]
                if p["name"] != "lookup" or p["arguments"] != {"key": expected_key}:
                    raise ValueError("unexpected tool arguments")
                result = {
                    "content": [{"type": "text", "text": self.lookup(expected_key)}]
                }
            elif method == "ping":
                result = {}
            else:
                emit(
                    {
                        "jsonrpc": "2.0",
                        "id": req["id"],
                        "error": {"code": -32601, "message": "Unknown method"},
                    }
                )
                continue
            emit({"jsonrpc": "2.0", "id": req["id"], "result": result})

    def model(self, prompt, key=None):
        if self.config["host"] == "claude":
            args = [
                "claude",
                "-p",
                "--no-session-persistence",
                "--model",
                CLAUDE,
                "--strict-mcp-config",
                "--tools",
                "",
                "--permission-mode",
                "dontAsk",
                "--output-format",
                "json",
            ]
            if key:
                command = {
                    "command": sys.executable,
                    "args": [
                        str(Path(__file__).resolve()),
                        "mcp",
                        str(self.root),
                        self.arm,
                        self.rid,
                        key,
                    ],
                }
                args += [
                    "--mcp-config",
                    json.dumps({"mcpServers": {"peer": command}}),
                    "--allowedTools",
                    "mcp__peer__lookup",
                ]
            # Passing the prompt on stdin avoids variadic CLI flag parsing.
            proc = subprocess.run(
                args,
                input=prompt,
                text=True,
                cwd=self.root,
                capture_output=True,
                check=True,
                timeout=95,
            )
            result = json.loads(proc.stdout)
            if result["is_error"]:
                raise RuntimeError("Claude turn failed")
            return result["result"].strip()

        messages = [{"role": "user", "content": prompt}]

        def chat(tools=None):
            body = {
                "model": QWEN,
                "messages": messages,
                "stream": False,
                "keep_alive": "2m",
                "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 128},
            }
            if tools:
                body["tools"] = tools
            req = urllib.request.Request(
                "http://127.0.0.1:11434/api/chat",
                json.dumps(body).encode(),
                {"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=60) as res:
                return json.load(res)["message"]

        if key:
            choice = chat(
                [
                    {
                        "type": "function",
                        "function": {
                            "name": "lookup",
                            "description": TOOL["description"],
                            "parameters": TOOL["inputSchema"],
                        },
                    }
                ]
            )
            calls = [t["function"] for t in choice.get("tool_calls", [])]
            if (
                len(calls) != 1
                or calls[0]["name"] != "lookup"
                or calls[0]["arguments"] != {"key": key}
            ):
                raise RuntimeError("expected exactly one lookup for the assigned key")
            messages.extend(
                [
                    choice,
                    {
                        "role": "tool",
                        "tool_name": "lookup",
                        "content": self.lookup(key),
                    },
                ]
            )
        return chat()["content"].strip()

    def receive(self):
        table = {secrets.token_hex(5): secrets.token_hex(8) for _ in range(4)}
        key = secrets.choice(list(table))
        expected = digest(table[key])
        worker = ["worker", "--peer", "peer", "--name", "device-pilot"]

        def ready():
            emit({"key": key, "expected": expected})

        def answer(request_key):
            if request_key != key:
                raise ValueError("wrong lookup key")
            return self.model(
                "Reply only with the exact value for key "
                + key
                + " from this table: "
                + json.dumps(table)
            )

        if self.arm == "handoff":
            ready()
            notice = self.cli(
                *worker,
                "next-notice",
                "--host",
                self.config["host"],
                "--wait-seconds",
                "45",
            )
            if notice.get("request_id") != self.rid:
                raise RuntimeError("no assigned notice")
            msg = self.cli(*worker, "open", self.rid, "--claim-id", self.rid)
            reply = answer(msg["message"]["goal"])
            completed = self.cli(*worker, "complete", self.rid, reply)
            if completed["state"] != "completed":
                raise RuntimeError("receiver did not commit")
        else:
            path = self.root / "control.sock"
            path.unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                server.settimeout(45)
                server.listen(1)
                ready()
                conn, _ = server.accept()
                with conn:
                    conn.settimeout(45)
                    msg = read_line(conn)
                    if msg["id"] != self.rid:
                        raise RuntimeError("wrong control request")
                    reply = answer(msg["key"])
                    conn.sendall(
                        (json.dumps({"id": self.rid, "answer": reply}) + "\n").encode()
                    )
        emit({"receiver_exact": digest(reply) == expected})

    def send(self, key):
        result = self.model(
            "Use the lookup tool exactly once for key "
            + key
            + ". Reply only with the exact value returned by the tool.",
            key,
        )
        log = self.root / (self.rid + ".calls")
        calls = (
            [json.loads(line) for line in log.read_text().splitlines()]
            if log.exists()
            else []
        )
        emit(
            {
                "final_digest": digest(result),
                "tool_digests": [value for called, value in calls if called == key],
                "calls": len(calls),
            }
        )


if __name__ == "__main__":
    op, root, arm, rid, *params = sys.argv[1:]
    peer = Peer(root, arm, rid)
    {"receive": peer.receive, "send": peer.send, "mcp": peer.mcp}[op](*params)
