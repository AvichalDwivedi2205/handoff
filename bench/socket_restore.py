"""Pair old and new daemons against the same returning Unix socket outage."""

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
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "candidate", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--seed", type=int, default=62798)
    args = parser.parse_args()
    builds = {"before": args.before.resolve(), "candidate": args.candidate.resolve()}
    stable = args.candidate.resolve()
    rng = random.Random(args.seed)
    rows = []

    def cli(profile, *args):
        return json.loads(
            sp.check_output([stable, "--home", profile, *args], timeout=8, text=True)
        )

    with (
        tempfile.TemporaryDirectory(dir="/tmp", prefix="hsr-") as tmp,
        ExitStack() as cleanup,
    ):
        pairs = {}
        for name, build in builds.items():
            origin, dest = (Path(tmp) / (name + s) for s in ("a", "b"))
            ka, kb = [
                cli(
                    p, "init", "--host", "manual", "--project", tmp, "--thread", "trial"
                )["public_key"]
                for p in (origin, dest)
            ]
            for profile, peer, key, exe in [
                (origin, dest, kb, stable),
                (dest, origin, ka, build),
            ]:
                cli(
                    profile,
                    "pair",
                    "--name",
                    "peer",
                    "--key",
                    key,
                    "--via",
                    "socket:" + str(peer / "peer.sock"),
                )
                daemon = sp.Popen([exe, "--home", profile, "serve"], stdout=sp.DEVNULL)

                def stop(proc=daemon):
                    proc.terminate()
                    proc.wait(timeout=4)

                cleanup.callback(stop)
            pairs[name] = (origin, dest)
        for _ in range(100):
            if all(
                (p / "peer.sock").is_socket() for pair in pairs.values() for p in pair
            ):
                break
            time.sleep(0.01)
        for index in range(12):
            proposed = secrets.token_hex(12)
            phase = rng.uniform(0.55, 0.95)
            row = {"outage_after_failed_reply_s": round(phase, 3)}
            with ExitStack() as procs, selectors.DefaultSelector() as sel:
                ids = {}
                for name in list(pairs)[:: 1 if index % 2 == 0 else -1]:
                    origin, dest = pairs[name]
                    ask = cli(origin, "ask", "peer", "return trial value")
                    assert ask["delivery"]["sent"] == 1
                    rid = ids[name] = ask["id"]
                    (origin / "peer.sock").rename(origin / "down.sock")
                    result = cli(dest, "reply", "peer", rid, proposed)
                    assert result["delivery"]["pending_errors"]
                    waiter = procs.enter_context(
                        sp.Popen(
                            [
                                stable,
                                "--home",
                                origin,
                                "status",
                                rid,
                                "--wait-seconds",
                                "8",
                            ],
                            stdout=sp.PIPE,
                        )
                    )
                    sel.register(waiter.stdout, selectors.EVENT_READ, name)
                time.sleep(phase)
                stamps = {}
                for name, (origin, _) in pairs.items():
                    stamps[name] = time.monotonic_ns()
                    (origin / "down.sock").rename(origin / "peer.sock")
                while sel.get_map():
                    events = sel.select(timeout=8)
                    if not events:
                        raise TimeoutError("source still waiting")
                    now = time.monotonic_ns()
                    for event, _ in events:
                        status = json.loads(event.fileobj.readline())
                        r = status["result_at_origin_connector"] or {}
                        row[event.data] = {
                            "ms": round((now - stamps[event.data]) / 1e6, 3),
                            "exact": r.get("answer") == proposed
                            and r.get("request") == ids[event.data],
                        }
                        sel.unregister(event.fileobj)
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
