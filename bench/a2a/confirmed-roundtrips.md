# One fewer network request after the host answers

After a host accepts a choice, the confirmed connector now sends its answer using the extension activation from the read that rechecked the displayed question. The destination still checks the question atomically when the decision arrives. The earlier connector rechecked the question and then performed another preflight read on the same endpoint. [Registered comparison](confirmed-roundtrips-plan.md)

| Host form resumption | Earlier HTTP requests | Revised HTTP requests | Receiver result in five runs per build |
| --- | --- | --- | --- |
| Accept current question | 2 reads, 1 send | 1 read, 1 send | Correct choice committed 5/5 |
| Question changes just before the receiver processes the send | 2 reads, 1 send | 1 read, 1 send | Change detected 5/5, zero effects |
| Question changes before host resumes | 1 read | 1 read | Change detected 5/5, zero sends |
| Decline | 1 read | 1 read | Decline returned 5/5, zero sends |

For each assignment a fresh MCP process fetched the AgentCard and made one guarded task read to open the form. Including those opening requests, a successful flow went from five HTTP requests to four. The count after acceptance went from three to two. Each request was observed at a loopback HTTP server, including bearer authentication, activation on guarded calls, and resulting application effects. This measures request counts with immediate responses. WAN latency, model execution time and production task completion rates were outside the experiment. [Per-request traces, package versions and source digests](confirmed-roundtrips-results.json.gz)

The matched baseline was commit `8368a20`. The final candidate was an immutable copy of the three adapter files. The traces also retain an initial candidate observation collected while a packaging-only entry point was being added. Use a new output path for each arm.

```sh
old=$(mktemp -d)
git archive 8368a20 adapters | tar -x -C "$old"
uv run --script bench/a2a/confirmed_roundtrips.py --connector "$old/adapters/confirmed_choices.py" --output /tmp/handoff-confirmed-old.json
uv run --script bench/a2a/confirmed_roundtrips.py --connector adapters/confirmed_choices.py --output /tmp/handoff-confirmed-new.json
```
