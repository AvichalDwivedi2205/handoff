"""Restart the independent server and inspect its application database on Linux."""

import hashlib
import json
import os
import sqlite3
import subprocess as sp
import sys
import tempfile
from contextlib import closing
from pathlib import Path


def emit(value):
    print(json.dumps(value), flush=True)


def main(sdk):
    config = json.loads(sys.stdin.readline())
    secret = config["token"]
    flags = (
        ["--application-binding"] if config.get("application_binding") is True else []
    )
    if "sources" in config:
        for name in (
            "clarification_agent.mjs",
            "clarification_host.py",
            "sdk_question_guard.mjs",
            "package-lock.json",
        ):
            if (
                hashlib.sha256((sdk / name).read_bytes()).hexdigest()
                != config["sources"][name]
            ):
                raise ValueError("different remote fixture: " + name)
    with tempfile.TemporaryDirectory(prefix="clarify-") as tmp:
        root = Path(tmp)
        sp.run(
            [
                sdk / "node_modules/.bin/a2a-db",
                "upgrade",
                "--store",
                "tasks",
                "--url",
                "sqlite:" + str(root / "tasks.db"),
            ],
            check=True,
            stdout=sp.DEVNULL,
        )

        def start(port):
            proc = sp.Popen(
                ["node", sdk / "clarification_agent.mjs", root, str(port), *flags],
                stdout=sp.PIPE,
                env=dict(os.environ, HANDOFF_A2A_TOKEN=secret),
                text=True,
            )
            try:
                return proc, int(proc.stdout.readline().strip())
            except BaseException:
                proc.terminate()
                proc.wait()
                raise

        proc, port = start(0)
        try:
            emit(
                {
                    "port": port,
                    "sdk": json.loads(
                        (sdk / "node_modules/@a2a-js/sdk/package.json").read_text()
                    )["version"],
                }
            )
            for line in sys.stdin:
                q = json.loads(line)
                if q["op"] == "restart":
                    old = proc.pid
                    proc.terminate()
                    proc.wait(5)
                    proc, bound = start(port)
                    emit({"restarted": proc.pid != old and bound == port})
                elif q["op"] == "audit":
                    with closing(
                        sqlite3.connect(
                            (root / "application.db").as_uri() + "?mode=ro", uri=True
                        )
                    ) as db:
                        db.row_factory = sqlite3.Row
                        rows = db.execute(
                            """SELECT r.*, (SELECT count(*) FROM selections s WHERE s.task=r.task) AS effects,
                                        (SELECT value FROM selections s WHERE s.task=r.task) AS committed
                                        FROM records r WHERE r.tag=?""",
                            (q["tag"],),
                        ).fetchall()
                        emit([dict(r) for r in rows])
                else:
                    raise ValueError("unknown observer operation")
        finally:
            proc.terminate()
            proc.wait(5)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
