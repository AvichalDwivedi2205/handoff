"""Independent client for the four fixed request classes; one connection per process."""

import http.client
import json
import multiprocessing
import queue
import time
from urllib.parse import urlsplit


def lane(index, endpoint, probes, count, gate, mailbox):
    url, token = endpoint
    target = urlsplit(url)
    conn = http.client.HTTPConnection(target.hostname, target.port, timeout=5)
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "A2A-Version": "1.0",
    }
    samples = []
    try:
        conn.connect()
        original = conn.sock

        def read(step):
            body, expected, size = probes[(step + index) % 4]
            since = time.perf_counter_ns()
            conn.request("POST", target.path, body, headers)
            response = conn.getresponse()
            payload = response.read()
            elapsed = time.perf_counter_ns() - since
            if (
                response.status != 200
                or conn.sock is not original
                or len(payload) != size
                or json.loads(payload) != expected
            ):
                raise ValueError(
                    "HTTP status, original connection, response size or full task differs"
                )
            return elapsed

        for i in range(32):
            read(i)
        mailbox.put(("ready", index, None))
        if not gate.wait(45):
            raise TimeoutError("synchronized gate")
        for i in range(count):
            samples.append(read(i))
        mailbox.put(("done", index, (time.perf_counter_ns(), samples)))
    except Exception as exc:
        mailbox.put(("error", index, (type(exc).__name__, str(exc), samples)))
    finally:
        conn.close()


def group(endpoint, probes, load):
    count = 2048 if load == 1 else 512
    ctx = multiprocessing.get_context("spawn")
    gate, mailbox = ctx.Event(), ctx.Queue()
    jobs = [
        ctx.Process(target=lane, args=(i, endpoint, probes, count, gate, mailbox))
        for i in range(load)
    ]
    result = {"load": load, "planned": load * count, "latency_ns": {}, "passed": False}
    try:
        for proc in jobs:
            proc.start()
        ready = 0
        end = []
        while len(end) < load:
            kind, idx, value = mailbox.get(timeout=55)
            if kind == "ready":
                ready += 1
                if ready == load:
                    start = time.perf_counter_ns()
                    gate.set()
            elif kind == "done":
                finish, result["latency_ns"][idx] = value
                end.append(finish)
            else:
                error, reason, result["latency_ns"][idx] = value
                result["failure"] = {"lane": idx, "type": error, "reason": reason}
                break
        if len(end) == load:
            result.update(passed=True, elapsed_ns=max(end) - start)
    except queue.Empty:
        result["failure"] = {"type": "55s inactivity"}
    finally:
        for proc in jobs:
            if proc.pid is not None:
                if not result["passed"] and proc.is_alive():
                    proc.terminate()
                proc.join(5)
        mailbox.close()
    return result
