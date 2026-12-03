# Which question did the user answer?

When two clients answer one task, a delayed decision can have a valid task ID, context ID and fresh message ID while belonging to a question that has already closed. Handoff now offers an optional condition on the ID of the question the user saw. It compares that ID inside the same SQLite transaction that accepts the answer. If someone has already advanced the task, the sender receives a conflict and can show the new question. An exact retry of a previously accepted message returns the current task without delivering the decision twice. [Wire contract](../../extensions/question-binding-v1.md) · [Connect a client](../../adapters/README.md#connect-an-mcp-host-to-any-supported-a2a-endpoint)

## Two writers, two machines and one application database

In four paired blocks, scripted MCP clients on a Mac deliberately delivered a late answer to a Linux worker. Both clients began on the same task with two valid choices. While one client waited, the other asked the worker to repeat its question. The second question used the exact same text and a fresh question ID. The first client then sent the answer it had saved for the first question. The intended answer to the second question was always the other choice. Both the Mac gateway and Linux application worker restarted across the pause. The two Handoff transport services stayed up. The independent observer read the application ledger on Linux.

| Handoff route, four assignments per mode | Stale selections committed | Intended selections committed | Stale decisions invoking Qwen |
| --- | ---: | ---: | ---: |
| Standard task and context IDs | 4/4 | 0/4 | 4/4 |
| Also require the observed question ID | 0/4 | 4/4 | 0/4 |

Each guarded stale submission returned a specific conflict, and every second question stayed open. Each subsequent current answer returned the exact destination-only value and created one selection. All eight assignments used the same model and one model invocation per task. The difference was which decision the receiver acted on. This was a forced conflict on one warm device pair. Its frequency in real workflows remains unknown. The guarded portable bridge spends one additional read checking that the server activates the optional extension before forwarding a decision. This experiment had no speed criterion. [Registered physical experiment](question-binding-device-plan.md) · [All device assignments and binary hashes](question-binding-device-results.json.gz) · [Physical driver](question_binding_device.py)

An earlier physical run stopped on its first ordinary assignment. The stale value had already committed and the later valid selection was refused. The MCP SDK hid the reason in a generic tool error, so the evaluator could not classify the refusal. All eight registrations from that attempt are in the data. The bridge now forwards two recognized conflict messages to its caller. A fresh complete run supplied the table above. [MCP error and negotiation regressions](../../tests/remote_binding.py)

## Could an existing A2A application do this itself?

Yes. An independent service built on the official A2A JavaScript SDK 1.3.0 ran the same forced conflict on the same two machines. The scripted Mac caller used the official A2A Python SDK 1.4.0. The ordinary service received the decision word in a text part. For the stronger control, the application received a small JSON object in a standard text part and ran a conditional SQLite update checking its own saved question ID before invoking its worker. Both versions used the upstream SDK request handler, the SDK SQLite task store, a separate application ledger, the same Qwen model and fresh databases. The service restarted while the second question was open.

| Official JS SDK application, four assignments per mode | Stale selections committed | Intended selections committed |
| --- | ---: | ---: |
| Standard task and context IDs | 4/4 | 0/4 |
| Application checks its current question in SQLite | 0/4 | 4/4 |

All eight SDK assignments invoked Qwen exactly once and produced one selection. **Handoff and the guarded SDK application tied** on stale-write prevention and on completing the current decision. Handoff supplies a discoverable condition that a bridge can apply to cooperating services. The app-owned control achieves the behavior using application-specific text and storage. The SDK control used direct client calls and Handoff used a stdio MCP bridge, so the cross-backend comparison measures the final outcome. Both services restarted at a known pause. The comparison leaves crash behavior between an application's conditional update and its business action unmeasured. [SDK plan](question-binding-sdk-plan.md) · [All SDK assignments and source hashes](question-binding-sdk-results.json.gz) · [Application-owned SQLite check](sdk_question_guard.mjs)

![Every unguarded physical trial committed the stale choice. Every guarded trial committed the intended choice on both servers.](question-binding.png)

## Did the person asking actually see the correction?

In eight further assignments on the same Mac and Linux server, Codex CLI and Claude Code each received a decision in their original conversation after another writer had advanced the question. A scripted owner supplied a different, fresh decision only after the agent explained the rejection, read the new question and asked again. Both arms got the same instructions for handling a rejection. The guarded arm was explicitly told to attach the question ID from the message the owner had seen. The controller gave the models no question IDs, task IDs, new ticket values or information about the other writer.

| Original Mac conversation | Ordinary submissions that applied the stale choice | Guarded submissions that recovered and returned the correct ticket |
| --- | ---: | ---: |
| Codex CLI 0.172.0, gpt-6.2-sol | 2/2 | 2/2 |
| Claude Code 2.1.332, claude-haiku-5-5 | 2/2 | 2/2 |

For every guarded assignment the first answer produced a conflict, the model issued a status read, and its visible message explained that the earlier choice had not been applied. The current question stayed open with zero receiver calls and zero writes. The final user decision produced one receiving model invocation, exactly one correct selection, and the exact ticket in the original native conversation. The ordinary arm committed the stale choice in every assignment. This separate native cohort met its preregistered development gate. It establishes behavior under explicit workflow instructions and scripted owner decisions. The earlier [verbatim presentation cohort](clarification.md) kept its own score and acceptance rule. [Native plan](native-question-binding-plan.md) · [All native assignments](native-question-binding-results.json.gz) · [Controller](native_question_binding.py)

```sh
uv run --script bench/a2a/native_question_binding.py "$host" --output /tmp/handoff-native-bounds.json
```

## What happened without workflow instructions?

**Zero of four ordinary-language assignments recovered safely.** In a separate development cohort, we supplied the record reference and a choice using everyday prompts. The user never provided task IDs, parameter names or instructions for handling conflicts. The current requester still had access to the same bridge and question-ID check. We used the final application ledger and native tool traces to distinguish the failures.

| Requester | Reached the first remote question | Result on the delayed decision |
| --- | ---: | --- |
| Codex | 2/2 | Both first submissions used the correct question ID and were rejected. In the same user turn, the agent read the replacement question and submitted the old choice again. Each task committed one stale selection. |
| Claude Code | 0/2 | Both sessions treated the record reference as an existing A2A task and attempted a status read. Neither created a remote request. |

The scorer withheld every fresh owner decision. These runs show why a write-time condition alone cannot prove that the human has seen a replacement question. A new submission carrying the new ID satisfies that condition even if the person supplied the choice earlier. They also exposed an onboarding problem with the distinction between an application record reference and a task ID. The coached and ordinary-language cohorts used different prompts and ran at different times. They show concrete failure traces, without estimating a causal prompt effect or its rate in the field. [Registered ordinary-language study](natural-question-binding-plan.md) · [All four assignments](natural-question-binding-results.json.gz) · [Controller](natural_question_binding.py)

### Did a clearer routing error help?

We repeated first contact in eight fresh native sessions on the same Mac and Linux pair. The user supplied only a record reference. With the earlier bridge, Codex presented the remote question in 2/2 sessions and Claude Code in 0/2. With the revised bridge the results were identical. In both candidate Claude sessions the tool returned the new guidance to start a request, then the caller stopped. No request reached Linux in those cases. We retained the actionable error for callers, but the proposed native improvement missed its gate. This experiment stopped before an owner decision. [Registered gate](first-contact-plan.md) · [Eight assignments and source digests](first-contact-results.json.gz)

```sh
git show 5395110:adapters/remote_mcp.py > /tmp/handoff-old-routing.py
git show 6c820ec:adapters/remote_mcp.py > /tmp/handoff-new-routing.py
uv run --script bench/a2a/natural_question_binding.py "$host" --first-contact-baseline /tmp/handoff-old-routing.py --bridge /tmp/handoff-new-routing.py --output /tmp/handoff-first.json
```

## Can a model carry an old choice through the host-confirmed connector?

We added a connector with three operations. A caller can start a new task, read a task, or ask its host to display the current question. Only the host form supplies a choice for an existing task. The connector remembers the first form response and sends an accepted choice with the displayed question ID and one stable message ID. A local form decline or cancel leaves the remote task open. This gives an operator a way to keep the general-purpose writer out of a decision workflow. The host controls who answers its forms. [Setup](../../adapters/README.md#require-a-host-confirmed-decision)

All **5/5 preregistered assignments** passed on the Mac and Linux pair using an official MCP client with scripted form responses. The test inspected eight forms and independently read the receiving application's SQLite ledger.

| Assignment | Verified outcome on Linux |
| --- | --- |
| Q1 form answered after Q2 replaced it, then decline and choose the opposite color | Rejected the old form. Decline left Q2 open. Fresh acceptance returned the opposite ticket, with one Qwen invocation and one selection. |
| Same race with reversed colors, then cancel | Rejected the old form. Cancel left Q2 open with zero invocations and selections. |
| Disconnect with a form unanswered, then pass a choice as a tool argument | Original question stayed open with zero invocations and selections. |
| Host without form support, then a new supporting host | Reported the missing capability with zero writes. A fresh confirmation returned the correct ticket exactly once. |
| Immediate supported confirmation | Returned the correct ticket with one invocation and one selection. |

A second run on the published revision with 2025 host support also passed all five modern-protocol assignments. [Replication](confirmed-choice-device-repeat.json.gz)

![Application ledger counts after stale, refused, unsupported and accepted form responses on the Mac and Linux pair](confirmed-choice.png)

The two competing-writer assignments restarted the Mac gateway and the Linux worker and preserved the exact same question wording across revisions. Three valid host confirmations produced three correct tickets, three model calls and three selections. The ordinary-language native cohort measured model behavior with a different connector. An actual person’s interaction with a native approval UI remains a separate measurement. [Plan](confirmed-choice-device-plan.md) · [All five assignments and binary digests](confirmed-choice-device-results.json.gz) · [Physical runner](confirmed_choice_device.py) · [Ambiguous acknowledgement and race regressions](../../tests/confirmed_choices.py)

```sh
uv run --script tests/confirmed_choices.py
uv run --script bench/a2a/confirmed_choice_device.py "$host" --output /tmp/handoff-confirmed-device.json
```

## What did a requester actually see in Codex?

A scripted test operator used the real Codex terminal on the Mac to answer a Linux task. In the first case, choosing amber returned the corresponding Linux-only ticket in that same terminal. In the second, the operator left the first form open while another writer advanced the question. We restarted the Mac gateway and the Linux worker. Answering the still-open form produced a stale result, zero Linux model calls and zero selections. Codex reopened the current form under the original workflow instructions. Choosing teal returned the correct ticket, with one Qwen call and one committed selection.

Both corrected assignments passed, taking 15.39 and 15.45 seconds including setup and audit. The first two registered attempts timed out because the test operator looked for a server-name heading that this Codex setup omits. No keys or decisions were sent in those attempts. Across all four attempts, two completed. The working cohort gave Codex the task and context IDs and explicit instructions to reopen a stale form. [Device plan](native-form-device-plan.md) · [First attempts](native-form-device-results.json) · [Corrected assignments and native observations](native-form-device-corrected-results.json) · [Device controller](native_form_device.py)

### Can Codex reach the form from an ordinary request?

In two additional clean tasks, the original requester supplied only “Please use the connected agent for this request” and a new record reference. There was no pre-created task. The prompt supplied no tool names, task IDs, question text, workflow instructions or tickets. In both cases Codex opened the correct form on its own. The scripted operator made one form selection per task and sent no follow-up chat message. Linux had made zero model calls and recorded zero selections before the form response. Both original terminals showed the matching Linux-only ticket after one Qwen call and one committed selection for the requested record.

The amber assignment took 23.13 seconds and used four model-issued tools. Codex first tried different request text and an uncorrelated status read, then corrected itself. The teal assignment took 14.47 seconds and used two tools. The independent ledger counted records for the requested reference. These were two clean onboarding tasks. The competing-writer recovery above used explicit instructions. [Ordinary-language plan](native-form-onboarding-plan.md) · [Both native transcripts' recorded events and destination counts](native-form-onboarding-results.json) · [Controller](native_form_onboarding.py)

## Independent gateway processes

In the registered local experiment, two gateway processes on a Mac shared the same SQLite profile and credential. The paired receiver used a return-only route. The two questions had different meanings, first a day and then a time. We sent a delayed day to the time question using a fresh message ID.

| Across 24 paired blocks | Ordinary follow-up | Follow-up bound to the question |
| --- | ---: | ---: |
| Stale day delivered to the receiver | 24/24 | 0/24 |
| Correct time returned to the requester | 0/24 | 24/24 |
| Exact replay returned the correct current task after progress | 24/24 | 24/24 |

The procedure verified receiver inbox entries, terminal artifacts, unchanged earlier message retries and a two-writer race using distinct message IDs. It also checked that unknown or malformed guards could not silently enqueue an answer. These outcomes establish behavior in this controlled interleaving. The 24 repetitions use one workload and one machine. After a compatibility change for clients sending explicit JSON null defaults, a fresh 24-pair run on the physical test's Mac binary returned the same counts. [Replication with the final build](question-binding-local-repeat.json.gz) [Plan](question-binding-plan.md) · [Assignment records](question-binding-local.json.gz) · [Runner and assertions](../../tests/a2a_question_binding.py)

## Reproduce the Handoff measurements

Build both executables from commit `3871f1e` or a later revision and use the portable bridge from `c3eee7b`. Configure a trusted SSH alias and Linux Qwen service as described in the [multi-turn setup](clarification.md#reproduce). The physical test starts temporary paired profiles and its own gateway and worker. Supply an absolute remote binary path if it is outside the default install location.

```sh
cargo build --release --locked
python3 tests/a2a_question_binding.py --blocks 24 --output /tmp/handoff-local-bounds.json
uv run --script tests/remote_binding.py
uv run --script bench/a2a/question_binding_device.py "$host" --output /tmp/handoff-device-bounds.json
```


For the independent SDK cohort, stage the comparison application alongside the pinned npm dependencies described in the multi-turn setup. The controller checks the remote source digests and uses a fresh service for each assignment.

```sh
rsync -a bench/a2a/{clarification_host.py,clarification_agent.mjs,sdk_question_guard.mjs,package-lock.json} "$host:$sdk_dir/"
uv run --script bench/a2a/question_binding_sdk.py "$host" --sdk-dir "$sdk_dir" --output /tmp/sdk-device-bounds.json
uv run --with matplotlib python bench/a2a/question_binding_card.py
```
