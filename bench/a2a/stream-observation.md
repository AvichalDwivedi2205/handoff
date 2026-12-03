# Watching a pending task from another computer

For a task that finished in 3.4 seconds and delivered the standard artifact and status events, the first streaming MCP connector used two observation requests in each of two trials. The previous connector needed six. Both returned the exact receipt generated on the Linux receiver. A direct caller using the official Python SDK also needed two requests. The streaming connector lost that advantage when its subscription ended early. [Registered design](stream-observation-plan.md) · [All 36 first-cohort assignments](stream-observation-results.json)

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

The previous connector, first streaming connector, and direct SDK each returned the correct outcome in 12/12 assignments. The independent SQLite observer found exactly one application receipt write for each of 24 completed tasks and zero writes for the 12 pending or rejected tasks. Each rejected result included the receiver's reason. No assignment sent its message twice. For the standard delta case, the connector subscribed once and made one final GetTask to obtain an authoritative task with its full artifact. The full-snapshot and rejected fixtures also exercise producers that emit another full task after the mandatory initial snapshot. The specification describes status and artifact updates following that initial task. [A2A SubscribeToTask](https://a2a-protocol.org/latest/specification/#316-subscribe-to-task) · [Linux application and HTTP boundary](stream-peer.py)

On a dropped subscription the first connector immediately read the current task, then polled until completion. That cost one subscription and seven GetTask operations. The direct SDK caller reconciled once and opened a second subscription, which carried the result. On a silent stream the first connector reserved time to obtain an authoritative snapshot and made three GetTask attempts before timeout. The SDK fixture simply returned its last confirmed pending snapshot. A caller deciding between those behaviors should account for whether state may have changed silently. [Controller and direct reference implementation](stream-observation.py)

## Reproduce

From the repository root, use an already authorized second computer with Python 3 and SSH port forwarding. The controller binds the Linux fixture to loopback, generates a temporary bearer token, and reads the destination SQLite database through a separate SSH control channel. When the controller exits, the remote fixture closes its socket and removes its temporary directory. The source revisions below were used with the driver and peer hashes in the result. To run the original first streaming candidate, execute:

```sh
candidate=$(mktemp -d)
git show e55373946ae5a2571a922ec116448ef7661b7157:adapters/remote_mcp.py > "$candidate/remote_mcp.py"
uv run --script bench/a2a/stream-observation.py "$host" --candidate-dir "$candidate" --output /tmp/handoff-stream-first.json
```

The Mac used the official Python A2A SDK 1.4.0, MCP 2.3.0 and HTTPX 0.29.0. The peer independently implemented the tested JSON-RPC operations in Python 3.10.12 with SQLite 3.37.2. Fresh temporary credentials and destination-only random receipts were used in each run. The endpoint was deterministic and purpose-built to control event timing and interruption. These observations apply to one Mac/Linux pair, one SSH path, and two task repetitions per condition. They do not establish full endpoint conformance, production failure rates, concurrent subscriber capacity or a general performance advantage.
