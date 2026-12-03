"""Loopback-only Linux A2A fixture. Control and independent SQLite reads use SSH stdin."""
import hmac
import json
import secrets
import sqlite3
import sys
import tempfile
import threading
import uuid
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORKING = "TASK_STATE_WORKING"
COMPLETED = "TASK_STATE_COMPLETED"
REJECTED = "TASK_STATE_REJECTED"
DELAYS = {"ready": 0, "snapshot": 2.4, "deltas": 3.4, "drop": 2.8, "timeout": None, "rejected": 2.4}


def emit(value):
    print(json.dumps(value), flush=True)


class Application:
    def __init__(self, path):
        self.path = path
        self.signals = {}
        self.assignments = {}
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE tasks (tag TEXT, id TEXT PRIMARY KEY, context TEXT, state TEXT, receipt TEXT, aid TEXT, mid TEXT)")
            db.execute("CREATE TABLE effects (task TEXT, value TEXT)")
        self.active = None
        self.lock = threading.RLock()

    def configure(self, tag, condition):
        assert condition in DELAYS
        with self.lock:
            self.assignments[tag] = {"case": condition, "methods": [], "events": []}
            self.active = tag

    def request(self, method):
        with self.lock:
            scenario = self.assignments[self.active]
            scenario["methods"].append(method)
            return self.active, scenario

    def start(self, tag, condition, message):
        assert message["parts"][0]["text"] == tag
        tid, cid, aid = [str(uuid.uuid4()) for _ in range(3)]
        receipt = secrets.token_hex(18)
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            self.signals[tid] = threading.Event()
            db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?)", (tag, tid, cid, WORKING, receipt, aid, message["messageId"]))
        delay = DELAYS[condition]
        if delay == 0:
            self.finish(tid, condition)
        elif delay is not None:
            timer = threading.Timer(delay, self.finish, (tid, condition))
            timer.daemon = True
            timer.start()
        return self.task(tid)

    def finish(self, tid, condition):
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            with db:
                if condition == "rejected":
                    db.execute("UPDATE tasks SET state=? WHERE id=?", (REJECTED, tid))
                else:
                    db.execute("INSERT INTO effects SELECT id,receipt FROM tasks WHERE id=?", (tid,))
                    db.execute("UPDATE tasks SET state=? WHERE id=?", (COMPLETED, tid))
            self.signals[tid].set()

    def task(self, tid):
        with closing(sqlite3.connect(self.path)) as db:
            cid, state, receipt, aid = db.execute("SELECT context,state,receipt,aid FROM tasks WHERE id=?", (tid,)).fetchone()
        task = {"id": tid, "contextId": cid, "status": {"state": state}}
        if state == COMPLETED:
            task["artifacts"] = [{"artifactId": aid, "parts": [{"text": receipt}]}]
        elif state == REJECTED:
            task["status"]["message"] = {"messageId": aid, "taskId": tid, "contextId": cid, "role": "ROLE_AGENT",
                                          "parts": [{"text": "Fixture declined this request."}]}
        return task

    def audit(self, tag):
        with self.lock, closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM tasks WHERE tag=?", (tag,)).fetchall()
            effects = db.execute("SELECT e.task,e.value FROM effects e JOIN tasks t ON t.id=e.task WHERE t.tag=?", (tag,)).fetchall()
            scenario = self.assignments[tag]
            return {"methods": list(scenario["methods"]), "events": list(scenario["events"]),
                    "tasks": [dict(r) for r in rows], "effects": [dict(r) for r in effects]}


class HTTP(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        if hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + self.server.token):
            return True
        self.json(401, {"error": "unauthorized"})
        return False

    def do_GET(self):
        if not self.allowed():
            return
        self.server.app.request("AgentCard" if self.path == "/.well-known/agent-card.json" else "UnknownGET")
        if self.path != "/.well-known/agent-card.json":
            return self.json(404, {})
        self.json(200, {"name": "Timed receipt", "description": "Return the task receipt", "version": "1",
            "supportedInterfaces": [{"url": self.server.url + "/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
            "capabilities": {"streaming": True}, "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
            "skills": [{"id": "receipt", "name": "Receipt", "description": "Look up a receipt", "tags": ["fixture"]}]})

    def do_POST(self):
        if not self.allowed():
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method, rid, params = body["method"], body["id"], body["params"]
        app = self.server.app
        tag, scenario = app.request(method)
        def reply(result):
            self.json(200, {"jsonrpc": "2.0", "id": rid, "result": result})
        if method == "SendMessage":
            return reply({"task": app.start(tag, scenario["case"], params["message"])})
        if method == "GetTask":
            return reply(app.task(params["id"]))
        if method != "SubscribeToTask":
            return self.json(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method"}})
        tid = params["id"]
        initial = app.task(tid)
        if initial["status"]["state"] != WORKING:
            return self.json(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32004, "message": "Task already ended"}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        def send(kind, event):
            payload = json.dumps({"jsonrpc": "2.0", "id": rid, "result": {kind: event}})
            self.wfile.write(("data: " + payload + "\n\n").encode())
            self.wfile.flush()
            with app.lock:
                scenario["events"].append(kind)
        try:
            send("task", initial)
            if scenario["case"] == "drop" and scenario["methods"].count("SubscribeToTask") == 1:
                return
            if not app.signals[tid].wait(6):
                return
            task = app.task(tid)
            if scenario["case"] != "deltas":
                return send("task", task)
            ids = {"taskId": tid, "contextId": task["contextId"]}
            send("artifactUpdate", {**ids, "artifact": task["artifacts"][0], "lastChunk": True})
            send("statusUpdate", {**ids, "status": task["status"]})
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    config = json.loads(sys.stdin.readline())
    with tempfile.TemporaryDirectory(prefix="handoff-stream-") as folder:
        app = Application(Path(folder) / "application.db")
        with ThreadingHTTPServer(("127.0.0.1", 0), HTTP) as server:
            server.app, server.token = app, config["token"]
            server.url = "http://127.0.0.1:" + str(server.server_port)
            background = threading.Thread(target=server.serve_forever, daemon=True)
            background.start()
            emit({"port": server.server_port, "sqlite": sqlite3.sqlite_version, "python": sys.version.split()[0], "platform": sys.platform})
            try:
                for line in sys.stdin:
                    cmd = json.loads(line)
                    if cmd["op"] == "configure":
                        app.configure(cmd["tag"], cmd["case"])
                        emit(True)
                    elif cmd["op"] == "audit":
                        emit(app.audit(cmd["tag"]))
                    else:
                        raise ValueError("unknown control operation")
            finally:
                server.shutdown()
                background.join()


if __name__ == "__main__":
    main()
