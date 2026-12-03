"""Run the registered OpenCode 2.4.4 operator checks on Apple Silicon macOS."""

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE = "b5b99f1a188badb1fc95e59773ba3338f9fe07c1"
SOURCE = "0c8425436611d191869ce25d1d2b37eeed1a4b8d"
RAW = f"https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/{SOURCE}/adapters/remote_mcp.py"
BRIDGE_SHA = "9e44cdc937d9c418d6524726584265342c63a8e51ef976bef68d920977dd50e5"
ASSET_SHA = "c625fe4af6a9351b80f11eecb3932a58484bd3c83dd71dfe4428fbe327317b7b"
ASSET = "opencode-darwin-arm64.zip"
TAG = "v2.4.4"
GRAMMAR = "Supply only the bare record reference, with no other words."


def launch():
    return [shutil.which("uv"), "run", "--python", "3.12", "--script", RAW]


def relay(log):
    proc = sp.Popen(launch(), stdin=sp.PIPE, stdout=sp.PIPE)
    calls = set()

    def write(event):
        with open(log, "a") as f:
            print(json.dumps(event), file=f)

    def requests():
        try:
            for line in sys.stdin.buffer:
                value = json.loads(line)
                if value.get("method") == "tools/list" and "id" in value:
                    calls.add(value["id"])
                    write({"event": "tools/list"})
                proc.stdin.write(line)
                proc.stdin.flush()
        except BrokenPipeError:
            pass
        finally:
            proc.stdin.close()

    threading.Thread(target=requests, daemon=True).start()
    for line in proc.stdout:
        value = json.loads(line)
        if value.get("id") in calls and "tools" in value.get("result", {}):
            write(
                {
                    "event": "tools/list result",
                    "tools": {
                        t["name"]: GRAMMAR in t.get("description", "")
                        for t in value["result"]["tools"]
                    },
                }
            )
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    return proc.wait()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def get(url):
    return urllib.request.urlopen(
        urllib.request.Request(
            url, headers={"User-Agent": "Handoff compatibility benchmark"}
        ),
        timeout=90,
    )


def env_for(root, cache):
    tmp = root / "tmp"
    tmp.mkdir(parents=True)
    return dict(
        PATH=os.environ["PATH"],
        HOME=str(root),
        TMPDIR=str(tmp),
        XDG_CACHE_HOME=str(root / "cache"),
        XDG_CONFIG_HOME=str(root / "config"),
        XDG_STATE_HOME=str(root / "state"),
        XDG_DATA_HOME=str(root / "data"),
        UV_CACHE_DIR=str(cache),
        UV_PYTHON_DOWNLOADS="never",
        OPENCODE_DISABLE_AUTOUPDATE="1",
        OPENCODE_DISABLE_MODELS_FETCH="1",
        NO_COLOR="1",
        CI="true",
    )


def command(args, env, cwd):
    start = time.monotonic()
    with sp.Popen(
        args,
        env=env,
        cwd=cwd,
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.PIPE,
        text=True,
        start_new_session=True,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=90)
            timed_out = False
        except sp.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                stdout, stderr = proc.communicate(timeout=2)
            except sp.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                stdout, stderr = proc.communicate()
            timed_out = True
    return (
        proc.returncode,
        stdout,
        stderr,
        round(time.monotonic() - start, 3),
        timed_out,
    )


def main(
    output,
    *,
    host_list=None,
    registration="8e55e109d36f14bc898ddc713e6fb0e48117628c",
    controller=None,
):
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SystemExit("This check uses the Apple Silicon macOS release.")
    rows = [
        {"assignment": s, "dispatch": "undispatched", "passed": False}
        for s in ("records", "recrods")
    ]
    j = dict(
        registration=registration,
        controller_sha256=digest(controller or Path(__file__)),
        case_fixture=FIXTURE,
        platform=platform.platform(),
        asset=ASSET,
        release=TAG,
        adapter_revision=SOURCE,
        script_sha256=digest(Path(__file__)),
        rows=rows,
    )

    def save():
        p = output.with_suffix(".partial")
        p.write_text(json.dumps(j, indent=2) + "\n")
        os.replace(p, output)

    with output.open("x"):
        pass
    save()
    try:
        with tempfile.TemporaryDirectory(prefix="hoc2-") as tmp:
            root = Path(tmp)
            helper = root / "fixture.py"
            helper.write_bytes(
                sp.check_output(
                    ["git", "show", FIXTURE + ":bench/opencode/probe.py"], cwd=HERE
                )
            )
            spec = importlib.util.spec_from_file_location("operator_fixture", helper)
            fixture = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fixture)
            t = time.monotonic()
            with get(
                "https://api.github.com/repos/anomalyco/opencode/releases/tags/" + TAG
            ) as f:
                meta = json.load(f)
            asset = next(a for a in meta["assets"] if a["name"] == ASSET)
            if meta["tag_name"] != TAG or asset["digest"] != "sha256:" + ASSET_SHA:
                raise ValueError("GitHub release metadata mismatch")
            archive = root / "release.zip"
            with get(asset["browser_download_url"]) as f, archive.open("wb") as dst:
                shutil.copyfileobj(f, dst)
            j["archive_sha256"] = digest(archive)
            if j["archive_sha256"] != ASSET_SHA:
                raise ValueError("asset checksum mismatch")
            with zipfile.ZipFile(archive) as z:
                (member,) = [
                    m
                    for m in z.infolist()
                    if Path(m.filename).name == "opencode" and not m.is_dir()
                ]
                binary = root / "opencode"
                with z.open(member) as f, binary.open("wb") as dst:
                    shutil.copyfileobj(f, dst)
                binary.chmod(0o755)
                j["binary_sha256"] = digest(binary)
            with get(RAW) as f:
                j["adapter_sha256"] = hashlib.sha256(f.read()).hexdigest()
            if j["adapter_sha256"] != BRIDGE_SHA:
                raise ValueError("adapter hash mismatch")
            env = env_for(root / "version", root / "uv")
            code, version, _, _, _ = command([str(binary), "--version"], env, root)
            j.update(
                version=version.strip(),
                version_exit=code,
                asset_bytes=archive.stat().st_size,
                published_utc=meta["published_at"],
                setup_seconds=round(time.monotonic() - t, 3),
            )
            if code or not re.fullmatch(r"(?:opencode )?v?2\.4\.4", version.strip()):
                raise ValueError("release executable version mismatch")
            save()
            for row in rows:
                row["dispatch"] = "started"
                save()
                proj = root / row["assignment"] / "project"
                proj.mkdir(parents=True)
                env = env_for(proj.parent / "home", root / "uv")
                with fixture.peer() as (base, token, _, traffic):
                    secret = dict(
                        HANDOFF_AGENT_URL=base,
                        HANDOFF_A2A_TOKEN=token,
                        HANDOFF_A2A_SKILL_ID=row["assignment"],
                    )
                    output_log = proj.parent / "stdio.jsonl"
                    cfg = {
                        "mcp": {
                            "servers": {
                                "records": {
                                    "type": "local",
                                    "codemode": False,
                                    "command": [
                                        sys.executable,
                                        str(Path(__file__).resolve()),
                                        "--relay",
                                        str(output_log),
                                    ],
                                    "environment": {
                                        k: "{env:" + k + "}" for k in secret
                                    },
                                }
                            }
                        }
                    }
                    (proj / "opencode.jsonc").write_text(json.dumps(cfg))
                    env.update(secret)
                    pre_code, stdout, _, secs, hit = command(
                        launch() + ["--check"], env, proj
                    )
                    try:
                        pre = json.loads(stdout)
                    except ValueError:
                        pre = {}
                    row.update(
                        preflight_exit=pre_code,
                        preflight=pre,
                        preflight_seconds=secs,
                        preflight_timeout=hit,
                        preflight_traffic=traffic[:],
                    )
                    save()
                    if host_list is None:
                        code, stdout, stderr, secs, hit = command(
                            [str(binary), "--standalone", "mcp", "list"], env, proj
                        )
                    else:
                        code, stdout, stderr, secs, hit = host_list(
                            binary, env, proj, row
                        )
                    output_text = re.sub(
                        r"\x1b\[[0-?]*[ -/]*[@-~]", "", stdout + "\n" + stderr
                    )
                    connected = bool(
                        re.search(r"(?m)^\s*✓\s+records\s+connected\s*$", output_text)
                    )
                    # Keep only controlled host status text. Never save the temporary token/URLs.
                    safe = (
                        output_text.replace(str(root), "[scratch]")
                        .replace(token, "[token]")
                        .replace(base, "[peer]")
                        .strip()
                    )
                    frames = (
                        [json.loads(l) for l in output_log.read_text().splitlines()]
                        if output_log.exists()
                        else []
                    )
                    known = row["assignment"] == "records"
                    manifests = [
                        x["tools"] for x in frames if x["event"] == "tools/list result"
                    ]
                    expected = {"a2a_ask": known, "a2a_status": False}
                    row.update(
                        dispatch="finished",
                        native_output=safe[:1800],
                        native_exit=code,
                        native_timeout=hit,
                        host_seconds=secs,
                        connected=connected,
                        host_stdio=frames,
                        all_peer_traffic=traffic[:],
                        checks=dict(
                            correct_preflight=pre_code == (0 if known else 1)
                            and pre
                            == {
                                "scope": "agent_card_discovery",
                                "status": "selected" if known else "missing",
                                "execution_requests": 0,
                            },
                            connected=code == 0 and connected,
                            actual_host_tools_and_guidance=bool(
                                manifests and all(m == expected for m in manifests)
                            ),
                            zero_execution_and_authenticated_discovery=bool(
                                traffic and all(v == "card" for v in traffic)
                            ),
                        ),
                    )
                    row["passed"] = all(row["checks"].values())
                    print(row["assignment"], row["checks"], flush=True)
                    save()
    except Exception as ex:
        j["setup_or_controller_error"] = type(ex).__name__ + (
            ": " + str(ex)[:170] if isinstance(ex, ValueError) else ""
        )
        raise
    finally:
        save()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path)
    group.add_argument("--relay", type=Path)
    opts = p.parse_args()
    if opts.relay:
        raise SystemExit(relay(opts.relay))
    main(opts.output)
