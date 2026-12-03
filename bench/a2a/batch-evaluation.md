# Handoff 0.8 worker exchanges

At eight outstanding requests and an injected 8 ms worker round trip, reserving four tasks per exchange reduced p95 time to a verified answer from **89.79 to 39.12 ms** relative to Handoff 0.7 claiming one task at a time. Pipelining four ordinary claims in 0.7 reached **41.84 ms** with the same resources. The 0.8 exchange also lets a worker recover all reply and reservation IDs after losing an acknowledgement. [Worker contract](../../adapters/README.md#receive-several-tasks-in-one-turn) · [Interactive chart](batch-latency.html)

## What made the difference

Times below are pooled p95 milliseconds from the start of an A2A request to the client verifying the returned SHA-256 digest. Each arm uses one serial executor. A pipeline sends the ready completions and four independent nonblocking claims in one flush. Both four-task strategies can pick up partially filled groups. “SDK” is the official JavaScript A2A SDK 1.3.0 with its task store and a benchmark-provided durable leased worker. [SDK release](https://github.com/a2aproject/a2a-js/releases/tag/v1.3.0) · [Queue implementation](sdk_jobs.mjs) · [Digest executor](digest_worker.py)

| Worker link and requests outstanding | 0.7 claim one | 0.8 exchange one | 0.7 pipeline four | 0.8 exchange four | SDK pipeline four |
| --- | ---: | ---: | ---: | ---: | ---: |
| 8 ms injected delay, 8 | 89.79 | 89.12 | 41.84 | **39.12** | 39.00 |
| Local stdio, 8 | 13.74 | 14.81 | 12.87 | **13.12** | 13.28 |
| Local stdio, 32 | 57.88 | 57.27 | 60.36 | **52.55** | 56.59 |
| SSH to Linux VM, 8 | 10.75 | 10.53 | 10.29 | **9.69** | 11.41 |
| SSH to Linux VM, 1 | 2.49 | 2.83 | 2.63 | **2.73** | 3.16 |

The primary result met the prespecified 30% reduction target. The pooled reduction was 56.4%, and the five paired reductions ranged from 54.6% to 57.1%. Against the matched four-claim pipeline the pooled reduction was 6.5%. Four of five starts improved, with paired reductions from −1.0% to 11.3%. That missed the 10% threshold for claiming a speed advantage over pipelining. Capacity one in 0.8 took 89.12 ms. Together these controls point to fewer worker round trips per queued request as the main source of the gain. The SDK pipelined result was within 0.12 ms of Handoff’s. [Evaluation plan](batch-plan.md) · [Scorer](batch_score.py)

### When one task is slow

We added 40 ms of executor work to one randomly chosen task in each eight-request burst on the injected-delay link. Among the other seven requests, moving from 0.7 single claiming to the 0.8 four-task exchange **raised the median from 68.78 to 72.29 ms** while **reducing p95 from 138.02 to 86.99 ms**. For the matched 0.7 pipeline the fast-request median and p95 were 73.87 and 92.73 ms. There were 560 fast requests per arm. The test executor sends its answers together, so a short task can wait for a slower neighbor. Applications can submit a ready answer separately and reserve fewer tasks when service times vary. The latency of that policy remains unmeasured. [Mixed-duration observations](batch-mixed.json.gz)

## Scope and recovery

The four timing experiments verified **32,700 exact replies**, including 6,540 per configuration. Each load ran in five separately started blocks with matched inputs, randomized arm order and an independent HTTP connection pool per arm. SQLite used WAL and FULL synchronous commits. The injected link adds 4 ms on each side of every worker exchange, also counting a pipelined group as one exchange. The SSH worker actually computed the digest in a Linux ARM64 guest on the same Mac. Both profiles stayed on the host. Real WAN variance, fairness between differently paced workers and the latency of model inference remain unmeasured. [Injected-delay data](batch-delay.json.gz) · [Local data](batch-local.json.gz) · [SSH data](batch-ssh.json.gz)

- An independent worker test discarded an exchange response and killed the MCP process. Concurrent reconnecting sessions recovered the same ordered reservations and receipts. A changed exchange, duplicate claim, stale claim or another worker’s claim was refused. A forced write failure after creating replies and reservations rolled the entire exchange back.
- With the origin’s listener offline, 16 mixed-version workers processed 1,024 distinct requests. All 1,024 exact answers reached the origin after reconnection. Official Python and JavaScript clients also submitted and retrieved tasks across 0.7/0.8 peers in both directions. [Worker and interoperability checks](batch-checks.txt)
- Each timing configuration recovered completed tasks after 20 endpoint restarts. A separate pending-work suite interrupted a task before its answer committed. Across 0.7, 0.8 and the SDK fixture, all **18/18** disconnect or application-crash trials returned the original exact answer. Recovery of external side effects still depends on the executor using an idempotency key. [Pending-work trials](batch-pending.json)

## Reproduce

From the repo root, score the archived runs without installing dependencies.

~~~sh
python3 bench/a2a/batch_score.py
~~~

For fresh observations use Rust, uv, Python 3.11+, Node and npm. The SSH condition needs a trusted host alias with Python 3.11+ available as `python3`.

~~~sh
work="$(mktemp -d)"
mkdir "$work/old" "$work/js"
tar -xzf bench/baselines/handoff-0.7.0-src.tar.gz -C "$work/old"
cargo build --locked --release --manifest-path "$work/old/Cargo.toml"
cargo build --locked --release
old="$work/old/target/release/handoff"
new="$PWD/target/release/handoff"
cp bench/a2a/package*.json "$work/js/"
(cd "$work/js" && npm ci)

compare() {
  uv run --script bench/a2a/run.py --per-arm-pool --blocks 5 \
    --previous-label '0.7 atomic' --previous "$old" --worker-mode '0.7 atomic' claim-next \
    --candidate "$new" --worker-mode candidate exchange4 \
    --other-build '0.7 pipelined four' "$old" --worker-mode '0.7 pipelined four' window4 \
    --other-build 'exchange one' "$new" --worker-mode 'exchange one' exchange1 \
    --sdk-leased --js-dir "$work/js" --worker-mode 'SDK leased' window4 "$@"
}
compare --rounds 20 --worker-rtt-ms 8 --seed 804101 --out "$work/batch-delay.json"
compare --rounds 20 --concurrency 1 8 32 --seed 804102 --out "$work/batch-local.json"
compare --rounds 20 --worker-ssh "$WORKER_HOST" --seed 804103 --out "$work/batch-ssh.json"
compare --rounds 16 --concurrency 8 --mixed-work --worker-rtt-ms 8 --seed 804104 --out "$work/batch-mixed.json"
uv run --script bench/a2a/pending.py --sdk-leased --candidate-mode exchange4 --js-dir "$work/js" \
  --previous-label 0.7 --previous "$old" --candidate "$new" --out "$work/batch-pending.json"
python3 bench/a2a/batch_score.py --data-dir "$work"
uv run --script tests/workers.py --bin "$new" --compat-bin "$old" --size 1024 --workers 16 --offline-return
uv run --script tests/interop.py --bin "$new" --peer-bin "$old" --node-dir "$work/js"
uv run --script tests/interop.py --bin "$old" --peer-bin "$new" --node-dir "$work/js"
~~~
