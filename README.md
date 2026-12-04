# Handoff

Handoff delivers a question to a paired workspace and returns the recipient’s answer to the sender. A person can use the CLI, a tool-enabled agent can use MCP and a remote service can use A2A. The receiving workspace can stay offline until it is ready. A durable task ID lets the sender reconnect and retrieve the result. A recipient can also ask a follow-up question on that task.

To connect an existing MCP host to a remote A2A endpoint, add the pinned bridge command and the endpoint URL to its MCP configuration. [Copy the configuration](adapters/README.md#connect-an-mcp-host-to-any-supported-a2a-endpoint)

| What you already use | How to connect |
| --- | --- |
| An MCP host with a local Handoff profile | Register the Rust stdio server to get seven tools for asking, inspecting an inbox, replying and checking status. |
| An MCP host on another machine | Point a stdio MCP entry at the pinned public Python bridge. The client can use its two tools to ask a remote A2A agent and check the task. [Configuration without cloning](adapters/README.md#connect-an-mcp-host-to-any-supported-a2a-endpoint) |
| An OpenCode agent reviewing files on another computer | Enroll the files on the receiver. The worker returns an answer after OpenCode reads them and reports missing input or execution failure. [Run the reader](adapters/README.md#receive-a-file-review-in-opencode) |
| A remote agent that receives work | Register a scoped worker over stdio or SSH. It can claim work from one peer, renew or release it, and send a durable answer. Several workers can share that queue. |
| An MCP host that needs a person to confirm a choice | Use the restricted connector to present the current question in a host form and bind the returned choice to that question. [Setup and host requirements](adapters/README.md#require-a-host-confirmed-decision) |
| A teammate who only needs to follow a task | Give their host a read-only bearer and a task ID. It can recover the transcript, read the result and follow updates. [Gateway and client configuration](adapters/README.md#use-an-a2a-client-with-a-handoff-workspace) |
| An A2A client | Discover the Rust gateway through its Agent Card, send a text task and retrieve the result by ID. |
| An A2A agent you already operate | Point the portable bridge at that agent’s discovery URL. The bridge can use JSON-RPC or HTTP+JSON. Your agent can run independently of Handoff. |
| A custom runtime or a human-operated terminal | Use the JSON CLI and poll the inbox. An owner-supplied executable can wake a specific session when mail arrives. |

The portable connectors passed on Windows Server 2025, macOS 15 and Ubuntu 24.04. On each platform a stdio MCP client received an exact reply from an independent JavaScript A2A agent, and all seven host-confirmation tests passed. [Three-platform run](https://github.com/AvichalDwivedi2205/handoff/actions/runs/47211023395)

The Rust profile service runs on macOS and Linux. A profile belongs to one project and session. Native T3 Code and Codex notifications are included. Other hosts can connect their own wake mechanism. [Connect a runtime](adapters/README.md) · [Recorded compatibility results](bench/interop-0.3.0.txt) · [Run the compatibility tests](tests/interop.py)

[Compare measured workflows](bench/COMPARISONS.md) · [See the latest restart and read-only tests](bench/a2a/observer/README.md)

## Try a verified handoff

From this directory, with stable Rust, Git and Python 3 installed, run the following command.

~~~sh
./examples/demo.sh
~~~

The demo builds the binary, queues a request while the recipient is offline, restores the route, and returns a match, a mismatch and a stale-revision refusal. The receiver has no outbound route to the sender. It cleans up on exit. To install the CLI in the location used by the SSH route, run the following commands on each participating device.

~~~sh
cargo build --release --locked
mkdir -p "$HOME/.local/bin"
install -m 755 target/release/handoff "$HOME/.local/bin/handoff"
~~~

## Connect existing sessions

1. On each device, choose one session, its host label and its project. Use one profile per session and the actual session ID and absolute repository path. The host label can identify your own runtime. For a CLI-only session use manual. Add the init option --fixture with an absolute in-project file to enroll the one supported local check.
2. Exchange the public keys printed by init through a trusted channel. The card command prints a profile's key again. On each side, pair the other side's public key, a local alias and the route to its profile.
3. Start serve in a terminal on each side for background retries and local socket reception. Add --notify-incoming to opt into native wake attempts. The owning T3 environment must be selected in T3CODE_HOME when using a nondefault T3 data directory. Codex uses the service’s PATH. For T3 the service also checks the desktop-installed launcher at `~/.t3/bin/t3` when the command is missing from PATH.
4. Register the MCP command below in the intended session or its isolated harness configuration. The server checks the supplied thread binding and compares a harness-issued native ID when the environment provides it. A shared OS account is one trust boundary. A profile and its keys are accessible to other processes running as that user.

~~~sh
profile="$HOME/.local/share/handoff/profiles/review"
handoff --home "$profile" init --host codex --thread "$THREAD_ID" --project "$REPO"
handoff --home "$profile" pair --name teammate --key "$PEER_PUBLIC_KEY" --via "ssh:teammate-host/review"
handoff --home "$profile" serve --notify-incoming
~~~

The SSH route uses an existing OpenSSH host alias, a verified host key and noninteractive credentials. The remote executable must be at ~/.local/bin/handoff and the remote profile at ~/.local/share/handoff/profiles/PROFILE. The owner provisions the SSH login. For push delivery, configure a reverse route. For outbound-only delivery, configure the peer to accept collection as shown below. HANDOFF_SSH_CONFIG can point at a private SSH configuration. For two local profiles, use socket:/absolute/path/to/peer-profile/peer.sock instead.

A stdio MCP server entry has this shape. Replace every placeholder. In Codex, scope this to the particular session, for example with per-invocation configuration overrides. For T3, the CLI adapter can use the existing thread directly. MCP configuration depends on the underlying provider.

~~~json
{
  "command": "/absolute/path/to/handoff",
  "args": ["--home", "/absolute/path/to/profile", "mcp", "--thread", "EXACT_NATIVE_THREAD_ID"]
}
~~~

The tools are handoff_ask, handoff_inbox, handoff_read, handoff_reply, handoff_check, handoff_collect and handoff_status. The sender may pass artifact_name and artifact_text together in handoff_ask. The CLI also accepts an explicit local binary file up to 128 KiB. Reuse the same request UUID after a timeout. Receivers inspect the sender before opening a message. A generic MCP client can poll its inbox during a turn. Native wake depends on the host's availability and policy.

~~~sh
handoff --home "$profile" ask teammate "Does this sample match your fixture?" \
  --revision "$(git -C "$REPO" rev-parse HEAD)" --attach "$SAMPLE"
handoff --home "$profile" status "$REQUEST_ID"
# At the receiving profile, substitute its local alias for the origin.
handoff --home "$RECEIVING_PROFILE" check origin "$REQUEST_ID"
~~~

## Outbound-only replies and automatic fixture checks

On the receiving device, enroll a dedicated fixture during initialization. Pair the origin using its exact key and the route `return-only`. The owner can enable automatic equality checks for that peer. Normal text requests stay available in the inbox. The verifier accepts only the enrolled file and a revision-bound equality check.

~~~sh
handoff --home "$receiver" pair --name origin --key "$ORIGIN_PUBLIC_KEY" --via return-only
handoff --home "$receiver" serve --check-from origin
~~~

On the originating device, pair the destination using its SSH route. Start the collector, then ask from the CLI or MCP with an exact Git revision. The collector picks up previously accepted outstanding requests after a restart.

~~~sh
handoff --home "$sender" serve --collect-from dest
# In another terminal
handoff --home "$sender" ask dest "Compare the sample" --request-check \
  --revision "$REVISION" --attach "$SAMPLE" --wait-seconds 8
~~~

An authenticated query for a specific request retrieves its encrypted reply. The sender checks the return peer and request ID and commits the reply and receipt intent in one transaction. A one-shot `collect REQUEST_ID` works even when the originating device has no running listener. Collection and typed checks require updated peers. Ordinary messages retain their previous wire representation.

For MCP, use `request_check: true`, `artifact_name`, `artifact_text` and `revision`. The service compares bytes only for a typed request from a peer explicitly listed in `--check-from`. The permission also covers outstanding typed requests from that peer. An unavailable fixture or moved revision yields an explicit unavailable result with no equality verdict. This permission allows repeated equality queries against the enrolled fixture.

Set `wait_seconds` on `handoff_ask` or `handoff_status` to wait up to 45 seconds for a local result. The wait begins after the send attempt. Each SSH exchange has a 15-second application deadline, so a silent remote process returns a pending delivery error. A pending or cancelled wait keeps the original durable request ID usable. The MCP server handles up to eight concurrent waits and can process inbox and reply calls while they are pending. A waiting caller can use ordinary inbox/pull operation without enabling native notifications.

For a late reply into Codex, the notification carries the original request ID. The CLI can target the owner's local app server with `HANDOFF_CODEX_SOCKET=/absolute/path/to/codex.sock` in the environment of `serve --notify-incoming` or `notify`. The owner starts and configures that server and its session-bound MCP tools. A Codex queue command can persist a notice even when resume fails. Consult native history to verify visibility.

## Offline delivery and failure behavior

For peers that cannot be online together, assign each recipient a dedicated durable maildrop directory. Set the sender's route to drop:/absolute/path/to/that-directory. Run serve --drop or sync --drop against the recipient's copy. Both sides need a writable route in the return direction. Use a shared mount or a separate courier that delivers complete .handoff files atomically. This draft supplies the queue format and consumer. Mailbox hosting, user accounts and NAT traversal require separate infrastructure.

The sender commits intent before transport and retains its envelope. The destination commits before issuing an authenticated receipt. A dropped receipt can trigger a resend. The receiver deduplicates the logical ID and reissues the receipt. A replay with changed content, an unexpected return peer or a second conflicting answer is refused. A crash between saving a native notification intent and learning the host's outcome leaves an uncertain status for an operator to inspect. Native CLI acceptance alone cannot establish visible delivery.

The verifier checks the expected Git HEAD before and after reading the enrolled file and compares its current bytes to the attachment's digest. The fixture may be untracked. A returned match or mismatch is the pinned recipient's report. This is an equality oracle that reveals one bit about the receiver's data per permitted comparison. Only enroll a fixture for peers who should be able to make those queries.

Pairwise envelopes use RustCrypto crypto_box and fresh nonces. Public routing keys and ciphertext lengths are visible to a courier. Messages, attachments and key material are readable by the profile owner on local disk. Revocation blocks subsequent processing for that peer on that profile. Previously delivered content can still exist elsewhere. Seven-day acceptance expiry uses the two device clocks. Physical deletion, queue-wide quotas, keychain storage, key recovery and rotation, and a cryptographic review are outstanding. Use synthetic or low-sensitivity material while evaluating this draft.

## Measured results

A Mac A2A caller received the exact Linux receipt from Handoff's OpenCode reader. A missing file produced INPUT_REQUIRED without an artifact, and the corrected request completed under the original task ID. A2A Serve returned the healthy receipt and marked its missing-file explanation COMPLETED. Each product saw one request per shared condition. [Two-device results and the initial worker failures](bench/opencode-outcomes/README.md)

On a Mac-to-Linux project review, Codex retrieved the exact result after reconnecting through both Handoff and A2A Serve v0.1.0. Each passed one assignment with stock OpenCode reading the files on Linux. A separate pair of Claude sessions reached a provider usage limit before dispatch. [Two-device product comparison](bench/a2a-serve/README.md)

The comparison table covers verified completion, caller tool use and latency against scoped SSH, A2A Serve, Agent Bridge, Toli, official A2A SDK implementations and Concord. It also records the Cloudflare Code Mode restart benchmark. [Compare by workflow](bench/COMPARISONS.md)

Ten clients repeatedly reading 128 durable tasks on one Apple M4 reached **47,483 verified status reads/s at 0.33 ms p95** on Handoff. The previous build reached **26,678/s at 0.65 ms**. The median paired throughput gain was 62%. Against the official Rust SDK with our SQLite store the paired gain was 7.8%. A minimal cached Axum server reached 55,258/s and led in all three blocks. [Six-server comparison and raw results](bench/a2a/status-cache/README.md) · [Previous four-server comparison](bench/a2a/status-rust/README.md)

For complete tasks, Handoff delivered **598 verified digest handoffs per active burst second** locally, compared with **621** through an application using the official JavaScript SDK and a leased SQLite worker. Across a private Mac-to-Linux link with the worker and receiving profile on Linux, Handoff first delivered 55–57/s. Batching up to eight authenticated packets per socket exchange raised that to 90.6 and 96.3/s against 60.7 and 53.1/s for the previous build in paired trials. Committing each batch in one durable SQLite transaction on both sides then reached **136.9 and 126.9/s** against 91.1 and 87.7/s, with p95 falling to 58.5 and 74.2 ms. [Complete handoff measurements](bench/a2a/status-cache/README.md#complete-handoffs) · [Socket batch trial](bench/a2a/status-cache/README.md#socket-batches-on-the-physical-link) · [Group commit trial](bench/a2a/status-cache/group-commit-results.md)

An earlier JavaScript comparison ran the same client workload in a separate cohort. Handoff served **23,138 verified reads/s at 0.75 ms p95**, compared with 11,172 reads/s at 1.53 ms for the official A2A JavaScript SDK with SQLite and 14,496 at 1.20 ms for minimal Express/SQLite. These are medians of three 20-second runs per implementation after warmup. All 2,932,829 measured responses were correct. The earlier two-task experiment showed a larger lead. [Sustained results and reproduction](bench/a2a/status-sustained/README.md) · [Shareable chart](bench/a2a/status-sustained/sustained-reads.png) · [Two-task experiment](bench/a2a/status-peers/README.md)

With ten simultaneous local readers, combining two redundant SQLite lookups with the main task query raised verified throughput by 12.3% and reduced p95 latency by 12.6% in the median of eight paired runs. Every pair improved on both measures. All 114,688 reads in the one- and ten-reader experiment returned the expected task. [Workload and per-run results](bench/a2a/status-cost/combined.md) · [Download the chart](bench/a2a/status-cost/combined-throughput.png)

Can another session recover the original conversation after the gateway restarts? A fresh client retrieved the exact requested messages on **12/12 reads**, up from **0/12** on the previous build. An application using the official JavaScript A2A SDK with SQLite also scored **12/12**. Each route ran two tasks between a Mac and Linux. Each task committed one choice. [Restart comparison and offline verifier](bench/a2a/history-resume/README.md) · [Use history from an MCP host](adapters/README.md#connect-an-mcp-host-to-any-supported-a2a-endpoint)

What happens if the connection drops after a remote test finishes but before the result comes back? In four deliberately interrupted Mac-to-Linux tasks, Handoff and a scoped SSH tool with durable lookup each returned both original results to Claude Code. Each test ran once. Median time from starting Claude to its final answer was 10.63 s for Handoff and 9.80 s for SSH in those interrupted cases. [Experiment and reproducible Git fixtures](bench/revision-review/lost-return/README.md) · [Recovery timeline](bench/revision-review/lost-return/recovery-timeline.png)

Claude Code on a Mac asked a Linux checkout to run a named test at a specific Git commit. Handoff and a scoped SSH tool each reported the passing test and the real assertion failure, and skipped the test after the checkout moved. All six answers reached their original sessions with the correct commit and verification code. Median wall time was 6.22 s for Handoff and 5.44 s for SSH across three cases each. The public fixtures can be checked offline with Git and Python. [Native developer workflow, timings and reproduction](bench/revision-review/README.md)

Can someone ask for a record in ordinary language and get the right ticket back from another computer? On one Mac–Linux pair, Claude Code and Cursor CLI returned the exact ticket in 0/4 sessions with a generic tool, 3/4 when the tool showed the receiving agent’s published input format, and 4/4 when the identical guide was copied in manually. Each of the seven successes made exactly one committed selection on Linux. [Twelve native sessions and reproduction](bench/a2a/native_skill.md) · [Shareable chart](bench/a2a/native-skill.png)

The Rust gateway passed 35/35 selected upstream A2A JSON-RPC tests covering discovery, text tasks, concurrent streams and reconnects. The latest portable bridge can use two requests per turn on a streaming endpoint, down from three in its default mode. Direct SDK clients used one. All 12 two-turn tasks in that comparison returned the Linux worker’s exact result, with one committed choice per task. [Selected upstream tests](bench/a2a/official_kit.md) · [Mac and Linux experiment](bench/a2a/stream-submit-device.md) · [Enable streaming submission](adapters/README.md#connect-an-mcp-host-to-any-supported-a2a-endpoint)

On a Mac waiting for an agent on Linux, the revised MCP bridge used two observation requests for a delayed answer and three after a dropped stream. The previous polling bridge used six in each case. A direct A2A SDK client matched the revised bridge on both. All three returned the expected outcomes across 36 assignments in the repeat. [Experiment and individual runs](bench/a2a/stream-observation.md) · [Shareable chart](bench/a2a/stream-observation.png)

In two fresh Codex terminals on a Mac, an ordinary request containing only a record reference was enough to start a Linux task and open its choice form. Each scripted selection returned the correct Linux-only ticket to the original terminal with one receiving model call and one application write. The runs took 23.13 and 14.47 seconds. One agent self-corrected after two extra tool calls. A separate instructed case also recovered after its open form went stale and both services restarted. [Native results, limits and reproduction](bench/a2a/question-binding.md#what-did-a-requester-actually-see-in-codex)

A delayed answer can land on the wrong question even when it carries the right task ID. In four deliberately forced Mac-to-Linux conflicts, Handoff's optional question-ID check prevented all four stale selections and committed all four current choices. An independent official A2A SDK application with a SQLite check matched it. Codex and Claude Code recovered 4/4 with explicit recovery instructions and 0/4 in a separate ordinary-language cohort. Two Codex turns retried the old decision without asking again. Two Claude turns never started a task. A separate host-confirmed connector passed 5/5 scripted cross-device assignments, including both stale-form cases. [Benchmark and reproduction](bench/a2a/question-binding.md) · [Shareable chart](bench/a2a/question-binding.png) · [Host-confirmed writes and receiver counts](bench/a2a/confirmed-choice.png) · [Configure confirmed choices](adapters/README.md#require-a-host-confirmed-decision)

Toli v0.1.2 and Handoff each passed 2/2 clean Mac-to-Linux clarification tasks against the same receiving model and application ledger. Cloudflare Think with an application-side question check also rejected a stale approval and applied the fresh choice in local workerd. [Physical Toli comparison](bench/toli/README.md) · [Cloudflare Think comparison](bench/cloudflare/README.md)

Development is staying at 0.8.0. In the latest single-machine replication, a Codex user got six of six correct answers back in the original turn from an idle Claude Code receiver. The direct native control also completed six of six and had a lower median latency. Six Handoff lookups also recovered after an eight-second service interruption with only an outbound return path. The separate T3 enrollment pilot still requires direct user confirmation. [Live results and reproduction](bench/RECEIVER-PILOT.md) · [Connect a receiving session](adapters/README.md#connect-a-receiving-session) · [Current milestones](ROADMAP.md)

Codex and Claude Code on a Mac recovered the original ticket from a crashed Linux worker through both Handoff and the official A2A JavaScript SDK. Waiting inside the portable MCP tool took 16 model-issued calls for 16 requests. Immediate return took 34 calls for 16 requests. Both modes were exact on every assignment. [Cross-device comparison and data](bench/a2a/native-effect.md) · [Chart for sharing](bench/a2a/native-effect.png)

A worker can now recover the original result after it writes to a SQLite application database and dies before replying. In two Mac ↔ Linux runs at that boundary, ordinary retries created 64 tickets for 32 requests. The Handoff adapter and an application-native unique key each created 32 and returned all 32 original IDs. [See the crash tests](bench/EFFECTS.md) · [Integrate a SQLite worker](adapters/README.md#write-to-an-application-sqlite-database-once)

Handoff returned six of six exact answers after the SSH link dropped mid-request between a Mac and a Linux GPU server. A retrying direct SSH control also returned six of six. In two paired local experiments, detecting a restored forwarding socket reduced median time to recover a pending answer by 77–81%. [Recovery results, upstream comparison and reproduction](bench/RECONNECT.md)

On two physical devices, Claude Code on a Mac and Qwen on a Linux GPU server exchanged synthetic lookups in both directions. Handoff and a direct SSH control each returned 12/12 exact answers in the repeated run. Direct SSH had the lower median in both directions. [Two-device setup, timings and raw data](bench/TWO-DEVICE.md)

Python workers can now return finished answers while a slower sibling task is still running. On a mixed-duration workload, this reduced the median wait for quick replies by 58–59% across two experiments against a worker with the same four execution slots. It uses the existing 0.8.0 receiver. [Use the adapter](adapters/README.md#return-short-answers-while-another-task-is-running) · [Measurements and limits](bench/a2a/ready-evaluation.md)

Handoff 0.8 lets a worker commit up to four ready answers and reserve up to four tasks in one recoverable SQLite transaction. In eight-request bursts with an injected 8 ms worker round trip, p95 time to a verified reply was 39.12 ms. Handoff 0.7 took 89.79 ms claiming one task at a time and 41.84 ms with four pipelined claims. The JavaScript A2A SDK with a comparable leased worker took 39.00 ms. [Worker API](adapters/README.md#receive-several-tasks-in-one-turn) · [Benchmark, recovery tests and reproduction](bench/a2a/batch-evaluation.md)

Handoff 0.7 introduced atomic completion and next-task claiming. In its original eight-request, 8 ms experiment, p95 time to claim fell from 149.24 ms to 77.02 ms compared with sequential calls in 0.6. [Earlier external-worker comparison](bench/a2a/worker-turn.md)

Handoff 0.6 returned verified replies at 19.10 ms p95 in local bursts of eight, down from 31.83 ms in 0.5. The official JavaScript SDK with its SQLite store and in-process executor took 11.77 ms. The Handoff worker also recovered the original pending task in three whole-stack restarts. [Measurements and reproduction](bench/a2a/burst.md) · [Earlier SDK and Concord comparisons](bench/a2a/README.md)

The return-path evaluation includes a recorded demo, one-way connection recovery, and a late Linux result observed in a real Codex conversation. [Offline results showcase](bench/showcase.html) · [Methods and limitations](bench/RETURN-RESULTS.md)

## Tests and comparative evidence

~~~sh
cargo test --locked
cargo clippy --all-targets --locked -- -D warnings
npm install --prefix /tmp/handoff-comparator @concord-ai/concord-mcp@0.26.0
python3 bench/compare.py --concord-bin /tmp/handoff-comparator/node_modules/.bin --output /tmp/handoff-comparison.json
~~~

The benchmark creates fresh temporary workspaces. The optional native smoke test requires existing disposable sessions and uses live model calls. The cross-host test requires an already trusted SSH login with Git and the release binary on the second OS. Each script's --help describes its inputs. The evaluation report includes timings, successes, limitations and reproduction details. [Evaluation](bench/EVALUATION.md)

The current protocol between profiles is private to this draft. The gateway exposes A2A text tasks at the edge. A hosted outbound-only mailbox, signed installers, a native Windows profile service and automatic reconciliation of native conversation history remain roadmap items. [Architecture](architecture.md) · [Preregistered product metrics](handoff-metrics-v1.md)
