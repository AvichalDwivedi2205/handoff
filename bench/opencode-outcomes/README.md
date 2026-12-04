# Can a caller trust a completed file review?

A scripted A2A client on a Mac asked stock OpenCode 1.19.6 on a physical Linux workstation for the contents of a file. Handoff's reader requires a successful native read of each operator-enrolled file before the final answer becomes an artifact. The client broke and reopened the private data connection after every submission. It fetched each result again by task ID. [Reader and installation](../../adapters/README.md#receive-a-file-review-in-opencode) · [Registered cases](plan.md)

| Assignment | First Handoff cohort | Handoff with explicit workspace | Live A2A Serve v0.1.0 |
| --- | --- | --- | --- |
| Return contents of an available file | Input required, no artifact | Completed, exact fresh receipt | Completed, correct receipt in artifact |
| Return contents of a missing file | Input required, no artifact | Input required, no artifact | Completed, artifact says file does not exist |
| Correct the path on the paused task | Input required, no artifact | Completed on the same task ID, exact receipt | Unmeasured |
| Request through an unavailable model | Failed, no artifact | Failed, no artifact | Unmeasured |

Handoff passed 2 of 4 registered cases in the first cohort and 4 of 4 in the fresh cohort. We independently checked native read events, the receipt, the A2A status, presence or absence of an artifact, and persistence after reconnect. The four final turns had distinct native session fingerprints and logged the intended workspace. The corrected request reused the paused A2A task ID. A model startup error remained distinguishable from a file problem. [Initial results](results.json) · [Workspace retest plan](workspace-plan.md) · [Retest observations](workspace-results.json) · [Recount](verify.py)

The first launch supplied the right OS working directory, but the inherited PWD still named the launcher's shell directory. OpenCode logged an instance for the shell directory and rejected the correct absolute file path as external. The retest set the native --dir argument and PWD to the enrolled workspace. File permissions stayed the same. The study preserved both erroneous refusals of readable files. [OpenCode directory selection at the tested release](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/cli/cmd/run.ts#L334)

## What the live comparison establishes

Both products returned the healthy receipt. On the missing file, A2A Serve's natural-language explanation accurately described the problem. Its protocol state was COMPLETED and it attached that explanation as the result. Handoff returned INPUT_REQUIRED without an artifact. A workflow that advances on a completed artifact could therefore distinguish the blocked read automatically on the Handoff route. Only one assignment per product and condition was observed. This comparison was designed after seeing Handoff's retest. It measures the behavior of these deployed workers under a file-content contract. [Serve plan](serve-plan.md) · [Actual returned artifacts and native tool records](serve-results.json)

The Mac client, physical destination, model, OpenCode executable, template and permitted file were matched. Handoff used the shipped reader and a named OpenCode CLI agent. Serve used its release's native ACP launcher and the fixture's project permissions. Each route had its own fresh receipt. The older Handoff benchmark worker accepted any returned text or a placeholder. Applying that rule offline to the captured traces would mark the missing-file and unavailable-model requests completed. This older-worker result is a replay of the rule, separate from the live Serve test. [Previous worker implementation](../a2a-serve/destination.py)

A file-read record shows the model accessed a file. Only the synthetic receipt tasks have independently verified answer content here. Free-form conclusions, other harnesses, cross-device throughput and broad reliability require separate evidence. The project's held-out evaluation remains untouched.

## Reproduce

Run the offline verifier with Python 3.11 or newer. The first command validates the explicit-workspace retest. The next two score the first Handoff cohort and the Serve control. Both return nonzero because each contains a missed outcome.

```sh
python3 bench/opencode-outcomes/verify.py
python3 bench/opencode-outcomes/verify.py bench/opencode-outcomes/results.json
python3 bench/opencode-outcomes/verify.py --serve bench/opencode-outcomes/serve-results.json
```

A fresh physical run needs a Mac, a private SSH alias to a Linux x86-64 workstation, Rust on both machines, Python 3.11+ on the Mac, Python 3.10+ on Linux, and a Linux loopback Ollama service with qwen2.5:14b-instruct. Run from the repository root. Use a new temporary Linux directory for the study binaries and new local filenames for the artifacts. The provisioner verifies the hashes of the native binary archives and upstream project file.

```sh
R=$(ssh "$PEER" 'umask 077; mktemp -d /tmp/hout-XXXXXXXX')
scp -rq Cargo.toml Cargo.lock src bench/a2a-serve/provision.py bench/a2a-serve/destination.py "$PEER:$R/"
ssh "$PEER" "cd '$R' && cargo build --locked --release && python3 provision.py '$R'"
cargo build --locked --release --target-dir target/worker-outcome
uv run --with mcp==2.3.0 python bench/opencode-outcomes/run.py --host "$PEER" --remote-root "$R" \
  --binary target/worker-outcome/release/handoff --out /tmp/reader-results.json
python3 bench/opencode-outcomes/verify.py /tmp/reader-results.json --explicit-workspace
uv run --with mcp==2.3.0 python bench/opencode-outcomes/serve.py --host "$PEER" --remote-root "$R" \
  --out /tmp/serve-results.json
```

The Linux Rust binary had SHA-256 38dbd8a31a19fd5b7dc4da1dc2705554f60d610185354b6eea1f047d65fc5249 and the Mac binary 82e842ab5150db399de9101a2a4412a1afb2d45b54f8aee3e089e03e3254f056. The OpenCode executable was aab0a58cd7fc5a1f17495b76c08e79989d331653d8b63156aca2f6e9e36d1173 and the model digest was 7cdf5a0187d5c58cc5d369b255592f7841d1c4696d45a8c8a9489440385b22f6. The test used synthetic files, ephemeral profile keys and loopback endpoints carried over private SSH connections. Each runner tears down its profiles and serving processes. The operator-provided study directory retains the binaries and fixtures for inspection.
