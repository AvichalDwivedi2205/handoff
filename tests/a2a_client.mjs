// Run from a directory containing @a2a-js/sdk, or through interop.py.
import { ClientFactory, JsonRpcTransportFactory } from "@a2a-js/sdk/client";
import { SendMessageRequest, GetTaskRequest, Task } from "@a2a-js/sdk";

const [base, operation, id] = process.argv.slice(2);
const origin = new URL(base).origin;
const authorizedFetch = (url, options = {}) => {
  if (new URL(url).origin !== origin) throw Error("Unexpected agent origin");
  const headers = new Headers(options.headers);
  headers.set("Authorization", "Bearer " + process.env.HANDOFF_A2A_TOKEN);
  return fetch(url, { ...options, headers, redirect: "error" });
};
const factory = new ClientFactory({transports: [new JsonRpcTransportFactory({fetchImpl: authorizedFetch})]});
const client = await factory.createFromUrl(base);
const result = operation === "get"
  ? await client.getTask(GetTaskRequest.fromJSON({id}))
  : await client.sendMessage(SendMessageRequest.fromJSON({
      message: {messageId: id, role: "ROLE_USER", parts: [{text: "Return the receiver's test ticket."}]},
      configuration: {returnImmediately: operation === "submit"}
    }));
console.log(JSON.stringify(Task.toJSON(result)));
