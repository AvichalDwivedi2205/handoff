# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""External GetTask transcript comparison with an actual fresh official SDK client for each read."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import sys
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path[:0] = [str(BENCH), str(BENCH.parent)]
from endpoints import handoff, js_fixture, js_server

LIMITS = [None, 0, 1, 2, 8]
PAUSED = "TASK_STATE_INPUT_REQUIRED"
DONE = "TASK_STATE_COMPLETED"
LINUX = "964d3ba2541d5344226dcd0a5bf07e52733b65decb00f5d9cfa698b3a030a4df"
OLD = "a7b3fd2eb9c82fda1bf759423373b3e9cd985ca816d44cf97eefea1d129e767f"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def call(
    url, token, traffic, *, task=None, context=None, history=None, text=None, mid=None
):
    captured = []

    async def response(res):
        req = res.request
        if req.method == "GET":
            traffic.append("card")
            return
        wire = json.loads(req.content)
        traffic.append(wire["method"])
        raw = json.loads(await res.aread())
        captured.append((wire, raw))

    async with httpx.AsyncClient(
        headers={"authorization": "Bearer " + token},
        timeout=45,
        trust_env=False,
        event_hooks={"response": [response]},
    ) as http:
        client = await ClientFactory(
            ClientConfig(httpx_client=http, streaming=False, polling=False)
        ).create_from_url(url)
        if text is None:
            req = GetTaskRequest(
                id=task, **({"history_length": history} if history is not None else {})
            )
            value = MessageToDict(await client.get_task(req))
        else:
            msg = Message(message_id=mid, role=Role.ROLE_USER, parts=[Part(text=text)])
            if task:
                msg.task_id, msg.context_id = task, context
            async for event in client.send_message(SendMessageRequest(message=msg)):
                value = MessageToDict(event)["task"]
                break
            else:
                raise ValueError("SDK returned no task")
    wire, raw = captured[-1]
    return value, wire, raw


def message(mid, role, text, task, ctx):
    return dict(
        messageId=mid, role=role, parts=[{"text": text}], taskId=task, contextId=ctx
    )


def semantic(msg):
    return {
        k: msg.get(k) for k in ("messageId", "role", "parts", "taskId", "contextId")
    }


def score(read, expected, root, ctx, status, question, artifact):
    view = read["task"]
    history = view.get("history", [])
    ids = [x.get("messageId") for x in history]
    read["checks"] = dict(
        requested_wire_limit=read["wire_limit"] == read["limit"],
        original_scope=view.get("id") == root and view.get("contextId") == ctx,
        state=view.get("status", {}).get("state") == status,
        exact_ordered_history=[semantic(m) for m in history] == expected
        and len(set(ids)) == len(ids),
        stage_content=False,
        wire_sdk_agree=(read["wire_history"] == history),
    )
    if status == PAUSED:
        q = view.get("status", {}).get("message", {})
        read["checks"]["stage_content"] = semantic(q) == question and not view.get(
            "artifacts"
        )
    else:
        artifacts = view.get("artifacts", [])
        read["checks"]["stage_content"] = (
            len(artifacts) == 1
            and bool(artifacts[0].get("artifactId"))
            and artifacts[0].get("parts") == [{"text": artifact}]
            and all(m.get("parts") != [{"text": artifact}] for m in history)
        )
    read["passed"] = all(read["checks"].values())


async def settle(url, token, traffic, sent, state):
    value = sent
    until = time.monotonic() + 30
    while value["status"]["state"] not in (PAUSED, DONE) and time.monotonic() < until:
        await asyncio.sleep(0.15)
        value, _, _ = await call(url, token, traffic, task=value["id"])
    if value.get("status", {}).get("state") != state:
        raise ValueError("unexpected settled task state")
    return value


def ledger_good(rows, stage, tag, choice):
    if len(rows) != 1:
        return False
    row = rows[0]
    return (
        row["tag"] == tag
        and row["opens"] == 1
        and (
            (
                row["continuations"] == row["effects"] == 0
                and row["selected"] is None
                and row["committed"] is None
            )
            if stage == PAUSED
            else (
                row["continuations"] == row["effects"] == 1
                and row["selected"] == choice
                and row["committed"] == row["answer"] == row[choice]
            )
        )
    )


async def assignment(row, url, audit, restart, token, save):
    tag = secrets.token_hex(8)
    mid1, mid2 = str(uuid.uuid4()), str(uuid.uuid4())
    text = "record-" + tag
    choice = row["choice"]
    sendlog = row["send_and_settle_traffic"] = []
    row.update(root_message_id=mid1, follow_up_message_id=mid2, record=tag, stages=[])
    sent, _, _ = await call(url, token, sendlog, text=text, mid=mid1)
    paused = await settle(url, token, sendlog, sent, PAUSED)
    root, ctx = paused["id"], paused["contextId"]
    row.update(task_id=root, context_id=ctx)
    question = message(
        paused["status"]["message"]["messageId"],
        "ROLE_AGENT",
        f"Choose amber or teal for {tag}.",
        root,
        ctx,
    )
    row["expected_question"] = question
    expected = [message(mid1, "ROLE_USER", text, root, ctx), question]
    for status in (PAUSED, DONE):
        stage = dict(state=status, reads=[], traffic=[])
        row["stages"].append(stage)
        if status == DONE:
            sent, _, _ = await call(
                url, token, sendlog, task=root, context=ctx, text=choice, mid=mid2
            )
            await settle(url, token, sendlog, sent, DONE)
            expected.append(message(mid2, "ROLE_USER", choice, root, ctx))
        stage["server_restarted"] = bool(restart())
        before = audit({"op": "audit", "tag": tag})
        stage["audit_before"] = before
        artifact = before[0]["committed"] if before else None
        for limit in LIMITS:
            try:
                value, wire, raw = await call(
                    url, token, stage["traffic"], task=root, history=limit
                )
                result = raw["result"]
                read = dict(
                    limit=limit,
                    wire_limit=wire["params"].get("historyLength"),
                    wire_has_limit="historyLength" in wire["params"],
                    wire_has_history="history" in result,
                    wire_history=result.get("history", []),
                    task=value,
                )
                wanted = (
                    expected
                    if (limit is None and row["arm"] == "js")
                    else ([] if not limit else expected[-limit:])
                )
                score(read, wanted, root, ctx, status, question, artifact)
                read["checks"]["wire_presence_correct"] = read["wire_has_limit"] == (
                    limit is not None
                )
                read["passed"] = all(read["checks"].values())
            except Exception as exc:
                read = dict(limit=limit, error=type(exc).__name__, passed=False)
            stage["reads"].append(read)
        after = audit({"op": "audit", "tag": tag})
        stage["audit_after"] = after
        stage["stable_correct_ledger"] = bool(
            before == after and ledger_good(before, status, tag, choice)
        )
        stage["passed"] = (
            stage["server_restarted"]
            and stage["stable_correct_ledger"]
            and all(r["passed"] for r in stage["reads"])
        )
        save()
    row["passed"] = (
        all(s["passed"] for s in row["stages"]) and sendlog.count("SendMessage") == 2
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("host")
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--candidate-revision", required=True)
    p.add_argument("--candidate-sha256", required=True)
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if not all(
        c in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
        for c in opts.host
    ):
        raise ValueError("invalid SSH alias")
    rows = [
        dict(arm=arm, choice=c, status="undispatched", passed=False)
        for arm in ("old", "candidate", "js")
        for c in ("amber", "teal")
    ]
    evidence = dict(
        plan="f8d9304b0af2f898f8313c87b24888a9e4bda13f",
        baseline="60799ffabc6a630a44c88caaf7e35ee69b152a82",
        baseline_sha256=sha(opts.baseline),
        candidate=opts.candidate_revision,
        candidate_sha256=sha(opts.candidate),
        expected_linux_sha256=LINUX,
        js_sdk="1.3.0",
        python_sdk="1.4.0",
        source_sha256={
            path.name: sha(path)
            for path in [
                *HERE.glob("*.py"),
                HERE / "control.mjs",
                HERE / "plan.md",
                BENCH / "clarification_worker.py",
                BENCH / "clarification_host.py",
                BENCH / "package-lock.json",
            ]
        },
        assignments=rows,
    )

    def save():
        tmp = opts.output.with_suffix(".partial")
        tmp.write_text(json.dumps(evidence, indent=2) + "\n")
        os.replace(tmp, opts.output)

    with opts.output.open("x"):
        pass
    save()
    if (
        evidence["baseline_sha256"] != OLD
        or evidence["candidate_sha256"] != opts.candidate_sha256
    ):
        raise ValueError("wrong binary")
    for arm in ("old", "candidate", "js"):
        chosen = [r for r in rows if r["arm"] == arm]
        try:
            with ExitStack() as stack:
                token = secrets.token_hex(24)
                if arm == "js":
                    directory = stack.enter_context(js_fixture(opts.host))
                    service = js_server(opts.host, directory, token)
                else:
                    binary = (
                        opts.baseline if arm == "old" else opts.candidate
                    ).resolve()
                    service = handoff(opts.host, binary, token)
                url, audit, restart, pin = stack.enter_context(service)
                if pin != ("1.3.0" if arm == "js" else LINUX):
                    raise ValueError("unexpected destination version")
                for row in chosen:
                    row["status"] = "dispatched"
                    save()
                    try:
                        asyncio.run(
                            asyncio.wait_for(
                                assignment(row, url, audit, restart, token, save), 200
                            )
                        )
                        row["status"] = "finished"
                    except Exception as exc:
                        row.update(
                            status="interrupted", error=type(exc).__name__, passed=False
                        )
                    save()
                    print(arm, row["choice"], row["status"], row["passed"], flush=True)
        except Exception as exc:
            for row in chosen:
                if row["status"] == "undispatched":
                    row["setup_error"] = type(exc).__name__
            save()
            print(arm, "setup", type(exc).__name__, flush=True)


if __name__ == "__main__":
    main()
