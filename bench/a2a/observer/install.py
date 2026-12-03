# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0", "a2a-sdk==1.4.0", "httpx==0.29.0"]
# ///
"""Cold-install the pinned read-only MCP connector on Linux and follow a Mac gateway task."""

import argparse
import asyncio
import hashlib
import json
import platform
import re
import secrets
import select
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from mcp import Client, MCPError, StdioServerParameters

HERE = Path(__file__).resolve().parent
sys.path.insert(1, str(HERE.parent))
from portable_start import command, live_source_matches, script_url

RUST_SHA = "fb608077b52a048dc74e79953fb5f687a9c3e983d274a397190a01ae04d1083c"


def emit(value):
    print(json.dumps(value), flush=True)


def source_digest(url):
    with urlopen(url, timeout=30) as source:
        return hashlib.sha256(source.read()).hexdigest()


async def linux():
    cfg = json.loads(sys.stdin.readline())
    private = Path.cwd().resolve()
    work = private / "empty-cwd"
    cache = private / "connector-cache"
    for p in (work, private / "temp"):
        p.mkdir()
    assert not list(work.iterdir()) and not cache.exists()
    uv = shutil.which("uv") or "/snap/bin/uv"
    connector = StdioServerParameters(
        command=uv,
        args=["run", "--script", cfg["url"], "--read-only"],
        cwd=work,
        env={
            "HANDOFF_AGENT_URL": cfg["base"],
            "HANDOFF_A2A_TOKEN": cfg["reader"],
            "UV_NO_CONFIG": "1",
            "UV_NO_ENV_FILE": "1",
            "UV_CACHE_DIR": str(cache),
            "UV_PYTHON": sys.executable,
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_DEFAULT_INDEX": "https://pypi.org/simple",
            "XDG_CONFIG_HOME": str(private / "config"),
            "XDG_DATA_HOME": str(private / "data"),
            "TMPDIR": str(private / "temp"),
            "PYTHONNOUSERSITE": "1",
        },
    )
    download = await asyncio.to_thread(source_digest, cfg["url"])
    assert download == cfg["source_sha256"]
    async with Client(connector, read_timeout_seconds=30) as client:
        names = [t.name for t in (await client.list_tools()).tools]
        emit(
            {
                "os": platform.system(),
                "python": platform.python_version(),
                "uv": await asyncio.to_thread(command, uv, "--version"),
                "tools": names,
                "protocol": client.protocol_version,
                "download_sha256": download,
                "empty_workdir": True,
                "empty_connector_cache": True,
                "executed_source_sha256_matches": live_source_matches(
                    private, cfg["source_sha256"]
                ),
            }
        )
        for line in sys.stdin:
            op = json.loads(line)
            if op["name"] == "a2a_ask":
                try:
                    response = await client.session.call_tool(
                        op["name"], op["arguments"]
                    )
                except MCPError as exc:
                    emit(
                        {
                            "rejected": True,
                            "error_category": "MCPError",
                            "code": exc.error.code,
                            "mentions_unknown_tool": "tool" in str(exc).lower()
                            and any(
                                w in str(exc).lower()
                                for w in (
                                    "unknown",
                                    "not found",
                                    "does not exist",
                                    "unrecognized",
                                )
                            ),
                        }
                    )
                else:
                    msg = " ".join(
                        getattr(c, "text", "") for c in response.content
                    ).lower()
                    emit(
                        {
                            "rejected": response.is_error,
                            "error_category": "tool_result",
                            "mentions_unknown_tool": "tool" in msg
                            and any(
                                w in msg
                                for w in (
                                    "unknown",
                                    "not found",
                                    "does not exist",
                                    "unrecognized",
                                )
                            ),
                        }
                    )
            else:
                reply = await client.call_tool(op["name"], op["arguments"])
                if reply.is_error:
                    raise ValueError("status tool error")
                emit(reply.structured_content or json.loads(reply.content[0].text))


@contextmanager
def remote_host(alias, base, cfg):
    ssh = [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=8",
    ]

    def command(line, **kw):
        return subprocess.check_output(
            [*ssh, alias, line], text=True, timeout=45, **kw
        ).strip()

    path = Path(command('mktemp -d "$HOME"/handoff-view-XXXXXXXX'))
    assert path.is_absolute() and re.fullmatch("handoff-view-[A-Za-z0-9]+", path.name)
    with ExitStack() as stack:
        stack.callback(command, shlex.join(["rm", "-rf", "--", str(path)]))
        for file in (HERE / "install.py", HERE.parent / "portable_start.py"):
            command(
                "cat > " + shlex.quote(str(path / file.name)), input=file.read_text()
            )
        port = urlsplit(base).port
        uv = command('command -v uv || printf %s "$HOME/.local/bin/uv"')
        start = (
            "cd "
            + shlex.quote(str(path))
            + " && "
            + shlex.join(
                [
                    "env",
                    "UV_CACHE_DIR=" + str(path / "host-dependencies"),
                    uv,
                    "run",
                    "--no-config",
                    "--no-project",
                    "--no-python-downloads",
                    "--python",
                    "3.12",
                    "--with",
                    "mcp==2.3.0",
                    "python",
                    "-u",
                    str(path / "install.py"),
                    "--linux",
                ]
            )
        )
        proc = subprocess.Popen(
            [
                *ssh,
                "-o",
                "ControlPath=none",
                "-o",
                "ExitOnForwardFailure=yes",
                "-R",
                f"127.0.0.1:{port}:127.0.0.1:{port}",
                alias,
                start,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

        def close():
            proc.stdin.close()
            try:
                proc.wait(8)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(5)
            proc.stdout.close()

        stack.callback(close)

        def rpc(args):
            proc.stdin.write(json.dumps(args) + "\n")
            proc.stdin.flush()
            if not select.select([proc.stdout], [], [], 180)[0]:
                raise TimeoutError("Linux host startup or operation")
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError("Linux host ended before result")
            return json.loads(line)

        yield rpc({**cfg, "base": base}), rpc


def verify(r):
    root, ctx = r["task_id"], r["context_id"]
    a, b = r["paused"], r["terminal"]
    assert a["id"] == b["id"] == root and a["contextId"] == b["contextId"] == ctx
    assert (
        a["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        and b["status"]["state"] == "TASK_STATE_COMPLETED"
    )
    q = r["question_oracle"]
    assert (
        q == a["status"]["message"]
        and q["role"] == "ROLE_AGENT"
        and q["parts"] == [{"text": "Choose amber or teal for " + r["record"] + "."}]
    )
    assert a["history"] == [{**r["root_message"], "taskId": root, "contextId": ctx}, q]
    assert b["history"] == [*a["history"], r["owner_message"]]
    assert (
        r["before_local_rejection"] == r["after_local_rejection"]
        and r["before_terminal_read"] == r["after_terminal_read"]
    )
    (paused,) = r["after_local_rejection"]
    (done,) = r["after_terminal_read"]
    assert (
        paused["task"] == done["task"] == root
        and paused["tag"] == done["tag"] == r["record"]
    )
    assert (
        paused["opens"] == done["opens"] == 1
        and paused["effects"] == paused["continuations"] == 0
    )
    assert done["effects"] == done["continuations"] == 1 and done["selected"] == "teal"
    assert done["answer"] == done["committed"] == paused["teal"] == done["teal"]
    assert b["artifacts"] == [
        {"artifactId": root, "name": "Reply", "parts": [{"text": done["teal"]}]}
    ]
    assert r["host"]["os"] == "Linux" and r["host"]["tools"] == ["a2a_status"]
    assert (
        r["host"]["download_sha256"] == r["source_sha256"]
        and r["host"]["executed_source_sha256_matches"]
    )
    assert r["host"]["empty_workdir"] and r["host"]["empty_connector_cache"]
    assert (
        r["hidden_tool_call"]["rejected"]
        and r["hidden_tool_call"]["mentions_unknown_tool"]
    )
    assert r["traffic"]["hidden_tool_call"] == [] and r["traffic"]["terminal"] == [
        "GetTask"
    ]
    assert sorted(r["traffic"]["startup"] + r["traffic"]["paused"]) == [
        "GetTask",
        "card",
    ]


def run(args, report):
    import run as device
    from single_call import relay

    assert device.digest(args.binary) == RUST_SHA
    writer, reader = secrets.token_hex(32), secrets.token_hex(32)
    assert writer != reader
    with device.service(args.host, args.binary, writer, reader, "native_reader") as (
        up,
        _,
        control,
    ):
        tag = secrets.token_hex(8)
        first = device.message("record-" + tag)
        started = device.send(up, writer, "SendMessage", first, immediate=True)[
            "responses"
        ][0]["result"]["task"]
        root, ctx = started["id"], started["contextId"]
        control["release"](tag)
        deadline = time.monotonic() + 30
        while True:
            observation = device.read(up, writer, {"id": root})
            if observation["status"]["state"] == "TASK_STATE_INPUT_REQUIRED":
                break
            if time.monotonic() > deadline:
                raise TimeoutError("question")
            time.sleep(0.12)
        report.update(
            record=tag,
            task_id=root,
            context_id=ctx,
            root_message=first,
            question_oracle=observation["status"]["message"],
        )
        with relay(up.removesuffix("/a2a")) as (base, traffic):
            cfg = {"url": report["url"], "reader": reader, "source_sha256": args.sha256}
            with remote_host(args.host, base, cfg) as (boot, op):
                report["host"] = boot
                report["traffic"] = {"startup": traffic.copy()}

                def observed(stage, name, arguments):
                    count = len(traffic)
                    report[stage] = op({"name": name, "arguments": arguments})
                    report["traffic"][stage] = traffic[count:]

                observed("paused", "a2a_status", {"task_id": root, "history_length": 2})
                report["before_local_rejection"] = control["ledger"](tag)
                bad = device.message("amber", root, ctx)
                observed(
                    "hidden_tool_call",
                    "a2a_ask",
                    {
                        "task_id": root,
                        "context_id": ctx,
                        "message_id": bad["messageId"],
                        "text": "amber",
                    },
                )
                report["after_local_rejection"] = control["ledger"](tag)
                ans = device.message("teal", root, ctx)
                report["owner_message"] = ans
                device.send(up, writer, "SendMessage", ans)
                device.ready(up, writer, root)
                report["before_terminal_read"] = control["ledger"](tag)
                observed(
                    "terminal", "a2a_status", {"task_id": root, "history_length": 3}
                )
                report["after_terminal_read"] = control["ledger"](tag)
    verify(report)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    opts = parser.parse_args()
    assert re.fullmatch("[a-f0-9]{40}", opts.commit) and re.fullmatch(
        "[a-f0-9]{64}", opts.sha256
    )
    assert re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", opts.host)
    report = {
        "url": script_url(opts.commit),
        "source_sha256": opts.sha256,
        "rust_sha256": RUST_SHA,
        "writer": "Mac",
        "viewer": "Linux",
        "worker": "Linux",
        "passed": False,
    }
    with opts.out.open("x") as f:
        try:
            run(opts, report)
            report["passed"] = True
        except Exception as err:
            report["error_type"] = type(err).__name__
            raise
        finally:
            json.dump(report, f, indent=2)
            f.write("\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["--linux"]:
        asyncio.run(linux())
    elif len(sys.argv) == 3 and sys.argv[1] == "--verify":
        verify(json.loads(Path(sys.argv[2]).read_text()))
        print("Verified Linux installation, tool rejection, history and receipt.")
    else:
        main()
