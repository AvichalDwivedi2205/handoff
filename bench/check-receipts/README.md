# Claude Code lookup of completed Linux CI checks

Nine fresh native Claude Code turns read three synthetic CI results from a separate Linux machine. The generic Handoff send returned a fully correct five-field answer in **2/3** assignments, the one-field CI tool over Handoff in **3/3**, and the same CI tool over a direct API in **2/3**. All nine submitted the exact run reference and received one accepted application read. This workload did not reproduce the malformed submission problem previously observed with OpenCode and Qwen. [Frozen plan](plan.md) · [Per-field evidence, Linux operations and Claude usage](results.json) · [Earlier OpenCode results](../opencode/domain.md)

| Route | All five fields correct | PASS blocks | FAIL block | Correct status / exit code / revision / test name / receipt | Completed tools | Accepted reads / rejected reads | Additional card reads | Reported cost |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| A · Generic Handoff | 2/3 | 2/2 | 0/1 | 2 / 2 / 2 / 2 / 2 | 3 | 3 / 0 | 3 | $0.008898 |
| B · CI tool over Handoff | 3/3 | 2/2 | 1/1 | 3 / 3 / 3 / 3 / 3 | 3 | 3 / 0 | 6 | $0.008456 |
| C · Identical direct CI tool | 2/3 | 2/2 | 0/1 | 2 / 2 / 2 / 2 / 2 | 3 | 3 / 0 | 0 | $0.008256 |

The FAIL block was a genuine failed assertion. The candidate implementation converted two consecutive spaces to two hyphens. The named unit test expected one hyphen and exited 1. For B, Claude returned FAIL, exit code 1, the full source digest, the correct named test and the Linux-generated receipt in the requested JSON. For A and C, Claude completed the lookup in its original session, but the registered JSON grader recovered none of the expected fields from its final answer. The study discarded raw prose, so it cannot establish what verdict an informal reader would have taken from those two answers. The additional full success came from a difference after the application read. The experiment provides no evidence that Handoff improved data retrieval relative to direct MCP or that the one-field tool reduced submit errors here. [Failing source](fixtures/normalize_fail.py) · [Independent result verifier](verify.py)

A follow-up retained eight new answers from the same direct CI tool. All eight contained the five correct facts. Two plain answers added an explanation after valid JSON, which failed the whole-answer parser. [New paired study and complete synthetic answers](structured/README.md)

## Individual assignments

Claude Code 2.1.332 used claude-haiku-5-5 on the Mac. Linux ran Python tests and served stored facts, with no receiver model. Each row is one original session with one completed designated tool call, no unrelated calls, two CLI-reported turns and one application read. Token values are the CLI's reported ordinary input, cache-creation input, cache-read input, and output counts, respectively. Durations include starting Claude Code and returning the native final response. The nine CLI results reported $0.02560984 in total.

| Block and result | Route | Final JSON fully correct | Seconds | Input / cache create / cache read / output tokens | USD |
| --- | --- | --- | ---: | --- | ---: |
| 1 · normalization PASS | A | Yes | 6.970 | 4 / 13,673 / 13,081 / 454 | 0.003230 |
| 1 · normalization PASS | B | Yes | 4.972 | 4 / 12,860 / 12,464 / 263 | 0.002964 |
| 1 · normalization PASS | C | Yes | 4.747 | 4 / 11,745 / 13,558 / 241 | 0.002741 |
| 2 · normalization FAIL | B | Yes | 5.752 | 4 / 11,728 / 13,558 / 274 | 0.002754 |
| 2 · normalization FAIL | C | No | 4.931 | 4 / 11,777 / 13,558 / 295 | 0.002775 |
| 2 · normalization FAIL | A | No | 5.478 | 4 / 11,855 / 14,790 / 373 | 0.002842 |
| 3 · checksum PASS | C | Yes | 4.544 | 4 / 11,742 / 13,557 / 240 | 0.002740 |
| 3 · checksum PASS | A | Yes | 4.879 | 4 / 11,849 / 14,789 / 346 | 0.002826 |
| 3 · checksum PASS | B | Yes | 4.973 | 4 / 11,743 / 13,559 / 233 | 0.002737 |

## What was held constant

A ran the published single-file Handoff connector with the owner's ci-check skill. B and C presented identical MCP tool manifests and returned the same application result structure. B passed run_reference unchanged to the pinned connector as text and supplied a fresh message ID. C queried the receiver's authenticated direct API over the SSH forward used by A and B. The authenticated receiver restricted each grant to one route and one opaque run reference. Each assignment had its own Linux-generated receipt. Setup ran the test modules once on each machine, verified the two typed manifests, and calibrated correct and wrong lookups on separate records for all nine combinations. The first calibration attempt exposed a text-encoded MCP result and stopped before any native assignment. Calibration and the B adapter then accepted both MCP result encodings. C continued reading JSON from its direct API. [Pinned connector](https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0c8425436611d191869ce25d1d2b37eeed1a4b8d/adapters/remote_mcp.py) · [Typed connector](typed.py) · [Receiver](receiver.py) · [Pre-sampling correction](setup.json)

Three blocks, one negative result, one requester model, and a small fixed schema are narrow evidence. The B vs A treatment changes the tool name, description, schema and who supplies the message ID. B vs C changes the transport under the same tool. The native CLI restricts allowed tool execution and records native tool-use blocks. This trial did not inspect a hosted model provider's input payload. Terminal field hashes support checking the scored JSON without publishing native transcripts or access credentials. They do not allow reinterpretation of prose that failed parsing. No write or replay behavior was tested.

## Reproduce

The offline check needs only Python 3 and the published synthetic fixture files. It runs the three unit tests, checks their exit codes, test names and source digests, and independently regrades each stored answer-field commitment. It cannot independently authenticate the historical hardware or model calls.

```sh
python3 bench/check-receipts/verify.py
```

For a fresh native replication, use an already authorized Claude Code 2.1.332 on macOS, uv, and an existing SSH alias to a Linux machine with Python 3. The driver binds the receiver to loopback, runs generated queries in empty Mac projects, uses synthetic data and temporary credentials, and tears down the Linux receiver and SSH forward. It refuses to overwrite an existing result file.

```sh
uv run --python 3.12 --script bench/check-receipts/run.py --gpu gpu-server --out /tmp/ci-check-replication.json
python3 bench/check-receipts/verify.py /tmp/ci-check-replication.json
```
