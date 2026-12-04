# A native project review across two computers

This development comparison asks whether a stock coding agent on a Mac can delegate a read-only project question to stock OpenCode on Linux, recover its task after an SSH disconnect, and return the correct answer in the original caller session. A2A Serve is the A2A project's product for connecting coding agents. Its first release supports OpenCode, Claude Code and ACP agents. [Official release](https://github.com/a2aproject/a2a-serve/releases/tag/v0.1.0) · [Frozen experiment plan](plan.md)

## Results on December 4, 2026

Both products completed the Mac Codex → Linux OpenCode review, each in its own fresh native session. The source session returned the project's CLI name `pyproject-build`, its actual entry point `build.__main__:entrypoint`, and the destination's exact random receipt. Each private data link was closed and proven unreachable. Both tasks were still submitted at the first read on the replacement link and later completed under their original IDs. Each terminal answer matched a further authenticated read. [Codex session and destination evidence](codex-results.json)

| Cohort and route | Attempts | A2A dispatched | Verified in original session | Fresh profile setup | Caller start to final answer |
|---|---:|---:|---:|---:|---:|
| Claude Code → A2A Serve | 1 | 0 | 0 | 2.574 s | Provider limit after 1.591 s |
| Claude Code → Handoff | 1 | 0 | 0 | 2.324 s | Provider limit after 1.292 s |
| Codex → A2A Serve | 1 | 1 | 1 | 2.403 s | 104.956 s |
| Codex → Handoff | 1 | 1 | 1 | 2.349 s | 23.033 s |

Both Claude Code sessions hit the provider's five-hour usage limit before any tool call and reported zero model tokens. The separate Codex plan was committed after these failures and before either Codex assignment. Codex CLI 0.172.0 used `gpt-6.2-sol` with low reasoning effort. Both receivers ran the same OpenCode 1.19.6 executable and `qwen2.5:14b-instruct` model digest on the same Linux workstation. These independently generated receipts were confined to this development comparison. [Original two attempts and installation observations](results.json) · [Codex follow-up plan](codex-plan.md)

From `SendMessage` to a verified fresh terminal read, the observed times were 92.878 s for Serve and 11.019 s for Handoff. On the Serve run, Linux timestamps put 79.770 s between the server logging task receipt and OpenCode first logging model-runtime selection. The cause of that interval remains unverified. Serve always ran first, process and model warmth were uncontrolled, and each route got one assignment. A latency ranking requires counterbalanced repeated runs with observed cold and warm states. [Raw route and same-host log times](codex-results.json)

Installing the shared OpenCode archive into an empty private Linux directory took 4.510 s. Installing the Serve binary took another 1.595 s. These wall times cover network download, digest verification and extraction on that host. Handoff used preinstalled binaries whose hashes are recorded, so its cold installation time is unknown. Route setup in the table starts after staging the source file and includes automated launch, pairing and tunnel readiness. Manual adapter implementation time is excluded. [Installation measurements](results.json)

## What the receiver saw

Each receiver got the actual `pyproject.toml` from PyPA build 1.3.0, a fresh random 128-bit receipt in a separate file, and identical instructions describing how to address files inside its workspace. The task asked for a CLI name, a full Python import entry point, and the receipt. It used a single public source file from the pinned revision. A separate controller parsed the real TOML using Python's standard library and read each receipt from its destination after the assignment. The sender saw neither the receipt nor the expected entry point in the request. The scorer also checks OpenCode's local tool records for successful reads of both files. [Upstream project file](https://github.com/pypa/build/blob/60e8752f69178d2b2c3563e9c8fa17aa6e11b12c/pyproject.toml) · [Scorer](verify.py)

The caller's single MCP tool issued one A2A 1.0 `SendMessage` with `returnImmediately`. On receipt of a task ID the controller stopped the dedicated SSH data connection, checked that its endpoint was unreachable, and established a fresh connection. It polled `GetTask` for the original ID and issued an independent HTTP read after the answer. The native caller stayed alive throughout. The deliberate cut tests an acknowledged submission. Power loss, a lost initial acknowledgement, a restarted agent, a persistent outage, and task cancellation require other experiments. [Tagged A2A Serve HTTP API](https://github.com/a2aproject/a2a-serve/blob/v0.1.0/docs/reference/http-routes.md) · [A2A client](rpc.py)

| Route | What ran on the Mac | What ran on the Linux workstation |
|---|---|---|
| A2A Serve | Claude Code or Codex, shared MCP tool, SSH tunnel to Linux | Official Go release on loopback, standard OpenCode ACP integration, private local Ollama |
| Handoff | Claude Code or Codex, shared MCP tool, Rust gateway, paired Handoff profile | Paired Handoff profile, MCP claim/complete worker connected to stock OpenCode CLI, same Ollama model |

The two routes sever different segments. For Serve, the remote gateway becomes unreachable during the cut. Handoff's local gateway stays up and its private peer link goes down. Serve includes an OpenCode launcher in the product. The Handoff route required a project-specific script to launch OpenCode on a claimed task. Both paths used an owner-controlled Linux test directory and the local sandbox option. Docker, native network discovery and zero-configuration installation are outside this comparison. [A2A Serve start and sandbox options](https://github.com/a2aproject/a2a-serve/blob/v0.1.0/docs/reference/commands/start.md) · [Linux harness](destination.py)

## Calibration

Before scoring, OpenCode attempted to read the absolute path `/receipt.txt` on both routes. A2A Serve surfaced a permission question. The Handoff worker published OpenCode's refusal as a completed artifact. Both missed the receipt. Giving both fresh workspaces the same `AGENTS.md` convention with their absolute file paths fixed the simple read during calibration while preserving the read-only permission settings. The scored assignments generated new receipts. [Calibration observations](calibration.json)

## Reproduce

Requirements are a Mac with an authenticated supported caller (Claude Code or Codex), Python 3.11 or newer via `uv`, the repository's release Handoff binary, and a private SSH alias for a Linux x86-64 workstation with Python 3, `$HOME/.local/bin/handoff`, and a loopback Ollama instance already serving `qwen2.5:14b-instruct`. The run creates temporary homes and profiles, fetches pinned archives, and removes its remote directory when it finishes. Its only scored inputs are the two generated development assignments. Use a new result filename each time. Budget up to 150 seconds per native call plus provisioning and setup.

```sh
uv run bench/a2a-serve/reproduce.py --host YOUR_SSH_ALIAS --out /tmp/fresh-a2a-serve-study.json
python3 bench/a2a-serve/verify.py /tmp/fresh-a2a-serve-study.json
uv run bench/a2a-serve/reproduce.py --host YOUR_SSH_ALIAS --caller codex --out /tmp/fresh-codex-study.json
python3 bench/a2a-serve/verify.py /tmp/fresh-codex-study.json
```

Machine, SSH access, user sign-in, model download, previous Handoff builds and time spent writing or debugging the harness are prerequisites. Time to onboard a new developer needs a separate study with real participants.
