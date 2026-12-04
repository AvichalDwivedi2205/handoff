"""An inference-only relay on a private Unix socket and a loopback client for both VMs."""

import argparse
import http.server
import json
import os
import socketserver
import urllib.request
import sys

MODEL = "qwen2.5:14b-instruct"
ROUTES = {
    "request": (
        "Extract the checkout test arguments from the user's request.",
        ["project", "revision", "test"],
    ),
    "receive": (
        "Identify the requested project handle, full git revision, and short test name. Copy them exactly.",
        ["project", "revision", "test"],
    ),
    "report": (
        "Read the tool result in the conversation. Report the exact actual_commit, verdict, exit_code and verification_code.",
        ["actual_commit", "verdict", "exit_code", "verification_code"],
    ),
}


def infer(stage, message):
    body = json.dumps({"stage": stage, "message": message}).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:18762/infer", body, {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=45) as response:
        return json.load(response)


class Relay(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if self.path != "/infer" or not 0 < size <= 16384:
                return self.send_error(400)
            packet = json.loads(self.rfile.read(size))
            stage = packet["stage"]
            system, keys = ROUTES["request" if stage == "scoped_request" else stage]
            message = packet["message"]
            if not isinstance(message, str):
                return self.send_error(400)
            schema = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    k: {"type": "integer" if k == "exit_code" else "string"}
                    for k in keys
                },
                "required": keys,
            }
            if stage == "scoped_request":
                schema["properties"]["test"]["enum"] = ["subtotal"]
            patterns = {
                "project": "^ledger-[0-9a-f]{12}$",
                "revision": "^[0-9a-f]{40}$",
                "actual_commit": "^[0-9a-f]{40}$",
                "verification_code": "^CHK-[0-9a-f]{16}$",
            }
            for key, pattern in patterns.items():
                if key in keys:
                    schema["properties"][key]["pattern"] = pattern
            data = {
                "model": MODEL,
                "stream": False,
                "format": schema,
                "options": {"temperature": 0, "num_predict": 256, "num_ctx": 4096},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": message},
                ],
            }
            with urllib.request.urlopen(
                "http://127.0.0.1:11434/api/chat", json.dumps(data).encode(), timeout=40
            ) as upstream:
                reply = json.load(upstream)
            result = json.dumps(json.loads(reply["message"]["content"])).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)
        except (ValueError, KeyError, OSError) as exc:
            print(type(exc).__name__, file=sys.stderr, flush=True)
            self.send_error(502)

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("socket")
    a = p.parse_args()
    os.umask(0o077)
    with socketserver.UnixStreamServer(a.socket, Relay) as server:
        server.serve_forever()
