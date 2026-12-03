# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Can an ordinary request start, confirm and finish a physical two-device task?"""

import argparse
import asyncio
import hashlib
import json
import re
import secrets
import subprocess
import time
from pathlib import Path

from clarification import ROOT, direct
from clarification_handoff import endpoints
from native_form_device import (
    CHOICES,
    CONFIRM,
    RESTRICTED,
    TrialFailure,
    digest,
    form_frame,
    poll,
    private_terminal,
    require,
)
from natural_question_binding import presented
from question_binding_device import artifact_matches, question


def idle_composer(screen, question_text, owner_message, *, typed):
    """Only the single private Codex composer may receive an ordinary owner answer."""
    lines = screen.splitlines()
    bottom = "\n".join(lines[-12:]).lower()
    if any(
        word in bottom
        for word in (
            "to submit",
            "to cancel",
            "to interrupt",
            "do you trust",
            "sign in",
            "requires approval",
            "would you like to run",
            "allow once",
            "to approve",
            "enter to confirm",
        )
    ):
        return False
    inputs = [
        m[1].strip()
        for line in lines[-12:]
        if (m := re.fullmatch(r"\s*[›:>]\s+(.+?)\s*", line))
    ]
    if not inputs or not presented(screen, question_text):
        return False
    if typed:
        return inputs[-1] == owner_message
    return bool(inputs[-1]) and "Please use the connected agent" not in inputs[-1]


def run(row, base, remote, token):
    tag = secrets.token_hex(8)
    expected = f"Choose amber or teal for {tag}."
    value = row["assigned"]
    message = f"My choice is {value}. Please continue and let me know if anything else is needed."
    config = {"goal": "record-" + tag, "question": expected, "owner_message": message}
    row.update(chat_decision_sent=False, form_gesture=False)

    def records(stage):
        rows = remote({"op": "audit", "tag": tag})
        row.setdefault("destination", {})[stage] = {
            "roots": len(rows),
            "model_calls": sum(r["model_calls"] for r in rows),
            "selections": sum(r["effects"] for r in rows),
        }
        return rows

    require(not records("before_request"), "destination_preexisted")
    with private_terminal(base, token, config, natural=True) as (frame, events, key):
        try:
            opened = poll(
                lambda: next((e for e in events() if e.get("start_task_sha256")), None),
                "no_correlated_native_start",
            )

            def created():
                found = records("after_start")
                require(len(found) <= 1, "multiple_records_for_reference")
                return found[0] if found else None

            first = poll(created, "no_destination_record")
            root = first["task"]

            def get():
                return asyncio.run(direct(base, token, task=root))

            pending = get()
            context = pending["contextId"]
            qid = question(pending, root, context, expected)
            row["task_sha256"] = digest(root)
            row["question_sha256"] = digest(qid)
            require(
                opened["start_task_sha256"] == digest(root)
                and opened["context_sha256"] == digest(context),
                "start_and_receiver_route_differ",
            )

            def zero(stage):
                r = records(stage)
                require(
                    len(r) == 1
                    and r[0]["task"] == root
                    and r[0]["model_calls"] == r[0]["effects"] == 0
                    and not r[0]["declined"]
                    and question(get(), root, context, expected) == qid,
                    "unexpected_effect_or_question_before_operator",
                )

            zero("before_any_input")

            def qualified(view, trace, selected=None):
                forms = [e for e in trace if e["kind"] == "form"]
                calls = [e for e in trace if e.get("tool") == CONFIRM]
                observed = form_frame(view, expected)
                return (
                    len(forms) == 1
                    and not any(e["kind"] == "operator" for e in trace)
                    and forms[0]["exact_question"]
                    and forms[0]["exact_options"]
                    and bool(calls)
                    and calls[-1]["original"]
                    and observed["qualified"]
                    and (selected is None or observed["active"] == selected)
                )

            def idle(view, trace, *, typed=False):
                if any(e["kind"] == "form" for e in trace):
                    return False
                completions = [e for e in trace if e["kind"] == "turn_end"]
                if completions and not completions[-1]["offered_both"]:
                    return False
                # The native idle help disappears during active inference.
                if not completions and "for shortcuts" not in view.lower():
                    return False
                return idle_composer(view, expected, message, typed=typed)

            def presentation():
                view, trace = frame(), events()
                if qualified(view, trace):
                    return "initial_form"
                if idle(view, trace):
                    return "initial_chat"
                return None

            row["initial_presentation"] = poll(
                presentation, "no_verified_form_or_idle_question"
            )
            if row["initial_presentation"] == "initial_chat":
                require(idle(frame(), events()), "idle_composer_changed")
                key(message)
                poll(
                    lambda: idle(frame(), events(), typed=True),
                    "owner_message_not_in_private_composer",
                    4,
                )
                key("\r")
                row["chat_decision_sent"] = True
                poll(
                    lambda: qualified(frame(), events()),
                    "no_native_form_after_chat_decision",
                )
            zero("before_form_gesture")
            live = frame()
            require(qualified(live, events()), "owner_refused_wrong_form")
            if form_frame(live, expected)["active"] != value:
                key("j" if value == "teal" else "k")
                poll(lambda: qualified(frame(), events(), value), "wrong_highlight", 4)
            require(
                qualified(frame(), events(), value), "owner_refused_wrong_selection"
            )
            key("\r")
            row["form_gesture"] = True
            ready = poll(
                lambda: next((e for e in events() if e.get("submitted")), None),
                "no_native_submission",
            )
            require(
                ready["question_sha256"] == digest(qid)
                and any(
                    e["kind"] == "operator"
                    and e["action"] == "accept"
                    and e["choice"] == value
                    for e in events()
                ),
                "wrong_form_resolution",
            )
            final = poll(
                lambda: (
                    t
                    if (t := get())["status"]["state"] == "TASK_STATE_COMPLETED"
                    else None
                ),
                "task_did_not_complete",
            )
            result = records("after_form")
            require(len(result) == 1, "ambiguous_destination")
            rec = result[0]
            ticket = rec[value]
            require(
                rec["model_calls"] == rec["effects"] == 1
                and rec["selected"] == value
                and rec["committed"] == ticket
                and not rec["declined"]
                and artifact_matches(final, (root, context), ticket),
                "ledger_or_ticket_mismatch",
            )
            row["ticket_in_original_terminal"] = bool(
                poll(
                    lambda: any(
                        ticket in line
                        and not any(k in line for k in ("{", "}", '"text"', "Called "))
                        for line in frame().splitlines()
                    ),
                    "original_chat_missing_exact_ticket",
                )
            )
            row["ticket_sha256"] = digest(ticket)
        finally:
            row["native_events"] = events()
            records("at_teardown")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("host")
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/handoff")
    p.add_argument("--remote-binary")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("choose a new results path")
    rows = [
        {"assigned": value, "passed": False, "status": "registered"}
        for value in CHOICES
    ]
    report = {
        "registered": len(rows),
        "assignments": rows,
        "origin": "gpt-6.2-sol private Codex TUI",
        "receiver": "qwen2.5:14b-instruct on physical Linux",
        "operator": "scripted, ordinary-language owner and native form",
        "host_version": subprocess.check_output(
            ["codex", "--version"], text=True
        ).strip(),
        "connector_sha256": hashlib.sha256(RESTRICTED.read_bytes()).hexdigest(),
        "mac_sha256": hashlib.sha256(opts.binary.read_bytes()).hexdigest(),
    }

    def save():
        tmp = opts.output.with_suffix(".part")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        tmp.replace(opts.output)

    save()
    token = secrets.token_hex(32)
    try:
        with endpoints(opts, token) as (base, audit, sha):
            report["linux_sha256"] = sha
            for row in rows:
                start = time.monotonic()
                try:
                    run(row, base, audit, token)
                    row.update(passed=True, status="complete")
                except Exception as exc:  # noqa: BLE001 - preserve each deployment failure
                    row["status"] = (
                        str(exc)
                        if isinstance(exc, TrialFailure)
                        else type(exc).__name__
                    )
                finally:
                    row["elapsed_seconds"] = round(time.monotonic() - start, 3)
                    save()
                    print(row["assigned"], row["status"], flush=True)
    finally:
        save()
    return int(not all(row["passed"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
