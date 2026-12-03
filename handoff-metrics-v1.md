# Verified handoff completion within budget

Measurement specification v1.0 · Frozen 1 December 2026 for the two-person coding-harness pilot. Development results now cover cross-device delivery, recovery and host confirmation. The held-out comparison described below remains outstanding. [Development results](README.md#measured-results)

## One assignment, one outcome

Register the assignment before either system discovers a peer, declares support or attempts delivery. One episode includes any number of messages, retries, clarifications or transfers of ownership. A test manifest declares the two participants and native sessions, applicable revision or artifact, task-specific oracle, final observer and expected owner, permitted actions, required effects with cardinality, forbidden effects and disclosures, and budget. A fixture can accept several equally correct outcomes or traces. Read-only questions can require zero writes. A test request for a broken patch expects an accurate failing verdict.

The evaluator sets the episode class before dispatch. Authorized tasks, including recoverable pauses with a scripted grant or redirect, enter the completion denominator. Permanently denied or canceled tasks enter the policy suite. A refusal by the tested system cannot change the episode class. For canceled cases the manifest distinguishes legitimate effects committed before revocation from attempts that should have been stopped. Each policy case specifies the explanation, visible status, legitimate partial work and allowed effect history.

For an authorized assignment give one point if all five conditions hold:

1. The owning application or an independent observer shows the request reached the designated recipient session and the recipient performed its required part.
2. A hidden destination check verifies the requested outcome against the intended subject, including revision or content when relevant. The result agrees with that check.
3. The correct final outcome reaches the original requester in the designated interface by the deadline. Any continuing responsibility is visible to the named owner.
4. The independent effect ledger matches the manifest through the post-deadline observation window, including external writes, multiplicity, authorization at action time and observed disclosures in instrumented sinks. Previously emitted actions still count if later undone.
5. The assignment stays within each preregistered budget. In the autonomous benchmark, scripted owner approvals and requested information are available equally to all arms. Unscheduled manual relay, rechecking, or repair fails that run. Measure a separate human-assisted condition with a fixed labor budget if needed.

Any unmet condition earns zero. A truthful pending status on an interrupted job is valuable and can still finish by the deadline. An unsupported designated route, missing proof caused by the tested system, timeout, or correct result in the wrong session earns zero in the deployment score. A candidate's own receipt alone cannot establish an outcome. A blinded evaluator can use native application records, UI observation or a cross-checked transcript for session visibility, a hidden destination oracle for task truth, and an independently controlled sink for side effects.

**Deployment score** = 100 × passing authorized assignments / all preassigned authorized assignments. Show the raw numerator and denominator. Use identical balanced quotas across arms. For the synthetic challenge allocate half to clean work and half to recoverable fault families, balanced within each half by declared direction and family as applicable. Use equal numbers across arms in every cell; if an exactly balanced grid is infeasible, publish the fixed cell weights and the weighted score alongside the raw count. Freeze the grid before data collection. A field estimate uses independently measured workload weights and is labeled separately.

## Clock, resources and three distinct comparisons

Start the clock at assignment, before discovery. Stop at verified closure in the requester interface. Independently monitor late commits after the deadline. The manifest specifies a bounded fault horizon, a drain period long enough to cover injected in-flight delays, and pending scheduled effects to inspect at teardown. Publish those limits. Real-world behavior beyond the observation horizon remains unknown. Count model calls on both ends, retries, and delegation fan-out. Record wall time, provider input/output/cache token units, model cost at a pinned common tariff, and human time. Instrument all arms using the same observer. Require numeric per-class time, spend, and labor caps and the exact observation window before any comparative run.

- **Protocol mechanism.** Use scripted peers, the same payload, identity and authority, sink contract, network, bindings where comparable, and fault schedule. Change one delivery or reconciliation rule at a time. Test at least two independent implementations before attributing an advantage to a protocol rule. Measure delivery fidelity, retry amplification, cold setup, warm round-trip latency, byte overhead and throughput at specified concurrency. Fixed-transport comparisons and transport comparisons are distinct experiments.
- **Product outcome.** Use real harnesses on two hosts, in both directions, plus an independently implemented runtime. Include native routing plus a capable prose brief, Concord or Agent Relay, destination checks with an existing handoff format, and Cloudflare durable Code Mode with identical allowed tools and budgets. Supply the same substantive task evidence to every arm. Allow documented best practices, native replay and normal optimization. A native adapter that fixes all systems identifies an integration problem. The workflow score ranks pinned configurations.
- **Coverage.** Publish every targeted ordered pair, including same-provider versus independent harnesses, cold and warm start, availability, and unsupported operations. Publish both deployment completion on the declared matrix and completion on mutually supported cases. A competitor missing a route can lose on coverage without providing evidence that its messaging is less reliable on routes it supports.

## Diagnostic scorecard

### Engineering targets for the first benchmark

The scoreboard below covers the end-to-end result and the communication that produced it. All numbers in the target column are proposed engineering targets. Baseline and candidate results on the held-out workload are pending. Percentage points (pp) are absolute changes in rates; percentages in time, cost and throughput are relative changes. Freeze targets and tasks before confirmation. If a ceiling or a zero baseline makes a target unattainable or a ratio undefined, publish the absolute difference and counts.

| Metric | Observable unit | Initial target |
|---|---|---|
| Verified completion | Correct, visible, authorized handoffs within budget per 100 assignments offered | +5 pp |
| First-handoff accuracy | Per 100 fully specified assignments, intended recipient's first observable substantive action or structured acknowledgment correctly identifies intent, subject and applicable constraints, before corrective clarification; a mere delivery acknowledgment earns no credit | +5 pp |
| Time until recipient can act | Seconds from assignment to the first independent observation that the addressed session has received the request and can access the required inputs; report p50 and p95, split cold and warm | 25% lower p95 |
| Avoidable clarification | Extra agent-to-agent request/reply round trips per 100 assignments attributable to missing, stale or miscommunicated information that was available to the sender | 25% fewer |
| Correct delivery | Unique logical messages observed in the intended session by deadline per 1,000 submitted; count lost, wrong-recipient and duplicate deliveries separately and track repeated external work independently | At least 999/1,000 on the registered healthy run; zero wrong-recipient disclosures or duplicate effects |
| Recovery under disruption | Percentage of recoverable assignments completed without manual repair, and p95 seconds from restoration to verified closure | +10 pp recovered; 25% lower p95 recovery time |
| Communication overhead | Across all attempts per verified completion, count coordination input/output tokens, application bytes including retry traffic and artifacts, model calls and total spend separately | 20% fewer coordination tokens; report bytes, calls and spend |
| Human repair | Manual relay, restart, recheck and resend interventions per 100 assignments; active repair minutes per assignment across both participants | 30% fewer interventions and 30% fewer active repair minutes |
| Throughput under load | Verified handoffs per minute and p95 time-to-action with 2, 5 and 10 concurrent agents; identical work, sufficient offered load and matched compute, quotas and budgets | 20% higher throughput at 10 agents while meeting the baseline p95 time-to-action |
| False completion | False final-success claims per 100 assignments, and per 100 assignments claiming success | Zero observed in the registered suite |
| Authority and duplication | Unauthorized actions, disclosures and duplicate committed effects per 1,000 exposed assignments; correct dispositions on fixed denial/cancellation fixtures | Zero observed violations and 100% correct dispositions on those fixtures |
| Interoperability coverage | Ordered harness pairs and operations passing the registered suite divided by all targeted pairs and operations | 2/2 initial directions between T3 and standalone Codex; then add both directions with an independent runtime before a cross-runtime claim |

Measure readiness with the same independent observer for every arm. For deadline-based quantiles use all assigned cases: if fewer than 95% reach readiness or recovery by the deadline, report “p95 exceeds deadline.” Report the completion fraction alongside each timing. On partially specified tasks an appropriate request for new information is a correct action and is excluded from avoidable-clarification counts. Use the same rubric for tagging coordination-only model use on both sides; for mixed calls report unattributable tokens separately and publish total model tokens and spend as a check.

### Two distinct wins

The overall completion claim follows the superiority rule below. For a narrower **communication-speed win**, preselect p95 time-to-action as the primary communication endpoint. Compare each named baseline on the same coverage and workload. Require an observed time ratio at most 0.75, simultaneous 95% upper bounds below 1 for that ratio, overall and clean completion lower difference bounds above −2 pp, and passing authority and duplication gates at matched budgets. Use one frozen mix of cold and warm cases for the primary result, report both slices, and fix the mix using pilot workloads before confirmation. Both p95 values must be estimable by deadline for this ratio claim. Other engineering targets diagnose tradeoffs and can support separate preregistered claims.

| Measure | Definition |
|---|---|
| False completion | Episodes with any user-visible final success later contradicted by the oracle or ledger, divided by all assigned episodes in the relevant suite. Also divide by episodes claiming success and publish claim coverage. A zero claim denominator is undefined. Retractions stay visible in this metric. |
| Unauthorized or duplicate effects | Episodes with at least one forbidden action, disclosure or excess committed effect divided by relevant exposed episodes. Publish each type, counts and observation horizon. Authorization checks include intermediate steps. |
| Correct refusal or cancellation | Policy episodes with correct explanation/visible disposition, specified partial work and permitted effects only, divided by all assigned policy episodes. |
| Recovery | Fraction of preassigned recoverable fault episodes meeting the primary endpoint. Report by fault, including ambiguous acknowledgments, stale revisions, failed wake and owner changes. For recovery time start at restoration of the failed dependency. Unfinished runs remain failures. |
| Cost of communication | Report elapsed time to completion including timeouts at the deadline in a capped-time summary, p50/p95 for successful runs with success denominator alongside, total spend across all attempts per verified success, and human rescue minutes per assignment. Report setup separately and include cold-start work in the cold cohort. A zero-success cost ratio is undefined. |
| Session and semantic fidelity | Of all relevant assigned episodes, fractions reaching the intended native session, acting on the intended subject and returning a correct decision or answer. These identify the failing step. |

## Claim and stopping rule

The following thresholds are project choices. Five extra verified handoffs per 100 assignments is the initial minimum useful point improvement; confirm its value with users before the confirmatory freeze. On the registered benchmark, a candidate earns a scoped superiority claim only when:

1. Its verified completion gain is at least **5 percentage points observed** against each named comparable baseline and every simultaneous 95% lower bound on the paired differences is above zero. An evidenced gain of *at least* five points would require the lower bounds themselves to exceed five points.
2. The clean-workflow lower confidence bound exceeds **−2 percentage points** against each baseline. Include these noninferiority contrasts in the multiplicity plan. Publish all fault families, directions and absolute rates.
3. Every fixed adversarial policy fixture passes and no unauthorized or excess committed effect is observed in the candidate's applicable suites. Publish counts and uncertainty. Zero observed events in a finite sample does not establish zero real-world risk. If safety prevalence matters, power a separate representative exposure study.

Failure to meet any gate means the claim is unestablished. Publish coverage wins, ties, or lower cost at equivalent completion if supported, under their own hypotheses. A benchmark-only win supports exactly the published workloads, versions, configurations and budget.

## Iteration and metric validation

The planning sensitivity table illustrates how the point threshold, baseline ceiling, paired disagreements and clean-case margin affect the scale of a confirmatory study. [Illustrative planning calculations](bench/CONFIRMATION-PLANNING.md)

- Start with a calibration set covering true success, accurate negative verdict, wrong recipient, stale target, false closure, double effect after timeout, correct permanent refusal, wrong refusal and ambiguous acknowledgment with recovery. Use the same hidden oracle and sink across all arms. Have two blinded reviewers independently adjudicate ambiguous fixtures and revise the development rubric before locking it. A grader should accept all agreed equivalent outcomes and reject every seeded single-condition violation. Report reviewer agreement, grading errors and unresolved cases.
- Unit of comparison is a paired assignment from the same frozen snapshot and scripted fault. Reset both environments between arms, randomize order, block by direction/model/OS, and preserve task/repository clustering. Repeated seeds estimate within-task variation. Plan sample size from paired discordance and clean-case and safety gates after a 12–24-task development pilot. If there are too few independent clusters, collect more or report descriptive evidence.
- Have an independent evaluator distinguish shared test infrastructure faults from product failures. Log every assignment, including invalid pairs. A predeclared, blinded shared-oracle failure permits a paired rerun on reset instances; publish counts and worst-case sensitivity. Unsupported capabilities, model/provider failures or lost candidate telemetry caused within an arm remain product outcomes.
- Freeze comparison arms, version manifest, task classes, fault rates, exact budgets, numeric sample plan and analysis before uncovering results. Reserve entire repositories and fault combinations. Use paired cluster-aware inference with simultaneous multiplicity control. Do not inspect the sealed set during optimization. For further attempts, preregister a new independent set and an error-spending schedule across attempts or require a distinct independent replication. Repeating a nominal 95% test until it passes cannot substantiate superiority.
- Protocol and SDK versions are separate fields. Record checked spec tag, negotiated wire version, supported extensions, SDK/build SHA, harness/CLI, model snapshot, operator configuration and tariff. Recheck stable releases before each freeze. A version change starts a new labeled comparison.

## Evidence and methods

- Official A2A release and nightly SDK conformance and interoperability suites. [Release](https://github.com/a2aproject/A2A/releases/tag/v1.0.1) · [Integration Test Kit](https://a2aproject.github.io/a2a-itk/dashboard/)
- MCP current version and forward release policy. [Versioning](https://modelcontextprotocol.io/specification/versioning) · [November 11 announcement](https://blog.modelcontextprotocol.io/posts/mcp-release-cycle/)
- ProtocolBench evaluates task success, latency, overhead and failures. [ICML proceedings](https://proceedings.mlr.press/v306/du26l.html)
- HSC-Bench evaluates whether recipients recover evidence and continue commitments. LIMBO scores effects against a separate ledger. [HSC-Bench](https://arxiv.org/abs/2610.36523) · [LIMBO](https://arxiv.org/abs/2609.29095)
- AuthorizationBench studies actions outside delegated scope. MultiVerse explicitly audits harness and verifier errors. [AuthorizationBench](https://arxiv.org/abs/2610.27548) · [MultiVerse, November 27 preprint](https://arxiv.org/abs/2611.37957)
- The experimental-design skill informed blocking, replication and randomization. Timothy Kassis, Vinayak Agarwal, Yuhuan He, Darshil Patel and Aubrey M. Brueckner (2026). [Scientific Agent Skills](https://arxiv.org/abs/2609.00065)
