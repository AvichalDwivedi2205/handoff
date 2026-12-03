# Streaming submission through a portable MCP host

On a healthy Mac-to-Linux workflow, turning on streaming submission reduced business requests at the Mac A2A gateway from 18 to 12 across six turns. Both settings returned the exact question and the exact Linux-generated receipt in all three assigned tasks. Direct official SDK callers completed the same six turns in six requests. Including discovery, the totals were 21 for the default connector, 15 for the opt-in connector, and 9 for each direct caller. [Registered design](stream-submit-device-plan.md) · [Every task, phase, method and receiver check](stream-submit-device-results.json)

| Mac caller | Correct tasks | Business requests across six turns | Card reads | Median question | Median answer |
| --- | ---: | ---: | ---: | ---: | ---: |
| Official SDK, blocking | 3/3 | 6 | 3 | 78.82 ms | 688.44 ms |
| Official SDK, streaming | 3/3 | 6 | 3 | 85.10 ms | 682.06 ms |
| MCP connector, streaming submission enabled | 3/3 | 12 | 3 | 80.93 ms | 698.89 ms |
| Same MCP connector, setting disabled | 3/3 | 18 | 3 | 79.77 ms | 702.34 ms |

The opt-in connector issued one SendStreamingMessage per turn. On an input-required or terminal status update, it obtained the complete task in a GetTask request. The default connector sent the request, subscribed to the pending task, and read its final state. The blocking SDK got its task from the original SendMessage. The streaming SDK applied this gateway’s status and complete text-artifact events to its initial task. This direct client handles the specific event shapes in the fixture. [Shared caller and counting gateway relay](single_call.py) · [Streaming-submission contract](stream-submit-plan.md)

All nine counterbalanced primary assignments and all three auxiliary default assignments passed. Each of the 24 turns reached the Mac gateway with exactly one execution-bearing send. The Linux receiver returned a unique question for every assignment, called Qwen2.5 14B Instruct once per task, and committed the selected destination-only value once in SQLite. An independent management read confirmed every model count and committed value. The gateway business-request counts measure Mac HTTP calls. The paired devices carried receiver work over Handoff’s peer connection. We did not count SSH packets or bytes. The loopback counting relay emitted a connection-reset diagnostic during the run. All 24 phase results and 12 independent application checks completed. [Linux receiver](clarification_worker.py) · [Device controller](stream-submit-device.py)

The three direct/opt-in arms rotated order across blocks. The extra default assignment ran last in each block. The small sample, this ordering and the single device pair limit interpretation of elapsed times. The measured improvement is fewer gateway requests on this healthy two-turn application. Timeout, stream loss, stale decisions and anomalous peers were outside this device cohort. [Earlier equal-budget SDK comparison](single_call.md) · [Separate observation and stream-loss benchmark](stream-observation.md)

## Reproduce

Use the recorded connector revision and an authorized Linux peer with the original Handoff worker binary and receiver model. Build the gateway from the pinned Rust revision below. Its release binary and the Linux binary both matched the earlier single-call experiment byte-for-byte. The controller starts temporary profiles and a counted Mac gateway, passes the submission setting to the stdio child, tears down after the tasks, and writes each assigned result to a new file.

```sh
work=$(mktemp -d)
mkdir "$work/source"
git archive 5d3545a9c853a1be1a97a3708ee051ff6d7900b0 | tar -x -C "$work/source"
CARGO_TARGET_DIR="$work/target" cargo build --manifest-path "$work/source/Cargo.toml" --release --locked
git cat-file blob d6322e62d025e6aac8f5a989e01fac03600aeb7a > "$work/remote_mcp.py"
uv run --script bench/a2a/stream-submit-device.py "$host" \
  --binary "$work/target/release/handoff" --gateway-source "$work/source/src/a2a.rs" \
  --bridge "$work/remote_mcp.py" --output "$work/results.json"
```

The measured connector SHA-256 is `1f93acb6c1507d0bda2f1c75e06d7980268ff4634c9875f9978fd32dca1bf983`. The worker used the configured Linux Handoff binary at its default user installation path. Supply `--remote-binary` for another installation of the same executable. The result includes the driver, receiver, launcher, source and binary hashes.
