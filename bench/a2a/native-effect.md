# How many times does an agent have to ask for the result?

In 32 live Mac-to-Linux assignments, Codex and Claude Code each asked a remote worker to create a ticket. Every worker died after saving its ticket. In all 32 turns the caller ultimately saw the original ticket ID, with exactly one committed ticket. The 16 immediate-return assignments took 34 model-issued MCP calls. The 16 assignments that waited inside the original tool took 16 calls, a 53% reduction. Both Handoff and the independent A2A implementation recovered 16/16 across the two modes.

![Model-issued tool calls in four assignments per configuration](native-effect.png)

## The comparison

The Mac ran Codex CLI 0.172.0 with `gpt-6.2-sol`, or Claude Code 2.1.332 with `claude-haiku-5-5`. Both called the same portable MCP bridge speaking A2A 1.0 JSON-RPC. On the Handoff route, a Mac gateway dispatched to a leased Linux worker. On the other route, the official JavaScript SDK 1.3.0 on Linux ran its DatabaseTaskStore on SQLite with a benchmark lease queue and a separate application database enforcing uniqueness. That queue and the ticket handler are project-supplied application code. The server's SDK, HTTP handler, task events, task store and migrations came from the upstream package. The two routes used authenticated SSH connections between the same machines. The desktop and receiver services stayed up during the worker crash. [Official SDK release](https://github.com/a2aproject/a2a-js/releases/tag/v1.3.0) · [Lease implementation](sdk_jobs.mjs) · [Linux SDK test worker](sdk_ticket.py)

Each harness ran four fresh native sessions. Each session ran the four conditions in rotated order with fresh random request and ticket IDs. The origin called the same ask tool with the same kind of request. In immediate mode, the model could request status until completion. In waiting mode it supplied a 30-second observation window and could still request status afterward. One ask and a correct final answer in the same session were required within 120 seconds. The receiver independently recorded the first committed ID, killed the application process with SIGKILL, replaced it under a new claim, then read the database again. The scorer matched the model's tool result and final output with the Linux task and ticket. All 32 assigned episodes were observed. Each cell below contains four assignments.

| Requester | A2A server | Exact, immediate / waiting | MCP calls, immediate / waiting | Median seconds to observed final, immediate / waiting |
| --- | --- | --- | --- | --- |
| Codex | Handoff | 4/4 · 4/4 | 8 · 4 | 12.59 · 11.36 |
| Codex | Official JS SDK | 4/4 · 4/4 | 8 · 4 | 13.39 · 10.90 |
| Claude Code | Handoff | 4/4 · 4/4 | 10 · 4 | 6.05 · 5.55 |
| Claude Code | Official JS SDK | 4/4 · 4/4 | 8 · 4 | 5.45 · 5.65 |

The caller-visible saving comes from moving status polling into the bridge. The bridge makes its own A2A GetTask requests while a remote task is submitted or working. One MCP call can therefore involve several HTTP requests. Fewer model-issued calls occurred in every requester/server pairing. Both backends achieved the same correctness. The Claude–SDK waiting cell took slightly longer at its median. Four measurements per cell on one warm pair give limited information about speed. Within a block, the four turns share a session and its caches. No installation time, field failure rate or held-out superiority estimate was measured. The raw file includes per-turn usage for each provider. [Registered plan](native-effect-plan.md) · [Assignments, versions and model usage](native-effect-results.json.gz) · [Native controller](native_effect.py) · [Portable bridge as measured](https://github.com/AvichalDwivedi2205/handoff/blob/539b0af/adapters/remote_mcp.py)

## When the data link also disappears

After the native runs, we tested an additional bridge change against the same independent Linux SDK. An instrumented MCP caller independently confirmed acceptance before the first status poll. The driver killed the dedicated SSH data tunnel, verified its loopback forward was unreachable, and kept the management connection alive. The Linux application worker committed its ticket, died, and was replaced while the data route was down. The data tunnel returned 3.16–3.20 seconds after disconnection. A separate control persisted the task ID from its first MCP call and issued its second call when the orchestrator restored connectivity.

| Caller on Mac | Original ticket recovered | Model-free MCP client calls across six requests | HTTP GetTask attempts across six requests |
| --- | ---: | ---: | ---: |
| Initial waiting bridge | 0/6 | 6 | 6 |
| Waiting bridge with status-read retries | 6/6 | 6 | 36 |
| Caller saved the ID and checked upon reconnection | 6/6 | 12 | 6 |

Every arm sent exactly one SendMessage per assignment. All 18 original writes committed once. The initial waiting bridge returned a tool error on the first failed status read. The revised bridge kept the accepted task ID and retried status reads within the original wait budget. Each recovered call made five failed reads and one successful read. The saved-ID control used fewer wire attempts because it knew precisely when the test restored connectivity. A caller supplying its own reliable reconnect signal can use that pattern today. The observation hook only established the acceptance boundary and counted requests. No language model ran in this outage experiment. [Outage plan](bridge-reconnect-plan.md) · [Wire attempts, cut duration and per-request outcomes](bridge-reconnect-results.json.gz) · [Outage driver](bridge_reconnect.py) · [Observation hook](observed_bridge.py)

## Reproduce

Use a trusted Mac-to-Linux SSH alias with port forwarding. Install the matching Handoff build on Linux at `~/.local/bin/handoff`. The runnable comparison used Node 20.20.0 on Linux with the committed npm lockfile. The Mac needs stable Rust, uv, Python 3.11+ and authenticated native clients for the two live cohorts. Warm the bridge's pinned Python dependencies before the native tests.

```sh
cargo build --release --locked
git show 539b0af:adapters/remote_mcp.py > /tmp/handoff-initial-wait.py
uv sync --script /tmp/handoff-initial-wait.py
host=YOUR_TRUSTED_ALIAS
sdk_dir=$(ssh "$host" 'mktemp -d /tmp/handoff-sdk-XXXXXXXX')
rsync -a bench/a2a/{package.json,package-lock.json,sdk.mjs,sdk_jobs.mjs,sdk_ticket.py} "$host:$sdk_dir/"
ssh "$host" "cd '$sdk_dir' && npm ci --no-audit --no-fund"
python3 bench/a2a/native_effect.py "$host" --sdk-dir "$sdk_dir" --bridge /tmp/handoff-initial-wait.py --harness codex --output /tmp/handoff-codex-native.json
python3 bench/a2a/native_effect.py "$host" --sdk-dir "$sdk_dir" --bridge /tmp/handoff-initial-wait.py --harness claude --output /tmp/handoff-claude-native.json
uv run --script bench/a2a/bridge_reconnect.py "$host" --sdk-dir "$sdk_dir" --previous /tmp/handoff-initial-wait.py --output /tmp/handoff-link-outage.json
uv run --script tests/remote_wait.py
uv run --with matplotlib python bench/a2a/native_effect_card.py
```

The reproduction commands pin the original bridge used for the native comparison. Omit the bridge flag to evaluate the working tree instead. The subsequent outage improvement was measured in its separate cohort. The outage driver records both bridge file digests. Use fresh output paths for new runs. [Connect the portable bridge to an existing harness](../../adapters/README.md)
