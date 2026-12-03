"""Receive paired text requests in one owner-enrolled, dedicated Claude Code CLI session."""

import argparse
import fcntl
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def invoke(args, *, cwd=None, timeout=20, pass_fds=()):
    result = subprocess.run(
        args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        pass_fds=pass_fds,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    return json.loads(result.stdout)


def listen(binary, home, peer, worker, model, once):
    prefix = [binary, "--home", home, "worker", "--peer", peer, "--name", worker]
    invoke([*prefix, "ready"])
    claude = shutil.which("claude")
    if not claude:
        raise RuntimeError("Claude Code CLI unavailable")
    # Keep one local launcher per profile, including separate peer grants.
    with (home / "claude-listener.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            notice = invoke(
                [*prefix, "next-notice", "--host", "claude", "--wait-seconds", "45"],
                timeout=55,
            )
            if notice["state"] == "empty":
                if once:
                    print(json.dumps(notice), flush=True)
                    return
                continue
            if notice["state"] == "needs_attention":
                print(json.dumps(notice), flush=True)
                return 1
            rid = notice["request_id"]
            # A reservation survives launcher failures. Never replay an uncertain native turn.
            try:
                config = invoke([*prefix, "--for-notice", rid, "--print-config"])
                with tempfile.TemporaryDirectory(prefix="handoff-receiver-") as folder:
                    path = Path(folder) / "mcp.json"
                    path.write_text(json.dumps(config))
                    args = [
                        claude,
                        "-p",
                        "--resume",
                        notice["session"],
                        "--tools",
                        "",
                        "--strict-mcp-config",
                        "--mcp-config",
                        path,
                        "--permission-mode",
                        "dontAsk",
                        "--allowedTools",
                        "mcp__handoff_receiver__handoff_open_notice,mcp__handoff_receiver__handoff_answer_notice",
                        "--output-format",
                        "json",
                    ]
                    if model:
                        args.extend(["--model", model])
                    args.append(
                        "Handle the paired notice under this session's enrollment. Use handoff_open_notice. "
                        "If its state is held and you can answer under the owner's instructions, "
                        "use handoff_answer_notice. Otherwise leave it pending."
                    )
                    native = invoke(
                        args,
                        cwd=notice["project"],
                        timeout=120,
                        pass_fds=(lock.fileno(),),
                    )
                if native.get("session_id") != notice["session"] or native.get(
                    "is_error"
                ):
                    raise RuntimeError("native session did not confirm its turn")
                claim = invoke([*prefix, "claim-status", rid])
                if claim.get("request_id") != rid or claim.get("state") != "completed":
                    raise RuntimeError("recipient did not commit an answer")
            except (
                OSError,
                ValueError,
                KeyError,
                subprocess.SubprocessError,
                RuntimeError,
            ) as error:
                # A late successful commit takes precedence over this diagnostic.
                try:
                    invoke([*prefix, "attention", rid])
                    recorded = True
                except (OSError, ValueError, subprocess.SubprocessError):
                    recorded = False
                print(
                    json.dumps(
                        {
                            "state": "needs_attention",
                            "request_id": rid,
                            "reason": type(error).__name__,
                            "attention_recorded": recorded,
                        }
                    ),
                    flush=True,
                )
                return 1
            print(
                json.dumps(
                    {
                        "state": "completed",
                        "request_id": rid,
                        "reply_id": claim["reply_id"],
                        "recipient_session_confirmed": True,
                    }
                ),
                flush=True,
            )
            if once:
                return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", default="handoff")
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--worker", required=True)
    parser.add_argument(
        "--model", help="Optional Claude Code model for the receiving turn."
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Wait up to 45 seconds for one notice and exit.",
    )
    args = parser.parse_args()
    try:
        sys.exit(
            listen(
                args.bin,
                args.home.resolve(),
                args.peer,
                args.worker,
                args.model,
                args.once,
            )
        )
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as error:
        sys.exit(f"Receiver unavailable: {type(error).__name__}: {error}")
