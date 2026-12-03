// Bench adapter for the unmodified upstream Agent Bridge SFTP transport.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { pathToFileURL } from "node:url";

const [root, name, ...values] = process.argv.slice(2);
const { module, machine, mailbox } = JSON.parse(readFileSync(join(root, "bridge.json")));
const { sshReadFile, sshWriteFile } = await import(pathToFileURL(module));
const path = join(mailbox, name);
const end = performance.now() + 45_000;
let attempts = 0;
while (performance.now() < end) {
  attempts++;
  const budget = Math.max(1, Math.min(15_000, end - performance.now()));
  try {
    if (values.length) {
      const result = await sshWriteFile(machine, path, values[0], budget);
      if (result.exitCode !== 0) throw new Error("SFTP write pending");
      console.log(JSON.stringify({ attempts, value: null }));
    } else {
      const content = await sshReadFile(machine, path, budget);
      console.log(JSON.stringify({ attempts, value: JSON.parse(content) }));
    }
    process.exitCode = 0;
    break;
  } catch (error) {
    if (error instanceof SyntaxError) throw error;
    // A missing mailbox item and a disconnected transport can both be retried.
  }
  process.exitCode = 1;
  await delay(100);
}
