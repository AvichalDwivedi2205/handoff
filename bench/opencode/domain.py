"""AB/BA test of a one-field MCP shim. See domain-plan.md. Darwin arm64."""

import argparse
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from unittest.mock import patch

import permission as observe
import probe as p

PLAN = "4dae10d4e18d7b077bd526e92236503bceead7aa"
LOOKUP = "lookup_record"
ASK = "a2a_ask"
DESCRIPTION = "Look up a record and return its ticket. " + p.GRAMMAR
SCHEMA = {
    "type": "object",
    "properties": {
        "record_reference": {
            "type": "string",
            "description": "The bare application record reference.",
        }
    },
    "required": ["record_reference"],
    "additionalProperties": False,
}


def arg_class(value, key):
    return observe.fields({"text": value}, key)["text"]


def describe(args, key):
    if not isinstance(args, dict):
        return {"object": False}
    known = observe.FIELDS | {"record_reference"}
    return {
        "fields": sorted(known.intersection(args)),
        "extra_fields": len(args.keys() - known),
        "reference": arg_class(args.get("record_reference"), key),
        **observe.fields(
            {k: v for k, v in args.items() if k != "record_reference"}, key
        ),
    }


def translate(args):
    if (
        not isinstance(args, dict)
        or set(args) != {"record_reference"}
        or not isinstance(args["record_reference"], str)
    ):
        return None
    return {"text": args["record_reference"], "message_id": str(uuid.uuid4())}


def relay(log, arm):
    key = os.environ.pop("HANDOFF_FIXTURE_RECORD")
    child = subprocess.Popen(p.START, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    lock = threading.Lock()
    pending = {}

    def emit(message):
        raw = (
            json.dumps(message, separators=(",", ":"), ensure_ascii=False) + "\n"
        ).encode()
        with lock:
            sys.stdout.buffer.write(raw)
            sys.stdout.buffer.flush()

    def requests():
        try:
            for raw in sys.stdin.buffer:
                msg = json.loads(raw)
                if msg.get("method") == "tools/call":
                    params = msg.get("params", {})
                    name = params.get("name")
                    args = params.get("arguments", {})
                    selected = name if name in (LOOKUP, ASK, "a2a_status") else "other"
                    observe.dump(
                        log,
                        {
                            "event": "host_call",
                            "tool": selected,
                            "args": describe(args, key),
                        },
                    )
                    if arm == "B":
                        given = translate(args) if name == LOOKUP else None
                        if given is None:
                            observe.dump(log, {"event": "host_validation_error"})
                            emit(
                                {
                                    "jsonrpc": "2.0",
                                    "id": msg["id"],
                                    "result": {
                                        "isError": True,
                                        "content": [
                                            {
                                                "type": "text",
                                                "text": "lookup_record requires exactly one string record_reference.",
                                            }
                                        ],
                                    },
                                }
                            )
                            continue
                        observe.dump(
                            log,
                            {
                                "event": "bridge_call",
                                "tool": ASK,
                                "text_unchanged": given["text"]
                                == args["record_reference"],
                                "generated_message_id": True,
                                "args": describe(given, key),
                            },
                        )
                        msg["params"] = {**params, "name": ASK, "arguments": given}
                        raw = (json.dumps(msg) + "\n").encode()
                    else:
                        observe.dump(
                            log,
                            {
                                "event": "bridge_call",
                                "tool": selected,
                                "generated_message_id": False,
                                "args": describe(args, key),
                            },
                        )
                    pending[msg["id"]] = selected
                child.stdin.write(raw)
                child.stdin.flush()
        except BrokenPipeError:
            pass
        finally:
            child.stdin.close()

    threading.Thread(target=requests, daemon=True).start()
    for raw in child.stdout:
        msg = json.loads(raw)
        result = msg.get("result", {})
        if isinstance(result, dict) and "tools" in result:
            source = next(t for t in result["tools"] if t["name"] == ASK)
            if arm == "B":
                result["tools"] = [
                    {
                        **source,
                        "name": LOOKUP,
                        "description": DESCRIPTION,
                        "inputSchema": SCHEMA,
                    }
                ]
            observe.dump(
                log,
                {
                    "event": "tool_list",
                    "tools": [t["name"] for t in result["tools"]],
                    "source_skill": p.GRAMMAR in source["description"],
                },
            )
        if (name := pending.pop(msg.get("id"), None)) is not None:
            error = msg.get("error") or (
                result.get("content") if result.get("isError") else None
            )
            observe.dump(
                log,
                {
                    "event": "tool_result",
                    "tool": name,
                    "error": observe.error_kind(error),
                },
            )
        emit(msg)
    return child.wait()


def provider_manifest(data, key):
    functions = [t.get("function", {}) for t in data.get("tools", [])]
    visible = [
        f
        for f in functions
        if f.get("name") in ("records_a2a_ask", "records_lookup_record")
    ]
    result = original_manifest(data, key)
    for f in visible:
        # Store actual provider schemas only if they contain neither the episode key
        # nor unknown fields. Both schema shapes are fixed before task assignment.
        schema = f.get("parameters", {})
        if key in json.dumps(f) or set(schema.get("properties", {})) - (
            observe.FIELDS | {"record_reference"}
        ):
            raise ValueError("Unexpected model-facing schema")
        result["tools"][f["name"]]["schema"] = schema
    return result


original_manifest = observe.provider_manifest


def connect(host, proc):
    start = time.monotonic()
    while time.monotonic() - start < 60 and proc.poll() is None:
        try:
            if p.request(host + "/global/health", timeout=1).get("healthy"):
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    raise RuntimeError("OpenCode failed to become healthy")


def logs(path):
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def setup(root, shared):
    root.mkdir()
    project = root / "project"
    project.mkdir()
    tmp = root / "tmp"
    tmp.mkdir()
    return project, {
        "PATH": os.environ["PATH"],
        "HOME": str(root),
        "OPENCODE_TEST_HOME": str(root),
        "TMPDIR": str(tmp),
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_CACHE_DIR": str(shared / "uv"),
        **{
            "XDG_" + name + "_HOME": str(root / name.lower())
            for name in ("STATE", "DATA", "CONFIG", "CACHE")
        },
    }


def bridge_env(base, token, key):
    return {
        "HANDOFF_AGENT_URL": base,
        "HANDOFF_A2A_TOKEN": token,
        "HANDOFF_A2A_SKILL_ID": "records",
        "HANDOFF_FIXTURE_RECORD": key,
    }


def run_one(binary, root, shared, gpu, arm, row):
    project, env = setup(root, shared)
    key = "record-" + secrets.token_hex(3)
    log = root / "audit.jsonl"
    name = LOOKUP if arm == "B" else ASK
    with (
        p.peer(key, row["rpc"]) as (base, token, ticket, _),
        (root / "server.log").open("w") as err,
        observe.provider(gpu, key, row["provider"]) as proxy,
    ):
        cfg = {
            "enabled_providers": ["ollama"],
            "provider": {
                "ollama": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Scoped Ollama",
                    "options": {"baseURL": f"http://127.0.0.1:{proxy}/v1"},
                    "models": {
                        p.MODEL: {
                            "name": p.MODEL,
                            "tool_call": True,
                            "limit": {"context": 32768, "output": 2048},
                        }
                    },
                }
            },
            "model": "ollama/" + p.MODEL,
            "share": "disabled",
            "autoupdate": False,
            "agent": {"title": {"disable": True}, "summary": {"disable": True}},
            "permission": {"*": "deny", "records_" + name: "allow"},
            "mcp": {
                "records": {
                    "type": "local",
                    "enabled": True,
                    "timeout": 30000,
                    "command": [
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--relay",
                        str(log),
                        "--arm",
                        arm,
                    ],
                    "environment": bridge_env(base, token, key),
                }
            },
        }
        (project / "opencode.json").write_text(json.dumps(cfg))
        port = p.port()
        url = f"http://127.0.0.1:{port}"
        with p.process(
            [str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(port)],
            project,
            env,
            err,
        ) as proc:
            connect(url, proc)
            row["health"] = p.request(url + "/global/health")
            row["mcp_status"] = (
                p.request(url + "/mcp", timeout=65).get("records", {}).get("status")
            )
            session = p.request(url + "/session", {"title": "Scoped record lookup"})
            target = url + "/session/" + session["id"] + "/message"
            start = time.monotonic()
            try:
                answer = p.request(
                    target,
                    {
                        "model": {"providerID": "ollama", "modelID": p.MODEL},
                        "parts": [
                            {"type": "text", "text": p.PROMPT.replace("record-17", key)}
                        ],
                    },
                    timeout=180,
                )
                final = " ".join(
                    part.get("text", "")
                    for part in answer.get("parts", [])
                    if part.get("type") == "text"
                )
                history = p.request(target)
                row["host_tools"] = [
                    {
                        "tool": part.get("tool")
                        if part.get("tool")
                        in (
                            "records_a2a_ask",
                            "records_lookup_record",
                            "records_a2a_status",
                        )
                        else "other",
                        "status": part.get("state", {}).get("status"),
                    }
                    for m in history
                    for part in m.get("parts", [])
                    if part.get("type") == "tool"
                ]
                row["host_tokens"] = [
                    m["info"].get("tokens")
                    for m in history
                    if m["info"]["role"] == "assistant"
                ]
                row["matching_ticket"] = ticket in final
                row["native_error"] = (answer.get("info", {}).get("error") or {}).get(
                    "name"
                )
                row["completed"] = (
                    row["matching_ticket"]
                    and sum(e["outcome"] == "accepted" for e in row["rpc"]) == 1
                    and bool(row["host_tools"])
                    and all(t["tool"] == "records_" + name for t in row["host_tools"])
                    and not row["native_error"]
                )
            finally:
                row["seconds"] = p.elapsed(start)
                row["mcp"] = logs(log)


def calibrate(root):
    """Real stdio RPC, the public bridge and an independent fixture before inference."""
    project, env = setup(root / "calibration", root)
    events = []
    key = "record-calibration"
    log = project / "audit.jsonl"
    with (
        p.peer(key, events) as (base, token, ticket, _),
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--relay",
                str(log),
                "--arm",
                "B",
            ],
            cwd=project,
            env={**env, **bridge_env(base, token, key)},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc,
    ):

        def call(method, params, n):
            req = {"jsonrpc": "2.0", "params": params, "method": method}
            if n is not None:
                req["id"] = n
            proc.stdin.write((json.dumps(req) + "\n").encode())
            proc.stdin.flush()
            if n is not None:
                response = json.loads(proc.stdout.readline())
                assert response["id"] == n
                return response["result"]

        call(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "calibration", "version": "1"},
            },
            1,
        )
        call("notifications/initialized", {}, None)
        tools = call("tools/list", {}, 2)["tools"]
        assert len(tools) == 1 and tools[0]["inputSchema"] == SCHEMA
        for i, args in enumerate(
            (
                {"record_reference": key},
                {"record_reference": "extra " + key},
                {"other": "bad"},
            ),
            3,
        ):
            result = call("tools/call", {"name": LOOKUP, "arguments": args}, i)
            assert bool(result.get("isError")) == (i != 3)
            if i == 3:
                assert ticket in json.dumps(result)
        proc.stdin.close()
        assert proc.wait(15) == 0
        assert [r["outcome"] for r in events] == ["accepted", "invalid_parameters"]
        assert [r["arguments"]["text"] for r in events] == ["exact", "contains_key"]
        assert sum(m.get("text_unchanged", False) for m in logs(log)) == 2
    print(
        "Calibrated exact, unchanged wrong text, malformed fields via real pinned adapter.",
        flush=True,
    )


def run(out, alias):
    if out.exists():
        raise SystemExit("Use a fresh result path")
    observe.TOOLS.add("records_lookup_record")
    result = {
        "registration": PLAN,
        "release": p.V,
        "adapter_commit": p.REV,
        "model": p.MODEL,
        "rows": [],
    }
    with (
        p.installed(alias) as (root, binary, gpu),
        patch.object(observe, "provider_manifest", provider_manifest),
    ):
        calibrate(root)
        for i, arm in enumerate("ABBA", 1):
            row = {
                "assignment": i,
                "block": 1 if i <= 2 else 2,
                "arm": arm,
                "rpc": [],
                "provider": [],
            }
            result["rows"].append(row)
            try:
                run_one(binary, root / f"row-{i}", root, gpu, arm, row)
            except Exception as error:  # noqa: BLE001 - retain every attempted assignment.
                row["error_class"] = type(error).__name__
            out.write_text(json.dumps(result, indent=2) + "\n")
            print(
                i,
                arm,
                row.get("completed"),
                len(row["rpc"]),
                len(row["provider"]),
                row.get("seconds"),
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    parser.add_argument("--relay")
    parser.add_argument("--arm", choices=["A", "B"])
    parser.add_argument("--gpu", default="gpu-server")
    args = parser.parse_args()
    if args.relay:
        raise SystemExit(relay(args.relay, args.arm))
    run(args.out, args.gpu)
