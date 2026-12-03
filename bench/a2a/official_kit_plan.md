# Upstream ACTS interoperability selection

Freeze before evaluation. Use the A2A project's Integration Testing Kit ACTS external-endpoint runner at 604239c697f03f9b1c012c918caf3bb543c8e4ed with its committed uv.lock. Its 113-test corpus is a mirror of the A2A proposal at a8c99376687151d2277a63a16a0f56f82a9e7f01. Protocol release v1.0.1 uses wire version 1.0. Do not equate green selected rows with full conformance or publication of an upstream certification. Pin initial product binary SHA-256 919c4348fbac97799ae6c8817a3d8553e65e21b175d2e7e7723d62b490e3aa65.

Run unmodified upstream test definitions and assertions. Use isolated paired local Handoff profiles and its normal scoped worker API. The deterministic text worker implements the upstream complete-task, multi-turn, long-running and stream-basic application behaviors. Give long-running work a 1.5-second processing delay to allow legitimate subscribers to attach. Use the gateway's random test credential as the runner's abstract-operation bearer, replacing the launcher's hard-coded short fixture constant in memory. Leave all request bodies, response codes, and event transformation to the upstream dispatcher and Handoff gateway. Run only JSON-RPC, binding the gateway and upstream auxiliary HTTP service to loopback. Do not run traversal, security suites, fuzzing, or authentication deviation tests.

Cases, frozen by endpoint applicability. Case IDs in the following fenced block are the source of the runner selection.

```text
CARD-DISC-001 CARD-DISC-002 CARD-DISC-003 CARD-DISC-004 CARD-DISC-005 CARD-DISC-006 CARD-DISC-007 CARD-CACHE-001 CARD-SCHEMA-001
CORE-SEND-001 CORE-SEND-002 CORE-SEND-004 CORE-GET-001 CORE-GET-002 CORE-CANCEL-002 CORE-EXEC-001
CORE-MULTI-001 CORE-MULTI-005 CORE-MULTI-006 CORE-MULTI-003
STREAM-SSE-001 STREAM-SSE-002 STREAM-SSE-004 STREAM-SUB-001 STREAM-SUB-002 STREAM-SUB-003 STREAM-MULTI-001 STREAM-MULTI-002 STREAM-RESUB-001
CORE-ERR-001 CORE-ERR-002 CORE-ERR-003 CORE-ERR-004 CORE-ERR-005 CORE-ERR-007
```

Cover public card fields and caching, blocking and immediate submission, task reads and zero history, terminal rejections, ordinary errors and recommended structured detail, two input-required questions, inferred and mismatched context, single-chunk artifacts, multiple observers and disconnect/resubscribe. Omit unsupported product paths such as message-only completion, incremental artifact chunks, client cancellation of active work, task listing, pushed notifications, and worker-published WORKING. Omit raw upstream steps because this runner deliberately strips the configured bearer on raw steps and this gateway requires authentication. No authentication substitute or result-normalizing reverse proxy. Preserve every selected pass, fail, skip and diagnostic, grouped by requirement level, and keep the initial result unchanged if the product or harness later changes.
