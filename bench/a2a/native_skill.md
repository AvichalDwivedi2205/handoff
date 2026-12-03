# Can an ordinary request reach a strict application?

With the generic connector description, Claude Code and Cursor CLI returned the requested Linux ticket in **0/4** workflows. With the connector configured to show the owner's published A2A skill, the same hosts succeeded in **3/4**. A manually configured connector exposing the identical description succeeded in **4/4**. The practical result is that an application owner can publish its input format once and expose it through the existing MCP tool. The static control achieved the highest observed completion count. [Preregistered study](native_skill_plan.md) · [All twelve outcomes](native_skill_results.json)

| What the native tools exposed | Claude Code | Cursor CLI | Correct Linux selections | Question-to-final-answer median, Claude / Cursor |
| --- | ---: | ---: | ---: | --- |
| Generic text handoff | 0/2 | 0/2 | 0/4 | 7.39 s / 29.04 s |
| Owner's selected AgentSkill | 1/2 | 2/2 | 3/4 | 7.13 s / 25.16 s |
| Identical description configured statically | 2/2 | 2/2 | 4/4 | 7.21 s / 25.78 s |

The user supplied a reference and color preference in one ordinary request, with no tool names, syntax coaching, follow-up, or manual intervention. The strict Linux application requires the bare record reference as the first message, then the plain chosen color on the same task. The agent card advertised that rule and two synthetic examples to all three arms. The selected arm exposed the skill on the existing a2a_ask tool when the operator set HANDOFF_A2A_SKILL_ID to record-lookup. The static arm baked the same text into the tool description at launch. Official MCP clients verified that the selected and static tool descriptions were byte-identical and that their full normalized tool manifests matched. The generic arm differed only in the a2a_ask description. [Published owner skill](native_skill_card.json) · [Preflight and controller](native_skill.py)

All four generic sessions forwarded sentences containing the record reference. The peer returned its unknown-initial-request response and created no matching application record. In each of the seven successful sessions, the host sent the bare reference and continued the original task with the requested color. The visible answer contained the exact ticket generated only on Linux. An independent task read verified the artifact, and SQLite recorded one real Qwen invocation and one committed selection. In the one selected-skill failure, Claude sent the correct bare reference twice, requested a positive wait and received no ticket. The Mac gateway saw two SendMessage requests and no follow-up read. Linux recorded zero matching application rows. The redacted observations do not identify the cause of that failure. [Runtime results and per-call argument categories](native_skill_results.json) · [Strict application and audit](clarification_worker.py)

Each of the twelve assignments used a fresh session, workspace, task reference and receipt. Both hosts ran on the Mac, the relay counted actual HTTP requests at its Rust gateway, and the Linux worker accessed Qwen2.5 14B Instruct and its SQLite application ledger. Each task made one card request from the native connector. The successful tasks each used seven business calls, including the conditional-answer preflight. The independent manifest checks and canonical task audit were excluded from those request counts. No assignment timed out, and no native session used an unrelated tool. The relay emitted connection-reset diagnostics while clients closed local connections. All phase and audit observations completed. [Earlier ordinary-language, generic-only study](native_stream.md)

This was a development test with one strict application, one device pair and four assignments per arm. The registered target of at least 3/4 selected-skill completions and at least one per host was met. Repetition on different applications, providers and held-out user phrasing would be needed to estimate a general completion rate or performance advantage.

## Reproduce

[Download the benchmark chart](native-skill.png). Rebuild the chart from the committed observations with `uv run --script bench/a2a/native_skill_card.py`.

From the repository root, use signed-in Claude Code and Cursor CLI on macOS and an authorized Linux SSH peer with the same Handoff worker and Qwen model. The observed host versions were Claude Code 2.1.332 (Haiku 5.5) and Cursor CLI 2026.12.02-8b70b6c (Auto Balance). Build the gateway and extract the measured connector, then supply a fresh output path. The controller creates temporary project-local configurations, performs preflight, cleans up both sides, and saves redacted results.

```sh
work=$(mktemp -d)
mkdir "$work/source"
git archive 1f79781146b4c957cd1589c66cc42abcaba25c1d | tar -x -C "$work/source"
CARGO_TARGET_DIR="$work/target" cargo build --manifest-path "$work/source/Cargo.toml" --release --locked
git show 16c61472c2e42814cdc5761bf556b34a1179c9e1:adapters/remote_mcp.py > "$work/remote_mcp.py"
uv run --script bench/a2a/native_skill.py "$host" --binary "$work/target/release/handoff" \
  --bridge "$work/remote_mcp.py" --output "$work/results.json"
```
