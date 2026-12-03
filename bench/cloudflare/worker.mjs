import { Think, action } from "@cloudflare/think";
import { getAgentByName } from "agents";
import { z } from "zod";

const inputSchema = z.object({ question: z.enum(["q1", "q2"]), choice: z.enum(["amber", "teal"]) });

// Deterministic AI SDK provider, modeled on Cloudflare's actions-public fixture.
// Only the provider is replaced. Think creates the tools, turns and approvals.
const model = {
  specificationVersion: "v4", provider: "fixture", modelId: "selection", supportedUrls: {},
  doGenerate() { throw new Error("Fixture expects streaming"); },
  async doStream({prompt}) {
    const last = prompt.at(-1);
    const match = last.role === "user" && JSON.stringify(last.content).match(/select (q[12]) (amber|teal)/);
    return {stream: new ReadableStream({start(c) {
      c.enqueue({type: "stream-start", warnings: []});
      if (match) {
        const input = {question: match[1], choice: match[2]};
        c.enqueue({type: "tool-call", toolCallId: crypto.randomUUID(), toolName: "record", input: JSON.stringify(input)});
      } else {
        c.enqueue({type: "text-start", id: "answer"});
        c.enqueue({type: "text-delta", id: "answer", delta: "Acknowledged."});
        c.enqueue({type: "text-end", id: "answer"});
      }
      c.enqueue({type: "finish", finishReason: {unified: match ? "tool-calls" : "stop", raw: undefined},
        usage: {inputTokens: {total: 1, noCache: 1, cacheRead: 0, cacheWrite: 0},
          outputTokens: {total: 1, text: 1, reasoning: 0}}});
      c.close();
    }})};
  }
};

export class Selection extends Think {
  getModel() { return model; }

  getActions() {
    return {record: action({
      description: "Record one approved choice for this task",
      kind: "durable-pause", approval: true, inputSchema,
      // The DO is task-scoped. Distinct question generations are distinct decisions.
      idempotencyKey: ({input}) => "decision:" + input.question,
      execute: (input) => this.recordChoice(input)
    })};
  }

  initialize(guarded) {
    const db = this.ctx.storage.sql;
    db.exec("CREATE TABLE control (question TEXT NOT NULL, guarded INTEGER NOT NULL, prompt TEXT NOT NULL)");
    db.exec("CREATE TABLE body_entries (question TEXT NOT NULL, choice TEXT NOT NULL)");
    db.exec("CREATE TABLE selection (slot INTEGER PRIMARY KEY CHECK(slot=1), question TEXT NOT NULL, choice TEXT NOT NULL, receipt TEXT NOT NULL)");
    db.exec("INSERT INTO control VALUES ('q1', ?, 'Choose amber or teal.')", Number(guarded));
    return this.inspectState();
  }

  advance() {
    this.ctx.storage.sql.exec("UPDATE control SET question='q2' WHERE question='q1'");
    return this.inspectState();
  }

  recordChoice({question, choice}) {
    const db = this.ctx.storage.sql;
    return this.ctx.storage.transactionSync(() => {
      db.exec("INSERT INTO body_entries VALUES (?, ?)", question, choice);
      const state = db.exec("SELECT * FROM control").one();
      if (state.guarded && state.question !== question) return {outcome: "stale"};
      db.exec("INSERT OR IGNORE INTO selection VALUES (1, ?, ?, ?)", question, choice, crypto.randomUUID());
      return db.exec("SELECT question,choice,receipt FROM selection").one();
    });
  }

  inspectState() {
    const db = this.ctx.storage.sql;
    return {control: db.exec("SELECT question,prompt FROM control").one(),
      body: db.exec("SELECT question,choice FROM body_entries ORDER BY rowid").toArray(),
      rows: db.exec("SELECT question,choice,receipt FROM selection").toArray()};
  }

  async parkChoice(input) {
    inputSchema.parse(input);
    let error;
    await this.chat("select " + input.question + " " + input.choice, {
      onStart() {}, onEvent() {}, onDone() {}, onError(e) { error = String(e); }
    });
    if (error) throw new Error(error);
    return this.pendingApprovals();
  }
}

export default {async fetch(request, env) {
  if (request.method === "GET") return new Response("local ready");
  try {
    const {name, op, arg} = await request.json();
    const agent = await getAgentByName(env.Selection, name);
    switch (op) {
      case "init": return Response.json(await agent.initialize(arg));
      case "advance": return Response.json(await agent.advance());
      case "park": return Response.json(await agent.parkChoice(arg));
      case "approve": return Response.json(await agent.approveExecution(arg));
      case "reject": return Response.json(await agent.rejectExecution(arg, "fixture declined", {autoContinue: false}));
      case "state": return Response.json(await agent.inspectState());
      case "pending": return Response.json(await agent.pendingApprovals());
      default: return new Response("Unknown fixture operation", {status: 400});
    }
  } catch (e) {return new Response(String(e), {status: 500});}
}};
