"""Run paired physical-device process-death tests against independent application ledgers."""

import argparse
import hashlib
import json
import random
import re
import secrets
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def stop(proc):
    proc.terminate()
    proc.wait(timeout=6)


@contextmanager
def paired_devices(
    host, local_binary, remote_binary, origin=None, *, receiver_setup=None
):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", host):
        raise ValueError("invalid SSH alias")
    ssh = [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=8",
    ]
    with (
        tempfile.TemporaryDirectory(prefix="he-", dir="/tmp") as tmp,
        ExitStack() as stack,
    ):
        local = Path(tmp)
        master = [*ssh, "-S", str(local / "management")]

        def remote(cmd, **kw):
            return sp.check_output(
                [*master, host, cmd], timeout=120, text=True, **kw
            ).strip()

        remote_dir = Path(remote("mktemp -d /tmp/he-XXXXXXXX"))
        if not re.fullmatch(r"/tmp/he-[a-zA-Z0-9]+", str(remote_dir)):
            raise RuntimeError("unexpected scratch path")
        mgmt = sp.Popen([*master, "-M", "-N", host])
        stack.callback(stop, mgmt)
        stack.callback(remote, shlex.join(["rm", "-rf", "--", str(remote_dir)]))
        rb = remote_binary or remote('printf %s "$HOME/.local/bin/handoff"')
        binary = str(local_binary.resolve())
        rbhash = remote(shlex.join(["sha256sum", rb])).split()[0]
        for f in (ROOT / "bench/effect_fixture.py", ROOT / "adapters/sqlite_effect.py"):
            shutil.copyfile(f, local / f.name)
            remote(
                "cat > " + shlex.quote(str(remote_dir / f.name)), input=f.read_text()
            )
        (local / "binary").write_text(binary)
        remote("cat > " + shlex.quote(str(remote_dir / "binary")), input=rb)

        def here(action, jobs):
            return json.loads(
                sp.check_output(
                    [sys.executable, local / "effect_fixture.py", local, action],
                    text=True,
                    input=json.dumps(jobs),
                    timeout=120,
                )
            )

        def there(action, jobs):
            return json.loads(
                remote(
                    shlex.join(
                        [
                            "python3",
                            str(remote_dir / "effect_fixture.py"),
                            str(remote_dir),
                            action,
                        ]
                    ),
                    input=json.dumps(jobs),
                )
            )

        a, b = here("init", origin or {}), there("init", {})
        lc = [binary, "--home", str(local / "profile")]
        rc = [rb, "--home", str(remote_dir / "profile")]
        sp.run(
            [
                *lc,
                "pair",
                "--name",
                "peer",
                "--key",
                b,
                "--via",
                "socket:" + str(local / "to.sock"),
            ],
            check=True,
            stdout=sp.DEVNULL,
        )
        remote(
            shlex.join(
                [
                    *rc,
                    "pair",
                    "--name",
                    "peer",
                    "--key",
                    a,
                    "--via",
                    "socket:" + str(remote_dir / "to.sock"),
                ]
            )
        )
        daemon = sp.Popen(
            [*lc, "serve", "--socket", local / "in.sock"], stdout=sp.DEVNULL
        )
        stack.callback(stop, daemon)
        remote_cmd = shlex.join([*rc, "serve", "--socket", str(remote_dir / "in.sock")])
        pid = remote(
            f"nohup {remote_cmd} >{remote_dir}/service.log 2>&1 </dev/null & echo $!"
        )
        if not pid.isdecimal():
            raise RuntimeError("invalid service pid")
        stack.callback(remote, "kill " + pid + " 2>/dev/null || true")
        tunnel = sp.Popen(
            [
                *ssh,
                "-o",
                "ControlPath=none",
                "-o",
                "ExitOnForwardFailure=yes",
                "-N",
                "-L",
                f"{local}/to.sock:{remote_dir}/in.sock",
                "-R",
                f"{remote_dir}/to.sock:{local}/in.sock",
                host,
            ]
        )
        stack.callback(stop, tunnel)
        for _ in range(60):
            if tunnel.poll() is not None:
                raise RuntimeError("tunnel failed")
            if (
                (local / "to.sock").is_socket()
                and (local / "in.sock").is_socket()
                and remote(
                    f"test -S {remote_dir}/to.sock && test -S {remote_dir}/in.sock && echo yes || true"
                )
            ):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("tunnel timed out")
        if receiver_setup is not None:
            stack.enter_context(receiver_setup(remote, remote_dir))
        yield here, there, local, rbhash


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--remote-binary")
    p.add_argument("--blocks", type=int, default=8)
    p.add_argument("--seed", type=int, default=49611)
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", opts.host) or opts.blocks < 1:
        p.error("invalid alias or block count")
    with paired_devices(opts.host, opts.binary, opts.remote_binary) as (
        here,
        there,
        _,
        rbhash,
    ):
        rng = random.Random(opts.seed)
        report = {
            "seed": opts.seed,
            "local_sha256": hashlib.sha256(opts.binary.read_bytes()).hexdigest(),
            "linux_sha256": rbhash,
            "assignments": [],
        }
        for n in range(opts.blocks):
            directions = [("mac_to_linux", here, there), ("linux_to_mac", there, here)]
            for direction, source, dest in directions[:: 1 if n % 2 == 0 else -1]:
                jobs = [
                    {
                        "id": str(uuid.uuid4()),
                        "goal": "ticket-" + secrets.token_hex(12),
                        "arm": arm,
                        "fault": fault,
                    }
                    for arm in ("retry_only", "native", "adapter")
                    for fault in (
                        "healthy",
                        "before_commit",
                        "after_commit",
                        "after_completion",
                    )
                ]
                rng.shuffle(jobs)
                rows = [
                    {
                        "block": n + 1,
                        "direction": direction,
                        "arm": j["arm"],
                        "fault": j["fault"],
                        "passed": False,
                        "observation": "incomplete",
                    }
                    for j in jobs
                ]
                report["assignments"].extend(rows)
                opts.output.write_text(json.dumps(report, indent=2) + "\n")
                source("send", jobs)
                exits = dest("initial", jobs)
                first_rows = dest("audit", jobs)
                dest("restart", jobs)
                final_rows = dest("audit", jobs)
                replies = source("answers", jobs)
                for row, j, code, first, tickets, reply in zip(
                    rows, jobs, exits, first_rows, final_rows, replies, strict=True
                ):
                    observed = reply.get("answer")
                    correlated = reply.get("request") == j["id"]
                    original = first[0] if first else tickets[0] if tickets else None
                    exact = correlated and observed is not None and observed == original
                    row.update(
                        {
                            "observation": "complete",
                            "first_exit": code,
                            "rows_before_restart": len(first),
                            "committed_rows": len(tickets),
                            "original_answer_at_source": exact,
                            "passed": exact and len(tickets) == 1,
                        }
                    )
                opts.output.write_text(json.dumps(report, indent=2) + "\n")
                print(f"block {n + 1}, {direction}, {len(jobs)} assigned", flush=True)


if __name__ == "__main__":
    main()
