"""Start private paired gateway/worker or a separate Linux JS SDK server."""

import json
import os
import re
import shlex
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path

from clarification import SSH, next_line, peer, stop
from effect_crash import paired_devices

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent


def put(remote, path, source):
    remote("cat > " + shlex.quote(str(path)), input=source.read_text())


@contextmanager
def handoff(host, binary, token, remote_binary=None):
    info = {}

    @contextmanager
    def receiver(remote, root):
        put(remote, root / "clarification_worker.py", BENCH / "clarification_worker.py")
        put(remote, root / "application.py", HERE / "application.py")
        args = ["python3", str(root / "application.py"), str(root)]
        pid = remote(
            f"nohup {shlex.join([*args, 'run'])} >{root}/history-worker.log 2>&1 </dev/null & echo $!"
        )
        if not pid.isdecimal():
            raise RuntimeError("receiver boot failed")
        info["audit"] = lambda req: json.loads(
            remote(shlex.join([*args, "audit"]), input=json.dumps(req))
        )
        try:
            yield
        finally:
            remote("kill " + pid + " 2>/dev/null || true")

    with ExitStack() as stack:
        _, _, local, digest = stack.enter_context(
            paired_devices(host, binary, remote_binary, receiver_setup=receiver)
        )
        active = None
        address = "127.0.0.1:0"

        def close():
            if active is not None and active.poll() is None:
                stop(active)

        stack.callback(close)

        def restart():
            nonlocal active, address
            last = active.pid if active else None
            close()
            active = subprocess.Popen(
                [
                    str(binary),
                    "--home",
                    local / "profile",
                    "a2a",
                    "--peer",
                    "peer",
                    "--listen",
                    address,
                ],
                env=dict(os.environ, HANDOFF_A2A_TOKEN=token),
                stderr=subprocess.PIPE,
                text=True,
            )
            match = re.fullmatch(
                r"Handoff A2A listening on (127\.0\.0\.1:\d+)",
                next_line(active.stderr, 8),
            )
            if not match or (last is not None and match[1] != address):
                raise RuntimeError("gateway restart lost address")
            address = match[1]
            return last != active.pid

        restart()
        yield "http://" + address, info["audit"], restart, digest


@contextmanager
def js_fixture(host):
    def remote(line, **kw):
        return subprocess.check_output(
            [*SSH, host, line], text=True, timeout=220, **kw
        ).strip()

    directory = Path(remote("mktemp -d /tmp/hhistory-XXXXXXXX"))
    if not re.fullmatch(r"/tmp/hhistory-[a-zA-Z0-9]+", str(directory)):
        raise ValueError("unexpected JS scratch")
    try:
        for src, target in [
            (BENCH / "package.json", "package.json"),
            (BENCH / "package-lock.json", "package-lock.json"),
            (BENCH / "clarification_host.py", "clarification_host.py"),
            (HERE / "control.mjs", "clarification_agent.mjs"),
            (HERE / "application.py", "application.py"),
        ]:
            put(remote, directory / target, src)
        line = shlex.join(
            [
                "npm",
                "ci",
                "--cache",
                str(directory / "npm-cache"),
                "--no-audit",
                "--no-fund",
            ]
        )
        remote(
            "cd " + shlex.quote(str(directory)) + " && " + line + " >install.log 2>&1"
        )
        yield directory
    finally:
        remote(shlex.join(["rm", "-rf", "--", str(directory)]))


@contextmanager
def js_server(host, directory, token):
    with peer(host, directory, token) as (base, rpc, version):
        yield base, rpc, lambda: rpc({"op": "restart"})["restarted"], version
