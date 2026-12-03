# Selected upstream A2A tests on Handoff’s text gateway

The updated Rust gateway passed **35 of 35 preregistered JSON-RPC cases** from the A2A project's ACTS runner, up from **33 of 35**. Both versions passed all 25 selected MUST cases. The candidate passed all ten selected SHOULD cases after addressing the two baseline diagnostics. Neither run had skipped tests or runner errors. [Preregistered selection](official_kit_plan.md) · [Baseline results](official_kit_results.json) · [Candidate results](official_kit_candidate.json)

| Selected group | Baseline | Candidate | Coverage |
| --- | ---: | ---: | --- |
| Discovery | 8/9 | 9/9 | Public card, interfaces, protocol version, skills, media modes, card fields and cache headers |
| Core operations | 6/6 | 6/6 | Completed submission, terminal follow-up refusal, unsupported media, GetTask, zero history, terminal cancel error |
| Multiple turns | 4/4 | 4/4 | Two successive questions, inferred context and mismatched context |
| Streaming | 9/9 | 9/9 | Artifact and terminal event, existing-task snapshot, multiple subscribers, independent disconnect, reconnection, terminal subscribe error |
| Polling | 1/1 | 1/1 | Immediate submit, polling and eventual completion |
| Error handling | 5/6 | 6/6 | Missing and terminal tasks, human-readable messages and structured details |

The two changed results have distinct causes. The card’s HTTP response omitted the recommended cache headers. ACTS stopped at its first missing header, `Cache-Control` with a `max-age` directive. Inspection of the baseline handler also showed no `ETag`. A nonexistent task correctly produced the standard error code and a message, but the response provided no typed detail object. The runner therefore reported an empty error-details array. The candidate serves a content-derived ETag and a five-minute max-age on the public card, and includes typed ErrorInfo on task-not-found responses. ACTS then accepted both cases. Upstream grades them SHOULD. [ACTS assertions](official_kit_results.json) · [A2A card caching](https://a2a-protocol.org/v1.0.1/specification/#861-server-requirements) · [A2A JSON-RPC error details](https://a2a-protocol.org/v1.0.1/specification/#95-error-handling)

## What the evidence covers

Upstream ACTS ran as an independent caller against the actual loopback Rust gateway. A separate temporary receiver profile consumed tasks through Handoff’s scoped worker and returned its answers through the ordinary peer transport. The deterministic fixture implemented the four application behaviors the upstream cases require. The worker handled 25 turns in each run on the same macOS host. The two binary hashes differ, while the runner, locked dependencies, selection and fixture hashes match. The upstream dispatcher generated its own messages, decoded its own responses and evaluated its own unchanged test definitions. The harness replaced its short hard-coded fixture bearer with an ephemeral gateway credential in the runner process. [Experiment driver](official_kit.py) · [Upstream external-endpoint runner](https://github.com/a2aproject/a2a-itk/blob/604239c697f03f9b1c012c918caf3bb543c8e4ed/acts_runner.py)

The pinned runner comes from the A2A project's Integration Testing Kit. Its checked-in corpus mirrors 113 tests from upstream A2A proposal commit `a8c9937`. Its own provenance identifies the proposal branch; the corpus and adjustment proposals were open at evaluation. The published protocol reference is v1.0.1. We selected 35 cases before testing, leaving 78 outside this measurement. The upstream program exited successfully because its exit rule considers graded MUST failures. The two SHOULD failures are present in the baseline data. These results document the named JSON-RPC cases on a local pair. They do not certify the full protocol, other bindings, public-network performance, or compatibility with every harness. [Corpus provenance](https://github.com/a2aproject/a2a-itk/blob/604239c697f03f9b1c012c918caf3bb543c8e4ed/scenarios/acts/PROVENANCE.md) · [Corpus proposal](https://github.com/a2aproject/A2A/pull/1882) · [Adjustment proposal](https://github.com/a2aproject/A2A/pull/2227) · [Upstream grading rule](https://github.com/a2aproject/a2a-itk/blob/604239c697f03f9b1c012c918caf3bb543c8e4ed/test_suite/acts/report.py) · [Published protocol release](https://github.com/a2aproject/A2A/releases/tag/v1.0.1)

The concurrent-stream cases are behavioral tests with a delayed application response. The card-schema case checks selected fields. Its passing result alone cannot establish validation against every field of a JSON schema. The ACTS SDK traversal suite, which sends nested instructions through a cluster of specially implemented agents, exercises a different interface. This experiment ran the external-endpoint ACTS caller. [Discovery cases](https://github.com/a2aproject/a2a-itk/blob/604239c697f03f9b1c012c918caf3bb543c8e4ed/scenarios/acts/discovery.acts.yaml) · [Kit overview](https://github.com/a2aproject/a2a-itk/blob/604239c697f03f9b1c012c918caf3bb543c8e4ed/README.md)

## Reproduce

Use a local Handoff executable, Python and uv. Start with a new upstream checkout and a new output path. The driver checks the kit revision and tracked-file cleanliness, loads its frozen dependency lock, binds both services to loopback, and tears down the temporary Handoff profiles and services.

```sh
kit_dir=$(mktemp -d)
git clone https://github.com/a2aproject/a2a-itk "$kit_dir"
git -C "$kit_dir" checkout --detach 604239c697f03f9b1c012c918caf3bb543c8e4ed
python3 bench/a2a/official_kit.py --kit "$kit_dir" --binary target/release/handoff \
  --output /tmp/handoff-acts-repeat.json
```
