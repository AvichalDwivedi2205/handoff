# Can a live agent return the answer to the person who asked?

On 3 December 2026, Handoff 0.8.0 delivered all 18 lookup notices to the intended T3 sessions on one Mac. The recipients opened zero requests during the observed runs. The synchronous native control returned five correct answers to Codex in six assignments. The development threshold remains five of six correct answers visible in the original turn within 120 seconds. [Decision rule](return-plan.md)

| Route | Assigned | Exact answers visible in Codex | Destination evidence |
| --- | ---: | ---: | --- |
| Handoff, original notice, one waiting turn | 6 | 0 | Six notices in native history, zero opens |
| Handoff, original notice, explicit status read when a reply arrives | 6 | 0 | Six notices in native history, zero opens through the deadline |
| Direct T3 synchronous call | 6 | 5 | Five native questions and five exact answers. One setup or driver failure before a native question appeared |
| Handoff, revised notice naming both the CLI and MCP, one waiting turn | 6 | 0 | Six notices in native history, zero opens |

The five successful direct calls took 11.275–12.955 seconds. Every Handoff row recorded durable acceptance at the origin, storage at the destination, and successful local notification submission. A subsequent inspection of the disposable T3 histories independently confirmed all 18 notices. None of those rows recorded a recipient reply or a result at the origin during observation. For same-turn assignments, observation ended when the original turn returned. For explicit-read assignments without a reply, it continued through the 120-second deadline. [18 comparison rows](live-0.8-controls.json) · [Six revised-notice rows](live-0.8-notice.json)

## What kept recipients from answering?

The origin had Handoff MCP tools registered. The destination received a CLI path during fixture setup. Its host had no Handoff MCP server explicitly registered by the fixture. In eight of the 12 original-notice histories, the recipient reported an unavailable inbox tool. In the six revised-notice histories, five explicitly requested direct user authorization or confirmation, and one said it had left the inbox untouched because the request came from tool output. Those are observations of recipient messages. They establish where these handoffs stopped. They do not establish what every host requires, or whether registration alone would change the result.

Two integration faults also surfaced. A service with the desktop launcher absent from its PATH could store a task yet fail to invoke T3. Two diagnostic attempts reproduced this. The launcher lookup now supports the desktop install location. A second problem affected old notifications. An ID selected from a native notice could fall outside the most recent 100 inbox entries. Both the CLI and the MCP tool now support an exact ID lookup across enabled peers, preserving the unread state. [Launcher fix](https://github.com/AvichalDwivedi2205/handoff/commit/eed414d) · [Inbox fix](https://github.com/AvichalDwivedi2205/handoff/commit/be9692c)

In an earlier single diagnostic with a different model pairing, the recipient did open the task at 25.406 seconds, an exact answer was stored at the origin by 31.558 seconds, and the origin turn returned it at 34.317 seconds. This shows that one route worked under those conditions. Two interrupted exploratory runs on the other model configuration recorded six and two unsuccessful rows respectively, including setup and origin availability problems. They are retained separately from the complete comparison. [Exploratory observations](live-0.8-exploration.json)

## How the comparison worked

Each assignment used fresh Codex and T3 sessions, a fresh request ID and an unpredictable answer given only to the recipient. The recipient had to finish its setup turn with `READY`. Setup time was excluded, and setup failures counted against the assigned route. The origin and destination in the complete series used `gpt-6.2-sol`, with low reasoning effort, Codex CLI 0.172.0 and T3 0.1.14-nightly.20261127.5332. Handoff used paired Unix sockets and SQLite. Each of six blocks used a different order of the three comparison routes. The revised-notice cohort used six further fresh pairs. The two cohorts overlapped on the same machine, with up to two assignments per cohort at once.

A success required the expected tool result and the exact answer in an origin agent message, plus evidence at the destination. The Handoff arms also required observing the recipient open the specified ID. The one-turn arm allowed a 45-second MCP wait. The explicit-read arm waited for a committed reply before requesting another origin turn. The native control used T3's synchronous send and wait with the same lookup task. The Handoff tracer polled read-only SQLite connections roughly every 100 ms using one monotonic clock. Trace times mark first observation.

Six assignments per route support a development decision. Shared hardware, a single tested harness pairing, different keys per assignment, and different native call semantics limit broader comparisons. A physical two-machine rerun is outstanding because the second host rejected SSH authentication. This pilot measures no multi-host throughput or model-wide success rate.

## Reproduce

Use a disposable Git project and an authenticated Codex/T3 installation with the chosen model available. These commands make live model calls. From the Handoff repository, prepare separate release builds for the two recorded implementations.

```sh
work="$(mktemp -d)"
t3="$HOME/.t3/bin/t3"
git init -q "$work/project"
for rev in be9692c 0324fd4; do
  mkdir "$work/$rev"
  git archive "$rev" | tar -x -C "$work/$rev"
  cargo build --locked --release --manifest-path "$work/$rev/Cargo.toml" --target-dir "$work/$rev/target"
done
T3CODE_HOME="$work/t3" "$t3" --host 127.0.0.1 --port 59106 --no-browser \
  --auto-bootstrap-project-from-cwd "$work/project" >"$work/server.log" 2>&1 &
server_pid=$!
```

Choose a free loopback port and wait for the isolated server to be ready. Run the two cohorts using the benchmark driver from commit `895817a` or the corresponding project checkout.

```sh
python3 bench/fresh_lookups.py --project "$work/project" --t3-base "$work/t3" \
  --t3-cli "$t3" --model gpt-6.2-sol --jobs 2 \
  --binary "$work/be9692c/target/release/handoff" --output "$work/comparison.json"
python3 bench/fresh_lookups.py --project "$work/project" --t3-base "$work/t3" \
  --t3-cli "$t3" --model gpt-6.2-sol --jobs 2 --same-turn-only \
  --binary "$work/0324fd4/target/release/handoff" --output "$work/retest.json"
kill "$server_pid"
```

These commands run the cohorts sequentially. The historical cohorts overlapped as described above. The driver writes all assigned rows and exits with status 1 if the same-turn arm misses the five-of-six threshold. [Fresh-session driver](fresh_lookups.py) · [Scoring and prompts](live_returns.py) · [Trace implementation](lookup_trace.py)
