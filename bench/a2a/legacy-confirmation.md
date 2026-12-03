# Confirmed decisions over the 2025 MCP form protocols

The connector handled all seven registered outcomes on each of MCP `2025-06-18` and `2025-11-25`. The earlier connector successfully negotiated both revisions and reported `unsupported` in every assignment, including ones where the client advertised form support. Each build used fourteen independent stdio processes. [Registered plan](legacy-confirmation-plan.md) · [Per-assignment protocol and application observations](legacy-confirmation-results.json.gz)

| Outcome at the new connector | 2025-06-18 | 2025-11-25 |
| --- | --- | --- |
| Accept the current choice | 1 guarded send, 1 correct effect | 1 guarded send, 1 correct effect |
| Decline the form | 0 sends, 0 effects | 0 sends, 0 effects |
| Cancel the form | 0 sends, 0 effects | 0 sends, 0 effects |
| Host omits form capability | Unsupported, 0 sends | Unsupported, 0 sends |
| Host supplies an unoffered choice | Rejected, 0 sends | Rejected, 0 sends |
| Question changes while a form is open | Old answer rejected, fresh opposite answer committed once | Old answer rejected, fresh opposite answer committed once |
| Question changes as the send reaches the receiver | 1 guarded send, 0 effects | 1 guarded send, 0 effects |

Each host and server negotiated its revision through an actual JSON-RPC `initialize` exchange. A scripted host observed the server's `elicitation/create` request, the exact synthetic question and the operator's configured two choices. An independent HTTP fixture checked the guard and recorded the submitted choice. In the two-question case the wording stayed identical, the message ID changed, and the first host response produced zero sends. A second elicitation and fresh host answer were necessary to commit the opposite value. The server SDK emitted `mode: form` on both revisions. The raw client accepted that field. [June 2025 elicitation](https://modelcontextprotocol.io/specification/2025-06-18/client/elicitation) · [November 2025 elicitation](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation)

The workloads exercise two wire revisions on loopback. The native handshake probe separately observed these revisions and advertised form capability on installations of Codex and Cursor. Direct observation of each native application's human-facing form and behavior remains a separate measurement. [Native capability probe](native-form-capabilities-results.json)

## Reproduction

Run both cohorts with the same benchmark controller and independent HTTP fixture. Each command needs a fresh output path. The raw results include the SHA-256 digests of the adapter sources used in each build.

```sh
old=$(mktemp -d)
git archive 0349169 adapters | tar -x -C "$old"
uv run --script bench/a2a/legacy_confirmation.py --baseline --connector "$old/adapters/confirmed_choices.py" --output /tmp/handoff-legacy-baseline.json
uv run --script bench/a2a/legacy_confirmation.py --connector adapters/confirmed_choices.py --output /tmp/handoff-legacy-candidate.json
uv run --script tests/confirmed_choices.py
```
