"""Ten persistent clients, a shared monotonic window and exact completion counts."""

import collections
import http.client
import json
import multiprocessing
import queue
import time
from urllib.parse import urlsplit

WIDTH_NS = 10_000
SECOND = 1_000_000_000


def lane(index, endpoint, probes, clocks, gate, out):
    base, token = endpoint
    u = urlsplit(base)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "A2A-Version": "1.0",
    }
    warm, keep = clocks[0:2]
    row = {
        "lane": index,
        "warm": 0,
        "attempted": 0,
        "drain": 0,
        "durations": [collections.Counter() for _ in range(keep + 1)],
        "checked": [0] * keep,
        "probes": [0] * len(probes),
        "start_probe": None,
    }
    try:
        conn.connect()
        original = conn.sock
        out.put(("ready", index))
        if not gate.wait(40):
            raise TimeoutError("start gate")
        start = clocks[2]
        warm_end = start + warm * SECOND
        end = warm_end + keep * SECOND
        if (wait := (start - time.perf_counter_ns()) / SECOND) > 0:
            time.sleep(wait)
        sequence = index * 17
        while True:
            probe = sequence % len(probes)
            body, want, nbytes = probes[probe]
            before = time.perf_counter_ns()
            if before >= end:
                break
            measured = before >= warm_end
            if measured:
                row["attempted"] += 1
                if row["start_probe"] is None:
                    row["start_probe"] = probe
            conn.request("POST", u.path, body, headers)
            res = conn.getresponse()
            payload = res.read()
            received = time.perf_counter_ns()
            if (
                conn.sock is not original
                or res.status != 200
                or len(payload) != nbytes
                or json.loads(payload) != want
            ):
                raise ValueError("connection, status, bytes or task differs")
            checked = time.perf_counter_ns()
            if measured:
                sec = min(keep, (checked - warm_end) // SECOND)
                bucket = (received - before + WIDTH_NS - 1) // WIDTH_NS
                row["durations"][sec][bucket] += 1
                row["probes"][probe] += 1
                if sec == keep:
                    row["drain"] += 1
                else:
                    row["checked"][sec] += 1
            else:
                row["warm"] += 1
            sequence += 1
    except Exception as exc:
        row["failure"] = {"type": type(exc).__name__, "detail": str(exc)}
    finally:
        conn.close()
        out.put(("done", row))


def measure(endpoint, probes, warm=12, keep=20):
    ctx = multiprocessing.get_context("spawn")
    clocks = ctx.Array("q", [warm, keep, 0])
    gate = ctx.Event()
    out = ctx.Queue()
    processes = [
        ctx.Process(target=lane, args=(i, endpoint, probes, clocks, gate, out))
        for i in range(10)
    ]
    result = {
        "warm_seconds": warm,
        "measure_seconds": keep,
        "bucket_ns": WIDTH_NS,
        "lanes": [],
        "passed": False,
    }
    try:
        for p in processes:
            p.start()
        ready = 0
        while len(result["lanes"]) < len(processes):
            typ, data = out.get(timeout=warm + keep + 15)
            if typ == "ready":
                ready += 1
                if ready == len(processes):
                    clocks[2] = time.perf_counter_ns() + int(0.25 * SECOND)
                    gate.set()
            else:
                result["lanes"].append(data)
                if "failure" in data:
                    break
        result["passed"] = len(result["lanes"]) == len(processes) and all(
            "failure" not in lane
            and lane["attempted"] == sum(lane["checked"]) + lane["drain"]
            and min(lane["probes"]) > 0
            for lane in result["lanes"]
        )
    except queue.Empty:
        result["failure"] = "client timeout"
    finally:
        for p in processes:
            if p.pid is not None:
                if not result["passed"] and p.is_alive():
                    p.terminate()
                p.join(5)
        out.close()
    return result
