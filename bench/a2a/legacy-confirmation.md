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

The workloads exercise two wire revisions on loopback. The native handshake probe separately observed these revisions and advertised form capability on installations of Codex and Cursor. On the corrected isolated native setup, Codex CLI 0.172.0 rendered the complete destination question and both enum values together with submit and cancel controls in 6.01 seconds. The test left the terminal untouched for 5.10 seconds, then closed it. The local A2A application recorded one guarded read and zero writes. The first registered setup exited before connecting, for 1/2 across both setups. This observed display and abandonment on one native host. [Native rendering plan](native-form-render-plan.md) · [Initial setup failure](native-form-render-results.json) · [Corrected observation](native-form-render-corrected-results.json) [Native capability probe](native-form-capabilities-results.json)

## Reproduction

Run both cohorts with the same benchmark controller and independent HTTP fixture. Each command needs a fresh output path. The raw results include the SHA-256 digests of the adapter sources used in each build.

```sh
old=$(mktemp -d)
git archive 0349169 adapters | tar -x -C "$old"
uv run --script bench/a2a/legacy_confirmation.py --baseline --connector "$old/adapters/confirmed_choices.py" --output /tmp/handoff-legacy-baseline.json
uv run --script bench/a2a/legacy_confirmation.py --connector adapters/confirmed_choices.py --output /tmp/handoff-legacy-candidate.json
uv run --script tests/confirmed_choices.py
```

## Historical official client parsers

A separate positive check launched each historical official Python client in its own pinned environment and connected it to the same frozen connector used in the comparison. SDK 1.12.4 with Pydantic 2.11.7 negotiated 2025-06-18. SDK 1.25.0 with Pydantic 2.14.4 negotiated 2025-11-25. Each parsed the actual form, including the emitted mode field, delivered the exact question and two configured options to one scripted callback, and submitted teal. The destination observed one guarded write and one corresponding effect per client. These two acceptance checks supplement the seven-case raw-wire comparison. [Client and server source digests and outcomes](legacy-sdk-smoke-results.json) · [Reproduction script](legacy_sdk_smoke.py)

```sh
uv run --script bench/a2a/legacy_sdk_smoke.py --output /tmp/handoff-historical-clients.json
```
