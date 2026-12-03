"""Match durable A2A reads against official JS SQLite and minimal Express/SQLite."""

import argparse
import copy
import gzip
import hashlib
import http.client
import importlib.util
import json
import os
import platform
import secrets
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from load import group

HERE = Path(__file__).resolve().parent
NEIGHBOR = HERE.parent / "status-cost/run.py"
spec = importlib.util.spec_from_file_location("local_fixture", NEIGHBOR)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
from a2a_turns import local_pair, send, message, stop

PLAN = "4bcd6f43855ac182f13964871ed19504b1df7b7d"
REV = "845bb050b8d32dff42cdc1520ee36d056839476b"
EXE = "db95be965fd22ba08c61473b940bcd0d8393d6d44531d70b704eede25e88d867"
LOCK = "258b728931a14d6a0e5d6ae60109cb0e8c6e3306eddff1814229951a8d5cb2ec"
ORDERS = ("HJS", "JSH", "SHJ", "HSJ", "SJH", "JHS")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rpc(endpoint, params):
    u, token = endpoint
    url = urlsplit(u)
    body = json.dumps(
        {"jsonrpc": "2.0", "method": "GetTask", "id": 1, "params": params}
    ).encode()
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "A2A-Version": "1.0",
    }
    with closing(http.client.HTTPConnection(url.hostname, url.port, timeout=5)) as con:
        con.request("POST", url.path, body, headers)
        r = con.getresponse()
        return body, r.status, r.read()


def seeded(handoff, folder, stack, owner, outsider):
    pair = local_pair(handoff, None, folder, stack)
    process, ep = pair.gateway(handoff, credential=owner)
    probes = fixture.fixture(pair, ep, timestamped=True)
    root = probes[1][1]["result"]["id"]
    with closing(sqlite3.connect(folder / "origin/state.db")) as db:
        rid = db.execute(
            "SELECT message FROM a2a_tasks WHERE id=?", (root,)
        ).fetchone()[0]
    visible = []
    for ix in (0, 1):
        short = probes[ix][1]["result"]
        history = probes[ix + 2][1]["result"]["history"]
        if ix == 1:
            history = [
                {
                    "taskId": root,
                    "contextId": short["contextId"],
                    "messageId": rid,
                    "role": "ROLE_USER",
                    "parts": [{"text": "Select a ticket for the test record."}],
                }
            ] + history
        task = {**short, "history": history}
        _, status, payload = rpc(ep, {"id": task["id"], "historyLength": 8})
        assert status == 200 and json.loads(payload)["result"] == task
        visible.append(task)
    stop(process)
    process2, ep2 = pair.gateway(handoff, credential=outsider)
    foreign = send(ep2, message("Private other owner's task."))["result"]["task"]
    _, status, payload = rpc(ep2, {"id": foreign["id"], "historyLength": 2})
    assert status == 200 and json.loads(payload)["result"]["id"] == foreign["id"]
    outsider_task = json.loads(payload)["result"]
    stop(process2)
    return pair, visible, outsider_task


@contextmanager
def measuring_server(arm, module, dbroot, token, pair, binary):
    if arm == "H":
        process, endpoint = pair.gateway(binary, credential=token)
    else:
        process = subprocess.Popen(
            ["node", module, arm, "serve", dbroot],
            env={**os.environ, "STATUS_BEARER": token},
            stdout=subprocess.PIPE,
            text=True,
        )
    try:
        if arm != "H":
            if not select.select([process.stdout], [], [], 8)[0]:
                raise RuntimeError("node server startup deadline")
            port = int(process.stdout.readline().strip())
            endpoint = (f"http://127.0.0.1:{port}/a2a", token)
        yield endpoint
    finally:
        stop(process)
        if process.stdout is not None:
            process.stdout.close()


def expected_probes(endpoint, visible, foreign_id, record):
    _, bad, _ = rpc(
        (endpoint[0], "bad-" + secrets.token_hex(12)),
        {"id": visible[0]["id"], "historyLength": 0},
    )
    _, status, denial = rpc(endpoint, {"id": foreign_id, "historyLength": 2})
    err = json.loads(denial)
    record["scope_checks"] = {
        "wrong_bearer_http": bad,
        "foreign_http": status,
        "foreign_error": err.get("error", {}).get("code"),
        "foreign_has_result": "result" in err,
    }
    assert (
        bad == 401
        and status == 200
        and err["error"]["code"] == -32001
        and "result" not in err
    )
    probes = []
    record["probes"] = []
    for limit in (0, 2):
        for source in visible:
            body, status, payload = rpc(
                endpoint, {"id": source["id"], "historyLength": limit}
            )
            actual = json.loads(payload)
            canonical = copy.deepcopy(actual)
            t = canonical["result"]
            observed_stamp = t["status"]["timestamp"]
            assert datetime.fromisoformat(observed_stamp) == datetime.fromisoformat(
                source["status"]["timestamp"]
            )
            t["status"]["timestamp"] = source["status"]["timestamp"]
            want = copy.deepcopy(source)
            if not limit:
                assert t.get("history", []) == []
                t.pop("history", None)
                want.pop("history")
            else:
                want["history"] = want["history"][-limit:]
            assert status == 200 and canonical == {
                "jsonrpc": "2.0",
                "id": 1,
                "result": want,
            }, ("unexpected task fields on " + record["arm"], canonical, want)
            record["probes"].append(
                {
                    "request": json.loads(body),
                    "bytes": len(payload),
                    "raw_body": payload.decode(),
                }
            )
            probes.append((body, actual, len(payload)))
    return probes


def save(path, report):
    tmp = path.with_suffix(".partial")
    with gzip.open(tmp, "wt", compresslevel=1) as out:
        json.dump(report, out, separators=(",", ":"))
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--node-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--calibration", action="store_true")
    opts = parser.parse_args()
    binary = opts.binary.resolve()
    deps = opts.node_dir.resolve()
    versions = {
        k: json.loads((deps / "node_modules" / k / "package.json").read_text())[
            "version"
        ]
        for k in ("@a2a-js/sdk", "better-sqlite3", "express", "kysely")
    }
    data = {
        "registration": PLAN,
        "handoff": REV,
        "binary_sha256": sha(binary),
        "lock_sha256": sha(deps / "package-lock.json"),
        "node": subprocess.check_output(["node", "-v"], text=True).strip(),
        "packages": versions,
        "python": platform.python_version(),
        "os": platform.platform(),
        "machine": platform.machine(),
        "source_sha256": {
            p.name: sha(p)
            for p in [HERE / "load.py", HERE / "run.py", HERE / "peer.mjs"]
        },
        "fixture_driver_sha256": sha(NEIGHBOR),
        "task_helper_sha256": sha(HERE.parents[2] / "tests/a2a_turns.py"),
        "calibration": opts.calibration,
        "blocks": [],
    }
    assert (
        data["binary_sha256"] == EXE
        and data["lock_sha256"] == LOCK
        and data["node"] == "v22.23.4"
    )
    assert versions == {
        "@a2a-js/sdk": "1.3.0",
        "better-sqlite3": "12.11.1",
        "express": "5.3.0",
        "kysely": "0.28.17",
    }
    opts.out.touch(exist_ok=False)
    save(opts.out, data)
    for i, order in enumerate(("HJS",) if opts.calibration else ORDERS, 1):
        block = {"number": i, "order": order, "servers": []}
        data["blocks"].append(block)
        try:
            with (
                tempfile.TemporaryDirectory(dir="/tmp", prefix="hspr-") as tmp,
                ExitStack() as stack,
            ):
                folder = Path(tmp)
                token, other = secrets.token_hex(32), secrets.token_hex(32)
                pair, visible, foreign = seeded(binary, folder, stack, token, other)
                block.update(visible=visible, foreign=foreign)
                module = Path(shutil.copy(HERE / "peer.mjs", folder))
                (folder / "node_modules").symlink_to(
                    deps / "node_modules", target_is_directory=True
                )
                subprocess.run(
                    [
                        deps / "node_modules/.bin/a2a-db",
                        "upgrade",
                        "--store",
                        "tasks",
                        "--url",
                        "sqlite:" + str(folder / "J.db"),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
                tasks = [{"owner": "owner", "task": task} for task in visible] + [
                    {"owner": "other", "task": foreign}
                ]
                for arm in ("J", "S"):
                    subprocess.run(
                        ["node", module, arm, "seed", folder],
                        input=json.dumps(tasks),
                        text=True,
                        check=True,
                    )
                for arm in order:
                    r = {"arm": arm, "groups": []}
                    block["servers"].append(r)
                    with measuring_server(
                        arm, module, folder, token, pair, binary
                    ) as ep:
                        probes = expected_probes(ep, visible, foreign["id"], r)
                        if not opts.calibration:
                            for load in (1, 10) if i % 2 else (10, 1):
                                result = group(ep, probes, load)
                                r["groups"].append(result)
                                assert result["passed"], result.get("failure")
                                print(
                                    i,
                                    arm,
                                    load,
                                    "checked",
                                    result["planned"],
                                    flush=True,
                                )
                        save(opts.out, data)
        except Exception as exc:
            block["interrupted"] = type(exc).__name__
            save(opts.out, data)
            raise


if __name__ == "__main__":
    main()
