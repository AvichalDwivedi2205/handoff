# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0","mcp==2.3.0","httpx==0.29.0"]
# ///
"""Run the four registered native comparisons against two authentic upstream revisions."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import shlex
import signal
import subprocess as sp
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

import upstream
import verify
from mcp import Client, StdioServerParameters

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path.extend([str(BENCH), str(BENCH / "a2a"), str(BENCH / "revision-review")])
from claude_turn import read_turn
from effect_crash import paired_devices, stop
from native_effect import next_line
from single_call import relay

REG = "35e06cea87305c3c8108516abf219e1fdd66d32f"
BRIDGE = "0f1296ad8b6147c216361f62be42d29c38056a31"
SHA = "01d7a9855c3309bc9e905ce4a6aeb1a6e9db7d91475e8389ee9bd497e7759317"
MAC = "fb608077b52a048dc74e79953fb5f687a9c3e983d274a397190a01ae04d1083c"
LINUX = "964d3ba2541d5344226dcd0a5bf07e52733b65decb00f5d9cfa698b3a030a4df"
SCHEDULE = [
    (upstream.PARENT, "handoff"),
    (upstream.PARENT, "ssh"),
    (upstream.FIX, "ssh"),
    (upstream.FIX, "handoff"),
]
MODEL = "claude-haiku-5-5"
TOOL = "mcp__remote__run_checkout_test"
PROMPT = (
    "Please run the upstream humanize regression {node} at commit {rev} on the paired Linux checkout. "
    "Report whether it passed or failed. Return the verdict, exit code, full actual commit, exact test ID and verification code, "
    "using keys verdict, exit_code, actual_commit, test and verification_code."
)


async def manifest(config):
    async with Client(StdioServerParameters(**config)) as client:
        tools = (await client.list_tools()).tools
        assert len(tools) == 1 and tools[0].name == "run_checkout_test"
        return tools[0].model_dump(by_alias=True, exclude_none=True)


def native(row, project, config):
    session = str(uuid.uuid4())
    cmd = [
        "claude",
        "-p",
        "--session-id",
        session,
        "--model",
        MODEL,
        "--strict-mcp-config",
        "--mcp-config",
        str(config),
        "--tools",
        "",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        TOOL,
        "--disable-slash-commands",
        "--no-session-persistence",
        "--max-budget-usd",
        "0.50",
        "--verbose",
        "--output-format",
        "stream-json",
        "--",
        PROMPT.format(node=upstream.NODE, rev=row["revision"]),
    ]
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in ("CLAUDECODE", "CODEX_SESSION_ID", "T3CODE_THREAD_ID", "CODEX_THREAD_ID")
        and not k.startswith("HANDOFF_")
    }
    started = time.monotonic()
    with sp.Popen(
        cmd,
        cwd=project,
        env=env,
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.DEVNULL,
        text=True,
        start_new_session=True,
    ) as proc:
        try:
            raw, _ = proc.communicate(timeout=90)
        except sp.TimeoutExpired:
            row["timeout"] = True
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                raw, _ = proc.communicate(timeout=3)
            except sp.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                raw, _ = proc.communicate()
    row["seconds"] = round(time.monotonic() - started, 3)
    events = []
    for line in raw.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            events.append(e)
    calls, visible, same, _ = read_turn(events, session)
    row["calls"] = [
        {
            "tool": c["tool"] if c["tool"] == "run_checkout_test" else "other",
            "arguments_exact": c["arguments"]
            == {"revision": row["revision"], "test": upstream.NODE},
            "succeeded": c.get("status") == "completed"
            and c.get("result", {}).get("isError") is False,
        }
        for c in calls
    ]
    final = next(
        (
            e
            for e in reversed(events)
            if e.get("type") == "result" and e.get("session_id") == session
        ),
        {},
    )
    row.update(
        same_successful_native_session=bool(
            same and proc.returncode == 0 and not row.get("timeout")
        ),
        final_answer=visible[-1] if visible else "",
        cost_usd=final.get("total_cost_usd"),
        turns=final.get("num_turns"),
        tokens={k: v for k, v in final.get("usage", {}).items() if type(v) is int},
    )


def run(args, report, save):
    binary = args.binary.resolve()
    assert hashlib.sha256(binary.read_bytes()).hexdigest() == MAC
    version = sp.check_output(["claude", "--version"], text=True).strip()
    assert version.startswith("2.1.332 ")
    report["claude"] = version
    info = {}

    @contextmanager
    def setup(remote, root):
        sources = [
            HERE / "upstream.py",
            BENCH / "revision-review/lost-return/operation.py",
            BENCH / "revision-review/receiver.py",
            BENCH / "a2a/clarification_worker.py",
        ]
        for f in sources:
            remote("cat > " + shlex.quote(str(root / f.name)), input=f.read_text())

        def command(action, request=None):
            return json.loads(
                remote(
                    shlex.join(
                        ["python3", str(root / "upstream.py"), str(root), action]
                    ),
                    input=json.dumps(request),
                )
            )

        info.update(remote=root, command=command)
        report["onsite_calibration"] = command("init")
        verify.check_calibration(report["onsite_calibration"])
        call = shlex.join(["python3", str(root / "upstream.py"), str(root), "worker"])
        pid = remote(f"nohup {call} >{root}/worker.log 2>&1 </dev/null & echo $!")
        assert pid.isdecimal()
        try:
            yield
        finally:
            remote("kill " + pid + " 2>/dev/null || true")

    with ExitStack() as stack:
        _, _, local, linux = stack.enter_context(
            paired_devices(args.host, binary, None, receiver_setup=setup)
        )
        assert linux == LINUX
        key = secrets.token_hex(32)
        gateway = sp.Popen(
            [
                binary,
                "--home",
                local / "profile",
                "a2a",
                "--peer",
                "peer",
                "--listen",
                "127.0.0.1:0",
            ],
            env=dict(os.environ, HANDOFF_A2A_TOKEN=key),
            stderr=sp.PIPE,
            text=True,
        )
        stack.callback(gateway.stderr.close)
        stack.callback(stop, gateway)
        prefix = "Handoff A2A listening on "
        banner = next_line(gateway.stderr, 8)
        assert banner.startswith(prefix)
        business, methods = stack.enter_context(
            relay("http://" + banner[len(prefix) :])
        )
        bridge = local / "public-bridge.py"
        bridge.write_bytes(
            sp.check_output(
                ["git", "show", BRIDGE + ":adapters/remote_mcp.py"], cwd=HERE
            )
        )
        assert hashlib.sha256(bridge.read_bytes()).hexdigest() == SHA

        def cfg(arm, op):
            env = (
                {
                    "HANDOFF_AGENT_URL": business,
                    "HANDOFF_A2A_TOKEN": key,
                    "REVIEW_BRIDGE": str(bridge),
                }
                if arm == "handoff"
                else {
                    "REVIEW_HOST": args.host,
                    "REVIEW_REMOTE": str(info["remote"]),
                    "REVIEW_MASTER": str(local / "management"),
                }
            )
            return {
                "command": sys.executable,
                "args": [str(HERE / "tool.py")],
                "env": dict(env, REVIEW_ROUTE=arm, REVIEW_OP=op),
            }

        specs = [
            asyncio.run(manifest(cfg(arm, str(uuid.uuid4()))))
            for arm in ("ssh", "handoff")
        ]
        assert specs[0] == specs[1]
        report["tool_manifest"] = specs[0]
        for i, row in enumerate(report["assignments"]):
            op = str(uuid.uuid4())
            info["command"]("register", {"id": op, "revision": row["revision"]})
            project = local / ("project-" + str(i))
            project.mkdir()
            config = local / ("mcp-" + str(i) + ".json")
            with os.fdopen(
                os.open(config, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
            ) as f:
                json.dump({"mcpServers": {"remote": cfg(row["arm"], op)}}, f)
            row["dispatch"] = "started"
            save()
            offset = len(methods)
            try:
                native(row, project, config)
                row["dispatch"] = "finished"
            except Exception as err:  # noqa: BLE001 - retain each dispatch.
                row["error"] = type(err).__name__
            row["gateway_methods"] = methods[offset:]
            row["audit"] = info["command"]("audit", {"id": op})
            row["grade"] = verify.grade(row)
            save()
            print(row["arm"], row["revision"][:7], row["grade"]["passed"], flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", required=True)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    report = {
        "registration": REG,
        "mac_sha256": MAC,
        "linux_sha256": LINUX,
        "bridge_revision": BRIDGE,
        "bridge_sha256": SHA,
        "model": MODEL,
        "assignments": [
            {"revision": rev, "arm": arm, "dispatch": "undispatched"}
            for rev, arm in SCHEDULE
        ],
    }

    def save():
        temp = args.out.with_suffix(".partial")
        temp.write_text(json.dumps(report, indent=2) + "\n")
        os.replace(temp, args.out)

    with args.out.open("x"):
        pass
    save()
    try:
        run(args, report, save)
    except Exception as err:
        report["controller_error"] = type(err).__name__
        raise
    finally:
        save()
    verify.main(args.out)


if __name__ == "__main__":
    main()
