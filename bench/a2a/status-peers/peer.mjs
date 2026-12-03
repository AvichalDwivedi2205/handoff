// Two read paths over the same HTTP server and bearer-validation middleware.
import { readFileSync } from "node:fs";
import { timingSafeEqual } from "node:crypto";
import express from "express";
import Database from "better-sqlite3";
import { Kysely, SqliteDialect } from "kysely";
import { AgentCard, Task } from "@a2a-js/sdk";
import { DefaultRequestHandler } from "@a2a-js/sdk/server";
import { DatabaseTaskStore } from "@a2a-js/sdk/server/database";
import { jsonRpcHandler } from "@a2a-js/sdk/server/express";

const [arm, mode, directory] = process.argv.slice(2);
const sdk = arm === "J";
const db = new Database(directory + "/" + arm + ".db");
const kysely = new Kysely({ dialect: new SqliteDialect({ database: db }) });
const store = sdk ? new DatabaseTaskStore(kysely) : null;

if (mode === "seed") {
  const tasks = JSON.parse(readFileSync(0, "utf8"));
  if (!sdk) db.exec("CREATE TABLE tasks(owner TEXT NOT NULL,id TEXT NOT NULL,body TEXT NOT NULL,PRIMARY KEY(owner,id))");
  for (const { owner, task } of tasks) {
    if (sdk) {
      await store.save(Task.fromJSON(task), { user: {userName:owner,isAuthenticated:true} });
    } else {
      db.prepare("INSERT INTO tasks VALUES(?,?,?)").run(owner,task.id,JSON.stringify(task));
    }
  }
  db.close();
} else {
  const app = express();
  const key = Buffer.from("Bearer " + process.env.STATUS_BEARER);
  // Only the owner principal is admitted by this endpoint. Rows owned by other
  // principals remain inaccessible even with this valid bearer and an exact ID.
  app.use((req,res,next) => {
    const supplied = Buffer.from(req.get("Authorization") ?? "");
    if (supplied.length !== key.length || !timingSafeEqual(supplied,key)) return res.sendStatus(401);
    next();
  });
  const actor = {userName:"owner", isAuthenticated:true};
  const server=app.listen(0,"127.0.0.1");
  await new Promise(resolve => server.once("listening", resolve));
  const port=server.address().port;
  if (sdk) {
    const card = AgentCard.fromJSON({name:"Read benchmark",version:"1",description:"GetTask fixture",
      supportedInterfaces:[{url:"http://127.0.0.1:"+port+"/a2a",protocolVersion:"1.0",protocolBinding:"JSONRPC"}],
      capabilities:{},defaultInputModes:["text/plain"],defaultOutputModes:["text/plain"],skills:[]});
    const handler = new DefaultRequestHandler(card,store,{execute(){throw Error("read task fixture");}});
    app.use("/a2a",jsonRpcHandler({requestHandler:handler,userBuilder:async () => actor}));
  } else {
    const read = db.prepare("SELECT body FROM tasks WHERE owner=? AND id=?");
    app.post("/a2a",express.json(),(req,res) => {
      const {method,params,id}=req.body;
      if (method !== "GetTask") return res.sendStatus(400);
      const record=read.get(actor.userName,params.id);
      if (!record) return res.json({jsonrpc:"2.0",id,error:{code:-32001,message:"Task not found"}});
      const task=JSON.parse(record.body);
      if (params.historyLength === 0) delete task.history;
      else if (params.historyLength > 0) task.history=task.history.slice(-params.historyLength);
      res.json({jsonrpc:"2.0",id,result:task});
    });
  }
  console.log(port);
}
