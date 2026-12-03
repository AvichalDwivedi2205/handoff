# Returning an answer after the connection drops

## What changed in Handoff 0.8.0

A stalled SSH application used to hold a sender open even when the remote machine had already committed its request. Each SSH exchange now has a 15-second deadline covering the write, bounded response read and child exit. A timed-out request stays in the sender's outbox under its original ID. The service retries pending work. An operator can also retry with that ID. The deadline applies to each SSH exchange. A caller's optional wait for a reply begins after the initial send attempt.

When an SSH forward disappears, the profile service remembers missing Unix sockets for enabled peers with queued retries. If a socket reappears during an ordinary service wake, the daemon makes those messages eligible immediately. Delivery still requires an authenticated peer receipt. This optimization applies when the local socket path disappears and returns. Other failures retain their timed retry. Waiting CLI and MCP callers now subscribe to the existing reply signal, recheck SQLite after subscribing and retain the 35 ms fallback for cancellation or missed notifications.

## Tests of each mechanism

| Measurement | Previous behavior | Updated behavior | Exact outcomes |
| --- | ---: | ---: | ---: |
| Median from restoring a Unix socket to observing its reply | 1,156 ms | 225 ms | 12/12 each |
| Same test, independent timing seed | 1,203 ms | 274 ms | 12/12 each |
| Median from launching a local reply to readable CLI output | 26.8 ms | 10.5 ms | 32/32 each |
| Same test, independent timing seed | 24.2 ms | 4.3 ms | 32/32 each |

In the socket test, two pairs of profiles had pending answers, different receiver daemon builds and identical sender binaries. The test removed both return socket names, confirmed a failed transmission on each, then restored both after the same randomized interval. Restoring a name made its original listening socket reachable again. In the CLI test, both waiters watched the very same database commit. The new wait also lowered p95 from 43.9 to 13.2 ms and from 40.2 to 5.3 ms. Both tests ran on one Mac. Their units of measurement exclude model inference. [Development decision rules](reconnect-plan.md) · [Socket driver](socket_restore.py) · [Waiter driver](reply_arrival.py)

The separate stalled-application test used a real Mac-to-Linux transfer. The injector withheld the successful client response for 35 seconds after the remote operation finished. The old sender was still waiting when the independent 20-second limit stopped it. The new sender returned a pending result after 15.01 seconds. Each build recovered the correct reply after an explicit same-ID retry, with one receiver inbox row. Agent Bridge 4.10.3's SFTP transport also timed out at 15.04 seconds and recovered the correct file on retry. The upstream test checked file delivery and readback. The Handoff test additionally checked the correlated reply. [Stall driver](stalled_receipt.py) · [Upstream SFTP implementation](https://github.com/EthanSK/agent-bridge/blob/5b57cdfcf3361df9d2db9c67e99b608c841586e0/mcp-server/src/ssh.ts)

## Live Claude Code and Ollama comparison

The Mac ran Claude Code with `claude-haiku-5-5`. Linux ran `qwen2.5:14b-instruct` on its GPU. Each origin got a fresh key and had to call its lookup tool, obtain the exact destination-only value and return it in its final message within 120 seconds. The receiver also checked its answer independently. After the addressed receiver read its request, the controller terminated the actual test SSH tunnel in both directions, released the receiver to run inference and reopened the tunnel four seconds later. The separate management connection orchestrated the test. Both computers, workers and model processes stayed online. Count each receiver model invocation inside the benchmark worker. The design tests a read-only lookup and provides no evidence about duplicate external writes.

The direct control retries the original request and keeps the receiver's first answer in memory until acknowledged. The Agent Bridge arm uses the published 4.10.3 SFTP read and write functions with a benchmark mailbox keyed by request ID. The Mac accesses the Linux mailbox through the authenticated experimental SSH master in both directions. Polling and retry use the benchmark adapter. Agent Bridge's native session watcher, enrollment and reply routing are outside this comparison. All three arms share models, inputs of the same difficulty, the SSH link and deadline. Arm order rotates by block. Each cell contains three assignments on one established link. [Physical test driver](device_pilot.py) · [SFTP adapter](device_sftp.mjs)

Each cell reports exact completions and median seconds to the final source output among successful assignments. Actual interruptions lasted 4.44–4.57 seconds, including reconnection.

| Route | Healthy, Mac → Linux | Healthy, Linux → Mac | Interrupted, Mac → Linux | Interrupted, Linux → Mac |
| --- | ---: | ---: | ---: | ---: |
| Handoff | 3/3 · 4.81 s | 3/3 · 4.64 s | 3/3 · 8.59 s | 3/3 · 5.86 s |
| Retrying direct SSH | 3/3 · 4.31 s | 3/3 · 4.50 s | 3/3 · 8.09 s | 3/3 · 5.88 s |
| Agent Bridge SFTP with benchmark adapter | 3/3 · 5.18 s | 3/3 · 4.70 s | 2/3 · 31.76 s | 3/3 · 6.04 s |

In the interrupted Mac-to-Linux SFTP cell, one receiving model returned a value that failed the exact check even though the source final answer passed. The two successful assignments took 8.97 and 54.55 seconds. These three observations cannot separate model variability from transport effects. Direct SSH completed all six interrupted assignments, as did Handoff. The deployment superiority criteria remain unmet.

The recorded retry counts describe different operations. Handoff counts failed sends of queued requests and replies, the direct client counts failed exchanges, and the SFTP adapter counts repeated transport calls including checks for a reply that does not yet exist. These counters diagnose the runs. They cannot establish a bandwidth or efficiency ranking.

## Reproduction

Use the dependencies and model setup from the [two-device pilot](TWO-DEVICE.md#reproduce). Node is required on the Mac for the SFTP comparison. The following commands run live model calls and keep the upstream code in a temporary directory.

```sh
work=$(mktemp -d)
git clone --quiet --depth 1 --branch v4.10.3 https://github.com/EthanSK/agent-bridge.git "$work/bridge"
(cd "$work/bridge/mcp-server" && npm ci --ignore-scripts && npm run build)
cargo build --locked --release
sftp_module="$work/bridge/mcp-server/build/ssh.js"
python3 bench/device_pilot.py your-ssh-alias --bridge "$sftp_module" --blocks 3 --disconnect-seconds 4 --output "$work/disconnected.json"
python3 bench/device_pilot.py your-ssh-alias --bridge "$sftp_module" --blocks 3 --output "$work/healthy.json"
```

Build commit `dd21953` for the historical stall check and commit `dab43dc` for the local mechanism controls. Pass the resulting binaries to the corresponding drivers with `--before`, the current release binary with `--candidate`, and a fresh JSON path with `--output`. The stall driver also takes the SSH alias and optional `--bridge` module path. Use seeds 62798 and 62799 for socket restoration, and 64017 and 64018 for local reply visibility.

The raw records retain development runs. A first tunnel controller left stale remote sockets and was stopped after two failed rows. An early SFTP adapter misread the upstream read function's return type and failed six assignments. We corrected the adapter and repeated all three arms. Two earlier development cohorts overlapped, and one two-arm run used a changing binary path. The final comparison used fixed binaries on both devices, isolated profiles, and consecutive cohorts. [Assignment records, build digests and development runs](reconnect-evidence.json.gz)
