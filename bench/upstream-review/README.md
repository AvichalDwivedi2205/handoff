# Ask a coding agent to verify an upstream regression on Linux

Handoff and a scoped SSH tool each returned **2/2 correct answers** to the original Claude Code session for a real formatting regression in python-humanize/humanize. On both routes, Linux ran the upstream project's own pytest case exactly once against the parent and once against the fix. Every answer included the correct verdict, process exit code, full tested Git commit, exact pytest node and fresh Linux verification code. [Frozen design](plan.md) · [All four original final answers and process witnesses](results.json) · [Upstream bug fix and test](https://github.com/python-humanize/humanize/commit/823ad6096e1e5ba82ea876ce761fc2efebd76157)

| Upstream source | Actual Linux result | Handoff native wall | Scoped SSH native wall |
|---|---|---:|---:|
| Parent 7574e0c | FAIL, exit 1 | 6.870 s | 7.352 s |
| Fix 823ad60 | PASS, exit 0 | 6.402 s | 6.534 s |

**The test uses 999999 bytes.** On the parent revision, the library picked kilobytes and then rounded the result to `1000.0 kB`. The upstream test expects `1.0 MB`. The fix carries the rounded value into the next unit. We built the actual package from each detached Git checkout and applied the identical, unmodified test module from the fix to both versions. Linux checked the installed implementation bytes against each Git blob. It recorded one named pytest case, the exit status, and whether the old-versus-expected assertion appeared. Both checkouts stayed clean. A separate Linux setup and an earlier Mac run reproduced the same failure and success before scoring. The test and source are available under the upstream MIT license. [Test source](https://github.com/python-humanize/humanize/blob/823ad6096e1e5ba82ea876ce761fc2efebd76157/tests/test_filesize.py) · [Calibration and file digests](linux-calibration.json) · [License](https://github.com/python-humanize/humanize/blob/823ad6096e1e5ba82ea876ce761fc2efebd76157/LICENCE)

Both routes exposed the identical two-input MCP tool, `run_checkout_test(revision, test)`, to Claude Code 2.1.332 on the Mac. Each caller used claude-haiku-5-5, an empty project, a 90-second deadline and a $0.50 spending limit. Handoff used its public bridge code pinned to 0f1296ad and the paired Rust gateway. SSH sent the same scoped request over its authenticated connection. Each route reached the same operation handler and durable SQLite receipt store. The scheduled order was Handoff/SSH on the parent and SSH/Handoff on the fix. Each session made one completed tool call, took two CLI-reported turns and ran one real test process. [Shared tool](tool.py) · [Application and Git checks](upstream.py) · [Durable operation handler](../revision-review/lost-return/operation.py)

Handoff spent $0.00603841 across two sessions and SSH spent $0.00579688. The four sessions cost $0.01183529 in total. Each Handoff turn made one discovery call plus SendMessage, SubscribeToTask and GetTask at the Mac gateway. Native wall time includes starting the CLI and returning the final answer. Test environment installation and the separate oracle calibrations are outside that clock. Each response conveyed all five requested facts; none was a single five-field JSON object under the secondary whole-answer parser.

This adds one external repository, one genuine regression and both a verified pass and a verified failure to the development evidence. It provides no general speed ranking, no result from an independent operator and no evidence about recovery during a network outage. The matched typed interface holds the host-facing action constant across routes.

## Reproduce

The offline verifier recomputes the registered checks from the captured facts and original synthetic final answers. To run the upstream test independently on both pinned commits, use Git, uv, Python 3.12 and outbound access to GitHub and the Python package index. The setup builds both packages using upstream's build metadata. Generated package versions can use development numbers in the shallow repository. The exact Git and source hashes identify the tested implementations. Dependency resolution for transitive build tools can change across installations.

```sh
python3 bench/upstream-review/verify.py
scratch=$(mktemp -d)
python3 bench/upstream-review/upstream.py "$scratch" calibrate
```

For a fresh four-session study, the Mac needs the pinned gateway binary and Claude Code account. The authorized Linux SSH alias needs the recorded Handoff peer installation, uv, Python 3.12 and Git. The runner creates a disposable pair of profiles, detached checkouts and Python environments, and refuses to reuse an output path. The remote application receives a fresh operation ID per assignment; no new commands or package names come from the model.

```sh
uv run --python 3.12 --script bench/upstream-review/trial.py \
  --host YOUR_SSH_ALIAS --binary /path/to/rust-08736d4/handoff \
  --out /tmp/humanize-handoff-repeat.json
python3 bench/upstream-review/verify.py /tmp/humanize-handoff-repeat.json
```
