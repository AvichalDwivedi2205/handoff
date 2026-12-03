"""Withhold a successful transport response after a real remote commit, then replay."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess as sp
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

BRIDGE = """
import {pathToFileURL} from 'node:url';
const [lib, op, machine, file, content] = process.argv.slice(1);
const {sshWriteFile, sshReadFile} = await import(pathToFileURL(lib));
try {
  const peer = JSON.parse(machine);
  const result = op === 'put' ? await sshWriteFile(peer, file, content) : await sshReadFile(peer, file);
  console.log(JSON.stringify({ok: op === "get" || result.exitCode === 0, content: op === "get" ? result : null}));
} catch (error) {
  console.log(JSON.stringify({ok:false, timed_out:/timed out/.test(error.message)}));
}
"""


def measure(cmd, env, marker):
    start = time.monotonic()
    with sp.Popen(
        cmd,
        env=env,
        start_new_session=True,
        text=True,
        stdout=sp.PIPE,
        stderr=sp.DEVNULL,
    ) as proc:
        try:
            raw = proc.communicate(timeout=20)[0]
            outcome = json.loads(raw)
            returned = True
        except sp.TimeoutExpired:
            outcome = {}
            returned = False
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
    row = {
        "seconds": round(time.monotonic() - start, 3),
        "returned_within_20s": returned,
        "transport_completed_before_response_withheld": marker.exists(),
    }
    if not row["transport_completed_before_response_withheld"]:
        raise RuntimeError(
            "fault injector did not observe a successful remote operation"
        )
    return row, outcome


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--before", required=True, type=Path)
    p.add_argument("--candidate", required=True, type=Path)
    p.add_argument(
        "--bridge",
        type=Path,
        help="optional path to built upstream mcp-server/build/ssh.js",
    )
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.host):
        p.error("expected a verified SSH alias")
    ssh = [
        shutil.which("ssh"),
        "-T",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        args.host,
    ]

    def remote(cmd):
        return sp.check_output([*ssh, cmd], text=True, timeout=12).strip()

    with (
        tempfile.TemporaryDirectory(prefix="hr-", dir="/tmp") as temp,
        ExitStack() as stack,
    ):
        root = Path(temp)
        scratch = remote("mktemp -d /tmp/hr-XXXXXXXX")
        if not re.fullmatch(r"/tmp/hr-[A-Za-z0-9]+", scratch):
            raise RuntimeError("unexpected remote test directory")
        stack.callback(remote, shlex.join(["rm", "-rf", "--", scratch]))
        home = Path(remote('printf %s "$HOME"'))
        rows = []
        for name, binary in [("previous", args.before), ("candidate", args.candidate)]:
            origin = root / name
            label = "deadline-" + uuid.uuid4().hex
            dest = home / ".local/share/handoff/profiles" / label
            stack.callback(remote, shlex.join(["rm", "-rf", "--", str(dest)]))

            def peer(*tail, dest=dest):
                cmd = [str(home / ".local/bin/handoff"), "--home", str(dest), *tail]
                return json.loads(remote(shlex.join(cmd)))

            cli = [str(binary.resolve()), "--home", str(origin)]

            def local(*tail, cli=cli):
                return json.loads(
                    sp.check_output(cli + list(tail), text=True, timeout=20)
                )

            a = local(
                "init", "--host", "manual", "--thread", "source", "--project", temp
            )["public_key"]
            b = peer(
                "init", "--host", "manual", "--thread", "dest", "--project", scratch
            )["public_key"]
            peer("pair", "--name", "origin", "--key", a, "--via", "return-only")
            local(
                "pair",
                "--name",
                "dest",
                "--key",
                b,
                "--via",
                f"ssh:{args.host}/{label}",
            )
            rid, key = str(uuid.uuid4()), secrets.token_hex(8)
            ask = ["ask", "dest", key, "--id", rid, "--wait-seconds", "0"]
            env, marker = inject(root, name, "ssh", [ssh[0]])
            row, first = measure(cli + ask, env, marker)
            requests = peer("inbox", "--id", rid)
            assert (
                len(requests) == 1
                and peer("read", "origin", rid)["message"]["goal"] == key
            )
            answer = secrets.token_hex(12)
            peer("reply", "origin", rid, answer)
            retried = local(*ask)
            returned = local("collect", rid)["result_at_origin_connector"]
            errors = first.get("delivery", {}).get("pending_errors", [])
            row.update(
                arm=name,
                binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                pending_timeout_reported=any(
                    "timed out" in e["reason"] for e in errors
                ),
                retry_received=retried["status"]["custody"] == "received",
                exact_reply_after_retry=returned["answer"] == answer
                and returned["request"] == rid,
                request_rows_after_retry=len(peer("inbox", "--id", rid)),
            )
            rows.append(row)
            print(name, row, flush=True)
        if args.bridge:
            cfg = sp.check_output(
                ["ssh", "-G", args.host], text=True, stderr=sp.DEVNULL
            ).splitlines()

            def values(key):
                return [
                    line.split(" ", 1)[1] for line in cfg if line.startswith(key + " ")
                ]

            identity = next(
                Path(v).expanduser()
                for v in values("identityfile")
                if Path(v).expanduser().is_file()
            )
            machine = json.dumps(
                {
                    "name": "peer",
                    "host": args.host,
                    "user": values("user")[0],
                    "port": int(values("port")[0]),
                    "key": str(identity),
                }
            )
            prefix = [
                "node",
                "--input-type=module",
                "-e",
                BRIDGE,
                str(args.bridge.resolve()),
            ]
            filepath = scratch + "/bridge-message.json"
            content = secrets.token_hex(24)
            cmd = prefix + ["put", machine, filepath, content]
            sftp = [
                shutil.which("sftp"),
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "UserKnownHostsFile=" + values("userknownhostsfile")[0],
            ]
            env, marker = inject(root, "upstream", "sftp", sftp)
            row, result = measure(cmd, env, marker)
            committed = remote(shlex.join(["cat", filepath])) == content
            env["STALL_TRANSPORT"] = "0"
            replay = json.loads(
                sp.check_output(cmd, env=env, text=True, timeout=20, stderr=sp.DEVNULL)
            )
            read = json.loads(
                sp.check_output(
                    prefix + ["get", machine, filepath, ""],
                    env=env,
                    text=True,
                    timeout=20,
                    stderr=sp.DEVNULL,
                )
            )
            row.update(
                arm="agent_bridge_sftp",
                module_sha256=hashlib.sha256(args.bridge.read_bytes()).hexdigest(),
                timeout_reported=result.get("timed_out", False),
                committed_before_retry=committed,
                replay_and_read_correct=replay["ok"]
                and read["ok"]
                and read["content"] == content,
            )
            rows.append(row)
            print(row, flush=True)
        args.output.write_text(json.dumps(rows, indent=2) + "\n")


def inject(root, arm, program, real):
    folder = root / ("shim-" + arm)
    folder.mkdir()
    marker = folder / "accepted"
    shim = folder / program
    shim.write_text(
        "#!/bin/sh\nset -eu\n"
        + 'if [ "$STALL_TRANSPORT" = 0 ]; then exec '
        + shlex.join(real)
        + ' "$@"; fi\n'
        + shlex.join(real)
        + ' "$@" > '
        + shlex.quote(str(folder / "response"))
        + "\n"
        + "touch "
        + shlex.quote(str(marker))
        + "\nexec sleep 35\n"
    )
    shim.chmod(0o700)
    env = dict(
        os.environ,
        PATH=str(folder) + os.pathsep + os.environ["PATH"],
        STALL_TRANSPORT="1",
    )
    return env, marker


if __name__ == "__main__":
    main()
