# A Go SDK client completes a task on another device

The official Go A2A SDK v2.9.0 completed a two-turn Handoff task from a Mac to a Linux worker. The Mac received the worker’s exact question, sent the scripted choice and recovered the correct 96-bit value generated on Linux. An independent SQLite read on Linux verified the original task, one model invocation and one committed selection. The official Python A2A SDK 1.4.0 passed the same gates on a different record. Each client ran once. [Preregistration](plan.md) · [Observed event sequences, counts and build hashes](results.json)

| Operation | Go SDK v2.9.0 | Python SDK 1.4.0 |
| --- | --- | --- |
| Discover the card and submit a new task | JSON-RPC 1.0 interface, task and context returned | Same |
| Subscribe to the task | Initial task, then exact input-required status message | Same |
| Send the choice through streaming submission | Initial task, full text artifact, completed status, EOF | Same |
| Read the completed task | Task, context, receipt and status agree | Same |
| Subscribe after completion | SDK’s typed unsupported-operation error | Same |
| Verify the Linux result independently | Correct private receipt, one model call, one selection | Same |

Go used the SDK’s well-known card resolver and declared JSON-RPC interface, followed by `SendMessage`, `SubscribeToTask`, `SendStreamingMessage`, `GetTask`, and a final subscription. Its own SDK applied the stream updates and classified the terminal error with Go's `errors.Is`. Handoff required no Go-specific adapter. Both clients ran on the Mac and called its loopback Rust gateway. Handoff’s paired transport crossed to the physical Linux server over SSH. There the ordinary scoped worker and Qwen2.5 14B Instruct processed each request. The evaluator read the independent database only after the client finished. [Go client](main.go) · [Experiment driver](run.py) · [SDK release](https://github.com/a2aproject/a2a-go/releases/tag/v2.9.0) · [Official event reducer](https://github.com/a2aproject/a2a-go/blob/c746bfd5e4db3806d423d0cea15dbf0919f9bbfa/a2aevent/event.go)

The result covers JSON-RPC 1.0 text tasks on this topology, including actual streamed deltas, two-turn correlation and one typed error. One observation per SDK establishes that each completed this lifecycle. Rate estimates and latency comparisons require a larger experiment.

## Reproduce

The fixture used temporary macOS arm64 Go 1.27.4 tooling. A build from the locked module graph produced a client linked to the official Go module at the recorded v2.9.0 checksum. The Go runtime is part of the benchmark client executable. The two Handoff services use their normal Rust binaries. The commands below assume a prepared Handoff binary at each end, an authorized SSH alias and the local receiver model used by the plan. [Official Go archive and checksums](https://go.dev/dl/#go1.27.4) · [Module checksums](go.sum)

```sh
fixture_dir=$(mktemp -d)
curl -fsSL https://go.dev/dl/go1.27.4.darwin-arm64.tar.gz -o "$fixture_dir/go.tar.gz"
echo "91a44a2b8a716600ad94a4f143e156116620db8828086a6e3602291be9bd0bb4  $fixture_dir/go.tar.gz" | shasum -a 256 -c - &&
  tar -xzf "$fixture_dir/go.tar.gz" -C "$fixture_dir"
(
  cd bench/a2a/go_interop || exit
  export GOPATH="$fixture_dir/path" GOMODCACHE="$fixture_dir/modules" GOCACHE="$fixture_dir/build"
  export GOTOOLCHAIN=local GOENV=off GOTELEMETRY=off
  "$fixture_dir/go/bin/go" build -mod=readonly -trimpath -o "$fixture_dir/client" . &&
    "$fixture_dir/go/bin/go" mod verify
)
uv run bench/a2a/go_interop/run.py YOUR_SSH_ALIAS \
  --go "$fixture_dir/go/bin/go" --client "$fixture_dir/client" \
  --binary /path/to/mac/handoff --remote-binary /path/to/linux/handoff \
  --output /tmp/handoff-go-interop-repeat.json
```
