# Socket group commit trial

The candidate cleared the registered gate. Keep grouped commits for `socket_batch_v1`. The two physical pairs gained 50.2523% and 44.6600% in completed handoffs per active burst second. The local medians cleared both regression thresholds. [Registered plan and baseline phases](group-commit-plan.md)

## Physical Mac-to-Linux link

`B` is `6808b32` and `H` is `9708f9d`. Both Mac and Linux ran the corresponding release build with tracing off. Linux arms selected private executables on `gpu-server`. The installed executable stayed in place. Every arm verified 80 timed and eight warmup digests, 88 independent worker claims, and 11 same-ID status reads. [Paired physical observations](group-commit-device.json.gz)

| Pair | B handoffs/s | H handoffs/s | Rate H/B | B p95 ms | H p95 ms | p95 H/B |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BH | 91.14049382656049 | 136.9407127748352 | 1.5025232695735893 | 91.766083 | 58.538917 | 0.6379145222968708 |
| HB | 87.70099912442393 | 126.8682505585212 | 1.4465998315313324 | 96.935375 | 74.174917 | 0.7651996703989642 |

The baseline trace showed serialized Linux writes on both legs. Each successful group replaces the receiver's per-packet transaction commits and the sender's per-receipt transaction commits with one commit apiece. The measured gain includes changes in writer contention and packet visibility to the worker. The trial covers two paired orders on one link. Individual fsync time and the separate contributions of receiver and sender grouping were unmeasured.

## Five-block local workflow

Node 22.23.4, seed 429110, 24 rounds per block, concurrency eight, one HTTP connection pool per arm. All 2,880 timed digests and all 15 same-ID restart checks verified. Each rate is in handoffs per active burst second, and p95 is in milliseconds. [Raw local observations](group-commit-local.json.gz)

| Block | B rate | H rate | SDK leased rate | B p95 | H p95 | SDK leased p95 | Rate H/B | p95 H/B |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 794.9883997528613 | 868.623524060469 | 673.1503172951869 | 9.145459 | 8.452583 | 14.474125 | 1.092624149397021 | 0.924238247637434 |
| 2 | 687.6398812178032 | 832.0274150259826 | 785.7630796137363 | 13.118459 | 11.105917 | 11.002291 | 1.209975508623017 | 0.8465870114774914 |
| 3 | 779.2252572360562 | 813.3414774796971 | 776.4985153469714 | 13.047042 | 12.5635 | 13.766584 | 1.0437822310388816 | 0.9629385725898637 |
| 4 | 818.6036199760601 | 767.7246386683995 | 789.0655536798398 | 10.609125 | 13.321333 | 13.112459 | 0.9378466206768685 | 1.2556486043853756 |
| 5 | 812.7084404025557 | 829.9684955198258 | 808.6962988013205 | 11.2455 | 11.699625 | 11.757208 | 1.0212376963978875 | 1.0403828197945844 |
| Median | 794.9883997528613 | 829.9684955198258 | 785.7630796137363 | 11.2455 | 11.699625 | 13.112459 | 1.0437822310388816 | 0.9629385725898637 |

The gate uses medians of paired ratios. Block 4 had 25.56% higher p95 and 6.22% lower throughput with the candidate. Against the leased SDK arm, the median paired ratios were 1.0474475628794508 for throughput and 0.9951023236128849 for p95.

## Verification

- `cargo fmt --check`, `cargo clippy --locked --all-targets -- -D warnings`, and `cargo test --locked` passed. Rust ran 15 unit and nine integration tests. A receive failure injected after insertion of a reply binding rolled that packet back, and the later reply committed under the original request. Receipt checks covered wrong IDs, wrong digests, revoked peers and conflicting replays. The lost-response test reopened the receiver store and replayed the original packets singly through the legacy handler.
- `python3 tests/a2a_turns.py --bin "$H" --previous-bin "$B"`, `python3 tests/a2a_observer.py --bin "$H"`, and `python3 tests/a2a_streams.py --bin "$H" --node-dir "$JS_DIR"` passed with the timed Mac release binaries.
- An untimed same-host smoke test ran 6808b32 at the origin with 9708f9d at the receiver, then reversed the binaries. Each assignment verified a single warmup and a burst of eight, including all worker claims, matching digests and same-ID status reads.

## Recount

~~~sh
study=bench/a2a/status-cache
python3 "$study/device_phases.py" "$study/group-commit-baseline-phases.json.gz"
uv run --script "$study/device_rate.py" --check --out "$study/group-commit-device.json.gz"
python3 "$study/workflow.py" "$study/group-commit-local.json.gz" --seed 429110
~~~

The paired physical driver accepts `--before-linux` and `--handoff-linux` for the two private Linux builds. Use the local workflow command in the [study README](README.md#reproduce) with seed `429110`. Each archive records its binary hashes. The trace used the [diagnostics patch](group-commit-trace.patch) applied to `6808b32`.
