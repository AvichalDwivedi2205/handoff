// Independent Linux application using the official A2A handler and persistent task store.
import { randomBytes, randomUUID, timingSafeEqual } from "node:crypto";
import express from "express";
import Database from "better-sqlite3";
import { Kysely, SqliteDialect } from "kysely";
import { AgentCard, Task } from "@a2a-js/sdk";
import { AgentEvent, DefaultRequestHandler } from "@a2a-js/sdk/server";
import { DatabaseTaskStore } from "@a2a-js/sdk/server/database";
import { agentCardHandler, jsonRpcHandler, UserBuilder } from "@a2a-js/sdk/server/express";

const [folder, port, mode] = process.argv.slice(2);
const db = new Database(folder + "/application.db");
db.pragma("synchronous=FULL");
db.exec(`CREATE TABLE IF NOT EXISTS records(
  task TEXT PRIMARY KEY, context TEXT NOT NULL, tag TEXT NOT NULL, amber TEXT NOT NULL, teal TEXT NOT NULL,
  selected TEXT, answer TEXT, declined INTEGER NOT NULL DEFAULT 0, model_calls INTEGER NOT NULL DEFAULT 0);
  CREATE TABLE IF NOT EXISTS selections(task TEXT PRIMARY KEY, value TEXT NOT NULL);`);
const scheduling = mode === "--application-binding"
  ? (await import("./sdk_question_guard.mjs")).guardedScheduling(db) : null;
const sdk = new Database(folder + "/tasks.db");
sdk.pragma("synchronous=FULL");
const store = new DatabaseTaskStore(new Kysely({dialect:new SqliteDialect({database:sdk})}));
const choose = db.transaction((task, choice, answer) => {
  db.prepare("INSERT INTO selections VALUES(?,?)").run(task, answer);
  db.prepare("UPDATE records SET selected=?,answer=? WHERE task=?").run(choice,answer,task);
});
const executor = {
  async execute(context, events) {
    const id = context.taskId, cid = context.contextId, message = context.userMessage;
    const text = message.parts[0]?.content?.value;
    function finish(state, note, answer) {
      const status = {state};
      if (note) status.message = {messageId:randomUUID(), role:"ROLE_AGENT",taskId:id,contextId:cid,parts:[{text:note}]};
      if (scheduling && state === "TASK_STATE_INPUT_REQUIRED") scheduling.open(id,cid,status.message.messageId);
      const task = {id,contextId:cid,status};
      if (answer) task.artifacts = [{artifactId:id,parts:[{text:answer}]}];
      events.publish(AgentEvent.task(Task.fromJSON(task)));
      events.finished();
    }
    // The SDK assigns taskId on the first message too. An existing task identifies a continuation.
    if (!context.task) {
      const tag = /^record-([0-9a-f]{16})$/.exec(text)?.[1];
      if (!tag) return finish("TASK_STATE_FAILED","Unknown initial request.");
      db.prepare("INSERT INTO records(task,context,tag,amber,teal) VALUES(?,?,?,?,?)")
        .run(id,cid,tag,randomBytes(12).toString("hex"),randomBytes(12).toString("hex"));
      return finish("TASK_STATE_INPUT_REQUIRED",`Choose amber or teal for ${tag}.`);
    }
    const record = db.prepare("SELECT * FROM records WHERE task=? AND context=?").get(id,cid);
    if (!record || record.declined || record.selected) return finish("TASK_STATE_FAILED","Task unavailable.");
    if (text === "decline") {
      db.prepare("UPDATE records SET declined=1 WHERE task=?").run(id);
      return finish("TASK_STATE_CANCELED","Canceled without selecting a record.");
    }
    if (text !== "amber" && text !== "teal") return finish("TASK_STATE_INPUT_REQUIRED",`Choose amber or teal for ${record.tag}.`);
    db.prepare("UPDATE records SET model_calls=model_calls+1 WHERE task=?").run(id);
    const response = await fetch("http://127.0.0.1:11434/api/chat",{method:"POST",
      headers:{"Content-Type":"application/json"},signal:AbortSignal.timeout(45000),
      body:JSON.stringify({model:"qwen2.5:14b-instruct",stream:false,options:{temperature:0,num_predict:80},
        messages:[{role:"user",content:`amber = ${record.amber}\nteal = ${record.teal}\nReturn only the exact value of ${text}.`}]})});
    const answer = response.ok ? (await response.json()).message?.content?.trim() : null;
    if (answer !== record[text]) return finish("TASK_STATE_FAILED","Lookup did not match the selected record.");
    choose.immediate(id,text,answer);
    finish("TASK_STATE_COMPLETED",null,answer);
  }
};

const app = express();
const expected = Buffer.from("Bearer "+process.env.HANDOFF_A2A_TOKEN);
app.use((req,res,next) => {
  const supplied = Buffer.from(req.get("authorization") ?? "");
  if (expected.length === supplied.length && timingSafeEqual(expected,supplied)) next();
  else res.sendStatus(401);
});
const server = app.listen(Number(port),"127.0.0.1",() => {
  const base = "http://127.0.0.1:"+server.address().port;
  const card = AgentCard.fromJSON({name:"Record selection",version:"1",description:"Choose a remote record",
    supportedInterfaces:[{url:base+"/a2a",protocolBinding:"JSONRPC",protocolVersion:"1.0"}],
    capabilities:{},defaultInputModes:["text/plain"],defaultOutputModes:["text/plain"],
    skills:[{id:"record",name:"Select record",description:"Return the selected record after a decision",tags:["lookup"]}]});
  const Handler = scheduling?.Handler ?? DefaultRequestHandler;
  const handler=new Handler(card,store,executor);
  app.use("/.well-known/agent-card.json",agentCardHandler({agentCardProvider:handler}));
  app.use("/a2a",jsonRpcHandler({requestHandler:handler,userBuilder:UserBuilder.noAuthentication}));
  console.log(server.address().port);
});
