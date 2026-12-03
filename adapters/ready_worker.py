"""Bounded async execution for Handoff MCP workers. Requires Python 3.11+."""

import asyncio
import json


class ExchangeFailed(Exception):
    """The caller can inspect the cause and replay these exact tool arguments."""

    def __init__(self, completions, capacity):
        self.arguments = {"completions": completions, "capacity": capacity}
        super().__init__("handoff_exchange failed before its response was confirmed")


async def drain_ready(assignments, execute, exchange, *, slots=4):
    """Drain an ordinary claim or recovered successor list, flushing ready answers.

    execute(assignment) returns the answer text. exchange(completions, capacity)
    returns the decoded handoff_exchange result. Both callbacks are async.
    Returns the number of confirmed completions. Unfinished tasks are cancelled
    on exit and their server leases remain subject to expiry.
    """
    if type(slots) is not int or not 1 <= slots <= 4:
        raise ValueError("slots must be an integer from 1 to 4")
    if len(assignments) > slots:
        raise ValueError("initial assignments exceed worker slots")

    running = {}
    confirmed = 0
    try:
        while assignments or running:
            for item in assignments:
                # A replay can return a successor which has since expired or completed.
                if item["state"] != "held":
                    continue
                key = item["claim_id"]
                if key in running:
                    raise ValueError("duplicate active claim")
                running[key] = asyncio.create_task(execute(item))
            if not running:
                break
            await asyncio.wait(running.values(), return_when=asyncio.FIRST_COMPLETED)
            # Preserve insertion order for the immutable exchange manifest.
            answers = [
                {"claim_id": key, "answer": task.result()}
                for key, task in running.items()
                if task.done()
            ]
            capacity = slots - len(running) + len(answers)
            keys = [answer["claim_id"] for answer in answers]
            try:
                result = await exchange(answers, capacity)
                receipts = result["completed"]
                if [r["claim_id"] for r in receipts] != keys or any(
                    r["state"] != "completed" for r in receipts
                ):
                    raise ValueError("exchange returned mismatched completions")
                assignments = result["next"]
                if len(assignments) > capacity:
                    raise ValueError("exchange exceeded the requested capacity")
            except Exception as error:
                raise ExchangeFailed(answers, capacity) from error
            for key in keys:
                del running[key]
            confirmed += len(keys)
        return confirmed
    finally:
        for task in running.values():
            task.cancel()
        await asyncio.gather(*running.values(), return_exceptions=True)


async def work_once(session, execute, *, claim_id, slots=4, wait_seconds=0):
    """Claim from an initialized MCP session and drain available work until idle."""
    if type(slots) is not int or not 1 <= slots <= 4:
        raise ValueError("slots must be an integer from 1 to 4")

    async def call(tool, arguments):
        response = await session.call_tool(tool, arguments)
        if response.is_error:
            raise RuntimeError(response.content[0].text)
        return json.loads(response.content[0].text)

    async def exchange(completions, capacity):
        return await call(
            "handoff_exchange", {"completions": completions, "capacity": capacity}
        )

    first = await call(
        "handoff_claim", {"claim_id": claim_id, "wait_seconds": wait_seconds}
    )
    return await drain_ready([first], execute, exchange, slots=slots)
