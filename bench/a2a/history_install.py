# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0"]
# ///
"""Exercise a pinned public bridge across three fresh local MCP host processes.

From a workspace with this harness, uv and Python 3.11+, run
uv run --script bench/a2a/history_install.py --binary PATH --output NEW.json
with a history-capable Handoff executable. The connector installs directly
from the public URL. Each host starts in an empty directory on this machine.
"""

import argparse
import asyncio
import hashlib
import json
import platform
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path
from urllib.request import urlopen

from mcp import Client, StdioServerParameters
from portable_start import ROOT, command, live_source_matches, script_url

sys.path.insert(0, str(ROOT / "tests"))
from a2a_turns import local_pair, stop, uid

COMMIT = "b4bf802915cfd92731ca366aef20c106c8fd03fc"
SOURCE_SHA = "ea637436e3bc58054d31eb2daacaf6ab5ef3d19470b761a0398f35368625da50"
URL = script_url(COMMIT)


async def host(cfg):
    scratch = Path(cfg["scratch"])
    cwd = Path.cwd()
    assert not any(cwd.iterdir())
    cache = scratch / "cache"
    proof = {
        "empty_cwd": True,
        "empty_uv_cache": not cache.exists() or not any(cache.iterdir()),
    }
    spec = StdioServerParameters(
        command="uv",
        args=["run", "--script", URL],
        cwd=cwd,
        env={
            "HANDOFF_AGENT_URL": cfg["endpoint"][0].removesuffix("/a2a"),
            "HANDOFF_A2A_TOKEN": cfg["endpoint"][1],
            "UV_CACHE_DIR": str(cache),
            "UV_PYTHON": cfg["python"],
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_NO_CONFIG": "1",
            "UV_NO_ENV_FILE": "1",
            "UV_DEFAULT_INDEX": "https://pypi.org/simple",
            "PYTHONNOUSERSITE": "1",
            "XDG_CONFIG_HOME": str(scratch / "config"),
            "XDG_DATA_HOME": str(scratch / "data"),
            "TMPDIR": str(scratch / "temp"),
        },
    )
    results = []
    async with Client(spec) as client:
        tool = next(
            t for t in (await client.list_tools()).tools if t.name == "a2a_status"
        )
        assert "history_length" in tool.input_schema["properties"]
        proof["mcp_revision"] = client.protocol_version
        proof["live_public_source_sha256_matches"] = live_source_matches(
            scratch, SOURCE_SHA
        )
        assert proof["live_public_source_sha256_matches"]
        for op in cfg["calls"]:
            args = op["arguments"].copy()
            if op.get("use_observed_question"):
                args["expected_question_id"] = results[-1]["status"]["message"][
                    "messageId"
                ]
            response = await client.call_tool(op["name"], args)
            assert not response.is_error, "tool returned an error"
            results.append(
                response.structured_content or json.loads(response.content[0].text)
            )
    return {"proof": proof, "results": results}


def receiver_counts(db):
    queries = {
        "asks": "SELECT count(*) FROM incoming WHERE json_extract(body,'$.kind')='ask'",
        "completed_claims": "SELECT count(*) FROM worker_claims WHERE state='completed'",
        "responses": "SELECT count(*) FROM outgoing WHERE json_extract(body,'$.kind') IN ('turn_status','reply')",
    }
    return {k: db.execute(q).fetchone()[0] for k, q in queries.items()}


def run(binary, python, report, scratch, stack):
    pair = local_pair(binary, None, scratch, stack)
    gateway, endpoint = pair.gateway(binary)

    def boot(name, calls):
        row = {"stage": name, "passed": False}
        report["hosts"].append(row)
        cwd = scratch / name
        cwd.mkdir()
        cfg = {
            "scratch": str(scratch),
            "endpoint": endpoint,
            "calls": calls,
            "python": python,
        }
        raw = subprocess.check_output(
            [sys.executable, str(Path(__file__).resolve()), "--host"],
            input=json.dumps(cfg),
            text=True,
            cwd=cwd,
            timeout=120,
        )
        result = json.loads(raw)
        row.update(result["proof"], tool_calls=[c["name"] for c in calls])
        return row, result["results"]

    def ask(text, mid, **kwargs):
        return {
            "name": "a2a_ask",
            "arguments": {"text": text, "message_id": mid, **kwargs},
        }

    def status(root, limit):
        args = {"task_id": root}
        if limit is not None:
            args["history_length"] = limit
        return {"name": "a2a_status", "arguments": args}

    def finish_once(turn, claim, text, *flags):
        result = pair.cli(
            scratch / "dest",
            "worker",
            "--peer",
            "origin",
            "--name",
            "receiver",
            "complete",
            claim,
            text,
            *flags,
        )
        assert result["request_id"] == turn and result["state"] == "completed"
        pair.cli(scratch / "origin", "collect", turn)
        return result["reply_id"]

    start = "Review synthetic record " + secrets.token_hex(5)
    first, answer = uid(), uid()
    question, choice = "Archive or retain this record?", "retain"
    row, (created,) = boot("start", [ask(start, first)])
    root, context = created["task"]["id"], created["task"]["contextId"]
    turn, claim = pair.receive(start, root=root)
    qid = finish_once(turn, claim, question, "--state", "input-required")
    row["passed"] = True
    row, (paused, continued) = boot(
        "reopen",
        [
            status(root, 3),
            dict(
                ask(choice, answer, task_id=root, context_id=context),
                use_observed_question=True,
            ),
        ],
    )

    expected = [
        {
            "messageId": m,
            "role": role,
            "taskId": root,
            "contextId": context,
            "parts": [{"text": text}],
        }
        for m, role, text in (
            (first, "ROLE_USER", start),
            (qid, "ROLE_AGENT", question),
            (answer, "ROLE_USER", choice),
        )
    ]
    assert (
        paused["history"] == expected[:2] and paused["status"]["message"] == expected[1]
    )
    assert paused["id"] == root and paused["contextId"] == context
    assert continued["task"]["id"] == root and continued["task"]["contextId"] == context
    turn, claim = pair.receive(choice, root=root, parent=root)
    ticket = "receipt-" + secrets.token_hex(12)
    finish_once(turn, claim, ticket)
    row.update(passed=True, history_ids=[m["messageId"] for m in paused["history"]])

    # The read-only host receives only the known root and endpoint; all message
    # and artifact expectations are checked separately by this controller.
    stop(gateway)
    _, endpoint = pair.gateway(binary)
    db_path = (scratch / "dest/state.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(db_path, uri=True)) as db:
        before = receiver_counts(db)
        stamp = db.execute("PRAGMA data_version").fetchone()[0]
        limits = [0, 1, 3, None]
        row, returned = boot("read", [status(root, n) for n in limits])
        for limit, task in zip(limits, returned, strict=True):
            assert task["id"] == root and task["contextId"] == context
            assert task["status"]["state"] == "TASK_STATE_COMPLETED"
            assert task["artifacts"] == [
                {"artifactId": root, "name": "Reply", "parts": [{"text": ticket}]}
            ]
            assert task.get("history", []) == (expected[-limit:] if limit else [])
        after = receiver_counts(db)
        unchanged = stamp == db.execute("PRAGMA data_version").fetchone()[0]
    assert (
        before == after == {"asks": 2, "completed_claims": 2, "responses": 2}
        and unchanged
    )
    assert len(pair.seen) == 2
    row.update(
        passed=True,
        limits=limits,
        history_ids=[[m["messageId"] for m in t.get("history", [])] for t in returned],
        exact_terminal_artifacts=len(returned),
    )
    report.update(
        task_id=root,
        context_id=context,
        original_user_id=first,
        original_question_id=qid,
        original_answer_id=answer,
        artifact_sha256=hashlib.sha256(ticket.encode()).hexdigest(),
        receiver_before=before,
        receiver_after=after,
        receiver_data_version_unchanged=unchanged,
        gateway_restarted_before_terminal_reads=True,
        passed=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python", type=Path, default=Path(sys.executable).resolve())
    args = parser.parse_args()
    binary = args.binary.resolve()
    python = str(args.python.resolve())
    report = {
        "topology": "one machine, local synthetic worker and three separate stdio client and bridge processes",
        "url": URL,
        "source_sha256": SOURCE_SHA,
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "os": platform.system(),
        "python": command(python, "--version"),
        "uv": command("uv", "--version"),
        "hosts": [],
        "passed": False,
    }
    with args.output.open("x") as fh:
        try:
            with urlopen(URL, timeout=20) as r:
                assert (
                    r.geturl() == URL
                    and hashlib.sha256(r.read()).hexdigest() == SOURCE_SHA
                )
            with (
                tempfile.TemporaryDirectory(prefix="hh-", dir="/tmp") as t,
                ExitStack() as cleanup,
            ):
                scratch = Path(t).resolve()
                (scratch / "temp").mkdir()
                run(binary, python, report, scratch, cleanup)
        except Exception as exc:
            report["error_type"] = type(exc).__name__
            raise
        finally:
            json.dump(report, fh, indent=2)
            fh.write("\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["--host"]:
        print(json.dumps(asyncio.run(host(json.load(sys.stdin)))))
    else:
        main()
