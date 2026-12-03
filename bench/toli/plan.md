# Paired physical-device clarification

Freeze before any trial. This engineering comparison asks whether a requester on a Mac can obtain one value known only to an independent Linux worker, after seeing its question and making a choice. The two devices communicate on loopback listeners through SSH forwarding. Use fresh application and transport profiles. The requester may use native documented interfaces. Source tags and choices are synthetic.

| Block | Order | Choice |
| --- | --- | --- |
| 1 | Toli, Handoff | amber |
| 2 | Handoff, Toli | teal |

Pin Toli to release v0.1.2, commit f635e31fec23db005b56e217c989bd0125d44474. Verify downloaded executables against the published archive checksums. Record Handoff executable hashes at both ends. Use the existing clarification_worker.py implementation and qwen2.5:14b-instruct at the same Linux endpoint in both arms. The receiver creates two independent random 96-bit values after receiving each new task. Allow one ordinary request, one delivered input-required question, one scripted choice, one destination model invocation, and 90 seconds per assignment after setup. Polling for updates is permitted. No forced restart, packet loss, model retries or stale-answer injection. The requester cannot consult the audit ledger before the protocol returns a final answer.

Primary pass requires an exact visible question, terminal completion on the original task, a value matching the chosen Linux row, and exactly one independent committed selection plus one model call. Record each predicate and each attempt. Infrastructure bring-up failures are reported separately. A failed scored assignment stays in the denominator. This four-assignment public development exercise measures feasibility on this topology. It cannot support a protocol speed, superiority or reliability ranking.
