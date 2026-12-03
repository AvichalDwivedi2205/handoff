// Single-principal benchmark adapter for the official A2A JS SDK.
// The Python worker uses the same digest and stdio exchanges as the Rust arms.
import { EventEmitter } from "node:events";
import { createInterface } from "node:readline";
import { AgentEvent } from "@a2a-js/sdk/server";
import { Task } from "@a2a-js/sdk";

function task(row) {
  const done = row.answer !== null;
  return Task.fromJSON({id: row.id, contextId: row.context_id,
    status: {state: done ? "TASK_STATE_COMPLETED" : "TASK_STATE_SUBMITTED"},
    artifacts: done ? [{artifactId: row.id, parts: [{text: row.answer}]}] : []});
}

export async function leasedExecutor(db, store, leaseMs) {
  db.exec(`CREATE TABLE IF NOT EXISTS benchmark_jobs (
    id TEXT PRIMARY KEY, context_id TEXT NOT NULL, owner TEXT NOT NULL, goal TEXT NOT NULL,
    claim TEXT UNIQUE, expiry INTEGER NOT NULL DEFAULT 0, answer TEXT);
    CREATE INDEX IF NOT EXISTS benchmark_pending ON benchmark_jobs(expiry) WHERE answer IS NULL`);
  const live = new Map();
  const wake = new EventEmitter();
  const save = row => store.save(task(row), {user: {userName: row.owner}});
  // Repair a crash between committing a job and publishing its SDK task event.
  for (const row of db.prepare("SELECT * FROM benchmark_jobs").all()) await save(row);
  const byClaim = db.prepare("SELECT * FROM benchmark_jobs WHERE claim=?");
  const next = db.prepare("SELECT id FROM benchmark_jobs WHERE answer IS NULL AND expiry<=? ORDER BY rowid LIMIT 1");
  const hold = db.prepare("UPDATE benchmark_jobs SET claim=?,expiry=? WHERE id=?");
  const finish = db.prepare("UPDATE benchmark_jobs SET answer=? WHERE id=?");
  const put = db.prepare("INSERT INTO benchmark_jobs(id,context_id,owner,goal) VALUES(?,?,?,?)");
  const take = db.transaction((key, now) => {
    let row = byClaim.get(key);
    if (!row) {
      const job = next.get(now);
      if (!job) return null;
      hold.run(key, now + leaseMs, job.id);
      row = byClaim.get(key);
    }
    return {state: row.answer !== null ? "completed" : row.expiry <= now ? "expired" : "held",
      claim_id: key, request_id: row.id, message: {goal: row.goal}};
  });
  async function claim(args) {
    const until = Date.now() + args.wait_seconds * 1000;
    for (;;) {
      const result = take.immediate(args.claim_id, Date.now());
      if (result) return result;
      const left = until - Date.now();
      if (left <= 0) return {state: "empty"};
      await new Promise(resolve => {
        const resume = () => { clearTimeout(timer); wake.off("work", resume); resolve(); };
        const timer = setTimeout(resume, Math.min(150, left));
        wake.once("work", resume);
      });
    }
  }
  const complete = db.transaction(args => {
    const row = byClaim.get(args.claim_id);
    if (!row || (row.answer === null && row.expiry <= Date.now())) throw Error("lease expired");
    if (row.answer !== null && row.answer !== args.answer) throw Error("conflicting answer");
    if (row.answer === null) finish.run(args.answer, row.id);
    return {...row, answer: args.answer};
  });
  async function respond(line) {
    const q = JSON.parse(line);
    if (q.id === undefined) return;
    let result;
    if (q.method === "initialize") result = {protocolVersion:"2025-11-25",capabilities:{tools:{}},serverInfo:{name:"benchmark worker",version:"1"}};
    else {
      try {
        let data;
        if (q.params.name === "handoff_claim") data = await claim(q.params.arguments);
        else if (q.params.name === "handoff_complete") {
          const row = complete.immediate(q.params.arguments);
          const resolve = live.get(row.id);
          if (resolve) resolve(row);
          else await save(row);
          data = {state:"completed", claim_id:q.params.arguments.claim_id};
        } else throw Error("unsupported benchmark operation");
        result = {content:[{type:"text",text:JSON.stringify(data)}]};
      } catch (e) {
        result = {isError:true,content:[{type:"text",text:String(e)}]};
      }
    }
    process.stdout.write(JSON.stringify({jsonrpc:"2.0",id:q.id,result})+"\n");
  }
  createInterface({input:process.stdin}).on("line", line => {
    respond(line).catch(err => { console.error(err); process.exit(1); });
  });
  return {async execute(context, events) {
    const row = {id:context.taskId, context_id:context.contextId, owner:context.context.user?.userName || "unknown",
      goal:context.userMessage.parts[0].content.value, answer:null};
    put.run(row.id, row.context_id, row.owner, row.goal);
    const finished = new Promise(resolve => live.set(row.id, resolve));
    try {
      events.publish(AgentEvent.task(task(row)));
      wake.emit("work");
      events.publish(AgentEvent.task(task(await finished)));
      events.finished();
    } finally { live.delete(row.id); }
  }};
}
