# One A2A call per turn on two physical devices

The official SDK completed each question and answer with one business request using either ordinary blocking submission or native streaming submission. The portable MCP bridge used three business requests per turn on this gateway. All nine assignments returned the exact Linux-generated value after the scripted requester answered the worker’s question. The Linux database independently confirmed one correct committed selection and one real Qwen invocation per assignment. [Preregistered assignments and executable hashes](single_call_plan.md) · [Individual timings and observed methods](single_call_results.json)

| Mac client | Correct two-turn tasks | Business requests across six turns | Card reads | Median question | Median answer |
| --- | ---: | ---: | ---: | ---: | ---: |
| Official A2A SDK, blocking | 3/3 | 6 | 3 | 79.53 ms | 706.07 ms |
| Official A2A SDK, native stream | 3/3 | 6 | 3 | 84.12 ms | 680.71 ms |
| Portable stdio MCP bridge, bounded wait | 3/3 | 18 | 3 | 106.92 ms | 670.64 ms |

Each arm discovered the gateway once per two-turn task. The blocking SDK received the interrupted or completed task directly from `SendMessage`. The streaming SDK read the original task and applied complete text-artifact and status events from `SendStreamingMessage`. The portable bridge issued `SendMessage`, subscribed to the pending task, and reconciled each terminal or interrupted status delta with `GetTask`. Across its six turns that produced six sends, six subscriptions and six reads. The two direct paths used twelve fewer business requests apiece than the measured bridge across six turns. [Bridge source at cohort revision](https://github.com/AvichalDwivedi2205/handoff/blob/e553739/adapters/remote_mcp.py) · [Rust gateway at cohort revision](https://github.com/AvichalDwivedi2205/handoff/blob/5d3545a/src/a2a.rs)

The requester, stdio bridge when applicable, counting relay and Rust A2A gateway all ran on the Mac. Its paired Handoff transport reached a separate Linux machine over SSH, where the worker generated two 96-bit values, stored a selected result in SQLite and called Qwen2.5 14B Instruct. Timings include the cross-device transport and receiver work. They exclude setup and the independent ledger read. The relay counted HTTP calls at the Mac gateway boundary. The receiver traffic used Handoff’s peer transport. [Experiment driver](single_call.py) · [Receiver and ledger](clarification_worker.py)

The fastest and slowest individual final responses took 657.33 ms and 4,481.52 ms. The slowest was the first assignment, in the blocking arm. The experiment included no warm-up and did not measure the cause of that observation. With three timings per phase per arm, the elapsed values describe this run. A general latency ranking, recovery from broken streams, and effects on a geographically distributed deployment require separate evidence.

To reproduce, install the pinned Python tools via `uv`, supply the two Handoff binaries and portable bridge revision in the preregistration, and use an authorized Linux SSH alias with the receiver model available locally. The driver creates disposable paired profiles and tears them down after the run. A fresh output path retains each assigned row as it finishes.

```sh
uv run bench/a2a/single_call.py YOUR_SSH_ALIAS \
  --binary /path/to/mac/handoff --remote-binary /path/to/linux/handoff \
  --bridge /path/to/remote_mcp.py --output /tmp/handoff-single-call-repeat.json
```
