"""Bound synthetic lookup used by the two-device smoke test. Run via device_pilot.py."""

import hashlib
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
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
    if not line:
        raise EOFError("peer closed the stream")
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

    def mailbox(self, kind, value=None):
        name = self.rid + "." + kind
        if self.config["host"] == "claude":
            cmd = ["node", str(self.root / "device_sftp.mjs"), str(self.root), name]
            if value is not None:
                cmd.append(json.dumps(value))
            result = json.loads(
                subprocess.check_output(
                    cmd,
                    text=True,
                    timeout=50,
                    env=dict(
                        os.environ,
                        PATH=str(self.root / "bin") + os.pathsep + os.environ["PATH"],
                    ),
                )
            )
            if self.config.get("disconnect_seconds"):
                self.count_retry(result["attempts"] - 1)
            return result["value"]
        path = self.root / name
        if value is not None:
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(value))
            temporary.replace(path)
            return None
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            try:
                return json.loads(path.read_text())
            except FileNotFoundError:
                time.sleep(0.1)
        raise TimeoutError("mailbox item did not arrive")

    def count_retry(self, number=1):
        with (self.root / (self.rid + ".retries")).open("a") as log:
            log.write(str(number) + "\n")

    def setup_counts(self):
        with sqlite3.connect(self.root / "profile/state.db") as db:
            db.executescript("""
                CREATE TABLE bench_retry(id TEXT PRIMARY KEY, n INTEGER);
                CREATE TRIGGER bench_count AFTER UPDATE OF next_attempt ON outgoing
                WHEN NEW.state='queued' AND NEW.next_attempt>0 BEGIN
                    INSERT INTO bench_retry VALUES(NEW.id,1)
                    ON CONFLICT(id) DO UPDATE SET n=n+1;
                END;
            """)

    def counts(self):
        if self.arm == "handoff":
            with sqlite3.connect(self.root / "profile/state.db") as db:
                count = db.execute(
                    """
                    SELECT coalesce(sum(n),0) FROM bench_retry JOIN outgoing USING(id)
                    WHERE id=? OR json_extract(body,'$.request')=?
                """,
                    (self.rid, self.rid),
                ).fetchone()[0]
        else:
            log = self.root / (self.rid + ".retries")
            count = sum(map(int, log.read_text().splitlines())) if log.exists() else 0
        emit(count)

    def lookup(self, key):
        if self.arm == "handoff":
            status = self.cli(
                "ask", "peer", key, "--id", self.rid, "--wait-seconds", "45"
            )["status"]
            reply = status["result_at_origin_connector"]
            if status["wait_outcome"] != "reply" or reply["request"] != self.rid:
                raise RuntimeError("uncorrelated reply")
            answer = reply["answer"]
        elif self.arm == "bridge-sftp":
            self.mailbox("request", key)
            answer = self.mailbox("reply")
        else:
            answer = self.direct_lookup(key)
        with (self.root / (self.rid + ".calls")).open("a") as log:
            log.write(json.dumps([key, digest(answer)]) + "\n")
        return answer

    def direct_lookup(self, key):
        deadline = time.monotonic() + 45
        while True:
            try:
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.settimeout(max(0.01, deadline - time.monotonic()))
                    conn.connect(str(self.root / "to-control.sock"))
                    conn.sendall(
                        (json.dumps({"id": self.rid, "key": key}) + "\n").encode()
                    )
                    reply = read_line(conn)
                    if reply["id"] != self.rid:
                        raise RuntimeError("uncorrelated control reply")
                    if self.config.get("disconnect_seconds"):
                        conn.sendall((self.rid + "\n").encode())
                    return reply["answer"]
            except (OSError, EOFError):
                if (
                    not self.config.get("disconnect_seconds")
                    or time.monotonic() >= deadline
                ):
                    raise
                self.count_retry()
                time.sleep(0.1)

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

        executions = 0

        def answer(request_key):
            nonlocal executions
            if request_key != key:
                raise ValueError("wrong lookup key")
            if self.config.get("disconnect_seconds"):
                emit({"accepted": self.rid})
                if sys.stdin.readline().strip() != "continue":
                    raise RuntimeError("missing controller release")
            executions += 1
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
        elif self.arm == "bridge-sftp":
            ready()
            reply = answer(self.mailbox("request"))
            self.mailbox("reply", reply)
        else:
            path = self.root / "control.sock"
            path.unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                server.settimeout(45)
                server.listen(1)
                ready()
                reply = None
                deadline = time.monotonic() + 60
                while True:
                    server.settimeout(max(0.01, deadline - time.monotonic()))
                    conn, _ = server.accept()
                    with conn:
                        conn.settimeout(max(0.01, deadline - time.monotonic()))
                        try:
                            msg = read_line(conn)
                            if msg != {"id": self.rid, "key": key}:
                                raise RuntimeError("wrong control request")
                            if reply is None:
                                reply = answer(key)
                            conn.sendall(
                                (
                                    json.dumps({"id": self.rid, "answer": reply}) + "\n"
                                ).encode()
                            )
                            if self.config.get("disconnect_seconds"):
                                with conn.makefile("rb") as ack:
                                    if ack.readline(128).decode().strip() != self.rid:
                                        raise EOFError("missing final receipt")
                            break
                        except (EOFError, ConnectionError):
                            if (
                                not self.config.get("disconnect_seconds")
                                or time.monotonic() >= deadline
                            ):
                                raise
        receipt = {
            "receiver_exact": digest(reply) == expected,
            "receiver_model_calls": executions,
        }
        if self.arm == "handoff" and self.config.get("disconnect_seconds"):
            rows = self.cli("inbox", "--id", self.rid)
            receipt["receiver_rows"] = len(rows)
        emit(receipt)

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
    {
        "receive": peer.receive,
        "send": peer.send,
        "mcp": peer.mcp,
        "setup-counts": peer.setup_counts,
        "counts": peer.counts,
    }[op](*params)
