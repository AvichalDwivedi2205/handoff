"""Independent SQLite application using Handoff's scoped worker tools on Linux."""

import json
import re
import secrets
import sqlite3
import subprocess as sp
import sys
import urllib.request
import uuid
from contextlib import closing
from pathlib import Path


def answer(db, item):
    text = item["message"]["goal"]
    rid = item["request_id"]
    link = item["message"].get("continuation")
    if not link:
        tag = re.fullmatch(r"record-([0-9a-f]{16})", text)
        if not tag:
            return {"answer": "Unknown initial request."}
        db.execute(
            "INSERT OR IGNORE INTO records(task,tag,amber,teal) VALUES(?,?,?,?)",
            (rid, tag[1], secrets.token_hex(12), secrets.token_hex(12)),
        )
        db.commit()
        return {
            "state": "input_required",
            "answer": f"Choose amber or teal for {tag[1]}.",
        }
    root = link["task"]
    saved = db.execute("SELECT * FROM records WHERE task=?", (root,)).fetchone()
    if saved is None:
        raise RuntimeError("follow-up has no corresponding application record")
    if saved["declined"] or text == "decline":
        db.execute("UPDATE records SET declined=1 WHERE task=?", (root,))
        db.commit()
        return {"state": "canceled", "answer": "Canceled without selecting a record."}
    if text not in ("amber", "teal"):
        return {
            "state": "input_required",
            "answer": f"Choose amber or teal for {saved['tag']}.",
        }
    if saved["answer"]:
        return {"answer": saved["answer"]}
    db.execute("UPDATE records SET model_calls=model_calls+1 WHERE task=?", (root,))
    db.commit()
    prompt = f"amber = {saved['amber']}\nteal = {saved['teal']}\nReturn only the exact value of {text}."
    request = urllib.request.Request(
        "http://127.0.0.1:11434/api/chat",
        data=json.dumps(
            {
                "model": "qwen2.5:14b-instruct",
                "stream": False,
                "options": {"temperature": 0, "num_predict": 80},
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        result = json.load(response)["message"]["content"].strip()
    if result != saved[text]:
        return {"answer": "Lookup did not match the selected record."}
    db.execute("INSERT INTO selections VALUES(?,?)", (root, result))
    db.execute(
        "UPDATE records SET selected=?,answer=? WHERE task=?", (text, result, root)
    )
    db.commit()
    return {"answer": result}


def main(root, mode):
    app = root / "records.db"
    if mode == "audit":
        with closing(sqlite3.connect(app.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT r.*, (SELECT count(*) FROM selections s WHERE s.task=r.task) AS effects,
                (SELECT value FROM selections s WHERE s.task=r.task) AS committed FROM records r WHERE tag=?""",
                (json.load(sys.stdin)["tag"],),
            ).fetchall()
            print(json.dumps([dict(r) for r in rows]))
        return
    with closing(sqlite3.connect(app)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""CREATE TABLE IF NOT EXISTS records(task TEXT PRIMARY KEY,tag TEXT NOT NULL,amber TEXT NOT NULL,
             teal TEXT NOT NULL,selected TEXT,answer TEXT,declined INTEGER NOT NULL DEFAULT 0,model_calls INTEGER NOT NULL DEFAULT 0);
             CREATE TABLE IF NOT EXISTS selections(task TEXT PRIMARY KEY,value TEXT NOT NULL);""")
        with sp.Popen(
            [
                (root / "binary").read_text(),
                "--home",
                root / "profile",
                "worker",
                "--peer",
                "peer",
                "--name",
                "record-worker",
                "--lease-seconds",
                "60",
            ],
            text=True,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
        ) as worker:
            try:

                def call(name, args):
                    msg = {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    }
                    worker.stdin.write(json.dumps(msg) + "\n")
                    worker.stdin.flush()
                    result = json.loads(worker.stdout.readline())["result"]
                    if result.get("isError"):
                        raise RuntimeError(result["content"][0]["text"])
                    return json.loads(result["content"][0]["text"])

                while True:
                    claim = str(uuid.uuid4())
                    item = call("handoff_claim", {"claim_id": claim, "wait_seconds": 1})
                    if item["state"] == "held":
                        call(
                            "handoff_complete", {"claim_id": claim, **answer(db, item)}
                        )
            finally:
                worker.terminate()


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
