"""Time two CLI waiters against the very same reply on an owner-only socket."""

import argparse
import hashlib
import json
import random
import secrets
import selectors
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--before", required=True, type=Path)
    p.add_argument("--candidate", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--seed", type=int, default=64017)
    args = p.parse_args()
    builds = {"before": args.before.resolve(), "candidate": args.candidate.resolve()}
    rng = random.Random(args.seed)
    rows = []
    with (
        tempfile.TemporaryDirectory(prefix="hrw-", dir="/tmp") as directory,
        ExitStack() as stack,
    ):
        base = Path(directory)
        source, dest = base / "a", base / "b"

        def cli(profile, *cmd):
            return json.loads(
                sp.check_output(
                    [builds["candidate"], "--home", profile, *cmd], timeout=8, text=True
                )
            )

        ka = cli(
            source,
            "init",
            "--host",
            "manual",
            "--thread",
            "source",
            "--project",
            directory,
        )["public_key"]
        kb = cli(
            dest, "init", "--host", "manual", "--thread", "dest", "--project", directory
        )["public_key"]
        for prof, peer in [(source, kb), (dest, ka)]:
            other = dest if prof == source else source
            cli(
                prof,
                "pair",
                "--name",
                "peer",
                "--key",
                peer,
                "--via",
                "socket:" + str(other / "peer.sock"),
            )
            proc = sp.Popen(
                [builds["candidate"], "--home", prof, "serve"], stdout=sp.DEVNULL
            )

            def stop(daemon=proc):
                daemon.terminate()
                daemon.wait(timeout=4)

            stack.callback(stop)
        for _ in range(100):
            if (source / "peer.sock").is_socket() and (dest / "peer.sock").is_socket():
                break
            time.sleep(0.01)
        for i in range(32):
            rid = cli(source, "ask", "peer", "return the assigned value")["id"]
            answer = secrets.token_hex(12)
            row = {}
            with ExitStack() as processes, selectors.DefaultSelector() as sel:
                for name in list(builds)[:: 1 if i % 2 == 0 else -1]:
                    waiter = processes.enter_context(
                        sp.Popen(
                            [
                                builds[name],
                                "--home",
                                source,
                                "status",
                                rid,
                                "--wait-seconds",
                                "3",
                            ],
                            stdout=sp.PIPE,
                        )
                    )
                    sel.register(waiter.stdout, selectors.EVENT_READ, name)
                time.sleep(rng.uniform(0.03, 0.10))
                start = time.monotonic_ns()
                sender = processes.enter_context(
                    sp.Popen(
                        [
                            builds["candidate"],
                            "--home",
                            dest,
                            "reply",
                            "peer",
                            rid,
                            answer,
                        ],
                        stdout=sp.DEVNULL,
                    )
                )
                while sel.get_map():
                    events = sel.select(timeout=4)
                    if not events:
                        raise TimeoutError("waiter produced no result")
                    ready_ms = (time.monotonic_ns() - start) / 1e6
                    for event, _ in events:
                        status = json.loads(event.fileobj.readline())
                        reply = status["result_at_origin_connector"]
                        row[event.data] = {
                            "ms": round(ready_ms, 3),
                            "exact": reply["answer"] == answer
                            and reply["request"] == rid,
                        }
                        sel.unregister(event.fileobj)
                if sender.wait() != 0:
                    raise RuntimeError("delivery failed")
            rows.append(row)
    args.output.write_text(
        json.dumps(
            {
                "seed": args.seed,
                "builds": {
                    k: hashlib.sha256(v.read_bytes()).hexdigest()
                    for k, v in builds.items()
                },
                "pairs": rows,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
