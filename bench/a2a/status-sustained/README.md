# Continuous reads across 128 durable A2A tasks

Across three 20-second measuring windows per implementation, Handoff served a median **23,138 verified task reads/s at 0.75 ms p95**. The official JavaScript A2A SDK with SQLite served **11,172/s at 1.53 ms**, and the minimal Express/SQLite control served **14,496/s at 1.20 ms**. Each server received 12 seconds of continuous warmup from ten persistent clients before its measured window. All three implementations returned the correct responses for every request. [Frozen design](plan.md) · [Raw observations](results.json.gz) · [Independent recount](verify.py) · [Shareable chart](sustained-reads.png)

| Implementation | Median verified reads/s | Median p50 | Median p95 | Verified requests including drain |
|---|---:|---:|---:|---:|
| Handoff Rust gateway | 23,138 | 0.39 ms | 0.75 ms | 1,387,226 |
| Official JavaScript A2A SDK and SQLite | 11,172 | 0.69 ms | 1.53 ms | 667,398 |
| Minimal Express and SQLite | 14,496 | 0.50 ms | 1.20 ms | 878,205 |

All **2,932,829** requests issued during the scored windows passed verification. Of these, **2,932,739** completed verification before the cutoff, with **90** outstanding requests completing immediately afterward. Another **1,873,940** responses were verified during warmup. All ten lanes read each of the 256 task/limit combinations in every arm and block. Valid callers could read the intended tasks and could not read a seeded foreign-owner task, even with its exact ID. Every server rejected an invalid bearer.

The median of the within-block ratios gives **2.07× throughput and 50.0% lower p95** against the official JS SDK application, and **1.56× throughput and 36.4% lower p95** against the minimal Express/SQLite control. Handoff won on both measures in all three blocks against each control, clearing both prespecified gates. The earlier short-window median paired throughput ratios were 2.88× and 2.19×. The magnitude decreased in this follow-up. The samples provide no estimate for a shift lasting hours or for other hardware.

| Fresh-process block | Handoff reads/s · p95 ms | Official SDK reads/s · p95 ms | Minimal control reads/s · p95 ms |
|---|---:|---:|---:|
| 1 | 23,727 · 0.75 | 11,203 · 1.53 | 14,496 · 1.20 |
| 2 | 23,138 · 0.75 | 11,172 · 1.50 | 14,956 · 1.18 |
| 3 | 22,495 · 0.77 | 10,993 · 1.54 | 14,457 · 1.20 |

Throughput varied within each window. The lowest and highest individual one-second intervals across blocks were 7,994–29,248 checked responses for Handoff, 1,880–12,902 for the SDK and 2,078–17,539 for minimal Express/SQLite. All intervals enter the results. Each implementation experienced unusually slow seconds. The driver did not instrument the cause of these dips. The study has three process blocks per implementation. Individual seconds and requests within a block share the same running processes and machine. The four probe classes in cyclic order had response bodies of 246, 384, 493 and 829–830 bytes. The last class varied with the selected choice. For a given task and limit all implementations returned the same number of bytes.

## What changed from the short comparison

The earlier study measured small groups of requests to two task IDs after 32 warmup requests per connection. Here, each server held 128 visible tasks on the same Mac. Ten persistent HTTP/1.1 clients warmed up continuously for 12 seconds, then issued reads for 20 seconds. Each connection rotated through every task at both history lengths. We ran three fresh-process blocks. Every implementation occupied each position in the schedule once. Together these changes test whether the earlier observation persists with more tasks and more time for application and runtime warmup. They do not isolate the effect of either change. [Preregistration](plan.md) · [Earlier comparison](../status-peers/README.md)

In each block Handoff processed ordinary public submissions for 64 two-turn completed tasks and 64 submitted tasks. The fixture verified each submitted state, completed state, public message ID, role, choice, custody field and receipt before seeding identical task content into the other SQLite stores. Each timed server started after persistence. The official JS 1.3.0 route used its DefaultRequestHandler, JSON-RPC handler, SQLite DatabaseTaskStore and per-owner query. The minimal Express/SQLite route read one stored task document by owner and task ID. The Rust server used its normal scoped snapshot query and reconstructed the requested history. The two JS routes used the same code and dependency lock as the earlier benchmark. [Fixture and setup](run.py) · [Both JavaScript controls](../status-peers/peer.mjs)

Before each timed arm, the runner checked the full response of every task at explicit lengths 0 and 2 and checked access with a wrong bearer and a foreign-owner task. Each timed request then checked the original TCP connection, HTTP status, full decoded JSON against its setup oracle and exact response length. Identical logical payloads also had identical byte lengths across arms in each block. The archives include raw representative bodies for all 256 request classes per arm and block.

Each response's latency extends through receipt of the full HTTP body. Throughput includes client-side JSON decoding and verification. The numerator for throughput includes requests issued and fully checked inside the 20-second measurement window. Requests issued inside the window and completed just after cutoff are included in the latency histograms and verified total. Counts, histograms with upper edges spaced 10 microseconds apart, and the drain are stored separately. The verifier checks every lane’s deterministic request order against its per-probe counters and reconciles each second’s histogram with its verified count. Histogram upper-edge p50 and p95 values can overstate an observed quantile by less than 0.01 ms. [Client and clock boundaries](sample.py) · [Raw archive](results.json.gz) · [Offline verifier](verify.py)

This is a closed-loop read workload with ten outstanding requests, one machine, a small SQLite working set that can remain in memory, and no competing writers. It measures the three tested deployments on this hardware. WAN latency, model behavior, durable writes, other runtimes, many distributed clients and end-to-end handoff completion require different measurements.

## Reproduce

Run the offline recount with Python 3.11 or later. The JSON view includes all 180 per-second throughput observations and per-second latency quantiles, the 9 server process summaries and 6 paired ratios.

```sh
python3 bench/a2a/status-sustained/verify.py
python3 bench/a2a/status-sustained/verify.py --json
```

Regenerate the PNG from the verified archive with `uv run --script bench/a2a/status-sustained/chart.py`.

A new physical run uses the release binary and npm installation described in the short comparison. Use a fresh output filename. The runner checks the pinned artifacts, constructs new scoped SQLite stores and creates a new synthetic task set for each block. [Installation and exact fingerprints](../status-peers/README.md#reproduce) · [Untimed setup calibration](calibration.json.gz)

```sh
python3 bench/a2a/status-sustained/run.py --binary /path/to/frozen/handoff \
  --node-dir /tmp/status-sdk --out /tmp/status-sustained-repeat.json.gz
```
