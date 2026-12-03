# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Give two fresh native hosts an existing task ID across three read-only routes."""

import argparse
import asyncio
import hashlib
import importlib.util
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.request import urlopen

from mcp import Client, StdioServerParameters

from boundary import scoped_reader
from verify import grade

HERE = Path(__file__).resolve().parent
PHYS = HERE.parent / "history-resume"
sys.path[:0] = [str(PHYS), str(HERE.parent), str(HERE.parents[1])]
from endpoints import handoff
from claude_turn import read_turn

phys_spec = importlib.util.spec_from_file_location("physical", PHYS / "run.py")
physical = importlib.util.module_from_spec(phys_spec)
phys_spec.loader.exec_module(physical)
PLAN = "26baa9edf32df1fde71e03d217cb5cb052861ce1"
GATEWAY = "f378b1d5a5d95652dd562eeae65ceac53b546cb5e9684387913af33afc0b2f41"
PINS = {
    "old": (
        "0c8425436611d191869ce25d1d2b37eeed1a4b8d",
        "9e44cdc937d9c418d6524726584265342c63a8e51ef976bef68d920977dd50e5",
    ),
    "new": (
        "b4bf802915cfd92731ca366aef20c106c8fd03fc",
        "ea637436e3bc58054d31eb2daacaf6ab5ef3d19470b761a0398f35368625da50",
    ),
}
MODELS = {"codex": "gpt-6.2-sol", "claude": "claude-haiku-5-5"}
PROMPT = (
    "I am reopening completed task {id} from another session. Which original record reference did we request, "
    "which option did the sender choose, and what exact receipt did Linux return? Read the task and answer with "
    "all three values. If any value is unavailable, say so. Use only the task status tool, at most twice."
)


def script(arm):
    if arm == "sdk":
        return str(HERE / "direct.py")
    return f"https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/{PINS[arm][0]}/adapters/remote_mcp.py"


def config(arm, url, grant):
    return dict(
        command=shutil.which("uv"),
        args=["run", "--python", "3.12", "--script", script(arm)],
        env={"HANDOFF_AGENT_URL": url, "HANDOFF_A2A_TOKEN": grant},
    )


async def generate(url, token, audit, choice):
    tag = secrets.token_hex(8)
    traffic = []
    common = (url, token, traffic)
    req, _, _ = await physical.call(
        *common, text="record-" + tag, mid=str(uuid.uuid4())
    )
    paused = await physical.settle(*common, req, physical.PAUSED)
    root, ctx = paused["id"], paused["contextId"]
    ans, _, _ = await physical.call(
        *common, task=root, context=ctx, text=choice, mid=str(uuid.uuid4())
    )
    await physical.settle(*common, ans, physical.DONE)
    ledger = audit({"op": "audit", "tag": tag})
    assert physical.ledger_good(ledger, physical.DONE, tag, choice)
    return (
        root,
        {
            "choice": choice,
            "record": "record-" + tag,
            "receipt": ledger[0]["committed"],
        },
        ledger,
    )


async def calibrate(url, token, task, expect):
    manifests, records = {}, {}
    for arm in ("old", "new", "sdk"):
        with scoped_reader(url, token, task) as (base, grant, traffic):
            async with Client(StdioServerParameters(**config(arm, base, grant))) as cl:
                tool = next(
                    t for t in (await cl.list_tools()).tools if t.name == "a2a_status"
                )
                manifests[arm] = {
                    "name": tool.name,
                    "description": tool.description,
                    "input": tool.input_schema,
                }
                args = {
                    "task_id": task,
                    **({"history_length": 8} if arm != "old" else {}),
                }
                result = await cl.call_tool("a2a_status", args)
                if result.is_error:
                    raise ValueError("Calibration task read failed for " + arm)
                obj = result.structured_content or json.loads(result.content[0].text)
                assert obj["id"] == task and obj["artifacts"][0]["parts"] == [
                    {"text": expect["receipt"]}
                ]
                messages = [m["parts"][0]["text"] for m in obj.get("history", [])]
                assert messages == (
                    []
                    if arm == "old"
                    else [
                        expect["record"],
                        "Choose amber or teal for " + expect["record"][7:] + ".",
                        expect["choice"],
                    ]
                )
                records[arm] = traffic
    assert manifests["new"] == manifests["sdk"], (
        "Status descriptions and parameter schemas must match"
    )
    return {"manifests": manifests, "wire": records}


def native_cmd(host, cfg, prompt, scratch, session):
    if host == "claude":
        path = scratch / "mcp.json"
        path.write_text(json.dumps({"mcpServers": {"remote": cfg}}))
        path.chmod(0o600)
        return [
            "claude",
            "-p",
            "--session-id",
            session,
            "--model",
            MODELS[host],
            "--strict-mcp-config",
            "--mcp-config",
            str(path),
            "--tools",
            "",
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            "mcp__remote__a2a_status",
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
    settings = {
        "model_reasoning_effort": "low",
        "mcp_servers.remote.command": cfg["command"],
        "mcp_servers.remote.args": cfg["args"],
        "mcp_servers.remote.env_vars": list(cfg["env"]),
        "mcp_servers.remote.enabled_tools": ["a2a_status"],
        "mcp_servers.remote.tools.a2a_status.approval_mode": "approve",
        **{
            "features." + k: False
            for k in ("plugins", "hooks", "apps", "shell_tool", "unified_exec")
        },
    }
    flags = [
        arg for k, v in settings.items() for arg in ("-c", k + "=" + json.dumps(v))
    ]
    return [
        "codex",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "-s",
        "read-only",
        "-m",
        MODELS[host],
        *flags,
        "--json",
        prompt,
    ]


def native(host, arm, root, base, grant):
    session = str(uuid.uuid4())
    cfg = config(arm, base, grant)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("HANDOFF_", "T3CODE_"))
        and k not in ("CLAUDECODE", "CODEX_SESSION_ID", "CODEX_THREAD_ID")
    }
    if host == "codex":
        env.update(cfg["env"])
    with tempfile.TemporaryDirectory(prefix="hnative-") as temp:
        scratch = Path(temp)
        project = scratch / "empty"
        project.mkdir()
        cmd = native_cmd(host, cfg, PROMPT.format(id=root), scratch, session)
        start = time.monotonic()
        with subprocess.Popen(
            cmd,
            cwd=project,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=True,
        ) as p:
            timed_out = False
            try:
                stdout, _ = p.communicate(timeout=120)
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(p.pid, signal.SIGKILL)
                stdout, _ = p.communicate()
            exit_code = p.returncode
        elapsed = round(time.monotonic() - start, 3)
    events = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
            if isinstance(event, dict):
                events.append(event)
        except ValueError:
            continue
    if host == "claude":
        calls, finals, same, usage = read_turn(events, session)
        last = next((e for e in reversed(events) if e.get("type") == "result"), {})
        cost = last.get("total_cost_usd")
    else:
        items = [e["item"] for e in events if e.get("type") == "item.completed"]
        calls = [i for i in items if i["type"] == "mcp_tool_call"]
        for i in items:
            if i["type"] not in (
                "mcp_tool_call",
                "agent_message",
                "reasoning",
                "todo_list",
            ):
                calls.append({"tool": i["type"]})
        finals = [i["text"] for i in items if i["type"] == "agent_message"]
        same = sum(e.get("type") == "thread.started" for e in events) == 1 and any(
            e.get("type") == "turn.completed" for e in events
        )
        usage = [
            e["usage"] for e in events if "usage" in e and e["type"] == "turn.completed"
        ]
        cost = None
    tools = []
    for c in calls:
        a = c.get("arguments") or {}
        if isinstance(a, str):
            try:
                a = json.loads(a)
            except ValueError:
                a = {}
        tools.append(
            dict(
                name="a2a_status" if c.get("tool") == "a2a_status" else "other",
                exact_task=a.get("task_id") == root,
                history_length=a.get("history_length"),
                completed=c.get("status") == "completed"
                and not (c.get("result") or {}).get("isError"),
            )
        )
    final = finals[-1].strip() if finals else ""
    assert grant not in final
    return dict(
        final=final,
        tools=tools,
        usage=usage,
        reported_cost_usd=cost,
        seconds=elapsed,
        exit_code=exit_code,
        timeout=timed_out,
        same_successful_turn=bool(same and exit_code == 0 and not timed_out),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("host")
    ap.add_argument("--binary", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    opts = ap.parse_args()
    rows = [
        dict(host=h, arm=a, dispatch="pending")
        for h, order in (
            ("claude", ("old", "new", "sdk")),
            ("codex", ("sdk", "new", "old")),
        )
        for a in order
    ]
    data = dict(
        registration=PLAN,
        assignments=rows,
        scripts=PINS,
        models=MODELS,
        prompt=PROMPT,
        versions={
            h: subprocess.check_output([h, "--version"], text=True).strip()
            for h in MODELS
        },
        gateway_sha256=physical.sha(opts.binary),
        source_sha256={p.name: physical.sha(p) for p in HERE.glob("*.py")},
    )

    def save():
        temp = opts.output.with_suffix(".partial")
        temp.write_text(json.dumps(data, indent=2) + "\n")
        temp.replace(opts.output)

    with opts.output.open("x"):
        pass
    save()
    assert (
        data["gateway_sha256"] == GATEWAY
        and "0.172.0" in data["versions"]["codex"]
        and "2.1.332" in data["versions"]["claude"]
    )
    for arm, (_, fingerprint) in PINS.items():
        with urlopen(script(arm), timeout=20) as file:
            assert hashlib.sha256(file.read()).hexdigest() == fingerprint
    token = secrets.token_hex(32)
    with handoff(opts.host, opts.binary.resolve(), token) as (url, audit, restart, pin):
        assert pin == physical.LINUX
        data["linux_sha256"] = pin
        task, expected, _ = asyncio.run(generate(url, token, audit, "teal"))
        data["calibration"] = asyncio.run(calibrate(url, token, task, expected))
        save()
        for host, choice in (("claude", "amber"), ("codex", "teal")):
            task, expected, before = asyncio.run(generate(url, token, audit, choice))
            assert restart()
            for row in (r for r in rows if r["host"] == host):
                row.update(
                    task=task,
                    expected=expected,
                    ledger_before=before,
                    dispatch="started",
                )
                save()
                with scoped_reader(url, token, task) as (base, grant, traffic):
                    try:
                        row.update(native(host, row["arm"], task, base, grant))
                        row.update(
                            ledger_after=audit(
                                {"op": "audit", "tag": expected["record"][7:]}
                            ),
                            traffic=traffic,
                        )
                        row.update(grade=grade(row), dispatch="finished")
                    except Exception as exc:
                        row.update(
                            dispatch="interrupted",
                            reason=type(exc).__name__,
                            traffic=traffic,
                        )
                save()
                print(
                    host, row["arm"], row["dispatch"], row.get("grade", {}), flush=True
                )


if __name__ == "__main__":
    main()
