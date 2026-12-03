# How fast can an existing client read a durable A2A task?

At ten concurrent readers on one Apple Silicon Mac, Handoff served **29,207 checked GetTask responses/s** with a **0.518 ms p95**. An official JavaScript A2A SDK application backed by SQLite served **10,453/s at 1.686 ms p95**. A minimal Express/SQLite application served **14,328/s at 1.251 ms p95**. These are medians across six fresh server processes per implementation. Every implementation returned the expected result on every assigned read. [Frozen comparison](plan.md) · [Per-request observations](results.json.gz) · [Offline recount](verify.py)

| Readers | Implementation | Median block p50, ms | Median block p95, ms | Median checked reads/s |
|---:|---|---:|---:|---:|
| 1 | Handoff Rust gateway | 0.0712 | 0.0827 | 13,109 |
| 1 | Official JS SDK and SQLite | 0.1422 | 0.1792 | 6,543 |
| 1 | Minimal Express and SQLite | 0.1098 | 0.1381 | 8,345 |
| 10 | Handoff Rust gateway | 0.2930 | 0.5176 | 29,207 |
| 10 | Official JS SDK and SQLite | 0.7581 | 1.6857 | 10,453 |
| 10 | Minimal Express and SQLite | 0.5320 | 1.2505 | 14,328 |

The preregistered comparison divided Handoff by the control *within each block*, then took the median of six ratios. Against the SDK, the ten-reader result was **68.7% lower p95 and 2.88× throughput**. Against minimal Express/SQLite it was **59.2% lower p95 and 2.19× throughput**. At one reader the corresponding figures were **53.5% lower and 2.02×**, and **37.9% lower and 1.56×**. Handoff had the lower p95 and higher throughput in all six blocks for each of these four contrasts. All four cleared the prespecified 10% time and throughput gates. The ratio of the displayed medians can differ from the median paired ratio.

## What was served

Every block created two synthetic tasks through the ordinary Handoff gateway and worker commands. One was awaiting processing. The other had asked for a choice and stored a receipt. The full tasks were independently checked against the fixture's public message IDs, message contents, current state, custody metadata, status timestamp, context and output artifact. We seeded identical logical tasks into the two other persistent stores out of band. Every timed process started after the tasks existed on disk. Each endpoint also had a real task belonging to a different owner. All 18 server instances rejected an invalid bearer and returned the standard task-not-found error when the valid owner supplied that other task's ID. [Fixture setup and access checks](run.py)

Each reader rotated equally through the following four requests. Time stopped after receiving the complete HTTP body. The client checked the response, its byte length and the original connection before issuing another request. Throughput includes this validation. Body sizes were identical across all three implementations in every block.

| Task | Requested history | Body bytes | Median p95, one reader, Handoff / SDK / minimal (ms) | Median p95, ten readers, Handoff / SDK / minimal (ms) |
|---|---:|---:|---|---|
| Submitted | 0 | 246 | 0.0755 / 0.1793 / 0.1377 | 0.5153 / 1.6615 / 1.2268 |
| Completed | 0 | 368 | 0.0772 / 0.1779 / 0.1408 | 0.5150 / 1.6823 / 1.2533 |
| Submitted | 2 | 470 | 0.0826 / 0.1772 / 0.1374 | 0.5157 / 1.6907 / 1.2716 |
| Completed | 2 | 792 | 0.0875 / 0.1809 / 0.1391 | 0.5273 / 1.6842 / 1.2535 |

The Rust gateway reads its scoped durable message and receipt records and reconstructs the requested suffix. The JS application uses the released DefaultRequestHandler and DatabaseTaskStore on SQLite. The SDK checks tenant, owner and task ID when loading the stored task, reconstructs its SDK representation, applies the history limit, and serializes the response. The minimal read-only implementation checks the bearer in the same Express middleware, performs a prepared owner-and-ID SQLite lookup, parses a preassembled task document, slices its history and returns JSON. Each was queried over loopback with the same JSON-RPC packets, HTTP/1.1 client, persistent connections, bearer checks and load schedule. Explicit history lengths avoid any difference in the servers' default history behavior. [Both JS implementations](peer.mjs) · [SDK handler source](https://github.com/a2aproject/a2a-js/blob/29417a5bb4038f804f310ce4fffd267a9375aa90/src/server/request_handler/default_request_handler.ts) · [SDK store source](https://github.com/a2aproject/a2a-js/blob/29417a5bb4038f804f310ce4fffd267a9375aa90/src/server/database/task/store.ts)

The 129,024 timed reads used one machine, twelve visible tasks across the six blocks and a fixed, small working set. Each connection made 32 warmup reads. The measured groups lasted **0.14–0.52 seconds**. Longer-lived Node/V8 processes, larger histories, more concurrent writers, TLS, network latency and a larger working set could change the results. This is an implementation-level comparison of reading existing tasks. It does not establish a language effect, sustained fleet capacity, or a lead in cross-device task completion.

The first unscored calibration caught a missing supported JSON-RPC interface on the SDK application’s Agent Card. The SDK correctly rejected the protocol version. We added the interface, checked all probe responses and scope restrictions on freshly seeded tasks, and then ran all six scored blocks without replacements. [Initial calibration](calibration.json.gz) · [Successful calibration](calibration2.json.gz)

## Reproduce

The recorded run used macOS 27.2.1 arm64, Python 3.12.15, Node 22.23.4, JS SDK 1.3.0, better-sqlite3 12.11.1, Express 5.3.0 and Kysely 0.28.17. For offline verification, Python 3.11 or later is sufficient.

```sh
python3 bench/a2a/status-peers/verify.py
python3 bench/a2a/status-peers/verify.py --json
```

For a new run install the exact npm lockfile in a scratch directory. Provide the registered Apple Silicon Rust release binary at revision 845bb050b8d32dff42cdc1520ee36d056839476b. The driver checks its SHA-256 and the npm package versions before serving tasks. The runner uses local Unix sockets and loopback HTTP. The original archive embeds the source fingerprints, each body shape and size, clock values for all timed responses, group totals and results of both access controls.

```sh
mkdir /tmp/status-sdk
cp bench/a2a/package.json bench/a2a/package-lock.json /tmp/status-sdk/
npm ci --prefix /tmp/status-sdk
python3 bench/a2a/status-peers/run.py --node-dir /tmp/status-sdk \
  --binary /path/to/frozen/handoff --out /tmp/status-peers-repeat.json.gz
```

[Download the ten-reader chart](get-task.png) · [Vector figure](get-task.pdf) · [Render from the captured data](chart.py)
