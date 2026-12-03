"""Unscored V2 discovery diagnostic with a disabled local sentinel, no agent or model."""

import argparse
import secrets
import json
import os
import socket
import subprocess
import tempfile
import time
import zipfile
import shutil
import signal
from pathlib import Path

import discovery as d


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_port(p):
    until = time.monotonic() + 10
    while time.monotonic() < until:
        try:
            with socket.create_connection(("127.0.0.1", p), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise ValueError("local server did not start")


def stop(proc):
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


def main(authenticated):
    result = dict(upstream=d.TAG, fixture="disabled local sentinel, no MCP subprocess")
    with tempfile.TemporaryDirectory(prefix="oc2diag-") as name:
        root = Path(name)
        asset = root / "asset.zip"
        with (
            d.get(
                "https://github.com/anomalyco/opencode/releases/download/"
                + d.TAG
                + "/"
                + d.ASSET
            ) as src,
            asset.open("wb") as f,
        ):
            shutil.copyfileobj(src, f)
        assert d.digest(asset) == d.ASSET_SHA
        with zipfile.ZipFile(asset) as z:
            with z.open("opencode") as src, (root / "opencode").open("wb") as f:
                shutil.copyfileobj(src, f)
        bin = root / "opencode"
        bin.chmod(0o755)
        proj = root / "project"
        proj.mkdir()
        cfg = proj / "opencode.jsonc"
        cfg.write_text(
            json.dumps(
                {
                    "mcp": {
                        "servers": {
                            "diag-sentinel": {
                                "type": "local",
                                "command": ["/usr/bin/false"],
                                "disabled": True,
                            }
                        }
                    }
                }
            )
        )
        env = d.env_for(root / "home", root / "uv")
        if authenticated:
            env["OPENCODE_PASSWORD"] = secrets.token_hex(24)

        def cli(args):
            rc, out, err, elapsed, _ = d.command([str(bin), *args], env, proj)
            return dict(
                exit=rc,
                elapsed=elapsed,
                output=(out + "\n" + err).replace(str(root), "[scratch]").strip()[:900],
            )

        result["standalone"] = cli(["--standalone", "mcp", "list"])
        p = port()
        url = "http://127.0.0.1:" + str(p)
        with (root / "server.log").open("w+") as log:
            proc = subprocess.Popen(
                [str(bin), "serve", "--hostname", "127.0.0.1", "--port", str(p)],
                cwd=proj,
                env=env,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
            try:
                wait_port(p)
                snaps = []
                for delay in (0, 0.2, 0.5, 1, 2):
                    time.sleep(delay)
                    snaps.append(cli(["--server", url, "mcp", "list"]))
                result["private_server_snapshots"] = snaps
                debug = cli(["--server", url, "debug", "config"])
                result["debug_config_file_in_output"] = (
                    "opencode.jsonc" in debug["output"]
                )
                result["debug_config"] = debug
            finally:
                stop(proc)
    file = Path(__file__).with_name(
        "diagnosis-authenticated.json" if authenticated else "diagnosis.json"
    )
    with file.open("x") as f:
        print(json.dumps(result, indent=2), file=f)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    opts = argparse.ArgumentParser()
    opts.add_argument("--authenticated", action="store_true")
    main(opts.parse_args().authenticated)
