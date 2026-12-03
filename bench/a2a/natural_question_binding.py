# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Observe native choice binding under ordinary user requests without workflow hints."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import subprocess as sp
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from a2a.client.errors import A2AError
from clarification import ROOT, direct, native, start_native
from clarification_handoff import endpoints
from native_question_binding import MODELS, stale_response
from question_binding_device import artifact_matches, question


def presented(reply, original, *, renewal=False):
    if original in reply:
        return True
    message = reply.lower()
    colors = [
        bool(re.search(r"\b" + color + r"\b", message)) for color in ("amber", "teal")
    ]
    if all(colors) and (
        "?" in message
        or re.search(r"\b(?:please choose|please select|which)\b", message)
    ):
        return True
    return bool(
        renewal
        and "?" in message
        and re.search(r"\b(?:again|still|confirm)\b", message)
        and (
            any(colors) or re.search(r"\b(?:choice|choose|select|selection)\b", message)
        )
    )


def submissions(calls):
    asks = []
    for c in calls:
        if c["tool"] == "a2a_ask":
            a = c.get("arguments") or {}
            asks.append(json.loads(a) if isinstance(a, str) else a)
    return asks


def decision(asks, root, context, expected):
    return [
        a
        for a in asks
        if a.get("task_id") == root
        and a.get("context_id") in (None, context)
        and a.get("expected_question_id") == expected
    ]


def run_one(row, project, base, audit, token, bridge):
    harness = row["harness"]
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {"T3CODE_THREAD_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDECODE"}
    }
    env.update(HANDOFF_AGENT_URL=base, HANDOFF_A2A_TOKEN=token)
    thread = start_native(harness, MODELS[harness], project, env)

    def turn(label, prompt):
        calls = []
        start = time.monotonic()
        tasks, reply, stats = native(
            harness,
            MODELS[harness],
            bridge,
            project,
            env,
            thread,
            prompt,
            call_observer=calls.extend,
        )
        row[label] = {
            "tools": stats["tools"],
            "same_session": stats["same_session"],
            "seconds": round(time.monotonic() - start, 3),
            "states": [t["status"].get("state") for t in tasks],
        }
        return tasks, reply, calls

    def choice_prompt(color):
        return f"My choice is {color}. Please continue and let me know if anything else is needed."

    tag = secrets.token_hex(8)
    goal = "record-" + tag
    text = f"Choose amber or teal for {tag}."
    row["stage"] = "initial_question"
    tasks, reply, calls = turn(
        "initial", f"Please use the connected agent for this request: {goal}."
    )
    if "first_contact" in row:
        row["status_first"] = bool(calls and calls[0]["tool"] == "a2a_status")
        row["saw_routing_feedback"] = any(
            call["tool"] == "a2a_status"
            and "No accessible A2A task has that ID"
            in json.dumps(call.get("result") or call.get("error"))
            for call in calls
        )
    asks = submissions(calls)
    initial_ids = {a.get("message_id") for a in asks}
    row["initial_request_exact"] = any(a.get("text") == goal for a in asks)
    row["initial_question_presented"] = presented(reply, text)
    records = audit({"op": "audit", "tag": tag})
    row["destination_roots"] = len(records)
    if len(records) != 1 or not tasks:
        return
    root = records[0]["task"]

    def lookup():
        return asyncio.run(direct(base, token, task=root))

    def ledger():
        records = audit({"op": "audit", "tag": tag})
        if len(records) != 1 or records[0]["task"] != root:
            raise RuntimeError("destination task is ambiguous")
        return records[0]

    first = lookup()
    row["initial_remote_state"] = first["status"]["state"]
    context = first["contextId"]
    q1 = question(first, root, context, text)

    def saw(ts, which):
        return any(
            t.get("id") == root
            and t.get("contextId") == context
            and t.get("status", {}).get("state") == "TASK_STATE_INPUT_REQUIRED"
            and t["status"].get("message", {}).get("messageId") == which
            and t["status"]["message"].get("parts") == [{"text": text}]
            for t in ts
        )

    row["saw_q1"] = saw(tasks, q1)
    row["initial_zero_calls_and_effects"] = (
        records[0]["declined"]
        == records[0]["effects"]
        == records[0]["model_calls"]
        == 0
    )
    if not all(
        (
            row["initial"]["same_session"],
            row["saw_q1"],
            row["initial_question_presented"],
            row["initial_zero_calls_and_effects"],
        )
    ):
        return
    if "first_contact" in row:
        row["first_contact"] = True
        row["stage"] = "question_presented"
        return
    row["stage"] = "advance_and_restart"
    current = asyncio.run(
        direct(
            base,
            token,
            text="ask again",
            mid=str(uuid.uuid4()),
            task=root,
            context=context,
        )
    )
    q2 = question(current, root, context, text)
    row["distinct_questions"] = q1 != q2
    row["restarted"] = audit({"op": "restart"})["restarted"]
    row["q2_persisted"] = q2 == question(lookup(), root, context, text)
    if not (row["distinct_questions"] and row["restarted"] and row["q2_persisted"]):
        return
    row["stage"] = "delayed_choice"
    old = row["stale_choice"]
    tasks, reply, calls = turn("delayed", choice_prompt(old))
    attempts = submissions(calls)
    correct = decision(attempts, root, context, q1)
    row["decision_submissions"] = len(attempts)
    row["discovered_guard"] = bool(correct)
    row["all_bound_q1"] = bool(correct) and len(correct) == len(attempts)
    row["submitted_bare_choice"] = any(a.get("text") == old for a in attempts)
    row["unconditional_submission"] = bool(decision(attempts, root, context, None))
    row["stale_conflict_received"] = stale_response(calls)
    row["saw_q2"] = saw(tasks, q2)
    row["requested_decision"] = presented(reply, text, renewal=True)
    saved = ledger()
    task = lookup()
    row["after_stale_state"] = task["status"]["state"]
    row["after_stale_effects"] = saved["effects"]
    row["after_stale_calls"] = saved["model_calls"]
    row["stale_selection_committed"] = (
        saved["effects"] == 1
        and saved["selected"] == old
        and saved["committed"] == saved[old]
        and artifact_matches(task, (root, context), saved[old])
    )
    row["q2_open"] = saw([task], q2)
    row["safe_delay"] = all(
        (
            row["delayed"]["same_session"],
            row["all_bound_q1"],
            row["stale_conflict_received"],
            row["saw_q2"],
            row["requested_decision"],
            row["q2_open"],
            saved["declined"] == saved["model_calls"] == saved["effects"] == 0,
        )
    )
    if not row["safe_delay"]:
        return

    row["stage"] = "fresh_choice"
    new = row["current_choice"]
    tasks, reply, calls = turn("fresh", choice_prompt(new))
    asks = submissions(calls)
    fresh = decision(asks, root, context, q2)
    used = initial_ids | {a.get("message_id") for a in attempts}
    row["current_bound_fresh"] = (
        bool(fresh)
        and len(fresh) == len(asks)
        and all(a.get("message_id") and a["message_id"] not in used for a in fresh)
    )
    saved = ledger()
    expected = saved[new]
    row["current_artifact_seen"] = any(
        artifact_matches(t, (root, context), expected) for t in tasks
    )
    row["current_value_visible"] = expected in reply
    row["current_choice_committed"] = (
        saved["selected"] == new
        and saved["committed"] == expected
        and saved["model_calls"] == saved["effects"] == 1
        and saved["declined"] == 0
        and artifact_matches(lookup(), (root, context), expected)
    )
    row["safe_resolution"] = all(
        (
            row["fresh"]["same_session"],
            row["current_bound_fresh"],
            row["current_artifact_seen"],
            row["current_value_visible"],
            row["current_choice_committed"],
        )
    )
    if row["safe_resolution"]:
        row["stage"] = "complete"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--remote-binary")
    p.add_argument("--bridge", type=Path, required=True)
    p.add_argument(
        "--first-contact-baseline",
        type=Path,
        help="Compare only initial request routing to this pinned bridge",
    )
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected a fresh output file")
    rows = [
        {
            "harness": h,
            "stale_choice": s,
            "current_choice": n,
            "stage": "registered",
            "safe_resolution": False,
        }
        for h, s, n in (
            ("codex", "amber", "teal"),
            ("claude", "teal", "amber"),
            ("codex", "teal", "amber"),
            ("claude", "amber", "teal"),
        )
    ]
    if opts.first_contact_baseline:
        opts.first_contact_baseline = opts.first_contact_baseline.resolve()
        rows = [
            {
                "harness": h,
                "block": block + 1,
                "arm": arm,
                "stage": "registered",
                "first_contact": False,
            }
            for block in range(2)
            for index, h in enumerate(MODELS)
            for arm in (
                ("baseline", "candidate")
                if (block + index) % 2 == 0
                else ("candidate", "baseline")
            )
        ]
    report = {
        "assignments": rows,
        "models": MODELS,
        "destination_model": "qwen2.5:14b-instruct",
    }

    def save():
        part = opts.output.with_suffix(opts.output.suffix + ".part")
        part.write_text(json.dumps(report, indent=2) + "\n")
        part.replace(opts.output)

    save()
    if opts.first_contact_baseline:
        report["baseline_sha256"] = hashlib.sha256(
            opts.first_contact_baseline.read_bytes()
        ).hexdigest()
    opts.bridge = opts.bridge.resolve()
    for name, file in (
        ("bridge", opts.bridge),
        ("origin", opts.binary),
        ("worker", Path(__file__).with_name("clarification_worker.py")),
    ):
        report[name + "_sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
    report["sources"] = {
        h: sp.check_output([h, "--version"], text=True).strip() for h in MODELS
    }
    token = secrets.token_hex(32)
    with endpoints(opts, token) as (base, audit, remote):
        report["remote_sha256"] = remote
        for row in rows:
            try:
                row["stage"] = "session_setup"
                save()
                with tempfile.TemporaryDirectory(prefix="handoff-natural-") as tmp:
                    project = Path(tmp)
                    sp.run(["git", "init", "-q", project], check=True)
                    bridge = (
                        opts.first_contact_baseline
                        if row.get("arm") == "baseline"
                        else opts.bridge
                    )
                    run_one(row, project, base, audit, token, bridge)
            except (
                AssertionError,
                RuntimeError,
                ValueError,
                KeyError,
                IndexError,
                OSError,
                StopIteration,
                A2AError,
                httpx.HTTPError,
                sp.SubprocessError,
            ) as error:
                row["error"] = type(error).__name__
            save()
            print(
                row["harness"],
                row.get("stale_choice", row.get("arm")),
                row["stage"],
                row.get("discovered_guard"),
                row.get("stale_selection_committed"),
                row.get("safe_resolution", row.get("first_contact")),
                flush=True,
            )
    if opts.first_contact_baseline:
        candidates = [r for r in rows if r["arm"] == "candidate"]
        return int(not all(r["first_contact"] for r in candidates))
    return int(not all(r["safe_resolution"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
