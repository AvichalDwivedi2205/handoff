# Ask a Mac coding agent to test the exact Linux checkout

A developer gave Claude Code one ordinary request to test a named Linux project at a full Git commit. Through Handoff, **3/3 sessions returned the correct verdict, actual commit and destination verification code**. A scoped SSH tool completed **3/3** as well. Both routes detected the injected assertion failure and skipped the moved checkout without starting a test. Both routes used one model-issued tool call per assignment. The direct SSH baseline had a lower median wall time in this run. [Registered design](plan.md) · [Correction registered before fresh sampling](amendment.md) · [Six outcomes and redacted final answers](corrected-results.json)

| Linux case | Expected process outcome | Handoff native wall | Scoped SSH native wall |
| --- | --- | ---: | ---: |
| Invoice subtotal includes line quantity | One test passes, exit 0 | 6.224 s | 5.068 s |
| Implementation ignores quantity | One test fails its assertion, exit 1 | 6.115 s | 5.460 s |
| Checkout advanced one commit | No test starts | 6.575 s | 5.440 s |

Every assignment used a fresh, real Git repository, an actual `test_subtotal.SubtotalTest.test_extended_price` unittest, a fresh original Claude Code session and a distinct receipt. An independent Linux process recorded each test subprocess's actual exit and output class. After the native reply, the controller queried Git and the execution audit over a separate channel and repeated the test from a clean archive at the observed HEAD for the four eligible checkouts. All four reproduced, and all six working trees stayed clean. The stale tasks reported the actual newer HEAD. Each matching destination receipt was checked in memory against the original user-visible output before redaction. The synthetic Git bundles let readers reproduce the exact code and exit statuses without access to the original private receipts. [Six Git histories](corrected-results.checkouts.tar.gz) · [Offline verifier](verify.py) · [Linux action and process witness](receiver.py)

### Where the work happened

In each Handoff assignment, the Mac connector made one card request plus three business operations at its **Mac** gateway: SendMessage, SubscribeToTask and GetTask. Its paired worker carried the requested action to Linux. The direct MCP tool issued one SSH command per assignment over the existing authenticated master connection. That command took 331, 334 and 137 ms in pass, fail and stale order. Outer HTTP requests and SSH commands count different interfaces; neither count is a number of cross-device packets. Both native callers had exactly the same domain guide, including its input example. SSH exposed typed arguments for its single test command. Handoff exposed its ordinary general-purpose A2A tools with the owner's published skill. [Scoped direct tool](scoped_ssh.py) · [Shared application guide](skill.json) · [Mac controller](run.py)

| Case and route | Mac CLI-reported duration / API duration | Linux action / test wall | Independent Linux validation wall | CLI cost estimate |
| --- | ---: | ---: | ---: | ---: |
| Pass, Handoff | 4.251 / 4.669 s | 228.46 / 79.84 ms | 99.27 ms | $0.00297557 |
| Pass, SSH | 3.340 / 3.578 s | 226.47 / 78.30 ms | 100.99 ms | $0.00273809 |
| Fail, Handoff | 4.333 / 4.788 s | 224.53 / 80.27 ms | 101.17 ms | $0.00290755 |
| Fail, SSH | 3.799 / 4.129 s | 226.98 / 80.55 ms | 99.59 ms | $0.00281237 |
| Stale, Handoff | 4.587 / 5.232 s | 5.28 ms / skipped | 18.99 ms | $0.00300195 |
| Stale, SSH | 3.655 / 4.223 s | 4.61 ms / skipped | 18.85 ms | $0.00284557 |

The outer native wall clock starts immediately before launching Claude and ends at its final result. Device pairing, the manifest preflight and post-call independent validation are outside it. CLI duration and API duration are the CLI's distinct reported counters; they cannot be added to the wall clock. Each workflow used two CLI-reported turns. The three Handoff workflows summed to an estimated **$0.00888507** and three SSH workflows to **$0.00839603**. Actual billed spend was unavailable. The CLI's top-level usage counters totaled 12 input / 1,547 output / 36,202 cache-creation / 45,047 cache-read tokens for Handoff, and 12 / 1,040 / 35,143 / 42,083 for SSH. The CLI's separately reported per-model input/output counts were 3,822 / 1,624 and 3,826 / 1,128, respectively. The raw evidence preserves both structures, thinking-token and cache-duration breakdowns. The same provider/account and machine pair were used throughout. Six opportunities, three different task conditions and no production traffic do not establish a general speed or cost ranking. [Raw usage by session](corrected-results.json)

### Earlier attempts

An initial local import failure reached neither device nor model. In the first physical attempt the staged receiver supplied an invalid claim ID and could not claim work. The first Handoff session timed out after 90.525 s with no test receipt and no CLI cost report. The two completed SSH attempts did verify the pass and fail exit, commit and code. Their lexical verdict categories contained a stale-related term alongside PASS or FAIL, and that early collector omitted the full answer, so their user-visible verdicts remain unverified. Their measured native walls were 5.821 s and 5.639 s, and CLI cost estimates were $0.00314795 and $0.00288405. A fourth native session had begun and was terminated when the controller stopped. The remaining two assignments were never dispatched. Costs for the timed-out and interrupted sessions are unknown. [Import failure](setup-attempt.json) · [Original recorded rows](results.json) · [Dispatch status](hardware-attempt-status.json) · [Original four staged histories](results.checkouts.tar.gz)

The fresh run used valid UUID claims and required a successful idle claim before starting Claude. Ten labeled examples verified the route-blind visible verdict rule, including explicit negation, a false table label, conflicts and absent outcomes. The classifier received only the redacted final answer. All exact revision, receipt, subprocess and independent-reproduction checks were kept. A localhost relay emitted a connection reset when a client closed its connection; every new native answer and independent audit completed. [Visible verdict classifier and calibration](verdict.py)

### Reproduce

From the repository root, verify the clean archive before a live run. For physical collection use the recorded Mac binary, a trusted authorized Linux SSH peer, its recorded Handoff worker installation and the installed Claude Code account. The Linux test action needs Git and Python; it runs no model. The portable adapter is retrieved from exact public Git revision `161e94bfb07881b24d3c9dcfdeeabf15c3309432`. The caller creates disposable private services and checkouts. Use a fresh output path.

```sh
python3 bench/revision-review/verify.py
work=$(mktemp -d)
mkdir "$work/source"
git archive 1f79781146b4c957cd1589c66cc42abcaba25c1d | tar -x -C "$work/source"
CARGO_TARGET_DIR="$work/target" cargo build --manifest-path "$work/source/Cargo.toml" --release --locked
uv run --script bench/revision-review/run.py "$host" --binary "$work/target/release/handoff" \
  --output "$work/revision-review.json"
```
