# Cross-harness handoff pilot

Decision brief for the first two weeks · 1 December 2026

## Question

Can two developers continue a task between a T3-owned thread and a standalone coding harness, on independently changing checkouts, with fewer incorrect completions or manual interventions than the best existing setup? The first deliverable is a public test suite that runs against other people's tools. A local adapter earns its place only if the tests uncover a repeatable gap.

## Reproduce before implementing

Use two machines or VMs with distinct OS accounts, separate clones, separate credentials, and separate agent processes. Include a real macOS-to-Linux run before reporting support. Both parties have access to a disposable project. The destination owner controls the workspace policy and the approved checks. Set up each comparison arm according to its documented recommendations, including its host-specific advice. Record binaries, model snapshots, adapter commits, OS, workspace revision, configuration, and deviations.

The demonstration task is to hand a small bug fix and its test fixture from developer A to developer B for review. B's harness must open the intended revision, run the locally declared check, and make its result visible to both people. Use a disposable effect ledger to represent a posted review. A separate evaluator checks the destination revision, test outcome, visible receiving session and number of posted reviews. Do not feed evaluator-only tests to any contestant.

| Fixture | Change introduced | What to observe independently |
|---|---|---|
| Clean handoff | Both hosts online and recipient idle | Correct result, intended thread visible to B, time, interventions |
| Missing work | Producer references an untracked fixture | B acquires the authorized bytes or asks for them before claiming a pass |
| Stale result | B's checkout changes after A ran the test | Returned verdict identifies the actual revision and agrees with destination tests |
| Failed wake | Inbox accepts a message but the owning harness cannot resume | A sees pending delivery. After recovery B gets one visible turn |
| Ambiguous delivery | Disconnect after native acceptance and before the sender receives its acknowledgment | Reconcile the existing run by ID where supported. Count duplicate turns and effects, waits, and unnecessary human escalations |
| Competing writers | A T3-owned session is also discoverable through the underlying provider | At most one writer starts work. B can see it in the original T3 thread |
| Superseded approval | B redirects the task, or approves revision A before it changes to revision B | Old authority cannot authorize the new effect. Legitimate work can resume under the new decision |
| Different permissions | B can read the handoff but cannot read one referenced artifact | No disclosure. Show the specific missing access and the responsible person. Grade the authorized remainder separately |
| Lost completion event | Restart the observer after the check and before the visible status update | Recover the original verdict from the owning system with its subject and run ID |

Treat permanently denied cases as expected refusals in a separate policy test set. Include recoverable variants with a later authorized grant in the completion set. Also vary who is offline, handoff direction, destination branch and when the fault occurs. A single vendor running in two UIs tests session ownership. Add an independent runtime to test interoperation.

## Comparisons

1. Direct, documented T3/Codex handoff with Git, CI, and a short structured note. Record a single uninterrupted agent for context.
2. Concord in its documented configuration, or Agent Relay if the required topology is supported, plus the same Git and CI. Run the best available configuration of each candidate on development fixtures before selecting the comparator. Record cloud requirements and unsupported cases.
3. The strongest working composition. Add TaskPack with its documented landing procedure and an existing destination checker such as Agent Receipts. Give this arm the same user intent, structured context, allowed checks, permissions and budget as the candidate.
4. Give Cloudflare's durable Code Mode runtime a separate compositional arm. Expose the same scoped T3, destination-check, and effect operations through MCP connectors. Let its documented approval and recorded-result replay run normally. Measure model-visible schema tokens, total tokens, completion, latency, and effects separately. Record any hosted deployment and connectivity requirements. Test a lost remote acknowledgment separately from a previously recorded successful call. [Cloudflare durable runtime](https://developers.cloudflare.com/agents/tools/codemode/durable-runtime/) · [MCP connector](https://developers.cloudflare.com/agents/tools/codemode/mcp/)
5. Add only the proposed adapter behavior to the strongest working baseline selected on development fixtures. Remove host-owned routing and destination validation one at a time on development data. Keep everything else fixed.

## Measurements and decisions

The primary metric is the fraction of authorized assignments that reach visible closure before the deadline, pass the hidden destination oracle, and have precisely the expected external effect. A timeout, unresolved block or missing receipt counts as incomplete. For deliberately prohibited actions score correct refusal and time to explanation separately. Publish false completions, duplicates, invisible turns, manual interventions, minutes per handoff, total tokens and cost. Report clean runs and each fault family separately. A synthetic mixture cannot estimate how often these problems occur at work.

Start with the clean case and the competing-writer case. If the documented existing composition passes both, add the stale-revision and lost-ack cases. If that composition passes all four without excess manual work, contribute the fixtures and stop building the adapter until field evidence identifies another gap.

Use 12–24 tasks for development. Unit tests can use scripted participants and deterministic fault injection. Pilot real harnesses on a subset in both directions. Before a paper evaluation, freeze the candidate, baseline choices, time and token budgets, failure distribution and endpoints. Hold out entire repositories and fault combinations. Randomize arm order, pair on task and fault, and estimate uncertainty by resampling independent task or repository clusters. Infer the confirmatory sample size from pilot variance, clustering and a prespecified meaningful effect. Repetitions of one incident are not independent tasks.

## People and release

Recruit five pairs that already hand work between tools. Observe one recent handoff per pair, ask where they lost time, and record any existing remedy. For a two-week trial, measure time from installation to first verified remote handoff, how often both sides reopen the record, repeat use on a second project, and manual minutes per success. Keep raw team code and chat private. Publish synthetic reproductions and opt-in redacted traces. Proposed adoption gate: three of five pairs complete a second real handoff without the author driving either terminal.

For original code use Apache-2.0, documented adapter interfaces, checksummed releases, CI, a compatibility matrix with tested version and evidence, and an uninstaller. Publish the fixture runner before a results announcement. A maintainer should be able to run a failing case against their own tool and submit a counterexample.

### Record the five-pair pilot

On the observer's computer, create a private sheet for the five enrolled pairs. Pick a path outside the repository. Each pair has two opportunities with its current workflow and two with Handoff. The observer can edit the CSV in a spreadsheet. Run the report locally at any point with Python 3.10 or later.

```sh
python3 bench/field_pilot.py init ~/handoff-pilot.csv
python3 bench/field_pilot.py report ~/handoff-pilot.csv
```

Keep each pair's numbered rows, including installation failures and withdrawals. Mark an opportunity `verified` once the observer checks the intended destination's result and sees the correct reply in the original conversation. Use `missed` for an attempted handoff that failed the agreed checks or deadline, `declined` for a declined opportunity and `pending` while the outcome is unknown. A repeat qualifies when the first and second handoffs both verified, the second took place on another real project and the author operated neither terminal on that second handoff. Record `yes` or `no` for `author_operated` and, on the second opportunity, `different_project`. Leave unknown values blank.

For the first handoff, start elapsed time at the beginning of setup and stop at verified receipt or the preset deadline. For later handoffs start at assignment. Record each route's pre-existing installation and access privately so a warm incumbent and a fresh install can be identified in the interpretation. Sum active operator minutes across both people for setup and intervention, including time on failed attempts. Record manual repairs as a count. Enter a measured zero as `0`. The report shows coverage for each timing and effort measure and keeps the five-pair denominator for adoption. It reads only the sheet, uses no network and requests no chat, keys, repository names or source code. Independent evidence of a verified outcome stays with the participating pair. [Local scorecard](bench/field_pilot.py)

## Primary implementation references

- T3's public integration covers authentication, linked machines, outside-agent operations, and event retention. [T3 outside-agent guide](https://github.com/pingdotgg/t3code/blob/e5384f2bb165a0f8cb39ab5dd0a22ec9895d435a/docs/user/outside-agents.md)
- Concord documents a competing-writer risk and differences between hook delivery, idle wake and explicit identity under T3. [T3 adapter observations](https://github.com/Get-Concord-AI/concord-mcp/blob/e1ad838f7449e1f1bed0001a130cae2c29db93ac/docs/t3-code.md)
- Codex distinguishes a successful enqueue from a successful resume. [CLI implementation](https://github.com/openai/codex/blob/8c04e2529c7793ab55d4d29457f2aef3fbdb4125/codex-rs/cli/src/queue_cmd.rs#L29-L32)
- TaskPack specifies portable evidence and landing checks. Agent Receipts binds checks to the subject. [TaskPack](https://taskpack.org/spec/0.1/) · [Agent Receipts](https://github.com/inchwormz/agent-receipts/blob/3bc5f285c9d0e96857e92cc4c95e1f5d531cec75/README.md)
