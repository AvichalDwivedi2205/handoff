"""Run an OpenCode file-review worker for one paired Handoff workspace."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

UNVERIFIED = "OpenCode did not produce a verifiable final response."
NEED_FILE = "The required workspace read did not succeed. Supply a readable workspace file path and repeat the question."
MAX_EVENTS_BYTES = 8 * 1024 * 1024


def outcome(events, workspace, required):
    """Use native tool records and the final model step. Never classify the prose."""
    session = None
    reads = set()
    messages = []
    read_error = False
    finish = None
    in_step = False
    for event in events:
        sid = event["sessionID"]
        if (
            not isinstance(sid, str)
            or not sid
            or (session is not None and sid != session)
        ):
            return "failed", UNVERIFIED
        session = sid
        kind = event["type"]
        if kind == "error":
            return "failed", "OpenCode reported a runtime error."
        part = event["part"]
        if part["sessionID"] != session:
            return "failed", UNVERIFIED
        if kind == "step_start":
            if in_step or finish == "stop":
                return "failed", UNVERIFIED
            in_step = True
            finish = None
            messages = []
        elif not in_step:
            return "failed", UNVERIFIED
        elif kind == "step_finish":
            in_step = False
            finish = part["reason"]
        elif kind == "text":
            messages.append(part["text"])
        elif kind == "tool_use":
            state = part["state"]
            if part["tool"] != "read":
                return (
                    "failed",
                    "OpenCode attempted a tool outside this reader's contract.",
                )
            if state["status"] != "completed":
                read_error = True
                continue
            path = (workspace / state["input"]["filePath"]).resolve()
            if path not in required:
                return (
                    "failed",
                    "OpenCode reported a read outside the enrolled file list.",
                )
            reads.add(path)
        else:
            return "failed", UNVERIFIED
    if in_step or finish != "stop":
        return "failed", UNVERIFIED
    if read_error or not reads or not required.issubset(reads):
        return "input_required", NEED_FILE
    answer = "\n".join(messages).strip()
    if not answer or len(answer.encode()) > 16384:
        return "failed", UNVERIFIED
    return None, answer


def reader_environment(workspace, required):
    # OpenCode's named agent limits this turn to reading files. Configure on the
    # receiving machine, independently of the remote request.
    # OpenCode 1.x checks read patterns relative to the Git worktree, or /
    # for its global (non-Git) project. Grant only the literal enrolled paths.
    tree = Path(workspace.anchor)
    if shutil.which("git"):
        git = subprocess.run(
            ["git", "-C", workspace, "rev-parse", "--show-toplevel"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if git.returncode == 0:
            tree = Path(git.stdout.rstrip("\n")).resolve()
    paths = {path.relative_to(tree).as_posix(): "allow" for path in required}
    permissions = {
        "*": "deny",
        "read": {"*": "deny", **paths},
        "external_directory": "deny",
    }
    settings = json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT", "{}"))
    settings.setdefault("agent", {})["handoff-reader"] = {
        "description": "Review files in the enrolled workspace",
        "mode": "primary",
        "permission": permissions,
    }
    return {
        **os.environ,
        "PWD": str(workspace),
        "OPENCODE_CONFIG_CONTENT": json.dumps(settings),
    }


def review(executable, model, workspace, required, goal, timeout, env):
    args = [
        executable,
        "run",
        "--dir",
        str(workspace),
        "--format",
        "json",
        "--agent",
        "handoff-reader",
    ]
    if model:
        args.extend(["--model", model])
    prompt = f"Your workspace is {workspace}. Use the read tool with absolute paths inside it.\n\n{goal}"
    try:
        with tempfile.TemporaryFile() as output:
            run = subprocess.run(
                args,
                input=prompt.encode(),
                stdout=output,
                cwd=workspace,
                env=env,
                timeout=timeout,
                check=False,
            )
            if run.returncode:
                return "failed", "OpenCode exited without completing the review."
            if not 0 < output.tell() <= MAX_EVENTS_BYTES:
                return "failed", UNVERIFIED
            output.seek(0)
            return outcome(
                (json.loads(line) for line in output if line.strip()),
                workspace,
                required,
            )
    except subprocess.TimeoutExpired:
        return "failed", "OpenCode exceeded the review deadline."
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return "failed", UNVERIFIED


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--worker", required=True)
    parser.add_argument(
        "--require-read",
        action="append",
        required=True,
        metavar="FILE",
        help="Require a successful read of this workspace path on every task (repeatable).",
    )
    parser.add_argument("--bin", default="handoff")
    parser.add_argument("--opencode", default="opencode")
    parser.add_argument("--model")
    parser.add_argument("--timeout", type=int, default=150)
    parser.add_argument(
        "--once",
        action="store_true",
        help="Handle one claim or exit after 45 idle seconds.",
    )
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    required = {(workspace / file).resolve() for file in args.require_read}
    if not workspace.is_dir() or any(
        not path.is_relative_to(workspace)
        or path.is_dir()
        or any(c in str(path) for c in "*?[]\\")
        for path in required
    ):
        parser.error(
            "choose literal file paths inside the workspace without wildcard characters"
        )
    if not 1 <= args.timeout <= 3500:
        parser.error("timeout must be between 1 and 3500 seconds")
    executable = shutil.which(args.opencode)
    if not executable:
        parser.error("OpenCode executable unavailable")
    prefix = [
        args.bin,
        "--home",
        str(args.home.resolve()),
        "worker",
        "--peer",
        args.peer,
        "--name",
        args.worker,
        "--lease-seconds",
        str(args.timeout + 60),
    ]

    def worker(*flags):
        return json.loads(subprocess.check_output([*prefix, *flags], timeout=55))

    env = reader_environment(workspace, required)
    worker("ready")
    while True:
        claim = str(uuid.uuid4())
        item = worker("claim", claim, "--wait-seconds", "45")
        if item["state"] == "held":
            state, answer = review(
                os.path.abspath(executable),
                args.model,
                workspace,
                required,
                item["message"]["goal"],
                args.timeout,
                env,
            )
            flags = ["--state", state.replace("_", "-")] if state else []
            committed = worker("complete", *flags, "--", claim, answer)
            if committed["state"] != "completed":
                raise RuntimeError("worker claim completion was not confirmed")
            print(
                json.dumps(
                    {"request_id": item["request_id"], "outcome": state or "completed"}
                ),
                flush=True,
            )
        if args.once:
            return


if __name__ == "__main__":
    main()
