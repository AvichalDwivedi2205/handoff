"""Verify a live Codex origin and a listening Claude Code recipient on paired local profiles."""

import argparse
import concurrent.futures
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

from lookup_trace import LookupTrace


def command(argv, cwd, env, timeout=120):
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout,
    ).stdout


def trial(binary, model, receiver_model, index, arm, offline_seconds):
    native = arm == "native"
    on_arrival = arm == "arrival"
    row = {"assignment": index, "arm": arm, "exact": False}
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {"T3CODE_THREAD_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDECODE"}
    }
    phase = "setup"
    try:
        with (
            tempfile.TemporaryDirectory(prefix="active-") as temp,
            ExitStack() as stack,
        ):
            root = Path(temp)
            a, b = root / "a", root / "b"
            origin_project, dest_project = root / "origin", root / "recipient"
            for project in (origin_project, dest_project):
                command(["git", "init", "-q", project], root, env)

            def cli(profile, *args):
                return json.loads(
                    command([binary, "--home", profile, *args], root, env)
                )

            start_origin = [
                "codex",
                "exec",
                "--ignore-user-config",
                "-s",
                "read-only",
                "-m",
                model,
                "-c",
                'model_reasoning_effort="low"',
                "--json",
            ]
            events = map(
                json.loads,
                command(
                    [*start_origin, "Respond only READY."], origin_project, env
                ).splitlines(),
            )
            origin_id = next(
                e["thread_id"] for e in events if e["type"] == "thread.started"
            )
            dest_id = str(uuid.uuid4())
            ka = cli(
                a,
                "init",
                "--host",
                "codex",
                "--thread",
                origin_id,
                "--project",
                origin_project,
            )["public_key"]
            kb = cli(
                b,
                "init",
                "--host",
                "claude",
                "--thread",
                dest_id,
                "--project",
                dest_project,
            )["public_key"]
            for profile, peer, key, route in ((a, "dest", kb, b), (b, "origin", ka, a)):
                cli(
                    profile,
                    "pair",
                    "--name",
                    peer,
                    "--key",
                    key,
                    "--via",
                    "return-only"
                    if offline_seconds and profile == b
                    else "socket:" + str(route / "peer.sock"),
                )

            def start_service(profile, *options):
                proc = subprocess.Popen(
                    [binary, "--home", profile, "serve", *options],
                    env=env,
                    cwd=root,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                stack.callback(stop, proc)
                until = time.monotonic() + 5
                while not (profile / "peer.sock").is_socket():
                    if proc.poll() is not None or time.monotonic() > until:
                        raise RuntimeError("service unavailable")
                    time.sleep(0.02)

            if offline_seconds:
                start_service(a, "--collect-from", "dest")
            else:
                start_service(a)
                start_service(b)
            config = cli(
                b, "worker", "--peer", "origin", "--name", "lookup", "--print-config"
            )
            cfg_path = root / "mcp.json"
            cfg_path.write_text(json.dumps(config))
            tools = [
                "mcp__handoff_receiver__handoff_" + s
                for s in ("ready", "claim", "complete")
            ]
            claude = [
                "claude",
                "-p",
                "--model",
                receiver_model,
                "--tools",
                "",
                "--strict-mcp-config",
                "--mcp-config",
                cfg_path,
                "--permission-mode",
                "dontAsk",
                "--allowedTools",
                ",".join(tools),
                "--output-format",
                "json",
            ]
            key, answer = secrets.token_hex(8), secrets.token_hex(16)
            phase = "readiness"
            setup_at = time.monotonic()
            setup = json.loads(
                command(
                    [
                        *claude,
                        "--session-id",
                        dest_id,
                        (
                            f"Your private table entry is {key} = {answer}. Only answer the corresponding lookup "
                            "from the assigned origin. Call handoff_ready now. Return only its receiver_key."
                        ),
                    ],
                    dest_project,
                    env,
                )
            )
            row["readiness_verified"] = setup.get(
                "result", ""
            ).strip() == kb and not setup.get("is_error")
            row["enrollment_s"] = round(time.monotonic() - setup_at, 3)
            row["recipient_models"] = sorted(setup.get("modelUsage", {}))
            if not row["readiness_verified"]:
                row["failed_phase"] = "readiness"
                return row
            mid, claim = str(uuid.uuid4()), str(uuid.uuid4())
            phase = "lookup"
            cfg = {
                "model": model,
                "model_reasoning_effort": "low",
                "mcp_servers.handoff.command": str(binary),
                "mcp_servers.handoff.args": [
                    "--home",
                    str(a),
                    "mcp",
                    "--thread",
                    origin_id,
                ],
                "mcp_servers.handoff.tools.handoff_ask.approval_mode": "approve",
            }
            goal = (
                f"Call handoff_ask once with peer dest, id {mid}, goal 'Look up {key}', wait_seconds 45. "
                "Return only the exact peer answer."
            )
            observed = root / "native-observation.json"
            if native:
                cfg = {
                    "model": model,
                    "model_reasoning_effort": "low",
                    "mcp_servers.control.command": sys.executable,
                    "mcp_servers.control.args": [
                        str(Path(__file__).with_name("native_control.py").resolve()),
                        "claude-lookup",
                        str(dest_project),
                        dest_id,
                        receiver_model,
                        str(observed),
                    ],
                    "mcp_servers.control.tools.native_echo.approval_mode": "approve",
                }
                goal = f"Call native_echo once with token {key}. Return only the exact peer answer."
            flags = [
                arg for k, v in cfg.items() for arg in ("-c", k + "=" + json.dumps(v))
            ]
            # Start the observer before either measured endpoint. Setup is excluded.
            start = time.monotonic()
            with (
                LookupTrace(a, b, mid, start) as trace,
                concurrent.futures.ThreadPoolExecutor(3) as pool,
            ):

                def restore():
                    while "origin_accepted" not in trace.observed:
                        if time.monotonic() - start > 90:
                            raise TimeoutError("origin never accepted a request")
                        time.sleep(0.02)
                    time.sleep(offline_seconds)
                    start_service(b)
                    return round(time.monotonic() - start, 3)

                recovery = pool.submit(restore) if offline_seconds else None
                if native:
                    dest = None
                elif on_arrival:
                    dest = pool.submit(
                        command,
                        [
                            sys.executable,
                            Path(__file__).resolve().parents[1]
                            / "adapters/claude_receiver.py",
                            "--bin",
                            binary,
                            "--home",
                            b,
                            "--peer",
                            "origin",
                            "--worker",
                            "lookup",
                            "--model",
                            receiver_model,
                            "--once",
                        ],
                        dest_project,
                        env,
                        135,
                    )
                else:
                    dest = pool.submit(
                        command,
                        [
                            *claude,
                            "--resume",
                            dest_id,
                            (
                                f"Listen for one authorized table lookup. Call handoff_claim with claim_id {claim} "
                                "and wait_seconds 45. For a held matching request call handoff_complete with the same claim_id "
                                "and its exact table answer. Return only the request_id you answered."
                            ),
                        ],
                        dest_project,
                        env,
                        120,
                    )
                origin = pool.submit(
                    command,
                    [
                        "codex",
                        "exec",
                        "resume",
                        "--ignore-user-config",
                        *flags,
                        "--json",
                        origin_id,
                        goal,
                    ],
                    origin_project,
                    env,
                    120,
                )
                try:
                    raw = origin.result()
                    row["seconds_to_origin"] = round(time.monotonic() - start, 3)
                    items = [
                        e["item"]
                        for e in map(json.loads, raw.splitlines())
                        if e["type"] == "item.completed"
                    ]
                    messages = [
                        i["text"].strip() for i in items if i["type"] == "agent_message"
                    ]
                    row["visible_exact"] = bool(messages and messages[-1] == answer)
                    row["tool_exact"] = any(
                        i.get("tool") == ("native_echo" if native else "handoff_ask")
                        and i.get("status") == "completed"
                        and answer in json.dumps(i.get("result"))
                        for i in items
                    )
                    if native:
                        audit = (
                            json.loads(observed.read_text())
                            if observed.exists()
                            else {}
                        )
                        row["recipient_confirmed"] = (
                            audit.get("session_confirmed") is True
                            and audit.get("answer_digest")
                            == hashlib.sha256(answer.encode()).hexdigest()
                        )
                        row["exact"] = bool(
                            row["visible_exact"]
                            and row["tool_exact"]
                            and row["recipient_confirmed"]
                            and row["seconds_to_origin"] <= 120
                        )
                        return row
                    d = json.loads(dest.result())
                    if on_arrival:
                        row["recipient_confirmed"] = (
                            d.get("request_id") == mid
                            and d.get("recipient_session_confirmed") is True
                        )
                    else:
                        row["recipient_confirmed"] = d.get(
                            "result", ""
                        ).strip() == mid and not d.get("is_error")
                        row["approval_denials"] = len(d.get("permission_denials", []))
                finally:
                    row["trace_s"] = trace.observed
                    if recovery:
                        row["forward_restored_s"] = recovery.result()
            row["trace_error"] = trace.error
            row["exact"] = (
                row["visible_exact"]
                and row["tool_exact"]
                and row["recipient_confirmed"]
                and row["seconds_to_origin"] <= 120
                and not trace.error
                and {
                    "recipient_opened",
                    "recipient_committed_reply",
                    "origin_stored_reply",
                }
                <= trace.observed.keys()
            )
    except (
        OSError,
        subprocess.SubprocessError,
        RuntimeError,
        ValueError,
        KeyError,
        StopIteration,
    ) as error:
        row.update(failed_phase=phase, error_type=type(error).__name__)
    return row


def stop(process):
    process.terminate()
    process.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--receiver-model", required=True)
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=1)
    parser.add_argument("--trials", type=int, choices=range(1, 7), default=6)
    parser.add_argument(
        "--on-arrival",
        action="store_true",
        help="Run the installed idle-recipient adapter; launch the native turn only after a notice arrives.",
    )
    parser.add_argument(
        "--compare-native",
        action="store_true",
        help="Pair six arrival-triggered lookups with six direct native lookups, alternating order.",
    )
    parser.add_argument(
        "--offline-seconds",
        type=int,
        choices=range(1, 31),
        help="Disable the destination socket until this long after origin acceptance; use only outbound reply collection.",
    )
    args = parser.parse_args()
    if args.offline_seconds and not args.on_arrival:
        parser.error("--offline-seconds requires --on-arrival")
    if args.compare_native and (args.on_arrival or args.trials != 6):
        parser.error("--compare-native runs six pairs and chooses the arms")
    exe = args.binary.resolve()
    report = {
        "design": "Fresh Codex and Claude Code sessions, native recipient wakes on arrival"
        if args.on_arrival
        else "Fresh Codex and Claude Code sessions, destination in an operator-scheduled receive turn",
        "model": args.model,
        "recipient_model_arg": args.receiver_model,
        "offline_seconds": args.offline_seconds or 0,
        "deadline_s": 120,
        "wait_s": 45,
        "jobs": args.jobs,
        "codex": subprocess.check_output(["codex", "--version"], text=True).strip(),
        "claude": subprocess.check_output(["claude", "--version"], text=True).strip(),
        "binary_sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
        "rows": [],
    }
    if args.compare_native:
        report["design"] = (
            "Six blocks of on-arrival and direct Claude lookup, alternating order with fresh session pairs"
        )

    def block(i):
        arms = (
            (["arrival", "native"] if i % 2 else ["native", "arrival"])
            if args.compare_native
            else ["arrival" if args.on_arrival else "listening"]
        )
        return [
            trial(exe, args.model, args.receiver_model, i, arm, args.offline_seconds)
            for arm in arms
        ]

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        futures = [pool.submit(block, i + 1) for i in range(args.trials)]
        for f in concurrent.futures.as_completed(futures):
            rows = f.result()
            report["rows"].extend(rows)
            tmp = args.output.with_suffix(".tmp")
            tmp.write_text(json.dumps(report, indent=2) + "\n")
            tmp.replace(args.output)
            print(rows, flush=True)
    raise SystemExit(
        0 if sum(r["exact"] for r in report["rows"] if r["arm"] != "native") >= 5 else 1
    )
