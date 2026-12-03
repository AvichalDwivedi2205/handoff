# OpenCode host discovery and application lookup

On 4 December 2026, two clean OpenCode 1.19.6 projects connected to the published Handoff portable MCP adapter. The tested CLI was the npm opencode-ai 1.x distribution. The upstream repository lists a separate 2.4.4 release dated 3 December. Both hosts reported the records connector as connected. Only the correctly configured host received the record-format guide in its actual MCP tool list. The independent adapter check diagnosed the typo before submission. [OpenCode 1.19.6](https://github.com/anomalyco/opencode/releases/tag/v1.19.6) · [OpenCode 2.4.4](https://github.com/anomalyco/opencode/releases/tag/v2.4.4) · [Pinned adapter](https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0c8425436611d191869ce25d1d2b37eeed1a4b8d/adapters/remote_mcp.py) · [Registered assignments](plan.md) · [Raw observations](results.json)

| Selected ID | Preflight | OpenCode server startup | OpenCode discovery | What the host received |
| --- | --- | ---: | ---: | --- |
| records | selected, exit 0 in 4.479 s | 1.928 s | 0.592 s | Both tools and the application grammar on a2a_ask |
| recrods | missing, exit 1 in 0.556 s | 0.328 s | 0.614 s | Both generic tools |

Each row used a fresh home, workspace and host process. The downloaded executable and uv dependency cache were shared within the disposable run, so these times serve as individual observations. Each preflight made one authenticated card GET. Each OpenCode discovery made one additional card GET. Neither operator assignment submitted a task. OpenCode's experimental tools API returned no records-prefixed tool definitions. A transparent stdio relay observed the actual MCP manifest returned to the connected host and kept only tool names and a boolean indicating whether its description contained the published grammar. [Local MCP setup](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/web/src/content/docs/mcp-servers.mdx) · [Release API schema](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/sdk/openapi.json)

For the GitHub v2.4.4 release, use its project configuration and verified server-readiness procedure. Two further 1.x studies record the tools the local model actually saw and whether changing the interface helped it retrieve the ticket. [OpenCode 2 setup](v2/README.md) · [Hide the status tool](permission.md) · [Try a one-field record lookup](domain.md)

## Native requester outcome

The single registered Qwen2.5 14B Instruct turn failed in 36.947 seconds. OpenCode's transcript recorded three calls in order: records_a2a_status, records_a2a_ask, and records_a2a_status. Each ended in a tool error. The A2A fixture saw two RPCs during the turn, accepted zero exact SendMessage requests for record-17, and returned no ticket. The final answer contained no matching ticket. The correct guide had been delivered during discovery. These observations establish where the outcome failed and leave the model's reason for choosing those calls unresolved. The fixture implements a synchronous message lookup and does not supply a task-status service. Its redacted request log groups all wrong-method and wrong-input requests as rejected, so it cannot attribute each RPC to a particular malformed argument. All three assignments are retained. No second model turn was attempted. [Native row](results.json)

A subsequent scripted MCP control submitted the exact bare reference and a fresh message ID through the same pinned public connector. The fixture recorded one card read and one accepted send. The tool returned the original ticket without an error. This checks the valid submit path independently of the model.

A subsequent two-block experiment observed the model-visible tools and both communication boundaries. [Matched OpenCode permissions experiment](permission.md)

## Reproduce

On an Apple Silicon Mac with Python 3.12, uv, and OpenSSH, run the following with an SSH alias that reaches an authorized Ollama server on its loopback port 11434. The remote server must already have qwen2.5:14b-instruct. The driver fetches the pinned OpenCode Darwin ARM64 archive and the public adapter, checks both digests, and uses only disposable benchmark configuration. The two operator assignments run on Mac loopback. The native assignment uses the same local records fixture and forwards model inference to the Linux GPU. The script writes the evidence after each attempted assignment. [OpenCode Ollama configuration at the tested tag](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/web/src/content/docs/providers.mdx#ollama)

```sh
python3 bench/opencode/probe.py --gpu gpu-server --out /tmp/opencode-handoff-first.json
```
