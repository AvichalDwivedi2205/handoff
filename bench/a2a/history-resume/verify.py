"""Recompute per-route GetTask history outcomes from the published synthetic observations."""

import collections
import json
import sys
from pathlib import Path


def verify(path):
    data = json.loads(path.read_text())
    fields = ("messageId", "role", "parts", "taskId", "contextId")
    counts = collections.defaultdict(collections.Counter)
    for row in data["assignments"]:
        if row["status"] != "finished":
            print(row["arm"], row["choice"], row["status"])
            continue
        root, ctx = row["task_id"], row["context_id"]

        def msg(mid, role, text):
            return (mid, role, [{"text": text}], root, ctx)

        prefix = [
            msg(row["root_message_id"], "ROLE_USER", "record-" + row["record"]),
            msg(
                row["expected_question"]["messageId"],
                "ROLE_AGENT",
                "Choose amber or teal for " + row["record"] + ".",
            ),
        ]
        follow = msg(row["follow_up_message_id"], "ROLE_USER", row["choice"])
        for s in row["stages"]:
            final = s["state"] == "TASK_STATE_COMPLETED"
            full = prefix + [follow] if final else prefix
            assert s["server_restarted"] and s["audit_before"] == s["audit_after"]
            (app,) = s["audit_after"]
            assert app["opens"] == 1 and app["effects"] == app["continuations"] == int(
                final
            )
            assert [read["limit"] for read in s["reads"]] == [None, 0, 1, 2, 8]
            assert s["traffic"].count("GetTask") == 5
            for read in s["reads"]:
                n = read["limit"]
                t = read["task"]
                assert (
                    t["id"] == root
                    and t["contextId"] == ctx
                    and t["status"]["state"] == s["state"]
                )
                if final:
                    assert (
                        t["artifacts"][0]["parts"] == [{"text": app[row["choice"]]}]
                        and app["answer"] == app["committed"]
                    )
                else:
                    assert (
                        tuple(t["status"]["message"].get(k) for k in fields)
                        == prefix[1]
                    )
                wire = [tuple(m.get(k) for k in fields) for m in read["wire_history"]]
                wanted = (
                    (full if row["arm"] == "js" else [])
                    if n is None
                    else ([] if n == 0 else full[-n:])
                )
                assert read["wire_limit"] == n and read["wire_has_limit"] == (
                    n is not None
                )
                assert read["checks"]["exact_ordered_history"] == (wire == wanted)
                assert read["passed"] == (wire == wanted)
                group = "positive" if n else ("zero" if n == 0 else "default")
                counts[row["arm"]][group + "_total"] += 1
                counts[row["arm"]][group + "_passed"] += wire == wanted
        assert row["send_and_settle_traffic"].count("SendMessage") == 2
    for arm, tally in counts.items():
        print(arm, " ".join(f"{k}={v}" for k, v in sorted(tally.items())))


if __name__ == "__main__":
    verify(
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(__file__).with_name("results.json")
    )
