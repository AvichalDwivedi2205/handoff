# Native Claude-to-Codex receipt lookup

**Handoff and Agent Bridge each returned two exact first-turn receipts on their working routes.** Handoff used one source tool call per assignment. Agent Bridge used three when Claude combined its ten-second wait with a read scoped to the original request. The two observations per working route do not establish a latency lead. [Matched assignments](native-aged.json) · [Scoped-read assignments](native-target-peek.json) · [Download the chart](native-receipts.png)

Claude Code 2.1.332 (`claude-haiku-5-5`) sent a private record reference to a separate real Codex 0.172.0 session (`gpt-6.2-sol`) on the same Mac. Only the receiver could call the business tool to commit the lookup and obtain its random receipt. A pass requires the exact receipt as the original Claude session's first final answer within 120 seconds, a single business call and committed row, and the reference and receipt in the addressed Codex thread. All prompts named each product's transport tools. The source could finish early and the driver never reopened its turn. [Plan](plan.md) · [Driver](native.py)

Handoff used its signed local socket delivery, native Codex notice and blocking MCP ask. Agent Bridge v4.10.3 used its published MCP sender, Codex alias binding and foreground native channel, plus its manual Claude MCP inbox long-poll with a ten-second wait. Its daemon resumed the enrolled thread using the Codex App Server. The two source tools and private receiver tools were explicitly allowed. Enrollment required no click or machine-wide install here. Agent Bridge normally offers a Claude channel-owner plugin with its own watcher. We selected its tools-only configuration for the project-scoped MCP comparison. The release notes report successful saved-chat checks using two Macs. [Upstream release](https://github.com/EthanSK/agent-bridge/releases/tag/v4.10.3) · [Claude channel owner](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/README.md#L424) · [Native receiver and enrollment](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/codex-channel/README.md#opting-the-current-codex-task-in-the-10-second-version) · [Upstream Claude receive tool](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/mcp-server/src/tools.ts#L919-L943)

## Receivers idle for at least 125 seconds

All four enrolled Codex threads completed one lookup with exactly one call and committed row. Handoff returned both receipts to the originating Claude turn. Agent Bridge accepted both requests and both replies, but neither first-turn Claude response contained its receipt through the ordinary tools-only long-poll. After three ten-second reads, both Claude sources ended their turns themselves. [Four matched assignments](native-aged.json)

| Block and route | Idle at first submission | Seconds until Claude finished | Exact first-turn receipt |
| --- | ---: | ---: | --- |
| 1 · Agent Bridge | 127.605 | 37.776 | No |
| 1 · Handoff | 163.811 | 17.887 | Yes |
| 2 · Handoff | 182.840 | 16.878 | Yes |
| 2 · Agent Bridge | 201.042 | 38.575 | No |

Every receiver rollout stayed unchanged until source launch. Order was reversed by block, so Handoff was 36.206 s older in the first block and Agent Bridge was 18.202 s older in the second. Handoff records submission in whole wall-clock seconds. Both Agent Bridge channels claimed the request, resumed the original thread and logged a completed turn without any ownership deferral. During the second case an independent reader found the matching request ID and exact receipt in the expected Claude inbox while the source's tool reported empty timeouts. Two tasks per route offer no reliable speed or product-wide ranking. [Agent Bridge ownership rule](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/codex-channel/README.md#L250-L272)

This outcome is consistent with the manual reader's implementation. In the tools-only role the watcher is disabled. Once the initial empty inbox is cached, ordinary reads reuse it until invalidation; the long-poll timeout returns an empty result directly. The same tool also supports a nonmutating target-specific peek with an exact reply-to filter. [Tools-only watcher](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/mcp-server/src/index.ts#L977-L1015) · [Inbox cache](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/mcp-server/src/inbox.ts#L548-L566) · [Timeout and receive path](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/mcp-server/src/tools.ts#L1198-L1225)

## Supported target-specific read

In two separately registered upstream assignments, Claude kept the send ID, made its ordinary ten-second wait, then called the same receive tool with `target="claude-code/default"`, the original `reply_to` and `wait=false`. Both returned the exact receipt on the first target-specific read. End-to-end times were 16.950 and 16.201 s. Both source turns made three calls each. Both Codex receivers committed exactly one lookup. The checker matched the receipt and reply ID in the outbox and confirmed the file remained in the correct private Claude inbox after the nonmutating read. A subsequent audit of both private source sessions matched the original send acknowledgment to the peek filter and found the exact final receipt in the peek result. Idle ages at send were 127.890 and 145.984 s. The change affected only the source's read instructions. [Registered ablation and outcomes](native-target-peek.json) · [Direct target-directory read](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/mcp-server/src/inbox.ts#L660-L690)

## Earlier assignments

| Registered condition | Handoff | Agent Bridge | What happened |
| --- | --- | --- | --- |
| Original configuration | 0/2 | 0/2 | Common clean seed had transportless MCP entries. Both products stopped before the source turn. |
| Corrected seed, fresh receivers | 2/2 | 0/2 | Handoff returned the receipts in 18.826 and 16.585 s. Our collector incorrectly parsed a text-only Agent Bridge service status as JSON. |
| Corrected service check | — | 0/2 | Both local sends were acknowledged in the default mailbox. The scoped receiving daemon watched a different one. |
| Aligned mailbox, fresh receivers | — | 0/2 | Both sources ended at 27.018 and 27.484 s with zero receiver calls or commits. On the first, a live observer saw the scoped channel claim the message and defer on recent foreign activity. The second's reason was unobserved. |

The collector's mailbox mistake exposed a difference between the components. The Codex channel honors `AGENT_BRIDGE_HOME`. The Node MCP uses `.agent-bridge` under its OS home. We removed only the two identified synthetic messages and their two outbox copies from the default mailbox. Shared logs remained. The corrected assignments give the upstream Node MCP subprocess a private OS home and verify its resolved inbox before sending. [Original](native-results.json) · [Seed correction](native-corrected.json) · [Service check](native-service-corrected.json) · [Scoped mailbox](native-mailbox-corrected.json) · [Channel paths](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/codex-channel/src/paths.js#L41-L71) · [MCP paths](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/mcp-server/src/config.ts#L57)

The authorized Linux host ran native Codex against its installed Ollama model and answered a separate READY check. Mac loopback SSH port 22 was closed and we had no preconfigured Agent Bridge return route from Linux to that Mac. We kept the native comparison on one machine. The earlier physical study exercised Agent Bridge’s published SFTP functions through a benchmark adapter. [Earlier cross-device study](../RECONNECT.md#live-claude-code-and-ollama-comparison) · [Agent Bridge SSH prerequisites](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/README.md#L41-L47)

## Reproduce the aged cohort

Use disposable local projects with both native models authenticated, Python 3.11+, uv, Git, Node/npm and the release Handoff binary. The fresh and aged cohorts used different Handoff binaries. Their digests appear in the assignment files. These commands make live model calls in four matched and two ablation sessions.

```sh
work=$(mktemp -d)
git clone --quiet --depth 1 --branch v4.10.3 https://github.com/EthanSK/agent-bridge.git "$work/bridge"
(cd "$work/bridge/mcp-server" && npm ci --ignore-scripts && npm run build)
cp target/release/handoff "$work/handoff"
uv run --script bench/agent-bridge/native.py "$work/bridge" --binary "$work/handoff" --aged-cohort --output "$work/aged.json"
uv run --script bench/agent-bridge/native.py "$work/bridge" --binary "$work/handoff" --target-peek-ablation --output "$work/peek.json"
```
