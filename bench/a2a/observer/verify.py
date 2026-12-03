"""Independently recompute every claimed read, write boundary and destination choice."""

import json
import sys
from pathlib import Path


def score(row):
    if row["dispatch"] != "finished":
        return {"finished": False}
    root, ctx = row["initial"]["id"], row["initial"]["contextId"]
    pause, done = "TASK_STATE_INPUT_REQUIRED", "TASK_STATE_COMPLETED"
    prompt = "Choose amber or teal for " + row["tag"] + "."
    q = row["paused"]["status"]["message"]
    expected_q = {
        "taskId": root,
        "contextId": ctx,
        "role": "ROLE_AGENT",
        "messageId": q["messageId"],
        "parts": [{"text": prompt}],
    }

    def task(t, state):
        return (
            t["id"] == root and t["contextId"] == ctx and t["status"]["state"] == state
        )

    stream = [e["result"] for e in row["live"]]
    initial = stream[0]["task"]
    rest = stream[1:]
    live = (
        row["subscribe_http"] == 200
        and task(initial, "TASK_STATE_SUBMITTED")
        and len(rest) == 1
        and rest[0]["statusUpdate"]["taskId"] == root
        and rest[0]["statusUpdate"]["contextId"] == ctx
        and rest[0]["statusUpdate"]["status"] == {"state": pause, "message": expected_q}
    )
    start = {**row["root_message"], "taskId": root, "contextId": ctx}
    paused = row["paused"]
    paused_ok = (
        task(paused, pause)
        and q == expected_q
        and paused.get("history") == [start, expected_q]
    )
    denied = row["viewer_response"]["http"] == 403
    chosen = "teal" if denied else "amber"
    expected_msg = row["owner_message"] if denied else row["viewer_message"]
    t = row["terminal"]
    ids = [start["messageId"], q["messageId"], expected_msg["messageId"]]
    before, final = row["before"][0], row["after_terminal_read"][0]
    one = lambda data: len(data) == 1
    stable = (
        one(row["before"])
        and before["task"] == root
        and before["tag"] == row["tag"]
        and before["opens"] == 1
        and before["continuations"] == before["effects"] == 0
        and before["selected"] is None
        and before["committed"] is None
    )
    effect = (
        stable
        and one(row["after_terminal_read"])
        and row["before_terminal_read"] == row["after_terminal_read"]
        and final["task"] == root
        and final["tag"] == row["tag"]
        and final["opens"] == final["continuations"] == final["effects"] == 1
        and final["selected"] == chosen
        and final["committed"] == final["answer"] == final[chosen]
        and before["amber"] == final["amber"]
        and before["teal"] == final["teal"]
    )
    transcript = (
        len(set(ids)) == 3
        and expected_msg["parts"] == [{"text": chosen}]
        and task(t, done)
        and t["history"] == [start, expected_q, expected_msg]
    )
    artifact = len(t["artifacts"]) == 1 and t["artifacts"][0]["parts"] == [
        {"text": final[chosen]}
    ]

    def approved(response):
        return (
            response["http"] == 200
            and bool(response["responses"])
            and all("result" in msg for msg in response["responses"])
        )

    isolation = (
        denied
        and stable
        and row["after_denial"] == row["before"]
        and row["after_denial_task"] == paused
        and row["owner_message"]["messageId"] != row["viewer_message"]["messageId"]
        and approved(row["owner_response"])
    )
    return {
        "finished": True,
        "live_subscription": live,
        "paused_history": paused_ok,
        "terminal_history": transcript,
        "terminal_artifact": artifact,
        "intended_result": bool(
            effect and transcript and artifact and final["selected"] == "teal"
        ),
        "viewer_send_denied_state_preserved": isolation,
        "viewer_send_accepted": (not denied and approved(row["viewer_response"])),
        "one_effect_and_stable_reads": effect,
        "missing_auth_closed": row["auth"]["missing"]
        == {"http": 401, "has_result": False, "contains_task_id": False},
        "wrong_auth_closed": row["auth"]["wrong"]
        == {"http": 401, "has_result": False, "contains_task_id": False},
    }


def main(path):
    records = json.loads(path.read_text())
    tasks = records["assignments"]
    assert len(tasks) == 6
    for arm in ("shared_writer", "native_reader", "proxy_reader"):
        rows = [r for r in tasks if r["arm"] == arm]
        assert [r["method"] for r in rows] == ["SendMessage", "SendStreamingMessage"]
        scores = [score(r) for r in rows]
        keys = sorted(set().union(*(s.keys() for s in scores)))
        print(arm, {k: sum(s.get(k, False) for s in scores) for k in keys})


if __name__ == "__main__":
    main(
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(__file__).with_name("results.json")
    )
