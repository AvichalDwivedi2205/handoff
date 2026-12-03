# Ask the caller to choose

Register a second stdio MCP server using `uv run --script /absolute/path/to/adapters/remote_picker.py`. Give it the same `HANDOFF_AGENT_URL` and bearer credential as the [portable bridge](README.md#connect-an-mcp-host-to-any-supported-a2a-endpoint). Its one tool, `a2a_pick`, reads a pending A2A task and requests a local form. It makes only `GetTask` calls to the destination.

Call the tool after receiving `TASK_STATE_INPUT_REQUIRED` with one text question. Pass the caller's own list of two to sixteen distinct, non-sensitive options. For example:

```json
{"task_id":"<A2A task>","context_id":"<A2A context>","choices":["amber","teal"]}
```

An MCP host with form elicitation on revision 2026-07-28 can display the question with a single required choice field. The host controls presentation and may use an automated handler. A returned action records what the host reported. Applications requiring a person's decision must present the form to that person in their host. Supply options from the application's own policy because the A2A text is supplied by the remote agent. The picker checks the IDs and current question again when the host returns its response. If the picker process restarts or the form expires, reopen the task to obtain a fresh form. [MCP elicitation](https://modelcontextprotocol.io/specification/2026-07-28/client/elicitation)

| Host action | Result and caller behavior |
| --- | --- |
| `accept` | Returns `choice`, `task_id`, `context_id` and `question_id`. To submit it, call the bridge's `a2a_ask` with the given choice and IDs and a fresh, saved `message_id`. For a gateway advertising the question-binding extension, also pass `expected_question_id` equal to `question_id`. |
| `decline` or `cancel` | Returns the action and three IDs. The remote task continues waiting. An application may collect another decision later. |
| `unsupported` | Returns the action and three IDs. Relay the question and collect the answer in the existing conversation. |

The form returns a local decision. A separate submission can race with another caller moving the task forward. [Question-bound submissions](../extensions/question-binding-v1.md)
