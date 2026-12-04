"""Shared A2A 1.0 client for both stock endpoints."""

import json
import time
import urllib.request
import uuid


def exchange(url, token, method, params):
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "A2A-Version": "1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as reply:
        result = json.load(reply)
    if "error" in result:
        raise ValueError("rpc code " + str(result["error"]["code"]))
    return result["result"]


def ask(url, token, prompt, cut, record, deadline):
    start = time.monotonic()
    task = exchange(
        url,
        token,
        "SendMessage",
        {
            "message": {
                "messageId": str(uuid.uuid4()),
                "role": "ROLE_USER",
                "parts": [{"text": prompt}],
            },
            "configuration": {"returnImmediately": True},
        },
    )["task"]
    ident = task["id"]
    record.update(
        task_id=ident,
        submitted_state=task["status"]["state"],
        accepted_ms=round((time.monotonic() - start) * 1000),
    )
    cut()
    record["link_reestablished_ms"] = round((time.monotonic() - start) * 1000)
    states = []
    while time.monotonic() < deadline:
        task = exchange(url, token, "GetTask", {"id": ident, "historyLength": 0})
        assert task["id"] == ident
        state = task["status"]["state"]
        if not states or states[-1] != state:
            states.append(state)
        record["states_after_reconnect"] = states
        if state not in {
            "TASK_STATE_WORKING",
            "TASK_STATE_SUBMITTED",
            "TASK_STATE_UNSPECIFIED",
        }:
            break
        time.sleep(0.15)
    else:
        raise TimeoutError("GetTask deadline")
    fields = lambda t: [
        p["text"]
        for a in t.get("artifacts", [])
        for p in a.get("parts", [])
        if "text" in p
    ]
    answer = "\n".join(fields(task))
    if not answer:
        answer = "\n".join(
            p.get("text", "")
            for p in task["status"].get("message", {}).get("parts", [])
        )
    later = exchange(url, token, "GetTask", {"id": ident, "historyLength": 0})
    record.update(
        observed_state=state,
        observed_answer=answer,
        terminal=state
        in {
            "TASK_STATE_COMPLETED",
            "TASK_STATE_REJECTED",
            "TASK_STATE_FAILED",
            "TASK_STATE_CANCELED",
        },
        same_task_fresh_read=(
            later["id"] == ident
            and later["status"] == task["status"]
            and fields(later) == fields(task)
        ),
        task_ms=round((time.monotonic() - start) * 1000),
    )
    return answer
