# Completing a handoff and claiming the next task

Handoff 0.7 adds an optional `claim_next` argument to the worker's existing `handoff_complete` MCP tool. A worker can commit its answer and reserve one eligible task from the same peer in one SQLite transaction. This saves a network round trip when work is queued. Existing clients can continue to claim after each completion. [Worker contract](../../adapters/README.md) · [Rust implementation](../../src/worker.rs)

## Time to the worker and back

With eight concurrent A2A requests and an injected 8 ms worker round trip, pooled p95 time to worker claim fell **48.4%**, from 149.24 ms with sequential calls in 0.6 to 77.02 ms with atomic next claim in 0.7. Paired reductions ranged from 47.96% to 48.14% across five starts. Each cell below contains 800 measured requests from those five starts. Times are milliseconds. [Plan](worker-turn-plan.md) · [Scorer](turn_score.py) · [Interactive chart](worker-turn.html)

| One external worker per configuration | Local claim / reply p95 | Injected 8 ms claim / reply p95 | SSH to Linux VM claim / reply p95 |
| --- | ---: | ---: | ---: |
| 0.6, sequential completion and claim | 14.93 / 15.99 | 149.24 / 157.26 | 12.07 / 12.88 |
| 0.6, pipelined completion and claim | 14.01 / 15.69 | 81.64 / 89.13 | 10.78 / 11.64 |
| **0.7, atomic completion and next claim** | **13.02 / 14.67** | **77.02 / 83.98** | **9.58 / 10.94** |
| Official JS SDK 1.3.0 with a benchmark-provided leased worker, pipelined | 12.74 / 14.18 | 75.17 / 82.40 | 9.85 / 11.04 |

Pipelining sends two existing MCP requests together. It recovered most of the round-trip cost. The new call shortened verified-reply p95 by 5.8% relative to pipelining in the injected-delay test. That fell below the prespecified 10% threshold. Its distinct advantage is the single durable decision. If the response disappears, retrying the same completion recovers the same successor, including an empty result. The SDK fixture was slightly faster on the injected link. The 0.10 ms separation in the VM reply results is too small to establish a ranking. [Injected-delay observations](turn-delay.json) · [Local observations](turn-local.json) · [SSH observations](turn-ssh.json)

With one request outstanding on local stdio, verified-reply p95 was 3.27 ms for atomic completion and 3.03 ms for sequential calls. An idle queue gives the combined operation little to save. At 32 outstanding locally, reply p95 was 63.65 ms sequentially, 58.46 ms for both pipelined and atomic completion after rounding, and 54.34 ms for the SDK fixture. The improvement depends on the queue and link.

## What the experiment measures

Each run times a blocking A2A 1.0 JSON-RPC request through validation of its SHA-256 artifact. All four arms use the same Python digest implementation, one persistent worker and the same HTTP connection-pool budgets. The inputs and arm order are matched and randomized per round. The two Handoff profiles retain WAL/FULL commits, encrypted local delivery, worker leases and authenticated receipts. Across the three final timing experiments, the runner validated 23,600 replies, 5,900 per configuration. Each configuration recovered its completed task after all 15 endpoint restarts.

The independent SDK baseline uses the upstream JavaScript request handler and database task store. We added a small single-principal SQLite job queue with a lease and restart repair so the application can resume an interrupted job with a separate worker. This fixture uses one database. It implements the claim/complete subset used by this workload. Handoff also maintains peer delivery records and supports scoped grants and historical claim replay. A comparison of these configurations includes those differences. [SDK release](https://github.com/a2aproject/a2a-js/releases/tag/v1.3.0) · [SDK queue implementation](sdk_jobs.mjs) · [Shared digest worker](digest_worker.py)

The injected-delay driver waits 4 ms on either side of a worker exchange, including one exchange for a pipelined pair. It models serial round trips and excludes packet loss and variable WAN delay. For the SSH run, the executor actually ran in an isolated ARM64 Ubuntu VM over OpenSSH. Both profiles and SQLite storage remained on the Mac. Claim time in this run ends when the origin receives the worker's claim observation over SSH, keeping elapsed time on one clock. Reply time always ends at the HTTP client. The VM shares the Apple M4 with the Mac. A separate configured host rejected SSH authentication, so the physical two-machine measurement remains open.

## Faults and compatibility

- The test discarded both worker responses and killed the worker process. After reconnecting, the original completion recovered its reply ID and the already-held successor. A changed answer was refused. Replaying an empty successor after new work arrived left that work available. A replay after the successor completed reported its updated state.
- A transaction fault during successor recording rolled back the reply and left the original lease held. Adding `claim_next` to the replay of a legacy completion is rejected. The regular completion path retains its original response shape.
- A mixed pool of 16 workers processed 1,024 distinct tasks while the sender listener was offline. Half requested atomic successors. All 1,024 answers reached the origin after reconnection. Official Python and JavaScript A2A clients exercised mixed 0.6/0.7 peer versions in both directions. [Worker and SDK checks](turn-checks.txt)
- All three tested durable configurations returned the exact original answer in 3/3 client-disconnect trials and 3/3 whole-application restart trials. The two-second lease allowed another worker to resume unfinished work. External side effects still need an application idempotency key. [Fault observations](turn-pending.json)

Two exploratory changes, reusing a worker's long-wait threads and filtering gateway wakeups by reply ID, gave inconsistent or small gains and were dropped. After the first timing run we tightened replay behavior for a completion originally submitted without the flag. All three final comparisons were rerun using the original seeds and the final binary. The initial raw results are retained separately. [Initial timing archive](turn-before-replay-check.tgz)

## Reproduce

From the repository root, use a release build of each version, the locked npm dependencies, Python 3.11+ and uv. A local run does not require an SSH host. The SSH run needs a trusted OpenSSH alias with Python 3.11+ available as `python3`. The driver sends the small digest program over SSH for the duration of the run. It does not install software on the worker.

~~~sh
work="$(mktemp -d)"
mkdir "$work/base" "$work/v07" "$work/js"
tar -xzf bench/baselines/handoff-0.6.0-src.tar.gz -C "$work/base"
tar -xzf bench/baselines/handoff-0.7.0-src.tar.gz -C "$work/v07"
cargo build --locked --release --manifest-path "$work/base/Cargo.toml"
cargo build --locked --release --manifest-path "$work/v07/Cargo.toml"
old="$work/base/target/release/handoff"
new="$work/v07/target/release/handoff"
cp bench/a2a/package*.json "$work/js/"
(cd "$work/js" && npm ci)
compare() {
  uv run --script bench/a2a/run.py --per-arm-pool --js-dir "$work/js" --sdk-leased \
    --previous-label '0.6 sequential' --previous "$old" \
    --other-build '0.6 pipeline' "$old" --worker-mode '0.6 pipeline' pipelined \
    --candidate "$new" --worker-mode candidate claim-next --worker-mode 'SDK leased' pipelined \
    --blocks 5 --rounds 20 "$@"
}
compare --worker-rtt-ms 8 --seed 716814 --out "$work/delay.json"
compare --concurrency 1 8 32 --seed 716815 --out "$work/local.json"
# Set WORKER_HOST to a trusted SSH alias when reproducing this condition.
compare --worker-ssh "$WORKER_HOST" --seed 716816 --out "$work/ssh.json"
uv run --script bench/a2a/pending.py --sdk-leased --candidate-claim-next --js-dir "$work/js" --previous-label 0.6 --previous "$old" --candidate "$new" --out "$work/pending.json"
python3 bench/a2a/turn_score.py --timing "$work/delay.json" --faults "$work/pending.json"
uv run --script tests/workers.py --bin "$new" --size 1024 --workers 16 --offline-return
~~~
