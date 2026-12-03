# Returning answers from an idle Claude Code session

On 3 December 2026, a Codex user got six of six exact answers back in the same turn from an idle, explicitly enrolled Claude Code session. A synchronous native lookup also completed six of six. In the frozen replication the median was 15.16 seconds for Handoff and 14.51 seconds for direct native routing. On this workload Handoff met the five-of-six development target. The speed comparison favored the native route. [Assignment records](receiver-pilot.json) · [Decision rule](return-plan.md)

| Development cohort | Verified / assigned | Median seconds to visible answer | Range on successes |
| --- | ---: | ---: | ---: |
| Handoff, on arrival, first comparison | 6/6 | 15.89 | 13.38–17.15 |
| Direct native, first comparison | 6/6 | 15.14 | 12.92–25.61 |
| Handoff, on arrival, frozen replication | 6/6 | 15.16 | 14.53–20.58 |
| Direct native, frozen replication | 6/6 | 14.51 | 13.49–16.22 |
| Handoff, delayed destination and outbound-only return | 6/6 | 25.62 | 23.84–30.10 |
| Handoff, T3 CLI enrollment attempt | 0/6 | — | Six setup failures |

## What ran

Each assignment had a fresh Codex CLI 0.172.0 origin using `gpt-6.2-sol`, a fresh receiving session, and a new random lookup key and answer. Only the receiver was given the answer. In the Claude Code 2.1.332 cohorts the receiver used `claude-haiku-5-5`. It had to call its scoped MCP readiness tool and return the correct public key before timing started. A setup failure counted against completion. Separate local projects and profiles ran on one physical Mac. The test does not measure installation time.

Handoff waited in a local process until a request arrived. Only then did it resume the bound recipient session, which could open the selected request and commit its answer. The origin made one MCP ask with a 45-second wait. Scoring required an exact final origin message, the expected tool result, a committed and received answer, a recorded open and confirmation from the addressed session within 120 seconds. The control routed a single MCP call directly to the same native Claude CLI and checked the session ID and answer digest separately. Both arms used the same models, task type, deadline and setup. Keys varied per assignment. Six blocks alternated arm order, with at most two blocks per cohort running concurrently. The second comparison overlapped the outage experiment on the same machine. Read the two comparisons separately.

The outage cohort withheld the destination's socket until eight seconds after the origin durably accepted each request. The destination's return route was set to `return-only` throughout. The origin retried delivery and collected the reply over its own forward route. After that route came up, visible recovery took 7.82–12.57 seconds. This tests six scheduled service interruptions. Hardware sleep, internet routing, physical separation and comparative outage performance remain unmeasured.

## Where the receiver still gets stuck

T3 received the attempted enrollment through its CLI in disposable sessions. Five of six sessions returned the initial readiness word, and none produced the live worker's public key. All six histories contained a request for direct confirmation. Every assignment counted as a failure before the timed lookup. A person granting permission through the T3 interface is a different condition and needs its own trial. [Earlier notice-only pilot](LIVE-0.8.md)

Two earlier development series are included in the raw file. An operator-scheduled listening turn in Claude returned 6/6 answers. The first on-arrival run also returned 6/6. Its default release binary changed during the series, so the frozen comparisons above provide the performance evidence. These are development fixtures. The small samples, warm authenticated setup, and shared machine cannot establish a general success rate or superiority across products.

## Reproduction

Use authenticated, disposable local Codex and Claude Code sessions with the selected models available. The following commands make live model calls. Keep the release binary fixed for the entire run.

```sh
cargo build --release --locked
work="$(mktemp -d)"
cp target/release/handoff "$work/handoff"
python3 bench/active_receiver.py --binary "$work/handoff" --receiver-model claude-haiku-5-5 \
  --jobs 2 --compare-native --output "$work/comparison.json"
python3 bench/active_receiver.py --binary "$work/handoff" --receiver-model claude-haiku-5-5 \
  --jobs 2 --on-arrival --offline-seconds 8 --output "$work/outage.json"
```

The T3 condition adds `--enroll-recipient --same-turn-only` to the earlier fresh-session driver. The frozen replication and outage cohorts used binary SHA-256 `84f79d6027` (full digest in the records). The optional remote status probe was added afterward and has separate integration coverage. [Claude driver](active_receiver.py) · [Native control](native_control.py) · [T3 setup](LIVE-0.8.md#reproduce) · [Receiver setup](../adapters/README.md#connect-a-receiving-session)

For a separate implementation check, four upstream Agent Bridge 4.10.3 delivery tests passed at commit `9038d0a4`. They exercise restart reconciliation and ambiguous native turn starts with a fixture session. Run the following inside that upstream checkout. This is evidence that the competitor addresses these failures. It supplies no head-to-head latency or live completion measurement. [Upstream tests](https://github.com/EthanSK/agent-bridge/blob/9038d0a4dbccfa9edb3c1dd45d25f5b9653e0581/codex-channel/test/delivery.test.mjs)

```sh
cd codex-channel
node --test --test-name-pattern 'after an ambiguous send|restart reconcile suppresses|indeterminate turn/start \(timeout\)|after restart without another turn' test/delivery.test.mjs
```
