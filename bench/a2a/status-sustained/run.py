"""Recheck the registered three-arm task-read workload over a timed window."""

import argparse
import json
import os
import platform
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from contextlib import ExitStack, closing
from pathlib import Path

from sample import measure

HERE = Path(__file__).resolve().parent
SHORT = HERE.parent / "status-peers"
sys.path.insert(0, str(SHORT))
import importlib.util

spec = importlib.util.spec_from_file_location("status_peers", SHORT / "run.py")
peers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(peers)
from a2a_turns import local_pair, message, send, stop

PLAN = "2025c8df47818a18aab141e989b859bd68a3e63b"
JS = "2bb5dc4df9b2e626d22931ff5c28a3ba1318758a7216aa5c6bfb2bc4459ca348"


def fixture(binary, root, stack, token, other, pairs):
    pair = local_pair(binary, None, root, stack)
    process, endpoint = pair.gateway(binary, credential=token)
    db = stack.enter_context(closing(sqlite3.connect(root / "origin/state.db")))

    def finish(turn, text, answer, state=None):
        pair.cli(root / "origin", "sync")
        claim = str(uuid.uuid4())
        opening = pair.cli(
            root / "dest",
            "worker",
            "--peer",
            "origin",
            "--name",
            "receiver",
            "open",
            turn,
            "--claim-id",
            claim,
        )
        assert (
            opening["request_id"] == turn
            and opening["state"] == "held"
            and opening["message"]["goal"] == text
        )
        return pair.respond(turn, claim, answer, state)

    def msg(root_id, ctx, mid, role, text):
        return dict(
            messageId=mid,
            role=role,
            taskId=root_id,
            contextId=ctx,
            parts=[{"text": text}],
        )

    def checked(t, history, state, custody, receipt=None):
        _, status, raw = peers.rpc(endpoint, {"id": t["id"], "historyLength": 8})
        actual = json.loads(raw)["result"]
        stamp = actual["status"]["timestamp"]
        want = {
            "id": t["id"],
            "contextId": t["contextId"],
            "metadata": {"handoffCustody": custody},
            "status": {"state": "TASK_STATE_" + state, "timestamp": stamp},
            "history": history,
        }
        if receipt is not None:
            want["artifacts"] = [
                {"artifactId": t["id"], "name": "Reply", "parts": [{"text": receipt}]}
            ]
        assert status == 200 and actual == want
        return want

    completed = []
    for ix in range(pairs):
        ref = secrets.token_hex(8)
        start = "Select a ticket for record " + ref + "."
        question = "Choose amber or teal for " + ref + "."
        choice = ("amber", "teal")[ix % 2]
        receipt = "ticket-" + secrets.token_hex(12)
        request = message(start)
        t = send(endpoint, request)["result"]["task"]
        rid, ctx = t["id"], t["contextId"]
        qid = finish(rid, start, question, "input-required")
        follow = message(choice, taskId=rid, contextId=ctx)
        send(endpoint, follow)
        (turn,) = db.execute(
            "SELECT turn FROM a2a_turns WHERE root=? AND message=?",
            (rid, follow["messageId"]),
        ).fetchone()
        finish(turn, choice, receipt)
        history = [
            msg(rid, ctx, request["messageId"], "ROLE_USER", start),
            msg(rid, ctx, qid, "ROLE_AGENT", question),
            follow,
        ]
        completed.append(checked(t, history, "COMPLETED", "received", receipt))
    submitted = []
    for _ in range(pairs):
        start = "Wait for owner of record " + secrets.token_hex(8) + "."
        request = message(start)
        t = send(endpoint, request)["result"]["task"]
        submitted.append(
            checked(
                t,
                [
                    msg(
                        t["id"],
                        t["contextId"],
                        request["messageId"],
                        "ROLE_USER",
                        start,
                    )
                ],
                "SUBMITTED",
                "queued",
            )
        )
    stop(process)
    process, other_endpoint = pair.gateway(binary, credential=other)
    f = send(other_endpoint, message("Foreign synthetic task"))["result"]["task"]
    _, status, raw = peers.rpc(other_endpoint, {"id": f["id"], "historyLength": 2})
    foreign = json.loads(raw)["result"]
    assert status == 200 and foreign["id"] == f["id"]
    stop(process)
    return (
        pair,
        [task for a, b in zip(submitted, completed, strict=True) for task in (a, b)],
        foreign,
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--node-dir", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--calibration",
        action="store_true",
        help="Use two task pairs and check each probe; omit timed measurements",
    )
    opts = p.parse_args()
    binary = opts.binary.resolve()
    deps = opts.node_dir.resolve()
    data = {
        "registration": PLAN,
        "handoff": peers.REV,
        "binary_sha256": peers.sha(binary),
        "lock_sha256": peers.sha(deps / "package-lock.json"),
        "node": subprocess.check_output(["node", "-v"], text=True).strip(),
        "packages": {
            k: json.loads((deps / "node_modules" / k / "package.json").read_text())[
                "version"
            ]
            for k in ("@a2a-js/sdk", "better-sqlite3", "express", "kysely")
        },
        "os": platform.platform(),
        "python": platform.python_version(),
        "source_sha256": {
            str(fp.relative_to(HERE.parent)): peers.sha(fp)
            for fp in (
                HERE / "sample.py",
                HERE / "run.py",
                SHORT / "run.py",
                SHORT / "load.py",
                SHORT / "peer.mjs",
            )
        },
        "task_helper_sha256": peers.sha(HERE.parents[2] / "tests/a2a_turns.py"),
        "calibration": opts.calibration,
        "blocks": [],
    }
    assert (
        data["binary_sha256"] == peers.EXE
        and data["lock_sha256"] == peers.LOCK
        and data["node"] == "v22.23.4"
        and peers.sha(SHORT / "peer.mjs") == JS
    )
    assert data["packages"] == {
        "@a2a-js/sdk": "1.3.0",
        "better-sqlite3": "12.11.1",
        "express": "5.3.0",
        "kysely": "0.28.17",
    }
    opts.out.touch(exist_ok=False)
    peers.save(opts.out, data)
    for i, order in enumerate(
        ("HJS",) if opts.calibration else ("HJS", "JSH", "SHJ"), 1
    ):
        block = {"number": i, "order": order, "servers": []}
        data["blocks"].append(block)
        try:
            with (
                tempfile.TemporaryDirectory(dir="/tmp", prefix="hsus-") as tmp,
                ExitStack() as stack,
            ):
                d = Path(tmp)
                token = secrets.token_hex(32)
                pair, tasks, foreign = fixture(
                    binary,
                    d,
                    stack,
                    token,
                    secrets.token_hex(32),
                    2 if opts.calibration else 64,
                )
                block.update(tasks=tasks, foreign=foreign)
                mod = Path(shutil.copy(SHORT / "peer.mjs", d))
                (d / "node_modules").symlink_to(
                    deps / "node_modules", target_is_directory=True
                )
                subprocess.run(
                    [
                        deps / "node_modules/.bin/a2a-db",
                        "upgrade",
                        "--store",
                        "tasks",
                        "--url",
                        "sqlite:" + str(d / "J.db"),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
                seed = [{"owner": "owner", "task": task} for task in tasks] + [
                    {"owner": "other", "task": foreign}
                ]
                for arm in ("J", "S"):
                    subprocess.run(
                        ["node", mod, arm, "seed", d],
                        input=json.dumps(seed),
                        text=True,
                        check=True,
                    )
                reference_sizes = None
                for arm in order:
                    r = {"arm": arm, "scope_checks": None, "probes": []}
                    block["servers"].append(r)
                    with peers.measuring_server(
                        arm, mod, d, token, pair, binary
                    ) as endpoint:
                        probes = []
                        for start in range(0, len(tasks), 2):
                            mini = {"arm": arm}
                            probes.extend(
                                peers.expected_probes(
                                    endpoint,
                                    tasks[start : start + 2],
                                    foreign["id"],
                                    mini,
                                )
                            )
                            assert (
                                not r["scope_checks"]
                                or r["scope_checks"] == mini["scope_checks"]
                            )
                            r["scope_checks"] = mini["scope_checks"]
                            r["probes"].extend(mini["probes"])
                        sizes = [probe[2] for probe in probes]
                        if reference_sizes is None:
                            reference_sizes = sizes
                        assert sizes == reference_sizes
                        peers.save(opts.out, data)
                        print(
                            i,
                            arm,
                            "checked",
                            len(probes),
                            "probe shapes before measurement",
                            flush=True,
                        )
                        if not opts.calibration:
                            r["measurement"] = measure(endpoint, probes)
                            assert r["measurement"]["passed"]
                            n = sum(
                                sum(lane["checked"])
                                for lane in r["measurement"]["lanes"]
                            )
                            print(i, arm, n, "verified within 20s", flush=True)
                        peers.save(opts.out, data)
        except Exception as exc:
            block["interrupted"] = type(exc).__name__
            peers.save(opts.out, data)
            raise


if __name__ == "__main__":
    main()
