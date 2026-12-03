# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Connect a stdio MCP host to one operator-selected A2A agent."""

import argparse
import asyncio
import ipaddress
import json
import logging
import os
import re
import time
from collections.abc import Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, replace
from email.utils import parsedate_to_datetime
from functools import partial
from typing import Annotated
from urllib.parse import urlsplit
from urllib.request import parse_http_list

import httpx
from a2a.client import A2ACardResolver, ClientCallContext, ClientConfig, ClientFactory
from a2a.client.card_resolver import parse_agent_card
from a2a.client.errors import A2AClientError, A2AClientTimeoutError
from a2a.types import (
    GetTaskRequest,
    Message,
    Part,
    Role,
    SendMessageRequest,
    SubscribeToTaskRequest,
    TaskState,
)
from a2a.utils.errors import (
    InvalidParamsError,
    MethodNotFoundError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from google.protobuf.json_format import MessageToDict, ParseError
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

QUESTION_BINDING = "https://github.com/AvichalDwivedi2205/handoff/blob/main/extensions/question-binding-v1.md"
ExpectedQuestion = Annotated[
    str,
    Field(
        min_length=1,
        max_length=512,
        description="The status.message.messageId the user answered. Requires an endpoint advertising question binding. A stale answer is rejected.",
    ),
]
WaitSeconds = Annotated[int, Field(strict=True, ge=0, le=45)]
HistoryLength = Annotated[
    int,
    Field(
        strict=True,
        ge=0,
        le=2_147_483_647,
        description="Maximum recent messages to return. Zero omits history. Omit to use the agent's default.",
    ),
]
PENDING = (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING)
INTERRUPTED = (
    httpx.NetworkError,
    httpx.RemoteProtocolError,
    httpx.TimeoutException,
    A2AClientTimeoutError,
)


@dataclass(frozen=True)
class AgentOperations:
    send_message: Callable
    get_task: Callable
    subscribe: Callable | None
    stream_send: Callable | None = None
    input_guide: str | None = None
    skill_status: str = "unselected"


def origin(url):
    parsed = urlsplit(url)
    if (
        parsed.username is not None
        or parsed.password is not None
        or not parsed.hostname
    ):
        raise ValueError(
            "An absolute agent URL without embedded credentials is required"
        )
    try:
        local = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        local = parsed.hostname == "localhost"
    if parsed.scheme != "https" and not (local and parsed.scheme == "http"):
        raise ValueError("Use HTTPS or an HTTP loopback tunnel")
    return (
        parsed.scheme,
        parsed.hostname,
        parsed.port or (443 if parsed.scheme == "https" else 80),
    )


def skill_hint(card, skill_id):
    if not skill_id:
        return None, "unselected"
    matches = [skill for skill in card.skills if skill.id == skill_id]
    if not matches:
        return None, "missing"
    if len(matches) > 1:
        return None, "ambiguous"
    skill = matches[0]
    if not skill.description.strip():
        return None, "empty_description"
    guide = {
        "id": skill.id,
        "description": skill.description,
        "examples": list(skill.examples[:4]),
    }
    if sum(map(len, (skill.id, skill.description, *guide["examples"]))) > 4096:
        return None, "too_large"
    encoded = json.dumps(guide, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 4096:
        return None, "too_large"
    return (
        "Selected A2A skill (application-supplied input documentation): " + encoded,
        "selected",
    )


async def describe_selected_skill(ctx, call_next):
    result = await call_next(ctx)
    if ctx.method != "tools/list" or not os.environ.get("HANDOFF_A2A_SKILL_ID"):
        return result
    try:
        async with asyncio.timeout(2):
            client = await ctx.lifespan_context(refresh_skill=True)
    except (
        A2AClientError,
        ValueError,
        ParseError,
        RecursionError,
        httpx.HTTPError,
        TimeoutError,
    ):
        # Discovery of the local tools also works when the remote agent is offline.
        return result
    if client.input_guide:
        if not isinstance(result, dict):
            result = result.model_dump(by_alias=True, exclude_none=True)
        for tool in result["tools"]:
            if tool["name"] == "a2a_ask":
                tool["description"] += "\n\n" + client.input_guide
    return result


@dataclass
class Discovery:
    operations: AgentOperations
    extensions: set[str]
    headers: httpx.Headers
    fresh_until: float | None


def fresh_seconds(headers, response, started):
    """A private per-bridge cache. Only explicitly dated representations stay fresh."""
    directives = [d.lower() for d in parse_http_list(headers.get("cache-control", ""))]
    names = {d.partition("=")[0].strip() for d in directives}
    # Unknown representation selectors are safer to refetch. Keep no validators either.
    if "no-store" in names or headers.get("vary"):
        return None
    if "no-cache" in names:
        return 0
    now = time.time()
    try:
        age = response.headers.get("age", "0")
        if not age.isascii() or not age.isdigit():
            return 0
        dated = response.headers.get("date")
        date = parsedate_to_datetime(dated).timestamp() if dated else now
        current_age = max(0, now - date, int(age) + time.monotonic() - started)
        ages = [
            d.partition("=")[2].strip().strip('"')
            for d in directives
            if d.partition("=")[0].strip() == "max-age"
        ]
        if ages:
            if len(ages) != 1 or not ages[0].isascii() or not ages[0].isdigit():
                return 0
            lifetime = int(ages[0])
        elif "expires" in headers:
            lifetime = parsedate_to_datetime(headers["expires"]).timestamp() - date
        else:
            return 0
        return max(0, min(300, lifetime - current_age))
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


@asynccontextmanager
async def remote(_server, *, allow_stream_send=False):
    base = os.environ["HANDOFF_AGENT_URL"]
    trusted = origin(base)
    token = os.environ.get("HANDOFF_A2A_TOKEN")

    async def check_destination(request):
        if origin(str(request.url)) != trusted:
            raise ValueError(
                "Discovered interface is outside the configured agent origin"
            )
        if token:
            request.headers["authorization"] = f"Bearer {token}"

    async def check_activation(response):
        if (
            response.request.headers.get("a2a-extensions") == QUESTION_BINDING
            and response.is_success
        ):
            active = (
                uri.strip()
                for uri in response.headers.get("a2a-extensions", "").split(",")
            )
            if QUESTION_BINDING not in active:
                raise ToolError(
                    "Endpoint did not acknowledge question binding. Read the original task before retrying the identical guarded message."
                )

    async with httpx.AsyncClient(
        event_hooks={"request": [check_destination], "response": [check_activation]},
        follow_redirects=False,
        trust_env=False,
        timeout=30,
    ) as http:
        config = ClientConfig(
            streaming=False,
            polling=True,
            httpx_client=http,
            accepted_output_modes=["text/plain"],
            supported_protocol_bindings=["JSONRPC", "HTTP+JSON"],
        )
        resolver = A2ACardResolver(http, base)
        card_url = f"{resolver.base_url}/{resolver.agent_card_path}"
        selected = os.environ.get("HANDOFF_A2A_SKILL_ID")
        cached = None
        lock = asyncio.Lock()

        def operations(card):
            unary = ClientFactory(config).create(card)
            # The SDK changes the send operation when streaming is enabled.
            subscribe = stream_send = None
            if card.capabilities.streaming:
                stream = ClientFactory(replace(config, streaming=True)).create(card)
                subscribe = stream.subscribe
                if allow_stream_send:
                    stream_send = stream.send_message
            guide, skill_status = skill_hint(card, selected)
            return AgentOperations(
                unary.send_message,
                unary.get_task,
                subscribe,
                stream_send,
                guide,
                skill_status,
            )

        async def fetch(previous):
            if not selected:
                card = await resolver.get_agent_card()
                return Discovery(
                    operations(card),
                    {e.uri for e in card.capabilities.extensions},
                    httpx.Headers(),
                    float("inf"),
                )

            conditional = {}
            if previous:
                tag = previous.headers.get("etag", "")
                # Sending a wildcard or list would validate a different representation.
                if re.fullmatch(r'(?:W/)?"[!#-~]*"', tag):
                    conditional["If-None-Match"] = tag
                elif modified := previous.headers.get("last-modified"):
                    try:
                        if parsedate_to_datetime(modified).timestamp() <= time.time():
                            conditional["If-Modified-Since"] = modified
                    except (ValueError, TypeError, OverflowError, OSError):
                        pass
            started = time.monotonic()
            response = await http.get(card_url, headers=conditional)
            if response.status_code == 304 and conditional:
                state = previous
                headers = state.headers.copy()
                tag = response.headers.get("etag")
                if (
                    tag
                    and "If-None-Match" in conditional
                    and (
                        tag.removeprefix("W/")
                        != conditional["If-None-Match"].removeprefix("W/")
                    )
                ):
                    raise ValueError("Agent card validator changed on a 304")
            else:
                response.raise_for_status()
                if response.status_code != 200:
                    raise ValueError("Expected a complete agent card")
                card = parse_agent_card(response.json())
                headers = httpx.Headers()
                state = Discovery(
                    operations(card),
                    {e.uri for e in card.capabilities.extensions},
                    headers,
                    None,
                )
            for name in ("etag", "last-modified", "cache-control", "expires", "vary"):
                if name in response.headers:
                    headers[name] = response.headers[name]
            ttl = fresh_seconds(headers, response, started)
            return replace(
                state,
                headers=headers,
                fresh_until=None if ttl is None else time.monotonic() + ttl,
            )

        async def discover(*, require_binding=False, refresh_skill=False):
            nonlocal cached
            before_lock = cached
            async with lock:
                state = cached
                # Overlapping list requests can use the representation just validated by a peer.
                if state is None or (
                    refresh_skill
                    and state is before_lock
                    and time.monotonic() >= state.fresh_until
                ):
                    cached = None  # Failed or cancelled lookups cannot resurrect the old guide.
                    state = await fetch(state)
                    if state.fresh_until is not None:
                        cached = state
                if require_binding and QUESTION_BINDING not in state.extensions:
                    raise ToolError(
                        "This endpoint does not advertise question binding. The guarded decision was not sent."
                    )
                return state.operations

        yield discover


def check_route(returned_id, returned_context, task_id, context_id):
    if returned_id != task_id or returned_context != context_id:
        raise ValueError("Agent changed the task or context during the wait")


@asynccontextmanager
async def tolerate_interruption():
    try:
        yield
    except INTERRUPTED:
        pass
    except A2AClientError as error:
        # The transport wraps HTTPX connection failures in the SDK's base error.
        if not isinstance(error.__cause__, INTERRUPTED):
            raise


async def observe_task_events(stream, task, deadline):
    """Read anchored task updates. The caller owns the stream and closes it."""
    task_id, context_id = task.id, task.context_id
    try:
        async with asyncio.timeout_at(deadline), tolerate_interruption():
            async for event in stream:
                kind = event.WhichOneof("payload")
                if kind == "task":
                    updated = event.task
                    check_route(updated.id, updated.context_id, task_id, context_id)
                    task = updated
                    if task.status.state not in PENDING:
                        return task, "full_snapshot"
                elif kind in ("status_update", "artifact_update"):
                    updated = getattr(event, kind)
                    check_route(
                        updated.task_id, updated.context_id, task_id, context_id
                    )
                    if kind == "status_update" and updated.status.state not in PENDING:
                        return task, "final_delta"
                else:
                    raise ValueError("Unexpected event on the task subscription")
    except TimeoutError:
        return task, "deadline"
    return task, "interrupted"


async def observe_subscription(client, task, deadline):
    try:
        async with aclosing(
            client.subscribe(SubscribeToTaskRequest(id=task.id))
        ) as stream:
            return await observe_task_events(stream, task, deadline)
    except (UnsupportedOperationError, MethodNotFoundError):
        return task, "unsupported"


async def read_current(client, task, history_length=None):
    async with tolerate_interruption():
        updated = await client.get_task(
            GetTaskRequest(id=task.id, history_length=history_length)
        )
        check_route(updated.id, updated.context_id, task.id, task.context_id)
        return updated
    return None


async def wait_for_task(client, task, seconds, *, history_length=None):
    """Return complete snapshots and bound every optional read to a single deadline."""
    if not seconds or task.status.state not in PENDING:
        return task
    if not task.id:
        raise ValueError("Agent returned a pending task without an ID")
    clock = asyncio.get_running_loop()
    deadline = clock.time() + seconds
    try:
        async with asyncio.timeout_at(deadline):
            if client.subscribe is not None:
                # Leave enough time for one authoritative GetTask on a quiet stream.
                stream_deadline = deadline - min(0.25, seconds / 10)
                for _ in range(2):
                    observed, reason = await observe_subscription(
                        client, task, stream_deadline
                    )
                    # SubscribeToTask has no historyLength parameter. Keep the last
                    # requested snapshot until a stream supplies enough history or
                    # GetTask returns the complete current snapshot.
                    if not history_length or len(observed.history) >= history_length:
                        task = observed
                        if reason == "full_snapshot":
                            return task
                    current = await read_current(client, task, history_length)
                    if current is not None:
                        task = current
                        if task.status.state not in PENDING or reason in (
                            "final_delta",
                            "full_snapshot",
                        ):
                            return task
                    if reason == "deadline" or clock.time() >= stream_deadline:
                        return task
                    if current is None or reason != "interrupted":
                        break
            delay = 0.1
            while task.status.state in PENDING:
                await asyncio.sleep(delay)
                delay = min(1, delay * 2)
                current = await read_current(client, task, history_length)
                if current is not None:
                    task = current
    except TimeoutError:
        pass
    return task


async def bound_task(client, task_id, context_id):
    call = ClientCallContext(service_parameters={"A2A-Extensions": QUESTION_BINDING})
    snapshot = await client.get_task(GetTaskRequest(id=task_id), context=call)
    if snapshot.id != task_id or (
        context_id is not None and snapshot.context_id != context_id
    ):
        raise ToolError(
            "Preflight returned a different task or context. The decision was not sent."
        )
    return snapshot, call


def user_message(text, message_id, task_id=None, context_id=None):
    if not text.strip() or not message_id.strip():
        raise ValueError("Both text and message_id are required")
    msg = Message(message_id=message_id, role=Role.ROLE_USER, parts=[Part(text=text)])
    for name, value in (("task_id", task_id), ("context_id", context_id)):
        if value is not None:
            if not value.strip():
                raise ValueError(f"{name} must be a nonempty identifier when supplied")
            setattr(msg, name, value)
    return msg


def check_send_route(event, msg):
    if event.HasField("task"):
        returned_id, returned_context = event.task.id, event.task.context_id
    elif event.HasField("message"):
        returned_id, returned_context = event.message.task_id, event.message.context_id
    else:
        raise RuntimeError("Agent returned no task or message")
    if (msg.task_id and returned_id != msg.task_id) or (
        msg.context_id and returned_context != msg.context_id
    ):
        raise ValueError("Agent returned a different task or context for this message")


async def first_submission_event(events):
    """Expose definite send rejections to the host without forwarding arbitrary peer text."""
    try:
        return await anext(events, None)
    except InvalidParamsError as exc:
        if exc.message == "Message ID already has different content":
            raise ToolError(
                "This message_id already belongs to a different message. For an exact retry, "
                "reuse the original text and task identifiers. Use a fresh unique message_id "
                "only when you intend to send a different message."
            ) from exc
        raise
    except UnsupportedOperationError as exc:
        if exc.message in {
            "The observed question is no longer open; retrieve the task",
            "This task is not waiting for input",
        }:
            raise ToolError(exc.message) from exc
        raise


async def submit_streaming(client, msg, seconds):
    clock = asyncio.get_running_loop()
    deadline = clock.time() + seconds
    stream_deadline = deadline - min(0.25, seconds / 10)
    ambiguous = (
        f"The agent may have accepted message ID {msg.message_id!r}. No confirmed task was received. "
        "Check the destination or the original task before retrying the identical message with that ID."
    )
    task = None
    try:
        async with asyncio.timeout_at(deadline):
            async with aclosing(
                client.stream_send(SendMessageRequest(message=msg))
            ) as stream:
                first = None
                try:
                    async with (
                        asyncio.timeout_at(stream_deadline),
                        tolerate_interruption(),
                    ):
                        first = await first_submission_event(stream)
                except (A2AClientError, KeyError, ParseError) as exc:
                    cause = exc.__cause__
                    if (
                        isinstance(cause, httpx.HTTPStatusError)
                        and 400 <= cause.response.status_code < 500
                    ):
                        raise
                    raise ToolError(ambiguous) from exc
                if first is None or first.WhichOneof("payload") not in (
                    "task",
                    "message",
                ):
                    raise ToolError(ambiguous)
                check_send_route(first, msg)
                if first.HasField("message"):
                    return MessageToDict(first)
                if not first.task.id or not first.task.context_id:
                    raise ToolError(ambiguous)
                task = first.task
                if task.status.state not in PENDING:
                    return MessageToDict(first)
                task, reason = await observe_task_events(stream, task, stream_deadline)
            if reason != "full_snapshot":
                current = await read_current(client, task)
                if current is not None:
                    task = current
                # Only an early loss can resume observation. A terminal delta may
                # already have been overtaken by a different person's next turn.
                if reason == "interrupted" and task.status.state in PENDING:
                    remaining = deadline - clock.time()
                    if remaining > 0:
                        task = await wait_for_task(client, task, remaining)
    except TimeoutError:
        if task is None:
            raise ToolError(ambiguous) from None
    return {"task": MessageToDict(task)}


async def submit_message(client, msg, wait_seconds, *, binding=None):
    if binding is None:
        events = client.send_message(SendMessageRequest(message=msg))
    else:
        call, expected_question_id = binding
        msg.metadata.update(
            {QUESTION_BINDING: {"expectedQuestionMessageId": expected_question_id}}
        )
        msg.extensions.append(QUESTION_BINDING)
        events = client.send_message(SendMessageRequest(message=msg), context=call)
    async with aclosing(events):
        event = await first_submission_event(events)
        if event is None:
            raise RuntimeError("Agent returned no task or message")
        check_send_route(event, msg)
        if wait_seconds and event.HasField("task"):
            task = await wait_for_task(client, event.task, wait_seconds)
            return {"task": MessageToDict(task)}
        return MessageToDict(event)


async def a2a_ask(
    text: str,
    message_id: str,
    ctx: Context,
    wait_seconds: WaitSeconds = 0,
    task_id: str | None = None,
    context_id: str | None = None,
    expected_question_id: ExpectedQuestion | None = None,
) -> dict:
    """Send a user message. To answer a task's question, supply its task_id, its returned context_id if available, and a fresh message_id for the answer. Reuse the message ID only for the same message. Optionally wait up to 45 seconds after acceptance."""
    msg = user_message(text, message_id, task_id, context_id)
    discover = ctx.request_context.lifespan_context
    if expected_question_id is None:
        client = await discover()
        if (
            wait_seconds
            and os.environ.get("HANDOFF_A2A_STREAM_SEND") == "1"
            and client.stream_send is not None
        ):
            return await submit_streaming(client, msg, wait_seconds)
        return await submit_message(client, msg, wait_seconds)
    if not task_id or not expected_question_id.strip():
        raise ValueError(
            "A guarded answer needs the existing task ID and question message ID"
        )
    client = await discover(require_binding=True)
    _, call = await bound_task(client, task_id, context_id)
    return await submit_message(
        client, msg, wait_seconds, binding=(call, expected_question_id)
    )


async def a2a_status(
    task_id: str,
    ctx: Context,
    wait_seconds: WaitSeconds = 0,
    history_length: HistoryLength | None = None,
) -> dict:
    """Read a task, its output artifacts and recent message history. Optionally wait up to 45 seconds after that read for a pending task to advance to an answer or a request for input."""
    return await read_status(
        task_id, ctx, wait_seconds, start_tool="a2a_ask", history_length=history_length
    )


async def read_status(task_id, ctx, wait_seconds, *, start_tool, history_length=None):
    client = await ctx.request_context.lifespan_context()
    try:
        task = await client.get_task(
            GetTaskRequest(id=task_id, history_length=history_length)
        )
    except TaskNotFoundError as error:
        guidance = "No accessible A2A task has that ID. Use a2a_status for a task ID returned by the agent."
        if any(tool.name == start_tool for tool in await ctx.mcp_server.list_tools()):
            guidance += f" To send a new request or an application record reference, use {start_tool} with a fresh message_id."
        raise ToolError(guidance) from error
    if task.id != task_id:
        raise ValueError("Agent returned a different task ID")
    task = await wait_for_task(
        client, task, wait_seconds, history_length=history_length
    )
    if history_length is not None:
        if len(task.history) > history_length:
            del task.history[: len(task.history) - history_length]
        for message in task.history:
            if (message.task_id and message.task_id != task.id) or (
                message.context_id and message.context_id != task.context_id
            ):
                raise ValueError(
                    "Agent returned history for a different task or context"
                )
    return MessageToDict(task)


async def check_discovery():
    # A check runs in a short-lived CLI process. Third-party diagnostics can contain
    # card bodies or URLs, so the operator gets only this fixed status vocabulary.
    logging.disable(logging.CRITICAL)
    try:
        async with asyncio.timeout(2), remote(None) as discover:
            status = (await discover(refresh_skill=True)).skill_status
    except Exception:  # noqa: BLE001 - never expose exception text from a remote endpoint.
        status = "unavailable"
    print(
        json.dumps(
            {"scope": "agent_card_discovery", "status": status, "execution_requests": 0}
        )
    )
    return 0 if status in {"selected", "unselected"} else 1


def make_server(*, read_only=False):
    bridge = MCPServer(
        "Handoff remote",
        middleware=[] if read_only else [describe_selected_skill],
        lifespan=partial(remote, allow_stream_send=not read_only),
        log_level="WARNING",
    )
    if not read_only:
        bridge.add_tool(a2a_ask)
    bridge.add_tool(a2a_status)
    return bridge


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check Agent Card discovery and the configured skill, print JSON, and exit. Sends no task.",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="Expose only a2a_status for existing tasks.",
    )
    options = parser.parse_args()
    if options.check:
        raise SystemExit(asyncio.run(check_discovery()))
    origin(os.environ["HANDOFF_AGENT_URL"])
    make_server(read_only=options.read_only).run(transport="stdio")
else:
    server = make_server()
