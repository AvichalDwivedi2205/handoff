import { DurableObject } from "cloudflare:workers";
import { CodemodeConnector, DynamicWorkerExecutor, createCodemodeRuntime } from "@cloudflare/codemode";
export { CodemodeRuntime } from "@cloudflare/codemode";

let boot;
const code = "async () => { const receipt = await records.lookup(); return records.select({receipt}); }";

class Records extends CodemodeConnector {
  name() { return "records"; }

  tools() {
    const db = this.ctx.storage.sql;
    return {
      lookup: {
        description: "Issue the receipt for this lookup.",
        execute() {
          const receipt = crypto.randomUUID();
          db.exec("INSERT INTO calls VALUES ('lookup', ?)", receipt);
          return receipt;
        }
      },
      select: {
        description: "Commit the owner's selection and return its receipt.",
        inputSchema: {type: "object", properties: {receipt: {type: "string"}}, required: ["receipt"]},
        requiresApproval: true,
        execute({receipt}) {
          db.exec("INSERT INTO calls VALUES ('select', ?)", receipt);
          return receipt;
        }
      }
    };
  }
}

export class ApprovalCase extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.storage.sql.exec("CREATE TABLE IF NOT EXISTS calls (operation TEXT NOT NULL, receipt TEXT NOT NULL)");
    this.runtime = createCodemodeRuntime({
      ctx, executor: new DynamicWorkerExecutor({loader: env.LOADER}),
      connectors: [new Records(ctx, env)]
    });
  }

  park() { return this.runtime.execute({code}); }
  pending() { return this.runtime.pending(); }
  approve(id) { return this.runtime.approve({executionId: id}); }
  reject(id, seq) { return this.runtime.reject({executionId: id, seq}); }
  async states() { return (await this.runtime.executions()).map(({id, status}) => ({id, status})); }
  audit() { return this.ctx.storage.sql.exec("SELECT * FROM calls ORDER BY rowid").toArray(); }
}

export default {
  async fetch(request, env) {
    if (request.headers.get("Authorization") !== "Bearer " + env.BENCH_TOKEN) {
      return new Response("Unauthorized", {status: 401});
    }
    if (request.method === "GET") {
      boot ??= crypto.randomUUID();
      return Response.json({boot});
    }
    const {name, op, id, seq} = await request.json();
    const app = env.CASES.getByName(name);
    switch (op) {
      case "park": return Response.json(await app.park());
      case "pending": return Response.json(await app.pending());
      case "approve": return Response.json(await app.approve(id));
      case "reject": return Response.json(await app.reject(id, seq));
      case "audit": return Response.json(await app.audit());
      case "states": return Response.json(await app.states());
      default: return new Response("Unknown operation", {status: 400});
    }
  }
};
