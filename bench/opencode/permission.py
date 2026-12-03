"""AB/BA native OpenCode tool-exposure experiment. See permission-plan.md."""

import argparse
import hashlib
import http.client
import json
import os
import secrets
import subprocess
import sys
import threading
import urllib.request
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import probe as p

PLAN = "94a60701e27aa9bec9819fd9e07616ffeaa28cd3"
TOOLS = {"a2a_ask", "a2a_status", "records_a2a_ask", "records_a2a_status"}
FIELDS = {
    "text",
    "message_id",
    "task_id",
    "context_id",
    "wait_seconds",
    "expected_question_id",
}


def fields(args, record):
    if not isinstance(args, dict):
        return {"object": False}
    text = args.get("text")

    def present(name):
        value = args.get(name)
        if value is None or value == "":
            return "missing"
        if value == record:
            return "record_key"
        return "present" if isinstance(value, str) and value.strip() else "invalid"

    return {
        "text": "missing"
        if text is None or text == ""
        else "exact"
        if text == record
        else "contains_key"
        if isinstance(text, str) and record in text
        else "wrong",
        "message_id": present("message_id"),
        "task_id": present("task_id"),
        "context_id": present("context_id"),
        "unexpected_fields": len(args.keys() - FIELDS),
    }


def error_kind(error):
    if not error:
        return None
    text = str(error).lower()
    for needles, name in [
        (("no accessible a2a task", "unknown_task", "task not found"), "unknown_task"),
        (("required", "missing"), "required_field"),
        (("invalid", "validat"), "invalid_request"),
        (("different task", "different context"), "routing"),
        (("permission", "denied"), "permission"),
    ]:
        if any(s in text for s in needles):
            return name
    return "tool_error"


def dump(log, value):
    with open(log, "a") as f:
        print(json.dumps(value), file=f)


def relay(log):
    record = os.environ.pop("HANDOFF_FIXTURE_RECORD")
    child = subprocess.Popen(p.START, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    pending = {}

    def requests():
        try:
            for line in sys.stdin.buffer:
                msg = json.loads(line)
                meth = msg.get("method")
                if meth == "tools/call":
                    arg = msg.get("params", {})
                    name = arg.get("name")
                    pending[msg["id"]] = name if name in TOOLS else "other"
                    dump(
                        log,
                        {
                            "event": "call",
                            "tool": pending[msg["id"]],
                            "arguments": fields(arg.get("arguments", {}), record),
                        },
                    )
                child.stdin.write(line)
                child.stdin.flush()
        except BrokenPipeError:
            pass
        finally:
            child.stdin.close()

    threading.Thread(target=requests, daemon=True).start()
    for line in child.stdout:
        msg = json.loads(line)
        result = msg.get("result", {})
        if isinstance(result, dict) and "tools" in result:
            dump(
                log,
                {
                    "event": "list",
                    "tools": {
                        t["name"]: p.GRAMMAR in t.get("description", "")
                        for t in result["tools"]
                        if t["name"] in TOOLS
                    },
                },
            )
        if (tool := pending.pop(msg.get("id"), None)) is not None:
            error = msg.get("error") or (
                result.get("content") if result.get("isError") else None
            )
            dump(log, {"event": "result", "tool": tool, "error": error_kind(error)})
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    return child.wait()


def provider_manifest(data, record):
    defs = [t.get("function", {}) for t in data.get("tools", [])]
    tools = {}
    for definition in defs:
        name = definition.get("name")
        if name in TOOLS:
            schema = definition.get("parameters", {})
            guide = definition.get("description", "")
            tools[name] = {
                "guide": p.GRAMMAR in guide,
                "required": schema.get("required", []),
                "schema_sha256": hashlib.sha256(
                    json.dumps(schema, sort_keys=True).encode()
                ).hexdigest(),
                "description_sha256": hashlib.sha256(guide.encode()).hexdigest(),
            }
    relevant = any(
        m.get("role") == "user" and record in str(m.get("content", ""))
        for m in data.get("messages", [])
    )
    return {
        "contains_owner_request": relevant,
        "tools": tools,
        "other_tools": len(defs) - len(tools),
    }


@contextmanager
def provider(port, record, observations):
    """Stream completion bodies through loopback unchanged and retain only manifest classifications."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                return self.send_error(404)
            data = self.rfile.read(int(self.headers["Content-Length"]))
            observations.append(provider_manifest(json.loads(data), record))
            with closing(
                http.client.HTTPConnection("127.0.0.1", port, timeout=180)
            ) as conn:
                conn.request(
                    "POST",
                    self.path,
                    body=data,
                    headers={"Content-Type": "application/json"},
                )
                response = conn.getresponse()
                self.send_response(response.status)
                for key in ("Content-Type", "Content-Length", "Content-Encoding"):
                    if key in response.headers:
                        self.send_header(key, response.headers[key])
                self.end_headers()
                try:
                    while chunk := response.read1(65536):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def calibrate():
    record = "record-calibrate"
    test = provider_manifest(
        {
            "messages": [{"role": "user", "content": record}],
            "tools": [
                {
                    "function": {
                        "name": "records_a2a_ask",
                        "description": p.GRAMMAR,
                        "parameters": {"required": ["text", "message_id"]},
                    }
                }
            ],
        },
        record,
    )
    assert test["contains_owner_request"] and test["tools"]["records_a2a_ask"]["guide"]

    class MockModel(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body = b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), MockModel) as mock:
        thread = threading.Thread(target=mock.serve_forever, daemon=True)
        thread.start()
        try:
            seen = []
            with (
                provider(mock.server_port, record, seen) as proxy,
                urllib.request.urlopen(
                    f"http://127.0.0.1:{proxy}/v1/chat/completions",
                    data=b'{"tools":[],"messages":[]}',
                ) as response,
            ):
                assert response.read() == b"data: [DONE]\n\n"
            assert seen == [
                {"contains_owner_request": False, "tools": {}, "other_tools": 0}
            ]
        finally:
            mock.shutdown()
            thread.join()
    with p.peer(record, events := []) as (base, token, ticket, _):
        for method, args in (
            ("GetTask", {"id": record}),
            (
                "SendMessage",
                {"message": {"messageId": "sample", "parts": [{"text": record}]}},
            ),
        ):
            data = {"jsonrpc": "2.0", "id": 1, "method": method, "params": args}
            req = urllib.request.Request(
                base + "/a2a",
                data=json.dumps(data).encode(),
                headers={"Authorization": "Bearer " + token},
            )
            with urllib.request.urlopen(req) as r:
                answer = json.load(r)
            if method == "GetTask":
                assert answer["error"]["code"] == -32001
            else:
                assert answer["result"]["message"]["parts"][0]["text"] == ticket
        assert [e["outcome"] for e in events] == ["unknown_task", "accepted"]
        assert record not in json.dumps(events) and ticket not in json.dumps(events)
    print("Synthetic classifiers and fixture passed.", flush=True)


def run(out, alias):
    if out.exists():
        raise SystemExit("Use a fresh evidence path.")
    result = {
        "registration": PLAN,
        "original": "b5b99f1a188badb1fc95e59773ba3338f9fe07c1",
        "release": p.V,
        "adapter_commit": p.REV,
        "adapter_sha256": p.SHA,
        "model": p.MODEL,
        "rows": [],
    }
    calibrate()
    with p.installed(alias) as (root, binary, gpu):
        for index, arm in enumerate("ABBA", 1):
            row = {
                "block": 1 if index <= 2 else 2,
                "assignment": index,
                "arm": arm,
                "provider": [],
            }
            result["rows"].append(row)
            record = "record-" + secrets.token_hex(3)
            try:
                with provider(gpu, record, row["provider"]) as proxy:
                    p.assignment(
                        binary,
                        root / f"row-{index}",
                        root,
                        "native",
                        proxy,
                        row,
                        record=record,
                        hide_status=(arm == "B"),
                    )
            except Exception as exc:  # noqa: BLE001 - retain every assignment.
                row["error_class"] = type(exc).__name__
            finally:
                out.write_text(json.dumps(result, indent=2) + "\n")
                print(
                    index,
                    arm,
                    "completed",
                    row.get("completed"),
                    "RPCs",
                    len(row.get("rpc_attempts", [])),
                    "provider turns",
                    len(row["provider"]),
                    flush=True,
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    parser.add_argument("--gpu", default="gpu-server")
    parser.add_argument("--relay")
    args = parser.parse_args()
    if args.relay:
        raise SystemExit(relay(args.relay))
    run(args.out, args.gpu)
