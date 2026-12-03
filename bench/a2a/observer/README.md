# Follow a task without handing over its write credential

A client watched a Mac–Linux task ask a question, recovered its conversation and read its final output in **2/2 tasks on each route**. With Handoff’s new reader credential, both attempts by the viewing client to answer the open question returned HTTP 403. The owner then submitted the intended choice in **2/2 tasks**. A separately authenticated, method-filtering proxy in front of the previous gateway achieved the same result. Giving the viewing client the old writer credential allowed both accidental answers to commit. [Registered design](plan.md) · [All six observed workflows and Linux ledgers](results.json)

| Outcome | Previous gateway, shared writer | Updated gateway, dedicated reader | Previous gateway + independent reader proxy |
|---|---:|---:|---:|
| Saw live submitted → input-required transition | 2/2 | 2/2 | 2/2 |
| Read exact paused history, terminal history and separate Linux artifact | 2/2 | 2/2 | 2/2 |
| Viewing client's answer denied with open question and unchanged ledger | 0/2 | 2/2 | 2/2 |
| Completed with owner's intended selection | 0/2 | 2/2 | 2/2 |
| Missing or wrong bearer rejected without returning the task | 4/4 | 4/4 | 4/4 |
| Tasks with exactly one selection in Linux SQLite | 2/2 | 2/2 | 2/2 |
| Credentialed services at the Mac HTTP boundary | 1 | 1 | 2 |

The owner requested a synthetic Linux-only record and intended to select teal. The worker waited until the observer saw the submitted task on its live A2A subscription, then published the question. The viewer read its original two messages and attempted to select amber. Each route received one ordinary SendMessage and one SendStreamingMessage, applied to different open tasks with fresh IDs. The designated observer then read the terminal three-message transcript and the selected value. All reads preserved message text, roles, IDs, task and context. The Linux selection table was unchanged across the terminal read. [Client and harness](run.py) · [Gated receiver](worker.py) · [Application transaction](../history-resume/application.py)

The older gateway honored the writer credential as configured, and both tasks legitimately finished with amber. The native read-only role and the proxy denied amber while the task was open. A second read plus the independent Linux ledger confirmed that the original question remained current, with zero application continuations or committed choices. The owner then submitted teal once. Missing and unrelated credentials each returned HTTP 401 in every configuration.

At the Mac HTTP boundary, the native configuration required only the gateway to authenticate callers. The comparison configuration required both a gateway and a separate service holding the upstream writer credential. That service checked the reader, forwarded only GetTask and SubscribeToTask, and streamed events to the caller. All configurations also used the same paired-device transport and Linux worker. This is a comparison of configured components. Operator setup time, host-native usability and latency were unmeasured. The fixture gave the observer a known task ID. The new credential represents a read role across that gateway's existing scope, with no per-task grant or individual identity. [Proxy implementation](proxy.py)

[Chart for sharing](observer-choices.png) · [Vector figure](observer-choices.pdf) · [Chart source](chart.py)

## Reproduce

The account-free verifier checks the actual subscription frames, both transcript snapshots, message identities, HTTP statuses and destination records.

```sh
python3 bench/a2a/observer/verify.py
```

For a fresh physical replication, use an authorized Mac-to-Linux SSH alias and the matching macOS release binaries. The device runner checks both local SHA-256 digests and the configured Linux binary. It creates temporary paired profiles and loopback-only services and cleans them up after each configuration. No native model, dataset or cloud deployment is required.

```sh
python3 bench/a2a/observer/run.py --host YOUR_SSH_ALIAS \
  --baseline /path/to/old/handoff --candidate /path/to/updated/handoff \
  --candidate-sha256 fb608077b52a048dc74e79953fb5f687a9c3e983d274a397190a01ae04d1083c \
  --candidate-revision 08736d4330b0eb2ff3f819614319701ae696aa2b \
  --plan 7b86b8010405b071237a3a0b8107e13ade684161 --output /tmp/handoff-observer-repeat.json
```

### Install a read-only connector on the other machine

A fresh Linux MCP host cold-installed the public connector with `--read-only` and a reader bearer for a gateway on a Mac. The host listed exactly one tool, `a2a_status`. It read the original request and question while paused, then the complete three-message history and the exact Linux-generated artifact after the Mac owner answered. Calling the absent `a2a_ask` tool returned an unknown-tool error locally and sent **zero HTTP requests**. The connector made one discovery request and two GetTask calls in total. The independent Linux ledger showed one selection. [Installation evidence](install.json) · [Driver and verifier](install.py) · [Pinned connector](https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0f1296ad8b6147c216361f62be42d29c38056a31/adapters/remote_mcp.py)

The viewing host and connector ran on Linux with Python 3.12.11 and uv 0.12.20. The Mac hosted the writer, gateway and counting relay. A loopback-only SSH reverse forward connected the devices. The setup verified the downloaded file and the running connector’s script against its pinned SHA-256. The viewer started in an empty working directory with an empty connector package cache. This is one scripted installation on an already authorized device pair.

```sh
uv run --python 3.12 --script bench/a2a/observer/install.py --verify bench/a2a/observer/install.json
uv run --python 3.12 --script bench/a2a/observer/install.py \
  --host YOUR_SSH_ALIAS --binary /path/to/updated/handoff \
  --commit 0f1296ad8b6147c216361f62be42d29c38056a31 \
  --sha256 01d7a9855c3309bc9e905ce4a6aeb1a6e9db7d91475e8389ee9bd497e7759317 \
  --out /tmp/handoff-linux-reader-install.json
```
