"""Use the registered authenticated private V2 service readiness procedure."""

import argparse
import re
import secrets
import subprocess
import time
from pathlib import Path

import discovery
from diagnose import port, stop, wait_port


def ready(binary, env, project, row):
    start = time.monotonic()
    deadline = start + 30
    number = port()
    url = f"http://127.0.0.1:{number}"
    settings = dict(env, OPENCODE_PASSWORD=secrets.token_hex(32))
    snapshots = row["catalog_snapshots"] = []
    proc = subprocess.Popen(
        [str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(number)],
        cwd=project,
        env=settings,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        wait_port(number)
        while time.monotonic() < deadline:
            try:
                query = subprocess.run(
                    [str(binary), "--server", url, "mcp", "list"],
                    env=settings,
                    cwd=project,
                    capture_output=True,
                    text=True,
                    timeout=max(0.01, deadline - time.monotonic()),
                )
            except subprocess.TimeoutExpired:
                break
            text = query.stdout.strip()
            connected = bool(re.fullmatch(r"✓\s+records\s+connected", text))
            category = (
                "connected"
                if connected
                else (
                    "empty"
                    if text == "No MCP servers configured"
                    else "connecting"
                    if "connecting" in text
                    else "other"
                )
            )
            elapsed = round(time.monotonic() - start, 3)
            snapshots.append(
                dict(seconds=elapsed, exit=query.returncode, status=category)
            )
            if connected:
                return query.returncode, query.stdout, "", elapsed, False
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
        return (
            1,
            "Host catalog did not report connected before deadline.",
            "",
            round(time.monotonic() - start, 3),
            True,
        )
    finally:
        stop(proc)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, required=True)
    discovery.main(
        p.parse_args().output,
        host_list=ready,
        registration="6804579e8a23c9dda878184b5c4488dc690d1a93",
        controller=Path(__file__),
    )
