#!/bin/sh
# One Mac or Linux machine, an isolated Git project, and two locally bound sessions.
set -eu
base=$(CDPATH='' cd -- "$(dirname "$0")/.." && pwd)
bin=${HANDOFF_BIN:-$base/target/release/handoff}
if [ -z "${HANDOFF_BIN:-}" ]; then cargo build --quiet --release --locked --manifest-path "$base/Cargo.toml"; fi
work=$(mktemp -d /tmp/handoff-demo.XXXXXX)
pid_a= pid_b=
cleanup() {
    [ -z "$pid_a" ] || kill "$pid_a" 2>/dev/null || :
    [ -z "$pid_b" ] || kill "$pid_b" 2>/dev/null || :
    wait 2>/dev/null || :
    rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
a() { "$bin" --home "$work/alice" "$@"; }
b() { "$bin" --home "$work/bob" "$@"; }
key() { python3 -c 'import json,sys; print(json.load(sys.stdin)["public_key"])'; }
git init -q "$work/repo"
git -C "$work/repo" -c user.name=Demo -c user.email=demo@localhost commit --allow-empty -qm 'Demo revision'
revision=$(git -C "$work/repo" rev-parse HEAD)
printf %s expected > "$work/repo/private-fixture"
printf %s expected > "$work/sample"
ka=$(a init --host manual --thread alice-demo --project "$work/repo" | key)
kb=$(b init --host manual --thread bob-demo --project "$work/repo" --fixture "$work/repo/private-fixture" | key)
a pair --name bob --key "$kb" --via "socket:$work/bob/peer.sock" > /dev/null
b pair --name alice --key "$ka" --via return-only > /dev/null
# Only Alice can connect to Bob. Bob is initially offline.
"$bin" --home "$work/alice" serve --collect-from bob & pid_a=$!
printf '%s\n' 'Bob is offline. Alice queues a revision-bound fixture check.'
request=$(a ask bob 'Compare this artifact with your enrolled fixture' --request-check \
  --revision "$revision" --attach "$work/sample" --wait-seconds 0)
id=$(printf %s "$request" | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["status"]["wait_outcome"]=="pending"; print(r["id"])')
printf 'Pending request %s\n' "$id"
printf '%s\n' 'Bob reconnects. His service can check this fixture for Alice and has no outbound route to her.'
"$bin" --home "$work/bob" serve --check-from alice & pid_b=$!
export DEMO_REVISION="$revision"
a status "$id" --wait-seconds 12 | python3 -c '
import json,os,sys
v=json.load(sys.stdin); e=v["result_at_origin_connector"]["evidence"]
assert v["wait_outcome"]=="reply" and e["matches"] is True and e["revision"]==os.environ["DEMO_REVISION"]
print("MATCH    Alice collected the verdict on the original request.")
print("Revision", e["revision"]); print("SHA-256 ", e["artifact_sha256"])'
printf %s different > "$work/sample"
a ask bob 'Compare the changed sample' --request-check --attach "$work/sample" --revision "$revision" --wait-seconds 8 | python3 -c '
import json,sys
r=json.load(sys.stdin)["status"]; assert r["result_at_origin_connector"]["evidence"]["matches"] is False
print("DIFFERENT    A changed sample returned a negative verdict in the same call.")'
a ask bob 'Compare against a stale revision' --request-check --attach "$work/sample" --revision 0000000000000000000000000000000000000000 --wait-seconds 8 | python3 -c '
import json,sys
e=json.load(sys.stdin)["status"]["result_at_origin_connector"]["evidence"]; assert e["outcome"]=="unavailable" and "matches" not in e
print("UNAVAILABLE  Bob withheld the verdict for a stale revision.")'
