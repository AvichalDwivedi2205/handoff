# The transport delivered the task. The receiver could not parse the request.

Across eight ordinary-language sessions with Claude Code and Cursor CLI, both hosts reached the connected agent and **0/8 returned the user's ticket**. The hosts sent the requested record reference as part of a sentence on all 15 observed submissions. The application accepted only a bare reference. It returned `Unknown initial request.` to every session. The destination ledger recorded zero matching records, zero Qwen invocations, and zero committed selections. [Frozen user request and scoring](native_stream_plan.md) · [All eight sessions, tool calls and checks](native_stream_results.json)

| Native Mac host | Submission setting | Correct workflows | Executing submissions | Business calls | Elapsed seconds per assignment |
| --- | --- | ---: | ---: | ---: | --- |
| Claude Code 2.1.332, Haiku 5.5 | Default | 0/2 | 4 | 12 | 8.193, 9.013 |
| Claude Code 2.1.332, Haiku 5.5 | Opt-in streaming | 0/2 | 4 | 8 | 7.807, 8.508 |
| Cursor CLI 2026.12.02-8b70b6c | Default | 0/2 | 4 | 12 | 28.975, 27.313 |
| Cursor CLI 2026.12.02-8b70b6c | Opt-in streaming | 0/2 | 3 | 6 | 120.217, 24.616 |

Each assignment also made one Agent Card request. The opted-in sessions did issue SendStreamingMessage. The generic gateway advertised a text handoff skill and its MCP tool accepted a text argument. Neither exposed the receiver's requirement for the bare record reference. One Cursor session reached its 120-second budget after its first tool response; the 0.217 seconds beyond that budget include process teardown. Seven sessions returned a native final answer. None displayed a destination ticket or made an unrelated tool call. The loopback counting relay emitted connection-reset diagnostics when native clients closed connections. Every assignment's wire methods and destination audit were collected. [Native driver](native_stream.py) · [Gateway skill description](https://github.com/AvichalDwivedi2205/handoff/blob/5d3545a/src/a2a.rs) · [Application parser](clarification_worker.py)

The earlier scripted device experiment supplied the exact application inputs programmatically and completed all 12 assignments. These real hosts received one user request with a record reference and the user's preferred color. They received no syntax examples, retries or corrective human input. The difference illustrates a concrete adoption barrier in this strict application. It cannot estimate how often other applications or native hosts encounter it. [Scripted two-device comparison](stream-submit-device.md)

To reproduce on a trusted Linux machine with the installed receiver model, provide the original Mac gateway binary from the scripted benchmark. The controller resolves the portable connector from immutable Git revision `1660767`, uses private per-session project settings, and obtains independent Linux audit data over SSH.

```sh
uv run --script bench/a2a/native_stream.py "$host" --binary /path/to/pinned/mac/handoff \
  --output /tmp/native-requester-pilot.json
```
