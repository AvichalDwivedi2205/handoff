"""Linux scoped checkout application with a durable, idempotent result for each operation."""

import fcntl
import json
import sqlite3
import sys
import time
import uuid
from pathlib import Path

import receiver

run_test_once = receiver.execute


def init(root):
    receiver.init(root)
    with sqlite3.connect(root / "review.db") as db:
        db.executescript("""
            CREATE TABLE operations (
                id TEXT PRIMARY KEY, project TEXT UNIQUE NOT NULL, revision TEXT NOT NULL,
                test TEXT NOT NULL, fault INTEGER NOT NULL, committed_utc TEXT
            );
            CREATE UNIQUE INDEX one_project_receipt ON receipts(project);
            CREATE TRIGGER bind_receipt AFTER INSERT ON receipts BEGIN
              UPDATE operations SET committed_utc = STRFTIME('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE project=NEW.project AND revision=NEW.requested AND test=NEW.test_name;
              SELECT CASE WHEN changes() != 1 THEN RAISE(ABORT,'scope mismatch') END;
            END;
        """)


def register(root, req):
    op = str(uuid.UUID(req["id"]))
    expected = receiver.setup(root, req)
    with sqlite3.connect(root / "review.db") as db:
        db.execute(
            "INSERT INTO operations VALUES (?,?,?,?,?,NULL)",
            (op, expected["project"], expected["revision"], "subtotal", req["fault"]),
        )
    return expected


def state(root, req):
    with sqlite3.connect(root / "review.db") as db:
        db.row_factory = sqlite3.Row
        op = db.execute("SELECT * FROM operations WHERE id=?", (req["id"],)).fetchone()
        if op is None:
            raise ValueError("unknown operation")
        report = db.execute(
            "SELECT * FROM receipts WHERE project=? AND requested=? AND test_name=?",
            (op["project"], op["revision"], op["test"]),
        ).fetchone()
        response = None
        if report:
            response = dict(
                test=report["test_name"],
                verdict=report["verdict"],
                actual_commit=report["actual"],
                exit_code=report["exit_code"],
                verification_code=report["code"],
            )
        starts, exits = [
            db.execute(
                f"SELECT count(*) FROM {table} WHERE project=?", (op["project"],)
            ).fetchone()[0]
            for table in ("starts", "exits")
        ]
    return dict(
        committed_utc=op["committed_utc"],
        response=response,
        starts=starts,
        exits=exits,
        released=(root / (op["id"] + ".released")).exists(),
    )


def perform(root, req):
    with sqlite3.connect(root / "review.db") as db:
        row = db.execute(
            "SELECT id,fault FROM operations WHERE project=? AND revision=? AND test=?",
            (req["project"], req["revision"], req["test"]),
        ).fetchone()
    if not row or ("id" in req and req["id"] != row[0]):
        raise ValueError("unregistered operation binding")
    op, fault = row
    with (root / (op + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = state(root, {"id": op})["response"]
        if result is None:
            if req.get("lookup", False):
                return {"pending": True}
            result = run_test_once(root, req)
    if fault:
        until = time.monotonic() + 100
        while not (root / (op + ".released")).exists():
            if time.monotonic() >= until:
                raise TimeoutError("result gate closed")
            time.sleep(0.02)
    return result


if __name__ == "__main__":
    root = Path(sys.argv[1])
    action = sys.argv[2]
    if action == "worker":
        # The original parser and worker loop are unchanged. Both routes call perform.
        receiver.execute = perform
        receiver.worker(root)
    elif action == "init":
        init(root)
    else:
        request = json.load(sys.stdin)
        if action == "release":
            key = str(uuid.UUID(request["id"]))
            (root / (key + ".released")).touch(exist_ok=False)
        elif action == "await":
            until = time.monotonic() + 93
            while time.monotonic() < until:
                result = state(root, request)
                if result["response"]:
                    print(json.dumps(result), flush=True)
                    break
                time.sleep(0.04)
        else:
            fn = {
                "perform": perform,
                "state": state,
                "register": register,
                "audit": receiver.audit,
            }[action]
            try:
                print(json.dumps(fn(root, request)), flush=True)
            except ValueError:
                print(json.dumps({"error": "operation binding mismatch"}), flush=True)
