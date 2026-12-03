# Recover a conversation after the A2A gateway restarts

A fresh Python A2A client recovered the exact requested conversation history in **12/12 positive-length reads** with the updated Handoff gateway, up from **0/12** with the previous gateway. A separate Linux application using the official JavaScript A2A SDK and a durable task store also achieved **12/12**. Each route served two physical Mac-to-Linux workflows, each with six positive reads split between the paused and completed task. Reads of one task share evidence and should not be counted as independent users. [Registered design](plan.md) · [Raw observations](results.json)

| Outcome | Handoff before | Handoff after | Official JS SDK application |
|---|---:|---:|---:|
| Exact positive-length windows while waiting for input | 0/6 | 6/6 | 6/6 |
| Exact positive-length windows after completion | 0/6 | 6/6 | 6/6 |
| Explicit zero returned no history | 4/4 | 4/4 | 4/4 |
| Omitted length preserved that server’s default | 4/4 empty | 4/4 empty | 4/4 full |
| Completed tasks with exactly one destination choice | 2/2 | 2/2 | 2/2 |

An independent Linux application generated two secret values for each synthetic record, asked which to select and committed the requested choice once. The Mac made one initial send and one continuation. We restarted the Handoff gateway or the SDK server before each group of reads. A new official Python SDK 1.4.0 client made every GetTask request, with the transmitted parameters and raw responses captured at its HTTP boundary. We compared the original user text and message ID, the destination’s question and its status message ID, the continuation and its original ID, the roles, and task/context bindings. [Client and scorer](run.py) · [Linux action and ledger](application.py)

The following messages appeared on the updated gateway and the SDK control. Each cell occurred twice per route, with fresh IDs and a different choice per task.

| Requested length | While waiting for a choice | After the choice |
|---|---|---|
| 0 | Empty | Empty |
| 1 | Remote question | User’s choice |
| 2 | Initial user request → remote question | Remote question → user’s choice |
| 8 | Initial user request → remote question | Initial user request → remote question → user’s choice |

At completion the selected Linux value remained a separate artifact on all 30 terminal reads, including the old gateway. At the waiting stage all 30 reads preserved the live question. The independent Linux ledger was unchanged across every five-read group. Every route made four SendMessage calls, twenty GetTask calls and 24 card-discovery requests. Each of the six tasks started once, had one continuation and committed one selection. The result measures text transcript recovery through a restart. It supplies no evidence about throughput, native model behavior or long conversation performance. [Per-stage wire observations](results.json)

The JS control used the published `@a2a-js/sdk` 1.3.0 `DefaultRequestHandler` and SQLite-backed `DatabaseTaskStore`. Its executor deliberately supplied the original user message and the remote question when publishing the input-required task. The standard handler appended the continuation, merged persisted history and applied the requested positive limit. The updated Handoff gateway reached the same result with its existing history-free default. [Control application](control.mjs) · [Published request handler](https://github.com/a2aproject/a2a-js/blob/29417a5bb4038f804f310ce4fffd267a9375aa90/src/server/request_handler/default_request_handler.ts) · [Published task merger](https://github.com/a2aproject/a2a-js/blob/29417a5bb4038f804f310ce4fffd267a9375aa90/src/server/result_manager.ts)

[Download chart for sharing](history-reads.png) · [Vector figure](history-reads.pdf) · [Render from the observations](chart.py)

## Reproduce

Run the transcript verifier locally with Python. It recomputes suffixes, bindings, artifact separation, stage and ledger checks from the captured observations. It does not rerun a physical workflow.

```sh
python3 bench/a2a/history-resume/verify.py
```

The original two Apple Silicon release builds used `cargo build --release --locked` in isolated source trees at `60799ffabc6a630a44c88caaf7e35ee69b152a82` (before) and `21bc05f77e8bf8acd0701adba73a981735f202ac` (after). Their SHA-256 fingerprints are in the raw record. The device runner checks both binaries. The Linux peer needs an authorized SSH route, the registered Handoff binary at `~/.local/bin/handoff`, Python 3, Node and npm for a disposable install of the locked JS SDK. The experiment creates and removes private profiles, application stores and a forwarding connection. It makes no model calls.

```sh
uv run --script bench/a2a/history-resume/run.py YOUR_SSH_ALIAS \
  --baseline /absolute/path/to/baseline/handoff \
  --candidate /absolute/path/to/candidate/handoff \
  --candidate-revision 21bc05f77e8bf8acd0701adba73a981735f202ac \
  --candidate-sha256 f378b1d5a5d95652dd562eeae65ceac53b546cb5e9684387913af33afc0b2f41 \
  --output /tmp/handoff-history-repeat.json
```
