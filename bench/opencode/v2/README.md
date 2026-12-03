# Connect OpenCode v2.4.4 to Handoff

OpenCode **v2.4.4 on Apple Silicon macOS discovered both Handoff tools in 2/2 fresh projects** when queried through a persistent private OpenCode server. The separately registered cold one-shot command reported an empty catalog in 2/2 projects. The public Handoff preflight correctly distinguished a valid selection from a typo in both studies. This tests discovery against an authenticated loopback agent. No model ran and no business message was sent. [First assignments](results.json) · [Persistent-server assignments](recheck-results.json) · [Official v2.4.4 release](https://github.com/anomalyco/opencode/releases/tag/v2.4.4)

## Project setup

With OpenCode v2.4.4 and `uv` available, save this as `opencode.jsonc` in the project. The configuration launches the immutable public adapter and exposes the tools directly. The measurement inserted a byte-preserving observer between OpenCode and this command to verify the host’s actual MCP catalog exchange. [Tagged OpenCode configuration](https://github.com/anomalyco/opencode/blob/v2.4.4/services/site/src/docs/content/mcp-servers.mdx)

```json
{
  "mcp": {
    "servers": {
      "records": {
        "type": "local",
        "codemode": false,
        "command": [
          "uv", "run", "--python", "3.12", "--script",
          "https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0c8425436611d191869ce25d1d2b37eeed1a4b8d/adapters/remote_mcp.py"
        ],
        "environment": {
          "HANDOFF_AGENT_URL": "{env:HANDOFF_AGENT_URL}",
          "HANDOFF_A2A_TOKEN": "{env:HANDOFF_A2A_TOKEN}",
          "HANDOFF_A2A_SKILL_ID": "{env:HANDOFF_A2A_SKILL_ID}"
        }
      }
    }
  }
}
```

Set the three variables in the environment where the OpenCode server starts. Use the peer's A2A base URL, its bearer token and its published skill ID. From that shell, check the skill before launching the host:

```sh
uv run --python 3.12 --script https://raw.githubusercontent.com/AvichalDwivedi2205/handoff/0c8425436611d191869ce25d1d2b37eeed1a4b8d/adapters/remote_mcp.py --check
```

A successful selection returns `status: selected` and exits 0. A misspelling returns `status: missing` and exits 1. Both still permit a generic MCP connection, so check the skill explicitly when tool behavior depends on its instructions. [Adapter source](https://github.com/AvichalDwivedi2205/handoff/blob/0c8425436611d191869ce25d1d2b37eeed1a4b8d/adapters/remote_mcp.py)

To reproduce the status check in an isolated server, run these commands in the project shell. Choose an available loopback port. The temporary local OpenCode password is independent of the peer token.

```sh
export OPENCODE_PASSWORD="$(openssl rand -hex 32)"
opencode serve --hostname 127.0.0.1 --port 4099 &
server_pid=$!
```

Once the server is listening, run the following command from the same project and shell. Repeat it against that same server while its project catalog loads. The expected line is `✓ records  connected`.

```sh
opencode --server http://127.0.0.1:4099 mcp list
```

Stop the temporary server after the check with `kill "$server_pid"`. A cold `opencode --standalone mcp list` exited successfully with “No MCP servers configured” in both initial assignments. An independent disabled sentinel also disappeared on the first cold read and appeared on a later read of the same server with the same config. An initial diagnostic omitted the required local password and received an authentication error. Tagged client code documents asynchronous catalog loading on cold project locations. [Sentinel observations](diagnosis-authenticated.json) · [Authentication diagnostic](diagnosis.json) · [Tagged client implementation](https://github.com/anomalyco/opencode/blob/v2.4.4/packages/cli-rs/crates/cli/src/commands/client.rs#L104-L116)

## Measurements

| Selected skill | Public preflight | Native host tools/list | Application guidance | Authenticated card reads | Business calls |
|---|---|---|---|---:|---:|
| `records` | selected, exit 0 | `a2a_ask`, `a2a_status` | Present on `a2a_ask` alone | 2 | 0 |
| `recrods` | missing, exit 1 | `a2a_ask`, `a2a_status` | Absent on both | 2 | 0 |

Each persistent-server assignment observed an empty first snapshot, two intermediate snapshots, then a connected status, respectively 1.586 and 1.574 seconds after private-server launch. Every row captured a native MCP `tools/list` request and the matching response. The two card reads per row covered the public preflight and the MCP adapter. The checksum-verified release archive contained the binary reporting `opencode v2.4.4`. The setup, source digests and per-assignment times appear in the raw output. [Registered correction](recheck-plan.md) · [Raw evidence](recheck-results.json)

Reproduce both cohorts from a Handoff checkout on Apple Silicon macOS using fresh output paths. Each command fetches the release archive, verifies the GitHub asset digest and public bridge digest, and keeps all host configuration and provider tokens in disposable directories. The fixture needs network access to download the pinned public software.

```sh
python3 bench/opencode/v2/discovery.py --output /tmp/opencode-v2-cold.json
python3 bench/opencode/v2/recheck.py --output /tmp/opencode-v2-persistent.json
```
