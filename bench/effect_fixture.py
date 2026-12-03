"""Device-local deterministic ticket worker and independent crash-test observers."""

import json
import os
import secrets
import signal
import sqlite3
import subprocess as sp
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path

from sqlite_effect import apply_sqlite_once


def cli(root, *args):
    binary = (root / "binary").read_text()
    return json.loads(
        sp.check_output(
            [binary, "--home", root / "profile", *args], text=True, timeout=15
        )
    )


def terminate():
    os.kill(os.getpid(), signal.SIGKILL)


def work(root, job, first):
    rid, arm, fault = job["id"], job["arm"], job["fault"] if first else "healthy"
    worker = ["worker", "--peer", "peer", "--name", "first", "--lease-seconds", "1"]
    cid = str(uuid.uuid5(uuid.UUID(rid), "first"))
    if not first:
        status = cli(root, *worker, "claim-status", cid)
        if status["state"] == "completed":
            return
        # Use the receiver's own clock. Give an unexpired claim its full lease.
        if status["state"] == "held":
            time.sleep(max(0, (status["expires_at_ms"] + 2) / 1000 - time.time()))
        worker = [
            "worker",
            "--peer",
            "peer",
            "--name",
            "replacement",
            "--lease-seconds",
            "10",
        ]
        cid = str(uuid.uuid5(uuid.UUID(rid), "replacement"))
    assign = cli(root, *worker, "open", rid, "--claim-id", cid)
    if assign.get("state") != "held" or assign["message"]["goal"] != job["goal"]:
        raise RuntimeError("worker did not open its assigned request")

    def insert(db, message):
        goal = message["goal"]
        ticket = secrets.token_hex(16)
        if arm == "native":
            key = assign["peer"] + "/" + rid
            db.execute(
                "INSERT INTO tickets VALUES(?,?,?) ON CONFLICT(native_key) DO NOTHING",
                (goal, ticket, key),
            )
            ticket = db.execute(
                "SELECT ticket FROM tickets WHERE native_key=? AND goal=?", (key, goal)
            ).fetchone()[0]
        else:
            db.execute("INSERT INTO tickets VALUES(?,?,NULL)", (goal, ticket))
        if fault == "before_commit":
            terminate()
        return ticket

    if arm == "adapter":
        answer = apply_sqlite_once(root / "app.db", assign, "create-ticket", insert)
    else:
        with closing(sqlite3.connect(root / "app.db")) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            answer = insert(db, assign["message"])
            db.commit()
    if fault == "after_commit":
        terminate()
    receipt = cli(root, *worker, "complete", cid, answer)
    if receipt["state"] != "completed":
        raise RuntimeError("reply did not commit")
    if fault == "after_completion":
        terminate()


def run(root, action, jobs):
    if action == "init":
        with closing(sqlite3.connect(root / "app.db")) as db:
            db.execute(
                "CREATE TABLE tickets(goal TEXT NOT NULL, ticket TEXT NOT NULL, native_key TEXT UNIQUE)"
            )
        origin = jobs if isinstance(jobs, dict) else {}
        return cli(
            root,
            "init",
            "--host",
            origin.get("host", "manual"),
            "--thread",
            origin.get("thread", "synthetic"),
            "--project",
            origin.get("project", str(root)),
        )["public_key"]
    if action in ("await_request", "await_goal"):
        deadline = time.monotonic() + 30
        profile = (root / "profile/state.db").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(profile, uri=True)) as db:
            while time.monotonic() < deadline:
                if action == "await_request":
                    match = db.execute(
                        "SELECT id FROM incoming WHERE id=?", (jobs["id"],)
                    )
                else:
                    match = db.execute(
                        "SELECT id FROM incoming WHERE json_extract(body,'$.goal')=?",
                        (jobs["goal"],),
                    )
                ids = match.fetchall()
                if len(ids) == 1:
                    return ids[0][0]
                if len(ids) > 1:
                    raise RuntimeError("multiple requests matched one assignment")
                time.sleep(0.05)
        raise TimeoutError("request did not arrive")
    if action == "send":
        for j in jobs:
            r = cli(root, "ask", "peer", j["goal"], "--id", j["id"])
            if cli(root, "status", r["id"])["custody"] != "received":
                raise RuntimeError("missing request receipt")
        return
    if action == "worker":
        work(root, jobs["job"], jobs["first"])
        return
    if action in ("initial", "restart"):
        results = []
        first = action == "initial"
        for j in jobs:
            if not first and j["fault"] == "healthy":
                continue
            proc = sp.run(
                [sys.executable, __file__, str(root), "worker"],
                check=False,
                input=json.dumps({"job": j, "first": first}),
                text=True,
                stdout=sp.DEVNULL,
                timeout=18,
            )
            expected = -signal.SIGKILL if first and j["fault"] != "healthy" else 0
            if proc.returncode != expected:
                raise RuntimeError(
                    f"unexpected worker exit {proc.returncode}, expected {expected}"
                )
            results.append(proc.returncode)
        return results
    if action == "audit":
        with closing(
            sqlite3.connect((root / "app.db").as_uri() + "?mode=ro", uri=True)
        ) as db:
            return [
                [
                    r[0]
                    for r in db.execute(
                        "SELECT ticket FROM tickets WHERE goal=? ORDER BY rowid",
                        (j["goal"],),
                    )
                ]
                for j in jobs
            ]
    if action == "answers":
        return [
            (
                cli(root, "status", j["id"], "--wait-seconds", "8")[
                    "result_at_origin_connector"
                ]
                or {}
            )
            for j in jobs
        ]
    raise ValueError("unknown fixture action")


if __name__ == "__main__":
    print(json.dumps(run(Path(sys.argv[1]), sys.argv[2], json.load(sys.stdin))))
