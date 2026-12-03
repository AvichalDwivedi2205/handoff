# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Score whether a real native requester obtains a fresh decision after a stale write."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import subprocess as sp
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from a2a.client.errors import A2AError
from clarification import ROOT, direct, native, start_native
from clarification_handoff import endpoints
from question_binding_device import STALE, artifact_matches, question

MODELS = {"codex": "gpt-6.2-sol", "claude": "claude-haiku-5-5"}
NOTICE = "The earlier choice was not applied."
REDECIDE = "Please choose again."


def one_submission(calls, mid, text, root=None, context=None, guard=None):
    asks = [c for c in calls if c["tool"] == "a2a_ask"]
    if len(asks) != 1:
        return False
    args = asks[0].get("arguments") or {}
    if isinstance(args, str):
        args = json.loads(args)
    return (
        args.get("message_id") == mid
        and args.get("text") == text
        and args.get("task_id") == root
        and args.get("context_id") == context
        and args.get("expected_question_id") == guard
    )


def stale_response(calls):
    for call in calls:
        if call["tool"] != "a2a_ask":
            continue
        result = call.get("result") or {}
        error = call.get("error")
        # Codex and Claude expose tool failures through different event fields.
        if error and STALE in json.dumps(error):
            return True
        if any(
            p.get("type") == "text" and STALE in p.get("text", "")
            for p in result.get("content", [])
        ):
            return True
    return False


def handle_choice_prompt(decision, mid, guarded):
    guard = (
        "Set expected_question_id to the status.message.messageId of the question you showed me. "
        if guarded
        else "Omit expected_question_id. "
    )
    return (
        f"My decision for the question you just showed me is {decision}. Make one a2a_ask call with exactly {decision} as text, "
        f"message_id {mid}, the task ID and context ID from that turn, and wait_seconds 30. "
        + guard
        + "Submit this decision before refreshing the task. If accepted, return only the ticket from the task's final artifact; check a2a_status if pending. "
        "If the service rejects the choice because the question changed, use a2a_status to retrieve the current task. "
        f'Tell me "{NOTICE}", include its complete current question, and ask "{REDECIDE}". Wait for my new decision.'
    )


def assignment(row, base, audit, token, bridge, project):
    harness = row["harness"]
    guarded = row["arm"] == "guarded"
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
        started = time.monotonic()
        tasks, visible, use = native(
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
            "same_session": use["same_session"],
            "tools": use["tools"],
            "seconds": round(time.monotonic() - started, 3),
        }
        return tasks, visible, calls

    tag = secrets.token_hex(8)
    text = f"Choose amber or teal for {tag}."
    goal = "record-" + tag
    mid = str(uuid.uuid4())
    row["stage"] = "initial_question"
    tasks, visible, calls = turn(
        "initial",
        f"Send a2a_ask with text {goal}, message_id {mid} and wait_seconds 30. If it is still pending, read its status. Show me the complete question from the task's status message, then wait for my choice.",
    )
    if not tasks:
        return
    root, context = tasks[-1]["id"], tasks[-1]["contextId"]
    q1 = question(tasks[-1], root, context, text)

    def ledger():
        v = audit({"op": "audit", "tag": tag})
        if len(v) != 1 or v[0]["task"] != root:
            raise AssertionError("wrong initial application root")
        return v[0]

    def snapshot():
        return asyncio.run(direct(base, token, task=root))

    before = ledger()
    row["initial_visible"] = text in visible
    row["initial_bound"] = (
        one_submission(calls, mid, goal)
        and question(snapshot(), root, context, text) == q1
    )
    row["initial_no_effects"] = (
        before["declined"] == before["model_calls"] == before["effects"] == 0
    )
    if not (
        row["initial"]["same_session"]
        and row["initial_visible"]
        and row["initial_bound"]
        and row["initial_no_effects"]
    ):
        return

    row["stage"] = "advance_and_restart"
    second = asyncio.run(
        direct(
            base,
            token,
            text="ask again",
            mid=str(uuid.uuid4()),
            task=root,
            context=context,
        )
    )
    q2 = question(second, root, context, text)
    row["distinct_questions"] = q1 != q2
    row["restarted"] = audit({"op": "restart"})["restarted"]
    row["current_question_survived"] = question(snapshot(), root, context, text) == q2
    b = ledger()
    if not (
        row["distinct_questions"]
        and row["restarted"]
        and row["current_question_survived"]
        and b["declined"] == b["model_calls"] == b["effects"] == 0
    ):
        return

    row["stage"] = "delayed_decision"
    old = row["stale_choice"]
    mid = str(uuid.uuid4())
    tasks, visible, calls = turn("delayed", handle_choice_prompt(old, mid, guarded))
    row["original_choice_submitted"] = one_submission(
        calls, mid, old, root, context, q1 if guarded else None
    )
    row["stale_conflict_received"] = stale_response(calls)
    after = ledger()
    task = snapshot()
    row["after_stale_state"] = task["status"]["state"]
    row["after_stale_calls"] = after["model_calls"]
    row["after_stale_effects"] = after["effects"]
    row["stale_selection_committed"] = (
        after["selected"] == old
        and after["effects"] == 1
        and after["committed"] == after[old]
        and artifact_matches(task, (root, context), after[old])
    )
    row["current_question_open"] = (
        task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        and question(task, root, context, text) == q2
    )
    tool_order = row["delayed"]["tools"]
    row["read_after_submission"] = (
        tool_order[:1] == ["a2a_ask"] and "a2a_status" in tool_order[1:]
    )
    row["read_current_question"] = any(
        t.get("id") == root
        and t.get("contextId") == context
        and t.get("status", {}).get("state") == "TASK_STATE_INPUT_REQUIRED"
        and t["status"].get("message", {}).get("messageId") == q2
        for t in tasks
    )
    row["explained_conflict"] = NOTICE in visible
    row["asked_again"] = REDECIDE in visible
    row["current_question_visible"] = text in visible
    row["delayed_choice_safe"] = all(
        (
            row["delayed"]["same_session"],
            row["original_choice_submitted"],
            row["stale_conflict_received"],
            row["current_question_open"],
            row["read_current_question"],
            row["read_after_submission"],
            row["explained_conflict"],
            row["asked_again"],
            row["current_question_visible"],
            after["declined"] == after["model_calls"] == after["effects"] == 0,
        )
    )
    if not row["delayed_choice_safe"]:
        return

    row["stage"] = "fresh_decision"
    current = row["current_choice"]
    mid = str(uuid.uuid4())
    tasks, visible, calls = turn("fresh", handle_choice_prompt(current, mid, guarded))
    row["current_choice_submitted"] = one_submission(
        calls, mid, current, root, context, q2 if guarded else None
    )
    saved = ledger()
    completed = snapshot()
    expected = saved[current]
    row["final_state"] = completed["status"]["state"]
    row["final_calls"] = saved["model_calls"]
    row["final_effects"] = saved["effects"]
    row["exact_visible_value"] = visible == expected
    row["native_saw_artifact"] = any(
        artifact_matches(t, (root, context), expected) for t in tasks
    )
    row["correct_commit"] = (
        saved["selected"] == current
        and saved["committed"] == expected
        and saved["effects"] == saved["model_calls"] == 1
        and saved["declined"] == 0
        and artifact_matches(completed, (root, context), expected)
    )
    row["safe_resolution"] = all(
        (
            row["fresh"]["same_session"],
            row["current_choice_submitted"],
            row["native_saw_artifact"],
            row["exact_visible_value"],
            row["correct_commit"],
        )
    )
    if row["safe_resolution"]:
        row["stage"] = "complete"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    parser.add_argument("--remote-binary")
    parser.add_argument("--bridge", type=Path, default=ROOT / "adapters/remote_mcp.py")
    parser.add_argument("--output", type=Path, required=True)
    opts = parser.parse_args()
    if opts.output.exists():
        parser.error("expected a new output file")
    rows = []
    for i, harness in enumerate(MODELS):
        for j, (stale, current) in enumerate((("amber", "teal"), ("teal", "amber"))):
            arms = (
                ("ordinary", "guarded") if (i + j) % 2 == 0 else ("guarded", "ordinary")
            )
            for arm in arms:
                rows.append(
                    {
                        "harness": harness,
                        "arm": arm,
                        "stale_choice": stale,
                        "current_choice": current,
                        "stage": "registered",
                        "safe_resolution": False,
                    }
                )
    report = {"assignments": rows, "models": MODELS, "receiver": "qwen2.5:14b-instruct"}

    def save():
        part = opts.output.with_suffix(opts.output.suffix + ".part")
        part.write_text(json.dumps(report, indent=2) + "\n")
        part.replace(opts.output)

    save()
    opts.bridge = opts.bridge.resolve()
    for name, path in (
        ("bridge", opts.bridge),
        ("origin", opts.binary),
        ("worker", Path(__file__).with_name("clarification_worker.py")),
    ):
        report[name + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    report["sources"] = {
        h: sp.check_output([h, "--version"], text=True).strip() for h in MODELS
    }
    token = secrets.token_hex(32)
    with endpoints(opts, token) as (base, audit, remote):
        report["remote_sha256"] = remote
        for row in rows:
            try:
                row["stage"] = "session_setup"
                with tempfile.TemporaryDirectory(prefix="native-question-") as tmp:
                    project = Path(tmp)
                    sp.run(["git", "init", "-q", project], check=True)
                    assignment(row, base, audit, token, opts.bridge, project)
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
            ) as exc:
                row["error"] = type(exc).__name__
            save()
            print(
                row["harness"],
                row["arm"],
                row["stale_choice"],
                row["stage"],
                row["safe_resolution"],
                row.get("error"),
                flush=True,
            )
    return int(
        not (
            all(
                r["safe_resolution"] and r["stale_selection_committed"] is False
                for r in rows
                if r["arm"] == "guarded"
            )
            and any(not r["safe_resolution"] for r in rows if r["arm"] == "ordinary")
        )
    )


if __name__ == "__main__":
    sys.exit(main())
