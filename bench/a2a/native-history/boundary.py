"""Task-scoped, read-only counting proxy for this experiment."""

import http.client
import json
import secrets
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


@contextmanager
def scoped_reader(base, upstream_token, task_id):
    target = urlsplit(base)
    grant = secrets.token_hex(20)
    traffic = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_request(self):
            if self.headers.get("Authorization") != "Bearer " + grant:
                return self.send_error(403)
            card = self.command == "GET" and self.path == "/.well-known/agent-card.json"
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            message = {} if card else json.loads(data or b"{}")
            method = "card" if card else message.get("method")
            params = message.get("params") or {}
            with lock:
                allowed = card or (
                    self.command == "POST"
                    and self.path == "/a2a"
                    and method == "GetTask"
                    and params.get("id") == task_id
                    and sum(r["method"] == "GetTask" for r in traffic) < 2
                )
                row = {"method": method, "allowed": allowed}
                if not card:
                    row.update(
                        exact_task=params.get("id") == task_id,
                        limit=params.get("historyLength"),
                    )
                traffic.append(row)
            if not allowed:
                return self.send_error(403)
            conn = http.client.HTTPConnection(target.hostname, target.port, timeout=15)
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in ("connection", "host", "authorization")
            }
            headers["Authorization"] = "Bearer " + upstream_token
            try:
                conn.request(self.command, self.path, body=data, headers=headers)
                res = conn.getresponse()
                body = res.read()
                row["http"] = res.status
                if res.status == 200:
                    value = json.loads(body)
                    if card:
                        (interface,) = value["supportedInterfaces"]
                        assert interface["url"] == base + "/a2a"
                        interface["url"] = public + "/a2a"
                        body = json.dumps(value).encode()
                    else:
                        result = value.get("result", {})
                        row.update(
                            returned=result.get("id") == task_id,
                            history_count=len(result.get("history", [])),
                            artifact_count=len(result.get("artifacts", [])),
                        )
                self.send_response(res.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            finally:
                conn.close()

        do_GET = do_POST = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        public = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield public, grant, traffic
        finally:
            server.shutdown()
            thread.join()
