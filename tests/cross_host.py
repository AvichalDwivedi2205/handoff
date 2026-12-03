"""Exercise a macOS/Linux or Linux/Linux pair over an existing verified OpenSSH alias."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shlex
import subprocess as sp
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host", help="trusted SSH alias with handoff installed at ~/.local/bin/handoff")
    p.add_argument("--config", type=Path, help="optional ssh_config")
    p.add_argument("--outbound-only",action="store_true",help="run with no origin listener or reverse SSH tunnel")
    p.add_argument("--binary",type=Path,default=ROOT/"target/release/handoff")
    opts = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", opts.host):
        p.error("expected an SSH alias")
    ssh = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]
    env = os.environ.copy()
    if opts.config:
        env["HANDOFF_SSH_CONFIG"] = str(opts.config.resolve())
        ssh += ["-F", env["HANDOFF_SSH_CONFIG"]]

    def run(args):
        return sp.check_output(args, text=True, env=env).strip()

    def remote(command):
        return run([*ssh, opts.host, command])

    token = uuid.uuid4().hex
    profile = "pilot-" + token
    work = remote("mktemp -d /tmp/hp-XXXXXXXX")
    assert re.fullmatch(r"/tmp/hp-[A-Za-z0-9]+", work)
    home = remote('printf %s "$HOME"')
    remote_profile = home + "/.local/share/handoff/profiles/" + profile
    recv = [home + "/.local/bin/handoff", "--home", remote_profile]

    def peer(*cmd):
        return json.loads(remote(shlex.join([*recv, *cmd])))

    with tempfile.TemporaryDirectory(prefix="hp-", dir="/tmp") as d, ExitStack() as stack:
        # Remove only the unique, test-created directories, after both links are closed.
        stack.callback(remote, shlex.join(["rm", "-rf", "--", work, remote_profile]))
        base = Path(d)
        local = [opts.binary.resolve(), "--home", base / "origin"]

        def cli(*cmd):
            return json.loads(run([*local, *cmd]))

        revision = remote(f"cd {work} && git init -q && git -c user.name=Pilot -c user.email=pilot@localhost commit --allow-empty -qm fixture && printf %s synthetic > fixture && git rev-parse HEAD")
        key_b = peer("init", "--host", "manual", "--thread", "linux-test", "--project", work,
                     "--fixture", work + "/fixture")["public_key"]
        key_a = cli("init", "--host", "manual", "--thread", "origin", "--project", base)["public_key"]
        cli("pair", "--name", "dest", "--key", key_b, "--via", f"ssh:{opts.host}/{profile}")
        if opts.outbound_only:
            peer("pair", "--name", "origin", "--key", key_a, "--via", "return-only")
        else:
            sock = str(base / "origin/peer.sock")
            daemon = sp.Popen([*local, "serve"])
            stack.callback(lambda: (daemon.terminate(), daemon.wait()))
            for _ in range(250):
                if Path(sock).exists():
                    break
                time.sleep(.02)
            back = work + "/return.sock"
            tunnel = sp.Popen([*ssh, "-o", "ControlMaster=no", "-o", "ControlPath=none",
                               "-o", "ExitOnForwardFailure=yes", "-R", back + ":" + sock, "-N", opts.host])
            stack.callback(lambda: (tunnel.terminate(), tunnel.wait()))
            for _ in range(25):
                if tunnel.poll() is not None:
                    raise RuntimeError("return tunnel failed")
                if remote("test -S " + back + " && echo ready || true"):
                    break
                time.sleep(.1)
            peer("pair", "--name", "origin", "--key", key_a, "--via", "socket:" + back)
        for content, expected in [(b"synthetic", True), (b"different", False)]:
            artifact = base / "sample"
            artifact.write_bytes(content)
            req = cli("ask", "dest", "Compare the artifact with the enrolled fixture", "--revision",
                      revision, "--attach", artifact)
            mid = req["id"]
            assert cli("status", mid)["custody"] == "received", req
            check = peer("check", "origin", mid)
            if opts.outbound_only:
                assert cli("status", mid)["result_at_origin_connector"] is None
                assert not (base/"origin/peer.sock").exists()
                cli("collect", mid)
                assert peer("status",check["id"])["custody"] == "received"
            result = cli("status", mid)["result_at_origin_connector"]
            assert result and result["evidence"]["matches"] is expected, check
            assert result["evidence"]["revision"] == revision
            # Strong simple control with an existing trusted SSH login and one synchronous Unix command.
            # The fixture stays in the guest. cmp returns 0 for a match or 1 for a difference.
            baseline=sp.run([*ssh,opts.host,"cmp -s - "+shlex.quote(work+"/fixture")],input=content,env=env)
            assert baseline.returncode in (0,1) and (baseline.returncode==0)==expected
            print(json.dumps({"outbound_only":opts.outbound_only, "simple_ssh_cmp_correct":True, "remote_os": remote("uname -srm"), "case": "match" if expected else "different",
                              "authenticated_receipt": True, "returned_correct_verdict": True}))


if __name__ == "__main__":
    main()
