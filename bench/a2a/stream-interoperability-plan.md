# A2A streaming between independent implementations

Use the official JavaScript SDK 1.3.0 JSON-RPC client on a Mac against the Rust gateway. Pin the A2A protocol to v1.0.1 and the advertised wire version to 1.0. Register the scenarios before evaluating. The legacy gateway at 95fda48 advertises streaming disabled. Scope this check to the text task lifecycle.

1. Start a task using SendStreamingMessage and subscribe using a second SDK client. Both must see a submitted task with the same identifiers as their first event. Temporarily suspend only their own test gateway after these events. Through an independent gateway over the same SQLite profile, let a worker ask a question, accept a continuation, and complete the new turn. Restore the first gateway. Both original streams must still deliver the original question and end at that interruption, with no artifact from the later turn.
2. Subscribe to the later turn while it is pending. Require the correct task and context on every event, the actual artifact before the completed status, end of stream, and agreement with an independent GetTask. Subscribe to the completed task and require a protocol error. Exact replay of the initial streaming message must recover its durable task without dispatching another request.
3. Submit a fresh task, then revoke the pairing while its subscription is open. Require an error and closure without any newly delivered task information. Verify independent credentials cannot attach to a task.
4. Hold enough legitimate subscriptions to fill the gateway's stream budget. Require further streaming work to return backpressure before queueing a new message, ordinary reads to remain available, and a freed stream slot to be reusable after client disconnect.

Local process suspension fixes the interleaving in scenario one. These are protocol behavior and resource management checks. They do not measure WAN performance or full A2A conformance.
