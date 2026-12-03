# What failed after Claude retrieved the right CI result?

All eight Claude Code sessions on the Mac retrieved the requested Linux CI result in one application call. With the same model, prompt and direct MCP tool, the final answer met the registered machine-readable contract in **2/4 plain sessions** and **4/4 sessions with Claude's native JSON schema**. The five requested facts were correct and recoverable in **4/4 sessions in each arm**. [Frozen experiment](plan.md) · [All eight final answers, oracles and receiver logs](results.json)

| Outcome | Plain final answer | Host-native schema |
|---|---:|---:|
| Exactly one correct Linux read delivered | 4/4 | 4/4 |
| Returned five exact fields in the registered machine format | 2/4 | 4/4 |
| Returned the five correct facts under the semantic rubric | 4/4 | 4/4 |
| Whole final text parseable as requested JSON, allowing one enclosing fence | 2/4 | 4/4 |
| Completed application tool calls | 4 | 4 |
| Additional host formatting tool calls | 0 | 4 |
| CLI-reported turns | 8 | 13 |
| Median time from CLI launch to final result | 4.869 s | 6.209 s |
| Total CLI-reported cost for four assignments | $0.01118406 | $0.01198158 |

**Both machine failures came from the same failing unit test.** Each plain answer included a complete, correct JSON code block followed by a sentence explaining the failure. The receipt, full source digest, test name, verdict and exit code were correct in that block. The extra sentence broke the whole-answer JSON contract. A separate exploratory check, added after seeing the answers, retrieved all five exact fields from a single fenced block in 4/4 plain sessions. It does not inspect prose outside the block. These new answers clarify how a strict parser can fail after a successful lookup. The two older unretained answers cannot be regraded. [Verifier with both frozen scores and the exploratory extraction](verify.py) · [Previous nine sessions](../README.md)

| Pair and Linux outcome | Arm and order | Machine / semantic | Seconds | CLI turns |
|---|---|---|---:|---:|
| 1 · normalization PASS | Plain first | Pass / pass | 5.317 | 2 |
| 1 · normalization PASS | Schema second | Pass / pass | 6.050 | 3 |
| 2 · normalization FAIL | Schema first | Pass / pass | 6.368 | 3 |
| 2 · normalization FAIL | Plain second | Fail / pass | 4.672 | 2 |
| 3 · normalization FAIL | Plain first | Fail / pass | 5.020 | 2 |
| 3 · normalization FAIL | Schema second | Pass / pass | 6.647 | 4 |
| 4 · checksum PASS | Schema first | Pass / pass | 5.889 | 3 |
| 4 · checksum PASS | Plain second | Pass / pass | 4.718 | 2 |

The four pairs used Claude Code 2.1.332 and claude-haiku-5-5 on one physical Mac–Linux pair. Each new session received its own Linux-generated reference, receipt and scoped credential. Linux ran the public Python tests before serving their results. A separate grant calibrated the direct MCP read before the first assignment. The schema arm added the native StructuredOutput operation and the frozen five-field schema. All four schema sessions supplied the correct values in both the structured result and text output. The order was balanced within passing and failing fixtures. The configured per-session limits were 120 seconds and $0.50. The eight sessions cost $0.02316564 in total. The separate marker calibration cost $0.00263860. [Fixture sources](../fixtures) · [Schema](schema.json) · [Marker calibration](calibration.json)

For an application that needs a machine-consumable CI receipt, the original authenticated lookup already returned the verified object in all eight sessions. An integrating application can preserve that object separately from the assistant's explanation. A host that needs its final agent answer to follow a schema can expose its structured result to the caller. Here the native option added one formatting call per session and took longer in all four matched pairs. Three distinct unit tests, one model, and one device pair limit the result to this workload. Both arms used the direct tool. This experiment provides no comparison of transport speed or protocol reliability.

## Reproduce

Re-run the synthetic unit tests locally and score the stored final answers with Python 3. The verifier recomputes each source digest, the expected verdict, and the two registered outcomes. It cannot independently attest to historical hardware or model calls.

```sh
python3 bench/check-receipts/structured/verify.py
```

For a new replication, use the specified version of Claude Code with a configured model account, uv with Python 3.12, and an authorized SSH alias for a Linux machine with Python 3. The driver uses the same application tool, receiver, prompt and fixtures as the earlier experiment. It uses a fresh output path, records each assignment before dispatch and closes each temporary loopback service and SSH forward after the pair.

```sh
uv run --python 3.12 --script bench/check-receipts/structured/trial.py \
  --gpu YOUR_SSH_ALIAS --out /tmp/ci-structured-replication.json
python3 bench/check-receipts/structured/verify.py /tmp/ci-structured-replication.json
```
