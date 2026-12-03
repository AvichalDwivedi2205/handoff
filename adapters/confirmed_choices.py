# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Scoped MCP connector that submits decisions only after a trusted host form."""

import asyncio
import hashlib
import os
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from google.protobuf.json_format import MessageToDict
from mcp import types
from mcp.server.mcpserver import Context, MCPServer, RequestStateSecurity
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import NoBackChannelError
from pydantic import TypeAdapter
from remote_mcp import (
    WaitSeconds,
    a2a_ask,
    bound_task,
    origin,
    read_status,
    remote,
    submit_message,
    user_message,
)
from remote_picker import (
    Choices,
    advertises_form,
    checked_decision,
    choice_form,
    choice_schema,
    pending_question,
    read_decision,
    supports_form,
    validate_choices,
)

FORM_TTL = 600
STALE = "The displayed question changed. Open a fresh form."


@dataclass
class Form:
    question_id: str
    digest: bytes
    expires: float
    decision: dict | None = None
    attempted: bool = False


@dataclass
class Connector:
    discover: Callable
    choices: tuple[str, ...]
    forms: dict[str, Form] = field(default_factory=dict)

    async def __call__(self, *, require_binding=False):
        return await self.discover(require_binding=require_binding)

    def expire(self):
        now = time.monotonic()
        while self.forms:
            oldest = next(iter(self.forms))
            if self.forms[oldest].expires > now:
                break
            del self.forms[oldest]


@asynccontextmanager
async def setup(app):
    choices = TypeAdapter(Choices).validate_json(os.environ["HANDOFF_CHOICES_JSON"])
    validate_choices(choices)
    async with remote(app) as discover:
        yield Connector(discover, tuple(choices))


server = MCPServer(
    "Handoff confirmed choices",
    lifespan=setup,
    log_level="WARNING",
    request_state_security=RequestStateSecurity.ephemeral(ttl=FORM_TTL),
)


@server.tool()
async def a2a_status(task_id: str, ctx: Context, wait_seconds: WaitSeconds = 0) -> dict:
    """Read an existing remote task and its artifacts. Optionally wait for the next result."""
    return await read_status(task_id, ctx, wait_seconds, start_tool="a2a_start")


def only_args(ctx, allowed):
    # The high-level SDK drops unknown arguments before invoking a Python function.
    # Reject a malformed tool call before it can start a task or open a form.
    args = (ctx.request_context.params or {}).get("arguments") or {}
    if set(args) - allowed:
        raise ToolError("Unexpected tool argument")


@server.tool()
async def a2a_start(
    text: str, message_id: str, ctx: Context, wait_seconds: WaitSeconds = 0
) -> dict[str, object]:
    """Start a new text task. Reuse the same message ID when retrying that initial request."""
    only_args(ctx, {"text", "message_id", "wait_seconds"})
    return await a2a_ask(text, message_id, ctx, wait_seconds)


@server.tool()
async def a2a_confirm_choice(
    task_id: str, context_id: str, ctx: Context
) -> dict[str, object] | types.InputRequiredResult:
    """Show the pending question to the host. Only its accepted form can send an answer. The server supplies the choices."""
    only_args(ctx, {"task_id", "context_id"})
    if not task_id.strip() or not context_id.strip():
        raise ToolError("Both task and context IDs are required")
    session = ctx.request_context.lifespan_context
    session.expire()
    mid = ctx.request_state
    form = None
    if mid is not None or ctx.input_responses is not None:
        form = session.forms.get(mid)
        if form is None:
            raise ToolError("No current host form. Open a fresh form.")
        decision = read_decision(ctx, session.choices)
        if form.decision is not None and form.decision != decision:
            raise ToolError("This form already has a different response.")
        # No await between checking and recording the first host resolution.
        form.decision = decision
    client = await session(require_binding=True)
    snapshot, call = await bound_task(client, task_id, context_id)
    fields = {"task_id": task_id, "context_id": context_id}
    # A receipt may have been lost after commit. If the task advanced, return the
    # observed state without attributing it to this writer or sending a new answer.
    if (
        form
        and form.attempted
        and snapshot.status.message.message_id != form.question_id
    ):
        return {
            **fields,
            "action": "check_task",
            "question_id": form.question_id,
            "message_id": mid,
            "result": {"task": MessageToDict(snapshot)},
        }
    if form and snapshot.status.message.message_id != form.question_id:
        raise ToolError(STALE)
    message = pending_question(snapshot, task_id, context_id)
    fields["question_id"] = message.message_id
    if ctx.protocol_version in {"2025-06-18", "2025-11-25"} and advertises_form(ctx):
        # On handshake-based stdio the host answers during this call. Recheck
        # the exact displayed message before writing under the remote condition.
        try:
            async with asyncio.timeout(FORM_TTL):
                response = await ctx.session.elicit_form(
                    message.parts[0].text,
                    choice_schema(session.choices),
                    related_request_id=ctx.request_context.request_id,
                )
        except NoBackChannelError:
            return {**fields, "action": "unsupported"}
        except TimeoutError as exc:
            raise ToolError("The host form expired. Open a fresh form.") from exc
        decision = checked_decision(response, session.choices)
        if decision["action"] == "accept":
            current, call = await bound_task(client, task_id, context_id)
            if (
                current.status.state != snapshot.status.state
                or current.status.message != message
            ):
                raise ToolError(STALE)
        mid = str(uuid.uuid4())
    elif supports_form(ctx):
        # MCP seals the form ID to this process, tool, arguments and TTL.
        digest = hashlib.sha256(message.SerializeToString(deterministic=True)).digest()
        if form is None:
            mid = str(uuid.uuid4())
            session.forms[mid] = Form(
                message.message_id, digest, time.monotonic() + FORM_TTL
            )
            return choice_form(message.parts[0].text, session.choices, mid)
        if digest != form.digest:
            raise ToolError(STALE)
        if decision["action"] == "accept":
            form.attempted = True
    else:
        return {**fields, "action": "unsupported"}
    if decision["action"] != "accept":
        return {**fields, "action": decision["action"]}
    msg = user_message(decision["choice"], mid, task_id, context_id)
    sent = await submit_message(client, msg, 40, binding=(call, message.message_id))
    return {**fields, "action": "submitted", "message_id": mid, "result": sent}


def main():
    origin(os.environ["HANDOFF_AGENT_URL"])
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
