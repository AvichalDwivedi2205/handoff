# Healthy single-call A2A on a Mac and a Linux worker

Freeze before collection. Test a steady two-turn text task through the actual Rust gateway on the Mac. Its local Handoff service reaches an independently persisted worker on the authorized Linux GPU machine through an SSH-forwarded Unix socket. Count requests at a loopback HTTP relay immediately before the Mac gateway. The relay changes only the discovery response's interface URL to keep subsequent requests observable. These HTTP calls reach the Mac, not the Linux machine. Model time and both device crossings are inside the end-to-end clock.

Each assignment asks for a fresh record, requires the exact Linux input-required question, then replies once with the scripted choice on the original task and context. Only the Linux application knows its two freshly generated 96-bit values. After the protocol returns, query its ledger over a separate SSH management path. Require one matching record and committed selection, one real Qwen invocation, and the exact returned value for the chosen record. No warm-up, forced slowdown, retries, reconnects or additional application-level reads by the two direct clients. Requester behavior is scripted. The bridge uses its ordinary wait behavior. All assigned rows remain in the data.

| Block | Order | Choice |
| --- | --- | --- |
| 1 | blocking, streaming, bridge | amber |
| 2 | streaming, bridge, blocking | teal |
| 3 | bridge, blocking, streaming | amber |

The official Python SDK 1.4.0 direct arms discover the card once per assignment. The blocking arm uses exactly one standard blocking SendMessage per turn. The native-stream arm uses exactly one SendStreamingMessage per turn, applying the gateway’s complete text artifact and status events without another read. The portable arm uses official stdio MCP 2.3.0, one bridge process per assignment, and one a2a_ask with wait_seconds=20 per turn, ordinary follow-up with the existing task and context. Give all arms 20 seconds per turn. Start each clock when the submitted caller operation begins, before discovery on the first turn, after discovery is cached on the second. Exclude MCP process and transport startup and all independent audit time. Report card and business calls separately, each individual row and descriptive medians per phase and arm. Three assignments per arm do not support general latency or reliability claims.

| Frozen component | SHA-256 |
| --- | --- |
| Mac Rust gateway binary | 27f81ca519fde58a1e3860b5903050f0155bd63498895d9e694c929c168350c7 |
| Rust gateway source | d23a5017f67bbc53a9f700b9fc0f26087fc85637112909956ca9c209c40eac2d |
| Linux Handoff service and worker binary | 964d3ba2541d5344226dcd0a5bf07e52733b65decb00f5d9cfa698b3a030a4df |
| Portable bridge | 0abbb88488a5f3ff2b60bdff7086a174a6a255b61d1eebac35b024e291572c0f |
| Linux receiver plus application ledger | 03accfa5553d532c13c915d64acef5fc0b43239a5e995c1cb417385925f4b43c |
| Cross-device gateway and worker setup | c12a3aab1641919e3948feb30fde373736062fbb563a7580033db5950827cede |
| SSH pair and temporary profile helper | ad00953de886e635ba34d9acceb3790887e86419f64baba6c3cf97eba0a335c6 |

A healthy direct arm succeeds only if each stage used exactly one business call and both end-to-end outputs match the private ledger. Report any lower-level response loss or incorrect reconstruction. Keep first results if defects require another experiment.
