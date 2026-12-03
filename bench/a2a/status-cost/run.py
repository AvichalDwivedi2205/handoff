"""Benchmark four verified GetTask probes per gateway on warm persistent connections."""

import argparse
import gzip
import hashlib
import http.client
import json
import multiprocessing
import platform
import queue
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from a2a_turns import get, local_pair, message, send, stop

REVISIONS = {
    "before": "08736d4330b0eb2ff3f819614319701ae696aa2b",
    "after": "5dfe332423346ce7bee5040b7598b8d2d3346b84",
}


def fixture(pair, endpoint, *, timestamped):
    request = message("Select a ticket for the test record.")
    opened = send(endpoint, request)["result"]["task"]
    root, context = opened["id"], opened["contextId"]
    turn, claim = pair.receive(request["parts"][0]["text"], root=root)
    qtext = "Choose amber or teal."
    qid = pair.respond(turn, claim, qtext, "input-required")
    response = message("teal", taskId=root, contextId=context)
    send(endpoint, response)
    turn, claim = pair.receive("teal", root=root, parent=root)
    answer = "ticket-738d16ab"
    pair.respond(turn, claim, answer)
    pending_msg = message("Wait for the owner.")
    pending = send(endpoint, pending_msg)["result"]["task"]
    complete = {
        "id": root,
        "contextId": context,
        "metadata": {"handoffCustody": "received"},
        "status": {"state": "TASK_STATE_COMPLETED"},
        "artifacts": [
            {"artifactId": root, "name": "Reply", "parts": [{"text": answer}]}
        ],
    }
    submitted = {
        "id": pending["id"],
        "contextId": pending["contextId"],
        "metadata": {"handoffCustody": "queued"},
        "status": {"state": "TASK_STATE_SUBMITTED"},
    }
    if timestamped:
        for expected in [submitted, complete]:
            stamp = get(endpoint, expected["id"])["result"]["status"]["timestamp"]
            assert stamp.endswith("Z")
            datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S%z")
            expected["status"]["timestamp"] = stamp
    q = {
        "taskId": root,
        "contextId": context,
        "messageId": qid,
        "role": "ROLE_AGENT",
        "parts": [{"text": qtext}],
    }
    s_history = [
        {**pending_msg, "taskId": submitted["id"], "contextId": submitted["contextId"]}
    ]
    probes = []
    for task, history in [
        (submitted, None),
        (complete, None),
        (submitted, s_history),
        (complete, [q, response]),
    ]:
        params = {"id": task["id"]}
        if history is not None:
            params["historyLength"] = 2
            task = {**task, "history": history}
        body = json.dumps(
            {"jsonrpc": "2.0", "method": "GetTask", "id": 1, "params": params}
        ).encode()
        probes.append((body, {"jsonrpc": "2.0", "id": 1, "result": task}))
    return probes


def reader(index, endpoint, probes, count, start, mailbox):
    parsed = urlsplit(endpoint[0])
    headers = {
        "authorization": "Bearer " + endpoint[1],
        "a2a-version": "1.0",
        "content-type": "application/json",
    }
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    samples = []
    try:
        conn.connect()
        original_socket = conn.sock

        def read(i):
            body, expected = probes[(i + index) % 4]
            tick = time.perf_counter_ns()
            conn.request("POST", parsed.path, body, headers)
            response = conn.getresponse()
            payload = response.read()
            elapsed = time.perf_counter_ns() - tick
            if (
                conn.sock is not original_socket
                or response.status != 200
                or json.loads(payload) != expected
            ):
                raise ValueError("connection, status or response mismatch")
            return elapsed

        for i in range(32):
            read(i)
        mailbox.put(("ready", index, None))
        if not start.wait(45):
            raise TimeoutError("synchronized start timed out")
        for i in range(count):
            samples.append(read(i))
        mailbox.put(("done", index, (time.perf_counter_ns(), samples)))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        mailbox.put(("failure", index, (type(exc).__name__, str(exc), samples)))
    finally:
        conn.close()


def load_group(endpoint, probes, load):
    count = 2048 if load == 1 else 512
    ctx = multiprocessing.get_context("spawn")
    start, mailbox = ctx.Event(), ctx.Queue()
    jobs = [
        ctx.Process(target=reader, args=(i, endpoint, probes, count, start, mailbox))
        for i in range(load)
    ]
    result = {"load": load, "planned": count * load, "latency_ns": {}, "passed": False}
    try:
        for job in jobs:
            job.start()
        ready = set()
        ends = []
        while len(ready) < load or len(ends) < load:
            kind, idx, val = mailbox.get(timeout=55)
            if kind == "failure":
                error, detail, samples = val
                result.update(error=error, detail=detail, failed_reader=idx)
                result["latency_ns"][idx] = samples
                return result
            if kind == "ready":
                ready.add(idx)
                if len(ready) == load:
                    t0 = time.perf_counter_ns()
                    start.set()
            else:
                end, result["latency_ns"][idx] = val
                ends.append(end)
        result.update(elapsed_ns=max(ends) - t0, passed=True)
        return result
    except queue.Empty:
        result.update(error="reader timeout")
        return result
    finally:
        for job in jobs:
            if job.pid is not None:
                if not result["passed"] and job.is_alive():
                    job.terminate()
                job.join(timeout=5)
        mailbox.close()


def save(path, data):
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", compresslevel=1) as out:
        json.dump(data, out, separators=(",", ":"))
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arm in REVISIONS:
        parser.add_argument("--" + arm, required=True, type=Path)
    parser.add_argument(
        "--cohort", choices=("timestamp", "combined"), default="timestamp"
    )
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.touch(exist_ok=False)
    bins = {arm: getattr(args, arm).resolve() for arm in REVISIONS}
    plan = "8f72d0d44dae558f8890eb038b741c11b6e22ca3"
    revisions = REVISIONS
    if args.cohort == "combined":
        plan = "ce830d08fd36d41b228b109c274af1a9bfe8ea81"
        revisions = {
            "before": REVISIONS["after"],
            "after": "845bb050b8d32dff42cdc1520ee36d056839476b",
        }
    data = {
        "registered_plan": plan,
        "revisions": revisions,
        "binary_sha256": {
            k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in bins.items()
        },
        "cargo_lock_sha256": hashlib.sha256(
            (ROOT / "Cargo.lock").read_bytes()
        ).hexdigest(),
        "rustc": subprocess.check_output(["rustc", "-Vv"], text=True).splitlines(),
        "os": platform.system(),
        "os_release": platform.release(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "groups": [],
    }
    save(args.out, data)
    for pair_no in range(1, 9):
        loads = [1, 10] if pair_no in (1, 4, 5, 8) else [10, 1]
        for arm in ["before", "after"] if pair_no % 2 else ["after", "before"]:
            with (
                tempfile.TemporaryDirectory(dir="/tmp", prefix="htc-") as tmp,
                ExitStack() as stop_all,
            ):
                row = {"pair": pair_no, "arm": arm, "groups": [], "setup": "started"}
                data["groups"].append(row)
                save(args.out, data)
                try:
                    pair = local_pair(bins[arm], None, Path(tmp), stop_all)
                    gateway, endpoint = pair.gateway(bins[arm])
                    probes = fixture(
                        pair,
                        endpoint,
                        timestamped=(args.cohort == "combined" or arm == "after"),
                    )
                    row["setup"] = "complete"
                    for load in loads:
                        result = load_group(endpoint, probes, load)
                        row["groups"].append(result)
                        print(pair_no, arm, load, result["passed"], flush=True)
                        if not result["passed"]:
                            raise RuntimeError("reader failed")
                    stop(gateway)
                except Exception as exc:
                    row["error"] = type(exc).__name__ + ": " + str(exc)
                    raise
                finally:
                    save(args.out, data)


if __name__ == "__main__":
    main()
