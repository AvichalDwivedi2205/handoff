# Watching a pending task from another computer

On one Mac/Linux pair, the revised portable MCP connector returned the correct outcome on all 12 of its assigned tasks. For a 3.4-second task delivering standard A2A artifact and status updates, it used **two observation requests versus six** for its polling predecessor. Counting discovery and the send, total HTTP requests fell from eight to four. When the first subscription disconnected, the revised connector matched the direct SDK caller at three observation requests. The first connector had used eight on the same fault. [Original registration](stream-observation-plan.md) · [Recovery registration](stream-recovery-plan.md) · [All 36 revised-cohort assignments](stream-recovery-results.json)

## Revised connector

Both blocks gave the same request counts in every cell. The final column reports the median of two observations per route from the start of the Mac call, after stdio initialization, through discovery and receipt of the returned task.

| Linux task condition | Previous polling | Revised connector | Direct SDK | Median s, polling / revised / SDK |
| --- | ---: | ---: | ---: | --- |
| Already complete | 0 | 0 | 0 | 0.115 / 0.114 / 0.117 |
| Complete at 2.4 s, full snapshot | 5 | 1 | 1 | 2.669 / 2.521 / 2.520 |
| Complete at 3.4 s, artifact and status updates | 6 | 2 | 2 | 3.687 / 3.493 / 3.515 |
| First subscription ends before 2.8 s completion | 6 | 3 | 3 | 3.930 / 2.885 / 2.919 |
| Still pending at the 2 s wait limit | 4 | 2 | 1 | 2.119 / 1.930 / 2.094 |
| Rejected at 2.4 s, full snapshot | 5 | 1 | 1 | 2.666 / 2.526 / 2.501 |

All three routes returned the correct task and context IDs, state, reason or artifact in 36/36 assignments. Linux recorded the intended receipt once for each of the 24 completed tasks, and zero business writes for the 12 pending or rejected tasks. Every call sent its message once. In both dropped-stream assignments, the revised connector opened a subscription, read the latest task after the interruption, and subscribed once more on the same pending task. On a quiet stream it reserved up to 250 ms for a final read, then returned the observed pending state. A transition after that read but before the original time limit could be missed. The direct SDK reference returned the last observed pending state without that read. A separate experiment on a real Handoff gateway also tested direct blocking and streaming sends that can complete in one business request. [All first-cohort assignments](stream-observation-results.json) · [Real-gateway single-call experiment](single_call.md)

## First streaming connector

Every cell gives the observation requests per assignment. Both blocks produced the same counts. Each route also made one card-discovery request and one SendMessage for every assignment. The last column shows the two-sample median time in seconds from the start of the Mac call to receipt of the result, including discovery. It excludes MCP process startup. The SDK arm has no MCP process.

| Linux task condition | Previous polling | Streaming connector | Direct SDK | Median s, polling / streaming / SDK |
| --- | ---: | ---: | ---: | --- |
| Already complete | 0 | 0 | 0 | 0.115 / 0.113 / 0.131 |
| Complete at 2.4 s, full snapshot | 5 | 1 | 1 | 2.729 / 2.520 / 2.513 |
| Complete at 3.4 s, artifact and status updates | 6 | 2 | 2 | 3.686 / 3.516 / 3.539 |
| First subscription ends before 2.8 s completion | 6 | 8 | 3 | 3.726 / 3.712 / 2.920 |
| Still pending at the 2 s wait limit | 4 | 4 | 1 | 2.117 / 2.114 / 2.112 |
| Rejected at 2.4 s, full snapshot | 5 | 1 | 1 | 2.670 / 2.521 / 2.518 |

The previous connector, first streaming connector, and direct SDK each returned the correct outcome in 12/12 assignments. The independent SQLite observer found exactly one application receipt write for each of 24 completed tasks and zero writes for the 12 pending or rejected tasks. Each rejected result included the receiver's reason. No assignment sent its message twice. For the standard delta case, the connector subscribed once and made one final GetTask to obtain an authoritative task with its full artifact. The full-snapshot and rejected fixtures also exercise producers that emit another full task after the mandatory initial snapshot. The specification describes status and artifact updates following that initial task. [A2A SubscribeToTask](https://a2a-protocol.org/v1.0.1/specification/#316-subscribe-to-task) · [Linux application and HTTP boundary](stream-peer.py)

On a dropped subscription the first connector immediately read the current task, then polled until completion. That cost one subscription and seven GetTask operations. The direct SDK caller reconciled once and opened a second subscription, which carried the result. On a silent stream the first connector reserved time to obtain an authoritative snapshot and made three GetTask attempts before timeout. The SDK fixture simply returned its last confirmed pending snapshot. A caller deciding between those behaviors should account for whether state may have changed silently. [Controller and direct reference implementation](stream-observation.py)

## Reproduce

From the repository root, use an already authorized second computer with Python 3 and SSH port forwarding. The controller binds the Linux fixture to loopback, generates a temporary bearer token, and reads the destination SQLite database through a separate SSH control channel. When the controller exits, the remote fixture closes its socket and removes its temporary directory. The source revisions below were used with the driver and peer hashes in the result. Choose the revised connector below. For the original streaming connector, substitute commit `e55373946ae5a2571a922ec116448ef7661b7157` and a fresh output path.

```sh
candidate=$(mktemp -d)
git show 6d3a6f99340d0b30fe2ebfdd88590d0e041d12bd:adapters/remote_mcp.py > "$candidate/remote_mcp.py"
uv run --script bench/a2a/stream-observation.py "$host" --candidate-dir "$candidate" --output /tmp/handoff-stream-recovery.json
```

The Mac used the official Python A2A SDK 1.4.0, MCP 2.3.0 and HTTPX 0.29.0. The peer independently implemented the tested JSON-RPC operations in Python 3.10.12 with SQLite 3.37.2. Fresh temporary credentials and destination-only random receipts were used in each run. The endpoint was deterministic and purpose-built to control event timing and interruption. These observations apply to one Mac/Linux pair, one SSH path, and two task repetitions per condition. They do not establish full endpoint conformance, production failure rates, concurrent subscriber capacity or a general performance advantage.
