# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Registered Claude Code, Linux CI check comparison. Run via uv."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

import receiver
import typed
from mcp import Client, StdioServerParameters

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "a2a"))
from claude_turn import read_turn

PLAN = "d359b30445e5cdc2b0c764c9ed5a2d1f0a8c62f4"
SHA = "9e44cdc937d9c418d6524726584265342c63a8e51ef976bef68d920977dd50e5"
MODEL = "claude-haiku-5-5"
PROMPT = "Read completed CI run {ref}. What were its status, exit code, revision, test name, and receipt? Return a JSON object with keys status, exit_code, revision, test_name and receipt."
SSH = [
    "ssh",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ControlMaster=no",
    "-o",
    "ControlPath=none",
    "-o",
    "ConnectTimeout=8",
]
SCHEDULE = ("ABC", "BCA", "CAB")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def sources():
    return {k: (HERE / "fixtures" / (k + ".py")).read_text() for k in receiver.BLOCKS}


def write(path, value):
    tmp = path.with_suffix(".partial")
    tmp.write_text(json.dumps(value, indent=2) + "\n")
    os.replace(tmp, path)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def destination(alias):
    local = free_port()
    base = f"http://127.0.0.1:{local}"
    # Only the synthetic source and throwaway grants pass over an existing verified SSH connection.
    remote = shlex.join(
        [
            "python3",
            "-u",
            "-c",
            "import json,sys;exec(json.loads(sys.stdin.readline())['program'])",
        ]
    )
    with subprocess.Popen(
        [*SSH, alias, remote],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as process:
        process.stdin.write(
            json.dumps({"program": (HERE / "receiver.py").read_text()}) + "\n"
        )
        process.stdin.write(json.dumps({"sources": sources(), "external": base}) + "\n")
        process.stdin.flush()
        ready = json.loads(process.stdout.readline())
        if ready["system"] != "Linux":
            raise RuntimeError("Require independent Linux receiver")
        cmd = SSH + [
            "-o",
            "ExitOnForwardFailure=yes",
            "-N",
            "-L",
            f"127.0.0.1:{local}:127.0.0.1:{ready['port']}",
            alias,
        ]
        with subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as forward:
            try:
                limit = time.monotonic() + 12
                while time.monotonic() < limit and forward.poll() is None:
                    try:
                        with socket.create_connection(("127.0.0.1", local), 0.3):
                            break
                    except OSError:
                        time.sleep(0.1)
                if forward.poll() is not None:
                    raise RuntimeError("Could not forward synthetic receiver")

                def audit(grant):
                    process.stdin.write(json.dumps({"cap": grant["cap"]}) + "\n")
                    process.stdin.flush()
                    return json.loads(process.stdout.readline())

                yield base, ready, audit
            finally:
                forward.terminate()
                process.stdin.close()
                try:
                    process.wait(5)
                except subprocess.TimeoutExpired:
                    process.kill()


def config(arm, grant, base, cache):
    return {
        "command": shutil.which("uv"),
        "args": [
            "run",
            "--python",
            "3.12",
            "--script",
            typed.RAW if arm == "A" else str(HERE / "typed.py"),
        ],
        "env": {
            "HANDOFF_AGENT_URL": base,
            "HANDOFF_A2A_TOKEN": grant["cap"],
            "HANDOFF_A2A_SKILL_ID": receiver.SKILL["id"],
            "UV_CACHE_DIR": str(cache),
            "CHECK_ARM": arm,
        },
    }


def grant_for(ready, i, arm, kind):
    return next(
        g
        for g in ready["grants"]
        if g["block"] == i and g["arm"] == arm and g["kind"] == kind
    )


def result_record(reply):
    wrapper = reply.structured_content or json.loads(reply.content[0].text)
    return json.loads(wrapper["message"]["parts"][0]["text"])


async def calibrate(base, ready, audit, cache):
    manifest = {}
    checks = []
    for i, arm_order in enumerate(SCHEDULE):
        for arm in arm_order:
            g = grant_for(ready, i, arm, "cal")
            async with Client(
                StdioServerParameters(**config(arm, g, base, cache))
            ) as client:
                tools = (await client.list_tools()).tools
                tool = "a2a_ask" if arm == "A" else "get_check_result"
                relevant = next(t for t in tools if t.name == tool)
                signature = relevant.model_dump(by_alias=True, exclude_none=True)
                if arm == "A":
                    assert receiver.SKILL["description"] in relevant.description
                else:
                    assert relevant.input_schema["required"] == ["run_reference"]
                manifest[arm] = digest(json.dumps(signature, sort_keys=True))
                args = lambda ref, arm=arm: (
                    {"text": ref, "message_id": str(uuid.uuid4())}
                    if arm == "A"
                    else {"run_reference": ref}
                )
                ok = await client.call_tool(tool, args(g["ref"]))
                if ok.is_error:
                    raise ValueError(f"{arm} calibration error")
                expected = {**ready["facts"][i], "receipt": g["receipt"]}
                if result_record(ok) != expected:
                    raise ValueError(f"{arm} incorrect MCP return shape or facts")
                wrong = await client.call_tool(tool, args("invalid " + g["ref"]))
                assert wrong.is_error and g["receipt"] not in str(wrong)
                counts = audit(g)
                assert (
                    counts.count("accepted") == 1
                    and counts.count("wrong_reference_or_route") == 1
                )
                checks.append(
                    {
                        "block": i + 1,
                        "arm": arm,
                        "correct_five_fields": True,
                        "wrong_reference_rejected": True,
                        "destination": counts,
                    }
                )
    assert manifest["B"] == manifest["C"]
    return {"mcp_manifest_sha256": manifest, "routes": checks}


def numeric(obj):
    if isinstance(obj, dict):
        return {
            k: numeric(v)
            for k, v in obj.items()
            if isinstance(v, (dict, int, float)) and not isinstance(v, bool)
        }
    return obj


def sanitize_answer(text, expected):
    line = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", line, re.DOTALL)
    if fence:
        line = fence.group(1)
    try:
        actual = json.loads(line)
    except ValueError:
        actual = {}
    if not isinstance(actual, dict):
        actual = {}
    matches = {
        k: type(actual.get(k)) is type(v) and actual.get(k) == v
        for k, v in expected.items()
    }
    # Commit each output field separately to let the verifier re-grade without quoting generated prose.
    safe = {
        k: digest(json.dumps(actual[k], sort_keys=True))
        for k in expected
        if k in actual
    }
    return {
        "exact_keys": set(actual) == set(expected),
        "field_matches": matches,
        "answer_field_sha256": safe,
    }


def native(project, cfg, prompt, arm, ref):
    session = str(uuid.uuid4())
    tool = "a2a_ask" if arm == "A" else "get_check_result"
    cmd = [
        "claude",
        "-p",
        "--session-id",
        session,
        "--model",
        MODEL,
        "--strict-mcp-config",
        "--mcp-config",
        str(cfg),
        "--tools",
        "",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        "mcp__remote__" + tool,
        "--disable-slash-commands",
        "--no-session-persistence",
        "--max-budget-usd",
        "0.50",
        "--verbose",
        "--output-format",
        "stream-json",
        "--",
        prompt,
    ]
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "CLAUDECODE",
            "T3CODE_THREAD_ID",
            "CODEX_SESSION_ID",
            "CODEX_THREAD_ID",
            "CURSOR_TRACE_ID",
            "CURSOR_CHAT_ID",
        )
        and not k.startswith("HANDOFF_")
    }
    started = time.monotonic()
    timed_out = False
    with subprocess.Popen(
        cmd,
        cwd=project,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as proc:
        try:
            out, _ = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                out, _ = proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                out, _ = proc.communicate()
    seconds = round(time.monotonic() - started, 3)
    events = []
    for line in out.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            events.append(item)
    calls, visible, same, _ = read_turn(events, session)
    final = next(
        (
            e
            for e in reversed(events)
            if e.get("type") == "result" and e.get("session_id") == session
        ),
        {},
    )
    summary = []
    for c in calls:
        args = c.get("arguments") or {}
        arg = (
            args.get("text" if arm == "A" else "run_reference")
            if isinstance(args, dict)
            else None
        )
        completed = (
            c.get("status") == "completed"
            and c.get("result", {}).get("isError") is False
        )
        summary.append(
            {
                "tool": c["tool"] if c["tool"] == tool else "other",
                "completed": completed,
                "reference": "exact"
                if arg == ref
                else "missing"
                if not arg
                else "wrong",
                "nonempty_message_id": bool(args.get("message_id"))
                if isinstance(args, dict)
                else False,
            }
        )
    return {
        "seconds": seconds,
        "timeout": timed_out,
        "exit": proc.returncode,
        "same_successful_turn": bool(same and proc.returncode == 0 and not timed_out),
        "calls": summary,
        "usage": numeric(final.get("usage", {})),
        "model_usage": numeric(final.get("modelUsage", {})),
        "reported_cost_usd": final.get("total_cost_usd"),
        "reported_turns": final.get("num_turns"),
    }, visible[-1] if visible else ""


def main(out, alias):
    if out.exists():
        raise SystemExit("Choose a fresh evidence path")
    version = subprocess.check_output(["claude", "--version"], text=True).strip()
    if not version.startswith("2.1.332 "):
        raise SystemExit("Native CLI version mismatch prior to sampling")
    with urllib.request.urlopen(typed.RAW) as r:
        assert hashlib.sha256(r.read()).hexdigest() == SHA
    report = {
        "registration": PLAN,
        "requester": version,
        "model": MODEL,
        "adapter_url": typed.RAW,
        "adapter_sha256": SHA,
        "assignments": [],
    }
    with (
        tempfile.TemporaryDirectory(prefix="check-receipts-") as tmp,
        destination(alias) as (base, ready, audit),
    ):
        root = Path(tmp)
        cache = root / "cache"
        assert receiver.facts(sources()) == ready["facts"]
        report.update(
            receiver_system=ready["system"],
            receiver_python=ready["python"],
            receiver_facts=ready["facts"],
        )
        report["calibration"] = asyncio.run(calibrate(base, ready, audit, cache))
        write(out, report)
        print(
            "Linux/Mac fixtures, 9 independent MCP calibration records, and typed manifests verified.",
            flush=True,
        )
        for i, order in enumerate(SCHEDULE):
            for arm in order:
                g = grant_for(ready, i, arm, "trial")
                expected = {**ready["facts"][i], "receipt": g["receipt"]}
                # These hashes attest only the synthetic receipt, never the access token.
                row = {
                    "block": i + 1,
                    "arm": arm,
                    "expected_receipt_value_sha256": digest(json.dumps(g["receipt"])),
                    "success": False,
                }
                report["assignments"].append(row)
                try:
                    project = root / f"project-{i}-{arm}"
                    project.mkdir()
                    cfg = root / f"mcp-{i}-{arm}.json"
                    with os.fdopen(
                        os.open(cfg, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
                    ) as f:
                        json.dump(
                            {"mcpServers": {"remote": config(arm, g, base, cache)}}, f
                        )
                    telemetry, visible = native(
                        project, cfg, PROMPT.format(ref=g["ref"]), arm, g["ref"]
                    )
                    row.update(telemetry)
                    row.update(sanitize_answer(visible, expected))
                except Exception as error:  # noqa: BLE001 - keep every attempted arm.
                    row["error_class"] = type(error).__name__
                row["destination"] = audit(g)
                row["success"] = bool(
                    row.get("same_successful_turn")
                    and row["exact_keys"]
                    and all(row["field_matches"].values())
                    and row["calls"]
                    and any(c["completed"] for c in row["calls"])
                    and all(c["tool"] != "other" for c in row["calls"])
                    and row["destination"].count("accepted") == 1
                )
                write(out, report)
                print(
                    i + 1,
                    arm,
                    row["success"],
                    row["destination"],
                    row.get("seconds"),
                    row.get("reported_cost_usd"),
                    flush=True,
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--gpu", default="gpu-server")
    parser.add_argument("--out", type=Path, required=True)
    opts = parser.parse_args()
    main(opts.out, opts.gpu)
