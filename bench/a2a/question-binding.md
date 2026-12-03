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
