"""Streamable HTTP MCP client and Linux fixture for Toli's published worker tools."""

import itertools
import json
import os
import sqlite3
import sys
import urllib.request
from pathlib import Path


class Agent:
    def __init__(self, url):
        self.url = url
        self.ids = itertools.count(1)
        self.headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        handshake = self.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "physical-device-fixture", "version": "1"},
            },
        )
        self.headers["MCP-Protocol-Version"] = handshake["protocolVersion"]
        self.request("notifications/initialized", {}, notify=True)

    def request(self, method, params, *, notify=False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            msg["id"] = next(self.ids)
        req = urllib.request.Request(
            self.url, data=json.dumps(msg).encode(), headers=self.headers
        )
        with urllib.request.urlopen(req, timeout=50) as resp:
            if token := resp.headers.get("MCP-Session-Id"):
                self.headers["MCP-Session-Id"] = token
            if notify:
                return
            if resp.headers.get_content_type() == "text/event-stream":
                for line in resp:
                    if line.startswith(b"data:"):
                        data = json.loads(line[5:])
                        if data.get("id") == msg["id"]:
                            break
                else:
                    raise RuntimeError("missing MCP response")
            else:
                data = json.load(resp)
        if data.get("id") != msg["id"] or "result" not in data:
            raise RuntimeError("MCP request failed: " + method)
        return data["result"]

    def tool(self, name, **kwargs):
        result = self.request("tools/call", {"name": name, "arguments": kwargs})
        if result.get("isError"):
            raise RuntimeError("MCP tool error: " + name)
        if "structuredContent" in result:
            return result["structuredContent"]
        return json.loads(result["content"][0]["text"])


def worker(directory):
    from clarification_worker import answer

    agent = Agent((directory / "agent-url").read_text())
    agent.tool("list_peers")
    with sqlite3.connect(directory / "records.db") as db:
        db.row_factory = sqlite3.Row
        db.executescript(
            """CREATE TABLE records(task TEXT PRIMARY KEY,tag TEXT NOT NULL,amber TEXT NOT NULL,
            teal TEXT NOT NULL,selected TEXT,answer TEXT,declined INTEGER NOT NULL DEFAULT 0,
            model_calls INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE selections(task TEXT PRIMARY KEY,value TEXT NOT NULL);"""
        )
        print(f"ready {os.getpid()}", flush=True)
        while True:
            for task in agent.tool("list_available_tasks", wait_seconds=1)["tasks"]:
                tid = task["task_id"]
                request = agent.tool("accept_task", task_id=tid)["request"]
                question = answer(db, {"request_id": tid, "message": {"goal": request}})
                owner = agent.tool(
                    "update_task",
                    task_id=tid,
                    state="input-required",
                    message=question["answer"],
                    wait_seconds=45,
                ).get("answer")
                if not owner:
                    # The timer is only for preventing a wedged fixture from claiming more work.
                    continue
                application = {"goal": owner["text"], "continuation": {"task": tid}}
                result = answer(db, {"request_id": tid, "message": application})
                agent.tool(
                    "update_task",
                    task_id=tid,
                    state="completed",
                    artifacts=[{"name": "answer", "text": result["answer"]}],
                )


if __name__ == "__main__":
    worker(Path(sys.argv[1]))
