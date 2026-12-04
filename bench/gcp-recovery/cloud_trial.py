"""Run one direction of the preregistered trial on the requesting GCE guest."""

import argparse
import base64
import hashlib
import json
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from inference import MODEL

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OLD = ROOT / "bench/revision-review/lost-return"
sys.path.insert(0, str(OLD))
import trial as prior


def prepare(write):
    for dest, src in [
        ("ledger.py", OLD / "operation.py"),
        ("operation.py", HERE / "application.py"),
        ("inference.py", HERE / "inference.py"),
    ]:
        write(dest, src.read_text())


def fault(dev, arm, op, log, row):
    remote, command, link = dev["remote"], dev["command"], dev["link"]
    root = dev["root"]
    row["committed"] = command("await", {"id": op})
    if not row["committed"]:
        return
    now = time.monotonic
    row["fault_times"] = {"observed": now()}
    tm = row["fault_times"]
    pid = int(remote(f"cat {root}/handler.pid"))
    row["initial_pid"] = pid
    # Exclude all complete original responses right up to closing the private data master.
    link.stop()
    tm["disconnected"] = now()
    row["down_probe"] = link.probe()
    row["complete_results_at_cut"] = sum(
        e["event"] == "receipt_delivered" for e in prior.events(log)
    )
    remote(f"kill -KILL {pid} 2>/dev/null || true")

    def dead():
        return remote(f"ps -p {pid} -o stat= || true")[:1] in ("", "Z")

    for _ in range(30):
        if dead():
            break
        time.sleep(0.04)
    row["old_process_dead"] = dead()
    tm["old_process_checked"] = now()
    if arm == "handoff":
        row["restart_pid"] = int(
            remote(
                f"nohup python3 {root}/operation.py {root} worker >{root}/replacement.log 2>&1 </dev/null & echo $!"
            )
        )
    command("release", {"id": op})
    time.sleep(max(0, tm["disconnected"] + 4 - now()))
    row["end_of_outage_probe"] = link.probe()
    tm["restoring"] = now()
    link.start()
    tm["ready"] = now()


def save(path, obj):
    temp = path.with_suffix(".partial")
    temp.write_text(json.dumps(obj, indent=2) + "\n")
    temp.replace(path)


def replay_fixture(path, direction, manage, base):
    original = json.loads(path.read_text())
    fixture = original["fixture"]
    bundle = path.with_suffix(".bundle").read_bytes()
    if (
        original["direction"] != direction
        or original["calibration"]
        or not re.fullmatch(r"ledger-[0-9a-f]{12}", fixture["project"])
        or not re.fullmatch(r"[0-9a-f]{40}", fixture["revision"])
        or hashlib.sha256(bundle).hexdigest() != original["bundle_sha256"]
    ):
        raise ValueError("source archive mismatch")
    dest = base + "/repos/" + fixture["project"]
    manage(f"base64 -d > {base}/source.bundle", input=base64.b64encode(bundle).decode())
    manage(shlex.join(["git", "clone", "-q", base + "/source.bundle", dest]))
    assert (
        manage(shlex.join(["git", "-C", dest, "rev-parse", "HEAD"]))
        == fixture["revision"]
    )
    return fixture, bundle


def run(args):
    binary = Path.home() / ".local/bin/handoff"
    arms = ["handoff", "ssh"] if args.direction == "a-b" else ["ssh", "handoff"]
    case = "pass" if args.direction == "a-b" else "fail"
    rows = [{"arm": a, "phase": "unstarted", "passed": False} for a in arms]
    data = {
        "direction": args.direction,
        "case": case,
        "model": MODEL,
        "rows": rows,
        "handoff_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "calibration": args.calibration,
        "scoped_replay": bool(args.scoped_replay),
    }
    if args.out.with_suffix(".bundle").exists():
        raise FileExistsError("choose an unused bundle path")
    args.out.touch(exist_ok=False)
    save(args.out, data)

    def remote(s):
        return subprocess.check_output(
            ["ssh", "-T", "-o", "BatchMode=yes", "peer", s], text=True
        ).strip()

    zone_cmd = [
        "curl",
        "-fsS",
        "--max-time",
        "5",
        "-H",
        "Metadata-Flavor: Google",
        "http://metadata.google.internal/computeMetadata/v1/instance/zone",
    ]
    data["origin_zone"] = subprocess.check_output(zone_cmd, text=True).rsplit("/", 1)[
        -1
    ]
    data["destination_zone"] = remote(shlex.join(zone_cmd)).rsplit("/", 1)[-1]
    assert [data["origin_zone"], data["destination_zone"]] == [
        "us-central1-" + s for s in args.direction.split("-")
    ]
    data["source_sha256"] = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in HERE.glob("*.py")
    }
    base = remote("mktemp -d /tmp/hgfix-XXXXXXXX")
    assert base.startswith("/tmp/hgfix-") and base.count("/") == 2
    try:
        fixture = None
        for row in rows:
            arm = row["arm"]
            token = secrets.token_hex(32)
            with tempfile.TemporaryDirectory(prefix="hgr-", dir="/tmp") as name:
                local = Path(name)
                with prior.devices(
                    "peer", binary, local, token, prepare_receiver=prepare
                ) as dev:
                    root = dev["root"]
                    cmd = dev["command"]
                    manage = dev["remote"]
                    assert dev["linux_binary_sha256"] == data["handoff_sha256"]
                    if fixture is None:
                        if args.scoped_replay:
                            fixture, bundle = replay_fixture(
                                args.scoped_replay, args.direction, manage, base
                            )
                        else:
                            fixture = json.loads(
                                manage(
                                    f"python3 {root}/operation.py {base} fixture",
                                    input=json.dumps({"case": case}),
                                )
                            )
                            bundle = base64.b64decode(
                                manage(
                                    f"git -C {base}/repos/{fixture['project']} bundle create - --all | base64 -w0"
                                ),
                                validate=True,
                            )
                        args.out.with_suffix(".bundle").write_bytes(bundle)
                        data.update(
                            fixture=fixture,
                            bundle_sha256=hashlib.sha256(bundle).hexdigest(),
                        )
                    op = str(uuid.uuid4())
                    cmd("register", {"id": op, "base": base, "fixture": fixture})
                    log = local / "events"
                    log.touch()
                    conf = prior.configs(
                        dev,
                        "peer",
                        token,
                        dev["url"],
                        ROOT / "adapters/remote_mcp.py",
                        log,
                        fixture["revision"],
                        op,
                    )[arm]
                    row.update(
                        phase="started",
                        session=str(uuid.uuid4()),
                        transcript=[],
                        operation=op,
                    )
                    save(args.out, data)
                    try:
                        with ThreadPoolExecutor(1) as pool:
                            monitor = pool.submit(fault, dev, arm, op, log, row)
                            start = time.monotonic()
                            try:
                                invoked = subprocess.run(
                                    [sys.executable, str(HERE / "session.py")],
                                    input=json.dumps(
                                        dict(
                                            conf=conf,
                                            arm=arm,
                                            task=fixture,
                                            session_id=row["session"],
                                            scoped=bool(args.scoped_replay),
                                        )
                                    ),
                                    capture_output=True,
                                    text=True,
                                    timeout=120,
                                )
                                frame = [
                                    json.loads(line)
                                    for line in invoked.stdout.splitlines()
                                ]
                                row["caller_exit"] = invoked.returncode
                                row["same_session"] = bool(frame) and all(
                                    e["session"] == row["session"] for e in frame
                                )
                                row["transcript"] = [e["message"] for e in frame]
                                if invoked.returncode:
                                    row["caller_error"] = (
                                        invoked.stderr.strip().splitlines()[-1][:200]
                                    )
                            except Exception as err:
                                row["caller_error"] = (
                                    f"{type(err).__name__}: {str(err)[:200]}"
                                )
                            row["elapsed_s"] = time.monotonic() - start
                            monitor.result()
                        row["at_closure"] = cmd("state", {"id": op})
                        start = time.monotonic()
                        time.sleep(15)
                        row["after_drain"] = cmd("state", {"id": op})
                        row["drain_s"] = time.monotonic() - start
                        row["audit"] = cmd("audit", fixture)
                        row["connector"] = prior.events(log)
                        raw = manage(
                            f"cat {root}/application.jsonl 2>/dev/null || true"
                        )
                        row["application"] = [
                            json.loads(line) for line in raw.splitlines()
                        ]
                        from check import grade

                        row["checks"] = grade(data, row)
                        row["passed"] = all(row["checks"].values())
                    except Exception as err:
                        row["experiment_error"] = (
                            f"{type(err).__name__}: {str(err)[:200]}"
                        )
                    finally:
                        if "restart_pid" in row:
                            manage(
                                f"kill {int(row['restart_pid'])} 2>/dev/null || true"
                            )
                    row["phase"] = "finished"
                    save(args.out, data)
                    print(
                        arm,
                        row["passed"],
                        row.get("checks"),
                        row.get("caller_error"),
                        row.get("experiment_error"),
                        flush=True,
                    )
    finally:
        remote(shlex.join(["rm", "-rf", "--", base]))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("direction", choices=["a-b", "b-a"])
    p.add_argument("out", type=Path)
    p.add_argument("--calibration", action="store_true")
    p.add_argument(
        "--scoped-replay",
        type=Path,
        help="Repeat the archived checkout with the registered test name constrained at the sender.",
    )
    run(p.parse_args())
