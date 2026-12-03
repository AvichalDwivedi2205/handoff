# Handoff question binding v1

A recipient can ask several questions on one A2A task. A client that needs to answer a particular question can include the ID of the question it displayed. The server accepts the answer only while that question is open. Two clients can use this condition with the same task and credential. Each answer still needs its own message ID.

The extension URI is `https://github.com/AvichalDwivedi2205/handoff/blob/main/extensions/question-binding-v1.md`. An agent implementing this extension MUST advertise the URI in `capabilities.extensions` with `required: false`. This version defines no AgentCard extension parameters. Breaking changes require a new URI. This project-defined extension uses the standard A2A extension negotiation mechanism. [A2A extension negotiation](https://a2a-protocol.org/latest/topics/extensions/)

The mechanism uses optimistic concurrency control. HTTP's `If-Match` already uses a validator to prevent a client acting on an outdated representation. Here the caller names the specific A2A question it displayed, even when successive questions on a JSON-RPC endpoint share identical text, task and context. [HTTP conditional request semantics](https://www.rfc-editor.org/rfc/rfc9110.html#section-13.1.1)

## Send an answer

1. Discover the URI on the endpoint's AgentCard. Authenticated clients that require question binding MUST stop if it is absent. Use an authenticated transport to a trusted agent.
2. Retain the `status.message.messageId` of the `TASK_STATE_INPUT_REQUIRED` question actually displayed. A client MAY issue a read-only `GetTask` with an `A2A-Extensions` header containing the URI to confirm activation. A refreshed task MUST NOT silently substitute the ID of a newer question for the displayed one.
3. Use `SendMessage` or `SendStreamingMessage` with the URI in the comma-separated `A2A-Extensions` header and send the answer on its original `message.taskId`. Set `message.metadata[URI]` to an object with one field, `expectedQuestionMessageId`, containing that nonblank opaque string (up to 512 UTF-8 bytes). The client MAY also list the URI in `message.extensions`. It MUST use a fresh `messageId` for a new answer and reuse the identical message for a retry.
4. The server MUST echo the activated URI in its `A2A-Extensions` response header for an activated `GetTask`, `SendMessage`, `SubscribeToTask`, or `SendStreamingMessage`. A client requiring the condition MUST verify the echo. If the response or echo is lost, delivery may have occurred. Reconcile against the task or retry the identical guarded message through the trusted endpoint. Do not automatically send an unconditional answer.

A short example for an already-discovered agent uses the full extension URI as the metadata key.

```json
{
  "messageId": "answer-21",
  "taskId": "task-4",
  "contextId": "conversation-3",
  "role": "ROLE_USER",
  "parts": [{"text":"Thursday"}],
  "metadata": {
    "https://github.com/AvichalDwivedi2205/handoff/blob/main/extensions/question-binding-v1.md": {
      "expectedQuestionMessageId": "question-17"
    }
  }
}
```

## Server behavior

For a negotiated `SendMessage` or `SendStreamingMessage`, the server MUST require both a task ID and the binding object. A request that declares the binding metadata or lists this extension in `message.extensions` without HTTP activation MUST fail. Handoff returns JSON-RPC `-32602` for invalid or unnegotiated bindings. A caller lacking access to a named task receives the ordinary task-not-found error.

For a fresh message, the server MUST compare the supplied question ID against the open task's current agent question within the same atomic operation that enqueues the answer. An absent open question or mismatched ID MUST reject the operation without enqueuing an answer. Handoff returns `-32004` for those conflicts. After a conflict, surface the current task to the requester before sending any new answer.

An exact replay of a previously accepted message MUST return the current task without enqueueing it again, even if the task has since advanced. The server MUST reject a reused message ID with changed content, including a changed guard. Unconditional stock clients may still advance the task. The guard applies to each participating write and grants no additional access.
