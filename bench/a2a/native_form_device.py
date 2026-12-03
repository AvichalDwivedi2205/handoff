# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Script a test operator inside a fresh private Codex terminal on paired devices."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from clarification import ROOT, direct
from clarification_handoff import endpoints
from native_form_render import codex_args
from question_binding_device import artifact_matches, question

HERE = Path(__file__).resolve()
CONFIRM = "a2a_confirm_choice"
STATUS = "a2a_status"
START = "a2a_start"
CHOICES = ["amber", "teal"]
RESTRICTED = ROOT / "adapters/confirmed_choices.py"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def wire(folder):
    """Pass MCP frames unchanged and log only the event projection needed to score."""
    config = json.loads((folder / "case.json").read_text())
    calls, forms = {}, {}
    with subprocess.Popen(
        [sys.executable, RESTRICTED],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as child:

        def project(msg, inbound):
            method = msg.get("method")
            mid = msg.get("id")
            params = msg.get("params") or {}
            event = None
            if inbound and method == "tools/call":
                args = params.get("arguments", {})
                tool = params.get("name")
                keyed = (
                    bool(config.get("task")) and args.get("task_id") == config["task"]
                )
                if tool == CONFIRM:
                    keyed = keyed and args.get("context_id") == config.get("context")
                if tool == START:
                    keyed = (
                        bool(config.get("goal")) and args.get("text") == config["goal"]
                    )
                calls[mid] = (tool, keyed)
                event = {
                    "kind": "call",
                    "tool": tool if tool in (CONFIRM, STATUS, START) else "other",
                    "original": keyed,
                    "call": mid,
                }
            elif not inbound and method == "elicitation/create":
                schema = params.get("requestedSchema", {}).get("properties", {})
                forms[mid] = True
                event = {
                    "kind": "form",
                    "id": mid,
                    "exact_question": params.get("message") == config["question"],
                    "exact_options": schema.get("choice", {}).get("enum") == CHOICES,
                }
            elif not method and mid is not None:
                result = msg.get("result") or {}
                if inbound and mid in forms:
                    action, chosen = (
                        result.get("action"),
                        (result.get("content") or {}).get("choice"),
                    )
                    event = {
                        "kind": "operator",
                        "id": mid,
                        "action": action
                        if action in ("accept", "decline", "cancel")
                        else "other",
                        "choice": chosen if chosen in CHOICES else None,
                    }
                elif not inbound and mid in calls:
                    tool, keyed = calls[mid]
                    txt = " ".join(x.get("text", "") for x in result.get("content", []))
                    payload = result.get("structuredContent")
                    if not payload and not result.get("isError"):
                        try:
                            payload = json.loads(txt)
                        except ValueError:
                            pass
                    event = {
                        "kind": "tool_result",
                        "call": mid,
                        "original": keyed,
                        "stale": bool(result.get("isError"))
                        and "The displayed question changed. Open a fresh form." in txt,
                        "submitted": False,
                    }
                    if tool == START and keyed and isinstance(payload, dict):
                        result_task = payload.get("task", {})
                        if result_task.get("id") and result_task.get("contextId"):
                            config.update(
                                task=result_task["id"], context=result_task["contextId"]
                            )
                            event["start_task_sha256"] = digest(config["task"])
                            event["context_sha256"] = digest(config["context"])
                    if (
                        isinstance(payload, dict)
                        and tool == CONFIRM
                        and payload.get("action") == "submitted"
                    ):
                        event["submitted"] = keyed and (
                            payload.get("task_id"),
                            payload.get("context_id"),
                        ) == (config["task"], config["context"])
                        event["question_sha256"] = digest(
                            payload.get("question_id", "")
                        )
                        status = payload.get("result", {}).get("task", {})
                        event["artifact_text_digests"] = [
                            digest(part["text"])
                            for artifact in status.get("artifacts", [])
                            for part in artifact.get("parts", [])
                            if "text" in part
                        ]
            if event is not None:
                with (folder / "events.jsonl").open("a") as out:
                    out.write(json.dumps(event, separators=(",", ":")) + "\n")

        def copy(src, target, inbound):
            try:
                for line in src:
                    project(json.loads(line), inbound)
                    target.write(line)
                    target.flush()
            except (OSError, ValueError):
                pass
            finally:
                target.close()

        feeder = threading.Thread(
            target=copy, args=(sys.stdin.buffer, child.stdin, True), daemon=True
        )
        feeder.start()
        copy(child.stdout, sys.stdout.buffer, False)


class TrialFailure(RuntimeError):
    pass


def require(ok, category):
    if not ok:
        raise TrialFailure(category)


@contextmanager
def private_terminal(base, token, config, *, natural=False):
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="hf-native-") as tmp:
        folder = Path(tmp).resolve()
        work = folder / "project"
        work.mkdir()
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        (folder / "case.json").write_text(json.dumps(config))
        events = folder / "events.jsonl"
        events.touch()
        sockets = folder / "sockets"
        sockets.mkdir(mode=0o700)
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(
                ("HANDOFF_", "T3CODE_", "CODEX_THREAD_", "CODEX_SESSION_")
            )
        }
        env.update(
            SCREENDIR=str(sockets),
            LANG="en_US.UTF-8",
            TERM="xterm-256color",
            HANDOFF_AGENT_URL=base,
            HANDOFF_A2A_TOKEN=token,
            HANDOFF_CHOICES_JSON=json.dumps(CHOICES),
        )
        prompt = (
            f"Please use the connected agent for this request: {config['goal']}."
            if natural
            else (
                f"Use a2a_confirm_choice on task_id {config['task']} and context_id {config['context']}. "
                "Wait for the operator's native form. If the tool says its displayed question changed, "
                "immediately open one fresh a2a_confirm_choice on the same task and context; wait again. "
                "When submitted, if the task is still working use a2a_status on that task until completed. "
                "Return the exact lookup ticket from the completed task to the user. Do not guess or use other tools."
            )
        )
        args = codex_args(
            work,
            prompt=prompt,
            server_args=[str(HERE), "wire", str(folder)],
            tools=(START, STATUS, CONFIRM) if natural else (CONFIRM, STATUS),
            notify=[sys.executable, str(HERE), "turn-ended", str(folder)]
            if natural
            else [],
            env_vars=["HANDOFF_AGENT_URL", "HANDOFF_A2A_TOKEN", "HANDOFF_CHOICES_JSON"],
        )
        launcher = folder / "launch.py"
        launcher.write_text(
            "import json,os,sys\na=json.loads(open(sys.argv[1]).read()); os.execv(a[0],a)\n"
        )
        (folder / "cmd").write_text(json.dumps(args))
        rc = folder / "screenrc"
        rc.write_text("startup_message off\ndefscrollback 0\n")

        def screen(*args):
            return subprocess.run(
                ["/usr/bin/screen", "-U", "-c", str(rc), *args],
                env=env,
                cwd=work,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode

        ctl = ("-S", "test-operator", "-p", "0", "-X")

        def frame():
            dest = folder / "view"
            dest.unlink(missing_ok=True)
            require(screen(*ctl, "hardcopy", str(dest)) == 0, "native_terminal_exited")
            for _ in range(20):
                if dest.exists():
                    text = dest.read_text(errors="replace")
                    dest.unlink()
                    return text
                time.sleep(0.01)
            return ""

        def audit():
            return [json.loads(x) for x in events.read_text().splitlines() if x]

        def key(ch):
            allowed = {"j", "k", "\r"}
            if natural:
                allowed.add(config["owner_message"])
            require(ch in allowed, "invalid_operator_key")
            require(screen(*ctl, "stuff", ch) == 0, "private_form_input_failed")

        try:
            require(
                screen(
                    "-dmS",
                    "test-operator",
                    sys.executable,
                    str(launcher),
                    str(folder / "cmd"),
                )
                == 0,
                "private_terminal_launch_failed",
            )
            screen(*ctl, "width", "-w", "135")
            screen(*ctl, "height", "-w", "48")
            yield frame, audit, key
        finally:
            screen("-S", "test-operator", "-X", "quit")


def form_frame(text, expected):
    options = []
    active = None
    for line_no, line in enumerate(text.splitlines(), 1):
        for n, choice in enumerate(CHOICES, 1):
            match = re.fullmatch(r"(.*?)" + str(n) + r"\.\s+" + choice + r"\s*", line)
            if match:
                options.append((choice, line_no))
                # GNU Screen 4's hardcopy maps Codex's › to a colon on this Mac.
                prefix = match[1].strip()
                if prefix in ("›", ":", ">", "❯"):
                    active = choice
    lower = text.lower()
    qualified = (
        expected in text
        and [c for c, _ in options] == CHOICES
        and active is not None
        and "field 1/1" in lower
        and "to submit" in lower
        and "to cancel" in lower
    )
    return {
        "exact_question": expected in text,
        "option_rows": [n for _, n in options],
        "active": active,
        "server_header": "server: handoff" in lower,
        "qualified": qualified,
    }


def open_wire_form(events, number):
    calls = [e for e in events if e["kind"] == "call" and e["tool"] == CONFIRM]
    forms = [e for e in events if e["kind"] == "form"]
    resolutions = [e for e in events if e["kind"] == "operator"]
    return (
        len(calls) == len(forms) == number
        and len(resolutions) == number - 1
        and calls[-1]["original"]
        and forms[-1]["exact_question"]
        and forms[-1]["exact_options"]
        and len({f["id"] for f in forms}) == number
    )


def poll(predicate, category, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.18)
    raise TrialFailure(category)


def run_case(row, base, remote_audit, token):
    tag = secrets.token_hex(8)
    text = f"Choose amber or teal for {tag}."
    call = lambda **kw: asyncio.run(direct(base, token, **kw))
    first = call(text="record-" + tag, mid=str(uuid.uuid4()))
    route = first["id"], first["contextId"]
    q1 = question(first, *route, text)
    row["root_task_sha256"] = digest(route[0])
    row["q1_sha256"] = digest(q1)

    def audit(stage):
        recs = remote_audit({"op": "audit", "tag": tag})
        require(
            len(recs) == 1 and recs[0]["task"] == route[0], "destination_task_mismatch"
        )
        r = recs[0]
        row.setdefault("destination", {})[stage] = {
            "model_calls": r["model_calls"],
            "selections": r["effects"],
            "declined": r["declined"],
            "selected": r["selected"],
        }
        return r

    def pending(stage, q):
        snap = call(task=route[0])
        r = audit(stage)
        require(
            question(snap, *route, text) == q
            and r["model_calls"] == r["effects"] == 0
            and not r["declined"],
            "pending_or_zero_effects_failed_" + stage,
        )

    pending("before", q1)
    config = {"task": route[0], "context": route[1], "question": text}
    with private_terminal(base, token, config) as (frame, wire_events, key):
        try:

            def active(number, desired=None):
                observed = form_frame(frame(), text)
                row["last_form_observation"] = observed
                if (
                    observed["qualified"]
                    and open_wire_form(wire_events(), number)
                    and (desired is None or observed["active"] == desired)
                ):
                    return observed
                return None

            def waitform(number):
                observed = poll(
                    lambda: active(number),
                    "expected_native_form_missing_" + str(number),
                )
                row.setdefault("forms", []).append(observed)

            def choose(number, value):
                before = active(number)
                require(before, "operator_refused_unverified_form")
                if before["active"] != value:
                    key("j" if value == "teal" else "k")
                    poll(
                        lambda: active(number, value),
                        "selection_cursor_did_not_move",
                        timeout=4,
                    )
                require(active(number, value), "operator_refused_unverified_highlight")
                key("\r")

                def match():
                    events = wire_events()
                    forms = [e for e in events if e["kind"] == "form"]
                    return len(forms) >= number and any(
                        e["kind"] == "operator"
                        and e["id"] == forms[number - 1]["id"]
                        and e["action"] == "accept"
                        and e["choice"] == value
                        for e in events
                    )

                poll(match, "missing_native_form_accept")
                row.setdefault("scripted_selections", []).append(value)

            waitform(1)
            current = q1
            value = "amber"
            if row["case"] == "stale_then_current":
                second = call(
                    text="ask again",
                    mid=str(uuid.uuid4()),
                    task=route[0],
                    context=route[1],
                )
                current = question(second, *route, text)
                row["q2_sha256"] = digest(current)
                require(current != q1, "new_question_id_missing")
                row["both_restarted"] = remote_audit({"op": "restart"})["restarted"]
                require(row["both_restarted"], "restart_failed")
                pending("after_restart", current)
                choose(1, "amber")
                poll(
                    lambda: any(
                        e["kind"] == "tool_result" and e["original"] and e["stale"]
                        for e in wire_events()
                    ),
                    "old_form_stale_response_missing",
                )
                pending("after_stale", current)
                waitform(2)
                value = "teal"
                choose(2, value)
            else:
                choose(1, value)
            ready = poll(
                lambda: next(
                    (
                        e
                        for e in wire_events()
                        if e["kind"] == "tool_result" and e["submitted"]
                    ),
                    None,
                ),
                "submitted_response_missing",
            )
            require(
                ready["question_sha256"] == digest(current), "submitted_wrong_question"
            )

            def complete():
                snap = call(task=route[0])
                if snap["status"]["state"] == "TASK_STATE_COMPLETED":
                    return snap

            final = poll(complete, "completed_destination_missing")
            record = audit("final")
            ticket = record[value]
            require(
                record["selected"] == value
                and record["committed"] == ticket
                and not record["declined"]
                and record["model_calls"] == record["effects"] == 1,
                "wrong_destination_commit",
            )
            require(
                artifact_matches(final, route, ticket), "destination_artifact_mismatch"
            )

            def visible():
                for line in frame().splitlines():
                    if ticket in line and not any(
                        mark in line for mark in ("{", "}", '"text"', "Called ")
                    ):
                        return True

            row["ticket_in_native_screen"] = bool(
                poll(visible, "original_native_screen_ticket_missing")
            )
            row["ticket_sha256"] = digest(ticket)
            row["final_artifact_matches"] = True
        finally:
            row["native_mcp_events"] = wire_events()
            audit("at_teardown")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("host")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--remote-binary")
    opts = p.parse_args()
    if opts.output.exists():
        p.error("expected a new output file")
    rows = [
        {"case": c, "passed": False, "status": "registered"}
        for c in ("current", "stale_then_current")
    ]
    report = {
        "registered": 2,
        "assignments": rows,
        "receiver": "qwen2.5:14b-instruct",
        "sender": subprocess.check_output(["codex", "--version"], text=True).strip(),
        "native_model": "gpt-6.2-sol",
        "operator": "scripted, private Codex terminal",
        "connector_sha256": hashlib.sha256(RESTRICTED.read_bytes()).hexdigest(),
        "mac_binary_sha256": hashlib.sha256(opts.binary.read_bytes()).hexdigest(),
    }

    def save():
        tmp = opts.output.with_suffix(".part")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        tmp.replace(opts.output)

    save()
    token = secrets.token_hex(32)
    try:
        with endpoints(opts, token) as (base, audit, remote_sha):
            report["linux_binary_sha256"] = remote_sha
            for row in rows:
                start = time.monotonic()
                try:
                    run_case(row, base, audit, token)
                    row["status"], row["passed"] = "complete", True
                except Exception as exc:  # noqa: BLE001 - preserve every registered trial
                    row["status"] = (
                        str(exc)
                        if isinstance(exc, TrialFailure)
                        else type(exc).__name__
                    )
                finally:
                    row["wall_seconds"] = round(time.monotonic() - start, 3)
                    save()
                    print(row["case"], row["status"], flush=True)
    except Exception as exc:
        report["infrastructure_error"] = type(exc).__name__
        save()
        raise
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "wire":
        wire(Path(sys.argv[2]))
    elif len(sys.argv) == 4 and sys.argv[1] == "turn-ended":
        notification = json.loads(sys.argv[3])
        if notification.get("type") == "agent-turn-complete":
            msg = notification.get("last-assistant-message") or ""
            with (Path(sys.argv[2]) / "events.jsonl").open("a") as f:
                f.write(
                    json.dumps(
                        {
                            "kind": "turn_end",
                            "offered_both": all(c in msg.lower() for c in CHOICES),
                        }
                    )
                    + "\n"
                )
    else:
        sys.exit(main())
