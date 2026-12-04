# Handoff throughput on status reads and complete worker handoffs

Handoff served **47,483 verified task reads/s at 0.33 ms p95** in a three-block local test. Its previous build served **26,678/s at 0.65 ms**. Comparing within each process block, the new build gained **62% throughput** and reduced p95 by **44%** at the median. The same change yielded **598 completed digest handoffs per active burst second** locally. The JavaScript SDK application with a leased worker reached **621** on that second workload. [Read experiment](plan.md) · [Completed-handoff experiment](workflow-plan.md) · [Figure](throughput.png)

## Repeated status reads

Ten independent HTTP clients read 128 durable tasks, alternating pending and completed tasks with zero or two history entries. Every arm received the same full-content and caller-scope checks. Each timed arm ran for 20 seconds after a 12-second warmup. The table gives the individual runs in block order and the median p95 per server. Rates include client verification. [Raw observations](results.json.gz) · [Independent recount](check.py)

| Server and store | Reads/s in the three blocks | Median reads/s | Median p95 |
| --- | ---: | ---: | ---: |
| Minimal Axum, cached SQLite task | 56,116 / 55,258 / 54,546 | 55,258 | 0.27 ms |
| Handoff, new | 48,358 / 47,483 / 34,279 | 47,483 | 0.33 ms |
| Minimal Axum, SQLite task | 41,286 / 49,995 / 35,287 | 41,286 | 0.41 ms |
| Official A2A Go SDK, SQLite task store | 36,852 / 36,349 / 36,489 | 36,489 | 0.49 ms |
| Official A2A Rust SDK, SQLite task store | 35,962 / 44,035 / 32,111 | 35,962 | 0.47 ms |
| Handoff, previous | 29,840 / 26,678 / 26,193 | 26,678 | 0.65 ms |

All **14,542,542** measured requests passed, with 14,542,365 checked before cutoff. Handoff improved on its predecessor in every block. It also led the Rust SDK on both measures in all three, with a median paired throughput lead of **7.8%** and p95 reduction of **3.8%**. This fell below the registered 10% margins. Handoff led Go in two of three and uncached minimal Axum in one of three. The cached Axum control beat Handoff on both measures in every block and cleared both margins. Comparing medians across the table can give a different impression from comparing paired runs when throughput varies across blocks. The three blocks came from one shared development machine, and their observed ranges describe the uncertainty directly. The pinned Rust and Go servers were the upstream Rust HEAD (4842220) and Go v2.9.0 when checked. [Rust SDK and SQLite adapter](../status-rust/peer/README.md) · [Go SDK and SQLite adapter](../status-rust/go-peer/README.md) · [Cached Axum source](control/src/main.rs)

The gateway previously serialized status reconstruction behind the writer's store lock. The new implementation borrows a read-only SQLite connection and can reuse serialized task and history data. Each connection checks its own SQLite data_version before reuse. A commit from another connection invalidates its entries. Pending and paused tasks also carry a deadline so expiration becomes visible while the database is idle. The gateway still checks the caller and profile directory, constructs a fresh JSON-RPC envelope for each ID, and pins expired state in a write transaction. The new build also uses Tokio's default worker count. The comparison estimates the combined effect of these changes. The simple cached control applies a similar cache policy to a single owner-scoped task table and implements the read method. [Gateway change](https://github.com/AvichalDwivedi2205/handoff/commit/f52235cd8a378aea951294d385371c5e074bf121) · [SQLite data_version semantics](https://www.sqlite.org/pragma.html#pragma_data_version)

## What changed under writes

A separate writer committed an unrelated SQLite change 9.55–9.67 times per second. Under that invalidation pressure, the new gateway delivered **29,589 vs 25,236** reads/s in the first block and **33,497 vs 24,299** in the second. These paired improvements of **17% and 38%** were smaller than the 62% paired median on the quiet ledger. The new build's p95 was 0.63 and 0.53 ms, respectively, compared with 0.70 and 0.74 ms. The archive contains 2,252,475 checked attempts. The first pressure invocation stopped before timing because spawned clients imported a different runner with the same filename. The corrected driver uses an explicit path and fresh fixtures for both blocks. The writer updated a counter, so these numbers isolate invalidation overhead. [Pressure data](pressure.json.gz) · [Writer and verifier](pressure.py)

## Complete handoffs

The caller submitted fresh work. A separate worker claimed it, computed SHA-256 and returned a digest. Each timed burst ended after the caller checked all eight completed responses. The local result is the median across five fresh process blocks. Each arm completed 960 scored tasks, and every block recovered its extra completed task after a gateway restart. Handoff ran two paired profiles over local sockets. The SDK used our leased queue with a SQLite database, the official SDK handler and the same four-slot external digest worker. Both Handoff builds used the same disk durability setting. [Workflow observations](workflow.json.gz) · [Timing and scope](workflow-plan.md) · [Recount](workflow.py)

| Local route | Completed handoffs per active burst second | Median block p95 | Time to worker claim, median of block medians |
| --- | ---: | ---: | ---: |
| Handoff, new | 598 | 19.01 ms | 6.10 ms |
| Handoff, previous | 627 | 20.53 ms | 6.49 ms |
| JS SDK with leased SQLite worker | 621 | 19.32 ms | 6.15 ms |

The new build's median paired throughput ratio was 0.991 against the previous build and 0.967 against the SDK. Neither contrast qualified as a practical win. For new Handoff, the median block time from the worker claim through the caller's verified response was 2.23 ms. Time to claim includes client dispatch, gateway submission, transfer and worker scheduling.

On the physical Mac-to-Linux test, the profiles lived on separate computers, the Linux worker computed the digest, and the origin recovered each sampled task under its original ID. The receiver's independent claim log matched every input. Both Mac builds used the same Linux executable and an authenticated SSH tunnel between private sockets. The two new-build runs delivered **56.5 and 55.1** complete handoffs per active burst second. The two previous-build runs delivered **60.8 and 56.6**. Each build completed all 160 scored tasks on the link. These paired measurements provide a baseline for improving actual cross-device delivery. [Device design](device-plan.md) · [Raw handoffs and claims](device.json.gz) · [Driver and verifier](device_rate.py)

## What happened when independent sends overlapped

The sender currently waits for each authenticated receipt before sending the next message. We tested an eight-request window for adjacent independent first-turn asks to the same socket route. Both Mac builds used the same unmodified Linux receiver. Every request still used its own socket exchange and receipt. The prototype **lost throughput in both physical trials**. In block one it delivered **55.4 vs 62.0 handoffs/s**. In block two it delivered **37.5 vs 50.7**. Its p95 climbed from 125.6 to 143.4 ms in block one and from 197.7 to 323.7 ms in block two. All 320 scored handoffs across both builds had the correct independently witnessed digest. The local five-block comparison showed a median paired throughput ratio of 1.019. The physical trials failed the advancement rule, so the production build retains sequential receipt handling. [Thresholds](window-plan.md) · [Device observations](window-device.json.gz) · [Local observations](window-local.json.gz) · [Experimental patch against f52235c](window.patch)

## Socket batches on the physical link

A traced baseline found a 38.727 ms median wait from the Mac's durable queue to the start of an ask exchange. The ask exchange took a median 12.2435 ms after the local Unix connect. Linux dispatch through durable commit took 2.9532265 ms of that exchange. The reverse reply exchange had a 9.304670999999999 ms median, and the Mac took 2.583 ms from reply arrival to verified HTTP completion. The trace separates local connect from the rest of the exchange. It cannot separate OpenSSH channel setup from the remaining network time. [Phase breakdown and registered thresholds](socket-batch-plan.md) · [Raw trace](socket-phases.json.gz)

A candidate amortized those exchanges by sending up to eight adjacent packets inside one socket request after the peer advertised support. Every packet used the existing authenticated format and an individual SQLite `synchronous=FULL` transaction. Each returned receipt was authenticated and correlated independently. A failed batch exchange fell back to ordinary single-packet delivery with the same message IDs. [Transport implementation](../../../src/transport.rs)

| Physical trial | Baseline handoffs/s | Candidate handoffs/s | Baseline p95 | Candidate p95 |
| --- | ---: | ---: | ---: | ---: |
| BH | 60.7013394518422 | 90.60725548924236 | 132.433167 ms | 108.854 ms |
| HB | 53.12188171856716 | 96.33248212145898 | 139.571667 ms | 97.33475 ms |

The paired throughput gains were 49.2673% and 81.3423%. The Mac baseline was the archived `f52235c` build. The Linux baseline was the preinstalled executable used in the earlier device runs. The candidate ran on both hosts only in the candidate arms. All 320 timed digests, 32 warmup digests, all 352 independently recorded Linux claims and all 44 same-ID status checks passed. These trials use one physical link. [Raw paired physical observations](socket-batch-device.json.gz)

The five-block local comparison produced a median paired candidate-to-baseline throughput ratio of 1.0320231228655852 and p95 ratio of 0.9198316152021191. Relative to the leased SDK arm, the ratios were 1.2157301181449698 and 0.707694184019311. All 2,880 scored local tasks verified and all 15 process-block restart checks recovered the completed task under its original ID. The candidate cleared both physical gates and the local regression gate. [Raw local observations](socket-batch-local.json.gz)

A follow-up grouped the durable receiver and sender transactions within the existing batch envelope. Throughput rose from 91.14 to 136.94 handoffs/s in BH and from 87.70 to 126.87 in HB, with lower p95 in both. The five-block local median paired throughput and p95 ratios were 1.044 and 0.963. Group commit cleared the registered gate. [Phase diagnosis and thresholds](group-commit-plan.md) · [Trial results](group-commit-results.md)

## Reproduce

From the checkout, recount each published archive. The verifiers reconstruct block throughput and latency, cross-check worker claims or scope probes, and keep any failed assignments visible.

~~~sh
study=bench/a2a/status-cache
python3 "$study/check.py"
python3 "$study/workflow.py"
python3 "$study/pressure.py" --check
uv run --script "$study/device_rate.py" --check
uv run --script "$study/chart.py"
~~~

For new timing data, use two separate source trees and output paths. Build Handoff with stable Rust using `cargo build --locked --release` at 78a894c for BEFORE and f52235c for HANDOFF. The [Rust peer build](../status-rust/peer/README.md) and [Go peer build](../status-rust/go-peer/README.md) supply RUST_PEER and GO_PEER. The published comparison fingerprint-checks the original Mac comparator executables. For a new machine or toolchain, save the rebuilt executable SHA-256 digests under keys R, A and G in a JSON file before timing. R and A use the same executable. Pass that file via --peer-pins to both run.py and check.py. Each replication archive records its own pins. The cached control and both production gateways use bundled SQLite. No serving endpoint requires a public port.

~~~sh
cargo build --locked --release --manifest-path "$study/control/Cargo.toml" --target-dir target/cache-control
python3 "$study/run.py" --before "$BEFORE" --handoff "$HANDOFF" --rust "$RUST_PEER" \
  --go "$GO_PEER" --cached target/cache-control/release/cached-axum-control --out /tmp/new-reads.json.gz
python3 "$study/check.py" /tmp/new-reads.json.gz
python3 "$study/pressure.py" --before "$BEFORE" --handoff "$HANDOFF" --out /tmp/new-pressure.json.gz
~~~

For the completed-handoff comparison, use Node 22.23.4 and run `npm ci` in a temporary JS_DIR with the [benchmark package files](../package.json) and its [lock file](../package-lock.json). The runner executes identical hash work through the original leased-queue SDK fixture. Running the separate device experiment requires the Linux box to have Python 3, an installed Handoff executable at ~/.local/bin/handoff, and a configured noninteractive OpenSSH alias that can forward private sockets. The remote harness runs in a fresh temporary directory and removes it on exit. Use the same Linux binary for both Mac builds.

~~~sh
uv run --script bench/a2a/run.py --per-arm-pool --worker-mode before ready4 \
  --worker-mode candidate ready4 --worker-mode 'SDK leased' window-ready --sdk-leased --js-dir "$JS_DIR" \
  --blocks 5 --rounds 24 --concurrency 8 --seed 429107 --previous-label before \
  --previous "$BEFORE" --candidate "$HANDOFF" --out /tmp/new-workflow.json
gzip -c /tmp/new-workflow.json > /tmp/new-workflow.json.gz
python3 "$study/workflow.py" /tmp/new-workflow.json.gz
uv run --script "$study/device_rate.py" --host "$SSH_ALIAS" --before "$BEFORE" --handoff "$HANDOFF" \
  --out /tmp/new-device.json.gz
~~~

To reproduce the rejected socket experiment, build f52235c, apply [the experimental patch](window.patch) in a second checkout of that commit, and repeat the physical and local commands with these two executables. Use seed 429108 in the local runner and verifier. The published secondary data can be checked with `uv run --script "$study/device_rate.py" --check --out "$study/window-device.json.gz"` and `python3 "$study/workflow.py" "$study/window-local.json.gz" --seed 429108`.
