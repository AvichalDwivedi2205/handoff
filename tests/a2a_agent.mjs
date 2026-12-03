// A third-party service built solely with the official JavaScript A2A SDK.
import express from "express";
import { randomUUID } from "node:crypto";
import { AgentCard, Message } from "@a2a-js/sdk";
import { AgentEvent, DefaultRequestHandler, InMemoryTaskStore } from "@a2a-js/sdk/server";
import { agentCardHandler, restHandler, UserBuilder } from "@a2a-js/sdk/server/express";

const app = express();
const server = app.listen(0, "127.0.0.1", () => {
  const base = "http://127.0.0.1:" + server.address().port;
  const card = AgentCard.fromJSON({
    name: "Independent echo", version: "1", description: "Returns the supplied challenge.",
    supportedInterfaces: [{url: base, protocolBinding: "HTTP+JSON", protocolVersion: "1.0"}],
    capabilities: {}, defaultInputModes: ["text/plain"], defaultOutputModes: ["text/plain"],
    skills: [{id: "echo", name: "Echo", description: "Echo a challenge", tags: ["test"]}]
  });
  const executor = {
    async execute(context, events) {
      const text = context.userMessage.parts[0].content.value;
      const response = Message.fromJSON({messageId: randomUUID(), contextId: context.contextId,
        role: "ROLE_AGENT", parts: [{text: "Independent agent received " + text}]});
      events.publish(AgentEvent.message(response));
      events.finished();
    }
  };
  const handler = new DefaultRequestHandler(card, new InMemoryTaskStore(), executor);
  app.use("/.well-known/agent-card.json", agentCardHandler({agentCardProvider: handler}));
  app.use(restHandler({requestHandler: handler, userBuilder: UserBuilder.noAuthentication}));
  console.log(base);
});
