# A fresh diagnostic did not reproduce the missing Claude receipt

Claude Code returned the exact receiver-generated ticket in **4/4 fresh sessions** using the selected record-lookup skill. All eight native sends used distinct message IDs in the study's gateway scope. Each follow-up named the task and context opened in that session. The Linux ledger confirmed one real Qwen invocation and one correct committed choice per assignment. **The cause of the earlier missed receipt remains unknown.** The earlier 3/4 result stands separately. [Preregistered diagnostic](native_skill_diagnostic_plan.md) · [All redacted boundary outcomes](native_skill_diagnostic_results.json) · [Original comparison](native_skill.md)

| Fresh session | Final choice | Native time | Executing sends | Matching Linux selections |
| --- | --- | ---: | ---: | ---: |
| 1 | Amber | 7.353 s | 2 | 1 |
| 2 | Teal | 7.334 s | 2 | 1 |
| 3 | Amber | 7.589 s | 2 | 1 |
| 4 | Teal | 7.151 s | 2 | 1 |

The original ordinary-language prompt, local CLI permissions, 120-second deadline, gateway binary, strict remote parser, published skill and selected portable connector were unchanged. Each of the four assignments opened one root, made seven business operations at the Mac gateway and displayed its destination-only value in its original native response. All eight native MCP calls returned success. There were no rescue messages or retries by the controller. [Driver and independent ledger oracle](native_skill_diagnostic.py)

Before sampling, a deterministic request opened a record and a second request selected amber on that root. The observer distinguished their new and matching parent routes. An exact replay reused the existing root. Reusing the same ID for a different record reference produced HTTP 200 carrying JSON-RPC error −32602, classified as a message-ID/content conflict. The separate MCP classifier recorded an unclassified tool error for that operation. The two control requests, replay and conflict together produced one committed selection. This checks that the observer can detect that failure mode; it provides no missing wire evidence for the historical assignment. [Redacting observer](native_skill_observer.py)

The retained artifact records fixed categories, state names, numerical response codes, ID-equality relationships and independent query verdicts. It omits message bodies, private receipts, raw request/session identifiers, auth tokens and free-form error strings. Run the driver with the gateway from the original native skill experiment and an authorized paired Linux worker. It resolves the original connector from its immutable Git revision and refuses an unexpected gateway or worker binary. The localhost relay can log a reset when a native client closes an idle connection. All registered controls, native calls and destination audits completed.

```sh
uv run --script bench/a2a/native_skill_diagnostic.py "$host" \
  --binary /path/to/original/skills-enabled/mac/handoff \
  --output /tmp/native-skill-diagnostic.json
```
