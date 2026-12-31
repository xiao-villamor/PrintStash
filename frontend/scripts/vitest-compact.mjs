import { spawn } from "node:child_process";
import { once } from "node:events";
import { pipeline } from "node:stream/promises";
import { fileURLToPath } from "node:url";

const notice = Buffer.from("Not implemented: Window's scrollTo() method\n");

async function* compact(stderr) {
  let total = 0;
  let prefix = Buffer.alloc(0);
  let passthrough = false;
  for await (let chunk of stderr) {
    while (chunk.length) {
      const newline = chunk.indexOf(10);
      const end = newline === -1 ? chunk.length : newline + 1;
      const part = chunk.subarray(0, end);
      chunk = chunk.subarray(end);
      if (
        passthrough ||
        !notice.subarray(prefix.length, prefix.length + part.length).equals(part)
      ) {
        if (prefix.length) yield prefix;
        yield part;
        passthrough = newline === -1;
      } else if (newline === -1) {
        prefix = Buffer.concat([prefix, part]);
        continue;
      } else if (++total === 1) {
        yield notice;
      }
      prefix = Buffer.alloc(0);
    }
  }
  if (prefix.length) yield prefix;
  if (total > 1) {
    const separator = prefix.length || passthrough ? "\n" : "";
    yield `${separator}[jsdom] Window.scrollTo: ${total} notices total (${total - 1} repeats grouped)\n`;
  }
}

const vitest = fileURLToPath(new URL("../node_modules/vitest/vitest.mjs", import.meta.url));
const child = spawn(process.execPath, [vitest, "run", ...process.argv.slice(2)], {
  stdio: ["inherit", "inherit", "pipe"],
});
const signals = ["SIGINT", "SIGTERM", "SIGHUP"];
const forward = (signal) => child.kill(signal);
for (const signal of signals) process.on(signal, forward);

const [[status, signal]] = await Promise.all([
  once(child, "close"),
  pipeline(child.stderr, compact, process.stderr, { end: false }),
]);
for (const name of signals) process.off(name, forward);
if (signal) process.kill(process.pid, signal);
else process.exitCode = status;
