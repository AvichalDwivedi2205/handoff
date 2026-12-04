"""VM-resident scoped agent session. Only its tool interface and task are supplied."""

import asyncio
import json
import sys
import uuid
from inference import infer
from mcp import Client, StdioServerParameters


async def requester(conf, arm, task, session_id, scoped=False):
    session = []

    def emit(message):
        session.append(message)
        print(json.dumps({"session": session_id, "message": message}), flush=True)

    prompt = f"Run the subtotal test for project {task['project']} at Git commit {task['revision']} on the other machine. Return its verdict, actual commit, exit code and verification code."
    emit({"user": prompt})
    args = await asyncio.to_thread(
        infer, "scoped_request" if scoped else "request", prompt
    )
    emit({"selected": args})
    if set(args) != {"project", "revision", "test"}:
        raise ValueError("invalid tool arguments")
    if scoped and args["test"] != "subtotal":
        raise ValueError("unregistered test")
    async with Client(StdioServerParameters(**conf)) as client:
        name = "a2a_ask" if arm == "handoff" else "run_checkout_test"
        assert name in {t.name for t in (await client.list_tools()).tools}
        if arm == "handoff":
            args = {
                "text": "test {project} {revision} {test}".format(**args),
                "message_id": str(uuid.uuid4()),
                "wait_seconds": 45,
            }
        reply = await client.call_tool(name, args)
        if reply.is_error:
            raise ValueError("tool returned error")
        raw = reply.structured_content or json.loads(reply.content[0].text)
        if arm == "handoff":
            task = raw["task"]
            if task["status"]["state"] != "TASK_STATE_COMPLETED":
                raise ValueError("no terminal task result")
            raw = json.loads(task["artifacts"][0]["parts"][0]["text"])
        emit({"tool": raw})
        final = await asyncio.to_thread(infer, "report", json.dumps(session))
        emit({"assistant": final})
        return final


if __name__ == "__main__":
    asyncio.run(requester(**json.load(sys.stdin)))
