# Handoff 0.2 return-path evaluation

**The strongest demonstration is a late answer from an offline Linux verifier into an existing Codex conversation.** Codex sent a request and its turn ended. The verifier was then brought online in a Debian VM with no outbound route to the originating Mac. The Mac collected the reply over its existing SSH route. A local Codex app server resumed the intended conversation and the exact answer appeared there. All three outcomes were observed in native history: matching artifact, differing artifact and stale revision. There were zero driver prompts after the original request. Time from starting the verifier through observing the native outcome was 9.2–10.5 seconds in these three trials. Setup was excluded. [Recorded outcomes](offline-codex-linux.json) · [Reproduction driver](../tests/codex_wake.py)

## Mechanisms and controls

- A sender can receive the result during its MCP call, or keep a stable request ID when its wait ends. Up to eight MCP waits can be pending while the same client processes other requests. Cancelling a wait leaves the durable task intact. A late Codex notification can use an owner-selected Unix app-server socket and carries the original request ID. In the previous environment the CLI explicitly reported that the message was queued and no daemon or remote server was selected for resume. The dedicated endpoint reproduced native visibility in **3/3 local late-reply tests**, with answers generated only after the original turn ended. A preliminary test observed one success, then the next foreground resume failed during fixture reuse. The three-trial driver waits for native turn completion and releases its test server between cases. [Local native evidence](late-replies.json)
- Peers can now exchange replies when only the origin can initiate connections. On the receiver, an authenticated collection request can retrieve only a stored reply to the verified caller's original request. On the origin, the reply and receipt intent commit together before network acknowledgment. The return-only pairing prevents ordinary outbound requests to that peer. An independent test also retrieved both Linux verdicts with **no origin listener process**. [Cross-OS observations](outbound-linux.jsonl)
- The receiver can grant an exact peer permission to use an enrolled fixture checker. Only an explicitly typed request with a revision and artifact selects it. This runs a deterministic local check without a destination model turn. On a stale checkout the receiver returns an unavailable outcome without a match/mismatch assertion. The grant exposes an equality oracle to that peer. A normal language request stays in the inbox.

## Recovery under a one-way connection

| Condition | Previous draft | Collection disabled | Collection enabled |
|---|---:|---:|---:|
| Healthy bidirectional route | 20/20 | 20/20 | 20/20 |
| Reverse route unavailable | 0/20 | 0/20 | 20/20 |
| Reverse route unavailable, destination service restarted | 0/20 | 0/20 | 20/20 |
| Reverse route unavailable, origin service restarted | 0/20 | 0/20 | 20/20 |

Each disrupted cohort held 20 committed replies behind a temporarily unavailable forward route. At restoration the observer allowed eight seconds to obtain exact results. Each enabled cohort also recorded 20 receiver-side custody acknowledgments and zero unexpected or duplicate origin inbox rows. The three cohorts completed within 2.6 seconds of restoration in the recorded run. Independent processes and SQLite files were on one Mac. The 60 requests share three fault events, so treating them as 60 independent outages would overstate confidence. This is a coverage gain over the earlier push-only design; the result is specific to these routes and schedules. A 20-request healthy cohort establishes basic compatibility. [Raw observations](recovery-final.json) · [Fault driver](route_recovery.py) · [Evaluation plan](return-plan.md)

## Private fixture comparison across operating systems

The Mac and Debian 13 ARM64 guest ran separate binaries on one physical machine. Each of 24 randomly ordered cases checked an artifact against an enrolled file, eight per outcome. All 24 correct results returned during the original scripted call. In an additional case, the receiver committed the request while its verifier was offline. Restart and retry of that ID produced one logical request and the correct answer. [Raw SSH results](verified-fixtures-final.json)

A direct SSH command using the same revision guard and byte comparison also scored 24/24. Its median time was about **10 ms** versus **126 ms** for Handoff on this machine and SSH configuration. Handoff adds durable encrypted envelopes, peer-scoped checks, retries, polling, receipts and an origin-session result. Timing includes local CLI launch and the SSH control connection. No model tokens were required by either scripted arm. A separate real Codex run obtained **3/3** correct native verdicts during the original turn with one MCP call each, taking 11.8–12.9 seconds. These are read-only fixture tasks. Free-form decisions still require a human or agent. [Native trials](verified-native.json) · [Driver and direct control](verified_returns.py)

## General live Codex/T3 lookups

All 18 planned assignments were offered. The bounded same-turn treatment achieved **0/6** verified lookups, the previous explicit-read path **2/6**, and the synchronous native control **0/6** by the deadline. The predeclared five-of-six same-turn target failed. The two verified previous-draft runs took 50.2 s and 102.3 s. A success-only latency statistic for the other arms would be undefined. The independent 60/60 transport-recovery target passed. The combined demonstration gate in the original plan therefore failed; the offline Linux and explicit Codex wake demonstrations support narrower, separately tested claims.

The six blocks cycled through all arm orders on one warm Codex/T3 session pair. Every task required an unpredictable table answer provided only to T3. Scoring required a correct tool return, native origin text and destination evidence within 120 seconds. The candidate's single wait was capped at 45 seconds. The previous draft could explicitly read the result in a second turn. The native control invoked T3's synchronous send operation through a scoped MCP wrapper. Native output, duration and emitted origin token counters are retained per assignment. These counters alone cannot establish the total cost of both agents.

At the closing observation the isolated T3 run projection showed five queued, one running and twelve completed runs from the 18 submissions. A completed destination run alone does not establish that the exact answer was returned to the origin by deadline. [Queue observation](t3-queue-observation.json)

T3 queued later assignments behind an unfinished run. A lookup taking longer than a wait can consume capacity after its trial ends. That carryover, the shared history, different return budgets and the small number of session pairs prevent a clean speed comparison. This series exercised the bounded-wait implementation before the outbound collector and late-notification changes. It does not test those changes as a rescue treatment. A repeat should admit a task only after both sessions have drained, isolate concurrent load as its own condition and measure end-to-end completion against the same absolute deadline, including asynchronous recovery. The agreed product superiority thresholds remain unestablished. [Live rows](live-returns.json) · [Driver](live_returns.py) · [Decision rules](../handoff-metrics-v1.md)

## Reproduction

Run the local demo or open the offline evidence page. The page includes a recording of a real invocation and can export the underlying measurements. The published development results use synthetic inputs. No hosted service or public release was created.

~~~sh
./examples/demo.sh
cargo test --locked
cargo clippy --all-targets --locked -- -D warnings
~~~

To rebuild the comparison baseline from this directory's parent, use the archived original source. Its release binary rebuilt byte-for-byte on the test Mac. Each JSON study identifies its configuration; the native lookups used a development build containing the wait change, and the SSH and notification studies exercised subsequent builds. The local fault suite was also run during development before the final comparison.

~~~sh
work=$(mktemp -d)
tar -xzf bench/baselines/handoff-0.1.0-src.tar.gz -C "$work"
cargo build --release --locked --manifest-path "$work/handoff-0.1.0/Cargo.toml"
cargo build --release --locked
python3 bench/route_recovery.py --previous "$work/handoff-0.1.0/target/release/handoff" --output "$work/recovery.json"
~~~

Reproducing the Linux/native demonstration additionally requires an SSH host with the updated binary installed, a trusted SSH config, and a disposable existing Codex thread. The test starts a temporary owner-local app server, generates a fixture on the guest and cleans up its temporary profiles and processes.

~~~sh
python3 tests/codex_wake.py --thread "$DISPOSABLE_CODEX_THREAD" --project "$PROJECT" \
  --ssh-host "$GUEST_ALIAS" --ssh-config "$SSH_CONFIG" --output "$work/offline-native.json"
~~~

[Portable evidence page](showcase.html) · [Setup](../README.md)
