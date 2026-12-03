# One query for a task's status and reply

Combining the SQLite lookups increased verified task reads per second in **all eight ten-reader pairs** on one Apple Silicon Mac. The median of the eight paired throughput gains was **12.3%**. The median paired p95 latency fell **12.6%**. Both gateways returned the expected timestamped snapshot on **114,688/114,688** measured reads across the two loads. The result met the local throughput criterion registered before dispatch. [Preregistration](combined-plan.md) · [Shareable chart](combined-throughput.png) · [Raw measurements](combined-results.json.gz)

| Simultaneous readers | Median block throughput before → after | Median paired throughput gain | Median block p95 before → after | Median paired p95 change |
|---:|---:|---:|---:|---:|
| 1 | 12,220 → 13,548 reads/s | +11.0% | 91.69 → 85.81 µs | −10.1% |
| 10 | 26,561 → 30,529 reads/s | +12.3% | 576.54 → 508.17 µs | −12.6% |

The gate required greater than 10% median paired throughput improvement with ten readers, gains in at least six of eight pairs, median paired p95 within 10% of baseline at both loads, and correct snapshots throughout. Throughput rose at both loads in all eight pairs. Ten-reader p95 fell in every pair. One-reader p95 fell in seven pairs and rose from 84.04 to 84.33 µs in pair four. Each paired percentage divides the candidate's result by the baseline's result for the same block. Separately taking medians of rates before and after gives a different percentage.

| Probe | 1 reader, median block p95 before → after (µs) | 10 readers, median block p95 before → after (µs) |
|---|---:|---:|
| Submitted, default history | 84.85 → 79.04 | 575.10 → 503.67 |
| Completed, default history | 87.88 → 79.98 | 576.25 → 507.67 |
| Submitted, history limit 2 | 90.83 → 87.17 | 578.25 → 501.10 |
| Completed, history limit 2 | 95.77 → 88.94 | 587.42 → 526.52 |

The previous gateway read the authorized turn and timestamp, then fetched custody and the incoming reply with two additional queries in its generic status method. The updated gateway gets those fields in the scoped lookup and avoids constructing the intermediate status object. Both builds served the same four request shapes and preserved their own task IDs, artifacts, history and timestamps. This comparison measures the combined effect of the query and serialization changes. [Implementation](https://github.com/AvichalDwivedi2205/handoff/commit/845bb050b8d32dff42cdc1520ee36d056839476b)

Every pair ran both builds in balanced order, each in a fresh gateway and profile. Separate Python processes issued verified reads over persistent loopback HTTP connections. The fixture had two hot tasks and no writes during measurement. There were 5,632 warm-up reads outside the timing boundary. The gateway shared its CPU and memory budget with the readers. The result describes throughput for this local read workload. WAN traffic, full agent conversations and comparisons with other frameworks require different experiments. [Driver and timing boundary](run.py) · [Preceding timestamp-cost comparison](README.md)

## Reproduce

The verifier recomputes every throughput figure and latency quantile from the raw archive. The chart source plots the measured before/after rates for each ten-reader pair.

```sh
python3 bench/a2a/status-cost/verify.py bench/a2a/status-cost/combined-results.json.gz
uv run --script bench/a2a/status-cost/combined_chart.py
```

For new measurements, use release builds of 5dfe332423346ce7bee5040b7598b8d2d3346b84 and 845bb050b8d32dff42cdc1520ee36d056839476b, each compiled with `cargo build --release --locked`. The original run used rustc 1.99.1, Python 3.12.15 and Darwin 27.2.0 arm64. Build and lockfile hashes are in the archive. All sixteen scored profiles finished on their first assignment.

```sh
python3 bench/a2a/status-cost/run.py --cohort combined --before /path/to/previous/handoff --after /path/to/updated/handoff --out /tmp/new-combined-results.json.gz
python3 bench/a2a/status-cost/verify.py /tmp/new-combined-results.json.gz
```
