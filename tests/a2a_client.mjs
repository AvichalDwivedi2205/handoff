// Run from a directory containing @a2a-js/sdk, or through interop.py.
import { ClientFactory, JsonRpcTransportFactory } from "@a2a-js/sdk/client";
import { SendMessageRequest, GetTaskRequest, SubscribeToTaskRequest, StreamResponse, Task } from "@a2a-js/sdk";

const [base, operation, id, historyLength] = process.argv.slice(2);
const origin = new URL(base).origin;
const authorizedFetch = (url, options = {}) => {
  if (new URL(url).origin !== origin) throw Error("Unexpected agent origin");
  const headers = new Headers(options.headers);
  headers.set("Authorization", "Bearer " + process.env.HANDOFF_A2A_TOKEN);
  return fetch(url, { ...options, headers, redirect: "error" });
};
const factory = new ClientFactory({transports: [new JsonRpcTransportFactory({fetchImpl: authorizedFetch})]});
const client = await factory.createFromUrl(base);
const request = SendMessageRequest.fromJSON({
  message: {messageId: id, role: "ROLE_USER", parts: [{text: "Return the receiver's test ticket."}]},
  configuration: {returnImmediately: operation === "submit", historyLength: historyLength === undefined ? undefined : Number(historyLength)}
});
if (operation === "stream" || operation === "subscribe") {
  try {
    const events = operation === "stream"
      ? client.sendMessageStream(request)
      : client.resubscribeTask(SubscribeToTaskRequest.fromJSON({id}));
    for await (const event of events) console.log(JSON.stringify(StreamResponse.toJSON(event)));
  } catch (error) {
    const code = error.envelopeCode ?? error.cause?.envelopeCode;
    if (code === undefined) throw error;
    console.log(JSON.stringify({error: code}));
  }
} else {
  const result = operation === "get"
    ? await client.getTask(GetTaskRequest.fromJSON({id}))
    : await client.sendMessage(request);
  console.log(JSON.stringify(Task.toJSON(result)));
}
