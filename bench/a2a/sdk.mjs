import { createHash, timingSafeEqual } from "node:crypto";
import express from "express";
import { access, writeFile } from "node:fs/promises";
import { setTimeout as sleep } from "node:timers/promises";
import Database from "better-sqlite3";
import { Kysely, SqliteDialect } from "kysely";
import { AgentCard, Task } from "@a2a-js/sdk";
import { AgentEvent, DefaultRequestHandler, InMemoryTaskStore } from "@a2a-js/sdk/server";
import { DatabaseTaskStore } from "@a2a-js/sdk/server/database";
import { agentCardHandler, jsonRpcHandler, UserBuilder } from "@a2a-js/sdk/server/express";

const [file, mode] = process.argv.slice(2);
let external;
let store;
if (file) {
  const db = new Database(file);
  db.pragma("journal_mode = WAL");
  db.pragma("synchronous = FULL");
  store = new DatabaseTaskStore(new Kysely({dialect: new SqliteDialect({database: db})}));
  if (mode === "leased") {
    const {leasedExecutor} = await import("./sdk_jobs.mjs");
    const leaseMs = Number(process.env.BENCH_WORKER_LEASE_MS ?? (process.env.DIGEST_BENCH_GATE ? 2000 : 30000));
    if (!Number.isSafeInteger(leaseMs) || leaseMs < 1) throw Error("Invalid benchmark lease duration");
    external = await leasedExecutor(db, store, leaseMs);
  }
} else {
  store = new InMemoryTaskStore();
}

const app = express();
const key = Buffer.from("Bearer " + process.env.HANDOFF_A2A_TOKEN);
app.use((request, response, next) => {
  const token = Buffer.from(request.get("authorization") || "");
  if (token.length === key.length && timingSafeEqual(token, key)) next();
  else response.sendStatus(401);
});
const server = app.listen(0, "127.0.0.1", () => {
  const url = "http://127.0.0.1:" + server.address().port + "/a2a";
  const card = AgentCard.fromJSON({name: "Digest", version: "1", description: "Hash text",
    supportedInterfaces: [{url, protocolBinding: "JSONRPC", protocolVersion: "1.0"}],
    capabilities: {}, defaultInputModes: ["text/plain"], defaultOutputModes: ["text/plain"],
    skills: [{id: "hash", name: "Digest", description: "Hash text", tags: ["benchmark"]}]});
  const executor = {
    async execute(context, events) {
      const value = context.userMessage.parts[0].content.value;
      const gate = process.env.DIGEST_BENCH_GATE;
      if (gate) {
        events.publish(AgentEvent.task(Task.fromJSON({id: context.taskId, contextId: context.contextId,
          status: {state: "TASK_STATE_SUBMITTED"}})));
        await writeFile(gate + ".started", "");
        while (true) {
          try { await access(gate); break; }
          catch (error) { if (error.code !== "ENOENT") throw error; }
          await sleep(10);
        }
      }
      const answer = createHash("sha256").update(value).digest("hex");
      const task = Task.fromJSON({id: context.taskId, contextId: context.contextId,
        status: {state: "TASK_STATE_COMPLETED"}, artifacts: [{artifactId: context.taskId, parts: [{text: answer}]}]});
      events.publish(AgentEvent.task(task));
      events.finished();
    }
  };
  const requestHandler = new DefaultRequestHandler(card, store, external ?? executor);
  app.use("/.well-known/agent-card.json", agentCardHandler({agentCardProvider: requestHandler}));
  app.use("/a2a", jsonRpcHandler({requestHandler, userBuilder: UserBuilder.noAuthentication}));
  console.log(url);
});
