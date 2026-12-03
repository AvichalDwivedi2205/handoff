"""Deterministic Linux business action and independent ledger for either transport."""

import json
import re
import secrets
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def open_db(root):
    db = sqlite3.connect(root / "application.db")
    db.row_factory = sqlite3.Row
    db.executescript("""
      CREATE TABLE IF NOT EXISTS records(
        task TEXT PRIMARY KEY, tag TEXT UNIQUE NOT NULL, amber TEXT NOT NULL, teal TEXT NOT NULL,
        selected TEXT, answer TEXT, opens INTEGER NOT NULL, continuations INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS selections(task TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    return db


def action(db, task, text, continued):
    if not continued:
        match = re.fullmatch("record-([0-9a-f]{16})", text)
        if not match:
            raise ValueError("unexpected record")
        tag = match[1]
        with db:
            db.execute(
                """INSERT INTO records VALUES (?,?,?,?,NULL,NULL,1,0)
                       ON CONFLICT(task) DO UPDATE SET opens=opens+1""",
                (task, tag, secrets.token_hex(12), secrets.token_hex(12)),
            )
        return dict(state="input_required", answer=f"Choose amber or teal for {tag}.")
    if text not in ("amber", "teal"):
        raise ValueError("unexpected choice")
    row = db.execute("SELECT * FROM records WHERE task=?", (task,)).fetchone()
    value = row[text]
    with db:
        db.execute(
            "UPDATE records SET continuations=continuations+1, selected=?, answer=? WHERE task=?",
            (text, value, task),
        )
        db.execute("INSERT OR IGNORE INTO selections VALUES (?,?)", (task, value))
    return dict(answer=value)


def audit(root, tag):
    with closing(
        sqlite3.connect((root / "application.db").as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        return [
            dict(r)
            for r in db.execute(
                """SELECT r.*,
                  (SELECT count(*) FROM selections s WHERE s.task=r.task) AS effects,
                  (SELECT value FROM selections s WHERE s.task=r.task) AS committed
                  FROM records r WHERE r.tag=?""",
                (tag,),
            )
        ]


if __name__ == "__main__":
    root = Path(sys.argv[1])
    mode = sys.argv[2]
    if mode == "audit":
        print(json.dumps(audit(root, json.load(sys.stdin)["tag"])))
    elif mode == "run":
        import clarification_worker

        with closing(open_db(root)) as business:

            def answer(_, item):
                msg = item["message"]
                link = msg.get("continuation")
                return action(
                    business,
                    link["task"] if link else item["request_id"],
                    msg["goal"],
                    bool(link),
                )

            clarification_worker.answer = answer
            clarification_worker.main(root, "run")
    elif mode == "execute":
        req = json.load(sys.stdin)
        with closing(open_db(root)) as db:
            print(json.dumps(action(db, req["task"], req["text"], req["continued"])))
