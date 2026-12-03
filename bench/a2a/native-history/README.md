# Recovering a completed remote task in a fresh coding host

A new Claude Code session and a new Codex session each used the updated public Handoff connector to retrieve the original record reference, the sender's choice and the exact Linux receipt. Each needed one tool call. The same two hosts recovered all three facts through the direct official SDK control. With the previous connector, both hosts recovered the artifact value and explicitly said the record reference and choice were unavailable. The separate literal scorer rejected two answers whose authors named an unselected option. [Frozen plan](plan.md) · [All six original final answers, tool calls and wire observations](results.json)

| Outcome | Previous public bridge | Updated public bridge | Direct official Python SDK |
|---|---:|---:|---:|
| Answers that explicitly state the original record, the correct sender choice and the exact returned receipt, on inspection | 0/2 | 2/2 | 2/2 |
| All facts according to the original literal scorer | 0/2 | 1/2 | 1/2 |
| Returned artifact value appears in the final answer | 2/2 | 2/2 | 2/2 |
| Successful status tool calls / sessions | 2/2 | 2/2 | 2/2 |
| Application writes caused by these reads | 0 | 0 | 0 |

A synthetic sender on the Mac opened a record on Linux, received a question and sent a choice. Linux generated a random value for each possible choice, stored one selection and returned only its opaque value in the final artifact. We restarted the Rust gateway, then opened a new project and native session for every assignment. Each host got only an opaque task ID and the same request. The hidden original record reference and the choice were available together in history. All three routes within one host read the same physical task and used the same updated gateway. These are two tasks with three readers each. [Physical fixture](../history-resume/application.py) · [Native driver](run.py)

| Host | Route | GetTask history limit | Returned messages | Seconds through final answer |
|---|---|---:|---:|---:|
| Claude Code 2.1.332 | Previous bridge | Omitted | 0 | 6.887 |
| Claude Code 2.1.332 | Updated bridge | 20 | 3 | 5.859 |
| Claude Code 2.1.332 | Direct SDK | 20 | 3 | 6.486 |
| Codex CLI 0.172.0 | Direct SDK | 30 | 3 | 18.341 |
| Codex CLI 0.172.0 | Updated bridge | 30 | 3 | 9.912 |
| Codex CLI 0.172.0 | Previous bridge | Omitted | 0 | 9.492 |

Each session made one discovery request and one successful GetTask. The public receipts, random references, role/selection data and tool arguments are in the evidence. An independently queried Linux SQLite ledger recorded one open, one continuation and one committed selection per task. Every read left the ledger unchanged. Claude used claude-haiku-5-5 and reported USD 0.00958021 in total. Codex used gpt-6.2-sol with low reasoning effort and reported tokens. This cohort has one duration per host and route.

## What the answers establish

The registered rubric rejects an explicit contrary choice. The initial executable scorer treated any mention of the other option as a contrary choice. In both history-capable routes, Claude explicitly identified the sender's choice as amber, then wrote that the offered choices were amber or teal. Its answers named the correct actor and contained the complete reference and receipt. Codex explicitly identified the sender's choice as teal in both cases. The table reports the original scorer and a separate reading of the six saved answers. There was no blind adjudication. No assignments were replaced or rescored in the captured data. [Original scorer](verify.py) · [Offline recount and original text](recount.py)

Claude also observed that the task did not identify the responder as Linux. Both history-capable answers returned the correct receipt with that qualification. Codex called the artifact a Linux receipt. The independent device controller verified where it originated. The public A2A response alone supplied no verifiable device identity. If the endpoint required an unqualified *claim* of Linux provenance as well as all three facts, only the Codex answer on each history-capable route would pass. If the endpoint required proof of device identity inside the public task response, none of the routes supplied it.

The comparison isolates the connector across the old and new ordinary MCP tools. The SDK control and updated connector exposed identical status tool names, descriptions and input schemas in a separate pre-dispatch calibration. All three clients read the same Handoff server. The direct control targets already-completed tasks and uses the official Python SDK 1.4.0. Fresh clients selected a positive limit without being told its parameter name. The earlier physical test separately compared Handoff's server with an official JavaScript SDK application. [Direct tool](direct.py) · [Server-side comparison](../history-resume/README.md)

## Reproduce

Verify source digests, regrade the recorded responses and display the original synthetic final text offline.

```sh
python3 bench/a2a/native-history/recount.py
```

For another physical run, use an authorized Linux SSH alias, the two registered release binary fingerprints, uv, and the configured native host accounts. Use a fresh evidence file. Setup checks the public scripts, creates private disposable profiles and tasks, tests the tools on a separate task, and tears down the device fixture afterwards. Every native access grant is limited to two reads of its own task. The Rust gateway and loopback proxy run on the Mac. The receiver and business records live on the Linux machine. [Task-scoped relay](boundary.py) · [Device setup](../history-resume/endpoints.py)

```sh
uv run --python 3.12 --script bench/a2a/native-history/run.py YOUR_SSH_ALIAS \
  --binary /path/to/frozen/mac/handoff --output /tmp/native-history-repeat.json
```
