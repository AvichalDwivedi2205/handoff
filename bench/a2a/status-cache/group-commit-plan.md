# Group durable commits on the existing socket batch path

## Baseline diagnosis

Trace one assignment over the existing private SSH socket link to `gpu-server` at `6808b32`. The baseline instrumentation patch timestamps the sender side of existing batch exchanges and local receipt writes. It preserves transaction boundaries and wire behavior. The uninstrumented 6808b32 builds are used for the paired comparison. Both hosts use locked Rust 1.99.1 release builds on fresh profiles. All 80 measured and eight warmup digests, Linux claims, and 11 same-ID status probes verified. The traced run completed 81.39059908059144 handoffs per active burst second with p95 102.359291 ms. [Raw trace](group-commit-baseline-phases.json.gz) · [Diagnostics patch](group-commit-trace.patch) · [Recount](device_phases.py)

| Phase | Median ms | p95 ms |
| --- | ---: | ---: |
| Mac queue to ask connect start | 8.8025 | 14.426 |
| Mac ask Unix connect | 0.011 | 0.017 |
| Ask connect to receipt response at Mac | 38.383 | 58.789 |
| Linux ask dispatch through durable commit | 2.739861 | 9.417361 |
| Linux durable ask to worker claim commit | 11.574333 | 23.078176 |
| Linux worker claim to completion commit | 6.5672645 | 13.0428 |
| Linux worker completion to reply connect start | 10.099472 | 34.261618 |
| Linux reply Unix connect | 0.03186 | 0.04966 |
| Reply connect to receipt response at Linux | 13.609229 | 23.598542 |
| Mac reply dispatch through durable commit | 0.373 | 0.879 |
| Mac reply commit to gateway result | 0.34 | 0.819 |
| Mac gateway result to verified HTTP response | 2.1315 | 3.704 |
| Mac reply arrival to verified HTTP response | 3.2465 | 4.469 |
| Ask exchange less this packet's Linux dispatch and commit | 33.4503195 | 54.232552 |
| Reply exchange less this packet's Mac dispatch and commit | 13.428229 | 22.816542 |
| Mac ask receipt receive and commit | 0.1635 | 0.49 |
| Mac ask response to local receipt commit | 1.121 | 2.035 |
| Linux reply receipt receive and commit | 2.4885405 | 23.595532 |
| Linux reply response to local receipt commit | 7.9827165 | 23.717488 |
| Verified HTTP response | 89.9714375 | 102.359291 |

Intervals use timestamps from one host only. The exchange includes the receiver's work for every packet in that connection. The residual subtracts one packet's dispatch and commit, so it still includes the other packets' receiver work. Worker, exchange and receipt intervals can overlap.

Grouping by the shared sender connect-start timestamp identified ten single asks and ten seven-packet ask exchanges. In the ten multi-packet exchanges, the span from first Linux dispatch to last Linux durable commit was median 24.7551915 ms, and the span from first Mac receipt receive to last Mac receipt commit was median 1.5985 ms. Replies used 18 single exchanges and 12 batches of two to seven. Their corresponding medians were 2.5125 ms at the Mac receiver and 14.0268285 ms for Linux receipt recording. These spans include lock contention, SQLite and authenticated receive work. Worker claiming and reply dispatch also show appreciable waits. This run does not isolate scheduler wake latency from ordering, outbox processing or SQLite writer contention.

## Hypothesis and advancement rule

Share a single SQLite IMMEDIATE transaction across the packets in each receiver batch and across the authenticated receipt updates at each sender. This reduces serialized durable commits for the same socket envelopes, with the largest expected savings in Linux ask receive and Linux reply receipt recording. A longer write lock or later visibility to the worker could offset the gain. The two-host completed-digest trial decides advancement. Leave worker and outbox scheduling as shipped so this comparison isolates grouped persistence.

Keep `socket_batch_v1` negotiation, envelope and limits. Process items in their original order with individual peer and authentication checks and per-packet receive savepoints. Return receipts and signal work only after the durable commit. Preserve the result shape and legacy single-packet compatibility. Retry failed deliveries on the single-packet path under their original IDs. Keep SQLite `synchronous=FULL`.

Use uninstrumented `6808b32` on both hosts in B and the candidate on both hosts in H. Keep the installed Linux executable in place and select private binaries by arm. Run BH then HB with fresh random digest payloads shared between arms within each block, eight requests per burst, one warmup and ten measured bursts. Verify every digest, each Linux claim and each same-ID status probe. Advance only with H/B throughput at least **1.10 in both** physical pairs and H/B p95 at most **1.10 in both**. Run the existing three-arm local workflow with Node **22.23.4**, seed **429110**, five blocks, 24 rounds, concurrency eight and separate connection pools. Require the median of five paired H/B throughput ratios to be at least **0.90** and the median paired p95 ratio at most **1.10**. Keep all results. A failed gate retains the 6808b32 production code and archives the experiment patch. One physical link with two orderings cannot estimate performance on other links.
