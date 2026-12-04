# Amortize socket round trips on a physical Mac-to-Linux link

## Baseline diagnosis

One instrumented assignment on `gpu-server` used Rust 1.99.1 builds of `7403f81` with opt-in phase tracing on both hosts. All 80 timed and eight warmup digests, claims, and same-ID status probes verified. It completed 60.618157372669934 handoffs per active burst second at 131.265875 ms p95. The raw archive includes each task and phase timestamp. Clock subtraction uses only samples from the same host. [Raw trace](socket-phases.json.gz) · [Recount](device_phases.py)

| Phase | Median ms | p95 ms |
| --- | ---: | ---: |
| Mac durable queue to ask connect start | 38.727 | 79.510 |
| Mac ask Unix connect | 0.0385 | 0.066 |
| Ask connect to durable receipt at Mac | 12.2435 | 14.968 |
| Linux ask dispatch through durable commit | 2.9532265 | 5.774691 |
| Linux durable ask to worker claim commit | 3.2315285 | 3.621227 |
| Linux worker claim to completion commit | 4.569920 | 6.357499 |
| Linux worker completion to reply connect start | 3.170043 | 17.547794 |
| Linux reply Unix connect | 0.043868 | 0.054398 |
| Reply connect to durable receipt at Linux | 9.304670999999999 | 11.949664 |
| Mac reply dispatch through durable commit | 0.5865 | 1.004 |
| Mac durable reply to gateway result | 0.536 | 0.866 |
| Mac reply arrival to verified HTTP response | 2.583 | 3.692 |

The ask and reply exchanges spent median 8.7403215 ms and 8.6721605 ms outside receiver dispatch and commit. These residuals include SSH forwarding, transport, frame parsing outside the measured receive call, and response work. They do not distinguish SSH channel setup from transport RTT. The test uses a reverse SSH forward, and originates no collection requests. Each consecutive packet on a route waits for the prior authenticated receipt. The long sender queue and short worker and caller phases suggest reducing serialized round trips will shorten the whole burst.

## Hypothesis and advancement rule

On a socket route that advertises support during an ordinary receipt exchange, send up to eight adjacent independent root asks or pushed replies in one bounded request, keeping the existing authenticated `Packet` and receipt formats inside the socket envelope. The receiver commits each packet separately before returning its receipt. Preserve order, SQLite `synchronous=FULL`, peer checks, per-packet receipt correlation and the existing retry and replay semantics. Use ordinary exchanges for legacy peers, one-message sends, dependent asks, collection, observations, and non-socket routes. If a route fails a batch exchange, retry its packets through the existing single-message path and allow fresh capability discovery. No sleeps or group commits are part of this candidate.

Compare the archived f52235c Mac executable and the preinstalled Linux executable with candidate builds on both hosts. Use the existing eight-request digest workload, BH then HB, each with one unscored warmup and ten timed bursts. Use fresh random payloads, shared between arms within each block. Verify every digest, the independently counted Linux claims, and same-ID status recovery after each burst. Advance only if H/B throughput is at least 1.10 in both physical pairs, H/B p95 is at most 1.10 in both, and the median of five paired local H/B ratios is at least 0.90 for throughput and at most 1.10 for p95. Run the existing three-arm local workflow with Node 22.23.4 and fresh seed 429109. Keep all attempts. If the gate fails, retain the prior implementation and archive the patch and results. This experiment compares once on each order on one link, so it does not estimate performance across other networks.
