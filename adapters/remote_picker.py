# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Optional read-only MCP form for a single A2A recipient's pending question."""

import hashlib
import os
from typing import Annotated

from a2a.types import GetTaskRequest, Role, TaskState
from mcp import types
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field
from remote_mcp import origin, remote

server = MCPServer("Handoff choice", lifespan=remote, log_level="WARNING")
Choice = Annotated[str, Field(strict=True, min_length=1, max_length=128)]
Choices = Annotated[list[Choice], Field(min_length=2, max_length=16)]


def validate_choices(choices):
    if len(set(choices)) != len(choices) or any(
        not item.strip() or not item.isprintable() for item in choices
    ):
        raise ToolError("Choices must be distinct, nonempty, printable strings")


def pending_question(task, task_id, context_id):
    if task.id != task_id or task.context_id != context_id:
        raise ToolError("Task or context mismatch")
    if task.status.state != TaskState.TASK_STATE_INPUT_REQUIRED:
        raise ToolError("The task is not waiting for input")
    message = task.status.message
    if (
        message.role != Role.ROLE_AGENT
        or not message.message_id
        or (message.task_id and message.task_id != task_id)
        or (message.context_id and message.context_id != context_id)
        or len(message.parts) != 1
        or message.parts[0].WhichOneof("content") != "text"
        or not message.parts[0].text.strip()
    ):
        raise ToolError("Expected a single text question bound to this task")
    return message


def advertises_form(ctx):
    capabilities = ctx.client_capabilities
    elicitation = capabilities.elicitation if capabilities else None
    return elicitation is not None and (
        elicitation.form is not None or elicitation.url is None
    )


def supports_form(ctx):
    return bool(
        ctx.protocol_version
        and ctx.protocol_version >= "2026-07-28"
        and advertises_form(ctx)
    )


def choice_schema(choices):
    return {
        "type": "object",
        "properties": {"choice": {"type": "string", "enum": list(choices)}},
        "required": ["choice"],
    }


def choice_form(question, choices, state):
    form = types.ElicitRequestFormParams(
        message=question, requested_schema=choice_schema(choices)
    )
    return types.InputRequiredResult(
        input_requests={"choice": types.ElicitRequest(params=form)},
        request_state=state,
    )


def read_decision(ctx, choices):
    responses = ctx.input_responses or {}
    response = responses.get("choice")
    if set(responses) != {"choice"} or not isinstance(response, types.ElicitResult):
        raise ToolError("Expected one host form response")
    return checked_decision(response, choices)


def checked_decision(response, choices):
    result = {"action": response.action}
    if response.action == "accept":
        content = response.content or {}
        if set(content) != {"choice"} or content["choice"] not in choices:
            raise ToolError("Expected one of the offered choices")
        result["choice"] = content["choice"]
    return result


@server.tool()
async def a2a_pick(
    task_id: str, context_id: str, choices: Choices, ctx: Context
) -> dict[str, str] | types.InputRequiredResult:
    """Ask this MCP host to present a remote agent's pending question with caller-defined choices. Supply known task and context IDs and 2–16 distinct, non-sensitive choices from the calling application. Returns the host's action. Only accept returns a choice. The caller controls any subsequent submission using its original task and context."""
    if not task_id.strip() or not context_id.strip():
        raise ToolError("Both task and context IDs are required")
    validate_choices(choices)
    client = await ctx.request_context.lifespan_context()
    task = await client.get_task(GetTaskRequest(id=task_id))
    message = pending_question(task, task_id, context_id)
    fields = {
        "task_id": task_id,
        "context_id": context_id,
        "question_id": message.message_id,
    }
    if not supports_form(ctx):
        return {**fields, "action": "unsupported"}
    binding = hashlib.sha256(message.SerializeToString(deterministic=True)).hexdigest()
    if ctx.input_responses is None and ctx.request_state is None:
        return choice_form(message.parts[0].text, choices, binding)
    if ctx.request_state != binding:
        raise ToolError("The question or choices have changed. Open a new form.")
    return {**fields, **read_decision(ctx, choices)}


if __name__ == "__main__":
    origin(os.environ["HANDOFF_AGENT_URL"])
    server.run(transport="stdio")
