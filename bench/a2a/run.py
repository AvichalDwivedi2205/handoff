# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx==0.29.0"]
# ///
"""Blocking A2A SendMessage to verified artifact on fresh, paired process starts."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import random
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from digest_worker import worker

HERE = Path(__file__).resolve().parent
ADAPTERS = HERE.parents[1] / "adapters"
sys.path.insert(0, str(ADAPTERS))
from ready_worker import drain_ready


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def cli(*args):
    return subprocess.check_output(args, text=True, timeout=20).strip()


async def stop(proc):
    if proc.returncode is None:
        proc.kill()
    await asyncio.wait_for(proc.wait(), 5)


async def background(stack, *args, **kwargs):
    proc = await asyncio.create_subprocess_exec(*args, **kwargs)
    stack.push_async_callback(stop, proc)
    return proc


async def executor(proc, phases, gate, mode, rtt_ms, ssh_host, ssh_config):
    def observed(text):
        phases[text] = [time.perf_counter_ns()]

    if not ssh_host:
        try:
            await worker(proc, observed, gate, mode, rtt_ms, drain_ready)
        except (EOFError, BrokenPipeError, ConnectionResetError):
            if await proc.wait() not in (0, -9):
                raise
        return
    if gate or rtt_ms:
        raise ValueError(
            "SSH timing runs require an ungated worker and no injected delay"
        )
    # Bundle both stdlib-only modules for SSH without installing either on the guest.
    program = (
        (ADAPTERS / "ready_worker.py").read_text()
        + "\n__name__ = 'ssh_worker'\n"
        + (HERE / "digest_worker.py").read_text()
    )
    program += "\nasyncio.run(remote(sys.argv[1], drain_ready))"
    config = ["-F", str(ssh_config)] if ssh_config else []
    remote = await asyncio.create_subprocess_exec(
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=5",
        *config,
        "--",
        ssh_host,
        shlex.join(["python3", "-c", program, mode]),
        stdin=-1,
        stdout=-1,
        stderr=-1,
    )

    async def copy(reader, writer):
        try:
            while chunk := await reader.read(65536):
                writer.write(chunk)
                await writer.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            writer.close()

    async def telemetry():
        async for line in remote.stderr:
            if line.startswith(b'{"claimed":'):
                observed(json.loads(line)["claimed"])
            else:
                print(line.decode(errors="replace").rstrip(), file=sys.stderr)

    tasks = [
        asyncio.create_task(coro)
        for coro in (
            copy(proc.stdout, remote.stdin),
            copy(remote.stdout, proc.stdin),
            telemetry(),
        )
    ]
    try:
        await asyncio.gather(*tasks)
        if await remote.wait():
            raise RuntimeError("SSH executor exited unsuccessfully")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if remote.returncode is None:
            remote.kill()
        await remote.wait()


async def cancel(job):
    job.cancel()
    try:
        await job
    except asyncio.CancelledError:
        pass


async def arm(
    stack,
    root,
    name,
    binary,
    js,
    env,
    restore=False,
    gate=None,
    worker_mode="separate",
    worker_rtt_ms=0,
    ssh_host=None,
    ssh_config=None,
):
    root.mkdir(exist_ok=restore)
    if gate:
        env = {**env, "DIGEST_BENCH_GATE": str(gate)}
    phases = {}
    if binary:
        keys = {}
        if not restore:
            for profile in ["origin", "dest"]:
                keys[profile] = json.loads(
                    cli(
                        binary,
                        "--home",
                        root / profile,
                        "init",
                        "--project",
                        root,
                        "--thread",
                        profile,
                        "--host",
                        "bench",
                    )
                )["public_key"]
        if name == "poll fallback":
            for profile, topic in [
                ("origin", "outbox"),
                ("origin", "reply"),
                ("dest", "work"),
                ("dest", "outbox"),
            ]:
                (root / profile / ("." + topic + "-signal")).mkdir()
        for p, q in [("origin", "dest"), ("dest", "origin")]:
            if not restore:
                cli(
                    binary,
                    "--home",
                    root / p,
                    "pair",
                    "--name",
                    q,
                    "--key",
                    keys[q],
                    "--via",
                    "socket:" + str(root / q / "peer.sock"),
                )
            service = await background(stack, binary, "--home", root / p, "serve")
            for _ in range(200):
                if (root / p / "peer.sock").exists():
                    break
                assert service.returncode is None
                await asyncio.sleep(0.01)
        lease = ["--lease-seconds", "2"] if gate else []
        proc = await background(
            stack,
            binary,
            "--home",
            root / "dest",
            "worker",
            *lease,
            "--name",
            "hasher",
            "--peer",
            "origin",
            stdin=-1,
            stdout=-1,
        )
        stack.push_async_callback(
            cancel,
            asyncio.create_task(
                executor(
                    proc, phases, gate, worker_mode, worker_rtt_ms, ssh_host, ssh_config
                )
            ),
        )

        async def start():
            proc = await background(
                stack,
                binary,
                "--home",
                root / "origin",
                "a2a",
                "--peer",
                "dest",
                "--listen",
                "127.0.0.1:0",
                stderr=-1,
                env=env,
            )
            while True:
                line = (await asyncio.wait_for(proc.stderr.readline(), 10)).decode()
                if "listening on" in line:
                    break
                if not line:
                    raise RuntimeError("Gateway exited during startup")
                print(line.strip(), flush=True)
            return proc, "http://" + line.split()[-1] + "/a2a"
    else:
        db = root / "tasks.sqlite"
        if name in ("SDK SQLite", "SDK leased"):
            cli(
                js / "node_modules/.bin/a2a-db",
                "upgrade",
                "--store",
                "tasks",
                "--url",
                "sqlite:" + str(db),
            )

        async def start():
            args = (
                [db, "leased"]
                if name == "SDK leased"
                else ([db] if name == "SDK SQLite" else [])
            )
            proc = await background(
                stack,
                "node",
                root.parent / "sdk.mjs",
                *args,
                stdin=-1 if name == "SDK leased" else None,
                stdout=-1,
                env=env,
            )
            url = (await proc.stdout.readline()).decode().strip()
            assert url.startswith("http://"), url
            if name == "SDK leased":
                stack.push_async_callback(
                    cancel,
                    asyncio.create_task(
                        executor(
                            proc,
                            phases,
                            gate,
                            worker_mode,
                            worker_rtt_ms,
                            ssh_host,
                            ssh_config,
                        )
                    ),
                )
            return proc, url

    proc, url = await start()
    return {"url": url, "proc": proc, "start": start, "phases": phases}


async def rpc(client, url, method, params):
    result = await client.post(
        url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    )
    result.raise_for_status()
    return result.json()


def request(text, immediate=False):
    return {
        "message": {
            "messageId": str(uuid.uuid4()),
            "role": "ROLE_USER",
            "parts": [{"text": text}],
        },
        "configuration": {"returnImmediately": immediate},
    }


def verify(task, text):
    if task["status"]["state"] != "TASK_STATE_COMPLETED":
        raise ValueError("task did not complete")
    if task["artifacts"][0]["parts"][0]["text"] != digest(text):
        raise ValueError("completed artifact did not match the request digest")


async def measure(client, instance, text):
    payload = request(text)
    start = time.perf_counter_ns()
    r = await rpc(client, instance["url"], "SendMessage", payload)
    verify(r["result"]["task"], text)
    end = time.perf_counter_ns()
    stages = instance["phases"].pop(text, [])
    return {
        "ms": (end - start) / 1e6,
        "worker_claim_ms": (stages[0] - start) / 1e6 if stages else None,
        **(
            {"slow_item": text.startswith("slow40:")}
            if text.startswith(("slow40:", "fast:"))
            else {}
        ),
    }


async def run(opts):
    js = opts.js_dir.resolve() if opts.js_dir else None
    variants = {
        opts.previous_label: opts.previous,
        "candidate": opts.candidate,
        "SDK SQLite": None,
        "SDK memory": None,
    }
    if opts.sdk_leased:
        if not js:
            raise ValueError("--sdk-leased needs --js-dir")
        variants = {
            opts.previous_label: opts.previous,
            "candidate": opts.candidate,
            "SDK leased": None,
        }
    elif js is None:
        del variants["SDK SQLite"], variants["SDK memory"]
    if opts.candidate is None:
        del variants["candidate"]
    for name, path in opts.other_build:
        if name in variants or name == "poll fallback":
            raise ValueError(f"duplicate or reserved build label {name!r}")
        variants[name] = Path(path)
    if opts.fallback:
        assert opts.candidate
        variants = {"poll fallback": opts.candidate}
    if opts.mixed_work and js and not opts.sdk_leased:
        raise ValueError("--mixed-work requires external executors for each SDK arm")
    if opts.worker_ssh and opts.worker_rtt_ms:
        raise ValueError("choose either SSH transport or an injected round-trip delay")
    if opts.ssh_config and not opts.worker_ssh:
        raise ValueError("--ssh-config needs --worker-ssh")
    modes = dict(opts.worker_mode)
    if any(
        (n not in variants or (not variants[n] and n != "SDK leased"))
        or (
            n == "SDK leased"
            and m in ("claim-next", "exchange1", "exchange4", "barrier4", "ready4")
        )
        or m
        not in (
            "separate",
            "pipelined",
            "claim-next",
            "window4",
            "exchange1",
            "exchange4",
            "barrier4",
            "ready4",
            "window-ready",
        )
        for n, m in modes.items()
    ):
        raise ValueError("worker mode requires a Handoff arm and a supported mode")
    if opts.worker_rtt_ms < 0 or not math.isfinite(opts.worker_rtt_ms):
        raise ValueError("expected a finite nonnegative worker round-trip delay")
    rng = random.Random(opts.seed)
    env = {**os.environ, "HANDOFF_A2A_TOKEN": secrets.token_hex(32)}
    headers = {
        "Authorization": "Bearer " + env["HANDOFF_A2A_TOKEN"],
        "A2A-Version": "1.0",
    }
    out = {
        "seed": opts.seed,
        "connection_pools": "one per arm" if opts.per_arm_pool else "shared",
        "concurrencies": opts.concurrency,
        "worker_modes": {
            n: modes.get(n, "separate")
            for n, p in variants.items()
            if p or n == "SDK leased"
        },
        "worker_transport": "SSH" if opts.worker_ssh else "local stdio",
        "one_slow_digest_per_burst": opts.mixed_work,
        "injected_worker_rtt_ms": opts.worker_rtt_ms,
        "platform": platform.platform(),
        "node": cli("node", "--version") if js else None,
        "httpx": httpx.__version__,
        "sdk_versions": {
            k: json.loads((js / "node_modules" / k / "package.json").read_text())[
                "version"
            ]
            for k in (
                ["@a2a-js/sdk", "express", "kysely", "better-sqlite3"] if js else []
            )
        },
        "worker_sources": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (ADAPTERS / "ready_worker.py", HERE / "digest_worker.py")
        },
        "binaries": {
            k: hashlib.sha256(p.read_bytes()).hexdigest()
            for k, p in variants.items()
            if p
        },
        "blocks": [],
    }
    for b in range(opts.blocks):
        rows = []
        faults = {}
        block = {"samples": rows, "batches": [], "reconnect": faults}
        out["blocks"].append(block)
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            root = Path(folder)
            if js:
                (root / "node_modules").symlink_to(js / "node_modules")
                shutil.copy(HERE / "sdk.mjs", root / "sdk.mjs")
                if opts.sdk_leased:
                    shutil.copy(HERE / "sdk_jobs.mjs", root / "sdk_jobs.mjs")
            async with AsyncExitStack() as stack:
                names = list(variants)
                rng.shuffle(names)

                async def pool():
                    return await stack.enter_async_context(
                        httpx.AsyncClient(headers=headers, trust_env=False, timeout=50)
                    )

                if opts.per_arm_pool:
                    clients = {n: await pool() for n in names}
                else:
                    clients = dict.fromkeys(names, await pool())
                arms = {
                    n: await arm(
                        stack,
                        root / str(i),
                        n,
                        variants[n],
                        js,
                        env,
                        worker_mode=modes.get(n, "separate"),
                        worker_rtt_ms=opts.worker_rtt_ms,
                        ssh_host=opts.worker_ssh,
                        ssh_config=opts.ssh_config,
                    )
                    for i, n in enumerate(names)
                }
                for n in names:
                    await measure(clients[n], arms[n], uuid.uuid4().hex)
                # The answer and payload are matched across arms in each randomized round.
                for round_index in range(opts.rounds):
                    for concurrency in opts.concurrency:
                        texts = [rng.randbytes(32).hex() for _ in range(concurrency)]
                        if opts.mixed_work:
                            slow_index = rng.randrange(concurrency)
                            texts = [
                                ("slow40:" if i == slow_index else "fast:") + t
                                for i, t in enumerate(texts)
                            ]
                        rng.shuffle(names)
                        for n in names:
                            start = time.perf_counter_ns()
                            samples = await asyncio.gather(
                                *(measure(clients[n], arms[n], t) for t in texts)
                            )
                            block["batches"].append(
                                {
                                    "arm": n,
                                    "round": round_index,
                                    "concurrency": concurrency,
                                    "ms": (time.perf_counter_ns() - start) / 1e6,
                                }
                            )
                            rows.extend(
                                dict(
                                    arm=n,
                                    round=round_index,
                                    concurrency=concurrency,
                                    **s,
                                )
                                for s in samples
                            )
                for n, inst in arms.items():
                    client = clients[n]
                    text = rng.randbytes(32).hex()
                    async with httpx.AsyncClient(
                        headers=headers, trust_env=False
                    ) as sender:
                        res = await rpc(
                            sender, inst["url"], "SendMessage", request(text, True)
                        )
                    ident = res["result"]["task"]["id"]
                    for _ in range(200):
                        r = await rpc(client, inst["url"], "GetTask", {"id": ident})
                        if r["result"]["status"]["state"] == "TASK_STATE_COMPLETED":
                            break
                        await asyncio.sleep(0.03)
                    verify(r["result"], text)
                    await stop(inst["proc"])
                    _, url = await inst["start"]()
                    r = await rpc(client, url, "GetTask", {"id": ident})
                    if "result" in r:
                        verify(r["result"], text)
                        recovered = True
                    else:
                        assert r["error"]["code"] == -32001, r
                        recovered = False
                    faults[n] = {
                        "client_reconnected": True,
                        "completed_task_recovered_after_server_restart": recovered,
                    }
        opts.out.write_text(json.dumps(out, indent=2) + "\n")
        for n in names:
            ms = sorted(
                r["ms"]
                for r in rows
                if r["arm"] == n and r["concurrency"] == opts.concurrency[0]
            )
            print(b, n, "p95", round(ms[math.ceil(0.95 * len(ms)) - 1], 2), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--js-dir",
        type=Path,
        help="npm install directory; omit to compare Handoff builds only",
    )
    p.add_argument(
        "--worker-ssh", help="run the Python digest executor on this trusted SSH alias"
    )
    p.add_argument(
        "--ssh-config", type=Path, help="OpenSSH config for the remote executor"
    )
    p.add_argument(
        "--sdk-leased",
        action="store_true",
        help="compare the SDK SQLite store with an external durable worker",
    )
    p.add_argument(
        "--worker-mode", nargs=2, action="append", default=[], metavar=("ARM", "MODE")
    )
    p.add_argument(
        "--worker-rtt-ms",
        type=float,
        default=0,
        help="inject half this delay per direction on each worker exchange",
    )
    p.add_argument(
        "--mixed-work",
        action="store_true",
        help="add 40 ms of executor time to one randomly selected task per measured burst",
    )
    p.add_argument("--previous", type=Path, required=True)
    p.add_argument(
        "--previous-label", default="0.4", help="version of the reference build"
    )
    p.add_argument(
        "--other-build",
        nargs=2,
        action="append",
        default=[],
        metavar=("LABEL", "BINARY"),
    )
    p.add_argument(
        "--per-arm-pool",
        action="store_true",
        help="give each endpoint its own HTTP connection pool",
    )
    p.add_argument(
        "--concurrency", nargs="+", type=int, choices=range(1, 33), default=[1, 8]
    )
    p.add_argument("--candidate", type=Path)
    p.add_argument("--fallback", action="store_true")
    p.add_argument("--blocks", type=int, default=5)
    p.add_argument("--rounds", type=int, default=15)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--out", type=Path, required=True)
    asyncio.run(run(p.parse_args()))
