# Cost of reading recorded task times

A local Handoff gateway returned **114,688/114,688 correct task snapshots** across eight paired runs on an Apple Silicon Mac. The timestamp build passed the preregistered regression check at both loads. All reads used a real HTTP connection and an owner credential. The candidate returned an additional stable UTC status timestamp. [Registered thresholds and workload](plan.md) · [Every measured latency and executable digest](results.json.gz)

| Simultaneous readers | Median block p95 before → after | Median paired p95 ratio | Median verified reads/s before → after | Median paired throughput ratio |
|---:|---:|---:|---:|---:|
| 1 | 86.90 → 83.62 µs | 0.9523 | 12,334 → 12,908 | 1.0496 |
| 10 | 622.75 → 586.96 µs | 0.9447 | 25,183 → 25,746 | 1.0553 |

One reader had lower p95 and higher throughput on the timestamp build in all eight pairs. With ten readers, p95 rose in three pairs and throughput fell in two. The registered alert required a median paired p95 increase above 10% or a median paired throughput decrease above 10%, with at least six of eight pairs moving in the harmful direction on that measure. The observed ratios compare each pair before taking its median. [Offline recount](verify.py)

### Where the time went

Each group repeatedly requested a submitted task and a completed two-turn task, half the time with no history and half with a two-message history limit. Every response was checked against an independently constructed expected task, including original IDs, roles, text, applicable artifact, custody and the requested history. For the timestamped arm, the driver checked the time format on a setup read and required every later read of that task to return the same value. Each reader process reused one socket, warmed it with 32 checked reads and had one request in flight. The latency clock covered the HTTP request through receipt of the full body. Throughput includes caller-side decoding, checks and synchronization. There were 5,632 warm-up reads in addition to the 114,688 scored reads. Profile creation, encryption, worker activity, and fixture writes preceded timing. [Driver and expected responses](run.py)

| Verified read type | 1 reader, median block p95 before → after (µs) | 10 readers, median block p95 before → after (µs) |
|---|---:|---:|
| Submitted, default history | 80.31 → 76.54 | 624.25 → 580.96 |
| Completed, default history | 81.62 → 77.58 | 626.02 → 577.65 |
| Submitted, history limit 2 | 85.15 → 81.75 | 628.79 → 599.62 |
| Completed, history limit 2 | 91.31 → 87.54 | 626.81 → 595.40 |

| Pair | 1 reader p95, µs | 1 reader, reads/s | 10 readers p95, µs | 10 readers, reads/s |
|---:|---:|---:|---:|---:|
| 1 | 116.67 → 84.21 | 11,795 → 12,868 | 593.75 → 613.50 | 26,525 → 24,354 |
| 2 | 87.21 → 82.00 | 12,282 → 12,989 | 809.12 → 581.92 | 19,590 → 25,509 |
| 3 | 86.88 → 85.50 | 12,320 → 12,687 | 677.00 → 592.00 | 23,976 → 25,775 |
| 4 | 86.92 → 82.38 | 12,381 → 13,060 | 605.92 → 570.92 | 26,103 → 27,098 |
| 5 | 85.75 → 84.67 | 12,507 → 12,941 | 604.83 → 572.92 | 25,352 → 27,188 |
| 6 | 86.04 → 82.33 | 12,399 → 12,949 | 679.17 → 566.46 | 23,222 → 27,596 |
| 7 | 86.75 → 83.04 | 12,349 → 12,875 | 603.75 → 630.83 | 25,771 → 25,293 |
| 8 | 102.33 → 93.62 | 10,501 → 11,953 | 639.58 → 652.79 | 25,015 → 25,717 |

The patch changes the SQLite lookup, caches its prepared statement, and serializes the timestamp. This comparison measures their combined cost. Distinguishing their contributions would require an ablation. The calling processes and server shared CPU and memory on one Mac. The same two tasks stayed hot in each profile. These timings describe local reads with no concurrent writes. Remote network latency, native agent turns, high-cardinality datasets and multi-device completion need their own workloads.

### Reproduce

Python 3.11+ can independently check all expected group sizes and recompute class and overall latency quantiles and throughput from the stored raw nanoseconds and group wall times. The raw record omits the synthetic task bodies and credentials. The live verification logic is in the driver.

```sh
python3 bench/a2a/status-cost/verify.py
```

For a fresh run, build commits 08736d4330b0eb2ff3f819614319701ae696aa2b and 5dfe332423346ce7bee5040b7598b8d2d3346b84 separately with `cargo build --release --locked`. The original run used rustc 1.99.1, Python 3.12.15 and Darwin 27.2.0 arm64. The driver rejects an existing output path. One preliminary unmeasured check verified all four expected response shapes on each arm before scoring. All sixteen scored profiles finished.

```sh
python3 bench/a2a/status-cost/run.py --before /path/to/before/handoff --after /path/to/after/handoff --out /tmp/new-status-results.json.gz
python3 bench/a2a/status-cost/verify.py /tmp/new-status-results.json.gz
```
