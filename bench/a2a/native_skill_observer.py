"""Redact task relationships and result codes while relaying an isolated A2A session."""
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from urllib.parse import urlsplit
import uuid

KNOWN_ERRORS = {
    "Message ID already has different content": "message_id_content_conflict",
    "Context does not match the task": "context_mismatch",
    "Invalid parameters for this text handoff": "invalid_parameter",
    "This task is not waiting for input": "closed_task",
    "The observed question is no longer open; retrieve the task": "stale_question",
    "Task not found": "unknown_task",
    "Local handoff store unavailable": "store_error",
    "Expected one text/plain part, up to 16384 UTF-8 bytes": "unsupported_content",
}
METHODS = {"SendMessage", "SendStreamingMessage", "GetTask", "SubscribeToTask"}


def shape(value):
    if not isinstance(value, str) or not value:
        return "missing"
    if len(value.encode()) > 512:
        return "over_limit"
    try:
        uuid.UUID(value)
        return "uuid"
    except ValueError:
        return "opaque"


class Boundary:
    def __init__(self):
        self.owner = "setup"
        self.rows = []
        self.methods = []
        self.messages = {}
        self.roots = {}
        self.contexts = {}
        self.lock = threading.RLock()

    def relation(self, value, lookup):
        if not value:
            return "absent"
        if value not in lookup:
            return "unseen"
        return "this_assignment" if lookup[value] == self.owner else "earlier_assignment"

    def begin(self, method, params):
        with self.lock:
            row = {"assignment": self.owner, "method": method, "responses": []}
            self.rows.append(row)
            self.methods.append(method)
            if method in {"GetTask", "SubscribeToTask"}:
                row["task_relation"] = self.relation(params.get("id"), self.roots)
            if method in {"SendMessage", "SendStreamingMessage"}:
                msg = params.get("message") or {}
                mid, parent, context = (msg.get(k) for k in ("messageId", "taskId", "contextId"))
                signature = hashlib.sha256(json.dumps(msg, sort_keys=True, separators=(",", ":")).encode()).digest()
                first = self.messages.get(mid)
                row.update(message_id_shape=shape(mid), parent_task=self.relation(parent, self.roots),
                           parent_context=self.relation(context, self.contexts), parent_context_shape=shape(context),
                           guarded=bool(msg.get("metadata")))
                if first:
                    row.update(message_id_use="repeat_this_assignment" if first[0] == self.owner else "repeat_other_assignment",
                               first_assignment=first[0], same_content_as_first=signature == first[1])
                else:
                    row["message_id_use"] = "first_observed"
                    if mid:
                        self.messages[mid] = (self.owner, signature)
            return row

    def returned(self, row, content, params):
        if not isinstance(content, dict):
            return
        with self.lock:
            detail = {}
            error = content.get("error")
            if isinstance(error, dict):
                code = error.get("code")
                detail.update(outcome="rpc_error", rpc_code=code if isinstance(code, int) else None,
                              category=KNOWN_ERRORS.get(error.get("message"), "unclassified_rpc_error"))
            else:
                result = content.get("result", {})
                if not isinstance(result, dict):
                    return
                if "task" in result or ("id" in result and "status" in result):
                    task = result.get("task", result)
                    tid, cid = task.get("id"), task.get("contextId")
                    original = self.roots.get(tid)
                    detail.update(outcome="task", state=task.get("status", {}).get("state"),
                                  root="first_observed" if original is None else
                                  ("reused_this_assignment" if original == row["assignment"] else "reused_earlier_assignment"))
                    if tid:
                        self.roots.setdefault(tid, row["assignment"])
                    if cid:
                        self.contexts.setdefault(cid, row["assignment"])
                    msg = params.get("message", {})
                    if msg.get("taskId"):
                        detail["matches_parent_task"] = msg["taskId"] == tid
                    if msg.get("contextId"):
                        detail["matches_parent_context"] = msg["contextId"] == cid
                elif "statusUpdate" in result:
                    detail.update(outcome="status_update", state=result["statusUpdate"].get("status", {}).get("state"))
                elif "artifactUpdate" in result:
                    detail["outcome"] = "artifact_update"
                elif "message" in result:
                    detail["outcome"] = "message"
                else:
                    detail["outcome"] = "other_success"
            row["responses"].append(detail)


@contextmanager
def relay(base, observer):
    upstream = urlsplit(base)
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def forward(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            card = self.command == "GET" and self.path == "/.well-known/agent-card.json"
            if not card and not (self.command == "POST" and self.path == "/a2a"):
                return self.send_error(404)
            payload = {} if card else json.loads(body)
            key = "card" if card else payload.get("method")
            row = observer.begin(key if key in METHODS or card else "other_method", payload.get("params", {}))
            conn = http.client.HTTPConnection(upstream.hostname, upstream.port, timeout=25)
            try:
                headers = {k: v for k, v in self.headers.items() if k.lower() not in ("connection", "host")}
                conn.request(self.command, self.path, body, headers)
                response = conn.getresponse()
                row["http_status"] = response.status
                media = response.getheader("Content-Type", "application/octet-stream")
                self.send_response(response.status)
                self.send_header("Content-Type", media)
                if ext := response.getheader("A2A-Extensions"):
                    self.send_header("A2A-Extensions", ext)
                if media.startswith("text/event-stream"):
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for line in response:
                        if line.startswith(b"data:"):
                            observer.returned(row, json.loads(line[5:]), payload.get("params", {}))
                        self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    data = response.read()
                    if card and response.status == 200:
                        advertised = json.loads(data)
                        (interface,) = advertised["supportedInterfaces"]
                        if interface["url"] != base + "/a2a":
                            raise ValueError("unexpected fixture endpoint")
                        interface["url"] = observable + "/a2a"
                        data = json.dumps(advertised).encode()
                    elif media.startswith("application/json"):
                        observer.returned(row, json.loads(data), payload.get("params", {}))
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                row["client_closed_during_forward"] = True
            finally:
                conn.close()

        do_GET = forward
        do_POST = forward

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        observable = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield observable
        finally:
            server.shutdown()
            thread.join()
