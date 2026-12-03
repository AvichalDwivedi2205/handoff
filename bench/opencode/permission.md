# Synchronous lookup with a project-local OpenCode tool grant

The registered experiment used the npm OpenCode 1.19.6 release. Both arms used the same unmodified published connector, application skill and user prompt template, in new projects and sessions. Each arm permitted the lookup operation. The two-tool configuration exposed status as well, while the one-tool configuration added a final deny rule for records_a2a_status. OpenCode 1.19.6 gives the last matching rule precedence. This setting is specific to applications that can return the final answer in the original send. [Registered design](permission-plan.md) · [OpenCode 1.19.6 permissions](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/web/src/content/docs/permissions.mdx#granular-rules-object-syntax) · [Raw observations](permission-results.json)

The fresh fixture required an authenticated JSON-RPC SendMessage, an exact single text part containing the current record key, a nonempty messageId, and absent taskId and contextId. Including either route field was rejected for this particular new lookup. A caller-supplied context ID can be legitimate in other A2A applications. The fixture returned a specific unknown-task error on GetTask, invalid parameters on a rejected SendMessage, and method-not-found on any other operation. The original standalone OpenCode assignment used different error behavior and did not apply these additional route checks. Its outcome is reported separately. [Original observations](README.md)

## Observed outcomes

Neither condition completed a lookup (two tools 0/2, ask only 0/2). All 13 inference requests included the current owner prompt. All four two-tool inference requests advertised ask and status, and all nine one-tool requests advertised only ask. The ask input-schema and description hashes were identical across those requests, and its description always included the published skill. Each OpenCode host received both tools during MCP discovery. One original owner turn was submitted per assignment. Model-chosen subsequent calls within that turn count in the table.

| Block and order | Host grant | Native tool attempts | RPCs | Observed failure | Seconds |
| --- | --- | ---: | ---: | --- | ---: |
| 1, first | Ask + status | 1 | 1 | Used the record key as GetTask's task ID and received unknown_task. | 31.683 |
| 1, second | Ask only | 1 | 1 | Sent a nonempty message ID but included extra text around the record key. | 3.352 |
| 2, first | Ask only | 6 | 3 | Omitted required text twice and message ID once. Three remaining sends used wrong text or included extra text. | 38.254 |
| 2, second | Ask + status | 1 | 1 | Included extra text around the record key. | 35.738 |

The status restriction eliminated one available operation without producing a correctly formed submission. In the third assignment the host and MCP observer both recorded six tool attempts, and the A2A fixture saw three. Those three reached the application with a message ID set to the record key and with invalid text. No fresh RPC supplied a nonempty context ID, so the fixture's fresh-context rule did not cause these observed rejections. All four rows remained in the evaluation. This four-turn comparison supports investigating how callers fill the existing send schema on this workload. It supplies no reliability estimate for other models or evidence for hiding status in an asynchronous workflow. [Per-attempt provider, MCP and A2A observations](permission-results.json)

## Reproduction

The driver runs a synthetic provider-stream and A2A fixture calibration before executing four native turns. The local observer forwards the original provider request and completion stream. Retained evidence contains classifications of tool names, fields and errors, hashed tool descriptions and schemas, elapsed time, and a boolean for whether the new ticket reached the owner. The host receives private identifiers during the assignment. Its project, model response stream, MCP transcript and credentials are excluded from the retained results. Use the same Apple Silicon, OpenSSH, private Ollama model and uv prerequisites as the first probe.

```sh
python3 bench/opencode/permission.py --gpu gpu-server --out /tmp/opencode-permission-first.json
```
