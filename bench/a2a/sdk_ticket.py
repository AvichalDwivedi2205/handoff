"""Linux-side test supervisor for the official A2A SDK's database-backed task server."""

import hashlib
import json
import os
import secrets
import signal
import sqlite3
import subprocess as sp
import sys
import tempfile
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit


def emit(obj):
    print(json.dumps(obj), flush=True)


def worker(app, reader_fd, writer_fd, initial):
    job = json.load(sys.stdin)
    with os.fdopen(int(reader_fd)) as reader, os.fdopen(int(writer_fd), "w") as writer:

        def call(name, args):
            writer.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    }
                )
                + "\n"
            )
            writer.flush()
            result = json.loads(reader.readline())["result"]
            if result.get("isError"):
                raise RuntimeError("worker call failed")
            return json.loads(result["content"][0]["text"])

        claim = str(uuid.uuid4())
        item = call("handoff_claim", {"claim_id": claim, "wait_seconds": 30})
        if item.get("state") != "held" or item["message"]["goal"] != job["goal"]:
            raise RuntimeError("worker did not receive the assigned task")
        task_id = item["request_id"]
        with closing(sqlite3.connect(app)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO tickets VALUES(?,?,?) ON CONFLICT(task_id) DO NOTHING",
                (task_id, job["goal"], secrets.token_hex(16)),
            )
            answer = db.execute(
                "SELECT id FROM tickets WHERE task_id=? AND goal=?",
                (task_id, job["goal"]),
            ).fetchone()[0]
            db.commit()
        if initial:
            os.kill(os.getpid(), signal.SIGKILL)
        if (
            call("handoff_complete", {"claim_id": claim, "answer": answer})["state"]
            != "completed"
        ):
            raise RuntimeError("SDK lease completion failed")


def main(sdk):
    config = json.loads(sys.stdin.readline())
    env = dict(
        os.environ, HANDOFF_A2A_TOKEN=config["token"], BENCH_WORKER_LEASE_MS="1000"
    )
    with tempfile.TemporaryDirectory(prefix="sdk-ticket-") as tmp:
        root = Path(tmp)
        app, tasks = root / "app.db", root / "tasks.db"
        with closing(sqlite3.connect(app)) as db:
            db.execute(
                "CREATE TABLE tickets(task_id TEXT UNIQUE NOT NULL, goal TEXT NOT NULL, id TEXT NOT NULL)"
            )
        sp.run(
            [
                sdk / "node_modules/.bin/a2a-db",
                "upgrade",
                "--store",
                "tasks",
                "--url",
                "sqlite:" + str(tasks),
            ],
            check=True,
            stdout=sp.DEVNULL,
        )
        with sp.Popen(
            ["node", sdk / "sdk.mjs", tasks, "leased"],
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            env=env,
        ) as server:
            try:
                u = urlsplit(server.stdout.readline().decode().strip())
                if u.hostname != "127.0.0.1" or not u.port:
                    raise RuntimeError("SDK did not bind a loopback endpoint")
                emit(
                    {
                        "port": u.port,
                        "sdk": json.loads(
                            (sdk / "node_modules/@a2a-js/sdk/package.json").read_text()
                        )["version"],
                        "node": sp.check_output(
                            ["node", "--version"], text=True
                        ).strip(),
                        "lock_sha256": hashlib.sha256(
                            (sdk / "package-lock.json").read_bytes()
                        ).hexdigest(),
                    }
                )
                for line in sys.stdin:
                    job = json.loads(line)
                    fds = (server.stdout.fileno(), server.stdin.fileno())
                    counts = []
                    for initial in (True, False):
                        result = sp.run(
                            [
                                sys.executable,
                                __file__,
                                "worker",
                                app,
                                *map(str, fds),
                                str(int(initial)),
                            ],
                            pass_fds=fds,
                            check=False,
                            input=json.dumps(job),
                            text=True,
                            timeout=40,
                        )
                        expected = -signal.SIGKILL if initial else 0
                        if result.returncode != expected:
                            raise RuntimeError(
                                f"unexpected worker exit {result.returncode}"
                            )
                        with closing(
                            sqlite3.connect(app.as_uri() + "?mode=ro", uri=True)
                        ) as audit:
                            rows = audit.execute(
                                "SELECT task_id,id FROM tickets WHERE goal=? ORDER BY rowid",
                                (job["goal"],),
                            ).fetchall()
                        counts.append(rows)
                    emit(
                        {
                            "first": counts[0],
                            "final": counts[1],
                            "exit": -signal.SIGKILL,
                        }
                    )
            finally:
                server.terminate()


if __name__ == "__main__":
    if sys.argv[1] == "worker":
        worker(*sys.argv[2:5], sys.argv[5] == "1")
    else:
        main(Path(sys.argv[1]))
