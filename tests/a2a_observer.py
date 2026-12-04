"""Read an owner's known task with a separate bearer across updates and restarts."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from a2a_turns import get, local_pair, message, rpc, send, stop


def denied(operation, status):
    try:
        operation()
    except HTTPError as exc:
        assert exc.code == status, exc.code
        if status == 403:
            assert "insufficient_scope" in exc.headers["www-authenticate"]
        exc.close()
    else:
        raise AssertionError("operation unexpectedly permitted")


def subscribe(endpoint, root):
    url, token = endpoint
    data = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SubscribeToTask",
        "params": {"id": root},
    }
    request = Request(
        url,
        json.dumps(data).encode(),
        headers={
            "Authorization": "Bearer " + token,
            "A2A-Version": "1.0",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
    )
    return urlopen(request, timeout=10)


def run(binary, tmp, stack):
    pair = local_pair(binary, None, tmp, stack)
    writer, reader = (secrets.token_hex(32) for _ in range(2))

    def gateway(owner, observer):
        with patch.dict(os.environ):
            if observer is None:
                os.environ.pop("HANDOFF_A2A_READ_TOKEN", None)
            else:
                os.environ["HANDOFF_A2A_READ_TOKEN"] = observer
            return pair.gateway(binary, owner)

    proc, owner = gateway(writer, reader)
    view = (owner[0], reader)
    initial = message("Select a channel")
    task = send(owner, initial)["result"]["task"]
    root, context = task["id"], task["contextId"]
    assert get(view, root)["result"] == get(owner, root)["result"]
    with subscribe(view, root) as events:
        line = next(line for line in events if line.startswith(b"data:"))
        assert json.loads(line[5:])["result"]["task"]["id"] == root
        rid, claim = pair.receive("Select a channel", root=root)
        question = pair.respond(rid, claim, "Which channel?", "input-required")
        assert any(b"TASK_STATE_INPUT_REQUIRED" in line for line in events)
    choice = message("amber", taskId=root, contextId=context)
    for method, params in [
        (
            "SendMessage",
            {"message": choice, "configuration": {"returnImmediately": True}},
        ),
        ("SendStreamingMessage", {"message": choice}),
        ("CancelTask", {"id": root}),
        ("ListTasks", {}),
        ("GetExtendedAgentCard", {}),
    ]:
        denied(partial(rpc, view, method, params), 403)
    denied(lambda: send(view, message("Start another task")), 403)
    assert get(view, root)["result"]["status"]["message"]["messageId"] == question
    send(owner, choice)
    follow, claim = pair.receive("amber", root=root, parent=root)
    pair.respond(follow, claim, "receipt-amber")
    params = {"id": root, "historyLength": 8}
    result = rpc(view, "GetTask", params)["result"]
    assert result == rpc(owner, "GetTask", params)["result"]
    for request_id in (17, 'another "caller"', 0):
        packet = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "GetTask",
            "params": params,
        }
        request = Request(
            owner[0],
            json.dumps(packet).encode(),
            headers={
                "Authorization": "Bearer " + reader,
                "A2A-Version": "1.0",
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=10) as response:
            assert json.load(response) == {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": result,
            }
    assert result["artifacts"][0]["parts"] == [{"text": "receipt-amber"}]
    assert [m["messageId"] for m in result["history"]] == [
        initial["messageId"],
        question,
        choice["messageId"],
    ]
    stop(proc)
    new_reader = secrets.token_hex(32)
    proc, owner = gateway(writer, new_reader)
    assert get((owner[0], new_reader), root)["result"]["id"] == root
    denied(lambda: get((owner[0], reader), root), 401)
    stop(proc)
    proc, other = gateway(secrets.token_hex(32), reader)
    assert get((other[0], reader), root)["error"]["code"] == -32001
    stop(proc)
    proc, owner = gateway(writer, None)
    denied(lambda: get((owner[0], reader), root), 401)
    assert get(owner, root)["result"]["id"] == root
    stop(proc)
    proc, owner = gateway(writer, reader)
    pair.cli(tmp / "origin", "revoke", "dest")
    assert get((owner[0], reader), root)["error"]["code"] == -32001
    stop(proc)
    for invalid in (writer, "", "short", "x" * 513):
        process = subprocess.run(
            [
                binary,
                "--home",
                tmp / "origin",
                "a2a",
                "--peer",
                "dest",
                "--listen",
                "127.0.0.1:0",
            ],
            env={
                **os.environ,
                "HANDOFF_A2A_TOKEN": writer,
                "HANDOFF_A2A_READ_TOKEN": invalid,
            },
            check=False,
            capture_output=True,
            timeout=5,
            text=True,
        )
        assert process.returncode and "bearer token" in process.stderr
        assert writer not in process.stderr
    print(
        "PASS reader subscription, history, method restrictions, scope, revocation and rotation"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir="/tmp") as d, ExitStack() as cleanup:
        run(args.bin.resolve(), Path(d), cleanup)
