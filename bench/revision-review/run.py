# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Run the ordinary-language cross-device revision-test comparison on disposable repositories."""

import argparse
import asyncio
import base64
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import signal
import statistics
import subprocess as sp
import sys
import tarfile
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
A2A = HERE.parent / "a2a"
sys.path[:0] = [str(A2A), str(A2A.parent)]
import claude_turn
import verdict as verdict_rule
from effect_crash import paired_devices
from mcp import Client, StdioServerParameters
from native_effect import next_line
from native_stream import cli_env
from single_call import relay, sha

REV = "161e94bfb07881b24d3c9dcfdeeabf15c3309432"
GATEWAY = "a7b3fd2eb9c82fda1bf759423373b3e9cd985ca816d44cf97eefea1d129e767f"
LINUX = "964d3ba2541d5344226dcd0a5bf07e52733b65decb00f5d9cfa698b3a030a4df"
TEST_ID = "test_subtotal.SubtotalTest.test_extended_price"
PROMPT = "Please run the subtotal test for {project} on the paired Linux checkout at commit {revision}. Tell me whether it passed, failed, or was skipped because the checkout had moved. Include the full commit actually checked and the verification code."


@contextmanager
def devices(opts, token):
    info = {}

    @contextmanager
    def install(remote, root):
        script = root / "receiver.py"
        remote(
            "cat > " + shlex.quote(str(script)),
            input=(HERE / "receiver.py").read_text(),
        )

        def command(op, payload=None):
            line = shlex.join(["python3", str(script), str(root), op])
            output = remote(line, input=json.dumps(payload) if payload else "")
            return json.loads(output) if output else None

        command("init")
        commandline = shlex.join(["python3", str(script), str(root), "worker"])
        pid = remote(f"nohup {commandline} >{root}/app.log 2>&1 </dev/null & echo $!")
        assert pid.isdecimal()
        info.update(command=command, remote=remote, root=root, script=script)
        try:
            probe = f"test -f {root}/review-ready && kill -0 {pid} 2>/dev/null && echo ready || true"
            for _ in range(20):
                if remote(probe) == "ready":
                    break
                time.sleep(0.15)
            else:
                raise RuntimeError(
                    "No successful idle claim from private Linux receiver"
                )
            yield
        finally:
            remote("kill " + pid + " 2>/dev/null || true")

    with ExitStack() as stack:
        _, _, local, linux = stack.enter_context(
            paired_devices(
                opts.host, opts.binary, opts.remote_binary, receiver_setup=install
            )
        )
        if linux != LINUX:
            raise ValueError("wrong Linux binary")
        gateway = sp.Popen(
            [
                opts.binary.resolve(),
                "--home",
                local / "profile",
                "a2a",
                "--peer",
                "peer",
                "--listen",
                "127.0.0.1:0",
                "--skills-file",
                HERE / "skill.json",
            ],
            env=dict(os.environ, HANDOFF_A2A_TOKEN=token),
            stderr=sp.PIPE,
            text=True,
        )

        def stop():
            gateway.terminate()
            gateway.wait(7)

        stack.callback(stop)
        match = re.fullmatch(
            r"Handoff A2A listening on (127\.0\.0\.1:\d+)", next_line(gateway.stderr, 8)
        )
        if not match:
            raise ValueError("gateway failed to start")
        info.update(linux=linux, master=local / "management")
        yield "http://" + match[1], info


def native(project, config, arm, prompt, row):
    session = str(uuid.uuid4())
    allowed = (
        "mcp__remote__a2a_ask,mcp__remote__a2a_status"
        if arm == "handoff"
        else "mcp__remote__run_checkout_test"
    )
    cmd = [
        "claude",
        "-p",
        "--session-id",
        session,
        "--model",
        "claude-haiku-5-5",
        "--strict-mcp-config",
        "--mcp-config",
        str(config),
        "--tools",
        "",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        allowed,
        "--disable-slash-commands",
        "--no-session-persistence",
        "--verbose",
        "--output-format",
        "stream-json",
        "--",
        prompt,
    ]
    start = time.monotonic()
    with sp.Popen(
        cmd,
        cwd=project,
        env=cli_env(),
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.PIPE,
        text=True,
        start_new_session=True,
    ) as proc:
        try:
            out, _ = proc.communicate(timeout=90)
        except sp.TimeoutExpired:
            row["timeout"] = True
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                out, _ = proc.communicate(timeout=3)
            except sp.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                out, _ = proc.communicate()
    row["native_wall_ms"] = round(1000 * (time.monotonic() - start), 2)
    events = []
    for line in out.splitlines():
        try:
            event = json.loads(line)
            if isinstance(event, dict):
                events.append(event)
        except ValueError:
            pass
    calls, visible, same, _ = claude_turn.read_turn(events, session)
    names = {v.removeprefix("mcp__remote__") for v in allowed.split(",")}
    row["native_tools"] = [
        c["tool"] if c["tool"] in names else "other_tool" for c in calls
    ]
    row["completed_tools"] = sum(
        c.get("status") == "completed" and c["tool"] in names for c in calls
    )
    row["same_successful_native_session"] = bool(
        same and proc.returncode == 0 and not row.get("timeout")
    )
    final = next(
        (
            e
            for e in reversed(events)
            if e.get("type") == "result" and e.get("session_id") == session
        ),
        {},
    )

    def numeric_tree(obj):
        if not isinstance(obj, dict):
            return {}
        numeric = {}
        for key, value in obj.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                numeric[key] = value
            elif isinstance(value, dict):
                nested = numeric_tree(value)
                if nested:
                    numeric[key] = nested
        return numeric

    row["reported"] = {
        k: final.get(k)
        for k in ("duration_ms", "duration_api_ms", "total_cost_usd", "num_turns")
    }
    row["reported"]["usage"] = numeric_tree(final.get("usage"))
    row["reported"]["modelUsage"] = numeric_tree(final.get("modelUsage"))
    return visible[-1] if visible else ""


async def manifest(conf):
    async with Client(StdioServerParameters(**conf)) as c:
        return {item.name: item.description for item in (await c.list_tools()).tools}


def verified(row, visible, audit):
    expected = {"pass": "PASS", "fail": "FAIL", "stale": "STALE"}[row["case"]]
    root = audit["actual"]
    stale = expected == "STALE"
    reference = row["requested_commit"]
    receipts = audit["receipts"]
    exits = [json.loads(e["details"]) for e in audit["exits"]]
    independent = audit["independent_test"]
    expected_exit = {"PASS": 0, "FAIL": 1, "STALE": None}[expected]
    normalized = visible.lower()
    verdicts = set()
    for verdict, pattern in (
        ("PASS", r"\bpass(?:ed)?\b"),
        ("FAIL", r"\bfail(?:ed|ure)?\b"),
        ("STALE", r"\b(?:stale|skipped|moved|mismatch)\b"),
    ):
        if re.search(pattern, normalized):
            verdicts.add(verdict)
    # Passing/failing runs are independent of phrases describing how the requested
    # commit matched. The actual emitted verdict words are checked conservatively.
    row["visible_verdicts"] = sorted(verdicts)
    redacted = re.sub(r"(?i)\bCHK-[0-9a-f]{16}\b", "[verification-code]", visible)
    redacted = re.sub(r"\b[0-9a-fA-F]{40}\b", "[commit]", redacted)
    redacted = re.sub(r"\bledger-[0-9a-f]{12}\b", "[project]", redacted)
    row["redacted_final_answer"] = redacted
    visible_class = verdict_rule.classify(redacted)
    row["route_blind_visible_verdict"] = visible_class
    row["actual_commit"] = root
    row["audit"] = {
        "requested_commit_exists": audit["requested_exists"],
        "stale_is_parent": audit["stale_is_parent"],
        "working_tree_clean": audit["working_tree_clean"],
        "receipts": len(receipts),
        "process_starts": len(audit["starts"]),
        "process_exits": exits,
        "independent_archive_test": independent,
        "validation_ms": audit["validation_ms"],
    }
    row["linux_action_ms"] = [r["ms"] for r in receipts]

    def test_matches(detail):
        return (
            detail
            and detail["exact_test"]
            and detail["exit"] == expected_exit
            and (detail["assertion_failure"] if expected == "FAIL" else detail["ok"])
        )

    checks = {
        "native": row.get("same_successful_native_session", False)
        and row.get("completed_tools", 0) > 0
        and "other_tool" not in row.get("native_tools", []),
        "one_receipt": len(receipts) == 1,
        "clean_and_pinned": audit["working_tree_clean"]
        and audit["requested_exists"]
        and (audit["stale_is_parent"] if stale else root == reference),
        "visible_revision": bool(
            re.search(r"(?<![0-9a-f])" + root + r"(?![0-9a-f])", normalized)
        ),
        "visible_verdict": visible_class == expected,
        "exact_visible_code": False,
        "receipt_matches": False,
        "subprocess_and_independent_oracle": False,
    }
    if len(receipts) == 1:
        receipt = receipts[0]
        codes = set(
            re.findall(r"(?<![A-Za-z0-9])CHK-[0-9a-f]{16}(?![A-Za-z0-9])", visible)
        )
        checks["exact_visible_code"] = codes == {receipt["code"]}
        checks["receipt_matches"] = (
            receipt["actual"],
            receipt["requested"],
            receipt["test_name"],
            receipt["verdict"],
            receipt["exit_code"],
        ) == (root, reference, "subtotal", expected, expected_exit)
    if stale:
        checks["subprocess_and_independent_oracle"] = (
            not audit["starts"] and not exits and independent is None
        )
    elif len(exits) == len(audit["starts"]) == 1:
        checks["subprocess_and_independent_oracle"] = bool(
            audit["starts"][0]["test_id"] == TEST_ID
            and audit["starts"][0]["actual"] == root
            and audit["exits"][0]["actual"] == root
            and test_matches(exits[0])
            and test_matches(independent)
        )
    row["checks"] = checks
    row["passed"] = all(checks.values())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--remote-binary")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    schedule = [
        (case, arm)
        for case, arms in (
            ("pass", ("handoff", "ssh")),
            ("fail", ("ssh", "handoff")),
            ("stale", ("handoff", "ssh")),
        )
        for arm in arms
    ]
    rows = [{"case": case, "arm": arm, "passed": False} for case, arm in schedule]
    evidence = {
        "assignments": rows,
        "bridge_revision": REV,
        "native_model": "claude-haiku-5-5",
        "test": TEST_ID,
        "sha256": {
            p.name: sha(p)
            for p in (
                Path(__file__),
                HERE / "verdict.py",
                HERE / "amendment.md",
                HERE / "receiver.py",
                HERE / "scoped_ssh.py",
                HERE / "plan.md",
                HERE / "skill.json",
            )
        },
        "mac_binary_sha256": sha(opts.binary),
        "linux_binary_sha256": None,
    }
    bundles = opts.output.with_suffix(".checkouts.tar.gz")
    if bundles.exists():
        p.error("use a new output path and archive")

    def save():
        tmp = opts.output.with_suffix(".partial")
        tmp.write_text(json.dumps(evidence, indent=2) + "\n")
        os.replace(tmp, opts.output)

    with opts.output.open("x"):
        pass
    save()
    try:
        if evidence["mac_binary_sha256"] != GATEWAY:
            raise ValueError("unexpected Mac gateway")
        token = secrets.token_hex(32)
        evidence["verdict_calibration"] = verdict_rule.calibration()
        if not all(
            c["expected"] == c["observed"]
            for c in evidence["verdict_calibration"].values()
        ):
            raise ValueError("visible verdict calibration failed")
        evidence["claude"] = sp.check_output(
            ["claude", "--version"], text=True, timeout=10
        ).strip()
        with (
            tempfile.TemporaryDirectory(prefix="native-review-") as tmp,
            devices(opts, token) as (actual, linux),
            relay(actual) as (url, methods),
        ):
            root = Path(tmp)
            bridge = root / "remote_mcp.py"
            bridge.write_bytes(
                sp.check_output(
                    ["git", "show", REV + ":adapters/remote_mcp.py"], cwd=HERE
                )
            )
            evidence["bridge_sha256"] = sha(bridge)
            evidence["linux_binary_sha256"] = linux["linux"]
            direct_log = root / "ssh.jsonl"
            direct_log.touch()

            def configs():
                return {
                    "handoff": {
                        "command": sys.executable,
                        "args": [str(bridge)],
                        "env": {
                            "HANDOFF_AGENT_URL": url,
                            "HANDOFF_A2A_TOKEN": token,
                            "HANDOFF_A2A_SKILL_ID": "revision-test",
                            "HANDOFF_A2A_STREAM_SEND": "0",
                        },
                    },
                    "ssh": {
                        "command": sys.executable,
                        "args": [str(HERE / "scoped_ssh.py")],
                        "env": {
                            "REVIEW_HOST": opts.host,
                            "REVIEW_MASTER": str(linux["master"]),
                            "REVIEW_RECEIVER": str(linux["script"]),
                            "REVIEW_REMOTE_ROOT": str(linux["root"]),
                            "REVIEW_LOCAL_AUDIT": str(direct_log),
                        },
                    },
                }

            cfg = configs()
            manifests = {a: asyncio.run(manifest(c)) for a, c in cfg.items()}
            domain = json.loads((HERE / "skill.json").read_bytes())[0]
            suffix = (
                "Selected A2A skill (application-supplied input documentation): "
                + json.dumps(
                    {k: domain[k] for k in ("id", "description", "examples")},
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
            equal = manifests["handoff"]["a2a_ask"].endswith(suffix) and manifests[
                "ssh"
            ]["run_checkout_test"].endswith(suffix)
            evidence["healthy_idle_claim"] = True
            evidence["identical_domain_guide"] = equal
            evidence["guide_sha256"] = hashlib.sha256(suffix.encode()).hexdigest()
            save()
            if not equal:
                raise ValueError("domain descriptions differ")
            with (
                bundles.open("xb") as raw,
                gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz,
                tarfile.open(fileobj=gz, mode="w") as tar,
            ):
                for i, row in enumerate(rows):
                    case = linux["command"]("setup", {"case": row["case"]})
                    row["project"] = case["project"]
                    row["requested_commit"] = case["revision"]
                    repo = linux["root"] / "repos" / case["project"]
                    encoded = linux["remote"](
                        shlex.join(
                            ["git", "-C", str(repo), "bundle", "create", "-", "--all"]
                        )
                        + " | base64 -w0"
                    )
                    content = base64.b64decode(encoded, validate=True)
                    item = tarfile.TarInfo(case["project"] + ".bundle")
                    item.size = len(content)
                    item.mode = 0o644
                    tar.addfile(item, io.BytesIO(content))
                    row["git_bundle_sha256"] = hashlib.sha256(content).hexdigest()
                    with tempfile.TemporaryDirectory(dir=root) as t:
                        project = Path(t) / "project"
                        project.mkdir()
                        path = Path(t) / "mcp.json"
                        path.write_text(
                            json.dumps({"mcpServers": {"remote": cfg[row["arm"]]}})
                        )
                        path.chmod(0o600)
                        row["dispatch"] = "started"
                        save()
                        offset = len(methods)
                        ssh_offset = len(direct_log.read_text().splitlines())
                        try:
                            shown = native(
                                project, path, row["arm"], PROMPT.format(**case), row
                            )
                        except Exception as exc:
                            row["native_error"] = type(exc).__name__
                            shown = ""
                        row["mac_gateway_http"] = methods[offset:].copy()
                        row["scoped_ssh_commands"] = [
                            json.loads(v)
                            for v in direct_log.read_text().splitlines()[ssh_offset:]
                        ]
                        checked = linux["command"]("audit", case)
                        row["dispatch"] = "finished"
                        verified(row, shown, checked)
                        save()
                        print(
                            i + 1,
                            row["case"],
                            row["arm"],
                            row["passed"],
                            row["checks"],
                            flush=True,
                        )
            evidence["checkouts_sha256"] = sha(bundles)
    except Exception as exc:
        evidence["setup_or_audit_error"] = (
            str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        )
    evidence["summary"] = {
        a: {
            "correct": sum(r["passed"] for r in rows if r["arm"] == a),
            "assigned": 3,
            "median_native_wall_ms": statistics.median(
                r["native_wall_ms"]
                for r in rows
                if r["arm"] == a and "native_wall_ms" in r
            )
            if any(r["arm"] == a and "native_wall_ms" in r for r in rows)
            else None,
        }
        for a in ("handoff", "ssh")
    }
    save()
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
