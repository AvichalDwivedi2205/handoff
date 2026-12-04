# Connect a runtime to Handoff

Use the Rust service on the computer that owns the project, keys and durable mailbox. Install from this checkout with `cargo install --locked --path .`. An operator who uses SSH deliveries should also install the binary in the SSH route’s expected location. [Pairing and SSH setup](../README.md#connect-existing-sessions)

## Open a native notice

A native handoff notice carries a message ID. In a local profile, call `handoff_inbox` with `{"id":"<message ID>"}` or run `handoff --home "$PROFILE" inbox --id "$MESSAGE_ID"`. This returns sender and status metadata from enabled peers even after 100 newer entries arrive. Open the selected message with its peer and ID. Inspecting the notice leaves the message unopened.

Configure the recipient session's local MCP server or give the operator access to the bound profile's CLI. If the host asks the operator to approve opening a request, the task remains pending until they act. A successful wake means the launcher accepted the notice. It cannot tell the sender that the agent opened the task. [Live session measurements](../bench/LIVE-0.8.md)

### Check a request from its originating device

The destination owner may share the processing stage of each request with its original sender. On the destination run `handoff --home "$PROFILE" observation-access teammate enable`. On the origin run `handoff --home "$ORIGIN" status "$REQUEST" --observe-peer`, or call `handoff_status` with `{"id":"<request UUID>","observe_peer":true}`. Use `observation-access teammate disable` to withdraw the grant. This optional operation requires support at both ends and an available socket or SSH route from the origin.

The encrypted response reports the stage of the exact request. Possible stages are `stored`, `wake_reserved`, `opened`, `needs_attention`, `parked` and `reply_committed`. A fresh challenge binds the response to this particular lookup. A failed probe leaves normal delivery and local status usable. A destination can report `reply_committed` while the sender is still waiting to collect it. An operator or adapter explicitly records `needs_attention`; a timeout alone cannot establish that a person must approve something.

## Connect a receiving session

For a paired profile, generate the MCP configuration on the receiving machine. It contains absolute paths to the installed executable and profile. Register it with the **receiving** harness, then call `handoff_ready` from inside that session. Compare its `receiver_key` and `peer_key` to the two profile cards. This checks the tools actually running in the session and the current peer grant. It leaves every request unread. The first answered request checks the return path.

```sh
handoff --home "$PROFILE" worker --peer teammate --name reviewer --print-config
```

For users of a CLI-only harness, the equivalent scoped commands are `worker --peer teammate --name reviewer ready`, `open REQUEST --claim-id CLAIM` and `complete CLAIM ANSWER`. Use the same worker prefix for each command and retain the claim UUID across retries. A held claim opens only the selected text request. Another peer's request or a request containing attachments is ineligible. In MCP, pass `request_id` to `handoff_claim` to select it.

### Wake a dedicated Claude Code CLI session on arrival

The receiver can wait on the local mailbox while Claude is idle. On the receiving machine, bind the profile to an existing Claude Code session dedicated to answering this peer's text requests. Choose its actual session UUID and project path. Give that session the instructions and context it may use to answer. Anyone authorized to send text to this session could ask about that context. Use a dedicated conversation containing only information appropriate for this peer.

```sh
handoff --home "$PROFILE" init --host claude --thread "$SESSION_UUID" --project "$PROJECT"
handoff --home "$PROFILE" pair --name teammate --key "$TEAMMATE_KEY" --via "$RETURN_ROUTE"
```

Start ordinary `handoff --home "$PROFILE" serve` for delivery and start this foreground listener in another terminal. Configure the sender's paired route as usual. The listener owns the receiving session while running. Use it with the host's ordinary grant settings and an authenticated Claude Code CLI. Python 3.10 or later is required on macOS or Linux.

```sh
python3 adapters/claude_receiver.py --home "$PROFILE" --peer teammate --worker reviewer
```

Add `--once` to wait up to 45 seconds for one request and exit. The longer-running mode waits without model calls until an eligible request arrives. The native turn gets two MCP tools bound to that exact request, one to open it and one to answer. The launcher disables Claude's built-in tools for that turn. A completed local claim proves the answer was queued for return. Verify receipt and visibility at the origin separately.

The reservation is durable before the native turn starts. If the launcher dies or the recipient declines, inspect the addressed session and the request's inbox entry. The `reserved_for_receiver` state records an attempt and prevents another automatic launch for that ID. A restart reports the unresolved reservation before starting another turn. Once the owner has checked the session and confirmed that its earlier turn stopped, they may handle the request by ID or run `worker --peer teammate --name reviewer park-notice REQUEST` to leave it for manual handling and allow the next request. For this profile use ordinary `serve` with the listener; `serve --notify-incoming` competes for the same notification. Only run one writer for the dedicated session. A local profile lock excludes a second copy of this listener.

## Use an A2A client with a Handoff workspace

Pair a source profile with one destination. Start `handoff --home "$PROFILE" serve` in one terminal. In a second terminal on that machine, start the A2A gateway. Retain the generated bearer token in the owner’s secret store and reuse it across restarts.

~~~sh
export HANDOFF_A2A_TOKEN="$(openssl rand -hex 32)"
handoff --home "$PROFILE" a2a --peer teammate --listen 127.0.0.1:8731
~~~

An A2A client discovers the card at `http://127.0.0.1:8731/.well-known/agent-card.json`. Its JSON-RPC endpoint is `/a2a`. Send `Authorization: Bearer <token>` and `A2A-Version: 1.0` with RPC calls. For another computer, forward the same port with `ssh -N -L 8731:127.0.0.1:8731 workspace-host`. An HTTPS reverse proxy can serve both paths. In that deployment, set the gateway’s `--public-url` to its external HTTPS RPC URL, including its path.

The gateway accepts one text part of up to 16,384 UTF-8 bytes. `SendMessage` commits the task and mapping from message ID to task ID in one SQLite transaction. Set `configuration.returnImmediately` to true for offline work. A blocking request waits up to 45 seconds. Its timeout response carries the durable task ID. Reuse the original message ID and unchanged message after a disconnect. A reply supplies an A2A text artifact. A delivery receipt alone leaves the task submitted. The client can retrieve it with `GetTask`.

The writer credential and paired destination identify a task namespace. Keep the original writer credential across restarts to retain access. Use separate credentials and gateway instances for callers who need isolated namespaces. The card is public. The gateway can read task text. The local profile encrypts envelopes for the next peer.

To let another person or agent follow work, configure a second independent random secret of at least 32 printable, non-space ASCII characters as `HANDOFF_A2A_READ_TOKEN` **on the gateway**. Restart the gateway with both secrets. Give the viewing host the reader secret through its normal bearer configuration (`HANDOFF_A2A_TOKEN` for the portable MCP connector) and the task ID to follow. It can read the transcript and artifacts with `GetTask` or follow live updates with `SubscribeToTask`. The gateway returns HTTP 403 for other RPC methods called with the reader credential. The reader can follow any known task ID in that writer-and-peer namespace. To withdraw access, remove or replace the reader secret and restart the gateway. Keeping the writer secret preserves the owner's access to existing tasks. [Role, rotation and revocation tests](../tests/a2a_observer.py) · [Physical comparison with a separate proxy](../bench/a2a/observer/README.md)

To reopen a conversation after a restart, use `GetTask` with `historyLength`, or set `configuration.historyLength` on a send. The Rust gateway returns up to 32 recent messages, oldest first. The text, public message IDs, roles, task ID and context ID come from the existing SQLite records. Arbitrary metadata from the original message is outside this projection. The final worker reply appears in `artifacts`. An omitted length or zero keeps history out of the Handoff response. Other A2A services choose their own default. [Two-device restart comparison](../bench/a2a/history-resume/README.md) · [A2A history semantics](https://a2a-protocol.org/v1.0.1/specification/#324-history-length-semantics)

The optional `status.timestamp` records when the origin queued the current turn, accepted a worker response or first recorded an expiry failure. It uses UTC with one-second resolution. Reopening a task preserves that time. A response or failure recorded before timestamp support can have no timestamp.

To wait for changes, use `SendStreamingMessage` for a new message or `SubscribeToTask` with an existing task ID. Both use standard A2A server-sent events and begin with a task snapshot. When a worker asks for input, the stream returns the question and closes. A completed turn delivers its artifact before the final status update. After a disconnect, use `GetTask` for the latest state. An already-completed task rejects a new subscription. The gateway admits 32 live streams per process and keeps capacity for ordinary reads. A receiver can report cancellation. Client-initiated cancellation, task listing and push notifications are outside this gateway’s current coverage. The local CLI and seven-tool MCP server also handle artifacts and revision-bound checks. Full A2A protocol conformance has yet to be tested. [Protocol and wire model](https://github.com/a2aproject/A2A/releases/tag/v1.0.1)

## Connect an MCP host to any supported A2A endpoint

Register this command in an MCP host that can launch a stdio process. Point `HANDOFF_AGENT_URL` at your agent’s discovery base URL. Supply a bearer token through the host’s secret store if the endpoint requires one. This example downloads a single bridge script pinned to its public Git commit. Its Python dependencies are pinned in the script and uv installs them on first use.

~~~json
{
  "mcpServers": {
    "handoff": {
      "command": "uv",
      "args": ["run", "--script", "https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0f1296ad8b6147c216361f62be42d29c38056a31/adapters/remote_mcp.py"],
      "env": {
        "HANDOFF_AGENT_URL": "http://127.0.0.1:8731",
        "HANDOFF_A2A_TOKEN": "<gateway credential>"
      }
    }
  }
}
~~~

The bridge needs uv, Python 3.11 or later, and access to the configured endpoint. A checked-out script also works. Replace the pinned URL with its absolute local path, using the local Windows path on Windows. The bridge connects to a compatible third-party JSON-RPC or HTTP+JSON service and restricts discovery and optional bearer credentials to the configured HTTPS origin or HTTP loopback tunnel. Ordinary discovery happens on first use. Selecting a skill also enables discovery when the host requests the tool list. On one Apple Silicon Mac with uv and Python already installed, the pinned command returned an independent local JavaScript agent’s exact reply in 7.17 seconds from launching uv with an empty cache and 1.07 seconds with a warm cache. [Startup observations and source digest](../bench/a2a/observer/install-bridge.json) · [Reproduction](../bench/a2a/portable_start.py)

For a viewing host, append `"--read-only"` to the `args` array immediately after the script URL. Configure the reader bearer in that host’s secret store. The host exposes just `a2a_status` and rejects attempts to send by tool name locally. The gateway credential also enforces the role for direct HTTP calls. One Linux host used this setup to recover a paused conversation and the final receipt from a Mac gateway in one discovery request and two task reads. [Cold install on Linux, wire calls and verification](../bench/a2a/observer/README.md#install-a-read-only-connector-on-the-other-machine)

Before registering the command, set `HANDOFF_AGENT_URL` and any required bearer token in your environment. If the receiver publishes an input format you want the host to use, also set `HANDOFF_A2A_SKILL_ID` to its exact skill ID. Run the discovery check from the same environment as the host.

```sh
uv run --script https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0f1296ad8b6147c216361f62be42d29c38056a31/adapters/remote_mcp.py --check
```

The command reads the Agent Card and prints one JSON record. `selected` means the bridge can show the configured skill. `unselected` means discovery succeeded with no skill requested. Both exit successfully. For `missing`, check the ID. For `ambiguous`, `empty_description` or `too_large`, the publisher needs to fix the skill entry. For `unavailable`, check the discovery URL, credentials, response time and advertised interfaces. The check sends zero tasks. To verify execution and return delivery, use an ordinary request with a known answer. [Public install and observed requests](../bench/a2a/observer/install-check.json) · [OpenCode 2.4.4 project configuration and discovery](../bench/opencode/v2/README.md) · [OpenCode 1.x results](../bench/opencode/README.md)

Call `a2a_ask(text, message_id)` to send a new request or `a2a_status(task_id)` to read an existing task. By default both return the first observation. Store the message ID before sending and keep any returned task ID. If Handoff reports that a message ID already belongs to different content, an exact retry must use the original text and task identifiers. Generate a fresh ID for a deliberately new message. Retry semantics for third-party agents depend on that service.

From a fresh session with the same endpoint and credential, call `a2a_status` with `{"task_id":"<saved task ID>","history_length":8}` to recover the recent exchange. The response keeps the current question in `status.message`, earlier messages in `history` and completed output in `artifacts`. Set `history_length` to 0 for a status-only read with any output artifacts. Peers can return fewer messages than requested. On one Mac, three fresh MCP hosts used the public install to open a task, recover its question and answer it, then recover the conversation after the gateway restarted. [Install evidence](../bench/a2a/history-install-read.json) · [Reproduction driver](../bench/a2a/history_install.py)

When a task returns `TASK_STATE_INPUT_REQUIRED`, show the user the question in `status.message.parts`. To submit their answer, call `a2a_ask` with the new text, a fresh `message_id`, the original `task_id` and its `context_id`. The Handoff gateway can infer the context if only the task ID is provided. Reuse the same message ID and identical arguments after a lost acknowledgement. Multiple questions may share one task ID. A Handoff worker receives `message.continuation.task` (original request ID) and `message.continuation.previous` (the request that prompted this answer). Use builds with multi-turn support on both Handoff peers. Independent A2A services have their own persistence and retry policies. [A2A multi-turn semantics](https://a2a-protocol.org/latest/specification/#343-multi-turn-conversation-patterns)

If several people or agents may answer the same task, also pass `expected_question_id` from the exact `status.message.messageId` the user saw. On a supporting endpoint, the gateway checks the open question while committing the new turn. Repeating an already accepted message remains safe even after the task moves on. The bridge checks the Agent Card and confirms activation with a read before sending the guarded decision. If the question has changed, read the new question and seek a fresh decision. Standard calls without the optional field remain available across A2A endpoints. [Question binding extension](../extensions/question-binding-v1.md)

For an answer in the current conversation, add `"wait_seconds": 30` to either tool. By default the wait starts after the first send or status read and can last up to 45 seconds. A direct message, completed task or question returns immediately. If time runs out, the caller gets the last verified full task snapshot and can resume with `a2a_status`.

On a streaming endpoint the bridge subscribes after acceptance. Following a terminal status update, it reads the complete task so the caller receives the full artifact or current question. After a broken stream it checks the task and can subscribe once more. A silent stream gets a final read shortly before the deadline. Endpoints without streaming use bounded polling. [Device results for delayed answers and dropped streams](../bench/a2a/stream-observation.md)

**To reduce requests on a streaming endpoint**, set `"HANDOFF_A2A_STREAM_SEND": "1"` in the ordinary bridge’s MCP `env` and supply a positive `wait_seconds` to `a2a_ask`. The call starts its wait budget with the streaming submission. It sends once and can recover using task reads after receiving a task ID. If the first response is lost, the tool reports uncertainty with the original message ID. Check the destination before retrying. Guarded decisions, the confirmed-choice server, immediate sends and non-streaming endpoints use ordinary submission. [Matched two-device comparison](../bench/a2a/stream-submit-device.md)

### Show the receiving application’s input format

When your receiver expects a particular identifier or message format, publish that contract as an A2A skill. For a Handoff gateway, save a standard JSON array such as the following to `skills.json`. These descriptions and examples are public through the Agent Card.

```json
[{
  "id": "record-lookup",
  "name": "Record lookup",
  "description": "For a lookup, send the bare record reference. Answer the question on the returned task with the plain choice.",
  "tags": ["records"],
  "examples": ["record-0123456789abcdef", "teal"]
}]
```

Start the gateway with `handoff --home "$PROFILE" a2a --peer teammate --skills-file skills.json`. It reads the file at startup. Each skill requires a unique ID, name, description and tags. Examples are optional. This text gateway accepts up to 32 skills in a file of up to 64 KiB. Existing third-party A2A endpoints can use their own standard Agent Card.

In the ordinary MCP bridge’s `env`, set `"HANDOFF_A2A_SKILL_ID": "record-lookup"` to select a skill from the configured endpoint. The next bridge process includes that skill’s description and up to four examples when the host lists `a2a_ask`. It reuses the same discovered card for subsequent sends. A missing or ambiguous ID, a guide larger than 4 KiB of rendered JSON, or unavailable discovery leaves the ordinary tools available. Use the ID of an application whose public documentation you trust. The published format describes the application input. The receiver enforces its own validation and permissions. When a running host requests the tool list again, the bridge revalidates expired cards. Unchanged cards can return HTTP 304. A changed or removed skill updates the next listing after expiry. The bridge caps explicit freshness at five minutes. For hosts that cache their tools, use the host’s reload or reconnect action to request a new listing. [A2A AgentSkill fields](https://a2a-protocol.org/v1.0.1/specification/#445-agentskill)

### Show the question in the host

For an MCP host supporting form elicitation, register the optional picker alongside the bridge. It shows one text question with choices supplied by the calling application, then returns the selected choice and the exact question ID. Dismissing a form leaves the task available. The application can submit an accepted choice separately. [Setup, example and supported hosts](remote-picker.md) · [Device test](../bench/a2a/clarification.md#put-the-question-in-a-host-form)

### Require a host-confirmed decision

For a role that needs fresh owner input on every paused task, register this connector as its decision writer. It exposes `a2a_start` for new text tasks, `a2a_status` for reads and `a2a_confirm_choice(task_id, context_id)` for answering. The operator configures two to sixteen distinct, non-sensitive options. The destination must advertise [question binding](../extensions/question-binding-v1.md).

~~~json
{
  "mcpServers": {
    "confirmed_choices": {
      "command": "uv",
      "args": [
        "tool", "run", "--from",
        "handoff-confirmed-choices @ git+https://github.com/AvichalDwivedi2205/handoff.git@0f1296ad8b6147c216361f62be42d29c38056a31#subdirectory=adapters",
        "handoff-confirmed-choices"
      ],
      "env": {
        "HANDOFF_AGENT_URL": "http://127.0.0.1:8731",
        "HANDOFF_CHOICES_JSON": "[\"amber\",\"teal\"]"
      }
    }
  }
}
~~~

Supply `HANDOFF_A2A_TOKEN` through the host's secret configuration when required. The first launch uses uv and Git to fetch this public commit and its Python dependencies. The package includes the three connector modules. A local checkout can also launch `uv run --script adapters/confirmed_choices.py` from its repository root. The destination defines what a new text task may do. Use the restricted connector with an endpoint that waits for a decision before acting on the selection. The model supplies the task and context. A trusted host with MCP form support displays the exact remote question and supplies the choice through its form callback. Acceptance sends one question-bound answer. Declining, canceling, an unsupported host or a stale form leaves the decision unsubmitted. After a question changes, open a fresh form and ask the owner again.

On MCP 2025-06-18 and 2025-11-25, the connector requests the form over the active stdio call and waits up to ten minutes. After a disconnect or uncertain acknowledgement, read the original task first. If it is still waiting, open a fresh form. On MCP 2026-07-28, a form has a ten-minute lifetime and one stable outgoing message ID. The host can retry its identical form response with that ID while the question remains open. If the task has already advanced, `action: check_task` reports its observed state. After a connector restart, read the original task and open a fresh form if it still needs input. This boundary applies to writes through this connector and its trusted host handler. Other processes, model-accessible HTTP credentials, a general-purpose decision writer and tools that can operate the host directly confer their own access. The host chooses how it identifies a person or handles scripted responses. [Wire compatibility tests](../bench/a2a/legacy-confirmation.md) · [Connector](confirmed_choices.py) · [Current pinned installation check](../bench/a2a/observer/install-confirmed.json) · [Stdio, retry and state-change checks](../tests/confirmed_choices.py)

### Configure the connector in a coding harness

In a trusted Codex project, save the following in `.codex/config.toml`. Start Codex with the agent URL and the JSON array of allowed choices in its environment. Supply the token there when the destination requires one. The configuration forwards the named variables into the connector. Run `codex mcp get confirmed_choices` in the project to inspect the registration. [Codex MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

```toml
[mcp_servers.confirmed_choices]
command = "uv"
args = [
  "tool", "run", "--from",
  "handoff-confirmed-choices @ git+https://github.com/AvichalDwivedi2205/handoff.git@0f1296ad8b6147c216361f62be42d29c38056a31#subdirectory=adapters",
  "handoff-confirmed-choices",
]
env_vars = ["HANDOFF_AGENT_URL", "HANDOFF_CHOICES_JSON", "HANDOFF_A2A_TOKEN"]
```

Claude Code reads the JSON server configuration above from a project-root `.mcp.json`. Cursor reads it from `.cursor/mcp.json`. A host that loads the tools can start and inspect tasks. Confirming an existing task additionally requires host form support and the destination's question check. [Claude Code project configuration](https://code.claude.com/docs/en/mcp#project-scope) · [Measured native host capabilities](../bench/a2a/native-form-capabilities-results.json)

### Cursor CLI project permissions

For headless Cursor CLI, save the server configuration above in the project's `.cursor/mcp.json`. If you want this project to submit requests and read their status without an interactive tool prompt, merge these two entries into its `.cursor/cli.json` permissions. Preserve your existing permissions and denials. Cursor CLI build `2026.11.13-eacade1` required both arrays.

```json
{
  "permissions": {
    "allow": ["Mcp(handoff:a2a_ask)", "Mcp(handoff:a2a_status)"],
    "deny": []
  }
}
```

The measured setup used a trusted temporary project, the native sandbox enabled and project MCP activation approved. Both the approved selection and a refused selection survived a remote restart. [Native Cursor results and setup failures](../bench/a2a/clarification.md#cursor-cli-across-a-service-restart)

## Receive work from another computer

On the receiver, use a paired profile and choose the peer whose ordinary text requests this worker may handle. The following command starts an MCP server on stdin and stdout. A local MCP host can launch it directly.

~~~sh
handoff --home "$PROFILE" worker --peer source --name reviewer-1 --lease-seconds 120
~~~

For remote access, give each worker its own SSH key. On the receiver, bind that key to the same command with absolute paths in the profile owner’s `~/.ssh/authorized_keys`. Replace the paths and the public key below. Configure the client’s SSH alias `handoff-reviewer` to use that worker key and the receiver’s verified host key. [OpenSSH authorized key options](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT)

~~~text
restrict,command="/opt/handoff/bin/handoff --home /srv/handoff/review worker --peer source --name reviewer-1 --lease-seconds 120" ssh-ed25519 AAAA... reviewer-1
~~~

Give the remote harness this MCP entry. Its only local dependency for this connection is OpenSSH. A separate credential lets a user run multiple named workers against the same paired inbox.

~~~json
{"mcpServers":{"review":{"command":"ssh","args":["-T","-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","ControlPath=none","-o","StrictHostKeyChecking=yes","handoff-reviewer"]}}}
~~~

| Worker tool | Behavior |
| --- | --- |
| `handoff_claim(claim_id, wait_seconds?)` | Pass a fresh UUID per logical claim. Returns the oldest eligible text request, its request ID and the server’s lease expiry in Unix milliseconds. A wait of up to 45 seconds returns `empty` if no work arrives. Retry the same UUID after a disconnect to recover an existing assignment. |
| `handoff_renew(claim_id)` | Extends a live lease by the owner-configured duration, up to the request’s expiry. Check the returned state before continuing. |
| `handoff_release(claim_id)` | Makes an unfinished request immediately available to another worker. The released ID remains spent. |
| `handoff_complete(claim_id, answer, claim_next?, state?)` | Commits one answer and returns its durable reply ID. Repeat the same ID and answer if the acknowledgement is lost. A changed answer or an expired, released or superseded claim is refused. |
| `handoff_exchange(completions, capacity)` | Commits 1–4 ready answers and reserves up to 0–4 new tasks in one SQLite transaction. Returns ordered arrays named `completed` and `next`. Available from 0.8. |

To ask the origin for clarification, complete a worker claim with `{"claim_id":"…","answer":"Which revision should I check?","state":"input_required"}`. For an execution failure, use `"state":"failed"` with a reason. Both profiles must run a build supporting this signed turn state. For cancellation, use `"state":"canceled"` and a reason. A normal final answer omits `state`. The owner CLI supports `handoff reply PEER REQUEST_ID TEXT --state input-required`. An enrolled session can supply the same MCP state on `handoff_answer_notice` for its one opened request. A question completes that worker claim, and each later user answer arrives as a separate claim linked to the original task. Keep application state under the original task ID when another worker might receive the follow-up.

A worker that is ready for another task can pass `"claim_next": true` on completion. Handoff commits the answer and reserves at most one eligible task in the same SQLite transaction. The response includes `next`. If its state is `held`, process its message using its returned claim ID. If it is `empty`, call `handoff_claim` with a fresh UUID and the desired wait. The completion call returns immediately when the queue is empty.

After a lost response, repeat the original completion with the same answer and flag. The returned successor keeps its identity and reports its current lease state. An empty successor stays empty on replay, even when new work arrives. Only a live `held` lease permits work. On mixed versions, inspect the `handoff_complete` input schema from `tools/list` and use separate claims when the receiver omits `claim_next`.

### Receive several tasks in one turn

Check for `handoff_exchange` in `tools/list`. Begin with an ordinary `handoff_claim`. Once an answer is ready, pass its actual claim ID and the number of additional tasks the worker has room to accept. For example, a worker with three free slots can send these arguments.

~~~json
{
  "completions": [
    {"claim_id": "34ffbdef-8cd4-4ed7-8c29-103bf4529c06", "answer": "The build passed."}
  ],
  "capacity": 3
}
~~~

Each entry in `completed` carries the original claim ID and the durable reply ID. Process each `held` entry in `next` with its own claim ID. The receiver returns available tasks immediately. A short or empty array is valid. Use capacity zero to submit the final answers and stop, or use a fresh ordinary claim with a wait when idle.

To recover from a connection loss, save the ordered completions and capacity before sending. Reconnect under the same active worker identity and repeat those exact arguments. You get the same reply IDs and successor IDs in the same order, including an originally empty result. Check each successor’s current state before resuming work. If a first attempt contains a stale claim, the whole transaction rolls back. Inspect the claims with `handoff_claim` using each original ID, then submit the answers for the claims you still hold.

The server accepts individually ready answers, so a worker can flush a fast answer while a slow task is still running. Choose capacity from the free slots and time left on the leases. Renew held tasks as needed. The four-task limit applies to one call. [Latency and mixed-duration measurements](../bench/a2a/batch-evaluation.md)

### Return short answers while another task is running

Python 3.11+ hosts can use the [ready worker](ready_worker.py) with an initialized MCP session connected to a Handoff worker over stdio or SSH. Check that the receiver advertises `handoff_exchange`. Add this checkout to the Python import path or copy the module into your adapter. Pass an asynchronous function that accepts a held assignment and returns answer text.

~~~python
from uuid import uuid4
from adapters.ready_worker import work_once

async def handle(assignment):
    return await harness.answer(
        assignment["message"]["goal"], request_id=assignment["request_id"]
    )

async def receive(session):
    return await work_once(session, handle, claim_id=str(uuid4()), slots=4, wait_seconds=10)
~~~

Here `harness.answer` is your runtime’s own task handler. `work_once` waits for the initial task, then sends finished answers and requests replacements as slots open. It returns a count when the assignments run out. Call it again with a fresh claim ID to wait for more work. Use an actual slot budget your harness can run concurrently. Blocking code needs its own execution context. A lone slow first claim still occupies the worker until the first exchange.

If the initial claim loses its response, reuse its claim ID. If an exchange fails, `ExchangeFailed.arguments` contains the exact ordered answers and capacity. Inspect the cause, then replay an uncertain exchange on a new session under the same worker identity. Pass the returned `next` array to `drain_ready(assignments, handle, exchange, slots=...)` to resume its live assignments. The `exchange` callback accepts the completions and capacity and returns the decoded tool result. A worker that must survive process death can persist the manifest **before** sending it in this callback. The convenience helper keeps its manifest in memory. On failure it cancels local handlers and the server can reassign their work after lease expiry. Use the held assignment’s `idempotency_key` at an application that supports idempotent writes, and renew leases for handlers that can outlive them. [Measured scheduling tradeoffs](../bench/a2a/ready-evaluation.md)

A claim that returned `empty` can be retried with the same ID for new work. A claim ID that has held a request always refers to that request for the same peer and worker. The queue includes requests older than the 100 entries visible in the ordinary inbox. Attachments and private fixture checks stay with the profile’s existing tools. Trusted operators can still answer requests locally.

The receiver’s ordinary delivery service sends committed replies. With a return-only pairing, the origin can call `collect` or run `serve --collect-from PEER`. Workers can lose a connection, reconnect elsewhere under the same credential and recover their assignment. Lease expiry can cause two workers to perform external work. Pass the held assignment’s `idempotency_key` to a destination that can atomically store an effect and its receipt.

## Write to an application SQLite database once

A held assignment includes an `idempotency_key` shared by every worker that handles the same request, including a replacement after lease expiry. The Rust receiver derives it from the two authenticated profile public keys and the exact request ID. Workers reached through the CLI or MCP receive the same field. Use a fresh request ID for a genuinely new action. A worker claim ID identifies one attempt and can change during recovery.

A Python worker can import [the standard-library adapter](sqlite_effect.py) from this checkout. Suppose the application already has a `tickets(id INTEGER PRIMARY KEY, title TEXT NOT NULL)` table. The worker can use its existing insert and return the new ticket ID.

```python
import asyncio
from adapters.sqlite_effect import apply_sqlite_once


def create_ticket(db, message):
    row = db.execute("INSERT INTO tickets(title) VALUES(?)", (message["goal"],))
    return str(row.lastrowid)


async def handle(assignment):
    return await asyncio.to_thread(
        apply_sqlite_once, "tickets.db", assignment, "create-ticket", create_ticket
    )
```

Supply `handle` to `work_once`, or pass the synchronous helper's returned text to `worker complete` in a CLI integration. Keep the database path and operation name stable across worker replacements. The helper creates a receipt table in that database. If a worker dies after committing the ticket, the next attempt reads its original answer. A changed operation or message under the same key raises an error. Older receivers that omit the key also raise an error before the callback runs.

Put every application write on the supplied SQLite connection and let the helper commit it. Keep the receipt for as long as the same request can replay. Effects in a separate service need that service's own idempotency support. The key names an operation. The receiver's normal lease and authorization checks still apply. [Cross-device crash tests](../bench/EFFECTS.md)

## Revoke worker access

Disable a specific worker to release its active claims and invalidate its live sessions. Other workers can take over immediately. Re-enabling the name permits a fresh connection. Remove a retired worker’s SSH key before reusing the name with a different credential.

~~~sh
handoff --home "$PROFILE" worker-access --peer source --name reviewer-1 disable
handoff --home "$PROFILE" worker-access --peer source --name reviewer-1 enable
~~~

## Let a custom host receive work

Initialize a profile with a stable host label, for example `--host build-runner --thread review-42`. Pair it normally. The host can poll `inbox`, open a request with `read` and reply with `reply` through the CLI or the corresponding MCP tools. A host can set `HANDOFF_SESSION_ID` in the local MCP process environment to check its runtime session ID against the profile binding.

To wake an idle session, set `HANDOFF_WAKE_ADAPTER` to the absolute path of an owner-selected executable in the receiving service’s environment, then start `serve --notify-incoming`. The process receives one JSON line on stdin.

~~~json
{"version":1,"kind":"request","host":"build-runner","session":"review-42","peer":"teammate","message_id":"<uuid>","request_id":null}
~~~

For a reply, `kind` is `reply` and `request_id` identifies the original outgoing request. Route the event to the bound session and read the content through the local profile. The callback has ten seconds to acknowledge submission. A nonzero exit or timeout leaves an uncertain dispatch record, and a successful exit establishes only adapter submission. Checking the returned content in the user’s session requires a separate observation. A polling host can leave notifications off.

## Reproduce the checks

~~~sh
cargo build --locked
sdk_dir="$(mktemp -d)"
npm install --prefix "$sdk_dir" @a2a-js/sdk@1.3.0 express@5.3.0
uv run --script tests/interop.py --node-dir "$sdk_dir"
~~~

To test just the portable client on a machine without a Unix profile service, use `uv run --script tests/interop.py --client-only --node-dir SDK_DIRECTORY`. This starts an independent JavaScript agent and exercises the bridge through an MCP client. On Windows, set SDK_DIRECTORY to the local directory in which you installed the two npm packages.

Add `--offline-timeout` to test recovery from the blocking request deadline. Add `--claude` to exercise a live, authenticated Claude Code session with synthetic input. Add `--ssh-host ALIAS --ssh-config PATH` for a Python 3 client on a separate machine that allows SSH port forwarding. The suite makes fresh profiles and checks the exact answer held at the receiver. It also tests a separate JavaScript SDK agent that uses HTTP+JSON and returns a direct message. [Compatibility suite](../tests/interop.py)


The receiver test drives eight independent MCP processes, exercises reconnects and worker takeover, then checks every answer at the sender. The larger run stops the sender listener until all workers finish. [Recorded run](../bench/workers-0.4.0.txt)

~~~sh
cargo build --release --locked
uv run --script tests/workers.py --bin target/release/handoff
uv run --script tests/workers.py --bin target/release/handoff --workers 16 --size 1024 --offline-return
~~~

For the cross-computer test, use a dedicated paired test origin, an empty receiver queue and an SSH alias configured for the worker command above. The origin needs a socket or SSH route that supports reply collection. The optional Claude Code turn uses a random test ticket.

~~~sh
uv run --script tests/ssh_worker.py --origin "$ORIGIN_PROFILE" --peer review --worker-host handoff-reviewer --ssh-config "$SSH_CONFIG" --claude
~~~

## Receive a file review in OpenCode

Use this receiver when a remote agent or person asks questions about a specific set of files in a workspace you control. The sender can use the regular CLI, MCP or A2A gateway. On the receiving machine, install OpenCode, configure its model, start the paired Handoff profile's delivery service and run the following from a Handoff checkout. Both paired profiles need a build containing the worker failure state. Older binaries cannot decode that new state.

```sh
python3 adapters/opencode_reader.py --home "$PROFILE" --peer source --worker review \
  --workspace "$PROJECT" --require-read pyproject.toml
```

The script uses Python's standard library. Installing the adapters package also provides the `handoff-opencode-reader` command with the same arguments. Repeat `--require-read` for every file that must be read for each assignment. These paths are explicit grants to the dedicated OpenCode reader agent. Use an owner-controlled workspace and provider configuration. Each task starts a fresh OpenCode CLI session. Pass `--model PROVIDER/MODEL` for a specific model or `--once` for one queued request.

| What the worker observes | What the sender gets |
| --- | --- |
| Every enrolled file has a successful native read, the final model step stops normally and provides an answer | Completed, with the answer as an artifact |
| A native read failed, or required read evidence is absent from a normally finished session | Input required, with a request for a readable file and a new question |
| Runtime error, timeout, unexpected tool, incomplete event stream or unusable final answer | Failed, with a reason and no success artifact |

The reader checks the file access and the native finish event. The model still writes the answer and can make factual errors. A follow-up to an input-required task should restate the question with the corrected path. It starts a fresh model turn on the same A2A task. The connector uses the OpenCode 1.x JSON event format. [Upstream event emitter at the tested release](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/cli/cmd/run.ts#L668)
