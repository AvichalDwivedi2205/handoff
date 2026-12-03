"""Compare a shared writer, the native observer and a separate method-filtering proxy."""

import argparse
import hashlib
import json
import os
import re
import secrets
import select
import shlex
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import verify

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path.insert(0, str(BENCH.parent))
from effect_crash import paired_devices, stop

OLD = "f378b1d5a5d95652dd562eeae65ceac53b546cb5e9684387913af33afc0b2f41"
LINUX = "964d3ba2541d5344226dcd0a5bf07e52733b65decb00f5d9cfa698b3a030a4df"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def banner(pipe):
    if not select.select([pipe], [], [], 12)[0]:
        raise TimeoutError("listener startup")
    return pipe.readline().strip()


@contextmanager
def service(alias, binary, owner, reader, arm):
    controls = {}

    @contextmanager
    def worker(remote, root):
        for src in (
            BENCH / "clarification_worker.py",
            BENCH / "history-resume/application.py",
            HERE / "worker.py",
        ):
            remote("cat > " + shlex.quote(str(root / src.name)), input=src.read_text())
        launch = shlex.join(["python3", str(root / "worker.py"), str(root)])
        pid = remote(f"nohup {launch} >{root}/observer.log 2>&1 </dev/null & echo $!")
        assert pid.isdecimal()

        def release(tag):
            assert re.fullmatch("[a-f0-9]{16}", tag)
            remote(shlex.join(["touch", str(root / ("record-" + tag))]))

        def ledger(tag):
            args = shlex.join(
                ["python3", str(root / "application.py"), str(root), "audit"]
            )
            return json.loads(remote(args, input=json.dumps({"tag": tag})))

        controls.update(release=release, ledger=ledger)
        try:
            yield
        finally:
            remote("kill " + pid + " 2>/dev/null || true")

    with ExitStack() as stack:
        _, _, local, pin = stack.enter_context(
            paired_devices(alias, binary, None, receiver_setup=worker)
        )
        assert pin == LINUX
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("HANDOFF_A2A_READ_TOKEN", "HANDOFF_A2A_TOKEN")
        }
        env["HANDOFF_A2A_TOKEN"] = owner
        if arm == "native_reader":
            env["HANDOFF_A2A_READ_TOKEN"] = reader
        gateway = subprocess.Popen(
            [
                str(binary.resolve()),
                "--home",
                str(local / "profile"),
                "a2a",
                "--peer",
                "peer",
                "--listen",
                "127.0.0.1:0",
            ],
            stderr=subprocess.PIPE,
            env=env,
            text=True,
        )
        stack.callback(gateway.stderr.close)
        stack.callback(stop, gateway)
        start = re.fullmatch(
            r"Handoff A2A listening on (127\.0\.0\.1:\d+)", banner(gateway.stderr)
        )
        if not start:
            raise RuntimeError("gateway startup")
        upstream = "http://" + start[1] + "/a2a"
        view = upstream
        if arm == "proxy_reader":
            proxy = subprocess.Popen(
                [sys.executable, HERE / "proxy.py"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                env={k: v for k, v in env.items() if not k.startswith("HANDOFF_")},
            )
            stack.callback(proxy.stdout.close)
            stack.callback(stop, proxy)
            proxy.stdin.write(
                json.dumps({"upstream": upstream, "owner": owner, "reader": reader})
                + "\n"
            )
            proxy.stdin.close()
            port = banner(proxy.stdout)
            assert port.isdecimal()
            view = "http://127.0.0.1:" + port + "/a2a"
        yield upstream, view, controls


def call(url, token, method, params):
    hdr = {
        "Content-Type": "application/json",
        "A2A-Version": "1.0",
        "Accept": "application/json, text/event-stream",
    }
    if token is not None:
        hdr["Authorization"] = "Bearer " + token
    packet = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    req = Request(url, data=json.dumps(packet).encode(), headers=hdr)
    try:
        return urlopen(req, timeout=35)
    except HTTPError as exc:
        return exc


def frames(response):
    for line in response:
        if line.startswith(b"data:"):
            event = json.loads(line.removeprefix(b"data:"))
            yield event


def read(url, token, params):
    with call(url, token, "GetTask", params) as response:
        if response.code != 200:
            raise ValueError("GetTask " + str(response.code))
        return json.load(response)["result"]


def send(url, token, method, msg, immediate=False):
    with call(
        url,
        token,
        method,
        {"message": msg, "configuration": {"returnImmediately": immediate}},
    ) as response:
        observation = {"http": response.code}
        if response.code == 200:
            observation["responses"] = (
                list(frames(response))
                if method == "SendStreamingMessage"
                else [json.load(response)]
            )
        return observation


def auth_check(url, token, tid):
    with call(url, token, "GetTask", {"id": tid, "historyLength": 2}) as response:
        raw = response.read()
        try:
            value = json.loads(raw)
        except ValueError:
            value = None
        return {
            "http": response.code,
            "has_result": isinstance(value, dict) and "result" in value,
            "contains_task_id": tid.encode() in raw,
        }


def message(text, root=None, ctx=None):
    msg = {
        "messageId": str(uuid.uuid4()),
        "parts": [{"text": text}],
        "role": "ROLE_USER",
    }
    if root:
        msg.update(taskId=root, contextId=ctx)
    return msg


def ready(url, token, tid):
    end = time.monotonic() + 30
    while time.monotonic() < end:
        t = read(url, token, {"id": tid})
        if t["status"]["state"] == "TASK_STATE_COMPLETED":
            return
        time.sleep(0.15)
    raise TimeoutError("terminal state")


def experiment(row, up, view, controls, writer, viewer):
    tag = secrets.token_hex(8)
    row.update(tag=tag, root_message=message("record-" + tag))
    submit = send(up, writer, "SendMessage", row["root_message"], immediate=True)
    task = submit["responses"][0]["result"]["task"]
    root, ctx = task["id"], task["contextId"]
    row.update(initial=task, live=[])
    with call(view, viewer, "SubscribeToTask", {"id": root}) as response:
        row["subscribe_http"] = response.status
        stream = frames(response)
        first = next(stream)
        row["live"].append(first)
        assert first["result"]["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"
        controls["release"](tag)
        row["live"].extend(stream)
    row["paused"] = read(view, viewer, {"id": root, "historyLength": 2})
    row["auth"] = {
        k: auth_check(view, key, root)
        for k, key in (("missing", None), ("wrong", secrets.token_hex(32)))
    }
    row["before"] = controls["ledger"](tag)
    attempt = message("amber", root, ctx)
    row["viewer_message"] = attempt
    reply = send(view, viewer, row["method"], attempt)
    row["viewer_response"] = reply
    if reply["http"] == 403:
        row["after_denial"] = controls["ledger"](tag)
        row["after_denial_task"] = read(view, viewer, {"id": root, "historyLength": 2})
        row["owner_message"] = message("teal", root, ctx)
        row["owner_response"] = send(up, writer, "SendMessage", row["owner_message"])
    ready(up, writer, root)
    row["before_terminal_read"] = controls["ledger"](tag)
    row["terminal"] = read(view, viewer, {"id": root, "historyLength": 3})
    row["after_terminal_read"] = controls["ledger"](tag)


def main(opts):
    assert (
        digest(opts.baseline) == OLD and digest(opts.candidate) == opts.candidate_sha256
    )
    arms = ("shared_writer", "native_reader", "proxy_reader")
    report = {
        "registration": opts.plan,
        "baseline_revision": "21bc05f77e8bf8acd0701adba73a981735f202ac",
        "candidate_revision": opts.candidate_revision,
        "candidate_sha256": opts.candidate_sha256,
        "baseline_sha256": OLD,
        "linux_sha256": LINUX,
        "credentialed_services": {
            "shared_writer": ["gateway"],
            "native_reader": ["gateway"],
            "proxy_reader": ["gateway", "proxy"],
        },
        "assignments": [
            {"arm": arm, "method": method, "dispatch": "unscheduled"}
            for arm in arms
            for method in ("SendMessage", "SendStreamingMessage")
        ],
    }

    def save():
        tmp = opts.output.with_suffix(".partial")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        os.replace(tmp, opts.output)

    with opts.output.open("x"):
        pass
    save()
    for arm in arms:
        rows = [row for row in report["assignments"] if row["arm"] == arm]
        owner = secrets.token_hex(32)
        viewer = owner if arm == "shared_writer" else secrets.token_hex(32)
        binary = opts.candidate if arm == "native_reader" else opts.baseline
        try:
            with service(opts.host, binary, owner, viewer, arm) as (up, view, controls):
                for row in rows:
                    row["dispatch"] = "started"
                    save()
                    try:
                        experiment(row, up, view, controls, owner, viewer)
                        row["dispatch"] = "finished"
                    except Exception as exc:  # noqa: BLE001 - retain every case.
                        row["dispatch"] = "error"
                        row["error_class"] = type(exc).__name__
                    save()
                    print(arm, row["method"], row["dispatch"], flush=True)
        except Exception as exc:  # noqa: BLE001 - retain setup failures.
            for row in rows:
                if row["dispatch"] == "unscheduled":
                    row["setup_error"] = type(exc).__name__
            save()
    verify.main(opts.output)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--host", required=True)
    p.add_argument("--baseline", required=True, type=Path)
    p.add_argument("--candidate", required=True, type=Path)
    p.add_argument("--candidate-sha256", required=True)
    p.add_argument("--candidate-revision", required=True)
    p.add_argument("--plan", required=True)
    p.add_argument("--output", required=True, type=Path)
    main(p.parse_args())
