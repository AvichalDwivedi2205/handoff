"""Two private OpenSSH masters. Only the disposable business master is ever interrupted."""

import json
import os
import re
import shlex
import subprocess as sp
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from direct import data_command
from native_effect import next_line

HERE = Path(__file__).resolve().parent
BASE = [
    "ssh",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ConnectTimeout=8",
]


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(4)
    except sp.TimeoutExpired:
        proc.kill()
        proc.wait(4)


def wait(check, seconds=10):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if check():
            return
        time.sleep(0.04)
    raise TimeoutError("private service readiness")


class Link:
    def __init__(self, host, local, root, remote):
        self.host, self.local, self.root, self.remote = host, local, root, remote
        self.path = local / "data"
        self.proc = None

    def probe(self):
        return sp.run(
            data_command(self.path, self.host, "true"),
            stdout=sp.DEVNULL,
            stderr=sp.DEVNULL,
            timeout=3,
        ).returncode

    def start(self):
        # OpenSSH unlinks stream-local forward listeners differently by platform.
        # Keep both private endpoints fresh when this process is restarted.
        self.path.unlink(missing_ok=True)
        (self.local / "to.sock").unlink(missing_ok=True)
        self.remote(shlex.join(["rm", "-f", "--", str(self.root / "to.sock")]))
        self.proc = sp.Popen(
            [
                *BASE,
                "-S",
                self.path,
                "-M",
                "-N",
                "-o",
                "ExitOnForwardFailure=yes",
                "-L",
                f"{self.local}/to.sock:{self.root}/in.sock",
                "-R",
                f"{self.root}/to.sock:{self.local}/in.sock",
                self.host,
            ],
            stdin=sp.DEVNULL,
            stdout=sp.DEVNULL,
            stderr=sp.DEVNULL,
        )
        wait(
            lambda: (
                self.proc.poll() is None and self.path.is_socket() and self.probe() == 0
            )
        )
        if (
            not (self.local / "to.sock").is_socket()
            or self.remote(
                shlex.join(["test", "-S", str(self.root / "to.sock")]) + " && echo yes"
            )
            != "yes"
        ):
            raise RuntimeError("forwarding sockets not ready")

    def stop(self):
        if self.proc is not None:
            stop(self.proc)


@contextmanager
def devices(
    host, binary, local, token, *, prepare_receiver=None, remote_binary=None, trace=False
):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
        raise ValueError("invalid host")
    with ExitStack() as stack:
        master = local / "management"
        control = sp.Popen(
            [*BASE, "-S", master, "-M", "-N", host],
            stdin=sp.DEVNULL,
            stdout=sp.DEVNULL,
            stderr=sp.DEVNULL,
        )
        stack.callback(stop, control)
        wait(lambda: master.is_socket() and control.poll() is None)

        def remote(line, **kw):
            return sp.check_output(
                data_command(master, host, line), text=True, timeout=110, **kw
            ).strip()

        root = Path(remote("mktemp -d /tmp/hrr-XXXXXXXX"))
        if not re.fullmatch(r"/tmp/hrr-[A-Za-z0-9]+", str(root)):
            raise ValueError("unrecognized scratch path")
        stack.callback(remote, shlex.join(["rm", "-rf", "--", str(root)]))
        rb = str(remote_binary) if remote_binary else remote('printf %s "$HOME/.local/bin/handoff"')
        sha = remote(shlex.join(["sha256sum", rb])).split()[0]

        def write(name, data):
            remote("cat > " + shlex.quote(str(root / name)), input=data)

        write("binary", rb)
        write("receiver.py", (HERE.parent / "receiver.py").read_text())
        write("operation.py", (HERE / "operation.py").read_text())
        if prepare_receiver is not None:
            prepare_receiver(write)

        def command(action, req=None):
            raw = remote(
                shlex.join(["python3", str(root / "operation.py"), str(root), action]),
                input=json.dumps(req) if req else "",
            )
            return json.loads(raw) if raw else None

        command("init")
        lc = [str(binary), "--home", str(local / "profile")]
        rc = [rb, "--home", str(root / "profile")]

        def flags(path):
            return [
                "init",
                "--host",
                "manual",
                "--thread",
                "synthetic",
                "--project",
                str(path),
            ]

        a = json.loads(sp.check_output([*lc, *flags(local)], text=True))["public_key"]
        b = json.loads(remote(shlex.join([*rc, *flags(root)])))["public_key"]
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
                    "socket:" + str(root / "to.sock"),
                ]
            )
        )
        env = os.environ.copy()
        if trace:
            env["HANDOFF_PHASE_TRACE"] = str(local / "phases")
        service = sp.Popen(
            [*lc, "serve", "--socket", local / "in.sock"], stdout=sp.DEVNULL, env=env
        )
        stack.callback(stop, service)

        def remote_process(args, log):
            if trace:
                args = ["env", f"HANDOFF_PHASE_TRACE={root}/phases", *args]
            line = shlex.join(args)
            pid = remote(f"nohup {line} >{root}/{log} 2>&1 </dev/null & echo $!")
            if not pid.isdecimal():
                raise ValueError("bad private service PID")
            stack.callback(remote, "kill " + pid + " 2>/dev/null || true")

        remote_process([*rc, "serve", "--socket", str(root / "in.sock")], "service.log")
        link = Link(host, local, root, remote)
        stack.callback(link.stop)
        link.start()
        remote_process(
            ["python3", str(root / "operation.py"), str(root), "worker"], "worker.log"
        )
        wait(
            lambda: remote(f"test -f {root}/review-ready && echo yes || true") == "yes"
        )
        gateway = sp.Popen(
            [
                *lc,
                "a2a",
                "--peer",
                "peer",
                "--listen",
                "127.0.0.1:0",
                "--skills-file",
                HERE.parent / "skill.json",
            ],
            env=dict(env, HANDOFF_A2A_TOKEN=token),
            stderr=sp.PIPE,
            text=True,
        )
        stack.callback(stop, gateway)
        match = re.fullmatch(
            r"Handoff A2A listening on (127\.0\.0\.1:\d+)", next_line(gateway.stderr, 8)
        )
        if not match:
            raise ValueError("gateway failed to start")
        yield dict(
            root=root,
            link=link,
            remote=remote,
            command=command,
            url="http://" + match[1],
            linux_binary_sha256=sha,
        )
