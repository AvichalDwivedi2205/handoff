"""Observe an accepted task and HTTP attempts without changing the bridge's decisions."""

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path

import httpx

spec = importlib.util.spec_from_file_location("measured_bridge", sys.argv[1])
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
root = Path(sys.argv[2])
send = httpx.AsyncClient.send
observe = bridge.wait_for_task


async def counted_send(client, request, **kwargs):
    method = (
        json.loads(request.content).get("method")
        if request.method == "POST"
        else "discovery"
    )
    outcome = "incomplete"
    try:
        response = await send(client, request, **kwargs)
        outcome = str(response.status_code)
        return response
    except httpx.RequestError as exc:
        outcome = type(exc).__name__
        raise
    finally:
        with (root / "http.jsonl").open("a") as f:
            print(json.dumps([method, outcome]), file=f)


async def accepted(client, task, seconds):
    if seconds:
        marker = root / "accepted.tmp"
        marker.write_text(task.id)
        marker.replace(root / "accepted")
        async with asyncio.timeout(6):
            while not (root / "continue").exists():
                await asyncio.sleep(0.01)
    return await observe(client, task, seconds)


httpx.AsyncClient.send = counted_send
bridge.wait_for_task = accepted
bridge.origin(os.environ["HANDOFF_AGENT_URL"])
bridge.server.run(transport="stdio")
