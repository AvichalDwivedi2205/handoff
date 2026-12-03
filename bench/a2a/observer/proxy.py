"""Loopback comparison service with independent reader auth and a fixed upstream."""

import hmac
import json
import sys
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


def serve(config):
    upstream = urlparse(config["upstream"])
    if (
        upstream.scheme != "http"
        or upstream.hostname != "127.0.0.1"
        or upstream.path != "/a2a"
    ):
        raise ValueError("expected a local A2A gateway")

    class Filter(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reject(self, status):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            if self.path != "/a2a":
                return self.reject(404)
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth, "Bearer " + config["reader"]):
                return self.reject(401)
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 65536:
                return self.reject(400)
            try:
                packet = json.loads(self.rfile.read(length))
            except ValueError:
                return self.reject(400)
            if not isinstance(packet, dict) or packet.get("method") not in (
                "GetTask",
                "SubscribeToTask",
            ):
                return self.reject(403)
            # Re-serialize the same parsed object that passed the method check.
            conn = HTTPConnection(upstream.hostname, upstream.port, timeout=35)
            try:
                conn.request(
                    "POST",
                    upstream.path,
                    body=json.dumps(packet),
                    headers={
                        "Content-Type": "application/json",
                        "A2A-Version": "1.0",
                        "Authorization": "Bearer " + config["owner"],
                    },
                )
                resp = conn.getresponse()
                self.send_response(resp.status)
                self.send_header(
                    "Content-Type",
                    resp.getheader("Content-Type", "application/octet-stream"),
                )
                self.end_headers()
                while chunk := resp.read1(32768):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            finally:
                conn.close()

    with ThreadingHTTPServer(("127.0.0.1", 0), Filter) as server:
        print(server.server_port, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    serve(json.loads(sys.stdin.readline()))
