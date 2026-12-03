"""Compare warm MCP request/read/reply/read. Each arm uses two persistent clients."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import subprocess as sp
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def run(args, **kw):
    return sp.run(list(map(str, args)), check=True, text=True, capture_output=True, **kw).stdout.strip()


class MCP:
    def __init__(self, stack, cmd, cwd, env):
        self.process = sp.Popen(cmd, cwd=cwd, env=env, stdin=sp.PIPE, stdout=sp.PIPE,
                                stderr=sp.DEVNULL, text=True, bufsize=1)
        stack.callback(self.close)
        self.request_id = 0
        self.rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                "clientInfo": {"name": "handoff-pilot", "version": "1"}})
        self.write({"method": "notifications/initialized"})

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=3)
        except sp.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def write(self, msg):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        self.process.stdin.flush()

    def rpc(self, method, params):
        self.request_id += 1
        self.write({"id": self.request_id, "method": method, "params": params})
        while line := self.process.stdout.readline():
            msg = json.loads(line)
            if msg.get("id") == self.request_id:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg["result"]
        raise RuntimeError("MCP process exited")

    def tool(self, name, **args):
        r = self.rpc("tools/call", {"name": name, "arguments": args})
        if r.get("isError"):
            raise RuntimeError(r["content"])
        if "structuredContent" in r:
            return r["structuredContent"]
        return json.loads(r["content"][0]["text"])


def wait_socket(proc, path):
    for _ in range(300):
        if path.exists():
            return
        if proc.poll() is not None:
            break
        time.sleep(.01)
    raise RuntimeError(f"socket did not open: {path}")


def stop(proc):
    proc.terminate()
    proc.wait(timeout=5)


def fields_contain(data, value):
    if isinstance(data, dict):
        return any(fields_contain(v, value) for v in data.values())
    if isinstance(data, list):
        return any(fields_contain(v, value) for v in data)
    return value == data


def clients(stack, folder, binary, concord_bin):
    repo = folder / "repo"
    repo.mkdir()
    run(["git", "init", "-q", repo])
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "CLAUDE_", "T3CODE_", "CONCORD_"))}
    env.update(CONCORD_TELEMETRY_DISABLED="1", CONCORD_NO_UPDATE_CHECK="1")
    run([concord_bin / "concord", "--repo", repo, "setup", "--no-mcp", "--no-adapters",
         "--no-auto-adapters"], cwd=repo, env=env)
    names = ["alice", "bob"]
    keys = {}
    for name in names:
        home = folder / name
        keys[name] = json.loads(run([binary, "--home", home, "init", "--host", "manual",
                                     "--thread", name, "--project", repo]))["public_key"]
        daemon = sp.Popen([binary, "--home", home, "serve"], stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        stack.callback(stop, daemon)
        wait_socket(daemon, home / "peer.sock")
    ours, theirs = [], []
    for name, peer in zip(names, reversed(names)):
        home = folder / name
        run([binary, "--home", home, "pair", "--name", peer, "--key", keys[peer],
             "--via", "socket:" + str(folder / peer / "peer.sock")])
        ours.append(MCP(stack, [binary, "--home", home, "mcp", "--thread", name], repo, env))
        client = MCP(stack, [concord_bin / "concord-mcp"], repo, {**env, "CONCORD_AGENT_ID": name})
        client.tool("start_work", task_id="test-" + name, title="Round trip", kind="script", agent_id=name)
        theirs.append(client)
    control = [MCP(stack, [sys.executable, ROOT/"bench/sqlite_control.py", folder/"control.db", name], repo, env)
               for name in names]
    return {"handoff": ours, "concord": theirs, "shared_sqlite": control}


def exchange(arm, clients, challenge):
    a, b = clients
    question = "Check token " + challenge
    answer = "Observed " + hashlib.sha256(challenge.encode()).hexdigest()
    start = time.perf_counter_ns()
    if arm != "concord":
        mid = a.tool("handoff_ask", id=challenge, peer="bob", goal=question)["id"]
        observed = b.tool("handoff_read", peer="alice", id=mid)
    else:
        mid = a.tool("update_work", operation="prompt", agent_id="alice", to_agent_id="bob",
                     idempotency_key=challenge, content=question)["message_id"]
        observed = b.tool("inspect_work", agent_id="bob", message_id=mid)
    ready = time.perf_counter_ns()
    if not fields_contain(observed, question):
        raise ValueError("recipient did not read exact challenge: " + str(observed)[:1100])
    if arm != "concord":
        b.tool("handoff_reply", peer="alice", id=mid, answer=answer)
        result = a.tool("handoff_status", id=mid)
    else:
        b.tool("update_work", operation="reply", agent_id="bob", reply_to_message_id=mid,
               idempotency_key="reply-" + challenge, content=answer)
        result = a.tool("inspect_work", agent_id="alice", message_id=mid)
    end = time.perf_counter_ns()
    if not fields_contain(result, answer):
        raise ValueError("origin did not read exact answer: " + str(result)[:1100])
    return {"recipient_read_ms": (ready-start)/1e6, "round_trip_ms": (end-start)/1e6}


def quantile(samples, q):
    return sorted(samples)[math.ceil(len(samples)*q)-1]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bin", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--concord-bin", type=Path, required=True, help="directory containing concord and concord-mcp")
    p.add_argument("--pairs", type=int, default=100)
    p.add_argument("--replicates", type=int, default=3, help="fresh workspaces and MCP processes")
    p.add_argument("--warmup", type=int, default=8)
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if min(opts.replicates, opts.pairs) < 1 or opts.warmup < 0:
        p.error("invalid trial count")
    rng = random.Random(20261202)
    binary, concord = opts.bin.resolve(), opts.concord_bin.resolve()
    data = {"description": __doc__, "os": platform.platform(), "hardware": platform.machine(),
            "concord": run([concord / "concord", "--version"]), "handoff": run([binary, "--version"]),
            "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(), "node": run(["node", "-v"]), "python": platform.python_version(),
            "order_seed": 20261202, "warmup_pairs_per_replicate": opts.warmup, "replicates": opts.replicates, "pairs": []}
    for run_index in range(opts.replicates):
        with tempfile.TemporaryDirectory(prefix="hc-", dir="/tmp") as f, ExitStack() as stack:
            arms = clients(stack, Path(f), binary, concord)
            for i in range(opts.pairs + opts.warmup):
                key = str(uuid.UUID(int=rng.getrandbits(128), version=4))
                order = list(arms)
                rng.shuffle(order)
                row = {"replicate": run_index + 1, "order": order}
                for arm in order:
                    row[arm] = exchange(arm, arms[arm], key)
                if i >= opts.warmup:
                    data["pairs"].append(row)
    data["summary"] = {arm: {field: {f"p{p}": round(quantile([r[arm][field] for r in data["pairs"]], p/100), 3)
                                     for p in (50, 95)} for field in ("recipient_read_ms", "round_trip_ms")}
                       for arm in arms}
    opts.output.write_text(json.dumps(data, indent=2) + "\n")
    print(json.dumps(data["summary"], indent=2))


if __name__ == "__main__":
    main()
