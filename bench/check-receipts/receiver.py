"""Independent synthetic Linux receiver. No shell or test execution on application requests."""

import hashlib
import json
import platform
import secrets
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SKILL = {
    "id": "ci-check",
    "name": "Read a completed CI run",
    "description": "Supply only the bare CI run reference, with no extra text. Read its status, exit code, source revision, test name and receipt.",
    "tags": ["ci"],
    "examples": ["run-example"],
}
NAMES = {
    "normalize_pass": "NormalizationTest.test_multispace_label",
    "normalize_fail": "NormalizationTest.test_repeated_whitespace",
    "checksum_pass": "ChecksumTest.test_empty_checksum",
}
BLOCKS = list(NAMES)


def facts(sources):
    output = []
    with tempfile.TemporaryDirectory(prefix="synthetic-ci-") as folder:
        for k, name in NAMES.items():
            module = Path(folder) / (k + ".py")
            module.write_bytes(sources[k].encode())
            full = k + "." + name
            p = subprocess.run(
                [sys.executable, "-m", "unittest", "-v", full],
                cwd=folder,
                capture_output=True,
                text=True,
                check=False,
            )
            assert p.returncode == (1 if k == "normalize_fail" else 0), p.stderr
            assert name.rsplit(".", 1)[-1] in p.stderr and "Ran 1 test" in p.stderr
            if p.returncode:
                assert "AssertionError" in p.stderr and "failures=1" in p.stderr
            output.append(
                {
                    "status": "FAIL" if p.returncode else "PASS",
                    "exit_code": p.returncode,
                    "revision": hashlib.sha256(module.read_bytes()).hexdigest(),
                    "test_name": full,
                }
            )
    return output


def main():
    data = json.loads(sys.stdin.readline())
    checks = facts(data["sources"])
    caps = {}
    for i in range(3):
        for arm in "ABC":
            for kind in ("cal", "trial"):
                cap = secrets.token_hex(32)
                caps[cap] = {
                    "ref": "run-" + secrets.token_hex(8),
                    "receipt": secrets.token_hex(16),
                    "block": i,
                    "arm": arm,
                    "kind": kind,
                    "audit": [],
                }

    class App(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, obj, status=200):
            b = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def grant(self):
            prefix = "Bearer "
            raw = self.headers.get("Authorization", "")
            return caps.get(raw[len(prefix) :]) if raw.startswith(prefix) else None

        def do_GET(self):
            g = self.grant()
            if g is None or self.path != "/.well-known/agent-card.json":
                return self.reply({}, 403)
            g["audit"].append("card")
            self.reply(
                {
                    "name": "CI checks",
                    "description": "Read completed synthetic runs",
                    "version": "1",
                    "capabilities": {},
                    "supportedInterfaces": [
                        {
                            "url": data["external"] + "/rpc",
                            "protocolBinding": "JSONRPC",
                            "protocolVersion": "1.0",
                        }
                    ],
                    "defaultInputModes": ["text/plain"],
                    "defaultOutputModes": ["text/plain"],
                    "skills": [SKILL],
                }
            )

        def do_POST(self):
            g = self.grant()
            if g is None:
                return self.reply({}, 403)
            raw = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/read" and g["arm"] == "C":
                ref = raw.get("run_reference")
                route = "direct"
                arg_ok = set(raw) == {"run_reference"}
            elif self.path == "/rpc" and g["arm"] in ("A", "B"):
                route = raw.get("method")
                if route != "SendMessage":
                    g["audit"].append("wrong_method")
                    return self.reply(
                        {
                            "jsonrpc": "2.0",
                            "id": raw["id"],
                            "error": {"code": -32601, "message": "Unsupported read"},
                        }
                    )
                msg = raw.get("params", {}).get("message", {})
                parts = msg.get("parts", [])
                ref = parts[0].get("text") if len(parts) == 1 else None
                arg_ok = (
                    bool(msg.get("messageId"))
                    and not msg.get("taskId")
                    and not msg.get("contextId")
                )
            else:
                g["audit"].append("wrong_route")
                return self.reply({}, 403)
            valid = isinstance(ref, str) and ref == g["ref"] and arg_ok
            g["audit"].append("accepted" if valid else "wrong_reference_or_route")
            if not valid:
                if route == "direct":
                    return self.reply({"error": "Invalid run reference"}, 400)
                return self.reply(
                    {
                        "jsonrpc": "2.0",
                        "id": raw["id"],
                        "error": {"code": -32602, "message": "Invalid run reference"},
                    }
                )
            # Both routes read the exact same record and produce the same semantic wrapper.
            record = {**checks[g["block"]], "receipt": g["receipt"]}
            message = {
                "message": {
                    "messageId": secrets.token_hex(12),
                    "role": "ROLE_AGENT",
                    "parts": [{"text": json.dumps(record)}],
                }
            }
            return self.reply(
                message
                if route == "direct"
                else {"jsonrpc": "2.0", "id": raw["id"], "result": message}
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), App) as http:
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            print(
                json.dumps(
                    {
                        "port": http.server_port,
                        "system": platform.system(),
                        "python": platform.python_version(),
                        "facts": checks,
                        "grants": [{"cap": cap, **v} for cap, v in caps.items()],
                    }
                ),
                flush=True,
            )
            for line in sys.stdin:
                cap = json.loads(line)["cap"]
                print(json.dumps(caps[cap]["audit"]), flush=True)
        finally:
            http.shutdown()
            worker.join()


if __name__ == "__main__":
    main()
