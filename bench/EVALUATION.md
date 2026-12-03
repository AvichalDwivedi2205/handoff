# Handoff pilot evaluation

2 December 2026 · Rust 0.1.0 draft · Apple M4 host, macOS 27.2.1 arm64

**Verdict.** Handoff beat Concord's local MCP round-trip latency in this experiment. A minimal shared SQLite implementation was faster than either. In a live text handoff the existing native T3 route also returned the answer sooner. The draft has demonstrated working mechanisms and has yet to establish an end-to-end improvement or a state-of-the-art result.

## The controlled local comparison

Each of three fresh workspaces ran eight warm-up rounds and 100 measured rounds. Each round exercised all three systems in seeded randomized order with the same unique question, the same expected answer and two long-lived stdio clients. The receiver had to read the exact question and the origin had to read the exact answer. The driver passed the request ID to the receiver and explicitly triggered each read. All 300 measured exchanges completed in every arm. The table uses nearest-rank percentiles pooled over the three runs. Lower is faster.

| Warm same-machine configuration | Time to recipient's scripted read, p50 / p95 | Full four-call round trip, p50 / p95 |
|---|---:|---:|
| Handoff, separate profile databases, authenticated Unix socket | 0.729 / 1.061 ms | 1.460 / 2.026 ms |
| Concord MCP 0.26.0, two registered agents, shared workspace | 0.854 / 1.658 ms | 1.821 / 3.111 ms |
| Minimal Python shared SQLite control, one shared database | 0.140 / 0.253 ms | 0.238 / 0.434 ms |

Handoff reduced the measured round-trip p95 by 1.085 ms (34.9%) against this Concord configuration. Across the three independent process starts the round-trip p95 ranged from 1.794–2.367 ms for Handoff, 2.698–4.978 ms for Concord and 0.388–0.552 ms for the control. The run ranges describe repeatability on one machine. They cannot establish population-level uncertainty across hardware, teams or workloads. The original draft was also exercised during exploratory setup. The recorded three-arm workload is a development benchmark.

Handoff used ask/read/reply/status. Concord used update_work(prompt), inspect_work, update_work(reply), inspect_work and its product's normal storage and result schemas. The SQLite control used equivalent request and response reads with durable local writes. It relies on shared storage and trusted clients and supplies neither a cross-machine route nor a native wake mechanism. Concord's agent/task management and response content differ from Handoff's. Language, database layout, work per operation, encryption, serialization and runtime all varied. These timings cannot isolate the effect of Rust or establish a protocol-level advantage. Cold startup, human discovery, network RTT, agent inference and native wake were outside this measurement. [Benchmark driver](compare.py) · [Minimal control](sqlite_control.py) · [Raw timings, order, versions and release-binary hash](local-results.json) · [Concord](https://github.com/Get-Concord-AI/concord-mcp)

## The live native comparison

The candidate and control used the same two disposable native sessions and different synthetic echo tokens. The origin ran Codex CLI 0.172.0 and the receiver ran T3 Code 0.1.13. Each arm had one timed observation. Setup was excluded. Both resulted in the expected visible answer. The tasks were deliberately simple, used warm session history and ran sequentially with the candidate first. Their provider turn counts and interaction modes differed.

| Path | What the observer saw | Time from initiating the origin turn to observing the exact answer there |
|---|---|---:|
| Handoff | Codex invoked the real MCP tool. The ID appeared as a user message in T3 history. T3 used its own local CLI to read and reply. The return was observed at the connector by 22.313 s. The Codex queue command reported a warning. The driver explicitly resumed the origin to read handoff_status and verified the tool result and its final visible text. | 34.495 s |
| Native control | A single scoped MCP tool invoked T3's existing thread send --wait operation. The driver checked T3's assistant message and the answer in the original Codex session. | 20.179 s |

The comparison exposes a practical disadvantage on this route. The native sender can use the result in its running turn. Handoff can persist an answer while the origin is unavailable, but its observed return needed a follow-up turn. The original question already contained the echo token. The observers therefore checked tool invocation and native output as well as the final text. This exercise provides neither a blinded task-quality measure nor an estimate of average native latency. The initial exploratory headless attempt also required adding explicit, test-scoped MCP tool authorization. [Native smoke test](../tests/native_smoke.py) · [Smoke observation](native-smoke.json) · [Native control](native_control.py) · [Control observation](native-control.json)

## Remote and failure checks

- The macOS binary sent a request, Git revision and artifact over OpenSSH to an independently built binary in a Debian 13 ARM64 VM. The host received an authenticated durable receipt. The guest compared the artifact with its enrolled fixture and returned its result over the SSH-forwarded return socket. The equal and unequal cases both produced the correct verdict. The guest ran on the same physical Mac. Physical WAN links, different teams and independently developed implementations remain to be tested. [Cross-host runner](../tests/cross_host.py) · [Observations](cross-host.jsonl)
- Four CLI regression tests passed on both operating systems. They cover an offline maildrop, process restart between operations, losing the first receipt, repeated sends and replies, a changed payload under a reused ID, eight concurrent retries, altered ciphertext, wrong recipient, revocation, mismatched session configuration, positive and negative fixture checks, and stale Git HEAD. These tests exercise defined failure cases. They do not estimate a field failure rate. [Regression cases](../tests/handoffs.rs)

## What would justify a broader claim

The first decision is whether native receipt reconciliation or keeping the origin turn open when appropriate cuts user-visible time. Run a 20-pair development experiment with a direct native control and Concord. Give each arm the same connector access, scopes, task evidence and model budget. Include a warm question, a negative private-fixture verdict, an offline recipient and a reconnect after an ambiguous return. Record independently observed recipient readiness, exact native origin result, false completion, duplicate work and billed tokens. Compare Handoff with and without native reconciliation. If the native path repeatedly serves the warm case faster, prefer that path where it is available and test durable handoff on the disrupted cohort. Keep the confirmatory cases sealed.

Wider evaluation requires the independent runtime, two physical hosts, both directions, a published version matrix, Concord's recommended native integration, a Cloudflare durable Code Mode composition, matched accounting and independently scored held-out work. The agreed product gates require a five-percentage-point verified-completion improvement or a 25% lower p95 time until the addressed recipient can act, with the registered confidence, cost, completion and safety conditions. The current raw MCP measurements do not score either gate. Benchmark and publish an A2A-conformant edge separately if making a protocol claim. AgentLink already documents cross-machine session pairing, so that feature alone cannot substantiate novelty. [Decision rules](../handoff-metrics-v1.md) · [Cloudflare durable Code Mode](https://developers.cloudflare.com/agents/tools/codemode/durable-runtime/) · [A2A interoperability dashboard](https://a2aproject.github.io/a2a-itk/dashboard/) · [AgentLink](https://github.com/xorvo/agentlink)

## Reproduce

Use the build and local benchmark commands in the README. Use Python 3 and Node 22 for the comparator. The run recorded Node v22.23.4. The public npm package was @concord-ai/concord-mcp@0.26.0, the current published version when checked. The result JSON includes the generator seed, trial order and per-round timings. The native scripts use authenticated model-provider access and send synthetic messages to the explicitly selected disposable threads. The cross-host script expects an already trusted host and a remote binary. [Build and setup](../README.md)

Roman Health Ventures operates Ro. Ro documents a patient-support agent that answers questions and can help a patient draft a message for their care team. Our December 4 search found no primary source identifying a released cross-device coding-agent communication framework from that company. A feature or performance comparison with the originally named product remains unresolved. [Company identification](https://ro.co/terms-of-use/) · [Ro’s description of its agent](https://ro.co/policies/ro-ai-agent-acceptable-usage/)
