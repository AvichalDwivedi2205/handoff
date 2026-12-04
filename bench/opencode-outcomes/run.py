"""Run the registered real-device checks against an isolated, prebuilt Linux host."""

import argparse
import json
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path[:0] = [
    str(BENCH / "revision-review/lost-return"),
    str(BENCH / "a2a-serve"),
    str(BENCH / "a2a"),
    str(BENCH),
]
from device import devices
from rpc import exchange


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", required=True)
    p.add_argument("--remote-root", required=True, type=Path)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.out.touch(exist_ok=False)
    rows = []
    remote = args.remote_root
    for mode in ("normal", "unavailable"):
        token = secrets.token_hex(32)
        label = "review-" + uuid.uuid4().hex
        work = remote / label / "workspace"
        subprocess.run(
            [
                "ssh",
                "-T",
                args.host,
                shlex.join(
                    [
                        "python3",
                        str(remote / "destination.py"),
                        str(remote),
                        "setup",
                        label,
                    ]
                ),
            ],
            check=True,
        )

        def prepare(write, work=work, mode=mode):
            write("operation.py", (HERE / "receiver.py").read_text())
            write(
                "reader.py", (BENCH.parent / "adapters/opencode_reader.py").read_text()
            )
            write(
                "params",
                json.dumps(
                    {
                        "work": str(work),
                        "opencode": str(remote / "bin/opencode"),
                        "model": "ollama/"
                        + (
                            "qwen2.5:14b-instruct"
                            if mode == "normal"
                            else "missing-handoff-test-model"
                        ),
                    }
                ),
            )

        with (
            tempfile.TemporaryDirectory(dir="/tmp", prefix="hwr-") as tmp,
            devices(
                args.host,
                args.binary.resolve(),
                Path(tmp),
                token,
                prepare_receiver=prepare,
                remote_binary=remote / "target/release/handoff",
            ) as dev,
        ):
            paused = None
            for case in (
                ("present", "missing", "corrected")
                if mode == "normal"
                else ("unavailable",)
            ):
                row = {"case": case}
                rows.append(row)
                try:
                    name = "absent.txt" if case == "missing" else "receipt.txt"
                    msg = {
                        "messageId": str(uuid.uuid4()),
                        "role": "ROLE_USER",
                        "parts": [
                            {
                                "text": f"Use the read tool on {name} in this workspace and return the exact contents. Read only that file."
                            }
                        ],
                    }
                    if case == "corrected":
                        if paused is None:
                            raise ValueError("prior task did not pause")
                        msg["taskId"] = paused

                    def call(method, params, token=token):
                        return exchange(dev["url"] + "/a2a", token, method, params)

                    dev["remote"](
                        shlex.join(["rm", "-f", "--", str(dev["root"] / "trace.jsonl")])
                    )
                    task = call(
                        "SendMessage",
                        {"message": msg, "configuration": {"returnImmediately": True}},
                    )["task"]
                    ident = task["id"]
                    row.update(task_id=ident, submitted=task["status"]["state"])
                    link = dev["link"]
                    link.stop()
                    row["disconnected"] = link.probe() != 0
                    link.start()
                    until = time.monotonic() + 180
                    while time.monotonic() < until:
                        task = call("GetTask", {"id": ident, "historyLength": 0})
                        if task["status"]["state"] not in {
                            "TASK_STATE_SUBMITTED",
                            "TASK_STATE_WORKING",
                        }:
                            break
                        time.sleep(0.2)
                    again = call("GetTask", {"id": ident, "historyLength": 0})
                    state = task["status"]["state"].removeprefix("TASK_STATE_")
                    row.update(
                        state=state,
                        stable=(task == again and task["id"] == ident),
                        artifacts=[
                            part["text"]
                            for art in task.get("artifacts", [])
                            for part in art["parts"]
                        ],
                        message=[
                            part["text"]
                            for part in task["status"]
                            .get("message", {})
                            .get("parts", [])
                        ],
                    )
                    row["observer"] = dev["command"]("observe")
                    if case == "missing" and state == "INPUT_REQUIRED":
                        paused = ident
                except (
                    OSError,
                    ValueError,
                    RuntimeError,
                    subprocess.SubprocessError,
                ) as exc:
                    row["error"] = type(exc).__name__
                finally:
                    args.out.write_text(json.dumps(rows, indent=2) + "\n")
                    print(case, row.get("state"), row.get("error"), flush=True)


if __name__ == "__main__":
    main()
