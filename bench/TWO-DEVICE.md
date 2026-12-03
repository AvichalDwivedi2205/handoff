# Synthetic lookups between a Mac and a Linux GPU server

On 3 December 2026, we used an existing SSH pairing between an ARM Mac and a separate x86-64 Linux GPU server. The Mac ran Claude Code 2.1.332 with `claude-haiku-5-5`. Linux ran Ollama 0.20.2 with its existing `qwen2.5:14b-instruct` model, digest prefix `7cdf5a0187d5`. Only generated lookup values and fixture bytes were used. Handoff was 0.8.0 throughout. The Linux release binary was built from commit `908bc65` with rustc 1.100.1 and the checked-in lockfile.

## What counted as a successful exchange

The receiving process generated four random key/value pairs in memory and sent the scorer one key and the SHA-256 digest of its value. The source model saw only the key. To pass, the source had to make one successful lookup for that key, receive the exact value, and return it as its final answer within 120 seconds. The scorer also checked the receiving model's answer independently. The source and receiver swapped roles between directions. The Mac hosted Claude Code and used its provider for inference. Qwen ran inference on the Linux GPU.

The Handoff arm used the Rust ask, notice, open, complete and return operations. The direct control used one synchronous JSON request and response over a Unix socket. Both arms used the same pre-established SSH tunnel, models, prompts, tool schema and deadline. Each assignment used fresh random values. We ran one assignment at a time, alternating the arm and direction order by block. The clock started after the receiver created the fixture and stopped when the source process returned its final output. The controller provided the receiving model with the table and the received key. This tests fresh model turns behind a synthetic worker. Enrollment in an existing interactive conversation and time to install remain separate measurements.

The initial two-block smoke run passed all eight assignments. A separate six-block run with fresh profiles and fresh fixtures produced the following results. [Individual assignments for both runs](physical-lookups.json)

| Replication, seconds to exact visible answer | Completed | Median | Min–max |
| --- | ---: | ---: | ---: |
| Mac → Linux, Handoff | 6/6 | 4.96 s | 4.51–5.40 s |
| Mac → Linux, Direct SSH control | 6/6 | 4.66 s | 4.39–4.91 s |
| Linux → Mac, Handoff | 6/6 | 4.45 s | 4.19–4.85 s |
| Linux → Mac, Direct SSH control | 6/6 | 4.29 s | 3.94–4.72 s |

Both paths returned the right value in every measured turn. The direct control had the lower median in both directions. Six trials per cell on one established link leave performance on other networks, device pairs and workloads open. These runs measured healthy communication. The restart below exercised the deterministic verifier.

## Fixture checks and restart

Over an outbound-only return route, the Rust verifier and the direct SSH control both passed 24 of 24 checks. Each had eight equal samples, eight different samples and eight stale revisions. Median time to a verdict was 205 ms for Handoff and 43 ms for direct SSH with a reused connection. With the verifier stopped, Handoff acknowledged custody, kept the request pending and returned the correct answer after restart and a retry using the original ID. The receiver stored one request row. Three additional live Codex turns on the Mac each got the correct verdict from Linux through one MCP call. Separate smoke tests checked equal and different samples through both reverse-forwarded and outbound-only return routes. [Fixture measurements](physical-fixtures.json)

## Reproduce

The Linux host needs a verified SSH alias, Python 3.9+, the selected model available to Ollama on loopback, OpenSSH Unix socket forwarding, and a matching Handoff release binary at `~/.local/bin/handoff`. The Mac needs Python 3.10+, an authenticated Claude Code CLI with the selected model, and the local release build. The run makes live model calls. The controller creates private temporary directories for both profiles and removes them when the run exits.

```sh
cargo build --locked --release
python3 bench/device_pilot.py your-ssh-alias --blocks 6 --output /tmp/device-lookups.json
python3 bench/verified_returns.py your-ssh-alias --config ~/.ssh/config --output /tmp/fixture-checks.json
```

The fixture driver also accepts a disposable Codex thread and its project through `--codex-thread` and `--codex-project`. For comparable direct-SSH timings, enable SSH connection reuse. [Lookup driver](device_pilot.py) · [Peer implementation](device_peer.py) · [Fixture driver](verified_returns.py)
