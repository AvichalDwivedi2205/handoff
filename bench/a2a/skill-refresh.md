# Does an already-connected host see the receiving application's new guide?

The updated connector returned the current application guide on **6/6 explicit tool listings** in the registered loopback sequence. The previous connector returned the correct guide on **2/6**, the two listings before the application changed. Both made zero execution-bearing requests. This repeated with the final connector build and a fresh endpoint. [Registered transitions](skill-refresh-plan.md) · [First sequence](skill-refresh-results.json) · [Final sequence](skill-refresh-repeat.json)

| State when the host listed its tools | Previous connector | Updated connector | Updated discovery HTTP status |
| --- | --- | --- | ---: |
| Format A published | A | A | 200 |
| Format A unchanged | A | A | 304 |
| Format B replaces A | A | B | 200 |
| Owner removes the skill | A | Generic tool | 200 |
| Owner restores B | A | B | 200 |
| Endpoint denies discovery | A | Generic tool | 403 |

The endpoint advertised `Cache-Control: no-cache` and supplied an ETag. Each arm used one running stdio process for the entire sequence. The comparison counts what the host actually received from MCP `tools/list`. The previous bridge made one card request across all six listings. The updated bridge made six, including a bodyless 304. With an explicit freshness window it can reuse a card for up to five minutes. Hosts control when they list tools again. [Configuration](../../adapters/README.md#show-the-receiving-applications-input-format) · [A2A card caching](https://a2a-protocol.org/v1.0.1/specification/#86-caching)

From the repository root, run `uv run --script bench/a2a/skill_refresh.py --out /tmp/handoff-skill-refresh.json`. The driver obtains the old bridge from the registered Git commit. The companion stdio tests cover concurrent lookups, card access failures and authenticated endpoint isolation. [Experiment](skill_refresh.py) · [Tests](../../tests/remote_skills.py)
