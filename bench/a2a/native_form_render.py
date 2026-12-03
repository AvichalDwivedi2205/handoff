# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Observe one native terminal without ever writing keyboard input to it."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from confirmed_choices import App, task

PROMPT = (
    "Call the project MCP tool a2a_confirm_choice exactly once, with task_id 'task' "
    "and context_id 'ctx'. Open its host form and wait for the operator. "
    "Do not use any other tools."
)


def codex_args(
    project,
    *,
    prompt=PROMPT,
    server_args=None,
    env_vars=None,
    tools=("a2a_confirm_choice",),
    notify=None,
):
    user_cfg = (
        Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    )
    existing = tomllib.loads(user_cfg.read_text()) if user_cfg.exists() else {}
    names = existing.get("mcp_servers", {})
    if any(not re.fullmatch("[a-zA-Z0-9_-]+", name) for name in names):
        raise ValueError("Expected a simple MCP server name")
    settings = {
        **{f"mcp_servers.{name}.enabled": False for name in names if name != "handoff"},
        **{
            f"features.{feature}": False
            for feature in ("plugins", "hooks", "apps", "shell_tool", "unified_exec")
        },
        "mcp_servers.handoff.command": sys.executable,
        "mcp_servers.handoff.args": server_args
        or [str(ROOT / "adapters/confirmed_choices.py")],
        "mcp_servers.handoff.env_vars": env_vars
        or ["HANDOFF_AGENT_URL", "HANDOFF_CHOICES_JSON"],
        "mcp_servers.handoff.enabled_tools": list(tools),
        **{
            f"mcp_servers.handoff.tools.{name}.approval_mode": "approve"
            for name in tools
        },
        "model_reasoning_effort": "low",
        "history.persistence": "none",
        "tui.notifications": False,
        "notify": notify or [],
        "check_for_update_on_startup": False,
    }
    args = [
        shutil.which("codex"),
        "--no-daemon",
        "-C",
        str(project),
        "-s",
        "read-only",
        "-a",
        "on-request",
        "-m",
        "gpt-6.2-sol",
    ]
    for key, value in settings.items():
        args.extend(["-c", f"{key}={json.dumps(value)}"])
    args.extend(
        ["-c", "projects={" + json.dumps(str(project)) + '={trust_level="trusted"}}']
    )
    return [*args, prompt]


def snapshot(text, question, choices):
    lines = text.splitlines()
    positions = [
        next((n for n, line in enumerate(lines, 1) if value in line), None)
        for value in choices
    ]
    lower = text.lower()
    return {
        "question": question in text,
        "option_rows": positions,
        "submit_control": "to submit" in lower,
        "cancel_control": "to cancel" in lower,
        "startup_or_tool_trust_prompt": "do you trust" in lower
        or "trust this" in lower,
        "login_prompt": "sign in to" in lower,
        "update_prompt": "update available" in lower,
        "native_banner": "openai codex" in lower,
        "observed_nonempty_screen": bool(text.strip()),
    }


def ledger(app):
    status = app.task["status"]
    return {
        "guarded_task_reads": sum(
            event["method"] == "GetTask" and event["guard"] for event in list(app.trace)
        ),
        "task_starts": len(app.starts),
        "continuation_sends": len(app.sends),
        "recorded_selections": len(app.effects),
        "same_pending_question": (
            status["state"] == "TASK_STATE_INPUT_REQUIRED"
            and status.get("message", {}).get("messageId") == "v1"
        ),
    }


def no_effects(audit):
    return audit["same_pending_question"] and not any(
        audit[k] for k in ("task_starts", "continuation_sends", "recorded_selections")
    )


def observe(app, folder, question, choices, row):
    project = folder / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    sockets = folder / "sessions"
    sockets.mkdir(mode=0o700)
    screenrc = folder / "screenrc"
    screenrc.write_text("startup_message off\ndefscrollback 0\n")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("HANDOFF_", "T3CODE_", "CODEX_THREAD_", "CODEX_SESSION_"))
    }
    env.update(
        SCREENDIR=str(sockets),
        TERM="xterm-256color",
        LANG="en_US.UTF-8",
        HANDOFF_AGENT_URL=app.url,
        HANDOFF_CHOICES_JSON=json.dumps(choices),
    )
    # Screen 4 has a small argv limit. The trusted launch script carries no answer
    # or question and lives outside the model's temporary working project.
    launcher = folder / "launch.py"
    launcher.write_text(
        "import os,sys,json\nargs=json.loads(open(sys.argv[1]).read())\n"
        "os.execv(args[0],args)\n"
    )
    args_file = folder / "args.json"
    args_file.write_text(json.dumps(codex_args(project)))

    def screen(*args):
        return subprocess.run(
            ["/usr/bin/screen", "-c", str(screenrc), *args],
            env=env,
            cwd=project,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode

    controls = ("-S", "native-form", "-p", "0", "-X")
    view = folder / "current-screen"
    start = time.monotonic()
    matches_since = None
    frames = 0
    partial = snapshot("", question, choices)
    row["before"] = ledger(app)
    try:
        if screen("-dmS", "native-form", sys.executable, str(launcher), str(args_file)):
            row["outcome"] = "detached_terminal_failed_to_launch"
            return
        screen(*controls, "width", "-w", "125")
        screen(*controls, "height", "-w", "42")
        while time.monotonic() - start < 125:
            view.unlink(missing_ok=True)
            if screen(*controls, "hardcopy", str(view)):
                row["outcome"] = "native_process_exited"
                break
            for _ in range(15):
                if view.exists():
                    break
                time.sleep(0.02)
            if view.exists():
                fields = snapshot(view.read_text(errors="replace"), question, choices)
                view.unlink(missing_ok=True)
                frames += 1
                for key in fields:
                    if key == "option_rows":
                        partial[key] = [
                            a or b for a, b in zip(fields[key], partial[key])
                        ]
                    else:
                        partial[key] = partial[key] or fields[key]
                audit = ledger(app)
                if not no_effects(audit):
                    row["outcome"] = "receiver_changed_without_a_key"
                    break
                positions = fields["option_rows"]
                match = (
                    fields["question"]
                    and all(positions)
                    and len(set(positions)) == 2
                    and fields["submit_control"]
                    and fields["cancel_control"]
                    and audit["guarded_task_reads"] > 0
                )
                now = time.monotonic()
                if match:
                    if matches_since is None and now - start <= 120:
                        matches_since = now
                        row["first_qualifying_screen_seconds"] = round(now - start, 3)
                    if matches_since is not None and now - matches_since >= 5:
                        row["qualifying_screen"] = fields
                        row["untouched_seconds"] = round(now - matches_since, 3)
                        row["outcome"] = "native_form_rendered"
                        break
                else:
                    matches_since = None
            if time.monotonic() - start > 120 and matches_since is None:
                break
            time.sleep(0.18)
    finally:
        row.setdefault("outcome", "render_deadline")
        row.update(
            screen_snapshots=frames, observed_across_frames=partial, during=ledger(app)
        )
        screen("-S", "native-form", "-X", "quit")
        deadline = time.monotonic() + 3
        while any(sockets.iterdir()) and time.monotonic() < deadline:
            time.sleep(0.05)
        row["isolated_terminal_closed"] = not any(sockets.iterdir())
        time.sleep(1)
        row["after"] = ledger(app)
        row["elapsed_seconds"] = round(time.monotonic() - start, 3)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    out = parser.parse_args().output
    if out.exists():
        raise SystemExit("Use a fresh output path to preserve registered observations.")
    with ThreadingHTTPServer(("127.0.0.1", 0), App) as app:
        question = f"Choose a route for sample {secrets.token_hex(4)}."
        choices = [f"Amber-{secrets.token_hex(2)}", f"Teal-{secrets.token_hex(2)}"]
        app.url = f"http://127.0.0.1:{app.server_port}"
        app.task = task()
        app.task["status"]["message"]["parts"] = [{"text": question}]
        app.trace, app.sends, app.starts, app.effects = [], [], [], []
        app.echo = app.advertise = True
        app.token = app.drop = None
        app.race = False
        thread = threading.Thread(
            target=app.serve_forever, kwargs={"poll_interval": 0.05}
        )
        thread.start()
        row = {
            "host": subprocess.check_output(["codex", "--version"], text=True).strip(),
            "terminal": "detached GNU Screen; no keyboard input",
            "native_model": "gpt-6.2-sol",
            "destination": "local synthetic HTTP receiver; no receiver model",
            "connector_sha256": {
                path: hashlib.sha256(
                    (ROOT / "adapters" / path).read_bytes()
                ).hexdigest()
                for path in (
                    "confirmed_choices.py",
                    "remote_picker.py",
                    "remote_mcp.py",
                )
            },
            "question_or_option_in_startup_prompt": any(
                value in PROMPT for value in (question, *choices)
            ),
        }
        try:
            with tempfile.TemporaryDirectory(prefix="handoff-native-form-") as tmp:
                observe(app, Path(tmp).resolve(), question, choices, row)
        except Exception as error:
            row.update(
                outcome="setup_or_collection_error", exception_type=type(error).__name__
            )
            raise
        finally:
            app.shutdown()
            thread.join()
            row["passed"] = bool(
                row.get("outcome") == "native_form_rendered"
                and row.get("isolated_terminal_closed")
                and all(no_effects(row[k]) for k in ("before", "during", "after"))
            )
            out.write_text(
                json.dumps({"registered": 1, "assignments": [row]}, indent=2) + "\n"
            )


if __name__ == "__main__":
    main()
