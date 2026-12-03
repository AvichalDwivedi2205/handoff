# Cloudflare approval and recovery comparisons

## Code Mode across two machines

Cloudflare Code Mode 0.5.6 passed **3/3 scripted assignments** across an actual Linux caller and a Mac running workerd. All three scripts durably paused after a recorded lookup and before the protected selection. The Mac stopped the runtime, started a new Wrangler process and workerd isolate with the same storage, and verified that the boot identifier changed. The Linux caller retrieved each original pending approval over an SSH tunnel. The independent application table appended every executed lookup and selection. [Registered cases](codemode-device-plan.md) · [Individual observations and source hashes](codemode-device-results.json)

| Linux caller after the restart | What came back to Linux | Final application ledger |
| --- | --- | --- |
| Approve | The original receipt | 1 lookup, 1 selection |
| Approve twice | The first call returned the original receipt. The second returned an execution error. | 1 lookup, 1 selection |
| Reject | Rejection confirmed | 1 lookup, 0 selections |

Every pending list was empty after the final decision. The Linux client used Python, the Mac used the released DynamicWorkerExecutor and SQLite-backed Code Mode facet, and the controller checked the application table independently from the approval responses. Both approved tasks exhibited replay of prior work through a process restart. The effect record uses plain inserts so duplicate execution would be visible. Cloudflare documents that approvals resume the stored script and reuse recorded calls. [Cloudflare runtime API](https://developers.cloudflare.com/agents/tools/codemode/durable-runtime/) · [Fixture](codemode-worker.mjs) · [Device driver](codemode_device.py)

This establishes working recovery for a strong alternative at an acknowledged pause. The test used one device pair, fixed scripts and a clean process shutdown. It does not estimate hosted reliability, performance, live agent behavior or recovery from a crash *during* a business write. The Handoff tests covering an interrupted SQLite write have a different fault boundary. [Handoff write-recovery results](../EFFECTS.md)

To repeat with an authorized Linux SSH alias, install the locked dependencies in a temporary project on the Mac. Node and Python versions are recorded in the evidence where available. The driver binds Wrangler and the tunnel to loopback and supplies a temporary token only to this experiment.

```sh
project=$(mktemp -d)
cp bench/cloudflare/package{,-lock}.json "$project/"
(cd -P "$project" && npm ci --no-audit --no-fund)
python3 bench/cloudflare/codemode_device.py YOUR_LINUX_SSH_ALIAS --project "$project" --output "$project/device.json"
```

## Think durable action approvals

On December 4, 2026, Cloudflare Think 0.24.0 returned the same receipt for two separate approvals with the same business key and identical input. The action body ran once. In a different case, the same keying strategy allowed an old decision to take the task's only selection slot after the question changed. Comparing the approved question against the current question inside the application's SQLite write transaction prevented the stale selection. Both results reproduced in a fresh install. [Preregistered cases](plan.md) · [First completed run](attempt-2.json) · [Clean-install repeat](repeat.json)

Each row below describes one registered assignment per completed run. The four deliberately different cases all produced the observations specified by the harness. The unconditional case intentionally leaves the user with the wrong selection.

| Sequence | Action-body entries | Selection observed in each completed run |
| --- | ---: | --- |
| Approve Q1 amber. Park the identical input again and approve its new execution ID. | 1 | One Q1 amber row. Both approvals returned the original receipt. |
| Park Q1 amber. Advance to Q2. Approve Q1, then Q2 teal. Use an insert-once sink. | 2 | Q1 amber claimed the slot after Q2 opened. The Q2 approval returned that first row. |
| Same sequence, with a current-question comparison in the write transaction | 2 | Q1 returned a stale result and created zero selection rows. Q2 teal created one row and returned its receipt. |
| Reject the parked Q1 action | 0 | Zero selection rows. The pending approval disappeared. |

Each scenario used a fresh, task-scoped Durable Object. A deterministic AI SDK v4 provider emitted the tool call from a user turn. The public Think `chat()`, `action({kind: "durable-pause"})`, `pendingApprovals()`, `approveExecution()` and `rejectExecution()` paths ran against workerd and SQLite. The driver checked the parked input and distinct approval IDs, then read the application table independently of the approval result. The two stale scenarios used the same prompt, values, action name, idempotency key rule, and insert-once sink. One Boolean selected the application-owned guard. A stale refusal entered the action body and wrote a diagnostic audit row. It produced zero business selections. The caller, model output, and approval gestures were scripted. This measures machine-local action semantics. Hosted operation, human interaction, throughput, and the crash window between an external effect and ledger settlement remain unmeasured. [Worker and application transaction](worker.mjs) · [Driver](run.py)

The published Think implementation claims each parked approval before dispatching its action. A settled business key lets a later invocation with identical input reuse the recorded result. In the stale cases, Q1's approval remained outstanding while the application advanced its separate question state. The Q1 decision had never executed and had a distinct key from Q2, so the ledger had no settled result for it. The application was the component tracking which question was current. Cloudflare also documents a retry lease for interrupted, explicitly keyed actions. That mechanism makes the behavior of the downstream effect relevant after a crash. [Cloudflare Think actions](https://developers.cloudflare.com/agents/harnesses/think/actions/) · [Cloudflare's versioned reference and retry semantics](https://github.com/cloudflare/agents/blob/64b47d39237206c79721a923c54c283cc502cc48/docs/think/actions.md) · [Upstream settled-replay regression](https://github.com/cloudflare/agents/blob/64b47d39237206c79721a923c54c283cc502cc48/packages/think/src/tests/actions-public.test.ts#L254-L269)

## Comparison with Handoff

The common outcome is whether an old choice can commit after an identical-looking question has been replaced. Handoff's earlier two-device test committed the stale choice in 4/4 assignments using ordinary task and context IDs. When callers required the original question ID, it committed 0/4 stale and 4/4 current selections. In the local Think trial, an application-owned guard achieved the same final selection behavior in its single assigned case per run. Handoff's receiver can enforce a negotiated condition before worker delivery. The Think example enforces it in the action body before the selection write. Handoff measured receiving-model invocations. This fixture counted action-body entries. The denominators, deployment and execution layers differ, so these results do not support a relative latency, reliability, or overall superiority claim. [Handoff experiment and official A2A SDK application control](../a2a/question-binding.md)

## Reproduce

Use Node 22.23.4, npm 12.2.1, Python 3.12 and an empty temporary project. Run from the repository root. The Worker binds to loopback, uses local Durable Object storage, and needs no Cloudflare account.

```sh
project=$(mktemp -d)
cp bench/cloudflare/{package.json,package-lock.json,wrangler.jsonc,worker.mjs,plan.md} "$project/"
(cd -P "$project" && npm ci --cache "$project/npm-cache" --no-audit --no-fund)
python3 bench/cloudflare/run.py --project "$project" --output "$project/result.json"
```

The latest npm dist-tag pointed to Think 0.24.0 at inspection. Both completed runs used that registry tarball with Agents 0.34.1, AI SDK 7.0.189, Wrangler 4.171.0, Miniflare 5.20261201.0-beta and workerd 1.20261201.1 on macOS arm64. The lockfile includes integrity hashes. The clean-install repeat also recorded the installed Think JavaScript hash. Git main was inspected separately for its corresponding public fixture and documentation. [Released npm package](https://www.npmjs.com/package/@cloudflare/think/v/0.24.0) · [Dependency lock](package-lock.json) · [Upstream public fixture](https://github.com/cloudflare/agents/blob/64b47d39237206c79721a923c54c283cc502cc48/packages/think/src/tests/agents/actions-public.ts)

Three runtime launches are retained. On launch one, Wrangler's bundler could not resolve `just-bash` imported by `agents/dist/skills/runner.js`. Agents 0.34.1 declares it as an optional peer. Wrangler's log identified the import at `node_modules/agents/dist/skills/runner.js:7:36` and reported `Could not resolve "just-bash"`. The missing dependency kept the Worker from becoming ready, so zero of four scenarios ran. The operator stopped that launch after reading the bundler error. Pinning `just-bash@3.6.2` allowed the second launch to complete all four. The third launch used a fresh directory, a fresh npm cache and `npm ci` with the portable lockfile. It completed the same four. The portable lockfile omits duplicate installation-path entries npm initially wrote through the macOS temporary directory symlink. No scenario, input, or assertion changed. [First setup attempt](attempt-1.json) · [First completed run](attempt-2.json) · [Clean-install repeat](repeat.json)
