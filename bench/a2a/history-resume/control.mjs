import { randomUUID, timingSafeEqual } from "node:crypto";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import express from "express";
import Database from "better-sqlite3";
import { Kysely, SqliteDialect } from "kysely";
import { AgentCard, Task, Message } from "@a2a-js/sdk";
import { AgentEvent, DefaultRequestHandler } from "@a2a-js/sdk/server";
import { DatabaseTaskStore } from "@a2a-js/sdk/server/database";
import { agentCardHandler, jsonRpcHandler, UserBuilder } from "@a2a-js/sdk/server/express";

const [folder, port] = process.argv.slice(2);
const db = new Database(folder + "/tasks.db");
const store = new DatabaseTaskStore(new Kysely({ dialect: new SqliteDialect({database: db}) }));
const executor = {
  async execute(context, events) {
    const {taskId, contextId, userMessage, task} = context;
    const operation = spawnSync("python3", [fileURLToPath(new URL("./application.py", import.meta.url)), folder, "execute"], {
      input: JSON.stringify({task: taskId, text: userMessage.parts[0].content.value, continued: Boolean(task)}),
      encoding: "utf8", timeout: 3000
    });
    if (operation.status !== 0) throw Error("destination operation failed");
    const value = JSON.parse(operation.stdout);
    const snapshot = {id: taskId, contextId, status: {state: task ? "TASK_STATE_COMPLETED" : "TASK_STATE_INPUT_REQUIRED"}};
    if (!task) {
      const question = {messageId: randomUUID(), role: "ROLE_AGENT", taskId, contextId, parts: [{text:value.answer}]};
      snapshot.status.message = question;
      snapshot.history = [Message.toJSON(userMessage), question];
    } else {
      snapshot.artifacts = [{artifactId: taskId, parts:[{text:value.answer}]}];
      // The official handler appended this user turn to the stored task before calling us.
    }
    events.publish(AgentEvent.task(Task.fromJSON(snapshot)));
    events.finished();
  }
};
const app = express();
const expected = Buffer.from("Bearer " + process.env.HANDOFF_A2A_TOKEN);
app.use((req,res,next) => {
  const got = Buffer.from(req.get("Authorization") ?? "");
  if (expected.length === got.length && timingSafeEqual(expected,got)) next(); else res.sendStatus(401);
});
const server = app.listen(Number(port),"127.0.0.1",() => {
  const base = "http://127.0.0.1:" + server.address().port;
  const card = AgentCard.fromJSON({name:"Resume",version:"1.0",description:"Select a value",capabilities:{},
    supportedInterfaces:[{url:base+"/a2a",protocolBinding:"JSONRPC",protocolVersion:"1.0"}],
    defaultInputModes:["text/plain"],defaultOutputModes:["text/plain"],
    skills:[{id:"choose",name:"Choose a record",description:"Choose amber or teal",tags:["lookup"]}]});
  const handler = new DefaultRequestHandler(card,store,executor);
  app.use("/.well-known/agent-card.json",agentCardHandler({agentCardProvider:handler}));
  app.use("/a2a",jsonRpcHandler({requestHandler:handler,userBuilder:UserBuilder.noAuthentication}));
  console.log(server.address().port);
});
