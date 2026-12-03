"""Run a serial two-device lookup pilot with a Mac Claude CLI and a Linux Ollama instance."""

import argparse
import json
import re
import selectors
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

from device_peer import CLAUDE, QWEN

HELPER = Path(__file__).with_name("device_peer.py").resolve()


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait()


def event(worker, timeout):
    with selectors.DefaultSelector() as selector:
        selector.register(worker.stdout, selectors.EVENT_READ)
        if not selector.select(timeout):
            raise TimeoutError("receiver event timed out")
        return json.loads(worker.stdout.readline())


def assign(send, receive, direction, arm, block, interrupt=None):
    rid = str(uuid.uuid4())
    row = {"direction": direction, "arm": arm, "block": block, "exact": False}
    with sp.Popen(
        receive("receive", arm, rid), text=True, stdout=sp.PIPE, stdin=sp.PIPE
    ) as worker:
        try:
            manifest = event(worker, 12)
            start = time.monotonic()
            with sp.Popen(
                send("send", arm, rid, manifest["key"]),
                text=True,
                stdin=sp.DEVNULL,
                stdout=sp.PIPE,
            ) as source:
                try:
                    if interrupt:
                        if event(worker, 45) != {"accepted": rid}:
                            raise RuntimeError(
                                "fault trigger did not match the assigned request"
                            )
                        row["link_down_seconds"] = interrupt(worker)
                    output, _ = source.communicate(
                        timeout=max(0.01, 120 - (time.monotonic() - start))
                    )
                    row["seconds_to_origin"] = round(time.monotonic() - start, 3)
                    if source.returncode != 0:
                        raise sp.CalledProcessError(source.returncode, "source")
                    sender = json.loads(output)
                finally:
                    stop(source)
            receipt = json.loads(worker.communicate(timeout=12)[0])
            row.update(receipt)
            if interrupt:
                row["retry_observations"] = {
                    side: json.loads(
                        sp.check_output(
                            command("counts", arm, rid), text=True, timeout=8
                        )
                    )
                    for side, command in (("source", send), ("receiver", receive))
                }
            row["one_correct_tool_result"] = sender["calls"] == 1 and sender[
                "tool_digests"
            ] == [manifest["expected"]]
            row["origin_exact"] = manifest["expected"] == sender["final_digest"]
            row["exact"] = (
                row["receiver_exact"]
                and row["one_correct_tool_result"]
                and row["origin_exact"]
                and row["seconds_to_origin"] <= 120
                and row["receiver_model_calls"] == 1
                and row.get("receiver_rows", 1) == 1
                and worker.returncode == 0
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TimeoutError,
            sp.SubprocessError,
        ) as error:
            row["error"] = type(error).__name__
        finally:
            stop(worker)
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--config", type=Path)
    p.add_argument(
        "--remote-binary",
        help="absolute path to an isolated receiver binary on the remote host",
    )
    p.add_argument(
        "--binary", type=Path, default=HELPER.parents[1] / "target/release/handoff"
    )
    p.add_argument("--blocks", type=int, default=2)
    p.add_argument("--disconnect-seconds", type=int, choices=range(1, 16))
    p.add_argument(
        "--bridge",
        type=Path,
        help="include upstream Agent Bridge mcp-server/build/ssh.js",
    )
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.host) or args.blocks < 1:
        p.error("expected an SSH alias and at least one block")
    ssh = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]
    if args.config:
        ssh += ["-F", str(args.config.resolve())]

    def remote(command, **kwargs):
        return sp.check_output(
            [*ssh, args.host, command], timeout=20, text=True, **kwargs
        ).strip()

    def local_json(*cmd):
        return json.loads(sp.check_output(cmd, text=True, timeout=15))

    with (
        tempfile.TemporaryDirectory(prefix="hd-", dir="/tmp") as tmp,
        ExitStack() as cleanup,
    ):
        local = Path(tmp)
        remote_dir = remote("mktemp -d /tmp/hd-XXXXXXXX")
        if not re.fullmatch(r"/tmp/hd-[A-Za-z0-9]+", remote_dir):
            raise RuntimeError("unexpected remote scratch directory")
        cleanup.callback(remote, shlex.join(["rm", "-rf", "--", remote_dir]))
        there = Path(remote_dir)
        remote_binary = args.remote_binary or remote(
            'printf %s "$HOME/.local/bin/handoff"'
        )
        binary = str(args.binary.resolve())
        cp = {
            "bin": binary,
            "host": "claude",
            "disconnect_seconds": args.disconnect_seconds,
            "retry_control": bool(args.disconnect_seconds or args.bridge),
        }
        if args.bridge:
            # Confine upstream sftp to this experiment's already authenticated SSH master.
            # ProxyCommand=false prevents fallback to a fresh link during the outage.
            config = sp.check_output(
                [*ssh, "-G", args.host], text=True, stderr=sp.DEVNULL
            )

            def values(key):
                return [
                    v.split(" ", 1)[1]
                    for v in config.splitlines()
                    if v.startswith(key + " ")
                ]

            identity = next(
                str(Path(v).expanduser())
                for v in values("identityfile")
                if Path(v).expanduser().is_file()
            )
            machine = {
                "name": "peer",
                "host": args.host,
                "user": values("user")[0],
                "port": int(values("port")[0]),
                "key": identity,
            }
            (local / "bridge.json").write_text(
                json.dumps(
                    {
                        "module": str(args.bridge.resolve()),
                        "machine": machine,
                        "mailbox": str(there),
                    }
                )
            )
            shutil.copyfile(
                HELPER.with_name("device_sftp.mjs"), local / "device_sftp.mjs"
            )
            bindir = local / "bin"
            bindir.mkdir()
            wrapper = bindir / "sftp"
            real = [
                shutil.which("sftp"),
                "-o",
                "ControlPath=" + str(local / "master"),
                "-o",
                "ControlMaster=no",
                "-o",
                "ProxyCommand=false",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "UserKnownHostsFile=" + values("userknownhostsfile")[0],
            ]
            wrapper.write_text("#!/bin/sh\nexec " + shlex.join(real) + ' "$@"\n')
            wrapper.chmod(0o700)
        (local / "config.json").write_text(json.dumps(cp))
        shutil.copyfile(HELPER, local / HELPER.name)
        for name, content in [
            (HELPER.name, HELPER.read_text()),
            (
                "config.json",
                json.dumps(
                    {
                        "bin": remote_binary,
                        "host": "ollama",
                        "disconnect_seconds": args.disconnect_seconds,
                        "retry_control": bool(args.disconnect_seconds or args.bridge),
                    }
                ),
            ),
        ]:
            remote("cat > " + shlex.quote(str(there / name)), input=content)

        local_cli = [binary, "--home", str(local / "profile")]
        remote_cli = [remote_binary, "--home", str(there / "profile")]

        def cli_remote(*cmd):
            return json.loads(remote(shlex.join([*remote_cli, *map(str, cmd)])))

        lk = local_json(
            *local_cli,
            "init",
            "--host",
            "claude",
            "--thread",
            "dev-pilot",
            "--project",
            local,
        )["public_key"]
        rk = cli_remote(
            "init", "--host", "ollama", "--thread", "dev-pilot", "--project", there
        )["public_key"]
        local_json(
            *local_cli,
            "pair",
            "--name",
            "peer",
            "--key",
            rk,
            "--via",
            "socket:" + str(local / "to-peer.sock"),
        )
        cli_remote(
            "pair",
            "--name",
            "peer",
            "--key",
            lk,
            "--via",
            "socket:" + str(there / "to-peer.sock"),
        )
        daemon = sp.Popen(
            [*local_cli, "serve", "--socket", local / "mail.sock"], stdout=sp.DEVNULL
        )
        cleanup.callback(stop, daemon)
        rserve = shlex.join(
            [*remote_cli, "serve", "--socket", str(there / "mail.sock")]
        )
        pid = remote(f"nohup {rserve} >{there}/service.log 2>&1 </dev/null & echo $!")
        if not pid.isdecimal():
            raise RuntimeError("could not start remote receiver")
        cleanup.callback(remote, f"kill {pid} 2>/dev/null || true")
        forwards = []
        for sender, receiver, flag in [(local, there, "-L"), (there, local, "-R")]:
            for alias, dest in [
                ("to-peer.sock", "mail.sock"),
                ("to-control.sock", "control.sock"),
            ]:
                forwards.extend([flag, f"{sender / alias}:{receiver / dest}"])

        def connect():
            tunnel = sp.Popen(
                [
                    *ssh,
                    "-o",
                    "ControlMaster=yes",
                    "-o",
                    "ControlPersist=no",
                    "-S",
                    str(local / "master"),
                    "-o",
                    "ExitOnForwardFailure=yes",
                    *forwards,
                    "-o",
                    "StreamLocalBindUnlink=yes",
                    "-N",
                    args.host,
                ]
            )
            # Register cleanup before probing a new connection.
            cleanup.callback(stop, tunnel)
            for _ in range(60):
                if tunnel.poll() is not None:
                    raise RuntimeError("tunnel failed")
                if (
                    (local / "to-peer.sock").is_socket()
                    and (local / "mail.sock").is_socket()
                    and remote(
                        f"test -S {there}/mail.sock && test -S {there}/to-control.sock && echo yes || true"
                    )
                ):
                    break
                time.sleep(0.1)
            else:
                raise TimeoutError("tunnel setup timed out")
            return tunnel

        tunnel = connect()

        def interrupt(worker):
            nonlocal tunnel
            stop(tunnel)
            since = time.monotonic()
            worker.stdin.write("continue\n")
            worker.stdin.flush()
            # sshd can leave its forwarding socket names behind after disconnect.
            for name in ("to-peer.sock", "to-control.sock"):
                (local / name).unlink(missing_ok=True)
            remote(
                shlex.join(
                    [
                        "rm",
                        "-f",
                        "--",
                        str(there / "to-peer.sock"),
                        str(there / "to-control.sock"),
                    ]
                )
            )
            time.sleep(max(0, args.disconnect_seconds - (time.monotonic() - since)))
            tunnel = connect()
            return round(time.monotonic() - since, 3)

        def here(op, *tail):
            return [sys.executable, str(local / HELPER.name), op, str(local), *tail]

        def away(op, *tail):
            cmd = ["python3", str(there / HELPER.name), op, str(there), *tail]
            return [*ssh, args.host, shlex.join(cmd)]

        if args.disconnect_seconds:
            for helper in (here, away):
                sp.run(
                    helper("setup-counts", "handoff", "setup"),
                    check=True,
                    timeout=10,
                    stdin=sp.DEVNULL,
                )

        report = {
            "deadline_seconds": 120,
            "mac_model": CLAUDE,
            "linux_model": QWEN,
            "disconnect_seconds": args.disconnect_seconds,
            "retry_control": bool(args.disconnect_seconds or args.bridge),
            "assignments": [],
        }
        for i in range(args.blocks):
            arms = ["direct", "handoff"] if i % 2 else ["handoff", "direct"]
            directions = [("mac_to_linux", here, away), ("linux_to_mac", away, here)]
            if args.bridge:
                order = ["handoff", "direct", "bridge-sftp"]
                arms = order[i % 3 :] + order[: i % 3]
            for direction, send, receive in (
                directions if i % 2 == 0 else directions[::-1]
            ):
                for arm in arms:
                    row = assign(
                        send,
                        receive,
                        direction,
                        arm,
                        i + 1,
                        interrupt if args.disconnect_seconds else None,
                    )
                    report["assignments"].append(row)
                    args.output.write_text(json.dumps(report, indent=2) + "\n")
                    print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
