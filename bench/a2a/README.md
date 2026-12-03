# A2A latency and interrupted-task recovery

The next experiment compares Handoff 0.6 and 0.5 with fresh SDK controls, separate connection pools and bursts up to 32. [Handoff 0.6 results](burst.md)

Handoff 0.5 wakes the delivery process, remote worker and waiting gateway after SQLite commits. On an Apple M4, its p95 for one outstanding request fell from 1,275.67 ms to 11.40 ms. The official JavaScript SDK with its SQLite store took 7.63 ms with an in-process executor. The difference matters when choosing a system for a worker in another process that may disappear partway through a task.

## Time to the verified answer

The client timed a blocking A2A 1.0 JSON-RPC SendMessage until it validated the SHA-256 artifact. The values below are milliseconds. Each arm received 75 measured requests at concurrency one and 600 in bursts of eight. Five fresh process starts each contributed 15 matched rounds at each concurrency. Start-up, model inference and WAN transit are outside the clock. All 2,700 answers matched. [Plan](plan.md) · [Individual observations, versions and build hashes](local.json)

| Configuration | One, p50 | One, p95 | Eight, p50 | Eight, p95 | Range of eight-request p95s across starts |
| --- | ---: | ---: | ---: | ---: | ---: |
| Handoff 0.4 | 1,267.98 | 1,275.67 | 1,271.69 | 1,288.98 | 1,287.39–1,289.80 |
| Handoff 0.5 | 5.34 | 11.40 | 21.63 | 42.17 | 33.18–98.78 |
| Official JS SDK 1.3.0, SQLite | 4.14 | 7.63 | 11.55 | 20.51 | 16.92–21.81 |
| Official JS SDK 1.3.0, memory | 2.89 | 6.31 | 11.77 | 19.19 | 17.95–20.89 |

The Handoff builds used the same two durable profiles, encrypted Unix socket delivery and separate leased MCP worker. The SDK arms used the upstream request handler, one in-process digest executor and either the official database store or the memory store. The database store used its own migrations, SQLite WAL and synchronous FULL. Work, client, transport binding, bearer check and concurrency were matched. Process boundaries, language and durability operations differed. The external comparison measures these runnable configurations. Only the two Handoff builds isolate a change to the Handoff implementation. [SDK release](https://github.com/a2aproject/a2a-js/releases/tag/v1.3.0) · [Official persistent stores](https://github.com/a2aproject/a2a-js/blob/v1.3.0/docs/persistent-stores.md)

The candidate met the prespecified threshold at every start. Its single-request p95 ranged from 11.00 to 13.37 ms. Tail latency varied more under bursts. The 75 single-request observations give a coarse tail estimate. These ranges measure variation on one host rather than uncertainty across machines.

A separate ARM64 Ubuntu guest reproduced the direction of the improvement. Across two fresh starts, serial p95 fell from 1,278.94 to 10.99 ms and burst p95 from 1,289.77 to 34.74 ms. Each build returned 144/144 correct answers. The guest ran on the same physical Mac with its own filesystem and Linux inotify backend. That check used its distribution’s HTTPX 0.28.1 and compared Handoff builds only. [Linux observations](linux.json) · [Interactive latency chart](latency.html)

## Mechanism and fallback

The outbox service previously slept for up to 500 ms between scans. A waiting worker checked for work every 150 ms, and the gateway waited on an increasing timer for the returned answer. Each could sleep just after the next stage became ready. The candidate writes a one-byte wake signal after a commit. Native filesystem watchers wake the relevant process, which checks the authoritative database. Coalesced or missed signals are covered by the periodic checks.

In two separate fault runs, the three types of signal marker were made unavailable before launch. All 72 measured answers still matched. The pooled p95 rose to 771.04 ms at concurrency one and 1,288.21 ms at eight. This supports the timing explanation. Timer phase, run size and scheduling affect the precise fallback values. [Fallback observations](fallback.json)

## Recovery without resubmission

In each fault trial, the client received a task ID while execution was gated, closed its connection and confirmed the task was pending from another connection. In the crash condition every application process was killed, including the Handoff delivery services and worker. Only persisted storage and configuration were retained. The observer reopened the executor gate and requested the original task ID for up to ten seconds. Each cell represents three fresh trials. [Fault driver](pending.py) · [Observations](pending.json)

| Configuration | Client disconnect only | Whole application restarted during execution |
| --- | --- | --- |
| Handoff 0.4 | 3/3 exact | 3/3 exact |
| Handoff 0.5 | 3/3 exact | 3/3 exact |
| SDK SQLite | 3/3 exact | 3/3 still submitted at ten seconds |
| SDK memory | 3/3 exact | 3/3 task missing |

Handoff 0.5 returned the exact answer roughly two seconds after the restarted stack was ready, using a two-second worker lease for this test. An SDK-backed application can implement a job scheduler to resume unfinished work. The upstream database store alone retained the pending record in this configuration. Completed tasks were also tested separately in all five timing runs. Both Handoff versions and the SDK SQLite store recovered completed answers after an endpoint restart. The memory store lost them. These fault injections use deterministic, repeatable work. External side effects still require an application idempotency key.

## Separate MCP workflow

Three additional fresh workspaces exercised two persistent MCP clients for 100 warm measured rounds per arm. The driver explicitly prompted the recipient to read the request, reply, and let the origin read the answer. All 300 exchanges per arm succeeded. Handoff 0.5’s p95 was 1.665 ms, Concord MCP 0.26.0’s was 2.543 ms, and a minimal shared-SQLite control’s was 0.274 ms. The control assumes shared trusted storage. Concord and Handoff expose different tools and storage semantics. These values belong to the four-call MCP workload and cannot be combined with the A2A HTTP figures. [Raw MCP data](local-mcp.json) · [MCP runner](../compare.py) · [Concord implementation](https://github.com/Get-Concord-AI/concord-mcp)

## Reproduce from the repository root

Requires Rust, Python 3.11 or later, uv, Node.js, npm and a macOS or Linux workspace. Use an absolute path for the working directory. npm installs the official SDK and its SQLite driver from the benchmark lockfile.

~~~sh
work="$(mktemp -d)"
mkdir "$work/previous" "$work/candidate" "$work/js"
tar -xzf bench/baselines/handoff-0.4.0-src.tar.gz -C "$work/previous"
tar -xzf bench/baselines/handoff-0.5.0-src.tar.gz -C "$work/candidate"
cargo build --locked --release --manifest-path "$work/previous/Cargo.toml"
cargo build --locked --release --manifest-path "$work/candidate/Cargo.toml"
cp bench/a2a/package*.json "$work/js/"
(cd "$work/js" && npm ci)
old="$work/previous/target/release/handoff"
new="$work/candidate/target/release/handoff"
uv run --script bench/a2a/run.py --js-dir "$work/js" --previous "$old" --candidate "$new" --seed 908173 --out "$work/local.json"
uv run --script bench/a2a/run.py --js-dir "$work/js" --previous "$old" --candidate "$new" --fallback --blocks 2 --rounds 4 --seed 241379 --out "$work/fallback.json"
uv run --script bench/a2a/pending.py --js-dir "$work/js" --previous "$old" --candidate "$new" --out "$work/pending.json"
npm install --prefix "$work/concord" @concord-ai/concord-mcp@0.26.0
python3 bench/compare.py --bin "$new" --concord-bin "$work/concord/node_modules/.bin" --output "$work/local-mcp.json"
~~~
