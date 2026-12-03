# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""Run a public, commit-pinned MCP script from a clean directory and cache."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.request import urlopen

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[2]
COMMIT = "c3eee7bc65eb60d677cb1e23933808dae35fa261"
SOURCE = "adapters/remote_mcp.py"

def script_url(commit):
    return f"https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/{commit}/{SOURCE}"


URL = script_url(COMMIT)


def command(*args):
    return subprocess.check_output(args, text=True, timeout=10).strip()


def live_source_matches(private_dir, digest):
    # Inspect only this driver's descendants and only files inside its own
    # temporary directory. Never include process arguments in the public report.
    pending = [os.getpid()]
    inspected = set(pending)
    while pending:
        children = subprocess.run(
            ["pgrep", "-P", str(pending.pop())],
            check=False,
            capture_output=True,
            text=True,
        ).stdout.split()
        for pid in map(int, children):
            if pid in inspected:
                continue
            inspected.add(pid)
            pending.append(pid)
            cmd = subprocess.run(
                ["ps", "-p", str(pid), "-o", "command="],
                check=False,
                capture_output=True,
                text=True,
            ).stdout
            for arg in shlex.split(cmd):
                if not arg.startswith("/") or not arg.endswith(".py"):
                    continue
                path = Path(arg).resolve()
                if (
                    path.is_relative_to(private_dir)
                    and path.is_file()
                    and hashlib.sha256(path.read_bytes()).hexdigest() == digest
                ):
                    return True
    return False


async def launch(row, scratch, uv, python, digest, url):
    cwd = scratch / row["launch"]
    cwd.mkdir()
    cache = scratch / "cache"
    row["uv_cache_empty"] = not cache.exists() or not any(cache.iterdir())
    row["working_directory_empty"] = not any(cwd.iterdir())
    started = time.perf_counter()
    agent = await asyncio.create_subprocess_exec(
        "node",
        scratch / "fixture" / "agent.mjs",
        cwd=scratch / "fixture",
        env={"PATH": os.environ["PATH"]},
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        endpoint = (
            (await asyncio.wait_for(agent.stdout.readline(), 10)).decode().strip()
        )
        if not endpoint.startswith("http://127.0.0.1:"):
            raise RuntimeError("independent fixture unavailable")
        server = StdioServerParameters(
            command=uv,
            args=["run", "--script", url],
            cwd=cwd,
            env={
                "HANDOFF_AGENT_URL": endpoint,
                "UV_CACHE_DIR": str(cache),
                "UV_PYTHON": python,
                "UV_PYTHON_DOWNLOADS": "never",
                "UV_NO_CONFIG": "1",
                "UV_DEFAULT_INDEX": "https://pypi.org/simple",
                "UV_NO_ENV_FILE": "1",
                "XDG_DATA_HOME": str(scratch / "data"),
                "XDG_CONFIG_HOME": str(scratch / "config"),
                "TMPDIR": str(scratch / "temp"),
                "PYTHONNOUSERSITE": "1",
            },
        )
        uv_started = time.perf_counter()
        row["uv_launch_attempted"] = True
        async with Client(server) as client:
            row["mcp_protocol"] = client.protocol_version
            row["tools"] = sorted(t.name for t in (await client.list_tools()).tools)
            if row["tools"] != ["a2a_ask", "a2a_status"]:
                raise AssertionError("unexpected tools")
            value = secrets.token_hex(16)
            result = await client.call_tool(
                "a2a_ask", {"text": value, "message_id": str(uuid.uuid4())}
            )
            if result.is_error:
                raise RuntimeError("tool reported an error")
            payload = result.structured_content or json.loads(result.content[0].text)
            row["exact_echo"] = payload["message"]["parts"] == [
                {"text": "Independent agent received " + value}
            ]
            if not row["exact_echo"]:
                raise AssertionError("incorrect JS agent response")
            verified = time.perf_counter()
            row["fixture_through_reply_s"] = round(verified - started, 4)
            row["uv_through_reply_s"] = round(verified - uv_started, 4)
            row["executed_source_sha256_matches"] = live_source_matches(scratch, digest)
            row["passed"] = True
    finally:
        if agent.returncode is None:
            agent.terminate()
        await agent.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--node-dir",
        type=Path,
        required=True,
        help="Directory with the installed independent SDK fixture's node_modules",
    )
    parser.add_argument(
        "--python",
        type=Path,
        required=True,
        help="Absolute path to preinstalled system Python 3.11+",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", default=COMMIT, help="Full public Git commit ID")
    opts = parser.parse_args()
    if opts.output.exists() or not opts.python.is_absolute():
        parser.error("use a fresh output path and an absolute Python executable")
    if not re.fullmatch(r"[0-9a-f]{40}", opts.commit):
        parser.error("--commit requires a full lowercase Git commit ID")
    url = script_url(opts.commit)
    rows = [
        {"launch": arm, "uv_launch_attempted": False, "passed": False}
        for arm in ("cold", "warm")
    ]
    report = {
        "url": url,
        "commit": opts.commit,
        "assignments": rows,
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
    }

    def save():
        temp = opts.output.with_suffix(opts.output.suffix + ".part")
        temp.write_text(json.dumps(report, indent=2) + "\n")
        temp.replace(opts.output)

    save()
    try:
        uv = shutil.which("uv")
        if uv is None:
            raise FileNotFoundError("uv")
        python = str(opts.python)
        modules = opts.node_dir.resolve() / "node_modules"
        report.update(
            uv=command(uv, "--version"),
            python=command(python, "--version"),
            node=command("node", "--version"),
            js_sdk=json.loads((modules / "@a2a-js/sdk/package.json").read_bytes())[
                "version"
            ],
        )
        original = subprocess.check_output(
            ["git", "-C", ROOT, "show", f"{opts.commit}:{SOURCE}"], timeout=10
        )
        digest = hashlib.sha256(original).hexdigest()
        with urlopen(url, timeout=20) as response:
            if (
                response.geturl() != url
                or hashlib.sha256(response.read()).hexdigest() != digest
            ):
                raise RuntimeError("pinned public script digest mismatch")
        report["verified_source_sha256"] = digest
        save()
        with tempfile.TemporaryDirectory(prefix="handoff-uv-start-", dir="/tmp") as tmp:
            scratch = Path(tmp).resolve()
            (scratch / "temp").mkdir()
            fixture = scratch / "fixture"
            fixture.mkdir()
            (fixture / "node_modules").symlink_to(modules, target_is_directory=True)
            shutil.copyfile(ROOT / "tests/a2a_agent.mjs", fixture / "agent.mjs")
            for row in rows:
                try:
                    asyncio.run(
                        asyncio.wait_for(
                            launch(row, scratch, uv, python, digest, url), 150
                        )
                    )
                except Exception as exc:
                    row["error"] = type(exc).__name__
                    raise
                finally:
                    save()
                print(
                    row["launch"],
                    row["passed"],
                    row.get("fixture_through_reply_s"),
                    flush=True,
                )
    except Exception as exc:
        report["error"] = type(exc).__name__
        save()
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
