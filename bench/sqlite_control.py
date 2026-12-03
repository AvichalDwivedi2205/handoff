"""Four local calls on a shared SQLite file. Minimal performance control for compare.py."""
import json
import sqlite3
import sys

db = sqlite3.connect(sys.argv[1])
actor = sys.argv[2]
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA synchronous=FULL")
db.execute("""CREATE TABLE IF NOT EXISTS handoffs
           (id TEXT PRIMARY KEY, owner TEXT, recipient TEXT, question TEXT, answer TEXT)""")


def call(name, args):
    mid = args["id"]
    with db:
        if name == "handoff_ask":
            db.execute("INSERT INTO handoffs VALUES(?,?,?,?,NULL)", (mid, actor, args["peer"], args["goal"]))
            return {"id": mid}
        if name == "handoff_read":
            return {"goal": db.execute("SELECT question FROM handoffs WHERE id=? AND recipient=? AND owner=?",
                                       (mid, actor, args["peer"])).fetchone()[0]}
        if name == "handoff_reply":
            changed = db.execute("UPDATE handoffs SET answer=? WHERE id=? AND recipient=? AND owner=? AND answer IS NULL",
                                 (args["answer"], mid, actor, args["peer"])).rowcount
            if changed != 1:
                raise ValueError("reply refused")
            return {"id": mid}
        if name == "handoff_status":
            return {"answer": db.execute("SELECT answer FROM handoffs WHERE id=? AND owner=?", (mid, actor)).fetchone()[0]}
        raise ValueError("unknown call")


for line in sys.stdin:
    q = json.loads(line)
    if "id" not in q:
        continue
    if q["method"] == "initialize":
        result = {"protocolVersion":"2025-11-25", "capabilities":{"tools":{}},
                  "serverInfo":{"name":"benchmark-sqlite-control","version":"1"}}
    else:
        params = q["params"]
        result = {"content":[{"type":"text","text":json.dumps(call(params["name"],params["arguments"]))}]}
    print(json.dumps({"jsonrpc":"2.0","id":q["id"],"result":result}), flush=True)
