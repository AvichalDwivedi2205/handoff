"""Run the registered Code Mode restart experiment with an actual Linux caller."""

import argparse
import hashlib
import json
import os
import platform
import secrets
import shlex
import shutil
import signal
import socket
import subprocess as sp
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
CLIENT = """
import json, sys
from urllib.request import Request, urlopen
x = json.load(sys.stdin)
req = Request(x["url"], data=json.dumps(x["body"]).encode(),
              headers={"Content-Type":"application/json", "Authorization":"Bearer " + x["token"]})
with urlopen(req, timeout=20) as r:
    print(json.dumps(json.load(r)))
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local(url, token, body=None):
    req = Request(url, None if body is None else json.dumps(body).encode(),
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urlopen(req, timeout=5) as response:
        return json.load(response)


@contextmanager
def runtime(project, work, port, token):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CF_", "CLOUDFLARE_"))}
    env.update(CI="1", WRANGLER_SEND_METRICS="false", WRANGLER_LOG_PATH=str(work / "wrangler.log"))
    command = [str(project / "node_modules/.bin/wrangler"), "dev", "--local",
               "--config", "codemode-wrangler.jsonc", "--ip", "127.0.0.1", "--port", str(port),
               "--persist-to", str(work / "state"), "--log-level", "warn"]
    with (work / "output.log").open("a") as log:
        proc = sp.Popen(command, cwd=work, env=env, stdout=log, stderr=sp.STDOUT, start_new_session=True)
        try:
            for _ in range(200):
                if proc.poll() is not None:
                    raise RuntimeError("Wrangler exited before readiness")
                try:
                    boot = local(f"http://127.0.0.1:{port}", token)["boot"]
                except (OSError, URLError):
                    time.sleep(0.1)
                    continue
                break
            else:
                raise TimeoutError("Wrangler did not become ready")
            yield proc.pid, boot
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            proc.wait(timeout=10)


@contextmanager
def device(host, work, port, token):
    mux = str(work / "mux")
    args = [*SSH, "-S", mux]
    sp.run([*args, "-M", "-fN", host], check=True, timeout=15)
    try:
        peer = sp.check_output([*args, host, "uname -sm"], text=True, timeout=10).strip()
        require(peer.startswith("Linux "), "the caller must be a separate Linux host")
        forward = sp.check_output([*args, "-O", "forward", "-R", f"127.0.0.1:0:127.0.0.1:{port}", host],
                                  text=True, timeout=10).strip()
        url = f"http://127.0.0.1:{int(forward)}"

        def call(name, op, **kwargs):
            body = {"name": name, "op": op, **kwargs}
            data = json.dumps({"url": url, "token": token, "body": body})
            reply = sp.check_output([*args, host, shlex.join(["python3", "-c", CLIENT])],
                                    input=data, text=True, timeout=30)
            return json.loads(reply)

        yield peer, call
    finally:
        sp.run([*args, "-O", "exit", host], stderr=sp.DEVNULL, timeout=8)


def park(row, name, call, audit):
    opened = call(name, "park")
    row["park_status"] = opened["status"]
    require(opened["status"] == "paused", "execution failed to park")
    item, = call(name, "pending")
    require(item["executionId"] == opened["executionId"] and item["connector"] == "records"
            and item["method"] == "select", "pending approval did not address this selection")
    ledger = audit(name)
    row["before"] = [r["operation"] for r in ledger]
    require(row["before"] == ["lookup"] and len(ledger[0]["receipt"]) == 36, "wrong initial ledger")
    return item, ledger[0]["receipt"]


def resolve(row, name, saved, call, audit):
    item, receipt = saved
    execution_id = item["executionId"]
    require(call(name, "pending") == [item], "pending approval changed after restart")
    reject = row["case"] == "reject"
    if reject:
        row["rejected"] = call(name, "reject", id=execution_id, seq=item["seq"])
        require(row["rejected"] is True, "rejection failed")
    else:
        result = call(name, "approve", id=execution_id)
        row["approval_status"] = result["status"]
        row["linux_received_original_receipt"] = (result.get("result") == receipt)
        require(result.get("executionId") == execution_id and result["status"] == "completed"
                and row["linux_received_original_receipt"], "approval failed to return original receipt")
        if row["case"] == "approve_twice":
            replay = call(name, "approve", id=execution_id)
            row["second_approval_status"] = replay.get("status")
            require(replay.get("executionId") == execution_id, "second response lost execution identity")
    ledger = audit(name)
    row["after"] = [r["operation"] for r in ledger]
    require(row["after"] == (["lookup"] if reject else ["lookup", "select"])
            and all(r["receipt"] == receipt for r in ledger), "wrong final application ledger")
    row["pending_after"] = len(call(name, "pending"))
    state, = call(name, "states")
    row["final_execution"] = state["status"]
    require(row["pending_after"] == 0 and state == {"id": execution_id, "status": "rejected" if reject else "completed"},
            "wrong terminal execution")
    row["passed"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="authorized Linux SSH alias")
    parser.add_argument("--project", type=Path, required=True, help="temporary project with npm ci using the published lock")
    parser.add_argument("--output", type=Path, required=True)
    opts = parser.parse_args()
    project = opts.project.resolve()
    rows = [{"case": case, "passed": False} for case in ("approve", "approve_twice", "reject")]
    info = {"assignments": rows, "runtime_os": platform.system() + " " + platform.machine(),
            "node": sp.check_output(["node", "--version"], text=True).strip(),
            "sha256": {name: sha(HERE / name) for name in
                       ("codemode_device.py", "codemode-device-plan.md", "codemode-worker.mjs", "codemode-wrangler.jsonc", "package-lock.json")}}
    with opts.output.open("x"):
        pass

    def save():
        partial = opts.output.with_suffix(".partial")
        partial.write_text(json.dumps(info, indent=2) + "\n")
        partial.replace(opts.output)

    save()
    with tempfile.TemporaryDirectory(dir=project, prefix="device-") as temp, tempfile.TemporaryDirectory(dir="/tmp", prefix="cfmux-") as sockdir:
        work = Path(temp)
        try:
            require(sha(project / "package-lock.json") == info["sha256"]["package-lock.json"], "dependency lock differs")
            lock = json.loads((project / "package-lock.json").read_bytes())["packages"]
            info["packages"] = {}
            for pkg in ("@cloudflare/codemode", "wrangler", "workerd"):
                installed = project / "node_modules" / pkg / "package.json"
                version = json.loads(installed.read_bytes())["version"]
                require(version == lock["node_modules/" + pkg]["version"], "dependency version differs from lock")
                info["packages"][pkg] = version
            info["sha256"]["installed_codemode_js"] = sha(project / "node_modules/@cloudflare/codemode/dist/index.js")
            for source in ("codemode-worker.mjs", "codemode-wrangler.jsonc"):
                shutil.copyfile(HERE / source, work / source)
            token = secrets.token_hex(32)
            (work / ".dev.vars").write_text("BENCH_TOKEN=" + token + "\n")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            def audit(name):
                return local(f"http://127.0.0.1:{port}", token, {"name": name, "op": "audit"})
            names = [uuid.uuid4().hex for _ in rows]
            saved = {}
            with device(opts.host, Path(sockdir), port, token) as (peer, call):
                info["caller_os"] = peer
                with runtime(project, work, port, token) as first:
                    for row, name in zip(rows, names):
                        try:
                            saved[name] = park(row, name, call, audit)
                        except Exception as exc:
                            row["park_error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                        save()
                with runtime(project, work, port, token) as second:
                    info["new_process_and_isolate"] = first[0] != second[0] and first[1] != second[1]
                    require(info["new_process_and_isolate"], "runtime restart did not change process and isolate")
                    for row, name in zip(rows, names):
                        if name not in saved:
                            continue
                        try:
                            resolve(row, name, saved[name], call, audit)
                        except Exception as exc:
                            row["decision_error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                        save()
        except Exception as exc:
            info["setup_error"] = str(exc) if isinstance(exc, (ValueError, TimeoutError, RuntimeError)) else type(exc).__name__
        save()
        if any(not row["passed"] for row in rows):
            log = work / "output.log"
            if log.exists():
                print(log.read_text()[-4800:].replace(token, "[redacted]"))
    print(json.dumps(rows, indent=2))
    return int(not all(row["passed"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
