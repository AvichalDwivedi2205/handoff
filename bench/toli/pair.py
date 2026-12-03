"""Isolate the pinned Toli release on two physical devices using its supported invite flow."""

import hashlib
import re
import shlex
import socket
import subprocess as sp
import tarfile
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from native_effect import SSH, stop

HERE = Path(__file__).resolve().parent
A2A = HERE.parent / "a2a"
ARCHIVES = {
    "darwin_arm64": "5f060589bb503572bb93403c28ff7d27da8fa32bc215c876dbdb9db087ce94bc",
    "linux_amd64": "d15f214162133035f02d944cf65f4bc7bc4829d4f334c735698c226bb93dbfae",
}


def release(asset_dir, root):
    binaries = {}
    manifest = (asset_dir / "checksums.txt").read_text().splitlines()
    hashes = {}
    for platform, expected in ARCHIVES.items():
        archive = asset_dir / ("toli_" + platform + ".tar.gz")
        if (
            hashlib.sha256(archive.read_bytes()).hexdigest() != expected
            or f"{expected}  {archive.name}" not in manifest
        ):
            raise ValueError("release archive checksum mismatch")
        with tarfile.open(archive) as tar:
            data = tar.extractfile("toli").read()
        binary = root / ("toli-" + platform)
        binary.write_bytes(data)
        binary.chmod(0o700)
        binaries[platform] = binary
        hashes[platform] = hashlib.sha256(data).hexdigest()
    return binaries, hashes


def addresses(directory, ports):
    admin, mcp, a2a = (f"127.0.0.1:{p}" for p in ports)
    env = [
        "env",
        "-u",
        "TOLI_ADMIN_TOKEN",
        f"TOLI_HOME={directory}/profile",
        "TOLI_ADMIN_ADDR=" + admin,
        "TOLI_MCP_ADDR=" + mcp,
    ]
    daemon = [
        "daemon",
        "--admin-listen",
        admin,
        "--mcp-listen",
        mcp,
        "--a2a-listen",
        a2a,
        "--public-url",
        "http://" + a2a,
    ]
    return env, daemon


def run(args, **kwargs):
    proc = sp.run(args, capture_output=True, **kwargs)
    if proc.returncode:
        # Commands can contain an ephemeral invite. Never expose the command or its stderr.
        raise RuntimeError("subprocess exited " + str(proc.returncode))
    return proc.stdout.strip()


@contextmanager
def toli_pair(host, asset_dir):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
        raise ValueError("invalid SSH alias")
    with (
        tempfile.TemporaryDirectory(prefix="ht-", dir="/tmp") as tmp,
        ExitStack() as stack,
    ):
        local = Path(tmp)
        binaries, hashes = release(asset_dir, local)
        master = [*SSH, "-S", str(local / "ctl")]
        mgmt = sp.Popen([*master, "-M", "-N", host])
        stack.callback(stop, mgmt)
        for _ in range(60):
            if (local / "ctl").is_socket():
                break
            time.sleep(0.1)

        def remote(command, **kw):
            return run([*master, host, command], timeout=60, **kw)

        directory = Path(remote("mktemp -d /tmp/ht-XXXXXXXX", text=True))
        if not re.fullmatch(r"/tmp/ht-[A-Za-z0-9]+", str(directory)):
            raise RuntimeError("unexpected temporary directory")
        stack.callback(remote, shlex.join(["rm", "-rf", "--", str(directory)]))

        paths = [
            (binaries["linux_amd64"], "toli"),
            (HERE / "device.py", "device.py"),
            (A2A / "clarification_worker.py", "clarification_worker.py"),
        ]
        for source, name in paths:
            remote(
                "cat > " + shlex.quote(str(directory / name)), input=source.read_bytes()
            )
        remote(shlex.join(["chmod", "700", str(directory / "toli")]))
        if (
            remote(
                shlex.join(["sha256sum", str(directory / "toli")]), text=True
            ).split()[0]
            != hashes["linux_amd64"]
        ):
            raise RuntimeError("uploaded binary checksum mismatch")

        def daemon(command):
            pid = remote(
                f"nohup {command} >{directory}/daemon.log 2>&1 </dev/null & echo $!",
                text=True,
            )
            if not pid.isdecimal():
                raise RuntimeError("missing daemon PID")
            stack.callback(remote, f"kill {pid} 2>/dev/null || true")

        # Choose six available ports on the Mac, then reserve the same six on Linux
        # for a preflight. Daemons and SSH listen on different subsets of these ports.
        with ExitStack() as sockets:
            ports = []
            for _ in range(6):
                sock = sockets.enter_context(socket.socket())
                sock.bind(("127.0.0.1", 0))
                ports.append(sock.getsockname()[1])
            code = (
                "import socket,sys; ss=[socket.socket() for _ in sys.argv[1:]]; "
                "[s.bind(('127.0.0.1',int(p))) for s,p in zip(ss,sys.argv[1:])]"
            )
            remote(shlex.join(["python3", "-c", code, *map(str, ports)]))
        le, ld = addresses(local, ports[:3])
        re_, rd = addresses(directory, ports[3:])
        lc = [*le, str(binaries["darwin_arm64"])]
        rc = [*re_, str(directory / "toli")]
        service = sp.Popen([*lc, *ld], stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        stack.callback(stop, service)
        daemon(shlex.join([*rc, *rd]))
        route = sp.Popen(
            [
                *SSH,
                "-o",
                "ControlPath=none",
                "-o",
                "ExitOnForwardFailure=yes",
                "-N",
                "-L",
                f"127.0.0.1:{ports[5]}:127.0.0.1:{ports[5]}",
                "-R",
                f"127.0.0.1:{ports[2]}:127.0.0.1:{ports[2]}",
                host,
            ]
        )
        stack.callback(stop, route)

        def here(*args):
            return run([*lc, *args], text=True, timeout=40)

        def there(*args):
            return remote(shlex.join([*rc, *args]), text=True)

        for _ in range(80):
            try:
                here("agent", "list")
                there("agent", "list")
                with socket.create_connection(("127.0.0.1", ports[5]), timeout=0.3):
                    pass
                break
            except (OSError, RuntimeError):
                time.sleep(0.1)
        else:
            raise RuntimeError("loopback daemons or tunnel unavailable")
        here("agent", "add", "alice")
        there("agent", "add", "bob")
        invite = re.search(
            r"toli peer accept <agent> (\S+)", here("peer", "invite", "alice", "bob")
        )[1]
        there("peer", "accept", "bob", invite)
        url = r"mcp_url\s+(http://127\.0\.0\.1:\d+/mcp/\S+)"
        source_url = re.search(url, here("agent", "new-token", "alice"))[1]
        destination_url = re.search(url, there("agent", "new-token", "bob"))[1]
        remote(
            "cat > " + shlex.quote(str(directory / "agent-url")),
            text=True,
            input=destination_url,
        )
        command = shlex.join(
            ["python3", "-u", str(directory / "device.py"), str(directory)]
        )
        worker = sp.Popen(
            [*master, host, f"exec {command}"],
            stdin=sp.DEVNULL,
            stdout=sp.PIPE,
            stderr=sp.DEVNULL,
            text=True,
        )
        # The worker may be blocked inside its MCP client on shutdown. Register
        # its exact PID for cleanup instead of relying on SSH hangup semantics.
        from native_effect import next_line

        stack.callback(stop, worker)
        ready = re.fullmatch(r"ready (\d+)", next_line(worker.stdout, 12))
        if not ready:
            raise RuntimeError("receiver failed to initialize")
        stack.callback(remote, f"kill {ready[1]} 2>/dev/null || true")

        def audit(q):
            import json

            cmd = shlex.join(
                [
                    "python3",
                    str(directory / "clarification_worker.py"),
                    str(directory),
                    "audit",
                ]
            )
            return json.loads(remote(cmd, text=True, input=json.dumps(q)))

        yield source_url, audit, hashes
