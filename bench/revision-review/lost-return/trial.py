# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Mac controller for blinded-verdict, post-commit lost-return development assignments."""

import argparse
import asyncio
import base64
import gzip
import hashlib
import io
import json
import os
import secrets
import shlex
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run as healthy
from device import devices

SCHEDULE = [
    (condition, case, arm)
    for condition, case, order in (
        ("healthy", "pass", ("handoff", "ssh")),
        ("healthy", "fail", ("ssh", "handoff")),
        ("lost", "pass", ("ssh", "handoff")),
        ("lost", "fail", ("handoff", "ssh")),
    )
    for arm in order
]


def clock():
    return time.monotonic_ns()


def events(log):
    return [json.loads(line) for line in log.read_text().splitlines()]


def origin_state(local, project):
    uri = (local / "profile/state.db").as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=2) as db:
        roots, replies = db.execute(
            """
          SELECT count(*), count(t.reply) FROM outgoing o LEFT JOIN returns t ON t.request=o.id
          WHERE json_extract(o.body,'$.kind')='ask' AND instr(o.body,?)>0
        """,
            (project,),
        ).fetchone()
    return dict(roots=roots, returns=replies)


def monitor(dev, case, row, log, local):
    op = {"id": row["operation_id"]}
    committed = dev["command"]("await", op)
    if not committed:
        row["fault_placement"] = (
            "unverified" if row["condition"] == "lost" else "healthy"
        )
        return
    trace = row["clock_ns"]
    trace["commit_observed"] = clock()
    row["at_commit"] = committed
    if row["condition"] != "lost":
        row["fault_placement"] = "healthy"
        return
    link = dev["link"]
    row["origin_before_cut"] = origin_state(local, case["project"])
    try:
        trace["cut_requested"] = clock()
        link.stop()
        trace["data_master_exited"] = clock()
        row["interrupted_master_exit"] = link.proc.returncode
        row["outage_probe_exit"] = link.probe()
        trace["outage_probe_end"] = clock()
        row["receipt_deliveries_at_cut"] = sum(
            e["event"] == "receipt_delivered" for e in events(log)
        )
        dev["command"]("release", op)
        trace["gate_release_ack"] = clock()
        until = trace["data_master_exited"] + 4_000_000_000
        time.sleep(max(0, (until - clock()) / 1e9))
        row["end_of_outage_probe_exit"] = link.probe()
        row["origin_before_restore"] = origin_state(local, case["project"])
    finally:
        trace["restoration_started"] = clock()
        link.start()
        trace["restoration_ready"] = clock()
        if not dev["command"]("state", op)["released"]:
            dev["command"]("release", op)


def archive_case(tar, dev, case, row):
    repo = dev["root"] / "repos" / case["project"]
    encoded = dev["remote"](
        shlex.join(["git", "-C", str(repo), "bundle", "create", "-", "--all"])
        + " | base64 -w0"
    )
    content = base64.b64decode(encoded, validate=True)
    item = tarfile.TarInfo(case["project"] + ".bundle")
    item.size = len(content)
    item.mode = 0o644
    tar.addfile(item, io.BytesIO(content))
    row["git_bundle_sha256"] = hashlib.sha256(content).hexdigest()


def configs(dev, host, token, url, bridge, log, revision, op):
    conf = {
        "handoff": (
            [str(bridge)],
            {
                "HANDOFF_AGENT_URL": url,
                "HANDOFF_A2A_TOKEN": token,
                "HANDOFF_A2A_SKILL_ID": "revision-test",
                "HANDOFF_A2A_STREAM_SEND": "0",
            },
        ),
        "ssh": (
            [str(HERE / "direct.py")],
            {
                "RETURN_HOST": host,
                "RETURN_ROOT": str(dev["root"]),
                "RETURN_MASTER": str(dev["link"].path),
                "RETURN_OPERATION": op,
            },
        ),
    }
    return {
        arm: {
            "command": sys.executable,
            "args": [str(HERE / "stdio_witness.py"), sys.executable, *args],
            "env": dict(env, RETURN_LOG=str(log), RETURN_REVISION=revision),
        }
        for arm, (args, env) in conf.items()
    }


def grade(row, original, closure, final, log):
    trace = row["clock_ns"]
    history = events(log)
    row["connector_events"] = history
    deliveries = [e for e in history if e["event"] == "receipt_delivered"]
    first = deliveries[0]["at_ns"] if deliveries else None
    trace["first_complete_tool_result"] = first
    code = (
        original["response"]["verification_code"]
        if original and original["response"]
        else ""
    )
    correct_hash = hashlib.sha256(code.encode()).hexdigest()
    checks = row["checks"]
    checks["same_original_receipt_on_caller_pipe"] = bool(
        deliveries
        and code
        and all(e["code_sha256"] == correct_hash for e in deliveries)
    )
    checks["stable_through_drain"] = bool(
        code
        and closure["response"] == final["response"] == original["response"]
        and closure["starts"] == final["starts"] == original["starts"] == 1
        and closure["exits"] == final["exits"] == original["exits"] == 1
        and trace["post_drain_snapshot"] - trace["pre_drain_snapshot"] >= 15_000_000_000
    )
    if row["condition"] == "lost":
        placement = bool(
            original
            and not original["released"]
            and "restoration_started" in trace
            and trace["commit_observed"]
            < trace["cut_requested"]
            <= trace["data_master_exited"]
            < trace["gate_release_ack"]
            <= trace["restoration_started"]
            and trace["restoration_started"] - trace["data_master_exited"]
            >= 4_000_000_000
            and row["outage_probe_exit"] != 0
            and row["end_of_outage_probe_exit"] != 0
            and row["receipt_deliveries_at_cut"] == 0
            and (first is None or first >= trace["restoration_started"])
        )
        if row["arm"] == "handoff":
            placement = placement and all(
                row.get(k, {}).get("roots", 0) > 0 and row[k]["returns"] == 0
                for k in ("origin_before_cut", "origin_before_restore")
            )
        else:
            placement = placement and any(
                e["event"] == "ssh_end"
                and not e["lookup"]
                and e["returncode"] != 0
                and e["stdout_bytes"] == 0
                and e["at_ns"] >= trace["cut_requested"]
                and e["at_ns"] <= trace["restoration_started"]
                for e in history
            )
        row["fault_placement"] = "verified" if placement else "unverified"
        checks["fault_placed"] = placement
    row["passed"] = all(checks.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    opts = parser.parse_args()
    archive = opts.output.with_suffix(".checkouts.tar.gz")
    if opts.output.exists() or archive.exists():
        raise ValueError("select unused result and archive paths")
    rows = [
        dict(
            condition=condition,
            case=case,
            arm=arm,
            passed=False,
            dispatch="undispatched",
        )
        for condition, case, arm in SCHEDULE
    ]
    evidence = dict(
        assignments=rows,
        native_model="claude-haiku-5-5",
        test=healthy.TEST_ID,
        bridge_revision=healthy.REV,
        native_cli=subprocess.check_output(["claude", "--version"], text=True).strip(),
        sha256={
            p.name: healthy.sha(p)
            for p in [
                *HERE.glob("*.py"),
                HERE / "implementation.md",
                HERE.parent / "lost-return-plan.md",
                HERE.parent / "receiver.py",
                HERE.parent / "run.py",
                HERE.parent / "verdict.py",
                HERE.parent / "skill.json",
            ]
        },
        mac_binary_sha256=healthy.sha(opts.binary),
        utc_start=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    )

    def save():
        tmp = opts.output.with_suffix(".partial")
        tmp.write_text(json.dumps(evidence, indent=2) + "\n")
        os.replace(tmp, opts.output)

    with opts.output.open("x"):
        pass
    save()
    setup = clock()
    token = secrets.token_hex(32)
    try:
        if evidence["mac_binary_sha256"] != healthy.GATEWAY:
            raise ValueError("Mac binary mismatch")
        with tempfile.TemporaryDirectory(prefix="hlr-", dir="/tmp") as name:
            local = Path(name)
            bridge = local / "remote_mcp.py"
            bridge.write_bytes(
                subprocess.check_output(
                    ["git", "show", healthy.REV + ":adapters/remote_mcp.py"], cwd=HERE
                )
            )
            evidence["bridge_sha256"] = healthy.sha(bridge)
            with (
                devices(opts.host, opts.binary.resolve(), local, token) as dev,
                healthy.relay(dev["url"]) as (url, methods),
                archive.open("xb") as raw,
                gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz,
                tarfile.open(fileobj=gz, mode="w") as tar,
            ):
                if dev["linux_binary_sha256"] != healthy.LINUX:
                    raise ValueError("Linux binary mismatch")
                evidence["linux_binary_sha256"] = dev["linux_binary_sha256"]
                conf = configs(
                    dev,
                    opts.host,
                    token,
                    url,
                    bridge,
                    local / "manifest.jsonl",
                    "0" * 40,
                    str(uuid.uuid4()),
                )
                desc = {
                    arm: asyncio.run(healthy.manifest(c)) for arm, c in conf.items()
                }
                marker = (
                    "Selected A2A skill (application-supplied input documentation): "
                )
                suffix = desc["ssh"]["run_checkout_test"].partition(marker)[2]
                if (
                    not suffix
                    or suffix != desc["handoff"]["a2a_ask"].partition(marker)[2]
                ):
                    raise ValueError("domain guide mismatch")
                evidence["identical_domain_guide_sha256"] = hashlib.sha256(
                    suffix.encode()
                ).hexdigest()
                evidence["setup_ms"] = round((clock() - setup) / 1e6, 2)
                for index, row in enumerate(rows):
                    row_start = clock()
                    op = str(uuid.uuid4())
                    row["operation_id"] = op
                    case = dev["command"](
                        "register",
                        dict(id=op, case=row["case"], fault=row["condition"] == "lost"),
                    )
                    row.update(
                        project=case["project"], requested_commit=case["revision"]
                    )
                    archive_case(tar, dev, case, row)
                    with tempfile.TemporaryDirectory(dir=local) as temp:
                        space = Path(temp)
                        project = space / "project"
                        project.mkdir()
                        log = space / "witness.jsonl"
                        log.touch()
                        cfg = configs(
                            dev,
                            opts.host,
                            token,
                            url,
                            bridge,
                            log,
                            case["revision"],
                            op,
                        )[row["arm"]]
                        config = space / "mcp.json"
                        config.write_text(json.dumps({"mcpServers": {"remote": cfg}}))
                        config.chmod(0o600)
                        row["dispatch"] = "started"
                        row["fixture_setup_ms"] = round((clock() - row_start) / 1e6, 2)
                        trace = row["clock_ns"] = dict(dispatch=clock())
                        offset = len(methods)
                        save()
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            control = pool.submit(monitor, dev, case, row, log, local)
                            try:
                                shown = healthy.native(
                                    project,
                                    config,
                                    row["arm"],
                                    healthy.PROMPT.format(**case),
                                    row,
                                )
                            except Exception as e:
                                row["native_error"] = type(e).__name__
                                shown = ""
                            trace["native_finished"] = clock()
                            control.result(timeout=105)
                        row["business_methods"] = methods[offset:].copy()
                        closure = dev["command"]("state", {"id": op})
                        trace["pre_drain_snapshot"] = clock()
                        time.sleep(15)
                        final = dev["command"]("state", {"id": op})
                        trace["post_drain_snapshot"] = clock()
                        row["at_drain_start"] = closure
                        row["at_drain_end"] = final
                        healthy.verified(row, shown, dev["command"]("audit", case))
                        grade(row, row.get("at_commit"), closure, final, log)
                        row["dispatch"] = "finished"
                        save()
                        print(
                            index + 1,
                            row["condition"],
                            row["case"],
                            row["arm"],
                            row["passed"],
                            row["fault_placement"],
                            flush=True,
                        )
            evidence["checkouts_sha256"] = healthy.sha(archive)
    except Exception as e:
        evidence["setup_or_audit_error"] = (
            type(e).__name__ + ": " + str(e)[:220]
            if isinstance(e, (ValueError, RuntimeError))
            else type(e).__name__
        )
        raise
    finally:
        evidence["elapsed_ms"] = round((clock() - setup) / 1e6, 2)
        save()


if __name__ == "__main__":
    main()
