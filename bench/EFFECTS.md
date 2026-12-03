# What happens when the worker saves a ticket and dies before replying?

A retry can give the caller a valid-looking ticket ID while creating a second ticket. Across two development runs, plain retries wrote **64 tickets for 32 requests** at this failure boundary. Handoff's SQLite adapter wrote **32 tickets and returned all 32 original IDs**. Application-specific SQLite uniqueness and receipt readback also returned all 32 original IDs with one write per request. All three handlers used the same Handoff transport.

![Number of tickets committed for 32 requests per handler](effect-crash.png)

## What was counted

A physical Mac and a physical Linux server each took turns as the origin and the receiver. Each request asked for one ticket. The receiver generated an unpredictable ID and wrote it to a separate application database. In three of the four conditions a child process killed itself with SIGKILL at the prescribed line. The supervisor verified its actual exit code. A fresh process checked claim status, then took over if needed. Host machines, transport daemons and storage stayed up. The origin had to receive a reply correlated to that request with the ID of the first committed ticket. An independent read-only connection counted tickets before and after replacement. The first ID came from that application read, independently of the answer reported by Handoff.

Each entry below shows **one committed ticket and the original ID at the origin / assignments** across the two runs. Each run alone produced exactly half of each numerator and denominator. Each handler received eight requests per direction per condition in each run. Both directions exhibited the same failure.

| Worker death boundary | Plain retry | Application-native unique key | Handoff SQLite adapter |
| --- | ---: | ---: | ---: |
| Healthy | 32/32 | 32/32 | 32/32 |
| After insert, before application commit | 32/32 | 32/32 | 32/32 |
| After application commit, before Handoff completion | **0/32** | **32/32** | **32/32** |
| After Handoff completion, before supervisor acknowledgement | 32/32 | 32/32 | 32/32 |
| All four conditions | 96/128 | 128/128 | 128/128 |

The corrected build completed 384 assigned requests, with 288 actual worker deaths. Each of the two seeded runs used fresh profiles, application databases, ticket IDs and request IDs on the same pair of machines. Local Python was 3.12.15 and remote Python was 3.10.12. The registered retain-or-investigate criterion passed in each run. During bring-up, the earlier helper failed on Python 3.10 when resetting the SQLite authorizer. Twelve requests had been dispatched in that first group when the driver stopped. Individual outcomes from that earlier build were unavailable. The corrected driver persists assignments before dispatch. [Decision rule](effect-plan.md) · [Individual results, build digests and bring-up note](effect-results.json.gz) · [Controller](effect_crash.py) · [Worker and independent observers](effect_fixture.py)

## Why it works

The receiver supplies a stable idempotency key for a request from a particular sender to a particular receiving profile. A replacement worker receives the same key with its new lease. The helper uses one transaction in the application's SQLite database to run the handler and persist its exact answer. A crash before the commit leaves the work available to retry. A crash after the commit lets another worker return the stored answer. The ordinary retry handler reran its insert and returned the new row's ID. The application-native control already enforced a unique key on its ticket table and read the existing row. [SQLite atomic commit](https://www.sqlite.org/atomiccommit.html) · [AWS on request identity and atomic idempotency records](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/)

This is a reusable integration for callbacks whose writes share one on-disk SQLite transaction. These tests cover process death on one device pair, three specified boundaries and one synthetic application. They provide no estimate of field crash frequency or of the overhead on healthy traffic. Writes in other databases and remote APIs need their own durability and idempotency contract. Operator effort, time to integrate and performance against independent products remain separate measurements. [Use the worker adapter](../adapters/README.md#write-to-an-application-sqlite-database-once) · [Held-out deployment metric](../handoff-metrics-v1.md)

## What a user saw in a real Codex conversation

On the Mac, a resumed Codex CLI 0.172.0 turn using `gpt-6.2-sol` called the ordinary Handoff MCP ask tool. The deterministic Linux worker created a ticket, committed it, then died before calling Handoff completion. A different worker recovered the assignment. Codex had to report the original ID in its final message within 120 seconds. A direct read of the Linux database checked it. Each of three fresh Codex threads ran all three handlers with rotated order. The model saw only its assigned request and the returned ID.

| Handler | Original ID in same Codex thread and one Linux ticket | Linux tickets created | Median seconds to final Codex output |
| --- | ---: | ---: | ---: |
| Plain retry | 0/3 | 6 | 11.51 |
| Application-native unique key | 3/3 | 3 | 10.70 |
| Handoff SQLite adapter | 3/3 | 3 | 12.89 |

All nine measured turns received a correlated answer from one MCP call. Plain retries surfaced the new ID each time. The latency column counts every observed final, including the three incorrect ones. With three instances per handler, timing differences have little interpretive value. Machine pairing, model session creation and permissions were warm before each timed turn. Each block reused one thread across handlers. This test exercised a real model at the origin and no model on the receiver.

An earlier nine-assignment setup cohort failed before exercising any handler. The test driver supplied a Mac-only project path when initializing the Linux profile. All nine setup failures remain in the published record in a separate cohort. The corrected driver binds the Codex thread only on the Mac. [Native test plan](effect-native-plan.md) · [Both native-session cohorts and token usage](effect-native-results.json) · [Native controller](effect_native.py)

## Reproduce

Build the locked revision on each device and put the Linux binary at the absolute path passed to the controller, or install it at `~/.local/bin/handoff`. The controller uses Python 3.10+, a trusted OpenSSH alias with bidirectional Unix socket forwarding and temporary application data in both directions. It stages the Python helper for each run and removes the temporary profiles on exit. Use a different path for each result. The primary and replication seeds change within-block order.

```sh
cargo build --release --locked
python3 tests/sqlite_effect.py
python3 bench/effect_crash.py TRUSTED_ALIAS --seed 49611 --output /tmp/effect-primary.json
python3 bench/effect_crash.py TRUSTED_ALIAS --seed 82739 --output /tmp/effect-replication.json
uv run --with matplotlib python bench/effect_card.py
```

To repeat the native check, install and authenticate Codex on the Mac. This command starts three disposable threads and makes live model calls. The Linux receiver uses Python and Handoff.

```sh
python3 bench/effect_native.py TRUSTED_ALIAS --model gpt-6.2-sol --output /tmp/effect-native.json
```
