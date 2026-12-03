# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "httpx==0.29.0", "mcp==2.3.0"]
# ///
"""Run two official SDK scheduling applications on the same Mac–Linux route."""

import argparse
import asyncio
import hashlib
import json
import secrets
import time
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from a2a.utils.errors import UnsupportedOperationError
from clarification import direct, peer
from question_binding_device import artifact_matches, question

HERE = Path(__file__).resolve().parent
STALE = "Scheduling application rejected a stale question."


async def assignment(row, base, token, audit):
    tag = secrets.token_hex(8)
    prompt = f"Choose amber or teal for {tag}."
    guarded = row["arm"] == "application_cas"
    root_task = await direct(base, token, text=f"record-{tag}", mid=str(uuid4()))
    route = root_task["id"], root_task["contextId"]
    q1 = question(root_task, *route, prompt)

    async def decide(choice, expected):
        text = (
            json.dumps({"expectedQuestionMessageId": expected, "choice": choice})
            if guarded
            else choice
        )
        try:
            result = await direct(
                base,
                token,
                text=text,
                mid=str(uuid4()),
                task=route[0],
                context=route[1],
            )
        except UnsupportedOperationError as e:
            if e.message == STALE:
                return "stale_question", None
            if "is in a terminal state" in e.message:
                return "closed_task", None
            raise
        return "accepted", result

    async def ledger():
        records = await asyncio.to_thread(audit, {"op": "audit", "tag": tag})
        assert (
            len(records) == 1 and (records[0]["task"], records[0]["context"]) == route
        ), "receiver root mismatch"
        return records[0]

    assert question(await direct(base, token, task=route[0]), *route, prompt) == q1, (
        "second writer missed Q1"
    )
    accepted, next_task = await decide("ask again", q1)
    assert accepted == "accepted", "first answer rejected"
    q2 = question(next_task, *route, prompt)
    before = await ledger()
    row.update(
        distinct_questions_same_text=q1 != q2,
        before_calls=before["model_calls"],
        before_effects=before["effects"],
    )
    assert q1 != q2 and before["model_calls"] == before["effects"] == 0, (
        "invalid second question"
    )
    row["restarted"] = (await asyncio.to_thread(audit, {"op": "restart"}))["restarted"]
    assert (
        row["restarted"]
        and question(await direct(base, token, task=route[0]), *route, prompt) == q2
    ), "lost question after restart"

    stale, desired = row["stale_choice"], row["current_choice"]
    outcome, report = await decide(stale, q1)
    after = await ledger()
    snapshot = await direct(base, token, task=route[0])
    row.update(
        stale_result=outcome,
        after_stale_calls=after["model_calls"],
        after_stale_effects=after["effects"],
        q2_still_open=snapshot["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        and question(snapshot, *route, prompt) == q2,
        stale_selection_committed=after["selected"] == stale
        and after["committed"] == after[stale]
        and after["effects"] == 1
        and artifact_matches(report, route, after[stale])
        and artifact_matches(snapshot, route, after[stale]),
    )
    outcome, report = await decide(desired, q2)
    final = await direct(base, token, task=route[0])
    saved = await ledger()
    row.update(
        current_result=outcome,
        final_state=final["status"]["state"],
        effects=saved["effects"],
        calls=saved["model_calls"],
        current_selection_committed=saved["selected"] == desired
        and saved["committed"] == saved[desired]
        and saved["effects"] == saved["model_calls"] == 1
        and saved["declined"] == 0
        and artifact_matches(report, route, saved[desired])
        and artifact_matches(final, route, saved[desired]),
    )
    row["safe_resolution"] = (
        row["stale_result"] == "stale_question"
        and row["q2_still_open"]
        and row["after_stale_calls"] == row["after_stale_effects"] == 0
        and row["current_selection_committed"]
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--sdk-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    opts = parser.parse_args()
    if opts.output.exists():
        parser.error("expected a new results file")
    rows = []
    for block in range(1, 5):
        arms = (
            ("ordinary", "application_cas")
            if block % 2
            else ("application_cas", "ordinary")
        )
        choices = ("amber", "teal") if block % 2 else ("teal", "amber")
        rows.extend(
            {
                "block": block,
                "arm": arm,
                "stale_choice": choices[0],
                "current_choice": choices[1],
                "status": "registered",
                "safe_resolution": False,
            }
            for arm in arms
        )
    remote_files = (
        "clarification_host.py",
        "clarification_agent.mjs",
        "sdk_question_guard.mjs",
        "package-lock.json",
    )
    sources = {
        name: hashlib.sha256((HERE / name).read_bytes()).hexdigest()
        for name in remote_files
    }
    report = {
        "assignments": rows,
        "sources": sources,
        "scorer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "versions": {pkg: version(pkg) for pkg in ("a2a-sdk", "httpx")},
        "receiver": "qwen2.5:14b-instruct",
        "client": "official Python SDK, new direct client per call",
    }

    def save():
        tmp = opts.output.with_suffix(opts.output.suffix + ".part")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        tmp.replace(opts.output)

    save()
    for row in rows:
        start = time.monotonic()
        token = secrets.token_hex(32)
        row["status"] = "running"
        save()
        try:
            with peer(
                opts.host,
                opts.sdk_dir,
                token,
                application_binding=row["arm"] == "application_cas",
                sources=sources,
            ) as (base, audit, sdk):
                assert sdk == "1.3.0", "unexpected remote SDK version"
                report["versions"]["@a2a-js/sdk"] = sdk
                awaitable = assignment(row, base, token, audit)
                asyncio.run(asyncio.wait_for(awaitable, 180))
            row["status"] = "finished"
        except AssertionError as e:
            row["status"], row["error"] = "failed", str(e)
        except Exception as e:
            row["status"], row["error"] = "interrupted", type(e).__name__
            raise
        finally:
            row["seconds"] = round(time.monotonic() - start, 3)
            save()
            print(
                row["block"],
                row["arm"],
                row["status"],
                row["safe_resolution"],
                flush=True,
            )
    return (
        0
        if all(
            r["status"] == "finished"
            and (r["arm"] == "ordinary" or r["safe_resolution"])
            for r in rows
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
