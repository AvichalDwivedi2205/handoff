"""Destination application shared by the Handoff worker and scoped SSH adapter."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

import ledger
import receiver
from inference import infer


def note(root, kind, **fields):
    with (root / "application.jsonl").open("a") as out:
        print(json.dumps(dict(event=kind, pid=os.getpid(), **fields)), file=out)


def perform(root, req):
    (root / "handler.pid").write_text(str(os.getpid()))
    lookup = req.get("lookup", False)
    note(root, "lookup" if lookup else "handle")
    if not lookup:
        args = {k: req[k] for k in ("project", "revision", "test")}
        with sqlite3.connect(root / "review.db") as db:
            row = db.execute(
                "SELECT id FROM operations WHERE project=? AND revision=? AND test=?",
                (args["project"], args["revision"], args["test"]),
            ).fetchone()
        if not row:
            raise ValueError("unknown assignment")
        if not ledger.state(root, {"id": row[0]})["response"]:
            chosen = infer("receive", json.dumps(args))
            note(root, "receiver_selection", matches=chosen == args)
            if chosen != args:
                raise ValueError("receiver selected different checkout")
    result = ledger.perform(root, req)
    note(root, "result_ready")
    return result


def worker(root):
    co = (root / "binary").read_text()
    claimed = root / "claim"
    with subprocess.Popen(
        [
            co,
            "--home",
            str(root / "profile"),
            "worker",
            "--peer",
            "peer",
            "--name",
            "revision-review",
            "--lease-seconds",
            "120",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:

        def call(name, args):
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    }
                ),
                file=child.stdin,
                flush=True,
            )
            reply = json.loads(child.stdout.readline())["result"]
            if reply.get("isError"):
                raise RuntimeError("worker rejected call")
            return json.loads(reply["content"][0]["text"])

        while True:
            if not claimed.exists():
                tmp = claimed.with_suffix(".tmp")
                tmp.write_text(str(uuid.uuid4()))
                tmp.replace(claimed)
            claim = claimed.read_text()
            item = call("handoff_claim", {"claim_id": claim, "wait_seconds": 1})
            if item["state"] == "held":
                note(root, "held", claim=claim, request=item["request_id"])
                verb, project, revision, test = item["message"]["goal"].split()
                if verb != "test":
                    raise ValueError("unexpected worker action")
                answer = perform(
                    root, dict(project=project, revision=revision, test=test)
                )
                call(
                    "handoff_complete",
                    {"claim_id": claim, "answer": json.dumps(answer)},
                )
            else:
                (root / "review-ready").touch()
            claimed.unlink()


def main(root, action):
    if action == "init":
        return ledger.init(root)
    if action == "worker":
        return worker(root)
    req = json.load(sys.stdin)
    if action == "fixture":
        receiver.init(root)
        return receiver.setup(root, req)
    if action == "register":
        base = Path(req["base"])
        case = req["fixture"]
        name, rev = case["project"], case["revision"]
        shutil.copytree(base / "repos" / name, root / "repos" / name)
        assert receiver.git(root / "repos" / name, "rev-parse", "HEAD") == rev
        with sqlite3.connect(root / "review.db") as db:
            db.execute("INSERT INTO projects VALUES (?)", (name,))
            db.execute(
                "INSERT INTO operations VALUES (?,?,?,?,?,NULL)",
                (req["id"], name, rev, "subtotal", True),
            )
        return case
    if action == "await":
        end = time.monotonic() + 65
        while time.monotonic() < end:
            state = ledger.state(root, req)
            if state["response"]:
                return state
            time.sleep(0.05)
        return None
    if action == "release":
        (root / (str(uuid.UUID(req["id"])) + ".released")).touch(exist_ok=False)
        return
    return {"state": ledger.state, "audit": receiver.audit, "perform": perform}[action](
        root, req
    )


if __name__ == "__main__":
    value = main(Path(sys.argv[1]), sys.argv[2])
    if value is not None:
        print(json.dumps(value), flush=True)
