// Application-level control on standard SDK messages. It grants no new transport capability.
import { RequestMalformedError, UnsupportedOperationError } from "@a2a-js/sdk/errors";
import { DefaultRequestHandler } from "@a2a-js/sdk/server";

export function guardedScheduling(db) {
  db.exec("CREATE TABLE IF NOT EXISTS open_questions(task TEXT PRIMARY KEY, context TEXT NOT NULL, question TEXT)");
  const remember = db.prepare(`INSERT INTO open_questions VALUES(?,?,?)
    ON CONFLICT(task) DO UPDATE SET question=excluded.question WHERE context=excluded.context`);
  const consume = db.prepare("UPDATE open_questions SET question=NULL WHERE task=? AND context=? AND question=?");

  class SchedulingHandler extends DefaultRequestHandler {
    async sendMessage(params, context) {
      const message = params.message;
      if (!message?.taskId) return super.sendMessage(params, context);
      let decision;
      try {
        decision = JSON.parse(message.parts[0].content.value);
      } catch {
        throw new RequestMalformedError("Expected a scheduling decision.");
      }
      if (typeof decision?.expectedQuestionMessageId !== "string" || typeof decision?.choice !== "string") {
        throw new RequestMalformedError("Expected a question ID and choice.");
      }
      // One SQLite statement is one committed transaction. A losing writer never invokes the executor.
      if (consume.run(message.taskId, message.contextId, decision.expectedQuestionMessageId).changes !== 1) {
        throw new UnsupportedOperationError("Scheduling application rejected a stale question.");
      }
      const part = {...message.parts[0], content: {$case:"text", value:decision.choice}};
      return super.sendMessage({...params, message:{...message, parts:[part]}}, context);
    }
  }
  return {Handler:SchedulingHandler, open:(task, context, question) => remember.run(task, context, question)};
}
