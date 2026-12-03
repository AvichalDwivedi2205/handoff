# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Score a Go SDK client and Python SDK control against the same real remote worker."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import subprocess
import sys
import uuid
from importlib.metadata import version
from pathlib import Path

import httpx
from a2a.client import A2ACardResolver
from a2a.client.transports.jsonrpc import JsonRpcTransport
from a2a.types import GetTaskRequest, SendMessageRequest, SubscribeToTaskRequest
from a2a.utils.errors import UnsupportedOperationError
from google.protobuf.json_format import MessageToDict, ParseDict

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from clarification_handoff import endpoints


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def control(base, token, tag, row):
    def request(text, *, task=None):
        msg = {
            "messageId": str(uuid.uuid4()),
            "role": "ROLE_USER",
            "parts": [{"text": text}],
        }
        if task:
            msg.update(taskId=task["id"], contextId=task["contextId"])
        return ParseDict(
            {"message": msg, "configuration": {"returnImmediately": not bool(task)}},
            SendMessageRequest(),
        )

    async def observe(stream, root, kinds):
        task = None
        async for event in stream:
            body = MessageToDict(event)
            if "task" in body:
                assert task is None
                task = body["task"]
                assert (task["id"], task["contextId"]) == (
                    root["id"],
                    root["contextId"],
                )
                kinds.append("task")
            else:
                assert task is not None
                (delta,) = body.values()
                assert (delta["taskId"], delta["contextId"]) == (
                    root["id"],
                    root["contextId"],
                )
                if "statusUpdate" in body:
                    task["status"] = delta["status"]
                    kinds.append("status")
                else:
                    assert "artifactUpdate" in body and delta["lastChunk"]
                    task.setdefault("artifacts", []).append(delta["artifact"])
                    kinds.append("artifact")
        assert task is not None
        return task

    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + token, "A2A-Version": "1.0"},
        trust_env=False,
        timeout=30,
    ) as http:
        row["stage"] = "discovery"
        card = await A2ACardResolver(http, base).get_agent_card()
        (interface,) = MessageToDict(card)["supportedInterfaces"]
        assert (
            interface
            == {
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
                "url": base + "/a2a",
            }
            and card.capabilities.streaming
        )
        client = JsonRpcTransport(http, card, interface["url"], is_shared_httpx=True)
        row["stage"] = "initial_send"
        initial = MessageToDict(await client.send_message(request("record-" + tag)))[
            "task"
        ]
        root = row["task"] = initial["id"]
        sub = SubscribeToTaskRequest(id=root)
        row["stage"] = "subscribe_question"
        first = await observe(client.subscribe(sub), initial, row["question_events"])
        assert first["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        assert first["status"]["message"]["parts"] == [
            {"text": f"Choose amber or teal for {tag}."}
        ]
        row["stage"] = "stream_followup"
        final = await observe(
            client.send_message_streaming(request("teal", task=initial)),
            initial,
            row["answer_events"],
        )
        assert row["answer_events"] in (["task"], ["task", "artifact", "status"])
        assert final["status"]["state"] == "TASK_STATE_COMPLETED"
        row["stage"] = "get"
        stored = MessageToDict(await client.get_task(GetTaskRequest(id=root)))
        for key in ("id", "contextId", "status", "artifacts"):
            assert stored[key] == final[key]
        (part,) = final["artifacts"][0]["parts"]
        row["receipt"] = part["text"]
        row["stage"] = "subscribe_terminal"
        try:
            await anext(client.subscribe(sub))
        except UnsupportedOperationError:
            row["typed_terminal_error"] = True
        else:
            raise AssertionError("unexpected terminal subscription")
        row["stage"] = "complete"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--go", type=Path, required=True)
    p.add_argument(
        "--binary", type=Path, default=HERE.parents[2] / "target/release/handoff"
    )
    p.add_argument("--remote-binary")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    if opts.output.exists():
        p.error("use a new output path")
    built = subprocess.check_output(
        [opts.go.resolve(), "version", "-m", opts.client.resolve()], text=True
    )
    deps = [
        line.strip() for line in built.splitlines() if line.strip().startswith("dep\t")
    ]
    if not built.splitlines()[0].endswith("go1.27.4") or not any(
        "github.com/a2aproject/a2a-go/v2\tv2.9.0\t" in dep for dep in deps
    ):
        p.error("Go toolchain/SDK requires the preregistered versions")
    report = {
        "sdk_commit": "c746bfd5e4db3806d423d0cea15dbf0919f9bbfa",
        "go_compiler": "go1.27.4",
        "go_build_dependencies": deps,
        "python_sdk": version("a2a-sdk"),
        "go_client_sha256": sha(opts.client),
        "mac_gateway_sha256": sha(opts.binary),
        "receiver_source_sha256": sha(HERE.parent / "clarification_worker.py"),
        "fixture_sha256": {
            f: sha(HERE / f)
            for f in ("main.go", "go.mod", "go.sum", "plan.md", "run.py")
        },
        "arms": [],
    }

    def save():
        opts.output.write_text(json.dumps(report, indent=2) + "\n")

    token = secrets.token_hex(32)
    save()
    with endpoints(opts, token) as (base, audit, linux_sha):
        report["linux_binary_sha256"] = linux_sha
        for arm in ("go", "python"):
            row = {
                "arm": arm,
                "stage": "initialization",
                "passed": False,
                "question_events": [],
                "answer_events": [],
            }
            tag = secrets.token_hex(8)
            try:
                if arm == "go":
                    wire = subprocess.check_output(
                        [opts.client.resolve()],
                        text=True,
                        timeout=50,
                        env={
                            **os.environ,
                            "HANDOFF_AGENT_URL": base,
                            "HANDOFF_A2A_TOKEN": token,
                            "FIXTURE_TAG": tag,
                        },
                    )
                    observation = json.loads(wire)
                    if token in repr(observation):
                        raise RuntimeError("client included credential in result")
                    row.update(observation)
                else:
                    asyncio.run(asyncio.wait_for(control(base, token, tag, row), 45))
                if row["stage"] == "complete":
                    records = audit({"op": "audit", "tag": tag})
                    row["application_rows"] = len(records)
                    (record,) = records
                    row.update(
                        ledger_root_matches=row["task"] == record["task"],
                        choice_matches=record["selected"] == "teal",
                        receipt_matches=row["receipt"]
                        == record["teal"]
                        == record["committed"],
                        model_calls=record["model_calls"],
                        committed_selections=record["effects"],
                    )
                    row["passed"] = all(
                        (
                            row["typed_terminal_error"],
                            row["ledger_root_matches"],
                            row["choice_matches"],
                            row["receipt_matches"],
                            row["model_calls"] == row["committed_selections"] == 1,
                        )
                    )
            except Exception as exc:
                row["error"] = type(exc).__name__
            finally:
                row.pop("task", None)
                row.pop("receipt", None)
                report["arms"].append(row)
                save()
                print(
                    arm, row["stage"], row["passed"], row.get("error", ""), flush=True
                )


if __name__ == "__main__":
    main()
