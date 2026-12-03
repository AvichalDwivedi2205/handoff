"""Compare guarded and ordinary decisions at a deliberately stale A2A question."""

import argparse
import hashlib
import json
import platform
import secrets
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from urllib.request import urlopen

from a2a_turns import get, local_pair, message, send, uid

URI = "https://github.com/AvichalDwivedi2205/handoff/blob/main/extensions/question-binding-v1.md"
ACTIVE = {"extensions": URI, "expected_echo": URI}
STALE = "The observed question is no longer open; retrieve the task"


def bind(msg, question):
    return {**msg, "metadata": {URI: {"expectedQuestionMessageId": question}}}


def check_pending(pair, folder):
    pair.cli(folder / "origin", "sync")
    inbox = pair.cli(folder / "dest", "inbox")
    assert {i["id"] for i in inbox if i["kind"] == "ask"} == pair.seen


def trial(row, pair, folder, clients):
    writer, late_writer = clients
    guarded = row["arm"] == "guarded"
    negotiation = ACTIVE if guarded else {}
    day = "Thursday"
    stale = "Friday"
    intended = "10:00"
    start = message("Schedule " + uid())
    initial = send(writer, start)["result"]["task"]
    root, context = initial["id"], initial["contextId"]

    def follow(text, expected):
        msg = message(text, taskId=root, contextId=context)
        return bind(msg, expected) if guarded else msg

    def visible_question(reader, expected_id):
        task = get(reader, root, **negotiation)["result"]
        assert task["id"] == root and task["contextId"] == context
        assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        assert task["status"]["message"]["messageId"] == expected_id
        return task

    req, claim = pair.receive(start["parts"][0]["text"], root=root)
    q1 = pair.respond(req, claim, "Which day?", "input-required")
    first_view = visible_question(late_writer, q1)
    delayed = follow(stale, first_view["status"]["message"]["messageId"])
    on_time = follow(day, q1)
    # Simulate lost acknowledgement by ignoring the first accepted response body.
    send(writer, on_time, **negotiation)
    req, claim = pair.receive(day, root=root, parent=root)
    q2 = pair.respond(req, claim, "What time?", "input-required")
    second_view = visible_question(writer, q2)
    row["first_answer_replayed"] = (
        send(late_writer, on_time, **negotiation)["result"]["task"] == second_view
    )
    assert row["first_answer_replayed"]

    result = send(late_writer, delayed, **negotiation)
    rejected = "error" in result
    row["late_rejected"] = rejected
    if rejected:
        assert result["error"] == {"code": -32004, "message": STALE}, result
        assert visible_question(late_writer, q2) == second_view
        check_pending(pair, folder)
        row["question_preserved"] = True
    else:
        assert result["result"]["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"
        row["question_preserved"] = False
    correct = follow(intended, q2)
    legitimate = send(writer, correct, **negotiation)
    row["current_answer_accepted"] = "result" in legitimate
    if not row["current_answer_accepted"]:
        assert legitimate["error"]["code"] == -32004
    delivered = intended if rejected else stale
    final_req, claim = pair.receive(delivered, root=root, parent=req)
    row["late_delivered_to_receiver"] = delivered == stale
    pair.respond(final_req, claim, "Time recorded: " + delivered)
    terminal = get(writer, root)["result"]
    assert terminal["status"]["state"] == "TASK_STATE_COMPLETED"
    assert terminal["artifacts"][0]["parts"] == [
        {"text": "Time recorded: " + delivered}
    ]
    row["correct_final_artifact"] = delivered == intended
    replay = send(late_writer, correct if rejected else delayed, **negotiation)
    row["final_replay_ok"] = replay["result"]["task"] == terminal
    check_pending(pair, folder)
    assert row["current_answer_accepted"] == rejected and row["final_replay_ok"]
    assert not guarded or (row["question_preserved"] and row["correct_final_artifact"])


def validation(pair, folder, gateways, binary):
    first, second = gateways
    card_url = first[0].removesuffix("/a2a") + "/.well-known/agent-card.json"
    with urlopen(card_url, timeout=5) as response:
        extensions = json.load(response)["capabilities"]["extensions"]
    assert any(ext["uri"] == URI and ext["required"] is False for ext in extensions)
    empty = message("Legacy scalar defaults", taskId="", extensions=None)
    legacy_root = send(first, empty)["result"]["task"]["id"]
    req, claim = pair.receive("Legacy scalar defaults", root=legacy_root)
    pair.respond(req, claim, "Done.")
    initial = message("Test extension negotiation and writer contention", taskId=None)
    root = send(first, initial)["result"]["task"]["id"]
    req, claim = pair.receive(initial["parts"][0]["text"], root=root)
    qid = pair.respond(req, claim, "Which choice?", "input-required")
    current = get(first, root, extensions="urn:unsupported, " + URI, expected_echo=URI)[
        "result"
    ]
    assert get(first, root, extensions="urn:unsupported")["result"] == current
    answer = bind(message("A", taskId=root), qid)
    checks = [
        (answer, {}),
        ({**answer, "extensions": [URI]}, {}),
        (message("missing metadata", taskId=root), ACTIVE),
        (message("missing task"), ACTIVE),
        (bind(message("no target"), qid), ACTIVE),
        (bind(message("blank target", taskId=" "), qid), ACTIVE),
        ({**answer, "metadata": {URI: None}}, ACTIVE),
        ({**answer, "metadata": {URI: {"expectedQuestionMessageId": " "}}}, ACTIVE),
        ({**answer, "metadata": {URI: {"expectedQuestionMessageId": 44}}}, ACTIVE),
        (
            {
                **answer,
                "metadata": {URI: {"expectedQuestionMessageId": qid, "typo": True}},
            },
            ACTIVE,
        ),
    ]
    for payload, negotiation in checks:
        assert send(first, payload, **negotiation)["error"]["code"] == -32602
    _, other = pair.gateway(binary, secrets.token_hex(32))
    assert send(other, answer, **ACTIVE)["error"]["code"] == -32001
    assert get(second, root, **ACTIVE)["result"] == current
    check_pending(pair, folder)
    # Competing writers present the same actual question and independent fresh IDs.
    candidates = [{**answer, "extensions": [URI]}, bind(message("B", taskId=root), qid)]
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(send, endpoint, payload, **ACTIVE)
            for endpoint, payload in zip(gateways, candidates, strict=True)
        ]
        results = [future.result() for future in futures]
    assert sorted("result" in item for item in results) == [False, True], results
    assert next(x["error"]["code"] for x in results if "error" in x) == -32004
    winner = candidates[0] if "result" in results[0] else candidates[1]
    rid, claim = pair.receive(winner["parts"][0]["text"], root=root, parent=root)
    assert send(first, bind(winner, uid()), **ACTIVE)["error"]["code"] == -32602
    pair.respond(rid, claim, "Recorded.")
    assert (
        send(second, winner, **ACTIVE)["result"]["task"]["status"]["state"]
        == "TASK_STATE_COMPLETED"
    )
    check_pending(pair, folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bin",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "target/release/handoff",
    )
    parser.add_argument("--blocks", type=int, default=24)
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    if opts.blocks < 1 or (opts.output and opts.output.exists()):
        parser.error("expected positive block count and a new output path")
    binary = opts.bin.resolve()
    arms = ["ordinary", "guarded"]
    rows = [
        {"block": b, "arm": arm}
        for b in range(1, opts.blocks + 1)
        for arm in (arms if b % 2 else reversed(arms))
    ]
    report = {
        "assignments": rows,
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "platform": platform.system() + "/" + platform.machine(),
        "transport": "localhost JSON-RPC, outbound-only peer with Unix socket",
        "validation_passed": False,
    }

    def save():
        if opts.output:
            opts.output.write_text(json.dumps(report, indent=2) + "\n")

    save()
    for block in range(1, opts.blocks + 1):
        with (
            tempfile.TemporaryDirectory(dir="/tmp", prefix="hq-") as tmp,
            ExitStack() as cleanup,
        ):
            folder = Path(tmp)
            pair = local_pair(binary, None, folder, cleanup)
            gateways = [pair.gateway(binary)[1] for _ in range(2)]
            if block == 1:
                validation(pair, folder, gateways, binary)
                report["validation_passed"] = True
                save()
            for row in (r for r in rows if r["block"] == block):
                try:
                    trial(row, pair, folder, gateways)
                    row["observed"] = True
                finally:
                    save()
    measures = (
        "late_rejected",
        "late_delivered_to_receiver",
        "question_preserved",
        "current_answer_accepted",
        "correct_final_artifact",
        "first_answer_replayed",
        "final_replay_ok",
    )
    report["counts"] = {
        arm: {
            metric: sum(r[metric] for r in rows if r["arm"] == arm)
            for metric in measures
        }
        for arm in arms
    }
    save()
    print(json.dumps(report["counts"], indent=2))


if __name__ == "__main__":
    main()
