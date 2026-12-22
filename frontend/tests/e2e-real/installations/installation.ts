import { spawn, type ChildProcess } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { once } from "node:events";
import { closeSync, existsSync, mkdirSync, openSync, readdirSync, readFileSync } from "node:fs";
import { createServer } from "node:net";
import { join, relative, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const frontend = resolve(import.meta.dirname, "../../..");
const scripts = join(import.meta.dirname, "../scripts");
/** The production bundle every installation serves; `build-web.ts` writes it once per run. */
export const WEB_BUILD = join(import.meta.dirname, "../.installations-web");

const MANAGED_DIRECTORIES = ["backups", "files", "staging", "thumbs"];

const running = new Set<ChildProcess>();
process.once("exit", () => running.forEach((child) => signal(child, "SIGKILL")));

function signal(child: ChildProcess, name: NodeJS.Signals) {
  try {
    process.kill(-child.pid!, name);
  } catch (error) {
    if (!(error instanceof Error && "code" in error && error.code === "ESRCH")) throw error;
  }
}

/** How long one service may take to answer, whatever test is waiting for it. */
export const LAUNCH_TIMEOUT_MS = 120_000;

export type Service = { stop: () => Promise<void> };

/**
 * Run a service until `url` answers, or fail with the log that explains why it did not.
 * It leads its own process group, so its children stop with it.
 */
export async function startService(
  [command, ...args]: [string, ...string[]],
  { env, log, url }: { env: Record<string, string>; log: string; url: string },
): Promise<Service> {
  const output = openSync(log, "a");
  const child = spawn(command, args, {
    cwd: frontend,
    detached: true,
    env: { PATH: process.env.PATH ?? "", LANG: "C.UTF-8", TZ: "UTC", ...env },
    stdio: ["ignore", output, output],
  });
  closeSync(output);
  await once(child, "spawn");
  running.add(child);
  const exited = () => child.exitCode !== null || child.signalCode !== null;
  const stop = async () => {
    if (!exited()) {
      const exit = once(child, "exit");
      signal(child, "SIGTERM");
      const force = setTimeout(() => signal(child, "SIGKILL"), 15_000);
      await exit;
      clearTimeout(force);
    }
    signal(child, "SIGKILL");
    running.delete(child);
  };
  const deadline = Date.now() + LAUNCH_TIMEOUT_MS;
  while (
    !(await fetch(url).then(
      (response) => response.ok,
      () => false,
    ))
  ) {
    if (exited() || Date.now() > deadline) {
      await stop();
      const ending = readFileSync(log, "utf8").slice(-2000);
      throw new Error(`${command} did not serve ${url}:\n${ending}`);
    }
    await delay(100);
  }
  return { stop };
}

export async function freePort(): Promise<number> {
  const server = createServer().listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Node returns a string for named pipes. Only TCP addresses have a port.
  if (!address || typeof address === "string") throw new Error("Missing TCP port");
  server.close();
  await once(server, "close");
  return address.port;
}

/**
 * One disposable PrintStash installation with its own database, storage, secrets and ports.
 *
 * Restore only accepts a local archive at the absolute vault path it came from. Each
 * backend therefore runs in a private mount namespace, where `vault` is a bind mount of
 * its own directory under `home`. Two installations can share a path and no files.
 * A restart keeps the data, secrets and ports. `startupsMs` has one entry per launch.
 */
export class Installation {
  readonly startupsMs: number[] = [];
  readonly api: string;
  readonly origin: string;
  readonly log: string;
  readonly #home: string;
  readonly #vault: string;
  readonly #env: Record<string, string>;
  #backend: Service | null = null;
  #web: Service | null = null;

  private constructor(
    home: string,
    vault: string,
    ports: { api: number; web: number },
    env: Record<string, string>,
  ) {
    this.#home = home;
    this.#vault = vault;
    this.api = `http://127.0.0.1:${ports.api}`;
    this.origin = `http://127.0.0.1:${ports.web}`;
    this.log = join(home, "installation.log");
    this.#env = {
      HOME: home,
      TMPDIR: join(home, "tmp"),
      PLAYWRIGHT_REAL_API_PORT: String(ports.api),
      PLAYWRIGHT_REAL_DATA_DIR: join(vault, "data"),
      PLAYWRIGHT_REAL_JWT_SECRET: randomBytes(32).toString("hex"),
      PLAYWRIGHT_REAL_SECRETS_KEY: randomBytes(32).toString("hex"),
      VAULT_SETUP_MODE: "trusted_network",
      VAULT_BGCODE_EXECUTABLE: "bgcode",
      OPENBLAS_NUM_THREADS: "1",
      ...env,
    };
  }

  static async start(options: {
    home: string;
    vault: string;
    env?: Record<string, string>;
  }): Promise<Installation> {
    if (existsSync(join(frontend, "../backend/.env")))
      throw new Error("backend/.env could point an installation at real data. Remove it first.");
    const { home, vault, env = {} } = options;
    for (const directory of [join(home, "storage"), join(home, "tmp"), vault])
      mkdirSync(directory, { recursive: true });
    const ports = { api: await freePort(), web: await freePort() };
    const installation = new Installation(home, vault, ports, env);
    try {
      await installation.#startBackend({ keepData: false });
      installation.#web = await startService(
        [
          join(frontend, "node_modules/.bin/vite"),
          "preview",
          `--outDir=${WEB_BUILD}`,
          "--host=127.0.0.1",
          `--port=${ports.web}`,
          "--strictPort",
        ],
        {
          env: { HOME: home, VITE_API_URL: installation.api },
          log: installation.log,
          url: installation.origin,
        },
      );
    } catch (error) {
      await installation.stop();
      throw error;
    }
    return installation;
  }

  async #startBackend({ keepData }: { keepData: boolean }) {
    const launched = performance.now();
    this.#backend = await startService(
      [
        "unshare",
        "-Urm",
        "bash",
        "-ec",
        'mount --bind "$1" "$2"; exec bash "$3"',
        "installation",
        join(this.#home, "storage"),
        this.#vault,
        join(scripts, "start-backend.sh"),
      ],
      {
        env: { ...this.#env, PLAYWRIGHT_REAL_KEEP_DATA: keepData ? "1" : "0" },
        log: this.log,
        url: `${this.api}/api/v1/health`,
      },
    );
    this.startupsMs.push(Math.round(performance.now() - launched));
  }

  storedFiles(): { path: string; size: number; sha256: string }[] {
    const root = join(this.#home, "storage/data");
    return MANAGED_DIRECTORIES.flatMap((directory) =>
      readdirSync(join(root, directory), { recursive: true, withFileTypes: true }),
    )
      .filter((entry) => !entry.isDirectory())
      .map((entry) => {
        const path = join(entry.parentPath, entry.name);
        const bytes = readFileSync(path);
        const sha256 = createHash("sha256").update(bytes).digest("hex");
        return { path: relative(root, path), size: bytes.length, sha256 };
      })
      .sort((a, b) => a.path.localeCompare(b.path));
  }

  async restart(): Promise<void> {
    await this.#backend?.stop();
    await this.#startBackend({ keepData: true });
  }

  async stop(): Promise<void> {
    await Promise.all([this.#backend?.stop(), this.#web?.stop()]);
    this.#backend = this.#web = null;
  }
}
