# Can an agent recover a completed test after losing its return connection?

Handoff and a scoped SSH tool with durable lookup each returned the original test verdict in **4/4 native Claude Code sessions**. Each route handled a healthy pass, healthy failure, interrupted pass and interrupted failure on a physical Mac–Linux pair. All eight final answers included the actual 40-character Git revision and the exact verification code independently observed on Linux. Every assignment launched the named test once and committed one receipt. The four deliberate disconnections all landed after the application committed and before the first complete result reached the caller. [Registered experiment](../lost-return-plan.md) · [Frozen implementation](implementation.md) · [Raw assignments](results.json)

| Condition | Handoff verified | Durable SSH verified | Median native time, Handoff | Median native time, SSH |
|---|---:|---:|---:|---:|
| Healthy | 2/2 | 2/2 | 5.90 s | 5.62 s |
| Interrupted after commit | 2/2 | 2/2 | 10.63 s | 9.80 s |

The agent used one tool call per assignment in both arms. The costs Claude Code reported for four assignments were $0.01185 for Handoff and $0.01133 for SSH. Both interrupted SSH sessions finished sooner than their matched Handoff sessions in this run. Two interrupted pairs on one device link give little information about usual latency. [Per-assignment timings and token counts](results.json) · [Recovery timeline](recovery-timeline.png)

### What crossed the connection

The ordinary-language request asked Claude Code on the Mac to run a named test against a specific Linux checkout and report whether it passed, failed or had moved. The receiver executed a real Python unittest on each fresh Git checkout. A distinct process recorded its start, exit and assertion outcome. A separate SQLite reader observed the original receipt and a gated application return. Each interrupted assignment then lost its entire private data SSH connection, including both Handoff forwarding directions. The new data connection was ready **4.31–4.35 seconds** after the previous master exited. Management traffic remained available for observation and cut control. [Fault mechanism and software pins](implementation.md) · [Eight checkout bundles](results.checkouts.tar.gz)

| Assignment | First complete tool result | Native response complete | Time from restored connection to tool result |
|---|---:|---:|---:|
| Healthy pass, Handoff | 3.22 s | 5.77 s | — |
| Healthy pass, SSH | 2.74 s | 5.50 s | — |
| Healthy fail, SSH | 3.14 s | 5.75 s | — |
| Healthy fail, Handoff | 3.33 s | 6.03 s | — |
| Interrupted pass, SSH | 7.52 s | 9.62 s | 0.08 s |
| Interrupted pass, Handoff | 8.31 s | 10.61 s | 0.41 s |
| Interrupted fail, Handoff | 7.75 s | 10.65 s | 0.36 s |
| Interrupted fail, SSH | 7.58 s | 9.97 s | 0.27 s |

The first result clock runs from Mac dispatch to the complete tool response flushed onto the native client's stdio pipe. The native wall clock runs from command launch to process exit and includes final answer generation. Restoration readiness required a new accepted data command and both forwarding sockets. The Linux timestamp was generated inside the receipt transaction. A separate Mac monotonic timestamp records when management received confirmation of that committed row. Fresh profile pairing, private service startup and tool-manifest checks took 2.92 seconds on machines with preinstalled binaries and authorized SSH. The full eight-case experiment took 192.73 seconds including drains and audits. [Raw clocks and costs](results.json)

In each interrupted Handoff case the Mac store had one matching request and zero returned replies through the outage. For each case its stdio bridge made three gateway business calls, consisting of one send, one subscription and one status read, plus one discovery request. The gateway's internal cross-device attempts were outside this HTTP counter. In both interrupted SSH cases the original Linux channel exited with status 255 and zero output bytes. The connector recovered the original result by operation ID. The direct tool made 14 SSH command attempts for the passing checkout and 15 for the failing checkout, including failed read-only probes over the unavailable data channel. The two healthy SSH calls each took one command. The gateway and SSH counters measure different boundaries. [Connection and application records](results.json)

After every native session closed, the controller rechecked the unchanged original receipt and verified one start and one exit across a drain of at least 15 seconds. Independent Git archive replays reproduced four passes and four assertion failures. The public fixtures and verifier support a local rerun with Git and Python:

```sh
python3 bench/revision-review/lost-return/verify_results.py
```

The native runs used Claude Code 2.1.332 and Claude Haiku 5.5. Both arms used the same domain guide and a receiver with a destination-owned operation ledger. SSH included automatic recovery. This establishes parity for this application and fault boundary. The experiment covers an interruption after commit while the first result is gated. Mid-payload loss, machine failure, concurrent independent users and first-time setup by an unfamiliar operator remain open questions. The registered decision rule puts the next comparative effort into measuring user setup or recovery effort with the same durable control. [Registered decision rule](../lost-return-plan.md) · [Offline verifier](verify_results.py)
