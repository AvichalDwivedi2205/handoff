"""Exercise durable A2A continuations through public JSON-RPC and worker commands."""

import argparse
import json
import os
import secrets
import select
import sqlite3
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from urllib.request import Request, urlopen


def uid():
    return str(uuid.uuid4())


def status_time(task):
    stamp = task["status"]["timestamp"]
    assert stamp.endswith("Z"), stamp
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S%z")


def message(text, **fields):
    return {
        "messageId": uid(),
        "role": "ROLE_USER",
        "parts": [{"text": text}],
        **fields,
    }


def rpc(endpoint, method, params, *, extensions=None, expected_echo=None):
    url, token = endpoint
    packet = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    headers = {
        "A2A-Version": "1.0",
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
    }
    if extensions is not None:
        headers["A2A-Extensions"] = extensions
    request = Request(url, json.dumps(packet).encode(), headers)
    with urlopen(request, timeout=10) as response:
        assert response.headers.get("A2A-Extensions") == expected_echo, response.headers
        return json.load(response)


def send(endpoint, msg, **negotiation):
    return rpc(
        endpoint,
        "SendMessage",
        {"message": msg, "configuration": {"returnImmediately": True}},
        **negotiation,
    )


def get(endpoint, task, **negotiation):
    return rpc(endpoint, "GetTask", {"id": task}, **negotiation)


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=5)


class LocalPair(NamedTuple):
    cli: Callable
    gateway: Callable
    receive: Callable
    respond: Callable
    seen: set


def local_pair(binary, previous, tmp, cleanup):
    origin, dest = tmp / "origin", tmp / "dest"
    token = secrets.token_hex(32)
    worker = ["worker", "--peer", "origin", "--name", "receiver"]

    def cli(home, *args, exe=binary):
        return json.loads(
            subprocess.check_output([exe, "--home", home, *args], timeout=12)
        )

    def gateway(exe, credential=token, port="0"):
        proc = subprocess.Popen(
            [
                exe,
                "--home",
                origin,
                "a2a",
                "--peer",
                "dest",
                "--listen",
                f"127.0.0.1:{port}",
            ],
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "HANDOFF_A2A_TOKEN": credential},
        )
        cleanup.callback(proc.stderr.close)
        cleanup.callback(stop, proc)
        assert select.select([proc.stderr], [], [], 8)[0], "gateway startup timed out"
        banner = proc.stderr.readline().strip()
        prefix = "Handoff A2A listening on "
        assert banner.startswith(prefix), banner
        return proc, ("http://" + banner.removeprefix(prefix) + "/a2a", credential)

    legacy = previous or binary
    keys = {
        h: cli(
            h,
            "init",
            "--host",
            "manual",
            "--thread",
            h.name,
            "--project",
            tmp,
            exe=legacy,
        )["public_key"]
        for h in (origin, dest)
    }
    cli(
        origin,
        "pair",
        "--name",
        "dest",
        "--key",
        keys[dest],
        "--via",
        f"socket:{dest}/peer.sock",
        exe=legacy,
    )
    cli(
        dest,
        "pair",
        "--name",
        "origin",
        "--key",
        keys[origin],
        "--via",
        "return-only",
        exe=legacy,
    )
    service = subprocess.Popen(
        [binary, "--home", dest, "serve"], stdout=subprocess.DEVNULL
    )
    cleanup.callback(stop, service)
    deadline = time.monotonic() + 8
    while not (dest / "peer.sock").is_socket():
        assert time.monotonic() < deadline and service.poll() is None, (
            "receiver startup failed"
        )
        time.sleep(0.02)

    seen = set()

    def receive(text, *, root=None, parent=None, exe=binary):
        cli(origin, "sync", exe=exe)
        incoming = {
            item["id"] for item in cli(dest, "inbox", exe=exe) if item["kind"] == "ask"
        }
        new = incoming - seen
        assert len(new) == 1, (text, new)
        rid = new.pop()
        seen.add(rid)
        claim = uid()
        opened = cli(dest, *worker, "open", rid, "--claim-id", claim, exe=exe)
        assert opened["request_id"] == rid and opened["state"] == "held", opened
        item = opened["message"]
        assert item["goal"] == text, item
        if parent:
            assert rid not in (root, parent)
            assert item["continuation"] == {"task": root, "previous": parent}, item
        else:
            assert rid == root and "continuation" not in item, item
        return rid, claim

    def respond(rid, claim, text, state=None, *, exe=binary):
        flags = ["--state", state] if state else []
        args = [*worker, "complete", claim, text, *flags]
        receipt = cli(dest, *args, exe=exe)
        assert receipt["state"] == "completed" and receipt["request_id"] == rid
        assert cli(dest, *args, exe=exe) == receipt
        cli(origin, "collect", rid, exe=exe)
        return receipt["reply_id"]

    return LocalPair(cli, gateway, receive, respond, seen)


def run(binary, previous, tmp, cleanup):
    origin, dest = tmp / "origin", tmp / "dest"
    legacy = previous or binary
    worker = ["worker", "--peer", "origin", "--name", "receiver"]
    cli, gateway, receive, respond, seen = local_pair(binary, previous, tmp, cleanup)

    def status_message(task, root, context, state, mid, text):
        assert (task["id"], task["contextId"]) == (root, context)
        status_time(task)
        assert task["status"] == {
            "state": "TASK_STATE_" + state,
            "timestamp": task["status"]["timestamp"],
            "message": {
                "messageId": mid,
                "role": "ROLE_AGENT",
                "taskId": root,
                "contextId": context,
                "parts": [{"text": text}],
            },
        }, task
        assert "artifacts" not in task

    first_proc, old = gateway(legacy)
    initial = message("First task using the ordinary one-turn form")
    root = send(old, initial)["result"]["task"]["id"]
    rid, claim = receive(initial["parts"][0]["text"], root=root, exe=legacy)
    respond(rid, claim, "input_required", exe=legacy)
    original = get(old, root)["result"]
    assert original["status"]["state"] == "TASK_STATE_COMPLETED"
    assert original["artifacts"][0]["parts"] == [{"text": "input_required"}]
    stop(first_proc)
    port = old[0].split(":")[-1].split("/")[0]
    proc, endpoint = gateway(binary, port=port)
    assert endpoint == old
    assert send(endpoint, initial)["result"]["task"] == original
    assert get(endpoint, root)["result"] == original

    def history(endpoint, task, length):
        return rpc(endpoint, "GetTask", {"id": task, "historyLength": length})

    assert history(endpoint, root, 1)["result"]["history"] == [
        {**initial, "taskId": root, "contextId": original["contextId"]}
    ]
    print(
        "PASS one-turn mapping, completion artifact and message replay after gateway restart",
        flush=True,
    )

    start = message("Schedule a job")
    task = send(endpoint, start)["result"]["task"]
    root, context = task["id"], task["contextId"]
    assert task["status"]["state"] == "TASK_STATE_SUBMITTED"
    issued = status_time(task)
    assert send(endpoint, message("too early", taskId=root))["error"]["code"] == -32004
    rid, claim = receive("Schedule a job", root=root)
    first_reply = respond(rid, claim, "Which day?", "input-required")
    for flags in ([], ["--state", "canceled"]):
        changed = subprocess.run(
            [binary, "--home", dest, *worker, "complete", claim, "Which day?", *flags],
            capture_output=True,
            check=False,
            timeout=8,
        )
        assert changed.returncode != 0, (
            "a completed claim accepted another response type"
        )
    paused = get(endpoint, root)["result"]
    status_message(paused, root, context, "INPUT_REQUIRED", first_reply, "Which day?")
    assert status_time(paused) >= issued
    stop(proc)
    _, endpoint = gateway(binary, port=port)
    assert get(endpoint, root)["result"] == paused

    _, other = gateway(binary, secrets.token_hex(32))
    assert get(other, root)["error"]["code"] == -32001
    assert history(other, root, 32)["error"]["code"] == -32001
    assert (
        send(other, message("attempt", taskId=root, contextId=context))["error"]["code"]
        == -32001
    )
    assert (
        send(endpoint, message("attempt", taskId=root, contextId=uid()))["error"][
            "code"
        ]
        == -32602
    )
    assert (
        send(endpoint, message("attempt", taskId=uid(), contextId=context))["error"][
            "code"
        ]
        == -32001
    )
    assert get(endpoint, root)["result"] == paused

    # Independent gateway processes contend on the same SQLite profile and credential.
    _, second = gateway(binary)
    gateways = [endpoint, second] * 4
    day = message("Thursday", taskId=root)
    with ThreadPoolExecutor(len(gateways)) as pool:
        results = list(pool.map(send, gateways, [day] * len(gateways)))
    assert all(
        (r["result"]["task"]["id"], r["result"]["task"]["contextId"]) == (root, context)
        and r["result"]["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"
        for r in results
    ), results
    submitted = {status_time(r["result"]["task"]) for r in results}
    assert len(submitted) == 1 and submitted.pop() >= status_time(paused)
    assert (
        send(endpoint, message("parallel new turn", taskId=root))["error"]["code"]
        == -32004
    )
    rid, claim = receive("Thursday", root=root, parent=root)
    second_reply = respond(rid, claim, "What time?", "input-required")
    assert second_reply != first_reply
    status_message(
        get(endpoint, root)["result"],
        root,
        context,
        "INPUT_REQUIRED",
        second_reply,
        "What time?",
    )

    morning = message("Morning", taskId=root, contextId=context)
    night = {**morning, "parts": [{"text": "Night"}]}
    with ThreadPoolExecutor(2) as pool:
        contenders = list(pool.map(send, (endpoint, second), (morning, night)))
    assert sorted("result" in r for r in contenders) == [False, True], contenders
    assert next(r["error"]["code"] for r in contenders if "error" in r) == -32602
    winner = morning if "result" in contenders[0] else night
    winner_rid, claim = receive(winner["parts"][0]["text"], root=root, parent=rid)
    respond(winner_rid, claim, "Job scheduled.")
    final = get(endpoint, root)["result"]
    assert (final["id"], final["contextId"], final["status"]["state"]) == (
        root,
        context,
        "TASK_STATE_COMPLETED",
    )
    assert final["artifacts"][0]["parts"] == [{"text": "Job scheduled."}]
    assert status_time(final) >= issued
    expected = [
        {**start, "taskId": root, "contextId": context},
        paused["status"]["message"],
        {**day, "contextId": context},
        {
            "role": "ROLE_AGENT",
            "messageId": second_reply,
            "parts": [{"text": "What time?"}],
            "taskId": root,
            "contextId": context,
        },
        winner,
    ]
    for limit in (0, 1, 2, 4, 5, 32, 2**31 - 1):
        observed = history(endpoint, root, limit)["result"]
        assert observed == ({**final, "history": expected[-limit:]} if limit else final)
    for invalid in (False, -1, 1.2, 2**31, {}):
        assert history(endpoint, root, invalid)["error"]["code"] == -32602
        request = {
            "message": message("Must not be queued"),
            "configuration": {"historyLength": invalid, "returnImmediately": True},
        }
        assert rpc(endpoint, "SendMessage", request)["error"]["code"] == -32602
    replay = rpc(
        endpoint,
        "SendMessage",
        {"message": winner, "configuration": {"historyLength": 2}},
    )
    assert replay["result"]["task"] == {**final, "history": expected[-2:]}
    for turn in (start, day, winner):
        assert send(endpoint, turn)["result"]["task"] == final
    assert send(endpoint, message("new turn", taskId=root))["error"]["code"] == -32004
    assert send(endpoint, {**day, "taskId": original["id"]})["error"]["code"] == -32602
    print(
        "PASS two questions, outbound-only replies, inferred context, stable IDs, wrong callers and concurrent replays",
        flush=True,
    )

    start = message("Separate task", contextId=context)
    task = send(endpoint, start)["result"]["task"]
    cancel_root = task["id"]
    assert cancel_root != root and task["contextId"] == context
    rid, claim = receive("Separate task", root=cancel_root)
    respond(rid, claim, "Continue?", "input-required")
    # Race two distinct message IDs against one open question. Only one may advance it.
    with ThreadPoolExecutor(2) as pool:
        rivals = list(
            pool.map(
                send,
                (endpoint, second),
                [message("decline", taskId=cancel_root) for _ in range(2)],
            )
        )
    assert sorted("result" in r for r in rivals) == [False, True], rivals
    assert next(r["error"]["code"] for r in rivals if "error" in r) == -32004
    rid, claim = receive("decline", root=cancel_root, parent=cancel_root)
    canceled_reply = respond(rid, claim, "Declined.", "canceled")
    status_message(
        get(endpoint, cancel_root)["result"],
        cancel_root,
        context,
        "CANCELED",
        canceled_reply,
        "Declined.",
    )
    assert (
        send(endpoint, message("reopen", taskId=cancel_root))["error"]["code"] == -32004
    )
    assert get(endpoint, root)["result"] == final
    assert history(endpoint, root, 32)["result"]["history"] == expected
    sibling = history(endpoint, cancel_root, 32)["result"]
    assert sibling["history"][-1] == sibling["status"]["message"]
    assert {m["taskId"] for m in sibling["history"]} == {cancel_root}
    print(
        "PASS distinct continuations race, terminal cancellation and isolated sibling task in a shared context",
        flush=True,
    )

    fail_start = message("Unavailable model")
    failed_task = send(endpoint, fail_start)["result"]["task"]
    failed_id = failed_task["id"]
    rid, claim = receive("Unavailable model", root=failed_id)
    reply = respond(rid, claim, "Model unavailable.", "failed")
    failed = history(endpoint, failed_id, 2)["result"]
    status_message(
        failed,
        failed_id,
        failed_task["contextId"],
        "FAILED",
        reply,
        "Model unavailable.",
    )
    assert (
        not failed.get("artifacts")
        and failed["history"][-1] == failed["status"]["message"]
    )
    assert (
        send(endpoint, message("retry terminal", taskId=failed_id))["error"]["code"]
        == -32004
    )
    start = message("Expire this pause")
    root = send(endpoint, start)["result"]["task"]["id"]
    rid, claim = receive("Expire this pause", root=root)
    respond(rid, claim, "Still needed?", "input-required")
    # Age only the synthetic outbound record to cross the seven-day custody deadline.
    with closing(sqlite3.connect(origin / "state.db")) as db, db:
        assert (
            db.execute("UPDATE outgoing SET issued=0 WHERE id=?", (rid,)).rowcount == 1
        )
    assert get(endpoint, root)["result"]["status"]["state"] == "TASK_STATE_FAILED"
    assert history(endpoint, root, 32)["result"]["history"] == [
        {
            **start,
            "taskId": root,
            "contextId": get(endpoint, root)["result"]["contextId"],
        }
    ]
    assert send(endpoint, message("late", taskId=root))["error"]["code"] == -32004
    long_start = message("first of many")
    long_root = send(endpoint, long_start)["result"]["task"]["id"]
    turn, claim = receive("first of many", root=long_root)
    ids = [long_start["messageId"]]
    for step in range(17):
        ids.append(respond(turn, claim, f"question {step}", "input-required"))
        answer = message(f"answer {step}", taskId=long_root)
        ids.append(answer["messageId"])
        send(endpoint, answer)
        turn, claim = receive(f"answer {step}", root=long_root, parent=turn)
    respond(turn, claim, "final artifact")
    capped = history(endpoint, long_root, 2**31 - 1)["result"]["history"]
    assert [entry["messageId"] for entry in capped] == ids[-32:]
    cli(origin, "sync")
    assert {i["id"] for i in cli(dest, "inbox") if i["kind"] == "ask"} == seen
    cli(origin, "revoke", "dest")
    assert history(endpoint, root, 1)["error"]["code"] == -32001
    print(
        "PASS expired question rejects new input without creating receiver work",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bin",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "target/release/handoff",
    )
    parser.add_argument(
        "--previous-bin",
        type=Path,
        help="seed a completed task with an older gateway and worker",
    )
    opts = parser.parse_args()
    with (
        tempfile.TemporaryDirectory(dir="/tmp", prefix="ht-") as tmp,
        ExitStack() as cleanup,
    ):
        run(
            opts.bin.resolve(),
            opts.previous_bin.resolve() if opts.previous_bin else None,
            Path(tmp),
            cleanup,
        )
