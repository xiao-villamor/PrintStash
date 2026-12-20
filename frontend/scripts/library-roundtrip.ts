/** Run only the desktop Library journey. Playwright owns all three server lifetimes. */
import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync } from "node:fs";
import { createServer, type Server } from "node:net";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import type { JSONReport, JSONReportTestStep } from "@playwright/test/reporter";

const frontend = join(import.meta.dirname, "..");
const scenario = "Library roundtrip";

// Bind together so the OS cannot pick the same port twice. CI mode also makes
// Playwright refuse reuse if another process wins the race after release.
async function ports() {
  const sockets: Server[] = [];
  const selected: Record<string, string> = {};
  try {
    for (const key of [
      "PLAYWRIGHT_REAL_PORT",
      "PLAYWRIGHT_REAL_API_PORT",
      "PLAYWRIGHT_MOCK_PRINTER_PORT",
    ]) {
      const socket = createServer();
      sockets.push(socket);
      socket.listen(Number(process.env[key] ?? 0), "127.0.0.1");
      await once(socket, "listening");
      const address = socket.address();
      // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Node returns a string for named pipes. Only TCP addresses have a port.
      if (!address || typeof address === "string") throw new Error("Missing TCP port");
      selected[key] = String(address.port);
    }
    return selected;
  } finally {
    for (const socket of sockets) socket.close();
  }
}

// Only static test.step titles and source lines are safe to print. Playwright
// errors can contain request headers, response bodies and page snapshots.
export function diagnosis(message: string, steps: JSONReportTestStep[] = []) {
  const step = steps.find((item) => item.error);
  const first = step?.error?.message ?? message;
  if (first.includes("No tests found")) return "no tests selected";
  if (first.includes("Missing Library fixture data")) return "missing Library fixture data";
  if (/webServer|ECONNREFUSED|ECONNRESET|socket hang up/.test(first))
    return "backend or web server unavailable";
  const line = step?.error?.location?.line;
  return (step?.title ?? "Playwright setup") + (line ? ` (line ${line})` : "");
}

async function run() {
  const args = process.argv.slice(2);
  if (args.length && (args.length !== 2 || args[0] !== "--grep")) throw new Error("usage");
  const selected = await ports();
  // The backend reads .env even after start-backend unsets shell overrides.
  if (existsSync(join(frontend, "../backend/.env"))) throw new Error("backend/.env");
  const reports = join(frontend, "../reports");
  mkdirSync(reports, { recursive: true });
  const root = mkdtempSync(join(reports, "library-roundtrip-"));
  const work = join(root, "work");
  const report = join(work, "report.json");
  const trace = join(root, "trace.zip");
  try {
    const env = Object.fromEntries(
      Object.entries(process.env).filter(([key]) => !key.startsWith("VAULT_")),
    );
    const child = spawn(
      process.execPath,
      [
        fileURLToPath(import.meta.resolve("@playwright/test/cli")),
        "test",
        "--config=playwright.real.config.ts",
        "library-roundtrip.spec.ts",
        "--retries=0",
        "--trace=retain-on-failure",
        "--reporter=json",
        "--output",
        join(work, "results"),
        ...args,
      ],
      {
        cwd: frontend,
        env: {
          ...env,
          ...selected,
          CI: "1",
          PLAYWRIGHT_REAL_DATA_DIR: join(work, "data"),
          PLAYWRIGHT_JSON_OUTPUT_FILE: report,
        },
        stdio: "ignore",
      },
    );
    const cancel = () => child.kill("SIGINT");
    process.once("SIGINT", cancel);
    process.once("SIGTERM", cancel);
    const [code] = await once(child, "close");
    const result: JSONReport = JSON.parse(readFileSync(report, "utf8"));
    const test = result.suites[0]?.suites?.[0]?.specs[0]?.tests[0]?.results[0];
    if (code === 0 && result.stats.expected === 1 && test?.status === "passed") {
      console.log(`${scenario} PASS`);
      return;
    }
    const attachment = test?.attachments.find((a) => a.name === "trace");
    if (attachment?.path) renameSync(attachment.path, trace);
    const reason = diagnosis(result.errors[0]?.message ?? test?.error?.message ?? "", test?.steps);
    console.error(`${scenario} FAIL — ${reason}${attachment?.path ? ` — ${trace}` : ""}`);
    process.exitCode = 1;
  } finally {
    rmSync(existsSync(trace) ? work : root, { recursive: true, force: true });
  }
}

if (import.meta.main) {
  run().catch((error) => {
    const reason =
      error.code === "EADDRINUSE"
        ? "port in use"
        : error.message === "backend/.env"
          ? "backend/.env present"
          : "could not run Playwright";
    console.error(`${scenario} FAIL — ${reason}`);
    process.exitCode = 1;
  });
}
