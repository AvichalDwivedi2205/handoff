# Installing the confirmed-choice connector from Git

Four launches from empty working directories exposed all three MCP tools on a Mac. The first cold/warm pair failed after discovery because the benchmark's HTTP provider attempted to log a request to an uninitialized collection. After initializing that collection, both launches completed the user workflow. Each returned the fixture's distinct, destination-only ticket after one host-confirmed choice and one recorded effect. The package revision and scoring requirements were identical in both pairs. [Registered criteria](confirmed-install-plan.md) · [All four assignments](confirmed-install-results.json.gz)

| Attempt | uv cache | Seconds to list tools | Seconds to verified receipt | Final effect |
| --- | --- | ---: | ---: | --- |
| Initial | Empty | 6.650 | — | Fixture failed at discovery |
| Initial | Warm, uv offline | 0.344 | — | Fixture failed at discovery |
| Corrected | Empty | 6.216 | 6.392 | One correct selection |
| Corrected | Warm, uv offline | 0.327 | 0.336 | One correct selection |

The two completed launches ran the same three Python modules as the pinned commit, as checked from the installed environment using SHA-256. Installed package provenance also identifies the Git commit and the `adapters` subdirectory. The origin used uv 0.13.5, Python 3.11.17 and an official MCP stdio client. The test used a scripted form handler and an independent loopback HTTP provider with a fresh question and random ticket for each assignment. The initial launch downloads the source and dependencies. The warm test reuses the isolated uv cache. These individual timings describe this machine and run. [Pinned source](https://github.com/AvichalDwivedi2205/handoff/tree/0349169254e800c409a42df4c1c00d7d9f36504f/adapters)

The earlier public command pinned `a718f84` with the additional MCP form revisions. With the same setup, both new launches returned the correct ticket after one confirmed write. The cold measurement was 7.345 seconds and the offline warm measurement was 0.357 seconds. Both sets of installed source digests matched the pinned commit. [Earlier pin and measured assignments](confirmed-install-repeat.json)

The streaming connector command pinned `1660767`. A fresh cold install returned the correct ticket in 7.589 seconds. A second launch from another empty working directory with the warmed cache and uv offline took 0.341 seconds. Each recorded one confirmed effect and matched the pinned source digests. [Streaming connector install observations](stream-install-confirmed.json)

The public command now pins `16c6147`, which adds optional input-format discovery to the ordinary MCP bridge. Both confirmed-choice launches again returned the receiver ticket with one correct write and verified the source digests. [Pinned install results](skill-install-confirmed.json)

## Reproduce

For normal use, paste the pinned command into the host's stdio MCP server configuration. [Connector setup](../../adapters/README.md#require-a-host-confirmed-decision)

For the benchmark, use a Handoff checkout containing this runner and the pinned commit, with uv, Git and a local Python 3.11 or later. The controller creates and removes its own cache and working directories. Choose a fresh output path.

~~~sh
uv run --script bench/a2a/confirmed_install.py \
  --revision 0349169254e800c409a42df4c1c00d7d9f36504f \
  --output /tmp/handoff-confirmed-install.json
~~~
