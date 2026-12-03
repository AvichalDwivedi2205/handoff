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

## Reproduce

Build the locked revision on each device and put the Linux binary at the absolute path passed to the controller, or install it at `~/.local/bin/handoff`. The controller uses Python 3.10+, a trusted OpenSSH alias with bidirectional Unix socket forwarding and temporary application data in both directions. It stages the Python helper for each run and removes the temporary profiles on exit. Use a different path for each result. The primary and replication seeds change within-block order.

```sh
cargo build --release --locked
python3 tests/sqlite_effect.py
python3 bench/effect_crash.py TRUSTED_ALIAS --seed 49611 --output /tmp/effect-primary.json
python3 bench/effect_crash.py TRUSTED_ALIAS --seed 82739 --output /tmp/effect-replication.json
uv run --with matplotlib python bench/effect_card.py
```
