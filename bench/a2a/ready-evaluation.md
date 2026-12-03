# Returning short answers while a worker is busy

In a burst with seven quick tasks and one 40 ms asynchronous wait, the Handoff ready worker reduced the median time for a quick task to reach its caller from **70.27 to 29.58 ms**. A fresh-seed replication measured **67.42 to 27.45 ms**. Both Handoff configurations used the same 0.8.0 Rust binary, four execution slots, one worker process and at most one exchange in flight. The adapter sends finished answers and fills free slots while other handlers continue. The control runs handlers concurrently and waits for the whole group before sending. [Integration guide](../../adapters/README.md#return-short-answers-while-another-task-is-running) · [Plan and gates](ready-plan.md)

## Measurements

Each cell shows the first experiment and the replication in milliseconds. The client clock starts before sending an A2A request and stops after checking the returned digest. Each workload had five fresh starts, 24 rounds per start and eight simultaneous requests per round. Both four-slot schedulers use the same inputs and add 8 ms to each worker round trip. Each mixed-workload median includes 840 quick replies per configuration per experiment.

| Worker configuration | Quick-task median with one slow task | All-task p95 with one slow task | All-task p95 with uniform work |
| --- | ---: | ---: | ---: |
| Handoff, serial execution and batch replies | 69.45 / 68.28 | 81.02 / 82.62 | 37.67 / 35.49 |
| Handoff, four concurrent tasks and batch replies | 70.27 / 67.42 | 82.24 / 80.82 | 36.46 / 36.85 |
| **Handoff, four concurrent tasks and ready replies** | **29.58 / 27.45** | **77.63 / 76.46** | **37.24 / 34.18** |
| JS SDK 1.3.0 leased queue, four concurrent tasks and ready replies | 29.33 / 28.29 | 77.25 / 75.94 | 37.86 / 36.56 |

The fast-task median improved in all ten paired mixed-workload starts. The pooled reductions were 57.9% and 59.3%. The mixed all-task p95 fell by 5.6% and 5.4%. For uniform work, p95 was 2.2% worse in the first experiment and 7.2% better in the replication. Both experiments met the predefined gates, including the 10% limit on uniform-work regression. The SDK fixture used the identical ready scheduler, with pipelined ordinary claim and completion calls. Its mixed fast-task medians landed within 1 ms of Handoff’s in both experiments. [First mixed run](ready-mixed.json.gz) · [First uniform run](ready-uniform.json.gz) · [Mixed replication](ready-mixed-repeat.json.gz) · [Uniform replication](ready-uniform-repeat.json.gz)

The experiment verified 15,360 measured replies across the four arms and four workloads. After each start, a fresh client recovered a completed task after an endpoint restart. In separate pending-work trials the new policy recovered the exact answer after each of three client disconnections and three full application restarts. A real MCP test also discarded a committed exchange response, reconnected under the same worker name, recovered both reserved tasks and delivered a quick answer while the slow handler was still blocked. The available slot took a replacement task before the slow handler was released. [Fault trials](ready-pending.json) · [MCP test results](ready-checks.txt)

The slow task models an asynchronous wait, such as waiting for an external tool. Blocking an entire event loop has different behavior. A slow first claim can also delay the first refill. Lease renewal, idempotent external side effects and persistence of in-flight arguments across process death belong to the integrating host. The execution policy can be used without changing the receiver or A2A client. A test of the configured second machine stopped at SSH authentication, so these measurements cover local processes with injected delay. Performance on real links and with live models remains open.

## Reproduce

Run `python3 bench/a2a/ready_score.py` from the checkout to validate the archived data, or use the commands below for fresh measurements. The first run preceded completion of the public replay adapter. The replication used the final adapter and records its source hash.

~~~sh
cargo build --locked --release
bin="$PWD/target/release/handoff"
work="$(mktemp -d)"
mkdir "$work/js"
cp bench/a2a/package*.json "$work/js/"
(cd "$work/js" && npm ci)
compare() {
  uv run --script bench/a2a/run.py --per-arm-pool --worker-rtt-ms 8 \
    --blocks 5 --rounds 24 --concurrency 8 \
    --previous-label barrier --previous "$bin" --worker-mode barrier barrier4 \
    --candidate "$bin" --worker-mode candidate ready4 \
    --other-build serial "$bin" --worker-mode serial exchange4 \
    --sdk-leased --js-dir "$work/js" --worker-mode 'SDK leased' window-ready "$@"
}
compare --mixed-work --seed 861401 --out "$work/ready-mixed.json"
compare --seed 861402 --out "$work/ready-uniform.json"
compare --mixed-work --seed 861411 --out "$work/ready-mixed-repeat.json"
compare --seed 861412 --out "$work/ready-uniform-repeat.json"
python3 bench/a2a/ready_score.py --data-dir "$work"
uv run --script tests/workers.py --bin "$bin" --size 256 --workers 8 --offline-return
uv run --script bench/a2a/pending.py --previous "$bin" --previous-label single \
  --candidate "$bin" --candidate-mode ready4 --sdk-leased --js-dir "$work/js" --out "$work/pending.json"
~~~
