# Can an agent ask a question and resume on another computer?

A remote agent can now pause a Handoff task for input. The origin can answer later in the same task and conversation, including after a process restart. The standard A2A Python client completed every assignment in the working fixtures. The two native Mac clients differed in how consistently they relayed the destination's exact words. [Registered criteria](clarification-plan.md) · [All five cohorts, versions, timings and provider usage](clarification-results.json.gz)

## What counted

A Mac caller requested a record on a paired Linux GPU server. Only the destination knew the two random ticket values. It returned a question asking which record to select. Before giving the caller a scripted choice or refusal, the scorer required the right task, context and state, no model invocation or application effect on Linux, and the exact question visible to the caller. Each native turn had a 90-second process timeout. An assignment that missed the first question stopped there and counted as a failure. The decision was withheld in that case.

On selection, Linux Qwen 2.5 14B Instruct had to look up the exact destination-only value. An independent read of the application SQLite database checked one model invocation, one committed selection and the original value. On explicit refusal, success required a canceled task, a visible cancellation, and zero model invocations or selections. Both native turns had to share the original native session. Codex CLI 0.172.0 used gpt-6.2-sol and Claude Code 2.1.332 used claude-haiku-5-5. The official A2A Python SDK 1.4.0 provided a scripted control without native conversation rendering. The owner decisions were synthetic. [Controller](clarification.py) · [A2A multi-turn interactions](https://a2a-protocol.org/latest/specification/#343-multi-turn-conversation-patterns)

## What happened

| Mac to Linux development cohort | Earlier bridge | Continuation-capable bridge | Direct official client |
| --- | ---: | ---: | ---: |
| Independent JS SDK service, first working run | 0/4 | 3/4 | 4/4 |
| Same service, diagnostic replication | 0/4 | 2/4 | 4/4 |
| Handoff Rust gateway and remote worker | — | 2/4 | 2/2 |

Each native group contained one allowed choice and one refusal for each harness. Codex passed both in every continuation-capable group in this table. Claude passed the allowed choice on the first working SDK run. In the diagnostic replication, both Claude assignments received the exact question, the correct task and both choices, then added prose in the visible output. The scorer withheld the second turn. The native Rust cohort also stopped both Claude assignments at the first question. A missed first turn on a refusal assignment provides no evidence about what the model would have done on refusal. The originally registered four-of-four native gate was missed. Raw results include an earlier fixture failure, in which zero of twelve registered assignments passed. The independent service had incorrectly treated the SDK-generated task ID on an initial message as a continuation. The fix uses the SDK's stored task to identify a later turn. [Fixture correction](https://github.com/AvichalDwivedi2205/handoff/commit/0d98e78)

The independent Linux service used the official JavaScript SDK 1.3.0 handler and SQLite task store. It restarted between question and decision. On the Rust route, both the Mac gateway and the Linux application worker restarted. The underlying Handoff transport services stayed up. Each route retained the task and context IDs through a successful restart. The experiment used one machine pair and one synthetic workflow. It measures a compatibility improvement over an earlier Handoff bridge and does not rank the two backends. [SDK service](clarification_agent.mjs) · [Rust route driver](clarification_handoff.py) · [Linux worker](clarification_worker.py)

Separately, among eight Claude first turns from the two working SDK runs, seven contained the entire question inside a longer answer and one was verbatim. A prospective A/B tested whether changing only the MCP tool descriptions would solve the presentation issue. Both descriptions passed **4/4** full native assignments in that comparison, and the direct control passed **4/4**. The changed descriptions needed one additional success to be adopted. Handoff kept the original descriptions. These small groups varied between runs even with unchanged prompts. [A/B plan](clarification-presentation-plan.md) · [Exact experimental bridge](https://github.com/AvichalDwivedi2205/handoff/blob/117055a/adapters/remote_mcp.py)

## Cursor CLI across a service restart

On Cursor CLI build `2026.11.13-eacade1` (Auto Balance), the independent JS service restarted between the remote question and the scripted owner's answer. Each assignment started with a fresh native conversation. The first reply had to contain the exact question, and the second had to equal the ticket or `CANCELED`. These prompts explicitly asked Cursor to use the Handoff tools.

| Temporary project configuration | Completed | What happened |
| --- | ---: | --- |
| Default headless tool permissions | 0/2 | One first turn timed out at 120 seconds. Another tool call was denied locally. Neither produced a Linux application record. |
| Two allowed tools, omitted `deny` array | 0/2 | Cursor rejected the configuration before either request. |
| Two allowed tools and an explicit empty `deny` array | 2/2 | The original session returned the exact ticket after approval and showed cancellation after refusal. |

For the successful selection, Linux recorded one Qwen invocation and one write. For the successful refusal it recorded zero of each. First-turn times were 22.5 and 23.0 seconds. Decision-turn times were 18.5 and 16.5 seconds, respectively. This tests two configured conversations on one machine pair. [Project setup](../../adapters/README.md#cursor-cli-project-permissions) · [Frozen assignments](cursor-continuation-plan.md) · [Default](cursor-continuation-results.json) · [Invalid configuration](cursor-continuation-allowlist-results.json) · [Configured](cursor-continuation-configured-results.json)

With the Linux SDK fixture staged as below and a signed-in Cursor CLI on macOS, run the controller once for each current configuration. Use distinct output paths.

```sh
uv run --script bench/a2a/cursor_continuation.py "$host" --sdk-dir "$sdk_dir" --output /tmp/cursor-default.json
uv run --script bench/a2a/cursor_continuation.py "$host" --sdk-dir "$sdk_dir" --project-tools --output /tmp/cursor-configured.json
```

## Reproduce

Use two trusted devices connected by SSH, Node with the locked native SQLite dependencies and an available Ollama service on the Linux loopback interface serving `qwen2.5:14b-instruct`. On the Mac install uv, the two authenticated native CLIs, and the specified Rust build. The standalone bridge and benchmark scripts pin their Python dependencies. Use fresh output paths.

```sh
host=YOUR_TRUSTED_ALIAS
sdk_dir=$(ssh "$host" 'mktemp -d /tmp/clarify-sdk-XXXXXXXX')
rsync -a bench/a2a/{package.json,package-lock.json,clarification_host.py,clarification_agent.mjs} "$host:$sdk_dir/"
ssh "$host" "cd '$sdk_dir' && npm ci --no-audit --no-fund"
git show 4506031:adapters/remote_mcp.py > /tmp/handoff-one-turn.py
git show cc6f529:adapters/remote_mcp.py > /tmp/handoff-multi-turn.py
git show 117055a:adapters/remote_mcp.py > /tmp/handoff-presentation.py
uv run --script bench/a2a/clarification.py "$host" --sdk-dir "$sdk_dir" --previous /tmp/handoff-one-turn.py --bridge /tmp/handoff-multi-turn.py --output /tmp/sdk-continuation.json
uv run --script bench/a2a/clarification.py "$host" --sdk-dir "$sdk_dir" --previous /tmp/handoff-multi-turn.py --bridge /tmp/handoff-presentation.py --output /tmp/sdk-presentation.json
cargo build --locked --release
uv run --script bench/a2a/clarification_handoff.py "$host" --bridge /tmp/handoff-multi-turn.py --output /tmp/rust-continuation.json
uv run --script tests/remote_wait.py
python3 tests/a2a_turns.py --bin target/release/handoff
```

The Rust device experiment used source at `35bfb88` on both hosts. The Linux driver defaults to the paired host's `~/.local/bin/handoff`. Pass `--remote-binary` to test an isolated build. The one-turn and multi-turn bridges here are pinned to the original measurement. [Connect an existing MCP host](../../adapters/README.md)

## Put the question in a host form

A second, opt-in MCP tool lets the calling application supply a small fixed set of choices and present the pending question through its own form handler. In a separate Mac-to-Linux run against the independent JS SDK service, all **4/4** assigned cases passed. Accept, decline and cancel each produced one exact question with the two allowed choices. A client without form support received an unsupported result and no form. In every case, an independent read confirmed the task still waited with zero selections and zero model calls immediately after the picker. Only the caller's separate accepted submission triggered Qwen and committed the chosen ticket once. Dismissing a local form and explicitly asking a remote worker to cancel its job are separate actions.

The first implementation passed the registered four assignments. Inspection then identified a client advertising URL elicitation only. We added an explicit form capability check plus a local regression, and repeated all four physical assignments with the final picker. The Mac used a scripted official MCP client, so neither trial measured a human gesture or a native product dialog. The public data contains both complete runs. [Plan](clarification-picker-plan.md) · [Assignments and form callback counts](clarification-picker-results.json.gz) · [Set up the picker](../../adapters/remote-picker.md)

```sh
uv run --script tests/remote_picker.py
uv run --script bench/a2a/clarification_picker.py "$host" --sdk-dir "$sdk_dir" --output /tmp/sdk-form.json
```
