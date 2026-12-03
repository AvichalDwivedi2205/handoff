# One-field record lookup in a native OpenCode session

The application-specific tool returned the private ticket in **1 of 2** assignments. The standard ask-only tool returned it in **0 of 2**. One of the two paired blocks favored the application tool and the other ended with neither arm completing. The successful call passed the exact application key through the published Handoff adapter and received one accepted A2A response. On its other assignment the same model received the same one-field schema and issued no tool call. [Frozen design](domain-plan.md) · [Per-assignment observations](domain-results.json)

| Block and position | Tool visible to the model | Model requests | Native tool calls | Accepted / total A2A calls | Ticket reached requester | Host input / output tokens | Turn time |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: |
| 1, first | Standard ask | 1 | 0 | 0/0 | No | 2,257 / 107 | 2.996 s |
| 1, second | Record lookup | 2 | 1 | 1/1 | Yes | 4,389 / 144 | 3.854 s |
| 2, first | Record lookup | 1 | 0 | 0/0 | No | 2,104 / 166 | 4.065 s |
| 2, second | Standard ask | 3 | 2 | 0/1 | No | 7,085 / 109 | 3.866 s |

The last standard assignment put the record key in message_id and omitted the required text on its first attempt. The public bridge returned a validation error before an external operation. On its second attempt it again supplied the record key as the message ID and submitted different text. The receiver returned invalid parameters. In the successful lookup assignment the host called lookup_record with exactly one field containing the bare key. The shim forwarded the string unchanged, generated one UUID, left task and context IDs unset and returned the bridge's result to the host. No unrelated tool appeared on any of the seven provider requests. Token counts sum OpenCode's assistant-message input and output accounting within each turn. Elapsed times include the native requester turn, on this machine pair and model. [Raw provider schemas, calls, and errors](domain-results.json)

## What the comparison exercised

Both arms ran the npm OpenCode 1.19.6 release on an Apple Silicon Mac, using the same Ollama Qwen2.5 14B Instruct service through an authorized SSH tunnel. Each trial had a fresh synthetic read-only record fixture, credential, ticket, project and session. Arm A exposed only the public adapter's normal ask operation to the model. Arm B advertised the records application by name, retained the bare-reference requirement, required one record_reference string, and supplied a message ID inside the benchmark shim. Every application request still passed through the same pinned public adapter. A stdio calibration before sampling established that a valid string reached the fixture unchanged, prose remained unchanged and was rejected by the fixture, and an invalid field structure triggered no A2A request. [Pinned adapter](https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0c8425436611d191869ce25d1d2b37eeed1a4b8d/adapters/remote_mcp.py) · [Benchmark shim and driver](domain.py)

This tests the combination of tool name, description, argument schema and automatically generated message ID. It does not isolate the contribution of any individual change. One win and one tie on a single workload warrant replication before adopting a product feature. Generating a new ID for each call was evaluated only for a synchronous read. Retrying a write with a new ID could repeat the effect.

## Reproduction

From this checkout, with Python 3.12, uv and the existing SSH-accessible Ollama host, run the driver once with a fresh output path. It verifies the release archive and adapter digest, runs the calibration, performs the four registered native turns and removes the temporary host and SSH state. [Original host prerequisites](README.md)

```sh
python3 bench/opencode/domain.py --gpu gpu-server --out /tmp/opencode-domain-first.json
```
