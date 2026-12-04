# Durable A2A task reads on Handoff, the official Rust and Go servers, and minimal Axum

The official A2A Rust SDK with a SQLite task store served **43,409 verified reads/s at 0.36 ms p95**. Handoff served **25,936/s at 0.67 ms p95**. The Rust SDK, the Go SDK and minimal Axum each served more reads per second with lower p95 latency than Handoff in all four process blocks. All three exceeded the practical margin registered before timing. [Raw data](results.json.gz) · [PNG with each block](rust-go-reads.png) · [Predeclared decision rule](plan.md)

| Server | Median verified reads/s | Four-block range, reads/s | Median block p95 | Verified measured reads |
| --- | ---: | ---: | ---: | ---: |
| Minimal Axum with SQLite | 45,354 | 39,738–53,304 | 0.34 ms | 3,675,043 |
| Official A2A Rust SDK with SQLite | 43,409 | 34,621–47,115 | 0.36 ms | 3,371,123 |
| Official A2A Go SDK with SQLite | 33,597 | 31,768–35,030 | 0.56 ms | 2,679,854 |
| Handoff | 25,936 | 22,863–30,112 | 0.67 ms | 2,096,987 |

Within matching blocks, the Rust SDK's median throughput advantage over Handoff was **1.58×**, and its median p95 was **43% lower**. Minimal Axum led Handoff by 1.79× and Go by 1.27× on paired throughput. Paired ratios and ratios of table medians are different statistics. The table ranges are the observed minima and maxima. Four process blocks on one machine do not give a population estimate across hardware or network conditions.

All **11,823,007** measured requests passed verification. Of these, 11,822,847 completed before cutoff, with 160 draining afterward. An additional 7,393,580 responses passed during warmup. Matching successful responses had identical byte lengths for Handoff and both Rust controls. The largest Go difference was five bytes, from timestamp formatting and a trailing newline. No scored assignments failed. The earlier JavaScript comparison was a separate cohort. [JavaScript results](../status-sustained/README.md)

## What the clients asked for

Ten independent clients repeatedly issued JSON-RPC GetTask over persistent HTTP/1.1 connections to a fresh server on a single Apple M4 Mac running macOS 27.2.1. Each process block began with 64 submitted and 64 completed tasks and a separate caller's task. Clients requested zero or two history entries. They checked the entire decoded response, including task ownership probes before timing and exact status, history, metadata, artifacts and receipt contents. The servers rejected an invalid bearer and a request for the foreign task with a valid bearer. [Registered design](plan.md) · [Qualification archive](calibration.json.gz) · [Client implementation](../status-sustained/sample.py)

Each block used a new set of tasks, preserved across all four servers in that block. All four servers occupied each execution-order position once. Each timed run followed 12 seconds of continuous warmup on the same connections. Throughput counts responses checked before the 20-second cutoff. Latency runs from starting a request to receiving the entire body and includes in-flight requests that drained after cutoff. Latencies are reported at the upper edge of 10 µs buckets. Clients ran closed-loop, so the timing describes ten outstanding readers. [Runner](run.py) · [Offline recount](check.py)

## What the servers did

| Server | Implementation used for each successful read |
| --- | --- |
| Handoff | Production Rust gateway at revision 845bb05 reads its own normalized SQLite message and receipt records and reconstructs the requested history. [Gateway read path](https://github.com/AvichalDwivedi2205/handoff/blob/845bb050b8d32dff42cdc1520ee36d056839476b/src/a2a.rs#L657) |
| Official A2A Rust SDK | Upstream JSON-RPC router and default handler at 4842220, with our read-only SQLite TaskStore. The manifest declares 0.6.0. The crates.io release carrying that version was built from an earlier commit. [Source pins and adapter](peer/README.md) |
| Minimal Axum | Same executable, Axum runtime, bearer check, typed decoder and SQLite query as the Rust SDK arm. A short handler implements GetTask. [Source](peer/src/main.rs) |
| Official A2A Go SDK | Upstream JSON-RPC transport and default handler at v2.9.0, with our read-only SQLite TaskStore and ten available connections. [Source pins and adapter](go-peer/README.md) |

Handoff enters a blocking worker, takes a shared store mutex, checks the profile directory and peer, and reconstructs the current scoped view. The Rust SDK adapter gives each active Tokio worker its own read-only connection. Both SDK adapters read a complete persisted task by owner and ID and decode it on every request. The Rust peers use bundled SQLite 3.46.0. The Go peer links system SQLite 3.54.1. The comparisons measure the full server and store together. The contract under test is a correct scoped read. Seeding and concurrent writes, cold storage, TLS, remote delivery, model inference, task recovery and installation time fall outside these timings.

## Reproduce

The standard-library verifier reads the archived scope checks, responses, per-client request counts and latency histograms. It also checks the source digests and the original calibration archive. Run it from the checked-out repository with Python 3.12 or later.

```sh
python3 bench/a2a/status-rust/check.py
uv run --script bench/a2a/status-rust/chart.py
```

For a fresh run, use the [frozen Handoff executable](../status-peers/README.md#reproduce) and build the [Rust peers](peer/README.md) and [Go peer](go-peer/README.md). Set HANDOFF, RUST_PEER and GO_PEER to their paths. Choose new output filenames for each run. The driver enforces the registered Handoff executable digest, then binds every peer executable and adapter source to the calibration. A build on another platform will produce a different executable digest and requires a separately registered run.

```sh
python3 bench/a2a/status-rust/run.py --handoff "$HANDOFF" --rust "$RUST_PEER" --go "$GO_PEER" \
  --calibration --out /tmp/a2a-calibration.json.gz
python3 bench/a2a/status-rust/run.py --handoff "$HANDOFF" --rust "$RUST_PEER" --go "$GO_PEER" \
  --qualified-by /tmp/a2a-calibration.json.gz --out /tmp/a2a-scored.json.gz
python3 bench/a2a/status-rust/check.py /tmp/a2a-scored.json.gz --calibration /tmp/a2a-calibration.json.gz
```
