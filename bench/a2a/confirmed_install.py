# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Launch a pinned public connector twice from empty directories and validate the application receipt."""

import argparse
import asyncio
import gzip
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess as sp
import sys
import tempfile
import threading
import time
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

from mcp import Client, StdioServerParameters, types
from mcp.shared.exceptions import MCPError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from confirmed_choices import App, read
from remote_picker import task

PROJECT = "handoff-confirmed-choices"
REPO = "https://github.com/AvichalDwivedi2205/handoff.git"
MODULES = ("confirmed_choices.py", "remote_mcp.py", "remote_picker.py")


class TicketApp(App):
    """Keep the fixture's completed receipt value on the HTTP provider side."""

    def respond(self, val):
        if self.server.effects:
            selected = self.server.effects[-1][2]
            self.server.task["artifacts"][0]["parts"][0]["text"] = self.server.tickets[
                selected
            ]
        super().respond(val)


def verify(condition, label):
    if not condition:
        raise ValueError(label)


def source_identity(cache, revision):
    expected = {
        name: hashlib.sha256(
            sp.check_output(["git", "-C", ROOT, "show", revision + ":adapters/" + name])
        ).hexdigest()
        for name in MODULES
    }
    for dist in cache.rglob("handoff_confirmed_choices-*.dist-info"):
        root = dist.parent
        if root.name != "site-packages":
            continue
        if (
            not all((root / name).is_file() for name in MODULES)
            or not (dist / "RECORD").is_file()
        ):
            continue
        installed = {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in MODULES
        }
        if expected != installed:
            continue
        provenance = dist / "direct_url.json"
        if provenance.is_file():
            u = json.loads(provenance.read_text())
            vcs = u.get("vcs_info", {})
            return {
                "module_sha256": installed,
                "matches_pinned_modules": True,
                "recorded_commit": vcs.get("commit_id"),
                "recorded_subdirectory": u.get("subdirectory"),
            }
        return {"module_sha256": installed, "matches_pinned_modules": True}
    return {"matches_pinned_modules": False}


async def exercise(url, working, cache, tools_dir, uv, row):
    uid = str(uuid.uuid4())
    challenge = secrets.token_hex(12)
    choices = ["amber", "teal"]
    with ThreadingHTTPServer(("127.0.0.1", 0), TicketApp) as app:
        app.url = f"http://127.0.0.1:{app.server_port}"
        app.task = task()
        note = app.task["status"]["message"]
        note["messageId"] = uid
        note["parts"][0]["text"] = "Choose a destination for " + challenge + "."
        app.trace, app.token = [], None
        app.effects, app.sends, app.starts = [], [], []
        app.advertise = app.echo = True
        app.drop = None
        app.race = False
        app.tickets = {c: secrets.token_hex(20) for c in choices}
        thread = threading.Thread(
            target=app.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        try:
            env = {
                "HANDOFF_AGENT_URL": app.url,
                "HANDOFF_CHOICES_JSON": json.dumps(choices),
                "UV_CACHE_DIR": str(cache),
                "UV_TOOL_DIR": str(tools_dir),
                "UV_NO_CONFIG": "1",
                "UV_PYTHON_DOWNLOADS": "never",
                "UV_PYTHON": sys._base_executable,
                "UV_DEFAULT_INDEX": "https://pypi.org/simple",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
            }
            if row["mode"] == "warm":
                env["UV_OFFLINE"] = "1"
            args = ["tool", "run", "--from", url, PROJECT]
            server = StdioServerParameters(command=uv, args=args, cwd=working, env=env)
            seen = []

            async def confirm(_, request):
                schema = request.requested_schema
                seen.append(
                    request.message == note["parts"][0]["text"]
                    and schema.get("required") == ["choice"]
                    and schema.get("properties")
                    == {"choice": {"type": "string", "enum": choices}}
                    and not app.effects
                )
                return types.ElicitResult(action="accept", content={"choice": "teal"})

            started = time.monotonic()
            async with Client(server, elicitation_callback=confirm) as c:
                tools = {
                    t.name: t.input_schema.get("properties", {})
                    for t in (await c.list_tools()).tools
                }
                row["seconds_to_tools"] = round(time.monotonic() - started, 3)
                row["tools_discovered"] = set(tools) == {
                    "a2a_start",
                    "a2a_status",
                    "a2a_confirm_choice",
                } and set(tools.get("a2a_confirm_choice", {})) == {
                    "task_id",
                    "context_id",
                }
                verify(row["tools_discovered"], "unexpected tool surface")
                request_id = str(uuid.uuid4())
                first = read(
                    await c.call_tool(
                        "a2a_start", {"text": challenge, "message_id": request_id}
                    )
                )["task"]
                msg = first["status"]["message"]
                verify(
                    first["id"] == "task"
                    and first["contextId"] == "ctx"
                    and msg["messageId"] == uid
                    and msg["parts"][0]["text"] == note["parts"][0]["text"],
                    "challenge mismatch",
                )
                response = read(
                    await c.call_tool(
                        "a2a_confirm_choice",
                        {"task_id": first["id"], "context_id": first["contextId"]},
                    )
                )
                final = response["result"]["task"]
                row["seconds_to_receipt"] = round(time.monotonic() - started, 3)
                row["form_ok"] = seen == [True]
                row["effect_count"] = len(app.effects)
                row["effect_bound"] = (
                    len(app.starts) == 1
                    and app.starts[0]["messageId"] == request_id
                    and app.starts[0]["parts"][0]["text"] == challenge
                    and app.effects == [(response["message_id"], uid, "teal")]
                )
                row["receipt_matches"] = (
                    response["action"] == "submitted"
                    and response["question_id"] == uid
                    and final["id"] == "task"
                    and final["contextId"] == "ctx"
                    and final["status"]["state"] == "TASK_STATE_COMPLETED"
                    and final["artifacts"][0]["parts"]
                    == [{"text": app.tickets["teal"]}]
                )
                verify(
                    row["form_ok"] and row["effect_bound"] and row["receipt_matches"],
                    "wrong form, effect or receipt",
                )
        finally:
            app.shutdown()
            thread.join()


def fail_types(error):
    if isinstance(error, BaseExceptionGroup):
        return [name for item in error.exceptions for name in fail_types(item)]
    return [type(error).__name__]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--revision", required=True)
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", opts.revision) or opts.output.exists():
        p.error("expected a full commit hash and a fresh output path")
    uv = shutil.which("uv")
    if not uv:
        p.error("uv is required")
    source = f"{PROJECT} @ git+{REPO}@{opts.revision}#subdirectory=adapters"
    rows = [{"mode": m, "passed": False} for m in ("cold", "warm")]
    report = {
        "revision": opts.revision,
        "source": source,
        "uv": sp.check_output([uv, "--version"], text=True).strip(),
        "python": sys.version.split()[0],
        "assignments": rows,
    }

    def save():
        raw = (json.dumps(report, indent=2) + "\n").encode()
        temp = opts.output.with_suffix(opts.output.suffix + ".part")
        temp.write_bytes(
            gzip.compress(raw, mtime=0) if opts.output.suffix == ".gz" else raw
        )
        temp.replace(opts.output)

    save()
    with tempfile.TemporaryDirectory(prefix="handoff-confirmed-uv-") as path:
        root = Path(path)
        cache = root / "cache"
        cache.mkdir()
        for row in rows:
            work = root / row["mode"]
            work.mkdir()
            row["empty_working_dir"] = not any(work.iterdir())
            row["cache_initially_empty"] = not any(cache.iterdir())
            row["uv_offline"] = row["mode"] == "warm"
            try:
                verify(row["empty_working_dir"], "working directory contaminated")
                asyncio.run(
                    asyncio.wait_for(
                        exercise(source, work, cache, root / "tools", uv, row), 180
                    )
                )
                identity = source_identity(cache, opts.revision)
                row["source_verified"] = (
                    identity["matches_pinned_modules"]
                    and identity.get("recorded_commit", opts.revision) == opts.revision
                )
                row["provenance"] = identity
                verify(
                    row["source_verified"],
                    "could not match cached distribution to revision",
                )
                row["passed"] = True
            except (
                OSError,
                ValueError,
                KeyError,
                AssertionError,
                MCPError,
                RuntimeError,
                ExceptionGroup,
                sp.SubprocessError,
            ) as exc:
                row["errors"] = fail_types(exc)
            save()
            print(
                row["mode"],
                row["passed"],
                row.get("seconds_to_tools"),
                row.get("seconds_to_receipt"),
                row.get("errors"),
                flush=True,
            )
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    sys.exit(main())
