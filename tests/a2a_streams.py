"""Exercise A2A streaming with the released JavaScript SDK and independent Rust gateways."""

import argparse
import hashlib
import json
import os
import secrets
import select
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import time
from contextlib import ExitStack, closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from a2a_turns import get, local_pair, message, send, status_time, stop, uid


def run(binary, fixture, tmp, cleanup):
    pair = local_pair(binary, None, tmp, cleanup)
    gateway, origin = pair.gateway(binary)
    _, writer = pair.gateway(binary)

    def discover(endpoint, validator=None, method="GET"):
        url = endpoint[0].removesuffix("/a2a") + "/.well-known/agent-card.json"
        headers = {"If-None-Match": validator} if validator else {}
        try:
            response = urlopen(Request(url, headers=headers, method=method), timeout=8)
        except HTTPError as error:
            if error.code != 304:
                raise
            response = error
        with response:
            return response.status, response.headers, response.read()

    status, headers, body = discover(origin)
    tag = headers["ETag"]
    assert status == 200 and json.loads(body)["capabilities"]["streaming"]
    assert tag == '"' + hashlib.sha256(body).hexdigest() + '"'
    for validator in (tag, f"W/{tag}", f'"older", W/{tag}', "*"):
        status, cached, empty = discover(origin, validator)
        assert status == 304 and empty == b""
        assert cached["ETag"] == tag and "max-age=" in cached["Cache-Control"]
    assert discover(origin, '"some, *, other"')[0] == 200
    assert discover(origin, method="HEAD")[2] == b""
    status, other_headers, changed = discover(writer, tag)
    assert status == 200 and other_headers["ETag"] != tag and changed != body
    missing = get(origin, uid())["error"]
    assert missing["code"] == -32001 and missing["data"] == [
        {
            "@type": "type.googleapis.com/google.rpc.ErrorInfo",
            "domain": "a2a-protocol.org",
            "reason": "TASK_NOT_FOUND",
        }
    ]
    print(
        "PASS cached discovery revalidates against the actual endpoint and missing tasks return typed details",
        flush=True,
    )

    def sdk(endpoint, operation, msg_id, *options):
        base, token = endpoint
        proc = subprocess.Popen(
            ["node", fixture, base.removesuffix("/a2a"), operation, msg_id, *options],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env={**os.environ, "HANDOFF_A2A_TOKEN": token},
        )
        cleanup.callback(proc.stdout.close)
        cleanup.callback(proc.stderr.close)
        cleanup.callback(stop, proc)
        return proc

    def first(proc):
        assert select.select([proc.stdout], [], [], 10)[0], (
            "first stream event timed out"
        )
        line = proc.stdout.readline()
        assert line, proc.stderr.read().decode()
        return json.loads(line)["task"]

    def rest(proc):
        out, err = proc.communicate(timeout=10)
        assert proc.returncode == 0, err.decode()
        return [json.loads(line) for line in out.splitlines()]

    msg_id = uid()
    sender = sdk(origin, "stream", msg_id)
    initial = first(sender)
    root, context = initial["id"], initial["contextId"]
    assert initial["status"]["state"] == "TASK_STATE_SUBMITTED", initial
    subscriber = sdk(origin, "subscribe", root)
    assert first(subscriber) == initial

    # Hold both readers at their first event while the other gateway advances twice.
    os.kill(gateway.pid, signal.SIGSTOP)
    try:
        rid, claim = pair.receive("Return the receiver's test ticket.", root=root)
        question = pair.respond(rid, claim, "Which ticket?", "input-required")
        paused = sdk(writer, "subscribe", root)
        snapshot = first(paused)
        assert snapshot["status"]["message"]["messageId"] == question
        assert rest(paused) == []
        follow = message("Ticket 42", taskId=root, contextId=context)
        continued = send(writer, follow)["result"]["task"]
        later = sdk(writer, "subscribe", root)
        live = first(later)
        assert (live["id"], live["contextId"], live["status"]["state"]) == (
            continued["id"],
            context,
            "TASK_STATE_SUBMITTED",
        )
        rid, claim = pair.receive("Ticket 42", root=root, parent=root)
        pair.respond(rid, claim, "Ticket 42 complete")
    finally:
        os.kill(gateway.pid, signal.SIGCONT)

    for proc in (sender, subscriber):
        events = rest(proc)
        assert len(events) == 1 and "statusUpdate" in events[0], events
        status = events[0]["statusUpdate"]
        assert (status["taskId"], status["contextId"]) == (root, context)
        assert status["status"] == snapshot["status"], status
    events = rest(later)
    assert (
        len(events) == 2
        and "artifactUpdate" in events[0]
        and "statusUpdate" in events[1]
    ), events
    artifact, status = events[0]["artifactUpdate"], events[1]["statusUpdate"]
    for event in (artifact, status):
        assert (event["taskId"], event["contextId"]) == (root, context)
    final = get(writer, root)["result"]
    assert artifact["lastChunk"] and artifact["artifact"] == final["artifacts"][0], (
        artifact
    )
    assert artifact["artifact"]["parts"] == [{"text": "Ticket 42 complete"}]
    assert final["status"]["state"] == "TASK_STATE_COMPLETED"
    assert status_time(status) == status_time(final)
    assert status["status"].keys() == final["status"].keys() == {"state", "timestamp"}
    assert rest(sdk(origin, "subscribe", root)) == [{"error": -32004}]
    assert rest(sdk(origin, "stream", msg_id)) == [{"task": final}]
    (historical,) = rest(sdk(origin, "stream", msg_id, "2"))
    assert [m["messageId"] for m in historical["task"]["history"]] == [
        question,
        follow["messageId"],
    ]
    origin_home = tmp / "origin"
    pair.cli(origin_home, "sync")
    incoming = {
        item["id"] for item in pair.cli(tmp / "dest", "inbox") if item["kind"] == "ask"
    }
    assert incoming == pair.seen and len(incoming) == 2
    print(
        "PASS both old streams return the original question, the new stream returns its artifact, and replay dispatches once",
        flush=True,
    )

    # A blocking SendMessage also observes the turn whose work it dispatched.
    blocked_id = uid()
    blocked = sdk(origin, "blocking", blocked_id, "8")
    with closing(sqlite3.connect(origin_home / "state.db")) as db:
        deadline = time.monotonic() + 8
        while True:
            row = db.execute(
                "SELECT id, context FROM a2a_tasks WHERE message=?", (blocked_id,)
            ).fetchone()
            if row:
                break
            assert time.monotonic() < deadline, "blocking send was never committed"
            time.sleep(0.02)
    blocked_root, blocked_context = row
    os.kill(gateway.pid, signal.SIGSTOP)
    try:
        rid, claim = pair.receive(
            "Return the receiver's test ticket.", root=blocked_root
        )
        blocked_question = pair.respond(rid, claim, "Which queue?", "input-required")
        follow = message("Queue two", taskId=blocked_root, contextId=blocked_context)
        assert send(writer, follow)["result"]["task"]["id"] == blocked_root
        rid, claim = pair.receive("Queue two", root=blocked_root, parent=blocked_root)
        pair.respond(rid, claim, "Later final result")
    finally:
        os.kill(gateway.pid, signal.SIGCONT)
    (observed,) = rest(blocked)
    assert observed["status"]["state"] == "TASK_STATE_INPUT_REQUIRED", observed
    assert observed["status"]["message"]["messageId"] == blocked_question
    assert [m["messageId"] for m in observed["history"]] == [
        blocked_id,
        blocked_question,
    ]
    assert (
        get(writer, blocked_root)["result"]["status"]["state"] == "TASK_STATE_COMPLETED"
    )
    print(
        "PASS blocking SendMessage preserves the waiting caller's original question across concurrent continuations",
        flush=True,
    )

    task = send(writer, message("Observe capacity and revocation"))["result"]["task"][
        "id"
    ]

    def subscribe():
        base, token = origin
        packet = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "SubscribeToTask",
            "params": {"id": task},
        }
        request = Request(
            base,
            json.dumps(packet).encode(),
            {
                "A2A-Version": "1.0",
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
        )
        response = urlopen(request, timeout=8)
        cleanup.callback(response.close)
        assert response.headers.get_content_type() == "text/event-stream"
        frame = response.readline()
        assert (
            frame.startswith(b"data:")
            and json.loads(frame[5:])["result"]["task"]["id"] == task
        )
        return response

    with closing(sqlite3.connect(origin_home / "state.db")) as db:

        def queued():
            return db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0]

        streams = [subscribe() for _ in range(32)]
        before = queued()
        assert rest(sdk(origin, "stream", uid())) == [{"error": -32000}]
        assert queued() == before
        assert get(origin, task)["result"]["status"]["state"] == "TASK_STATE_SUBMITTED"
        streams[0].close()
        deadline = time.monotonic() + 6
        while True:
            try:
                replacement = subscribe()
                break
            except HTTPError as error:
                with error:
                    assert (
                        error.code == 429
                        and json.load(error)["error"]["code"] == -32000
                    )
                assert time.monotonic() < deadline, (
                    "client disconnect did not release a slot"
                )
                time.sleep(0.05)
        for response in [*streams[1:], replacement]:
            response.close()
    print(
        "PASS 32 held subscriptions preserve ordinary reads, deny new work before enqueue, and release capacity on disconnect",
        flush=True,
    )

    _, foreign = pair.gateway(binary, secrets.token_hex(32))
    assert rest(sdk(foreign, "subscribe", task)) == [{"error": -32001}]
    revoked = sdk(writer, "subscribe", task)
    assert first(revoked)["id"] == task
    pair.cli(origin_home, "revoke", "dest")
    assert rest(revoked) == [{"error": -32001}]
    print(
        "PASS independent credentials and live pairing revocation restrict access to the task",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, required=True)
    parser.add_argument("--node-dir", type=Path, required=True)
    args = parser.parse_args()
    with ExitStack() as cleanup:
        temp = Path(cleanup.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
        # Keep the ESM entry point inside the directory with the installed SDK.
        node_tmp = Path(
            cleanup.enter_context(
                tempfile.TemporaryDirectory(dir=args.node_dir.resolve())
            )
        )
        fixture = node_tmp / "client.mjs"
        shutil.copyfile(Path(__file__).with_name("a2a_client.mjs"), fixture)
        run(args.bin.resolve(), fixture, temp, cleanup)
