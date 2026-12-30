/**
 * Run specs of the general real suite against servers that stay up between runs.
 *
 *   pnpm test:e2e:warm tests/e2e-real/favorites.spec.ts
 *   pnpm test:e2e:warm --stop
 *
 * Most of a single spec is the wait for the API, Vite and the emulated printer. The first run
 * starts them and leaves them behind, and later runs begin at once. A change to anything they
 * loaded when they started replaces them first; Vite itself serves the edited `src`.
 *
 * Runs share one installation, so a spec can meet what an earlier run left. The suite in CI
 * always starts from an empty one, and decides. The servers leave after fifteen minutes without
 * a run.
 */
import { spawn, type ChildProcess } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import {
  existsSync,
  globSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  utimesSync,
  writeFileSync,
} from "node:fs";
import { resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { realInstallation, selectPorts } from "./playwright-installation.ts";
import { realServers } from "./real-servers.ts";

const FRONTEND = resolve(import.meta.dirname, "..");
const DIRECTORY = resolve(FRONTEND, "tests/e2e-real/.data");
const STATE = resolve(DIRECTORY, "warm.json");
const LOG = resolve(DIRECTORY, "warm.log");
const IDLE_MS = Number(process.env.PRINTSTASH_E2E_WARM_IDLE_MS ?? 15 * 60_000);
const STOP_MS = 20_000;

/** What the servers read once, when they start. */
export const LOADED = [
  "../backend/app/**/*",
  "../backend/alembic/**/*.py",
  "../backend/packages/*/src/**/*",
  "../backend/tests/fakes/**/*.py",
  "../backend/uv.lock",
  "index.html",
  "package.json",
  "packages/*/package.json",
  "pnpm-lock.yaml",
  "scripts/*-{installation,servers}.ts",
  "tests/e2e-real/scripts/*",
  "vite.config.ts",
];

type State = { pid: number; loaded: string; environment: Record<string, string> };

export function fingerprint(root = FRONTEND): string {
  const hash = createHash("sha256");
  for (const path of globSync(LOADED, { cwd: root }).sort()) {
    if (path.includes("__pycache__")) continue;
    const found = statSync(resolve(root, path));
    if (found.isFile()) hash.update(`${path}\0${found.mtimeMs}\0${found.size}\n`);
  }
  return hash.digest("hex");
}

function running(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function readState(): State | null {
  if (!existsSync(STATE)) return null;
  // SAFETY: only `serve` writes this file, whole, by renaming it into place.
  const state = JSON.parse(readFileSync(STATE, "utf8")) as State;
  return running(state.pid) ? state : null;
}

async function answers(url: string): Promise<boolean> {
  try {
    return (await fetch(url, { signal: AbortSignal.timeout(2_000) })).ok;
  } catch {
    return false;
  }
}

/** Start the servers, publish their ports, and stay until they are idle or told to stop. */
async function serve(): Promise<number> {
  const loaded = fingerprint();
  const ports = await selectPorts({});
  const mockPrinterPort = Number(ports.PLAYWRIGHT_MOCK_PRINTER_PORT);
  const installation = realInstallation(
    Number(ports.PLAYWRIGHT_REAL_API_PORT),
    Number(ports.PLAYWRIGHT_REAL_PORT),
    [mockPrinterPort],
  );
  const servers = realServers(installation, mockPrinterPort);
  let stopping = false;
  let failed = false;
  const children: ChildProcess[] = servers.map(({ command, env }) => {
    const child = spawn("bash", ["-c", command], {
      cwd: FRONTEND,
      env: { ...process.env, ...env },
      stdio: ["ignore", "inherit", "inherit"],
      detached: true,
    });
    child.once("exit", () => {
      failed ||= !stopping;
      stopping = true;
    });
    return child;
  });
  for (const signal of ["SIGTERM", "SIGINT"] as const)
    process.on(signal, () => {
      stopping = true;
    });

  const waiting = new Set(servers.map(({ url }) => url));
  while (!stopping && waiting.size > 0) {
    for (const url of waiting) if (await answers(url)) waiting.delete(url);
    await delay(200);
  }
  if (!stopping) {
    const environment = { ...ports, ...installation };
    const state: State = { pid: process.pid, loaded, environment };
    writeFileSync(`${STATE}.new`, JSON.stringify(state));
    renameSync(`${STATE}.new`, STATE);
  }
  while (!stopping) {
    await delay(1_000);
    const own = existsSync(STATE) && readState()?.pid === process.pid;
    stopping ||= !own || Date.now() - statSync(STATE).mtimeMs > IDLE_MS;
  }
  await Promise.all(children.map(end));
  if (readState()?.pid === process.pid) rmSync(STATE, { force: true });
  return failed ? 1 : 0;
}

async function end(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null || child.pid === undefined) return;
  const ended = once(child, "exit");
  process.kill(-child.pid, "SIGTERM");
  const late = setTimeout(() => {
    if (child.pid !== undefined) process.kill(-child.pid, "SIGKILL");
  }, STOP_MS);
  await ended;
  clearTimeout(late);
}

async function stop(state: State | null): Promise<void> {
  if (!state) return;
  process.kill(state.pid, "SIGTERM");
  const deadline = Date.now() + STOP_MS + 5_000;
  while (running(state.pid)) {
    if (Date.now() > deadline) throw new Error(`The servers of process ${state.pid} do not stop`);
    await delay(100);
  }
}

async function ready(): Promise<State> {
  const current = readState();
  if (current?.loaded === fingerprint()) {
    const now = new Date();
    utimesSync(STATE, now, now);
    return current;
  }
  if (current) console.log("What the servers loaded has changed: starting new ones.");
  await stop(current);
  mkdirSync(DIRECTORY, { recursive: true });
  rmSync(STATE, { force: true });
  const log = openSync(LOG, "w");
  const server = spawn(process.execPath, [import.meta.filename, "--serve"], {
    cwd: FRONTEND,
    stdio: ["ignore", log, log],
    detached: true,
  });
  server.unref();
  for (;;) {
    const state = readState();
    if (state) return state;
    if (server.exitCode !== null) {
      throw new Error(`The servers did not start:\n${readFileSync(LOG, "utf8").slice(-4_000)}`);
    }
    await delay(100);
  }
}

async function run(specs: string[]): Promise<number> {
  const state = await ready();
  const playwright = spawn(
    resolve(FRONTEND, "node_modules/.bin/playwright"),
    ["test", "--config=playwright.real.config.ts", ...specs],
    {
      cwd: FRONTEND,
      env: { ...process.env, ...state.environment, PLAYWRIGHT_REAL_WARM: "1" },
      stdio: "inherit",
    },
  );
  const [status] = await once(playwright, "exit");
  if (status !== 0) {
    console.log("These servers keep what earlier runs left. For an empty installation, run");
    console.log("`pnpm test:e2e:warm --stop` and try again.");
  }
  return Number(status ?? 1);
}

if (import.meta.main) {
  const [first, ...rest] = process.argv.slice(2);
  if (first === "--serve") process.exitCode = await serve();
  else if (first === "--stop") await stop(readState());
  else process.exitCode = await run(first === undefined ? [] : [first, ...rest]);
}
