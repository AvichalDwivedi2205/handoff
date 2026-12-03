# Can a remote owner resume a parked Code Mode approval after a restart?

Use the released Cloudflare Code Mode 0.5.6 with its real DynamicWorkerExecutor, a SQLite-backed Durable Object facet and the portable dependency lock in this directory. Run workerd under local Wrangler on the Mac. An independent Python client on Linux reaches its authenticated loopback listener through a private SSH port forward. This exercises a physical round trip and the published runtime without a hosted account. Decisions and fixed tool code are scripted. There is no model or human in the loop.

Register three assignments before any execution. Each uses a separate Durable Object. A fixed script first calls an ungated lookup that generates and appends a private receipt to an independent application table, then requests approval to return that receipt and commit a choice. Append every actual body invocation, with no application deduplication. Each client must find its own pending approval. All three park before the Mac runtime shuts down. Restart Wrangler and workerd from the same durable state directory, and verify a new runtime process before the owner sends a decision.

| Assignment | Linux decision after restart | Required independent application outcome |
| --- | --- | --- |
| Approve | Approve the original execution | Exactly one lookup and one selection. The same receipt reaches Linux. |
| Approve twice | Approve, then submit the same approval again | The first approval returns the stored receipt. The second cannot append a selection or look up a new receipt. Record the actual second result. |
| Reject | Reject the original execution and sequence | Exactly one earlier lookup and zero selections. Verify the final rejected state and an empty pending list. |

Record each phase, all unsuccessful starts, the client and runtime platform, matching receipt predicates, ledger counts, installed dependency versions and hashes. Use a distinct controller-side state read after park and after the final decision. The three success checks measure the restart boundary after an acknowledged pause. Crashes between an external write and recording the result, live model behavior, cloud deployment and end-to-end rankings have separate evaluation requirements. [Cloudflare durable runtime API](https://developers.cloudflare.com/agents/tools/codemode/durable-runtime/)
