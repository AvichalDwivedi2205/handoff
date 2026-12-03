# Handoff 0.6 under concurrent A2A requests

On an Apple M4, eight outstanding requests completed at 19.10 ms p95 in Handoff 0.6 and 31.83 ms in 0.5, a 40.0% reduction. The median reduction across seven paired starts was 36.5%, with a range of 6.3–67.7%. All seven favored 0.6. The frozen local performance and recovery gates passed. [Evaluation plan](burst-plan.md) · [Machine-checkable score](score.py) · [Interactive chart](burst.html)

## Client-observed performance

Each request sent a unique 64-character string over A2A 1.0 JSON-RPC and waited until the client validated the returned SHA-256 artifact. Each of the four configurations returned 280 correct answers at concurrency one and 2,240 at eight. A separate stress run added 1,920 correct answers per configuration at 32. One Mac hosted all endpoints. No inference or WAN transit was in the timed path. [Primary observations](burst.json) · [32-request observations](burst32.json)

| Configuration | One, p95 | Eight, p50 | Eight, p95 | Eight, replies/s | 32, p95 | 32, replies/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Handoff 0.5 | 4.87 ms | 14.47 ms | 31.83 ms | 325 | 104.02 ms | 305 |
| **Handoff 0.6** | **3.89 ms** | **8.54 ms** | **19.10 ms** | **381** | **62.97 ms** | **484** |
| Official JS SDK 1.3.0, SQLite | 2.42 ms | 5.69 ms | 11.77 ms | 855 | 48.59 ms | 623 |
| Official JS SDK 1.3.0, memory | 2.01 ms | 5.04 ms | 9.82 ms | 965 | 41.92 ms | 706 |

The rate divides verified answers by the total elapsed time spent serving timed batches. It includes the slowest answer in every batch. It excludes the gaps when another arm ran. The 32-request experiment had three fresh starts. These closed-loop measurements do not establish sustained capacity under a fixed arrival rate.

Handoff used two separately persisted profiles, encrypted Unix socket delivery and an external MCP worker with a durable lease. The SDK used its stock request handler, an in-process executor and its official stores. Both SQLite configurations used WAL and synchronous FULL. Each endpoint had a dedicated persistent HTTP client pool. Hardware, client, work, input, protocol binding and concurrency were matched. The external result compares these runnable deployments. The Handoff version comparison holds the worker and transport topology constant. The SDK SQLite arm was faster at every concurrency tested. [Upstream release](https://github.com/a2aproject/a2a-js/releases/tag/v1.3.0) · [SDK fixture](sdk.mjs)

## Why the performance changed

The gateway previously reopened the profile database on every send and status read. Version 0.6 serializes its short database operations on a retained connection and continues to check directory ownership and peer access. Separate processes still use their own connections. When SQLite reports a busy lock, a writer now sleeps 150 microseconds before the earliest retries, then increases the interval up to 25 ms within a five-second budget. Each profile connection also retains its own public key and the most recently used peer's derived encryption key. Each packet still gets a fresh random nonce. Peer authorization stays in the database.

A separate randomized five-start comparison used the following partial builds. Adding short retries to the retained gateway produced the largest measured step. Peer-key reuse also helped on its own. Lock hold times and CPU energy were not instrumented. The comparison supports a scheduling explanation without assigning the entire gain to one change. [Partial-build observations](burst-ablation.json) · [Source patches](variants/)

| Features enabled | Eight-request p95 |
| --- | ---: |
| Version 0.5 | 22.91 ms |
| Retained gateway connection only | 22.52 ms |
| Retained connection plus shorter lock retries | 12.54 ms |
| Peer-key reuse only | 18.20 ms |
| Full 0.6 build | 11.16 ms |

## Slowest burst and repeatability

In the primary run, seven requests in one Handoff 0.6 burst took 2.0–2.05 seconds. One worker had already claimed its request by 185 ms. Six others were first claimed after 1.7 seconds. The observations identify delays on both sides of the claim boundary and do not identify the underlying cause. All seven returned the correct answer and remain in the latency and throughput figures.

A second full four-configuration run with a fresh seed measured 11.03 ms burst p95 for 0.6, 23.68 ms for 0.5 and 7.56 ms for SDK SQLite. Its slowest 0.6 burst request took 21.69 ms. A separate four-start Handoff-only diagnostic observed 6,400 verified requests across 800 bursts, with a maximum of 18.34 ms and no batch exceeding the 250 ms inspection threshold. A deliberately paused worker confirmed the diagnostic could capture a held lease before resuming. The rare stall remains unexplained. [Four-system repeat](burst-repeat.json) · [Diagnostic observations](burst-tail.json) · [Read-only diagnostic](tail.py)

In an isolated three-vCPU Ubuntu 26.04.1 ARM64 guest, eight-request p95 fell from 18.53 ms to 7.90 ms. All five starts favored 0.6, and each version returned 1,350 correct answers. This guest used its own Linux filesystem and HTTPX 0.28.1 on the same physical M4. The Mac used macOS 27.2.1, 16 GB RAM, Rust tooling 1.99.1, Node v22.23.4 and HTTPX 0.29.0. The guest used the distribution's Rust tooling 1.93.1. [Linux observations](burst-linux.json)

## Recovery and compatibility

- After every primary start, a fresh client retrieved the completed task. Restarting each endpoint preserved completed tasks in both Handoff versions and SDK SQLite. The memory store lost the task on restart. [Restart outcomes](burst.json)
- In three separately gated trials per condition, all four configurations recovered after a client disconnect. Killing every application process during execution and reopening the original task produced 3/3 exact answers for each Handoff version, about two seconds after restart with a two-second lease. SDK SQLite retained the submitted task in 3/3 at the ten-second cutoff. SDK memory lost it in 3/3. This SDK fixture had no application-level scheduler. [Interrupted-task observations](burst-pending.json)
- With wake markers unavailable, periodic scans returned 72/72 verified answers. Sixteen MCP workers also returned 1,024/1,024 distinct replies after the sender listener came back online. [Fallback observations](burst-fallback.json) · [Worker test results](burst-interop.json)
- Official Python and JavaScript clients completed tasks against mixed-version 0.5 and 0.6 profiles in both combinations. A running gateway rejected reads and sends after peer revocation. Across an outbound-only SSH route from macOS into Linux, both version combinations returned authenticated receipts and the correct verdict on matching and differing artifacts. The Linux peer ran in a VM on the Mac. [Compatibility results](burst-interop.json) · [Client tests](../../tests/interop.py)

The next useful comparison pairs the official SDK with a recoverable external executor on a second physical host. Measure time to durable acceptance, worker claim and verified reply separately, including p99 and the fraction above 250 ms. That would test Handoff against a system doing comparable work under a real network delay.

## Reproduce

Run from the repository root. The primary comparison needs stable Rust, Python 3.11+, uv, npm and Node. The checked-in SDK lockfile supplies the external control. The scorer exits nonzero if an outcome gate fails or timing records are incomplete.

~~~sh
work="$(mktemp -d)"
mkdir "$work/previous" "$work/candidate" "$work/js"
tar -xzf bench/baselines/handoff-0.5.0-src.tar.gz -C "$work/previous"
cargo build --locked --release --manifest-path "$work/previous/Cargo.toml"
tar -xzf bench/baselines/handoff-0.6.0-src.tar.gz -C "$work/candidate"
cargo build --locked --release --manifest-path "$work/candidate/Cargo.toml"
cp bench/a2a/package*.json "$work/js/"
(cd "$work/js" && npm ci)
old="$work/previous/target/release/handoff"
new="$work/candidate/target/release/handoff"
compare() {
  uv run --script bench/a2a/run.py --per-arm-pool --previous-label 0.5 --previous "$old" --candidate "$new" "$@"
}
compare --js-dir "$work/js" --blocks 7 --rounds 40 --seed 782913 --out "$work/primary.json"
uv run --script bench/a2a/pending.py --js-dir "$work/js" --previous-label 0.5 --previous "$old" --candidate "$new" --out "$work/pending.json"
python3 bench/a2a/score.py --timing "$work/primary.json" --faults "$work/pending.json"
compare --js-dir "$work/js" --concurrency 32 --blocks 3 --rounds 20 --seed 782915 --out "$work/32.json"
compare --js-dir "$work/js" --blocks 7 --rounds 40 --seed 782919 --out "$work/repeat.json"
uv run --script bench/a2a/tail.py --binary "$new" --out "$work/tail.json"
uv run --script tests/interop.py --bin "$new" --peer-bin "$old" --node-dir "$work/js" --offline-timeout
uv run --script tests/interop.py --bin "$old" --peer-bin "$new" --node-dir "$work/js"
uv run --script tests/workers.py --bin "$new" --size 1024 --workers 16 --offline-return
~~~

To reproduce the mechanism check, create three clean baseline trees. The patch sets recreate the measured partial implementations.

~~~sh
variant() {
  variant_name="$1"
  shift
  folder="$work/$variant_name"
  mkdir "$folder"
  tar -xzf bench/baselines/handoff-0.5.0-src.tar.gz -C "$folder"
  for part in "$@"; do
    patch -s -d "$folder" -p1 < "bench/a2a/variants/$part.patch"
  done
  CARGO_TARGET_DIR="$work/variant-target" cargo build --locked --release --manifest-path "$folder/Cargo.toml"
  cp "$work/variant-target/release/handoff" "$folder/handoff"
}
variant gateway gateway
variant retry gateway short-retries
variant keys peer-keys
compare --other-build gateway "$work/gateway/handoff" --other-build 'gateway + retries' "$work/retry/handoff" --other-build keys "$work/keys/handoff" --blocks 5 --rounds 25 --seed 782914 --out "$work/partial.json"
~~~
