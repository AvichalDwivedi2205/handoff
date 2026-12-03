# A clean clarification on two physical machines

Toli v0.1.2 and Handoff each completed **2 of 2** preregistered tasks. A requester on a Mac saw a question from a Linux worker, chose one of two records, and received the exact 96-bit value that Linux had generated for that choice. The independent SQLite ledger showed one model call and one committed selection for each of the four tasks. Basic cross-device clarification is a capability both projects deliver. [Plan](plan.md) · [Raw observations and executable hashes](physical.json)

| Route | Choice | Exact question | Same task completed | Correct remote value | Model calls | Committed selections |
| --- | --- | --- | --- | --- | ---: | ---: |
| Toli | amber | yes | yes | yes | 1 | 1 |
| Handoff | amber | yes | yes | yes | 1 | 1 |
| Handoff | teal | yes | yes | yes | 1 | 1 |
| Toli | teal | yes | yes | yes | 1 | 1 |

## What crossed the device boundary

The requester sent a random record tag without either value. On receipt, the shared Linux application generated two independent 12-byte random values, stored them, and asked the requester to choose amber or teal for that tag. The requester sent the predetermined choice only after observing the exact question in an input-required task. The receiver asked its local Qwen2.5 14B Instruct server to return the selected value, checked the reply, and committed the selection. The requester read the completed task through the product. Only then did the evaluator read the independent Linux database to verify the task ID, choice, returned value, effect count and model call count. Requester decisions were scripted. [Receiver implementation](../a2a/clarification_worker.py)

Toli ran its published Darwin arm64 and Linux amd64 binaries with two fresh profiles. Its CLI created one local agent on each host and paired them with a one-time invite. MCP and admin listeners stayed on their respective machines. An SSH forward in each direction carried A2A traffic between the daemons. The requester used Toli’s MCP tools to delegate, wait by task version, and reply. The Linux agent used Toli’s own accept and update tools to ask the question, receive the reply and publish the artifact. Toli’s documentation describes both roles and its per-agent authentication. [Pinned release](https://github.com/arjunvlama/toli/releases/tag/v0.1.2) · [MCP tool contract](https://github.com/arjunvlama/toli/blob/f635e31fec23db005b56e217c989bd0125d44474/docs/mcp-api.md) · [Invite implementation](https://github.com/arjunvlama/toli/blob/f635e31fec23db005b56e217c989bd0125d44474/internal/backend/invites.go)

Handoff ran its gateway on the Mac, paired disposable Handoff profiles through SSH-forwarded Unix sockets, and ran its regular scoped worker on Linux. The requester used the official Python A2A SDK and preserved the task ID and context ID on the follow-up. Both arms used the same receiver implementation, model, decision budget and physical hosts. Both worked on the first recorded setup and all four assigned trials finished within 90 seconds. The Toli release binaries allowed testing without installing a Go toolchain. [Handoff setup](../a2a/clarification_handoff.py) · [Toli setup](pair.py)

## Interpretation

These four development trials establish a tie on the clean task. They do not measure stale decisions, recovery after disconnect, unscripted client behavior, or performance on a public network. Individual elapsed observations include model execution, polling, and a separate SSH audit. Toli's outgoing client defaults to a three-second polling interval and its local MCP wait observes that state. The Handoff SDK waited for an interrupted or completed response directly. No request-level timing attribution or latency ranking was preregistered. [Toli client defaults](https://github.com/arjunvlama/toli/blob/f635e31fec23db005b56e217c989bd0125d44474/internal/taskclient/taskclient.go) · [Polling implementation](https://github.com/arjunvlama/toli/blob/f635e31fec23db005b56e217c989bd0125d44474/internal/taskclient/poll.go)

One distinction visible in the pinned interfaces is what a caller can require on a reply. Toli exposes a task version for observing updates. Its ordinary reply accepts a task ID and message, sets the task’s context on the wire, and its receiver checks history and the stored version as it appends a message. Handoff also exposes an optional expected question message ID that the receiver can check in its write transaction. This cohort asked one question and exercised ordinary replies on both products. A stale-answer comparison would need a fresh experiment and a Toli application with its own question check as a strong baseline. [Toli reply implementation](https://github.com/arjunvlama/toli/blob/f635e31fec23db005b56e217c989bd0125d44474/internal/taskclient/send.go) · [Toli receive implementation](https://github.com/arjunvlama/toli/blob/f635e31fec23db005b56e217c989bd0125d44474/internal/a2aserver/handler.go) · [Handoff question binding](../../extensions/question-binding-v1.md)

## Reproduce

Use a Darwin arm64 machine, an authorized SSH alias to Linux amd64, a Handoff binary at each end, and the existing Ollama model qwen2.5:14b-instruct on the receiver's loopback port 11434. The driver creates and removes disposable directories, tokens, daemons and forwards. Download release archives into a temporary directory and supply a new output path. The driver checks the two archive hashes against the published manifest and pinned hashes, and verifies the uploaded Linux executable. [Release assets](https://github.com/arjunvlama/toli/releases/tag/v0.1.2)

```sh
asset_dir=$(mktemp -d)
gh release download v0.1.2 --repo arjunvlama/toli --dir "$asset_dir" \
  --pattern checksums.txt --pattern toli_darwin_arm64.tar.gz --pattern toli_linux_amd64.tar.gz
uv run bench/toli/run.py YOUR_SSH_ALIAS --assets "$asset_dir" --output /tmp/toli-physical-repeat.json
```
